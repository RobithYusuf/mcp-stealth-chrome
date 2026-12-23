"""What a key press did, from page fingerprints read before and after it.

`server._page_sig` reads the page first and then the focused element's own tree, in two
CDP calls. A form that Enter submits can replace the document between them: the page half
still shows the old URL and the element half comes back empty, because the element's node
went with the old document. Read as a change of the focused element, that reported a form
submission as "the focused element changed" (macOS CI, now and then). Forced locally by
reading 1 ms after the key instead of 50 ms, it did in 37 of 100 presses: the page read
answered from keys.html and the element read, sent next, failed once the result page
committed. Chrome holds a read sent after the navigation started until the commit, which
is why a read 50 ms later on a fast machine always showed the new page.

So an element that cannot be read while the page half is unchanged is no answer yet. Its
node is gone, which a handler removing it would show in the page half too, so the document
was replaced and the next read shows where the page went. The browser's tab list, a third call
after those two, has the new address by then, so it is no sign that the read is whole.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable, Optional

from . import error_page, self_changes

# Pause before each read. A test shortens it to land the first read on the commit.
POLL = 0.05
# How long a read may take once settle_ms has passed. The page half of _page_sig gives up
# after 5 s, the element half has no limit of its own, so watch() ends by settle_ms plus
# this at the latest and calls the effect unknown.
READ_LIMIT = 5.0

# Not `active`: a handler that blurs the field before it submits puts focus on <body>, and
# that read is just as torn. Not `pages` either, the browser's tab list: it is read last, so
# on a torn read it already has this tab at the new address. Only a new tab counts there.
_PAGE_FIELDS = ("url", "len", "hash", "nodes")
_TYPED_PAGE_FIELDS = ("url", "nodes", "thash", "tlen", "shape", "form")


def _own(element: Optional[dict]) -> dict:
    """The focused element's state without `len`, the length of its whole tree's HTML: that
    moves with an attribute on any animated node, which is not the element changing."""
    return {k: v for k, v in (element or {}).items() if k != "len"}


def _new_tabs(before: dict, after: dict) -> int:
    was, now = before.get("pages"), after.get("pages")
    return len(set(now) - set(was)) if isinstance(was, dict) and isinstance(now, dict) else 0


def classify(before: dict, after: dict) -> tuple[Optional[str], Optional[str]]:
    """(kind, what changed in words) between two fingerprints; (None, None) for nothing.

    Kinds: navigated, content (a node, the text or a form control's value), focus, element,
    attrs. `attrs` is the HTML changing with no text, structure or form change: an attribute
    on some node. An animated WebGL or canvas node does that every frame, and a key that
    "changed the page" because a canvas' style attribute moved is a lie (I'm Not a Robot,
    level 3: Enter in a field the game does not handle). `watch` decides what `attrs` means.
    """
    if not before or not after:
        return None, None
    if before.get("url") != after.get("url"):
        return "navigated", f"navigated to {error_page.arrived(after)}"
    typed = "thash" in before and "thash" in after  # a fingerprint without them cannot tell
    if typed:
        what = []
        if before.get("nodes") != after.get("nodes") or before.get("shape") != after.get("shape"):
            what.append("structure")
        if before.get("thash") != after.get("thash") or before.get("tlen") != after.get("tlen"):
            what.append("text")
        if before.get("form") != after.get("form"):
            what.append("form state")
        if what == ["form state"] and _own(before.get("element")) != _own(after.get("element")):
            # Typing into the focused field: its own value, said as it always was.
            return "element", "the focused element changed (its value or state)"
        if what:
            return "content", (f"page changed (nodes {before.get('nodes')}→{after.get('nodes')}; "
                               f"{', '.join(what)}{self_changes.changed(after)})")
    elif (before.get("len") != after.get("len") or before.get("hash") != after.get("hash")
            or before.get("nodes") != after.get("nodes")):
        return "content", f"page changed (nodes {before.get('nodes')}→{after.get('nodes')})"
    if before.get("active") != after.get("active"):
        return "focus", f"focus moved to <{(after.get('active') or '?').lower()}>"
    if _own(before.get("element")) != _own(after.get("element")):
        return "element", "the focused element changed"
    if _new_tabs(before, after):
        return "tab", f"opened {_new_tabs(before, after)} new tab(s)"
    if typed and (before.get("len") != after.get("len") or before.get("hash") != after.get("hash")):
        return "attrs", ("only element attributes changed (no text, structure or form state), "
                         "such as a class or style")
    return None, None


def key_effect(before: dict, after: dict) -> Optional[str]:
    """What changed between two fingerprints, in words. None when nothing did."""
    return classify(before, after)[1]


def element_unread(before: dict, after: dict) -> bool:
    """The element half came back empty while the page half shows no change at all.

    Shared with the click path (`server._sig_after_action`), which reads the same way.
    """
    # With the typed fields the HTML hash is left out: an animated node moves it every frame,
    # and a torn read on such a page would otherwise look like the element changing.
    fields = _TYPED_PAGE_FIELDS if "thash" in before and "thash" in after else _PAGE_FIELDS
    return (bool(before) and bool(after) and bool(before.get("element"))
            and after.get("element") == {}
            and not _new_tabs(before, after)  # a tab the click opened is not hidden
            and all(before.get(f) == after.get(f) for f in fields))


# Reads that must agree before an attribute-only change counts as one that happened and
# settled (a class toggled), and the distinct values that make it churn instead.
_SETTLED_READS = 3
_CHURN_VALUES = 3


async def watch(read: Callable[[], Awaitable[dict]], before: dict,
                settle_ms: int) -> tuple[Optional[str], dict]:
    """Read until something changes or settle_ms passes: (effect in words or None, last read).

    A read whose element half is empty over an unchanged page is not reported until a later
    read explains it. If none does by the deadline, the effect says the element could not be
    read, rather than that it changed. A read still unanswered at settle_ms + READ_LIMIT ends
    the watch with ({} as the last read): the effect is unknown, not "no change".

    A change in attributes alone is held back. If the HTML then keeps taking new values read
    after read, the page is animating by itself: that is not an effect of the key, and the
    last read comes back with `attr_churn` set (effect None). If it settles on one new value,
    that is reported as an attribute change, the weakest kind.
    """
    deadline = time.monotonic() + max(0, settle_ms) / 1000
    hard_deadline = deadline + READ_LIMIT
    after: dict = {}
    seen: list = []  # HTML fingerprints read while only attributes differed, in order
    settled_effect: Optional[str] = None
    while True:
        await asyncio.sleep(POLL)
        try:
            after = await asyncio.wait_for(read(), max(0.0, hard_deadline - time.monotonic()))
        except asyncio.TimeoutError:
            return None, {}
        if not element_unread(before, after):
            kind, effect = classify(before, after)
            if effect and kind != "attrs":
                return effect, after
            if kind == "attrs":
                seen.append((after.get("hash"), after.get("len")))
                settled_effect = effect
                tail = seen[-_SETTLED_READS:]
                if len(tail) == _SETTLED_READS and len(set(tail)) == 1:
                    return effect, after
            else:
                seen.clear()
        if time.monotonic() >= deadline:
            break
    if element_unread(before, after):
        return ("the focused element could no longer be read, while the page itself shows "
                "no change (it may be navigating)"), after
    if seen:
        if len(set(seen)) >= _CHURN_VALUES:
            return None, {**after, "attr_churn": True}
        return settled_effect, after  # too few reads left to tell: still an attribute change
    return None, after


# ── Enter in a form field: did a submit happen? ─────────────────────────────

# Installed just before the key, in the tab's isolated world: the page's main world has a
# different global and sees neither the listeners nor the state. Capture listeners on the
# window, so a handler that stops propagation does not hide the event. The DOM events are
# shared between the worlds, so a submit the page's own code fires reaches them.
_FIELD_JS = """
(() => {
  let a = document.activeElement;
  while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
  return a;
})()
"""
_DESCRIBE_JS = """
const d = (n) => {
  if (!n || !n.tagName) return '';
  let s = n.tagName.toLowerCase();
  if (n.id) s += '#' + n.id;
  const nm = n.getAttribute && n.getAttribute('name');
  return nm ? s + ' name=' + JSON.stringify(nm) : s;
};
"""
INSTALL_JS = "(() => {" + _DESCRIBE_JS + """
  const a = """ + _FIELD_JS + """;
  if (!a || (a.tagName !== 'INPUT' && a.tagName !== 'SELECT')) return JSON.stringify({field: false});
  if (globalThis.__mcpKeyWatch) globalThis.__mcpKeyWatch.off();
  const st = {events: [], invalid: 0};
  const onSubmit = (e) => st.events.push(e);
  const onInvalid = () => { st.invalid++; };
  window.addEventListener('submit', onSubmit, true);
  window.addEventListener('invalid', onInvalid, true);
  st.off = () => {
    window.removeEventListener('submit', onSubmit, true);
    window.removeEventListener('invalid', onInvalid, true);
    delete globalThis.__mcpKeyWatch;
  };
  globalThis.__mcpKeyWatch = st;
  const f = a.form;
  return JSON.stringify({field: true, target: d(a), form: f ? d(f) : null});
})()
"""
COLLECT_JS = "(() => {" + _DESCRIBE_JS + """
  const st = globalThis.__mcpKeyWatch;
  if (!st) return JSON.stringify({gone: true});
  const out = {submits: st.events.map((e) => ({
    target: d(e.target), cancelled: e.defaultPrevented, submitter: e.submitter ? d(e.submitter) : null})),
    invalid: st.invalid};
  st.off();
  return JSON.stringify(out);
})()
"""
_REMOVE_JS = "(() => { if (globalThis.__mcpKeyWatch) globalThis.__mcpKeyWatch.off(); return 1; })()"


async def install_submit_watch(tab: Any) -> Optional[dict]:
    """Start listening for submit events if a text-like field has focus. None when it could not."""
    from . import server as _srv
    try:
        raw = await asyncio.wait_for(_srv.evaluate_isolated(tab, INSTALL_JS, allow_page_world=False), 2.0)
        return json.loads(raw) if raw else None
    except Exception:
        return None


async def collect_submit_watch(tab: Any) -> dict:
    """What the listeners saw, and stop them: {submits, invalid}, or {unread: True}.

    Unread when the page was replaced (a navigation took the listeners with it) or the world
    could not be reached. Never falls back to the page's own world.
    """
    from . import server as _srv
    try:
        raw = await asyncio.wait_for(_srv.evaluate_isolated(tab, COLLECT_JS, allow_page_world=False), 2.0)
        got = json.loads(raw) if raw else {}
    except Exception:
        return {"unread": True}
    return {"unread": True} if got.get("gone") or not got else got


async def drop_submit_watch(tab: Any) -> None:
    """Remove the listeners without reading them (the key never went out)."""
    from . import server as _srv
    try:
        await asyncio.wait_for(_srv.evaluate_isolated(tab, _REMOVE_JS, allow_page_world=False), 2.0)
    except Exception:
        pass


async def arm_form_navigation(tab: Any) -> tuple[dict, Callable[[], None]]:
    """Note a navigation the browser starts for a form submission: (state, disarm).

    `Page.frameRequestedNavigation` names its reason (formSubmissionGet, formSubmissionPost),
    and it reaches us from outside the page, so it survives the document the submit event ran
    in. The submit listeners do not: a form that navigates before they are read takes them
    along. state["reasons"] holds the reasons seen. The navigation may still be cancelled
    after the event, so this says one was requested. Disarm removes only this handler.
    """
    from . import server as _srv
    from nodriver.cdp import page as cdp_page
    state: dict = {"reasons": []}

    def on_requested(event: Any) -> None:
        reason = getattr(getattr(event, "reason", None), "value", getattr(event, "reason", None))
        if str(reason).startswith("formSubmission"):
            state["reasons"].append(str(reason))

    try:
        await asyncio.wait_for(tab.send(cdp_page.enable()), 2.0)
        tab.add_handler(cdp_page.FrameRequestedNavigation, on_requested)
    except Exception:
        return state, (lambda: None)
    return state, (lambda: _srv._drop_handlers(tab, [(cdp_page.FrameRequestedNavigation, on_requested)]))


def enter_sentence(info: Optional[dict], seen: dict, navigated: bool,
                   form_navigation: Optional[list] = None, reacted: bool = False) -> str:
    """What Enter did in a form field, from what the submit listeners saw. '' when nothing
    was watched (a different key, or focus not in an input or select)."""
    if not info or not info.get("field"):
        return ""
    field = info.get("target") or "input"
    submits = seen.get("submits") or []
    if submits:
        first = submits[0]
        extra = f" ({len(submits)} times)" if len(submits) > 1 else ""
        verdict = ("and the page cancelled it, so the form did not submit itself"
                   if first.get("cancelled") else "and was not cancelled")
        return f"a submit event fired on <{first.get('target') or 'form'}>{extra} {verdict}"
    if form_navigation:
        return (f"the browser started a form navigation ({form_navigation[0]}), so the form was "
                f"submitted; the submit event itself was not read "
                f"({'the page was replaced before the read' if seen.get('unread') else 'none was seen'})")
    if seen.get("unread"):
        return ("whether a submit event fired could not be read, since the page was replaced "
                "before the read" if navigated else
                "whether a submit event fired could not be read (the page's world was not reachable)")
    where = "" if info.get("form") else ", which is in no form"
    if seen.get("invalid"):
        return (f"Enter reached <{field}>{where}; no submit event: the browser refused the form "
                f"({seen['invalid']} invalid field(s))")
    if reacted and not navigated:
        # The page changed, so "no submit event" would read as "nothing happened". A page that
        # does its work in a keydown handler and cancels the key gets no implicit submit at all,
        # and a submit handled before the listeners were read is not seen either: say which
        # was measured (no event reached the watch) and not what the page did with the key.
        return (f"Enter reached <{field}>{where}; submit not observed (the watch saw no submit or "
                f"invalid event; the page reacted to the key, possibly in its own key handler)")
    if navigated:
        return f"Enter reached <{field}>{where}; no submit event (the navigation did not come from a form submit)"
    return f"Enter reached <{field}>{where}; no submit event and no navigation"
