"""type_text on a clock: the rhythm a page sees, typos, stop_when, the field read-back and the settle check.

Needs MCP_E2E=1. Headless, an ephemeral profile, a loopback page (fixtures/typing_rec.html) that records every key
event with its timeStamp the way typing sites do. Numbers are printed (run with -s) and kept in MEASURED.
"""
import functools
import http.server
import json
import os
import pathlib
import re
import statistics
import threading

import pytest

from _protocol import SAFE_ARGS, Client
from mcp_stealth_chrome import typing_rhythm as tr

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
MEASURED: dict = {}
SENTENCE = "the quick brown fox jumps over the lazy dog, and then it runs far away. "


@pytest.fixture(scope="module")
def base():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    handler = functools.partial(Quiet, directory=str(FIXTURES))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/typing_rec.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _open(mcp, base, focus="#f", init=""):
    assert not mcp.call("navigate", url=f"{base}/typing_rec.html").failed
    if init:
        mcp.evaluate(init)
    assert not mcp.call("click", selector=focus).failed


def _events(mcp):
    return json.loads(mcp.evaluate("JSON.stringify(window.ev)"))


def _downs(events):
    return [e for e in events if e[0] == "keydown"]


def _type(mcp, **kw):
    reply = mcp.call("type_text", _timeout=180, **kw)
    return reply


def _field(mcp, sel="#f"):
    return mcp.evaluate(f"document.getElementById({json.dumps(sel[1:])}).value")


def _intervals(events):
    t = [e[2] for e in _downs(events)]
    return [b - a for a, b in zip(t, t[1:])]


def _stats(events):
    return tr.rhythm_stats([e[2] / 1000.0 for e in _downs(events)])


# ── the scheduler: order, timing, speed ──────────────────────────────────


def test_keys_arrive_in_order_and_the_page_sees_the_planned_intervals(mcp, base):
    text = SENTENCE[:60]
    _open(mcp, base)
    reply = _type(mcp, text=text, typing_profile={"wpm": 150, "seed": 11})
    assert not reply.failed, reply.text
    events = _events(mcp)
    assert [e[1] for e in _downs(events)] == list(text)           # in order, each once
    assert [e[1] for e in events if e[0] == "keyup"] == list(text)
    assert all(e[3] for e in events)                              # trusted
    assert _field(mcp) == text
    plan = tr.plan_typing(list(text), 150, 0.0, 11)
    planned = [b.down - a.down for a, b in zip(plan.keys, plan.keys[1:])]
    seen = _intervals(events)
    err = [abs(s / 1000.0 - p) * 1000 for s, p in zip(seen, planned)]
    # the interval error is the gap between two keys' arrival jitters; the plan itself is exact
    MEASURED["interval_error_ms"] = {"mean": statistics.mean(err), "p95": sorted(err)[int(0.95 * len(err))],
                                     "max": max(err)}
    print("\ninterval error ms vs plan:", {k: round(v, 2) for k, v in MEASURED["interval_error_ms"].items()})
    assert statistics.mean(err) < 4.0 and max(err) < 25.0, MEASURED["interval_error_ms"]
    assert re.search(r"on a clock, sent [\d.]+ ms late at the 95th percentile", reply.text), reply.text


def test_a_small_mean_delay_is_met_not_doubled_by_round_trips(mcp, base):
    text = (SENTENCE * 3)[:200]
    _open(mcp, base)
    reply = _type(mcp, text=text, humanize=True, mean_delay=0.02)
    assert not reply.failed, reply.text
    events = _events(mcp)
    t = [e[2] for e in _downs(events)]
    per_second = (len(t) - 1) / ((t[-1] - t[0]) / 1000.0)
    MEASURED["mean_delay_0.02_keys_per_second"] = per_second
    print("\nmean_delay=0.02: keys per second the page saw:", round(per_second, 1), "(asked 50)")
    assert per_second > 38, per_second       # 0.41.0 measured 17 a second
    assert _field(mcp) == text


def test_no_floor_spike_and_pauses_after_spaces_and_punctuation(mcp, base):
    text = (SENTENCE * 4)[:260]
    _open(mcp, base)
    assert not _type(mcp, text=text, humanize=True).failed          # the defaults: mean_delay 0.12
    events = _events(mcp)
    gaps = _intervals(events)
    low = min(gaps)
    near_floor = sum(1 for g in gaps if g - low <= 5) / len(gaps)
    after_space = [g for g, e in zip(gaps, _downs(events)) if e[1] == " "]
    after_other = [g for g, e in zip(gaps, _downs(events)) if e[1] not in " ,."]
    after_stop = [g for g, e in zip(gaps, _downs(events)) if e[1] in ",."]
    MEASURED["floor_share"] = near_floor
    print("\nshare of gaps within 5 ms of the minimum:", round(near_floor, 3), "min ms", round(low, 1),
          "median", round(statistics.median(gaps)),
          "| mean after space", round(statistics.mean(after_space)), "after , .", round(statistics.mean(after_stop)),
          "other", round(statistics.mean(after_other)))
    assert near_floor < 0.05, near_floor                              # 0.41.0: about 10% at 20-25 ms
    assert statistics.mean(after_space) > 1.2 * statistics.mean(after_other)
    assert statistics.mean(after_stop) > 1.5 * statistics.mean(after_other)
    assert statistics.mean(gaps) == pytest.approx(120, rel=0.15)


def _dwell(events):
    down_at, dwell, overlaps = {}, [], 0
    for etype, key, t, _trusted in events:
        if etype == "keydown":
            overlaps += 1 if down_at else 0                            # a key was still down
            down_at[key] = t
        else:
            dwell.append(t - down_at.pop(key))
    return dwell, overlaps


def test_keys_are_held_and_overlap_when_fast_while_the_fast_path_is_unchanged(mcp, base):
    text = SENTENCE[:50]
    _open(mcp, base)
    assert not _type(mcp, text=text, typing_profile={"wpm": 140, "seed": 3}).failed
    dwell, overlaps_140 = _dwell(_events(mcp))
    MEASURED["dwell_140"] = (statistics.median(dwell), min(dwell), max(dwell), overlaps_140)
    print("\n140 wpm dwell ms median/min/max", [round(x) for x in MEASURED["dwell_140"][:3]],
          "| a key still down when the next went down:", overlaps_140, "of", len(dwell))
    assert 65 <= statistics.median(dwell) <= 125 and max(dwell) < 200 and min(dwell) > 30
    assert len(set(round(d) for d in dwell)) > 15                       # varies per key
    assert _field(mcp) == text
    _open(mcp, base)
    assert not _type(mcp, text=text, typing_profile={"wpm": 240, "seed": 3}).failed
    dwell, overlaps = _dwell(_events(mcp))
    print("240 wpm dwell median", round(statistics.median(dwell)), "| rollover pairs", overlaps, "of", len(dwell))
    assert 0 < overlaps < 0.8 * len(dwell)
    assert _field(mcp) == text                                          # overlapping keys, exact text
    # the fast path stays as it was: keyup right behind keydown
    _open(mcp, base)
    reply = _type(mcp, text=text)
    assert not reply.failed and reply.text.startswith("typed"), reply.text
    events = _events(mcp)
    fast = [u[2] - d[2] for d, u in zip(_downs(events), [e for e in events if e[0] == "keyup"])]
    MEASURED["fast_dwell_median_ms"] = statistics.median(fast)
    print("fast path dwell median ms", round(statistics.median(fast), 1))
    assert statistics.median(fast) < 15
    assert _field(mcp) == text


def test_140_wpm_is_met_without_spikes_and_with_human_consistency(mcp, base):
    text = (SENTENCE * 4)[:300]
    _open(mcp, base)
    reply = _type(mcp, text=text, typing_profile={"wpm": 140})
    assert not reply.failed, reply.text
    events = _events(mcp)
    s = _stats(events)
    MEASURED["wpm_140"] = {k: v for k, v in s.items() if k != "per_second_wpm"}
    print("\n140 target:", {k: (round(v, 1) if isinstance(v, float) else v) for k, v in MEASURED["wpm_140"].items()})
    print("per second wpm:", [round(v) for v in s["per_second_wpm"]])
    assert s["wpm"] == pytest.approx(140, rel=0.10)
    assert s["peak_wpm"] <= 1.6 * 140
    assert 65 <= s["consistency"] <= 95          # Monkeytype's kogasa of the per-second wpm
    assert 25 <= s["key_consistency"] <= 70      # and of the key intervals
    assert _field(mcp) == text


# ── typos ─────────────────────────────────────────────────────────────────


def test_typos_are_corrected_and_counted(mcp, base):
    text = (SENTENCE * 2)[:120]
    _open(mcp, base)
    reply = _type(mcp, text=text, typing_profile={"wpm": 130, "typo_rate": 0.1, "seed": 4})
    assert not reply.failed, reply.text
    plan = tr.plan_typing(list(text), 130, 0.1, 4)
    assert plan.typos >= 3
    assert f"{plan.typos} typos made and corrected by Backspace" in reply.text, reply.text
    events = _events(mcp)
    assert sum(1 for e in _downs(events) if e[1] == "Backspace") >= plan.typos
    assert _field(mcp) == text                                         # exactly what was asked for
    assert "matches" in reply.text


# ── stop_when ─────────────────────────────────────────────────────────────


def test_stop_when_ends_the_text_in_the_middle(mcp, base):
    text = (SENTENCE * 5)[:260]
    _open(mcp, base, init="window.timed(2500); 1")
    reply = _type(mcp, text=text, typing_profile={"wpm": 120}, stop_when="text:Time is up")
    assert not reply.failed, reply.text
    m = re.search(r"typed (\d+) of (\d+) characters, then stopped because stop_when", reply.text)
    assert m, reply.text
    typed, total = int(m.group(1)), int(m.group(2))
    assert 0 < typed < total == len(text)
    assert _field(mcp) == text[:typed]
    events = _events(mcp)
    over_at = json.loads(mcp.evaluate("JSON.stringify(window.doneAt)"))
    after = [e for e in _downs(events) if e[2] > over_at]
    lag_ms = _downs(events)[-1][2] - over_at
    MEASURED["stop_lag"] = {"keys_after_condition": len(after), "last_key_after_ms": lag_ms}
    print("\nstop_when: keys typed after the condition held:", len(after), "last key", round(lag_ms), "ms after")
    assert len(after) <= 4 and lag_ms < 400


def test_stop_when_selector_and_js_and_already_true_and_bad_forms(mcp, base):
    text = (SENTENCE * 3)[:150]
    _open(mcp, base, init="window.timed(1500); 1")
    reply = _type(mcp, text=text, typing_profile={"wpm": 120}, stop_when="selector:#over")
    assert re.search(r"then stopped because stop_when 'selector:#over'", reply.text), reply.text
    _open(mcp, base, init="window.timed(1500); 1")
    reply = _type(mcp, text=text, typing_profile={"wpm": 120}, stop_when="js:window.done === true")
    assert "then stopped because" in reply.text, reply.text
    _open(mcp, base)
    reply = _type(mcp, text="abc", stop_when="js:true")                 # held before the first key
    assert "typed 0 of 3 characters" in reply.text and "already held" in reply.text, reply.text
    assert _field(mcp) == ""
    # without humanize the fast path stops too
    _open(mcp, base)
    reply = _type(mcp, text="abc", stop_when="text:never appears on this page")
    assert "typed all 3 characters; stop_when 'text:never appears on this page' never held" in reply.text, reply.text
    assert _field(mcp) == "abc"
    for bad in ("nonsense", "foo:bar", "text:"):
        _open(mcp, base)
        r = _type(mcp, text="abc", stop_when=bad)
        assert r.failed and "stop_when must start with" in r.text, r.text
        assert _field(mcp) == ""
    _open(mcp, base)
    r = _type(mcp, text="abc", stop_when="js:(")
    assert r.failed and "could not be evaluated, nothing was typed" in r.text, r.text
    assert _field(mcp) == ""


# ── what the result says about the field and the page ────────────────────


def test_result_reads_the_field_and_says_when_it_cannot(mcp, base):
    _open(mcp, base)
    reply = _type(mcp, text="hello world")
    assert reply.text.startswith("typed") and "matches: the field reads 'hello world', as sent" in reply.text
    assert "page settled" in reply.text, reply.text
    # text already in the field stays; what was typed is found in it
    reply = _type(mcp, text="!!")
    assert _field(mcp) == "hello world!!" and "matches" in reply.text, reply.text
    # a password field reports a length, not the value
    _open(mcp, base, focus="#pw")
    reply = _type(mcp, text="s3cret-pass")
    assert "11 chars" in reply.text and "s3cret" not in reply.text, reply.text
    # a div is not a field
    _open(mcp, base, focus="#d")
    reply = _type(mcp, text="abc")
    assert "not a text field" in reply.text and "read back" in reply.text and "matches" not in reply.text, reply.text
    # a mask that reformats is reported as formatted, not as an error
    _open(mcp, base, init="window.mask(); 1", focus="#mask")
    reply = _type(mcp, text="123456")
    assert not reply.failed and "formatted" in reply.text and "123-456" in reply.text, reply.text


def test_a_page_that_keeps_changing_does_not_read_as_settled(mcp, base):
    _open(mcp, base, init="window.animate(); 1")
    reply = _type(mcp, text="ab")
    assert not reply.failed and "page still changing" in reply.text, reply.text


def test_newlines_in_a_textarea_are_typed_and_read_back(mcp, base):
    _open(mcp, base, focus="#ta")
    reply = _type(mcp, text="one\ntwo", typing_profile="natural")
    assert not reply.failed and "matches" in reply.text, reply.text
    assert _field(mcp, "#ta") == "one\ntwo"


def test_bad_profiles_are_refused_before_anything_is_typed(mcp, base):
    _open(mcp, base)
    for bad in ("sloth", {"wpm": 5}, {"wpm": 140, "typo_rate": 0.9}, {"speed": 3}):
        r = _type(mcp, text="abc", typing_profile=bad)
        assert r.failed and "typing_profile" in r.text, (bad, r.text)
    assert _field(mcp) == ""
    # a JSON string reaches the tool as an object
    r = _type(mcp, text="abc", typing_profile='{"wpm": 200}')
    assert not r.failed, r.text
