Retrieve captured console messages WITH the capture status.

Returns {attached, capturing, since, total, returned, messages} rather than a
bare array, because an empty array alone is ambiguous: it cannot tell you
whether the page logged nothing or nothing was ever listening. `attached`
false + empty means NOT MONITORED — not "no errors".

Messages are chronological (oldest first within the last `limit`).

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
