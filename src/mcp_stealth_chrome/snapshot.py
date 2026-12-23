"""DOM snapshot JS and its report formatting.

browser_snapshot runs build_snapshot_js(snapshot_options(...)) once per frame, in
an isolated world. The script adds container scoping, role/name filtering and an
element cap, and — the part that matters most — returns the accounting (matched /
measured / eligible / returned / omitted) alongside the elements, so a short list
is never mistaken for a short page.

It writes nothing to the DOM. Elements are returned as object handles and mapped
to refs on the server: see refs.py.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter

def snapshot_hash(elements: list[dict]) -> str:
    """Stable fingerprint of snapshot content — used for diff detection.

    Covers every field a snapshot displays, via element_fingerprint: an icon button going
    from aria-label Save to Delete must not read as "unchanged". The ref is left out
    because it is reassigned each call.
    """
    rows = [element_fingerprint(el) for el in elements]
    return hashlib.sha1("\n".join(rows).encode("utf-8")).hexdigest()[:16]


def element_fingerprint(element: dict) -> str:
    """Stable identity for delta snapshots, excluding the regenerated ref."""
    keys = (
        "tag", "role", "text", "label", "type", "name", "placeholder", "aria", "alt",
        "href", "checked", "disabled", "hidden", "frame", "shadow",
    )
    row = "|".join(str(element.get(k, "")) for k in keys)
    if element.get("tag") == "select":
        row += f"|{element.get('_v', '')}"      # its row prints the choice, so another choice is a change
    return hashlib.sha1(row.encode("utf-8")).hexdigest()[:16]


def new_rows(elements: list[dict], before: dict) -> set[int]:
    """Indexes of the rows an earlier list did not have, given how often it had each fingerprint. Counted, not only
    looked up: 35 colour rows without a word print alike, and one such row before made all of them "0 changed"."""
    left, found = dict(before), set()
    for index, el in enumerate(elements):
        row = element_fingerprint(el)
        if left.get(row, 0) > 0:
            left[row] -= 1
        else:
            found.add(index)
    return found


def _frame_hint(url: str, limit: int = 60) -> str:
    """A frame URL short enough for one line that still tells sibling frames apart: the host
    and the last part of the path, since frames of one widget differ only at the end."""
    text = str(url or "")
    if len(text) <= limit:
        return text
    rest = text.split("://", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    host, _, path = rest.partition("/")
    last = path.rstrip("/").rsplit("/", 1)[-1]
    if not last or last == path.rstrip("/"):
        return text[:limit]
    return f"{host}/…/{last[:40]}"


# Where an element sits, in the order the server tries them: the nearest named region, the nearest
# heading before it, then the same two for the <iframe> that holds its frame. The snapshot script
# measures them for every row and they are printed only for rows that would otherwise read alike.
_CONTEXT_LEVELS = ("_ca", "_ch", "_fca", "_fch")


def _row_parts(el: dict, where: bool = False) -> list[str]:
    """The pieces of one row. With where=False the tag and frame are left out, which is what
    "the same row" means when telling identical rows apart."""
    parts = [f"[{el.get('tag', '?')}]"] if where else []
    if where and el.get("frame"):
        parts.append(f"frame={el['frame']}")
    if where and el.get("shadow"):
        parts.append("shadow")
    if el.get("role"):
        parts.append(f"role={el['role']}")
    if el.get("type"):
        parts.append(f"type={el['type']}")
    if el.get("label"):
        parts.append(f'label="{el["label"][:80]}"')
    if el.get("text"):
        parts.append(f'"{el["text"][:80]}"')
    if el.get("tag") == "select" and "_v" in el:
        parts.append(f'chosen="{str(el["_v"])[:80]}"')
    if el.get("placeholder"):
        parts.append(f'placeholder="{el["placeholder"]}"')
    if el.get("aria"):
        parts.append(f'aria="{el["aria"]}"')
    if el.get("beside"):
        parts.append(f'beside="{el["beside"][:80]}"')
    if el.get("alt"):
        parts.append(f'alt="{el["alt"][:60]}"')
    if el.get("hidden"):
        parts.append("hidden")
    if el.get("href"):
        parts.append(f'href="{el["href"][:60]}"')
    if el.get("checked"):
        parts.append("checked")
    if el.get("disabled"):
        parts.append("disabled")
    if where and el.get("at"):
        # Where the middle of a guessed clickable sits (x,y in its own frame's viewport). It tells
        # the tiles of a grid apart, so it takes no part in "the same row" above.
        parts.append(f"at={el['at']}")
    return parts


def _duplicate_context(elements: list[dict]) -> tuple[dict[int, str], list[list[str]]]:
    """A short place for each row that prints like another one, and the groups that stay alike.

    Rows are the same when everything they print, but the ref and the frame, is the same
    ("Pay 390 USD" twice, one under "CARD ON FILE" and one at the end of the new-card form).
    For each such group the first kind of context that tells all of them apart is used; failing
    that the kind that tells the most apart; a row for which no context differs gets none, and a
    group that still prints alike is returned, so the report can say so instead of inventing a
    difference. Ordinary rows are untouched, so a page without twins grows by nothing.
    """
    groups: dict[str, list[int]] = {}
    for index, el in enumerate(elements):
        # A placeholder is sample text, not a name: PXP's saved-card and new-card CVC fields are both
        # aria="Card CVC" and differ only by "123" and "1234", and an agent could not tell which was which.
        parts = [p for p in _row_parts(el) if not p.startswith("placeholder=")]
        key = el.get("tag", "?") + "|" + " ".join(parts)
        groups.setdefault(key, []).append(index)
    hints: dict[int, str] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        best: tuple[int, str] | None = None
        for level in _CONTEXT_LEVELS:
            values = [str(elements[i].get(level) or "") for i in members]
            distinct = len({v for v in values if v})
            if distinct >= 2 and (best is None or distinct > best[0]):
                best = (distinct, level)
                if distinct == len(members):
                    break
        if best is None:
            continue
        for i in members:
            value = str(elements[i].get(best[1]) or "")
            if value:
                hints[i] = value
    # What is still alike once the hints are in: same frame, same shadow flag, same hint, same placeholder.
    # The placeholder left the grouping key above, but rows it tells apart do not print the same: PXP's
    # Postcode and Street inputs were called identical (13 Dec 2026).
    same: list[list[str]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        seen: dict[tuple, list[str]] = {}
        for i in members:
            el = elements[i]
            seen.setdefault((el.get("frame", ""), bool(el.get("shadow")), hints.get(i, ""),
                             str(el.get("placeholder") or ""), str(el.get("at") or "")),
                            []).append(str(el.get("ref")))
        same.extend(refs for refs in seen.values() if len(refs) > 1)
    return hints, same


def format_snapshot(
    elements: list[dict],
    url: str,
    title: str,
    mode: str = "full",
    unchanged_from: str | None = None,
    changed_fingerprints: set[str] | None = None,
    total_count: int | None = None,
    counts: dict | None = None,
    options: dict | None = None,
    changed_rows: set[int] | None = None,
) -> str:
    """Pretty-print snapshot for LLM consumption.

    ``counts`` is the accounting the snapshot script returned for this very
    walk. When it is present the header states how many elements were measured
    and how many were withheld, so a filtered or capped list can never read as
    "this page has nothing on it".
    """
    if not elements:
        elements = []
    header = [
        f"Page: {title}",
        f"URL: {url}",
    ]
    if mode != "full":
        header.append(f"Mode: {mode}")
    if options is not None:
        header.append(f"Scope: {describe_scope(options)}")
    if unchanged_from:
        header.append(f"DOM hash: {unchanged_from} (unchanged)")
    if counts is not None and options is not None and not unchanged_from:
        header.extend(format_counts(counts, options))
    if unchanged_from and total_count is not None:
        # Both halves are load-bearing: the count keeps "unchanged" from reading
        # as an empty page, and the explicit 0 keeps it comparable with the
        # delta line every other snapshot prints.
        count_header = (
            f"Interactive elements ({total_count}, unchanged; details omitted)"
            f" — same scope as the previous snapshot"
            f" ({total_count} measured, 0 changed):"
        )
    elif changed_fingerprints is None:
        count_header = f"Interactive elements ({len(elements)}):"
    else:
        if changed_rows is None:
            changed_rows = {i for i, el in enumerate(elements) if element_fingerprint(el) in changed_fingerprints}
        changed_count = len(changed_rows)
        eligible = (counts or {}).get("eligible")
        of_total = (
            f" of {eligible}"
            if eligible is not None and eligible != len(elements)
            else ""
        )
        count_header = (
            f"Interactive elements ({len(elements)}{of_total}, "
            f"{changed_count} changed):"
        )
    hints, same = _duplicate_context(elements)
    if same:
        header.append(
            "Identical rows: " + " | ".join(", ".join(g[:8]) for g in same[:4])
            + " print the same and sit in the same section; tell them apart by their order on the page."
        )
    header.extend(["", count_header, ""])
    lines = list(header)
    for index, el in enumerate(elements):
        parts = _row_parts(el, where=True)
        if index in hints:
            parts.append(f'in="{hints[index]}"')
        prefix = "* " if changed_fingerprints is not None and index in (changed_rows or ()) else "  "
        lines.append(f"{prefix}ref={el.get('ref')}  {' '.join(parts)}")
    return "\n".join(lines)


# What makes a listed element "changed" for changes_only: what its row prints, without where it
# sits (frame label, at=), and the states the row leaves out. Name in the report -> key.
_CHANGE_KEYS = {
    "role": "role", "text": "text", "label": "label", "type": "type", "name": "name",
    "placeholder": "placeholder", "aria": "aria", "alt": "alt", "href": "href",
    "checked": "checked", "disabled": "disabled", "hidden": "hidden", "value": "_v",
    "expanded": "_x", "aria-checked": "_ck", "selected": "_se", "pressed": "_pr", "invalid": "_in",
}
_NEW_TEXT_LINES = 8
_NEW_TEXT_WIDTH = 160


def _ref_ranges(refs: list[str]) -> str:
    numbers = sorted(int(r[1:]) for r in refs)
    spans: list[list[int]] = []
    for n in numbers:
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    return ", ".join(f"e{a}" if a == b else f"e{a}-e{b}" for a, b in spans)


def _change_note(before: dict, after: dict) -> str:
    """What differs, old value first; "" when nothing a reader cares about does."""
    notes = []
    for name, key in _CHANGE_KEYS.items():
        old, new = before.get(key, ""), after.get(key, "")
        if old == new:
            continue
        # A field's value is its row's text too; once is enough.
        if key == "text" and before.get("_v", "") != after.get("_v", ""):
            continue
        if old in ("", False) and new is True:
            notes.append(f"now {name}")
        elif old is True and new in ("", False):
            notes.append(f"no longer {name}")
        else:
            notes.append(f'{name}: "{" ".join(str(old).split())[:60]}" -> "{" ".join(str(new).split())[:60]}"')
    return "; ".join(notes)


def diff_elements(before: dict[str, dict], elements: list[dict]) -> tuple[list[dict], list[tuple[dict, str]], list[str]]:
    """(added, [(changed, note)], gone refs) between a baseline's ref -> element and this list."""
    added, changed = [], []
    for el in elements:
        old = before.get(el["ref"])
        if old is None:
            added.append(el)
        else:
            note = _change_note(old, el)
            if note:
                changed.append((el, note))
    current = {el["ref"] for el in elements}
    return added, changed, [ref for ref in before if ref not in current]


def new_text_lines(before: dict, lines: list[str], live: list[str], shown: list[dict]) -> list[tuple[str, str]]:
    """(kind, line) for text that was not on the page at the baseline, alerts and statuses first.
    A line an added or changed row already prints is left out."""
    printed = {str(el.get(k, "")) for el in shown for k in ("text", "label", "aria", "alt")}
    fresh_live = Counter(live) - Counter(before.get("live", ()))
    fresh = Counter(lines) - Counter(before.get("lines", ()))
    found = [("alert/status", line) for line in fresh_live if line not in printed]
    # innerText puts inline neighbours on one line, so an error written after a row of buttons
    # would be read as that whole row: when a gone line is all there but for one inserted run of
    # words, only the run is new.
    dropped = [line.split() for line in Counter(before.get("lines", ())) - Counter(lines)]
    for line in fresh:
        words = line.split()
        for old in dropped:
            size = len(words) - len(old)
            at = next((i for i in range(len(old) + 1)
                       if words[:i] == old[:i] and words[i + size:] == old[i:]), None) if (
                           len(old) >= 3 and size > 0) else None
            if at is not None:
                line = " ".join(words[at:at + size])
                break
        if line not in printed and line not in fresh_live:
            found.append(("", line))
    return found


def format_new_text(found: list[tuple[str, str]]) -> list[str]:
    if not found:
        return []
    out = ["New text on the page:"]
    for kind, line in found[:_NEW_TEXT_LINES]:
        cut = line if len(line) <= _NEW_TEXT_WIDTH else line[:_NEW_TEXT_WIDTH] + "..."
        out.append(f'  {kind + ": " if kind else ""}"{cut}"')
    if len(found) > _NEW_TEXT_LINES:
        out.append(f"  +{len(found) - _NEW_TEXT_LINES} more new line(s); get_text reads the page")
    return out


def format_gone(gone: list[str], before: dict[str, dict]) -> list[str]:
    if not gone:
        return []
    if len(gone) <= 5:
        return [f"- gone: ref={ref}  {' '.join(_row_parts(before[ref], where=True))}" for ref in gone]
    return [f"- gone: {_ref_ranges(gone)}"]


def format_changes(
    header: list[str], before: dict[str, dict], elements: list[dict], added: list[dict],
    changed: list[tuple[dict, str]], gone: list[str], text: list[str],
) -> str:
    """The reply of a changes_only snapshot that lists only what differs."""
    unchanged = len(elements) - len(added) - len(changed)
    lines = list(header)
    if added or changed or gone:
        lines.append(f"Changes since that snapshot: {len(added)} added, {len(changed)} changed, "
                     f"{len(gone)} gone, {unchanged} unchanged.")
    else:
        lines.append(f"Nothing changed among the elements a snapshot lists ({unchanged} unchanged); "
                     "this does not mean the page did not change.")
    hints, _same = _duplicate_context(elements)
    notes = {el["ref"]: note for el, note in changed}
    new = {el["ref"] for el in added}
    for index, el in enumerate(elements):
        ref = el["ref"]
        if ref not in new and ref not in notes:
            continue
        parts = _row_parts(el, where=True)
        if index in hints:
            parts.append(f'in="{hints[index]}"')
        row = f"ref={ref}  {' '.join(' '.join(parts).split())}"
        lines.append(f"+ {row}" if ref in new else f"~ {row}  ({notes[ref]})")
    lines.extend(format_gone(gone, before))
    lines.extend(text)
    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════════════════
# Scoped / compact snapshot builder
#
# The three constants above are the original fixed-shape scripts and stay for
# compatibility. Everything browser_snapshot actually runs now comes out of
# build_snapshot_js(), which folds container scoping, viewport clipping,
# role/name filtering and the element cap into ONE pass so the counts it
# reports (matched / measured / eligible / returned / omitted) describe the
# same walk that produced the elements — a second pass would let the numbers
# and the list disagree.
# ══════════════════════════════════════════════════════════════════════════

SNAPSHOT_SELECTORS_FULL = (
    'button, a, input:not([type="hidden"]), textarea, select, '
    '[role="button"], [role="link"], [role="textbox"], [role="checkbox"], '
    '[role="radio"], [role="tab"], [role="menuitem"], [contenteditable="true"], '
    'img[alt], h1, h2, h3, h4, h5, h6, label, [role="dialog"], [role="alert"], '
    '[role="status"], [role="option"], [role="listbox"], [role="combobox"], '
    '[role="switch"], [role="searchbox"], [role="spinbutton"], [role="slider"], '
    '[role="treeitem"], [role="menuitemcheckbox"], [role="menuitemradio"]'
)

SNAPSHOT_SELECTORS_FAST = (
    'button, a, input:not([type="hidden"]), textarea, select, '
    '[role="button"], [role="link"], [contenteditable="true"], h1, h2, h3'
)

SNAPSHOT_MODES = ("interactive_compact", "full", "fast", "viewport")

_SNAPSHOT_JS_TEMPLATE = r"""(() => {
  var CFG = __CFG__;
  var out = {
    ok: true,
    container: {requested: !!CFG.container, selector: CFG.container || '',
                matched: 0, found: true},
    matched: 0,
    ready_state: document.readyState,
    hidden_skipped: 0,
    offscreen_skipped: 0,
    measured: 0,
    excluded: {unnamed_decorative: 0, role: 0, name: 0, label: 0, inferred_cap: 0, clickable_cap: 0},
    eligible: 0,
    returned: 0,
    omitted: 0,
    truncated: false,
    inferred: 0,
    inferred_click: 0,
    click_scan_cut: 0,
    elements: []
  };

  var roots = [document];
  if (CFG.container) {
    var found;
    try { found = document.querySelectorAll(CFG.container); }
    catch (e) {
      out.ok = false;
      out.error = 'container_selector is not valid CSS: ' +
                  (e && e.message ? e.message : String(e));
      return {json: JSON.stringify(out), els: [], owners: []};
    }
    out.container.matched = found.length;
    out.container.found = found.length > 0;
    roots = [];
    for (var c = 0; c < found.length; c++) roots.push(found[c]);
    if (!roots.length) return {json: JSON.stringify(out), els: [], owners: []};
  }

  // Every shadow root under `start`, at any depth. A closed root is invisible to every script;
  // the server reads them through CDP and leaves them in this isolated world's own
  // __mcpClosedRoots (host -> root), which the page cannot see.
  var CLOSED = (typeof __mcpClosedRoots !== 'undefined') ? __mcpClosedRoots : null;
  function shadowOf(n) { return n.shadowRoot || (CLOSED && CLOSED.get(n)) || null; }
  function deepRoots(start) {
    var acc = [start];
    var own = shadowOf(start);
    if (own) acc = acc.concat(deepRoots(own));
    var w = document.createTreeWalker(start, NodeFilter.SHOW_ELEMENT);
    var n, sr;
    while ((n = w.nextNode())) {
      if ((sr = shadowOf(n))) acc = acc.concat(deepRoots(sr));
    }
    return acc;
  }

  var searchRoots = [];
  for (var dr = 0; dr < roots.length; dr++) {
    searchRoots = searchRoots.concat(deepRoots(roots[dr]));
  }

  function implicitRole(el) {
    var t = el.tagName.toLowerCase();
    if (t === 'a') return el.hasAttribute('href') ? 'link' : '';
    if (t === 'button') return 'button';
    if (t === 'textarea') return 'textbox';
    if (t === 'select') return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
    if (t === 'img') return 'img';
    if (t === 'label') return 'label';
    if (t.length === 2 && t.charAt(0) === 'h' && t >= 'h1' && t <= 'h6') return 'heading';
    if (t === 'input') {
      var ty = (el.getAttribute('type') || 'text').toLowerCase();
      if (ty === 'checkbox') return 'checkbox';
      if (ty === 'radio') return 'radio';
      if (ty === 'submit' || ty === 'button' || ty === 'reset' || ty === 'image')
        return 'button';
      if (ty === 'range') return 'slider';
      if (ty === 'search') return 'searchbox';
      return 'textbox';
    }
    return '';
  }

  // What is typed into a password field stays out of every report: this output goes
  // straight into the agent's transcript.
  function safeValue(el) {
    if (typeof el.value !== 'string') return '';
    return (el.getAttribute('type') || '').toLowerCase() === 'password' ? '' : el.value;
  }

  // The text of a label, leaving out what belongs to the field it wraps: a label around
  // a <select> would otherwise read as every option.
  function textOutside(node, field) {
    if (!node.contains(field)) return node.innerText || node.textContent || '';
    var acc = [];
    var w = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    var n;
    while ((n = w.nextNode())) {
      var p = n.parentElement;
      if (p && p.closest('select, textarea, button, option')) continue;
      acc.push(n.nodeValue);
    }
    return acc.join(' ');
  }

  function isField(el) {
    var t = el.tagName.toLowerCase();
    if (t === 'textarea' || t === 'select') return true;
    if (t === 'input') {
      var ty = (el.getAttribute('type') || 'text').toLowerCase();
      return ty !== 'submit' && ty !== 'button' && ty !== 'reset' && ty !== 'image';
    }
    if (el.getAttribute('contenteditable') === 'true') return true;
    var r = (el.getAttribute('role') || '').toLowerCase();
    return ['textbox', 'checkbox', 'radio', 'combobox', 'listbox', 'slider',
            'searchbox', 'switch', 'spinbutton'].indexOf(r) >= 0;
  }

  // What names a field for a person: aria-labelledby, then <label for> or a label around
  // it. Without it an input read as a bare [input] with its label on a row of its own.
  function labelOf(el) {
    if (!isField(el)) return '';
    var acc = [];
    var ids = (el.getAttribute('aria-labelledby') || '').trim();
    if (ids) {
      var root = el.getRootNode();
      var list = ids.split(/\s+/);
      for (var i = 0; i < list.length; i++) {
        var ref = root.getElementById ? root.getElementById(list[i]) : null;
        if (ref) acc.push(textOutside(ref, el));
      }
    }
    if (!acc.join('').trim() && el.labels) {
      for (var j = 0; j < el.labels.length; j++) acc.push(textOutside(el.labels[j], el));
    }
    return acc.join(' ').replace(/\s+/g, ' ').trim();
  }

  // The hidden checkbox, radio button or file field a label stands for, or null: many consent and filter forms
  // hide the field and draw a box inside its label, and then the label is the thing to click.
  function drawnField(el) {
    var f = el.tagName === 'LABEL' ? el.control : null;
    if (!f || f.tagName !== 'INPUT' || !/^(checkbox|radio|file)$/.test(f.type)) return null;
    var r = f.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return f;
    var cs = getComputedStyle(f);
    return cs.display === 'none' || cs.visibility === 'hidden' ? f : null;
  }
  // The text beside a box that nothing names, when the box is the only field near that text.
  function besideOf(el) {
    if (CFG.mask_sels && CFG.mask_sels.length) return '';      // the text around it may be a part the person hid
    var f = drawnField(el) || el;
    if (f.tagName !== 'INPUT' || !/^(checkbox|radio)$/.test(f.type)) return '';
    if (labelOf(f) || f.getAttribute('aria-label') || f.title || el.getAttribute('aria-label') || el.title) return '';
    for (var p = el.parentElement, i = 0; p && i < 3; p = p.parentElement, i++) {
      if (p === document.body || p.querySelectorAll('input, select, textarea, button').length > 1) return '';
      var said = (p.innerText || '').replace(/\s+/g, ' ').trim();
      if (said) return said.length <= 200 ? said : '';
    }
    return '';
  }

  function accName(el) {
    var parts = [
      el.getAttribute('aria-label'),
      labelOf(el),
      besideOf(el),
      el.getAttribute('alt'),
      el.getAttribute('title'),
      el.innerText,
      safeValue(el),
      el.getAttribute('placeholder'),
      el.getAttribute('name')
    ];
    for (var i = 0; i < parts.length; i++) {
      var v = (parts[i] || '').trim();
      if (v) return v;
    }
    return '';
  }

  var INTERACTIVE_ROLES = ['button', 'link', 'textbox', 'checkbox', 'radio',
                           'tab', 'menuitem', 'combobox', 'listbox', 'slider',
                           'searchbox', 'option', 'switch', 'spinbutton', 'treeitem',
                           'menuitemcheckbox', 'menuitemradio'];

  function isInteractive(el) {
    var t = el.tagName.toLowerCase();
    if (t === 'button' || t === 'a' || t === 'input' || t === 'textarea' ||
        t === 'select') return true;
    if (t === 'label') return !!drawnField(el);
    if (el.getAttribute('contenteditable') === 'true') return true;
    var r = (el.getAttribute('role') || '').toLowerCase();
    return r ? INTERACTIVE_ROLES.indexOf(r) >= 0 : false;
  }

  var vh = window.innerHeight, vw = window.innerWidth;

  // Whether a label's field gets a row of its own in this snapshot. Only then is the
  // label's row left out: a label for a hidden input (a styled checkbox) is the thing
  // to click, and one whose field lies outside the container is the only sign of it.
  function inScope(el) {
    for (var s = 0; s < searchRoots.length; s++) {
      if (searchRoots[s] === document || searchRoots[s].contains(el) ||
          searchRoots[s] === el.getRootNode()) return true;
    }
    return false;
  }
  function isListed(field) {
    try { if (!field.matches(CFG.selectors)) return false; } catch (e) { return false; }
    if (!inScope(field)) return false;
    var r = field.getBoundingClientRect();
    var hidden = (r.width < 1 || r.height < 1);
    if (!hidden && CFG.computed_style) {
      var cs = getComputedStyle(field);
      if (cs.display === 'none' || cs.visibility === 'hidden') hidden = true;
    }
    if (hidden && !CFG.include_hidden) return false;
    if (CFG.viewport_only &&
        (r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw)) return false;
    if (CFG.roles.length &&
        CFG.roles.indexOf((field.getAttribute('role') || implicitRole(field)).toLowerCase()) < 0) return false;
    if (CFG.name_contains && accName(field).toLowerCase().indexOf(CFG.name_contains) < 0) return false;
    return true;
  }

  // Where an element sits, for telling identical rows apart. Only the server uses it, and only
  // when two rows print the same: the nearest named region around the element, and the nearest
  // heading before it in document order.
  var CTX_MAX = 40;
  function clip(t) {
    t = (t || '').replace(/\s+/g, ' ').trim();
    return t.length > CTX_MAX ? t.slice(0, CTX_MAX - 3) + '...' : t;
  }
  var REGION_TAGS = ['fieldset', 'form', 'dialog', 'section', 'nav', 'aside'];
  var REGION_ROLES = ['region', 'group', 'radiogroup', 'form', 'dialog', 'alertdialog',
                      'tabpanel', 'navigation', 'complementary', 'search'];
  function regionName(n) {
    var a = (n.getAttribute('aria-label') || '').trim();
    if (a) return clip(a);
    var ids = (n.getAttribute('aria-labelledby') || '').trim();
    if (ids) {
      var root = n.getRootNode(), parts = [], list = ids.split(/\s+/);
      for (var i = 0; i < list.length; i++) {
        var x = root.getElementById ? root.getElementById(list[i]) : null;
        if (x) parts.push(x.innerText || x.textContent || '');
      }
      var joined = clip(parts.join(' '));
      if (joined) return joined;
    }
    if (n.tagName === 'FIELDSET') {
      for (var c = n.firstElementChild; c; c = c.nextElementSibling) {
        if (c.tagName === 'LEGEND') return clip(c.innerText || c.textContent);
      }
    }
    return '';
  }
  function ancestorLabel(el) {
    var n = el.parentElement || (el.getRootNode() && el.getRootNode().host) || null;
    for (var hops = 0; n && hops < 25; hops++) {
      var t = n.tagName.toLowerCase();
      var r = (n.getAttribute('role') || '').toLowerCase();
      if (REGION_TAGS.indexOf(t) >= 0 || REGION_ROLES.indexOf(r) >= 0) {
        var nm = regionName(n);
        if (nm) return nm;
      }
      n = n.parentElement || (n.getRootNode() && n.getRootNode().host) || null;
    }
    return '';
  }
  var HEADINGS = 'h1, h2, h3, h4, h5, h6, [role="heading"]';
  var headingCache = new Map();
  function headingsOf(root) {
    var h = headingCache.get(root);
    if (!h) {
      h = Array.prototype.slice.call(root.querySelectorAll(HEADINGS));
      headingCache.set(root, h);
    }
    return h;
  }
  // One card of a list holds its own heading, which may come after the button: "before it" named the card above.
  // A card is the nearest box around the element with exactly one heading in it, beside another box of the same kind.
  function cardHeading(el) {
    for (var n = el.parentElement, up = 0; n && n !== document.body && up < 8; n = n.parentElement, up++) {
      var held = n.querySelectorAll(HEADINGS);
      if (!held.length) continue;
      if (held.length > 1 || held[0].contains(el) || !held[0].getClientRects().length) return '';
      var sibs = n.parentElement ? n.parentElement.children : [];
      for (var i = 0; i < sibs.length && i < 60; i++) {
        if (sibs[i] !== n && sibs[i].tagName === n.tagName && sibs[i].getAttribute('class') === n.getAttribute('class')
            && sibs[i].querySelector(HEADINGS)) return clip(held[0].innerText || held[0].textContent);
      }
    }
    return '';
  }
  function headingBefore(el) {
    var own = cardHeading(el);
    if (own) return own;
    var list = headingsOf(el.getRootNode());
    var lo = 0, hi = list.length;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (list[mid] !== el && (list[mid].compareDocumentPosition(el) & 4)) lo = mid + 1;
      else hi = mid;
    }
    for (var i = lo - 1, steps = 0; i >= 0 && steps < 12; i--, steps++) {
      var h = list[i];
      if (h.contains(el) || !h.getClientRects().length) continue;
      var t = clip(h.innerText || h.textContent);
      if (t) return t;
    }
    return '';
  }

  // A custom list with no ARIA: a field has the focus (or says aria-expanded), and a
  // positioned box right beside it holds rows that show the pointer cursor. Narrow on
  // purpose: no such field, no such box, no rows.
  var INFER_CAP = CFG.marks ? 1e6 : 60;     // marks need the box of every one: only the budget limits them
  function isTextual(n) {
    if (!n || n.nodeType !== 1) return false;
    var t = n.tagName.toLowerCase();
    if (t === 'textarea') return true;
    if (t === 'input') {
      var ty = (n.getAttribute('type') || 'text').toLowerCase();
      return ['text', 'search', 'email', 'tel', 'url', 'number', ''].indexOf(ty) >= 0;
    }
    if (n.getAttribute('contenteditable') === 'true') return true;
    var r = (n.getAttribute('role') || '').toLowerCase();
    return r === 'combobox' || r === 'searchbox' || r === 'textbox';
  }
  function popupTriggers() {
    var acc = [];
    var a = document.activeElement;
    for (var d = 0; a && d < 8 && shadowOf(a) && shadowOf(a).activeElement; d++) a = shadowOf(a).activeElement;
    if (isTextual(a)) acc.push(a);
    for (var s = 0; s < searchRoots.length; s++) {
      var ex = searchRoots[s].querySelectorAll('[aria-expanded="true"]');
      for (var i = 0; i < ex.length; i++) {
        if (isTextual(ex[i]) && acc.indexOf(ex[i]) < 0) acc.push(ex[i]);
      }
    }
    return acc;
  }
  function popupBoxes(t) {
    var tr = t.getBoundingClientRect();
    if (tr.width < 1 || tr.height < 1) return [];
    var starts = [], found = [];
    var ctl = (t.getAttribute('aria-controls') || t.getAttribute('aria-owns') || '').split(/\s+/);
    for (var q = 0; q < ctl.length; q++) {
      var tgt = ctl[q] ? document.getElementById(ctl[q]) : null;
      if (tgt && !tgt.contains(t)) found.push(tgt);
    }
    var chain = t;
    for (var up = 0; up < 4 && chain.parentElement; up++) {
      var par = chain.parentElement;
      for (var k = par.firstElementChild; k; k = k.nextElementSibling) if (k !== chain) starts.push(k);
      chain = par;
    }
    if (document.body) {
      for (var b = document.body.firstElementChild; b; b = b.nextElementSibling) starts.push(b);
    }
    var seen = 0;
    for (var si = 0; si < starts.length && seen < 800; si++) {
      var queue = [[starts[si], 0]];
      while (queue.length && seen < 800) {
        var cur = queue.shift(), n = cur[0];
        seen++;
        var cs = getComputedStyle(n);
        if (cs.display === 'none' || cs.visibility === 'hidden') continue;
        if ((cs.position === 'absolute' || cs.position === 'fixed') && !n.contains(t) &&
            parseFloat(cs.opacity) !== 0) {
          var r = n.getBoundingClientRect();
          var below = r.top - tr.bottom, above = tr.top - r.bottom;
          if (r.width >= 8 && r.height >= 8 && r.right >= tr.left && r.left <= tr.right &&
              ((below >= -tr.height && below <= 40) || (above >= -tr.height && above <= 40))) {
            if (found.indexOf(n) < 0) found.push(n);
            continue;
          }
        }
        if (cur[1] < 3) {
          for (var ch = n.firstElementChild; ch; ch = ch.nextElementSibling) queue.push([ch, cur[1] + 1]);
        }
      }
    }
    return found;
  }
  var ROW_INNER = 'button, a[href], input, select, textarea, [role="button"], [role="link"], ' +
                  '[role="option"], [role="menuitem"]';
  function popupRows(box) {
    var rows = [];
    (function walk(node, depth) {
      for (var c = node.firstElementChild; c; c = c.nextElementSibling) {
        var tg = c.tagName.toLowerCase();
        if (tg === 'script' || tg === 'style' || tg === 'svg') continue;
        var cr = c.getBoundingClientRect();
        if (cr.width < 1 || cr.height < 1) continue;
        var cs = getComputedStyle(c);
        if (cs.display === 'none' || cs.visibility === 'hidden') continue;
        var txt = (c.innerText || '').trim();
        if (!txt) continue;
        if (c.matches(CFG.selectors)) continue;
        var unit = cs.cursor === 'pointer' && txt.length <= 200 && !c.querySelector(ROW_INNER);
        if (unit && txt.indexOf('\n') >= 0) {
          var texted = 0;
          for (var g = c.firstElementChild; g; g = g.nextElementSibling) {
            if ((g.innerText || '').trim()) texted++;
          }
          if (texted >= 2) unit = false;
        }
        if (unit) { rows.push(c); continue; }
        if (depth < 4) {
          var before = rows.length;
          walk(c, depth + 1);
          if (rows.length === before && cs.cursor === 'pointer' && txt.length <= 200 &&
              !c.querySelector(ROW_INNER)) rows.push(c);
        }
      }
    })(box, 0);
    return rows;
  }
  function inferredRows() {
    var acc = [];
    var trig = popupTriggers();
    for (var t = 0; t < trig.length; t++) {
      var boxes = popupBoxes(trig[t]);
      for (var b = 0; b < boxes.length; b++) {
        var rows = popupRows(boxes[b]);
        for (var i = 0; i < rows.length; i++) {
          if (acc.indexOf(rows[i]) < 0 && inScope(rows[i])) acc.push(rows[i]);
        }
      }
    }
    return acc;
  }
  var useSet = (typeof Set === 'function');
  var setSeen = useSet ? new Set() : null;
  var arrSeen = useSet ? null : [];
  var kept = [];
  var inferredKept = 0;
  var clickKept = 0;

  // Elements that act as buttons with no role and no tabindex (a checkbox drawn as a <div>, the
  // tiles of an image grid). Found from what a person sees: the pointer cursor on an element whose
  // parent does not show it, or an onclick attribute or property. Listed as role=clickable? so the
  // reader knows the role was guessed. Not looked for inside anything the selectors already list as
  // an interactive element, and not for a large box (over 40% of the viewport) or one that holds
  // interactive elements or three or more alike pointer children: those are containers, and the
  // scan goes on inside them, so a grid of 16 tiles is 16 rows and never its wrapper.
  var CLICK_CAP = CFG.marks ? 1e6 : 60, CLICK_SCAN = 40000, CLICK_CANDIDATES = CFG.marks ? 2000 : 500;
  var CLICK_OWNER = 'button, a, select, textarea, label, [role="button"], [role="link"], ' +
    '[role="checkbox"], [role="radio"], [role="tab"], [role="menuitem"], [role="option"], ' +
    '[role="switch"], [role="treeitem"], [role="menuitemcheckbox"], [role="menuitemradio"], ' +
    '[role="combobox"], [role="slider"], [role="searchbox"], [role="spinbutton"], ' +
    '[role="textbox"], [contenteditable="true"], input:not([type="hidden"])';
  var CLICK_SKIP = {script: 1, style: 1, noscript: 1, template: 1, head: 1, meta: 1,
                    link: 1, title: 1, html: 0};
  function alreadySeen(el) { return useSet ? setSeen.has(el) : arrSeen.indexOf(el) >= 0; }
  function alikePointerChildren(el) {
    var n = 0, sig = '';
    for (var c = el.firstElementChild; c; c = c.nextElementSibling) {
      var cr = c.getBoundingClientRect();
      if (cr.width < 8 || cr.height < 8) continue;
      if (getComputedStyle(c).cursor !== 'pointer') return false;
      var s = c.tagName + '.' + (c.getAttribute('class') || '');
      if (n && s !== sig) return false;
      sig = s; n++;
    }
    return n >= 3;
  }
  // Marks only: elements with a listener for a press (refs._hand_over_listeners) and those that can be dragged.
  var HEARD = CFG.marks && typeof __mcpHeard !== 'undefined' ? __mcpHeard : null;
  // jQuery UI and dnd-kit move elements without the draggable attribute and mark them in these ways.
  function draggable(el) {
    return el.getAttribute('draggable') === 'true' ||
      el.matches('.ui-sortable-handle, .ui-draggable-handle, [aria-roledescription="sortable"], [aria-roledescription="draggable"]');
  }
  // Marks take a narrow button too: a "-" of 6.7 by 22 px beside a wide "+".
  function bigEnough(r) {
    return (r.width >= 8 && r.height >= 8) ||
      (!!CFG.marks && Math.min(r.width, r.height) >= 5 && r.width * r.height >= 100);
  }
  function clickableRows() {
    var cand = [], visited = 0, cut = false, vArea = Math.max(1, vw * vh);
    for (var s = 0; s < searchRoots.length && !cut; s++) {
      var stack = [];
      for (var c0 = searchRoots[s].lastElementChild; c0; c0 = c0.previousElementSibling) stack.push([c0, false]);
      while (stack.length) {
        var item = stack.pop(), el = item[0], pc = item[1];
        if (item.length > 2) {      // back from what is inside a listener's element: it is the target only if nothing in it is
          if (cand.length === item[2]) cand.push(el);
          continue;
        }
        if (++visited > CLICK_SCAN) { cut = true; break; }
        var tag = el.tagName.toLowerCase();
        if (CLICK_SKIP[tag]) continue;
        var cs = getComputedStyle(el);
        if (cs.display === 'none') continue;
        if (el.matches(CLICK_OWNER)) continue;
        var ptr = cs.cursor === 'pointer' && cs.pointerEvents !== 'none';
        var listed = alreadySeen(el);
        var covered = ptr && (pc || listed);
        if (!listed && !pc && tag !== 'body' && tag !== 'html' &&
            (ptr || el.hasAttribute('onclick') || typeof el.onclick === 'function')) {
          var r = el.getBoundingClientRect();
          if (bigEnough(r) && cs.visibility !== 'hidden' &&
              parseFloat(cs.opacity) !== 0 && r.width * r.height <= 0.4 * vArea &&
              !el.querySelector(ROW_INNER) && !alikePointerChildren(el)) {
            // Those above the view must not use up the candidates of a long grid that is scrolled down.
            if (CFG.marks && (r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw)) continue;
            if (cand.length >= CLICK_CANDIDATES) { cut = true; break; }
            cand.push(el);
            continue;
          }
        }
        if (CFG.marks && !listed && !pc && tag !== 'body' && tag !== 'html' && ((HEARD && HEARD.has(el)) || draggable(el))) {
          var h = el.getBoundingClientRect();
          if (bigEnough(h) && cs.visibility !== 'hidden' && cs.pointerEvents !== 'none' &&
              parseFloat(cs.opacity) !== 0 && h.width * h.height <= 0.4 * vArea &&
              h.bottom >= 0 && h.top <= vh && h.right >= 0 && h.left <= vw) {
            if (cand.length >= CLICK_CANDIDATES) { cut = true; break; }
            if (draggable(el)) cand.push(el);       // a card is moved as a whole, whatever buttons it holds
            else if (!el.querySelector(ROW_INNER)) stack.push([el, pc, cand.length]);
          }
        }
        for (var ch = el.lastElementChild; ch; ch = ch.previousElementSibling) stack.push([ch, covered]);
      }
    }
    out.click_scan_cut = cut ? 1 : 0;
    var inView = [], rest = [];
    for (var i = 0; i < cand.length; i++) {
      var b = cand[i].getBoundingClientRect();
      (b.bottom < 0 || b.top > vh || b.right < 0 || b.left > vw ? rest : inView).push(cand[i]);
    }
    return inView.concat(rest);
  }
  function clickableName(el, entry) {
    if (entry.text || entry.aria || entry.alt) return;
    var img = el.querySelector('img[alt]:not([alt=""])');
    if (img) { entry.alt = img.getAttribute('alt'); return; }
    var lab = el.querySelector('[aria-label], [title]');
    if (lab) entry.aria = lab.getAttribute('aria-label') || lab.getAttribute('title') || '';
  }

  // Page masks: an element inside a part the person hid is not listed and gets no ref.
  function maskedEl(el) {
    var sels = CFG.mask_sels;
    for (var p = el; p; p = (p.parentNode && p.parentNode.nodeType === 11) ? p.parentNode.host : p.parentNode) {
      if (p.nodeType !== 1) continue;
      for (var m = 0; m < sels.length; m++) {
        try { if (p.matches(sels[m])) return true; } catch (e) { return true; }
      }
    }
    return false;
  }

  // Whether the middle of the part in view belongs to another element: a dialog over the page, a sticky bar.
  function coveredAt(el, r) {
    var x = (Math.max(r.left, 0) + Math.min(r.right, vw)) / 2, y = (Math.max(r.top, 0) + Math.min(r.bottom, vh)) / 2;
    var top = el.getRootNode().elementFromPoint(x, y);
    if (!top) return x >= 0 && y >= 0 && x < vw && y < vh;
    for (var n = top; n; n = n.parentNode || n.host) if (n === el) return false;
    var label = top.closest && top.closest('label');
    if (label && label.control === el) return false;
    var rects = el.getClientRects();        // a link broken over two lines: its middle may be between them
    for (var i = 0; rects.length > 1 && i < rects.length; i++) {
      top = el.getRootNode().elementFromPoint((rects[i].left + rects[i].right) / 2, (rects[i].top + rects[i].bottom) / 2);
      if (top && (top === el || el.contains(top))) return false;
    }
    return true;
  }

  function consider(el, inferred) {
    if (CFG.mask_sels && CFG.mask_sels.length && maskedEl(el)) { out.masked = (out.masked || 0) + 1; return; }
    out.matched++;
    var r = el.getBoundingClientRect();
    var hidden = (r.width < 1 || r.height < 1);
    if (!hidden && CFG.computed_style) {
      var cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') hidden = true;
    }
    if (hidden) {
      out.hidden_skipped++;
      if (!CFG.include_hidden) return;
    }
    if (CFG.viewport_only &&
        (r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw)) {
      out.offscreen_skipped++;
      return;
    }
    out.measured++;
    if (CFG.marks) {        // screenshot(marks=True): only what a click can reach
      if (!inferred && !isInteractive(el)) return;
    }

    // An inferred row has no ARIA role: it is printed as role=option? (a row of an open list) or
    // role=clickable? (a pointer element with no role) so the reader knows it was guessed, and
    // filtered as an option or as clickable.
    var role = inferred === 'clickable' ? (CFG.marks && draggable(el) ? 'draggable' : 'clickable?') : inferred ? 'option?' : (el.getAttribute('role') || '');
    var irole = inferred ? '' : implicitRole(el);
    if (!inferred && CFG.fold_labels && el.tagName === 'LABEL' && el.control &&
        CFG.roles.indexOf('label') < 0 && isListed(el.control)) {
      out.excluded.label++;
      return;
    }
    var nm = accName(el);

    if (CFG.drop_unnamed_decorative && !inferred && !isInteractive(el) && !nm) {
      out.excluded.unnamed_decorative++;
      return;
    }
    if (CFG.roles.length) {
      var rl = inferred === 'clickable' ? 'clickable' : inferred ? 'option' : (role || irole).toLowerCase();
      var stands = inferred ? null : drawnField(el);
      if (CFG.roles.indexOf(rl) < 0 && !(stands && CFG.roles.indexOf(implicitRole(stands).toLowerCase()) >= 0)) { out.excluded.role++; return; }
    }
    if (CFG.name_contains &&
        nm.toLowerCase().indexOf(CFG.name_contains) < 0) {
      out.excluded.name++;
      return;
    }
    if (inferred === 'clickable') {
      if (clickKept >= CLICK_CAP) { out.excluded.clickable_cap++; return; }
    } else if (inferred && inferredKept >= INFER_CAP) {
      out.excluded.inferred_cap++;
      return;
    }

    out.eligible++;
    if (CFG.budget !== null && kept.length >= CFG.budget) {
      out.omitted++;
      out.truncated = true;
      return;
    }
    if (inferred === 'clickable') { clickKept++; out.inferred_click++; }
    else if (inferred) { inferredKept++; out.inferred++; }

    var entry;
    if (CFG.minimal) {
      entry = {
        tag: el.tagName.toLowerCase(),
        text: (el.innerText || safeValue(el) || '').trim().slice(0, CFG.text_cap)
      };
    } else {
      entry = {
        tag: el.tagName.toLowerCase(),
        role: role,
        text: (el.innerText || safeValue(el) || '').trim().slice(0, CFG.text_cap),
        type: el.getAttribute('type') || '',
        label: labelOf(el).slice(0, CFG.text_cap),
        name: el.getAttribute('name') || '',
        placeholder: el.getAttribute('placeholder') || '',
        aria: el.getAttribute('aria-label') || '',
        alt: el.getAttribute('alt') || '',
        href: el.tagName === 'A' ? (el.href || '').slice(0, 500) : '',
        checked: el.checked || false,
        disabled: el.disabled || false
      };
      var field = drawnField(el);
      if (field) {
        entry.type = field.type;
        entry.checked = field.checked;
        entry.disabled = field.disabled;
        entry.aria = entry.aria || (entry.text ? '' : field.getAttribute('aria-label') || '');
      }
      entry.beside = besideOf(el).slice(0, CFG.text_cap);
      if (irole !== 'heading') {
        entry._ca = ancestorLabel(el);
        entry._ch = headingBefore(el);
      }
    }
    if (CFG.marks && coveredAt(el, r)) entry._covered = true;
    if (inferred === 'clickable') {
      clickableName(el, entry);
      entry.at = Math.round(r.left + r.width / 2) + ',' + Math.round(r.top + r.height / 2);
    }
    if (entry.label && (entry.label === entry.aria || entry.label === entry.text)) entry.label = '';
    if (hidden) entry.hidden = true;
    if (el.getRootNode() !== document) entry.shadow = true;
    kept.push([el, entry]);
  }

  function firstSight(el) {
    // Overlapping containers can hand back the same element twice; counting
    // it twice would inflate every number in the report.
    if (setSeen) { if (setSeen.has(el)) return false; setSeen.add(el); }
    else { if (arrSeen.indexOf(el) >= 0) return false; arrSeen.push(el); }
    return true;
  }

  for (var ri = 0; ri < searchRoots.length; ri++) {
    var els = searchRoots[ri].querySelectorAll(CFG.selectors);
    for (var i = 0; i < els.length; i++) {
      if (firstSight(els[i])) consider(els[i], false);
    }
  }
  if (CFG.infer_popups) {
    var guessed = inferredRows();
    for (var gi = 0; gi < guessed.length; gi++) {
      if (firstSight(guessed[gi])) consider(guessed[gi], 'option');
    }
  }
  if (CFG.infer_clickable) {
    var tiles = clickableRows();
    for (var ti = 0; ti < tiles.length; ti++) {
      if (firstSight(tiles[ti])) consider(tiles[ti], 'clickable');
    }
  }

  // What a later changes_only snapshot compares besides the printed row: a textarea's or
  // select's current value (their innerText is the default text or every option), the ARIA
  // states, and the page's own text, so that an error or a status line that appeared is named.
  // Nothing here is printed by a plain snapshot.
  function stateOf(el, entry) {
    var t = el.tagName;
    var ty = (el.getAttribute('type') || '').toLowerCase();
    if (t === 'SELECT') {
      entry._v = Array.prototype.map.call(el.selectedOptions, function (o) { return o.text; }).join(', ');
    } else if (t === 'TEXTAREA' || (t === 'INPUT' && ty !== 'checkbox' && ty !== 'radio')) {
      entry._v = ty === 'password' ? (el.value ? el.value.length + ' characters (hidden)' : '') : el.value;
    }
    var states = {_x: 'aria-expanded', _ck: 'aria-checked', _se: 'aria-selected',
                  _pr: 'aria-pressed', _in: 'aria-invalid'};
    for (var key in states) entry[key] = el.getAttribute(states[key]) || '';
  }
  for (var si = 0; si < kept.length; si++) stateOf(kept[si][0], kept[si][1]);

  var TEXT_CAP = 200000, textLeft = TEXT_CAP;
  function textOf(node) {
    if (node.nodeType === 9) node = node.body || node.documentElement;
    if (!node) return '';
    if (node.nodeType === 11) return Array.prototype.map.call(node.children, textOf).join('\n');
    if (!(CFG.mask_sels && CFG.mask_sels.length)) {
      return node.tagName === 'STYLE' || node.tagName === 'SCRIPT' ? '' : (node.innerText || '');
    }
    // A page with masks: text node by text node, so that nothing inside a hidden part is read.
    var acc = [], walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT), n;
    while ((n = walker.nextNode())) {
      var p = n.parentElement;
      if (!p || p.closest('script, style') || maskedEl(p) || !p.checkVisibility()) continue;
      acc.push(n.nodeValue);
    }
    return acc.join('\n');
  }
  function linesOf(nodes) {
    var acc = [];
    for (var i = 0; i < nodes.length; i++) {
      var parts = textOf(nodes[i]).split('\n');
      for (var j = 0; j < parts.length; j++) {
        var line = parts[j].replace(/\s+/g, ' ').trim();
        if (!line) continue;
        if (line.length > textLeft) { out.text_cut = true; return acc; }
        textLeft -= line.length;
        acc.push(line);
      }
    }
    return acc;
  }
  var live = [];
  for (var lr = 0; lr < searchRoots.length; lr++) {
    var found_live = searchRoots[lr].querySelectorAll(
      '[role="alert"], [role="status"], [role="alertdialog"], [aria-live]:not([aria-live="off"])');
    for (var lv = 0; lv < found_live.length; lv++) {
      if (found_live[lv].getClientRects().length) live.push(found_live[lv]);
    }
  }
  out.lines = linesOf(roots);
  for (var sr2 = 0; sr2 < searchRoots.length; sr2++) {
    if (searchRoots[sr2].nodeType === 11) out.lines = out.lines.concat(linesOf([searchRoots[sr2]]));
  }
  textLeft = TEXT_CAP;
  out.live = linesOf(live);

  for (var k = 0; k < kept.length; k++) {
    var e = kept[k][1];
    var clean = {};
    var keys = Object.keys(e);
    for (var j = 0; j < keys.length; j++) {
      var kk = keys[j], v = e[kk];
      if (v !== '' && v !== false && v !== undefined && v !== null) clean[kk] = v;
    }
    out.elements.push(clean);
  }
  out.returned = out.elements.length;

  var owners = [];
  if (CFG.include_frames) {
    var ownerRoots = deepRoots(document);
    for (var o = 0; o < ownerRoots.length; o++) {
      var fr = ownerRoots[o].querySelectorAll('iframe, frame');
      for (var f = 0; f < fr.length; f++) owners.push(fr[f]);
    }
    if (!CFG.minimal) {
      out.owner_ctx = owners.map(function (ow) { return [ancestorLabel(ow), headingBefore(ow)]; });
    }
  }
  return {
    json: JSON.stringify(out),
    els: kept.map(function (pair) { return pair[0]; }),
    owners: owners
  };
})()"""


def _mode_config(mode: str) -> dict:
    if mode == "fast":
        return {
            "selectors": SNAPSHOT_SELECTORS_FAST,
            "computed_style": False,
            "drop_unnamed_decorative": False,
            "minimal": True,
            "text_cap": 80,
            "force_viewport": False,
        }
    if mode == "interactive_compact":
        return {
            "selectors": SNAPSHOT_SELECTORS_FULL,
            "computed_style": True,
            # The admin page in the field report returned ~190 elements, dozens
            # of them nameless <img alt=""> that no caller can act on. They are
            # dropped here and counted, never silently.
            "drop_unnamed_decorative": True,
            # A label whose field has its own row is named on that row instead.
            "fold_labels": True,
            "infer_popups": True,
            "infer_clickable": True,
            "minimal": False,
            "text_cap": 80,
            "force_viewport": False,
        }
    if mode == "viewport":
        return {
            "selectors": SNAPSHOT_SELECTORS_FULL,
            "computed_style": True,
            "drop_unnamed_decorative": False,
            "fold_labels": True,
            "infer_popups": True,
            "infer_clickable": True,
            "minimal": False,
            "text_cap": 100,
            "force_viewport": True,
        }
    return {
        "selectors": SNAPSHOT_SELECTORS_FULL,
        "computed_style": True,
        "drop_unnamed_decorative": False,
        "infer_popups": True,
        "infer_clickable": True,
        "minimal": False,
        "text_cap": 100,
        "force_viewport": False,
    }


def normalize_roles(role: str | None) -> list[str]:
    """Split a comma/space separated role filter into a lowercase list."""
    if not role:
        return []
    parts = [p.strip().lower() for p in role.replace(" ", ",").split(",")]
    return [p for p in parts if p]


def snapshot_options(
    mode: str = "interactive_compact",
    container_selector: str | None = None,
    viewport_only: bool = False,
    role: str | None = None,
    name_contains: str | None = None,
    include_hidden: bool = False,
    max_elements: int = 100,
    include_frames: bool = True,
) -> dict:
    """Resolve tool arguments into the config the snapshot script runs on."""
    mode = mode if mode in SNAPSHOT_MODES else "interactive_compact"
    cfg = _mode_config(mode)
    return {
        "mode": mode,
        "selectors": cfg["selectors"],
        "computed_style": cfg["computed_style"],
        "drop_unnamed_decorative": cfg["drop_unnamed_decorative"],
        "fold_labels": cfg.get("fold_labels", False),
        "infer_popups": cfg.get("infer_popups", False),
        "infer_clickable": cfg.get("infer_clickable", False),
        "minimal": cfg["minimal"],
        "text_cap": cfg["text_cap"],
        "container": container_selector or "",
        "viewport_only": bool(viewport_only) or cfg["force_viewport"],
        "roles": normalize_roles(role),
        "name_contains": (name_contains or "").strip().lower(),
        "include_hidden": bool(include_hidden),
        "max_elements": max(0, int(max_elements or 0)),
        "include_frames": bool(include_frames),
    }


def build_snapshot_js(options: dict, budget: int | None = None) -> str:
    """Render the snapshot IIFE for one frame.

    ``budget`` is how many elements this frame may still return: max_elements
    applies to the whole page, so each frame gets what the earlier ones left.
    None means uncapped. Elements past it are still counted as omitted.
    """
    return _SNAPSHOT_JS_TEMPLATE.replace(
        "__CFG__", json.dumps({**options, "budget": budget})
    )


def snapshot_scope_signature(options: dict) -> str:
    """Identity of an option set, used to scope the diff_from_last cache.

    A compact snapshot and a full snapshot of the same tab measure different
    element sets. Comparing their hashes under one key would report "unchanged"
    for a call that would in fact have returned a different list — so the cache
    is keyed by target AND by this signature.
    """
    keys = (
        "mode", "container", "viewport_only", "roles", "name_contains",
        "include_hidden", "max_elements", "include_frames",
    )
    payload = json.dumps({k: options.get(k) for k in keys}, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def describe_scope(options: dict) -> str:
    """Human-readable one-liner naming every filter that was applied."""
    bits = []
    if options.get("container"):
        bits.append(f'container="{options["container"]}"')
    if options.get("viewport_only"):
        bits.append("viewport only")
    if options.get("roles"):
        bits.append("role in [" + ",".join(options["roles"]) + "]")
    if options.get("name_contains"):
        bits.append(f'name contains "{options["name_contains"]}"')
    if options.get("include_hidden"):
        bits.append("hidden included")
    if not options.get("include_frames", True):
        bits.append("main frame only")
    cap = options.get("max_elements") or 0
    bits.append(f"max_elements={cap}" if cap else "max_elements=0 (no cap)")
    return " · ".join(bits)


def format_counts(counts: dict, options: dict) -> list[str]:
    """Render the measured/returned/omitted accounting as report lines.

    Every number here comes from the single DOM walk that produced the element
    list. An omitted element is one that was measured and passed every filter
    and still did not make the cap — it is never conflated with one that was
    filtered out, because the caller's next move differs: raise max_elements
    versus relax the filter.
    """
    lines = []
    lines.append(
        "Counts: matched {matched} · measured {measured} · eligible {eligible} "
        "· returned {returned} · omitted {omitted}".format(
            matched=counts.get("matched", 0),
            measured=counts.get("measured", 0),
            eligible=counts.get("eligible", 0),
            returned=counts.get("returned", 0),
            omitted=counts.get("omitted", 0),
        )
    )
    excluded = counts.get("excluded") or {}
    parts = []
    if excluded.get("unnamed_decorative"):
        parts.append(
            f"{excluded['unnamed_decorative']} unnamed decorative "
            f"(non-interactive, no accessible name — mode=\"full\" keeps them)"
        )
    if excluded.get("label"):
        parts.append(
            f"{excluded['label']} label row(s), shown as label=\"...\" on their field"
        )
    if excluded.get("inferred_cap"):
        parts.append(
            f"{excluded['inferred_cap']} more row(s) of the open list past the first 60 "
            f"(type to narrow the list, or use name_contains)"
        )
    if excluded.get("clickable_cap"):
        parts.append(
            f"{excluded['clickable_cap']} more clickable? row(s) past the first 60 "
            f"(container_selector, role or name_contains narrows them)"
        )
    if excluded.get("role"):
        parts.append(f"{excluded['role']} by role filter")
    if excluded.get("name"):
        parts.append(f"{excluded['name']} by name filter")
    if parts:
        lines.append("Excluded: " + " · ".join(parts))
    skipped = []
    if counts.get("hidden_skipped"):
        state = "counted, included" if options.get("include_hidden") else "skipped"
        skipped.append(f"{counts['hidden_skipped']} not rendered ({state})")
    if counts.get("offscreen_skipped"):
        skipped.append(f"{counts['offscreen_skipped']} outside viewport")
    if skipped:
        lines.append("Not measured: " + " · ".join(skipped))
    if counts.get("truncated"):
        lines.append(
            f"TRUNCATED: {counts.get('omitted', 0)} eligible element(s) were not "
            f"returned because max_elements={options.get('max_elements')} — raise "
            f"it or narrow with container_selector/role/name_contains to see them."
        )
    if counts.get("inferred"):
        lines.append(
            f"Inferred: {counts['inferred']} row(s) marked role=option? come from an open list with "
            f"no ARIA roles (guessed from the pointer cursor); click(ref) works on them."
        )
    if counts.get("inferred_click"):
        lines.append(
            f"Inferred: {counts['inferred_click']} row(s) marked role=clickable? have no role or tabindex; "
            f"they show a pointer cursor its parent lacks, or an onclick handler (guessed, not "
            f"confirmed as listeners), and at= is the middle of each. click(ref) works on them."
        )
    if counts.get("click_scan_cut"):
        lines.append(
            "Clickable scan: stopped early (a very large page); clickable? rows past that point "
            "are not listed. Scope with container_selector."
        )
    if counts.get("unresolved"):
        lines.append(
            f"Unresolved: {counts['unresolved']} element(s) disappeared while being "
            f"measured and got no ref."
        )
    frames = counts.get("frames") or {}
    walked = frames.get("walked") or []
    scoped = bool((counts.get("container") or {}).get("requested"))
    if len(walked) > 1:
        listed = " · ".join(
            f"{f['label']}={_frame_hint(f['url'])}" for f in walked if f["label"] != "main"
        )
        lines.append(f"Frames: {len(walked)} measured ({listed})")
        # "measured" with no element in it reads as an empty frame. A payment field keeps its
        # input in a closed shadow root, which no script can enter, so say that it may be that.
        blank = [f for f in walked
                 if f["label"] != "main" and "matched" in f and not f["matched"]]
        if blank and not scoped:
            # Closed shadow roots are read since 0.25.1, so the usual reason now is a frame that
            # had not drawn its field yet: right after "Card" was chosen on a checkout, the expiry
            # frame was empty and the note sent an agent to mouse_click_xy instead of a second look.
            loading = [f["label"] for f in blank
                       if f.get("ready_state") and f["ready_state"] != "complete"]
            note = (f"Frames with nothing readable: {', '.join(f['label'] for f in blank)}. "
                    f"Each was empty when measured")
            if loading:
                note += f" ({', '.join(loading)} still loading)"
            note += (": a frame may not have drawn its field yet, so wait_for(frame_url=...) or "
                     "wait a moment and snapshot again. If it stays empty, its content is out of "
                     "reach of the snapshot; use it by position: mouse_click_xy on the iframe, "
                     "then type_text.")
            lines.append(note)
    if not scoped and not counts.get("matched") and not frames.get("failed"):
        lines.append(
            "Nothing matched on this page at all. A single-page app that has not rendered yet "
            "looks like this: wait_for(text=...) or wait_for(selector=...), then snapshot again."
        )
    if scoped and not counts.get("matched") and (counts.get("container") or {}).get("found", True):
        lines.append(
            "Nothing in this part has a role or tag that marks a control. One that only a script listens on (a bare "
            "\"+\") is not found here: screenshot(marks=True) numbers each that has a listener of its own, and click_text presses one by its text."
        )
    if counts.get("closed_roots"):
        lines.append(
            f"Closed shadow roots: {counts['closed_roots']} read through the browser's DOM "
            f"domain (no script can open them); their elements carry refs like any other."
        )
    if frames.get("gone"):
        lines.append(
            f"Frames gone: {frames['gone']} detached between being listed and being read "
            f"(removed by the page; nothing to measure there)."
        )
    ads = frames.get("ads") or {}
    if ads:
        top = sorted(ads.items(), key=lambda kv: (-kv[1], kv[0]))
        shown = " · ".join(f"{host} {n}" for host, n in top[:6])
        more = f" · {len(top) - 6} more host(s)" if len(top) > 6 else ""
        lines.append(
            f"Ad and tracker frames: {sum(ads.values())} not walked ({shown}{more}). Their host is on "
            f"the server's fixed ad list; captcha, payment and 3-D Secure frames are never on it. "
            f"list_frames shows them."
        )
    if frames.get("failed"):
        detail = " · ".join(f"{f['url'][:60]}: {f['error']}" for f in frames["failed"])
        lines.append(
            f"Frames NOT measured: {len(frames['failed'])} — their content is missing "
            f"from this list, not absent from the page ({detail})"
        )
    if frames.get("skipped"):
        lines.append(
            f"Frames NOT measured: {frames['skipped']} past the limit of "
            f"{frames.get('limit')} — narrow with include_frames=False or list_frames."
        )
    container = counts.get("container") or {}
    if container.get("requested"):
        if not container.get("found"):
            lines.append(
                f"Container: NO element matched \"{container.get('selector')}\" — "
                f"nothing was measured (this is an empty scope, not an empty page)."
            )
        else:
            line = (f"Container: {container.get('matched')} element(s) matched "
                    f"\"{container.get('selector')}\"")
            # The selector applies in every frame. `main` on a checkout matched the page's own
            # <main> and nothing inside the card frames, and "Frames: 7 measured" with none of
            # their fields listed read as frames with nothing in them.
            scoped_frames = [f for f in walked if "scope_matched" in f]
            missed = [f["label"] for f in scoped_frames if not f["scope_matched"]]
            if len(scoped_frames) > 1 and missed:
                hit = [f["label"] for f in scoped_frames if f["scope_matched"]]
                line += (f" (in {', '.join(hit)}). It matched nothing in {', '.join(missed)}, "
                         f"so no element of those frames is listed: the selector applies in "
                         f"every frame. Leave container_selector out, or narrow with "
                         f"role/name_contains, to list them.")
            lines.append(line)
    return lines
