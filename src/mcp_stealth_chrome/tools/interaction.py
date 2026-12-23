"""Pointer, keyboard and form tools beyond the core click: hover, mouse moves and clicks at
a point, drag and drop, press_key, select_option, uncheck, upload_file, click_role,
assert_clickable, and the wait_for family.

Moved out of server.py. click, click_text, fill, type_text and check stay there with the
hit test, dialog watch and outcome reporting they share; code here reaches those as
_srv.<name> at call time, so a test that patches server.<name> still reaches it.
"""
from __future__ import annotations

import asyncio
import random
import contextlib
import json
import math
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .. import error_page
from .. import held_input
from .. import key_outcome
from .. import page_masks
from .. import presence
from .. import scroll_track
from .. import self_changes
from .. import settings
from ..page_text import visible_text
from ..state import data_root
from .. import server as _srv
from .. import _app as _app_module
from .._app import mcp
from ..helpers import err, get_url, ok, parse_json, short_url
from ..humanize import (
    MAX_STEP_PX, check_gesture, fill_stroke, fitts_seconds, hold_seconds, humanized_move,
    humanized_travel, last_pointer, move_pointer,
)
from ..identity import key_event_params
from ..click_trace import EventTrace
from ..quad import border_quad, edge_note
from ..refs import active_element, outer_blocker, resolve_ref
from ..state import BrowserState


# ══════════════════════════════════════════════════════════════════════════
# 4. INTERACTION
# ══════════════════════════════════════════════════════════════════════════


_IMPLICIT_ROLE_CSS = {
    "button": 'button, input[type="button"], input[type="submit"], input[type="reset"], summary',
    "link": "a[href], area[href]",
    "textbox": ('input:not([type]), input[type="text"], input[type="email"], input[type="tel"], '
                'input[type="url"], input[type="password"], textarea'),
    "searchbox": 'input[type="search"]',
    "checkbox": 'input[type="checkbox"]',
    "radio": 'input[type="radio"]',
    "combobox": "select",
    "listbox": "select[multiple]",
    "heading": "h1, h2, h3, h4, h5, h6",
    "img": "img",
    "listitem": "li",
    "navigation": "nav",
    "main": "main",
    "spinbutton": 'input[type="number"]',
    "slider": 'input[type="range"]',
}
_ACCESSIBLE_NAME_JS = """
function() {
  const labels = Array.from(this.labels || []).map(l => l.innerText);
  return [this.getAttribute('aria-label'), this.getAttribute('title'), this.getAttribute('alt'),
          this.getAttribute('placeholder'), this.innerText, this.value, ...labels]
    .filter(Boolean).join(' ');
}
"""


@mcp.tool()
async def click_role(role: str, name: Optional[str] = None, verify: bool = True) -> str:
    """Click by ARIA role (e.g. button, link, textbox), optional accessible name.

    Same honesty guarantees as click_text: reports the resolved element, refuses
    when the hit-test says the click can't land, and flags a no-op click.
    """
    return await _srv._find_again(lambda: _click_role(role, name, verify))


async def _click_role(role: str, name: Optional[str], verify: bool) -> str:
    try:
        tab = BrowserState.active_tab()
        # `:has-text()` is a Playwright-ism, not valid CSS — querySelector throws
        # on it and used to surface as a bare "DOM Error while querying". Query
        # only valid selectors, then narrow by accessible name in Python.
        el = None
        tried: list[str] = []
        # Most controls have their role implicitly: a <button> has no role attribute.
        role_css = f'[role="{role}"]'
        if _IMPLICIT_ROLE_CSS.get(role):
            role_css += ", " + _IMPLICIT_ROLE_CSS[role]
        tried.append(role_css + (f" named {name!r}" if name else ""))
        try:
            candidates = await tab.query_selector_all(role_css)
        except Exception:
            candidates = []
        first_rendered = None
        for candidate in candidates:
            if name:
                # A name was asked for, so the first element of that role will not do:
                # click_role("button", name="Save") must never reach a Delete button.
                try:
                    accessible = await candidate.apply(_ACCESSIBLE_NAME_JS)
                except Exception:
                    continue
                if name.lower() not in str(accessible or "").lower():
                    continue
            if await page_masks.element_mask(tab, candidate):
                continue    # a part the person hid: as if it were not there
            probe = await _srv._click_probe(candidate)
            if first_rendered is None:
                first_rendered = candidate
            if not probe.get("hidden") and probe.get("sized"):
                el = candidate
                break
        el = el or first_rendered
        if el is None:
            # Never another role's element: with no ARIA option on PXP's country list, a text
            # search found the field itself, clicked it and said "clicked" (12 Dec 2026).
            hint = ""
            if name:
                try:
                    text_match = await tab.find(name, best_match=True)
                except Exception:
                    text_match = None
                if text_match is not None and _srv._element_is_in_frame(tab, text_match):
                    return err(_srv._FRAME_TEXT_HINT.format(text=name))
                if text_match is not None:
                    tag = str(getattr(text_match, "tag_name", "") or getattr(text_match, "tag", "") or "element").lower()
                    hint = (f". A <{tag}> with that text exists but does not have role {role}: click_text({name!r}) clicks "
                            "it, or browser_snapshot gives it a ref")
                    if role in ("option", "listbox", "menuitem", "treeitem"):
                        hint += " (the rows of an open list with no ARIA roles show as role=option? there)"
            return err(
                f"no element found for role={role!r}"
                + (f" name={name!r}" if name else "")
                + f" — selectors tried: {', '.join(tried)}; nothing was clicked" + hint
            )
        label = f"click_role {role!r}" + (f" name={name!r}" if name else "")
        return await _srv._click_and_report(tab, el, label, verify)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def assert_clickable(selector: Optional[str] = None, ref: Optional[str] = None,
                           x: Optional[int] = None, y: Optional[int] = None) -> str:
    """Check whether a click would actually reach the target — WITHOUT clicking.

    Answers "why did my click do nothing?" before you waste a call on it. Give a
    selector/ref to hit-test that element's centre, or x/y to ask what sits at a
    raw viewport point.

    Returns the resolved element, its rect, the hit-test verdict, and — when the
    point is covered — the element that is in the way.
    """
    try:
        tab = BrowserState.active_tab()
        if x is not None and y is not None:
            expr = """
            (() => {
              const d = (el) => {
                if (!el) return null;
                let s = el.tagName.toLowerCase();
                if (el.id) s += '#' + el.id;
                if (el.className && typeof el.className === 'string') {
                  const c = el.className.trim().split(/\\s+/).filter(Boolean).slice(0, 3);
                  if (c.length) s += '.' + c.join('.');
                }
                return s;
              };
              const el = document.elementFromPoint(%d, %d);
              return JSON.stringify({
                point: {x: %d, y: %d},
                topmost: d(el),
                text: el ? (el.innerText || '').trim().slice(0, 80) : null,
                in_viewport: %d >= 0 && %d >= 0 && %d <= innerWidth && %d <= innerHeight
              });
            })()
            """ % (x, y, x, y, x, y, x, y)
            v = await tab.evaluate(expr, return_by_value=True)
            v = v.value if hasattr(v, "value") and not isinstance(v, str) else v
            info = json.loads(v) if v else {}
            if not info.get("in_viewport"):
                return ok(json.dumps({"clickable": False,
                                      "reason": "point is outside the viewport",
                                      **info}, indent=2))
            return ok(json.dumps({"clickable": info.get("topmost") is not None,
                                  "reason": None if info.get("topmost") else "nothing at that point",
                                  **info}, indent=2))
        el = None
        if ref:
            el = await resolve_ref(ref)
            if el is None:
                return err(f"ref {ref} not found")
        elif selector:
            el = await tab.query_selector(selector)
            if el is None:
                return err(f"selector not found: {selector}")
        else:
            return err("pass selector=, ref=, or both x= and y=")
        probe = await _srv._click_probe(el)
        if not probe:
            return err("probe failed — could not evaluate the element")
        reason = _srv._blocked_reason(probe)
        if reason is None:
            # Frame content is covered by the page around it too, as click sees it.
            pos = await el.get_position()
            if pos is not None:
                reason = await outer_blocker(
                    el, pos.left + pos.width / 2, pos.top + pos.height / 2)
        return ok(json.dumps({"clickable": reason is None, "reason": reason, **probe},
                             indent=2))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def hover(ref: Optional[str] = None, selector: Optional[str] = None) -> str:
    """Hover over element."""
    try:
        tab = BrowserState.active_tab()
        el = await resolve_ref(ref) if ref else (await tab.query_selector(selector) if selector else None)
        if el is None:
            return err("element not found")
        pos, probe, reason, scrolled = await _srv._prepare_target(el)
        # A disabled control still shows its tooltip, so that alone does not stop a hover.
        if reason == "element is disabled":
            pos, reason = await _srv._settled_position(el), None
        if reason is not None or pos is None:
            return err(f"NOT hovered — {reason or 'element has no on-screen position'}. "
                       f"target=<{probe.get('target') or 'unknown'}> rect={probe.get('rect')}.")
        await _srv._dispatch_input(tab, move_pointer(tab, int(pos.left + pos.width / 2), int(pos.top + pos.height / 2)))
        return ok(("hovered (scrolled into view)" if scrolled else "hovered") + _srv._dialog_note(tab))
    except Exception as e:
        return err(str(e))


MAX_HOLD_MS = 120_000


@mcp.tool()
async def press_key(key: str, verify: bool = True, settle_ms: int = 1000, hold_ms: int = 0,
                    repeat: bool = True) -> str:
    """Press a key and report what was observed, not only that it was sent.

    key: character, name (Enter, Tab, Escape, ArrowDown, F5) or combination (Control+a). verify: compare the page
    before and after. settle_ms: how long to watch. hold_ms: keep it down (up to 120000; single key).
    repeat: with hold_ms, keyboard-like repeats. "NO page change detected" still means the key was delivered.

    More: tool_help("press_key")
    """
    result = await _press_key(key, verify, settle_ms, hold_ms, repeat)
    try:
        return held_input.suffix(BrowserState.active_tab(), result)
    except Exception:
        return result


async def _press_key(key: str, verify: bool, settle_ms: int, hold_ms: int, repeat: bool) -> str:
    try:
        tab = BrowserState.active_tab()
        try:
            params = key_event_params(key)
        except ValueError as e:
            return err(str(e))
        if not isinstance(hold_ms, int) or isinstance(hold_ms, bool) or not 0 <= hold_ms <= MAX_HOLD_MS:
            return err(f"press_key: hold_ms must be a whole number from 0 to {MAX_HOLD_MS}, "
                       f"got {hold_ms!r}; nothing was sent")
        if hold_ms and len(key) > 1 and "+" in key[:-1]:
            return err("press_key: hold_ms holds one key; for a combination hold the modifier "
                       "with key_down, press the key, then key_up. Nothing was sent")
        params = held_input.with_modifiers(tab, params)
        focused = None
        with contextlib.suppress(Exception):
            focused = await active_element(tab)
        target = "<unknown>"
        if focused is not None:
            ident = (focused.attrs.get("id") if focused.attrs else None) or ""
            target = f"<{focused.node_name.lower()}{'#' + ident if ident else ''}>"
        before = await _srv._page_sig(tab, focused, pages=True) if verify else {}
        reach = await _srv.input_reach.arm(tab, focused, keys=True) if before and not hold_ms else None
        if hold_ms:
            if held_input.has_key(tab, params):
                return err(f"press_key: {key} is already held by key_down; key_up it first. "
                           f"Nothing was sent")
            await _srv._dispatch_input(tab, held_input.hold_key(tab, params, repeat))
            try:
                await asyncio.sleep(hold_ms / 1000)
            finally:
                released = await held_input.release_key(tab, params)
            if released is None:
                return err(f"press_key: {key} went down but was let go elsewhere during the "
                           f"{hold_ms} ms (a close or Take over); the hold was cut short")
            lift = (f"; the keyup could not be confirmed ({released['error']})"
                    if released["error"] else "")
            held = (f"held {released['held_ms']} ms (asked {hold_ms})"
                    + (f", {released['repeats']} repeat keydowns" if released["repeats"] else ""))
            return ok(f"pressed {key} — {held}, sent to {target}{lift}"
                      f"{_srv._dialog_note(tab)}; effect of a hold is not checked")
        # Enter in an input: listen for a submit event from the isolated world, just for this key.
        enter = verify and params.get("key") == "Enter" and not params.get("modifiers")
        field = await key_outcome.install_submit_watch(tab) if enter else None
        form_nav, disarm_nav = (await key_outcome.arm_form_navigation(tab)) if field else ({}, lambda: None)
        try:
            await _srv._dispatch_input(tab, _srv._dispatch_key(tab, params))
        except BaseException:
            disarm_nav()
            if field:
                await key_outcome.drop_submit_watch(tab)
            raise
        # Read at once: the submit event has fired by the time the key is acknowledged, and a
        # form that navigates takes the listeners with the old document.
        seen = await key_outcome.collect_submit_watch(tab) if field else {}
        if _srv._dialog_note(tab):
            disarm_nav()
            return ok(f"pressed {key} — sent to {target}{_srv._dialog_note(tab)}")
        if not verify:
            return ok(f"pressed {key} — sent to {target}; effect not checked (verify=False)")
        try:
            effect, after = await key_outcome.watch(
                lambda: _srv._page_sig(tab, focused, pages=True, **_srv._since(before)), before, settle_ms)
        finally:
            disarm_nav()
        submit = key_outcome.enter_sentence(
            field, seen, bool(effect) and effect.startswith("navigated to"),
            form_nav.get("reasons"), reacted=bool(effect))
        tail = f"; {submit}" if submit else ""
        opened = _srv._new_tab_note(before, after) if after else ""
        if effect and opened:
            effect = opened.lstrip("; ") if effect.startswith("opened ") else effect + opened
        if effect:  # a key that led to a site's verification page says so first
            return _srv._tripwire_after_action(
                tab, ok(f"pressed {key} — sent to {target}{tail}; {effect}"), after)
        if before and not after:
            return ok(f"pressed {key} — sent to {target}; the page stopped answering "
                      f"within {settle_ms}ms, so the effect is unknown (it may be navigating)")
        if not before:
            return ok(f"pressed {key} — sent to {target}; the page could not be read "
                      f"beforehand, so the effect is unknown")
        if await _srv.input_reach.silent(tab, reach, "key"):
            return err(f"press_key: {key} did NOT reach the page. "
                       f"{_srv.input_reach.NOWHERE.format(what='key')}{_srv.input_reach.WAY_ON}")
        if after.get("attr_churn"):
            return ok(f"pressed {key} but NO meaningful page change detected within {settle_ms}ms — "
                      f"sent to {target}{tail}. Element attributes kept changing by themselves "
                      f"(an animation), which is not counted as the key's effect; no text, "
                      f"structure, form state, focus or URL changed.{self_changes.by_itself(after)}")
        return ok(f"pressed {key} but NO page change detected within {settle_ms}ms — "
                  f"sent to {target}{tail}. The page shows no reaction (no DOM, URL or focus "
                  f"change).{self_changes.by_itself(after)}")
    except Exception as e:
        return err(str(e))


_SELECT_OPTION_JS = """
function() {
  const wantValue = %s, wantLabel = %s;
  if (this.tagName !== 'SELECT') {
    return JSON.stringify({error: 'not a <select> but <' + this.tagName.toLowerCase() + '>'});
  }
  if (this.disabled) return JSON.stringify({error: 'the <select> is disabled'});
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const options = [...this.options];
  const hit = options.find((o) => wantValue !== null
    ? o.value === wantValue
    : clean(o.label) === clean(wantLabel) || clean(o.text) === clean(wantLabel));
  if (!hit) {
    return JSON.stringify({error: 'no such option', options: options.slice(0, 30).map(
      (o) => ({value: o.value, label: clean(o.text)}))});
  }
  if (hit.disabled) return JSON.stringify({error: 'that option is disabled'});
  const changed = !hit.selected;
  hit.selected = true;
  this.dispatchEvent(new Event('input', {bubbles: true}));
  this.dispatchEvent(new Event('change', {bubbles: true}));
  return JSON.stringify({value: hit.value, label: clean(hit.text), changed, multiple: this.multiple});
}
"""


@mcp.tool()
async def select_option(
    ref: Optional[str] = None, selector: Optional[str] = None,
    value: Optional[str] = None, label: Optional[str] = None,
) -> str:
    """Select an <option> of a <select> by value or by its visible label.

    The native dropdown cannot be driven with page input, so this sets the option from JS
    and fires input and change. Those events have isTrusted=false, which the result states.
    Reads the select back afterwards, because a page can reject the choice.
    """
    try:
        if value is None and label is None:
            return err("select_option: pass value= or label=")
        tab = BrowserState.active_tab()
        el = await resolve_ref(ref) if ref else (await tab.query_selector(selector) if selector else None)
        if el is None:
            return err("element not found")
        outcome = json.loads(await el.apply(_SELECT_OPTION_JS % (json.dumps(value), json.dumps(label))))
        if outcome.get("error"):
            listed = outcome.get("options")
            return err(f"select_option: {outcome['error']}"
                       + (f". Options: {json.dumps(listed, ensure_ascii=False)}" if listed else ""))
        await asyncio.sleep(0.05)
        if outcome.get("multiple"):
            # this.value of a multiple select is its first chosen option only.
            chosen = json.loads(await _srv.apply_isolated(
                el,
                "function() { return JSON.stringify([...this.selectedOptions].map((o) => o.value)); }"))
            if outcome["value"] not in chosen:
                return err(f"select_option: selected {outcome['value']!r} but it is not among the options "
                           f"selected now ({chosen}). The page changed it back.")
            return ok(f"{'selected' if outcome['changed'] else 'already selected:'} {outcome['label']!r} "
                      f"(value {outcome['value']!r}) in a multiple select; {len(chosen)} selected now: {chosen[:20]}"
                      f". method=js_set (input and change events, isTrusted=false)")
        now = await el.apply("function() { return this.value; }")
        if now != outcome["value"]:
            return err(f"select_option: selected {outcome['value']!r} but the select now reads "
                       f"{now!r}. The page changed it back.")
        return ok(f"selected value={outcome['value']!r} label={outcome['label']!r} — "
                  f"method=js_set (input and change events, isTrusted=false)"
                  + ("" if outcome["changed"] else "; it was already selected"))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def uncheck(ref: Optional[str] = None, selector: Optional[str] = None,
                  js_fallback: bool = False) -> str:
    """Untick a checkbox, confirming the state changed. See check."""
    return await _srv._set_checked(ref, selector, False, js_fallback)


@mcp.tool()
async def upload_file(
    file_path: str,
    ref: Optional[str] = None, selector: Optional[str] = None,
    drop: bool = False,
) -> str:
    """Upload a file via <input type=file>, through the button that opens the file picker, or on a drop zone.

    The file is handed over by its path, so its size does not matter (2.2 GB took 0.09 s and no
    memory). An input inside a shadow root is reached through its ref from browser_snapshot.

    Args:
        drop: False (default) sets the file on the <input type=file> named by ref or selector,
            hidden or not. For any other element (an upload button, a label, an avatar) it is clicked and
            the file is given to the picker it opens; no picker window shows. True drops it on the element instead, as a file dragged from Finder:
            dragenter, dragover and drop at its centre, after the same hit test a click gets. For
            pages that take files only by dropping. The result says whether the page reacted.
    """
    try:
        tab = BrowserState.active_tab()
        el = await resolve_ref(ref) if ref else (await tab.query_selector(selector) if selector else None)
        if el is None:
            return err("element not found")
        requested = Path(file_path).expanduser()
        if not requested.is_file():
            return err(f"upload_file: {file_path} is not a file on this machine; nothing was set")
        path, refusal = _upload_path(requested)
        if refusal:
            return err(f"upload_file: refused {file_path!r}: {refusal}. To upload it anyway, choose `mcp-stealth-chrome settings upload_files anywhere`.")
        size = path.stat().st_size
        if drop:
            return await _drop_file(tab, el, path, size)
        if not await _srv.apply_isolated(el, "function() { return this instanceof HTMLInputElement && this.type === 'file'; }"):
            return await _choose_file(tab, el, path, size, ref or repr(selector))
        await el.send_file(str(path))
        count = await el.apply("function() { return this.files ? this.files.length : 0; }")
        if count != 1:
            return err(f"upload_file: the input reports {count} file(s) after setting {path.name}")
        return ok(f"uploaded {path} ({size} bytes)")
    except Exception as e:
        return err(str(e))


_UPLOAD_FILENAME_REASONS = (
    (re.compile(r"^\.env(?:\..*)?$", re.I), "a .env file"),
    (re.compile(r"^(?:id_rsa|id_ed25519|id_ecdsa|id_dsa)$", re.I), "a private SSH key"),
    (re.compile(r"\.(?:pem|key|p12|pfx|keychain|keychain-db|kdbx|ovpn)$", re.I), "a credential or private-key file"),
    (re.compile(r"^(?:credentials|credentials\.json|Login Data)$", re.I), "a credential store"),
)


def _under(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _upload_path(requested: Path) -> tuple[Path, Optional[str]]:
    """Check both caller path and resolved target before handing a file to Chrome."""
    resolved = requested.resolve(strict=True)
    if settings.get("upload_files") == "anywhere":
        return resolved, None
    home = Path.home().expanduser().resolve(strict=False)
    data = data_root().expanduser().resolve(strict=False)
    allowed = (data / "screenshots", data / "exports", data / "assets")
    for candidate in (requested, resolved):
        # The server's own artifacts first: the data folder is usually ~/.mcp-stealth, a
        # hidden folder, and a screenshot it took must stay uploadable.
        if any(_under(candidate, root) for root in allowed):
            continue
        if _under(candidate, home):
            if _under(candidate, home / "Library"):
                return resolved, "inside Library in your home"
            relative = candidate.relative_to(home)
            if any(part.startswith(".") for part in relative.parts):
                return resolved, "inside a hidden folder in your home"
        if _under(candidate, data):
            return resolved, "inside the server data folder"
        for pattern, reason in _UPLOAD_FILENAME_REASONS:
            if pattern.search(candidate.name):
                return resolved, reason
    allowed_outside = (Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve(), Path("/Volumes").resolve())
    if not _under(resolved, home) and not any(_under(resolved, root) for root in allowed_outside):
        return resolved, "outside your home and not in /tmp, the system temp folder or /Volumes"
    return resolved, None


CHOOSER_WAIT_S = 5.0  # Chrome lets a page open a picker for about this long after the click


async def _choose_file(tab, el, path: Path, size: int, named: str) -> str:
    """Click el and give the file to the picker it opens. Many pages make their file input in script at
    the click, so there is no input to name. While intercepted, Chrome opens no picker window."""
    from nodriver.cdp import dom as cdp_dom, page as cdp_page, runtime as cdp_runtime
    label = f"upload_file {named}"
    conn = getattr(el, "tab", None) or tab  # a cross-origin frame has its own connection
    opened: asyncio.Future = asyncio.get_running_loop().create_future()

    def chooser(event, *_):
        if not opened.done():
            opened.set_result(event)

    before = await _srv._page_sig(tab, el, pages=True)
    await _srv._wait(conn.send(cdp_page.enable()), what="upload_file")
    conn.add_handler(cdp_page.FileChooserOpened, chooser)
    try:
        await _srv._wait(conn.send(cdp_page.set_intercept_file_chooser_dialog(True)), what="upload_file")
        clicked = str(await _srv._click_and_report(tab, el, label, False))
        if clicked.startswith("Error:"):
            return err(f"{clicked[len('Error: '):]} No file was given.")
        deadline = time.monotonic() + CHOOSER_WAIT_S
        while not opened.done() and time.monotonic() < deadline and not _srv.OPEN_DIALOGS.get(_srv._target_key(tab)):
            await asyncio.wait({opened}, timeout=0.05)
        if not opened.done():
            return err(f"{label}: clicked, but no file picker opened within {CHOOSER_WAIT_S:g} s"
                       f"{_srv._dialog_note(tab)}. No file was given. The element may open a menu or a dialog "
                       f"first: read the page, then name its upload button or its <input type=file>.")
        node = opened.result().backend_node_id
        if node is None:
            return err(f"{label}: the page opened its picker with showOpenFilePicker, which takes no file from "
                       f"here; the picker was cancelled. No file was given. Try drop=True if the page takes drops.")
        await _srv._wait(conn.send(cdp_dom.set_file_input_files(files=[str(path)], backend_node_id=node)),
                         what="upload_file")
        held = None
        with contextlib.suppress(Exception):
            remote = await _srv._wait(conn.send(cdp_dom.resolve_node(backend_node_id=node)), what="upload_file")
            held, _ = await _srv._wait(conn.send(cdp_runtime.call_function_on(
                "function() { return this.files.length; }", object_id=remote.object_id, return_by_value=True)),
                what="upload_file")
            held = held.value
        note = _srv._dialog_note(tab)
        detail = "method=file picker opened by the click" + (
            "; the page has emptied the input since, as many do once they have read it" if held == 0 else "")
        head = f"{label}: gave {path} ({size} bytes) to the page"
        if note:
            return ok(f"{head}, {detail}{note}")
        after = await _srv._sig_after_action(tab, before, el, pages=True)
        return _srv._click_outcome(tab, head, detail, before, after)
    finally:
        opened.cancel()
        _srv._drop_handlers(conn, [(cdp_page.FileChooserOpened, chooser)])
        with contextlib.suppress(Exception):  # left on, the person's own click would open no picker
            await asyncio.wait_for(conn.send(cdp_page.set_intercept_file_chooser_dialog(False)), 3.0)


async def _drop_file(tab, el, path: Path, size: int) -> str:
    """Drop one file on el the way a drag from Finder does, and report what the page did."""
    from nodriver.cdp import input_ as cdp_input
    label = f"upload_file drop {path.name!r} ({size} bytes)"
    pos, probe, reason, scrolled = await _srv._prepare_target(el)
    target = f"target=<{probe.get('target') or 'unknown'}>"
    if reason is not None:
        return err(f"{label}: NOT dropped: {reason}. {target} rect={probe.get('rect')}. "
                   f"Nothing was handed to the page.")
    x, y = pos.left + pos.width / 2, pos.top + pos.height / 2
    data = cdp_input.DragData(items=[], drag_operations_mask=1 | 2 | 16, files=[str(path)])
    before = await _srv._page_sig(tab, el, pages=True)
    for kind in ("dragEnter", "dragOver", "drop"):
        await _srv._dispatch_input(tab, tab.send(cdp_input.dispatch_drag_event(
            type_=kind, x=x, y=y, data=data)))
        note = _srv._dialog_note(tab)
        if note:
            return ok(f"{label}: {kind} sent at ({int(x)},{int(y)}){note}")
    detail = (f"method=cdp_drag {target} at ({int(x)},{int(y)})"
              + (" (scrolled into view)" if scrolled else ""))
    after = await _srv._sig_after_action(tab, before, el, pages=True)
    note = _srv._dialog_note(tab)
    if note:
        return ok(f"{label}: dropped, {detail}{note}")
    result = _srv._click_outcome(tab, f"{label}: dropped", detail, before, after)
    # Appended, not substituted: a replace() keyed on the click wording found nothing once that
    # wording changed (e01d9d6), and the drop hint vanished without a test failing at once.
    if "NO page change detected" in result:
        result += (" For a drop, the page may not take drops there (it needs dragover with "
                   "preventDefault), or it reads the file later.")
    return result


# ══════════════════════════════════════════════════════════════════════════
# 5. MOUSE XY + DRAG
# ══════════════════════════════════════════════════════════════════════════


def _mouse_button(name: str):
    from nodriver.cdp.input_ import MouseButton
    return MouseButton(name)


_POINT_JS = r"""(() => {
  let el = document.elementFromPoint(%(x)s, %(y)s);
  for (let i = 0; el && el.shadowRoot && i < 20; i++) {
    const inner = el.shadowRoot.elementFromPoint(%(x)s, %(y)s);
    if (!inner || inner === el) break;
    el = inner;
  }
  if (!el) return {info: ''};
  const attr = n => (el.getAttribute(n) || '').slice(0, 80);
  const tag = el.tagName.toLowerCase();
  const info = {tag, id: el.id ? String(el.id).slice(0, 80) : '', name: attr('name'),
                role: attr('role'), label: attr('aria-label'), type: attr('type')};
  if (tag === 'iframe' || tag === 'frame') {
    const r = el.getBoundingClientRect();
    info.src = attr('src');
    info.local = [Math.round(%(x)s - r.left - el.clientLeft), Math.round(%(y)s - r.top - el.clientTop)];
  } else if (!['input', 'textarea', 'select'].includes(tag) && !el.isContentEditable) {
    info.text = (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 40);
  }
  return {el, info: JSON.stringify(info)};
})()"""


async def _what_is_at(tab: Any, x: int, y: int) -> str:
    """What a click at (x, y) lands on, read in the isolated world: tag, id, name, role and a
    little text, and for an iframe its name and the URL of the frame it shows, which a
    form-posted frame has nowhere in the DOM. "" when nothing can be read."""
    from nodriver import cdp
    from .. import refs
    group = refs.new_object_group()
    try:
        parts = None
        for fresh in (False, True):
            try:
                world = await refs._world_context(tab, str(tab.target.target_id), fresh)
                parts = await refs.evaluate_parts(
                    tab, refs.guard(_POINT_JS % {"x": float(x), "y": float(y)}, world), group,
                    context_id=world.ctx)
                break
            except Exception:
                continue
        if parts is None:
            return "what is there could not be read"
        info_obj = parts.get("info")
        raw = getattr(info_obj, "value", None) if info_obj is not None else None
        if not raw:
            return "nothing is there (no element at that point)"
        info = json.loads(raw)
        words = info["tag"] + (f"#{info['id']}" if info.get("id") else "")
        for key in ("name", "type", "role", "label"):
            if info.get(key):
                words += f" {key}={info[key]!r}"
        if info.get("text"):
            words += f" text={info['text']!r}"
        if info["tag"] in ("iframe", "frame"):
            frame_url = None
            el = parts.get("el")
            try:
                node = await tab.send(cdp.dom.describe_node(object_id=el.object_id))
                frame_id = str(node.frame_id) if node.frame_id else None
                if frame_id:
                    for found in await refs.all_frames(tab):
                        if found["frame"] is not None and str(found["frame"].id_) == frame_id:
                            frame_url = found["frame"].url
                            break
            except Exception:
                frame_url = None
            if frame_url:
                shown = short_url(frame_url)
                words += f" showing {shown}"
            else:
                words += " (its frame URL could not be read" + (
                    f"; src={info['src']!r})" if info.get("src") else ")")
            if info.get("local"):
                words += f", at ({info['local'][0]},{info['local'][1]}) inside the frame"
        edge = ""
        node_ref = parts.get("el")
        if node_ref is not None and getattr(node_ref, "object_id", None):
            with contextlib.suppress(Exception):
                border = await asyncio.wait_for(
                    border_quad(tab, object_id=node_ref.object_id), timeout=2.0)
                edge = edge_note(border, x, y)
        return f"on {words}" + (f"; {edge}" if edge else "")
    except Exception as exc:
        return f"what is there could not be read ({type(exc).__name__})"
    finally:
        await refs.release_group(tab, group)


@mcp.tool()
async def mouse_click_xy(x: int, y: int, button: str = "left",
                         move_first: bool = True, humanize: bool = False,
                         trace_events: bool = False) -> str:
    """Click at viewport coordinates (CSS px, as getBoundingClientRect). Prefer click with a ref when there is one.

    x, y: the point. button: "left", "right", "middle". move_first: hover first (default True). humanize: a
    curved approach and a human hold time. trace_events: list the DOM events the page received.
    "EDGE CLICK" means within 2 px of the target's edge. It warns when the page scrolled since your last scroll or
    screenshot, so your point may be elsewhere now.

    More: tool_help("mouse_click_xy")
    """
    if button not in ("left", "right", "middle"):
        return err(f"mouse_click_xy: button must be left, right or middle, not {button!r}")
    try:
        tab = BrowserState.active_tab()
        outside = await _srv._outside_viewport(tab, x, y)
        if outside:
            return err(f"mouse_click_xy: NOT clicked — {outside}")
        if humanize:
            # From an offset, so the path has a direction like a hand's.
            await _srv._dispatch_input(tab, humanized_move(tab, x + 120, y + 90, x, y))
            if _srv._dialog_note(tab):
                return err(f"mouse_click_xy: NOT clicked — moving the pointer there opened a "
                           f"dialog{_srv._dialog_note(tab)}")
            await asyncio.sleep(random.uniform(0.05, 0.18))
        elif move_first:
            # Hover first so hover-rendered targets exist before mousedown.
            try:
                await _srv._dispatch_input(tab, _srv._arrive(tab, x, y))
            except Exception:
                pass  # best-effort; the click below is what matters
            if _srv._dialog_note(tab):
                return err(f"mouse_click_xy: NOT clicked — moving the pointer there opened a "
                           f"dialog{_srv._dialog_note(tab)}")
        # Has the page scrolled since scroll, scroll_to or a screenshot last measured it? Nothing is read
        # for a tab none of them measured.
        moved = await scroll_track.drift(tab)
        # Read just before the press, after the hover: a layout that moved 25 px sent a click
        # into the next field while the result still said only "clicked (x,y)".
        try:
            target = await asyncio.wait_for(_what_is_at(tab, x, y), timeout=3.0)
        except Exception:
            target = "what is there could not be read in time"
        moving = await _srv._animations_at(tab, x, y)
        reach = await _srv.input_reach.arm(tab, point=(x, y))
        tracer = EventTrace(tab, point=(x, y)) if trace_events else None
        if tracer is not None:
            await tracer.start()
        try:
            await _srv._dispatch_input(tab, tab.mouse_click(
                x, y, button=_mouse_button(button),
                **({"hold_ms": hold_seconds() * 1000} if humanize else {})))
            traced = ""
            shaken = await _srv._animation_after_point(tab, x, y, moving)
            if tracer is not None:
                await asyncio.sleep(0.05)  # handlers queued by the press run before the read
                traced = ("\nevents were not read: a dialog is open and blocks the page"
                          if _srv._dialog_note(tab) else "\n" + await tracer.stop())
        finally:
            if tracer is not None and tracer.armed:
                await tracer.stop()
        how = " via a curved approach" if humanize else (" after hover" if move_first else "")
        if not _srv._dialog_note(tab) and await _srv.input_reach.silent(tab, reach, "press"):
            return err(f"mouse_click_xy: NOT clicked: the press at ({x},{y}){how}, on {target}, was sent. "
                       f"{_srv.input_reach.NOWHERE.format(what='mouse event')}{_srv.input_reach.WAY_ON}{traced}")
        return ok(f"clicked ({x},{y}){how}, {target} "
                  f"(read before the press){shaken}{moved}{_srv._dialog_note(tab)}{traced}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def mouse_move(x: int, y: int, humanize: bool = False) -> str:
    """Move cursor to raw coordinates. humanize=True uses Bezier path.

    With a button held by mouse_down the move carries that button (buttons mask), so the page
    sees a drag move, and the result says so.
    """
    try:
        tab = BrowserState.active_tab()
        outside = await _srv._outside_viewport(tab, x, y)
        if outside:
            return err(f"mouse_move: not moved — {outside}")
        down = held_input.held_buttons(tab)
        if humanize:
            # Start from a random offset; nodriver has no current-pos getter
            await _srv._dispatch_input(tab, humanized_move(tab, x + 100, y + 100, x, y))
        else:
            await _srv._dispatch_input(tab, move_pointer(tab, x, y))
        with_button = (f" with {' and '.join(down)} held (buttons={held_input.buttons_mask(tab)})"
                       if down else "")
        return held_input.suffix(
            tab, ok(f"moved to ({x},{y}){with_button}{_srv._dialog_note(tab)}"))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def drag_and_drop(start_x: int, start_y: int, end_x: int, end_y: int,
                        steps: int = 20, duration_ms: Optional[int] = None,
                        humanize: bool = False) -> str:
    """Drag from (start_x, start_y) to (end_x, end_y) with real mouse input, and report whether the page changed.

    steps: mouse moves (1-1000). duration_ms: whole drag (default 20 ms a step, at most about 25 s).
    humanize: hand-like curve and pauses, seconds long, for sites that score input. A loading page may ignore
    the press: wait, then retry.

    More: tool_help("drag_and_drop")
    """
    if not isinstance(steps, int) or isinstance(steps, bool) or not 1 <= steps <= 1000:
        return err(f"drag_and_drop: steps must be a whole number from 1 to 1000, got {steps!r}; "
                   f"nothing was sent")
    plan: list = []
    if humanize:
        from ..humanize import bezier_plan
        chord = math.hypot(end_x - start_x, end_y - start_y)
        steps = min(1000, max(steps, math.ceil(chord * 1.7 / 6)))
        plan = bezier_plan(start_x, start_y, end_x, end_y, steps,
                           curve=max(4.0, chord * 0.06), jitter_px=0.6, spread=0.5)
        if duration_ms is not None:
            total_s, problem = _stroke_seconds("drag_and_drop", duration_ms, 0.02, steps)
            if problem:
                return problem
            mean = sum(d for _, _, d in plan) / len(plan)
            plan = [(x, y, d * (total_s / steps) / mean) for x, y, d in plan]
        else:
            # about 16 ms of Chrome per move plus the pauses: refuse what one gesture cannot hold
            total_s, problem = _stroke_seconds("drag_and_drop", None, sum(d for _, _, d in plan) / steps + 0.02, steps)
            if problem:
                return problem
    else:
        total_s, problem = _stroke_seconds("drag_and_drop", duration_ms, 0.02, steps)
        if problem:
            return problem
    pause = total_s / steps
    try:
        tab = BrowserState.active_tab()
        # The start point: a canvas under it (a panorama, a drawing) is sampled, since the DOM
        # does not show it redraw.
        before = await _srv._page_sig(tab, point=(start_x, start_y))
        pressed = False
        end = {"x": start_x, "y": start_y}
        spent_box = [0.0]
        arrival: dict = {}

        async def gesture():
            nonlocal pressed
            if humanize:
                # The pointer travels to the start along a curve, taking what Fitts' law gives for the
                # distance, not one jump from wherever it was.
                arrival.update(await humanized_travel(tab, start_x, start_y))
            else:
                await move_pointer(tab, start_x, start_y)
            # The move opened a dialog and the wait for it was given up: no drag started.
            check_gesture()
            if humanize:
                await asyncio.sleep(random.uniform(0.12, 0.3))  # the hand rests on the start
                check_gesture()
            pressed = True
            await held_input.press_button(tab, start_x, start_y, "left")
            x, y = start_x, start_y
            try:
                started = time.monotonic()
                if humanize:
                    await asyncio.sleep(random.uniform(0.06, 0.16))  # grip, then move
                    for px, py, delay in plan:
                        await presence.before_input(tab)
                        x, y = int(round(px)), int(round(py))
                        await move_pointer(tab, x, y)
                        end.update(x=x, y=y)
                        await asyncio.sleep(delay)
                    spent_box[0] = time.monotonic() - started
                else:
                    for i in range(1, steps + 1):
                        # Take over stops the drag here; the finally below still lets go.
                        await presence.before_input(tab)
                        t = i / steps
                        x = int(start_x + (end_x - start_x) * t)
                        y = int(start_y + (end_y - start_y) * t)
                        await move_pointer(tab, x, y)
                        end.update(x=x, y=y)
                        # Against the clock, not a sleep per step: the drag takes duration_ms.
                        await asyncio.sleep(max(0.0, started + pause * i - time.monotonic()))
            finally:
                # Always let go: a button left down turns every later move into a drag.
                await held_input.release_button(tab, x, y, "left")
            BrowserState.last_mouse_xy.update(x=x, y=y)

        await _srv._dispatch_input(tab, gesture())
        if _srv._dialog_note(tab):
            if not pressed:
                return err(f"drag_and_drop: NOT dragged — moving the pointer to ({start_x},{start_y}) "
                           f"opened a dialog{_srv._dialog_note(tab)}. Nothing was pressed.")
            return ok(f"drag from ({start_x},{start_y}) interrupted{_srv._dialog_note(tab)}. "
                      f"It finishes once the dialog is answered.")
        how = (f", humanized (the pointer came to the start in {arrival.get('moves', 1)} moves over "
               f"{arrival.get('seconds', 0) * 1000:.0f} ms from {arrival.get('distance', 0):g} px away, then a rest "
               f"before the press, curved path, uneven pauses): "
               f"{spent_box[0] * 1000:.0f} ms from press to last move" if humanize else "")
        text = _srv._click_outcome(
            tab, f"dragged ({start_x},{start_y}) to ({end_x},{end_y})",
            f"method=cdp_mouse, {steps} moves{how}, pointer now at ({end['x']},{end['y']}), "
            f"left button released",
            before, await _srv._sig_after_action(tab, before),
        )
        return held_input.suffix(tab, text)
    except Exception as e:
        return err(str(e))


_BUTTONS = ("left", "right", "middle")


def _stroke_seconds(tool: str, duration_ms: Any, default_each: float, count: int,
                    floor: float = 0.0) -> tuple[float, Optional[str]]:
    """How long a drag takes, or an error. One gesture may run for TOOL_ACTION_TIMEOUT seconds at
    most (server._dispatch_input), so a longer one is refused up front, not cut off half way."""
    limit = max(1.0, float(_srv.TOOL_ACTION_TIMEOUT) - 5.0)
    if duration_ms is None:
        total = max(default_each * count, floor)
    elif (not isinstance(duration_ms, int) or isinstance(duration_ms, bool) or duration_ms < 0):
        return 0.0, err(f"{tool}: duration_ms must be a whole number of milliseconds, "
                        f"got {duration_ms!r}; nothing was sent")
    else:
        total = duration_ms / 1000
    if total > limit:
        fewer = ("steps" if tool == "drag_and_drop"
                 else "moves (fewer points, or a larger max_step_px)")
        return 0.0, err(f"{tool}: this would take {total:.1f} s, and one gesture may take at most "
                        f"{limit:.0f} s (TOOL_ACTION_TIMEOUT less 5); give a shorter duration_ms "
                        f"or fewer {fewer}. Nothing was sent")
    return total, None


def _bad_button(tool: str, button: Any) -> Optional[str]:
    if button not in _BUTTONS:
        return err(f"{tool}: button must be left, right or middle, not {button!r}; nothing was sent")
    return None


@mcp.tool()
async def mouse_down(x: int, y: int, button: str = "left", if_not_held: bool = False) -> str:
    """Press a mouse button at (x, y) and hold it until mouse_up; later moves are drags. Page reaction is not
    checked.

    x, y: viewport CSS px. button: left, right, middle. if_not_held: do nothing if already held (default False
    refuses). Released at close or Take over.

    More: tool_help("mouse_down")
    """
    bad = _bad_button("mouse_down", button)
    if bad:
        return bad
    try:
        tab = BrowserState.active_tab()
        outside = await _srv._outside_viewport(tab, x, y)
        if outside:
            return err(f"mouse_down: NOT pressed — {outside}")
        if button in held_input.held_buttons(tab):
            if if_not_held:
                return held_input.suffix(tab, ok(
                    f"mouse {button} was already held, nothing sent (if_not_held); the pointer "
                    f"did not move"))
            return err(f"mouse_down: {button} is already held; mouse_up it first. Nothing was sent "
                       f"[{held_input.summary(tab)}]")
        pressed = False

        async def gesture():
            nonlocal pressed
            await move_pointer(tab, x, y)
            check_gesture()
            pressed = True
            await held_input.press_button(tab, x, y, button)

        try:
            await _srv._dispatch_input(tab, gesture())
        except BaseException:
            if pressed:  # sent, or maybe sent: let go rather than leave it down unseen
                await held_input.release_button(tab, x, y, button)
            raise
        if _srv._dialog_note(tab) and not pressed:
            return err(f"mouse_down: NOT pressed — moving the pointer to ({x},{y}) opened a "
                       f"dialog{_srv._dialog_note(tab)}. Nothing was pressed.")
        BrowserState.last_mouse_xy.update(x=x, y=y)
        return held_input.suffix(tab, ok(
            f"pressed {button} at ({x},{y}) (buttons={held_input.buttons_mask(tab)}); "
            f"the page's reaction was not checked{_srv._dialog_note(tab)}"))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def mouse_up(x: Optional[int] = None, y: Optional[int] = None, button: str = "left") -> str:
    """Let go of a mouse button held with mouse_down.

    Args:
        x, y: where to let go. Left out, the pointer's last position (where mouse_down or the
            last move left it). Given and different from there, the pointer moves there first
            with the button still down, so the page sees the drag arrive.
        button: left | right | middle.

    A button that is not held says so and sends nothing. The page sees pointerup and mouseup
    with the buttons that remain down (0 when it was the only one).
    """
    bad = _bad_button("mouse_up", button)
    if bad:
        return bad
    if (x is None) != (y is None):
        return err("mouse_up: give both x and y, or neither; nothing was sent")
    try:
        tab = BrowserState.active_tab()
        if button not in held_input.held_buttons(tab):
            return ok(f"{button} was not held, so no mouse release was sent"
                      f"{(' [' + held_input.summary(tab) + ']') if held_input.summary(tab) else ''}")
        state = held_input._state(tab)
        here = (state.x, state.y) if state is not None else (None, None)
        if x is not None and (x, y) != here:
            outside = await _srv._outside_viewport(tab, x, y)
            if outside:
                return err(f"mouse_up: NOT released — {outside}. {button} is still held; "
                           f"mouse_up inside the viewport, or without x and y")
            await _srv._dispatch_input(tab, move_pointer(tab, x, y))
        out = await held_input.release_button(tab, x, y, button)
        if out is None:
            return ok(f"{button} was let go while this ran (a close or Take over); nothing more sent")
        if out["x"] is not None and out["y"] is not None:
            BrowserState.last_mouse_xy.update(x=int(out["x"]), y=int(out["y"]))
        lift = f"; the release could not be confirmed ({out['error']})" if out["error"] else ""
        return held_input.suffix(tab, ok(
            f"released {button} at ({out['x']},{out['y']}) (buttons={held_input.buttons_mask(tab)})"
            f"{lift}; the page's reaction was not checked"))
    except Exception as e:
        return err(str(e))


def _path_points(points: Any, tool: str) -> tuple[Optional[list], Optional[str]]:
    """[(x, y), ...] from a JSON list of [x, y] pairs or {x, y} objects, or an error text."""
    data = parse_json(points, None)
    if not isinstance(data, list) or len(data) < 2:
        return None, err(f"{tool}: points must be a JSON list of at least two [x, y] pairs or "
                         f"{{x, y}} objects; nothing was sent")
    if len(data) > 5000:
        return None, err(f"{tool}: {len(data)} points is more than the 5000 allowed; nothing was sent")
    out = []
    for i, p in enumerate(data):
        if isinstance(p, dict):
            p = [p.get("x"), p.get("y")]
        if (not isinstance(p, (list, tuple)) or len(p) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p)):
            return None, err(f"{tool}: point {i} is {data[i]!r}, not an [x, y] pair or an {{x, y}} "
                             f"object of numbers; nothing was sent")
        out.append((float(p[0]), float(p[1])))
    return out, None


@mcp.tool()
async def mouse_drag_path(points: list, button: str = "left",
                          duration_ms: Optional[int] = None,
                          max_step_px: float = MAX_STEP_PX, verify: bool = True,
                          humanize: bool = False) -> str:
    """Press at the first point, move through every point held, release at the last (draw, rotate, pan).

    points: JSON list of [x, y] or {"x", "y"}, viewport CSS px, 2 to 5000. button: left | right | middle.
    duration_ms: whole stroke (default 12 ms a move, at least 150; at most about 25 s).
    max_step_px: add moves so none jumps further (default 5; 0 = only your points).
    verify: say whether the page changed (default True). humanize: a hand's uneven pace and tremor, slower; for
    sites that score input.
    A page still loading may ignore the press: wait for it, then retry. The button is always released.

    More: tool_help("mouse_drag_path")
    """
    bad = _bad_button("mouse_drag_path", button)
    if bad:
        return bad
    pts, problem = _path_points(points, "mouse_drag_path")
    if problem:
        return problem
    assert pts is not None
    if (isinstance(max_step_px, bool) or not isinstance(max_step_px, (int, float))
            or not (max_step_px == 0 or 1 <= max_step_px <= 1000)):
        return err(f"mouse_drag_path: max_step_px must be 0 (no moves added) or a number from 1 to "
                   f"1000, got {max_step_px!r}; nothing was sent")
    given = len(pts)
    try:
        tab = BrowserState.active_tab()
        raw = await _srv._wait(tab.evaluate("innerWidth + 'x' + innerHeight", return_by_value=True),
                               timeout=5.0, what="viewport read")
        raw = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
        width, _, height = str(raw).partition("x")
        # The given points, before moves are added: one far outside would add thousands of them.
        if width.isdigit() and height.isdigit():
            off = [i for i, (px, py) in enumerate(pts)
                   if not (0 <= px < int(width) and 0 <= py < int(height))]
            if off:
                return err(f"mouse_drag_path: NOT dragged — {len(off)} of {len(pts)} points are "
                           f"outside the {width}x{height} viewport, where nothing receives them "
                           f"(first: point {off[0]} {pts[off[0]]}); nothing was pressed")
        if max_step_px:
            guess = sum(math.dist(a, b) for a, b in zip(pts, pts[1:])) / max_step_px
            if guess > 20000:  # far beyond what one gesture may take; do not build the list
                return err(f"mouse_drag_path: about {guess:.0f} moves would be needed at max_step_px="
                           f"{max_step_px:g}, more than one gesture may take; give fewer points or a "
                           f"larger max_step_px. Nothing was sent")
        flags: list = []
        pts, filled = fill_stroke(pts, float(max_step_px), flags)
        delays: list = []
        if humanize:
            from ..humanize import humanize_stroke
            pts, delays = humanize_stroke(pts, flags, float(max_step_px))
            total_s, problem = _stroke_seconds("mouse_drag_path", duration_ms, sum(delays) / len(delays) + 0.02,
                                               len(pts) - 1, floor=0.15)
            if problem:
                return problem
            if duration_ms is not None:
                scale = total_s / len(delays) / (sum(delays) / len(delays))
                delays = [d * scale for d in delays]
        else:
            total_s, problem = _stroke_seconds("mouse_drag_path", duration_ms, 0.012, len(pts) - 1,
                                               floor=0.15)
            if problem:
                return problem
        if button in held_input.held_buttons(tab):
            return err(f"mouse_drag_path: {button} is already held; mouse_up it first. Nothing was "
                       f"sent [{held_input.summary(tab)}]")
        # A canvas under the first point is sampled, as drag_and_drop does: the DOM does not show a
        # board or a drawing redraw.
        before = await _srv._page_sig(tab, point=pts[0]) if verify else {}
        pause = total_s / (len(pts) - 1)
        pressed = False
        moved = 0
        last = pts[0]
        spent = 0.0
        arrival: dict = {}

        async def gesture():
            nonlocal pressed, moved, last, spent
            if humanize:
                arrival.update(await humanized_travel(tab, pts[0][0], pts[0][1]))
            else:
                await move_pointer(tab, pts[0][0], pts[0][1])
            check_gesture()
            if humanize:
                await asyncio.sleep(random.uniform(0.1, 0.25))  # the hand rests on the first point
                check_gesture()
            pressed = True
            await held_input.press_button(tab, pts[0][0], pts[0][1], button)
            if humanize:
                await asyncio.sleep(random.uniform(0.05, 0.14))  # grip, then move
            started = time.monotonic()
            try:
                for i, (px, py) in enumerate(pts[1:], start=1):
                    await move_pointer(tab, px, py)
                    moved += 1
                    last = (px, py)
                    if humanize:
                        await asyncio.sleep(delays[i - 1])
                    else:
                        await asyncio.sleep(max(0.0, started + pause * i - time.monotonic()))
            finally:
                spent = time.monotonic() - started
                await held_input.release_button(tab, last[0], last[1], button)

        await _srv._dispatch_input(tab, gesture())
        if _srv._dialog_note(tab):
            if not pressed:
                return err(f"mouse_drag_path: NOT dragged — moving the pointer to the first point "
                           f"opened a dialog{_srv._dialog_note(tab)}. Nothing was pressed.")
            return ok(f"stroke interrupted after {moved} of {len(pts) - 1} moves"
                      f"{_srv._dialog_note(tab)}. The button is let go when it finishes.")
        BrowserState.last_mouse_xy.update(x=int(last[0]), y=int(last[1]))
        # Short: batch_actions keeps 160 characters of a step's result, and the verdict must be in them.
        sent = (f"{moved} moves in {spent * 1000:.0f} ms"
                f"{f' (steps <= {max_step_px:g} px)' if filled else ''}"
                f"{', humanized' if humanize else ''}")
        if humanize and arrival:
            sent += (f", the pointer came to the first point in {arrival.get('moves', 1)} moves over "
                     f"{arrival.get('seconds', 0) * 1000:.0f} ms")
        detail = f"{sent}, now at ({last[0]:g},{last[1]:g}), {button} released"
        head = f"dragged {button} through {given} points"
        if not verify:
            return held_input.suffix(tab, ok(
                f"{head} — {detail}; the page's reaction was not checked (verify=False)"))
        text = _srv._click_outcome(tab, head, detail, before, await _srv._sig_after_action(tab, before))
        quiet = "NO page change" in text
        beside = "" if text.startswith("Error") else await _beside_the_canvas(tab, pts, crossing_only=not quiet)
        if beside:
            text = text.rstrip(".") + beside
        return held_input.suffix(tab, text)
    except Exception as e:
        return err(str(e))


_BESIDE_CANVAS_JS = """(([x, y]) => {
  const at = document.elementFromPoint(x, y);
  if (!at || at.tagName === 'CANVAS') return null;
  let best = null;
  for (const c of document.querySelectorAll('canvas')) {
    const r = c.getBoundingClientRect(), left = Math.max(r.left, 0), top = Math.max(r.top, 0);
    const w = Math.min(r.right, innerWidth) - left, h = Math.min(r.bottom, innerHeight) - top;
    if (w < 40 || h < 40 || (best && best.w * best.h >= w * h)) continue;
    best = {x: Math.round(left), y: Math.round(top), w: Math.round(w), h: Math.round(h),
            inside: x >= r.left && x < r.right && y >= r.top && y < r.bottom};
  }
  return best && JSON.stringify({...best, on: at.tagName.toLowerCase() + (at.id ? '#' + at.id : '')});
})(%s)"""


async def _beside_the_canvas(tab: Any, pts: list, crossing_only: bool = False) -> str:
    """Whether a stroke began outside the page's canvas, and where that is. A drag begun 40 px beside a 3D board did
    nothing, and the result did not say why. crossing_only, for a stroke after which the page changed (the board's
    cursor style is enough for that): said only when the stroke went on over the canvas."""
    point = pts[0]
    try:
        raw = await _srv._wait(tab.evaluate(_BESIDE_CANVAS_JS % json.dumps(list(point[:2])), return_by_value=True),
                               timeout=2.0, what="canvas look")
        raw = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
        seen = json.loads(raw)
    except Exception:
        return ""
    if not isinstance(seen, dict):
        return ""
    box = f"x {seen['x']} to {seen['x'] + seen['w']}, y {seen['y']} to {seen['y'] + seen['h']}"
    if crossing_only and (seen["inside"] or not any(
            0 <= p[0] - seen["x"] < seen["w"] and 0 <= p[1] - seen["y"] < seen["h"] for p in pts)):
        return ""
    if seen["inside"]:
        return f". The press went to <{seen['on']}>, which lies over the page's canvas ({box})"
    return (f". The stroke BEGAN OUTSIDE the page's canvas: the press went to <{seen['on']}>, and the canvas is at "
            f"{box}")


@mcp.tool()
async def key_down(key: str, repeat: bool = True, if_not_held: bool = False) -> str:
    """Press a key and keep it down until key_up (real events), across calls and workflow steps.

    key: one character or name (ArrowRight, Space, Shift); not a combination, hold modifiers with their own
    key_down. repeat: send keyboard-like repeats after 500 ms (modifiers never).
    if_not_held: do nothing if already held (default False refuses). Held keys are listed in every result and
    released at close or Take over.

    More: tool_help("key_down")
    """
    if not key or (len(key) > 1 and not key.endswith("+") and "+" in key):
        return err("key_down: give one key, not a combination: key_down('Shift'), then press the "
                   "other key; nothing was sent")
    try:
        tab = BrowserState.active_tab()
        try:
            params = key_event_params(key)
        except ValueError as e:
            return err(str(e))
        name = held_input.key_name(params)
        if held_input.has_key(tab, params):
            if if_not_held:
                return held_input.suffix(tab, ok(
                    f"{name} was already held, nothing sent (if_not_held); its repeat and "
                    f"modifiers are as the first key_down set them"))
            return err(f"key_down: {name} is already held; key_up it first. Nothing was sent "
                       f"[{held_input.summary(tab)}]")
        await _srv._dispatch_input(tab, held_input.hold_key(tab, params, repeat))
        if not held_input.has_key(tab, params):
            return err(f"key_down: {name} went down but was let go while this ran (a close or "
                       f"Take over)")
        note = ("" if held_input.is_modifier_key(params) or not repeat
                else "; repeats after 500 ms like a keyboard (repeat=False sends one keydown)")
        return held_input.suffix(tab, ok(
            f"pressed {name} down{note}{_srv._dialog_note(tab)}; the page's reaction was not checked"))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def key_up(key: str) -> str:
    """Let go of a key held with key_down (or one a hold_ms press has not finished).

    A key that is not held says so and sends nothing. The result says how long it was held and
    how many repeat keydowns went out, and lists what is still held.
    """
    try:
        tab = BrowserState.active_tab()
        try:
            params = key_event_params(key)
        except ValueError as e:
            return err(str(e))
        name = held_input.key_name(params)
        out = await held_input.release_key(tab, params)
        if out is None:
            summary = held_input.summary(tab)
            return ok(f"{name} was not held, so no keyup was sent"
                      f"{' [' + summary + ']' if summary else '; nothing is held'}")
        lift = f"; the keyup could not be confirmed ({out['error']})" if out["error"] else ""
        reps = f", {out['repeats']} repeat keydowns" if out["repeats"] else ""
        left = held_input.summary(tab)
        return ok(f"released {name} after {out['held_ms']} ms{reps}{lift}; "
                  f"{left if left else 'nothing is held'}; the page's reaction was not checked")
    except Exception as e:
        return err(str(e))


if held_input.result_notice not in _app_module.RESULT_FILTERS:
    _app_module.RESULT_FILTERS.append(held_input.result_notice)


@mcp.tool()
async def wait_for(selector: Optional[str] = None, text: Optional[str] = None,
                    timeout: float = 10.0, frame_url: Optional[str] = None) -> str:
    """Wait until selector exists or text is visible on the page. With neither, just sleep.

    Args:
        selector: CSS selector to wait for in the top document (#pay:enabled: until the button can be pressed)
        text: rendered text to wait for
        timeout: seconds before an error says it never came
        frame_url: regex: wait until a frame whose URL matches exists, cross-origin ones
            included (the URLs list_frames shows). A frame filled by a form post (3-D Secure)
            has no src in the DOM, so iframe[src*=...] never matches it. Use one of
            selector, text or frame_url.
    """
    if sum(1 for given in (selector, text, frame_url) if given) > 1:
        return err("wait_for: give one of selector, text or frame_url; nothing was waited for")
    try:
        tab = BrowserState.active_tab()
        if frame_url:
            from ..refs import all_frames
            try:
                regex = re.compile(frame_url)
            except re.error as exc:
                return err(f"wait_for: frame_url is not a valid regex: {exc}")
            deadline = time.monotonic() + timeout
            seen: list[str] = []
            while True:
                try:
                    frames = await asyncio.wait_for(all_frames(tab), timeout=max(
                        1.0, min(5.0, deadline - time.monotonic())))
                except Exception:
                    frames = []
                seen = [str(f["frame"].url) for f in frames if f["frame"] is not None]
                for found in frames:
                    url = str(found["frame"].url) if found["frame"] is not None else ""
                    if found["depth"] > 0 and regex.search(url):
                        where = "out of process" if found["conn"] is not tab else "in process"
                        return ok(f"frame matching {frame_url!r} appeared: {short_url(url)} "
                                  f"(depth {found['depth']}, {where})")
                if time.monotonic() >= deadline:
                    listed = "; ".join(u[:120] for u in seen[1:6]) or "none"
                    return err(f"no frame URL matched {frame_url!r} after {timeout}s; "
                               f"child frames seen: {listed}")
                await asyncio.sleep(0.25)
        if selector:
            # Not Tab.wait_for: it sleeps 0.5 s after every look, the one that found the element included.
            deadline = time.monotonic() + timeout
            while await tab.query_selector(selector) is None:
                if time.monotonic() >= deadline:
                    return err(f"{selector} did not appear within {timeout:g}s")
                await asyncio.sleep(0.1)
            return ok(f"{selector} appeared")
        if text:
            # Rendered text. tab.find also matches display:none nodes and <script> bodies.
            needle = json.dumps(text)
            expr = (f"[window, ...Array.from(window.frames)].some(w => {{ try {{ "
                    f"return {visible_text('w.document.body')}.includes({needle}); "
                    f"}} catch (e) {{ return false; }} }})")
            deadline = time.monotonic() + timeout
            while True:
                if await _srv._eval_checked(tab, expr) is True:
                    return ok(f"{text!r} found")
                if time.monotonic() >= deadline:
                    return err(f"{text!r} is not visible on the page after {timeout}s")
                await asyncio.sleep(0.2)
        await asyncio.sleep(timeout)
        return ok(f"slept {timeout}s")
    except Exception as e:
        return err(str(e))


async def _text_settled(tab, selector: Optional[str], hold: float, timeout: float, poll: float) -> str:
    """wait_for_change(stable_ms=): the text differs from the one at the call, and then holds still for `hold`.

    Says lengths and never the text, which get_text reads with the person's page masks applied."""
    where = f"the text of {selector!r}" if selector else "the page's text"
    source = (f"[...document.querySelectorAll({json.dumps(selector)})].map(e => e.innerText ?? e.textContent ?? '')"
              if selector else f"[{visible_text()}]")

    async def read() -> tuple:
        got = json.loads(await _srv._eval_checked(tab, "(() => { const all = " + source + "; const t = all.join('\\n');"
                         " let h = 0; for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) | 0;"
                         " return JSON.stringify([all.length, t.length, h, location.href]); })()"))
        return tuple(got)

    clock = time.monotonic
    started = clock()
    first = last = await read()
    since, changed_at = started, None
    while clock() - started < timeout:
        await asyncio.sleep(max(0.02, min(poll, hold / 2)))
        now = await read()
        if now != last:
            last, since = now, clock()
            changed_at = changed_at or since
        elif changed_at and last != first and clock() - since >= hold:
            moved = f", now at {last[3]}" if last[3] != first[3] else ""
            return ok(f"{where} changed after {changed_at - started:.1f}s and has stayed the same for "
                      f"{(clock() - since) * 1000:.0f} ms ({first[1]} to {last[1]} characters{moved}). "
                      f"Read it with get_text")
    if last == first:
        none = f" (nothing matches {selector!r})" if selector and not last[0] else ""
        what = "changed and came back to what it was" if changed_at else "did not change"
        return err(f"timeout after {timeout}s: {where} {what} since this call{none}. If it had finished before the call, "
                   f"it is there to read now ({last[1]} characters)")
    return err(f"timeout after {timeout}s: {where} changed ({first[1]} to {last[1]} characters) but did not stay the same "
               f"for {hold * 1000:.0f} ms; it last changed {clock() - since:.1f}s ago. Give more timeout, or a selector "
               f"without a clock or a counter in it")


@mcp.tool()
async def wait_for_change(selector: Optional[str] = None, text: Optional[str] = None,
                          url_contains: Optional[str] = None,
                          gone: bool = False, stable_ms: Optional[int] = None,
                          timeout: float = 10.0, poll: float = 0.25) -> str:
    """Wait until the page changes and say what changed. No arguments: any structural change from now.

    selector, text, url_contains: what to wait for. gone: wait for it to disappear. timeout: seconds (error).
    poll: seconds between checks. stable_ms: wait until the visible text (of selector, else the page) differs from
    now and then stays the same this long (50 to 60000): a streamed answer, live search results, a new total.

    More: tool_help("wait_for_change")
    """
    if stable_ms is not None:
        if text or url_contains or gone:
            return err("wait_for_change: stable_ms goes with selector or alone, not with text, url_contains or gone; "
                       "nothing was waited for")
        if not 50 <= stable_ms <= 60000:
            return err(f"wait_for_change: stable_ms must be 50 to 60000, got {stable_ms}; nothing was waited for")
        try:
            return await _text_settled(BrowserState.active_tab(), selector, stable_ms / 1000, timeout, poll)
        except Exception as e:
            return err(str(e))
    try:
        tab = BrowserState.active_tab()
        loop = asyncio.get_event_loop()
        started = loop.time()
        baseline = await _srv._page_sig(tab) if not (selector or text or url_contains) else {}

        def _cond_js() -> Optional[str]:
            if selector:
                return ("(() => JSON.stringify({hit: !!document.querySelector(%s)}))()"
                        % json.dumps(selector))
            if text:
                return f"JSON.stringify({{hit: {visible_text()}.includes({json.dumps(text)})}})"
            return None

        expr = _cond_js()
        while loop.time() - started < timeout:
            elapsed = round(loop.time() - started, 2)
            if url_contains:
                cur = await get_url(tab)
                if url_contains in (cur or ""):
                    return ok(f"url now contains {url_contains!r} after {elapsed}s — {cur}")
            elif expr:
                v = await _srv._eval_checked(tab, expr)
                hit = bool(json.loads(v).get("hit")) if v else False
                if hit != gone:  # gone=False → want hit; gone=True → want !hit
                    what = selector or repr(text)
                    verb = "disappeared" if gone else "appeared"
                    return ok(f"{what} {verb} after {elapsed}s")
            else:
                cur = await _srv._page_sig(tab)
                if baseline and cur and (
                    cur.get("url") != baseline.get("url")
                    or cur.get("nodes") != baseline.get("nodes")
                    or cur.get("len") != baseline.get("len")
                    or cur.get("hash") != baseline.get("hash")
                ):
                    if cur.get("url") != baseline.get("url"):
                        return ok(f"page navigated after {elapsed}s → {cur.get('url')}")
                    return ok(
                        f"DOM changed after {elapsed}s "
                        f"(nodes {baseline.get('nodes')}→{cur.get('nodes')}, "
                        f"html {baseline.get('len')}→{cur.get('len')} chars)"
                    )
            await asyncio.sleep(poll)

        target = (selector or (repr(text) if text else None)
                  or (f"url containing {url_contains!r}" if url_contains else "any DOM change"))
        return err(f"timeout after {timeout}s waiting for {target} — nothing changed")
    except Exception as e:
        return err(str(e))


# A document younger than this when wait_for_navigation is called is the navigation it was called for: the
# click before it already waited for the page.
_JUST_NAVIGATED_S = 10.0


async def _document_now(tab) -> dict:
    """{began, age, url} of the tab's document ({} while it cannot be read, as between two documents)."""
    try:
        return json.loads(await asyncio.wait_for(_srv.evaluate_isolated(
            tab, "JSON.stringify({began: performance.timeOrigin, age: performance.now() / 1000, "
                 "url: location.href})"), timeout=2.0) or "{}")
    except Exception:
        return {}


@mcp.tool()
async def wait_for_navigation(timeout: float = 15.0) -> str:
    """Wait until the tab goes to another page (or an app changes the URL) and that page finished loading.

    A page that began loading in the last 10 s counts, so call it right after the click. An error when no
    navigation came within timeout seconds. For a known address prefer wait_for_url.
    """
    try:
        tab = BrowserState.active_tab()
        deadline = time.monotonic() + timeout
        first = await _document_now(tab)
        moved = not first or first["age"] < _JUST_NAVIGATED_S
        while not moved and time.monotonic() < deadline:
            await asyncio.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
            now = await _document_now(tab)
            moved = not now or (now["began"], now["url"]) != (first["began"], first["url"])
        if moved:
            await asyncio.sleep(min(0.25, max(0.0, deadline - time.monotonic())))  # a redirect still committing
        loaded = await _srv._wait_load_complete(tab, max(0.0, deadline - time.monotonic()))
        url, _title = await _srv._page_facts_for_report(tab)
        if not moved:
            return err(f"no navigation within {timeout:g}s: the tab is still at {url}, a page that had been open for "
                       f"{first['age']:.0f}s when this was called"
                       + ("" if loaded else " and has not finished loading"))
        if not loaded:
            return err(f"the page at {url} had not finished loading after {timeout}s")
        if error_page.is_error_page(url):
            return err(f"the tab went to {error_page.arrived({'url': url, 'error_page': await error_page.look(tab)})}")
        return ok(f"navigated to {url}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def wait_for_url(pattern: str, timeout: float = 15.0) -> str:
    """Wait until URL matches a regex pattern."""
    try:
        tab = BrowserState.active_tab()
        regex = re.compile(pattern)
        deadline = time.time() + timeout
        while time.time() < deadline:
            cur = await get_url(tab)
            if regex.search(cur):
                return ok(f"URL matches: {cur}")
            await asyncio.sleep(0.3)
        return err(f"timeout waiting for URL {pattern}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def wait_for_response(url_pattern: str, timeout: float = 15.0, allow_on_masked_page: bool = False) -> str:
    """Wait for a network response whose URL matches regex.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        tab = BrowserState.active_tab()
        regex = re.compile(url_pattern)
        matched: dict[str, Any] = {}
        from nodriver.cdp import network as cdp_network
        # CDP does NOT dispatch Network.responseReceived unless the Network
        # domain is enabled on this tab — without this the handler never fires
        # and the tool always (falsely) times out. Mirrors network_start /
        # network_get / auth_capture / wait_for_request. Idempotent.
        try:
            await tab.send(cdp_network.enable())
        except Exception:
            pass

        async def handler(event):
            if hasattr(event, "response") and regex.search(event.response.url):
                matched["url"] = event.response.url
                matched["status"] = event.response.status

        tab.add_handler(cdp_network.ResponseReceived, handler)
        try:
            deadline = time.time() + timeout
            while time.time() < deadline and "url" not in matched:
                await asyncio.sleep(0.2)
        finally:
            # Drop ONLY our handler. nodriver's remove_handler(evt, fn) deletes
            # the whole handler list for that event (clobbering a concurrent
            # network_start/auth_capture capture); filter the list directly.
            try:
                tab.handlers[cdp_network.ResponseReceived].remove(handler)
            except (KeyError, ValueError):
                pass
        if "url" in matched:
            return ok(f"response {matched['status']} {matched['url']}")
        return err("timeout")
    except Exception as e:
        return err(str(e))


# ══════════════════════════════════════════════════════════════════════════
# 6. WAIT AND CLICK
# ══════════════════════════════════════════════════════════════════════════

# One script, polled inside the page. It returns in the same task that hit-tested the target, so
# the point it hands back was valid at that moment and the Python side adds only one CDP round
# trip before the press. wait_for then click was two trips and a settle in between; a target that
# lives 600 to 1500 ms was gone by the click (a whack-a-mole page).
_POLL_JS = r"""
(async () => {
  const cfg = __CONFIG__;
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const wall = () => performance.timeOrigin + performance.now();
  const describe = n => {
    if (!n || n.nodeType !== 1) return 'nothing';
    let s = n.tagName.toLowerCase();
    if (n.id) s += '#' + String(n.id).slice(0, 40);
    const c = typeof n.className === 'string' ? n.className.trim().split(/\s+/).filter(Boolean) : [];
    if (c.length) s += '.' + c.slice(0, 3).join('.');
    const t = (n.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 30);
    return '<' + s + '>' + (t ? ' ' + JSON.stringify(t) : '');
  };
  const topAt = (x, y) => {
    let el = document.elementFromPoint(x, y);
    for (let i = 0; el && el.shadowRoot && i < 20; i++) {
      const inner = el.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === el) break;
      el = inner;
    }
    return el;
  };
  const inside = (el, top) => {
    for (let n = top; n; n = n.parentNode || n.host) if (n === el) return true;
    return false;
  };
  const inView = (x, y) => x >= 0 && y >= 0 && x < innerWidth && y < innerHeight;
  const check = el => {
    if (!el.isConnected) return {why: 'it is detached from the document', node: el};
    let r = el.getBoundingClientRect();
    let kids = 0;
    if (!(r.width > 0 && r.height > 0)) {
      // A 0x0 box (a game target placed by a transform, its rings are the children): the union of
      // the visible descendants' boxes, which getBoundingClientRect gives after transforms.
      let l = Infinity, t = Infinity, rr = -Infinity, b = -Infinity;
      for (const d of Array.from(el.querySelectorAll('*')).slice(0, 500)) {
        const q = d.getBoundingClientRect();
        if (!(q.width > 0 && q.height > 0)) continue;
        if (d.checkVisibility && !d.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
        l = Math.min(l, q.left); t = Math.min(t, q.top); rr = Math.max(rr, q.right); b = Math.max(b, q.bottom);
        kids++;
      }
      if (!kids) return {why: 'it has no size (hidden or collapsed)', node: el};
      r = {left: l, top: t, width: rr - l, height: b - t};
    } else if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) {
      return {why: 'it is hidden (display, visibility or opacity)', node: el};
    }
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    if (!inView(x, y)) return {why: 'its centre (' + Math.round(x) + ',' + Math.round(y) + ') is outside the viewport', node: el};
    const top = topAt(x, y);
    if (!top) return {why: 'nothing is at its centre', node: el};
    if (!inside(el, top)) return {why: 'its centre is covered by', node: top};
    return {ok: true, x, y, el, top, kids, w: r.width, h: r.height};
  };
  const bySelector = () => {
    let list;
    try { list = document.querySelectorAll(cfg.selector); }
    catch (e) { return {fatal: 'invalid selector: ' + e.message}; }
    if (!list.length) return {why: 'no element matches the selector'};
    let first = null;
    for (const el of list) {
      const c = check(el);
      if (c.ok) { c.n = list.length; return c; }
      if (!first) first = c;
    }
    first.n = list.length;
    first.why = (list.length > 1 ? 'none of ' + list.length + ' matches is clickable; the first: ' : '') + first.why;
    return first;
  };
  const byExpression = async () => {
    let v;
    try { v = await (
__EXPRESSION__
    ); }
    catch (e) { return {why: 'the expression threw: ' + String(e && e.message || e).slice(0, 120)}; }
    if (v === null || v === undefined || v === false) return {why: 'the expression returned ' + v};
    if (v && v.nodeType === 1) return check(v);
    if (v && typeof v.x === 'number' && typeof v.y === 'number' && isFinite(v.x) && isFinite(v.y)) {
      if (!inView(v.x, v.y)) return {why: 'the point (' + v.x + ',' + v.y + ') is outside the viewport'};
      const top = topAt(v.x, v.y);
      if (!top) return {why: 'nothing is at the point (' + v.x + ',' + v.y + ')'};
      return {ok: true, x: v.x, y: v.y, top};
    }
    return {fatal: 'the expression returned ' + (typeof v) + ', not an element or {x, y}'};
  };
  const t0 = performance.now();
  let polls = 0;
  for (;;) {
    polls++;
    const r = cfg.selector !== null ? bySelector() : await byExpression();
    if (r.fatal) return {ok: false, fatal: r.fatal, polls};
    const waited = performance.now() - t0;
    if (r.ok) {
      const out = {ok: true, x: r.x, y: r.y, target: r.el ? describe(r.el) : null, at: describe(r.top),
                   seen: wall(), waited, polls, n: r.n || null, kids: r.kids || 0,
                   w: r.w || null, h: r.h || null};
      if (cfg.sig) { try { out.sig = __SIG__; } catch (e) {} }
      return out;
    }
    if (waited >= cfg.timeout) {
      return {ok: false, why: r.why, node: r.node ? describe(r.node) : null, polls, waited, n: r.n || null};
    }
    await sleep(Math.max(0, Math.min(cfg.poll, cfg.timeout - waited)));
  }
})()
"""


async def _poll_for_target(tab: Any, selector: Optional[str], expression: Optional[str],
                           timeout_ms: float, poll_ms: int, want_sig: bool) -> dict:
    """Run the polling script and return what it answered. A selector is polled in the frame's
    isolated world (the page's globals stay untouched); an expression needs the page's own."""
    from nodriver import cdp
    from .. import refs
    source = (_POLL_JS.replace("__CONFIG__", json.dumps({
        "selector": selector, "timeout": timeout_ms, "poll": poll_ms, "sig": want_sig}))
        .replace("__EXPRESSION__", expression or "null")
        .replace("__SIG__", self_changes.around(_srv._PAGE_SIG_JS, None)))
    budget = timeout_ms / 1000 + 5.0
    worlds: list[Any] = [False, True] if selector is not None else [None]
    for fresh in worlds:
        ctx = None
        script = source
        if fresh is not None:
            try:
                world = await refs._world_context(tab, str(tab.target.target_id), fresh)
            except Exception:
                ctx, script = None, source  # the page's world: the DOM answers the same
            else:
                ctx, script = world.ctx, refs.guard(source, world)
        result, thrown = await _srv._wait(
            tab.send(cdp.runtime.evaluate(
                script, context_id=ctx, await_promise=True, return_by_value=True,
                allow_unsafe_eval_blocked_by_csp=True)),
            timeout=budget, what="wait_and_click poll")
        if thrown is not None:
            if fresh is False and refs._is_stale(thrown):
                continue
            raise RuntimeError(_srv._js_exception_text(thrown))
        value = getattr(result, "value", None)
        if not isinstance(value, dict):
            raise RuntimeError("the poll returned no answer")
        return value
    raise RuntimeError("the poll could not run in a fresh world")


@mcp.tool()
async def wait_and_click(selector: Optional[str] = None, expression: Optional[str] = None,
                         timeout: float = 10.0, poll_ms: int = 20, button: str = "left",
                         verify: bool = True, reaction_ms: Optional[list] = None) -> str:
    """Wait for a target to be clickable and press it in the same trip, for targets that live under a second
    (whack-a-mole, a short toast). Use this instead of wait_for then click. No scroll or hover; offscreen targets
    and iframe elements are not reached.

    selector: CSS (first clickable match, isolated world). expression: JS returning an element or {x, y}, or
    null while not there. Give exactly one.
    timeout: seconds; never clickable is an error saying why, nothing pressed. poll_ms: default 20.
    button: "left", "right", "middle". verify: say whether the page changed (default True).
    reaction_ms: [low, high] ms to react and move like a person before pressing; use on sites that score input
    timing, else leave out. A target that disappears meanwhile is not pressed.

    More: tool_help("wait_and_click")
    """
    problem = _wait_and_click_problem(selector, expression, button, timeout, poll_ms, reaction_ms)
    if problem:
        return err(problem)
    react = None if reaction_ms is None else (float(reaction_ms[0]), float(reaction_ms[1]))
    try:
        tab = BrowserState.active_tab()
        # Refuse a held browser and arm the dialog watch before polling, not between the poll and
        # the press; _dispatch_input meets both again, which costs nothing once they are set.
        await presence.before_input(tab)
        try:
            await _srv._watch_dialogs(tab)
        except Exception:
            pass
        known: dict = {}
        if verify:
            known = await _srv._page_sig(tab, pages=True)
        try:
            found = await _poll_for_target(
                tab, selector, expression, timeout * 1000.0, poll_ms, verify)
        except Exception as exc:
            return err(f"wait_and_click: NOT clicked, nothing was pressed: the poll failed "
                       f"({_srv._exc_text(exc)}){_srv._dialog_note(tab)}")
        if found.get("fatal"):
            return err(f"wait_and_click: NOT clicked, nothing was pressed: {found['fatal']}")
        if not found.get("ok"):
            what = found.get("why") or "the target never became clickable"
            if found.get("node"):
                what += f" {found['node']}"
            return err(
                f"wait_and_click: NOT clicked: the target never became clickable within "
                f"{timeout:g}s ({found.get('polls')} polls, one every {poll_ms}ms). The last poll "
                f"refused it: {what}. Nothing was pressed. Only the main document is searched.")
        reacted, hold_s = "", 0.0
        if react is not None:
            found, hold_s, reacted, problem = await _react_to_target(tab, found, react, selector,
                                                                     expression, verify)
            if problem:
                return err(problem)
        x, y = float(found["x"]), float(found["y"])
        seen_wall = float(found["seen"])
        pressed_at = await _press_at(tab, x, y, button, hold_s)
        gap = max(0, round(pressed_at - seen_wall))
        return await _wait_and_click_report(tab, found, known, x=x, y=y, button=button, gap=gap,
                                            reacted=reacted, verify=verify)
    except Exception as e:
        return err(f"wait_and_click: {_srv._exc_text(e)}")


def _wait_and_click_problem(selector: Optional[str], expression: Optional[str], button: str,
                            timeout: float, poll_ms: int, reaction_ms: Optional[list]) -> str:
    """Why wait_and_click's arguments are refused before anything is read or pressed, or ""."""
    if (selector is None) == (expression is None):
        return "wait_and_click: give exactly one of selector or expression"
    if (selector is not None and not str(selector).strip()) or (
            expression is not None and not str(expression).strip()):
        return "wait_and_click: selector or expression is empty"
    if button not in ("left", "right", "middle"):
        return f"wait_and_click: button must be left, right or middle, not {button!r}"
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 600:
        return "wait_and_click: timeout must be a number of seconds, above 0 and at most 600"
    if isinstance(poll_ms, bool) or not isinstance(poll_ms, int) or not 10 <= poll_ms <= 60_000:
        return "wait_and_click: poll_ms must be an integer between 10 and 60000"
    if reaction_ms is not None:
        if (not isinstance(reaction_ms, (list, tuple)) or len(reaction_ms) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           for v in reaction_ms)
                or not 0 <= reaction_ms[0] <= reaction_ms[1] <= 30_000):
            return (f"wait_and_click: reaction_ms must be [low, high] milliseconds, "
                    f"0 <= low <= high <= 30000, got {reaction_ms!r}; nothing was sent")
    return ""


async def _react_to_target(tab: Any, found: dict, react: tuple, selector: Optional[str],
                           expression: Optional[str], verify: bool) -> tuple[dict, float, str, str]:
    """reaction_ms: see the target and move to it as a person does, then check it again. Returns
    (the target now, how long to hold the button, the result's note, "") or a refusal last."""
    delay_ms = random.uniform(*react)
    x0, y0 = float(found["x"]), float(found["y"])
    width = None
    if found.get("w") and found.get("h"):
        width = min(float(found["w"]), float(found["h"]))
    begin = last_pointer()
    dist = math.hypot(x0 - begin[0], y0 - begin[1]) if begin else 160.0
    # The delay covers perceiving the target and moving to it: a far target leaves less of
    # it for perceiving, and when the range is shorter than the move needs, the delay is
    # 100 ms of perceiving plus the move (Fitts' law), so it grows with the distance.
    move_s = fitts_seconds(dist, width)
    see_s = max(0.1, delay_ms / 1000 - move_s)
    began = time.monotonic()
    try:
        await asyncio.sleep(see_s)
        if move_s:
            await _srv._dispatch_input(tab, humanized_travel(
                tab, x0, y0, start=begin, width=width, duration=move_s))
        else:
            await _srv._dispatch_input(tab, move_pointer(tab, x0, y0))
        again = await _poll_for_target(tab, selector, expression, 1.0, 10, verify)
        if again.get("ok") and math.hypot(float(again["x"]) - x0, float(again["y"]) - y0) >= 1.5:
            # The target moved while the pointer travelled: a short correction onto it.
            await _srv._dispatch_input(tab, humanized_travel(
                tab, float(again["x"]), float(again["y"]), start=(x0, y0),
                width=width, duration=random.uniform(0.06, 0.12)))
    except Exception as exc:
        return found, 0.0, "", (
            f"wait_and_click: NOT clicked, nothing was pressed: the target was found "
            f"but could not be checked again after the {delay_ms:.0f} ms reaction "
            f"delay ({_srv._exc_text(exc)}){_srv._dialog_note(tab)}")
    spent_ms = (time.monotonic() - began) * 1000
    if not again.get("ok"):
        why = again.get("fatal") or again.get("why") or "it was not clickable"
        if again.get("node"):
            why += f" {again['node']}"
        return found, 0.0, "", (
            f"wait_and_click: NOT clicked: the target went away during the "
            f"{spent_ms:.0f} ms reaction delay ({why}). Nothing was pressed; the "
            f"pointer was left near ({x0:.1f},{y0:.1f})")
    hold_s = hold_seconds()
    reacted = (f"; reaction delay {spent_ms:.0f} ms (asked {react[0]:g} to {react[1]:g}; "
               f"{see_s * 1000:.0f} ms to see it, then the pointer moved {dist:.0f} px along a "
               f"curve in {move_s * 1000:.0f} ms, Fitts' law for a "
               f"{f'{width:.0f} px' if width else 'default 24 px'} target), the target was "
               f"checked again, and the button is held {hold_s * 1000:.0f} ms")
    return {**again, "waited": found.get("waited"), "polls": found.get("polls")}, hold_s, reacted, ""


async def _press_at(tab: Any, x: float, y: float, button: str, hold_s: float) -> float:
    """The trusted press and release. Returns when the press went out, wall clock in ms."""
    from nodriver import cdp
    from ..humanize import button_mask, check_gesture
    pressed: dict[str, float] = {}

    async def press() -> None:
        check_gesture()
        presence.note_pointer(tab, x, y, pressed=True)
        try:
            from .. import recording
            recording.note_click(tab, x, y)
        except Exception:
            pass
        pressed["at"] = time.time() * 1000.0
        await tab.send(cdp.input_.dispatch_mouse_event(
            "mousePressed", x=x, y=y, button=_mouse_button(button),
            buttons=button_mask(button), click_count=1, modifiers=held_input.modifiers(tab)))
        try:
            if hold_s:
                await asyncio.sleep(hold_s)  # a hand holds a click 60 to 150 ms
        finally:
            await asyncio.shield(tab.send(cdp.input_.dispatch_mouse_event(
                "mouseReleased", x=x, y=y, button=_mouse_button(button),
                buttons=0, click_count=1, modifiers=held_input.modifiers(tab))))

    await _srv._dispatch_input(tab, press())
    return pressed.get("at", time.time() * 1000.0)


async def _wait_and_click_report(tab: Any, found: dict, known: dict, *, x: float, y: float, button: str,
                                 gap: int, reacted: str, verify: bool) -> str:
    """What was pressed, how late, and whether the page changed."""
    waited = round(float(found.get("waited") or 0))
    where = f"({x:.1f},{y:.1f})"
    many = (f", the first clickable of {found['n']} matches" if (found.get("n") or 0) > 1 else "")
    detail = (f"the target was clickable {waited}ms into the wait ({found.get('polls')} polls)"
              f"{many}; pressed {gap}ms after that poll's hit test, which found "
              f"{found.get('at')} at the point (not read again before the press)")
    if found.get("target") and found["target"] != found.get("at"):
        detail += f"; the target is {found['target']}"
    if found.get("kids"):
        detail += (f"; the target's own box has no size, so the point is the centre of its "
                   f"{found['kids']} visible descendant(s)")
    detail += reacted
    head = f"clicked {where}"
    if button != "left":
        head = f"{button}-clicked {where}"
    if not verify:
        return ok(f"{head} — {detail}; the page was not read after the press (verify=False)"
                  f"{_srv._dialog_note(tab)}")
    before: dict = {}
    with contextlib.suppress(Exception):
        before = json.loads(found.get("sig") or "{}")
    if before and known.get("pages") is not None:
        before["pages"] = known["pages"]
        before["opened_here"] = known.get("opened_here", [])
    after = await _srv._sig_after_action(tab, before, None, pages=True) if before else {}
    return _srv._click_outcome(tab, head, detail, before, after)
