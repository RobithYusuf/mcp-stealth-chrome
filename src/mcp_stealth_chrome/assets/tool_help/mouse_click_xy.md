Click at raw viewport coordinates (CSS px, relative to the viewport).

Args:
    x, y: target point in CSS pixels, viewport-relative (same space as
        getBoundingClientRect()).
    button: "left" | "right" | "middle"
    move_first: send a mousemove to the point before pressing (default True).
        Real users hover before clicking, and menus/overlays that only render
        on hover (Canva, Figma, Notion) are unreachable without it. Set False
        only if a hover handler would interfere.
    humanize: approach the point along a curved path with a short random pause before
        the press, as a hand does, instead of jumping to it, and hold the button 60 to 190 ms
        (median 95) before the release; the default press lasts about a millisecond.
    trace_events: list the DOM events the page received during the press (type, button, buttons,
        isTrusted, pointerType, target). Read by capture-phase listeners in an isolated world,
        installed just before the press and removed right after it, so the page's own scripts
        cannot see them. A press into a frame (a ref in an iframe, or a point over one, same-origin
        or cross-origin) is traced in that frame and the result names it; a frame that cannot be
        reached says "not traced". Off by default.

A press sends the pressed button's bit in `buttons` (left 1, right 2, middle 4) and the release
sends 0, as Chrome does for a person: a right click gives pointerdown, mousedown, contextmenu,
pointerup, mouseup, auxclick. In a headed window the page's contextmenu event not being
prevented opens Chrome's own context menu, as it does for a person.
A press within 2 px of the target's border box says "EDGE CLICK" in the result.
When scroll, scroll_to or a screenshot measured this tab's scroll position earlier and the page has
scrolled since (a smooth scroll that kept going, a page that scrolls by itself), the result says so, with
both positions: a point read from the earlier picture is then on another part of the page. An evaluate whose
script scrolls measures the position when it returns, so that scroll itself is not reported (you asked for it), only
one that goes on afterwards. A tab none of them measured is not checked, and a navigation forgets the position.

"an animation started on <button#verify> ('shake', 250 ms), which got class 'wrong', as it was clicked": the
element at the point, or something around it, began a CSS or script animation after the press. Some pages refuse a
click that way and say nothing else; the result does not judge which it was. CSS transitions are not named. It is
read right after the press and, on a button, link or input, again after 60 ms; inside workflow_run and
batch_actions only right after the press. No such note does not prove that nothing moved.
