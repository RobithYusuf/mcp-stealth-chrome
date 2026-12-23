Scroll page via REAL mouseWheel CDP events (not JS scrollBy).

humanize=True (default): variable chunks 50-150px + micro-pauses + 20%
reading-pause chance — bypasses DataDome/PerimeterX behavioral detection.
humanize=False: instant scroll (faster, less stealthy).

Directions: up | down | top | bottom

Reports how far the window really moved, and when the scrollable height grew (a feed
loaded more). The wheel keeps going while anything moves or grows; once neither does for
450 ms it stops and says so. "did not move" means it is already at that end, cannot
scroll, or the wheel went to a scrollable element under the pointer. When the window is not at that
end and nothing moved, the result says what is in the way: the element at the wheel point (the viewport
centre), a viewport that overflow: hidden stops a wheel from moving, a non-passive wheel listener the page
may cancel the wheel with, the element that does scroll, and a call that moves it. The position is read
once it has stayed put for two reads one frame apart, or is exactly where it was sent (a smooth scroll is still moving at the first change).
For down and bottom the result says the window is at the end of the page only when under 1 px
is left below it; "bottom" jumps again, up to three times, when the page grew or the first
jump fell short, and says "NOT at the end" with the pixels left if it still did.
The position is remembered per tab, and mouse_click_xy says when the page scrolled again since.

ref or selector: scroll the list, panel or dialog that is that element, or the nearest one that holds it. The wheel goes
to a point of it that nothing covers and that no list inside it would take, and the result gives its own scrollTop
before and after and how much is left below. "top" and "bottom" set its position without a wheel. An element that is in
nothing that scrolls is an error, and nothing moves.
