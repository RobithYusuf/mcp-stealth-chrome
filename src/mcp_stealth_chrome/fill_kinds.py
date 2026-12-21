"""What `fill` needs beyond a text field, free of browser imports.

Input types that open a native picker (color, date, time, datetime-local, month, week) or a slider (range)
take their value through the prototype's value setter plus input and change events, never a click. This
module validates the value for the type and compares what the browser kept with what was asked. It also
counts what a person would call characters, since a page may count graphemes and not code units.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import math
import re
import unicodedata
from typing import Optional

SPECIAL_TYPES = ("color", "date", "time", "datetime-local", "month", "week", "range")

# Types whose empty value is a real way to clear the field. A color and a range always hold a value.
_CLEARABLE = ("date", "time", "datetime-local", "month", "week")

_FORMATS = {
    "color": "#rrggbb (six hex digits)",
    "date": "YYYY-MM-DD",
    "time": "HH:MM, HH:MM:SS or HH:MM:SS.mmm",
    "datetime-local": "YYYY-MM-DDTHH:MM (seconds optional)",
    "month": "YYYY-MM",
    "week": "YYYY-Www (ISO week, for example 2026-W51)",
    "range": "a number",
}

_TIME = re.compile(r"^(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$")


def _valid_time(text: str) -> bool:
    m = _TIME.match(text)
    if not m:
        return False
    h, mi = int(m.group(1)), int(m.group(2))
    s = int(m.group(3) or 0)
    return h < 24 and mi < 60 and s < 60


def _valid_date(text: str) -> bool:
    m = re.match(r"^(\d{4,})-(\d{2})-(\d{2})$", text)
    if not m:
        return False
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 1 or not 1 <= month <= 12:
        return False
    return 1 <= day <= calendar.monthrange(year if year <= 9999 else 2000, month)[1]


def _weeks_in_year(year: int) -> int:
    # ISO: the week of 28 December is always the last one.
    return _dt.date(year, 12, 28).isocalendar()[1]


def validate(kind: str, value: str) -> Optional[str]:
    """None when `value` is a valid value for the input type `kind`, else what is wrong."""
    text = str(value)
    expected = _FORMATS[kind]
    if text == "":
        if kind in _CLEARABLE:
            return None
        return f"an empty value: a {kind} input always holds one ({expected})"
    ok = False
    if kind == "color":
        ok = re.match(r"^#[0-9a-fA-F]{6}$", text) is not None
    elif kind == "date":
        ok = _valid_date(text)
    elif kind == "time":
        ok = _valid_time(text)
    elif kind == "datetime-local":
        day, sep, clock = text.partition("T") if "T" in text else text.partition(" ")
        ok = bool(sep) and _valid_date(day) and _valid_time(clock)
    elif kind == "month":
        m = re.match(r"^(\d{4,})-(\d{2})$", text)
        ok = bool(m) and int(m.group(1)) >= 1 and 1 <= int(m.group(2)) <= 12
    elif kind == "week":
        m = re.match(r"^(\d{4})-W(\d{2})$", text)
        ok = bool(m) and 1 <= int(m.group(1)) <= 9999 and 1 <= int(m.group(2)) <= _weeks_in_year(int(m.group(1)))
    elif kind == "range":
        try:
            ok = math.isfinite(float(text)) and text.strip() == text and text.lower() not in ("nan", "inf")
        except ValueError:
            ok = False
    if ok:
        return None
    return f"{text!r} is not a valid {kind} value; the format is {expected}"


def _canon_clock(clock: str) -> str:
    m = _TIME.match(clock)
    if not m:
        return clock
    h, mi, sec, frac = m.groups()
    frac = (frac or "").rstrip("0")
    if frac:
        return f"{h}:{mi}:{sec or '00'}.{frac}"
    return f"{h}:{mi}:{sec}" if sec and sec != "00" else f"{h}:{mi}"


def canonical(kind: str, value: str) -> str:
    """The form the browser stores for an accepted value, so a spelling difference is not a difference."""
    text = str(value)
    if kind == "color":
        return text.lower()
    if kind == "time":
        return _canon_clock(text)
    if kind == "datetime-local":
        day, sep, clock = text.replace(" ", "T", 1).partition("T")
        return f"{day}{sep}{_canon_clock(clock)}"
    return text


def same_value(kind: str, asked: str, held: str) -> bool:
    if kind == "range":
        try:
            return math.isclose(float(asked), float(held), abs_tol=1e-9)
        except ValueError:
            return False
    return canonical(kind, asked) == canonical(kind, held)


def describe(kind: str, asked: str, held: str) -> str:
    """The sentence for a result: what the browser kept, and why it can differ."""
    if kind == "range":
        return (f"the range holds {held!r}, not {asked!r}: a range keeps a value inside its min and max and "
                f"on its step")
    return f"the {kind} input holds {held!r}, not {asked!r}: the page or the browser changed it"


# ── what counts as a character ─────────────────────────────────────────────

_JOINERS = {0x200D, 0xFE0F, 0xFE0E}


def code_units(text: str) -> int:
    return len(str(text).encode("utf-16-le")) // 2


def is_plain(text: str) -> bool:
    """True when code points, code units and graphemes are all the same number for `text`."""
    for ch in str(text):
        o = ord(ch)
        if o > 0xFFFF or o in _JOINERS or unicodedata.combining(ch) or 0x1F3FB <= o <= 0x1F3FF:
            return False
        if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            return False
    return True


def length_words(text: str, graphemes: Optional[int]) -> str:
    """'20-char' for plain text; with the code unit and grapheme counts when they can differ."""
    n = len(str(text))
    if is_plain(text):
        return f"{n}-char"
    units = code_units(text)
    g = f"{graphemes} grapheme{'' if graphemes == 1 else 's'}" if graphemes is not None else "graphemes not measured"
    return f"{n}-char ({units} UTF-16 code units, {g})"


GRAPHEME_JS = """function() {
  try {
    const seg = new Intl.Segmenter(undefined, {granularity: 'grapheme'});
    return [...seg.segment(%s)].length;
  } catch (e) { return null; }
}"""

# Reads what an editor shows: the editing host (a ref may name a paragraph inside it), as text.
READ_JS = """function() {
  let own = this;
  // An editor re-renders its paragraphs: a ref to one is detached by the first key, and the editing
  // host that holds the focus is the thing to read. Nothing focused and editable: unreadable (null).
  if (!own.isConnected) {
    own = document.activeElement;
    if (!own || !own.isContentEditable) return null;
  }
  if (own.tagName !== 'INPUT' && own.tagName !== 'TEXTAREA' && own.isContentEditable) {
    let host = own;
    while (host.parentElement && host.parentElement.isContentEditable) host = host.parentElement;
    return host.innerText;
  }
  return typeof own.value === 'string' ? own.value : own.innerText;
}"""

# Focus, and put the selection over everything in the editing host (the fallback when the select-all
# key did nothing). Only the selection moves: the content is deleted by a real Backspace.
SELECT_HOST_JS = """function() {
  let host = this;
  while (host.parentElement && host.parentElement.isContentEditable) host = host.parentElement;
  host.focus();
  const sel = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(host);
  sel.removeAllRanges();
  sel.addRange(range);
  return true;
}"""

# Focus this element and say why it did not take ("" when it did). Keys go to whatever holds the focus, so
# typing after a focus() that did nothing put the text into another field. Fine too: a focus the page passes
# on (a code field sending it to its first empty cell), and a node inside the editor or wrapper that holds it.
TAKE_FOCUS_JS = """function() {
  const holder = () => this.getRootNode().activeElement;
  const before = holder();
  let got = false;
  const note = () => { got = true; };
  this.addEventListener('focus', note, true);
  this.focus();
  this.removeEventListener('focus', note, true);
  const held = () => { const now = holder();
    return now && (now === this || this.contains(now) || (now.isContentEditable && now.contains(this))); };
  if (!held() && this.isContentEditable) {  // a line inside an editor: the editor takes the focus
    let host = this;
    while (host.parentElement && host.parentElement.isContentEditable) host = host.parentElement;
    host.focus();
  }
  if (held()) return '';
  const now = holder();
  if (got || (now !== before && now && now !== document.body)) return '';
  if (this.matches(':disabled')) return this.disabled ? 'it is disabled' : 'it is disabled by its fieldset';
  if (this.closest('[inert]')) return 'it is inside an inert part of the page';
  if (!this.isConnected) return 'it is no longer in the page';
  if (this.checkVisibility && !this.checkVisibility({visibilityProperty: true})) return 'it is not rendered';
  return '<' + this.tagName.toLowerCase() + '> does not take the focus';
}"""

FOCUS_HOST_JS = """function() {
  let host = this;
  while (host.parentElement && host.parentElement.isContentEditable) host = host.parentElement;
  host.focus();
  return true;
}"""

# Set through the prototype's own setter (a framework's per-element value tracker never sees the write
# and so reports the change), then the two events a picker sends. Nothing is clicked or focused.
SET_VALUE_JS = """function() {
  const want = %s;
  const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  desc.set.call(this, want);
  this.dispatchEvent(new Event('input', {bubbles: true}));
  this.dispatchEvent(new Event('change', {bubbles: true}));
  return this.value;
}"""

READ_VALUE_JS = "function() { return this.value; }"
