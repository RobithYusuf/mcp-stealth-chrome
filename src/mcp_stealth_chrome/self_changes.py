"""Text a page changes by itself (a clock, a countdown, a live price) is no proof that an action did something.

A dead button beside a one-second clock read "clicked ... page changed", F8 beside it read "page changed (text)", and
click_and_wait reported the tick as the click's effect: success for a click that did nothing (measured on 0.50.1).

`WATCH_JS` runs once per document in the isolated world of the page's top frame, as soon as any tool reads the page
(refs._new_world). A MutationObserver there, which the page cannot see, notes which elements change their text and
when. An element counts as changing by itself after three changes with no input event (key, mouse) in between, each
more than half a second after the last one, and for as long as it keeps its pace. Only a small one (30 elements
inside it at most), never <body>, and one that holds the pressed control does not count: what it shows may well be the
answer to the press.

`S.view(since)` is what server._page_sig adds to a fingerprint around an action. Before the action (since null) it
remembers the elements that change by themselves; after it, the same ones are left out of the text, the structure and
the counts, so only something else reads as a change. It also names what did change since: the result says
`<p#total> "3" → "4"`, so a caller can tell the answer from a clock the server had not seen tick yet.
"""
from __future__ import annotations

import json
from typing import Any

# A change this soon after an input event may be its answer.
_AFTER_INPUT_MS = 500
_CHANGES = 3
_MAX_ELEMENTS_INSIDE = 30
_MAX_WATCHED = 300

WATCH_JS = """
(() => {
  if (globalThis.__mcpSelf) return;
  const S = globalThis.__mcpSelf = {began: performance.now(), input: -1e9, pressed: null, using: null};
  const seen = new WeakMap(), own = new Set(), kept = new Map(), log = [];
  let seq = 0, marks = 0;
  const DULL = {SCRIPT: 1, STYLE: 1, LINK: 1, META: 1, TEMPLATE: 1, NOSCRIPT: 1, HEAD: 1, TITLE: 1};
  const onInput = (e) => {
    S.input = performance.now();
    if (e.type === 'mousedown' || e.type === 'keydown') S.pressed = e.composedPath()[0] || null;
  };
  for (const type of ['keydown', 'keyup', 'mousedown', 'mouseup', 'click', 'input', 'pointermove', 'touchstart'])
    window.addEventListener(type, onInput, {capture: true, passive: true});
  const short = (s) => { s = (s || '').slice(0, 400).trim().replace(/\\s+/g, ' '); return s.length > 40 ? s.slice(0, 39) + '\\u2026' : s; };
  const name = (e) => {
    const cls = typeof e.className === 'string' ? e.className.trim().split(/\\s+/)[0] : '';
    return '<' + e.tagName.toLowerCase() + (e.id ? '#' + e.id : cls ? '.' + cls : '') + '>';
  };
  const shows = (e) => e.isConnected && (!e.checkVisibility || e.checkVisibility({visibilityProperty: true, opacityProperty: true}));
  const text = (nodes) => { let s = ''; for (const n of nodes) if (n.nodeType === 3) s += n.data; return s; };
  const count = (e, now) => {
    let s = seen.get(e);
    if (!s) seen.set(e, s = {gap: null, n: 0, last: 0, step: 0});
    if (now - s.last < 30) return;  // several records of one change
    if (now - S.input > %(after_input)d) {
      if (s.gap !== S.input) { s.gap = S.input; s.n = 0; }
      s.n++;
    }
    s.step = s.last ? Math.max(now - s.last, s.step / 2) : 0;
    s.last = now;
    if (s.n >= %(changes)d && own.size < %(watched)d && e.getElementsByTagName('*').length <= %(inside)d) own.add(e);
  };
  new MutationObserver((records) => {
    const now = performance.now();
    for (const r of records.length > 400 ? records.slice(0, 400) : records) {
      const chars = r.type === 'characterData', e = chars ? r.target.parentElement : r.target;
      if (!e || e.nodeType !== 1 || DULL[e.tagName]) continue;
      const added = chars ? null : [...r.addedNodes].find((n) => n.nodeType === 1 && !DULL[n.tagName]);
      const gone = chars || added ? null : [...r.removedNodes].find((n) => n.nodeType === 1 && !DULL[n.tagName]);
      if (!chars && !added && !gone && ![...r.addedNodes, ...r.removedNodes].some((n) => n.nodeType === 3)) continue;
      log.push({seq: ++seq, e: new WeakRef(e), added: added ? new WeakRef(added) : null, gone: gone ? name(gone) : '',  // its words are not read: it can be a whole view
                was: short(chars ? r.oldValue : text(r.removedNodes)), now: short(chars ? r.target.data : text(r.addedNodes))});
      if (log.length > 200) log.shift();
      if (e !== document.body && e !== document.documentElement) count(e, now);
    }
  }).observe(document, {childList: true, characterData: true, characterDataOldValue: true, subtree: true});
  // The elements that change by themselves now. One that stopped (a finished countdown) has to earn it again.
  const current = () => {
    const now = performance.now();
    for (const e of own) {
      const s = seen.get(e);
      if (!e.isConnected || now - s.last > 3 * s.step + 500) { own.delete(e); s.n = 0; }
    }
    return [...own].filter((e) => { for (let p = e.parentElement; p; p = p.parentElement) if (own.has(p)) return false; return true; });
  };
  // Is a change at this node the page's own? For a watch that runs while the page does (click_and_wait).
  S.owner = (node) => {
    for (const e of current()) if (e.contains(node) && (e === S.pressed || !e.contains(S.pressed))) return name(e);
    return '';
  };
  // The page without what those elements hold. Only the branches that lead to one are walked; every other one is
  // hashed from its own HTML, which Chrome writes (a walk of 40,000 elements took 75 ms).
  const without = (els) => {
    const skip = new Set(els), inside = new Set(), way = new Set();
    for (const e of els) {
      for (const d of e.getElementsByTagName('*')) inside.add(d);
      for (let p = e.parentElement; p && !way.has(p); p = p.parentElement) way.add(p);
    }
    let hash = 0, len = 0, thash = 0, tlen = 0, shape = 0, nodes = 0;
    // The sum in a local of its own: written through the closure, this loop was four times slower.
    const mix = (from, s) => { let h = from; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return h; };
    const add = (s) => { len += s.length; hash = mix(hash, s); };
    const words = (s) => { tlen += s.length; thash = mix(thash, s); };
    const go = (parent) => {
      for (let n = parent.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3) { add(n.data); words(n.data); }
        else if (n.nodeType !== 1) continue;
        else if (skip.has(n)) add('<' + n.tagName);
        else if (way.has(n)) { add('<' + n.tagName); for (const a of n.attributes) add(' ' + a.name + '=' + a.value); go(n); }
        else { add(n.outerHTML); words(n.textContent); }
      }
    };
    if (document.body) go(document.body);
    for (const e of document.getElementsByTagName('*')) {
      if (inside.has(e)) continue;
      nodes++;
      shape = mix(shape, e.tagName);
    }
    return {hash, len, thash, tlen, shape, nodes};
  };
  S.view = (since) => {
    let k = since === null ? null : kept.get(since);
    if (since !== null && !k) return {};
    if (!k) {
      const els = current();
      k = {id: ++marks, seq, els, was: els.map((e) => [e.innerHTML, short(e.textContent)])};
      kept.set(k.id, k);
      if (kept.size > 64) kept.delete(kept.keys().next().value);
    }
    S.using = k;
    const out = k.els.length ? without(k.els) : {};
    out.mark = k.id;
    if (since === null) return out;
    const self = [], changed = [], told = new Map();
    k.els.forEach((e, i) => {
      if (e.innerHTML === k.was[i][0]) return;
      if (S.pressed && e !== S.pressed && e.contains(S.pressed)) { out.hash ^= 1; out.thash ^= 1; return; }
      self.push([name(e), k.was[i][1], short(e.textContent)]);
    });
    for (const one of log) {  // an element that changed twice: what it said first, and what it says now
      if (one.seq <= k.seq) continue;
      const e = one.e.deref(), fresh = one.added && one.added.deref(), key = fresh || (one.gone ? one : e);
      if (!e || k.els.some((x) => x.contains(e) && !(x !== S.pressed && x.contains(S.pressed)))) continue;
      if (told.has(key)) told.get(key).now = one.now;
      else told.set(key, {on: key, was: one.was, now: one.now, fresh: !!fresh, gone: one.gone});
    }
    for (const c of told.values()) {
      if (changed.length > 1) break;
      if (c.gone) changed.push([c.gone, '', null]);
      else if (!shows(c.on)) continue;
      else if (c.fresh) changed.push([name(c.on), null, short(c.on.textContent)]);
      else if (c.was !== c.now) changed.push([name(c.on), c.was, c.now]);
    }
    if (self.length) { out.self = self.slice(0, 2); out.self_count = self.length; }
    if (changed.length) out.changed = changed;
    return out;
  };
  // What those elements add to the size of a document, for the element half of a fingerprint.
  S.share = (scope) => {
    const sum = {len: 0, tlen: 0, nodes: 0};
    for (const e of (S.using ? S.using.els : [])) {
      if (!scope.contains(e)) continue;
      sum.len += e.outerHTML.length; sum.tlen += e.textContent.length; sum.nodes += e.getElementsByTagName('*').length;
    }
    return sum;
  };
})()
""" % {"after_input": _AFTER_INPUT_MS, "changes": _CHANGES, "watched": _MAX_WATCHED, "inside": _MAX_ELEMENTS_INSIDE}


def around(sig_js: str, since: Any) -> str:
    """The page fingerprint script with what this module adds. since: the `mark` of the fingerprint taken before
    the action, or None when this is that one."""
    return (f"(() => {{ const sig = {sig_js.strip()}; const S = globalThis.__mcpSelf; "
            f"return S ? JSON.stringify(Object.assign(JSON.parse(sig), S.view({json.dumps(since)}))) : sig; }})()")


def _said(change: Any) -> str:
    on, was, now = change
    if was is None:
        return f"{on} added" + (f' "{now}"' if now else "")
    if now is None:
        return f"{on} removed" + (f' "{was}"' if was else "")
    return f'{on} "{was}" → "{now}"'


def changed(after: dict) -> str:
    """'; <p#total> "3" → "4"' for the first two things that changed, or ''."""
    return "".join(f"; {_said(one)}" for one in (after or {}).get("changed") or [])


def by_itself(after: dict) -> str:
    """What changed but had been changing before the action, as a sentence with a leading space, or ''."""
    rows = (after or {}).get("self") or []
    if not rows:
        return ""
    more = after.get("self_count", len(rows)) - len(rows)
    return (" Not counted, because it was already changing by itself before this action: "
            + ", ".join(_said(one) for one in rows) + (f" and {more} more" if more > 0 else "") + ".")


def without_text(sig: dict) -> dict:
    """The fingerprint with the elements named and no word of the page: for a page a mask applies to."""
    for key in ("self", "changed"):
        if key in sig:
            sig[key] = [[one[0], None if one[1] is None else "…", None if one[2] is None else "…"] for one in sig[key]]
    return sig
