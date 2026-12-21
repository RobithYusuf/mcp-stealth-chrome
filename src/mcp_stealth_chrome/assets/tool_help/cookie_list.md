List cookies (optionally filtered by URL), with their values hidden by default.

A session cookie is a credential, and whatever this returns lands in the agent's
transcript. So each value is replaced by "***" plus `value_length`, which is enough
to see that a cookie exists and is non-empty.

Args:
    url: only cookies that apply to this host or URL
    reveal_values: True returns the real values. Only when the value itself is
        needed; to reuse a session, cookie_export or http_request does not need it.

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
