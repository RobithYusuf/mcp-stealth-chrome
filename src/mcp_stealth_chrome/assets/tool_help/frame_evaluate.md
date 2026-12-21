Run JS inside the first child frame whose URL matches a regex.

A same-origin frame runs it in the page's own context. A cross-origin frame
(reCAPTCHA bframe, payment widgets, third-party embeds) refuses that, so it
runs in an isolated world instead: the DOM is the same, but the frame's own
JS globals are not visible. The result says which one happened.

Top-level `await` works. In a same-origin frame `await expr` runs in the frame's own context; code with
several statements and an await runs in the isolated world, in Chrome's REPL mode (the result says so).

allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
    the masks hide. True runs it anyway, and the result says it is unchecked.
