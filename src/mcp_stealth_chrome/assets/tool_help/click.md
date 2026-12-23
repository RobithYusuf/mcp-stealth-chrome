Click an element by ref (from snapshot) or CSS selector with real mouse input.

Dispatches a trusted mouse event at the element's centre, scrolling it into view first if needed. Refuses
and names the blocker when the point belongs to something else, so an overlay never produces a false
"clicked". The result names what was used: method=cdp_mouse, or method=js_click after js_fallback.

Args:
    ref: element ref from browser_snapshot
    selector: CSS selector
    humanize: approach along a curved path, click a random spot inside and hold the button
        60 to 190 ms (median 95) as a hand does
    verify: compare the page before and after, and say so when nothing changed
    js_fallback: when the real click cannot land, call element.click() from JS instead of refusing. The
        event has isTrusted=false, which sites can detect, and bypasses whatever was covering the element.
        The result states when this happened. Off by default.
    trace_events: list the DOM events the page received during the press (type, button, buttons,
        isTrusted, pointerType, target). Read by capture-phase listeners in an isolated world,
        installed just before the press and removed right after it, so the page's own scripts
        cannot see them. A press into a frame (a ref in an iframe, or a point over one, same-origin
        or cross-origin) is traced in that frame and the result names it; a frame that cannot be
        reached says "not traced". Off by default.

The point pressed is the visual centre of the element: where the diagonals of its four corners
cross after CSS transforms (rotate, scale, skew, perspective), so a turned or projected tile is
pressed in the middle. The same point is hit-tested, and a card showing its hidden back face or
sitting behind the viewer is refused, not pressed at a point that reaches something else.
A press within 2 px of the element's border box says "EDGE CLICK" in the result.

An element that moves by itself is pressed where it has got to, and the result says it was moving. When the press
reached something else instead, the result is an error starting "MISSED", naming what received it.

"The page received NO mouse event at all" is an error: something outside the page took the press, such as a window of the
browser itself (a warning about a leaked password, a permission or sign-in prompt), which no tool can see or close. Open
the page in a new tab, or start the browser again. It is said only when it was measured; where it cannot be (a press into
an iframe by coordinates) the result does not mention it.
"so this may be the page's own doing" stands beside a change seen within a second after the page loaded.
What changed is named, two elements at most: `<p#total> "3" → "4"`, `<div.toast> added "Saved"`. Text that was already
changing by itself before the click (a clock, a countdown, a live price) is no effect; when nothing else changed the
result says "NO page change" and names it.
