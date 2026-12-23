"""key_outcome: what press_key and a click make of a torn read, without a browser."""
import asyncio
import time

import pytest

from mcp_stealth_chrome import key_outcome

PAGE = {"url": "http://x/keys.html", "len": 500, "hash": 1, "nodes": 9, "active": "INPUT"}
FIELD = {"len": 554, "nodes": 8, "connected": True, "focused": True, "value": 7}
BEFORE = {**PAGE, "element": FIELD}
# The read seen on macOS CI: page half from the old document, element half after the commit.
TORN = {**PAGE, "element": {}}
RESULT = {"url": "http://x/keys_result.html?q=monitor", "len": 27, "hash": 2, "nodes": 5,
          "active": "BODY", "element": {}}


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(key_outcome, "POLL", 0)


def _watch(reads, settle_ms=1000, before=BEFORE):
    queue = list(reads)

    async def read():
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return asyncio.run(key_outcome.watch(read, before, settle_ms))


def test_a_torn_read_waits_for_the_next_one_which_shows_the_navigation():
    effect, after = _watch([TORN, RESULT])
    assert effect == f"navigated to {RESULT['url']}"
    assert after is RESULT


def test_a_torn_read_alone_is_not_called_a_change_of_the_element():
    effect, _ = _watch([TORN], settle_ms=30)
    assert effect is not None and "could no longer be read" in effect
    assert "changed" not in effect


def test_a_real_change_of_the_element_is_still_reported_at_once():
    typed = {**PAGE, "element": {**FIELD, "value": 8}}
    assert _watch([typed, RESULT])[0] == "the focused element changed"


def test_a_removed_element_with_a_changed_page_is_a_page_change():
    removed = {**PAGE, "nodes": 8, "hash": 3, "element": {}}
    assert _watch([removed])[0].startswith("page changed")


def test_nothing_changed_is_none():
    assert _watch([BEFORE], settle_ms=20)[0] is None


def test_unreadable_page_is_not_a_torn_read():
    assert not key_outcome.element_unread(BEFORE, {})
    assert not key_outcome.element_unread({**PAGE, "element": {}}, TORN)  # never read before
    assert key_outcome.element_unread(BEFORE, TORN)


def test_a_torn_read_with_focus_back_on_body_still_waits_for_the_navigation():
    # A handler that blurs the field and then submits: old page, focus on <body>, no element.
    effect, _ = _watch([{**TORN, "active": "BODY"}, RESULT])
    assert effect == f"navigated to {RESULT['url']}"


HERE = {"TAB1": "http://t/keys.html"}


def test_a_torn_read_whose_tab_list_already_has_the_new_address_is_still_torn():
    # The tab list is read last, so it shows where this tab went before the page half does.
    before = {**BEFORE, "pages": HERE}
    torn = {**TORN, "pages": {"TAB1": RESULT["url"]}}
    assert key_outcome.element_unread(before, torn)
    assert _watch([torn, RESULT], before=before)[0] == f"navigated to {RESULT['url']}"
    alone, _ = _watch([torn], settle_ms=30, before=before)
    assert "could no longer be read" in alone and "changed" not in alone
    typed = {**TYPED, "pages": HERE}
    assert key_outcome.element_unread(typed, {**typed, "element": {}, "pages": torn["pages"]})


def test_a_new_tab_is_not_hidden_by_an_element_that_cannot_be_read():
    before = {**BEFORE, "pages": HERE}
    assert not key_outcome.element_unread(before, {**TORN, "pages": {**HERE, "TAB2": "http://t/x"}})
    # Another tab that went elsewhere or was closed says nothing about this one.
    both = {**BEFORE, "pages": {**HERE, "TAB2": "http://t/x"}}
    assert key_outcome.element_unread(both, {**TORN, "pages": {**HERE, "TAB2": "http://t/y"}})
    assert key_outcome.element_unread(both, {**TORN, "pages": HERE})


def test_a_read_that_never_answers_ends_at_a_hard_limit(monkeypatch):
    monkeypatch.setattr(key_outcome, "READ_LIMIT", 0.2)

    async def hang():
        await asyncio.sleep(3600)

    async def scenario():
        started = time.monotonic()
        result = await asyncio.wait_for(key_outcome.watch(hang, BEFORE, 100), timeout=5)
        return result, time.monotonic() - started

    (effect, after), took = asyncio.run(scenario())
    assert effect is None and after == {}  # unknown, not "NO page change"
    assert took < 0.1 + 0.2 + 0.3, took


def test_no_change_still_takes_the_whole_wait(monkeypatch):
    monkeypatch.setattr(key_outcome, "POLL", 0.01)
    started = time.monotonic()
    assert _watch([BEFORE], settle_ms=150)[0] is None
    assert time.monotonic() - started >= 0.15


# ── The click path shares the rule ─────────────────────────────────────────

class _Tab:
    class target:
        target_id = "torn-test-tab"


def _after_click(monkeypatch, reads):
    from mcp_stealth_chrome import server
    queue = list(reads)
    seen = []

    async def page_sig(tab, el=None, pages=False, since=None):
        seen.append(None)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(server, "_page_sig", page_sig)
    after = asyncio.run(server._sig_after_action(_Tab(), BEFORE, el=object()))
    return after, len(seen)


def test_a_click_does_not_stop_on_a_torn_read(monkeypatch):
    from mcp_stealth_chrome import server
    after, _ = _after_click(monkeypatch, [TORN, TORN, RESULT])
    assert after["url"] == RESULT["url"]
    assert "navigated to" in server._click_outcome(_Tab(), "clicked", "x", BEFORE, after)


def test_a_click_whose_reads_stay_torn_says_the_element_could_not_be_read(monkeypatch):
    from mcp_stealth_chrome import server
    after, reads = _after_click(monkeypatch, [TORN])
    assert reads == len(server._VERIFY_PAUSES)  # the schedule is not lengthened
    out = server._click_outcome(_Tab(), "clicked", "x", BEFORE, after)
    assert "could no longer be read" in out and "page changed" not in out, out


def test_a_torn_settle_read_does_not_replace_the_change_already_seen(monkeypatch):
    from mcp_stealth_chrome import server
    spinner = {**PAGE, "nodes": 10, "hash": 4, "element": FIELD}
    after, _ = _after_click(monkeypatch, [spinner, TORN])
    assert after is spinner


# ── Meaningful change versus attribute churn ───────────────────────────────

TYPED = {"url": "http://x/", "len": 500, "hash": 1, "tlen": 40, "thash": 7, "shape": 3,
         "form": 5, "nodes": 9, "active": "INPUT", "element": FIELD}


def _typed_watch(reads, settle_ms=300, before=TYPED):
    queue = list(reads)

    async def read():
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return asyncio.run(key_outcome.watch(read, before, settle_ms))


def _churn(n):
    return {**TYPED, "hash": 100 + n, "len": 500 + n}


def test_an_animated_node_changing_attributes_is_not_a_page_change():
    counter = iter(range(1, 10**9))

    async def read():
        return _churn(next(counter))

    effect, after = asyncio.run(key_outcome.watch(read, TYPED, 60))
    assert effect is None and after.get("attr_churn") is True


def test_an_attribute_that_changes_once_and_stays_is_the_weakest_kind_of_change():
    effect, _ = _typed_watch([_churn(1)], settle_ms=60)
    assert effect.startswith("only element attributes changed")
    assert "page changed" not in effect


@pytest.mark.parametrize("field,what", [("thash", "text"), ("shape", "structure"),
                                        ("form", "form state")])
def test_text_structure_and_form_state_are_meaningful_even_among_churn(field, what):
    real = {**_churn(2), field: TYPED[field] + 1}
    effect, after = _typed_watch([_churn(1), real], settle_ms=60)
    assert effect.startswith("page changed") and what in effect
    assert not after.get("attr_churn")


def test_churn_does_not_change_the_focused_element_or_make_a_torn_read():
    churned = {**_churn(3), "element": {**FIELD, "len": 999}}
    assert key_outcome.classify(TYPED, churned)[0] == "attrs"
    torn = {**_churn(3), "element": {}}
    assert key_outcome.element_unread(TYPED, torn)
    assert not key_outcome.element_unread(TYPED, {**torn, "thash": 8})


def test_a_fingerprint_without_the_typed_fields_keeps_the_old_reading():
    assert key_outcome.classify(BEFORE, {**BEFORE, "hash": 9})[0] == "content"


def test_navigation_wins_over_everything():
    assert key_outcome.classify(TYPED, {**_churn(1), "url": "http://x/b"})[0] == "navigated"


def test_enter_sentences():
    info = {"field": True, "target": 'input#q name="q"', "form": "form#search"}
    said = key_outcome.enter_sentence(info, {"submits": [{"target": "form#search", "cancelled": False}]}, True)
    assert said == "a submit event fired on <form#search> and was not cancelled"
    said = key_outcome.enter_sentence(info, {"submits": [{"target": "form#s", "cancelled": True}]}, False)
    assert "cancelled it" in said
    assert key_outcome.enter_sentence(info, {}, False) == 'Enter reached <input#q name="q">; no submit event and no navigation'
    assert "no submit event (the navigation did not come from a form submit)" in key_outcome.enter_sentence(info, {}, True)
    assert "which is in no form" in key_outcome.enter_sentence({**info, "form": None}, {}, False)
    assert "refused the form (2 invalid" in key_outcome.enter_sentence(info, {"invalid": 2}, False)
    assert "could not be read" in key_outcome.enter_sentence(info, {"unread": True}, True)
    assert key_outcome.enter_sentence(None, {}, False) == ""
    assert key_outcome.enter_sentence({"field": False}, {}, False) == ""


# ── Canvas pixels ───────────────────────────────────────────────────────────

def test_the_pixel_measure_counts_moved_pixels_not_the_mean():
    from mcp_stealth_chrome import canvas_pixels as cp
    flat = bytes(96 * 96)
    patch = bytearray(flat)
    for i in range(30):
        patch[i] = 255
    assert cp.moved_share(flat, flat) == 0
    share = cp.moved_share(flat, bytes(patch))
    assert cp.is_change(share, len(flat))  # a small bright patch is a change although its mean is tiny
    assert not cp.is_change(cp.moved_share(flat, bytes([cp.PIXEL_DELTA]) * len(flat)), len(flat))
    assert not cp.is_change(cp.moved_share(flat, bytes([3]) + bytes(len(flat) - 1)), len(flat))
    with pytest.raises(ValueError):
        cp.moved_share(flat, flat[:-1])


def test_canvas_notes():
    from mcp_stealth_chrome import canvas_pixels as cp
    assert cp.note(None) == ""
    assert cp.note({"tag": "canvas", "verdict": "unchanged"}) == "canvas pixels did not change"
    assert cp.note({"tag": "canvas", "verdict": "changed", "share": 0.5}).startswith("canvas pixels changed")
    assert "already changing before the action, so its change proves nothing" in cp.note(
        {"tag": "canvas", "verdict": "changed", "share": 0.5, "animating": True})
    assert "not measured (iframe)" in cp.note({"tag": "canvas", "verdict": "unmeasured", "why": "iframe"})


def test_a_changed_canvas_with_a_still_dom_is_not_called_no_page_change():
    from mcp_stealth_chrome import server
    after = {**BEFORE, "canvas": {"tag": "canvas", "verdict": "changed", "share": 0.4}}
    out = server._click_outcome(_Tab(), "dragged", "x", BEFORE, after)
    assert "NO page change" not in out and "canvas pixels changed" in out, out
    still = {**BEFORE, "canvas": {"tag": "canvas", "verdict": "unchanged"}}
    out = server._click_outcome(_Tab(), "dragged", "x", BEFORE, still)
    assert "NO page change detected" in out and "canvas pixels did not change" in out, out
    animating = {**BEFORE, "canvas": {"tag": "canvas", "verdict": "changed", "share": 0.4, "animating": True}}
    out = server._click_outcome(_Tab(), "dragged", "x", BEFORE, animating)
    assert "NO page change detected" in out and "proves nothing" in out, out


def test_typing_in_the_focused_field_is_the_element_changing_not_a_page_change():
    typed = {**TYPED, "form": TYPED["form"] + 1, "element": {**FIELD, "value": 8}}
    assert key_outcome.classify(TYPED, typed) == ("element", "the focused element changed (its value or state)")
    elsewhere = {**TYPED, "form": TYPED["form"] + 1}  # a different control changed
    assert key_outcome.classify(TYPED, elsewhere)[0] == "content"
