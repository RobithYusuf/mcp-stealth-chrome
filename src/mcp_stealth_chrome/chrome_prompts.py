"""Profile preferences that suppress Chrome's own sign-in and password prompts.

Chromium names:
* ``credentials_enable_service`` and ``profile.password_manager_enabled`` are from
  ``components/password_manager/core/common/password_manager_pref_names.cc``:
  https://chromium.googlesource.com/chromium/src/+/main/components/password_manager/core/common/password_manager_pref_names.cc
* ``signin.interception_enabled`` is ``prefs::kSigninInterceptionEnabled`` in
  ``chrome/common/pref_names.h``:
  https://chromium.googlesource.com/chromium/src/+/main/chrome/common/pref_names.h

The values are written only to profiles selected by this server. A marker records
what was changed so enabling prompts again restores only values still owned by us.
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from . import brave as brave_mode, state
from .dotted_prefs import ABSENT as _ABSENT, BLOCKED as _BLOCKED, get_path as _get, set_path as _set, mac_keys

MARKER = ".mcp-stealth-chrome-prompts.json"
ATTR = "_mcp_chrome_prompts"
PREFERENCES = {
    "credentials_enable_service": False,
    "profile.password_manager_enabled": False,
    "signin.interception_enabled": False,
}
# Only in a profile that is thrown away after the browser closes. After a login with a password from a known leak,
# Chrome opens its "Change your password" window, and while that is up no click or key reaches the page, headless
# too, with nothing on the page to show for it. In a profile that is kept, that warning is for the person.
THROWAWAY_PREFERENCES = {"profile.password_manager_leak_detection": False}


@dataclass
class Outcome:
    enabled: bool
    mode: str = ""
    written: dict = field(default_factory=dict)
    not_written: list = field(default_factory=list)
    restored: list = field(default_factory=list)
    left: list = field(default_factory=list)
    changed_since: list = field(default_factory=list)
    why: str = ""
    applied: bool = False

    def summary(self) -> dict:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "applied": self.applied,
            "why": self.why,
            "written": self.written,
            "not_written": [f"{what}: {reason}" for what, reason in self.not_written],
            "restored": self.restored,
            "changed_since_last_launch": self.changed_since,
            "left_as_found": self.left,
        }

    def note(self) -> str:
        if self.mode in ("skipped", "busy"):
            why = self.why or (self.not_written[0][1] if self.not_written else "not applied")
            return f" [chrome_prompts not applied: {why}]"
        if self.enabled:
            changed = sum(len(keys) for keys in self.written.values())
            text = f" [chrome_prompts off: set {changed} preference(s)"
            if self.not_written:
                text += f", {len(self.not_written)} not set"
            return text + "]"
        text = f" [chrome_prompts on: restored {len(self.restored)} preference(s)"
        if self.left:
            text += f", left {len(self.left)} changed since as found"
        if self.not_written:
            text += f", {len(self.not_written)} not restored"
        return text + "]"


def _read_json(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError(f"{path} is a link, so its settings are not this profile's")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a settings object")
    return data


def _write_json(path: Path, data: dict) -> None:
    if path.is_symlink():
        raise ValueError(f"{path} is a link, so it was not written")
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=f".{path.name}-", dir=str(folder))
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
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def _tracked(root: Path, sub: str) -> set[str]:
    """Secure Preferences MAC entries, including Chromium's profile Preferences."""
    found: set[str] = set()
    for name in ("Secure Preferences", "Preferences"):
        with contextlib.suppress(Exception):
            macs = (_read_json(root / sub / name).get("protection") or {}).get("macs") or {}
            if not isinstance(macs, dict):
                continue
            mac_keys(macs, found)
    return found


def _is_tracked(key: str, tracked: set[str]) -> bool:
    return any(item == key or item.startswith(key + ".") for item in tracked)


def _targets(root: Path, browser_args: list) -> tuple[Path, str]:
    root = Path(root)
    if root.is_symlink():
        raise ValueError(f"{root} is a link")
    prefs = brave_mode._preferences_target(root, browser_args)
    return prefs, prefs.parent.name


def _valid_record(marker: dict, path: Path) -> dict:
    if not marker:
        return {}
    if marker.get("version") != 1 or not isinstance(marker.get("files"), dict):
        raise ValueError(f"the prompt record {path} has an unexpected shape")
    files = marker["files"]
    if not all(isinstance(keys, dict) and all(isinstance(e, dict) and
                                               "before" in e and "wrote" in e
                                               for e in keys.values())
               for keys in files.values()):
        raise ValueError(f"the prompt record {path} has an unexpected shape")
    return files


def _checkpoint(root: Path, seen: tuple[int, int], temporary: bool = False) -> None:
    if root.is_symlink():
        raise ValueError(f"{root} became a link")
    try:
        current = os.lstat(root)
    except OSError as exc:
        raise ValueError(f"{root} could not be checked: {exc}") from None
    if (current.st_dev, current.st_ino) != seen:
        raise ValueError(f"{root} was replaced while chrome prompts were writing")
    if temporary:
        # Made for this launch under a random name: no other browser can know it, so the process
        # list (90 ms a look, three looks) is not read. Its lock still is.
        if state.chrome_lock_state(root)[0] != "free":
            raise ValueError(f"{root} is in use")
        return
    brave_mode._refuse_unless_free(root)


def apply(user_data_dir: Optional[Path], browser_args: list, enabled: bool,
          owned: bool = True, temporary: bool = False, throwaway: bool = False) -> Outcome:
    """Apply or restore the prompt preferences without raising into a launch.

    ``owned=False`` is used for a caller-supplied user_data_dir. It is a hard
    refusal even when the folder is otherwise free, because it may be the
    person's own browser data. ``temporary=True``: the folder this very launch made
    (persistent=False). ``throwaway=True``: nothing of the profile is kept (that, or privacy=True).
    """
    out = Outcome(enabled=enabled, mode="off" if enabled else "on")
    if user_data_dir is None:
        out.mode = "skipped"
        out.why = "the launch has no profile folder"
        return out
    root = Path(user_data_dir)
    if not owned:
        out.mode = "skipped"
        out.why = f"{root} was supplied by the caller; the person's profile is never written"
        return out
    try:
        if root.is_symlink():
            raise ValueError(f"{root} is a link")
        # The folder is created by the server, or by this writer for a fresh privacy profile.
        root.mkdir(parents=True, exist_ok=True)
        seen_stat = os.lstat(root)
        seen = (seen_stat.st_dev, seen_stat.st_ino)
        prefs_path, sub = _targets(root, browser_args)
        marker_path = root / MARKER
        if marker_path.is_symlink():
            raise ValueError(f"{marker_path} is a link")
        record = _valid_record(_read_json(marker_path), marker_path)
        if not enabled and not record:
            out.why = "no earlier chrome_prompts values were recorded"
            return out
        _checkpoint(root, seen, temporary)
        data = _read_json(prefs_path)
        tracked = _tracked(root, sub)
        if enabled:
            plan: dict[str, dict] = {}
            prior = record.get(f"{sub}/Preferences", {})
            for key, wanted in {**PREFERENCES, **(THROWAWAY_PREFERENCES if throwaway else {})}.items():
                if _is_tracked(key, tracked):
                    out.not_written.append((key, "Chrome protects it with a MAC and would reset it"))
                    continue
                now = _get(data, key)
                if now == _BLOCKED:
                    out.not_written.append((key, "a parent holds something other than settings"))
                    continue
                entry = prior.get(key)
                if entry is not None and now not in (entry["wrote"], wanted):
                    out.changed_since.append(key)
                before = entry["before"] if entry is not None and now in (entry["wrote"], wanted) else now
                plan[key] = {"before": before, "wrote": wanted}
            _checkpoint(root, seen, temporary)
            if plan:
                files = {**record, f"{sub}/Preferences": plan}
                _write_json(marker_path, {"version": 1, "files": files})
                for key, entry in plan.items():
                    _set(data, key, entry["wrote"])
                _checkpoint(root, seen, temporary)
                _write_json(prefs_path, data)
                out.written[f"{sub}/Preferences"] = sorted(plan)
                out.applied = True
            return out
        remaining: dict[str, dict] = {}
        for label, entries in record.items():
            if not isinstance(label, str) or not label.endswith("/Preferences"):
                remaining[label] = entries
                continue
            sub_name = label[:-len("/Preferences")]
            try:
                target, _ = _targets(root, [f"--profile-directory={sub_name}"])
                profile_data = _read_json(target)
            except Exception as exc:
                remaining[label] = entries
                out.not_written.append((f"putting back {label}", f"{type(exc).__name__}: {exc}"))
                continue
            changed = False
            for key, entry in entries.items():
                now = _get(profile_data, key)
                if now == entry["wrote"]:
                    _set(profile_data, key, entry["before"])
                    out.restored.append(key)
                    changed = True
                elif now != entry["before"]:
                    out.left.append(key)
            if changed:
                _checkpoint(root, seen, temporary)
                _write_json(target, profile_data)
                out.applied = True
        _checkpoint(root, seen, temporary)
        if remaining:
            _write_json(marker_path, {"version": 1, "files": remaining})
        elif marker_path.exists():
            marker_path.unlink()
    except Exception as exc:
        out.not_written.append(("profile settings", f"{type(exc).__name__}: {exc}"))
        out.mode = "busy" if "in use" in str(exc) or "PID" in str(exc) else out.mode
    return out


def read_back(user_data_dir: Path, browser_args: list) -> dict:
    """Read the three preference values, with None meaning absent or unreadable."""
    try:
        prefs, _ = _targets(Path(user_data_dir), browser_args)
        data = _read_json(prefs)
    except Exception:
        return {key: None for key in PREFERENCES}
    return {key: (None if _get(data, key) == _ABSENT else _get(data, key))
            for key in PREFERENCES}
