Press a key and keep it down until key_up (trusted Input.dispatchKeyEvent).

The event carries the same key, code, keyCode and text press_key sends, so Enter or a letter
acts on the page and an arrow key does what a held arrow does. The key stays down across tool
calls, workflow steps and navigations; use it with wait_for_function in one workflow_run to
steer a real-time game with no model round trip between reading and pressing.

Args:
    key: one key: a character or a name (ArrowRight, Space, Shift, Control). Not a combination;
        hold the modifier with its own key_down and then press the other key.
    repeat: send keydown with repeat=true after 500 ms and then about every 33 ms, as a keyboard
        does. Chrome sends no repeat over CDP by itself (measured). Modifier keys never repeat.
        False sends the single keydown.
    if_not_held: a key that is already held is left as it is: nothing is sent and the result says
        "already held, nothing sent". For loops and retried steps. False (default) refuses, because
        a second key_down usually means the first was not let go.

Modifier keys held here (Shift, Control, Alt, Meta) are set on later key and mouse events.
Every result lists what is still held ("still held: ArrowUp"). A key is also let go when the
browser or the tab closes and when the person presses Take over, and the next result says so.
