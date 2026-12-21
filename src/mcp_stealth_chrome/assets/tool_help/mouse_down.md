Press a mouse button at (x, y) and keep it down, until mouse_up.

Moves the pointer to the point first, then sends a trusted press with that button's
`buttons` mask, so the page sees pointerdown and mousedown (right and middle too). Moves
while it is held (mouse_move, mouse_replay, mouse_drag_path) carry the mask: they are drag
moves. Every result lists what is still held. A button is also let go of when the browser
or the tab closes and when the person presses Take over; the result after says so.

Args:
    x, y: viewport CSS pixels.
    button: left | right | middle.
    if_not_held: a button that is already held is left as it is: the pointer does not move, nothing
        is sent and the result says "already held, nothing sent". False (default) refuses.

The page's reaction is not checked: read the page, or use mouse_up and look.
