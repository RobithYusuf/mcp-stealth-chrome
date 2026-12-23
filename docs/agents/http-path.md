# The browserless HTTP path

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

- `curl_cffi` presents a real Chrome JA3/JA4, matching the browser this server drives. `http_request`, `scrape_markdown`
  and `smart_fetch` never launch a browser; `smart_fetch` escalates only when the page looks blocked or SPA-empty.
- `web_search` retries an empty HTTP search through the browser SERP only when a browser already runs (only
  `browser_launch`/`spawn_browser` start one). An empty result carries `browser_escalation` (tried and empty, not tried
  because no browser runs, or `use_browser='off'`), or two empty searches right after a `/mcp` reconnect read as "the
  browser SERP failed too".
- A soft-blocked engine answers 200 with unrelated results, for minutes at a time: 0 of 8 HTTP searches were usable, and
  22 of 24 a quarter of an hour later (23 Dec 2026). `_looks_decoy` wants two of the query's words in a third of the
  results: 0 of 69 genuine result pages were dropped, and it catches the two that passed on one shared word (Indonesia,
  Cara). `_search` and `_browser_serp` return `(results, engine)` and never decoys, so a caller needs no check of its own:
  `deep_research` used to fetch decoys as sources when no browser ran, and `social_research` did not check at all.
- Asking Bing again does not help while it is blocking: 0 of 10 queries recovered in 4 tries, nor did its cookies, another
  market or its RSS form (1 of 42), while a browser on the same machine got real results. So no retry over HTTP; the
  browser asks DuckDuckGo first, and leaves an engine 3 s after its page loaded with no results (Brave's check cost 10 s).
- `export_curl` emits a `curl` string and an `http_request(impersonate='chrome')` call and recommends the second: plain
  curl sends a curl TLS fingerprint, and a request that worked in the browser fails for reasons no header diff explains.
- Volatile headers (`Content-Length`, `Host`, `:authority`) are dropped, not replayed stale; a mismatched Content-Length
  is itself a bot signal.
- An API that needs a header only the page's own scripts can sign is not replayed here: the page calls it and
  `network_start(save_bodies=[...])` writes what it got to files (`state-instances-capture.md`).

## Redirects and cookies in `http_request`

- `http_request` follows redirects itself (`allow_redirects=False` per hop, 30 at most, then curl's error 47 as before),
  because curl carried every caller header to any host a redirect named (`X-Api-Key` reached a third party; curl's own
  rule drops only Cookie and Authorization). Caller headers go only to the first origin (scheme, host, effective port);
  `headers_not_forwarded` names what stayed behind, `redirects` lists the hops. 303 (not HEAD) and 301/302 after a POST
  continue as a GET without the body; only http and https Locations are followed. A later hop's failure reports the
  chain and `failed_at` (masked), never `not_executed`: the first server got the request.
- Error 47 is the module's own `_TooManyRedirects`: curl_cffi 0.7 has no `TooManyRedirects`, and the ImportError read as
  "curl-cffi not installed", `not_executed`, after 31 requests.
- Browser cookies are seeded into the session's own jar before the first hop, host-only for the first host, each with
  its own path, Secure flag and expiry (`_seed_host_only`): sent to that host on another port, never to another host, a
  `/admin` cookie never to `/public`, a Secure one never over plain http to a real host name, and replaced by a
  same-name cookie a response sets. curl, like Chrome, treats `localhost`, `127.0.0.1` and `::1` as secure, so a test of
  that rule needs another name (`CURLOPT_RESOLVE` in `test_sweep_fixes.py`). Until 0.19.1 a name to value dict seeded
  every cookie as path `/` without Secure, so Secure ones went out over http and path-scoped ones to every path.
- `localhost` and `::1` go through the jar too: as a dict, curl_cffi named them `localhost.local` and curl never sent
  them, and the `Cookie` header that replaced it was dropped on a redirect to another port.
- Never pass them as the request's `cookies=`: curl_cffi up to 0.15 copied curl's whole store back into the jar after
  each response, so they reached later hops; from 0.16 it copies only what responses changed (`COOKIECHANGES`), and
  every redirect after the first went without them while uv.lock (0.15) kept every suite green. Measured on 0.7.0,
  0.7.4, 0.10.0, 0.13.0, 0.15.0, 0.16.3 and 0.17.0.
- `cookies_sent` is per request: the final one at the top, each redirect's on its hop (`_cookies_for`, curl's rules,
  checked against what the server received).
- Hosts are compared in canonical form (`_canonical_host`: lower case, no trailing dot, IDNA A-label by UTS 46): Chrome
  stores an IDN cookie under `xn--bcher-kva.example`, which a URL written `bücher.example` did not find. A host IDNA
  cannot encode matches nothing; the jar is seeded under the A-label, the host curl sends.

- Vision provider credentials follow the same destination invariant: an environment key is sent only to its paired environment base URL or provider default. A caller-provided different `base_url` requires an explicit `api_key`; URL comparison normalizes scheme, host, effective port and trailing-slash path, and rejects userinfo. Anthropic requests use the resolved base URL, and GitHub `Authorization` is retained only on `api.github.com` or `raw.githubusercontent.com` on every redirect hop.
- Mask the complete JSON before shortening its text preview. A malformed JSON-looking body is omitted with its size, including in capture output; parsing a truncated prefix is not redaction.

## Cookie export formats

- `cookie_export` with `scope="site"` matches the requested host and its subdomains by DNS-label boundaries, plus applicable parent-domain cookies. It must not use substring matching, so `notchatgpt.com` and `chatgpt.com.evil.test` are excluded.
- Cookie-Editor JSON is the default export format. It follows the `chrome.cookies.Cookie` shape: `expirationDate`, `hostOnly`, `httpOnly`, `name`, `path`, `sameSite`, `secure`, `session`, `storeId`, `value`, and `partitionKey` when present. The source is Cookie-Editor `moustachauve/cookie-editor` `interface/lib/jsonFormat.js` and Chrome's `chrome.cookies.Cookie` API shape.
- `format="playwright"` and `format="json"` retain the previous `expires` JSON shape. Netscape session cookies use the Cookie-Editor convention of current time plus 86400 seconds, and the tool states that convention in its result. Masked exports never produce a usable import file.
- `cookie_import` sets a host-only cookie through a URL built from the cookie itself: http unless it is Secure, and its own path. An https URL made Chrome store a plain cookie as Secure, and without the path `/app` became `/`; an http site then never got it back.
- JSON `null` for sameSite (Cookie-Editor's "unspecified") is not SameSite=None. Reading `str(None)` as "none" turned it into SameSite=None, which Chrome refuses on a cookie that is not Secure.
- `cookie_import` reads an expiry in seconds, ms, us, ISO 8601 and HTTP dates (`_cookie_expiry`). A date used to become a
  session cookie without a word, so an imported login was gone after the next close; one that cannot be read still does,
  and is named. An expired cookie is not sent: Chrome answers it by deleting the live cookie of that name.
- `Network.setCookies` drops a refused cookie without an error. `cookie_import` reads `Storage.getCookies` afterwards and counts only what the browser holds (`imported N of M`, the refused names, an error when none was stored).
- `tests/test_cookie_roundtrip_e2e.py` proves these on real Chrome: export, a new browser, import, export again, and the Cookie header the server receives.
