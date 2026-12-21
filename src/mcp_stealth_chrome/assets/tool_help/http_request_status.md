Poll a tracked http_request — or list every one this session remembers.

An http_request that outran its wait_timeout is still running. This is how
you collect its eventual response instead of firing a duplicate.

Args:
    request_id: which request. Omit to list all tracked requests.
    wait_timeout: block up to this long for a pending request to settle
        (0 = read the current state and return immediately)
    forget: drop the record after returning it (frees the buffer early)

allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns
    the whole page, masked parts included. True runs it anyway, and the result says so.
