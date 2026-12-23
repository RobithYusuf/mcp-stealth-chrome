Press a key and report what was observed, not only that it was sent.

Args:
    key: a character, a name (Enter, Tab, Escape, Backspace, ArrowDown, Home, F5)
        or a combination (Control+a, Shift+Tab).
    verify: compare the page before and after. False sends the key and says the
        effect was not checked.
    settle_ms: how long to watch for an effect. A form submitted by Enter takes a
        moment to navigate, so this stops as soon as something changes.
    hold_ms: keep the key down this long (up to 120000) before the keyup, as one call: keydown,
        the wait, keyup, all trusted. 0 is an ordinary press. A single key only, not a
        combination; hold a modifier with key_down first.
    repeat: with hold_ms, send keydown with repeat=true after 500 ms and then about every
        33 ms, as a keyboard does (a modifier key never repeats). False sends one keydown.

"NO page change detected" means nothing this tool can see moved within settle_ms.
The key was still delivered, and a handler may have acted without touching the DOM.
"Not counted, because it was already changing by itself" names text such as a clock that changed, but had been changing
before the key as well. Any other change is named: `<p#total> "3" → "4"`.
Modifiers held with key_down are set on the event, and the result lists what is still held.
A key that opened a tab says so. "did NOT reach the page" is an error: the page received no key event at all, so
something outside it, such as a window of the browser itself, has the keyboard.
