Type into the focused element (or the selector or ref, focused first), one real key press per character.

It types at the caret: text already in the field stays (fill clears the field first).
A newline presses Enter in a textarea or contenteditable and is refused in a single-line field,
where it would submit the form. Use press_key for shortcuts when no field has focus.
humanize=True types like a person, mean_delay seconds between keys on average, Shift for capitals.
typing_profile (implies humanize): "natural", "careful", "fast" or {"wpm", "typo_rate", "seed"}.
stop_when ("text:...", "selector:...", "js:...") ends typing at a clean point.
The result says what the field reads and whether the page settled. A focused element that is not a
text field (a div with tabindex) gets key events only, and the result says nothing can be read back.
