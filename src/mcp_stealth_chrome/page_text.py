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


# (root) => what the visible text fields under it hold, one per entry, named. innerText leaves these out: a textarea with
# 200 words in it read as nothing. A password is not mentioned, and a <select>'s options are in the text already.
_FIELD_TEXTS = r"""((root) => {
  const out = [], skip = ['password', 'hidden', 'checkbox', 'radio', 'file', 'image', 'button', 'submit', 'reset', 'range', 'color'];
  const name = (e) => {
    const said = e.id ? '#' + e.id : ['name', 'aria-label', 'placeholder'].map((a) => [a, e.getAttribute(a)])
      .filter(([, v]) => v).map(([a, v]) => '[' + a + '=' + JSON.stringify(v.slice(0, 60)) + ']')[0] || '';
    return '<' + e.tagName.toLowerCase() + said + '>';
  };
  const go = (n) => {
    for (const e of n.querySelectorAll('*')) {
      if (e.shadowRoot) go(e.shadowRoot);
      if (!(e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT' && !skip.includes(e.type)))) continue;
      if (typeof e.value !== 'string' || !e.value.trim()) continue;
      if (e.getClientRects().length && e.checkVisibility({visibilityProperty: true, opacityProperty: true}))
        out.push(name(e) + ': ' + e.value);
    }
  };
  if (root) { if (root.shadowRoot) go(root.shadowRoot); go(root); }
  return out;
})"""

FIELDS_HEAD = "[in form fields, which the text above leaves out]"


def field_texts(root: str = "document.body") -> str:
    """A JavaScript expression: a list naming each visible text field under `root` with what it holds."""
    return f"{_FIELD_TEXTS}({root})"


def with_fields(text: str, fields: object) -> str:
    """The text with what its fields hold after it. For get_text only: wait_for(text=) and the asserts look for
    words the page says, and what the agent typed itself must not answer them."""
    lines = [str(one) for one in fields] if isinstance(fields, list) else []
    if not lines:
        return text
    return (text.rstrip("\n") + "\n\n" if text.strip() else "") + "\n".join([FIELDS_HEAD, *lines])


def deep_all(selector_js: str) -> str:
    """A JavaScript expression: every element matching the selector (a JS string), open shadow roots included."""
    return ("((s) => { const out = []; const go = (r) => { out.push(...r.querySelectorAll(s));"
            " for (const e of r.querySelectorAll('*')) if (e.shadowRoot) go(e.shadowRoot); };"
            f" go(document); return out; }})({selector_js})")
