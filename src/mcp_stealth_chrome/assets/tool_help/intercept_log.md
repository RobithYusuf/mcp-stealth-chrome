Read what interception saw, with its status attached.

Reports whether interception is still active and why it stopped, because an
empty log means nothing on its own: it cannot otherwise be told apart from
"never started" or "the deadline already fired".

Credential headers, fields and query parameters read "*** (N chars)" because tool
output lands in the transcript; reveal_values=True returns them. reveal_values="body"
shows body values under a secret-named parent and keeps credential headers, URL secrets
and body values whose own key is secret-named hidden. Bodies other than JSON or forms
cannot be read field by field and pass through.

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
