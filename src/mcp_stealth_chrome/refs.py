"""Snapshot refs held on the server, and the frame walk that produces them.

A ref used to be a ``data-mcp-ref`` attribute written into the page, which any
site script could see through a MutationObserver or a plain attribute check. It
is now an entry in a server-side map: ref -> (CDP connection, backendNodeId). The
snapshot itself runs in an isolated world, so nothing is written to the DOM and
the walk cannot be observed or fooled by page-level JS.

Facts this module is built on, each checked against a real Chrome:

- A cross-origin iframe is its own CDP target (OOPIF) even though nodriver passes
  ``--disable-features=IsolateOrigins,site-per-process``. It is absent from the
  parent's ``Page.getFrameTree`` and needs its own connection.
- Content quads are relative to the viewport of the node's own target: already
  page-global for an in-process frame, but local for an OOPIF. Crossing into an
  OOPIF needs the owner element's content box added, or a click lands elsewhere.
- ``DOM.describeNode`` keeps answering for a node from a previous document. Only
  ``DOM.resolveNode`` + ``isConnected`` proves a node is still usable.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import itertools
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, NamedTuple, Optional

from nodriver import Element, Tab, cdp
from nodriver.core.element import Position

from .quad import QuadPosition

from . import page_masks
from . import self_changes
from .helpers import target_key, transport_lost
from .snapshot import build_snapshot_js
from .state import BrowserState

MAX_FRAMES = 25
_FRAME_TIMEOUT = 5.0
# All child frames together, so that hung ones cannot use up the caller's whole
# timeout and lose the main frame's result along with them.
_CHILD_FRAMES_BUDGET = 12.0
_RESOLVE_TIMEOUT = 10.0
_group_ids = itertools.count(1)

COUNT_KEYS = (
    "matched", "measured", "eligible", "returned", "omitted",
    "hidden_skipped", "offscreen_skipped", "inferred", "inferred_click", "click_scan_cut",
)


# ── frames the walk leaves alone ─────────────────────────────────────────────────
# A page full of ads has dozens of frames that hold an advertisement or a tracking pixel and
# nothing a caller acts on. They are not walked and are reported as one line with a count.
# A frame is one only when its host is on this list (a host, or a name under it), so an
# unknown or first-party host is always walked. The list lives here and nowhere else.
AD_FRAME_HOSTS = (
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "googletagservices.com",
    "adnxs.com", "pubmatic.com", "criteo.com", "criteo.net", "amazon-adsystem.com",
    "rubiconproject.com", "openx.net", "taboola.com", "outbrain.com", "adsrvr.org",
    "casalemedia.com", "indexww.com", "smartadserver.com", "33across.com", "sharethrough.com",
    "teads.tv", "media.net", "adform.net", "bidswitch.net", "contextweb.com", "sovrn.com",
    "lijit.com", "yieldmo.com", "moatads.com", "adsafeprotected.com", "doubleverify.com",
    "scorecardresearch.com", "quantserve.com", "id5-sync.com", "adtechus.com", "advertising.com",
    "mathtag.com", "bluekai.com", "demdex.net", "krxd.net", "rlcdn.com", "tapad.com",
    "360yield.com", "gumgum.com", "3lift.com", "triplelift.com", "connatix.com",
    "mgid.com", "revcontent.com", "adskeeper.com", "zemanta.com", "smaato.net",
)
# Never an ad, whatever its host: a captcha, a payment page or a 3-D Secure step is what a caller
# came to the page for. Checked on the whole URL, before the host list.
_PROTECTED_FRAME = re.compile(
    r"google\.com/recaptcha|recaptcha\.net|hcaptcha\.com|challenges\.cloudflare\.com|"
    r"turnstile|arkoselabs|funcaptcha|geetest|"
    r"stripe\.(?:com|network)|paypal\.com|adyen\.com|braintree|checkout\.com|cardinalcommerce|"
    r"3-?d-?s(?:ecure)?|three-?ds|\bacs\b|payment|/checkout|/pay/|authenticat",
    re.IGNORECASE,
)


def _host_of(url: Any) -> str:
    text = str(url or "")
    if "://" not in text:
        return ""
    return text.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0] \
        .rsplit("@", 1)[-1].split(":", 1)[0].lower().rstrip(".")


def _under(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def ad_frame_host(url: Any, page_url: Any = "") -> str:
    """The list entry a frame's URL matches, or "" when the frame is to be walked.

    "" for every frame without a host (about:blank, srcdoc, data:), for a captcha, payment or
    3-D Secure URL, and for a frame on the page's own site (visiting an ad network's own page
    does not make its frames ads). Only a host under an entry of AD_FRAME_HOSTS answers.
    """
    host = _host_of(url)
    if not host or _PROTECTED_FRAME.search(str(url)):
        return ""
    for domain in AD_FRAME_HOSTS:
        if _under(host, domain):
            page_host = _host_of(page_url)
            if page_host and _under(page_host, domain):
                return ""
            return domain
    return ""


# What Chrome answers for a frame that went away between listing it and reading it.
_GONE_MARKERS = (
    "no frame for given id", "no frame with given id", "no target with given id",
    "cannot find context", "execution context was destroyed", "target closed",
    "no cdp target for this frame",
)


def frame_is_gone(exc: Any) -> bool:
    """True when `exc` says the frame no longer exists (it detached during the walk)."""
    text = f"{exc} {getattr(getattr(exc, 'exception', None), 'description', '')}".lower()
    return any(marker in text for marker in _GONE_MARKERS)


class StaleRefError(ValueError):
    """A ref that can no longer be acted on, with what the caller should do next."""


@dataclass
class RefEntry:
    backend_node_id: int
    conn: Any
    root: Any
    frame_id: str
    frame_label: str = ""
    # (parent connection, owner <iframe> backendNodeId), outermost first, one per
    # OOPIF boundary between the root target and this node.
    owners: tuple = ()


# target key of the root tab -> ref -> entry. Replaced wholesale by each snapshot.
_REF_MAPS: dict[str, dict[str, RefEntry]] = {}
# target key of the root tab -> one past the highest ref number it ever handed out, so that a
# snapshot which keeps earlier refs never gives a new element a number that named another one.
_REF_NEXT: dict[str, int] = {}
# target key of the root tab -> OOPIF target id -> connection.
_FRAME_CONNS: dict[str, dict[str, Tab]] = {}


class World(NamedTuple):
    """An isolated world this module made, and the mark it left in that world's own global."""
    ctx: int
    mark: str


# (connection target key, frame id) -> (loader id, isolated world).
_WORLDS: dict[tuple[str, str], tuple[str, World]] = {}

# A context id is unique only within one renderer process. A cross-site navigation moves the tab
# to a new process, which numbers its contexts again, so a kept id then named another context
# there: an about:blank ad iframe, whose location navigate reported as the page's final_url (8 of
# 8 runs from CNBC to a Kompas article). Each world made here holds a random mark in its global,
# which the page cannot see, and a script run in a kept world checks it first (`guard`).
_MARK_NAME = "__mcpWorldMark"
STALE_WORLD = "mcp-stale-world: the kept isolated world belongs to another document"

# A closed shadow root is out of reach of every script, the isolated world's too: a hosted card
# field keeps its <input> in one, so the snapshot listed nothing in the frame and the field could
# only be used by position, where a layout shift sent three clicks into a <div> (PXP checkout,
# Ego Lite's snapshot read the same field from the accessibility tree). CDP's DOM domain sees
# closed roots (describeNode pierce=True). Each one is resolved into the frame's isolated world
# and handed to the walker through a Map on that world's own global, which the page cannot see.
# Only documents of at most this many elements are read whole, so a large page pays nothing.
try:
    CLOSED_PROBE_MAX_NODES = int(os.environ.get("MCP_STEALTH_CLOSED_PROBE_MAX_NODES", "5000"))
except ValueError:
    CLOSED_PROBE_MAX_NODES = 5000
_CLOSED_HANDED: dict[tuple, set] = {}
_REGISTER_CLOSED_JS = ("function() { const m = globalThis.__mcpClosedRoots"
                       " || (globalThis.__mcpClosedRoots = new Map()); m.set(this.host, this); }")


def _closed_root_ids(node: Any) -> list[Any]:
    """Backend ids of the closed shadow roots in one document, not those of its child frames,
    which are walked on their own (content_document is not followed)."""
    found, stack = [], [node]
    while stack:
        current = stack.pop()
        for shadow in getattr(current, "shadow_roots", None) or []:
            if shadow.shadow_root_type == cdp.dom.ShadowRootType.CLOSED:
                found.append(shadow.backend_node_id)
            stack.append(shadow)
        stack.extend(getattr(current, "children", None) or [])
    return found


async def _hand_over_closed_roots(conn: Any, context_id: int, frame: Any, group: str,
                                  limit: Optional[int] = None) -> int:
    """Put this frame's closed shadow roots where the walker in `context_id` finds them.
    Returns how many the document has; 0 when there are none or it is too large to read whole (`limit` raises the
    size: page masks look at larger documents than a snapshot does)."""
    size, exc = await conn.send(cdp.runtime.evaluate(
        "document.getElementsByTagName('*').length", context_id=context_id, return_by_value=True))
    cap = CLOSED_PROBE_MAX_NODES if limit is None else limit
    if exc is not None or not isinstance(size.value, int) or size.value > cap:
        return 0
    doc, exc = await conn.send(cdp.runtime.evaluate(
        "document", context_id=context_id, object_group=group))
    if exc is not None or doc.object_id is None:
        return 0
    tree = await conn.send(cdp.dom.describe_node(object_id=doc.object_id, depth=-1, pierce=True))
    ids = _closed_root_ids(tree)
    if not ids:
        return 0
    if len(_CLOSED_HANDED) > 256:
        _CLOSED_HANDED.clear()
    handed = _CLOSED_HANDED.setdefault((target_key(conn), str(frame.id_), context_id), set())
    for backend_id in ids:
        if backend_id in handed:
            continue
        shadow = await conn.send(cdp.dom.resolve_node(
            backend_node_id=backend_id, execution_context_id=context_id, object_group=group))
        if shadow.object_id is None:
            continue
        await conn.send(cdp.runtime.call_function_on(
            _REGISTER_CLOSED_JS, object_id=shadow.object_id, object_group=group))
        handed.add(backend_id)
    return len(ids)


# What a person can press although nothing shows it: no role, no pointer cursor, only a listener a script added.
PRESS_EVENTS = ("click", "mousedown", "pointerdown")
MAX_LISTENERS = 1500
_REGISTER_HEARD_JS = "function(...els) { globalThis.__mcpHeard = new WeakSet(els.filter(e => e && e.nodeType === 1)); }"


async def _hand_over_listeners(conn: Any, context_id: int, group: str) -> bool:
    """Tell the walker in `context_id` which elements have a listener for a press (screenshot(marks=True)).
    Chrome lists them in one call, 1 to 11 ms on real pages, and only through an object of the page's own world: asked
    with the isolated world's document it returns none. The page sees nothing of it. False: not all are known."""
    try:
        doc, exc = await conn.send(cdp.runtime.evaluate("document", context_id=context_id, object_group=group))
        if exc is not None or doc.object_id is None:
            return False
        node = await conn.send(cdp.dom.describe_node(object_id=doc.object_id))
        own = await conn.send(cdp.dom.resolve_node(backend_node_id=node.backend_node_id, object_group=group))
        heard = await conn.send(cdp.dom_debugger.get_event_listeners(own.object_id, depth=-1, pierce=True))
        ids = list(dict.fromkeys(x.backend_node_id for x in heard if x.type_ in PRESS_EVENTS and x.backend_node_id))
        found = await asyncio.gather(*(conn.send(cdp.dom.resolve_node(
            backend_node_id=i, execution_context_id=context_id, object_group=group)) for i in ids[:MAX_LISTENERS]),
            return_exceptions=True)       # a node of a child frame fails here; that frame is walked on its own
        await conn.send(cdp.runtime.call_function_on(
            _REGISTER_HEARD_JS, object_id=doc.object_id, object_group=group,
            arguments=[cdp.runtime.CallArgument(object_id=o.object_id) for o in found
                       if not isinstance(o, BaseException) and o.object_id]))
        return len(ids) <= MAX_LISTENERS
    except Exception as exc:
        if transport_lost(str(exc)):
            raise
        return False


async def _closed_roots_or_zero(conn: Any, context_id: int, frame: Any, group: str) -> int:
    """The probe is an addition: when it fails the walk goes on as before, and a frame left
    blank is still reported as one that may keep its content in a closed root."""
    try:
        return await _hand_over_closed_roots(conn, context_id, frame, group)
    except Exception:
        return 0


async def frame_offset(owners: tuple) -> tuple[float, float]:
    """Translation from an OOPIF's viewport to the root viewport."""
    dx = dy = 0.0
    for parent, owner_backend in owners:
        box = await parent.send(cdp.dom.get_box_model(backend_node_id=owner_backend))
        dx += box.content[0]
        dy += box.content[1]
    return dx, dy


class RefElement(Element):
    """An Element that reports root-viewport coordinates wherever it lives.

    Every tool positioning the mouse does so through get_position() and the root
    tab, so correcting the position here fixes all of them for OOPIF content.

    The entry lives on `_ref_entry` because Element.__setattr__ forwards any name
    without a leading underscore to the HTML attributes, silently.
    """

    _ref_entry: Optional[RefEntry] = None

    @property
    def ref_entry(self) -> Optional[RefEntry]:
        return self._ref_entry

    async def get_position(self, abs: bool = False):
        pos = await super().get_position(abs)
        entry = self.ref_entry
        if pos is None or entry is None or not entry.owners:
            return pos
        dx, dy = await frame_offset(entry.owners)
        if isinstance(pos, QuadPosition):
            return pos.translated(dx, dy)
        return Position([
            pos.left + dx, pos.top + dy,
            pos.right + dx, pos.top + dy,
            pos.right + dx, pos.bottom + dy,
            pos.left + dx, pos.bottom + dy,
        ])


def _ref_range(refs: dict[str, RefEntry]) -> str:
    if not refs:
        return "none"
    highest = max(int(ref[1:]) for ref in refs)
    if highest == len(refs) - 1:
        return f"e0..e{highest}"
    return f"{len(refs)} refs up to e{highest}, with gaps"


async def resolve_ref(ref: str, tab: Optional[Tab] = None) -> RefElement:
    """Turn a snapshot ref into a live element, or say exactly why it cannot be."""
    tab = tab if tab is not None else BrowserState.active_tab()
    refs = _REF_MAPS.get(target_key(tab))
    if refs is None:
        raise StaleRefError(
            f"ref {ref} is unknown: no snapshot has been taken on this tab — "
            "call browser_snapshot first."
        )
    entry = refs.get(ref)
    if entry is None and not refs:
        # "(none)" left an agent blaming the click before it: a filtered snapshot that
        # matched nothing (role="option" on a list with no roles) had replaced every ref.
        raise StaleRefError(
            f"ref {ref} is gone: the latest snapshot of this tab listed no elements, and "
            "every snapshot replaces all refs, so it left none. Take a new browser_snapshot "
            "(without the filters that matched nothing) and use a ref from it."
        )
    if entry is None:
        raise StaleRefError(
            f"ref {ref} is not in the latest snapshot of this tab "
            f"({_ref_range(refs)}). Every snapshot replaces all refs — "
            "use one from the most recent browser_snapshot."
        )

    async def _load() -> RefElement:
        node = await entry.conn.send(
            cdp.dom.describe_node(backend_node_id=entry.backend_node_id, depth=-1)
        )
        # tree=node: Element.get_position reads .parent, which raises with no tree.
        el = RefElement(node, entry.conn, tree=node)
        el._ref_entry = entry
        connected = await apply_isolated(el, "(e) => e.isConnected")
        if connected is not True:
            raise LookupError("the element was removed from the document")
        return el

    try:
        return await asyncio.wait_for(_load(), timeout=_RESOLVE_TIMEOUT)
    except asyncio.TimeoutError:
        raise StaleRefError(
            f"ref {ref} did not answer within {_RESOLVE_TIMEOUT:.0f}s — its frame may "
            "be gone. Take a new browser_snapshot."
        ) from None
    except Exception as exc:
        if entry.conn is tab and transport_lost(str(exc)):
            raise
        raise StaleRefError(
            f"ref {ref} is stale: the element no longer exists ({exc}). The page "
            "changed or navigated — take a new browser_snapshot."
        ) from exc


def forget_refs(tab_keys) -> None:
    """Drop everything held for root tabs that no longer exist."""
    for key in tab_keys:
        _REF_MAPS.pop(key, None)
        _REF_NEXT.pop(key, None)
        conns = _FRAME_CONNS.pop(key, {})
        owners = {key, *conns}
        for world_key in [w for w in _WORLDS if w[0] in owners]:
            _WORLDS.pop(world_key, None)
        for conn in conns.values():
            _close_soon(conn)


def _close_soon(conn: Any) -> None:
    try:
        asyncio.get_running_loop().create_task(close_connection(conn))
    except RuntimeError:
        pass


async def close_connection(conn: Any) -> None:
    """Close a CDP connection without touching the browser process."""
    # nodriver renamed this: disconnect() up to 0.48, aclose() from 0.50.
    close = getattr(conn, "aclose", None) or getattr(conn, "disconnect", None)
    try:
        if close is not None:
            await close()
    except Exception:
        pass


async def _frame_conn(root: Tab, frame_id: str) -> Optional[Tab]:
    """Connection to the OOPIF target hosting frame_id. None when there is none."""
    root_key = target_key(root)
    conns = _FRAME_CONNS.setdefault(root_key, {})
    if frame_id in conns:
        return conns[frame_id]
    targets = await root.send(cdp.target.get_targets())
    info = next(
        (t for t in targets if str(t.target_id) == str(frame_id) and t.type_ == "iframe"),
        None,
    )
    if info is None:
        return None
    browser = root.browser
    conn = _connect_to_target(browser, info)
    conns[frame_id] = conn
    return conn


def _connect_to_target(browser: Any, info: Any) -> Tab:
    """A connection to one CDP target, on whichever design this nodriver has.

    Up to 0.48 a Tab is built from its own /devtools/page/<id> URL. From 0.50 it opens the
    browser endpoint and attaches to the target as a session, with the Browser as parent.
    """
    if "websocket_url" in inspect.signature(Tab.__init__).parameters:
        return Tab(
            f"ws://{browser.config.host}:{browser.config.port}/devtools/page/{info.target_id}",
            target=info,
            browser=browser,
        )
    return Tab(target=info, parent=browser, auto_attach=False)


def _flatten_frames(node: Any) -> list[Any]:
    frames = [node.frame]
    for child in node.child_frames or []:
        frames.extend(_flatten_frames(child))
    return frames


async def _new_world(conn: Any, frame_id: Any) -> World:
    ctx = await conn.send(cdp.page.create_isolated_world(frame_id=cdp.page.FrameId(str(frame_id))))
    mark = secrets.token_hex(8)
    _result, exc = await conn.send(cdp.runtime.evaluate(
        f"globalThis.{_MARK_NAME} = {json.dumps(mark)}; 1", context_id=ctx, return_by_value=True))
    if exc is not None:
        raise RuntimeError(f"could not mark the isolated world: {exc.text}")
    if str(frame_id) == str(getattr(getattr(conn, "target", None), "target_id", "")):
        with contextlib.suppress(Exception):  # the page's top document only: it may have 60 ad frames
            await conn.send(cdp.runtime.evaluate(self_changes.WATCH_JS, context_id=ctx))
    return World(ctx, mark)


def guard(expression: str, world: World) -> str:
    """The expression, run only when its context is still the world it was made as. The check is
    a statement of its own, so the script's value stays the expression's, statements included."""
    return (f"if (globalThis.{_MARK_NAME} !== {json.dumps(world.mark)}) "
            f"throw new Error({json.dumps(STALE_WORLD)});\n{expression}")


def guard_function(js_function: str, world: World) -> str:
    """A function declaration for Runtime.callFunctionOn, checked the same way."""
    body = js_function.strip().rstrip(";")
    return (f"function(...args) {{ if (globalThis.{_MARK_NAME} !== {json.dumps(world.mark)}) "
            f"throw new Error({json.dumps(STALE_WORLD)}); return ({body}\n).apply(this, args); }}")


def _is_stale(exc: Any) -> bool:
    detail = getattr(getattr(exc, "exception", None), "description", None) or getattr(exc, "text", "") or ""
    return STALE_WORLD in str(detail)


async def _isolated_world(conn: Any, frame: Any) -> int:
    key = (target_key(conn), str(frame.id_))
    cached = _WORLDS.get(key)
    if cached and cached[0] == str(frame.loader_id):
        return cached[1].ctx
    world = await _new_world(conn, frame.id_)
    _WORLDS[key] = (str(frame.loader_id), world)
    return world.ctx


def _world_of(el: Any) -> tuple[Any, str]:
    """The connection and frame an element lives in."""
    entry: Optional[RefEntry] = getattr(el, "ref_entry", None)
    conn = entry.conn if entry is not None else el.tab
    # In Chrome the main frame's id is its target's id, for a page and for an OOPIF alike.
    frame_id = entry.frame_id if entry is not None and entry.frame_id else str(conn.target.target_id)
    return conn, str(frame_id)


async def _world_context(conn: Any, frame_id: str, fresh: bool = False) -> World:
    """The isolated world of a frame, without asking for the frame tree first.

    A world kept from before a navigation is gone, or its id now names another context of the
    tab's new process. Run scripts in it through `guard`/`guard_function`: either case then
    fails, and the caller asks again with fresh=True. The empty loader id makes the snapshot,
    which knows the real one, replace this entry rather than trust it.
    """
    key = (target_key(conn), frame_id)
    cached = _WORLDS.get(key)
    if cached and not fresh:
        return cached[1]
    world = await _new_world(conn, frame_id)
    _WORLDS[key] = ("", world)
    return world


async def apply_isolated(el: Any, js_function: str, *, allow_page_world: bool = True) -> Any:
    """Element.apply in the frame's isolated world, by value. Raises when the script throws.

    Element.apply runs in the page's own world, where the page can have replaced
    getBoundingClientRect, elementFromPoint or getComputedStyle with its own and so watch
    every hit test: 18 such calls for one click. The DOM is shared between the worlds and
    the page's replacements are not, so the answers are the same and the page sees nothing.
    Falls back to the page's world when the isolated one cannot be used, unless allow_page_world
    is False (a script that leaves something behind for a moment): then it raises.
    """
    try:
        conn, frame_id = _world_of(el)
    except Exception:
        if not allow_page_world:
            raise
        return await el.apply(js_function)
    for fresh in (False, True):
        group = new_object_group()
        try:
            world = await _world_context(conn, frame_id, fresh)
            remote = await conn.send(cdp.dom.resolve_node(
                backend_node_id=el.backend_node_id, object_group=group, execution_context_id=world.ctx))
            result, exc = await conn.send(cdp.runtime.call_function_on(
                guard_function(js_function, world), object_id=remote.object_id,
                arguments=[cdp.runtime.CallArgument(object_id=remote.object_id)],
                return_by_value=True,
            ))
        except Exception:
            continue
        finally:
            await release_group(conn, group)
        if exc is not None and _is_stale(exc):
            continue
        if exc is not None:
            detail = getattr(exc.exception, "description", None) if exc.exception else None
            raise RuntimeError(detail or exc.text or "script threw")
        return result.value
    if not allow_page_world:
        raise RuntimeError("the frame's isolated world could not be used")
    return await el.apply(js_function)


async def evaluate_isolated(tab: Any, expression: str, *, allow_page_world: bool = True) -> Any:
    """Evaluate in the isolated world of a tab's main frame, by value.

    For reading the page without calling anything the page can have replaced. Falls back
    to the page's world when the isolated one cannot be used.
    """
    for fresh in (False, True):
        try:
            world = await _world_context(tab, str(tab.target.target_id), fresh)
            result, exc = await tab.send(cdp.runtime.evaluate(
                guard(expression, world), context_id=world.ctx, return_by_value=True))
        except Exception:
            continue
        if exc is not None and _is_stale(exc):
            continue
        if exc is not None:
            detail = getattr(exc.exception, "description", None) if exc.exception else None
            raise RuntimeError(detail or exc.text or "script threw")
        return result.value
    if not allow_page_world:
        raise RuntimeError("could not access the document in an isolated world")
    value = await tab.evaluate(expression, return_by_value=True)
    return value.value if hasattr(value, "value") and not isinstance(value, str) else value


async def evaluate_in_frame_world(conn: Any, frame_id: str, expression: str) -> Any:
    """Evaluate in the isolated world of one frame of a connection, by value.

    `conn` is the tab for a frame of the page's own process (a same-origin iframe) or the
    connection of an out-of-process frame. Unlike evaluate_isolated it never falls back to the
    page's world, and it raises when the frame or its world is gone.
    """
    last: Exception = RuntimeError("could not access the frame in an isolated world")
    for fresh in (False, True):
        try:
            world = await _world_context(conn, str(frame_id), fresh)
            result, exc = await conn.send(cdp.runtime.evaluate(
                guard(expression, world), context_id=world.ctx, return_by_value=True))
        except Exception as error:
            last = error
            continue
        if exc is not None and _is_stale(exc):
            continue
        if exc is not None:
            detail = getattr(exc.exception, "description", None) if exc.exception else None
            raise RuntimeError(detail or exc.text or "script threw")
        return result.value
    raise last


async def frame_at_point(tab: Any, x: float, y: float) -> tuple[Any, str] | None:
    """The deepest frame under root-viewport (x, y) as (connection, frame id); None for the page's own.

    A same-origin iframe is a frame of the tab's own connection, and the node found at the point
    is inside it. A cross-origin iframe is its own target: the node found is the owner <iframe>,
    and the point is then asked again in that target, in its own coordinates. Raises when a frame
    under the point cannot be reached (its target has no connection), so the caller can say so.
    """
    conn: Any = tab
    px, py = float(x), float(y)
    deepest: tuple[Any, str] | None = None
    for _ in range(6):
        sx, sy = json.loads(await evaluate_in_frame_world(
            conn, str(conn.target.target_id), "JSON.stringify([window.scrollX, window.scrollY])"))
        located = await conn.send(cdp.dom.get_node_for_location(
            int(px + sx), int(py + sy), include_user_agent_shadow_dom=False))
        backend, frame_id = located[0], str(located[1])
        if frame_id != str(conn.target.target_id):
            deepest = (conn, frame_id)
        node = await conn.send(cdp.dom.describe_node(backend_node_id=backend))
        child = str(node.frame_id) if node.frame_id else ""
        if (node.local_name or node.node_name or "").lower() != "iframe" or not child:
            return deepest
        child_conn = await _frame_conn(tab, child)
        if child_conn is None:
            # An iframe in this process: its document is the next frame down, and the node
            # found at the point was the iframe element itself (nothing under it was hit).
            return (conn, child)
        box = await conn.send(cdp.dom.get_box_model(backend_node_id=backend))
        px, py = px - box.content[0], py - box.content[1]
        conn, deepest = child_conn, (child_conn, child)
    return deepest


async def _props(conn: Any, object_id: Any) -> dict[str, Any]:
    result = await conn.send(cdp.runtime.get_properties(object_id, own_properties=True))
    return {p.name: p.value for p in result[0] if p.value is not None}


def new_object_group() -> str:
    """A group of its own for one operation: releasing a shared one frees the handles
    of whatever else is running."""
    return f"mcp-{next(_group_ids)}"


async def release_group(conn: Any, group: str) -> None:
    try:
        await conn.send(cdp.runtime.release_object_group(group))
    except Exception:
        pass


async def evaluate_parts(conn: Any, expression: str, object_group: str, **kwargs: Any) -> dict[str, Any]:
    """Evaluate an expression returning an object, keeping its properties as handles.

    This is how an element crosses from JS to the server without being tagged in
    the DOM: the handle IS the reference. The caller releases object_group.
    """
    remote, exc = await conn.send(cdp.runtime.evaluate(
        expression, object_group=object_group, return_by_value=False, **kwargs,
    ))
    if exc is not None:
        detail = getattr(exc.exception, "description", None) if exc.exception else None
        raise RuntimeError(detail or exc.text or "script threw")
    if remote.object_id is None:
        raise ValueError(f"script returned no object: {remote.value!r}")
    return await _props(conn, remote.object_id)


async def _backend_ids(conn: Any, array_handle: Any) -> list[Optional[Any]]:
    """One describeNode per element, concurrently. None marks a failed lookup."""
    if array_handle is None or array_handle.object_id is None:
        return []
    items = await _props(conn, array_handle.object_id)
    handles = [items[str(i)] for i in range(sum(1 for k in items if k.isdigit()))]
    nodes = await asyncio.gather(
        *(conn.send(cdp.dom.describe_node(object_id=h.object_id)) for h in handles),
        return_exceptions=True,
    )
    return [None if isinstance(n, BaseException) else n for n in nodes]


_OWNERS_JS = """(() => {
  const acc = [];
  const visit = (root) => {
    root.querySelectorAll('iframe, frame').forEach((f) => acc.push(f));
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = w.nextNode())) if (n.shadowRoot) visit(n.shadowRoot);
  };
  visit(document);
  return {owners: acc};
})()"""


async def frame_world(conn: Any, frame: Any) -> int:
    """An isolated world for one frame, reused until the frame navigates."""
    return await _isolated_world(conn, frame)


async def all_frames(tab: Tab) -> list[dict]:
    """Every frame under a tab with the connection that can reach it.

    Page.getFrameTree stops at process boundaries, so each frame's <iframe> owners
    are checked for frames the tree did not list. A frame that cannot be reached is
    listed with conn=None and its scan_error rather than left out.
    """
    out: list[dict] = []

    async def visit(conn: Any, base_depth: int) -> None:
        async def walk(node: Any, depth: int, local_ids: set[str]) -> None:
            record = {"conn": conn, "frame": node.frame, "depth": depth, "scan_error": None}
            out.append(record)
            remote_ids: list[str] = []
            group = new_object_group()
            try:
                ctx = await _isolated_world(conn, node.frame)
                parts = await evaluate_parts(conn, _OWNERS_JS, group, context_id=ctx)
                owners = await _backend_ids(conn, parts.get("owners"))
                remote_ids = [
                    str(o.frame_id) for o in owners
                    if o is not None and o.frame_id and str(o.frame_id) not in local_ids
                ]
            except Exception as exc:
                # Frames under this one may exist and go unlisted, so it is reported.
                record["scan_error"] = str(exc)[:160] or type(exc).__name__
            finally:
                await release_group(conn, group)
            for child in node.child_frames or []:
                await walk(child, depth + 1, local_ids)
            for frame_id in remote_ids:
                try:
                    child_conn = await _frame_conn(tab, frame_id)
                    if child_conn is None:
                        raise LookupError("no CDP target for this frame")
                    await asyncio.wait_for(visit(child_conn, depth + 1), _FRAME_TIMEOUT)
                except Exception as exc:
                    out.append({"conn": None, "frame": None, "frame_id": frame_id,
                                "depth": depth + 1,
                                "scan_error": str(exc)[:160] or type(exc).__name__})

        tree = await conn.send(cdp.page.get_frame_tree())
        ids = {str(f.id_) for f in _flatten_frames(tree)}
        await walk(tree, base_depth, ids)

    await visit(tab, 0)
    return out


def parse_frame_payload(raw: Any) -> dict:
    """Validate what the snapshot script returned for one frame."""
    try:
        payload = raw if isinstance(raw, dict) else json.loads(raw)
    except (TypeError, json.JSONDecodeError) as e:
        raise ValueError(f"snapshot script returned invalid JSON: {e}") from None
    if not isinstance(payload, dict):
        raise ValueError("snapshot script returned an invalid element list")
    if payload.get("ok") is False:
        raise ValueError(payload.get("error") or "snapshot script refused the scope")
    elements = payload.get("elements")
    if not isinstance(elements, list) or any(not isinstance(e, dict) for e in elements):
        raise ValueError("snapshot script returned an invalid element list")
    return payload


@dataclass
class SnapshotWalk:
    elements: list[dict] = field(default_factory=list)
    refs: dict[str, RefEntry] = field(default_factory=dict)
    counts: dict[str, Any] = field(default_factory=lambda: {
        **{k: 0 for k in COUNT_KEYS},
        "truncated": False,
        "excluded": {"unnamed_decorative": 0, "role": 0, "name": 0, "label": 0, "inferred_cap": 0,
                     "clickable_cap": 0},
        "container": {"requested": False, "selector": "", "matched": 0, "found": False},
        "unresolved": 0,
    })
    frames: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    skipped: int = 0
    # Frames that detached between listing and reading: gone, not failed to measure.
    gone: int = 0
    # Ad and tracker frames left unwalked, by the AD_FRAME_HOSTS entry they matched.
    ads: dict[str, int] = field(default_factory=dict)
    loaders: list[str] = field(default_factory=list)
    # ref -> (connection, frame, document, backend node): the same element keeps this across walks.
    idents: dict[str, tuple] = field(default_factory=dict)
    # ident -> ref to hand out again (changes_only); None numbers the list e0.. as walked.
    keep: Optional[dict] = None
    next_ref: int = 0
    # The page's text as lines, and the lines of its alert, status and live regions.
    lines: list[str] = field(default_factory=list)
    live: list[str] = field(default_factory=list)
    text_cut: bool = False
    # frame id -> where its <iframe> sits in the parent (_fca region, _fch heading), for
    # telling identical rows of different frames apart.
    frame_where: dict[str, dict[str, str]] = field(default_factory=dict)

    def doc_token(self) -> str:
        return "|".join(self.loaders)


def _merge_counts(walk: SnapshotWalk, payload: dict) -> None:
    counts = walk.counts
    for key in COUNT_KEYS:
        counts[key] += int(payload.get(key) or 0)
    counts["truncated"] = counts["truncated"] or bool(payload.get("truncated"))
    for key, value in (payload.get("excluded") or {}).items():
        counts["excluded"][key] = counts["excluded"].get(key, 0) + int(value or 0)
    container = payload.get("container") or {}
    merged = counts["container"]
    merged["requested"] = merged["requested"] or bool(container.get("requested"))
    merged["selector"] = container.get("selector") or merged["selector"]
    merged["matched"] += int(container.get("matched") or 0)
    merged["found"] = merged["found"] or bool(container.get("found"))


async def _walk_frame(
    root: Any, conn: Any, frame: Any, owners: tuple, options: dict,
    walk: SnapshotWalk, is_root: bool,
) -> list[tuple[Any, Any]]:
    """Measure one frame into `walk`; return its (owner backend id, frame id) pairs."""
    budget = None
    if options["max_elements"] > 0:
        budget = max(0, options["max_elements"] - len(walk.elements))
    expression = build_snapshot_js(options, budget=budget)
    group = new_object_group()
    context_id: Optional[int] = None
    try:
        try:
            context_id = await _isolated_world(conn, frame)
            closed = await _closed_roots_or_zero(conn, context_id, frame, group)
            if options.get("marks") and not await _hand_over_listeners(conn, context_id, group):
                walk.counts["listeners_unread"] = 1
            parts = await evaluate_parts(conn, expression, group, context_id=context_id)
        except Exception as exc:
            # A cached world dies with its execution context; rebuild it once.
            _WORLDS.pop((target_key(conn), str(frame.id_)), None)
            if context_id is None or transport_lost(str(exc)):
                raise
            context_id = await _isolated_world(conn, frame)
            closed = await _closed_roots_or_zero(conn, context_id, frame, group)
            if options.get("marks") and not await _hand_over_listeners(conn, context_id, group):
                walk.counts["listeners_unread"] = 1
            parts = await evaluate_parts(conn, expression, group, context_id=context_id)
        payload_handle = parts.get("json")
        payload = parse_frame_payload(payload_handle.value if payload_handle else None)
        nodes = await _backend_ids(conn, parts.get("els"))
        owner_nodes = await _backend_ids(conn, parts.get("owners"))
    finally:
        await release_group(conn, group)

    label = "" if is_root else f"f{len(walk.frames)}"
    record = {"label": label or "main", "url": str(frame.url or "")[:200],
              "matched": int(payload.get("matched") or 0),
              "ready_state": str(payload.get("ready_state") or "")}
    scope = payload.get("container") or {}
    if scope.get("requested"):
        # Per frame, so the report can name the frames a container_selector left empty.
        record["scope_matched"] = int(scope.get("matched") or 0)
    walk.frames.append(record)
    walk.loaders.append(str(frame.loader_id))
    _merge_counts(walk, payload)
    walk.counts["closed_roots"] = walk.counts.get("closed_roots", 0) + closed
    entries = payload["elements"]
    if len(nodes) != len(entries):
        raise ValueError(
            f"snapshot returned {len(entries)} elements but {len(nodes)} handles"
        )
    walk.lines += payload.get("lines") or []
    walk.live += payload.get("live") or []
    walk.text_cut = walk.text_cut or bool(payload.get("text_cut"))
    walk.counts["masked"] = walk.counts.get("masked", 0) + int(payload.get("masked") or 0)
    boxed = await page_masks.boxed_nodes(conn, nodes, owners, options)
    for index, (entry, node) in enumerate(zip(entries, nodes)):
        if index in boxed:
            # Inside a box the person hid: counted, never given a ref.
            walk.counts["masked"] += 1
            walk.counts["returned"] -= 1
            continue
        if node is None:
            # The element vanished between the walk and the lookup. Counted, so the
            # report still accounts for it, and never given a ref that cannot work.
            walk.counts["unresolved"] += 1
            walk.counts["returned"] -= 1
            continue
        ident = (target_key(conn), str(frame.id_), str(frame.loader_id), node.backend_node_id)
        if walk.keep is None:
            ref = f"e{len(walk.elements)}"
        else:
            ref = walk.keep.pop(ident, None)
            if ref is None:
                ref = f"e{walk.next_ref}"
                walk.next_ref += 1
        entry["ref"] = ref
        walk.idents[ref] = ident
        if label:
            entry["frame"] = label
            entry.update(walk.frame_where.get(str(frame.id_), {}))
        walk.elements.append(entry)
        walk.refs[ref] = RefEntry(
            backend_node_id=node.backend_node_id, conn=conn, root=root,
            frame_id=str(frame.id_), frame_label=label, owners=owners,
        )
    inherited = walk.frame_where.get(str(frame.id_), {})
    owner_ctx = payload.get("owner_ctx") or []
    pairs = []
    for index, node in enumerate(owner_nodes):
        if node is None or not node.frame_id:
            continue
        pair = owner_ctx[index] if index < len(owner_ctx) else []
        region, heading = (list(pair) + ["", ""])[:2] if isinstance(pair, list) else ("", "")
        where = {"_fca": region or inherited.get("_fca", ""),
                 "_fch": heading or inherited.get("_fch", "")}
        walk.frame_where[str(node.frame_id)] = {k: v for k, v in where.items() if v}
        pairs.append((node.backend_node_id, str(node.frame_id)))
    return pairs


async def collect_snapshot(tab: Tab, options: dict, keep: Optional[dict] = None) -> SnapshotWalk:
    """Walk the tab's frames and return elements plus their server-side refs.

    The main frame failing is an error. A child frame failing is not — it is
    recorded in `failed` and reported, so a page never reads as having nothing in
    a frame that simply could not be measured.
    """
    root_key = target_key(tab)
    walk = SnapshotWalk(keep=None if keep is None else dict(keep), next_ref=_REF_NEXT.get(root_key, 0))
    options = await page_masks.snapshot_options_async(tab, options)
    used_conns: set[str] = set()
    deadline = time.monotonic() + _CHILD_FRAMES_BUDGET
    page = {"url": ""}
    target_urls: dict[str, str] = {}

    async def _is_ad_target(frame_id: str) -> bool:
        """Whether the frame's own CDP target is an ad frame, judged before connecting to it."""
        if not target_urls:
            try:
                for t in await asyncio.wait_for(tab.send(cdp.target.get_targets()), _FRAME_TIMEOUT):
                    target_urls[str(t.target_id)] = str(getattr(t, "url", "") or "")
            except Exception:
                target_urls["?"] = ""
        host = ad_frame_host(target_urls.get(str(frame_id), ""), page["url"])
        if host:
            walk.ads[host] = walk.ads.get(host, 0) + 1
        return bool(host)

    async def visit(conn: Any, owners: tuple) -> None:
        tree = await asyncio.wait_for(conn.send(cdp.page.get_frame_tree()), _FRAME_TIMEOUT)
        frames = _flatten_frames(tree)
        local_ids = {str(f.id_) for f in frames}
        if conn is tab:
            page["url"] = str(frames[0].url or "")
        oopifs: list[tuple[Any, str]] = []
        ad_ids: set[str] = set()
        for frame in frames:
            is_root = conn is tab and frame is frames[0]
            if not is_root and not options.get("include_frames", True):
                continue
            if not is_root:
                # An ad frame, and whatever sits inside one, is counted and left alone.
                parent = str(getattr(frame, "parent_id", "") or "")
                host = ad_frame_host(frame.url, page["url"])
                if host or parent in ad_ids:
                    ad_ids.add(str(frame.id_))
                    walk.ads[host or "(inside an ad frame)"] = walk.ads.get(
                        host or "(inside an ad frame)", 0) + 1
                    continue
            remaining = deadline - time.monotonic()
            if len(walk.frames) >= MAX_FRAMES or (not is_root and remaining <= 0):
                walk.skipped += 1
                continue
            try:
                walking = _walk_frame(tab, conn, frame, owners, options, walk, is_root)
                # The main frame answers to the caller's timeout alone; it is what
                # the snapshot is for and may legitimately be slow.
                pairs = await (walking if is_root else asyncio.wait_for(
                    walking, timeout=min(_FRAME_TIMEOUT, remaining)))
            except Exception as exc:
                if is_root:
                    raise
                if frame_is_gone(exc):
                    walk.gone += 1
                    continue
                walk.failed.append({
                    "url": str(frame.url or "")[:200],
                    "error": str(exc)[:160] or type(exc).__name__,
                })
                continue
            for owner_backend, frame_id in pairs:
                if frame_id not in local_ids:
                    oopifs.append((owner_backend, frame_id))
        if not options.get("include_frames", True):
            return
        for owner_backend, frame_id in oopifs:
            if len(walk.frames) >= MAX_FRAMES or deadline <= time.monotonic():
                walk.skipped += 1
                continue
            try:
                if await _is_ad_target(frame_id):
                    continue
                child = await _frame_conn(tab, frame_id)
                if child is None:
                    raise LookupError("no CDP target for this frame")
                used_conns.add(frame_id)
                await visit(child, owners + ((conn, owner_backend),))
            except Exception as exc:
                if frame_is_gone(exc):
                    walk.gone += 1
                    continue
                walk.failed.append({
                    "url": f"frame {frame_id[:12]}",
                    "error": str(exc)[:160] or type(exc).__name__,
                })

    await visit(tab, ())

    # Frames that went away keep a websocket open until told otherwise.
    conns = _FRAME_CONNS.get(root_key, {})
    for frame_id in [f for f in conns if f not in used_conns]:
        _close_soon(conns.pop(frame_id))
        for world_key in [w for w in _WORLDS if w[0] == frame_id]:
            _WORLDS.pop(world_key, None)
    _REF_MAPS[root_key] = walk.refs
    _REF_NEXT[root_key] = max([_REF_NEXT.get(root_key, 0), *(int(ref[1:]) + 1 for ref in walk.refs)])
    return walk


async def outer_blocker(el: Any, x: float, y: float) -> Optional[str]:
    """What stops a click at root-viewport (x, y) from entering the element's frame.

    The hit-test inside a frame cannot see an overlay drawn by the parent page, so
    for frame content the root target is asked too. Main-frame elements are fully
    covered by the local probe and return None without a CDP call.
    """
    entry: Optional[RefEntry] = getattr(el, "ref_entry", None)
    if entry is None or not entry.frame_label:
        return None
    # DOM.getNodeForLocation takes DOCUMENT coordinates, unlike every other position
    # here. Passing viewport ones hit-tests the wrong spot once the page is scrolled.
    try:
        scroll_x, scroll_y = json.loads(await evaluate_isolated(
            entry.root, "JSON.stringify([window.scrollX, window.scrollY])"))
        located = await entry.root.send(cdp.dom.get_node_for_location(
            int(x + scroll_x), int(y + scroll_y), include_user_agent_shadow_dom=False,
        ))
    except Exception:
        return f"point ({int(x)},{int(y)}) is outside the page viewport"
    backend, frame_id = located[0], located[1]
    if entry.owners:
        expected = entry.owners[0][1]
        if backend == expected:
            return None
    elif str(frame_id) == entry.frame_id:
        return None
    try:
        node = await entry.root.send(cdp.dom.describe_node(backend_node_id=backend))
        name = node.local_name or node.node_name
    except Exception:
        name = "another element"
    return f"frame {entry.frame_label} is obscured by <{name}> at ({int(x)},{int(y)})"


async def ensure_in_root_view(el: Any) -> bool:
    """Bring frame content into the page's viewport. True if it had to scroll.

    A frame's own probe says "in viewport" for an element whose whole frame sits
    below the fold, because it only knows about the frame.
    """
    entry: Optional[RefEntry] = getattr(el, "ref_entry", None)
    if entry is None or not entry.frame_label:
        return False
    pos = await el.get_position()
    width, height = json.loads(await evaluate_isolated(
        entry.root, "JSON.stringify([innerWidth, innerHeight])"))
    if pos is not None and (0 <= pos.left + pos.width / 2 <= width
                            and 0 <= pos.top + pos.height / 2 <= height):
        return False
    for parent, owner_backend in entry.owners:
        await parent.send(cdp.dom.scroll_into_view_if_needed(backend_node_id=owner_backend))
    await entry.conn.send(cdp.dom.scroll_into_view_if_needed(backend_node_id=entry.backend_node_id))
    return True


async def select_one(tab: Any, selector: str) -> Optional[Element]:
    """The first element of the tab's main document matching `selector`, or None. Raises on invalid CSS.

    Not nodriver's Tab.query_selector, which this replaces (patches.py): that asks for the whole DOM tree on
    every lookup (measured: 153 ms on 6,000 elements, 691 ms on 30,000, against 3 and 11 ms here), and turns
    the DOM domain off after a failure, so a second call running beside it lost its node ("Could not find
    node with given id", "DOM agent hasn't been enabled").
    """
    expression = f"document.querySelector({json.dumps(selector)})"
    for fresh in (False, True, None):       # None: the page's own world, when the isolated one cannot be used
        group = new_object_group()
        try:
            if fresh is None:
                remote, exc = await tab.send(cdp.runtime.evaluate(expression, object_group=group))
            else:
                world = await _world_context(tab, str(tab.target.target_id), fresh)
                remote, exc = await tab.send(cdp.runtime.evaluate(
                    guard(expression, world), context_id=world.ctx, object_group=group))
        except Exception:
            if fresh is None:
                raise
            continue
        if exc is not None and fresh is not None and _is_stale(exc):
            continue
        if exc is not None:
            detail = str(getattr(exc.exception, "description", None) or exc.text or "")
            if "not a valid selector" in detail:
                raise ValueError(f"{selector!r} is not a valid CSS selector")
            raise RuntimeError(detail.split("\n")[0] or "the selector could not be looked up")
        if remote.object_id is None:
            return None
        try:
            node = await tab.send(cdp.dom.describe_node(object_id=remote.object_id, depth=-1, pierce=True))
        finally:
            await release_group(tab, group)
        return Element(node, tab, tree=node)
    return None


async def active_element(tab: Any) -> Optional[Element]:
    """The focused element, as a handle — replaces tagging it with an attribute."""
    group = new_object_group()
    remote, exc = await tab.send(cdp.runtime.evaluate(
        "(() => { let a = document.activeElement;"
        " while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;"
        " return a; })()",
        object_group=group, return_by_value=False,
    ))
    if exc is not None or remote.object_id is None:
        return None
    try:
        node = await tab.send(cdp.dom.describe_node(object_id=remote.object_id, depth=-1))
        return Element(node, tab, tree=node)
    finally:
        await release_group(tab, group)
