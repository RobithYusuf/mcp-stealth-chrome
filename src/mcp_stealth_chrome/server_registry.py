"""Read-only inventory of MCP servers and the browsers they hold.

Records are advisory, private files. Every reader validates both server and browser
process identity before describing a row as live; an unreadable identity is unknown.
Stdio intentionally ignores SIGTERM, so its record remains until process exit and is
then shown stale by readers; SIGKILL has the same stale-record behavior.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import quit_watch
from . import _quit_watcher as _watcher
from . import state as _state
from .helpers import write_private

ENV_SWITCH = "MCP_STEALTH_SERVER_REGISTRY"
ENV_START = "MCP_STEALTH_SERVER_START"
INTERVAL = 30.0
_MIN_REFRESH = 0.5
_NAME = re.compile(r"^(?P<pid>[0-9]+)-(?P<start>[^/]+)\.json$")

_lock = threading.RLock()
_root: Optional[Path] = None
_path: Optional[Path] = None
_record: Optional[dict] = None
_timer: Optional[threading.Timer] = None
_provider: Optional[Callable[[], list[dict]]] = None
_refresh_event = threading.Event()
_worker: Optional[threading.Thread] = None
_last_refresh = 0.0


def enabled() -> bool:
    return os.environ.get(ENV_SWITCH, "1").strip().lower() not in {"0", "false", "no", "off"}


def _under_test() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _real_data_root() -> Path:
    return Path(os.path.expanduser("~")) / ".mcp-stealth"


def _write_allowed(root: Path) -> bool:
    # A test must opt into a temporary data folder. This catches accidental writes
    # even when a caller forgot to disable registry in its subprocess environment.
    if _under_test():
        with contextlib.suppress(OSError):
            if root.resolve() == _real_data_root().resolve():
                return False
    return True


def _start_value() -> str:
    value = os.environ.get(ENV_START)
    if value:
        return value
    found = _watcher.process_start(os.getpid())
    return str(found) if found is not None else "unknown"


def _tag(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value))[:160] or "unknown"


def record_path(root: Path, pid: Optional[int] = None, start: Any = None) -> Path:
    pid = os.getpid() if pid is None else int(pid)
    start = _start_value() if start is None else start
    return Path(root) / "servers" / f"{pid}-{_tag(start)}.json"


def _safe_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return "unknown" if "://" in value or "\\x00" in value or "\\n" in value else value


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return _safe_text(value)

def _safe_instance(instance: dict) -> dict:
    allowed = {
        "instance_id", "browser", "profile", "profile_kind", "headless", "privacy",
        "keep_alive", "browser_pid", "browser_start", "tabs", "created_at", "last_active",
        "identity", "proxy",
    }
    return _scrub({k: instance[k] for k in allowed if k in instance})


def _safe_record(record: dict) -> dict:
    allowed = {"pid", "process_start", "version", "transport", "cwd", "client",
               "started_at", "heartbeat_at", "instances"}
    out = _scrub({k: record[k] for k in allowed if k in record})
    out["cwd"] = str(out.get("cwd", ""))[:300]
    out["instances"] = [_safe_instance(row) for row in out.get("instances", []) if isinstance(row, dict)]
    return out


def _write_record(record: dict) -> Optional[str]:
    root, path = _root, _path
    if root is None or path is None:
        return "registry is not started"
    if not _write_allowed(root):
        return "registry writes are refused while pytest uses the real data folder"
    try:
        folder = path.parent
        if folder.exists():
            if folder.is_symlink() or not folder.is_dir():
                return "registry servers folder is not a real directory"
        else:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if folder.is_symlink() or not folder.is_dir():
            return "registry servers folder is not a real directory"
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
        write_private(path, json.dumps(_safe_record(record), sort_keys=True, indent=2) + "\n")
        return None
    except Exception as exc:  # registry must never affect a browser tool
        return f"{type(exc).__name__}: {exc}"


def start(root: Path, *, version: str, transport: str, cwd: Optional[str] = None) -> Optional[str]:
    """Start this server's record and heartbeat. Never raises."""
    global _root, _path, _record, _worker
    if not enabled():
        return "disabled"
    root = Path(root)
    _root, _path = root, record_path(root)
    _record = {
        "pid": os.getpid(), "process_start": _start_value(), "version": str(version),
        "transport": transport, "cwd": (cwd or os.getcwd())[:300], "client": [],
        "started_at": time.time(), "heartbeat_at": time.time(), "instances": [],
    }
    error = _write_record(_record)
    _worker = threading.Thread(target=_refresh_worker, daemon=True, name="registry-refresh")
    _worker.start()
    _schedule()
    return error


def stop() -> None:
    global _timer, _record, _path, _root, _worker
    with _lock:
        if _timer is not None:
            _timer.cancel()
            _timer = None
        _refresh_event.set()
        path, root = _path, _root
        _record = None
        _path = _root = None
    if path is not None and root is not None and _write_allowed(root):
        _unlink_owned_single(path, root)


def _unlink_owned_single(path: Path, root: Path) -> bool:
    """Unlink only our single-link, same-user, exact registry record."""
    try:
        if not _NAME.fullmatch(path.name) or path.parent != Path(root) / "servers":
            return False
        st = path.stat(follow_symlinks=False)
        # Windows has no os.getuid; there the record's own folder is the only check.
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                or (hasattr(os, "getuid") and st.st_uid != os.getuid())):
            return False
        path.unlink()
        return True
    except OSError:
        return False


def _schedule() -> None:
    global _timer
    with _lock:
        if _timer is not None:
            _timer.cancel()
        _timer = threading.Timer(INTERVAL, _heartbeat)
        _timer.daemon = True
        _timer.start()


def _heartbeat() -> None:
    _heartbeat_once()
    _schedule()


def set_provider(provider: Optional[Callable[[], list[dict]]]) -> None:
    global _provider
    _provider = provider


def _refresh_worker() -> None:
    global _last_refresh
    while True:
        _refresh_event.wait()
        _refresh_event.clear()
        delay = _MIN_REFRESH - (time.monotonic() - _last_refresh)
        if delay > 0:
            time.sleep(delay)
        _last_refresh = time.monotonic()
        _heartbeat_once()


def _heartbeat_once() -> None:
    with _lock:
        if _record is None:
            return
        provider = _provider
    instances = None
    if provider is not None:
        with contextlib.suppress(Exception):
            instances = provider()
    with _lock:
        if _record is None:
            return
        if instances is not None:
            _record["instances"] = [_safe_instance(x) for x in instances]
        _record["heartbeat_at"] = time.time()
        _write_record(_record)


def request_refresh() -> None:
    """Signal the registry worker without running provider or I/O on a tool path."""
    if _record is not None:
        _refresh_event.set()


def refresh(instances: Optional[list[dict]] = None) -> Optional[str]:
    with _lock:
        if _record is None:
            return "registry is not started"
        if instances is None and _provider is not None:
            with contextlib.suppress(Exception):
                instances = _provider()
        if instances is not None:
            _record["instances"] = [_safe_instance(x) for x in instances]
        _record["heartbeat_at"] = time.time()
        return _write_record(_record)


def observe_client(name: Any, version: Any, *, session: Any = None) -> None:
    with _lock:
        if _record is None:
            return
        key = str(name or "unknown")[:200]
        clean_version = str(version or "unknown")[:100]
        entry = {"session": id(session) if session is not None else None,
                 "name": "unknown" if "://" in key else key,
                 "version": "unknown" if "://" in clean_version else clean_version}
        clients = _record.setdefault("client", [])
        if not isinstance(clients, list):
            clients = _record["client"] = []
        clients[:] = [row for row in clients
                      if not (isinstance(row, dict) and row.get("session") == entry["session"])]
        clients.append(entry)
        _record["heartbeat_at"] = time.time()
        _write_record(_record)


def _pid_identity(pid: Any, start: Any) -> tuple[str, Optional[str]]:
    if not isinstance(pid, int) or pid <= 0:
        return "unknown", "invalid PID"
    try:
        if not _state._pid_alive(pid):
            return "stale", "server PID is not running"
    except Exception as exc:
        return "unknown", f"server liveness could not be read: {exc}"
    if sys.platform == "win32":
        return "unknown", "process start time is unavailable on Windows"
    current = _watcher.process_start(pid)
    if current is None:
        return "unknown", "process start time could not be read"
    if str(current) != str(start):
        return "stale", "server PID start time changed"
    return "live", None


def validate_server(record: dict) -> tuple[str, Optional[str]]:
    return _pid_identity(record.get("pid"), record.get("process_start"))


def validate_browser(record: dict) -> tuple[str, Optional[str]]:
    pid = record.get("browser_pid")
    if pid is None:
        return "unknown", "browser PID is absent"
    if not isinstance(pid, int) or pid <= 0:
        return "unknown", "invalid browser PID"
    if not _state._pid_alive(pid):
        return "stale", "browser PID is not running"
    if sys.platform == "win32":
        return "unknown", "process start time is unavailable on Windows"
    current = _watcher.process_start(pid)
    if current is None:
        return "unknown", "browser process start time could not be read"
    if str(current) != str(record.get("browser_start")):
        return "stale", "browser PID start time changed"
    return "live", None


def read_records(root: Path) -> list[dict]:
    folder = Path(root) / "servers"
    out = []
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return out
    for path in entries:
        if not path.is_file() or path.is_symlink() or not _NAME.match(path.name):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            data["_path"] = str(path)
            data["_state"], data["_reason"] = validate_server(data)
            for instance in data.get("instances", []):
                if isinstance(instance, dict) and instance.get("browser_pid"):
                    instance["_state"], instance["_reason"] = validate_browser(instance)
            out.append(data)
        except Exception as exc:
            out.append({"_path": str(path), "_state": "unknown", "_reason": f"record unreadable: {exc}"})
    return out


def remove_ended(root: Path) -> list[str]:
    removed = []
    if not enabled() or not _write_allowed(Path(root)):
        return removed
    for record in read_records(Path(root)):
        if record.get("_state") != "stale":
            continue
        path = Path(record.get("_path", ""))
        if _unlink_owned_single(path, Path(root)):
            removed.append(str(path))
    return removed


def registry_state() -> dict:
    if not enabled():
        return {"ok": True, "problem": "disabled"}
    if _record is None:
        return {"ok": False, "problem": "not started"}
    return {"ok": True, "problem": None}


def other_servers(root: Path) -> list[dict]:
    rows = []
    for record in read_records(root):
        if record.get("pid") == os.getpid() and str(record.get("process_start")) == _start_value():
            continue
        if record.get("_state") == "live":
            rows.append({"pid": record.get("pid"), "client": record.get("client", {}),
                         "profiles": [i.get("profile") for i in record.get("instances", [])
                                      if isinstance(i, dict) and i.get("_state") == "live"]})
    return rows


def current_instances() -> list[dict]:
    """Small, secret-free snapshot of every instance in this server."""
    try:
        from . import brave
        from . import keep_alive
        from . import server
        rows = []
        for snap in state_snapshots():
            browser = snap.get("browser")
            pid = getattr(getattr(browser, "_process", None), "pid", None) or getattr(browser, "_process_pid", None)
            start = getattr(browser, quit_watch.START_ATTR, None) if browser is not None else None
            if browser is not None:
                with contextlib.suppress(Exception):
                    from . import server as _server
                    pid = _server._browser_process_pid(browser) or pid
                    start = start or quit_watch.pid_start(browser, pid) if pid else start
            identity_name = None
            proxy = bool(snap.get("proxy"))
            with contextlib.suppress(Exception):
                identity = server._load_identity(snap["instance_id"])
                identity_name = snap["instance_id"] if identity else None
                proxy = bool((identity or {}).get("proxy")) or proxy
            rows.append({"instance_id": snap["instance_id"],
                         "browser": brave.product_of(browser) if browser is not None else None,
                         "profile": str(snap["profile"] or getattr(getattr(browser, "config", None), "user_data_dir", None)) if (snap.get("profile") or getattr(getattr(browser, "config", None), "user_data_dir", None)) else None,
                         "profile_kind": profile_kind(snap.get("profile") or getattr(getattr(browser, "config", None), "user_data_dir", None), _state.data_root()) if (snap.get("profile") or getattr(getattr(browser, "config", None), "user_data_dir", None)) else "temporary",
                         "headless": bool(snap.get("headless")), "privacy": bool(snap.get("privacy")),
                         "keep_alive": bool(getattr(browser, keep_alive.ATTR, False)) if browser is not None else False,
                         "browser_pid": pid if isinstance(pid, int) else None, "browser_start": start,
                         "tabs": len(snap.get("tabs", [])), "created_at": snap.get("created_at"),
                         "last_active": snap.get("last_active"), "identity": identity_name,
                         "proxy": bool(proxy)})
        return rows
    except Exception:
        return []


def state_snapshots() -> list[dict]:
    """Avoid importing BrowserState at module import time."""
    from .state import BrowserState
    out = []
    for key in BrowserState.session_keys():
        if key == "pool":
            continue
        token = BrowserState.in_session(key)
        try:
            for snap in BrowserState.list_snapshots():
                out.append({"instance_id": snap.instance_id, "browser": snap.browser, "profile": snap.profile_dir,
                            "headless": snap.headless, "privacy": snap.privacy, "proxy": snap.proxy,
                            "tabs": snap.tabs, "created_at": snap.created_at, "last_active": snap.last_active})
        finally:
            BrowserState.unbind_session(token)
    return out


def profile_kind(path: Any, root: Path) -> str:
    try:
        p = Path(path).resolve(); r = Path(root).resolve()
        if p == r / "profile": return "main"
        if p == r / "brave-profile": return "brave"
        if p.parent in (r / "profiles", r / "brave-profiles"): return "named"
        if p.parent == r / "privacy-profiles": return "privacy"
        if re.match(r"^(?:brave-)?profile-pid[0-9]+$", p.name): return "fallback"
        return "temporary"
    except Exception:
        return "unknown"

def _identities(root: Path) -> list[dict]:
    folder = Path(root) / "identities"
    rows = []
    try:
        paths = sorted(folder.glob("*.json"))
    except OSError:
        return rows
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            row = {"name": path.stem, "browser": data.get("browser") or "chrome",
                   "proxy": bool(data.get("proxy"))}
            geo = data.get("geo")
            if isinstance(geo, dict):
                row["geo"] = {k: geo.get(k) for k in ("country", "city", "timezone")}
            rows.append(row)
        except Exception:
            rows.append({"name": path.stem, "state": "unknown", "reason": "identity file unreadable"})
    return rows


def inventory(root: Path, *, sizes: bool = False) -> dict:
    """Build the read-only profile/server inventory for the profiles command."""
    from .tools import profiles as profile_tools
    root = Path(root)
    rows = []
    for name, path, kind in profile_tools._read_only_profiles(root):
        row = {"name": name, "profile": str(path), "browser": "brave" if "brave" in name else "chrome",
               "kind": kind, "last_change": path.stat().st_mtime if path.exists() else None}
        if sizes:
            row["size_bytes"] = profile_tools._tree_size(path)
        rows.append(row)
    records = read_records(root)
    by_profile = {}
    for server in records:
        for instance in server.get("instances", []):
            if isinstance(instance, dict) and instance.get("profile"):
                by_profile.setdefault(str(Path(instance["profile"]).resolve()), []).append((server, instance))
    for row in rows:
        holders = by_profile.get(str(Path(row["profile"]).resolve()), [])
        if holders:
            server, inst = holders[0]
            if server.get("_state") == "live" and inst.get("_state") == "live":
                row["state"] = "in_use"
                row["server_pid"] = server.get("pid")
                row["client"] = server.get("client", {})
                row["project"] = Path(server.get("cwd", "")).name
                row["instance"] = inst.get("instance_id")
                row["headless"] = inst.get("headless")
                row["tabs"] = inst.get("tabs")
            else:
                row["state"] = "stale"
                row["reason"] = server.get("_reason") or inst.get("_reason")
                row["server_pid"] = server.get("pid")
                row["client"] = server.get("client", {})
                row["instance"] = inst.get("instance_id")
        else:
            lock, lock_pid = _state.chrome_lock_state(Path(row["profile"]))
            kept = None
            try:
                from . import keep_alive
                verdict = keep_alive.check(row["profile"])
                kept = verdict.get("ok") is True
                if kept:
                    row["kept_pid"] = verdict.get("record", {}).get("pid")
                    row["kept_start"] = verdict.get("record", {}).get("pid_start")
                elif verdict.get("record") is not None and verdict.get("reason"):
                    row["reason"] = verdict.get("reason")
            except Exception as exc:
                row["reason"] = f"keep-alive validation failed: {type(exc).__name__}"
            if kept is True:
                row["state"] = "kept_running"
            elif kept is None:
                row["state"] = "unknown"
            elif lock == "held":
                row["state"], row["server_pid"] = "foreign_chrome", lock_pid
            elif lock == "unknown":
                row["state"], row["reason"] = "unknown", "profile lock could not be read"
            else:
                row["state"] = "not_running"
    row_ids = {r["profile"] for r in rows}
    for server in records:
        for instance in server.get("instances", []):
            if not isinstance(instance, dict) or not instance.get("profile"):
                continue
            profile = str(instance["profile"])
            if str(Path(profile).resolve()) in row_ids:
                continue
            live = server.get("_state") == "live" and instance.get("_state", "unknown") == "live"
            kind = profile_kind(profile, root)
            try:
                if not Path(profile).resolve().is_relative_to(Path(root).resolve()):
                    kind = "external"
            except (OSError, ValueError):
                kind = "unknown"
            rows.append({"profile": profile, "kind": kind,
                         "state": "in_use" if live else "stale",
                         "reason": None if live else server.get("_reason") or instance.get("_reason"),
                         "server_pid": server.get("pid"), "client": server.get("client", {}),
                         "project": Path(server.get("cwd", "")).name[:300],
                         "instance": instance.get("instance_id"), "headless": instance.get("headless"),
                         "tabs": instance.get("tabs")})
    return {"root": str(root), "profiles": rows,
            "servers": [{k: v for k, v in s.items() if not k.startswith("_")} for s in records],
            "identities": _identities(root)}


