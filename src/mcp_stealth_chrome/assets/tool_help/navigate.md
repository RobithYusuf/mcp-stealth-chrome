Navigate the active tab to url. wait_until: load|none.

The navigation commit is bounded by 30 seconds. If the page has not committed, the server stops
the load and says whether that stop was confirmed; if it cannot confirm the stop, the result says
the tab may still be loading. A response that arrives just after the bound and is proved loaded is
reported as success with a note. wait_until=load then waits for readyState=complete up to 15 seconds.

Reports the OBSERVED postconditions: requested_url, final_url, redirect_chain, status, ready_state. After
a redirect, read final_url.

auto_verify: if True (default), detect a Cloudflare / Turnstile challenge after load and click its
checkbox (CDP-level click, max 2 attempts). False opts out.

timeout: maximum seconds to wait for the navigation to commit. None uses the server default (30s).
It must be finite and greater than 0, and is capped at 300s.

Refused requests: a line after the result names the page's own (same-origin) requests that came back 401, 403,
429 or 503 with cf-mitigated, or 403 or 429 on fetch, XHR, script or wasm without it; at most three URLs, masked,
then a count. It covers what had answered by then, dedicated workers included (status only, no headers). A request
made later is in describe_page's "refused_requests". No line means none was seen, not that none will come.

A site's verification page (a bot check that stayed) answers with the antibot_tripwire setting: by
default an error starting "antibot_paused:" that says what fired, asking the person in the overlay's bar.

focus: if True, bring the tab's window to the OS foreground after navigating. Off by default, since it
takes focus from whatever the person is doing; tab_focus does the same on request.

expect_url: fail when final_url does not match. Glob when the pattern contains * ? or [ ; otherwise a
    prefix match, so "https://x/admin" accepts "https://x/admin?tab=1". A final_url that could not be
    read FAILS the check.
expect_status: fail when the document HTTP status differs. An unmeasured status (about:blank,
    same-document navigation) also fails.

An unencrypted http:// site: Chrome 159 shows its own warning instead of the page (localhost is not affected). The reply is
an error that names it, with failed_url. Use the https:// address, or http_request to read it without the browser, or launch
with extra_args=["--disable-features=HttpsFirstBalancedModeAutoEnable"], which lifts the warning for every site until that
browser closes. Nothing typed on an http:// page is encrypted.
