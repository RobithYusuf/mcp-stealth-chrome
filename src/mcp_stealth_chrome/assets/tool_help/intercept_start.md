See a request, and optionally stop it, BEFORE the server gets it: "what would this button actually
send?" without sending it. A hand patch of window.fetch misses XHR and anything the page captured before
your script ran, and cannot stop a request in flight; this works at the CDP layer and sees every request.

Args:
    url_pattern: CDP glob, e.g. "*/api/*" or "*delete*". "*" matches all.
    action: "observe" lets matching requests through and records them; "cancel" aborts them (the page sees
        a network failure); "mock" answers them locally with mock_status/mock_body.
    methods: comma list to target, e.g. "POST,DELETE"; other methods pass untouched. Omit for all.
    mock_status / mock_body / mock_content_type: the canned response.
    auto_disable_after: seconds before interception turns itself off, since one left on with a dead
        handler wedges the page silently. 0 disables the timer.
    max_events: ring-buffer size for the log.

Read what was seen with intercept_log(), end it early with intercept_stop(). dry_run() is the preset for
exploring without mutating.
