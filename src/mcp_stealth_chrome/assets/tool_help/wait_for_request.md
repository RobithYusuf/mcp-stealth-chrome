Block until a network request matching url_pattern is observed.
Replaces the setTimeout(2000)+poll anti-pattern.

Args:
    url_pattern: substring match
    method: optional HTTP verb filter (GET/POST/...)
    timeout: max seconds to wait
    require_response: also wait for the response phase (default True)
    reveal_values: return credential headers and fields as they are, not "*** (N chars)".
        "body" shows request body values under a secret-named parent and keeps headers,
        URL secrets and body values whose own key is secret-named hidden.

Returns JSON of the matching entry (url/method/status/request_headers/
response_headers).

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
