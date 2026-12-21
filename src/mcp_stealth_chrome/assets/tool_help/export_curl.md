Turn a captured browser request into a runnable curl AND an http_request call.

After network_start() and the action you care about, get the command that reproduces a request outside
the browser. Use the `http_request` form: anti-bot systems key on plain curl's TLS fingerprint and block
a request that passed in the browser; http_request(impersonate="chrome") keeps Chrome's JA3. Credentials
are hidden unless reveal_values=True (tool output lands in the transcript); the http_request form still
replays the session, since it takes the cookies from the browser.

Args:
    request_id: id from network_get(). Omit to search by url_contains.
    url_contains: pick the most recent captured request whose URL contains this substring.
    method: also require this HTTP method (e.g. "POST") when searching.
    include_cookies: attach the browser's current cookies for that URL; off gives a shareable command with
        no session in it.
    reveal_values: real cookie and credential values in the output, so the curl string runs as shown.
        "body" shows the request body's values under a secret-named parent; headers, cookies, URL secrets
        and body values whose own key is secret-named stay hidden.

Returns the matched request, a `curl` string, and an `http_request` call.

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
