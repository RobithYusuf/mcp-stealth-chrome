"""Viewport and scroll tools: get_viewport_size, set_viewport_size, scroll and scroll_to.

Moved out of server.py. The element and settle helpers they use stay there and are reached as
_srv.<name> at call time, so a test that patches server.<name> still reaches the code.
"""

import asyncio
import contextlib
import json
import time
from typing import Optional

from .. import server as _srv
from .._app import mcp
from .. import presence, scroll_track
from ..helpers import err, ok, parse_json
from ..humanize import humanized_scroll
from ..refs import resolve_ref
from ..state import BrowserState


@mcp.tool()
async def get_viewport_size() -> str:
    """Return the viewport size (innerWidth, innerHeight) and scroll position."""
    try:
        tab = BrowserState.active_tab()
        result = await tab.evaluate(
            "JSON.stringify({width: innerWidth, height: innerHeight, "
            "scrollX: scrollX, scrollY: scrollY})",
            return_by_value=True,
        )
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def set_viewport_size(width: int, height: int) -> str:
    """Resize the browser window, and report the viewport that results.

    The size given is the whole window, so with a visible browser the viewport comes out
    smaller by the height of its toolbars. emulate_device sets an exact viewport.
    """
    if width <= 0 or height <= 0:
        return err(f"set_viewport_size: width and height must be positive, got {width}x{height}")
    try:
        tab = BrowserState.active_tab()
        # set_window_size defaults to the top left corner, which moves the window.
        left, top = 0, 0
        with contextlib.suppress(Exception):
            _window, bounds = await tab.get_window()
            left, top = bounds.left or 0, bounds.top or 0
        await tab.set_window_size(left=left, top=top, width=width, height=height)
        await asyncio.sleep(0.15)
        inner = await tab.evaluate("innerWidth + 'x' + innerHeight", return_by_value=True)
        inner = inner.value if hasattr(inner, "value") and not isinstance(inner, str) else inner
        return ok(f"window set to {width}x{height}; viewport reads {inner}")
    except Exception as e:
        return err(str(e))


# What the wheel can move at the viewport centre, where the wheel events go: the window and the
# nearest scrollable element under the pointer (Chrome chains the leftover to the window).
_SCROLL_STATE_JS = """(() => {
  const de = document.scrollingElement || document.documentElement;
  let iy = 0, ih = 0;
  let el = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  while (el && el !== document.body && el !== document.documentElement) {
    const oy = getComputedStyle(el).overflowY;
    if ((oy === 'auto' || oy === 'scroll' || oy === 'overlay') && el.scrollHeight > el.clientHeight) {
      iy = Math.round(el.scrollTop); ih = el.scrollHeight; break;
    }
    el = el.parentElement;
  }
  // The last number is how far the window is from the end: scrollHeight is a whole number while
  // scrollTop is fractional at a fractional device pixel ratio, so the end is a gap under 1 px.
  const gap = Math.max(0, de.scrollHeight - (de.scrollTop + de.clientHeight));
  return JSON.stringify([Math.round(de.scrollTop), de.scrollHeight, iy, ih, Math.round(gap * 100) / 100]);
})()"""

# How long nothing may move or grow before the wheel is judged to have nowhere to go. A feed that
# loads on the wheel answers within this; measured against a page that appends 200 ms after the wheel.
SCROLL_SETTLE_S = 0.45


async def _scroll_state(tab) -> tuple:
    value = parse_json(await _srv._eval_checked(tab, _SCROLL_STATE_JS), None)
    return tuple(value) if isinstance(value, list) and len(value) == 5 else (0, 0, 0, 0, 0)


# A window is at the end of the page when what is left under it is under this many pixels.
END_TOLERANCE_PX = 1.0
# Where a scroll ended is read once it is known to be there: at the place it was sent to (an
# instant jump, or a wheel that moved exactly what it was sent), or after two reads one animation
# frame apart agree. A smooth scroll (CSS scroll-behavior or Chrome's wheel animation) is still moving
# at the first change, and reading then reported the end 2 px short. The wait costs nothing when
# nothing animates, and lasts only while the position still moves, up to SCROLL_STILL_MAX_S.
SCROLL_STILL_READS = 2
SCROLL_POLL_S = 0.02
SCROLL_STILL_MAX_S = 4.0


async def _still_state(tab, now: tuple, reads: int = SCROLL_STILL_READS) -> tuple:
    """The scroll state once it reads the same `reads` times in a row (or after SCROLL_STILL_MAX_S
    of it still changing, which the caller then reports as it is)."""
    same = 1
    deadline = time.monotonic() + SCROLL_STILL_MAX_S
    while same < reads and time.monotonic() < deadline:
        await asyncio.sleep(SCROLL_POLL_S)
        latest = await _scroll_state(tab)
        same = same + 1 if latest == now else 1
        now = latest
    return now


async def _end_holds(tab, now: tuple) -> tuple:
    """A claim that the window is at the end is read once more a frame later: a feed grows on the
    scroll event, which Chrome fires after the jump, so a read made at once sees an end that is about
    to move away. Returns the state to report (the later one when it differs, once it holds)."""
    await asyncio.sleep(0.03)
    latest = await _scroll_state(tab)
    return now if latest == now else await _still_state(tab, latest)


def _arrived(direction: str, now: tuple, before: tuple, sent_dy: Optional[int]) -> bool:
    """True when the window is exactly where the scroll sent it, so no animation can still move it."""
    if direction == "top":
        return now[0] == 0
    if direction == "bottom":
        return now[4] <= END_TOLERANCE_PX
    if sent_dy is not None:
        if now[4] <= END_TOLERANCE_PX and sent_dy > 0 or now[0] == 0 and sent_dy < 0:
            return True  # the end it was heading for
        return abs(now[0] - (before[0] + sent_dy)) <= 1
    return False



# What stands between the wheel and the page, read only when the wheel moved nothing and the window is
# not at the end it was sent towards. The pointer's element, whether the page's root can be wheel-scrolled
# at all, the scrollable element the wheel would reach (nearest ancestor of the pointer's element, else the
# largest on the page) and a selector for it.
_WHEEL_DIAG_JS = """((x, y) => {
  const tag = el => { if (!el || !el.tagName) return String(el); let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id;
    if (typeof el.className === 'string' && el.className.trim())
      s += '.' + el.className.trim().split(/\\s+/).slice(0, 2).join('.');
    return s; };
  const sel = el => { if (el.id && document.querySelectorAll('#' + CSS.escape(el.id)).length === 1)
      return '#' + CSS.escape(el.id);
    const parts = []; let n = el;
    while (n && n.nodeType === 1 && parts.length < 5) {
      if (n.id && document.querySelectorAll('#' + CSS.escape(n.id)).length === 1) { parts.unshift('#' + CSS.escape(n.id)); break; }
      let i = 1, p = n; while ((p = p.previousElementSibling)) if (p.tagName === n.tagName) i++;
      parts.unshift(n.tagName.toLowerCase() + ':nth-of-type(' + i + ')'); n = n.parentElement;
    }
    const s = parts.join(' > ');
    try { return document.querySelector(s) === el ? s : null; } catch (e) { return null; } };
  const scrolls = el => { const cs = getComputedStyle(el), oy = cs.overflowY;
    return (oy === 'auto' || oy === 'scroll' || oy === 'overlay') && el.scrollHeight - el.clientHeight > 1; };
  const de = document.documentElement, body = document.body;
  const dh = getComputedStyle(de).overflowY, bh = body ? getComputedStyle(body).overflowY : 'visible';
  const viewportOverflow = dh !== 'visible' ? dh : bh;
  const at = document.elementFromPoint(x, y);
  let near = at; while (near && near !== body && near !== de && !scrolls(near)) near = near.parentElement;
  if (near === body || near === de) near = null;
  let big = null, area = 0;
  if (!near) {
    const all = document.querySelectorAll('*'); const n = Math.min(all.length, 6000);
    for (let i = 0; i < n; i++) { const el = all[i];
      if (el === body || el === de || !scrolls(el)) continue;
      const r = el.getBoundingClientRect(), a = r.width * r.height;
      if (r.width > 0 && r.height > 0 && a > area) { area = a; big = el; } }
  }
  const sc = near || big;
  let scroller = null;
  if (sc) { const r = sc.getBoundingClientRect();
    scroller = {kind: near ? 'under the pointer' : 'largest on the page', tag: tag(sc), selector: sel(sc),
      top: Math.round(sc.scrollTop), max: Math.round(sc.scrollHeight - sc.clientHeight),
      box: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
      holdsPoint: x >= r.left && x <= r.right && y >= r.top && y <= r.bottom}; }
  return JSON.stringify({pointer: tag(at), viewportOverflow, html: dh, body: bh,
    windowCanScroll: de.scrollHeight - de.clientHeight > 1, scroller});
})"""


async def _wheel_blockers(tab, x: int, y: int) -> list[str]:
    """The non-passive wheel listeners on the pointer's element chain, the document and the window:
    the ones that can cancel a wheel with preventDefault. Whether one does is the page's own script, which
    is not run or read here; the listener's existence is what is reported."""
    from nodriver import cdp
    group = "mcp-wheel-diag"
    found: list[str] = []
    try:
        chain, exc = await tab.send(cdp.runtime.evaluate(
            f"(() => {{ const out = [window, document]; let el = document.elementFromPoint({x}, {y}); "
            f"while (el) {{ out.push(el); el = el.parentElement; }} return out; }})()",
            object_group=group))
        if exc is not None or chain is None or not chain.object_id:
            return found
        props = (await tab.send(cdp.runtime.get_properties(chain.object_id, own_properties=True)))[0]
        for prop in props:
            if not str(prop.name).isdigit() or prop.value is None or not prop.value.object_id:
                continue
            listeners = await tab.send(cdp.dom_debugger.get_event_listeners(prop.value.object_id))
            for lst in listeners:
                if lst.type_ in ("wheel", "mousewheel") and not lst.passive:
                    where = prop.value.description or prop.value.class_name or "an element"
                    found.append(f"{lst.type_} on {where}" + (" (capture)" if lst.use_capture else ""))
    finally:
        with contextlib.suppress(Exception):
            await tab.send(cdp.runtime.release_object_group(group))
    return found


async def _why_the_wheel_moved_nothing(tab, x: int, y: int, direction: str) -> str:
    """Words for a wheel that moved neither the window nor a scroller: what is under the pointer, whether
    the page can cancel or refuses the wheel, which element does scroll, and a call that would move it.
    Measured, not guessed: each fact says where it was read; a part that could not be read says so."""
    try:
        facts = parse_json(await _srv._eval_checked(tab, f"{_WHEEL_DIAG_JS}({x}, {y})"), None)
    except Exception as exc:
        return f"; why could not be read ({type(exc).__name__}: {exc})"
    if not isinstance(facts, dict):
        return "; why could not be read (the page returned nothing)"
    try:
        blockers = await asyncio.wait_for(_wheel_blockers(tab, x, y), timeout=3.0)
        blockers_known = True
    except Exception:
        blockers, blockers_known = [], False
    parts = [f"at the wheel point ({x},{y}) the element is {facts.get('pointer')}"]
    refused = facts.get("viewportOverflow") in ("hidden", "clip")
    if refused:
        which = "html" if facts.get("html") not in ("visible",) else "body"
        parts.append(f"the page's viewport scrolls with {which} overflow-y: {facts['viewportOverflow']}, "
                     "which no wheel can move (scrollTo and scroll_to still can, except with clip)")
    elif not facts.get("windowCanScroll"):
        parts.append("the window has nothing to scroll (its scroll height is its client height)")
    if blockers:
        parts.append("the page has a non-passive wheel listener (" + "; ".join(blockers[:4]) +
                     "): if it calls preventDefault the wheel is cancelled; this tool cannot tell which, "
                     "it reads that the listener exists")
    elif not blockers_known:
        parts.append("whether the page cancels the wheel could not be read (listeners not read in time)")
    else:
        parts.append("no non-passive wheel listener was found on the pointer's chain, the document or the window")
    sc = facts.get("scroller")
    sign = 500 if direction == "down" else -500
    if sc:
        ref = sc.get("selector") or sc["tag"]
        parts.append(f"the element that scrolls is {sc['tag']} ({sc['kind']}; scrollTop {sc['top']} of {sc['max']} px, "
                     f"box x={sc['box'][0]} y={sc['box'][1]} {sc['box'][2]}x{sc['box'][3]}"
                     + ("" if sc.get("holdsPoint") else ", which does not hold the wheel point") + ")")
        if sc.get("selector"):
            quoted = "'" + sc["selector"].replace("\\", "\\\\").replace("'", "\\'") + "'"
            parts.append(f"to move it: evaluate(expression=\"document.querySelector({quoted})"
                         f".scrollBy(0, {sign})\")")
        else:
            parts.append(f"to move it, scroll_to an element inside {ref}")
    elif facts.get("windowCanScroll"):
        parts.append("no scrollable element other than the window was found")
    if facts.get("windowCanScroll"):
        parts.append(f"to move the window: scroll(direction=\"{'bottom' if direction == 'down' else 'top'}\") or "
                     f"scroll_to(selector=...); both use scrollTo, which a wheel cancel or overflow: hidden does not stop")
    return "; " + "; ".join(parts)

# The scroller an element is or sits in, and a point of it that takes the wheel: one whose own nearest scroller is
# this one, so neither something on top of it nor a list inside it gets the wheel instead.
_INNER_JS = """function() {
  const up = (n) => n.parentElement || (n.getRootNode() || {}).host;
  const scrolls = (n) => /^(auto|scroll|overlay)$/.test(getComputedStyle(n).overflowY) && n.scrollHeight > n.clientHeight;
  const nearest = (n) => { while (n && n.nodeType === 1 && !scrolls(n)) n = up(n); return n || null; };
  const s = nearest(this), page = document.scrollingElement;
  if (!s || s === page || s === document.body) return JSON.stringify({none: true, fits: this.scrollHeight <= this.clientHeight});
  const act = %s;
  const seen = () => {
    const r = s.getBoundingClientRect();
    return {l: Math.max(r.left, 0), t: Math.max(r.top, 0), r: Math.min(r.right, innerWidth), b: Math.min(r.bottom, innerHeight)};
  };
  let v = seen();
  if (act === 'find' && (v.b - v.t < 20 || v.r - v.l < 20)) { s.scrollIntoView({block: 'nearest', behavior: 'instant'}); v = seen(); }
  if (act === 'top') s.scrollTo({top: 0, behavior: 'instant'});
  if (act === 'bottom') s.scrollTo({top: s.scrollHeight, behavior: 'instant'});
  let point = null, blocker = null;
  if (act === 'find') {
    for (const [fx, fy] of [[.5, .5], [.5, .25], [.5, .75], [.25, .5], [.75, .5], [.1, .5], [.9, .5], [.5, .05], [.5, .95]]) {
      const x = v.l + (v.r - v.l) * fx, y = v.t + (v.b - v.t) * fy;
      let hit = document.elementFromPoint(x, y);
      while (hit && hit.shadowRoot && hit.shadowRoot.elementFromPoint(x, y) && hit.shadowRoot.elementFromPoint(x, y) !== hit)
        hit = hit.shadowRoot.elementFromPoint(x, y);
      if (hit && nearest(hit) === s) { point = [x, y]; break; }
      if (hit && !blocker) blocker = hit.tagName.toLowerCase() + (hit.id ? '#' + hit.id : '');
    }
  }
  const own = this.getBoundingClientRect();
  return JSON.stringify({top: Math.round(s.scrollTop), height: s.scrollHeight, point, blocker, own: [own.left, own.top],
    left: Math.max(0, Math.round(s.scrollHeight - s.clientHeight - s.scrollTop)),
    name: s.tagName.toLowerCase() + (s.id ? '#' + s.id : '')});
}"""


async def _scroll_inside(tab, ref: Optional[str], selector: Optional[str], direction: str, amount: int,
                         humanize: bool) -> str:
    """scroll(ref= / selector=): the wheel over one scroller, judged by that scroller's own position."""
    asked = ref or selector
    el = await resolve_ref(ref) if ref else await tab.query_selector(selector)
    if el is None:
        return err(f"scroll: element not found: {asked!r}. Nothing was scrolled")

    async def look(act: str = "read") -> dict:
        return json.loads(await _srv.apply_isolated(el, _INNER_JS % json.dumps(act)))

    was = await look("find")
    if was.get("none"):
        return err(f"scroll: {asked!r} neither scrolls by itself nor sits in anything that does"
                   + (" (all it holds is already shown)" if was.get("fits") else "")
                   + ". Nothing was scrolled; leave ref and selector out to scroll the window")
    if direction in ("top", "bottom"):
        await look(direction)
        how = f"to {direction}"
    else:
        if not was["point"]:
            return err(f"scroll: NOT scrolled: <{was['blocker'] or 'something'}> is over every point of <{was['name']}> "
                       f"that was tried, so the wheel would go there. direction=\"{'bottom' if direction == 'down' else 'top'}\" "
                       "needs no wheel")
        pos = await _srv._settled_position(el)
        if pos is None:
            return err(f"scroll: {asked!r} has no position on the screen. Nothing was scrolled")
        # From this frame's own coordinates to the window's, by the element's place in each.
        at = (round(was["point"][0] - was["own"][0] + pos.left), round(was["point"][1] - was["own"][1] + pos.top))
        dy = amount if direction == "down" else -amount
        if humanize:
            last = {"top": was["top"], "height": was["height"], "at": time.monotonic()}

            async def quiet():
                now = await look()
                if (now.get("top"), now.get("height")) != (last["top"], last["height"]):
                    last.update(top=now.get("top"), height=now.get("height"), at=time.monotonic())
                    return False
                return True if time.monotonic() - last["at"] >= SCROLL_SETTLE_S else None
            sent = await humanized_scroll(tab, dy, position=at, should_stop=quiet)
            how = f"{direction} {sent}px (humanized wheel events)"
        else:
            from nodriver.cdp import input_ as cdp_input
            await tab.send(cdp_input.dispatch_mouse_event(type_="mouseWheel", x=at[0], y=at[1], delta_x=0, delta_y=dy))
            how = f"{direction} {amount}px (instant wheel)"
    now, end, still = await look(), time.monotonic() + SCROLL_STILL_MAX_S, 0
    started = time.monotonic()
    while time.monotonic() < end and still < 3:
        await asyncio.sleep(0.03)
        latest = await look()
        moved = now.get("top") != was["top"] or now.get("height") != was["height"]
        still = still + 1 if latest == now and (moved or time.monotonic() - started > SCROLL_SETTLE_S) else 0
        now = latest
    if now.get("none"):
        return ok(f"scroll <{was['name']}> {how}: it no longer scrolls or left the page, so how far it moved is unknown")
    grew = f"; its scrollable height grew {was['height']}→{now['height']} (more was loaded)" if now["height"] > was["height"] else ""
    left = "; it is at its end" if now["left"] <= 1 else f"; {now['left']} px are still below"
    moved_px = abs(now["top"] - was["top"])
    if direction in ("down", "up") and moved_px and moved_px < amount * 0.9 and (
            now["left"] > 1 if direction == "down" else now["top"] > 0):
        left += (f". ONLY {moved_px} of the {amount} px asked: it stopped moving before its end, as when something "
                 "slid over it or it snaps to its rows; scroll again for the rest")
    if now["top"] == was["top"]:
        at_end = was["left"] <= 1 if direction in ("down", "bottom") else was["top"] <= 0
        why = ("it was already at that end" if at_end
               else "the page may cancel the wheel; direction top or bottom needs no wheel")
        return ok(f"scroll <{was['name']}> {how}: it did not move (scrollTop stays {was['top']}): {why}{grew}{left}")
    await scroll_track.note(tab, "scroll")
    return ok(f"scrolled <{was['name']}> {how}; its scrollTop {was['top']}→{now['top']}{grew}{left}")


@mcp.tool()
async def scroll(
    direction: str = "down",
    amount: int = 500,
    humanize: bool = True,
    ref: Optional[str] = None,
    selector: Optional[str] = None,
) -> str:
    """Scroll with real mouse wheel events; reports how far the window moved and any growth.

    direction: up, down, top, bottom. amount: pixels. humanize: variable chunks and pauses (default True).
    ref or selector: scroll that list or panel (or the one that holds the element) instead of the window.
    "did not move" means at that end, not scrollable, or another element took the wheel; the result names what is
    in the way and how to move it. "NOT at the end" says how much is left.

    More: tool_help("scroll")
    """
    if direction not in ("up", "down", "top", "bottom"):
        return err(f"scroll: direction must be up, down, top or bottom, not {direction!r}")
    if ref and selector:
        return err("scroll: pass ref or selector, not both")
    try:
        tab = BrowserState.active_tab()
        await presence.before_input(tab)  # refuses once the person took over
        if ref or selector:
            return await _scroll_inside(tab, ref, selector, direction, amount, humanize)
        state0 = await _scroll_state(tab)
        last = {"state": state0, "at": time.monotonic()}
        stuck = {"flag": False}

        async def quiet():
            # True once neither a position nor a scrollable height changed for the settle window;
            # None while it has not changed since the start of this look; False when it did.
            now = await _scroll_state(tab)
            if now != last["state"]:
                last["state"], last["at"] = now, time.monotonic()
                return False
            stuck["flag"] = time.monotonic() - last["at"] >= SCROLL_SETTLE_S
            return True if stuck["flag"] else None

        sent_px = None
        sent_dy = None
        wheel_at = (500, 400)
        if direction in ("up", "down"):
            # The wheel goes where the state is read: the viewport centre (it was a fixed 500,400 in
            # instant mode, which is not under the pointer the state describes on another viewport).
            with contextlib.suppress(Exception):
                size = parse_json(await _srv._eval_checked(
                    tab, "JSON.stringify([innerWidth, innerHeight])"), None)
                if isinstance(size, list) and len(size) == 2:
                    wheel_at = (int(size[0] / 2), int(size[1] / 2))
        if direction == "top":
            # instant: a page with scroll-behavior: smooth would animate and stop the read mid-way
            await _srv._eval_checked(tab, "window.scrollTo({left: 0, top: 0, behavior: 'instant'})")
            how = "to top"
        elif direction == "bottom":
            await _srv._eval_checked(
                tab, "window.scrollTo({left: scrollX, top: document.documentElement.scrollHeight, "
                     "behavior: 'instant'})")
            how = "to bottom"
        else:
            dy = amount if direction == "down" else -amount
            sent_dy = None if humanize else dy  # humanized chunks add up to what was sent, but unevenly
            if humanize:
                sent_px = await humanized_scroll(tab, dy, position=wheel_at, should_stop=quiet)
                how = f"{direction} {sent_px}px (humanized wheel events)"
            else:
                # Instant mode: one real wheel dispatch
                from nodriver.cdp import input_ as cdp_input
                await tab.send(cdp_input.dispatch_mouse_event(
                    type_="mouseWheel", x=wheel_at[0], y=wheel_at[1], delta_x=0, delta_y=dy,
                ))
                how = f"{direction} {amount}px (instant wheel)"
        # The wheel is applied after the dispatch returns, and a page may load more on it.
        # Wait for a change in position or height; quiet for the whole settle window means none.
        after = await _scroll_state(tab)
        end = time.monotonic() + SCROLL_SETTLE_S
        while after == state0 and not stuck["flag"] and time.monotonic() < end:
            await asyncio.sleep(0.05)
            after = await _scroll_state(tab)
        if after != state0:
            if not _arrived(direction, after, state0, sent_dy):
                # Not where it was sent to: a smooth scroll may still be moving. Two reads one frame apart.
                after = await _still_state(tab, after)
            elif direction in ("bottom", "down") and after[4] <= END_TOLERANCE_PX:
                after = await _end_holds(tab, after)
        if direction == "bottom" and after[4] > END_TOLERANCE_PX:
            # The page grew under the jump, or the first jump was cut short: go to the end again, a few times.
            for _ in range(3):
                await _srv._eval_checked(
                    tab, "window.scrollTo({left: scrollX, top: document.documentElement.scrollHeight, "
                         "behavior: 'instant'})")
                after = await _scroll_state(tab)
                after = (await _end_holds(tab, after) if _arrived("bottom", after, state0, None)
                         else await _still_state(tab, after))
                if after[4] <= END_TOLERANCE_PX:
                    break
        late_note = ""
        stuck_why = ""
        if direction in ("up", "down") and after == state0:
            at_end = (after[4] <= END_TOLERANCE_PX) if direction == "down" else after[0] == 0
            if not at_end:
                # Nothing moved though the window is not at that end: say what is in the way, then look
                # once more, since the diagnosis took time and a page that handles a wheel late moves now.
                stuck_why = await _why_the_wheel_moved_nothing(tab, wheel_at[0], wheel_at[1], direction)
                latest = await _scroll_state(tab)
                if latest != after:
                    after = await _still_state(tab, latest)
                    late_note = (f"; it moved after the {int(SCROLL_SETTLE_S * 1000)} ms wait: the page "
                                 "handled the wheel late, so the report waits for the position to hold")
                    stuck_why = ""
        end_note = ""
        if direction in ("down", "bottom"):
            end_note = (f"; the window is at the end of the page ({after[4]:g} px left under it)"
                        if after[4] <= END_TOLERANCE_PX else
                        (f"; NOT at the end of the page: {after[4]:g} px are still below the window"
                         if direction == "bottom" else ""))
        # Once the window has moved, another scroller may lie under the pointer: its height is no growth.
        inner_grew = after[3] > state0[3] > 0 and after[0] == state0[0]
        note = "; the scrollable height grew " + " and ".join(
            ([f"{state0[1]}→{after[1]}"] if after[1] > state0[1] else [])
            + ([f"{state0[3]}→{after[3]} in the scroller under the pointer"] if inner_grew else [])
        ) + " (the page loaded more)" if after[1] > state0[1] or inner_grew else ""
        await scroll_track.note(tab, "scroll")
        if after[0] != state0[0]:
            return ok(f"scrolled {how}; scrollY {state0[0]}→{after[0]}{late_note}{note}{end_note}")
        if after != state0:
            return ok(f"scroll {how}: scrollY stays {state0[0]}, but the page changed under the wheel "
                      f"(height {state0[1]}→{after[1]}, scroller under the pointer {state0[2]}/{state0[3]}→"
                      f"{after[2]}/{after[3]}), so something loaded or moved")
        why = (f"; wheel events were sent and nothing moved or grew for {int(SCROLL_SETTLE_S * 1000)} ms, "
               "so the wheel stopped early" if direction in ("up", "down") else "")
        return ok(f"scroll {how}: the window did not move (scrollY stays {state0[0]}){why}{end_note}{stuck_why}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def scroll_to(
    ref: Optional[str] = None,
    selector: Optional[str] = None,
    block: str = "center",
    smooth: bool = True,
) -> str:
    """Smooth-scroll a specific element into viewport.

    Args:
        ref: snapshot ref (e.g. "e7") from browser_snapshot
        selector: CSS selector alternative
        block: "start" | "center" | "end" | "nearest" — vertical alignment
        smooth: CSS smooth scroll (default) vs instant jump

    Works even if element is far off-screen (pages of scroll away).
    """
    if not ref and not selector:
        return err("ref or selector required")
    if block not in ("start", "center", "end", "nearest"):
        return err(f"scroll_to: block must be start, center, end or nearest, not {block!r}")
    try:
        tab = BrowserState.active_tab()
        behavior = "smooth" if smooth else "auto"
        el = await resolve_ref(ref) if ref else await tab.query_selector(selector)
        if el is None:
            return err(f"element not found: {selector}")
        if await el.apply("function() { return this.getClientRects().length === 0; }") is True:
            return err(f"{ref or selector} is not rendered, so it cannot be scrolled into view")
        await presence.before_input(el.tab)  # refuses once the person took over
        await el.apply(
            f"function() {{ this.scrollIntoView("
            f"{{block:{json.dumps(block)}, behavior:{json.dumps(behavior)}}}); }}"
        )
        # A smooth scroll is still moving when this returns; the next tool
        # would otherwise measure a position that is already out of date. On a busy machine a
        # smooth scroll stalls between frames for longer than two readings, and macOS CI saw
        # it reported done 58 px short; four still readings (160 ms) ride that out.
        quiet = 4 if smooth else 2
        await _srv._settled_position(el, quiet)
        in_view = ("function() { const r = this.getBoundingClientRect(); return r.bottom > 0 "
                   "&& r.right > 0 && r.top < innerHeight && r.left < innerWidth; }")
        visible = await el.apply(in_view)
        if visible is not True and smooth:
            # On a busy machine a smooth scroll can sit still for longer than the two quiet
            # frames _settled_position waits for before its first step, which reads as settled
            # where the element was. macOS CI refused that way in 2 of 2 runs. Wait for it to
            # arrive, bounded, and let it settle there.
            deadline = time.monotonic() + 2.0
            while visible is not True and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
                visible = await el.apply(in_view)
            if visible is True:
                await _srv._settled_position(el, quiet)
        if visible is not True:
            return err(f"{ref or selector} is still outside the viewport after scrolling")
        await scroll_track.note(tab, "scroll_to")
        return ok(f"scrolled {ref or selector} into view (block={block})")
    except Exception as e:
        return err(str(e))
