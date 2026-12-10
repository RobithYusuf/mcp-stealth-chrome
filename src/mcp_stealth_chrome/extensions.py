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
import json
from pathlib import Path
from typing import Any, Optional

from . import settings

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


def _problem(folder: Path) -> tuple[Optional[Path], str]:
    """(the folder resolved, "") when it can be offered to Chrome, else (None, why not)."""
    try:
        real = folder.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, "not found"
    if not real.is_dir():
        return None, "not a folder"
    if not (real / "manifest.json").is_file():
        return None, "no manifest.json in it"
    return real, ""


async def load(browser: Any, folders: Optional[tuple] = None) -> str:
    """Load the setting's folders into a browser this server just started. Returns a note for the
    launch result ("" when the setting is empty); never raises."""
    if folders is None:
        folders = tuple(settings.get("extensions") or ())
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

