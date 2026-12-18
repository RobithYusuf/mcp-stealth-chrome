"""Audio and video that did not load, and whether a Cloudflare challenge is why.

A page behind Cloudflare can have its video or audio file (a subresource) answered with a challenge
("Just a moment", 403) until that file's URL has been opened once in a tab of its own. The element then
sits at error code 4 or network state 3 and the page just stalls: nothing in the DOM says why.

`media_findings(tab)` is one evaluate that lists the media elements whose load failed (and, when asked,
those still waiting at ready state 0 after 5 s). A page with no media element costs that one evaluate.
For each failed URL (at most three) a one-byte ranged GET is made from the page, with its cookies, to see the
answer the element got. A probe that the page cannot make (another origin without CORS) is reported as not
measured, never as "no challenge".
"""
from __future__ import annotations

import json
from typing import Any, Optional

from .helpers import mask_url, parse_json

MAX_PROBED = 3

_LIST_JS = """(stalled) => {
  const out = [], seen = new Set();
  for (const el of document.querySelectorAll('video,audio')) {
    const url = el.currentSrc || el.src || (el.querySelector('source[src]') || {}).src || '';
    const code = el.error ? el.error.code : 0;
    const failed = code === 4 || el.networkState === 3
      || (stalled && el.readyState === 0 && el.networkState === 2 && performance.now() > 5000);
    if (!failed || !/^https?:/i.test(url) || seen.has(url)) continue;
    seen.add(url);
    out.push({element: el.tagName.toLowerCase(), url, error_code: code,
              network_state: el.networkState, ready_state: el.readyState});
  }
  return JSON.stringify({count: document.querySelectorAll('video,audio').length, failed: out});
}"""

_PROBE_JS = """async (url) => {
  try {
    const c = new AbortController(); const t = setTimeout(() => c.abort(), 4000);
    const r = await fetch(url, {headers: {Range: 'bytes=0-0'}, credentials: 'include', signal: c.signal});
    clearTimeout(t);
    const ct = r.headers.get('content-type') || '';
    let body = '';
    if (r.status >= 400 || /text|html|json/i.test(ct)) { body = (await r.text()).slice(0, 4000); }
    return JSON.stringify({status: r.status, cf_mitigated: r.headers.get('cf-mitigated') || '',
                           content_type: ct, body});
  } catch (e) { return JSON.stringify({error: String(e && e.message || e)}); }
}"""


def is_challenge(probe: dict) -> bool:
    """The answer to the media request is a Cloudflare challenge, not the file."""
    if str(probe.get("cf_mitigated", "")).lower() == "challenge":
        return True
    body = str(probe.get("body", ""))
    return probe.get("status") in (403, 503) and any(
        s in body for s in ("Just a moment", "cf-chl", "challenge-platform", "cf_chl_opt"))


async def _eval(tab: Any, expression: str, *, await_promise: bool = False) -> Any:
    import asyncio
    raw = await asyncio.wait_for(tab.evaluate(expression, return_by_value=True, await_promise=await_promise), 6.0)
    value = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
    return parse_json(str(value), None)


async def media_findings(tab: Any, *, stalled: bool = False) -> list[dict]:
    """The media elements that failed to load, with what a request for each got. [] when none, or when
    the page could not be read (a read that failed is not a finding)."""
    try:
        # The isolated world: in the page's own world a page can replace querySelectorAll and watch
        # every navigation look at its media (docs/agents/honest-reporting.md, "Isolated worlds").
        from .refs import evaluate_isolated
        listed = parse_json(str(await evaluate_isolated(
            tab, f"({_LIST_JS})({'true' if stalled else 'false'})", allow_page_world=False)), None)
    except Exception:
        return []
    if not isinstance(listed, dict) or not listed.get("failed"):
        return []
    found: list[dict] = []
    for item in listed["failed"][:MAX_PROBED]:
        entry = {"element": item["element"], "url": mask_url(item["url"]), "error_code": item["error_code"],
                 "network_state": item["network_state"], "ready_state": item["ready_state"]}
        try:
            probe = await _eval(tab, f"({_PROBE_JS})({json.dumps(item['url'])})", await_promise=True)
        except Exception as e:
            probe = {"error": type(e).__name__}
        if not isinstance(probe, dict):
            entry["probe"] = "not measured"
        elif "error" in probe:
            entry["probe"] = f"not measured: the page could not request it ({probe['error']})"
        else:
            entry["probe_status"] = probe.get("status")
            entry["cloudflare_challenge"] = is_challenge(probe)
            if probe.get("cf_mitigated"):
                entry["cf_mitigated"] = probe["cf_mitigated"]
        found.append(entry)
    return found


def remedy(finding: dict) -> str:
    return ("a Cloudflare challenge answered the media request instead of the file. Open that URL once in "
            "its own tab (tab_new), let the challenge clear, then reload the page")


def lines(findings: list[dict]) -> list[str]:
    """One sentence per failed media element, for a navigation result or a note."""
    out = []
    for f in findings:
        head = f"{f['element']} {f['url']} failed to load (error code {f['error_code']}, network state {f['network_state']})"
        if f.get("cloudflare_challenge"):
            out.append(f"MEDIA: {head}; the same request from the page got {f.get('probe_status')}: {remedy(f)}.")
        elif "probe_status" in f:
            out.append(f"MEDIA: {head}; the same request from the page got {f['probe_status']} with no challenge "
                       f"signature, so the cause is not a Cloudflare challenge as far as this probe can tell.")
        else:
            out.append(f"MEDIA: {head}; why was not measured ({f.get('probe', 'unknown')}).")
    return out


async def note_for(tab: Any, *, stalled: bool = False) -> Optional[str]:
    found = await media_findings(tab, stalled=stalled)
    return "\n".join(lines(found)) if found else None
