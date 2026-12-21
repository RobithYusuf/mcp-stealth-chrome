Begin capturing network requests + responses with full headers.
Capture covers only this tab's CDP session, not out-of-process iframes, workers or service
workers; block_ads and save_bodies use separate connections with their own target coverage.
Capture is bound to the tab where it starts; selecting another tab does not move or stop it.

Args:
    capture_bodies: if True (default), also indexes by request_id so
        network_get(include_body=True) can fetch response bodies on
        demand via CDP Network.getResponseBody.
    keep_bodies: have Chrome keep response bodies past a navigation, so a body can still
        be read after the page moved on (a page that navigates as soon as its fetch
        returns). Off by default: Chrome then drops a body with its document. The cost:
        kept bodies stay in Chrome's memory for this tab until it closes, up to
        CAPTURE_BODY_BUFFER_BYTES (64 MB), and nothing frees them earlier.
    save_bodies: write response bodies to files instead of the transcript, in every tab and
        popup of this browser, past navigations: [{"url_pattern": "*/api/item*", "name": "item",
        "extract": ["data.title"]}]. Each match is one JSON line {"meta": {request_url, page_url,
        ts, status, mime}, "body": ...} in ~/.mcp-stealth/exports/<date>/<name>.jsonl, masked
        as network_get shows it. extract paths: "a.b" a key at each dot, "a[]" each element of
        a list, "{x,y}" last keeps those keys; a path that finds nothing is null, named in
        meta.missing. A plain network_start() leaves saving on; save_bodies=[] stops it.
        Counts: network_save_status().
    reveal_values: save_bodies only: True writes the files unmasked, "body" shows values
        under a secret-named parent, as network_get(reveal_values=...) does.
