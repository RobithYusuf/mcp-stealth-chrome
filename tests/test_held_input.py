"""held_input without a browser: what is held, what it puts on later events, and letting go."""
import asyncio

import pytest

from mcp_stealth_chrome import held_input, humanize
from mcp_stealth_chrome.identity import key_event_params


class _Tab:
    def __init__(self):
        self.sent = []
        self.browser = object()

    async def send(self, command):
        self.sent.append(command)


@pytest.fixture(autouse=True)
def _clean():
    held_input._HELD.clear()
    held_input._NOTES.clear()
    yield
    for held in list(held_input._HELD.values()):
        if held.watcher is not None:
            held.watcher.cancel()
    held_input._HELD.clear()


def test_button_mask_values():
    assert [humanize.button_mask(b) for b in ("left", "right", "middle")] == [1, 2, 4]
    assert humanize.button_mask("nonsense") == 0  # names are checked by each tool before this


def test_modifier_keys_have_key_codes():
    for name, code in (("Shift", "ShiftLeft"), ("ctrl", "ControlLeft"), ("Alt", "AltLeft"), ("cmd", "MetaLeft")):
        assert key_event_params(name)["code"] == code


def test_held_modifier_is_added_to_a_later_key_and_makes_a_shortcut():
    async def go():
        tab = _Tab()
        await held_input.hold_key(tab, key_event_params("Shift"), repeat=False)
        assert held_input.modifiers(tab) == 8
        out = held_input.with_modifiers(tab, key_event_params("a"))
        assert out["modifiers"] == 8 and out["key"] == "A" and out["text"] == "A"
        await held_input.hold_key(tab, key_event_params("Control"), repeat=False)
        out = held_input.with_modifiers(tab, key_event_params("a"))
        assert out["modifiers"] == 10 and out["text"] is None
        await held_input.release_all(tab, "test", note=False)
    asyncio.run(go())


def test_move_fields_carry_the_button_and_modifiers_only_while_held():
    async def go():
        tab = _Tab()
        assert held_input.move_fields(tab) == {}
        await held_input.press_button(tab, 5, 5, "right")
        fields = held_input.move_fields(tab)
        assert fields["buttons"] == 2 and fields["button"].value == "right"
        await held_input.release_button(tab, None, None, "right")
        assert held_input.move_fields(tab) == {}
    asyncio.run(go())


def test_press_and_release_masks():
    async def go():
        tab = _Tab()
        await held_input.press_button(tab, 5, 5, "left")
        await held_input.press_button(tab, 5, 5, "right")
        await held_input.release_button(tab, 5, 5, "left")
        await held_input.release_button(tab, 5, 5, "right")
        # Each command is a generator for nodriver; read the params it would send.
        sent = [c.send(None) for c in tab.sent]
        params = [s["params"] for s in sent]
        assert [(p["type"], p["buttons"]) for p in params] == [
            ("mousePressed", 1), ("mousePressed", 3), ("mouseReleased", 2), ("mouseReleased", 0)]
    asyncio.run(go())


def test_release_of_something_not_held_sends_nothing():
    async def go():
        tab = _Tab()
        assert await held_input.release_key(tab, key_event_params("a")) is None
        assert await held_input.release_button(tab, 1, 1, "left") is None
        assert tab.sent == []
    asyncio.run(go())


def test_release_all_lets_go_of_everything_and_leaves_a_note():
    async def go():
        tab = _Tab()
        await held_input.hold_key(tab, key_event_params("ArrowUp"), repeat=False)
        await held_input.hold_key(tab, key_event_params("Shift"), repeat=False)
        await held_input.press_button(tab, 9, 9, "left")
        done = await held_input.release_all(tab, "the tab was closed")
        assert done == ["Shift", "ArrowUp", "mouse left"] or sorted(done) == sorted(["ArrowUp", "Shift", "mouse left"])
        assert held_input.summary(tab) == "" and not held_input._HELD
        text = held_input.result_notice(held_input._session(), "ok")
        assert "released" in text and "the tab was closed" in text
    asyncio.run(go())


def test_suffix_lists_what_is_held_once():
    async def go():
        tab = _Tab()
        assert held_input.suffix(tab, "done") == "done"
        await held_input.hold_key(tab, key_event_params("ArrowUp"), repeat=False)
        assert held_input.suffix(tab, "done") == "done [still held: ArrowUp]"
        assert held_input.suffix(tab, "x [still held: ArrowUp]") == "x [still held: ArrowUp]"
        await held_input.release_all(tab, "t", note=False)
    asyncio.run(go())


def test_repeat_is_off_for_modifiers_and_when_asked():
    async def go():
        tab = _Tab()
        shift = await held_input.hold_key(tab, key_event_params("Shift"), repeat=True)
        assert shift and held_input._state(tab).keys["ShiftLeft"].task is None
        await held_input.hold_key(tab, key_event_params("a"), repeat=False)
        assert held_input._state(tab).keys["KeyA"].task is None
        await held_input.hold_key(tab, key_event_params("b"), repeat=True)
        assert held_input._state(tab).keys["KeyB"].task is not None
        await held_input.release_all(tab, "t", note=False)
    asyncio.run(go())


def test_new_steps_are_workflow_and_batch_names():
    from mcp_stealth_chrome import server
    names = set(server._workflow_tool_names())
    for name in ("drag_and_drop", "mouse_move", "mouse_down", "mouse_up", "mouse_drag_path",
                 "mouse_replay", "key_down", "key_up"):
        assert name in names
