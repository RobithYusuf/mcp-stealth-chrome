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

Returns what satisfied the wait and how long it took, so a timeout is never
mistaken for a silent success.
