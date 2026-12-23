Execute JavaScript in the page and return the value of the last expression.

Top-level `await` works: `await fetch(u).then(r => r.status)`. The text runs as it is first; when Chrome
refuses it only for an `await` outside an async function (nothing ran), it runs again in Chrome's REPL
mode, as the DevTools console does. There, a `let` or `const` of a name an earlier evaluate declared
outside that mode is refused: wrap the code as (async () => { ...; return v; })() to avoid that.
Plain evaluation too: Chrome keeps a top-level let, const or class for the page, so a second evaluate
declaring the same name fails with "has already been declared"; the error says how to avoid it.

timeout_ms: how long the server waits for the result, 1 to 600000 (10 min), default 30000. Past it the
    tool returns a timeout error; the page keeps running the script, which this tool cannot cancel.
    This is the server's whole limit. A client may also stop waiting sooner on its own (some move calls
    over about 120 s to a background task, whatever timeout_ms says): for a long job start it in the
    page, store the result in a window variable and poll with a short evaluate or wait_for_function.

``survive_navigation`` explicitly retries once after a navigation interruption;
callers must only use it for idempotent expressions because arbitrary JavaScript
may have side effects before navigation starts.

allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
    the masks hide. True runs it anyway, and the result says it is unchecked.

An expression that presses something (`.click()`, `new MouseEvent(...)`) and gives no value is answered with a reminder
that click and click_text press for real: a script's event has isTrusted=false, and nothing checked what the page did.
