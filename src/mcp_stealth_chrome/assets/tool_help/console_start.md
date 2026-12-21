Begin capturing console messages + uncaught exceptions of the active tab.

Arms the listener on THIS tab only. Call it again after switching or opening a tab.
mode="quiet" (default) does not enable the Runtime domain. A page can tell Runtime is
enabled: it sets Error.prepareStackTrace, logs an Error and sees its function run
(measured, Chrome 159). Quiet mode reads the Console domain instead (the probe stays
false) and a document-start listener for uncaught errors and unhandled rejections
(a pristine console.debug line with a secret prefix; the page's own listeners and the
Error.stack of its errors are not touched). What it cannot see: object contents (a logged
object is its text, such as [object Object]), stack traces, errors thrown before the
listener was installed on the current document, and a frame in another process.
mode="full" enables Runtime: object descriptions, exception stacks and the replay of
messages, but a protected site can detect it. console_stop turns either off; it does not
undo what a page already saw. The reply says which mode ran.
