Find and click the element whose text matches, and report what really happened.

Args:
    text: text to match
    exact: True for exact match, False (default) for fuzzy best-match
    verify: compare a page fingerprint before/after and say so when nothing
        changed (default True). This is what distinguishes a real click from
        one that was dispatched into a void.

Never claims success on finding alone: if the element is obscured, hidden,
disabled or off-viewport, this does not pretend otherwise — it first looks
for another element carrying the same text that IS reachable (scrolling it
into view if needed), and only errors, naming the blocker, when there is
genuinely nothing clickable.
