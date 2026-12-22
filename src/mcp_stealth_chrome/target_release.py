"""Starting every target a CDP client may hold for the debugger, over a new connection.

A client that attaches with `Target.setAutoAttach(waitForDebuggerOnStart)` holds each new tab,
popup and frame until it sends `Runtime.runIfWaitingForDebugger`. When that client's connection
goes away while the server lives, Chrome keeps a held `window.open` popup (and with it its
opener) frozen (measured, Chrome 157). This releases them: attach, run, detach, for every
target, over a fresh connection. block_ads (adblock.py) and body saving (body_saver.py) both
hold targets and both end with this. It imports nothing of either, nor the adblock package.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
import urllib.request
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

# Targets that can be held: pages, frames and workers. "other", "browser_ui", "tab" and the
# like are Chrome's own.
RELEASE_TYPES = {"page", "iframe", "worker", "shared_worker", "service_worker"}
# Extensions Chrome ships inside itself; a person's own extension is not here. Their service workers
# sleep, and attaching to a sleeping one starts it: 0.3 to 1 s each on a busy Mac, up to 3.4 s of a
# server's exit. The release leaves them out: a worker held by a connection that went away runs at
# once by itself (measured, Chrome 158, 2 of 2), unlike a popup.
BUILT_IN_EXTENSIONS = ("nkeimhogjdpnpccoofpliimaahmaaome", "admccjkmockfdflocgggjfgdacdodkdf",
                       "fignfifoniblkonapihmkfakmlgkbkcf")


def is_built_in(info: dict) -> bool:
    url = str(info.get("url") or "")
    return info.get("type") == "service_worker" and url.startswith(
        tuple(f"chrome-extension://{one}/" for one in BUILT_IN_EXTENSIONS))


# How long an extension's worker keeps a client's session once it runs. Detached in the moment it
# was started, it never registered what it offers: Chrome's "Google" speech voices, which any page
# can list, were missing in 4 of 7 launches (0 of 5 after 2 s, 0 of 5 after 10 s; Chrome 159).
LET_GO_AFTER = 10.0


async def let_go_when_started(send: Callable, sid: str) -> None:
    """Detach from an extension's worker that was just told to run, once it has started: it
    answers an evaluate only then. `send` is the client's own _send. Never raises."""
    with contextlib.suppress(Exception):
        await send("Runtime.evaluate", {"expression": "1"}, sid, timeout=60)
    await asyncio.sleep(LET_GO_AFTER)
    with contextlib.suppress(Exception):
        await send("Target.detachFromTarget", {"sessionId": sid}, wait=False)


# What one target may take (attach, run, detach together) before the release goes on to the next. A target
# that never answers used to spend the whole budget and leave every target after it unreleased.
PER_TARGET_SECONDS = 1.0


def release_targets(ws_url: str, budget: float, progress: dict) -> None:
    """The release itself: attach, Runtime.runIfWaitingForDebugger (a no-op on a running
    target), detach, for every target, scanning again until a pass finds none it has not
    released, since a popup can open meanwhile. Writes what it saw and did into progress."""
    from websockets.sync.client import connect
    ends = time.monotonic() + budget
    next_id = [0]

    class TargetTimeout(TimeoutError):
        """One target spent its own bound; the overall budget may have time left."""

    target_ends = [ends]

    def call(ws, method: str, params: Optional[dict] = None, sid: Optional[str] = None) -> dict:
        next_id[0] += 1
        message: dict[str, Any] = {"id": next_id[0], "method": method, "params": params or {}}
        if sid:
            message["sessionId"] = sid
        ws.send(json.dumps(message))
        while True:
            left = ends - time.monotonic()
            if left <= 0:
                raise TimeoutError("release budget spent")
            mine = target_ends[0] - time.monotonic()
            if mine <= 0:
                raise TargetTimeout("target bound spent")
            try:
                reply = json.loads(ws.recv(timeout=min(left, mine)))
            except TimeoutError:
                if ends - time.monotonic() <= 0:
                    raise
                raise TargetTimeout("target bound spent") from None
            if reply.get("id") == next_id[0]:
                return reply

    lock = progress["lock"]
    with connect(ws_url, max_size=None, open_timeout=max(0.05, min(3.0, budget)),
                 close_timeout=1) as ws:
        tried: set = set()
        while True:
            infos = (call(ws, "Target.getTargets").get("result") or {}).get("targetInfos") or []
            ids = [t.get("targetId") for t in infos
                   if t.get("type") in RELEASE_TYPES and not is_built_in(t)]
            with lock:
                progress["seen"] = list(dict.fromkeys((progress["seen"] or []) + ids))
            new = [i for i in ids if i not in tried]
            if not new:
                break
            for target_id in new:
                tried.add(target_id)
                target_ends[0] = min(ends, time.monotonic() + PER_TARGET_SECONDS)
                try:
                    attached = call(ws, "Target.attachToTarget", {"targetId": target_id, "flatten": True})
                    sid = (attached.get("result") or {}).get("sessionId")
                    if sid:
                        call(ws, "Runtime.runIfWaitingForDebugger", {}, sid)
                        call(ws, "Target.detachFromTarget", {"sessionId": sid})
                    with lock:
                        progress["released"].add(target_id)
                except TargetTimeout:
                    pass  # this one stays in "not released"; the next targets still get their turn
                except TimeoutError:
                    raise
                except Exception:
                    pass
            target_ends[0] = ends
        with lock:
            progress["finished"] = True  # what is left is the close, which changes nothing


def release_every_target(ws_url: str, budget: float,
                         release: Optional[Callable[[str, float, dict], None]] = None,
                         thread_name: str = "cdp-release") -> str:
    """Start every target that may still be held, over a new connection. Bounded as a whole:
    it runs on a thread of its own, so a connect, send, receive or close that never returns
    cannot keep the caller past the budget. Never raises. Returns "" when every target it saw
    was released, or how many and which were not, or that it could not tell which.

    `release` is the routine that does it (release_targets unless a caller binds its own
    name for it, as adblock.py does so its tests can replace it)."""
    progress: dict[str, Any] = {"lock": threading.Lock(), "seen": None, "released": set(),
                                "finished": False, "error": None}
    do_release = release or release_targets

    def run() -> None:
        try:
            do_release(ws_url, budget, progress)
        except Exception as exc:
            with progress["lock"]:
                progress["error"] = f"{type(exc).__name__}: {exc}"[:120]

    worker = threading.Thread(target=run, name=thread_name, daemon=True)
    worker.start()
    worker.join(budget + 0.5)
    with progress["lock"]:
        seen, released = progress["seen"], set(progress["released"])
        finished, error = progress["finished"], progress["error"]
    left = [i for i in (seen or []) if i not in released]
    if finished and not left:
        return ""
    why = error or (f"not finished within {budget:g} s" if worker.is_alive() else "stopped")
    if seen is None:
        return f"could not release held targets ({why}); which are left is unknown, no target list was read"
    shown = ", ".join(left[:10]) + (f" and {len(left) - 10} more" if len(left) > 10 else "")
    return f"could not release every held target ({why}): {len(left)} target(s) not released: {shown}"


def browser_answers(ws_url: str, timeout: float) -> bool:
    """Whether the browser behind ws_url still answers on its debugging port. Blocking."""
    parts = urlsplit(ws_url)
    try:
        with urllib.request.urlopen(f"http://{parts.netloc}/json/version", timeout=timeout) as reply:
            return reply.status == 200
    except Exception:
        return False
