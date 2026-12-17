"""The typing plan (typing_rhythm) and the key scheduler (key_schedule), without a browser."""
import asyncio
import math
import random
import statistics
import time

import pytest

from mcp_stealth_chrome import key_schedule, typing_rhythm as tr

TEXT = "the quick brown fox jumps over the lazy dog, and then it runs far away. " * 6


# ── profile ───────────────────────────────────────────────────────────────


def test_parse_profile_presets_objects_and_refusals():
    assert tr.parse_profile("natural").wpm == 120 and tr.parse_profile("natural").tempo == 1.0
    assert tr.parse_profile("fast").tempo < 1.0 and tr.parse_profile({"wpm": 100, "tempo": 0}).tempo == 0
    assert tr.parse_profile({"wpm": 100}).tempo == 1.0
    assert tr.parse_profile("Careful").wpm == 70
    p = tr.parse_profile({"wpm": 140, "typo_rate": 0.02, "seed": 7})
    assert (p.wpm, p.typo_rate, p.seed) == (140, 0.02, 7)
    assert tr.parse_profile('{"wpm": 90}').wpm == 90
    for bad in ("sloth", {"wpm": 9}, {"wpm": 401}, {"typo_rate": 0.5}, {"wpm": "fast"}, {"speed": 1}, 5,
                {"seed": 1.5}, {"tempo": 2}, '{"wpm": '):
        with pytest.raises(ValueError):
            tr.parse_profile(bad)


def test_kogasa_is_monkeytypes_formula():
    assert tr.kogasa(0) == 100
    cov = 0.5
    assert tr.kogasa(cov) == pytest.approx(100 * (1 - math.tanh(cov + cov ** 3 / 3 + cov ** 5 / 5)))


# ── the plan ──────────────────────────────────────────────────────────────


def _replay(keys):
    """What the field holds after the planned keys, with Backspace deleting."""
    buf = []
    for k in keys:
        if k.key == "Backspace":
            buf.pop()
        else:
            buf.append(k.key)
    return "".join(buf)


@pytest.mark.parametrize("seed", range(12))
def test_the_text_in_the_field_is_the_text_asked_for_with_typos(seed):
    plan = tr.plan_typing(list(TEXT), 140, 0.06, seed)
    assert _replay(plan.keys) == TEXT
    assert plan.typos >= 5
    assert sum(k.kind == "typo" for k in plan.keys) == plan.typos
    assert plan.keys[-1].clean and plan.keys[-1].typed == len(TEXT)
    # a typo is one key away: a neighbour on the layout, never the key itself
    for k, nxt in zip(plan.keys, plan.keys[1:]):
        if k.kind == "typo":
            assert nxt.kind in ("after", "backspace")


def test_clean_flags_mark_where_typing_may_stop():
    plan = tr.plan_typing(list(TEXT), 140, 0.08, 2)
    buf = []
    for k in plan.keys:
        buf.append(k.key) if k.key != "Backspace" else buf.pop()
        if k.clean:
            assert "".join(buf) == TEXT[:k.typed]
        else:
            assert k.kind in ("typo", "after", "backspace", "retype")


def test_speed_is_the_target_within_ten_percent_with_and_without_typos():
    for rate in (0.0, 0.03):
        runs = []
        for seed in range(15):
            plan = tr.plan_typing(list(TEXT), 140, rate, seed)
            runs.append((len(TEXT) - 1) / 5 / (plan.keys[-1].down / 60))   # the text's characters over the run
        assert statistics.mean(runs) == pytest.approx(140, rel=0.10), (rate, runs)


@pytest.mark.parametrize("wpm", (60, 140, 220))
def test_no_second_holds_more_than_one_and_a_half_times_the_target(wpm):
    worst = 0.0
    for seed in range(40):
        plan = tr.plan_typing(list(TEXT), wpm, 0.0, seed)
        t = [k.down for k in plan.keys]
        cap = max(2, int(1.5 * wpm / 12))
        for i in range(len(t) - cap):
            assert t[i + cap] - t[i] >= 1.0 - 1e-9, (wpm, seed, i)   # at most `cap` keys in any 1 s
        worst = max(worst, tr.rhythm_stats(t)["peak_wpm"])
    assert worst <= 1.5 * wpm + 1e-9


def test_without_the_bound_a_slow_plan_does_spike_so_the_bound_is_what_holds_it():
    worst = max(tr.rhythm_stats([k.down for k in tr.plan_typing(list(TEXT), 60, 0.0, s, bound=False).keys])["peak_wpm"]
                for s in range(40))
    assert worst > 1.5 * 60


def test_no_pile_up_at_the_minimum_interval_and_pauses_where_people_pause():
    gaps, after_space, after_stop, other = [], [], [], []
    for seed in range(10):
        keys = tr.plan_typing(list(TEXT), 100, 0.0, seed).keys
        for a, b in zip(keys, keys[1:]):
            g = (b.down - a.down) * 1000
            gaps.append(g)
            (after_space if a.key == " " else after_stop if a.key in ",." else other).append(g)
    low = min(gaps)
    assert sum(1 for g in gaps if g - low <= 5) / len(gaps) < 0.02       # 0.41.0: 10% at its 20 ms floor
    assert statistics.mean(after_space) > 1.2 * statistics.mean(other)
    assert statistics.mean(after_stop) > 1.5 * statistics.mean(other)


def test_alternate_hands_are_quicker_than_the_same_finger():
    assert tr.digraph_factor("f", "j") < tr.digraph_factor("f", "d")
    assert tr.digraph_factor("f", "j") < tr.digraph_factor("e", "d")   # d and e: same hand, same finger group
    assert tr.digraph_factor("t", "h") < tr.digraph_factor("t", "x")   # a frequent pair beats a rare one
    assert tr.digraph_factor("e", "c") > 1.1                            # same finger, different keys


def test_dwell_varies_stays_in_range_and_may_roll_over():
    plan = tr.plan_typing(list(TEXT), 140, 0.0, 1)
    dwell = [(k.up - k.down) * 1000 for k in plan.keys]
    assert 60 <= statistics.median(dwell) <= 110 and min(dwell) >= 30 and max(dwell) <= 150
    assert len({round(d) for d in dwell}) > 50
    assert any(k.up > n.down for k, n in zip(plan.keys, plan.keys[1:]))        # rollover
    assert all(k.up <= n.down + 0.2 * (n.down - k.down) + 1e-9
               for k, n in zip(plan.keys, plan.keys[1:]))                         # at most 20% into the next


def test_consistency_is_in_a_human_range():
    cons, key_cons = [], []
    for seed in range(20):
        s = tr.rhythm_stats([k.down for k in tr.plan_typing(list(TEXT), 140, 0.0, seed).keys])
        cons.append(s["consistency"])
        key_cons.append(s["key_consistency"])
    assert 65 <= statistics.mean(cons) <= 95
    assert 25 <= statistics.mean(key_cons) <= 70


def test_a_plan_is_reproducible_by_seed_and_varies_without_one():
    a = tr.plan_typing(list("hello world"), 100, 0.0, 5)
    b = tr.plan_typing(list("hello world"), 100, 0.0, 5)
    assert [(k.down, k.up) for k in a.keys] == [(k.down, k.up) for k in b.keys]
    c = tr.plan_typing(list("hello world"), 100, 0.0, None)
    d = tr.plan_typing(list("hello world"), 100, 0.0, None)
    assert [k.down for k in c.keys] != [k.down for k in d.keys]


# ── the scheduler ─────────────────────────────────────────────────────────


def _steps(text, wpm=200, typo_rate=0.0, seed=1):
    plan = tr.plan_typing(list(text), wpm, typo_rate, seed)
    out = []
    for k in plan.keys:
        out.append(key_schedule.Step(k.key, k.down, k.up, {"type_": "keyDown", "key": k.key},
                                     {"type_": "keyUp", "key": k.key}, clean=k.clean, typed=k.typed, kind=k.kind))
    return plan, out


class _Wire:
    """A fake CDP session: records when each event was sent, answers after `latency`."""

    def __init__(self, latency=0.04, fail_on=None, never_on=None):
        self.sent, self.latency, self.fail_on, self.never_on = [], latency, fail_on, never_on
        self.t0 = time.monotonic()

    async def send(self, _tab, kwargs):
        self.sent.append((time.monotonic() - self.t0, kwargs["type_"], kwargs["key"]))
        if self.never_on == (kwargs["type_"], kwargs["key"]):
            await asyncio.sleep(3600)
        await asyncio.sleep(self.latency)
        if self.fail_on == (kwargs["type_"], kwargs["key"]):
            raise RuntimeError("Websocket is closed")
        return None


def _run(steps, wire, **kw):
    wire.t0 = time.monotonic()
    return asyncio.run(key_schedule.run(None, steps, wire.send, **kw))


def test_events_go_out_at_their_planned_time_and_do_not_wait_on_replies():
    plan, steps = _steps("hello there", 200)
    wire = _Wire(latency=0.08)                    # each reply takes longer than the gap between keys
    out = _run(steps, wire)
    assert out.failed == 0 and out.events_ok == out.events_sent == 22
    downs = [t for t, kind, _k in wire.sent if kind == "keyDown"]
    assert [k for _t, kind, k in wire.sent if kind == "keyDown"] == list("hello there")   # in order
    planned = [k.down for k in plan.keys]
    assert max(abs(a - b) for a, b in zip(downs, planned)) < 0.05
    assert downs[-1] < planned[-1] + 0.05 < 22 * 0.08                   # not one round trip per event
    assert out.late_p95_ms() < 40


def test_an_error_reply_is_reported_and_stops_new_keys():
    plan, steps = _steps("abcdefghijkl", 150)
    out = _run(steps, _Wire(latency=0.01, fail_on=("keyDown", "d")))
    assert out.errors and out.errors[0][0] == "d down" and "Websocket is closed" in out.first_error
    assert out.steps_sent < len(steps)                                  # nothing is sent on after it
    assert out.failed >= 1


def test_a_reply_that_never_comes_is_counted_as_lost(monkeypatch):
    monkeypatch.setattr(key_schedule, "REPLY_TIMEOUT", 0.3)
    plan, steps = _steps("abcd", 200)
    out = _run(steps, _Wire(latency=0.0, never_on=("keyUp", "b")))
    assert out.lost == ["b up"] and out.events_ok == out.events_sent - 1
    assert out.failed == 1


def test_stop_ends_at_a_clean_boundary_and_lets_go_of_keys_that_are_down():
    plan, steps = _steps("the quick brown fox jumps over", 200, typo_rate=0.15, seed=9)
    assert plan.typos
    wire = _Wire(latency=0.0)
    started = time.monotonic()
    flag = {"on": False}

    def stop():
        flag["on"] = flag["on"] or time.monotonic() - started > 0.35
        return flag["on"]
    out = _run(steps, wire, stop=stop)
    assert out.stopped and 0 < out.steps_sent < len(steps)
    sent_keys = [k for _t, kind, k in wire.sent if kind == "keyDown"]
    last = out.steps_sent - 1
    assert steps[last].clean                                          # no typo left in the field
    buf = []
    for k in sent_keys:
        buf.append(k) if k != "Backspace" else buf.pop()
    assert "".join(buf) == "the quick brown fox jumps over"[:out.typed]
    downs = sum(1 for _t, kind, _k in wire.sent if kind == "keyDown")
    ups = sum(1 for _t, kind, _k in wire.sent if kind == "keyUp")
    assert downs == ups                                               # every key that went down came up


def test_before_key_raising_stops_sending_and_the_error_goes_on():
    class Taken(Exception):
        pass
    n = {"i": 0}

    async def before():
        n["i"] += 1
        if n["i"] == 4:
            raise Taken()
    plan, steps = _steps("abcdefgh", 200)
    wire = _Wire(latency=0.0)
    wire.t0 = time.monotonic()
    with pytest.raises(Taken):
        asyncio.run(key_schedule.run(None, steps, wire.send, before_key=before))
    assert [k for _t, kind, k in wire.sent if kind == "keyDown"] == list("abc")
    assert sum(1 for _t, kind, _k in wire.sent if kind == "keyUp") == 3


def test_stop_waits_out_a_typo_so_the_field_never_ends_with_a_wrong_key():
    plan, steps = _steps("the quick brown", 200, typo_rate=1.0, seed=3)     # every letter is first a typo
    assert not steps[0].clean
    wire = _Wire(latency=0.0)
    asked = {"n": 0}

    def stop():
        asked["n"] += 1
        return asked["n"] >= 2                                              # holds from the second key on
    out = _run(steps, wire, stop=stop)
    assert out.stopped
    buf = []
    for _t, kind, k in wire.sent:
        if kind == "keyDown":
            buf.append(k) if k != "Backspace" else buf.pop()
    assert "".join(buf) == "the quick brown"[:out.typed]


# ── Shift ─────────────────────────────────────────────────────────────────


def test_shift_holds_surround_capitals_and_symbols_and_are_shared_by_close_ones():
    plan = tr.plan_typing(list("Hello WORLD! ok"), 120, 0.0, 1)
    keys = plan.keys
    assert plan.shifts
    covered = set()
    for h in plan.shifts:
        assert h.down < keys[h.first].down and h.up > keys[h.last].up           # before, and after
        assert 0.0 < keys[h.first].down - h.down <= 0.07 + 1e-9                 # a human lead
        assert 0.02 - 1e-9 <= h.up - keys[h.last].up <= 0.06 + 1e-9
        assert h.side in ("Left", "Right")
        covered.update(range(h.first, h.last + 1))
    for i, k in enumerate(keys):
        assert (i in covered) or not tr.needs_shift(k.key) or any(
            h.first <= i <= h.last for h in plan.shifts)
    world = [h for h in plan.shifts if keys[h.first].key == "W"]
    assert len(world) == 1 and keys[world[0].last].key in ("D", "!")            # one Shift held across WORLD
    assert min(h.down for h in plan.shifts) >= 0 and min(k.down for k in keys) >= 0
    assert plan.duration >= max(h.up for h in plan.shifts)


def test_the_hand_opposite_the_key_presses_shift():
    assert tr._shift_side("a") == "Right" and tr._shift_side("L") == "Left"
    assert tr._shift_side("!") == "Right" and tr._shift_side("?") == "Left"


def test_a_lowercase_text_has_no_shift_and_typos_in_capitals_keep_the_capital():
    assert tr.plan_typing(list("hello world"), 120, 0.0, 1).shifts == []
    plan = tr.plan_typing(list("ABCDEFGHIJ" * 8), 120, 0.2, 5)
    assert plan.typos and all(k.key.isupper() or k.key == "Backspace" for k in plan.keys)


# ── tempo: word-to-word changes of speed ─────────────────────────────────


def _per_second_consistency(tempo, wpm=140, seeds=30):
    out = []
    for seed in range(seeds):
        plan = tr.plan_typing(list(TEXT), wpm, 0.0, seed, tempo=tempo)
        out.append(tr.rhythm_stats([k.down for k in plan.keys])["consistency"])
    return statistics.mean(out)


def test_tempo_makes_the_per_second_speed_less_flat_than_a_constant_rhythm():
    flat, natural = _per_second_consistency(0.0), _per_second_consistency(1.0)
    print("\nper-second consistency (Monkeytype kogasa) at 140 wpm: tempo 0", round(flat), "tempo 1", round(natural))
    assert flat > 78                       # a constant mean delay reads about 80% or more: flatter than people
    assert 58 <= natural <= 78
    assert natural < flat - 6


@pytest.mark.parametrize("wpm", (70, 120, 180))
def test_tempo_keeps_the_net_speed_and_the_peak_bound(wpm):
    speeds, worst = [], 0.0
    for seed in range(30):
        plan = tr.plan_typing(list(TEXT), wpm, 0.0, seed, tempo=1.0)
        t = [k.down for k in plan.keys]
        speeds.append((len(TEXT) - 1) / 5 / (t[-1] / 60))
        worst = max(worst, tr.rhythm_stats(t)["peak_wpm"])
    assert statistics.mean(speeds) == pytest.approx(wpm, rel=0.06)
    assert worst <= 1.5 * wpm + 1e-9


def test_tempo_pauses_and_slow_and_fast_words_are_there():
    gaps_after_space, other = [], []
    for seed in range(20):
        keys = tr.plan_typing(list(TEXT), 120, 0.0, seed, tempo=1.0).keys
        for a, b in zip(keys, keys[1:]):
            (gaps_after_space if a.key == " " else other).append(b.down - a.down)
    long_pauses = sum(1 for g in gaps_after_space if g >= 0.3) / len(gaps_after_space)
    medium = sum(1 for g in gaps_after_space if 0.12 <= g < 0.3) / len(gaps_after_space)
    print("\nafter a space: >= 0.3 s", round(long_pauses, 3), "0.12 to 0.3 s", round(medium, 3))
    assert 0.03 <= long_pauses <= 0.20 and 0.10 <= medium <= 0.55   # slow words add to the pauses
    draws = [tr._thinking_pause(random.Random(i), 1.0, 0.1) for i in range(20000)]
    assert sum(1 for d in draws if d >= 0.24 - 1e-9) / len(draws) == pytest.approx(0.03, abs=0.01)   # rare long ones
    assert sum(1 for d in draws if 0.096 - 1e-9 <= d < 0.24) / len(draws) == pytest.approx(0.08, abs=0.015)
    assert max(draws) <= 0.64 + 1e-9 and sum(1 for d in draws if d == 0) / len(draws) == pytest.approx(0.89, abs=0.015)
    words = []
    keys = tr.plan_typing(list(TEXT), 120, 0.0, 3, tempo=1.0).keys
    start = 0
    for i, k in enumerate(keys):
        if k.key == " " and i > start:
            words.append((keys[i].down - keys[start].down) / max(1, i - start))
            start = i + 1
    assert max(words) > 1.8 * min(words)            # an easy word and a hard one differ clearly


def test_tempo_zero_and_the_unhumanized_plan_are_what_they_were():
    a = tr.plan_typing(list("hello world foo"), 100, 0.0, 5)
    b = tr.plan_typing(list("hello world foo"), 100, 0.0, 5, tempo=0.0)
    assert [(k.down, k.up) for k in a.keys] == [(k.down, k.up) for k in b.keys]
    assert tr.parse_profile({"wpm": 100, "tempo": 0}).tempo == 0


@pytest.mark.parametrize("wpm", (70, 120, 140, 180))
def test_natural_tempo_reads_human_on_both_monkeytype_measures_at_every_speed(wpm):
    per_second, key = [], []
    for seed in range(30):
        s = tr.rhythm_stats([k.down for k in tr.plan_typing(list(TEXT), wpm, 0.0, seed, tempo=1.0).keys])
        per_second.append(s["consistency"])
        key.append(s["key_consistency"])
    print(f"\n{wpm} wpm tempo 1: per-second {statistics.mean(per_second):.0f}%, key {statistics.mean(key):.0f}%")
    assert 65 <= statistics.mean(per_second) <= 80
    assert 30 <= statistics.mean(key) <= 50            # pauses were pulling it down to 9 to 15%
