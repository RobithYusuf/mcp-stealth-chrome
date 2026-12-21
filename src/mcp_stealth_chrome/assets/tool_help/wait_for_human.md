Wait for objective evidence that a local human handoff completed.

Args:
    timeout: seconds to wait. Defaults to the timeout given to
        request_human_help, or 300s when there is no pending handoff.
    done_url_contains: finish as soon as the URL contains this substring
    done_selector: finish as soon as this CSS selector appears

While the overlay's bar shows the request, only the person's answer there (Done, Resume
agent) or one of these signals ends the wait; the bar shows Done even with overlay_bar off.
Without the overlay and without a signal, a page change is weak evidence: it counts only
5s after request_human_help (or after this call) and once it held 2s, the result says what
changed, and the request stays pending for a later wait. A timeout is an error: the request
stays pending, the bar stops showing it, and the next wait_for_human shows it again. A
browser or tab that closes during the wait ends it as an error too.
Without a request_human_help on this tab nothing was handed over, so the result says the
change it saw was measured from this call, not from a person's work.
