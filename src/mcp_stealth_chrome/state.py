"""Multi-instance browser state with backward-compatible singleton facade.

Design: BrowserState keeps class-level attributes for the CURRENT instance
(identical to original singleton). Other instances are stored in `instances`
dict as snapshots. Switching instances swaps the snapshot into class attrs.

All existing code that does `BrowserState.tabs` etc. keeps working unchanged —
it always reads/writes whichever instance is currently active.
"""
from __future__ import annotations

import json
import os
import re
import time
import weakref
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from nodriver import Browser, Tab

HOME = Path(os.environ.get("HOME") or os.environ.get("USERPROFILE") or ".")
# MCP_STEALTH_DATA_DIR replaces ~/.mcp-stealth as a whole, profiles included, while Chrome
# keeps the real HOME: a temporary HOME shows macOS's "Keychain Not Found" dialog.
ENV_DATA_DIR = "MCP_STEALTH_DATA_DIR"


def data_root() -> Path:
    """The folder this server keeps everything in, read at call time."""
    override = os.environ.get(ENV_DATA_DIR)
    return Path(override).expanduser() if override else HOME / ".mcp-stealth"


DATA_ROOT = data_root()
PROFILES_ROOT = DATA_ROOT / "profiles"
PROFILE_DIR = DATA_ROOT / "profile"  # legacy default ("main" instance)
SCREENSHOT_DIR = DATA_ROOT / "screenshots"
EXPORT_DIR = DATA_ROOT / "exports"
STORAGE_STATE_DIR = DATA_ROOT / "storage-states"
IDENTITIES_DIR = DATA_ROOT / "identities"
PRIVACY_PROFILE_ROOT = DATA_ROOT / "privacy-profiles"
# Where a window was last placed, per instance. Kept in our own file rather than
# relying on Chrome's Preferences, because wipe_window_state() deliberately
# clears Chrome's copy to cure the corrupt-placement / invisible-window bug.
WINDOW_STATE_DIR = DATA_ROOT / "window-state"

DEFAULT_IDLE_TIMEOUT = int(os.environ.get("BROWSER_IDLE_TIMEOUT", "600"))  # 10 min
IDLE_REAPER_INTERVAL = int(os.environ.get("BROWSER_IDLE_REAPER_INTERVAL", "60"))


def find_chrome_binary() -> Optional[str]:
    """Locate Chrome/Chromium on this system. Returns path or None."""
    import sys
    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    elif sys.platform.startswith("linux"):
        candidates = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
            "/usr/bin/microsoft-edge",
            "/usr/bin/brave-browser",
        ]
    elif sys.platform == "win32":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        candidates = [
            str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(localappdata) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(pf) / "Chromium" / "Application" / "chromium.exe"),
            str(Path(localappdata) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
            str(Path(localappdata) / "Vivaldi" / "Application" / "vivaldi.exe"),
        ]
    for path in candidates:
        if path and Path(path).exists():
            return path
    return None


CHROME_INSTALL_HINT = {
    "darwin": (
        "Install Chrome from https://www.google.com/chrome/\n"
        "  or via Homebrew: brew install --cask google-chrome"
    ),
    "linux": (
        "Install Chrome:\n"
        "  Ubuntu/Debian: sudo apt install -y google-chrome-stable  (add Google's APT repo first)\n"
        "  Or Chromium:  sudo apt install -y chromium-browser\n"
        "  Fedora:       sudo dnf install -y chromium"
    ),
    "win32": (
        "Install Chrome from https://www.google.com/chrome/\n"
        "  or via winget: winget install Google.Chrome"
    ),
}


def chrome_install_hint() -> str:
    import sys
    for key, hint in CHROME_INSTALL_HINT.items():
        if sys.platform.startswith(key) or sys.platform == key:
            return hint
    return "Install Chrome or Chromium from https://www.google.com/chrome/"


def chrome_user_data_roots() -> list[tuple[str, Path]]:
    """Every Chromium-family user-data root on this machine, as (browser, path).

    Returning ALL of them matters: people routinely keep their real logged-in
    sessions in Brave or Edge while a near-empty Chrome sits alongside. Reporting
    only the first hit makes the tool look like it surveyed the machine when it
    actually hid the profiles the user cares about.
    """
    import sys
    home = Path.home()
    candidates: list[tuple[str, Path]] = []
    if sys.platform == "darwin":
        support = home / "Library" / "Application Support"
        candidates = [
            ("chrome", support / "Google" / "Chrome"),
            ("chrome-beta", support / "Google" / "Chrome Beta"),
            ("chrome-canary", support / "Google" / "Chrome Canary"),
            ("chromium", support / "Chromium"),
            ("edge", support / "Microsoft Edge"),
            ("brave", support / "BraveSoftware" / "Brave-Browser"),
            ("brave-beta", support / "BraveSoftware" / "Brave-Browser-Beta"),
            ("vivaldi", support / "Vivaldi"),
            ("opera", support / "com.operasoftware.Opera"),
            ("arc", support / "Arc" / "User Data"),
        ]
    elif sys.platform.startswith("linux"):
        cfg = home / ".config"
        candidates = [
            ("chrome", cfg / "google-chrome"),
            ("chromium", cfg / "chromium"),
            ("edge", cfg / "microsoft-edge"),
            ("brave", cfg / "BraveSoftware" / "Brave-Browser"),
            ("vivaldi", cfg / "vivaldi"),
            ("opera", cfg / "opera"),
        ]
    elif sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        roaming = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        candidates = [
            ("chrome", local / "Google" / "Chrome" / "User Data"),
            ("chromium", local / "Chromium" / "User Data"),
            ("edge", local / "Microsoft" / "Edge" / "User Data"),
            ("brave", local / "BraveSoftware" / "Brave-Browser" / "User Data"),
            ("vivaldi", local / "Vivaldi" / "User Data"),
            ("opera", roaming / "Opera Software" / "Opera Stable"),
        ]
    return [(name, path) for name, path in candidates
            if path.exists() and (path / "Local State").exists()]


def chrome_user_data_root(browser: Optional[str] = None) -> Optional[Path]:
    """One user-data root: the named browser, else the first one found.

    Kept for callers that only need a default; prefer chrome_user_data_roots()
    when the answer should cover the whole machine.
    """
    roots = chrome_user_data_roots()
    if browser:
        wanted = browser.strip().lower()
        for name, path in roots:
            if name == wanted:
                return path
        return None
    return roots[0][1] if roots else None


def _read_singleton_pid(profile_path: Path) -> Optional[int]:
    """Chrome's SingletonLock is a symlink whose target is `hostname-PID`.
    Returns the PID it points to, or None if unreadable / not a symlink."""
    lock = profile_path / "SingletonLock"
    try:
        if not lock.is_symlink():
            return None
        target = os.readlink(lock)  # e.g. "hostname-12345"
        pid_str = target.rsplit("-", 1)[-1]
        return int(pid_str) if pid_str.isdigit() else None
    except (OSError, ValueError):
        return None


def _win_pid_alive(pid: int) -> Optional[bool]:
    """Windows: whether PID is a running process, from OpenProcess and GetExitCodeProcess.

    About a microsecond, against a tasklist subprocess per probe, which a close polls every
    50 ms. None when the API itself cannot be used, so the caller falls back to tasklist.
    """
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # ERROR_ACCESS_DENIED: it exists and belongs to someone else. Anything else
            # (ERROR_INVALID_PARAMETER) means there is no such process.
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    """True if a process with this PID exists (POSIX: signal 0; Windows: tasklist)."""
    if pid <= 0:
        return False
    import sys
    if sys.platform == "win32":
        alive = _win_pid_alive(pid)
        if alive is not None:
            return alive
        try:
            import subprocess
            r = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                capture_output=True, text=True, timeout=2,
            )
            return str(pid) in (r.stdout or "")
        except Exception:
            return True  # assume alive when uncertain
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists but not ours
    except OSError:
        return False


_ERROR_NO_MORE_FILES = 18


def _walk_snapshot(first, following, read, last_error) -> Optional[list]:
    """The rows of a Toolhelp walk, or None when the walk itself failed. Process32FirstW
    failing, or Process32NextW stopping for any reason but ERROR_NO_MORE_FILES, is not an empty
    process list: read as one, a privacy profile was deleted under a live Chrome."""
    if not first():
        return None
    rows = [read()]
    while following():
        rows.append(read())
    return rows if last_error() == _ERROR_NO_MORE_FILES else None


def _win_process_table() -> Optional[list[tuple[int, int, str]]]:
    """Windows: (pid, parent pid, command line) of every process, from a Toolhelp snapshot.

    `ps` does not exist there, so the browser's helpers (renderers, GPU, network, crashpad)
    went unseen and a privacy profile was deleted while they still held its files. The
    command line comes from NtQueryInformationProcess(ProcessCommandLineInformation),
    Windows 8.1 and later; "" where it cannot be read. None when the snapshot fails.
    """
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

        class UNICODE_STRING(ctypes.Structure):
            _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                        ("Buffer", ctypes.c_void_p)]

        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        ntdll.NtQueryInformationProcess.restype = ctypes.c_long
        ntdll.NtQueryInformationProcess.argtypes = (
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG))

        def command_line(pid: int) -> str:
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ""
            try:
                size = wintypes.ULONG(4096)
                for _ in range(3):
                    buf = ctypes.create_string_buffer(size.value)
                    status = ntdll.NtQueryInformationProcess(
                        handle, 60, buf, size.value, ctypes.byref(size)) & 0xFFFFFFFF
                    if status == 0:
                        text = UNICODE_STRING.from_buffer(buf)
                        return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else ""
                    if status not in (0xC0000004, 0x80000005, 0xC0000023):  # too small
                        return ""
                return ""
            finally:
                kernel32.CloseHandle(handle)

        snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return None
        rows: list[tuple[int, int, str]] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            walked = _walk_snapshot(
                lambda: kernel32.Process32FirstW(snapshot, ctypes.byref(entry)),
                lambda: kernel32.Process32NextW(snapshot, ctypes.byref(entry)),
                lambda: (int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile),
                ctypes.get_last_error)
        finally:
            kernel32.CloseHandle(snapshot)
        if walked is None:
            return None
        rows = walked
        return [(pid, ppid, (command_line(pid) or _unreadable(exe)) if pid else "")
                for pid, ppid, exe in rows]
    except Exception:
        return None


# A browser process whose command line Windows would not give (OpenProcess refused). It may be
# a helper of any profile, so processes_holding (what a deletion asks) counts it as one of every
# profile's. processes_naming does not: it answers which processes name the profile.
UNREADABLE_COMMAND = "{image} <command line unreadable>"
_BROWSER_IMAGES = ("chrome", "chrome beta", "chromium", "msedge", "brave")


def _unreadable(image: str) -> str:
    stem = (image or "").lower().rsplit(".", 1)[0]
    return UNREADABLE_COMMAND.format(image=image) if stem.startswith(_BROWSER_IMAGES) else ""


def _is_unreadable_browser(command: str) -> bool:
    tail = UNREADABLE_COMMAND.format(image="")
    return command.endswith(tail) and bool(_unreadable(command[: -len(tail)]))


def process_table() -> Optional[list[tuple[int, int, str]]]:
    """(pid, parent pid, command line) of every process; None when it cannot be read."""
    import sys
    if sys.platform == "win32":
        return _win_process_table()
    try:
        import subprocess
        r = subprocess.run(["ps", "-ax", "-ww", "-o", "pid=,ppid=,command="],
                           capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    rows: list[tuple[int, int, str]] = []
    for line in (r.stdout or "").splitlines():
        parts = line.split(None, 2)
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        rows.append((int(parts[0]), int(parts[1]), parts[2] if len(parts) > 2 else ""))
    return rows if r.returncode == 0 or rows else None


def processes_naming(path: Path, table: Optional[list[tuple[int, int, str]]] = None
                     ) -> Optional[list[tuple[int, str]]]:
    """Live processes whose command line names `path` or something inside it, as (pid, command).

    Chrome hands --user-data-dir to every helper it starts, and its crash handler also gets
    --database=<profile>/Crashpad, so this finds the whole browser of a profile. The path must
    end where a separator, quote or space follows, so profile-x does not claim profile-xy.
    None when the process list cannot be read, which is not the same as none running.
    """
    rows = process_table() if table is None else table
    if rows is None:
        return None
    spellings = {str(path)}
    try:
        spellings.add(str(Path(path).resolve()))
    except OSError:
        pass
    flags = re.IGNORECASE if os.name == "nt" else 0  # Windows paths ignore case
    # Grouped: an alternation binds looser than the lookahead, which then held only for the
    # last spelling, and the first matched as a bare prefix (profile-x claimed profile-xy).
    needle = re.compile("(?:" + "|".join(re.escape(s) for s in sorted(spellings)) + r""")(?=[\\/"'\s]|$)""",
                        flags)
    own = os.getpid()
    return [(pid, command) for pid, _ppid, command in rows
            if pid != own and command and needle.search(command)]


def processes_holding(path: Path, table: Optional[list[tuple[int, int, str]]] = None
                      ) -> Optional[list[tuple[int, str]]]:
    """processes_naming, plus every browser process whose command line could not be read: it
    may be one of this profile's helpers, and nothing may be deleted under it. None when the
    process list cannot be read."""
    rows = process_table() if table is None else table
    if rows is None:
        return None
    named = processes_naming(path, rows)
    if named is None:
        return None
    seen, own = {pid for pid, _command in named}, os.getpid()
    return named + [(pid, command) for pid, _ppid, command in rows
                    if pid != own and pid not in seen and command and _is_unreadable_browser(command)]


def _win_file_holders(paths: list[str]) -> Optional[list[tuple[int, str]]]:
    """Windows: the processes holding any of these files open, as (pid, app name).

    Restart Manager is the API Windows Explorer uses for "the file is open in ...". None when
    it cannot answer; an empty list when nothing holds them.
    """
    if not paths:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class RM_UNIQUE_PROCESS(ctypes.Structure):
            _fields_ = [("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME)]

        class RM_PROCESS_INFO(ctypes.Structure):
            _fields_ = [("Process", RM_UNIQUE_PROCESS),
                        ("strAppName", wintypes.WCHAR * 256),
                        ("strServiceShortName", wintypes.WCHAR * 64),
                        ("ApplicationType", ctypes.c_int), ("AppStatus", wintypes.ULONG),
                        ("TSSessionId", wintypes.DWORD), ("bRestartable", wintypes.BOOL)]

        rm = ctypes.WinDLL("rstrtmgr")
        rm.RmStartSession.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                      ctypes.c_wchar_p)
        rm.RmRegisterResources.argtypes = (
            wintypes.DWORD, wintypes.UINT, ctypes.POINTER(ctypes.c_wchar_p), wintypes.UINT,
            ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p)
        rm.RmGetList.argtypes = (
            wintypes.DWORD, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(RM_PROCESS_INFO), ctypes.POINTER(wintypes.DWORD))
        rm.RmEndSession.argtypes = (wintypes.DWORD,)

        session = wintypes.DWORD()
        key = ctypes.create_unicode_buffer(33)  # CCH_RM_SESSION_KEY + 1
        if rm.RmStartSession(ctypes.byref(session), 0, key) != 0:
            return None
        try:
            names = (ctypes.c_wchar_p * len(paths))(*paths)
            if rm.RmRegisterResources(session, len(paths), names, 0, None, 0, None) != 0:
                return None
            needed, count, reasons = wintypes.UINT(0), wintypes.UINT(0), wintypes.DWORD()
            for _ in range(3):
                infos = (RM_PROCESS_INFO * max(1, needed.value))()
                count.value = needed.value
                rc = rm.RmGetList(session, ctypes.byref(needed), ctypes.byref(count),
                                  infos, ctypes.byref(reasons))
                if rc == 0:
                    return [(int(infos[i].Process.dwProcessId), infos[i].strAppName)
                            for i in range(count.value)]
                if rc != 234:  # ERROR_MORE_DATA: the list grew between the two calls
                    return None
            return None
        finally:
            rm.RmEndSession(session)
    except Exception:
        return None


def is_chrome_profile_locked(profile_path: Path) -> bool:
    """True only if SingletonLock exists AND points to a live PID.
    Stale locks (Chrome crashed / orphaned) return False so we treat the
    profile as free to use."""
    lock = profile_path / "SingletonLock"
    try:
        if not (lock.exists() or lock.is_symlink()):
            return False
    except OSError:
        return False
    pid = _read_singleton_pid(profile_path)
    if pid is None:
        # Lock exists but unreadable / not a symlink — assume live to be safe
        return True
    return _pid_alive(pid)


def chrome_lock_state(profile_path: Path) -> tuple[str, Optional[int]]:
    """("free" | "held" | "unknown", pid). A SingletonLock that exists but names no PID that
    can be read is "unknown", never free: chrome_lock_holder_pid answers None for it."""
    lock = Path(profile_path) / "SingletonLock"
    try:
        if not os.path.lexists(lock):
            return "free", None
    except OSError:
        return "unknown", None
    pid = _read_singleton_pid(Path(profile_path))
    if pid is None:
        return "unknown", None
    return ("held", pid) if _pid_alive(pid) else ("free", None)


def chrome_lock_holder_pid(profile_path: Path) -> Optional[int]:
    """Return the PID currently holding this profile's SingletonLock, or None
    if free / stale / unreadable. Used for actionable launch-failure messages.

    Reads the symlink once (is_chrome_profile_locked + _read_singleton_pid
    both re-read it otherwise) and returns the PID only when it is alive."""
    pid = _read_singleton_pid(profile_path)
    if pid is None:
        return None
    return pid if _pid_alive(pid) else None


# A Chromium-family browser's own executable. Matching "chrome" anywhere in the command
# counted this server (mcp-stealth-chrome), chrome-devtools-mcp and every helper process.
_BROWSER_EXECUTABLE = re.compile(
    r"(?:^|/)(?:Google Chrome(?: Canary| Beta| Dev)?|Chromium|chrome|chromium|chromium-browser"
    r"|google-chrome(?:-stable|-beta)?|Brave Browser|brave|brave-browser|Microsoft Edge|msedge)"
    r"(?:\s|$)"
)


def _is_browser_main_process(command: str) -> bool:
    return "--type=" not in command and _BROWSER_EXECUTABLE.search(command) is not None


def find_external_chrome_pids() -> list[int]:
    """Find PIDs of running Chrome processes NOT spawned by this MCP server.
    Returns up to 10 PIDs. Empty list on error or non-POSIX without `pgrep`."""
    import sys
    if sys.platform == "win32":
        try:
            import subprocess
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH", "/FO", "CSV"],
                capture_output=True, text=True, timeout=2,
            )
            pids = []
            for line in (r.stdout or "").splitlines()[:10]:
                parts = line.split(",")
                if len(parts) >= 2:
                    pid_str = parts[1].strip('"')
                    if pid_str.isdigit():
                        pids.append(int(pid_str))
            return pids
        except Exception:
            return []
    try:
        import subprocess
        # NB: must EXCLUDE Chromes this MCP launched (docstring contract) — a
        # bare pgrep 'chrome' matches our own subprocess and substring-only
        # false hits (e.g. chrome-devtools-mcp). Parse `ps` and drop any
        # process whose argv references an MCP-managed profile.
        mcp_root = str(data_root())
        r = subprocess.run(
            ["ps", "-ax", "-o", "pid=,command="],
            capture_output=True, text=True, timeout=3,
        )
        pids: list[int] = []
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            head, _, command = line.partition(" ")
            if not head.isdigit() or not _is_browser_main_process(command):
                continue
            if f"--user-data-dir={mcp_root}" in line or "/uc_" in line:
                continue  # spawned by an MCP server here — not "external"
            pids.append(int(head))
            if len(pids) >= 10:
                break
        return pids
    except Exception:
        return []


def _update_prefs(prefs_file: Path, mutate) -> bool:
    """Load Default/Preferences JSON, call mutate(data) -> bool(changed),
    rewrite only if it reports a change. Best-effort: never raises, and never
    rewrites on a parse failure (Chrome rebuilds Preferences on next launch)."""
    if not prefs_file.exists():
        return False
    try:
        data = json.loads(prefs_file.read_text(encoding="utf-8"))
        if mutate(data):
            prefs_file.write_text(json.dumps(data), encoding="utf-8")
            return True
    except Exception:
        pass
    return False


def wipe_window_state(profile_path: Path | str | None = None) -> dict:
    """Selectively wipe Chrome's window/session-restore state from a profile.

    PRESERVES: cookies, login data, history, bookmarks, autofill, IndexedDB,
    LocalStorage, extensions, site settings.

    WIPES:
      • `Default/Preferences` keys: `browser.window_placement`,
        `session.startup_urls`, `session.restore_on_startup_migrated`
      • `Default/Sessions/*` (tab/window restore data)
      • `Default/Current Session`, `Default/Current Tabs`,
        `Default/Last Session`, `Default/Last Tabs` (live session blobs)

    Why: macOS sleep/wake cycles can corrupt the window-placement record
    such that next launch has outerWidth/Height = 0 and visibilityState =
    'hidden'. Disabling restore via launch flags doesn't help because
    Chrome still reads the corrupt placement record. Wiping these files
    forces Chrome to bring up a fresh window at default position/size on
    the next launch, while keeping login + cookies intact.

    Always best-effort — never raises. Returns a dict {prefs:bool, sessions:int, files:int}
    summarising what got cleaned.
    """
    pdir = Path(profile_path) if profile_path else PROFILE_DIR
    result = {"prefs": False, "sessions": 0, "files": 0}
    default_dir = pdir / "Default"
    if not default_dir.exists():
        return result

    # 1. Trim corrupt keys from Preferences (JSON file).
    def _trim(data: dict) -> bool:
        changed = False
        browser = data.get("browser") or {}
        for key in ("window_placement", "last_window_state",
                     "last_window_screen_placement"):
            if key in browser:
                del browser[key]
                changed = True
        if changed:
            data["browser"] = browser
        session = data.get("session") or {}
        for key in ("startup_urls", "restore_on_startup_migrated"):
            if key in session:
                del session[key]
                changed = True
        if changed:
            data["session"] = session
        return changed

    result["prefs"] = _update_prefs(default_dir / "Preferences", _trim)

    # 2. Remove Sessions/ contents (directory itself stays).
    sessions_dir = default_dir / "Sessions"
    if sessions_dir.exists():
        try:
            for child in sessions_dir.iterdir():
                try:
                    if child.is_file() or child.is_symlink():
                        child.unlink()
                        result["sessions"] += 1
                except Exception:
                    pass
        except Exception:
            pass

    # 3. Remove top-level current/last session+tabs blobs.
    for fname in ("Current Session", "Current Tabs",
                   "Last Session", "Last Tabs"):
        f = default_dir / fname
        try:
            if f.exists() or f.is_symlink():
                f.unlink()
                result["files"] += 1
        except Exception:
            pass
    return result


def find_chrome_pids_by_profile(profile_path: Path) -> list[int]:
    """Find PIDs of Chrome processes launched against a specific user-data-dir.
    Used by browser_recover to kill zombie Chromes whose CDP path is wedged
    but the OS process is still alive. Matches ANY argv containing
    `--user-data-dir=<resolved_profile>` (covers nodriver-spawned helpers too).
    Returns [] on Windows / pgrep failure.
    """
    import sys
    if sys.platform == "win32":
        return []  # WMIC argv parsing is fragile; skip until needed
    try:
        import subprocess
        target = str(profile_path)
        # `ps -ax -o pid=,command=` is portable across macOS+Linux. Pattern
        # match in Python instead of pgrep -f because pgrep escapes regex
        # characters in profile paths inconsistently across platforms.
        r = subprocess.run(
            ["ps", "-ax", "-o", "pid=,command="],
            capture_output=True, text=True, timeout=3,
        )
        # The argument must END at the path. A substring match makes
        # ~/.mcp-stealth/profile also claim profiles/* and profile-pid*, so closing
        # one browser would signal every other browser and server on the machine.
        needle = re.compile(re.escape(f"--user-data-dir={target}") + r"""(?=\s|$|["'])""")
        pids: list[int] = []
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if not line or not needle.search(line):
                continue
            head = line.split(None, 1)[0]
            if head.isdigit():
                pids.append(int(head))
        return pids
    except Exception:
        return []


def per_process_profile() -> Path:
    """Per-PID profile path. Used when the shared default profile is held by
    another live MCP server process — lets parallel Claude sessions coexist
    instead of hanging on Chrome's SingletonLock."""
    return data_root() / f"profile-pid{os.getpid()}"


# Profile this process has committed to. Deliberately a module global so it
# survives BrowserState.reset() — see resolve_default_profile for why.
_PROFILE_AFFINITY: Optional[Path] = None


def set_profile_affinity(p: Optional[Path]) -> None:
    """Pin this process to a profile dir (None clears the pin)."""
    global _PROFILE_AFFINITY
    _PROFILE_AFFINITY = p


def get_profile_affinity() -> Optional[Path]:
    return _PROFILE_AFFINITY


def resolve_default_profile(persistent: bool) -> Path:
    """Return the profile path to use for the `main` instance.

    Falls back to a per-PID profile if the shared default is held live by another
    process — and then STAYS on it (affinity).

    The affinity matters more than it looks. Without it: launch #1 finds the
    default locked and lands on profile-pid<N>, where you then log in. Something
    goes wrong, browser_recover kills the Chrome that held the default, freeing
    it. Launch #2 now picks the *default* profile — a different cookie jar — so
    every session you built up appears to have been "wiped", while it actually
    sits untouched in profile-pid<N>. Sticking to the chosen profile keeps the
    logins that are by far the most expensive state to rebuild.
    """
    if not persistent:
        return PROFILE_DIR
    pinned = _PROFILE_AFFINITY
    if pinned is not None and not is_chrome_profile_locked(pinned):
        pinned.mkdir(parents=True, exist_ok=True)
        return pinned
    if is_chrome_profile_locked(PROFILE_DIR):
        # Another live Chrome (likely a parallel MCP session) owns this profile.
        # Use a per-process profile so we never collide on the lock.
        p = per_process_profile()
        p.mkdir(parents=True, exist_ok=True)
        return p
    return PROFILE_DIR


def ensure_dirs() -> None:
    for d in (
        PROFILE_DIR,
        PROFILES_ROOT,
        SCREENSHOT_DIR,
        EXPORT_DIR,
        STORAGE_STATE_DIR,
        IDENTITIES_DIR,
        WINDOW_STATE_DIR,
        PRIVACY_PROFILE_ROOT,
    ):
        d.mkdir(parents=True, exist_ok=True)


def clean_profile_state(profile_dir: Path | str | None = None) -> None:
    """Prevent 'Restore pages?' dialog by marking previous exit as clean.
    Only removes Singleton* locks if they're STALE (PID dead) — never yanks
    a lock from a live Chrome instance."""
    pdir = Path(profile_dir) if profile_dir else PROFILE_DIR

    def _mark_clean(data: dict) -> bool:
        profile = data.get("profile", {})
        if profile.get("exit_type") != "Normal":
            profile["exit_type"] = "Normal"
            profile["exited_cleanly"] = True
            data["profile"] = profile
            return True
        return False

    # A running browser owns this profile, its Preferences included, and rewrites them
    # itself. Same for its locks: nuking a sibling MCP process's would corrupt its session.
    if is_chrome_profile_locked(pdir):
        return
    _update_prefs(pdir / "Default" / "Preferences", _mark_clean)
    for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        lock = pdir / lock_name
        try:
            if lock.exists() or lock.is_symlink():
                lock.unlink()
        except Exception:
            pass


class TabNotUsable(RuntimeError):
    """No tab tools may act on: the active tab was not opened by this server, or none is selected.

    The browser itself is fine. Callers tell this apart from a lost connection by its type, never
    by its text: treated as a stale handle, the reuse path of browser_launch ended the browser,
    which on a browser the person opened from the launcher is theirs.
    """


@dataclass
class InstanceSnapshot:
    """Stored state for a non-active instance."""
    instance_id: str
    browser: Optional[Browser] = None
    tabs: list[Tab] = field(default_factory=list)
    active_tab_index: int = 0
    owned_targets: set = field(default_factory=set)
    adopted_targets: set = field(default_factory=set)
    active_lost: str = ""
    profile_dir: Optional[Path] = None
    desc: str = ""
    headless: bool = False
    privacy: bool = False
    fingerprint: dict[str, str] = field(default_factory=dict)
    proxy: Optional[str] = None
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT
    last_active: float = field(default_factory=time.time)
    created_at: float = field(default_factory=time.time)
    console_logs: list[dict] = field(default_factory=list)
    network_logs: list[dict] = field(default_factory=list)
    network_index: dict[str, dict] = field(default_factory=dict)
    page_errors: list[str] = field(default_factory=list)
    capture_console: bool = False
    capture_network: bool = False

    def touch(self) -> None:
        self.last_active = time.time()

    def is_idle_expired(self) -> bool:
        if self.idle_timeout <= 0:
            return False
        return (time.time() - self.last_active) > self.idle_timeout

    def is_running(self) -> bool:
        if self.browser is None or not self.tabs:
            return False
        if getattr(self.browser, "_process", None) is None:
            return connection_alive(self.browser)
        return not getattr(self.browser, "stopped", True)


def connection_alive(browser: Any) -> bool:
    """Is an attached browser's CDP connection up? Works on both nodriver designs.

    Up to 0.48 a Browser holds a .connection with .closed. From 0.50 it is a Connection
    itself, with .socket and no .connection, so asking the old way reported a healthy
    attached browser as dead.
    """
    connection = getattr(browser, "connection", None)
    if connection is not None:
        return not getattr(connection, "closed", True)
    socket = getattr(browser, "socket", None)
    return socket is not None and getattr(socket, "close_code", None) is None


def _default_field(name: str) -> Any:
    return getattr(_SessionState(), name)


@dataclass
class _SessionState:
    """The current instance and stored instances of one MCP session."""

    browser: Optional[Browser] = None
    tabs: list[Tab] = field(default_factory=list)
    active_tab_index: int = 0
    # Page targets this server opened or took over (launch, tab_new, restore, reattach, attach,
    # a page one of them opened). Tools act on the active tab only when it is one of these, or
    # was picked by name with tab_select (adopted). A tab a person opens is neither, so an index
    # that slides onto it after a close is refused rather than acted on. Empty means a browser
    # whose tabs have not been counted yet: the first look takes every tab it holds as its own.
    owned_targets: set = field(default_factory=set)
    adopted_targets: set = field(default_factory=set)
    # Why no tab is selected (active_tab_index == -1): the active tab was closed outside the tools.
    active_lost: str = ""
    console_logs: list[dict] = field(default_factory=list)
    network_logs: list[dict] = field(default_factory=list)
    # Per-request map: request_id → full entry with headers/body. Populated by
    # network_start when capture_bodies=True. Flat network_logs above remains the
    # legacy event-stream view.
    network_index: dict[str, dict] = field(default_factory=dict)
    page_errors: list[str] = field(default_factory=list)
    capture_console: bool = False
    capture_network: bool = False

    # Multi-instance: other instances stored here, plus metadata for current
    current_instance_id: str = "main"
    current_profile_dir: Optional[Path] = None
    current_desc: str = ""
    current_headless: bool = False
    current_privacy: bool = False
    current_fingerprint: dict[str, str] = field(default_factory=dict)
    current_proxy: Optional[str] = None
    current_idle_timeout: int = DEFAULT_IDLE_TIMEOUT
    current_last_active: float = field(default_factory=time.time)
    current_created_at: float = field(default_factory=time.time)

    # Last mouse position — enables realistic cursor continuation (no teleports).
    # Updated by tools that move the mouse.
    last_mouse_xy: dict[str, Optional[int]] = field(
        default_factory=lambda: {"x": None, "y": None}
    )

    instances: dict[str, InstanceSnapshot] = field(default_factory=dict)  # does NOT include current
    # instance id -> why the server ended it after its last window went away, so the next
    # call says so instead of a bare "not running".
    window_closed: dict[str, str] = field(default_factory=dict)


_SESSION_FIELDS = frozenset(_SessionState.__dataclass_fields__)
PRIMARY_SESSION = "primary"
# Instances released or orphaned by a session wait here until another session
# claims them or the idle reaper closes them. Never bound to a client.
POOL_SESSION = "pool"
_SESSIONS: dict[str, _SessionState] = {
    PRIMARY_SESSION: _SessionState(),
    POOL_SESSION: _SessionState(current_instance_id="(pool)"),
}
_current_session: ContextVar[str] = ContextVar("mcp_stealth_session", default=PRIMARY_SESSION)
# Connections without an Mcp-Session-Id (stdio, in-memory) are told apart by object.
_SESSION_KEYS: "weakref.WeakKeyDictionary[Any, str]" = weakref.WeakKeyDictionary()
# Mcp-Session-Id -> session key. A GC finalizer cannot tell when these end: every
# task started during a tool call (nodriver's CDP listener among them) copies the
# request context, and that keeps the session object alive as long as the browser.
_HTTP_SESSIONS: dict[str, str] = {}
_primary_taken = False
_session_counter = 1
# Set in HTTP mode: answers whether an Mcp-Session-Id still exists on the server.
_session_is_live: Optional[Callable[[str], bool]] = None


class _SessionRouted(type):
    """Routes BrowserState.tabs and friends to the calling session's state.

    A stdio server has exactly one session, the primary, so every existing caller
    of BrowserState.tabs behaves as it always has. Over HTTP each Mcp-Session-Id
    binds its own state, and the ~100 call sites stay untouched and isolated.
    """

    def __getattr__(cls, name: str) -> Any:
        if name in _SESSION_FIELDS:
            return getattr(_SESSIONS[_current_session.get()], name)
        raise AttributeError(name)

    def __setattr__(cls, name: str, value: Any) -> None:
        if name in _SESSION_FIELDS:
            setattr(_SESSIONS[_current_session.get()], name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(cls, name: str) -> None:
        if name in _SESSION_FIELDS:
            setattr(_SESSIONS[_current_session.get()], name, _default_field(name))
        else:
            super().__delattr__(name)


class BrowserState(metaclass=_SessionRouted):
    """Class-level singleton holding CURRENT instance + dict of others.

    `browser`, `tabs`, etc. always reflect the active instance. Other instances
    are stored in `instances` dict as snapshots — switching swaps snapshots in.
    """

    _reaper_task = None  # asyncio.Task

    # ── Sessions ───────────────────────────────────────────────────────────

    @classmethod
    def session_key(cls) -> str:
        return _current_session.get()

    @classmethod
    def bind_session(cls, session: Any, http_session_id: Optional[str] = None) -> Token:
        """Route this call to the state of an MCP session, creating it on first use.

        The first live session takes the primary state, which is what makes a lone
        client identical to the pre-session behaviour, "main" instance included.
        """
        key = _HTTP_SESSIONS.get(http_session_id) if http_session_id else _SESSION_KEYS.get(session)
        if key is None:
            key = _new_session_key()
            if http_session_id:
                _HTTP_SESSIONS[http_session_id] = key
            else:
                _SESSION_KEYS[session] = key
        return _current_session.set(key)

    @classmethod
    def http_mode(cls) -> bool:
        return _session_is_live is not None

    @classmethod
    def collect_departed_sessions(cls) -> list[str]:
        """Move the browsers of ended HTTP sessions to the pool. Returns those keys."""
        if _session_is_live is None:
            return []
        departed = []
        for http_id, key in list(_HTTP_SESSIONS.items()):
            if not _session_is_live(http_id):
                _HTTP_SESSIONS.pop(http_id, None)
                _session_gone(key)
                departed.append(key)
        return departed

    @classmethod
    def unbind_session(cls, token: Token) -> None:
        _current_session.reset(token)

    @classmethod
    def in_session(cls, key: str) -> Token:
        """Act as a session from a background task (the idle reaper, shutdown)."""
        return _current_session.set(key)

    @classmethod
    def session_keys(cls) -> list[str]:
        return list(_SESSIONS)

    @classmethod
    def owner_of(cls, instance_id: str) -> Optional[str]:
        """Which session holds an instance id. None when nobody does."""
        for key, state in list(_SESSIONS.items()):
            if instance_id in state.instances:
                return key
            if key != POOL_SESSION and state.current_instance_id == instance_id:
                return key
        return None

    @classmethod
    def foreign_instance(cls, instance_id: str) -> Optional[str]:
        """Refusal text when instance_id belongs to another session, else None."""
        owner = cls.owner_of(instance_id)
        if owner in (None, cls.session_key(), POOL_SESSION):
            return None
        return (
            f"instance {instance_id!r} belongs to another MCP session ({owner}) and "
            f"cannot be used from this one. That session can hand it over with "
            f"instance_release({instance_id!r})."
        )

    @classmethod
    def release_instance(cls, instance_id: str) -> None:
        """Hand a stored instance to the pool, where another session can claim it."""
        snap = cls.instances.pop(instance_id)
        _SESSIONS[POOL_SESSION].instances[instance_id] = snap

    @classmethod
    def claim_released(cls, instance_id: str) -> bool:
        """Take an instance from the pool into this session."""
        pool = _SESSIONS[POOL_SESSION].instances
        if instance_id not in pool:
            return False
        cls.instances[instance_id] = pool.pop(instance_id)
        return True

    @classmethod
    def released_ids(cls) -> list[str]:
        return sorted(_SESSIONS[POOL_SESSION].instances)

    @classmethod
    def other_session_instances(cls) -> dict[str, list[str]]:
        """Names held elsewhere, so a caller can see why a name is refused."""
        mine = cls.session_key()
        out: dict[str, list[str]] = {}
        for key, state in list(_SESSIONS.items()):
            if key in (mine, POOL_SESSION):
                continue
            names = list(state.instances)
            if state.browser is not None:
                names.append(state.current_instance_id)
            if names:
                out[key] = sorted(names)
        return out

    # ── Legacy API (backward compat) ───────────────────────────────────────

    @classmethod
    def _browser_alive(cls) -> bool:
        """Return True if the browser connection is still live.

        nodriver's `stopped` property checks `_process.returncode`, which is
        always True (i.e. "stopped") when _process is None — that happens for
        attached browsers (no subprocess was spawned). Use `connection.closed`
        for those instead.
        """
        b = cls.browser
        if b is None:
            return False
        # Attached browser: _process is None, so use CDP websocket liveness.
        if getattr(b, "_process", None) is None:
            return connection_alive(b)
        # Launched browser: use the standard stopped flag.
        return not getattr(b, "stopped", True)

    @classmethod
    def is_up(cls) -> bool:
        if cls.browser is None or len(cls.tabs) == 0:
            return False
        # Check if browser process died (websocket dead, Chrome crashed, user closed window).
        # Without this check, stale references cause confusing "HTTP 500" on every subsequent call.
        if not cls._browser_alive():
            return False
        return True

    @classmethod
    def _quit_watcher_note(cls) -> Optional[str]:
        """The quit watcher's verdict on a browser that just died, before the sweep has
        recorded it: a Quit read in that second must not look like a crash."""
        try:
            from . import quit_watch
            at = quit_watch.quit_time(cls.browser)
        except Exception:
            return None
        if at is None:
            return None
        note = quit_watch.closed_note(cls.current_instance_id, at)
        cls.window_closed[cls.current_instance_id] = note
        return note

    @classmethod
    def not_running(cls) -> str:
        """Why there is no browser to act on, with when and how it was closed when that is known. Every tool says
        this one: navigate answered a bare "not running" for a window the person had closed."""
        if cls.browser is not None:
            try:
                cls.active_tab()        # one that died, or lost its last window, names that itself
            except RuntimeError as exc:
                return str(exc)
        closed = cls.window_closed.get(cls.current_instance_id)
        if closed:
            return f"Browser not running: {closed} Call browser_launch to start it again."
        return "Browser not running. Call browser_launch first."

    @classmethod
    def active_tab(cls) -> Tab:
        closed = cls.window_closed.get(cls.current_instance_id)
        if cls.browser is not None and not cls._browser_alive():
            closed = closed or cls._quit_watcher_note()
            if closed:
                raise RuntimeError(f"Browser not running: {closed} Call browser_launch to start it again.")
            raise RuntimeError(
                "Browser died (Chrome closed or CDP websocket lost). Handle retained for "
                "verified cleanup: call browser_recover() then browser_launch()."
            )
        if not cls.is_up():
            if closed and cls.browser is None:
                raise RuntimeError(f"Browser not running: {closed} Call browser_launch to start it again.")
            if cls.browser is not None:
                try:
                    from . import quit_watch
                    stuck = quit_watch.not_ended_note(cls.browser)
                except Exception:
                    stuck = None
                if stuck:
                    raise RuntimeError(f"Browser has no window: {stuck}")
            raise RuntimeError("Browser not running. Call browser_launch first.")
        cls.current_last_active = time.time()
        index = cls.active_tab_index
        if index < 0:
            raise TabNotUsable(cls.active_lost or
                               "No tab is selected. tab_list shows the tabs; tab_select picks one.")
        if index >= len(cls.tabs):
            index = cls.active_tab_index = 0  # as before; the ownership check below still applies
        cls.own_untracked()
        tab = cls.tabs[index]
        if not cls.acts_on(tab):
            raise TabNotUsable(cls.not_ours_note(index, tab))
        return tab

    # In owned_targets: "counted, and none of the tabs is ours" (a reattach to a browser the person
    # opened from the launcher). An empty set means never counted, which takes every tab as ours.
    COUNTED = "(counted)"

    @staticmethod
    def tab_key(tab: Any) -> str:
        target = getattr(tab, "target", None)
        return str(getattr(target, "target_id", None) or id(tab))

    @classmethod
    def own_untracked(cls) -> None:
        """A browser whose tabs were never counted takes every tab it holds as its own."""
        if not cls.owned_targets and cls.tabs:
            cls.owned_targets.update(cls.tab_key(t) for t in cls.tabs)

    @classmethod
    def own(cls, tabs_or_keys) -> None:
        cls.own_untracked()
        for item in tabs_or_keys:
            cls.owned_targets.add(item if isinstance(item, str) else cls.tab_key(item))

    @classmethod
    def acts_on(cls, tab: Any) -> bool:
        key = cls.tab_key(tab)
        return not cls.owned_targets or key in cls.owned_targets or key in cls.adopted_targets

    @classmethod
    def opened_outside(cls, tab: Any) -> bool:
        """Not opened or taken over by this server (a person's tab, or one with no known opener)."""
        return bool(cls.owned_targets) and cls.tab_key(tab) not in cls.owned_targets

    @staticmethod
    def tab_label(tab: Any) -> str:
        target = getattr(tab, "target", None)
        url = str(getattr(target, "url", "") or "")
        return url or "(no URL)"

    @classmethod
    def not_ours_note(cls, index: int, tab: Any) -> str:
        return (f"tab {index} ({cls.tab_label(tab)}) was not opened by this server: a person opened "
                f"it, or a page with no opener did. Nothing was done to it. tab_select({index}) acts "
                f"on it on purpose; tab_new opens a tab of the agent's own; tab_list shows which "
                f"tabs this server opened.")

    @classmethod
    def reset(cls) -> None:
        """Reset ONLY current instance (legacy behavior)."""
        cls.browser = None
        cls.tabs = []
        cls.active_tab_index = 0
        cls.owned_targets = set()
        cls.adopted_targets = set()
        cls.active_lost = ""
        cls.console_logs = []
        cls.network_logs = []
        cls.network_index = {}
        cls.page_errors = []
        cls.capture_console = False
        cls.capture_network = False

    # ── Multi-instance API ─────────────────────────────────────────────────

    @classmethod
    def snapshot_current(cls) -> InstanceSnapshot:
        """Freeze current instance state into a snapshot."""
        return InstanceSnapshot(
            instance_id=cls.current_instance_id,
            browser=cls.browser,
            tabs=list(cls.tabs),
            active_tab_index=cls.active_tab_index,
            owned_targets=cls.owned_targets,
            adopted_targets=cls.adopted_targets,
            active_lost=cls.active_lost,
            profile_dir=cls.current_profile_dir,
            desc=cls.current_desc,
            headless=cls.current_headless,
            privacy=cls.current_privacy,
            fingerprint=dict(cls.current_fingerprint),
            proxy=cls.current_proxy,
            idle_timeout=cls.current_idle_timeout,
            last_active=cls.current_last_active,
            created_at=cls.current_created_at,
            # Capture buffers are handed over BY REFERENCE, not copied. A CDP
            # handler armed on this instance keeps a direct reference to these
            # objects, so copying here would silently orphan it: the instance's
            # later events would land in a list nobody reads, while the copy the
            # user does read stops growing. Identity is the contract.
            console_logs=cls.console_logs,
            network_logs=cls.network_logs,
            network_index=cls.network_index,
            page_errors=cls.page_errors,
            capture_console=cls.capture_console,
            capture_network=cls.capture_network,
        )

    @classmethod
    def restore_from(cls, snap: InstanceSnapshot) -> None:
        """Load snapshot into current class-level state."""
        cls.current_instance_id = snap.instance_id
        cls.browser = snap.browser
        cls.tabs = list(snap.tabs)
        cls.active_tab_index = snap.active_tab_index
        cls.owned_targets = snap.owned_targets
        cls.adopted_targets = snap.adopted_targets
        cls.active_lost = snap.active_lost
        cls.current_profile_dir = snap.profile_dir
        cls.current_desc = snap.desc
        cls.current_headless = snap.headless
        cls.current_privacy = snap.privacy
        cls.current_fingerprint = dict(snap.fingerprint)
        cls.current_proxy = snap.proxy
        cls.current_idle_timeout = snap.idle_timeout
        cls.current_last_active = snap.last_active
        cls.current_created_at = snap.created_at
        # Restored by reference for the same reason they are snapshotted by
        # reference — see save_current(). Rebinding to a copy here would make a
        # switch away and back silently lose everything captured in between.
        cls.console_logs = snap.console_logs
        cls.network_logs = snap.network_logs
        cls.network_index = snap.network_index
        cls.page_errors = snap.page_errors
        cls.capture_console = snap.capture_console
        cls.capture_network = snap.capture_network

    @classmethod
    def switch_to(cls, instance_id: str) -> InstanceSnapshot:
        """Make instance_id the current one. Auto-creates if absent."""
        if instance_id == cls.current_instance_id:
            return cls.snapshot_current()
        # Save current to dict
        if cls.browser is not None:
            cls.instances[cls.current_instance_id] = cls.snapshot_current()
        # Load target (or create blank)
        if instance_id in cls.instances:
            snap = cls.instances.pop(instance_id)
        else:
            snap = InstanceSnapshot(instance_id=instance_id)
        cls.reset()  # wipe class-level state first
        cls.restore_from(snap)
        return snap

    @classmethod
    def list_snapshots(cls) -> list[InstanceSnapshot]:
        """All instances including current."""
        all_snaps = list(cls.instances.values())
        # Add current as snapshot
        all_snaps.append(cls.snapshot_current())
        return all_snaps

    @classmethod
    def remove_instance(cls, instance_id: str) -> bool:
        """Remove an instance from dict (not current)."""
        if instance_id == cls.current_instance_id:
            return False
        return cls.instances.pop(instance_id, None) is not None


# Called with a session key when that session ends, for records held outside this module.
SESSION_GONE_HOOKS: list[Callable[[str], None]] = []


def set_session_liveness(check: Optional[Callable[[str], bool]]) -> None:
    """Install the HTTP transport's answer to "does this Mcp-Session-Id still exist"."""
    global _session_is_live
    _session_is_live = check


def _new_session_key() -> str:
    """Key for a new client. A new primary gets back the browser the last one left."""
    global _primary_taken, _session_counter
    if not _primary_taken:
        _primary_taken = True
        snap = _SESSIONS[POOL_SESSION].instances.pop(_SESSIONS[PRIMARY_SESSION].current_instance_id, None)
        if snap is not None:
            token = _current_session.set(PRIMARY_SESSION)
            try:
                BrowserState.restore_from(snap)
            finally:
                _current_session.reset(token)
        return PRIMARY_SESSION
    _session_counter += 1
    key = f"session-{_session_counter}"
    _SESSIONS[key] = _SessionState(current_instance_id=key)
    return key


def _pool_put(instance_id: str, snap: InstanceSnapshot) -> None:
    """Add to the pool without ever overwriting: that would lose a live Chrome's handle."""
    pool = _SESSIONS[POOL_SESSION].instances
    name, n = instance_id, 1
    while name in pool:
        n += 1
        name = f"{instance_id}-orphan{n}"
    snap.instance_id = name
    pool[name] = snap


def _session_gone(key: str) -> None:
    """A client went away: its browsers go to the pool rather than becoming orphans.

    In the pool they stay reachable for the idle reaper, shutdown, and any session
    that wants to claim them.
    """
    global _primary_taken
    state = _SESSIONS.get(key)
    if state is None:
        return
    for name, snap in list(state.instances.items()):
        _pool_put(name, snap)
    state.instances = {}
    token = _current_session.set(key)
    try:
        if state.browser is not None:
            _pool_put(state.current_instance_id, BrowserState.snapshot_current())
    finally:
        _current_session.reset(token)
    # Before the key can be reused: "primary" passes to the next client, which must get
    # the browser it reclaims but not the previous client's requests and snapshots.
    for hook in SESSION_GONE_HOOKS:
        try:
            hook(key)
        except Exception:
            pass
    if key == PRIMARY_SESSION:
        _SESSIONS[PRIMARY_SESSION] = _SessionState()
        _primary_taken = False
    else:
        _SESSIONS.pop(key, None)
