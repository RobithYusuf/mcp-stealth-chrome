Poll a JavaScript predicate and return its truthy value.

The expression is evaluated in the selected tab without changing active focus.
It must be a predicate or a side-effect-free value expression. `await` works inside it:
`await fetch(u).then(r => r.ok)`. Statements do not (it is one expression); wrap them as
(async () => { ...; return v; })().
poll_ms (default 500) is the gap between tries: a page followed in real time (a game, a
rhythm) wants 20 to 50.

allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
    the masks hide. True runs it anyway, and the result says it is unchecked.
