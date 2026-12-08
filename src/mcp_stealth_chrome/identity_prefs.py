"""The profile settings an identity needs written before Chrome starts, and putting them back.

Two fields of an identity cannot be set over CDP without a page being able to tell:
- The language. An Accept-Language override reaches the page but not its workers, measured on
  Chrome 158 (page de-DE, dedicated worker en-US). Chrome's own language setting
  (intl.accept_languages, intl.selected_languages) gives every context the same list.
- WebRTC. --force-webrtc-ip-handling-policy changed no ICE candidate a page saw; the preference
  webrtc.ip_handling_policy did.

They are written into the sub-profile's Preferences, and each value they replaced is kept in a
marker beside it. A later launch that no longer asks for one puts the old value back, unless
something else changed it since (the person in Chrome's settings): then it is left alone.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

from . import brave as brave_mode
from .identity import navigator_languages

MARKER = ".mcp-stealth-identity.json"
_ABSENT = {"absent": True}  # how the marker records a setting that was not in the file


def wanted(fingerprint: dict[str, str]) -> dict[str, Any]:
    """Dotted Preferences key -> value for this identity."""
    out: dict[str, Any] = {}
    tags = navigator_languages(fingerprint.get("accept_language") or "")
    if tags:
        out["intl.accept_languages"] = ",".join(tags)
        out["intl.selected_languages"] = ",".join(tags)
    if fingerprint.get("webrtc"):
        out["webrtc.ip_handling_policy"] = fingerprint["webrtc"]
    if fingerprint.get("dnt") in ("1", "0"):
        out["enable_do_not_track"] = fingerprint["dnt"] == "1"
    return out


def note(fingerprint: dict[str, str]) -> str:
    parts = []
    tags = navigator_languages(fingerprint.get("accept_language") or "")
    if tags:
        parts.append(f"language {','.join(tags)}")
    if fingerprint.get("webrtc"):
        parts.append(f"webrtc {fingerprint['webrtc']}")
    if fingerprint.get("dnt") in ("1", "0"):
        parts.append(f"Do Not Track {'on' if fingerprint['dnt'] == '1' else 'off'}")
    return f" [written to the profile: {'; '.join(parts)}]" if parts else ""


def _marker_path(user_data_dir: Path, browser_args: list) -> Path:
    return Path(user_data_dir) / brave_mode.subprofile(browser_args) / MARKER


def _read_marker(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError(f"{path} is a link, so it was not read")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("before"), dict) \
            or not isinstance(data.get("written"), dict):
        raise ValueError(f"{path} is not a record this server wrote")
    return data


def needs_write(user_data_dir: Path, browser_args: list, fingerprint: dict[str, str]) -> bool:
    """True when this launch writes or restores something, so its checks must run first."""
    return bool(wanted(fingerprint)) or _marker_path(user_data_dir, browser_args).exists()


def check(user_data_dir: Path, browser_args: list) -> None:
    """Every check apply() makes before writing, writing nothing. Raises."""
    brave_mode.check_preferences(user_data_dir, browser_args)
    _read_marker(_marker_path(user_data_dir, browser_args))


def _get(data: dict, dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return _ABSENT
        node = node[part]
    return node


def _set(data: dict, dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = node[part] = {}
        node = child
    if value == _ABSENT:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value


def apply(user_data_dir: Path, browser_args: list, fingerprint: dict[str, str]) -> Optional[str]:
    """Write this identity's settings and put back the ones a previous identity wrote and this one
    does not ask for. Returns a note on what was put back, or None. Raises before writing anything
    when a check fails."""
    prefs, data = brave_mode.check_preferences(user_data_dir, browser_args)
    marker = _marker_path(user_data_dir, browser_args)
    record = _read_marker(marker) or {"before": {}, "written": {}}
    want = wanted(fingerprint)
    restored, kept = [], []
    for key in sorted(set(want) | set(record["written"])):
        current = _get(data, key)
        if key in want:
            if key not in record["before"]:
                record["before"][key] = current
            _set(data, key, want[key])
            record["written"][key] = want[key]
            continue
        if current == record["written"][key]:
            _set(data, key, record["before"].get(key, _ABSENT))
            restored.append(key)
        else:
            kept.append(key)  # changed since by someone else: theirs now
        record["before"].pop(key, None)
        record["written"].pop(key, None)
    prefs.parent.mkdir(parents=True, exist_ok=True)
    _write_whole(prefs, data)
    if record["written"]:
        _write_whole(marker, record)
    else:
        with contextlib.suppress(FileNotFoundError):
            marker.unlink()
    parts = []
    if restored:
        parts.append(f"put back the profile's own {', '.join(sorted({k.split('.')[0] for k in restored}))} "
                     f"setting, which an earlier identity had replaced")
    if kept:
        parts.append(f"left {', '.join(kept)} as it is now: it was changed after an earlier "
                     f"identity wrote it")
    return "; ".join(parts) or None


def _write_whole(path: Path, data: dict) -> None:
    handle, temp = tempfile.mkstemp(prefix=f".{path.name}-", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
