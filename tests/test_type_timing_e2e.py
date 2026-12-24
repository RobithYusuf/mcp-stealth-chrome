"""The timing a page reads of `type_text`: a wait before the first key and a lag between each key's
keydown and its input event, so a page that records event timestamps sees them as real a keyboard does.

Needs MCP_E2E=1.
"""
import json
import os
import statistics
import urllib.parse

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = """<!doctype html><meta charset=utf-8><input id=a><textarea id=t rows=2 cols=20></textarea><script>
window.rec = []; window.fx = null;
for (const el of [a, t]) {
  el.addEventListener('focusin', (e) => { if (fx === null) fx = e.timeStamp; });
  for (const kind of ['keydown', 'keypress', 'beforeinput', 'input', 'keyup'])
    el.addEventListener(kind, (e) => rec.push([kind, e.key || e.data || '', e.timeStamp]), {capture: true});
}
</script>"""


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


@pytest.fixture
def page(mcp):
    assert not mcp.call("navigate", url="data:text/html," + urllib.parse.quote(PAGE)).failed
    return mcp


def _rec(page):
    return json.loads(page.evaluate("JSON.stringify([fx, rec])"))


def _lags(rec):
    """Per keydown in order, the next input event minus it (ms). Not every keydown has a next input:
    a key that fires none, or a run that ended before one arrived, is left out. CDP sends input events in
    the dispatch order, so this matches each keydown with its own input even when keys overlap."""
    out = []
    for i, ev in enumerate(rec):
        if ev[0] != "keydown":
            continue
        inp = next((r[2] for r in rec[i + 1:] if r[0] == "input"), None)
        if inp is not None:
            out.append(inp - ev[2])
    return out


def test_start_delay_waits_before_the_first_key_on_the_pages_clock(page):
    reply = page.call("type_text", text="hello", selector="#a", start_delay_ms=300)
    assert not reply.failed and "waited 300 ms" in reply.text and "matches" in reply.text, reply.text
    fx, rec = _rec(page)
    first_down = next(r[2] for r in rec if r[0] == "keydown")
    assert 260 <= first_down - fx <= 1500, (first_down - fx, reply.text)


@pytest.mark.parametrize("extra", [{}, {"typing_profile": {"wpm": 180, "seed": 3}}])
def test_a_fixed_char_lag_moves_the_input_event_off_the_keydown(page, extra):
    reply = page.call("type_text", text="hello", selector="#a", char_lag_ms=7, **extra)
    assert not reply.failed and "char_lag_ms" in reply.text, reply.text
    letters = [round(v) for v in _lags(_rec(page)[1])[:5]]
    assert len(letters) == 5 and all(5 <= v <= 40 for v in letters), (letters, reply.text)
    assert statistics.median(letters) >= 6


def test_a_range_lag_is_randomised_and_differs_per_key(page):
    text = "the quick brown fox"
    page.call("type_text", text=text, selector="#a",
              typing_profile={"wpm": 180, "seed": 11}, char_lag_ms=[2, 12])
    first = [round(v) for v in _lags(_rec(page)[1])]
    assert len(first) == len(text) and all(1 <= v <= 30 for v in first), first
    assert len(set(first)) >= 5         # varies per key



def test_out_of_range_values_are_refused_and_nothing_is_typed(page):
    for bad in [{"start_delay_ms": -1}, {"start_delay_ms": 10001},
                {"char_lag_ms": 201}, {"char_lag_ms": [1]}, {"char_lag_ms": [5, 3]},
                {"char_lag_ms": [1, 500]}, {"char_lag_ms": [-1, 5]}]:
        reply = page.call("type_text", text="x", selector="#a", **bad)
        assert reply.failed and "must be" in reply.text, (bad, reply.text)
    assert page.evaluate("a.value") == ""


def test_the_default_still_has_input_right_on_keydown(page):
    page.call("type_text", text="hello", selector="#a", typing_profile={"wpm": 180, "seed": 3})
    letters = [v for v in _lags(_rec(page)[1])[:5]]
    assert len(letters) == 5 and max(letters) < 4, letters


def test_a_named_key_in_a_textarea_is_not_split(page):
    reply = page.call("type_text", text="x\ny", selector="#t", char_lag_ms=6)
    assert not reply.failed, reply.text
    rec = _rec(page)[1]
    def nxt(kind, keydown_i):
        return next((r[2] for r in rec[keydown_i + 1:] if r[0] == kind), None)
    x_down = next(i for i, r in enumerate(rec) if r[0] == "keydown" and r[1] == "x")
    enter_down = next(i for i, r in enumerate(rec) if r[0] == "keydown" and r[1] == "Enter")
    y_down = next(i for i, r in enumerate(rec) if r[0] == "keydown" and r[1] == "y")
    assert nxt("input", x_down) - rec[x_down][2] >= 5, (rec[x_down], rec[x_down + 1:x_down + 4])
    assert nxt("input", enter_down) - rec[enter_down][2] < 2, (rec[enter_down], rec[enter_down + 1:enter_down + 4])
    assert nxt("input", y_down) - rec[y_down][2] >= 5, (rec[y_down], rec[y_down + 1:y_down + 4])
