Web search without a browser or paid API, for discovery in place of tavily/exa. Escalation:
  1. curl_cffi SERP (browserless, light): Bing by default (mkt=en-US), DuckDuckGo fallback.
  2. If that is soft-blocked or empty AND a browser is running, a browser-driven SERP (real Chrome
     fingerprint, live DOM). use_browser="on" forces it, "off" disables it.
  2b. engine="brave": Brave's own index via the browser SERP, the richest results (AI answer, Reddit
      discussions with vote counts, videos); needs a browser (browser_launch). Best single engine for
      research-grade discovery.
  3. engine="exa": Exa neural search (BYO EXA_API_KEY), reliable and semantic.

proxy: a residential/mobile proxy (or the RESEARCH_PROXY env), the only thing that beats IP-level blocks
(rate-limited SERPs, datacenter bans).

Returns {query, engine, count, via:"http"|"browser", results:[{title,url,snippet}]}.
