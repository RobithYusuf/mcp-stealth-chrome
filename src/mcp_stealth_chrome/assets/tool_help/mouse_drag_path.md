Press a button at the first point, move through every point with it held, release at the last.

Args:
    points: a JSON list of [x, y] pairs or {"x": .., "y": ..} objects, viewport CSS pixels. At
        least two, at most 5000. Every point is visited, at its exact coordinates, with a trusted
        mouseMoved carrying the button's `buttons` mask, so a page that draws, rotates or pans
        sees a stroke.
    button: left | right | middle.
    duration_ms: the whole stroke, press to release. Spread evenly over the moves. Default 12 ms
        a move and at least 150 ms in all, since a page may take a shorter gesture for a click.
        Chrome takes about 16 ms to dispatch a move, so a stroke of many moves runs no faster than
        that. At most 25 seconds by default (TOOL_ACTION_TIMEOUT less 5); longer is refused.
    max_step_px: moves are added on the straight line between two points that are further apart,
        so no single move jumps more than this (default 5). Three points 25 px apart become 11
        moves. A page that needs several pointermoves, or a move close to the press before it
        calls a gesture a drag, ignored the same three points sent as two big jumps (measured), and
        sparse points are what a real hand never sends. 0 sends only the points you give.
    verify: compare the page before and after, as drag_and_drop does (default True): the DOM, and a
        canvas under the first point (a game board, a drawing) by its pixels. False sends the stroke
        and says the reaction was not checked. Measured, headless: the check adds about 0.5 s when
        the DOM does not change (it waits 450 ms for a reaction), 0.2 s more over a canvas, and
        less when the DOM changes early. The same cost as drag_and_drop.
    humanize: uneven timing and a hand's tremor (default False, an even pace). Every point you give
        is still visited at its exact coordinates, so a circle stays a circle; only the moves added
        between them are nudged, by at most 12% of max_step_px sideways, and the pauses between
        moves are uneven (slower at both ends of the stroke, with jitter). The pointer travels to
        the first point along a curve (Fitts' law time), rests on it before the press and a beat passes before the first move. duration_ms is
        then the target of the pauses, and the result gives the real time. It is slower than the
        default. Use it on sites that score how input moves; games and pages that do not look at
        input are fine without it.

The result says how many moves were sent and over how long, and what the page did. The button is
let go in every case: a dialog, Take over or an error cannot leave it down. A page that is still
loading may ignore the press (pannellum drops a mousedown until its image is in, so a first drag
reads "NO page change detected"): wait for the page's own ready signal, then drag again.

A stroke that began beside the page's canvas and changed nothing, or went on over the canvas, says so, with the canvas's box: a 3D board only
turns when the press lands on it. To see what a stroke did to a board, put a `screenshot(region=...)` before and
after it in one workflow_run.
