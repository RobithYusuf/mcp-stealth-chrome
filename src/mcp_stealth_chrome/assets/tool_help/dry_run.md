Explore a logged-in account without changing anything.

Blocks every mutating request (POST/PUT/PATCH/DELETE by default) and records what would have been sent:
method, URL, headers, body. GET and HEAD are untouched, so the app stays navigable while nothing can be
created, edited or deleted. To see which endpoint a delete button calls, click it and read the stopped
request in intercept_log(). The page shows blocked calls as network errors: the intended signal, not a bug.

Args:
    enable: False turns dry-run off (same as intercept_stop).
    url_pattern: narrow to one API surface, e.g. "*/api/*".
    methods: which methods to block.
    auto_disable_after: seconds before it lifts itself, so a forgotten dry-run does not silently break later
        work.
