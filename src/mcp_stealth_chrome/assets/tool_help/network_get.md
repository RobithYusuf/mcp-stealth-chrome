Retrieve captured network events.

Capture covers only this tab's CDP session, not out-of-process iframes, workers or service
workers; block_ads and save_bodies use separate connections with their own target coverage.

Args:
    limit: the newest `limit` entries, oldest first; limit=1 with filter_url is the latest matching request
    fields: only these fields of each entry, as dotted paths: ["status", "response_body.data.id"]. A path into
        response_body or request_body reads it as JSON, whole, so max_body_bytes cuts each value and not the
        body; a body that is not JSON stays as text. Implies full, and include_body when it names
        response_body. A field no entry has is listed in fields_not_found. Masking comes first.
    filter_url: substring filter on URL
    include_body: return response bodies, cut to max_body_bytes. Needs network_start(capture_bodies=True),
        which has Chrome keep bodies outside the page (CAPTURE_BODY_BUFFER_BYTES, 64 MB in all, oldest
        dropped first; one body up to CAPTURE_BODY_MAX_BYTES, 10 MB), readable after the page navigated.
    max_body_bytes: cap per-body length (default 10000). A binary body (a picture, a font) is not returned: its
        type and size are named instead (inspect_image saves a picture).
    full: True returns entries with full headers and body fields from network_index (after network_start).
        headers_source="wire" means Chrome supplied the network headers for this hop;
        "page" means only the page's view is available (wire headers not observed).
        False (default) = the legacy flat event stream.
    reveal_values: True returns credential headers, fields and query parameters as they are; by default
        their values read "*** (N chars)", since tool output lands in the transcript. "body" shows body
        values under a secret-named parent (a token vault's {"gatewayTokens": [...]}) and keeps credential
        headers, URL secrets and every body value whose own key is secret-named hidden; the reply is then
        {reveal_values, note, entries}. Bodies other than JSON or forms pass through as they are.
    resource_type: only these CDP resource types, comma separated, any case: "xhr,fetch" leaves out
        documents, scripts, styles, images and fonts.
    max_url_len: longer URLs are cut, and the entry says by how much (`url_cut`); 0 keeps every URL whole.

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
