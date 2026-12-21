Compact page summary for an agent, in place of accessibility_snapshot: JSON with the page's intent and
interactable surface in ~10× fewer tokens than a full a11y dump. Use it BEFORE smart_fill to learn which
labels exist.

Args:
    wait_stable: if True, wait (MutationObserver) until the DOM has been quiet for `stable_ms`, at most
        `max_wait` seconds, before reading: on SPA / lazy-rendered pages, to see the final state rather
        than a half-hydrated one. Typically ~50-200ms.
    max_wait: outer cap for the stability wait (default 2.5s)
    stable_ms: required quiet window in ms (default 400)
    ready_text: optional visible text to wait for before reading (up to max_wait)
    ready_selector: optional visible CSS selector to wait for before reading (up to max_wait)

Output shape:
  {"title": "...", "url": "...",
   "headings": [{"level":"h1","text":"..."}],
   "fields": [{"label":"...","type":"text|email|...","required":bool,"value":"...","name":"...","id":"..."}],
   "actions": [{"text":"Submit","kind":"button","disabled":false}],
   "errors": ["..."], "navigation": ["Dashboard","Settings",...],
   "iframes": [{"url":"host/.../last-path-part","width":300,"height":200}],
   "stability": "quiet|timeout|skipped", "readiness": {"checked":bool,"met":bool,...}}
"iframes" is present only when the page shows at least one rendered iframe (non-zero size, not
display:none): a modal 3-D Secure or payment frame appears there with the URL of the document it holds
now, even when its src attribute is empty. Hidden iframes are left out.
Readiness is only checked when ready_text or ready_selector is supplied.
"media_failed" and "media_note" are present only when a video or audio element failed to load (error
code 4, network state 3, or still at ready state 0 after 5 s): each entry names the masked URL and what a
one-byte request for it made from the page got; a Cloudflare challenge (cf-mitigated: challenge, or a
"Just a moment" page) is named with the remedy, which is to open that URL once in a tab (tab_new) and reload.
