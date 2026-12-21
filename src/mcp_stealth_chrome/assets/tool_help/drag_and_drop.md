Drag from (start_x, start_y) to (end_x, end_y) with real mouse input.

Args:
    steps: how many mouse moves between the two points (1 to 1000). More steps are a
        smoother drag; a page that turns a drag into a scroll or a rotation sees more
        events.
    duration_ms: the whole drag, from the press to the release (default 20 ms a step). Spread
        evenly over the steps, so a slower drag moves less per event. One gesture may take
        at most TOOL_ACTION_TIMEOUT less 5 seconds (25 by default); longer is refused. With
        humanize it is the target of the sleeps between moves, and the result says the real time.
    humanize: a drag as a hand makes it (default False, the fast straight drag). The pointer
        travels to the start along a curve, in the time Fitts' law gives for the distance (not one
        jump), rests on the start for a moment before the press, waits a beat after it, then follows a
        slightly bowed curve with an ease in and out, uneven pauses and a pixel of jitter, and ends
        exactly on (end_x, end_y). `steps` is then a minimum: the drag gets enough moves that none
        jumps much more than 6 px, so a page that counts drag moves still sees a drag. It takes
        seconds, not tens of milliseconds. Use it on sites that score how input moves; games and
        pages that do not look at input are fine with the default.

Reports whether the page changed, since nothing else says the drop landed, and where the
pointer ended. A page that is still loading may drop the press (pannellum does until its image is
in): a first drag that reads "NO page change detected" may be that, so wait for the page's own
ready signal and drag again. The button is let go in every case, also when a dialog or Take over stops it.
