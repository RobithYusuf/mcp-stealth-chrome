"""The timing of human typing, as a plan: which key, when it goes down, when it comes up.

Pure functions, no browser. `plan_typing` returns every key press of a text (typos and their
corrections included) with the time its keyDown and keyUp should reach the page, measured from the
first key. `key_schedule.run` sends them on a monotonic clock.

The model, from the published keystroke-dynamics work (a simple one, no data file):
- Speed is words per minute with a word of 5 characters (the convention typing sites use), so the
  mean interval between keys is 12 / wpm seconds. The plan is scaled so the whole run, pauses and
  typo corrections included, lasts (keys - 1) * 12 / wpm: `wpm` is the net speed a site reads.
- Digraph timing (Salthouse 1986, "Perceptual, cognitive and motoric aspects of transcription
  typing", Psychological Bulletin 99; Gentner 1983; Dhakal et al. 2018, "Observations on typing
  from 136 million keystrokes", CHI 2018): the two hands overlap, so a letter pair typed with
  alternate hands is the fastest, two fingers of one hand are slower, the same finger for two
  different letters is the slowest, a repeated key is quick, and frequent English pairs
  (th, he, in, er ...) are quicker than rare ones. Shifted characters cost a little more.
- Intervals are log-normal, not Gaussian: a Gaussian cut at a floor piles a tenth of the intervals up
  at the floor (measured on mean_delay=0.12: 25 ms is 10% of delays), and log-normal intervals have a
  right tail and no floor. Dhakal et al. fit inter-key intervals the same way, with an ex-Gaussian.
- Tempo (profiles "natural" and "careful", and an object unless it says tempo 0): each word gets a speed factor, about 25%
  fast words at 0.6 to 0.8 of the interval, 50% at 1 and 25% slow at 1.4 to 2, a word likely to repeat the kind before it, and
  at 11% of word boundaries a thinking pause (3% of them 2.4 to 6.4 intervals, 8% 0.96 to 2.16). The pauses keep their length; the other
  intervals give way, so wpm stays the net speed. A constant tempo reads 82 to 86% consistent at 120 to 180 wpm, flatter than
  people type; tempo 1 reads 70 to 77%, key consistency 35 to 37%.
- A slow drift (AR(1) in log speed, bounded) gives bursts and slowdowns over a few words.
- Pauses: after a space (a word boundary), longer after , ; : and longest after . ! ? and a newline,
  a rare hesitation at the start of a word, and a longer pause before the first Backspace of a typo
  (noticing it takes about 3 intervals).
- Dwell, keydown to keyup, is about 85 ms (sd 22 ms), shorter for faster typists, and it may run past
  the next keydown (rollover), by at most 20% of the next interval.
- Shift: a capital or a shifted symbol gets a real Shift keydown 35 to 70 ms before it and a keyup 20 to 60 ms after,
  on the hand opposite the key (ShiftRight for a left-hand key), one Shift (the first key's side) held across capitals typed close together.
- Speed bound: no 1 second window holds more keys than 1.5 times the target, so a run at 140 wpm has
  no 390 wpm peak.
- Typos: a neighbouring key on a QWERTY layout, noticed after 0 to 2 more characters, then those and
  the wrong one are deleted with Backspace and typed again.

Consistency, as Monkeytype computes it (packages/util/src/numbers.ts): kogasa(cov) =
100 * (1 - tanh(cov + cov^3/3 + cov^5/5)) with cov = standard deviation / mean of the per-second wpm
(its "consistency") or of the key intervals ("key consistency"). `consistency` below does the same.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Optional

PRESETS: dict[str, dict] = {
    "natural": {"wpm": 120.0, "typo_rate": 0.0, "tempo": 1.0},
    "careful": {"wpm": 70.0, "typo_rate": 0.0, "tempo": 1.0},
    "fast": {"wpm": 180.0, "typo_rate": 0.0, "tempo": 0.3},
}
_DICT_KEYS = ("wpm", "typo_rate", "seed", "tempo")
PEAK_FACTOR = 1.5  # no 1 s window above this times the target speed
MIN_GAP_FACTOR = 0.4  # no interval shorter than this times the mean interval


@dataclass(frozen=True)
class Profile:
    wpm: float
    typo_rate: float = 0.0
    seed: Optional[int] = None
    tempo: float = 0.0   # 0 to 1: how much the speed changes from word to word (see _word_tempo)


def parse_profile(value) -> Profile:
    """A preset name ("natural", "careful", "fast"), or {"wpm": 10..400, "typo_rate": 0..0.2, "seed",
    "tempo": 0..1}. An object takes tempo 1 (a person's word-to-word changes of speed) unless it says.

    ValueError names what is wrong and what is valid.
    """
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{"):
            import json
            try:
                value = json.loads(text)
            except ValueError as e:
                raise ValueError(f"typing_profile is not valid JSON: {e}") from None
        else:
            preset = PRESETS.get(text.lower())
            if preset is None:
                raise ValueError(f"unknown typing_profile {value!r}; use one of {', '.join(PRESETS)} "
                                 f"or an object with {', '.join(_DICT_KEYS)}")
            return Profile(**preset)
    if not isinstance(value, dict):
        raise ValueError(f"typing_profile must be a preset name or an object, not {type(value).__name__}")
    unknown = sorted(set(value) - set(_DICT_KEYS))
    if unknown:
        raise ValueError(f"typing_profile has no {', '.join(unknown)}; it takes {', '.join(_DICT_KEYS)}")
    wpm = value.get("wpm", PRESETS["natural"]["wpm"])
    rate = value.get("typo_rate", 0.0)
    seed = value.get("seed")
    tempo = value.get("tempo", 1.0)
    for name, v in (("wpm", wpm), ("typo_rate", rate), ("tempo", tempo)):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"typing_profile {name} must be a number")
    if not 10 <= wpm <= 400:
        raise ValueError("typing_profile wpm must be between 10 and 400")
    if not 0 <= rate <= 0.2:
        raise ValueError("typing_profile typo_rate must be between 0 and 0.2")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        raise ValueError("typing_profile seed must be an integer")
    if not 0 <= tempo <= 1:
        raise ValueError("typing_profile tempo must be between 0 and 1")
    return Profile(float(wpm), float(rate), seed, float(tempo))


# ── the keyboard ─────────────────────────────────────────────────────────

_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
_ROW_SHIFT = (0.0, 0.25, 0.75)
_POS = {c: (i + _ROW_SHIFT[r], r) for r, row in enumerate(_ROWS) for i, c in enumerate(row)}
# (hand, finger) on QWERTY touch typing. Finger 0 is the little finger, 3 the index.
_FINGER = {}
for _hand, _groups in (("L", ("qaz1", "wsx2", "edc3", "rfvtgb45")),
                       ("R", ("pl;/'0", "ol.9", "ik,8", "yuhjnm67"))):
    for _finger, _keys in enumerate(_groups):
        for _k in _keys:
            _FINGER[_k] = (_hand, _finger)
_COMMON = frozenset(
    "th he in er an re on at en nd ti es or te of ed is it al ar st to nt ng se ha as ou io le ve co me de "
    "hi ri ro ic ne ea ra ce li ch ll be ma si om ur".split())
_SHIFTED = frozenset('~!@#$%^&*()_+{}|:"<>?')


def _neighbours(c: str) -> list[str]:
    x, y = _POS[c]
    return [o for o, (ox, oy) in _POS.items()
            if o != c and abs(oy - y) <= 1 and math.hypot(ox - x, (oy - y)) <= 1.3]


def digraph_factor(prev: str, cur: str) -> float:
    """How much longer than average the interval before `cur` is, given the key before it."""
    p, c = prev.lower(), cur.lower()
    if len(p) != 1 or len(c) != 1:
        return 1.05
    f = 1.05
    if p == c:
        f = 0.92
    elif p == " " or c == " ":
        f = 0.95  # the thumb
    else:
        hp, hc = _FINGER.get(p), _FINGER.get(c)
        if hp and hc:
            if hp[0] != hc[0]:
                f = 0.9
            elif hp[1] == hc[1]:
                f = 1.22
            else:
                f = 1.0
    if p + c in _COMMON:
        f *= 0.9
    if cur.isupper() or cur in _SHIFTED:
        f *= 1.12
    return min(1.35, max(0.75, f))


# ── the plan ─────────────────────────────────────────────────────────────


@dataclass
class PlannedKey:
    key: str            # a character, or "Enter", "Tab", "Backspace"
    down: float         # seconds from the first key
    up: float
    kind: str           # "text", "typo", "after", "backspace", "retype"
    clean: bool         # after this key the field holds exactly text[:typed]
    typed: int          # how many characters of the text are in the field (when clean)


@dataclass
class ShiftHold:
    down: float
    up: float
    side: str           # "Left" or "Right"
    first: int          # index in Plan.keys of the first and last key typed with it
    last: int


@dataclass
class Plan:
    keys: list = field(default_factory=list)
    typos: int = 0
    seed: Optional[int] = None
    shifts: list = field(default_factory=list)

    @property
    def duration(self) -> float:
        return max([k.up for k in self.keys] + [h.up for h in self.shifts], default=0.0)


SHIFT_BASE = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
              ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'", "<": ",",
              ">": ".", "?": "/", "~": "`"}


def needs_shift(key: str) -> bool:
    """A capital letter or a symbol on the shifted layer of a QWERTY keyboard."""
    return len(key) == 1 and key.isascii() and (key.isupper() or key in SHIFT_BASE)


def _shift_side(key: str) -> str:
    base = SHIFT_BASE.get(key, key).lower()
    hand = _FINGER.get(base, ("R", 0))[0]
    return "Right" if hand == "L" else "Left"  # the other hand presses Shift


def _shift_holds(keys: list, rng: random.Random) -> list:
    holds: list = []
    cur: Optional[ShiftHold] = None
    for idx, k in enumerate(keys):
        if not needs_shift(k.key):
            continue
        side = _shift_side(k.key)
        if cur is not None and k.down - keys[cur.last].up < 0.15:
            cur.last = idx
            continue
        if cur is not None:
            holds.append(cur)
        gap = (k.down - keys[idx - 1].down) if idx else 0.2
        lead = min(rng.uniform(0.035, 0.07), 0.8 * gap)
        cur = ShiftHold(k.down - lead, 0.0, side, idx, idx)
    if cur is not None:
        holds.append(cur)
    for h in holds:
        h.up = keys[h.last].up + rng.uniform(0.02, 0.06)
    return holds


def _logn(rng: random.Random, median: float, sigma: float) -> float:
    return median * math.exp(rng.gauss(0.0, sigma))


def _is_letter(k: str) -> bool:
    return len(k) == 1 and k.isascii() and k.isalpha()


def _script(units: list, typo_rate: float, rng: random.Random) -> tuple[list, int]:
    """[(key, kind)] to press, typos inside: wrong key, 0 to 2 more characters, Backspaces, again."""
    out: list = []
    i, typos, n = 0, 0, len(units)
    while i < n:
        c = units[i]
        if typo_rate and _is_letter(c) and rng.random() < typo_rate:
            low = c.lower()
            wrong = rng.choice(_neighbours(low))
            wrong = wrong.upper() if c.isupper() else wrong
            k = min(rng.choices((0, 1, 2), (0.5, 0.3, 0.2))[0], n - i - 1)
            out.append((wrong, "typo"))
            out.extend((units[i + j], "after") for j in range(1, k + 1))
            out.extend(("Backspace", "backspace") for _ in range(k + 1))
            out.extend((units[i + j], "retype") for j in range(k + 1))
            i += k + 1
            typos += 1
        else:
            out.append((c, "text"))
            i += 1
    return out, typos


def _boundary_pause(rng: random.Random, prev: str, base: float, hesitate: bool = True) -> float:
    if prev == " ":
        extra = _logn(rng, 0.35 * base, 0.5)
        if hesitate and rng.random() < 0.04:
            extra += base * rng.uniform(2.0, 5.0)  # a word that takes a moment to start
        return extra
    if prev in (",", ";", ":"):
        return _logn(rng, 1.0 * base, 0.5)
    if prev in (".", "!", "?"):
        return _logn(rng, 2.0 * base, 0.5)
    if prev in ("Enter", "Tab"):
        return _logn(rng, 2.5 * base, 0.5)
    return 0.0


def bound_speed(times: list, wpm: float) -> list:
    """Move keys later so no 1 second window holds more than PEAK_FACTOR times the target.

    `times` are keydown times, ascending. At most floor(1.5 * keys per second) keys in any window
    of 1 s, and no interval under MIN_GAP_FACTOR of the mean. Returns a new list.
    """
    base = 12.0 / wpm
    cap = max(2, int(PEAK_FACTOR * wpm / 12.0))
    out = list(times)
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1] + MIN_GAP_FACTOR * base)
    for i in range(len(out) - cap):
        short = 1.0 - (out[i + cap] - out[i])
        if short > 0:
            for j in range(i + cap, len(out)):
                out[j] += short
    return out


def _word_tempo(rng: random.Random, state: dict, tempo: float) -> float:
    """The speed factor of the next word: about 25% fast words at 0.6 to 0.8 of the interval, 50% at 1,
    25% slow at 1.4 to 2, and a word likely (35%) to be of the same kind as the one before it, so a run
    of easy words comes as a burst. `tempo` (0 to 1) scales how far the factor is from 1."""
    if state.get("kind") is None or rng.random() > 0.35:
        r = rng.random()
        state["kind"] = "fast" if r < 0.25 else "mid" if r < 0.75 else "slow"
    kind = state["kind"]
    f = rng.uniform(0.6, 0.8) if kind == "fast" else rng.uniform(0.95, 1.05) if kind == "mid" \
        else rng.uniform(1.4, 2.0)
    return 1.0 + tempo * (f - 1.0)


def _thinking_pause(rng: random.Random, tempo: float, base: float) -> float:
    """A pause at a word boundary, in seconds: about 3% of boundaries 2.4 to 6.4 mean intervals (0.24 to 0.64 s
    at 120 wpm), 8% of them 0.96 to 2.16 intervals (0.1 to 0.22 s). They scale with the interval: fixed seconds
    would be several intervals long at 180 wpm and pull the key-interval consistency down to 15%."""
    r = rng.random()
    if r < 0.03 * tempo:
        return rng.uniform(2.4, 6.4) * base
    if r < 0.11 * tempo:
        return rng.uniform(0.96, 2.16) * base
    return 0.0


def plan_typing(units: list, wpm: float, typo_rate: float = 0.0, seed: Optional[int] = None,
                bound: bool = True, tempo: float = 0.0) -> Plan:
    """The key presses for `units` (characters, or "Enter" and "Tab") at `wpm`, as a Plan.

    `bound=False` leaves the speed bound out (for the tests that prove it is what holds the peaks).
    `tempo` (0 to 1) adds the speed changes from word to word and the thinking pauses of a person; the
    pauses keep their length and the other intervals give way, so wpm stays the net speed.
    """
    rng = random.Random(seed)
    base = 12.0 / wpm
    script, typos = _script(units, typo_rate, rng)
    if not script:
        return Plan([], 0, seed)
    gaps: list = []
    pauses: list = []
    drift = 0.0
    word, word_state = 1.0, {}
    for idx in range(1, len(script)):
        (prev, _pk), (cur, kind) = script[idx - 1], script[idx]
        drift = max(-0.25, min(0.3, 0.92 * drift + rng.gauss(0.0, 0.06)))
        noise = min(1.9, max(0.6, math.exp(rng.gauss(-0.02, 0.2))))
        pause = 0.0
        if tempo and (prev == " " or idx == 1) and kind in ("text", "typo", "retype"):
            word = _word_tempo(rng, word_state, tempo)
            pause = _thinking_pause(rng, tempo, base) if prev == " " else 0.0
        gap = base * digraph_factor(prev, cur) * noise * math.exp(drift) * (word if tempo else 1.0)
        gap += _boundary_pause(rng, prev, base, hesitate=not tempo)
        if kind == "backspace" and _pk != "backspace":
            gap += _logn(rng, 3.0 * base, 0.4)  # noticing the typo
        elif kind == "retype" and _pk == "backspace":
            gap += _logn(rng, 1.0 * base, 0.4)
        gaps.append(gap)
        pauses.append(pause)
    total, paused = sum(gaps), sum(pauses)
    target = (len(units) - 1) * base if len(units) > 1 else total + paused
    if paused < 0.5 * target:
        scale = (target - paused) / total if total > 0 else 1.0
    else:
        scale = target / (total + paused) if total + paused > 0 else 1.0
        pauses = [p * scale for p in pauses]
    times = [0.0]
    for g, p in zip(gaps, pauses):
        times.append(times[-1] + g * scale + p)
    if bound:
        times = bound_speed(times, wpm)
    speed = min(1.2, max(0.7, (100.0 / wpm) ** 0.35))
    keys: list = []
    buf: list = []
    first_wrong: Optional[int] = None
    for idx, (key, kind) in enumerate(script):
        nxt = (times[idx + 1] - times[idx]) if idx + 1 < len(times) else None
        dwell = min(0.14, max(0.045, rng.gauss(0.085, 0.022))) * speed
        if nxt is not None:
            dwell = min(dwell, 1.2 * nxt)
        if kind == "backspace":
            if buf:
                buf.pop()
            if first_wrong is not None and len(buf) <= first_wrong:
                first_wrong = None
        else:
            if kind == "typo" and first_wrong is None:
                first_wrong = len(buf)
            buf.append(key)
        keys.append(PlannedKey(key, times[idx], times[idx] + dwell, kind,
                               clean=first_wrong is None, typed=len(buf)))
    holds = _shift_holds(keys, rng)
    early = -min([0.0] + [h.down for h in holds])
    if early:
        for k in keys:
            k.down += early
            k.up += early
        for h in holds:
            h.down += early
            h.up += early
    return Plan(keys, typos, seed, holds)


# ── what a page measures ─────────────────────────────────────────────────


def kogasa(cov: float) -> float:
    """Monkeytype's consistency: 100 * (1 - tanh(cov + cov^3/3 + cov^5/5))."""
    return 100.0 * (1.0 - math.tanh(cov + cov ** 3 / 3.0 + cov ** 5 / 5.0))


def _cov(values: list) -> float:
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return math.sqrt(var) / mean if mean else 0.0


def rhythm_stats(down_times: list) -> dict:
    """What typing sites compute from keydown times (seconds): wpm over the run, per-second wpm
    peaks, Monkeytype's consistency of the per-second wpm and of the key intervals."""
    t0 = down_times[0]
    span = down_times[-1] - t0
    intervals = [b - a for a, b in zip(down_times, down_times[1:])]
    buckets: dict = {}
    for t in down_times:
        buckets[int((t - t0) // 1.0)] = buckets.get(int((t - t0) // 1.0), 0) + 1
    # the last second is partial; the first full seconds are what a site charts
    full = [buckets.get(s, 0) for s in range(int(span))] or [len(down_times)]
    per_second = [c * 12.0 for c in full]
    return {
        "keys": len(down_times),
        "wpm": (len(down_times) - 1) / 5.0 / (span / 60.0) if span > 0 else 0.0,
        "peak_wpm": max(per_second),
        "per_second_wpm": per_second,
        "consistency": kogasa(_cov(per_second)) if len(per_second) > 1 else 100.0,
        "key_consistency": kogasa(_cov(intervals)) if intervals else 100.0,
        "min_interval_ms": min(intervals) * 1000 if intervals else 0.0,
    }
