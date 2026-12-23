Wait for a target to be clickable and press it in the same trip, for targets that live
under a second (whack-a-mole, a toast with a button, a banner that slides in and out).

wait_for then click is two trips with a scroll, a hover and a settle between them, and such a
target is gone by then. Here the page is polled from inside (every poll_ms) until the target
is present, visible and hit-testable at the centre of its bounding rect (the element
at that point is the target or inside it), in the same task that returns the point. A
trusted press and release then go to that point at once: no hover move, no scroll and no
settle wait before the press. A target outside the viewport is not scrolled to.

Give exactly one of:
  selector: a CSS selector for the main document. The first match that is clickable is used.
    Polled in an isolated world, so the page's own scripts see no extra calls.
  expression: JavaScript that returns an element or {x, y} (viewport CSS px), or null/false
    while there is nothing yet. It runs in the page's own world and may be async.
    A point is checked only for having an element there, not for which one.

Args:
    timeout: seconds to wait for the target; when it never becomes clickable the result is an
        error that says why the last poll refused (no match, hidden, covered by <x>, ...) and
        nothing was pressed.
    poll_ms: milliseconds between polls (10 to 60000), default 20.
    button: "left" | "right" | "middle".
    verify: read the page after the press and say whether it changed (default True).
    reaction_ms: [low, high] milliseconds (0 to 30000). Once the target is found, wait as a
        person does to see it, move the pointer onto it along a curve that takes what Fitts' law
        gives for the distance and the target's width (230 ms + 166 ms x log2(distance / width + 1),
        at most 1.8 s), check again that the target is still clickable, and only then press and
        hold the button 60 to 190 ms. The range is the time to see the target and move to it
        together: a far target leaves less for seeing it, and when the range is shorter than the
        move needs, the delay is 100 ms plus the move, so it grows with the distance. A target
        that went away meanwhile is not pressed and the result says so. Default none: the press
        comes 4 to 6 ms after the target appears, which whack-a-mole style games need and which
        no person does. Use it on sites that score input timing, for example [180, 320]; leave it
        out for games and pages that do not look at input. A target that lives shorter than the
        delay is missed on purpose.

The result says how long the target took to appear, how many ms passed between the poll's
hit test and the press, what the hit test found at the point (it is not read again before the
press), and whether the page changed. With `expression` a clock's tick counts as a change too (with `selector` it does
not). Elements inside iframes are not reached; use a snapshot
ref or mouse_click_xy for those. A target whose own box is 0x0 (a game target placed by a
transform, drawn by its children) is pressed at the centre of the union of its visible
descendants, and the result says so; one with no visible descendants is refused as hidden.
