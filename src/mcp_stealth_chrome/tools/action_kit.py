"""The action kit for agent workflows: describe_page, smart_fill, the assert_* checks,
storage_snapshot and storage_diff, workflow_run, detect_and_bypass, paste_text, auth_capture,
http_request_with_session, wait_for_request, click_and_wait and form_introspect.

Moved out of server.py unchanged (its sections 25 and 26). What code staying in server.py also uses
stays there and is reached here as _srv.<name> at call time: the workflow step table
(_WORKFLOW_TOOLS, _register_workflow_tools, which tools/batch.py shares), the in-flight request
tracker (_arm_inflight_tracker, _inflight_quiet, _add_all_handlers, which tools/devtools.py uses),
and the click and input helpers. get_url, evaluate_parts, release_group, detect_anti_bot and
http_request are read through server too, so a test that patches server.<name> reaches this code.
The named storage snapshots live here, and their session-gone hook is registered once, on import.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Literal, Optional, Union

from nodriver.cdp import runtime as cdp_runtime

from .. import held_input
from .. import presence
from .. import workflow_status as _workflow_status
from .._app import mcp
from ..helpers import (
    BODY_REVEAL_NOTE, confined_output_path, err, get_title, is_secret_name, mask_request_entry,
    mask_url, ok, parse_json, reveal_mode, short_url, write_private,
)
from ..identity import key_event_params
from ..image_output import ReplyImages
from ..refs import apply_isolated, new_object_group, resolve_ref
from ..state import EXPORT_DIR, PRIMARY_SESSION, SESSION_GONE_HOOKS, BrowserState
from ..workflow import WorkflowError, coerce_to_schema, run_workflow
from .. import server as _srv
from .. import downloads as _downloads
from .. import rich_paste as _rich_paste

# Tools designed for AI-agent workflows: token-efficient page summaries,
# label-fuzzy form filling, NL vision targeting, verification primitives,
# state-diff debugging, resumable workflows, and one-shot detect+bypass.


# ── describe_page ──────────────────────────────────────────────────────────

_DESCRIBE_PAGE_JS = """
(() => {
  const visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
    return true;
  };
  // Best-effort label resolution: <label for=ID>, wrapping <label>, aria-label,
  // aria-labelledby, placeholder, name attribute. Returns first non-empty.
  const labelOf = (el) => {
    if (!el) return '';
    const id = el.id;
    if (id) {
      const lbl = document.querySelector('label[for="' + CSS.escape(id) + '"]');
      if (lbl && lbl.innerText.trim()) return lbl.innerText.trim();
    }
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      if (p.tagName === 'LABEL' && p.innerText.trim()) return p.innerText.trim();
    }
    if (el.getAttribute) {
      const al = el.getAttribute('aria-label');
      if (al) return al.trim();
      const alb = el.getAttribute('aria-labelledby');
      if (alb) {
        const ref = document.getElementById(alb);
        if (ref && ref.innerText) return ref.innerText.trim();
      }
      const ph = el.getAttribute('placeholder');
      if (ph) return ph.trim();
      const nm = el.getAttribute('name');
      if (nm) return nm.trim();
    }
    return '';
  };
  const fieldType = (el) => {
    const tag = el.tagName.toLowerCase();
    if (tag === 'textarea') return 'textarea';
    if (tag === 'select') return 'select';
    if (tag !== 'input') return tag;
    const t = (el.type || 'text').toLowerCase();
    return t;
  };
  // Form fields
  const fields = [];
  const inputs = [...document.querySelectorAll('input,textarea,select')]
    .filter(el => visible(el) && el.type !== 'hidden');
  for (const el of inputs.slice(0, 60)) {
    const type = fieldType(el);
    let value;
    if (type === 'checkbox' || type === 'radio') value = !!el.checked;
    else if (type === 'select') value = el.value;
    else if (el.type === 'password') value = el.value ? '(password set, not shown)' : '';
    else value = el.value || '';
    fields.push({
      label: labelOf(el),
      type,
      required: !!el.required,
      value: typeof value === 'string' ? value.slice(0, 200) : value,
      name: el.name || null,
      id: el.id || null,
    });
  }
  // Buttons + submit-like actions
  const actions = [];
  const btns = [...document.querySelectorAll(
    'button, [role=button], input[type=submit], input[type=button], a[href][role=button]'
  )].filter(visible);
  for (const el of btns.slice(0, 30)) {
    const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
    if (txt) actions.push({
      text: txt.slice(0, 80),
      kind: el.tagName.toLowerCase(),
      disabled: !!el.disabled,
    });
  }
  // Headings (page intent signal)
  const headings = [...document.querySelectorAll('h1,h2,h3')]
    .filter(visible).slice(0, 10)
    .map(h => ({level: h.tagName.toLowerCase(), text: h.innerText.trim().slice(0, 120)}));
  // Visible error messages — common patterns
  const errors = [];
  const errorEls = [...document.querySelectorAll(
    '[role=alert], .error, .alert-error, .field-error, [class*="error" i]:not(button), [aria-invalid=true]'
  )].filter(visible).slice(0, 10);
  for (const el of errorEls) {
    const t = (el.innerText || '').trim();
    if (t && t.length < 300) errors.push(t);
  }
  for (const form of document.querySelectorAll('form')) {
    if (form.noValidate) continue;
    for (const el of form.elements || []) {
      if (el.validity && !el.validity.valid && el.validationMessage && el.matches(':user-invalid'))
        errors.push(el.validationMessage.slice(0, 300));
    }
  }
  // Top-level navigation links (max 12, same-origin only)
  const origin = location.origin;
  const navLinks = [];
  const navContainer = document.querySelector('nav, header, [role=navigation]');
  if (navContainer) {
    for (const a of navContainer.querySelectorAll('a[href]')) {
      if (!visible(a)) continue;
      const t = (a.innerText || '').trim();
      if (!t) continue;
      try {
        const u = new URL(a.href, origin);
        if (u.origin === origin) navLinks.push(t.slice(0, 60));
      } catch {}
      if (navLinks.length >= 12) break;
    }
  }
  return JSON.stringify({
    title: document.title || '',
    url: location.href,
    headings,
    fields,
    actions,
    errors,
    navigation: [...new Set(navLinks)],
  });
})()
"""


_WAIT_DOM_STABLE_JS = """
((max_ms, stable_ms) => new Promise((resolve) => {
  const start = Date.now();
  let last = start;
  let obs;
  try {
    obs = new MutationObserver(() => { last = Date.now(); });
    obs.observe(document.documentElement, {
      childList: true, subtree: true, attributes: true, characterData: true,
    });
  } catch (e) { resolve('observer_failed'); return; }
  const tick = () => {
    const now = Date.now();
    if (now - last >= stable_ms) { obs.disconnect(); resolve(JSON.stringify({status: 'quiet', quiet_ms: now - last})); }
    else if (now - start >= max_ms) {
      obs.disconnect();
      resolve(JSON.stringify({status: 'timeout', quiet_ms: now - last, elapsed_ms: now - start}));
    }
    else setTimeout(tick, 80);
  };
  setTimeout(tick, 80);
}))
"""


_WAIT_DOM_CHANGE_JS = """
((max_ms, allow_attributes) => new Promise((resolve) => {
  const start = Date.now();
  let count = 0;
  let obs;
  const visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
  };
  const textOf = (node) => (node && (node.textContent || '')).trim().replace(/\\s+/g, ' ').slice(0, 60);
  const visibleNode = (node) => {
    const el = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
    return !!el && visible(el);
  };
  const detail = (record) => {
    const node = record.addedNodes[0] || record.removedNodes[0] || record.target;
    const el = node && (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement);
    return {kind: record.type, tag: (el && el.tagName || '').toLowerCase() || null, text: textOf(node)};
  };
  try {
    obs = new MutationObserver((records) => {
      const useful = records.filter((r) => (allow_attributes && r.type === 'attributes') ||
        (r.type === 'childList' && ([...r.addedNodes, ...r.removedNodes].some(visibleNode) || visibleNode(r.target))) ||
        (r.type === 'characterData' && visibleNode(r.target)));
      if (!useful.length) return;
      count += useful.length;
      obs.disconnect();
      resolve(JSON.stringify({changed: true, mutations: count, first: detail(useful[0]), elapsed_ms: Date.now() - start}));
    });
    obs.observe(document.documentElement || document, {
      childList: true, subtree: true, attributes: true, characterData: true,
    });
  } catch (e) { resolve(JSON.stringify({changed: false, error: 'observer_failed'})); return; }
  setTimeout(() => {
    obs.disconnect();
    resolve(JSON.stringify({changed: false, mutations: count, elapsed_ms: Date.now() - start}));
  }, Math.max(0, max_ms));
}))
"""


_FORM_VALIDITY_JS = """
function() {
  const form = this.form || (this.tagName === 'FORM' ? this : this.closest('form'));
  if (!form) return JSON.stringify(null);
  const controls = [...(form.elements || [])].filter(el => el.willValidate);
  const invalid = controls.filter(el => el.validity && !el.validity.valid)
    .map(el => ({name: el.name || null, id: el.id || null, type: el.type || el.tagName.toLowerCase(),
                validationMessage: el.validationMessage || ''}));
  const valid = invalid.length === 0;
  return JSON.stringify({valid, invalid_fields: invalid, form: form.id || form.name || null,
                         checked_without_submit: true});
}
"""


_VISIBLE_IFRAMES_JS = """(() => {
  const acc = [], sizes = [];
  const visit = (root) => {
    root.querySelectorAll('iframe, frame').forEach((f) => {
      const r = f.getBoundingClientRect(), c = getComputedStyle(f);
      if (r.width <= 0 || r.height <= 0 || c.display === 'none' || c.visibility === 'hidden'
          || c.opacity === '0') return;
      acc.push([f, Math.round(r.width), Math.round(r.height), f.getAttribute('src') || '']);
    });
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = w.nextNode())) if (n.shadowRoot) visit(n.shadowRoot);
  };
  visit(document);
  // Largest first: a modal challenge or payment frame outranks a row of ad slots.
  acc.sort((x, y) => y[1] * y[2] - x[1] * x[2]);
  for (const e of acc) sizes.push(e.slice(1));
  return {owners: acc.map((e) => e[0]), sizes: JSON.stringify(sizes)};
})()"""


# A news page showed 9 rendered ad frames; the largest few are the ones worth naming.
_IFRAMES_LISTED = 5


async def _frame_document_urls(tab: Any) -> dict[str, str]:
    """Frame id to the URL of the document it holds: the tab's own frame tree for same-process
    frames, and the browser's iframe targets for out-of-process ones (a target id is its frame id).
    Two CDP calls: connecting to every frame (refs.all_frames) took ~380 ms on a news page."""
    from nodriver.cdp import page as cdp_page, target as cdp_target
    from .. import refs
    urls: dict[str, str] = {}
    try:
        tree = await asyncio.wait_for(tab.send(cdp_page.get_frame_tree()), 2.0)
        for frame in refs._flatten_frames(tree):
            urls[str(frame.id_)] = str(frame.url or "")
    except Exception:
        pass
    try:
        for info in await asyncio.wait_for(tab.send(cdp_target.get_targets()), 2.0):
            if getattr(info, "type_", "") == "iframe":
                urls.setdefault(str(info.target_id), str(info.url or ""))
    except Exception:
        pass
    return urls


async def _visible_iframes(tab: Any) -> list[dict]:
    """The rendered iframes of the page's own document (non-zero size, not display:none), each with
    the URL of the document it holds now, read from CDP: a frame whose document came by form POST
    has no src, and one whose src redirected shows another URL than its attribute. [] when there
    are none or the page could not be read; the key is left out of the summary then."""
    from .. import refs
    from ..snapshot import _frame_hint
    group = refs.new_object_group()
    try:
        parts = None
        for fresh in (False, True):
            try:
                world = await refs._world_context(tab, str(tab.target.target_id), fresh)
                parts = await refs.evaluate_parts(tab, refs.guard(_VISIBLE_IFRAMES_JS, world), group,
                                                  context_id=world.ctx)
                break
            except Exception:
                continue
        if parts is None:
            return []
        sizes_obj = parts.get("sizes")
        sizes = parse_json(getattr(sizes_obj, "value", None) or "[]", [])
        if not sizes:
            return []
        owners = await refs._backend_ids(tab, parts.get("owners"))
        view_urls = await _frame_document_urls(tab)
        rows = []
        for i, size in enumerate(sizes[:_IFRAMES_LISTED]):
            node = owners[i] if i < len(owners) else None
            fid = str(node.frame_id) if node is not None and getattr(node, "frame_id", None) else None
            url = view_urls.get(fid) if fid else None
            row: dict[str, Any] = {"url": _frame_hint(url, 80) if url else None,
                                   "width": size[0], "height": size[1]}
            if url is None:
                row["note"] = "its document URL could not be read" + (
                    f"; src={_frame_hint(size[2], 80)}" if size[2] else "")
            elif url in _BLANK_URLS:
                row["note"] = "no document yet"
            rows.append(row)
        if len(sizes) > _IFRAMES_LISTED:
            rows.append({"more": len(sizes) - _IFRAMES_LISTED,
                         "note": "more rendered iframes; list_frames lists every frame"})
        return rows
    except Exception:
        return []
    finally:
        await refs.release_group(tab, group)


@mcp.tool()
async def describe_page(
    wait_stable: bool = False,
    max_wait: float = 2.5,
    stable_ms: int = 400,
    ready_text: Optional[str] = None,
    ready_selector: Optional[str] = None,
) -> str:
    """Compact page summary for an agent, in place of accessibility_snapshot: JSON with the page's intent and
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
    """
    try:
        tab = BrowserState.active_tab()
        stability = "skipped"
        readiness = {"checked": bool(ready_text or ready_selector), "met": True}
        if ready_text and ready_selector:
            return err("describe_page: pass only one of ready_text= or ready_selector=")
        deadline = time.monotonic() + max(0.0, max_wait)
        visible_expr = "(el => { const r=el.getBoundingClientRect(), c=getComputedStyle(el); return r.width>0 && r.height>0 && c.display!=='none' && c.visibility!=='hidden' && c.opacity!=='0'; })"
        if ready_text or ready_selector:
            readiness = {"checked": True, "condition": "text" if ready_text else "selector",
                         "value": ready_text or ready_selector, "met": False}
            while time.monotonic() < deadline:
                expression = (
                    "JSON.stringify([...document.querySelectorAll('*')].some(el => " + visible_expr + "(el) && (el.innerText || '').includes(" + json.dumps(ready_text) + ")))"
                    if ready_text else
                    "JSON.stringify(!![...document.querySelectorAll(" + json.dumps(ready_selector) + ")].find(" + visible_expr + "))"
                )
                try:
                    probe = await tab.evaluate(expression, return_by_value=True)
                    value = probe.value if hasattr(probe, "value") and not isinstance(probe, str) else probe
                    if parse_json(str(value), False):
                        readiness["met"] = True
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.05)
            if not readiness["met"]:
                readiness["note"] = f"condition was not met within {max_wait:g}s"
        if wait_stable:
            try:
                stab_raw = await _srv._wait(
                    tab.evaluate(
                        f"{_WAIT_DOM_STABLE_JS}({max(0, int((deadline - time.monotonic()) * 1000))}, {int(stable_ms)})",
                        await_promise=True, return_by_value=True,
                    ),
                    timeout=max(1.0, max(0.0, deadline - time.monotonic()) + 2.0),
                    what="describe_page wait_stable",
                )
                stability_raw = stab_raw.value if hasattr(stab_raw, "value") and not isinstance(stab_raw, str) else stab_raw
                stability_data = parse_json(str(stability_raw), {})
                stability = stability_data.get("status", stability_raw) if isinstance(stability_data, dict) else stability_raw
                stability = str(stability) or "quiet"
            except Exception:
                stability = "wait_failed"
        raw = await _srv._wait(
            tab.evaluate(_DESCRIBE_PAGE_JS, return_by_value=True),
            what="describe_page",
        )
        text = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
        data = parse_json(str(text), {})
        if not isinstance(data, dict):
            return err("describe_page: failed to parse page summary")
        if wait_stable:
            data["stability"] = stability
            data["stability_note"] = (
                "DOM was quiet for the requested window; readiness was not checked"
                if not readiness["checked"] else
                "DOM was quiet for the requested window; readiness condition was met"
                if readiness["met"] else
                "DOM was quiet for the requested window; readiness condition was not met"
            )
        data["readiness"] = readiness
        shown_frames = await _visible_iframes(tab)
        if shown_frames:
            data["iframes"] = shown_frames
        from .. import media_probe
        media = await media_probe.media_findings(tab, stalled=True)
        if media:
            data["media_failed"] = media
            data["media_note"] = " ".join(media_probe.lines(media))
        if not readiness["checked"]:
            data.setdefault("stability_note", "DOM readiness was not checked")
        if not (data.get("headings") or data.get("fields") or data.get("actions")
                or data.get("navigation") or data.get("errors")):
            # A quiet DOM is not a rendered page: a single-page app whose script is still
            # loading is "stable" and empty, and the summary alone reads as a blank site.
            try:
                seen = await _srv._wait(tab.evaluate(
                    "JSON.stringify([document.readyState, "
                    "(document.body ? document.body.innerText.trim().length : 0)])",
                    return_by_value=True), timeout=3, what="describe_page empty check")
                ready, chars = parse_json(str(seen.value if hasattr(seen, "value")
                                              and not isinstance(seen, str) else seen), ["", 0])
            except Exception:
                ready, chars = "", None
            if not chars:
                data["note"] = (
                    "nothing is rendered yet"
                    + (f" (ready_state {ready})" if ready else "")
                    + ": no visible text, headings, fields or actions. A single-page app that "
                    "is still loading looks like this; wait_for(text=...) and call again."
                    if chars == 0 else
                    "no headings, fields or actions were found, and the page text could not be read"
                )
        return ok(json.dumps(data, indent=2, ensure_ascii=False))
    except Exception as e:
        return err(str(e))


# ── smart_fill ─────────────────────────────────────────────────────────────

_SMART_FILL_FIND_JS = """
(label_query) => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
  };
  const labelOf = (el) => {
    if (!el) return '';
    const id = el.id;
    if (id) {
      const lbl = document.querySelector('label[for="' + CSS.escape(id) + '"]');
      if (lbl && lbl.innerText.trim()) return lbl.innerText.trim();
    }
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      if (p.tagName === 'LABEL' && p.innerText.trim()) return p.innerText.trim();
    }
    const al = el.getAttribute && el.getAttribute('aria-label');
    if (al) return al.trim();
    const alb = el.getAttribute && el.getAttribute('aria-labelledby');
    if (alb) {
      const ref = document.getElementById(alb);
      if (ref && ref.innerText) return ref.innerText.trim();
    }
    const ph = el.getAttribute && el.getAttribute('placeholder');
    if (ph) return ph.trim();
    const nm = el.getAttribute && el.getAttribute('name');
    if (nm) return nm.trim();
    return '';
  };
  const norm = (s) => (s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const want = norm(label_query);
  // Score candidates: exact > prefix > substring > token-overlap
  const inputs = [...document.querySelectorAll('input,textarea,select')]
    .filter(el => visible(el) && el.type !== 'hidden' && !el.disabled && !el.readOnly);
  const scored = [];
  const candidates = [];
  for (const el of inputs) {
    const lbl = labelOf(el);
    const lblN = norm(lbl);
    candidates.push(lbl);
    if (!lblN) continue;
    let score = 0;
    if (lblN === want) score = 1000;
    else if (lblN.startsWith(want)) score = 700;
    else if (lblN.includes(want)) score = 500;
    else {
      const tw = want.split(' ').filter(Boolean);
      const lw = lblN.split(' ').filter(Boolean);
      const overlap = tw.filter(t => lw.includes(t)).length;
      if (overlap > 0) score = 100 + overlap * 50;
    }
    if (score > 0) {
      scored.push({score, label: lbl, el, type: el.tagName.toLowerCase(),
        input_type: (el.type || '').toLowerCase()});
    }
  }
  scored.sort((a, b) => b.score - a.score);
  const top = scored[0] || null;
  let best = null;
  if (top) {
    // Measure only the winner, after bringing it on screen: a point outside the
    // viewport would send the mouse click nowhere.
    top.el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
    const rect = top.el.getBoundingClientRect();
    best = {score: top.score, label: top.label, type: top.type, input_type: top.input_type,
      x: Math.round(rect.left + rect.width / 2),
      y: Math.round(rect.top + rect.height / 2)};
  }
  return {json: JSON.stringify({best, candidates: [...new Set(candidates)].filter(Boolean).slice(0, 30)}),
          el: top ? top.el : null};
}
"""


@mcp.tool()
async def smart_fill(fields: dict, submit_label: Optional[str] = None) -> str:
    """Fill form fields by label text (fuzzy match). LLM-friendly alt to
    fill_form which requires DOM refs.

    Args:
        fields: {"Label": "value", ...} — keys match form field labels
            (case-insensitive, fuzzy: exact > prefix > substring > token).
            Labels resolved from <label>, aria-label, placeholder, name.
        submit_label: optional button text to click after filling
            (e.g., "Create", "Sign in"). Fuzzy-matched on action button text.

    Behavior:
        - Each field: locates input → focus → clear → type value
        - Returns per-field result + list of available labels if missing
        - On miss: error includes candidates so the LLM can retry with
          the correct label name.
    """
    try:
        tab = BrowserState.active_tab()
        if not isinstance(fields, dict):
            return err("smart_fill: fields must be a dict {label: value}")
        if not fields:
            return err("smart_fill: no fields given")
        results: list[dict] = []
        for label, value in fields.items():
            if not isinstance(label, str):
                continue
            group = new_object_group()
            parts = await _srv._wait(
                _srv.evaluate_parts(tab, f"({_SMART_FILL_FIND_JS})({json.dumps(label)})", group),
                what=f"smart_fill find '{label}'",
            )
            data = parse_json(parts["json"].value if "json" in parts else "", {})
            best = data.get("best") if isinstance(data, dict) else None
            candidates = data.get("candidates", []) if isinstance(data, dict) else []
            if not best:
                results.append({
                    "label": label, "ok": False,
                    "error": "no field matched",
                    "did_you_mean": candidates[:10],
                })
                await _srv.release_group(tab, group)
                continue
            # Click into the field then type. Using mouse_click + JS fill is
            # more reliable than .focus() across React/Vue components that
            # listen for native events.
            try:
                # Not for a <select>: clicking one opens a native popup that stays open and
                # takes the next click, and its value is set directly below.
                if best.get("type") != "select":
                    await _srv._dispatch_input(tab, tab.mouse_click(int(best["x"]), int(best["y"])))
                    await asyncio.sleep(0.1)
                # Native value setter so React/Vue see the change. Each element type has its
                # own: HTMLInputElement's throws on a <select> or <textarea>.
                setter_js = f"""
                function() {{
                  const wanted = {json.dumps(str(value))};
                  if (this.tagName === 'SELECT') {{
                    const options = [...this.options];
                    const lower = wanted.trim().toLowerCase();
                    const option = options.find(o => o.value === wanted)
                      || options.find(o => o.text.trim().toLowerCase() === lower);
                    if (!option) return this.value;
                    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')
                      .set.call(this, option.value);
                    this.dispatchEvent(new Event('input', {{bubbles: true}}));
                    this.dispatchEvent(new Event('change', {{bubbles: true}}));
                    return this.value === option.value ? wanted : this.value;
                  }}
                  const proto = this.tagName === 'TEXTAREA'
                    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                  // A setter ignores maxlength, which typing cannot exceed.
                  const text = this.maxLength >= 0 ? wanted.slice(0, this.maxLength) : wanted;
                  Object.getOwnPropertyDescriptor(proto, 'value').set.call(this, text);
                  this.dispatchEvent(new Event('input', {{bubbles: true}}));
                  this.dispatchEvent(new Event('change', {{bubbles: true}}));
                  return this.value;
                }}
                """
                remote, exc = await _srv._wait(tab.send(cdp_runtime.call_function_on(
                    setter_js, object_id=parts["el"].object_id, return_by_value=True,
                )), what=f"smart_fill set '{label}'")
                if exc is not None:
                    raise RuntimeError(exc.text or "value setter threw")
                actual = remote.value
                if str(actual) != str(value):
                    kind, _ = await _srv._wait(tab.send(cdp_runtime.call_function_on(
                        "function() { return this.type; }", object_id=parts["el"].object_id,
                        return_by_value=True,
                    )), what=f"smart_fill read '{label}'")
                    secret = kind.value == "password" or is_secret_name(label)
                    reads = f"{len(str(actual))} chars" if secret else repr(str(actual)[:80])
                    results.append({
                        "label": label, "matched": best["label"], "ok": False,
                        "error": f"field reads {reads} after setting it",
                    })
                    continue
                results.append({"label": label, "matched": best["label"], "ok": True})
            except Exception as e:
                results.append({"label": label, "ok": False, "error": str(e)})
            finally:
                await _srv.release_group(tab, group)
        any_failed = any(not r.get("ok") for r in results)
        # Optional submit
        submit_result = None
        if submit_label and any_failed:
            # Submitting a half-filled form is an action the caller did not ask for.
            submit_result = "NOT clicked: a field above failed"
        elif submit_label:
            try:
                # Reuse click_text fuzzy logic
                r = str(await _srv.click_text(submit_label, exact=False))
                submit_result = r[:200]
                any_failed = r.startswith("Error:")
            except Exception as e:
                submit_result = f"submit failed: {e}"
                any_failed = True
        out = {"results": results}
        if submit_result is not None:
            out["submit"] = submit_result
        return (err if any_failed else ok)(json.dumps(out, indent=2, ensure_ascii=False))
    except Exception as e:
        return err(str(e))


# ── assert_* primitives ────────────────────────────────────────────────────


@mcp.tool()
async def assert_text_present(text: str, timeout: float = 5.0) -> str:
    """Verify text appears anywhere on page within timeout.
    Returns ok(found) or err(not found + sample of body text)."""
    try:
        tab = BrowserState.active_tab()
        deadline = asyncio.get_event_loop().time() + max(0.5, timeout)
        last_body = ""
        while asyncio.get_event_loop().time() < deadline:
            raw = await _srv._wait(tab.evaluate(
                f"(() => {{ const t = (document.body && document.body.innerText) || ''; "
                f"return JSON.stringify({{found: t.includes({json.dumps(text)}), sample: t.slice(0, 500)}}); }})()",
                return_by_value=True,
            ), what="assert_text_present")
            txt = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
            data = parse_json(str(txt), {})
            if isinstance(data, dict):
                if data.get("found"):
                    return ok(f"text present: {text!r}")
                last_body = data.get("sample", "")
            await asyncio.sleep(0.4)
        return err(
            f"text not found within {timeout}s: {text!r}\nbody sample: {last_body[:300]}"
        )
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def assert_url_matches(pattern: str, timeout: float = 5.0) -> str:
    """Verify current URL matches regex within timeout.
    Returns ok(current_url) or err(timeout + last_url)."""
    import re as _re
    try:
        tab = BrowserState.active_tab()
        try:
            rx = _re.compile(pattern)
        except _re.error as e:
            return err(f"invalid regex: {e}")
        deadline = asyncio.get_event_loop().time() + max(0.5, timeout)
        last_url = ""
        while asyncio.get_event_loop().time() < deadline:
            last_url = await _srv.get_url(tab)
            if rx.search(last_url):
                return ok(f"url matches {pattern!r}: {last_url}")
            await asyncio.sleep(0.3)
        return err(f"url did not match {pattern!r} within {timeout}s. last: {last_url}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def assert_element_visible(
    selector: Optional[str] = None,
    text: Optional[str] = None,
    timeout: float = 5.0,
) -> str:
    """Verify an element is visible (rendered, non-zero size, not hidden).
    Pass selector OR text — text uses fuzzy contains match.
    Returns ok(rect) or err(timeout)."""
    if not selector and not text:
        return err("pass selector= or text=")
    try:
        tab = BrowserState.active_tab()
        if selector:
            # An invalid selector can never become visible; waiting would misreport it.
            await _srv._eval_checked(tab, f"document.querySelector({json.dumps(selector)}) && 1")
        deadline = asyncio.get_event_loop().time() + max(0.5, timeout)
        last_state = "not found"
        while asyncio.get_event_loop().time() < deadline:
            if selector:
                expr = f"""
                (() => {{
                  const el = document.querySelector({json.dumps(selector)});
                  if (!el) return JSON.stringify({{state: 'not_found'}});
                  const r = el.getBoundingClientRect();
                  const cs = getComputedStyle(el);
                  const visible = r.width > 0 && r.height > 0 &&
                    cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
                  return JSON.stringify({{state: visible ? 'visible' : 'hidden',
                    rect: {{x: Math.round(r.left), y: Math.round(r.top),
                            width: Math.round(r.width), height: Math.round(r.height)}}}});
                }})()
                """
            else:
                expr = f"""
                (() => {{
                  const want = {json.dumps(text)}.toLowerCase();
                  const candidates = [...document.querySelectorAll('button, a, [role=button], h1,h2,h3, span, div, label, p')];
                  for (const el of candidates) {{
                    const t = (el.innerText || '').toLowerCase().trim();
                    if (!t.includes(want)) continue;
                    const r = el.getBoundingClientRect();
                    const cs = getComputedStyle(el);
                    const visible = r.width > 0 && r.height > 0 &&
                      cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
                    if (visible) return JSON.stringify({{state: 'visible', tag: el.tagName.toLowerCase(),
                      rect: {{x: Math.round(r.left), y: Math.round(r.top),
                              width: Math.round(r.width), height: Math.round(r.height)}}}});
                  }}
                  return JSON.stringify({{state: 'not_found'}});
                }})()
                """
            raw = await _srv._wait(tab.evaluate(expr, return_by_value=True),
                              what="assert_element_visible")
            txt = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
            data = parse_json(str(txt), {})
            if isinstance(data, dict):
                last_state = data.get("state", "not found")
                if last_state == "visible":
                    return ok(json.dumps(data, ensure_ascii=False))
            await asyncio.sleep(0.3)
        return err(f"element not visible within {timeout}s (last_state={last_state})")
    except Exception as e:
        return err(str(e))


# ── storage_diff ───────────────────────────────────────────────────────────

# In-memory snapshots keyed by user-supplied name. Lives only for current
# MCP session (not persisted across launches — use storage_state_save for that).
_STORAGE_SNAPSHOTS: dict[Any, dict] = {}


def _snapshot_key(name: str) -> Any:
    """Names are per session: diffing against another session's snapshot would blame the
    action under test for the difference between two browsers. A tuple, because a joined
    string lets the primary session name a snapshot "session-2::x" and reach session-2's.
    """
    key = BrowserState.session_key()
    return name if key == PRIMARY_SESSION else (key, name)


def _forget_session_snapshots(session: str) -> None:
    for name in list(_STORAGE_SNAPSHOTS):
        owned = isinstance(name, str) if session == PRIMARY_SESSION else (
            isinstance(name, tuple) and name[0] == session)
        if owned:
            _STORAGE_SNAPSHOTS.pop(name, None)


SESSION_GONE_HOOKS.append(_forget_session_snapshots)


def _own_snapshot_names() -> list[str]:
    key = BrowserState.session_key()
    if key == PRIMARY_SESSION:
        return [n for n in _STORAGE_SNAPSHOTS if isinstance(n, str)]
    return [n[1] for n in _STORAGE_SNAPSHOTS if isinstance(n, tuple) and n[0] == key]


async def _take_storage_snapshot(tab) -> dict:
    """Capture cookies + localStorage + sessionStorage + url + title.

    Every area records whether it was actually MEASURED. An unreadable area used
    to fall back to its empty default, so a snapshot that failed to read cookies
    was indistinguishable from a page that genuinely had none — and storage_diff
    would then report every real cookie as "removed". Failures are collected in
    `errors` and the area is marked unmeasured instead of being invented.
    """
    snap: dict = {"url": "", "title": "", "cookies": [],
                   "localStorage": {}, "sessionStorage": {},
                   "errors": {}, "measured": {
                       "url": False, "cookies": False,
                       "localStorage": False, "sessionStorage": False,
                   }}
    try:
        snap["url"] = await _srv.get_url(tab, strict=True)
        snap["title"] = await get_title(tab, strict=True)
        snap["measured"]["url"] = True
    except Exception as e:
        snap["errors"]["url"] = f"{type(e).__name__}: {e}"
    try:
        from nodriver.cdp import network as cdp_network
        cookies = await _srv._wait(tab.send(cdp_network.get_cookies()),
                              what="storage_snapshot cookies")
        snap["cookies"] = [{
            "name": getattr(c, "name", ""),
            "value": getattr(c, "value", ""),
            "domain": getattr(c, "domain", ""),
            "path": getattr(c, "path", "/"),
        } for c in (cookies or [])]
        snap["measured"]["cookies"] = True
    except Exception as e:
        snap["errors"]["cookies"] = f"{type(e).__name__}: {e}"
    for area in ("localStorage", "sessionStorage"):
        try:
            raw = await _srv._wait(tab.evaluate(
                f"JSON.stringify(Object.fromEntries(Object.entries({area})))",
                return_by_value=True,
            ), what=f"storage_snapshot {area}")
            value = str(raw.value if hasattr(raw, "value") else raw)
            parsed = parse_json(value, None)
            if not isinstance(parsed, dict):
                # Storage is often blocked outright (file://, sandboxed frames,
                # third-party cookie policy). That is a real answer, not "empty".
                raise ValueError(f"unparseable {area} payload")
            snap[area] = parsed
            snap["measured"][area] = True
        except Exception as e:
            snap["errors"][area] = f"{type(e).__name__}: {e}"
    return snap


@mcp.tool()
async def storage_snapshot(name: str = "default", allow_on_masked_page: bool = False) -> str:
    """Capture cookies + localStorage + sessionStorage + URL into a named slot
    for later diffing. Use BEFORE an action you want to inspect.

    Areas that could not be read are reported as unmeasured rather than empty:
    a snapshot that silently failed to read cookies would make storage_diff
    announce every existing cookie as "removed" by the action under test.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        tab = BrowserState.active_tab()
        snap = await _take_storage_snapshot(tab)
        _STORAGE_SNAPSHOTS[_snapshot_key(name)] = snap
        if len(_STORAGE_SNAPSHOTS) > _srv._STORAGE_SNAPSHOT_LIMIT:
            for stale in list(_STORAGE_SNAPSHOTS)[:-_srv._STORAGE_SNAPSHOT_LIMIT]:
                _STORAGE_SNAPSHOTS.pop(stale, None)

        def _area(label: str, count: int) -> str:
            return f"{count} {label}" if snap["measured"].get(
                "cookies" if label == "cookies" else label) else f"{label} UNMEASURED"

        parts = [
            _area("cookies", len(snap["cookies"])),
            _area("localStorage", len(snap["localStorage"])),
            _area("sessionStorage", len(snap["sessionStorage"])),
        ]
        line = f"snapshot '{name}': {', '.join(parts)} at {snap['url'] or '(url unmeasured)'}"
        if snap["errors"]:
            return ok(line + "\nUNMEASURED areas (values below are NOT zero, they "
                             "are unknown): " + json.dumps(snap["errors"]))
        return ok(line)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def storage_diff(name: str = "default", reveal_values: bool = False, allow_on_masked_page: bool = False) -> str:
    """Compare current state vs an earlier storage_snapshot. Returns JSON
    showing what changed (added/removed/modified per area + url change).

    Diffing across a login is exactly when new values are session tokens, and this
    output lands in the transcript. So values read "*** (N chars)" unless
    reveal_values=True; whether something changed is reported either way.

    Pattern:
      storage_snapshot("before")
      <do an action e.g. click login>
      storage_diff("before")  → returns what the action actually changed

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        if _snapshot_key(name) not in _STORAGE_SNAPSHOTS:
            return err(
                f"no snapshot named {name!r}. Available: "
                f"{_own_snapshot_names() or '(none)'}"
            )
        tab = BrowserState.active_tab()
        before = _STORAGE_SNAPSHOTS[_snapshot_key(name)]
        after = await _take_storage_snapshot(tab)

        def _shown(value: Any, cap: int = 200) -> Any:
            if reveal_values:
                return value[:cap] if isinstance(value, str) else value
            return f"*** ({len(str(value or ''))} chars)"

        def _kvdiff(b: dict, a: dict) -> dict:
            keys_b, keys_a = set(b), set(a)
            return {
                "added": {k: _shown(a[k]) for k in keys_a - keys_b},
                "removed": list(keys_b - keys_a),
                "modified": {k: {"before": _shown(b[k]), "after": _shown(a[k])}
                              for k in keys_b & keys_a if b[k] != a[k]},
            }

        # Cookies — by (name, domain) tuple
        # Path is part of a cookie's identity: SID at /admin and SID at / are two cookies,
        # and keying without it let one overwrite the other, hiding a change.
        b_cookies = {(c["name"], c["domain"], c.get("path", "/")): c["value"]
                     for c in before["cookies"]}
        a_cookies = {(c["name"], c["domain"], c.get("path", "/")): c["value"]
                     for c in after["cookies"]}
        cookie_diff = {
            "added": [{"name": n, "domain": d, "path": p, "value": _shown(a_cookies[(n, d, p)], 60)}
                       for (n, d, p) in set(a_cookies) - set(b_cookies)],
            "removed": [{"name": n, "domain": d, "path": p}
                        for (n, d, p) in set(b_cookies) - set(a_cookies)],
            "modified": [{"name": n, "domain": d, "path": p}
                          for (n, d, p) in set(b_cookies) & set(a_cookies)
                          if b_cookies[(n, d, p)] != a_cookies[(n, d, p)]],
        }

        diff = {
            "url_changed": (before["url"] != after["url"]),
            "url_before": before["url"],
            "url_after": after["url"],
            "title_changed": (before["title"] != after["title"]),
            "cookies": cookie_diff,
            "localStorage": _kvdiff(before["localStorage"], after["localStorage"]),
            "sessionStorage": _kvdiff(before["sessionStorage"], after["sessionStorage"]),
        }
        # An area that could not be read on either side produces a diff that
        # LOOKS decisive and is not: unreadable cookies before + readable after
        # renders every existing cookie as "added" by the action under test.
        # Name those areas so the numbers are not taken at face value.
        unreliable = sorted({
            area
            for side in (before, after)
            for area, was_measured in (side.get("measured") or {}).items()
            if not was_measured
        })
        if unreliable:
            diff["unreliable_areas"] = unreliable
            diff["warning"] = (
                "These areas were NOT measured on at least one side, so their "
                "diff is meaningless — differences shown for them reflect a "
                "failed read, not a change made by the action."
            )
            diff["measurement_errors"] = {
                "before": before.get("errors") or {},
                "after": after.get("errors") or {},
            }
        return ok(json.dumps(diff, indent=2, ensure_ascii=False))
    except Exception as e:
        return err(str(e))


def _export_workflow_var(name: str, value: Any) -> dict:
    """Persist a large collected list as a private managed export artifact."""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._-") or "var"
    filename = f"workflow-{safe}-{int(time.time() * 1000)}.json"
    _srv.ensure_dirs()
    path = confined_output_path(EXPORT_DIR, filename)
    text = json.dumps(value, indent=2, ensure_ascii=False, default=str)
    write_private(path, text)
    return {"file": str(path), "items": len(value), "chars": len(text)}


# ── workflow_run (resumable) ───────────────────────────────────────────────

@mcp.tool()
async def workflow_run(
    steps: list[dict],
    start_at: int | str = 0,
    stop_on_error: bool = True,
    vars: Optional[dict] = None,
    output: Literal["summary", "failures", "full"] = "summary",
    min_gap_ms: int = 0,
    run_id: Optional[str] = None,
) -> str:
    """Run many tool steps in one call, with branching, loops and earlier results.

    A tool step: {"tool": "fill", "args": {...}, "save_as": "x", "label": "...", "continue_on_error": false}
    A step key the engine does not read (on_error, max_rounds, timeout_ms) is refused before anything runs, and
    the refusal names the keys that kind of step takes. continue_on_error: true makes every failure of that step
    a counted, ignored one (ok false, ignored true, the message kept in the entry and in ${last}): a tool that
    fails or is unknown, a ${...} that cannot be read, a bad condition. On a foreach, repeat_until or if it does
    the same for the steps inside it, and the run goes on after the block.

    save_as stores a step's result, parsed as JSON when it is JSON. Any string in args may then reference it
    as ${x}, ${x.field} or ${x[0].name}; a string that is exactly one reference keeps its type. An index may be
    another variable, one level deep: ${rows[${i}].name} (the index must hold a whole number; any other nesting
    is refused with a message). ${last.ok},
    ${last.value} and ${last.text} describe the previous step. A reference to something undefined fails the
    step and lists what is defined.
    To collect across a loop, use `save_as: "name[]"`: each result is appended to a list created on
    first use, parsed as JSON like plain save_as. An existing non-list `name` is a step error.
    Collected lists support `${name}` and `${name[0].field}` references. Vars above 200,000
    characters are reported as large; a successful collection above 1,000,000 characters is written
    whole to a private export file and replaced in vars by its file, item count and character count.

    Loop: {"foreach": "${rows}", "as": "row", "steps": [...]} sets ${row} and ${row_index} for each item.

    Repeat until: {"repeat_until": <condition>, "steps": [...], "max_iterations": 100, "max_seconds": 60,
    "save_as": "loop"}. Runs the steps, then tests the condition (the same dicts `if` takes, on variables the
    steps saved), and stops when it holds, so it runs at least once; "check_first": true tests before the first
    round. The condition reads variables, never code: save a value in the loop (an evaluate step with save_as "n")
    and test it, as in {"repeat_until": {"value": "${n}", "gte": 3}, "steps": [...]}; {"js": ...} is not a
    condition. ${iteration} is the round from 0. Bounds, always on: max_iterations (default 100, at most 1000)
    and max_seconds, the time bound in seconds (default 60, at most 600: a loop of about 2.5 minutes sets
    "max_seconds": 200), tested between rounds, so a round that began is not cut off; a value outside them is
    refused. A press_key step inside a repeat_until sends the key without the page check unless the step names
    verify itself, and its result ends "not verified: inside repeat_until (verify=True checks it)": the check
    cost 100 ms a press on a page that reacts and 1 s on one that does not, too slow to follow a page in real
    time. wait_and_click does the same (its check adds about 90 ms a click). Outside a repeat_until both check as they always did. The entry says rounds, how it stopped (condition met, max_iterations, time limit,
    error, paused) and ms. A bound reached before the condition held is a FAILED step ("the condition was never
    met"; continue_on_error keeps going); an inner step's failure stops it as stop_on_error says. save_as stores
    {rounds, stopped_by, seconds}. It may sit inside foreach, if and another repeat_until, and a foreach inside it.

    Branch: {"if": <condition>, "then": [...], "else": [...]}. Conditions are {"value": "${x}", "<op>": y}
    with op one of equals, not_equals, contains, not_contains, matches (regex), gt, gte, lt, lte, truthy,
    falsy; or {"exists": "${x.y}"}, {"all": [...]}, {"any": [...]}, {"not": {...}}. There is no expression
    language and nothing is evaluated as code on the server.
    contains and not_contains test by the type of "value": an array has an element equal to the wanted value
    (strict, except that a number and its digits as text are one: 1 and "1"; true is not 1), a string has the
    wanted text inside it (a number is looked for as its digits), an object has the wanted key. A number,
    true or null cannot be tested, nor can an array or object be looked for inside a string or object: that
    is an error naming the type, not false. A step that saved JSON (save_as parses it) is an array or object,
    so {"value": "${ids}", "contains": 7} works on a saved list.

    Step limit: a run executes at most 2000 tool steps. Each tool step that runs counts once, so a foreach
    over 100 rows of 3 steps is 300, and every round of a repeat_until counts its steps again (a loop of
    1000 rounds of 3 steps stops during round 667). if, foreach and repeat_until entries themselves do not count.
    At the limit the run stops before the next step, whatever stop_on_error says: stopped_by "step_limit",
    failed_at and resume_with name the step that did not run, vars are whole, and the reply lists
    keys and buttons still held. Nothing is let go for you, as after any other stop (a failure, a pause,
    repeat_until's time limit): key_up and mouse_up do it. Split a longer job into runs and pass vars back.

    Pictures: a screenshot step with output_mode "inline_image" sends its picture back with this reply as an
    image block (the first 4, about 2 MB of base64 in all). The others stay files, and the JSON key
    inline_images lists which were attached and the paths of those that were not.

    Pause: {"tool": "sleep", "args": {"seconds": 3}}, or {"min": 6, "max": 11} for a uniform random pause in
    that range. At most 300 s a step: the whole workflow is one call, and a client gives up on a call after
    its own time limit.

    Example, submitting a form once per row of data taken from the page:
      [{"tool": "evaluate", "args": {"expression": "JSON.stringify(window.rows)"}, "save_as": "rows"},
       {"foreach": "${rows}", "as": "row", "steps": [
         {"tool": "fill", "args": {"selector": "#name", "value": "${row.name}"}},
         {"if": {"value": "${row.active}", "truthy": true}, "then": [
           {"tool": "check", "args": {"selector": "#active"}}]},
         {"tool": "click", "args": {"selector": "#save"}}]}]

    Args:
        steps: the steps above
        start_at: where to begin: a top-level index, or a dotted path from a failure report ("3.2.1" is step
            3, item 2 of its loop, inner step 1). One that does not exist is refused.
        stop_on_error: stop at the first failure (default). If False, keep going and report every result.
        vars: starting variables. Pass the `vars` of a failure report when resuming: nothing is kept between
            calls.
        output: "summary" (default): counts per tool, every failed or ignored step, and the result of each
            step with save_as, each reader (the get_* tools, query_selector_all, extract_*, browser_snapshot,
            describe_page, search_page, detect_content_pattern, evaluate) and the last step; vars only as this run set or changed
            them, and last without its text when its value holds it and no step failed or was ignored.
            A collected step points to name[index] instead of repeating the result. A successful
            summary omits last.value when it repeats the last collected item.
            "failures": counts and failed or ignored steps; a run without a failure also returns `saved`, the
            values its save_as steps wrote (each cut past 2000 characters, 10000 together, and it says so),
            and `last_result`, the last step's result. "full": the steps up to 200 (the rest counted) and every var.
            After a failure every mode keeps the whole vars and what a resume needs.

    min_gap_ms: at least this many ms (0 to 5000) between the end of one tool step and the start of the next,
        the result says how much it waited. Chrome delivers every click, even a few ms apart; a page that
        ignores input while a tile flips or re-renders does not, so a run of clicks on such a page needs a gap,
        and often a pause before the first click too (Human Benchmark's Visual Memory ignores input for about
        100 ms after the tiles turn: a 50 ms gap still lost the first click, a 300 ms wait before it lost none).

    run_id: a name for this run (1 to 40 letters, digits, . - _), else wf- and six hex digits. The result
        carries it as run_id. workflow_status(run_id) shows the run while it goes (the step it is on, steps
        done and failed, the last result), after it ended, and after a client cancelled the call, which
        otherwise leaves no trace of where it stopped; workflow_status(run_id, stop=True) stops it before its
        next step. A cancelled call (MCP notifications/cancelled) ends the step in flight where it awaits,
        stops any press or stroke it was sending, and lets go of nothing held; the client is told only
        "Request cancelled".

    Before the first step runs, every tool step's tool name and argument names are checked (steps inside if,
    foreach and repeat_until too; a step with ${...} in its args by the names it has). One or more refused
    steps end the call with all of them named and "nothing ran", so a typo in step 9 does not cost the
    time-critical steps before it.

    A site's verification page (antibot_tripwire, default pause) stops the run before its next step whatever
    stop_on_error says: status antibot_paused, paused_at, paused_path, antibot (trigger, page, next), whole vars
    and resume_with, which re-runs a navigation that reached the page, else starts at the step after it.

    A tool's text that is a plain number (5, 3.5) is saved as a number; a digit string that would lose
    something as one (a 17 digit id, "007", "1.50") stays the string the tool returned. A number that
    reaches a text parameter through ${name} is passed as its own digits.

    Returns JSON. full: completed (capped at 200 entries, the rest counted), total and vars. summary and
    failures: output names the mode, shown holds the steps kept, not_shown counts the rest, vars_unchanged
    names input vars left out; past the 200 cap they still show failed or ignored steps (the first 100, the
    rest counted in failed_or_ignored_not_shown). A step's result over 500 characters is cut, at a line break
    where one is near, and ends with how much was left out. Each step has ms, how long its tool call took. On failure also failed_at, failed_path,
    failure_context and resume_with. With stop_on_error=False, failed_count counts every failure, also past
    that cap, and failed_paths lists the first 100. Steps the failed step depended on are not re-run on
    resume, so check that any state they left on the page still holds.

    Tools: navigate, reload, go_back/forward, click, click_text, click_role, fill, fill_form, type_text,
    paste_text, press_key, select_option, check, uncheck, hover, scroll, scroll_to, mouse_click_xy,
    mouse_drift, mouse_move, drag_and_drop, mouse_down, mouse_up, mouse_drag_path, mouse_replay, key_down,
    key_up, smart_fill, wait_for*, wait_and_click, screenshot, evaluate, get_text, get_attribute, get_url, get_links,
    get_html, search_page, find_by_image, click_at_image, wait_for_pixel, screenshot_burst, query_selector_all, extract_table, extract_structured, detect_content_pattern,
    browser_snapshot, accessibility_snapshot, form_introspect, inspect_element, scrape_page, list_frames,
    frame_evaluate, describe_page, vision_locate, assert_*, storage_*, cookie_import, storage_state_load,
    and sleep.
    """
    _srv._register_workflow_tools()
    steps = parse_json(steps, None) if isinstance(steps, str) else steps
    if not isinstance(steps, list):
        return err("steps must be a list of dicts")

    pictures = ReplyImages()  # inline screenshots the steps took, attached to the reply
    try:
        progress = _workflow_status.start(run_id, BrowserState.session_key(), len(steps), start_at)
    except ValueError as exc:
        return err(f"workflow_run: {exc}; nothing ran")

    async def dispatch(tool: str, args: dict) -> Any:
        # Each step meets the checks a call from the client meets, Take over included: the
        # person may take the browser between two steps.
        refused = _srv._inner_arguments_error(tool, args) or presence.refusal(tool, BrowserState.browser)
        refused = refused or await _srv._page_mask_gate(tool, args)
        if refused:
            return refused
        registered = _srv.mcp._tool_manager.get_tool(tool)
        if registered is not None:  # a number saved from "1" reaching a text parameter
            args = coerce_to_schema(args, registered.parameters)
        outcome = await _srv._WORKFLOW_TOOLS[tool](**args)
        pictures.offer(outcome)
        return outcome

    async def checkpoint(previous: Optional[str], next_tool: str) -> Optional[str]:
        # Check Take over before the tripwire checkpoint can read the page. The workflow engine
        # validates its allow-list first; this refusal is then recorded as a failed step.
        refused = presence.refusal(next_tool, BrowserState.browser)
        if refused:
            return refused
        return await _srv._tripwire_step(previous, next_tool)

    # The anti-bot tripwire looks between steps: a click may have sent the page to a site's
    # verification page, and the run stops there before its next step, whatever stop_on_error says.
    run = _srv._TRIPWIRE_RUN.set({"tool": "workflow_run"})
    try:
        result = await run_workflow(
            steps, dispatch, lambda name: name in _srv._WORKFLOW_TOOLS,
            start_at=start_at, stop_on_error=stop_on_error, variables=vars, output=output,
            checkpoint=checkpoint, export_vars=_export_workflow_var, min_gap_ms=min_gap_ms,
            progress=progress, args_check=_srv._inner_arguments_error,
            values_check=_srv._inner_values_error,
        )
    except WorkflowError as e:
        return err(str(e))
    finally:
        _srv._TRIPWIRE_RUN.reset(run)
    if pictures.summary():
        result["inline_images"] = pictures.summary()
    result = {"run_id": progress.run_id, **result}  # first, where a reader looks
    text = json.dumps(result, indent=2, ensure_ascii=False, default=str)
    return pictures.wrap(err(text) if "failed_at" in result or "paused_at" in result else ok(text))


def _held_now() -> str:
    """What this session holds down on its active tab right now, for workflow_status: the words, or
    why it is not known. Held input is per tab; a run on another tab shows that tab's state only
    when it is the active one."""
    if not BrowserState.is_up():
        return "not measured: no browser is running"
    try:
        said = held_input.summary(BrowserState.active_tab())
    except Exception as exc:  # a tab that is gone
        return f"not measured: {type(exc).__name__}"
    return said or "nothing held on the active tab"


_RUN_NOTES = {
    "running": "still running. Its steps go on while no client waits for the call; stop=True stops it "
               "before its next step.",
    "cancelled": "the client cancelled the call. The step in flight (cut_off_step) was cut off where it "
                 "waited, so whether it already acted on the page is not known; a press or stroke it was "
                 "sending is stopped and the button let go. Steps before it ran and their effects stay, "
                 "steps after it did not run. Variables were not kept: resume from cut_off_step with your "
                 "own vars (workflow_run(steps=..., start_at=<its path>)). Keys held with key_down are not "
                 "let go (see held).",
    "errored": "the run ended with an error the engine raised, not a step failing; outcome has it.",
}


@mcp.tool()
async def workflow_status(run_id: Optional[str] = None, stop: bool = False) -> str:
    """See a workflow_run that is going, has ended, or was cancelled; optionally stop it.

    Without run_id: this session's runs, the ones still going first (at most 30 are remembered; a
    server restart forgets them), each in short form. With run_id: that run in full. A run reports
    its state (running, finished, failed, paused, stopped, cancelled, errored), seconds elapsed, the
    step it is on (path, tool, label, how long), steps executed, ok, failed and ignored, the last
    step's result line (cut at 200 characters, as the step's own tool returned it), how it ended
    (failed_at, paused_at, resume point), and `held`: the keys and buttons held down on the active
    tab right now.

    A call the client cancelled (MCP notifications/cancelled) ends the step in flight where it waits
    and the client hears only "Request cancelled": this is where to see which step that was
    (cut_off_step), how many steps ran before it and what is still held. That step may have acted
    already; steps after it never ran.

    The run id comes from the workflow_run result, or from the run_id you gave workflow_run. A call you
    moved to the background has no result yet: give run_id up front, or list the runs here.

    stop=True (with run_id) asks a running run to stop before its next tool step. The step in
    flight finishes (a long sleep or wait runs to its end), nothing held is let go, and the run's own
    result then says stopped_by "stop_requested" with the vars and start_at to resume. The reply says
    only that the stop was asked for, never that the run has stopped: ask again for its state.

    Args:
        run_id: the run to show (or stop). Left out, the list.
        stop: ask that run to stop before its next step.
    """
    session = BrowserState.session_key()
    if stop and not run_id:
        return err("workflow_status: stop=True needs run_id; list the runs first (run_id left out)")
    if run_id is not None:
        run = _workflow_status.get(session, str(run_id))
        if run is None:
            known = ", ".join(r.run_id for r in _workflow_status.runs_of(session)) or "none"
            return err(f"workflow_status: no run {run_id!r} in this session (runs known: {known}; a server "
                       f"restart or more than {_workflow_status.MAX_KEPT} newer runs forget older ones)")
        if stop:
            if run.state != "running":
                return err(f"workflow_status: run {run.run_id!r} is not running (state {run.state}); "
                           f"nothing to stop", )
            if run.stop_requested is None:
                run.stop_requested = f"at {time.strftime('%H:%M:%S')}"
            report = run.as_dict()
            report["stop"] = ("asked for, not yet done: the run ends before its next tool step, and its own "
                              "result then says stopped_by stop_requested. Ask again for its state.")
            report["held"] = _held_now()
            return ok(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        report = run.as_dict()
        note = _RUN_NOTES.get(run.state)
        if note:
            report["note"] = note
        report["held"] = _held_now()
        return ok(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    runs = _workflow_status.runs_of(session)
    payload = {"runs": [r.as_dict(detail=False) for r in runs[:10]], "held": _held_now()}
    if len(runs) > 10:
        payload["more_runs_not_listed"] = len(runs) - 10
    if not runs:
        payload["note"] = ("no workflow_run has started in this session since the server started; "
                           "this says nothing of runs of another session or an earlier server")
    return ok(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


# ── detect_and_bypass ──────────────────────────────────────────────────────


@mcp.tool()
async def detect_and_bypass() -> str:
    """One-shot: detect anti-bot wall on current page and apply the best
    bypass we have. Returns JSON with detection + bypass result.

    Bypass routing:
      - Cloudflare Turnstile / interstitial → _auto_verify_cf (DOM + OpenCV)
      - Other walls (DataDome, PerimeterX, Akamai, Imperva, Kasada) →
        return detection + recommended-action list (no auto-bypass since
        those need session reuse / proxies / paid solvers).
      - No wall detected → returns ok with empty bypass.
    """
    try:
        if not BrowserState.is_up():
            return err("browser_launch first")
        tab = BrowserState.active_tab()
        # Reuse detect_anti_bot's classification
        det_str = await _srv.detect_anti_bot()
        det_text = str(det_str)
        # Strip the "ok: " prefix if present
        if det_text.startswith("Error:"):
            return det_text  # propagate
        # Detect specific systems by inspecting the response text — cheaper
        # than re-running the JS probes.
        det_lower = det_text.lower()
        result: dict = {"detection": det_text[:1000], "bypassed": False, "method": None,
                         "next_steps": []}
        if "cloudflare" in det_lower:
            # Try our automated CF Turnstile flow.
            verify = await _srv._auto_verify_cf(tab, max_attempts=2)
            if verify:
                result["method"] = "auto_verify_cf"
                result["details"] = verify.strip()
                # The page decides. Every outcome of _auto_verify_cf, including "no clickable
                # widget found", says auto-verify, and a click attempt is not a solved wall.
                still = await _srv._cf_challenge_state(tab, active=True)
                result["challenge_still_present"] = still  # None: could not be checked
                result["bypassed"] = still is False and "no clickable widget" not in verify
            if not result["bypassed"]:
                result["next_steps"].append(
                    "If still blocked: solve_captcha(kind='turnstile', ...) with CAPSOLVER_KEY, "
                    "or storage_state_load a previously-saved session."
                )
        if "datadome" in det_lower:
            result["next_steps"].append(
                "DataDome: no automated bypass. Use mouse_record→mouse_replay of a real session, "
                "session_warmup, residential proxy, and storage_state reuse."
            )
        # Match only "perimeterx" — detect_anti_bot always labels this vendor
        # "PerimeterX/HUMAN", so the bare "human" token only added DataDome
        # false positives (its message mentions "a real session" → "human"-free,
        # but other detections containing the substring would mis-fire).
        if "perimeterx" in det_lower:
            result["next_steps"].append(
                "PerimeterX/HUMAN: storage_state_load is most reliable. New sessions need "
                "mobile proxy + click(humanize=True)."
            )
        if "akamai" in det_lower:
            result["next_steps"].append(
                "Akamai: requires _abck cookie sensor data — solve_captcha(kind='akamai', ...) "
                "if your provider supports it, or session reuse."
            )
        if "imperva" in det_lower or "kasada" in det_lower:
            result["next_steps"].append(
                "Imperva/Kasada: paid solver via solve_captcha or session reuse."
            )
        if "(no anti-bot system detected)" in det_lower or "none detected" in det_lower:
            return ok(json.dumps(
                # Nothing was bypassed, because nothing was in the way.
                {"detection": "no anti-bot detected", "bypassed": False, "needed": False,
                 "method": "n/a", "next_steps": []},
                indent=2, ensure_ascii=False,
            ))
        return ok(json.dumps(result, indent=2, ensure_ascii=False))
    except Exception as e:
        return err(str(e))


# ══════════════════════════════════════════════════════════════════════════
# 26. NETWORK + AUTH + WAIT — paste, click_and_wait, auth_capture,
#     http_request_with_session, wait_for_request, form_introspect
# ══════════════════════════════════════════════════════════════════════════
#
# Closes gaps surfaced by real-world automation: response body retrieval
# on captured requests, modern-framework paste-event handlers, browser
# session bridge for authenticated API calls, and click outcome
# disambiguation.


# ── paste_text ─────────────────────────────────────────────────────────────


@mcp.tool()
async def paste_text(
    text: str,
    ref: Optional[str] = None,
    selector: Optional[str] = None,
    submit: bool = False,
    html: Optional[str] = None,
    method: str = "auto",
    replace: bool = False,
) -> str:
    """Paste text, or formatted html, into a field or a rich editor.

    html= (or method="paste" / "drop") gives the page a TRUSTED paste or drop (isTrusted true) that
    carries text/html, which is what an editor such as TipTap, ProseMirror, Lexical or Quill reads
    to keep bold, italic, links and fonts. The result says whether the page's event was trusted and
    which formatting tags the editor kept or dropped (the editor's own html is read back and its
    tags compared with the html asked for). An editor that drops a tag is an error naming it.
      method="paste": a real Meta/Ctrl+C with commands copy (a one-shot capturing listener fills the
        clipboard data, the page's own copy handlers never see it), then a real Meta/Ctrl+V with
        commands paste. Headless only: headless Chrome keeps that clipboard inside the process
        (the macOS pasteboard did not change). In a headed or attached browser the clipboard is the
        person's own, so it is refused there.
      method="drop": a real drag and drop (Input.dispatchDragEvent) at the field's centre. No
        clipboard is used, so it is the way in a headed browser. It inserts where it lands.
      method="auto" (default): paste in a headless browser, drop in a headed one, when html is given.
      method="synthetic": the old way below, UNTRUSTED events (isTrusted false); the default for
        plain text without html, since it also sets the value of a framework-controlled input.
    replace=True selects everything in the editor first. With a paste that is the selection the paste
    replaces. A drop cannot replace, so the editor is emptied first with a real select-all and Backspace
    (the way fill empties a rich editor, read back; the clipboard is not used) and then dropped into; if it
    cannot be emptied nothing is dropped. A page that listens only for paste events does not see a drop,
    and the result says so. The key presses reach the page as keydown and keyup of Meta/Ctrl+C and
    Meta/Ctrl+V (and of the select-all and Backspace before a replacing drop).
    In an iframe, pass the frame's own element; the clipboard path was measured in the top page.

    The synthetic path: set field value by simulating a paste event sequence.

    Use when fill / type_text don't register on modern frameworks (SolidJS
    runes, Svelte 5 runes, some Qwik forms) that ONLY listen for paste
    events or beforeinput with inputType:'insertFromPaste'.

    Sequence dispatched (mimics a real Cmd-V):
      1. focus
      2. ClipboardEvent('paste', {clipboardData: 'text/plain': text})
      3. InputEvent('beforeinput', {inputType: 'insertFromPaste', data: text})
      4. native value setter (HTMLInputElement / HTMLTextAreaElement)
      5. InputEvent('input', {inputType: 'insertFromPaste', data: text})
      6. Event('change')

    Args:
        text: value to paste
        ref: element ref from browser_snapshot
        selector: CSS selector
        submit: if True, simulate Enter keypress after paste
        html: formatted content to paste; text is then its plain-text form (may be "" to derive it)
        method: auto, paste, drop or synthetic, as above
        replace: select everything in the editor before a paste
    """
    try:
        tab = BrowserState.active_tab()
        if ref:
            el = await resolve_ref(ref)
        elif selector:
            el = await tab.query_selector(selector)
            if el is None:
                return err("paste failed: element not found")
        else:
            return err("paste_text: pass ref= or selector=")
        mode = (_rich_paste.wanted_mode(method, BrowserState.current_headless)
                if (html is not None or method != "auto") and method != "synthetic" else None)
        if method not in ("auto", "paste", "drop", "synthetic"):
            return err(f"paste_text: method must be auto, paste, drop or synthetic, not {method!r}")
        if html is not None and method == "synthetic":
            return err("paste_text: the synthetic path cannot carry html as a trusted paste; "
                       "use method=auto, paste or drop")
        if mode:
            return await _trusted_paste(tab, el, text, html or "", mode, replace, submit)

        # Single-shot JS that does the full event dance — keeps timing tight.
        result_raw = await _srv._wait(el.apply(
            f"""
            function() {{
              const el = this;
              const text = {json.dumps(text)};
              const noText = ['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image', 'color', 'range'];
              const editable = el.isContentEditable;
              const isField = el.tagName === 'TEXTAREA'
                || (el.tagName === 'INPUT' && !noText.includes(el.type));
              if (!isField && !editable) return JSON.stringify({{ok: false,
                error: '<' + el.tagName.toLowerCase() + '> does not take text'}});
              if (el.disabled) return JSON.stringify({{ok: false, error: 'the field is disabled'}});
              if (el.readOnly) return JSON.stringify({{ok: false, error: 'the field is read-only'}});
              try {{ el.focus(); }} catch (e) {{}}
              // 1. Paste event with DataTransfer
              try {{
                const dt = new DataTransfer();
                dt.setData('text/plain', text);
                const pasteEv = new ClipboardEvent('paste', {{
                  clipboardData: dt, bubbles: true, cancelable: true,
                }});
                el.dispatchEvent(pasteEv);
              }} catch (e) {{}}
              // 2. beforeinput
              try {{
                const beforeEv = new InputEvent('beforeinput', {{
                  inputType: 'insertFromPaste', data: text,
                  bubbles: true, cancelable: true,
                }});
                el.dispatchEvent(beforeEv);
              }} catch (e) {{}}
              // 3. Native value setter so React/Vue/Solid see the change
              if (editable) {{
                // A contenteditable has no value to set: the text goes in at the selection.
                const range = document.createRange();
                range.selectNodeContents(el);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                if (!document.execCommand('insertText', false, text)) el.textContent = text;
              }} else try {{
                const proto = el.tagName === 'TEXTAREA'
                  ? HTMLTextAreaElement.prototype
                  : HTMLInputElement.prototype;
                const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
                setter.call(el, text);
              }} catch (e) {{ el.value = text; }}
              // 4. input event
              try {{
                el.dispatchEvent(new InputEvent('input', {{
                  inputType: 'insertFromPaste', data: text, bubbles: true,
                }}));
              }} catch (e) {{
                el.dispatchEvent(new Event('input', {{bubbles: true}}));
              }}
              // 5. change event for blur-validators
              el.dispatchEvent(new Event('change', {{bubbles: true}}));
              const landed = editable ? el.textContent : el.value;
              const unify = (v) => v.split('\\r\\n').join('\\n').split('\\r').join('\\n');
              if (unify(landed) !== unify(text)) {{
                return JSON.stringify({{ok: false, error: 'the field reads ' + landed.length
                  + ' chars after the paste, not the ' + text.length + ' sent (mask, maxlength or framework state)'}});
              }}
              return JSON.stringify({{ok: true, value:
                el.type === 'password' ? `(password, ${{landed.length}} chars)` : landed}});
            }}
            """,
        ), what="paste_text")
        if isinstance(result_raw, cdp_runtime.ExceptionDetails):
            return err(f"paste failed: {_srv._js_exception_text(result_raw)}")
        result_text = result_raw.value if hasattr(result_raw, "value") and not isinstance(result_raw, str) else result_raw
        data = parse_json(str(result_text), {})
        if not isinstance(data, dict) or not data.get("ok"):
            return err(f"paste failed: {data.get('error') if isinstance(data, dict) else result_text}")
        if submit:
            try:
                await _srv._dispatch_input(tab, _srv._dispatch_key(tab, key_event_params("Enter")))
            except Exception:
                with contextlib.suppress(Exception):
                    await el.apply("function() { this.form?.requestSubmit?.(); }")
        return ok(f"pasted {len(text)} chars; field value={str(data.get('value', ''))[:80]} "
                  f"(synthetic paste events, isTrusted false: a page that checks it, or an editor that "
                  f"reads the clipboard data, may ignore them; pass html= or method=paste for a trusted paste)")
    except Exception as e:
        return err(str(e))


async def _trusted_paste(tab, el, text: str, html: str, mode: str, replace: bool, submit: bool) -> str:
    """paste_text(html=...): a trusted paste or drop, then a read-back of what the editor kept."""
    from nodriver.cdp import input_ as cdp_input

    if mode == "paste" and not BrowserState.current_headless:
        return err("paste_text: a trusted paste goes through the clipboard, and in a headed or attached "
                   "browser that is the person's own system clipboard, so it was not used and nothing was "
                   "pasted. Use method=drop (no clipboard), or a headless browser.")
    if not html and not text:
        return err("paste_text: nothing to paste (text and html are empty)")
    emptied = ""
    if mode == "drop" and replace:
        # A drop inserts where it lands and cannot replace, so the editor is emptied first the way fill
        # empties one: a real select-all and Backspace (the editor's own model drops the text), read back.
        # The system clipboard is not used. What the drop then does is judged against the empty editor.
        try:
            left = await _srv._clear_editor(el)
        except Exception as exc:
            return err(f"paste_text: replace=True could not empty the editor before the drop "
                       f"({_srv._exc_text(exc)}). Nothing was dropped; the editor may be partly emptied.")
        if left is not None:
            return err(f"paste_text: replace=True could not empty the editor before the drop: after select-all "
                       f"and Backspace it still holds {left[:80]!r}. Nothing was dropped, and the editor "
                       f"was not emptied completely.")
        emptied = ("; replace=True emptied the editor first with a real select-all and Backspace, "
                   "which the page saw as key presses")
        replace = False
    armed = parse_json(str(await _srv._wait(el.apply(_rich_paste.arm_script(html, text, mode, replace)),
                                            what="paste_text")), None)
    if not isinstance(armed, dict):
        return err("paste_text: the target could not be read (is it a text field or an editable element?)"
                   + (" The editor had already been emptied (replace=True)." if emptied else ""))
    is_field = bool(armed.get("field"))
    plain = str(armed.get("plain", ""))
    mod = 4 if sys.platform == "darwin" else 2

    async def keys(letter: str, vk: int, command: str) -> None:
        fields = dict(modifiers=mod, key=letter, code=f"Key{letter.upper()}", windows_virtual_key_code=vk)
        await tab.send(cdp_input.dispatch_key_event(type_="rawKeyDown", commands=[command], **fields))
        await tab.send(cdp_input.dispatch_key_event(type_="keyUp", **fields))

    async def drop() -> None:
        if not armed.get("inView"):
            raise RuntimeError("the target has no size on screen")
        items = [cdp_input.DragDataItem(mime_type="text/plain", data=plain)]
        if html:
            items.insert(0, cdp_input.DragDataItem(mime_type="text/html", data=html))
        data = cdp_input.DragData(items=items, drag_operations_mask=1)
        x, y = float(armed["x"]), float(armed["y"])
        for kind in ("dragEnter", "dragOver", "drop"):
            await tab.send(cdp_input.dispatch_drag_event(kind, x, y, data))

    async def press() -> None:
        if mode == "paste":
            await keys("c", 67, "copy")
            await keys("v", 86, "paste")
        else:
            await drop()

    read: dict = {}
    try:
        await _srv._dispatch_input(tab, press())
        for _ in range(8):
            await asyncio.sleep(0.15)
            read = parse_json(str(await _srv._wait(el.apply(_rich_paste.READ_JS), what="paste_text")), {}) or {}
            if landed_now := _rich_paste.landed(plain, armed.get("beforeText", ""), read.get("text", ""), replace):
                break
    finally:
        with contextlib.suppress(Exception):
            await _srv._wait(el.apply(_rich_paste.DISARM_JS), what="paste_text")
    event = read.get("paste") if mode == "paste" else read.get("drop")
    gone = " The editor had already been emptied (replace=True)." if emptied else ""
    if not event:
        return err(f"paste_text: no {'paste' if mode == 'paste' else 'drop'} event reached the page, so nothing "
                   f"was pasted (the target may not have held the focus).{gone}")
    if not event.get("trusted"):
        return err(f"paste_text: the page's {mode} event was not trusted; the result cannot be relied on.{gone}")
    if not landed_now:
        return err(f"paste_text: the {mode} reached the page (trusted) but the editor does not hold the text "
                   f"afterwards (it reads {len(str(read.get('text', '')))} chars). The editor may have "
                   f"refused the content, or it is not editable.{gone}")
    kept, lost = _rich_paste.compare_tags(armed.get("asked", {}), armed.get("before", {}),
                                          read.get("counts", {}), replace)
    sentence = _rich_paste.describe(mode, read, kept, lost, is_field)
    if lost and not is_field:
        return err(f"paste_text: the text landed but the formatting did not: {sentence}{emptied}")
    if submit:
        with contextlib.suppress(Exception):
            await _srv._dispatch_input(tab, _srv._dispatch_key(tab, key_event_params("Enter")))
    drop_only = ("; a page that listens only for paste events does not see a drop" if mode == "drop" else "")
    return ok(f"pasted {len(plain)} chars as {sentence}{emptied}{drop_only}")


# ── auth_capture ───────────────────────────────────────────────────────────


@mcp.tool()
async def auth_capture(
    filter_url_pattern: str,
    count: int = 1,
    timeout: float = 10.0,
    include_response_headers: bool = False,
    reveal_values: Union[bool, Literal["body"]] = False,
    allow_on_masked_page: bool = False,
) -> str:
    """Watch for the next N requests whose URL contains a pattern and return their headers (Authorization,
    X-CSRF-*, etc.): for SPAs that hold bearer tokens in JS memory, never in localStorage. Values are hidden
    unless reveal_values=True (tool output lands in the transcript). After network_start,
    http_request_with_session reuses a token seen on the same origin without showing it.

    Args:
        filter_url_pattern: case-sensitive URL substring, e.g. "/api/" or "graphql" (for regex, network_get)
        count: stop capturing after this many matches (default 1)
        timeout: max seconds to wait (default 10)
        include_response_headers: also wait for and return response headers
        reveal_values: return credential values as they are. "body" shows request body values under a
            secret-named parent and keeps headers, URL secrets and body values whose own key is secret-named
            hidden; the reply is then {reveal_values, note, entries}.

    Returns JSON array of {url, method, request_headers, request_body, [response_headers, status]}.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        reveal = reveal_mode(reveal_values)
    except ValueError as exc:
        return err(f"auth_capture: {exc}; nothing was captured")
    try:
        tab = BrowserState.active_tab()
        from nodriver.cdp import network as cdp_network
        try:
            await tab.send(cdp_network.enable())
        except Exception:
            pass
        captured: list[dict] = []
        pending_response: dict[str, dict] = {}
        done = asyncio.Event()
        active = {"flag": True}

        async def on_req(event):
            if not active["flag"]:
                return
            try:
                req = event.request
                url = getattr(req, "url", "")
                if filter_url_pattern not in url:
                    return
                rid = str(event.request_id)
                entry = {
                    "url": url,
                    "method": getattr(req, "method", ""),
                    "request_headers": dict(getattr(req, "headers", None) or {}),
                    "request_body": getattr(req, "post_data", None),
                }
                if include_response_headers:
                    pending_response[rid] = entry
                else:
                    captured.append(entry)
                    if len(captured) >= count:
                        active["flag"] = False
                        done.set()
            except Exception:
                pass

        async def on_res(event):
            if not active["flag"]:
                return
            try:
                rid = str(event.request_id)
                if rid not in pending_response:
                    return
                entry = pending_response.pop(rid)
                resp = event.response
                entry["status"] = getattr(resp, "status", None)
                entry["response_headers"] = dict(getattr(resp, "headers", None) or {})
                captured.append(entry)
                if len(captured) >= count:
                    active["flag"] = False
                    done.set()
            except Exception:
                pass

        tab.add_handler(cdp_network.RequestWillBeSent, on_req)
        if include_response_headers:
            tab.add_handler(cdp_network.ResponseReceived, on_res)
        try:
            await asyncio.wait_for(done.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            active["flag"] = False
            # Unregister our own closures (filter the list; nodriver's
            # remove_handler would drop the whole event's handlers).
            for _evt, _fn in ((cdp_network.RequestWillBeSent, on_req),
                              (cdp_network.ResponseReceived, on_res)):
                try:
                    tab.handlers[_evt].remove(_fn)
                except (KeyError, ValueError):
                    pass
        if not captured:
            return err(
                f"auth_capture: no requests matched {filter_url_pattern!r} within {timeout}s"
            )
        if reveal != "all":
            captured = [mask_request_entry(c, body_mode=reveal == "body") for c in captured]
        return ok(_srv._bounded_entries(captured, _srv._BODY_MODE_EXTRA if reveal == "body" else None))
    except Exception as e:
        return err(str(e))


# ── http_request_with_session ──────────────────────────────────────────────


def _latest_auth_header_for(url: str) -> Optional[str]:
    """Pick the most recent Authorization header from network_index for requests to the
    target's exact origin. Used by http_request_with_session as a fallback when the
    caller doesn't pass headers explicitly.

    Origin, not host: a token seen on https://x must not travel to http://x:8080 in
    plaintext, or to another service on that host."""
    try:
        from urllib.parse import urlparse

        def _origin(address: str) -> tuple:
            parts = urlparse(address)
            port = parts.port or {"https": 443, "http": 80}.get(parts.scheme)
            return parts.scheme, parts.hostname or "", port

        target = _origin(url)
        if not target[1]:
            return None
        # Iterate in insertion order — index is dict keyed by request_id and
        # Python dicts preserve insertion order, so the last matching entry
        # is the freshest.
        latest = None
        for entry in BrowserState.network_index.values():
            if _origin(entry.get("url", "")) != target:
                continue
            headers = entry.get("request_headers") or {}
            for k, v in headers.items():
                if k.lower() == "authorization" and v:
                    latest = str(v)
                    break
        return latest
    except Exception:
        return None


@mcp.tool()
async def http_request_with_session(
    url: str,
    method: str = "GET",
    json_body: Optional[dict] = None,
    data: Optional[str] = None,
    extra_headers: Optional[dict] = None,
    auth_header: Optional[str] = None,
    impersonate: str = "chrome",
    return_mode: str = "auto",
    timeout: float = 30.0,
    wait_timeout: Optional[float] = None,
    connect_timeout: Optional[float] = None,
    reveal_values: bool = False,
    allow_on_masked_page: bool = False,
) -> str:
    """Authenticated HTTP request on the BROWSER's session: cookies from the active tab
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
    """
    headers = dict(extra_headers or {})
    if auth_header:
        headers.setdefault("Authorization", auth_header)
    elif not any(k.lower() == "authorization" for k in headers):
        # Case-fold BOTH sides. Comparing "Authorization" against a lowercased
        # key set never matched, so a caller who passed their own Authorization
        # in extra_headers had it silently overwritten by the sniffed token.
        candidate = _latest_auth_header_for(url)
        if candidate:
            headers["Authorization"] = candidate
    if not headers and not BrowserState.network_index:
        # Soft warning — still useful for cookie-only auth
        pass
    return await _srv.http_request(
        url=url, method=method, impersonate=impersonate,
        use_browser_cookies=True, headers=headers,
        data=data, json_body=json_body, timeout=timeout,
        return_mode=return_mode, wait_timeout=wait_timeout,
        connect_timeout=connect_timeout, reveal_values=reveal_values,
    )


# ── wait_for_request ───────────────────────────────────────────────────────


# How far back click_and_wait reads the page's own requests (resource timing) before a click.
_REQUEST_HISTORY_MS = 5000
# A page younger than this has not shown what it requests on its own: navigate, then an
# immediate click took the page's first heartbeat, 42 ms after the click, for the click's.
# A page 3 s old has already shown a poll of 100 ms or 1 s; a slower one stays the documented
# limit, as it is on an older page.
_YOUNG_PAGE_MS = 2000


async def _arm_request_watch(
    tab: Any, url_pattern: str, method: Optional[str], require_response: bool,
    auto: bool = False,
) -> dict:
    """Subscribe for a matching request NOW. Returns {match, pending, done, disarm}.

    Separate from the waiting so click_and_wait can subscribe before it clicks: a fast API
    call completes before anything subscribed afterwards can see it. Every matching request
    is tracked, because the first one to get a response is the answer, and it need not be
    the last one to have started. Raises when Network cannot be enabled, since no event
    would ever arrive and the wait would read as "nothing matched".
    """
    from nodriver.cdp import network as cdp_network

    await tab.send(cdp_network.enable())
    match: dict = {}
    pending: dict[str, dict] = {}
    weak: list[dict] = []
    pre_paths: dict[str, float] = {}
    click_at = {"value": None}
    armed_at = time.monotonic()
    preflight = {"measured": True, "reason": None}
    done = asyncio.Event()
    excluded = {"Image", "Ping", "Beacon", "Font", "Stylesheet", "Media", "WebSocket", "Manifest"}

    def resource_type(event: Any) -> str:
        raw = getattr(event, "type_", None) or getattr(event, "resource_type", None) or ""
        return str(getattr(raw, "value", raw))

    def entry(event: Any) -> dict:
        req = event.request
        url = getattr(req, "url", "")
        method_name = getattr(req, "method", "") or "GET"
        now = time.monotonic()
        path = url.split("?", 1)[0].split("#", 1)[0]
        kind = resource_type(event)
        item = {"request_id": str(event.request_id), "url": url, "method": method_name,
                "resource_type": kind, "path": path, "started_at": now,
                "ms_after_click": (round((now - click_at["value"]) * 1000) if click_at["value"] else None),
                "request_headers": dict(getattr(req, "headers", None) or {}),
                "request_body": getattr(req, "post_data", None)}
        if click_at["value"] is None:
            pre_paths[path] = now
        return item

    def auto_strength(item: dict) -> Optional[str]:
        if item["resource_type"] in excluded:
            return "excluded resource type"
        if click_at["value"] is None:
            return "before click"
        if pre_paths.get(item["path"], -1) >= click_at["value"] - 1.5:
            return "same URL path was requested before click"
        method_name = str(item["method"]).upper()
        # Chrome can report a fetch's resource type as Other on the first event;
        # the non-GET method is still strong evidence after excluded types above.
        if item["resource_type"] != "Document" and method_name == "GET":
            return "GET fetch/XHR requires a meaningful DOM change"
        # Only a request that would count needs the page's history to tell it from the page's own.
        if not preflight["measured"]:
            return "pre-click request history not measured: " + str(preflight["reason"])
        return None

    async def on_req(event):
        if done.is_set():
            return
        try:
            req = event.request
            url = getattr(req, "url", "")
            if url_pattern not in ("", ".") and url_pattern not in url:
                return
            if method and getattr(req, "method", "").upper() != method.upper():
                return
            item = entry(event)
            rid = item["request_id"]
            reason = auto_strength(item) if auto else None
            if auto and click_at["value"] is None:
                pre_paths[item["path"]] = item["started_at"]
                item["ms_after_click"] = None
                return
            if auto and item["path"] in pre_paths:
                weak.append({"url": item["url"], "method": item["method"],
                             "resource_type": item["resource_type"], "ms_after_click": item["ms_after_click"],
                             "why": "same URL path was requested before click"})
                return
            if auto and reason:
                weak.append({"url": item["url"], "method": item["method"],
                             "resource_type": item["resource_type"], "ms_after_click": item["ms_after_click"],
                             "why": reason})
                return
            pending[rid] = item
            if not require_response or (auto and not reason and str(item.get("method", "")).upper() != "GET"):
                match.update(item)
                done.set()
        except Exception:
            pass

    async def on_res(event):
        if done.is_set():
            return
        try:
            rid = str(event.request_id)
            if rid not in pending:
                return
            resp = event.response
            match.update(pending[rid])
            match["status"] = getattr(resp, "status", None)
            if auto and auto_strength(match):
                weak.append({k: match.get(k) for k in ("url", "method", "resource_type", "ms_after_click")}
                            | {"why": auto_strength(match)})
                return
            match["response_headers"] = dict(getattr(resp, "headers", None) or {})
            match["mime"] = getattr(resp, "mime_type", None)
            done.set()
        except Exception:
            pass

    handlers = [(cdp_network.RequestWillBeSent, on_req)]
    if require_response:
        handlers.append((cdp_network.ResponseReceived, on_res))
    _srv._add_all_handlers(tab, handlers)
    if auto:
        try:
            raw = await tab.evaluate("JSON.stringify((() => { const b=performance.getEntriesByType('resource'); return {n:b.length, max: b.length >= 250, age: performance.now(), rows:b.slice(-250).map(e => ({name:e.name, type:e.initiatorType, start:e.startTime})).filter(e => e.start >= performance.now()-" + str(_REQUEST_HISTORY_MS) + ")}; })())", return_by_value=True)
            data = parse_json(str(raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw), {})
            if data.get("max"):
                preflight.update(measured=False, reason="resource timing buffer is full")
            else:
                for row in data.get("rows", []):
                    pre_paths[str(row.get("name", "")).split("?", 1)[0].split("#", 1)[0]] = time.monotonic()
                age = data.get("age")
                # A page that loaded just now has had no time to show what it requests on its
                # own: a click right after navigate took the page's first poll for its effect.
                if isinstance(age, (int, float)) and age < _YOUNG_PAGE_MS:
                    preflight.update(measured=False, reason=(
                        f"the page loaded {int(age)} ms before the click, too soon to show what it "
                        f"requests on its own ({_YOUNG_PAGE_MS // 1000} s are needed)"))
        except Exception as exc:
            preflight.update(measured=False, reason=f"resource timing unavailable: {type(exc).__name__}")
    return {"match": match, "pending": pending, "weak": weak, "click_at": click_at, "pre_paths": pre_paths,
            "preflight": preflight,
            "armed_at": armed_at, "done": done,
            "disarm": lambda: _srv._drop_handlers(tab, handlers)}


async def _await_request_watch(
    watch: dict, url_pattern: str, method: Optional[str], timeout: float,
    reveal_values: Union[bool, str] = False,
) -> str:
    reveal = reveal_mode(reveal_values)
    try:
        await asyncio.wait_for(watch["done"].wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pending = watch["pending"]
        what = (f"{len(pending)} request(s) matched {url_pattern!r} but none got a response"
                if pending else f"no request matched {url_pattern!r}")
        return err(what + (f" method={method}" if method else "") + f" within {timeout}s")
    match = (watch["match"] if reveal == "all"
             else mask_request_entry(watch["match"], body_mode=reveal == "body"))
    if reveal == "body":
        match = {"reveal_values": "body", "reveal_note": BODY_REVEAL_NOTE, **match}
    return ok(json.dumps(match, indent=2, default=str))


@mcp.tool()
async def wait_for_request(
    url_pattern: str,
    method: Optional[str] = None,
    timeout: float = 15.0,
    require_response: bool = True,
    reveal_values: Union[bool, Literal["body"]] = False,
    allow_on_masked_page: bool = False,
) -> str:
    """Block until a network request matching url_pattern is observed.
    Replaces the setTimeout(2000)+poll anti-pattern.

    Args:
        url_pattern: substring match
        method: optional HTTP verb filter (GET/POST/...)
        timeout: max seconds to wait
        require_response: also wait for the response phase (default True)
        reveal_values: return credential headers and fields as they are, not "*** (N chars)".
            "body" shows request body values under a secret-named parent and keeps headers,
            URL secrets and body values whose own key is secret-named hidden.

    Returns JSON of the matching entry (url/method/status/request_headers/
    response_headers).

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        reveal_mode(reveal_values)
    except ValueError as exc:
        return err(f"wait_for_request: {exc}; nothing was waited for")
    try:
        tab = BrowserState.active_tab()
        watch = await _arm_request_watch(tab, url_pattern, method, require_response)
        try:
            return await _await_request_watch(watch, url_pattern, method, timeout, reveal_values)
        finally:
            watch["disarm"]()
    except Exception as e:
        return err(str(e))


# ── click_and_wait ─────────────────────────────────────────────────────────


def _uncounted_requests(watch: Optional[dict]) -> tuple[list[dict], list[str]]:
    """The requests after the click that auto mode did not count, one entry per method and URL
    path, and the "METHOD path" of those the page had also requested before the click."""
    if not watch:
        return [], []
    seen: dict[tuple[str, str], dict] = {}
    for item in watch.get("weak", []) or []:
        if item.get("ms_after_click") is None:
            continue
        path = str(item.get("url", "")).split("?", 1)[0].split("#", 1)[0]
        key = (str(item.get("method", "")).upper(), path)
        entry = seen.get(key)
        if entry is None:
            seen[key] = entry = {"method": key[0], "url": mask_url(path), "why": item.get("why"), "count": 0}
        entry["count"] += 1
    rows = list(seen.values())[:8]
    # Not told apart from the page's own: a path it requested before the click, or any request
    # when its request history could not be read.
    polled = [f"{r['method']} {r['url']}" for r in rows
              if any(k in str(r.get("why")) for k in ("requested before click", "history not measured"))]
    return rows, polled


# ── child frames that appear after a click ─────────────────────────────────

_BLANK_URLS = ("", "about:blank", "about:srcdoc")


async def _frame_view(tab: Any, timeout: float = 2.0) -> Optional[dict[str, dict]]:
    """Every reachable child frame of the tab, out-of-process ones included, as {frame id: {url,
    depth, out_of_process}}. None means not measured (the walk failed or ran out of time): an
    empty dict is a measured page with no child frames, and the two must not be confused.
    Reuses refs.all_frames, since Page.getFrameTree alone stops at a process boundary."""
    from .. import refs
    try:
        found = await asyncio.wait_for(refs.all_frames(tab), timeout=max(0.2, timeout))
    except Exception:
        return None
    view: dict[str, dict] = {}
    for rec in found:
        frame = rec.get("frame")
        if frame is None or rec.get("depth", 0) == 0:
            continue
        view[str(frame.id_)] = {"url": str(frame.url or ""), "depth": rec["depth"],
                                "out_of_process": rec["conn"] is not tab}
    return view


def _appeared_frames(before: dict[str, dict], now: dict[str, dict]) -> list[dict]:
    """Frames in `now` that were not in `before` with a document, or that were there blank and
    have a document now. A frame that is still about:blank has not arrived yet."""
    rows = []
    for fid, info in now.items():
        if info["url"] in _BLANK_URLS:
            continue
        was = before.get(fid)
        if was is not None and was["url"] not in _BLANK_URLS:
            continue
        rows.append({"url": short_url(info["url"]), "frame_id": fid, "depth": info["depth"],
                     "out_of_process": info["out_of_process"],
                     "was": "a blank frame that got a document" if was is not None else "new frame"})
    return rows


async def _wait_for_new_frame(tab: Any, before: dict[str, dict], click_at: float,
                              deadline: float) -> tuple[list[dict], int]:
    """Poll until a child frame with a document has appeared since `before`, or the deadline.
    Returns (frames, looks): looks counts the walks that measured, 0 meaning nothing was measured."""
    looks = 0
    while True:
        remaining = deadline - time.monotonic()
        view = await _frame_view(tab, timeout=min(2.0, max(0.3, remaining)))
        if view is not None:
            looks += 1
            rows = _appeared_frames(before, view)
            if rows:
                ms = round((time.monotonic() - click_at) * 1000)
                return [{**r, "ms_after_click": ms} for r in rows], looks
        if time.monotonic() >= deadline:
            return [], looks
        await asyncio.sleep(0.1)



async def _auto_race(tab: Any, observed: dict, request_watch: Optional[dict], dom_watch: Any,
                     inflight: Optional[dict], url_before: str, deadline: float,
                     expect_request_pattern: Optional[str]) -> dict:
    """expect="auto": watch the request, the URL and the DOM at once, until one shows an effect.

    Waiting for a request first made every click whose only effect was a DOM change or a
    navigation take the whole timeout (8 s for a spinner seen after 92 ms, measured). When two
    are there at the same look, a request is named before a navigation and a navigation before
    a DOM change, as before. Network idle is not an effect here: the page's own polling counts
    as traffic too.
    """
    dom_result: Any = None
    while True:
        if request_watch is not None and request_watch["done"].is_set():
            res = await _await_request_watch(request_watch, expect_request_pattern or "", None, 1.0)
            if not str(res).startswith("Error:"):
                return {"what": "request", "evidence": str(res)[:300],
                        "pre_paths": [mask_url(u) for u in list(request_watch.get("pre_paths", {}))[:10]],
                        "preflight": request_watch.get("preflight")}
        try:
            url_now = await _srv.get_url(tab)
        except Exception as exc:
            observed["error"] = str(exc)
            url_now = ""
        # Blank means the read failed mid-navigation, not a new URL.
        if url_now and url_now != url_before:
            return {"what": "navigation", "evidence": {"from": url_before, "to": url_now}}
        if dom_watch is not None and dom_watch.done() and dom_result is None:
            try:
                raw_change = dom_watch.result()
                dom_result = parse_json(raw_change.value if hasattr(raw_change, "value") else raw_change, {}) or {}
            except Exception as exc:  # a navigation ends the page the observer ran in
                dom_result = {"changed": False, "error": str(exc)[:200]}
            if isinstance(dom_result, dict) and dom_result.get("changed"):
                return {"what": "dom_change", "evidence": dom_result}
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.1)
    if request_watch is not None:
        observed["request"] = {"weak_or_excluded": request_watch.get("weak", [])}
    else:
        observed.setdefault("request", "not measured")
    if dom_watch is None:
        observed["dom_change"] = "not measured: page evaluator unavailable"
    else:
        if dom_result is None:
            try:
                raw_change = await asyncio.wait_for(asyncio.shield(dom_watch), timeout=1.0)
                dom_result = parse_json(raw_change.value if hasattr(raw_change, "value") else raw_change, {})
            except Exception:
                dom_result = None
        observed["dom_change"] = dom_result or "no DOM mutation observed"
    if inflight is None:
        observed["network_idle"] = "not measured: Network could not be enabled"
    else:
        observed["network_idle"] = (
            f"no positive request signal ({inflight.get('seen', 0)} request(s) since click)"
            if not inflight.get("inflight") else
            f"never idle: {len(inflight['inflight'])} request(s) still in flight")
    return observed


@mcp.tool()
async def click_and_wait(
    ref: Optional[str] = None,
    selector: Optional[str] = None,
    text: Optional[str] = None,
    expect: str = "auto",
    expect_url_pattern: Optional[str] = None,
    expect_text: Optional[str] = None,
    expect_selector: Optional[str] = None,
    expect_request_pattern: Optional[str] = None,
    timeout: float = 8.0,
) -> str:
    """Click, then wait for the side-effect to land, telling a successful action from a silent failure (e.g.
    an invalid form, where click() returns success but submit never happened).

    Args:
        ref / selector / text: element to click (passed to the click tools; text uses click_text fuzzy match)
        expect: what to wait for after the click. One of:
            "navigation"    URL changes
            "url"           URL matches expect_url_pattern (regex)
            "text"          page contains expect_text
            "selector"      expect_selector becomes visible
            "request"       outgoing request matches expect_request_pattern
            "network_idle"  no in-flight requests for 500ms
            "dom_change"   a DOM mutation after the click
            "frame"         a child frame that was not there before the click gets a document (a 3-D Secure
                            challenge or payment frame opened after a Pay click; its src may be empty, as
                            the document often arrives by form POST). Reports its URL and how long after
                            the click, out-of-process frames included. No new frame in `timeout` is an error
            "auto"          watch request, navigation and DOM change at once and return on the first;
                            no signal is not success. A request alone counts only on a page at least
                            2 s old whose own requests over the last 5 s did not go to that URL;
                            otherwise the result is "not verified" and names the requests
        expect_*: target for the matching expect mode
        timeout: max wait for the effect (auto: one budget for every signal)

    Auto does not watch frames: a 3-D Secure challenge comes seconds after the request auto returns
    on, so after a Pay click use expect="frame".

    Returns JSON {clicked, observed: {what, evidence}, elapsed_ms}.
    """
    import time as _time
    if not (ref or selector or text):
        return err("click_and_wait: pass ref=, selector=, or text=")
    # Before the click. An error reply after it invites the caller to fix the argument and
    # retry, and that retry submits twice.
    if expect not in ("auto", "navigation", "url", "text", "selector", "request", "network_idle", "dom_change",
                      "download", "frame"):
        return err(f"click_and_wait: unknown expect={expect!r}; nothing was clicked")
    if expect == "auto":
        # A target with no matching mode used to be ignored, so the call succeeded without
        # ever looking for it.
        given = [mode for mode, target in (("url", expect_url_pattern), ("text", expect_text),
                                           ("selector", expect_selector),
                                           ("request", expect_request_pattern)) if target]
        if len(given) > 1:
            return err(f"click_and_wait: pass one expect_* target, got {', '.join(given)}; "
                       f"nothing was clicked")
        if given:
            expect = given[0]
    required = {"url": ("expect_url_pattern", expect_url_pattern),
                "text": ("expect_text", expect_text),
                "selector": ("expect_selector", expect_selector),
                "request": ("expect_request_pattern", expect_request_pattern)}
    if expect in required and not required[expect][1]:
        return err(f"expect={expect!r} requires {required[expect][0]}=; nothing was clicked")
    request_watch = None
    disarm_inflight = None
    download_manager = None
    download_start = 0
    validity = None
    try:
        tab = BrowserState.active_tab()
        action_started = time.monotonic()
        _srv._begin_action_dialog(tab, action_started)
        url_before = await _srv.get_url(tab, strict=True)
        # Read native form validity without submitting or showing validation UI.
        try:
            target_el = (await resolve_ref(ref) if ref else
                         await tab.query_selector(selector) if selector else
                         await tab.find(text, best_match=True))
            if target_el is not None:
                raw_validity = await apply_isolated(target_el, _FORM_VALIDITY_JS)
                validity = parse_json(str(raw_validity), None)
        except Exception:
            validity = None
        dom_watch = None
        if expect in ("auto", "dom_change") and hasattr(tab, "evaluate"):
            dom_watch = asyncio.ensure_future(_srv._wait(
                tab.evaluate(f"{_WAIT_DOM_CHANGE_JS}({int(max(0.0, timeout) * 1000)}, {str(expect == 'dom_change').lower()})",
                              await_promise=True, return_by_value=True),
                timeout=max(1.0, timeout + 1.0), what="click_and_wait dom_change"))
            await asyncio.sleep(0)
        # Also before the click: whatever it triggers can finish before the call returns.
        if expect in ("request", "auto"):
            try:
                request_watch = await _arm_request_watch(tab, expect_request_pattern or ".", None, expect != "auto", auto=expect == "auto")
                if expect == "auto":
                    request_watch["click_at"]["value"] = None
            except Exception as exc:
                if expect == "request":
                    raise
                observed_request_error = f"request not measured: {_srv._exc_text(exc)}"
        if expect == "download":
            download_manager, download_start = _downloads.arm()
            if download_manager is None:
                return err("download cannot be measured because this browser's download tracker is not active; nothing was clicked")
        frames_before: Optional[dict[str, dict]] = None
        if expect == "frame":
            # Only for this mode: listing every frame, out-of-process ones included, took ~300 ms
            # on a news page with 60 ad frames, and auto is the default for every click.
            frames_before = await _frame_view(tab)
            if frames_before is None:
                return err("click_and_wait: the page's frames could not be listed before the click, so a new "
                           "one could not be told from an old one; nothing was clicked")
        inflight = None
        if expect in ("auto", "network_idle"):
            try:
                inflight, disarm_inflight = await _srv._arm_inflight_tracker(tab)
            except Exception as exc:
                if expect == "network_idle":
                    return err(f"network_idle cannot be measured ({_srv._exc_text(exc)}); "
                               f"nothing was clicked")
                inflight = None
        t0 = _time.monotonic()
        deadline = t0 + max(0.0, timeout)
        click_started = t0
        # Dispatch the click — reuse existing tools
        if request_watch is not None and expect == "auto":
            request_watch["click_at"]["value"] = _time.monotonic()
            request_watch["armed_at"] = request_watch["click_at"]["value"]
        if text:
            click_res = await _srv.click_text(text, exact=False)
        else:
            click_res = await _srv.click(ref=ref, selector=selector)
        click_str = str(click_res)
        if click_str.startswith("Error:"):
            return err(f"click failed: {click_str}")

        observed: dict = {"what": None, "evidence": None}
        if 'observed_request_error' in locals():
            observed["request"] = observed_request_error
        if request_watch is not None and expect == "auto":
            observed["request_window_ms"] = round((request_watch.get("click_at", {}).get("value") or _time.monotonic()) - request_watch.get("armed_at", _time.monotonic())) * 1000
            observed["pre_paths_count"] = len(request_watch.get("pre_paths", {}))
            if not request_watch.get("preflight", {}).get("measured", True):
                observed["request_preflight"] = request_watch["preflight"].get("reason")
        if inflight is None and expect == "auto":
            observed["network_idle"] = "not measured: Network could not be enabled"
        modes_to_try = [expect] if expect != "auto" else []
        if expect == "auto":
            observed = await _auto_race(tab, observed, request_watch, dom_watch, inflight,
                                        url_before, deadline, expect_request_pattern)

        for mode in modes_to_try:
            try:
                if mode == "navigation":
                    while _time.monotonic() < deadline:
                        url_now = await _srv.get_url(tab)
                        # Blank means the read failed mid-navigation, not a new URL.
                        if url_now and url_now != url_before:
                            observed = {"what": "navigation",
                                          "evidence": {"from": url_before, "to": url_now}}
                            break
                        await asyncio.sleep(0.2)
                elif mode == "url":
                    res = await assert_url_matches(expect_url_pattern, timeout=max(0.0, deadline - _time.monotonic()))
                    if not str(res).startswith("Error:"):
                        observed = {"what": "url", "evidence": str(res)[:200]}
                elif mode == "text":
                    res = await assert_text_present(expect_text, timeout=max(0.0, deadline - _time.monotonic()))
                    if not str(res).startswith("Error:"):
                        observed = {"what": "text", "evidence": str(res)[:200]}
                elif mode == "selector":
                    res = await assert_element_visible(selector=expect_selector, timeout=max(0.0, deadline - _time.monotonic()))
                    if not str(res).startswith("Error:"):
                        observed = {"what": "selector", "evidence": str(res)[:200]}
                elif mode == "request":
                    if request_watch is not None:
                        res = await _await_request_watch(
                            request_watch, expect_request_pattern or "", None,
                            max(0.0, deadline - _time.monotonic()))
                        if not str(res).startswith("Error:"):
                            observed = {"what": "request", "evidence": str(res)[:300],
                                        "pre_paths": [mask_url(u) for u in list(request_watch.get("pre_paths", {}))[:10]],
                                        "preflight": request_watch.get("preflight")}
                        elif expect == "auto":
                            observed["request"] = {"weak_or_excluded": request_watch.get("weak", [])}
                    else:
                        observed["request"] = "not measured"
                elif mode == "frame":
                    rows, looks = await _wait_for_new_frame(tab, frames_before or {}, click_started, deadline)
                    if rows:
                        observed = {"what": "frame", "evidence": rows[0],
                                    **({"other_frames": rows[1:]} if len(rows) > 1 else {})}
                    else:
                        observed["frames"] = (f"no new child frame with a document ({looks} look(s) at the page's frames)"
                                              if looks else "not measured: the page's frames could not be listed")
                elif mode == "download":
                    record = await _downloads.wait_armed(download_manager, download_start, timeout)
                    if record is not None:
                        observed = {"what": "download", "evidence": record}
                elif mode == "network_idle":
                    # Idle alone is not a positive signal: zero requests means the click may
                    # have been ignored (for example, native form validation).
                    if inflight is None:
                        observed["network_idle"] = "not measured: Network could not be enabled"
                        continue
                    while _time.monotonic() < deadline:
                        if _srv._inflight_quiet(inflight, 0.5) and inflight.get("seen", 0) > 0:
                            observed = {"what": "network_idle",
                                        "evidence": f"{inflight['seen']} request(s) since the "
                                                    f"click, none in flight for 500ms"}
                            break
                        await asyncio.sleep(0.05)
                    if not observed.get("what"):
                        observed["network_idle"] = (
                            f"no positive request signal ({inflight.get('seen', 0)} request(s) since click)"
                            if not inflight.get("inflight") else
                            f"never idle: {len(inflight['inflight'])} request(s) still in flight")
                elif mode == "dom_change":
                    if dom_watch is not None:
                        raw_change = await dom_watch
                        change = parse_json(raw_change.value if hasattr(raw_change, "value") else raw_change, {})
                        if isinstance(change, dict) and change.get("changed"):
                            observed = {"what": "dom_change", "evidence": change}
                        else:
                            observed["dom_change"] = change or "no DOM mutation observed"
                    else:
                        observed["dom_change"] = "not measured: page evaluator unavailable"
            except Exception as e:
                observed["error"] = str(e)
            if observed.get("what"):
                break

        elapsed_ms = int((_time.monotonic() - t0) * 1000)
        if not observed.get("what"):
            watched = "navigation, request, DOM change, and network activity" if expect == "auto" else expect
            uncounted, polled = _uncounted_requests(request_watch) if expect == "auto" else ([], [])
            hint = (f"the click registered but no {expect} side-effect was detected; "
                    "form may be invalid; check describe_page errors[]")
            if expect == "download":
                hint = (f"the click registered but no download started within {timeout} s; the link may "
                        "open a page instead, or need longer: download_list shows what this session saw")
            if expect == "frame":
                hint = (f"the click registered but no new child frame got a document within {timeout} s; "
                        "list_frames shows the frames now, and a longer timeout may be needed")
            if polled:
                # The page sends these on its own too: one after the click may be the click's
                # or the page's, and nothing here tells them apart.
                why = ("only requests to URLs the page also requests on its own were seen"
                       if not observed.get("request_preflight") else
                       f"the page's own request history is not known ({observed['request_preflight']}), "
                       "so these requests cannot be told from the page's own")
                hint = (f"after the click {why} ({', '.join(polled)}), so the click may or may not have "
                        "acted; read the page, or pass expect_text, expect_selector or "
                        "expect_request_pattern for the effect you expect")
            return err(json.dumps({
                "clicked": click_str[:200],
                "observed": "not verified" if polled else "no effect observed",
                **({"detail": observed["network_idle"]} if "network_idle" in observed else {}),
                **({"detail": observed["dom_change"]} if "dom_change" in observed else {}),
                **({"requests_not_counted": uncounted} if uncounted else {}),
                **({"request_preflight": observed["request_preflight"]}
                   if observed.get("request_preflight") else {}),
                **({"validity": validity} if validity is not None else {}),
                **({"frames": observed["frames"]} if "frames" in observed else {}),
                "watched": watched,
                "timeout_s": timeout,
                "elapsed_ms": elapsed_ms,
                "hint": hint,
            }, indent=2))
        return ok(json.dumps({
            "clicked": click_str[:200],
            "observed": observed,
            **({"validity": validity} if validity is not None else {}),
            "elapsed_ms": elapsed_ms,
        }, indent=2, default=str))
    except Exception as e:
        return err(str(e))
    finally:
        if request_watch is not None:
            request_watch["disarm"]()
        if disarm_inflight is not None:
            disarm_inflight()
        if dom_watch is not None and not dom_watch.done():
            dom_watch.cancel()
        elif dom_watch is not None and not dom_watch.cancelled():
            dom_watch.exception()


# ── form_introspect ────────────────────────────────────────────────────────


_FORM_INTROSPECT_JS = """
((selector) => {
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
  };
  const labelOf = (el) => {
    const id = el.id;
    if (id) {
      const lbl = document.querySelector('label[for="' + CSS.escape(id) + '"]');
      if (lbl && lbl.innerText.trim()) return lbl.innerText.trim();
    }
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      if (p.tagName === 'LABEL' && p.innerText.trim()) return p.innerText.trim();
    }
    if (el.getAttribute) {
      const al = el.getAttribute('aria-label');
      if (al) return al.trim();
      const ph = el.getAttribute('placeholder');
      if (ph) return ph.trim();
      const nm = el.getAttribute('name');
      if (nm) return nm.trim();
    }
    return '';
  };
  const detectFramework = (el) => {
    const out = [];
    for (const k of Object.keys(el)) {
      if (k.startsWith('__reactFiber') || k.startsWith('__reactProps')) out.push('react');
      if (k.startsWith('__vnode') || k === '__vue__') out.push('vue');
      if (k.startsWith('$$') || k.startsWith('$0')) out.push('solid_or_svelte');
      if (k.startsWith('lit-')) out.push('lit');
    }
    return [...new Set(out)];
  };
  const root = selector ? document.querySelector(selector) : document;
  if (!root) return JSON.stringify({error: 'form not found'});
  const inputs = [...root.querySelectorAll('input,textarea,select')]
    .filter(el => visible(el) && el.type !== 'hidden');
  const fields = inputs.map(el => {
    const tag = el.tagName.toLowerCase();
    return {
      label: labelOf(el),
      tag,
      type: tag === 'input' ? (el.type || 'text') : tag,
      name: el.name || null,
      id: el.id || null,
      value: el.type === 'password'
        ? (el.value ? '(password set, not shown)' : '')
        : (typeof el.value === 'string' ? el.value.slice(0, 200) : el.value),
      required: !!el.required,
      disabled: !!el.disabled,
      readonly: !!el.readOnly,
      pattern: el.pattern || null,
      maxlength: el.maxLength > 0 ? el.maxLength : null,
      minlength: el.minLength > 0 ? el.minLength : null,
      validation_message: el.validity ? (el.validationMessage || null) : null,
      valid: el.validity ? el.validity.valid : null,
      aria_invalid: el.getAttribute('aria-invalid') === 'true',
      aria_describedby: el.getAttribute('aria-describedby') || null,
      framework: detectFramework(el),
    };
  });
  // Submit / reset buttons inside the form
  const buttons = [...root.querySelectorAll(
    'button, input[type=submit], input[type=reset], [role=button]'
  )].filter(visible).map(el => ({
    text: (el.innerText || el.value || '').trim().slice(0, 80),
    type: el.type || 'button',
    disabled: !!el.disabled,
  }));
  // Form-level metadata
  const formEl = root.tagName === 'FORM' ? root : root.querySelector('form');
  const meta = formEl ? {
    action: formEl.getAttribute('action') || '',
    method: formEl.getAttribute('method') || 'get',
    enctype: formEl.enctype || '',
    novalidate: !!formEl.noValidate,
  } : null;
  return JSON.stringify({fields, buttons, meta});
})
"""


@mcp.tool()
async def form_introspect(
    selector: Optional[str] = None,
    form_selector: Optional[str] = None,
) -> str:
    """Detailed form analysis in a single call. Returns label,
    framework binding (react/vue/solid_or_svelte/lit), validation state,
    and constraints (pattern, min/max length, required) per field.

    Args:
        selector: CSS selector for a specific form (default: scan whole document for visible inputs)
        form_selector: legacy spelling of selector; use selector instead. If both are given they must match.
    """
    try:
        if selector is not None and form_selector is not None and selector != form_selector:
            return err("form_introspect: selector= and form_selector= differ; pass one selector or matching values")
        tab = BrowserState.active_tab()
        selected = selector if selector is not None else form_selector
        sel = json.dumps(selected) if selected else "null"
        raw = await _srv._wait(tab.evaluate(
            f"({_FORM_INTROSPECT_JS})({sel})", return_by_value=True,
        ), what="form_introspect")
        text = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
        data = parse_json(str(text), {})
        if isinstance(data, dict) and data.get("error"):
            return err(data["error"])
        return ok(json.dumps(data, indent=2, ensure_ascii=False))
    except Exception as e:
        return err(str(e))
