"""Shared helper utilities."""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path
from urllib.parse import unquote_plus
from typing import Any, Iterator, Optional

from nodriver import Tab

from .state import BrowserState, TabNotUsable

try:
    import fcntl as _fcntl
except ImportError:  # Windows
    _fcntl = None  # type: ignore[assignment]


# Names whose values are credentials. Matched as whole words, so "author" and the
# ":authority" pseudo-header stay readable. Tool output lands in the agent's transcript.
_SECRET_NAME = re.compile(
    r"(?:^|[-_.\s\[\]])(?:auth|authentication|authorization|bearer|tokens?|jwt|secret|password"
    r"|passwd|passphrase|passcode|pwd|pass|otp|pin|cvv|cvc|(?:api|private|access|signing|encryption)[-_]?key|apikey|csrf|xsrf|session"
    r"|sessionid|sid|cookies?|credentials?|signature)(?:$|[-_.\s\[\]])",
    re.IGNORECASE,
)


# Names that are credentials in a URL only. An OAuth authorization code is exchanged for
# tokens, a SAML response and a CAS ticket are bearer credentials, a JWT bearer grant sends
# an assertion. ?key= is how a Google API key travels and ?sig= signs an Azure SAS URL. In a JSON
# body "code" is usually an error number and "key" a plain name, so these stay URL-only.
_URL_SECRET_NAME = re.compile(
    r"^(?:code|authorization[-_]?code|auth[-_]?code|samlresponse|samlrequest|ticket|assertion|key|sig"
    r"|client[-_]?assertion)$",
    re.IGNORECASE,
)


def is_secret_name(name: Any) -> bool:
    """Whether a header, form or JSON field of this name carries a credential."""
    return bool(_SECRET_NAME.search(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", str(name))))


def masked_value(value: Any) -> str:
    """Enough to see that a value exists and is non-empty, as cookie_list does."""
    return f"*** ({len(str(value))} chars)"


# Headers whose value is a URL. Their names are not secret, but a redirect's Location or a
# Referer can carry a token in its query, fragment or userinfo.
_URL_HEADERS = {"location", "content-location", "referer"}


def mask_headers(headers: dict) -> dict:
    return {k: masked_value(v) if is_secret_name(k)
            else mask_url(v) if str(k).lower() in _URL_HEADERS else v
            for k, v in (headers or {}).items()}


def _mask_all(node: Any) -> Any:
    """Everything below a secret key: {"token": {"value": "x"}} is as secret as {"token": "x"}."""
    if isinstance(node, dict):
        return {k: _mask_all(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_mask_all(item) for item in node]
    return node if node is None or isinstance(node, bool) else masked_value(node)


# A session object usually mixes the user and expiry with its tokens. Those stay readable, and
# any secret names inside are still caught field by field.
_CONTAINER_ONLY_NAMES = re.compile(r"^(?:session|sessions)$", re.IGNORECASE)


def _mask_json(node: Any) -> Any:
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if not is_secret_name(k):
                out[k] = _mask_json(v)
            elif isinstance(v, (dict, list)):
                out[k] = _mask_json(v) if _CONTAINER_ONLY_NAMES.match(str(k)) else _mask_all(v)
            elif v is None or isinstance(v, bool):
                out[k] = v
            else:
                out[k] = masked_value(v)
        return out
    if isinstance(node, list):
        return [_mask_json(item) for item in node]
    return node


def mask_json_value(value: Any, *, own_keys_only: bool = False) -> Any:
    """Credential fields hidden in an already parsed JSON document. own_keys_only is
    reveal_values="body", as for mask_body."""
    return _mask_own_keys(value) if own_keys_only else _mask_json(value)


def _mask_pairs(text: str, *, url: bool = False) -> str | None:
    """A query or form body with secret fields hidden, or None when it has none.

    Works on the raw pairs. Decoding and re-encoding the rest would rewrite ordinary
    parameters, and a captured URL has to stay byte for byte what was requested. `url`
    adds the names that are credentials only in a URL (_URL_SECRET_NAME).
    """
    pieces = text.split("&")
    found = False
    for index, piece in enumerate(pieces):
        name = unquote_plus(piece.partition("=")[0])
        if is_secret_name(name) or (url and _URL_SECRET_NAME.match(name.strip())):
            found = True
            pieces[index] = f"{piece.partition('=')[0]}=***"
    return "&".join(pieces) if found else None


def _mask_own_keys(node: Any, name: Any = None) -> Any:
    """reveal_values="body": only a value whose own key is secret-named is hidden; a value under
    a secret-named parent is shown. A list's items are under the list's key."""
    if isinstance(node, dict):
        return {k: _mask_own_keys(v, k) for k, v in node.items()}
    if isinstance(node, list):
        return [_mask_own_keys(item, name) for item in node]
    if name is None or node is None or isinstance(node, bool) or not is_secret_name(name):
        return node
    return masked_value(node)


def mask_body(body: Any, *, own_keys_only: bool = False, json_expected: bool = False) -> Any:
    """Hide credential fields in a JSON or form body; returned unchanged when it has none.

    Other formats cannot be read field by field, so they pass through as they are.
    own_keys_only is reveal_values="body": in JSON only values whose own key is secret-named
    stay hidden. A form body is masked by its own names either way.
    """
    if not isinstance(body, str) or not body:
        return body
    text = body.strip()
    text = text.removeprefix("\ufeff").lstrip()
    if json_expected or text[:1] in ("{", "["):
        try:
            parsed = json.loads(text)
            masked = mask_json_value(parsed, own_keys_only=own_keys_only)
            return body if masked == parsed else json.dumps(masked, ensure_ascii=False)
        except (ValueError, RecursionError):
            return f"[body hidden: JSON could not be safely masked; {len(body)} chars]"
    if "=" in text and "\n" not in text and not text.startswith("<"):
        return _mask_pairs(text) or body
    return body


# block_ads needs the adblock package, an optional extra: say how to get it wherever it is missing.
ADBLOCK_MISSING = ("the adblock package is not installed (block_ads needs the adblock extra): "
                   "uv tool install 'mcp-stealth-chrome[adblock]' or "
                   "pip install 'mcp-stealth-chrome[adblock]', then restart the server")


def adblock_package_note() -> str:
    """Whether block_ads's engine package is there, found without importing it."""
    import importlib.util
    try:
        found = importlib.util.find_spec("adblock") is not None
    except (ImportError, ValueError):
        found = False
    return "installed" if found else ADBLOCK_MISSING


def mask_url(url: Any) -> Any:
    """Hide what in a URL is a credential: userinfo, and secret query or fragment pairs.

    `user:password@` (or a token as the user name) becomes `***@`. Secret pairs such as
    ?access_token=, and the URL-only credentials such as an OAuth ?code=, are hidden in the
    query and in the fragment, where an OAuth redirect puts its token (#access_token=, also
    after a hash route like #/cb?id_token=). Works on the raw text, so every ordinary
    parameter stays byte for byte what was requested.
    """
    if not isinstance(url, str) or not any(mark in url for mark in ("?", "#", "@")):
        return url
    rest, hash_mark, fragment = url.partition("#")
    rest, query_mark, query = rest.partition("?")
    if rest.startswith("//"):  # scheme-relative
        scheme, sep, after = "", "//", rest[2:]
    else:
        scheme, sep, after = rest.partition("://")
    if sep:
        netloc, slash, path = after.partition("/")
        if "@" in netloc:
            netloc = "***@" + netloc.rpartition("@")[2]
        rest = f"{scheme}{sep}{netloc}{slash}{path}"
    else:
        # An authority with no scheme at all, `user:pass@host/path`, as a caller or a redirect
        # may hand over. `mailto:` addresses are not credentials, and a leading `@` is a path.
        head, slash, path = rest.partition("/")
        if head.find("@") > 0 and not head.lower().startswith("mailto:"):
            rest = f"***@{head.rpartition('@')[2]}{slash}{path}"
    if query_mark:
        query = _mask_pairs(query, url=True) or query
    if hash_mark and "=" in fragment:
        route, route_mark, pairs = fragment.rpartition("?")
        if route_mark:
            fragment = f"{route}?{_mask_pairs(pairs, url=True) or pairs}"
        else:
            fragment = _mask_pairs(fragment, url=True) or fragment
    return f"{rest}{query_mark}{query}{hash_mark}{fragment}"


def _private_sibling(path: Path) -> tuple[int, Path]:
    """A new file beside `path`, open for writing, readable by this user only.

    O_EXCL and O_NOFOLLOW: the name is fresh and random, so nothing planted there, a symlink
    included, is ever opened. The umask can only narrow 0600, and fchmod makes it exact.
    """
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    for _ in range(16):
        tmp = path.with_name(f".{path.stem}.{secrets.token_hex(6)}.tmp{path.suffix}")
        try:
            fd = os.open(tmp, flags, 0o600)
        except FileExistsError:
            continue
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        else:  # Windows before Python 3.13
            os.chmod(tmp, 0o600)
        return fd, tmp
    raise FileExistsError(f"could not create a temporary file beside {path}")


def write_private(path: Path, data: bytes | str) -> None:
    """Write a file readable by this user only, all at once.

    For anything taken from a page: a screenshot or PDF can show a logged-in account, a
    trace or heap snapshot holds its URLs, form text and tokens, and a 0644 file made under
    the usual umask is readable by every account on the machine. The data goes to a private
    file beside `path`, which then replaces it (os.replace): a reader sees the old file or
    the whole new one, never a truncated or half-written one, and a symlink at `path` is
    replaced, not followed, so nothing outside the folder is written. Not fsynced: these are
    artifacts, not records that must survive a power cut. Windows keeps no POSIX mode bits;
    the user profile's ACLs protect the file there.
    """
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    fd, tmp = _private_sibling(path)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def append_private_line(folder: Path, filename: str, line: bytes,
                        max_bytes: int | None = None, lock_timeout: float = 5.0) -> bool:
    """Append one whole line to folder/filename, a file readable by this user only.

    For records taken from a page, one after another (network_start(save_bodies=...)). The
    guarantees of write_private, for a file that grows: the folder is opened O_DIRECTORY and
    O_NOFOLLOW and the file relative to it (dir_fd) with O_APPEND, O_CREAT 0600, O_NOFOLLOW
    and O_NONBLOCK, so a link planted at either is refused, never written through, and a FIFO
    there cannot block the open. The file must then be a regular file of this user with one
    link (a hard link to a file elsewhere is refused) and is set to 0600. Under an exclusive
    flock the line goes out in one write(); a short write or an error truncates the file back
    to where it was, so it only ever holds whole lines. A reader that stops at the last
    newline, or takes a shared flock, never sees half a record. A lock another writer holds
    past lock_timeout is an OSError, not a wait without end. Returns False, writing
    nothing, when the file already holds data and this line would take it past max_bytes:
    the caller goes on to its next file. Raises OSError (or ValueError for a bad name).

    Windows has no O_NOFOLLOW, no dir_fd for open and no flock: there the folder and the file
    are checked not to be links just before the open (a link planted between that check and
    the open is followed), only writers in this process are kept apart (a lock), and the user
    profile's ACLs protect the file, as for write_private.
    """
    if not filename or filename in (".", "..") or "/" in filename or "\\" in filename:
        raise ValueError(f"not a file name: {filename!r}")
    if not line.endswith(b"\n") or b"\n" in line[:-1]:
        raise ValueError("append_private_line takes exactly one line, ending in a newline")
    posix = (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
             and os.open in os.supports_dir_fd and _fcntl is not None)
    if not posix:
        return _append_line_without_dir_fd(Path(folder), filename, line, max_bytes)
    dir_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        flags = (os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                 | os.O_CLOEXEC)
        for attempt in range(20):
            try:
                fd = os.open(filename, flags, 0o600, dir_fd=dir_fd)
                break
            except FileNotFoundError:
                # macOS: two openat(O_CREAT) of one new name at once, and one may fail with
                # ENOENT although its folder is open here (22 of 600 opens, 4 threads; a plain
                # path open never did). Tried again; a folder really gone fails each time.
                if attempt == 19:
                    raise
                time.sleep(0.001)
        try:
            _check_private_file(fd)
            ends = time.monotonic() + lock_timeout
            while True:
                try:
                    _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= ends:
                        raise OSError(f"{filename} stayed locked by another writer for "
                                      f"{lock_timeout:g} s; nothing was written") from None
                    time.sleep(0.01)
            return _append_locked(fd, line, max_bytes)
        finally:
            os.close(fd)  # the flock goes with it
    finally:
        os.close(dir_fd)


# Windows only: append_private_line's writers in this process, per file.
_APPEND_LOCKS: dict[str, threading.Lock] = {}
_APPEND_LOCKS_GUARD = threading.Lock()


def _check_private_file(fd: int) -> None:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise OSError("refused: not a regular file")
    if st.st_nlink != 1:
        raise OSError(f"refused: the file has {st.st_nlink} links")
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        raise OSError("refused: the file belongs to another user")
    if hasattr(os, "fchmod") and stat.S_IMODE(st.st_mode) != 0o600:
        os.fchmod(fd, 0o600)


def _append_locked(fd: int, line: bytes, max_bytes: int | None) -> bool:
    size = os.fstat(fd).st_size
    if max_bytes is not None and size > 0 and size + len(line) > max_bytes:
        return False
    try:
        written = os.write(fd, line)
    except BaseException:
        with contextlib.suppress(OSError):
            os.ftruncate(fd, size)
        raise
    if written != len(line):
        with contextlib.suppress(OSError):
            os.ftruncate(fd, size)
        raise OSError(f"short write: {written} of {len(line)} bytes; the line was taken back")
    return True


def _append_line_without_dir_fd(folder: Path, filename: str, line: bytes,
                                max_bytes: int | None) -> bool:
    """append_private_line where there is no O_NOFOLLOW, dir_fd or flock (Windows)."""
    path = folder / filename
    with _APPEND_LOCKS_GUARD:
        lock = _APPEND_LOCKS.setdefault(str(path).lower(), threading.Lock())
    with lock:
        for place in (folder, path):
            if place.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(place)):
                raise OSError(f"refused: {place} is a link")
        flags = (os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NOINHERIT", 0) | getattr(os, "O_NOFOLLOW", 0))
        fd = os.open(path, flags, 0o600)
        try:
            _check_private_file(fd)
            return _append_locked(fd, line, max_bytes)
        finally:
            os.close(fd)


def cdp_glob(pattern: str) -> "re.Pattern[str]":
    """Fetch.RequestPattern.urlPattern as a regex: * any run, ? one character, \\ escapes."""
    out, i = [], 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


@contextlib.contextmanager
def private_staging(path: Path) -> Iterator[Path]:
    """A private temporary path for a writer this code does not control, published at `path`.

    nodriver's save_screenshot opens its filename itself. It writes the temporary file (0600,
    created like write_private's), and only a file that holds something replaces `path`
    when the block ends; an empty one raises, so a capture that wrote nothing publishes
    nothing. On an error the temporary file is removed and `path` is left as it was.
    """
    fd, tmp = _private_sibling(path)
    os.close(fd)
    try:
        yield tmp
        if tmp.stat().st_size == 0:
            raise RuntimeError(f"nothing was written for {path.name}")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def mask_request_entry(entry: dict, *, body_mode: bool = False) -> dict:
    """A copy of a captured request safe to return from a tool. body_mode is
    reveal_values="body": headers and the URL as always, bodies by their own keys only."""
    out = dict(entry)
    for key in ("headers", "request_headers", "response_headers"):
        if isinstance(out.get(key), dict):
            out[key] = mask_headers(out[key])
    for key in ("body", "request_body"):
        if key in out:
            out[key] = mask_body(out[key], own_keys_only=body_mode)
    if "url" in out:
        out["url"] = mask_url(out["url"])
    return out


# reveal_values on the tools that show captured traffic: False hides credentials, True shows
# everything, "body" shows body values under a secret-named parent but keeps credential headers,
# URL secrets and every body value whose own key is secret-named hidden.
BODY_REVEAL_NOTE = ("reveal_values='body': credential headers and URL secrets stay masked, and so "
                    "does every body value whose own key is secret-named; body values under a "
                    "secret-named parent were revealed at the caller's request")


def reveal_mode(value: Any) -> str:
    """"none", "all" or "body" for a reveal_values argument; ValueError for anything else."""
    if value is None or value is False:
        return "none"
    if value is True:
        return "all"
    if isinstance(value, str) and value.strip().lower() == "body":
        return "body"
    raise ValueError(f"reveal_values must be true, false or \"body\", not {value!r}")


def cut_url(entry: dict, max_len: int) -> dict:
    """The entry with its URL cut to max_len, saying how much went (`url_cut`). Callers that
    mask a URL do it before the cut, so a secret past the cut is hidden either way."""
    url = entry.get("url")
    if not max_len or not isinstance(url, str) or len(url) <= max_len:
        return entry
    out = dict(entry)
    out["url"] = url[:max_len] + "…"
    out["url_cut"] = f"{len(url) - max_len} of {len(url)} chars cut; max_url_len=0 for whole URLs"
    return out


def short_url(url: Any, max_len: int = 200) -> str:
    """A URL for a sentence: cut at max_len, saying how much went and how to get it whole.
    A payment frame's ?config=<base64>&signature=... runs past a thousand characters, and
    printing it on every call costs more than the answer it comes with."""
    text = str(url or "")
    if not max_len or len(text) <= max_len:
        return text
    return f"{text[:max_len]}… ({len(text) - max_len} more chars; list_frames(max_url_len=0))"


_TARGET_ATTR_ALIASES = {
    "target_id": ("target_id", "targetId"),
    "type_": ("type_", "type"),
    "opener_id": ("opener_id", "openerId"),
    "browser_context_id": ("browser_context_id", "browserContextId"),
}


def target_attr(target: Any, name: str, default: Any = None) -> Any:
    """Read CDP target fields from snake/camel dicts and nodriver objects."""
    aliases = _TARGET_ATTR_ALIASES.get(name, (name,))
    if isinstance(target, dict):
        for alias in aliases:
            if alias in target:
                return target[alias]
        return default
    for alias in aliases:
        value = getattr(target, alias, default)
        if value is not default:
            return value
    return default


def target_key(tab: Any) -> str:
    """Stable per-tab identity backed by the CDP target id when available."""
    target = getattr(tab, "target", None)
    return str(target_attr(target, "target_id") or id(tab))


# Native dialogs open right now, per tab. A dialog blocks the renderer: input never gets its
# acknowledgement and anything that needs the page never answers.
OPEN_DIALOGS: dict[str, dict] = {}
# Native dialogs answered by dialog_auto_handle remain as one-shot evidence for the action
# that opened them; otherwise a fast alert is indistinguishable from a dead click.
AUTO_DIALOG_OUTCOMES: dict[str, dict] = {}

# FedCM dialogs are Chrome UI, not renderer dialogs. They remain actionable through CDP while
# the page is waiting, so they have a separate registry and note.
FEDCM_DIALOGS: dict[str, dict] = {}
FEDCM_WATCH_FAILED: set[str] = set()
FEDCM_NOT_WATCHED: set[str] = set()


def fedcm_dialog_note(tab: Any) -> str:
    found = FEDCM_DIALOGS.get(target_key(tab))
    if found:
        return (f"[fedcm: {found.get('dialog_type', 'account')} dialog open; "
                "use fedcm_dialog(action='list'|'select'|'dismiss')]")
    if target_key(tab) in FEDCM_WATCH_FAILED:
        return "[fedcm: dialog state not measured on this tab; use fedcm_dialog(action='list')]"
    return ""


# When the tool call or the workflow or batch step now running began (time.monotonic). The dialog handler runs
# in another task and cannot know it, so whether a dialog belongs to this action is settled where it is told.
ACTION_STARTED: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar("action_started", default=None)


def dialog_note(tab: Any) -> str:
    """Words for a native or FedCM dialog that is open on this tab."""
    found = OPEN_DIALOGS.get(target_key(tab))
    if found:
        return (f"; a native {found['type']} dialog is open ({found['message']!r}) and blocks the "
                f"page until it is answered: call dialog_handle(action='accept' or 'dismiss')")
    outcome = AUTO_DIALOG_OUTCOMES.pop(target_key(tab), None)
    if outcome:
        when, began = outcome.get("opened_at"), ACTION_STARTED.get()
        during = when >= began if began is not None and isinstance(when, (int, float)) else outcome.get("during_action")
        relation = ("auto-handled during this action" if during
                    else "auto-handled on this tab before this action")
        when_text = f"{when:.3f}" if isinstance(when, (int, float)) else "unknown"
        return (f"; {relation} at time {when_text}: native {outcome['type']} dialog "
                f"({outcome['message']!r}), action={outcome['action']}")
    return fedcm_dialog_note(tab)

def select_tab(index: int | None = None) -> Tab:
    """Resolve a tab index without changing active selection or OS focus."""
    active = BrowserState.active_tab()
    if index is None:
        return active
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(BrowserState.tabs):
        raise ValueError(f"tab index {index!r} out of range (0..{len(BrowserState.tabs) - 1})")
    chosen = BrowserState.tabs[index]
    # An index is not the explicit request tab_select is: without this, tab= ran scripts in,
    # read and captured a tab a person opened, which active_tab() refuses.
    if not BrowserState.acts_on(chosen):
        raise TabNotUsable(BrowserState.not_ours_note(index, chosen))
    return chosen


def transport_lost(text: str) -> bool:
    """Recognize CDP transport failures, not ordinary page JavaScript errors."""
    message = text.lower()
    return any(marker in message for marker in (
        "no close frame received", "connectionclosed", "websocket is closed",
        "websocket connection is closed", "session with given id not found",
        "cdp session lost", "cdp websocket lost", "-32001",
    ))


class PageReadError(RuntimeError):
    """The page's URL or title could not be read. Blank would claim that it has none."""


async def _read_page_string(tab: Tab, expression: str, what: str, strict: bool) -> str:
    try:
        result = await tab.evaluate(expression, return_by_value=True)
        # nodriver hands back a raw RemoteObject when the value is falsy —
        # unwrap so a blank result never becomes the wrapper's repr string.
        result = result.value if hasattr(result, "value") else result
    except Exception as exc:
        # A lost connection is never "no URL yet", even for a caller who is polling:
        # it would otherwise wait out its whole timeout against a dead browser.
        if transport_lost(str(exc)):
            raise
        if strict:
            raise PageReadError(f"could not read the page {what}: {exc}") from exc
        return ""
    return str(result) if result else ""


async def get_url(tab: Tab, strict: bool = False) -> str:
    """The page URL via evaluate — nodriver doesn't expose a direct property.

    strict=False returns "" when the read fails, for loops polling through a navigation
    where that is expected. Anything that REPORTS the URL passes strict=True.
    """
    return await _read_page_string(tab, "window.location.href", "URL", strict)


async def get_title(tab: Tab, strict: bool = False) -> str:
    """The page title. Blank is a real answer here: many pages have no title."""
    return await _read_page_string(tab, "document.title", "title", strict)


def ts_filename(prefix: str, ext: str) -> str:
    return f"{prefix}-{int(time.time() * 1000)}.{ext}"


def confined_output_path(root: Path, filename: str, make_parents: bool = False) -> Path:
    """Resolve an output filename without letting it escape its managed root.

    make_parents=True is for a tool that is about to write the file: a filename with a subfolder
    (`sub/x.png`) then gets that subfolder, made inside the root only, one level at a time at
    mode 700. A level that is a link is refused (never followed, even a link that points back
    inside the root), as is one that exists and is not a folder. Without it nothing is created.
    """
    base = root.resolve()
    target = (root / filename).resolve()
    if target == base or base not in target.parents:
        raise ValueError(f"output path must stay inside {base}: {filename!r}")
    if make_parents:
        # Walk the name as given (resolve() above has already followed any link): a link at a
        # level is refused, and a missing level is made with mode 700.
        current = base
        for part in Path(filename).parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise ValueError(f"output folder {part!r} in {filename!r} is a link; links are not followed")
            if current.exists():
                if not current.is_dir():
                    raise ValueError(f"{part!r} in {filename!r} exists and is not a folder")
                continue
            current.mkdir(mode=0o700)
            with contextlib.suppress(OSError):
                os.chmod(current, 0o700)
    return target


def data_url_fragment_note(url: Any) -> str:
    """One warning line for a data: URL that holds a raw "#", else "".

    The URL is opened as given. Chrome ends a data: document at the first "#" and reads the rest as
    the fragment, so `<style>a{color:#000}</style>` is cut at "#000". The note says how much of the
    URL that is and what to write. Nothing is changed in the URL: a "#" may be meant as a fragment.
    """
    if not isinstance(url, str):
        return ""
    text = url.lstrip()
    if text[:5].lower() != "data:":
        return ""
    cut = text.find("#")
    if cut < 0:
        return ""
    after = len(text) - cut - 1
    return (f"WARNING: this data: URL holds a raw '#' at character {cut}. Chrome ends the document there "
            f"and reads the {after} character(s) after it as the URL fragment, so they are not part of "
            "the page. If the '#' belongs to the content (a color such as #000, an id), write it as %23 "
            "and open the URL again. The URL was opened as given.")


def ok(text: str) -> str:
    """Success response — FastMCP auto-wraps as TextContent."""
    return text


def err(text: str) -> str:
    """Error response with recovery guidance on the first transport failure."""
    if transport_lost(text) and "browser_recover()" not in text:
        text += (" — CDP transport lost. Call browser_recover() then browser_launch(); "
                 "persistent profiles and logins are preserved. The action outcome is unknown; "
                 "do not blindly retry side effects.")
    return f"Error: {text}"


def parse_json(value: Any, default: Any = None) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return default
    return default
