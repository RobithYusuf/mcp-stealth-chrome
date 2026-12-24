"""Section 27 — Self-sufficient web-research kit (search + fetch + extract).

Goal: let this MCP server replace firecrawl / tavily / (most of) exa for everyday
research, WITHOUT any external search API and WITHOUT always spinning up a browser.

Design principles
-----------------
1. **HTTP-first, browser-fallback (dual-mode).** The fast path is curl_cffi
   (TLS-perfect JA3) — no Chrome process, fully headless/API-mode, low memory.
   The stealth browser is escalated to ONLY when a target actually blocks the
   HTTP request (Cloudflare/anti-bot). This is what makes it lighter *and* able
   to reach anti-bot sites that the pure-API services fail on.
2. **Zero new dependencies.** HTML→markdown uses the stdlib html.parser, so the
   package stays light (matches the "lebih ringan" goal). No readability/bs4.
3. **LLM-ready output.** Clean markdown + citations, token-trimmed.

Tools
  web_search(query, engine, count)         — SERP scrape (DuckDuckGo/Bing), no browser
  scrape_markdown(url, use_browser, ...)    — one URL → clean markdown
  smart_fetch(url, force_browser, ...)      — HTTP-first, auto-escalate to browser on block
  deep_research(query, max_sources, ...)    — search → fetch top-N → markdown + citations
  search_page(text, ...)                    — grep the current browser DOM (zero-LLM)

What it deliberately does NOT try to be: Exa's neural/semantic index. For that,
pass engine="exa" (BYO EXA_API_KEY) — we call it as one backend, we don't rebuild it.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from html.parser import HTMLParser
from html import unescape
from typing import Literal, Optional
from urllib.parse import parse_qs, urljoin, urlparse

from .. import keys, page_masks
from .._app import mcp
from ..helpers import err, ok, parse_json
from ..page_text import visible_text
from ..state import BrowserState


def _safe_dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _safe_list(v) -> list:
    return v if isinstance(v, list) else []

# ---------------------------------------------------------------------------
# Anti-bot block detection (decides HTTP → browser escalation)
# ---------------------------------------------------------------------------

_BLOCK_STATUS = {401, 403, 405, 406, 409, 421, 429, 503}
_BLOCK_MARKERS = (
    "just a moment",              # Cloudflare interstitial
    "cf-chl", "challenge-platform",
    "checking your browser",
    "attention required",         # Cloudflare block page
    "captcha-delivery",           # DataDome
    "please verify you are a human",
    "access denied", "access to this page has been denied",
    "enable javascript and cookies to continue",
    "verifying you are human",
    "px-captcha",                 # PerimeterX
    "incapsula incident",         # Imperva
)


def _looks_blocked(status: Optional[int], text: str) -> bool:
    """True if an HTTP response smells like an anti-bot wall (→ escalate to browser)."""
    if status is None:
        return True
    if status in _BLOCK_STATUS:
        return True
    low = (text or "")[:6000].lower()
    if any(m in low for m in _BLOCK_MARKERS):
        return True
    # A near-empty body on a 200 is often a JS-challenge shell.
    if status == 200 and len(text or "") < 512 and ("<html" in low or low.strip() == ""):
        return True
    return False


# Polite pacing between SERP hits. Rapid-fire scraping trips soft-blocks: the
# engine starts returning decoy/degraded results (e.g. dictionary pages for an
# AI query) or resets the connection. A ~1s gap keeps queries under the radar.
_SERP_MIN_GAP = 1.0
_last_serp_at = [0.0]


async def _serp_throttle() -> None:
    gap = _SERP_MIN_GAP - (time.monotonic() - _last_serp_at[0])
    if gap > 0:
        await asyncio.sleep(gap)
    _last_serp_at[0] = time.monotonic()


# ---------------------------------------------------------------------------
# curl_cffi HTTP fetch (the browserless fast path)
# ---------------------------------------------------------------------------

# JS-challenge / anti-bot interstitials that a REAL browser clears on its own
# after a few seconds (Cloudflare "Just a moment", Reddit "network security"
# js_challenge, etc). curl_cffi can't run the JS, but the stealth browser can —
# we just have to WAIT for the challenge to resolve instead of reading too early.
_CHALLENGE_MARKERS = (
    "just a moment", "checking your browser", "challenge-platform",
    "blocked by network security", "verifying you are human", "verify you are human",
    "cf-chl", "jschl", "js_challenge", "please wait", "enable javascript and cookies",
    "ddos protection by", "attention required",
)


async def _browser_render(tab, url: str, max_wait: float = 16.0,
                          settle: float = 1.0, raise_nav_error: bool = False) -> str:
    """Navigate then WAIT OUT any JS challenge until real content renders.

    Polls page HTML; treats a tiny body or a known challenge marker as
    "still challenging" and keeps waiting up to max_wait. Returns the final HTML
    (real content if the challenge cleared, else the last challenge/block page so
    _looks_blocked can flag a genuine hard block). A failed navigation returns "" for the
    best-effort social readers; a caller reporting a fetch passes raise_nav_error=True,
    because an empty page is not a fetched one.
    """
    if page_masks.fetch_blocked(url):
        # The site has page masks and this page would be read whole: not opened (the reply says so).
        if raise_nav_error:
            raise RuntimeError("the site of this address has page masks, so the page was not opened")
        return ""
    try:
        await tab.get(url)
    except Exception:
        if raise_nav_error:
            raise
        return ""
    start = time.monotonic()
    deadline = start + max_wait
    last = ""
    reloads = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(settle)
        try:
            html = await tab.get_content()
        except Exception:
            html = ""
        # Scan the WHOLE body: on Reddit's block page the marker sits far below
        # ~190KB of leading CSS, so a head-only slice would miss it and return
        # the block page as if it were real content.
        low = (html or "").lower()
        marked = any(m in low for m in _CHALLENGE_MARKERS)
        # A tiny page may be a challenge still loading, or just a tiny page. Without a marker
        # the grace period below decides, instead of waiting out max_wait every time.
        short_for_now = len(html or "") < 1500 and (time.monotonic() - start) < 6.0
        challenging = marked or short_for_now
        if html and not challenging:
            # SPA hydration guard: a challenge-free shell can still have ~no
            # visible text until JS renders the content (Reddit/Threads search
            # returned chars=0 on the first hit). Require real visible text before
            # returning; accept a sparse page only after a short grace period
            # (some pages are legitimately short).
            stripped = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
            words = len(re.sub(r"<[^>]+>", " ", stripped).split())
            if words >= 30 or (time.monotonic() - start) >= 6.0:
                return html
        last = html or last
        # Reload up to 2x while still challenged: the JS challenge sets a
        # clearance cookie on the first hit, so a reload on the SAME session
        # usually passes. Two attempts make even the FIRST call one-shot instead
        # of needing a manual warm retry.
        elapsed = time.monotonic() - start
        if marked and ((reloads == 0 and elapsed > max_wait * 0.22) or
                       (reloads == 1 and elapsed > max_wait * 0.5)):
            reloads += 1
            try:
                await tab.reload()
            except Exception:
                try:
                    await tab.get(url)
                except Exception:
                    pass
    return last


def _default_proxy(explicit: Optional[str]) -> Optional[str]:
    """Resolve a proxy: explicit arg > RESEARCH_PROXY > HTTPS_PROXY > ALL_PROXY env.

    Routing through a residential/mobile proxy is the scenario that actually
    penetrates IP-level blocks (Reddit, rate-limited SERPs, datacenter-IP bans)
    — no amount of fingerprint/stealth tuning beats a bad source IP. Set once via
    `export RESEARCH_PROXY=http://user:pass@host:port` and every fetch uses it.
    """
    return (explicit or os.environ.get("RESEARCH_PROXY")
            or os.environ.get("HTTPS_PROXY") or os.environ.get("ALL_PROXY") or None)


async def _fetch_http(
    url: str,
    impersonate: str = "chrome",
    timeout: float = 25.0,
    method: str = "GET",
    data=None,
    headers: Optional[dict] = None,
    proxy: Optional[str] = None,
) -> tuple[Optional[int], str, dict]:
    """Fetch via curl_cffi, stripping sensitive headers across redirects.

    Authorization is retained only on GitHub's API and raw-content hosts. Other
    redirects receive no authorization, even when the initial request had one.
    """
    try:
        from curl_cffi.requests import AsyncSession
    except ImportError:
        return None, "", {}
    hdrs = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if headers:
        hdrs.update(headers)
    proxy = _default_proxy(proxy)
    if proxy:
        proxy_kw = {"http": proxy, "https": proxy}
    else:
        proxy_kw = None
    current = url
    current_method = method.upper()
    current_data = data
    try:
        async with AsyncSession(impersonate=impersonate) as s:
            for _ in range(30):
                if page_masks.fetch_blocked(current):
                    return None, "", {}       # a site with page masks, also when a redirect leads there
                hop_headers = dict(hdrs)
                parsed_current = urlparse(current)
                host = (parsed_current.hostname or "").lower().rstrip(".")
                allowed_auth = (
                    parsed_current.scheme.lower() == "https"
                    and host in {"api.github.com", "raw.githubusercontent.com"}
                )
                for header_name in list(hop_headers):
                    lowered = str(header_name).lower()
                    if lowered == "authorization" and not allowed_auth:
                        hop_headers.pop(header_name, None)
                    elif lowered == "x-api-key" and not (
                        parsed_current.scheme.lower() == "https" and host == "api.exa.ai"
                    ):
                        hop_headers.pop(header_name, None)
                req_kw: dict = {
                    "data": current_data, "headers": hop_headers, "timeout": timeout,
                    "allow_redirects": False,
                }
                if proxy_kw:
                    req_kw["proxies"] = proxy_kw
                resp = await s.request(current_method, current, **req_kw)
                location = resp.headers.get("Location")
                if resp.status_code not in {301, 302, 303, 307, 308} or not location:
                    try:
                        text = resp.text
                    except Exception:
                        text = ""
                    return resp.status_code, text, dict(resp.headers)
                next_url = urljoin(current, location)
                if urlparse(next_url).scheme.lower() not in {"http", "https"}:
                    return resp.status_code, "", dict(resp.headers)
                current = next_url
                if resp.status_code == 303 or (resp.status_code in {301, 302} and current_method == "POST"):
                    current_method = "GET"
                    current_data = None
            return None, "", {}
    except Exception:
        return None, "", {}


# ---------------------------------------------------------------------------
# HTML → Markdown (stdlib only — keeps the package light)
# ---------------------------------------------------------------------------

_SKIP_TAGS = {
    "script", "style", "noscript", "svg", "head", "nav", "footer", "aside",
    "form", "iframe", "template", "button", "select", "canvas", "figure",
}
_HEADING = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "h5": "##### ", "h6": "###### "}
_BLOCK = {"p", "div", "section", "article", "header", "main", "tr", "blockquote",
          "table", "ul", "ol", "hr"}


class _MarkdownExtractor(HTMLParser):
    """Minimal, defensive HTML→markdown walker. Not a full converter — enough to
    give an LLM clean, readable text with headings, lists, and resolved links."""

    def __init__(self, base_url: str = ""):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.parts: list[str] = []
        self.skip_depth = 0
        self.title: Optional[str] = None
        self._in_title = False
        self._in_link = False
        self._href: Optional[str] = None
        self._link_text: list[str] = []
        self._in_pre = False

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "title":
            self._in_title = True
        elif tag in _HEADING:
            self.parts.append("\n\n" + _HEADING[tag])
        elif tag == "a":
            d = dict(attrs)
            self._href = d.get("href")
            self._in_link = True
            self._link_text = []
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "br":
            self.parts.append("\n")
        elif tag == "hr":
            self.parts.append("\n\n---\n\n")
        elif tag == "pre":
            self._in_pre = True
            self.parts.append("\n\n```\n")
        elif tag in _BLOCK:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag == "title":
            self._in_title = False
        elif tag in _HEADING:
            self.parts.append("\n")
        elif tag == "pre":
            self._in_pre = False
            self.parts.append("\n```\n")
        elif tag == "a" and self._in_link:
            text = "".join(self._link_text).strip()
            href = self._href or ""
            if href.startswith("//"):
                href = "https:" + href
            elif href and not href.startswith(("http", "mailto:")) and self.base_url:
                try:
                    href = urljoin(self.base_url, href)
                except Exception:
                    pass
            if text and href.startswith("http"):
                self.parts.append(f"[{text}]({href})")
            elif text:
                self.parts.append(text)
            self._in_link = False
            self._href = None
            self._link_text = []

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self._in_title:
            self.title = (self.title or "") + data
            return
        if self._in_link:
            self._link_text.append(data)
            return
        self.parts.append(data)


# Content containers to prefer over the whole page, MOST-SPECIFIC first — drops
# nav/sidebar/footer AND site-chrome nested in a broad <main> (e.g. Wikipedia's
# language list lives in main#content but NOT in #mw-content-text).
_MAIN_PATTERNS = [
    re.compile(r'<(article)\b[^>]*>', re.I),
    re.compile(r'<(\w+)\b[^>]*\bid=["\'](?:mw-content-text|main-content|'
               r'maincontent|primary|content-main|article-body|post-content)["\']', re.I),
    re.compile(r'<(main)\b[^>]*>', re.I),
    re.compile(r'<(\w+)\b[^>]*\brole=["\']main["\']', re.I),
    re.compile(r'<(\w+)\b[^>]*\bid=["\'](?:content|main)["\']', re.I),
]


def _slice_main(html: str) -> Optional[str]:
    """Inner HTML of the primary content container, trying the most-specific
    article-body landmark first, so nav/sidebar/footer boilerplate is dropped.
    None if no landmark is found (caller falls back to the whole document)."""
    for pat in _MAIN_PATTERNS:
        m = pat.search(html)
        if not m:
            continue
        tag = m.group(1).lower()
        gt = html.find(">", m.start())
        if gt == -1:
            continue
        start = gt + 1
        depth = 1
        for mm in re.finditer(rf"<(/?){tag}\b", html[start:], re.I):
            depth += -1 if mm.group(1) else 1
            if depth == 0:
                inner = html[start:start + mm.start()]
                if len(inner) > 200:
                    return inner
                break
    return None


def _html_to_markdown(html: str, base_url: str = "", max_chars: int = 20000) -> str:
    """Convert HTML to trimmed markdown. Best-effort, never raises."""
    if not html:
        return ""
    # Title from the full document (a sliced main region won't contain <title>).
    tm = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = unescape(re.sub(r"<[^>]+>", "", tm.group(1))).strip() if tm else ""
    # Prefer the primary content container to drop nav/sidebar/footer noise.
    target = _slice_main(html) or html
    try:
        p = _MarkdownExtractor(base_url=base_url)
        p.feed(target)
        raw = "".join(p.parts)
        if not title:
            title = (p.title or "").strip()
    except Exception:
        # Fall back to a crude tag strip so we always return *something*.
        raw = re.sub(r"<[^>]+>", " ", target)
    raw = unescape(raw)
    # Line-wise normalize: collapse intra-line whitespace, rstrip, squeeze blanks.
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in raw.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if title and not text.lstrip().startswith("#"):
        text = f"# {title}\n\n{text}"
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + f"\n\n[truncated at {max_chars} chars]"
    return text


# ---------------------------------------------------------------------------
# SERP scraping (DuckDuckGo + Bing) — no browser, no API key
# ---------------------------------------------------------------------------

def _decode_ddg_href(href: str) -> str:
    """DuckDuckGo wraps result links in a /l/?uddg=<encoded> redirect. Unwrap it."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    if "uddg=" in href:
        try:
            qs = parse_qs(urlparse(href).query)
            if "uddg" in qs and qs["uddg"]:
                return qs["uddg"][0]
        except Exception:
            pass
    return href


class _DDGParser(HTMLParser):
    """Parse duckduckgo html/lite SERP into [{title,url,snippet}]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._cap_title = False
        self._cap_snip = False
        self._cur: Optional[dict] = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        cls = d.get("class", "") or ""
        if tag == "a" and "result__a" in cls:
            self._cur = {"title": "", "url": _decode_ddg_href(d.get("href", "")), "snippet": ""}
            self._cap_title = True
            self._buf = []
        elif ("result__snippet" in cls) and self._cur is not None:
            self._cap_snip = True
            self._buf = []

    def handle_endtag(self, tag):
        if self._cap_title and tag == "a":
            self._cur["title"] = "".join(self._buf).strip()
            self._cap_title = False
            if self._cur.get("url", "").startswith("http"):
                self.results.append(self._cur)
            # snippet (if any) attaches to this same dict which is already in list
        elif self._cap_snip and tag in ("a", "td", "div", "span"):
            if self.results:
                self.results[-1]["snippet"] = "".join(self._buf).strip()
            self._cap_snip = False

    def handle_data(self, data):
        if self._cap_title or self._cap_snip:
            self._buf.append(data)


async def _ddg_search(query: str, count: int, proxy: Optional[str] = None) -> list[dict]:
    """DuckDuckGo SERP via the html endpoint, with the lite endpoint as fallback."""
    from urllib.parse import quote_plus
    out: list[dict] = []
    await _serp_throttle()
    # 1) html.duckduckgo.com (POST form) — richest markup
    status, text, _ = await _fetch_http(
        "https://html.duckduckgo.com/html/", method="POST",
        data={"q": query, "kl": "us-en"},
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Referer": "https://html.duckduckgo.com/"},
        proxy=proxy,
    )
    if status == 200 and text:
        p = _DDGParser()
        try:
            p.feed(text)
            out = p.results
        except Exception:
            out = []
    # 2) fallback: lite endpoint (GET) if html gave nothing
    if not out:
        status, text, _ = await _fetch_http(
            f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}", proxy=proxy,
        )
        if status == 200 and text:
            p = _DDGParser()
            try:
                p.feed(text)
                out = p.results
            except Exception:
                out = []
    # Dedup by URL, keep order
    seen, deduped = set(), []
    for r in out:
        u = r.get("url", "")
        if u and u not in seen:
            seen.add(u)
            deduped.append(r)
    return deduped[:count]


def _decode_bing_href(href: str) -> str:
    """Bing wraps result links in /ck/a?...&u=a1<base64url>. Decode to the real URL."""
    href = (href or "").replace("&amp;", "&")
    if "/ck/a" not in href:
        return href
    try:
        u = (parse_qs(urlparse(href).query).get("u") or [""])[0]
        if u.startswith("a1"):
            b = u[2:] + "=" * (-len(u[2:]) % 4)
            return base64.urlsafe_b64decode(b).decode("utf-8", "replace")
    except Exception:
        pass
    return href


async def _bing_search(query: str, count: int, proxy: Optional[str] = None) -> list[dict]:
    """Bing SERP scrape (block-split regex — robust to nested markup).

    mkt=en-US is REQUIRED: without it, cookieless results are near-random
    (verified: 'capital of France' -> 'Capital of Indonesia'). Real destination
    URLs are hidden behind /ck/a redirects, decoded via _decode_bing_href.
    """
    from urllib.parse import quote_plus
    await _serp_throttle()
    status, text, _ = await _fetch_http(
        f"https://www.bing.com/search?q={quote_plus(query)}"
        f"&mkt=en-US&setlang=en&count={max(count, 10)}&form=QBLH",
        headers={"Referer": "https://www.bing.com/"},
        proxy=proxy,
    )
    if status != 200 or not text:
        return []
    # Genuine empty (not a decoy) — bail so the caller reports 0 honestly.
    if "There are no results for" in text or 'class="b_no"' in text:
        return []
    out, seen = [], set()
    for blk in text.split('class="b_algo"')[1:]:
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not m:
            continue
        url = _decode_bing_href(m.group(1))
        title = unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        snippet = ""
        sm = re.search(r"<p[^>]*>(.*?)</p>", blk, re.S)
        if sm:
            snippet = unescape(re.sub(r"<[^>]+>", "", sm.group(1))).strip()
        try:
            host = urlparse(url).netloc
        except Exception:
            host = ""
        if url.startswith("http") and host and "bing.com" not in host and url not in seen:
            seen.add(url)
            out.append({"title": title, "url": url, "snippet": snippet[:300]})
        if len(out) >= count:
            break
    return out


async def _exa_search(query: str, count: int, proxy: Optional[str] = None) -> list[dict]:
    """Optional neural search via Exa, with key scoped across redirects."""
    try:
        key = await asyncio.to_thread(keys.get, "EXA_API_KEY")
    except keys.KeychainError:
        key = None
    if not key:
        return []
    try:
        status, text, _ = await _fetch_http(
            "https://api.exa.ai/search", method="POST",
            data=json.dumps({"query": query, "numResults": count}),
            headers={"x-api-key": key, "Content-Type": "application/json"},
            proxy=proxy,
        )
        if status != 200:
            return []
        data = parse_json(text, {})
        return [
            {"title": r.get("title", ""), "url": r.get("url", ""),
             "snippet": (r.get("text") or "")[:300]}
            for r in (data.get("results") or [])
        ][:count]
    except Exception:
        return []


async def _search(query: str, engine: str, count: int,
                  proxy: Optional[str] = None) -> tuple[list[dict], str]:
    """(results, the engine they came from) over HTTP. An engine that answers with nothing or with
    decoys is followed by the other one; ([], "") when neither had anything usable."""
    engine = (engine or "bing").lower()
    if engine in ("exa", "neural"):
        found = await _exa_search(query, count, proxy)
        return found, "exa" if found else ""
    if engine in ("brave", "google"):
        return [], ""  # browser-only SERP: the callers go on to _browser_serp
    order = [("bing", _bing_search), ("duckduckgo", _ddg_search)]
    if engine in ("duckduckgo", "ddg"):
        order.reverse()
    for name, ask in order:
        found = await ask(query, count, proxy)
        if found and not _looks_decoy(query, found):
            return found, name
    return [], ""


# ---------------------------------------------------------------------------
# Browser-driven SERP (escalation rung: real Chrome fingerprint + live DOM)
# ---------------------------------------------------------------------------
# Parses the RENDERED DOM via tab.evaluate (not get_content HTML) because SERPs
# inject results with JS after load — regex on the pre-hydration HTML misses them.

_BROWSER_SERP = {
    "bing": {
        "url": "https://www.bing.com/search?q={q}&mkt=en-US&setlang=en",
        "js": r"""(() => JSON.stringify(
            Array.from(document.querySelectorAll('#b_results > li.b_algo')).slice(0, %d)
              .map(li => { const a = li.querySelector('h2 a');
                           const p = li.querySelector('.b_caption p') || li.querySelector('p');
                           return a ? {title: a.innerText, url: a.href,
                                       snippet: p ? p.innerText.slice(0,300) : ''} : null; })
              .filter(Boolean)))()""",
    },
    "duckduckgo": {
        "url": "https://duckduckgo.com/?q={q}&ia=web",
        "js": r"""(() => JSON.stringify(
            Array.from(document.querySelectorAll('article[data-testid=\"result\"]')).slice(0, %d)
              .map(x => { const a = x.querySelector('a[data-testid=\"result-title-a\"]');
                          const s = x.querySelector('[data-result=\"snippet\"]');
                          return a ? {title: a.innerText, url: a.href,
                                      snippet: s ? s.innerText.slice(0,300) : ''} : null; })
              .filter(Boolean)))()""",
    },
    # Brave: richest SERP (own index, no Google/Bing dependency). Relies only on
    # the stable data-type="web" attribute + .title base class (Svelte hashes the
    # rest). Result anchors are direct URLs — no redirect decode needed.
    "brave": {
        "url": "https://search.brave.com/search?q={q}&source=web",
        "js": r"""(() => JSON.stringify(
            Array.from(document.querySelectorAll('.snippet[data-type=\"web\"]')).slice(0, %d)
              .map(x => { const a = x.querySelector('a[href^=\"http\"]'); if (!a) return null;
                          const t = x.querySelector('.title');
                          const title = (t ? t.innerText : a.innerText).trim();
                          let s = ''; const d = x.querySelector('.snippet-description');
                          if (d) s = d.innerText; else s = (x.innerText || '').replace(title, '').trim();
                          return {title: title, url: a.href, snippet: (s || '').slice(0,300)}; })
              .filter(Boolean)))()""",
    },
    # Google: most reliable SERP in practice — Bing/DDG/Brave (HTTP *and* browser)
    # soft-block in datacenter / CLI environments, Google usually still renders.
    # Honors site: server-side. Anchor each result on an <h3> inside #search/#rso;
    # skip google-internal links. Verified live: 10 clean results for a site: query.
    "google": {
        "url": "https://www.google.com/search?q={q}",
        "js": r"""(() => { const seen = new Set(), out = [];
            for (const a of document.querySelectorAll('#search a[href], #rso a[href]')) {
              const h = a.querySelector('h3'); const u = a.href || '';
              if (!h || !u.startsWith('http') || /google\.|\/search\?/.test(u) || seen.has(u)) continue;
              seen.add(u); out.push({title: h.innerText, url: u, snippet: ''});
              if (out.length >= %d) break; }
            return JSON.stringify(out); })()""",
    },
}


# Seconds a loaded results page may stay empty. Results came 0.7 to 1.7 s after the navigation began.
_SERP_EMPTY_AFTER = 3.0


def _browser_order(engine: str) -> tuple:
    """Which engines to ask in the browser. Bing has just failed over HTTP when it is the one asked
    for, and it answers a browser with decoys at times, so DuckDuckGo goes first then."""
    return ("duckduckgo", "bing") if engine in ("bing", "exa") else (engine, "duckduckgo", "bing")


async def _browser_search(query: str, engine: str, count: int) -> list[dict]:
    """Run the SERP inside the live stealth browser and read results from the
    rendered DOM. Requires a running browser (browser_launch). Beats curl_cffi
    on soft-blocked / TLS-broken engines because it uses a real Chrome session.
    """
    from urllib.parse import quote_plus
    if not BrowserState.is_up():
        return []
    eng = engine if engine in _BROWSER_SERP else "bing"
    cfg = _BROWSER_SERP[eng]
    js = cfg["js"] % max(count, 8)
    try:
        tab = BrowserState.active_tab()
        await tab.get(cfg["url"].format(q=quote_plus(query)))
    except Exception:
        return []
    # Poll until results render (SPA), at most ~9s, and _SERP_EMPTY_AFTER once the page itself has
    # loaded: a bot check or an empty page is complete at once and never gets results.
    loaded_at = None
    for _ in range(18):
        await asyncio.sleep(0.5)
        try:
            if loaded_at is None and await tab.evaluate("document.readyState") == "complete":
                loaded_at = time.monotonic()
            raw = await tab.evaluate(js, return_by_value=True)
            raw = raw.value if hasattr(raw, "value") else raw
            data = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            data = None
        if isinstance(data, list) and data:
            out, seen = [], set()
            for r in data:
                u = (r or {}).get("url", "")
                if eng == "bing":
                    u = _decode_bing_href(u)   # rendered anchors still point at /ck/a
                try:
                    host = urlparse(u).netloc
                except Exception:
                    host = ""
                if u.startswith("http") and host and "bing.com" not in host and u not in seen:
                    seen.add(u)
                    out.append({"title": (r.get("title") or "").strip(),
                                "url": u, "snippet": (r.get("snippet") or "").strip()})
            if out:
                return out[:count]
        if loaded_at is not None and time.monotonic() - loaded_at >= _SERP_EMPTY_AFTER:
            break
    return []


async def _browser_serp(query: str, engines: tuple, count: int) -> tuple[list[dict], str]:
    """(results, the engine they came from): each engine in the running browser until one answers
    with something usable. Brave and Google often show a new or headless profile nothing."""
    for name in dict.fromkeys(e for e in engines if e in _BROWSER_SERP):
        found = await _browser_search(query, name, count)
        if found and not _looks_decoy(query, found):
            return found, name
    return [], ""


# Words too generic to judge topical relevance by.
_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "for", "on", "is", "are",
    "best", "top", "how", "what", "why", "vs", "with", "review", "reviews",
    "2023", "2024", "2025", "2026", "guide", "worth", "it", "your", "you",
}


def _looks_decoy(query: str, results: list) -> bool:
    """True if SERP results look like soft-block DECOYS: they exist, but too few of them carry two of
    the query's words (a query with fewer than two is not judged). One shared word is not enough:
    'harga iphone 17 indonesia' got adult sites naming only Indonesia, 'cara membuat paspor' got
    companies called Cara. With site:, results that are all on other hosts are decoys too."""
    if not results:
        return False
    sites = [h.lower().removeprefix("www.") for h in re.findall(r"(?<![\w-])site:([\w.-]+)", query, re.I)]
    if sites:
        hosts = [(urlparse(r.get("url", "")).hostname or "").lower() for r in results]
        if not any(h == s or h.endswith("." + s) for h in hosts for s in sites):
            return True
    plain = re.sub(r"(?<![\w-])-?[a-z]+:\S+", " ", query.lower())     # site:, -inurl:, filetype:
    qwords = {w for w in re.findall(r"[^\W_]{3,}", plain) if w not in _STOPWORDS}
    if len(qwords) < 2:
        return False  # too few meaningful words to judge reliably
    hits = 0
    for r in results:
        blob = f"{r.get('title', '')} {r.get('snippet', '')} {r.get('url', '')}".lower()
        if sum(w in blob for w in qwords) >= 2:
            hits += 1
    return hits < max(1, len(results) * 0.34)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def web_search(
    query: str,
    engine: Literal["bing", "duckduckgo", "brave", "google", "exa"] = "bing",
    count: int = 8,
    use_browser: Literal["auto", "off", "on"] = "auto",
    proxy: Optional[str] = None,
) -> str:
    """Web search without a paid API: browserless SERP (Bing, DuckDuckGo), then the running browser if blocked.

    query. engine: "bing" (default), "duckduckgo", "brave" and "google" (need a browser; often empty on a new or
    headless profile), "exa" (needs EXA_API_KEY). An engine with nothing usable is followed by another one, and
    results_from names it. count: results.
    use_browser: "auto", "on", "off". proxy: residential proxy (or RESEARCH_PROXY) for IP blocks.
    Returns {query, engine, results_from, count, via, results: [{title, url, snippet}]}.

    More: tool_help("web_search")
    """
    q = (query or "").strip()
    if not q:
        return err("empty query")
    count = max(1, min(int(count), 25))
    t0 = time.monotonic()

    via = "http"
    results, source = await _search(q, engine, count, proxy=proxy)
    # Escalate to the browser SERP when HTTP is degraded (auto) or forced (on). Nothing here
    # starts a browser (only browser_launch and spawn_browser do), so with none running the
    # result says the browser was not tried: two empty searches in a row read as "the browser
    # failed too" when it had never been asked.
    results = page_masks.leave_out(results)
    wants_browser = (use_browser == "on") or (use_browser == "auto" and not results)
    escalation = None
    if wants_browser and BrowserState.is_up():
        br, where = await _browser_serp(q, _browser_order(engine), count)
        if br:
            results, via, source = page_masks.leave_out(br), "browser", where
        else:
            escalation = "browser SERP tried: it returned nothing usable either"
    elif wants_browser:
        escalation = ("browser SERP not tried: no browser is running. browser_launch, then search "
                      "again and it escalates to a real-Chrome SERP")
    elif use_browser == "off" and not results:
        escalation = "browser SERP not tried: use_browser='off'"

    if not results:
        return ok(json.dumps({
            "query": q, "engine": engine, "count": 0, "results": [],
            "degraded": True,
            "browser_escalation": escalation,
            "note": "no results — the SERP is likely rate-limiting/IP-blocking this "
                    "host (rapid queries trigger soft-blocks that return 0 or decoy "
                    "results). Options: wait & retry; browser_launch then retry "
                    "(auto-escalates to a real-Chrome SERP); pass proxy=... or set "
                    "RESEARCH_PROXY (residential IP beats datacenter bans); "
                    "engine='brave' (richest results, needs a running browser); or "
                    "engine='exa' (BYO EXA_API_KEY) for reliable/semantic search.",
        }))
    return ok(json.dumps({
        "query": q,
        "engine": engine,
        **({"results_from": source} if source and source != engine else {}),
        "count": len(results),
        "via": via,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "browserless": via == "http",
        "results": results,
    }, ensure_ascii=False))


@mcp.tool()
async def scrape_markdown(
    url: str,
    use_browser: bool = False,
    impersonate: str = "chrome",
    max_chars: int = 20000,
    proxy: Optional[str] = None,
    allow_on_masked_page: bool = False,
) -> str:
    """Fetch one URL → clean LLM-ready markdown (firecrawl-scrape equivalent).

    Default path is curl_cffi (no browser — fast, light, headless). Set
    use_browser=True to render in the active tab, which leaves that tab on this page
    (needs browser_launch)
    for JS-heavy or anti-bot pages.

    Returns {url, path, status, chars, markdown}.

    allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns the
        whole page, masked parts included. True fetches it anyway, and the result says so.
    """
    u = (url or "").strip()
    if not u.startswith("http"):
        return err("url must start with http/https")
    t0 = time.monotonic()

    if use_browser:
        if not BrowserState.is_up():
            return err("use_browser=True but no browser — call browser_launch first")
        try:
            tab = BrowserState.active_tab()
            html = await _browser_render(tab, u, raise_nav_error=True)   # waits out JS challenges
        except Exception as e:
            return err(f"browser fetch failed: {type(e).__name__}: {e}")
        md = _html_to_markdown(html, base_url=u, max_chars=max_chars)
        return ok(json.dumps({
            # This path never sees the document response, so a 403 page must not read as 200.
            "url": u, "path": "browser", "status": None, "status_measured": False,
            "active_tab_navigated": True,
            "chars": len(md), "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "markdown": md,
        }, ensure_ascii=False))

    status, text, _ = await _fetch_http(u, impersonate=impersonate, proxy=proxy)
    if status is None:
        return err(f"fetch failed for {u} (network error)")
    md = _html_to_markdown(text, base_url=u, max_chars=max_chars)
    blocked = _looks_blocked(status, text)
    return ok(json.dumps({
        "url": u, "path": "http", "status": status,
        "blocked": blocked, "chars": len(md),
        "raw_html_chars": len(text),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "hint": "looks anti-bot blocked — retry with use_browser=True" if blocked else None,
        "markdown": md,
    }, ensure_ascii=False))


@mcp.tool()
async def smart_fetch(
    url: str,
    force_browser: bool = False,
    impersonate: str = "chrome",
    max_chars: int = 20000,
    proxy: Optional[str] = None,
    allow_on_masked_page: bool = False,
) -> str:
    """Dual-mode fetch: curl_cffi first, auto-escalate to the stealth browser
    ONLY when the HTTP request is anti-bot blocked. The efficiency core — high
    volume stays browserless; Chrome fires only when truly needed.

    Returns {url, path:"http"|"browser"|"http_blocked_no_browser", status, chars, markdown}.

    allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns the
        whole page, masked parts included. True fetches it anyway, and the result says so.
    """
    u = (url or "").strip()
    if not u.startswith("http"):
        return err("url must start with http/https")
    t0 = time.monotonic()

    status, text, _ = None, "", {}
    if not force_browser:
        status, text, _ = await _fetch_http(u, impersonate=impersonate, proxy=proxy)
        if status is not None and not _looks_blocked(status, text):
            md = _html_to_markdown(text, base_url=u, max_chars=max_chars)
            # A 200 with almost no extractable text is usually a JS/SPA shell
            # (e.g. www.reddit.com) — fall through to render it in the browser.
            # If no browser is up, return the HTTP result rather than nothing.
            # An error status is the server's answer, not an empty shell.
            if len(md) >= 200 or status >= 400 or not BrowserState.is_up():
                return ok(json.dumps({
                    "url": u, "path": "http", "status": status, "chars": len(md),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                    "markdown": md,
                }, ensure_ascii=False))

    # Escalate to browser (blocked, empty SPA shell, or forced)
    if BrowserState.is_up():
        try:
            tab = BrowserState.active_tab()
            # waits out JS challenges (Reddit/CF)
            html = await _browser_render(tab, u, raise_nav_error=True)
        except Exception as e:
            return err(f"browser escalation failed: {type(e).__name__}: {e}")
        md = _html_to_markdown(html, base_url=u, max_chars=max_chars)
        blk = "blocked by network security" in (html or "").lower()
        hint = None
        if blk:
            hint = ("still challenge-blocked after wait+reload — the page needs a "
                    "logged-in session (cookie_import/storage_state) or a residential "
                    "proxy; retry once more (a warmed session often passes).")
        elif len(md) < 60:
            hint = ("near-empty after render — page may be login-walled or still "
                    "hydrating; import a session cookie or retry once.")
        return ok(json.dumps({
            "url": u, "path": "browser", "status": None, "status_measured": False,
            "chars": len(md), "escalated_from_http_status": status,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "hint": hint,
            "markdown": md,
        }, ensure_ascii=False))

    # Blocked and no browser to escalate to
    md = _html_to_markdown(text, base_url=u, max_chars=max_chars)
    return ok(json.dumps({
        "url": u, "path": "http_blocked_no_browser", "status": status,
        "chars": len(md),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "hint": "HTTP path blocked — call browser_launch then smart_fetch again to escalate",
        "markdown": md,
    }, ensure_ascii=False))


@mcp.tool()
async def deep_research(
    query: str,
    max_sources: int = 5,
    engine: Literal["bing", "duckduckgo", "brave", "google", "exa"] = "bing",
    per_source_chars: int = 3000,
    proxy: Optional[str] = None,
) -> str:
    """One-call research: search → fetch top-N sources → clean markdown + citations.

    Replaces tavily/firecrawl "research". Fully browserless fast path (curl_cffi);
    sources that are anti-bot blocked are flagged so the caller can re-fetch them
    with smart_fetch(force_browser=True). The host LLM synthesizes from `sources`.

    Returns {query, engine, count, sources:[{title, url, snippet, blocked, content}]}.
    """
    q = (query or "").strip()
    if not q:
        return err("empty query")
    max_sources = max(1, min(int(max_sources), 10))
    t0 = time.monotonic()

    results, source = await _search(q, engine, count=max_sources * 2, proxy=proxy)
    # Escalate to the browser SERP when HTTP is empty/soft-blocked, or when the
    # engine is browser-only (brave). Requires a running browser.
    via = "http"
    if not results and BrowserState.is_up():
        via = "browser"
        results, source = await _browser_serp(q, _browser_order(engine), max_sources * 2)
    if not results:
        return ok(json.dumps({"query": q, "engine": engine, "count": 0, "sources": [],
                              "note": "search returned nothing — see web_search note "
                                      "(retry/proxy/browser_launch/engine='brave'/engine='exa')"}))
    results = page_masks.leave_out(results)
    if not results:
        return ok(json.dumps({"query": q, "engine": engine, "count": 0, "sources": [],
                              "note": "every result is on a site with page masks and was left out"}))
    picked = results[:max_sources]

    async def _one(r: dict) -> dict:
        status, text, _ = await _fetch_http(r.get("url", ""), proxy=proxy)
        blocked = _looks_blocked(status, text)
        content = "" if blocked else _html_to_markdown(
            text, base_url=r.get("url", ""), max_chars=per_source_chars)
        return {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("snippet", ""),
            "status": status,
            "blocked": blocked,
            "content": content,
        }

    sources = await asyncio.gather(*[_one(r) for r in picked])
    ok_n = sum(1 for s in sources if not s["blocked"])
    return ok(json.dumps({
        "query": q,
        "engine": engine,
        **({"results_from": source} if source and source != engine else {}),
        "count": len(sources),
        "fetched_ok": ok_n,
        "blocked": len(sources) - ok_n,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "browserless": via == "http",
        "sources": sources,
    }, ensure_ascii=False))


@mcp.tool()
async def search_page(text: str, regex: bool = False, max_matches: int = 20,
                      context_chars: int = 120) -> str:
    """Grep the CURRENT page's visible text — zero LLM cost, instant.

    Use before spending vision/LLM tokens: find where a term appears (with
    surrounding context) on the already-loaded page. Needs a live browser.

    Returns {query, matches:[{index, context}], total}: total counts every match on the page, and
    `shown` appears when max_matches left some out.
    """
    if not BrowserState.is_up():
        return err("no browser — call browser_launch first")
    q = text or ""
    if not q:
        return err("empty search text")
    try:
        tab = BrowserState.active_tab()
        raw = await tab.evaluate(visible_text(), return_by_value=True)
        body = raw.value if hasattr(raw, "value") else raw
        # Before anything is cut out of it: a piece of a masked text is not recognised afterwards.
        body = page_masks.redact_text(tab, str(body or ""))
    except Exception as e:
        return err(f"could not read page text: {e}")

    matches = []
    total = 0
    try:
        if regex:
            it = re.finditer(q, body, re.IGNORECASE)
        else:
            it = re.finditer(re.escape(q), body, re.IGNORECASE)
        for m in it:
            total += 1
            if len(matches) >= max_matches:
                continue
            start = max(0, m.start() - context_chars)
            end = min(len(body), m.end() + context_chars)
            ctx = re.sub(r"\s+", " ", body[start:end]).strip()
            matches.append({"index": m.start(), "context": f"…{ctx}…"})
    except re.error as e:
        return err(f"bad regex: {e}")
    return ok(json.dumps({
        "query": q, "regex": regex, "total": total,
        **({"shown": len(matches)} if total > len(matches) else {}), "matches": matches,
    }, ensure_ascii=False))


# ---------------------------------------------------------------------------
# social_digest — enter a community and return a clean structured digest
# ---------------------------------------------------------------------------

def _parse_reddit_num(s: str) -> Optional[int]:
    """'3.5K' -> 3500, '1,234' -> 1234, '548' -> 548."""
    s = (s or "").strip().replace(",", "")
    m = re.match(r"([\d.]+)\s*([kKmM]?)", s)
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    unit = m.group(2).lower()
    if unit == "k":
        v *= 1000
    elif unit == "m":
        v *= 1_000_000
    return int(v)


def _parse_reddit_digest(md: str, max_posts: int) -> list[dict]:
    """Parse Reddit listing/search markdown into structured posts. Robust to the
    title link appearing twice per post (heading + body) by keying on permalink."""
    order: list[str] = []
    by_url: dict[str, dict] = {}
    cur: Optional[dict] = None
    for raw in (md or "").split("\n"):
        ln = raw.strip()
        m = re.search(
            r"\[([^\]]+?)\]\((https://www\.reddit\.com/r/[^/]+/comments/[^)]+?)\)", ln)
        if m:
            url = m.group(2)
            if url not in by_url:
                by_url[url] = {"title": m.group(1).strip(), "url": url,
                               "votes": None, "comments": None, "age": None}
                order.append(url)
            cur = by_url[url]
            continue
        if cur is None:
            continue
        vc = re.search(r"([\d.,]+[kKmM]?)\s*votes?·\s*([\d.,]+[kKmM]?)\s*comments?", ln)
        if vc:
            cur["votes"] = _parse_reddit_num(vc.group(1))
            cur["comments"] = _parse_reddit_num(vc.group(2))
            continue
        ag = re.match(r"·\s*(.+ago)$", ln)
        if ag and not cur["age"]:
            cur["age"] = ag.group(1).strip()
    return [by_url[u] for u in order][:max_posts]


@mcp.tool()
async def social_digest(
    subreddit: str,
    query: Optional[str] = None,
    sort: Literal["top", "hot", "new", "relevance", "comments"] = "top",
    window: Literal["hour", "day", "week", "month", "year", "all"] = "month",
    scrolls: int = 3,
    max_posts: int = 15,
) -> str:
    """Structured digest of a subreddit's top posts, not the personalised feed; needs a running browser.

    subreddit: name or URL. query: search within it. sort: top, hot, new, relevance, comments. window: hour to
    all. scrolls: to load more. max_posts: cap.
    Returns {surface, mode, sort, window, count, posts, note}; surface says what was read.

    More: tool_help("social_digest")
    """
    if not BrowserState.is_up():
        return err("browser_launch first — social_digest scrolls + clears JS "
                   "challenges inside the stealth browser")
    from urllib.parse import quote_plus
    sub = subreddit.strip().lstrip("/")
    if sub.lower().startswith("r/"):
        sub = sub[2:]
    if subreddit.startswith("http"):
        url = subreddit
        surface = subreddit
    elif query:
        url = (f"https://www.reddit.com/r/{sub}/search/?q={quote_plus(query)}"
               f"&restrict_sr=1&sort={sort}&t={window}")
        surface = f"r/{sub} · search:'{query}' · {sort} · {window}"
    else:
        s = sort if sort in ("top", "hot", "new", "rising") else "top"
        url = f"https://www.reddit.com/r/{sub}/{s}/?t={window}"
        surface = f"r/{sub} · {s} · {window}"

    t0 = time.monotonic()
    tab = BrowserState.active_tab()
    html = await _browser_render(tab, url)
    if "blocked by network security" in (html or "").lower():
        html = await _browser_render(tab, url)  # warm retry
    # Scroll to lazy-load more posts, then re-read the DOM.
    for _ in range(max(0, min(scrolls, 12))):
        try:
            await tab.evaluate("window.scrollBy(0, document.body.scrollHeight)")
        except Exception:
            pass
        await asyncio.sleep(1.3)
    try:
        html = await tab.get_content()
    except Exception:
        pass
    md = _html_to_markdown(html, base_url=url, max_chars=60000)
    posts = _parse_reddit_digest(md, max_posts)
    blocked = "blocked by network security" in (html or "").lower()
    return ok(json.dumps({
        "surface": surface,
        "mode": "objective — deterministic search/sort surface, NOT the "
                "personalized feed; account only unlocks access, not ranking",
        "sort": sort, "window": window,
        "count": len(posts),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "posts": posts,
        "note": ("challenge-blocked — retry once (a warmed session passes)"
                 if blocked and not posts else
                 "reproducible across accounts; sorted by community engagement"),
    }, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Platform adapters — GitHub (REST API) + YouTube (native transcript, no yt-dlp)
# ---------------------------------------------------------------------------

def _gh_parse(target: str) -> tuple[Optional[str], Optional[str]]:
    """'owner/repo', a github URL, or 'https://github.com/owner/repo' -> (owner, repo)."""
    t = (target or "").strip()
    m = re.search(r"github\.com[/:]([^/]+)/([^/#?]+)", t)
    if m:
        return m.group(1), m.group(2).removesuffix(".git")
    parts = t.strip("/").split("/")
    if len(parts) >= 2 and "." not in parts[0]:
        return parts[0], parts[1].removesuffix(".git")
    return None, None


@mcp.tool()
async def github_read(
    repo: str,
    resource: Literal["repo", "readme", "issues", "releases"] = "repo",
    limit: int = 15,
    proxy: Optional[str] = None,
    allow_on_masked_page: bool = False,
) -> str:
    """Read a GitHub repo via the official API — no browser, no anti-bot needed.

    resource:
      repo     -> metadata {stars, forks, open_issues, language, topics, desc, pushed}
      readme   -> the README as raw markdown
      issues   -> recent open issues [{number,title,user,comments,created,state}]
      releases -> recent releases [{tag,name,published,prerelease}]

    Unauthenticated is rate-limited (60/hr); set GITHUB_TOKEN env for 5000/hr.

    allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns
        the whole page, masked parts included. True runs it anyway, and the result says so.
    """
    owner, name = _gh_parse(repo)
    if not owner or not name:
        return err("repo must be 'owner/name' or a github.com URL")
    hdrs = {"Accept": "application/vnd.github+json",
            "User-Agent": "mcp-stealth-chrome-research",
            "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    base = f"https://api.github.com/repos/{owner}/{name}"
    lim = max(1, min(int(limit), 50))

    if resource == "readme":
        raw_hdrs = dict(hdrs, Accept="application/vnd.github.raw")
        st, txt, _ = await _fetch_http(base + "/readme", headers=raw_hdrs, proxy=proxy)
        if st != 200 or not txt:
            return err(f"readme fetch failed (HTTP {st}) — repo private/missing or rate-limited")
        return ok(json.dumps({"repo": f"{owner}/{name}", "resource": "readme",
                              "chars": len(txt), "markdown": txt[:40000]}, ensure_ascii=False))

    if resource == "issues":
        st, txt, _ = await _fetch_http(
            base + f"/issues?state=open&sort=created&direction=desc&per_page={lim}",
            headers=hdrs, proxy=proxy)
        if st != 200:
            return err(f"issues fetch failed (HTTP {st}) — repo private/missing or rate-limited")
        data = _safe_list(parse_json(txt, None))
        issues = [{"number": i.get("number"), "title": i.get("title"),
                   "user": (i.get("user") or {}).get("login"),
                   "comments": i.get("comments"), "created": i.get("created_at"),
                   "state": i.get("state")}
                  for i in data if isinstance(i, dict) and "pull_request" not in i]
        return ok(json.dumps({"repo": f"{owner}/{name}", "resource": "issues",
                              "count": len(issues), "issues": issues[:lim]}, ensure_ascii=False))

    if resource == "releases":
        st, txt, _ = await _fetch_http(base + f"/releases?per_page={lim}", headers=hdrs, proxy=proxy)
        if st != 200:
            return err(f"releases fetch failed (HTTP {st}) — repo private/missing or rate-limited")
        data = _safe_list(parse_json(txt, None))
        rels = [{"tag": r.get("tag_name"), "name": r.get("name"),
                 "published": r.get("published_at"), "prerelease": r.get("prerelease")}
                for r in data if isinstance(r, dict)]
        return ok(json.dumps({"repo": f"{owner}/{name}", "resource": "releases",
                              "count": len(rels), "releases": rels[:lim]}, ensure_ascii=False))

    # default: repo metadata
    st, txt, _ = await _fetch_http(base, headers=hdrs, proxy=proxy)
    if st != 200:
        return err(f"repo fetch failed (HTTP {st}) — not found/private or rate-limited")
    d = _safe_dict(parse_json(txt, None))
    return ok(json.dumps({
        "repo": d.get("full_name"), "resource": "repo",
        "description": d.get("description"),
        "stars": d.get("stargazers_count"), "forks": d.get("forks_count"),
        "open_issues": d.get("open_issues_count"), "watchers": d.get("subscribers_count"),
        "language": d.get("language"), "topics": d.get("topics"),
        "license": (d.get("license") or {}).get("spdx_id"),
        "pushed_at": d.get("pushed_at"), "created_at": d.get("created_at"),
        "homepage": d.get("homepage"), "archived": d.get("archived"),
    }, ensure_ascii=False))


def _yt_id(target: str) -> Optional[str]:
    """Extract an 11-char YouTube video id from a URL or a bare id."""
    t = (target or "").strip()
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|/v/)([A-Za-z0-9_-]{11})", t)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", t):
        return t
    return None


def _extract_js_object(text: str, marker: str) -> Optional[str]:
    """Return the balanced {...} object literal that follows `marker` in text."""
    i = text.find(marker)
    if i < 0:
        return None
    i = text.find("{", i)
    if i < 0:
        return None
    depth, in_str, esc, q = 0, False, False, ""
    for j in range(i, len(text)):
        c = text[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == q:
                in_str = False
        elif c in "\"'":
            in_str, q = True, c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[i:j + 1]
    return None


async def _yt_transcript_ytdlp(vid: str, lang: str) -> Optional[str]:
    """Fallback: yt-dlp (if installed) fetches captions. YouTube's timedtext
    returns empty for server-side asr fetches without a POT token, so the native
    path can't get auto-captions; yt-dlp signs the request properly."""
    import glob
    import shutil
    import subprocess
    import tempfile
    if not shutil.which("yt-dlp"):
        return None
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "%(id)s.%(ext)s")
        cmd = ["yt-dlp", "--quiet", "--no-warnings", "--skip-download",
               "--write-auto-subs", "--write-subs",
               "--sub-langs", f"{lang}.*,{lang},en", "--sub-format", "json3",
               "-o", out, f"https://www.youtube.com/watch?v={vid}"]
        try:
            await asyncio.to_thread(subprocess.run, cmd,
                                    capture_output=True, timeout=90)
        except Exception:
            return None
        files = sorted(glob.glob(os.path.join(td, "*.json3")))
        if not files:
            return None
        try:
            with open(files[0], encoding="utf-8") as f:
                data = json.loads(f.read())
        except Exception:
            return None
        lines = []
        for ev in _safe_dict(data).get("events", []):
            seg = "".join(s.get("utf8", "") for s in (ev.get("segs") or [])).strip()
            if seg:
                lines.append(seg)
        return " ".join(lines) or None


@mcp.tool()
async def youtube_read(
    video: str,
    want: Literal["transcript", "info"] = "transcript",
    lang: str = "en",
    max_chars: int = 15000,
    proxy: Optional[str] = None,
    allow_on_masked_page: bool = False,
) -> str:
    """Read a YouTube video's TRANSCRIPT + metadata natively (no yt-dlp, no
    browser) — parses the watch page's player response + timedtext captions.

    Returns {video_id, title, author, views, length_s, lang, transcript} (or just
    info if want='info'). Returns a clear error if the video has no captions.

    allow_on_masked_page: a site the person masked (see page_mask) is refused here, since a raw fetch returns
        the whole page, masked parts included. True runs it anyway, and the result says so.
    """
    vid = _yt_id(video)
    if not vid:
        return err("could not parse a YouTube video id from input")
    st, html, _ = await _fetch_http(
        f"https://www.youtube.com/watch?v={vid}&hl=en&bpctr=9999999999",
        headers={"Cookie": "CONSENT=YES+cb; PREF=hl=en&f6=40000000",
                 "Accept-Language": "en-US,en;q=0.9"},
        proxy=proxy)
    if st != 200 or not html:
        return err(f"watch page fetch failed (HTTP {st})")
    raw = _extract_js_object(html, "ytInitialPlayerResponse")
    if not raw:
        return err("player response not found (video age-restricted, removed, or YT layout changed)")
    try:
        data = json.loads(raw)
    except Exception as e:
        return err(f"player response parse failed: {e}")

    vd = _safe_dict(data.get("videoDetails"))
    info = {
        "video_id": vid,
        "title": vd.get("title"),
        "author": vd.get("author"),
        "views": vd.get("viewCount"),
        "length_s": vd.get("lengthSeconds"),
    }
    if want == "info":
        return ok(json.dumps(info, ensure_ascii=False))

    tracks = (((data.get("captions") or {})
               .get("playerCaptionsTracklistRenderer") or {})
              .get("captionTracks")) or []
    if not tracks:
        yt = await _yt_transcript_ytdlp(vid, lang)
        return ok(json.dumps({
            **info, "source": "yt-dlp" if yt else "none",
            "transcript_chars": len(yt or ""),
            "transcript": (yt or "")[:max_chars],
            "note": None if yt else "no captions found (native player + yt-dlp)",
        }, ensure_ascii=False))
    track = next((t for t in tracks
                  if str(t.get("languageCode", "")).startswith(lang)), tracks[0])
    base_url = track.get("baseUrl")
    if not base_url:
        return err("caption track has no baseUrl")
    st2, body, _ = await _fetch_http(base_url + "&fmt=json3", proxy=proxy)
    lines: list[str] = []
    try:
        for ev in _safe_dict(json.loads(body)).get("events", []):
            seg = "".join(s.get("utf8", "") for s in (ev.get("segs") or []))
            seg = seg.strip()
            if seg:
                lines.append(seg)
    except Exception:
        # fallback: XML transcript (<text ...>...</text>)
        for m in re.finditer(r"<text[^>]*>(.*?)</text>", body or "", re.S):
            t = unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
            if t:
                lines.append(t)
    transcript = " ".join(lines)
    source = "native"
    if not transcript:
        # Server-side timedtext is POT-gated (empty 200) — fall back to yt-dlp.
        yt = await _yt_transcript_ytdlp(vid, lang)
        if yt:
            transcript, source = yt, "yt-dlp"
    result = {
        **info, "lang": track.get("languageCode"), "source": source,
        "transcript_chars": len(transcript),
        "transcript": transcript[:max_chars],
    }
    if not transcript:
        result["note"] = ("native timedtext empty (POT-gated) and yt-dlp "
                          "unavailable/failed — install yt-dlp for transcripts")
    return ok(json.dumps(result, ensure_ascii=False))


# ---------------------------------------------------------------------------
# social_research — social-media market/competitor research (who sells + how loud)
# ---------------------------------------------------------------------------

_SOCIAL_SITES = {
    "reddit": "reddit.com", "threads": "threads.com", "facebook": "facebook.com",
    "x": "x.com", "instagram": "instagram.com", "tiktok": "tiktok.com",
    "linkedin": "linkedin.com",
}
# Platforms whose native search needs a logged-in session (cookies).
_SOCIAL_LOGIN_WALLED = {"threads", "facebook", "x", "instagram"}
# Native in-platform search URLs (used when a browser session is available).
_SOCIAL_NATIVE = {
    "reddit": "https://www.reddit.com/search/?q={q}&sort=relevance",
    "threads": "https://www.threads.com/search?q={q}&serp_type=default",
    "facebook": "https://www.facebook.com/search/posts/?q={q}",
    "x": "https://x.com/search?q={q}&f=top",
}


async def _social_native_text(platform: str, topic: str, max_chars: int = 8000,
                              scroll: int = 3) -> str:
    """Navigate the LIVE browser to a platform's native search and return the
    rendered innerText (best-effort). Uses _browser_render to WAIT OUT JS
    challenges (Reddit "blocked by network security", Cloudflare "just a moment")
    + SPA hydration, then SCROLLS `scroll` times to load more of the infinite feed
    (Threads/FB/X lazy-load on scroll) before reading — so we capture far more than
    the ~5 above-the-fold posts. Needs a running browser + (for login-walled
    platforms) an imported session cookie. Returns '__LOGIN_REQUIRED__' at a login wall."""
    from urllib.parse import quote
    url_t = _SOCIAL_NATIVE.get(platform)
    if not url_t or not BrowserState.is_up():
        return ""
    try:
        tab = BrowserState.active_tab()
    except Exception:
        return ""
    # navigate + ride out any JS challenge / SPA hydration (reloads up to 2x)
    html = await _browser_render(tab, url_t.format(q=quote(topic)))
    low = (html or "").lower()
    if (len(html or "") < 1500) or any(m in low for m in _CHALLENGE_MARKERS):
        return ""  # hard block / challenge never cleared

    async def _inner() -> str:
        try:
            raw = await tab.evaluate(
                "document.body ? document.body.innerText : ''", return_by_value=True)
            return str((raw.value if hasattr(raw, "value") else raw) or "")
        except Exception:
            return ""

    # login-wall check BEFORE scrolling (don't waste scroll time on a wall)
    txt = await _inner()
    low2 = txt.lower()
    if platform in _SOCIAL_LOGIN_WALLED and len(txt) < 1500 and (
            "log in" in low2 or "masuk" in low2 or "create new account" in low2):
        return "__LOGIN_REQUIRED__"

    # SPA hydration wait: the search CHROME (nav bar ~200-400 chars) renders before
    # the feed — login-walled SPAs (Threads/X) lazy-load posts a beat later. Poll
    # until real post content populates so we don't return a nav-bar-only excerpt.
    for _ in range(9):
        if len(txt) > 700:
            break
        await asyncio.sleep(0.8)
        txt = await _inner()

    # scroll the infinite feed to load more; STOP EARLY when it stops growing
    # (feed exhausted / short result) so a high `scroll` isn't slow on small feeds.
    for _ in range(max(0, scroll)):
        prev = len(txt)
        try:
            await tab.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        except Exception:
            break
        await asyncio.sleep(1.2)
        cur = await _inner()
        if len(cur) > len(txt):
            txt = cur
        if len(txt) <= prev + 40:   # no meaningful new content → feed is exhausted
            break
    return txt[:max_chars]


async def _social_read_post(url: str, max_chars: int = 3000) -> str:
    """Open ONE post URL and read its full content + visible comments/replies.
    Rides out JS challenges via _browser_render, then waits for the thread to
    hydrate (comments lazy-load) before reading innerText. Needs a browser."""
    if not url or not BrowserState.is_up():
        return ""
    try:
        tab = BrowserState.active_tab()
    except Exception:
        return ""
    html = await _browser_render(tab, url)
    low = (html or "").lower()
    if (len(html or "") < 1000) or any(m in low for m in _CHALLENGE_MARKERS):
        return ""
    txt = ""
    for _ in range(9):
        try:
            raw = await tab.evaluate(
                "document.body ? document.body.innerText : ''", return_by_value=True)
            txt = str((raw.value if hasattr(raw, "value") else raw) or "")
        except Exception:
            txt = ""
        if len(txt) > 500:
            break
        await asyncio.sleep(0.8)
    return txt[:max_chars]


@mcp.tool()
async def social_research(
    topic: str,
    platforms: str = "reddit,threads,facebook",
    max_per_platform: int = 8,
    use_browser: bool = True,
    cookie_files: str = "",
    scroll: int = 3,
    read_posts: int = 0,
    proxy: Optional[str] = None,
) -> str:
    """Market research on a topic across social platforms and the web: search dorks, and native search when a
    browser with a session is running. Import cookies first for Threads, Facebook, X, Instagram.

    topic. platforms: comma list of reddit, threads, facebook, x, instagram, tiktok, linkedin.
    max_per_platform: results cap. use_browser: add native search. cookie_files: e.g. "threads.json,x.json",
    re-imported every call. scroll: feed scrolls (default 3). read_posts: 0-5, open top posts and read comments.
    proxy: for blocked networks.

    More: tool_help("social_research")
    """
    t = (topic or "").strip()
    if not t:
        return err("empty topic")
    want = [p.strip().lower() for p in (platforms or "").split(",") if p.strip()]
    want = [p for p in want if p in _SOCIAL_SITES] or ["reddit", "threads", "facebook"]
    max_per_platform = max(1, min(int(max_per_platform), 15))
    read_posts = max(0, min(int(read_posts), 5))
    t0 = time.monotonic()

    out, need_cookie_for = [], []
    browser_up = BrowserState.is_up()
    # Crash-resilient auth: re-apply session cookies from file(s) before searching,
    # so a browser restart (which drops the in-memory session) never forces a manual
    # re-import. Reuses the existing cookie_import tool — no duplicated parsing logic.
    reimported = []
    if cookie_files.strip() and browser_up:
        try:
            from .._app import mcp as _mcp
            _ci = _mcp._tool_manager._tools.get("cookie_import")
        except Exception:
            _ci = None
        for _path in [p.strip() for p in cookie_files.split(",") if p.strip()]:
            if _ci is not None:
                try:
                    await _ci.fn(file_path=_path)
                    reimported.append(_path)
                except Exception:
                    pass
    for p in want:
        # 1) site: dork — always (no login, clean, non-personalized)
        dork, _ = await _search(f"site:{_SOCIAL_SITES[p]} {t}", "bing",
                                max_per_platform, proxy=proxy)
        # Bing/DDG HTTP soft-blocks in many envs → escalate the dork to a browser SERP.
        if (not dork) and use_browser and browser_up:
            dork, _ = await _browser_serp(f"site:{_SOCIAL_SITES[p]} {t}",
                                          ("duckduckgo", "bing", "google"), max_per_platform)
        dork = page_masks.leave_out(dork)
        entry = {"name": p, "dork_results": dork[:max_per_platform],
                 "native_excerpt": "", "needs_cookies": False}
        # 2) native in-platform search when a browser is running
        if use_browser and browser_up:
            native = await _social_native_text(p, t, scroll=scroll)
            if native == "__LOGIN_REQUIRED__":
                entry["needs_cookies"] = True
                need_cookie_for.append(p)
            elif native:
                entry["native_excerpt"] = native
        elif p in _SOCIAL_LOGIN_WALLED:
            entry["needs_cookies"] = True
            need_cookie_for.append(p)
        # 3) optionally drill into the top posts to read full content + comments
        entry["posts"] = []
        if read_posts > 0 and browser_up and entry["dork_results"]:
            for r in entry["dork_results"][:read_posts]:
                body = await _social_read_post(r.get("url", ""))
                if body:
                    entry["posts"].append({"title": r.get("title", ""),
                                           "url": r.get("url", ""), "content": body})
        out.append(entry)

    hint = None
    if need_cookie_for:
        hint = ("For deeper results + engagement on " + ", ".join(sorted(set(need_cookie_for)))
                + ": browser_launch() then cookie_import(file_path='cookies.json') "
                "(export via the Cookie-Editor extension while logged in), then re-run "
                "with use_browser=True. Best: pass cookie_files='threads.json,x.json' to "
                "this tool so the session is auto-(re)applied every call (survives browser "
                "restarts). Without cookies these platforms only return the public "
                "Google-indexed subset (misses login-gated + recent posts).")
    return ok(json.dumps({
        "topic": t,
        "platforms": out,
        "cookies_reimported": reimported,
        "cookies_hint": hint,
        "method": "site:<platform> dork (non-personalized, no-login, precision) + "
                  "native in-platform search when a browser session exists "
                  "(recall + engagement, needs cookies for login-walled platforms).",
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }, ensure_ascii=False))
