Wait until the page actually CHANGES, and report what changed.

The "click, then wait for the result" pattern belongs in one call. With no
arguments it waits for any structural change from the moment it is called —
useful right after a click when you don't know what the result looks like.

Args:
    selector: wait until this CSS selector appears (or disappears if gone=True)
    text: wait until this text appears in the visible page (or disappears)
    url_contains: wait until the URL contains this substring
    gone: invert selector/text — wait for it to go away instead
    timeout: seconds to wait before giving up (returns an error saying so)
    poll: seconds between checks
    stable_ms: wait for a text to finish: the visible text of every element `selector` matches (the whole page
        without one) has to differ from what it was at the call, and then stay the same for this many ms.
        For an answer that streams in, results that follow typing, a total that is worked out again. Call it right
        after the action: a text that had finished before the call has nothing left to change, and the timeout
        says so. The reply gives lengths, not the text. Not with text, url_contains or gone.

Returns what satisfied the wait and how long it took, so a timeout is never
mistaken for a silent success.
