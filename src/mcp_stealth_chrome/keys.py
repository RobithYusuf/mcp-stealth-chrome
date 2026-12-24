"""API keys and proxy logins kept in the macOS Keychain, for whoever would rather not write them in
an MCP config: `mcp-stealth-chrome keys`.

The environment still wins. A key is read when a tool needs it, never at start, and never appears in
a tool result, a settings file or a command line: `security` gets it over stdin, as hexadecimal.
Only the person writes here, with the command; no tool does.

- An API key goes only to its own address: OPENAI_API_KEY kept here is used with the OPENAI_BASE_URL
  kept here, or the provider's default, never with an address from the environment.
- A proxy login belongs to one instance and one proxy. The identity pin holds the proxy without the
  login and says `proxy_login: keychain`; the login goes to that exact proxy or nowhere, and a launch
  that cannot read it is refused rather than started without it.

What this protects from: a key in a config file that is synced, shown on a screen or pasted in a
report. Not from a program running as this user, which can ask `security` as this module does.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

from . import state as _state

SERVICE = "mcp-stealth-chrome-keys"
ENV_TOOL = "MCP_STEALTH_SECURITY_TOOL"  # tests only: a stand-in for /usr/bin/security
TIMEOUT = 30.0  # long enough to answer an unlock dialog
ABSENT = 44  # errSecItemNotFound, as `security` exits
MAX_BYTES = 1500  # `security -i` reads a line of 4096, and hexadecimal doubles it

SECRETS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CAPSOLVER_KEY", "EXA_API_KEY")
# Kept beside their key, because a key must not travel to an address it was not given for.
PLAIN = ("OPENAI_BASE_URL", "OPENAI_MODEL", "ANTHROPIC_MODEL")
NAMES = SECRETS + PLAIN
PROXY = "proxy:"
IN_KEYCHAIN = "keychain"  # the value of a pin's proxy_login


class KeychainError(ValueError):
    """The Keychain could not be used. Never carries a value."""


def available() -> bool:
    return bool(os.environ.get(ENV_TOOL)) or sys.platform == "darwin"


def _tool() -> str:
    return os.environ.get(ENV_TOOL) or "/usr/bin/security"


def _service() -> str:
    """Another data folder has keys of its own."""
    root = _state.data_root()
    if root == _state.HOME / ".mcp-stealth":
        return SERVICE
    return f"{SERVICE}-{hashlib.sha256(str(root).encode()).hexdigest()[:12]}"


def _security(args: list[str], *, stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    if not available():
        raise KeychainError("keys are kept in the macOS Keychain only; here, use the environment")
    try:
        return subprocess.run([_tool(), *args], input=stdin if stdin is not None else "",
                              capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        # `from None`: the exception holds the input.
        raise KeychainError("the Keychain did not answer (is it locked?)") from None
    except OSError as e:
        raise KeychainError(f"`security` could not run ({type(e).__name__})") from None


def _find(account: str, *, value: bool) -> Optional[str]:
    args = ["find-generic-password", "-s", _service(), "-a", account]
    done = _security(args + ["-w"] if value else args)
    if done.returncode == ABSENT:
        return None
    if done.returncode != 0:
        raise KeychainError(f"the Keychain refused to read {account} (security exit {done.returncode})")
    return done.stdout.rstrip("\n") if value else ""


def _store(account: str, value: str) -> None:
    data = value.encode("ascii").hex()
    _security(["-i"], stdin=f'add-generic-password -U -s "{_service()}" -a "{account}" '
                            f'-l "mcp-stealth-chrome: {account}" -X {data}\n')
    # `security -i` does not tell a failed command by its exit code.
    if _find(account, value=True) != value:
        raise KeychainError(f"the Keychain did not keep {account}")


def _delete(account: str) -> bool:
    done = _security(["delete-generic-password", "-s", _service(), "-a", account])
    if done.returncode not in (0, ABSENT):
        raise KeychainError(f"the Keychain refused to remove {account} (security exit {done.returncode})")
    return done.returncode == 0


def has(name: str) -> bool:
    return _find(name, value=False) is not None


def stored(name: str) -> Optional[str]:
    """The value kept for a name, or None: not kept, or no Keychain on this system."""
    return _find(name, value=True) or None if available() else None


def get(name: str) -> Optional[str]:
    """The environment's value, else the Keychain's."""
    return os.environ.get(name) or stored(name)


def clean(name: str, raw: str) -> str:
    """The value as it is kept. Raises ValueError, which never quotes a secret."""
    if name not in NAMES:
        raise ValueError(f"unknown name {name!r}; the names are: {', '.join(NAMES)}")
    value = raw.strip()
    if not value:
        raise ValueError("nothing was given on standard input")
    if not value.isascii() or not value.isprintable() or " " in value:
        raise ValueError(f"{name} must be one word of plain characters")
    if len(value) > MAX_BYTES:
        raise ValueError(f"{name} is longer than {MAX_BYTES} characters")
    if name == "OPENAI_BASE_URL":
        try:
            parts = urlsplit(value)
            good = parts.scheme in ("http", "https") and parts.hostname and "@" not in parts.netloc
        except ValueError:
            good = False
        if not good:
            raise ValueError("OPENAI_BASE_URL must read https://host/path, with no login in it")
    return value


# ── proxy logins ─────────────────────────────────────────────────────────

def split_proxy(url: str) -> tuple[str, Optional[str]]:
    """(the proxy without its login, the login exactly as written or None)."""
    parts = urlsplit(url.strip())
    login, at, host = parts.netloc.rpartition("@")
    return urlunsplit(parts._replace(netloc=host)), login if at else None


def set_proxy(instance_id: str, raw: str) -> str:
    """Pin a proxy with a login to an instance: the login in the Keychain, the rest in the pin.
    Returns the proxy without the login."""
    from . import proxy_relay
    from . import server as _srv
    _srv._validate_instance_id(instance_id)
    url = raw.strip()
    if not url.isascii() or not url.isprintable() or " " in url or '"' in url or "\\" in url:
        raise ValueError("the proxy must be one word of plain characters; write others as %XX")
    if "|" in url or "{" in url:
        raise ValueError("one proxy at a time: no pool (a|b) and no {session}")
    try:
        upstream = proxy_relay.parse(url) if "://" in url else None
    except ValueError:
        upstream = None  # not quoted: "invalid port" would name a piece of a password with a / in it
    # Anything after the host is the rest of a login with an unescaped / ? or # in it.
    parts = urlsplit(url) if upstream else None
    if parts is None or parts.path not in ("", "/") or "?" in url or "#" in url:
        raise ValueError("the proxy must read http://user:password@host:port (or https, socks5), with a "
                         "/, @, # or : inside the login written as %2F, %40, %23 or %3A")
    proxy, login = split_proxy(url)
    kept = json.dumps({"proxy": proxy, "login": login})
    if len(kept) > MAX_BYTES:
        raise ValueError(f"the proxy login is longer than {MAX_BYTES} characters")
    pin = _srv._load_identity(instance_id) or {"instance_id": instance_id, "fingerprint": {}}
    _store(PROXY + instance_id, kept)
    # Another login can leave from another place, so an earlier lookup no longer describes it.
    pin.pop("geo", None)
    _srv._save_identity(instance_id, {**pin, "proxy": proxy, "proxy_login": IN_KEYCHAIN,
                                      "updated_at": int(time.time())})
    return proxy


def remove_proxy(instance_id: str) -> bool:
    """Forget an instance's proxy login, and the pinned proxy with it when it needs that login. True when
    the pinned proxy went. The login goes first: a pin left without it is refused at launch, while a
    login left without its pin would let the next launch out directly."""
    from . import server as _srv
    _srv._validate_instance_id(instance_id)
    _delete(PROXY + instance_id)
    pin = _srv._load_identity(instance_id)
    pinned = bool(pin and pin.get("proxy_login"))
    if pinned:
        for key in ("proxy", "proxy_login", "geo"):
            pin.pop(key, None)
        _srv._save_identity(instance_id, {**pin, "proxy": None, "updated_at": int(time.time())})
    return pinned


def pinned_proxy(instance_id: str, pin: Optional[dict]) -> Optional[str]:
    """The proxy a pin asks for, with its login when that is in the Keychain. Raises KeychainError
    when it cannot be read: a launch then stops instead of going out another way."""
    proxy = (pin or {}).get("proxy")
    if not proxy or not (pin or {}).get("proxy_login"):
        return proxy
    again = f"set it again with `mcp-stealth-chrome keys set-proxy {instance_id}`"
    raw = stored(PROXY + instance_id)
    if raw is None:
        raise KeychainError(f"the login of the proxy pinned to {instance_id!r} is not in the Keychain; {again}")
    try:
        kept = json.loads(raw)
        same, login = kept["proxy"] == proxy, str(kept["login"])
    except (ValueError, KeyError, TypeError):
        same, login = False, ""
    if not same or not login:
        raise KeychainError(f"the login in the Keychain is not for the proxy pinned to {instance_id!r}; {again}")
    parts = urlsplit(proxy)
    return urlunsplit(parts._replace(netloc=f"{login}@{parts.netloc}"))


def check_proxy(instance_id: str) -> dict[str, Any]:
    """Where an instance's pinned proxy leaves from: one request to ipinfo.io through it. Changes nothing."""
    import asyncio

    from . import geo_match
    from . import server as _srv
    _srv._validate_instance_id(instance_id)
    proxy = pinned_proxy(instance_id, _srv._load_identity(instance_id))
    if not proxy:
        raise ValueError(f"no proxy is pinned to {instance_id!r}")
    why = geo_match.single_exit(proxy)
    if why:
        raise ValueError(why)
    started = time.monotonic()
    try:
        found = asyncio.run(geo_match.lookup(proxy))
    except geo_match.GeoLookupFailed as e:
        raise ValueError(str(e)) from None
    return {**{k: found[k] for k in ("ip", "country", "region", "city", "timezone")},
            "elapsed_ms": int((time.monotonic() - started) * 1000)}


# ── the command ──────────────────────────────────────────────────────────

def report() -> list[dict[str, Any]]:
    """Where each name comes from. A secret's value is never in it."""
    rows = []
    for name in NAMES:
        env = bool(os.environ.get(name))
        kept = available() and has(name)
        row: dict[str, Any] = {"name": name, "in_keychain": kept, "in_environment": env}
        if name in PLAIN and kept:
            row["value"] = stored(name)
        rows.append(row)
    return rows


USAGE = """usage: mcp-stealth-chrome keys [list [--json]]
       mcp-stealth-chrome keys set NAME              the value on standard input
       mcp-stealth-chrome keys remove NAME
       mcp-stealth-chrome keys set-proxy INSTANCE    http://user:password@host:port on standard input
       mcp-stealth-chrome keys remove-proxy INSTANCE
       mcp-stealth-chrome keys check-proxy INSTANCE  where it leaves from, asked at ipinfo.io"""


def _ask(prompt: str) -> str:
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass(prompt)
    return sys.stdin.read(64 * 1024)


def cli(argv: list[str]) -> int:
    action, rest = (argv[0], argv[1:]) if argv else ("list", [])
    try:
        if action == "list" and rest in ([], ["--json"]):
            rows = report()
            if rest:
                print(json.dumps({"keys": rows}, indent=2))
                return 0
            for row in rows:
                where = ("environment" if row["in_environment"] else
                         "Keychain" if row["in_keychain"] else "not set")
                print(f"{row['name']:<20} {where}{'  ' + row['value'] if row.get('value') else ''}")
            print("\nAn MCP server's own environment is in its MCP config and is not seen here; it wins there.")
            return 0
        if action == "set" and len(rest) == 1:
            if rest[0] not in NAMES:
                clean(rest[0], "")  # refuse the name before asking for a value
            _store(rest[0], clean(rest[0], _ask(f"{rest[0]}: ")))
            print(f"{rest[0]} is in the Keychain")
            return 0
        if action == "remove" and len(rest) == 1 and rest[0] in NAMES:
            gone = _delete(rest[0])
            print(f"{rest[0]} removed" if gone else f"{rest[0]} was not in the Keychain")
            if gone and rest[0] == "OPENAI_BASE_URL" and has("OPENAI_API_KEY"):
                print("the OPENAI_API_KEY kept here now goes to https://api.openai.com/v1")
            return 0
        if action == "set-proxy" and len(rest) == 1:
            print(f"{rest[0]} uses {set_proxy(rest[0], _ask('proxy with its login: '))}, its login is in the Keychain")
            return 0
        if action == "remove-proxy" and len(rest) == 1:
            print(f"the pinned proxy and its login were removed: {rest[0]} now goes out directly"
                  if remove_proxy(rest[0]) else f"no proxy with a kept login was pinned to {rest[0]}")
            return 0
        if action == "check-proxy" and len(rest) == 1:
            print(json.dumps(check_proxy(rest[0]), indent=2))
            return 0
    except (ValueError, OSError) as e:
        print(f"refused: {e}")
        return 1
    print(USAGE)
    return 2
