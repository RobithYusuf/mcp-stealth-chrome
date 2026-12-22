"""Clicking an element that moves by itself, reading a cookie's expiry, and a spawned window's place: the parts
that need no browser. The clicks on real Chrome are in test_click_reach_e2e.py."""
import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import moving_target, server
from mcp_stealth_chrome.tools import instances, storage


class Mover:
    """An element moving right at `speed` px/s from left=100, 90 wide."""
    def __init__(self, speed):
        self.speed, self.start = speed, time.monotonic()

    async def get_position(self):
        return SimpleNamespace(left=100 + self.speed * (time.monotonic() - self.start), top=50, width=90, height=40)


def test_an_element_that_stands_still_is_pressed_where_it_was_tested():
    pos = SimpleNamespace(left=100, top=50, width=90, height=40)
    assert asyncio.run(moving_target.aim(Mover(0), pos, 145, 70, 100)) is None


def test_an_element_back_where_it_was_for_a_moment_is_not_taken_for_still():
    pos = SimpleNamespace(left=100, top=50, width=90, height=40)
    asyncio.run(moving_target.left_its_place(Mover(0), pos))
    assert not hasattr(pos, "restless")
    away = Mover(300)
    away.start -= 1
    asyncio.run(moving_target.left_its_place(away, pos))
    assert pos.restless and asyncio.run(moving_target.aim(Mover(0), pos, 145, 70)) is not None


def test_a_moving_element_is_led_and_the_hold_fits_its_width():
    async def go():
        el = Mover(600)
        pos = await el.get_position()
        await asyncio.sleep(0.2)                    # the human-like approach
        aim = await moving_target.aim(el, pos, pos.left + 45, 70, 200)
        middle = (await el.get_position()).left + 45
        return aim, middle
    aim, middle = asyncio.run(go())
    assert 500 < aim.speed < 700
    assert moving_target.MIN_HOLD_MS <= aim.hold_ms <= 75      # 90 px at 600 px/s: 150 ms to cross
    assert 0 <= aim.x - middle < 45, "the press is ahead of the middle, and still on the element"


@pytest.mark.parametrize("got,hit,words", [
    ('{"mousedown":{"hit":"on","target":"b"},"click":{"hit":"on","target":"b"}}', True, ""),
    ('{"mousedown":{"hit":"off","target":"div#ad"},"click":{"hit":"off","target":"div#ad"}}', False, "<div#ad>"),
    ('{"mousedown":{"hit":"on","target":"b"},"click":{"hit":"off","target":"body"}}', False, "before the release"),
    ('{"mousedown":{"hit":"unknown","target":"x-card"}}', None, "could not be read"),
    ("{}", None, "could not be read"),
    (None, None, "could not be read"),
])
def test_where_the_press_landed_is_known_or_said_to_be_unknown(monkeypatch, got, hit, words):
    async def read(_el, _js, **_kw):
        return got
    monkeypatch.setattr(moving_target, "apply_isolated", read)
    verdict = asyncio.run(moving_target.landed(object()))
    assert verdict["hit"] is hit and words in verdict["why"]


WHEN = 1893456000       # 2030-01-01T00:00:00Z


@pytest.mark.parametrize("raw", [
    WHEN, float(WHEN), str(WHEN), WHEN * 1000, WHEN * 1_000_000, "2030-01-01T00:00:00Z", "2030-01-01T07:00:00+07:00",
    "2030-01-01T00:00:00.000Z", "2030-01-01", "Tue, 01 Jan 2030 00:00:00 GMT", "Tue, 01-Jan-2030 00:00:00 GMT"])
def test_an_expiry_is_read_in_every_form_an_export_writes(raw):
    assert storage._cookie_expiry(raw) == (WHEN, True)


@pytest.mark.parametrize("raw,readable", [
    (None, True), ("", True), (0, True), (-1, True), ("-1", True), ("Session", True),
    ("besok", False), ("nan", False), ("inf", False), ({}, False)])
def test_a_session_cookie_is_told_from_an_expiry_nobody_can_read(raw, readable):
    assert storage._cookie_expiry(raw) == (None, readable)


def test_expired_and_unreadable_cookies_are_named_and_the_expired_are_not_sent():
    kept, note = storage._split_expired([
        {"name": "old", "value": "x", "expires": 1000}, {"name": "odd", "value": "x", "expires": "besok"},
        {"name": "good", "value": "x", "expires": WHEN}, {"name": "s", "value": "x", "expires": 5, "session": True}])
    assert [c["name"] for c in kept] == ["odd", "good", "s"]
    assert "1 already expired, not imported (old)" in note and "session cookies" in note and "(odd)" in note
    assert storage._split_expired([{"name": "good", "value": "x", "expires": WHEN}])[1] == ""


def test_a_netscape_expiry_with_a_fraction_is_kept():
    (cookie,) = storage._parse_cookie_text(f".a.test\tTRUE\t/\tFALSE\t{WHEN}.5\tn\tv\n", None)
    assert storage._expiry_of(cookie) == (WHEN + 0.5, True)
    (session,) = storage._parse_cookie_text(".a.test\tTRUE\t/\tFALSE\t0\tn\tv\n", None)
    assert session["session"] is True and storage._expiry_of(session) == (None, True)


@pytest.mark.parametrize("headless", [False, True])
def test_a_spawned_window_goes_back_to_its_own_place_before_the_first_page(monkeypatch, headless):
    """close_instance saved it and spawn_browser never read it."""
    done = []

    async def step(name, value=None):
        done.append(name)
        return value
    monkeypatch.setattr(server, "_first_live_tab", lambda b: step("tab", "TAB"))
    monkeypatch.setattr(server, "_apply_fingerprint_to_tab", lambda *a: step("identity"))
    monkeypatch.setattr(server, "_restore_window_bounds", lambda iid, tab, size=None: step(
        f"place {iid}", {"restored": True, "actual": {"left": 40, "top": 60, "width": 900, "height": 700}}))
    monkeypatch.setattr(server, "_wait_window_settled", lambda *a: step("settled", {"settled": True, "read": [1]}))
    monkeypatch.setattr(server, "_arm_document_watch", lambda t: step("watch", ({}, dict)))
    monkeypatch.setattr(server, "_commit_navigation", lambda *a: step("load"))
    monkeypatch.setattr(server, "_wait_load_complete", lambda *a: step("loaded"))
    monkeypatch.setattr(server, "_observe_navigation", lambda *a: step("observed", {}))
    monkeypatch.setattr(server, "_watch_fedcm", lambda *a: step("fedcm"))
    req = SimpleNamespace(headless=headless, window_width=1280, window_height=800, url="about:blank")
    plan = SimpleNamespace(merged_extra_args=[], effective_fingerprint={}, dock_note="", place_note="", launching=None)
    result = asyncio.run(instances._spawn_first_page("acct", req, plan, object()))
    assert result[0] == "TAB"
    assert ("place acct" in done) is (not headless)
    assert done.index("settled") < done.index("load")
    assert ("restored at (40,60) 900x700" in plan.dock_note) is (not headless)
    with contextlib.suppress(ValueError):
        assert done.index("place acct") < done.index("load")


def test_a_dialog_opened_by_the_pointer_ends_the_look_and_nothing_is_pressed(monkeypatch):
    """The page answers nothing while a dialog is open: the look waited until the guard cut the tool off."""
    pressed = []

    class Frozen:
        async def get_position(self):
            server.OPEN_DIALOGS["T"] = {"type": "alert", "message": "move"}
            await asyncio.sleep(60)
    monkeypatch.setattr(server, "_target_key", lambda _tab: "T")
    monkeypatch.setattr(server, "_dispatch_input", lambda *_a: pressed.append(1))
    tab = SimpleNamespace(mouse_click=lambda *a, **k: None)
    try:
        started = time.monotonic()
        answer = asyncio.run(server._press_at(tab, Frozen(), SimpleNamespace(left=1, top=1, width=9, height=9), 5, 5))
        assert answer == (5, 5, "", server._POINTER_DIALOG) and not pressed
        assert time.monotonic() - started < 5
    finally:
        server.OPEN_DIALOGS.pop("T", None)
