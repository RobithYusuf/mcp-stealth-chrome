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

_MAX_DEFAULT = 1 * 1024 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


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
    root = data_root() / "downloads" / _sanitize(instance_id)
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def _unique_publish(source: Path, root: Path, suggested: str) -> Path:
    name = _sanitize(suggested)
    stem, suffix = os.path.splitext(name)
    for i in range(10000):
        candidate = root / (name if i == 0 else f"{stem} ({i + 1}){suffix}")
        try:
            source_stat = source.stat()
            if not stat.S_ISREG(source_stat.st_mode):
                raise OSError("Chrome's completed download is not a regular file")
            # link() fails atomically when the destination exists and does not follow a
            # destination symlink. This preserves the no-overwrite invariant.
            os.link(source, candidate, follow_symlinks=False)
            with contextlib.suppress(OSError):
                os.chmod(candidate, 0o600)
            source.unlink()
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError("could not choose a non-overwriting download filename")


class _Manager:
    def __init__(self, browser: Any, instance_id: str, headless: bool):
        self.browser = browser
        self.instance_id = instance_id
        self.headless = headless
        self.root = _managed_root(instance_id) if headless else None
        self.records: list[dict[str, Any]] = []
        self.handlers: list[tuple[Any, Any]] = []
        self.lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self.reason_by_guid: dict[str, str] = {}

    async def start(self) -> str:
        conn = getattr(self.browser, "connection", None) or self.browser
        async def on_begin(event: Any) -> None:
            record = {
                "guid": str(event.guid), "filename": str(event.suggested_filename),
                "url": mask_url(str(event.url)), "mime": None, "bytes": 0,
                "total": None, "state": "inProgress", "path": None,
                "started_at": time.time(), "reported": False,
            }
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
                        f"download exceeded the { _max_bytes() } byte size cap")
                    with contextlib.suppress(Exception):
                        await conn.send(cdp_browser.cancel_download(record["guid"]))
                record["state"] = str(event.state)
                if record["state"] == "completed":
                    raw = Path(str(event.file_path or "")) if event.file_path else None
                    if self.root is not None and raw is not None:
                        try:
                            raw.resolve().relative_to(self.root.resolve())
                            record["path"] = str(_unique_publish(raw, self.root, record["filename"]))
                        except Exception as exc:
                            record["state"] = "canceled"
                            self.reason_by_guid[record["guid"]] = f"could not safely publish the file: {exc}"
                    elif raw is not None:
                        record["path"] = str(raw)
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
        behavior = "allowAndName" if self.headless else "default"
        params = {"behavior": behavior, "events_enabled": True}
        if self.headless:
            params["download_path"] = str(self.root)
        await conn.send(cdp_browser.set_download_behavior(**params))
        return (f" [downloads: tracked; files under {self.root}]" if self.headless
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


async def attach(browser: Any, instance_id: str, headless: bool) -> str:
    key = _ws_url(browser)
    with _LOCK:
        old = _MANAGERS.get(key)
        if old is not None:
            return ""
        manager = _Manager(browser, instance_id, headless)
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
            if record is not None:
                # Wait for terminal state, unless Chrome already canceled it.
                if record["state"] in ("completed", "canceled"):
                    record["reported"] = True
                    return _public(record, manager), True
                # A begin event proves a download started; return without hiding a slow transfer.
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
                    return _public(record)
                # A begin event proves a download started; return after it, as wait_for_download
                # must not hide a slow transfer behind its timeout.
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
