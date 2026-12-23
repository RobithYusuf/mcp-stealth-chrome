Web search without a browser or paid API, for discovery in place of tavily/exa. Escalation:
  1. curl_cffi SERP (browserless, light): Bing by default (mkt=en-US), DuckDuckGo fallback.
  2. If that is soft-blocked or empty AND a browser is running, a browser-driven SERP (real Chrome
     fingerprint, live DOM). use_browser="on" forces it, "off" disables it.
  2b. engine="brave": Brave's own index via the browser SERP; needs a browser (browser_launch) and works
      best on a warm profile. On a new headless profile Brave gave 0 or 1 result and Google none (23 Dec
      2026, 16 searches), so DuckDuckGo and then Bing are asked in the browser when the chosen engine has
      nothing usable.
  3. engine="exa": Exa neural search (BYO EXA_API_KEY), reliable and semantic.

proxy: a residential/mobile proxy (or the RESEARCH_PROXY env), the only thing that beats IP-level blocks
(rate-limited SERPs, datacenter bans).

A search engine that suspects a robot can answer with unrelated results (often adult or chat sites)
instead of an error. Results are dropped when under a third of them carry two of the query's words, or
when none is on the host a site: names. A query with a single meaningful word cannot be judged this way:
check that its results fit.

Returns {query, engine, results_from, count, via:"http"|"browser", results:[{title,url,snippet}]}.
results_from appears only when another engine than the one asked for supplied the results.
