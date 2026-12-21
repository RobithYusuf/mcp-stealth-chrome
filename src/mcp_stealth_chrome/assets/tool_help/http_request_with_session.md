Authenticated HTTP request on the BROWSER's session: cookies from the active tab
(use_browser_cookies=True in http_request) plus an Authorization header, auth_header or the one from
network_index (the most recent same-host request captured via network_start). A page that holds its bearer
token in JS memory only emits it after navigate or an interaction, so call network_start once at session
begin.

Args:
    url, method, json_body, data, impersonate, return_mode, timeout, wait_timeout, connect_timeout: same as
        http_request, including the tracked lifecycle: a slow call hands back a request_id for
        http_request_status
    extra_headers: merged on top of auto-detected ones
    auth_header: explicit bearer / basic value, e.g. "Bearer eyJ..."

Returns same shape as http_request.

allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns the
    whole page, masked parts included. True fetches it anyway, and the result says so.
