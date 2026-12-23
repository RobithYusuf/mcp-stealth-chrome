"""paste_text with html: a trusted paste or drop into a rich editor, free of browser imports.

A synthetic ClipboardEvent is untrusted (isTrusted false) and an editor that reads the clipboard
data of a paste (ProseMirror, TipTap, Lexical, Quill) may drop it. Two trusted ways were measured
on Chrome 159 headless:

- paste: a one-shot capturing `copy` listener on the window fills the clipboard data with the
  html and plain text (the page's own copy handlers never see that event), a real Meta/Ctrl+C
  with commands=["copy"] runs it, then a real Meta/Ctrl+V with commands=["paste"] gives the
  editor a trusted paste event whose clipboardData holds text/html. Headless Chrome keeps that
  clipboard inside the process: the macOS pasteboard did not change. A headed browser writes the
  person's own system clipboard, so the tool never takes this way there.
- drop: Input.dispatchDragEvent with a text/html item gives the editor a trusted drop. It uses
  no clipboard at all, so it is the way in a headed browser.

The functions here build the in-page scripts and judge the read-back.
"""
from __future__ import annotations

import json
from typing import Optional

# Tags that say nothing about formatting: a pasted paragraph may merge into the one the caret is in.
NEUTRAL_TAGS = frozenset({"html", "head", "body", "p", "div", "span", "meta", "style", "br", "script"})

_COUNTS = """const counts = (root) => {
    const out = {};
    for (const n of root.querySelectorAll('*')) { const t = n.tagName.toLowerCase(); out[t] = (out[t] || 0) + 1; }
    return out;
  };"""

# Focus the editing host (or the field), optionally select everything in it, and arm recorders.
ARM_JS = """function() {
  const html = %(html)s, text = %(text)s, mode = %(mode)s, replace = %(replace)s;
  let host = this;
  const field = host.tagName === 'INPUT' || host.tagName === 'TEXTAREA';
  if (!field) while (host.parentElement && host.parentElement.isContentEditable) host = host.parentElement;
  %(counts)s
  host.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
  host.focus();
  const asked = new DOMParser().parseFromString(html, 'text/html').body;
  const plain = text !== '' ? text : asked.textContent;
  if (replace) {
    if (field) host.select();
    else {
      const sel = window.getSelection(), range = document.createRange();
      range.selectNodeContents(host); sel.removeAllRanges(); sel.addRange(range);
    }
  }
  const st = {copy: null, paste: null, drop: null, rm: []};
  const on = (name, fn) => { window.addEventListener(name, fn, true); st.rm.push(() => window.removeEventListener(name, fn, true)); };
  if (mode === 'paste') on('copy', function(e) {
    e.stopImmediatePropagation(); e.preventDefault();
    if (html) e.clipboardData.setData('text/html', html);
    e.clipboardData.setData('text/plain', plain);
    st.copy = {trusted: e.isTrusted};
  });
  on('paste', function(e) {
    const cd = e.clipboardData;
    st.paste = {trusted: e.isTrusted, types: [...cd.types], html: cd.getData('text/html').length, plain: cd.getData('text/plain').length};
    setTimeout(() => { st.paste.prevented = e.defaultPrevented; }, 0);
  });
  on('drop', function(e) {
    st.drop = {trusted: e.isTrusted, types: [...e.dataTransfer.types]};
    setTimeout(() => { st.drop.prevented = e.defaultPrevented; }, 0);
  });
  window.__mcpRich = st;
  const r = host.getBoundingClientRect();
  return JSON.stringify({field, plain, asked: counts(asked),
    before: field ? {} : counts(host), beforeText: field ? host.value : host.innerText,
    x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 40), inView: r.width > 0 && r.height > 0});
}""" 


def arm_script(html: str, text: str, mode: str, replace: bool) -> str:
    return ARM_JS % {"html": json.dumps(html), "text": json.dumps(text), "mode": json.dumps(mode),
                     "replace": "true" if replace else "false", "counts": _COUNTS}


# What the editor holds now and what the recorders saw; removes the recorders.
READ_JS = """function() {
  let host = this;
  const field = host.tagName === 'INPUT' || host.tagName === 'TEXTAREA';
  if (!host.isConnected) { host = document.activeElement; }
  else if (!field) while (host.parentElement && host.parentElement.isContentEditable) host = host.parentElement;
  %(counts)s
  const st = window.__mcpRich || {};
  const out = {copy: st.copy || null, paste: st.paste || null, drop: st.drop || null,
    text: field ? host.value : host.innerText, counts: field ? {} : counts(host)};
  return JSON.stringify(out);
}""" % {"counts": _COUNTS}

DISARM_JS = """function() {
  const st = window.__mcpRich;
  if (st && st.rm) for (const f of st.rm) { try { f(); } catch (e) {} }
  delete window.__mcpRich;
  return true;
}"""


def norm(text: str) -> str:
    return " ".join(str(text).split())


def compare_tags(asked: dict, before: dict, after: dict, replace: bool) -> tuple[list[str], list[str]]:
    """(kept, lost) formatting tags: those the html carried, by count, against what the editor gained."""
    kept: list[str] = []
    lost: list[str] = []
    for tag, n in sorted(asked.items()):
        if tag in NEUTRAL_TAGS:
            continue
        gained = after.get(tag, 0) - (0 if replace else before.get(tag, 0))
        (kept if gained >= n else lost).append(tag)
    return kept, lost


def landed(plain: str, before_text: str, after_text: str, replace: bool) -> bool:
    """True when the editor's text holds the pasted text and, unless it replaced, is longer than before."""
    got = norm(after_text)
    if norm(plain) not in got:
        return False
    return replace or len(got) > len(norm(before_text)) or norm(plain) == ""


def describe(method: str, read: dict, kept: list[str], lost: list[str], is_field: bool) -> str:
    """The sentence for the result: what the page received and what the editor kept."""
    if method == "paste":
        ev = read.get("paste") or {}
        sent = (f"a trusted paste (real copy and paste key presses; the page's paste event had isTrusted="
                f"{str(ev.get('trusted')).lower()}, clipboardData types {','.join(ev.get('types') or [])})")
    else:
        ev = read.get("drop") or {}
        sent = (f"a trusted drop (Input.dispatchDragEvent; isTrusted={str(ev.get('trusted')).lower()}, "
                f"types {','.join(ev.get('types') or [])}; no clipboard used)")
    if is_field:
        fmt = "the field takes plain text only, so no formatting is kept"
    elif lost:
        fmt = f"the editor dropped {', '.join(lost)}" + (f"; it kept {', '.join(kept)}" if kept else "")
    elif kept:
        fmt = f"the editor kept {', '.join(kept)}"
    else:
        fmt = "the html carried no formatting tags to compare"
    return f"{sent}; {fmt}"


def wanted_mode(method: str, headless: bool) -> Optional[str]:
    """The way to use for method auto/paste/drop on this browser, or None for an unknown name."""
    if method == "auto":
        return "paste" if headless else "drop"
    return method if method in ("paste", "drop") else None
