"""The recipes behind `site_search`: where a site's own search is, and how its results become rows.

A recipe holds no browser code: an address, a reader (a parser for HTTP, a script for the browser), the fields a
row must have, and the hosts it may end on. `verdict` decides what the rows are worth, so a site that changed its
page is reported as that, never as "no results" (docs/agents/site-search.md).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import quote, urlparse

# A script returns {rows, none, end}: none = the site itself says it found nothing, end = no more to load.
_TOKOPEDIA = r"""(() => {
  const out = [], seen = new Set();
  const num = t => parseInt(t.replace(/\D/g, ''), 10);
  for (const a of document.querySelectorAll('a[href]')) {
    let u;
    try { u = new URL(a.href); } catch (e) { continue; }
    let ad = false;
    if (u.hostname === 'ta.tokopedia.com') {
      ad = true;
      try { u = new URL(u.searchParams.get('r')); } catch (e) { continue; }
    }
    if (u.hostname !== location.hostname || u.pathname.split('/').filter(Boolean).length !== 2) continue;
    const leaves = [...a.querySelectorAll('*')].filter(e => !e.children.length && e.textContent.trim());
    const t = leaves.map(e => e.textContent.trim());
    const p = t.findIndex(x => /^Rp\s?[\d.]+$/.test(x));
    if (p < 0) continue;
    const url = u.origin + u.pathname;
    if (seen.has(url)) continue;
    seen.add(url);
    const after = t.slice(p + 1);
    const was = after.find(x => /^Rp\s?[\d.]+$/.test(x));
    // The shop and its city close the card, side by side; anything else there leaves both unknown.
    const two = leaves.slice(p + 1).slice(-2);
    const tail = two.length === 2 && two[0].parentElement === two[1].parentElement ? t.slice(-2) : [];
    out.push({name: t.slice(0, p).sort((x, y) => y.length - x.length)[0] || null, price: num(t[p]),
              was: was ? num(was) : null,
              rating: parseFloat((after.find(x => /^\d[.,]\d$/.test(x)) || '').replace(',', '.')) || null,
              sold: (after.find(x => /terjual$/.test(x)) || '').replace(/\s*terjual$/, '') || null,
              shop: tail[0] || null, city: tail[1] || null, url: url, ...(ad ? {ad: true} : {})});
  }
  return JSON.stringify({rows: out, none: /Oops, produk nggak ditemukan/i.test(document.body.innerText), end: false});
})()"""

_GOOGLE_MAPS = r"""(() => {
  const body = document.body.innerText;
  const at = u => { const m = u.match(/!3d(-?[\d.]+)!4d(-?[\d.]+)/); return m ? [+m[1], +m[2]] : [null, null]; };
  const clean = u => {
    const id = u.match(/!19s([\w-]+)/);
    return id ? 'https://www.google.com/maps/place/?q=place_id:' + id[1] : u.split('?')[0];
  };
  const row = (name, text, url) => {
    const lines = text.split('\n').map(x => x.trim()).filter(Boolean);
    const i = lines.findIndex(x => /^\d[.,]\d\s*\([\d.,]+\)/.test(x));
    const r = i < 0 ? null : lines[i].match(/^(\d[.,]\d)\s*\(([\d.,]+)\)/);
    const k = i < 0 ? lines.findIndex(x => x !== name && x.includes('·')) : i + 1;
    const parts = (lines[k] || '').split('·').map(x => x.replace(/[\ue000-\uf8ff]/g, '').trim()).filter(Boolean);
    const [lat, lng] = at(url);
    return {name: name || null, rating: r ? parseFloat(r[1].replace(',', '.')) : null,
            reviews: r ? parseInt(r[2].replace(/\D/g, ''), 10) : null, category: parts[0] || null,
            address: parts.length > 1 ? parts[parts.length - 1] : null, lat, lng, url: clean(url),
            ...(lines.includes('Sponsored') ? {ad: true} : {})};
  };
  let rows = [...document.querySelectorAll('[role=feed] a[href*="/maps/place/"]')]
    .map(a => row(a.getAttribute('aria-label'), (a.parentElement || a).innerText, a.href));
  // A search with one match opens that place instead of a list.
  const h = document.querySelector('h1');
  if (!rows.length && location.pathname.includes('/maps/place/') && h && h.innerText.trim())
    rows = [row(h.innerText.trim(), '', location.href)];
  return JSON.stringify({rows, none: /Google Maps can['’]t find/i.test(body),
                         end: /reached the end of the list/i.test(body) || location.pathname.includes('/maps/place/')});
})()"""


def _text(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    return str(node.get("simpleText") or "".join(str(r.get("text", "")) for r in node.get("runs") or []))


def _all(node: Any, key: str):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            else:
                yield from _all(v, key)
    elif isinstance(node, list):
        for v in node:
            yield from _all(v, key)


def youtube_data(html: str) -> Any:
    """The page's ytInitialData, None when it is not there. YouTube serves two forms: a script that assigns it, and
    (2 of 80 searches, 23 Dec 2026) a JSON element that a script reads into it."""
    element = re.search(r'<script\b[^>]*\bid="yt-initial-data"[^>]*>', html)
    assigned = element or re.search(r"\bytInitialData(?:['\"]\])?\s*=\s*(?=\{)", html)
    try:
        return json.JSONDecoder().raw_decode(html, assigned.end())[0] if assigned else None
    except ValueError:
        return None


def youtube_rows(html: str) -> Optional[dict]:
    """{rows, none} from a results page, None when its data is missing."""
    data = youtube_data(html)
    if data is None:
        return None
    rows = []
    for v in _all(data, "videoRenderer"):
        if not isinstance(v, dict) or not v.get("videoId"):
            continue
        views = _text(v.get("viewCountText"))
        count = re.match(r"([\d,.]+) views?", views)
        rows.append({"title": _text(v.get("title")) or None, "channel": _text(v.get("ownerText")) or None,
                     "views": int(re.sub(r"\D", "", count[1])) if count else 0 if views.startswith("No ") else None,
                     "length": _text(v.get("lengthText")) or None,
                     "published": _text(v.get("publishedTimeText")) or None,
                     "url": f"https://www.youtube.com/watch?v={v['videoId']}",
                     **({"live": True} if "watching" in views else {})})
    none = any("No results found" in _text(m.get("text")) for m in _all(data, "messageRenderer") if isinstance(m, dict))
    return {"rows": rows, "none": none}


@dataclass(frozen=True)
class Recipe:
    url: str                      # with {q}
    hosts: tuple                  # where the page may end up
    need: tuple                   # a row without one of these is incomplete
    title: str                    # the field the query's words are looked for in
    script: str = ""              # browser recipes
    more: str = ""                # what makes the page load more rows
    parse: Optional[Callable] = None  # HTTP recipes
    by_words: bool = True         # results name what was searched (a place found by its kind does not)

    def address(self, query: str) -> str:
        return self.url.replace("{q}", quote(query, safe=""))


RECIPES = {
    "tokopedia": Recipe("https://www.tokopedia.com/search?q={q}", ("tokopedia.com",), ("name", "price", "url"), "name",
                        script=_TOKOPEDIA, more="window.scrollBy(0, 900)"),
    "google_maps": Recipe("https://www.google.com/maps/search/{q}?hl=en", ("google.com",), ("name", "url"), "name",
                          script=_GOOGLE_MAPS, by_words=False,
                          more="(f => f && f.scrollTo(0, f.scrollHeight))(document.querySelector('[role=feed]'))"),
    "youtube": Recipe("https://www.youtube.com/results?search_query={q}&hl=en&sp=EgIQAQ%253D%253D", ("youtube.com",),
                      ("title", "channel", "url"), "title", parse=youtube_rows),
}


def on_site(recipe: Recipe, url: str) -> bool:
    """consent.google.com is on Google and is not Maps: the path has to match as well."""
    got, want = urlparse(url or ""), urlparse(recipe.url)
    host = (got.hostname or "").lower()
    return (any(host == h or host == "www." + h for h in recipe.hosts)
            and got.path.split("/")[1:2] == want.path.split("/")[1:2])


def verdict(recipe: Recipe, query: str, rows: list, none: bool, limit: int) -> dict:
    """{"broken": why} when the rows cannot be trusted as the site's answer, else the fields of the reply."""
    if not rows:
        return {"count": 0, "rows": [], "note": "the site says it found nothing"} if none else {
            "broken": "the page loaded, but no result could be read from it and it does not say that there are none"}
    whole = [r for r in rows if all(r.get(k) not in (None, "") for k in recipe.need)]
    if len(whole) * 2 < len(rows):
        return {"broken": f"{len(rows) - len(whole)} of {len(rows)} results lack one of: {', '.join(recipe.need)}"}
    out: dict = {"count": len(whole[:limit]), "rows": whole[:limit]}
    if len(whole) < len(rows):
        out["left_out"] = f"{len(rows) - len(whole)} result(s) lacking one of: {', '.join(recipe.need)}"
    words = re.findall(r"[^\W_]{2,}", query.lower())
    if recipe.by_words and words:
        fits = sum(any(w in str(r[recipe.title]).lower() for w in words) for r in out["rows"])
        out["naming_the_query"] = fits
        if not fits:
            out["note"] = (f"no {recipe.title} holds a word of the query: the site shows other items when it has none "
                           "that fit, so check these before using them")
    return out
