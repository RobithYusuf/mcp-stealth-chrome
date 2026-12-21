"""JavaScript that reads what a page shows, open shadow roots included.

innerText and querySelectorAll stop at a shadow host, so an app drawn inside web components read as an empty page.
A page without shadow roots gives exactly its innerText.
"""
from __future__ import annotations

# (root) => the visible text under it. The text of each open shadow root follows the text around its host.
_VISIBLE_TEXT = r"""((root) => {
  const own = (n) => n.nodeType !== 11 ? (n.innerText || '') : Array.from(n.childNodes, c =>
    c.nodeType === 3 ? c.nodeValue.trim() : c.nodeType !== 1 || /^(STYLE|SCRIPT|TEMPLATE)$/.test(c.tagName) ? ''
      : getComputedStyle(c).display === 'none' ? '' : c.innerText || '').filter(Boolean).join('\n');
  const shown = (e) => {        // checkVisibility says no for display: contents, which shows its content
    while (e && e.nodeType === 1 && getComputedStyle(e).display === 'contents')
      e = e.parentElement || e.getRootNode().host;
    return !e || e.checkVisibility();
  };
  const read = (n) => {
    let text = own(n);
    const hosts = n.shadowRoot ? [n] : [];
    for (const e of n.querySelectorAll('*')) if (e.shadowRoot && shown(e)) hosts.push(e);
    for (const h of hosts) {
      const inner = read(h.shadowRoot);
      if (inner.trim()) text += (text.trim() ? '\n' : '') + inner;
    }
    return text;
  };
  return root ? read(root) : '';
})"""


def visible_text(root: str = "document.body") -> str:
    """A JavaScript expression: the visible text of the element `root` names, '' when there is none."""
    return f"{_VISIBLE_TEXT}({root})"


def deep_all(selector_js: str) -> str:
    """A JavaScript expression: every element matching the selector (a JS string), open shadow roots included."""
    return ("((s) => { const out = []; const go = (r) => { out.push(...r.querySelectorAll(s));"
            " for (const e of r.querySelectorAll('*')) if (e.shadowRoot) go(e.shadowRoot); };"
            f" go(document); return out; }})({selector_js})")
