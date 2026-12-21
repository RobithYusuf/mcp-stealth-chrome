Compare current state vs an earlier storage_snapshot. Returns JSON
showing what changed (added/removed/modified per area + url change).

Diffing across a login is exactly when new values are session tokens, and this
output lands in the transcript. So values read "*** (N chars)" unless
reveal_values=True; whether something changed is reported either way.

Pattern:
  storage_snapshot("before")
  <do an action e.g. click login>
  storage_diff("before")  → returns what the action actually changed

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
