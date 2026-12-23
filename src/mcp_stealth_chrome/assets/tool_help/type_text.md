Type into the focused element (or the selector or ref, focused first), one real key press per character.

It types at the caret: text already in the field stays (fill clears the field first).
A newline presses Enter in a textarea or contenteditable and is refused in a single-line field,
where it would submit the form. Use press_key for shortcuts when no field has focus.
humanize=True types like a person, mean_delay seconds between keys on average, Shift for capitals.
typing_profile (implies humanize): "natural", "careful", "fast" or {"wpm", "typo_rate", "seed"}.
wpm is the speed inside one call: the page read 205, 265 and 278 for those targets. A text cut into several calls
is slower as a whole, since each further call adds about 0.14 s (checks before and after the keys): six calls read
193, 243 and 254. Type a text in one call and end it early with stop_when.
require_focus (a CSS selector): refused before the first key when the focus is not in a matching element, and
stopped with an error once the focus leaves it (a dialog, a command palette, an advertisement's iframe). It looks
every 40 ms, so a key or two may still go elsewhere; the error counts them. A selector that matches several fields
("#otp input") lets the focus go from one to the next.
Without it a text whose focus moved is typed to the end, and the result says how many keys went where. Keys that
reached no field, or went into an iframe, make it an error.
stop_when ("text:...", "selector:...", "js:...") ends typing at a clean point.
The result says what the field reads and whether the page settled. A focused element that is not a
text field (a div with tabindex) gets key events only, and the result says nothing can be read back.
