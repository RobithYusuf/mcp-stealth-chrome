Explicitly replay a tracked http_request. Nothing here ever auto-retries.

Refused when the first attempt's outcome is UNKNOWN and the method can have
side effects — a POST that timed out on read may already have been applied,
and replaying it silently would double it. Pass confirm_side_effects=True to
say you have decided that is acceptable.

Browser cookies are re-snapshotted so an expired session does not replay a
stale jar; everything else (headers, body, transport) is reused verbatim.

Returns a NEW request_id — the original record is left untouched.

allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns
    the whole page, masked parts included. True runs it anyway, and the result says so.
