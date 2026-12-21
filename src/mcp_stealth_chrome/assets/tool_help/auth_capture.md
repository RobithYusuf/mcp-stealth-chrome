Watch for the next N requests whose URL contains a pattern and return their headers (Authorization,
X-CSRF-*, etc.): for SPAs that hold bearer tokens in JS memory, never in localStorage. Values are hidden
unless reveal_values=True (tool output lands in the transcript). After network_start,
http_request_with_session reuses a token seen on the same origin without showing it.

Args:
    filter_url_pattern: case-sensitive URL substring, e.g. "/api/" or "graphql" (for regex, network_get)
    count: stop capturing after this many matches (default 1)
    timeout: max seconds to wait (default 10)
    include_response_headers: also wait for and return response headers
    reveal_values: return credential values as they are. "body" shows request body values under a
        secret-named parent and keeps headers, URL secrets and body values whose own key is secret-named
        hidden; the reply is then {reveal_values, note, entries}.

Returns JSON array of {url, method, request_headers, request_body, [response_headers, status]}.

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
