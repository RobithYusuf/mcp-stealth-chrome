Poll a JavaScript predicate and return its truthy value.

The expression is evaluated in the selected tab without changing active focus.
It must be a predicate or a side-effect-free value expression. `await` works inside it:
`await fetch(u).then(r => r.ok)`. Statements do not (it is one expression); wrap them as
(async () => { ...; return v; })().
poll_ms (default 500) is the gap between tries: a page followed in real time (a game, a
rhythm) wants 20 to 50.

allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
    the masks hide. True runs it anyway, and the result says it is unchecked.

then_key: press that key (a real key press) when the condition holds. The page itself checks the expression every
frame, so nothing travels between the check and the press but the answer; waiting in one step and pressing in the
next cost 20 ms at best and up to 489 ms on a busy computer. The reply has sent_ms_after_true (from the moment the
condition held, on the page's clock) and the value. The effect of the key is not checked.
An element that reaches a line: `document.querySelector('#reel').getBoundingClientRect().top >= 300`.

press_value: the value the expression returns is the list of keys to press, read ahead from the page, as a rhythm
game's chart: [{"key": "ArrowLeft", "in_ms": 180}, {"key": "ArrowUp", "in_ms": 420, "hold_ms": 300}]. in_ms counts
from the moment the page returned the list, so a slow answer delays no key that is still ahead. Keys are sent side
by side: a held one does not hold up the next. At most 200 keys, 60 s ahead, 10 s held. The reply lists each key
with how late it went out (late_ms), or, above 20 keys, only those late or not sent, with the median
(median_late_ms), and says when some were more than 25 ms late. A wrong list presses nothing. A
dialog, or the person taking over, stops the rest, and the reply counts the keys that were not sent. To go on along a
chart, call it again in a repeat_until and keep in the page which notes were already returned.

`timeout` is taken for timeout_ms: up to 600 as seconds, from 1000 as milliseconds; between them it is refused.
