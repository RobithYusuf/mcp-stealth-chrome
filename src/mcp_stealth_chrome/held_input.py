"""Keys and mouse buttons the agent holds down, per tab.

A key or a button left down turns every later action into a drag or a shortcut, so this module
is built around letting go. It keeps, per CDP target, which keys and buttons are down, the last
pointer position and a repeater for each held key. Everything that sends input reads it:

- `move_pointer` (humanize.py) puts the held buttons and modifiers on every mouseMoved, so a move
  while a button is down is a drag move, not a hover.
- `press_key` adds the modifiers held with key_down to its own event.
- `release_all` lets go of everything: a browser or tab closing, the person pressing Take over
  (a watcher polls the overlay while anything is held) and the tools' own `finally` paths.
  What was released and why reaches the next result (`result_notice`).

Releasing never goes through `presence.before_input`: input is refused once the person holds the
browser, and the release is the one input that must still get through.

Auto-repeat, measured on Chrome 158 over CDP: a single keyDown reaches the page once, however
long the key stays down. Chrome never repeats a CDP key by itself. A person's held key sends
keydown with repeat=true after about 500 ms and then about every 33 ms, and a page that moves a
piece one step per keydown, or a text field, depends on that stream. So a held key repeats the
way a keyboard does (`repeat=True`, the default), except modifier keys, which a keyboard does
not repeat; `repeat=False` sends the one keydown only.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Optional

from nodriver import cdp

from .helpers import target_key

# Chrome's modifier bits for Input.dispatchKeyEvent and dispatchMouseEvent.
MODIFIER_BITS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}
_SHORTCUT_BITS = 1 | 2 | 4  # a key with one of these held is a shortcut: it carries no text

REPEAT_DELAY = 0.5   # a keyboard starts repeating after about this long
REPEAT_EVERY = 0.033  # and then about every 33 ms
SEND_LIMIT = 2.0      # one release event may take this long before it is given up on
WATCH_EVERY = 0.15    # how often the takeover watcher looks while anything is held


class _Key:
    __slots__ = ("name", "params", "since", "task", "repeats")

    def __init__(self, name: str, params: dict) -> None:
        self.name = name
        self.params = params
        self.since = time.monotonic()
        self.task: Optional[asyncio.Future] = None
        self.repeats = 0


class _Held:
    def __init__(self, tab: Any) -> None:
        self.tab = tab
        self.keys: dict[str, _Key] = {}
        self.buttons: list[str] = []
        self.x: Optional[float] = None
        self.y: Optional[float] = None
        self.watcher: Optional[asyncio.Future] = None

    def empty(self) -> bool:
        return not self.keys and not self.buttons


_HELD: dict[str, _Held] = {}
_NOTES: dict[str, list[str]] = {}  # per session: what the next result should say


def _key_of(tab: Any) -> str:
    return target_key(tab)


def _state(tab: Any, create: bool = False) -> Optional[_Held]:
    key = _key_of(tab)
    held = _HELD.get(key)
    if held is None and create:
        held = _HELD[key] = _Held(tab)
    return held


def _prune(tab: Any) -> None:
    held = _state(tab)
    if held is not None and held.empty():
        _HELD.pop(_key_of(tab), None)


def key_name(params: dict) -> str:
    """How a key reads in a result: ArrowUp, a, Space."""
    name = str(params.get("key") or params.get("code") or "?")
    return "Space" if name == " " else name


def key_ident(params: dict) -> str:
    """What makes two requests the same physical key: its code ("a" and "A" are KeyA)."""
    return str(params.get("code") or params.get("key"))


def is_modifier_key(params: dict) -> bool:
    return str(params.get("key")) in MODIFIER_BITS


# ── What is held ───────────────────────────────────────────────────────────


def modifiers(tab: Any) -> int:
    """The modifier bits of the modifier keys held on this tab."""
    held = _state(tab)
    if held is None:
        return 0
    bits = 0
    for key in held.keys.values():
        bits |= MODIFIER_BITS.get(str(key.params.get("key")), 0)
    return bits


def buttons_mask(tab: Any) -> int:
    from .humanize import button_mask
    held = _state(tab)
    return sum(button_mask(b) for b in held.buttons) if held is not None else 0


def held_buttons(tab: Any) -> list[str]:
    held = _state(tab)
    return list(held.buttons) if held is not None else []


def held_keys(tab: Any) -> list[str]:
    held = _state(tab)
    return [k.name for k in held.keys.values()] if held is not None else []


def has_key(tab: Any, params: dict) -> bool:
    held = _state(tab)
    return held is not None and key_ident(params) in held.keys


def summary(tab: Any) -> str:
    """"still held: ArrowUp, mouse left", or "" when nothing is held."""
    held = _state(tab)
    if held is None or held.empty():
        return ""
    names = [k.name for k in held.keys.values()] + [f"mouse {b}" for b in held.buttons]
    return "still held: " + ", ".join(names)


def suffix(tab: Any, result: Any) -> Any:
    """A tool's text result with what is still held on this tab added. Text that is not a string
    (nothing here returns one) and a result that says it already stay as they are."""
    if not isinstance(result, str):
        return result
    text = summary(tab)
    if not text or "still held" in result:
        return result
    return f"{result} [{text}]"


def move_fields(tab: Any) -> dict:
    """Extra mouseMoved fields for what is held: the button, the buttons mask, the modifiers."""
    held = _state(tab)
    if held is None or held.empty():
        return {}
    fields: dict = {}
    mods = modifiers(tab)
    if mods:
        fields["modifiers"] = mods
    if held.buttons:
        fields["button"] = cdp.input_.MouseButton(held.buttons[-1])
        fields["buttons"] = buttons_mask(tab)
    return fields


def note_position(tab: Any, x: float, y: float) -> None:
    held = _state(tab)
    if held is not None:
        held.x, held.y = x, y


def _shifted(params: dict, mods: int) -> dict:
    """With Shift down a letter is its capital, as on a keyboard. Only letters: what Shift makes
    of a digit or punctuation depends on the keyboard layout, which is not known here."""
    key = params.get("key")
    if mods & MODIFIER_BITS["Shift"] and isinstance(key, str) and len(key) == 1 and key.isascii() \
            and key.isalpha() and key.islower():
        out = dict(params)
        out["key"] = key.upper()
        if out.get("text"):
            out["text"] = out["text"].upper()
        return out
    return params


def with_modifiers(tab: Any, params: dict) -> dict:
    """press_key's parameters with the modifier keys held on this tab added. A shortcut modifier
    removes the text, as key_event_params does for an explicit Control+a."""
    mods = modifiers(tab)
    if not mods:
        return params
    out = _shifted(dict(params), mods | int(params.get("modifiers", 0)))
    out["modifiers"] = int(params.get("modifiers", 0)) | mods
    if out["modifiers"] & _SHORTCUT_BITS:
        out["text"] = None
    return out


# ── Notes for the next result ──────────────────────────────────────────────


def _session() -> str:
    with contextlib.suppress(Exception):
        from .state import BrowserState
        return BrowserState.session_key()
    return ""


def _note(text: str) -> None:
    notes = _NOTES.setdefault(_session(), [])
    if text not in notes:
        notes.append(text)


def result_notice(session_key: str, result: str) -> str:
    """A result filter: what was released since the last result, and what is held now.
    Tools that name what is held themselves say it first, so it is not repeated."""
    notes = _NOTES.pop(session_key, None) or []
    text = result
    if notes:
        text = f"{text} [held input: {'; '.join(notes)}]"
    with contextlib.suppress(Exception):
        from .state import BrowserState
        now = summary(BrowserState.active_tab())
        if now and "still held" not in text and isinstance(text, str):
            text = f"{text} [held input, {now}]"
    return text


# ── Sending ────────────────────────────────────────────────────────────────


def _key_event(type_: str, params: dict, mods: int, text: Optional[str] = None,
               auto_repeat: bool = False) -> Any:
    fields = {k: v for k, v in params.items() if k not in ("text", "modifiers")}
    return cdp.input_.dispatch_key_event(
        type_=type_, text=text, unmodified_text=text, modifiers=mods,
        auto_repeat=True if auto_repeat else None, **fields)


def _down_text(params: dict, mods: int) -> Optional[str]:
    return None if mods & _SHORTCUT_BITS else params.get("text")


async def hold_key(tab: Any, params: dict, repeat: bool = True) -> bool:
    """Press a key and keep it down. False when it was already held (nothing is sent)."""
    held = _state(tab, create=True)
    assert held is not None
    ident = key_ident(params)
    if ident in held.keys:
        return False
    key = held.keys[ident] = _Key(key_name(params), params)
    _watch(tab)
    mods = (modifiers(tab) | int(params.get("modifiers", 0)))
    sent = key.params = _shifted(params, mods)
    text = _down_text(sent, mods)
    await tab.send(_key_event("keyDown" if text else "rawKeyDown", sent, mods, text))
    if repeat and not is_modifier_key(params):
        key.task = asyncio.ensure_future(_repeater(tab, key))
    return True


async def _repeater(tab: Any, key: _Key) -> None:
    """What a keyboard does with a held key: after REPEAT_DELAY, keydown with repeat=true."""
    try:
        await asyncio.sleep(REPEAT_DELAY)
        while True:
            mods = modifiers(tab) | int(key.params.get("modifiers", 0))
            text = _down_text(key.params, mods)
            await tab.send(_key_event("keyDown" if text else "rawKeyDown", key.params, mods,
                                      text, auto_repeat=True))
            key.repeats += 1
            await asyncio.sleep(REPEAT_EVERY)
    except asyncio.CancelledError:
        raise
    except Exception:
        return  # the tab went away or the page stopped answering: nothing left to repeat


async def _stop_repeat(key: _Key) -> None:
    task, key.task = key.task, None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(BaseException):
            await task


async def release_key(tab: Any, params: dict) -> Optional[dict]:
    """Lift a held key. None when it was not held (nothing is sent), else
    {"held_ms", "repeats", "error"}; error is set when the keyup could not be confirmed."""
    held = _state(tab)
    ident = key_ident(params)
    if held is None or ident not in held.keys:
        return None
    key = held.keys.pop(ident)
    await _stop_repeat(key)
    mods = modifiers(tab) | int(key.params.get("modifiers", 0))
    out = {"held_ms": round((time.monotonic() - key.since) * 1000), "repeats": key.repeats,
           "error": None}
    try:
        await asyncio.wait_for(tab.send(_key_event("keyUp", key.params, mods)), SEND_LIMIT)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
    _prune(tab)
    return out


async def press_button(tab: Any, x: float, y: float, button: str) -> bool:
    """Press a mouse button at (x, y) and keep it down. False when it was already held."""
    held = _state(tab, create=True)
    assert held is not None
    if button in held.buttons:
        return False
    held.buttons.append(button)
    held.x, held.y = x, y
    _watch(tab)
    with contextlib.suppress(Exception):
        from . import presence
        presence.note_pointer(tab, x, y, pressed=True)
    with contextlib.suppress(Exception):
        from . import recording
        recording.note_click(tab, x, y)
    fields: dict = {}
    mods = modifiers(tab)
    if mods:
        fields["modifiers"] = mods
    await tab.send(cdp.input_.dispatch_mouse_event(
        "mousePressed", x=x, y=y, button=cdp.input_.MouseButton(button),
        buttons=buttons_mask(tab), click_count=1, **fields))
    return True


async def release_button(tab: Any, x: Optional[float], y: Optional[float],
                         button: str) -> Optional[dict]:
    """Let go of a held button at (x, y), or where the pointer was last. None when it was not held."""
    held = _state(tab)
    if held is None or button not in held.buttons:
        return None
    held.buttons.remove(button)
    px = held.x if x is None else x
    py = held.y if y is None else y
    fields: dict = {}
    mods = modifiers(tab)
    if mods:
        fields["modifiers"] = mods
    out = {"x": px, "y": py, "error": None}
    try:
        await asyncio.wait_for(tab.send(cdp.input_.dispatch_mouse_event(
            "mouseReleased", x=px or 0, y=py or 0, button=cdp.input_.MouseButton(button),
            buttons=buttons_mask(tab), click_count=1, **fields)), SEND_LIMIT)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
    held.x, held.y = px, py
    _prune(tab)
    return out


# ── Letting go of everything ───────────────────────────────────────────────


async def release_all(tab: Any, reason: str, note: bool = True) -> list[str]:
    """Lift every held key and button of this tab. Returns what was released, each as
    "ArrowUp" or "mouse left", with "(not confirmed)" where the page did not answer."""
    held = _state(tab)
    if held is None:
        return []
    out: list[str] = []
    for ident in list(reversed(list(held.keys))):
        key = held.keys.get(ident)
        if key is None:
            continue
        result = await release_key(tab, key.params)
        if result is not None:
            out.append(key.name + (" (not confirmed)" if result["error"] else ""))
    for button in list(reversed(held.buttons)):
        result = await release_button(tab, None, None, button)
        if result is not None:
            out.append(f"mouse {button}" + (" (not confirmed)" if result["error"] else ""))
    if held.watcher is not None and held.watcher is not asyncio.current_task():
        held.watcher.cancel()
    held.watcher = None
    _prune(tab)
    if out and note:
        _note(f"released {', '.join(out)}: {reason}")
    return out


async def release_for_browser(browser: Any, reason: str) -> str:
    """Release what is held on every tab of this browser (it is closing). The text for a close
    result, or "" when nothing was held."""
    released: list[str] = []
    for held in list(_HELD.values()):
        if browser is not None and getattr(held.tab, "browser", None) is not browser:
            continue
        released += await release_all(held.tab, reason, note=False)
    return f"released {', '.join(released)}: {reason}" if released else ""


async def release_for_tab(tab: Any, reason: str) -> str:
    released = await release_all(tab, reason, note=False)
    return f"released {', '.join(released)}: {reason}" if released else ""


def forget(keys: set) -> None:
    """Drop the state of targets that are gone (called with `_clear_tab_scoped_state`)."""
    for key in keys:
        held = _HELD.pop(key, None)
        if held is None:
            continue
        for k in held.keys.values():
            if k.task is not None:
                k.task.cancel()
        if held.watcher is not None:
            held.watcher.cancel()


# ── Take over ──────────────────────────────────────────────────────────────


def _watch(tab: Any) -> None:
    held = _state(tab)
    if held is None or (held.watcher is not None and not held.watcher.done()):
        return
    try:
        held.watcher = asyncio.ensure_future(_watch_loop(tab))
    except RuntimeError:
        held.watcher = None


async def _watch_loop(tab: Any) -> None:
    """While anything is held, look for the person pressing Take over and let go when they do."""
    from . import presence
    try:
        while True:
            await asyncio.sleep(WATCH_EVERY)
            held = _state(tab)
            if held is None or held.empty():
                return
            if presence.person_holds(getattr(tab, "browser", None)):
                await release_all(tab, "the person took over the browser")
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        return
