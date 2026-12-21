Replay a recorded mouse path (from mouse_record).

Without `button` this sends mouse MOVES ONLY: the pointer travels the path and no button is
pressed, so nothing is drawn or dragged (pointermove with buttons=0, a hover). With a
button it presses at the first point, moves through the path with that button's `buttons`
mask on every move, and releases at the last point: a trusted stroke.

Args:
    path_json: JSON array of {t, x, y} from mouse_record
    speed: 1.0 = original speed, 2.0 = 2x faster, 0.5 = slower
    button: left | right | middle to press for the whole path; left out, no button is pressed.
        The button is let go in every case (a dialog, Take over or an error).
