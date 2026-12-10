"""The `extensions` setting: unpacked extension folders the person lists, loaded into every
browser this server starts (browser_launch, spawn_browser), never into one it attaches to.

Only the person sets the list (the settings file, `mcp-stealth-chrome settings`, or the
environment): no tool writes it, so a page that steers the agent cannot add a folder.
`--load-extension` in extra_args is refused for that reason, and Google Chrome 158 ignores
it anyway ("--load-extension is not allowed in Google Chrome"); Brave 158 still honours it.

Loading goes over CDP, `Extensions.loadUnpacked`, which nodriver's docstring says needs
--remote-debugging-pipe and --enable-unsafe-extension-debugging. Measured on Chrome 158.0.8127
and Brave 158.1.100 (10 Dec 2026): over the ordinary websocket and with neither flag it returns
the extension's id and its service worker runs. A Chrome that stops allowing it answers with an
error, and the launch result says which folders were NOT loaded and why.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any, Optional

from . import settings, state

MANIFEST_LIMIT = 1 << 20  # bytes of manifest.json read for the extension's name
LOAD_TIMEOUT = 15.0       # seconds for one Extensions.loadUnpacked


def _connection(browser: Any) -> Any:
    # Up to nodriver 0.48 the socket is browser.connection; from 0.50 the Browser is the Connection.
    connection = getattr(browser, "connection", None)
    return browser if connection is None else connection


def _label(folder: Path) -> str:
    """The manifest's name, or the folder's when it is missing, localized (__MSG_) or unreadable."""
    try:
        with open(folder / "manifest.json", "rb") as handle:
            data = json.loads(handle.read(MANIFEST_LIMIT).decode("utf-8-sig"))
        name = data.get("name") if isinstance(data, dict) else None
        if isinstance(name, str) and name.strip() and not name.startswith("__MSG_"):
            return name.strip()[:80]
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return folder.name


def _data_roots() -> list[Path]:
    """The server's data folder, where tools write (screenshots, exports, storage states, assets,
    profiles), read at call time and as imported; resolved."""
    roots = []
    for root in (state.data_root(), state.DATA_ROOT):
        with contextlib.suppress(OSError, RuntimeError):
            resolved = Path(root).expanduser().resolve()
            if resolved not in roots:
                roots.append(resolved)
    return roots


def _inside_data_folder(path: Path) -> bool:
    """By name and by identity: APFS is case-insensitive, so /x/DATA/exports is /x/Data/exports
    while their names differ (OMP review round 2). A folder is inside when it or a folder above
    it is the data folder itself (same device and inode)."""
    roots = _data_roots()
    if any(path == root or root in path.parents for root in roots):
        return True
    root_stats = []
    for root in roots:
        with contextlib.suppress(OSError):
            root_stats.append(os.stat(root))
    for folder in (path, *path.parents):
        with contextlib.suppress(OSError):
            here = os.stat(folder)
            if any(os.path.samestat(here, root) for root in root_stats):
                return True
    return False


def _is_a_data_root(folder: Path) -> bool:
    """The data folder itself, by name or by identity (a case or NFC/NFD variant of its name)."""
    roots = _data_roots()
    if folder in roots:
        return True
    try:
        here = os.stat(folder)
    except OSError:
        return False
    for root in roots:
        with contextlib.suppress(OSError):
            if os.path.samestat(here, os.stat(root)):
                return True
    return False


def _settings_file_writable_by_tools() -> Optional[Path]:
    """The settings file, when it sits in a folder output tools write to (inside the data folder,
    below its top level): a page could then have a tool replace it and list its own folder. The
    default file, directly in the data folder, is out of every output tool's reach."""
    with contextlib.suppress(OSError, RuntimeError):
        target = settings.path().expanduser().resolve()
        if _inside_data_folder(target) and not _is_a_data_root(target.parent):
            return target
    return None


def _problem(folder: Path) -> tuple[Optional[Path], str]:
    """(the folder resolved, "") when it can be offered to Chrome, else (None, why not)."""
    try:
        real = folder.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, "not found"
    if _inside_data_folder(real):
        # Tools write here (screenshot, save_pdf, cookie_export, ...) at a caller's filename, so a
        # page steering the agent could replace the manifest or a script before the next launch.
        return None, ("inside the server's data folder, where tools write files; "
                      "move it elsewhere")
    if not real.is_dir():
        return None, "not a folder"
    if not (real / "manifest.json").is_file():
        return None, "no manifest.json in it"
    return real, ""


async def load(browser: Any, folders: Optional[tuple] = None) -> str:
    """Load the setting's folders into a browser this server just started. Returns a note for the
    launch result ("" when the setting is empty); never raises."""
    if folders is None:
        chosen = settings.resolve("extensions")
        folders = tuple(chosen["value"] or ())
        exposed = _settings_file_writable_by_tools() if chosen["source"] == "file" else None
        if folders and exposed is not None:
            return (f" [extensions from your settings: NOT loaded: the settings file {exposed} is in a folder "
                    f"tools write to, so the list in it cannot be trusted; keep it at "
                    f"{state.data_root() / 'settings.json'} or set MCP_STEALTH_EXTENSIONS]")
    if not folders:
        return ""
    from nodriver import cdp
    loaded, failed = [], []
    for raw in folders:
        folder = Path(raw)
        real, why = _problem(folder)
        if real is None:
            failed.append(f"{raw} ({why})")
            continue
        try:
            ext_id = await asyncio.wait_for(
                _connection(browser).send(cdp.extensions.load_unpacked(str(real))), timeout=LOAD_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            failed.append(f"{raw} (Chrome did not answer within {LOAD_TIMEOUT:g}s)")
        except Exception as exc:  # Chrome's refusal: a bad manifest, a policy, a version without it
            failed.append(f"{raw} ({str(exc).strip() or type(exc).__name__})")
        else:
            loaded.append(f"{_label(real)} ({ext_id})")
    parts = []
    if loaded:
        parts.append("loaded " + ", ".join(loaded))
    if failed:
        parts.append("NOT loaded: " + "; ".join(failed))
    return f" [extensions from your settings: {'; '.join(parts)}]"


def not_reloaded_note() -> str:
    """For a browser that was already running (reused or reattached): the setting is applied only
    when this server starts a browser, so say so instead of nothing."""
    try:
        listed = tuple(settings.get("extensions") or ())
    except Exception:
        listed = ()
    if not listed:
        return ""
    return (" [extensions from your settings: not loaded again, since this browser was already running "
            "and keeps the ones it started with; close it and launch again to load the current list]")

