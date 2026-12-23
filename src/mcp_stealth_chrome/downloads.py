"""Browser download tracking and confined storage for server-started browsers."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import stat
import threading
import time
from pathlib import Path
from typing import Any, Optional

from nodriver.cdp import browser as cdp_browser

from .helpers import mask_url
from .state import BrowserState, data_root
from . import _quit_watcher

_MAX_DEFAULT = 1 * 1024 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")
_GUID_NAME = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$")
_SERVER_DIR = re.compile(r"^(\d+)-([0-9a-f]{10})$")
_PROTECTED_UNDER_TEST = Path(os.path.expanduser("~")) / ".mcp-stealth"


def _max_bytes() -> int:
    try:
        return max(1, int(os.environ.get("MCP_STEALTH_DOWNLOAD_MAX_BYTES", str(_MAX_DEFAULT))))
    except ValueError:
        return _MAX_DEFAULT


def _session_key() -> str:
    return BrowserState.session_key()


def _ws_url(browser: Any) -> str:
    return str(getattr(browser, "websocket_url", "") or id(browser))


def _sanitize(name: str) -> str:
    # Both separators are hostile even on POSIX because a suggestion can come from a
    # Windows server. Keep the visible name, but never permit a path component or control byte.
    name = str(name or "download").replace("/", "_").replace("\\", "_")
    name = "".join(ch for ch in name if ord(ch) >= 32 and ch != "\x7f")
    name = _SAFE_NAME.sub("_", name).strip(" .")
    return (name or "download")[:240]


def _managed_root(instance_id: str) -> Path:
    data = data_root()
    if os.environ.get("PYTEST_CURRENT_TEST") and os.path.realpath(data) == os.path.realpath(_PROTECTED_UNDER_TEST):
        raise RuntimeError("refused the person's own data folder under a test")
    downloads = data / "downloads"
    for path in (data, downloads):
        if path.is_symlink():
            raise RuntimeError(f"refused symlinked download root: {path}")
    root = downloads / _sanitize(instance_id)
    if root.is_symlink():
        raise RuntimeError(f"refused symlinked download instance: {root}")
    return root


def _prepare_root(instance_id: str) -> Path:
    root = _managed_root(instance_id)
    data = root.parents[1]
    downloads = root.parent
    for path in (data, downloads, root):
        if path.exists() and (path.is_symlink() or not path.is_dir()):
            raise RuntimeError(f"refused unsafe download folder: {path}")
        path.mkdir(exist_ok=True)
    os.chmod(root, 0o700)
    return root


def _server_tag() -> str:
    start = _quit_watcher.process_start(os.getpid())
    return f"{os.getpid()}-{_quit_watcher.generation(start)}"


def _prepare_staging() -> Path:
    data = data_root()
    if data.is_symlink() or (data.exists() and not data.is_dir()):
        raise RuntimeError(f"refused unsafe download data folder: {data}")
    data.mkdir(parents=True, exist_ok=True)
    downloads = data / "downloads"
    if downloads.is_symlink() or (downloads.exists() and not downloads.is_dir()):
        raise RuntimeError(f"refused unsafe download root: {downloads}")
    downloads.mkdir(exist_ok=True)
    staging = downloads / ".staging"
    if staging.is_symlink() or (staging.exists() and not staging.is_dir()):
        raise RuntimeError(f"refused unsafe staging folder: {staging}")
    staging.mkdir(exist_ok=True)
    folder = staging / _server_tag()
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise RuntimeError(f"refused unsafe staging server folder: {folder}")
    folder.mkdir(exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def _cleanup_staging(parent: Path) -> None:
    if parent.is_symlink() or not parent.is_dir():
        return
    for entry in parent.iterdir():
        match = _SERVER_DIR.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir():
            continue
        pid, token = int(match.group(1)), match.group(2)
        command = _quit_watcher.process_command(pid)
        if command is None:
            gone = True
        elif command == "":
            gone = False
        else:
            start = _quit_watcher.process_start(pid)
            gone = start is not None and _quit_watcher.generation(start) != token
        if gone:
            with contextlib.suppress(OSError):
                for child in entry.iterdir():
                    if child.is_file() and not child.is_symlink():
                        child.unlink()
                entry.rmdir()


def _unique_publish(source: Path, root: Path, suggested: str) -> Path:
    name = _sanitize(suggested)
    stem, suffix = os.path.splitext(name)
    for i in range(10000):
        candidate = root / (name if i == 0 else f"{stem} ({i + 1}){suffix}")
        fd = -1
        try:
            fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            source_stat = os.fstat(fd)
            if not stat.S_ISREG(source_stat.st_mode):
                raise OSError("Chrome's completed download is not a regular file")
            supports_nofollow = getattr(os, "O_NOFOLLOW", 0)
            supports_link_nofollow = os.link in getattr(os, "supports_follow_symlinks", set())
            if not supports_nofollow and not supports_link_nofollow:
                # The opened descriptor and post-link inode/device check are the safe fallback.
                # Refuse only when neither primitive exists at all.
                if not hasattr(os, "link"):
                    raise OSError("platform cannot safely publish without hard-link support")
            if supports_link_nofollow:
                os.link(source, candidate, follow_symlinks=False)
            else:
                os.link(source, candidate)
            dest_stat = os.lstat(candidate)
            if (not stat.S_ISREG(dest_stat.st_mode) or dest_stat.st_ino != source_stat.st_ino
                    or dest_stat.st_dev != source_stat.st_dev):
                with contextlib.suppress(OSError):
                    candidate.unlink()
                raise OSError("published file changed during safe publication")
            # The two names are one inode, checked above. On Windows os.fchmod (3.13 and later)
            # needs a handle opened for writing and this one is read-only (WinError 5), and the
            # mode there is only the read-only flag: close first, then clear it by name.
            if os.name == "nt":
                os.close(fd)
                fd = -1
                os.chmod(candidate, stat.S_IREAD | stat.S_IWRITE)
            else:
                os.fchmod(fd, 0o600)
                # Windows refuses to remove a file that is still open; close before the unlink.
                os.close(fd)
                fd = -1
            os.unlink(source)
            return candidate
        except FileExistsError:
            continue
        finally:
            if fd >= 0:
                os.close(fd)
    raise FileExistsError("could not choose a non-overwriting download filename")


class _Manager:
    def __init__(self, browser: Any, instance_id: str, headless: bool, throwaway: bool = False):
        self.browser = browser
        self.instance_id = instance_id
        # Files go into this server's own folder: without a window there is no other, and a profile that is
        # thrown away has none of the person's settings, so its files landed in their Downloads.
        self.managed = headless or throwaway
        self.root = None
        self.staging: Optional[Path] = None
        self.records: list[dict[str, Any]] = []
        self.handlers: list[tuple[Any, Any]] = []
        self.lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self.reason_by_guid: dict[str, str] = {}

    async def start(self) -> str:
        if (os.environ.get("PYTEST_CURRENT_TEST") and
                os.path.realpath(data_root()) == os.path.realpath(_PROTECTED_UNDER_TEST)):
            raise RuntimeError("refused the person's own data folder under a test")
        conn = getattr(self.browser, "connection", None) or self.browser
        async def on_begin(event: Any) -> None:
            record = {
                "guid": str(event.guid), "filename": str(event.suggested_filename),
                "url": mask_url(str(event.url)), "mime": None, "bytes": 0,
                "total": None, "state": "inProgress", "path": None,
                "started_at": time.time(), "reported": False,
            }
            if self.managed:
                try:
                    self.root = _prepare_root(self.instance_id)
                except Exception as exc:
                    record["state"] = "canceled"
                    self.reason_by_guid[record["guid"]] = f"could not prepare download folder: {exc}"
            async with self.lock:
                self.records.append(record)
                self.changed.set()
                self.changed = asyncio.Event()

        async def on_progress(event: Any) -> None:
            async with self.lock:
                record = next((r for r in self.records if r["guid"] == str(event.guid)), None)
                if record is None:
                    return
                record["bytes"] = int(event.received_bytes)
                record["total"] = int(event.total_bytes) if event.total_bytes else None
                if record["bytes"] > _max_bytes() or (record["total"] or 0) > _max_bytes():
                    self.reason_by_guid[record["guid"]] = (
                        f"download exceeded the {_max_bytes()} byte size cap")
                    record["cap_hit"] = True
                    record["state"] = "canceled"
                    with contextlib.suppress(Exception):
                        await conn.send(cdp_browser.cancel_download(record["guid"]))
                elif record.get("cap_hit"):
                    record["state"] = "canceled"
                else:
                    record["state"] = str(event.state)
                self.changed.set()
                self.changed = asyncio.Event()
                if record["state"] == "completed":
                    raw = Path(str(event.file_path or "")) if event.file_path else None
                    if self.managed and raw is not None and not record.get("cap_hit"):
                        try:
                            root = self.root or _prepare_root(self.instance_id)
                            self.root = root
                            if self.staging is None:
                                raise RuntimeError("download staging folder was not initialized")
                            raw.lstat()
                            raw.resolve().relative_to(self.staging.resolve())
                            record["path"] = str(_unique_publish(raw, root, record["filename"]))
                        except Exception as exc:
                            record["state"] = "canceled"
                            self.reason_by_guid[record["guid"]] = f"could not safely publish the file: {exc}"
                    elif raw is not None and not record.get("cap_hit"):
                        record["path"] = str(raw)
                    elif raw is not None and record.get("cap_hit"):
                        with contextlib.suppress(OSError):
                            raw.unlink()
                    if record["path"]:
                        with contextlib.suppress(Exception):
                            record["sha256"] = await asyncio.to_thread(_sha256, Path(record["path"]))
                if record["state"] in ("completed", "canceled"):
                    self.changed.set()
                    self.changed = asyncio.Event()

        self.handlers = [(cdp_browser.DownloadWillBegin, on_begin),
                         (cdp_browser.DownloadProgress, on_progress)]
        for event_type, handler in self.handlers:
            conn.add_handler(event_type, handler)
        behavior = "allowAndName" if self.managed else "default"
        params = {"behavior": behavior, "events_enabled": True}
        if self.managed:
            staging = _prepare_staging()
            _cleanup_staging(staging.parent)
            self.staging = staging
            params["download_path"] = str(staging)
        await conn.send(cdp_browser.set_download_behavior(**params))
        return (f" [downloads: tracked; files are saved under "
                f"{data_root() / 'downloads' / _sanitize(self.instance_id)}]" if self.managed
                else " [downloads: tracked; Chrome's existing download folder unchanged]")

    def close(self) -> None:
        conn = getattr(self.browser, "connection", None) or self.browser
        for event_type, handler in self.handlers:
            with contextlib.suppress(Exception):
                conn.handlers[event_type].remove(handler)
        self.handlers.clear()


_MANAGERS: dict[str, _Manager] = {}
_LOCK = threading.Lock()


def _manager(browser: Any) -> Optional[_Manager]:
    with _LOCK:
        return _MANAGERS.get(_ws_url(browser)) if browser is not None else None

def tracking_active(browser: Any = None) -> bool:
    return _manager(browser if browser is not None else BrowserState.browser) is not None


async def attach(browser: Any, instance_id: str, headless: bool, throwaway: bool = False) -> str:
    key = _ws_url(browser)
    with _LOCK:
        old = _MANAGERS.get(key)
        if old is not None:
            return ""
        manager = _Manager(browser, instance_id, headless, throwaway)
        _MANAGERS[key] = manager
    try:
        return await manager.start()
    except Exception:
        with _LOCK:
            _MANAGERS.pop(key, None)
        manager.close()
        return " [downloads: tracking unavailable; Chrome's download behavior was left unchanged]"


async def stop_for(browser: Any, reason: str = "browser closed") -> None:
    if browser is None:
        return
    key = _ws_url(browser)
    with _LOCK:
        manager = _MANAGERS.pop(key, None)
    if manager is not None:
        manager.close()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _public(record: dict[str, Any], manager: Optional[_Manager] = None) -> dict[str, Any]:
    reason = manager.reason_by_guid.get(record["guid"]) if manager is not None else None
    out = {"filename": record["filename"], "path": record.get("path"),
           "bytes": record.get("bytes", 0), "sha256": record.get("sha256"),
           "state": record.get("state"), "url": record.get("url"),
           "total": record.get("total"), "mime": record.get("mime")}
    if reason:
        out["reason"] = reason
    return out


async def wait(timeout: float) -> tuple[Optional[dict], bool]:
    manager = _manager(BrowserState.browser)
    if manager is None:
        return None, False
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        async with manager.lock:
            record = next((r for r in manager.records if not r["reported"]), None)
            if record is not None and record["state"] in ("completed", "canceled"):
                record["reported"] = True
                return _public(record, manager), True
            event = manager.changed
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, False
        try:
            await asyncio.wait_for(event.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            return None, False


def list_downloads() -> list[dict]:
    manager = _manager(BrowserState.browser)
    if manager is None:
        return []
    return [_public(record, manager) for record in manager.records]


def arm() -> tuple[Optional[_Manager], int]:
    manager = _manager(BrowserState.browser)
    return manager, len(manager.records) if manager else 0


async def begun(manager: Optional[_Manager], start: int, timeout: float = 1.0) -> Optional[dict]:
    """The download that began after arm(), whatever its state, or None when none began within the timeout."""
    if manager is None:
        return None
    deadline = time.monotonic() + timeout
    while len(manager.records) <= start:
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.05)
    return _public(manager.records[start], manager)


async def wait_armed(manager: Optional[_Manager], start: int, timeout: float) -> Optional[dict]:
    if manager is None:
        return None
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        async with manager.lock:
            if len(manager.records) > start:
                record = manager.records[start]
                if record["state"] in ("completed", "canceled"):
                    record["reported"] = True
                    return _public(record, manager)
            event = manager.changed
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            await asyncio.wait_for(event.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            return None


def result_for(record: Optional[dict], timeout: float) -> str:
    if record is None:
        return f"no download began within {timeout:g}s; one may still start"
    return json.dumps(record, indent=2, sort_keys=True)
