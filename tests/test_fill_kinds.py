"""fill_kinds: validation of special input values and the character counts. No browser."""
import pytest

from mcp_stealth_chrome import fill_kinds as fk


@pytest.mark.parametrize("kind,value", [
    ("color", "#FF00aa"), ("date", "2026-02-28"), ("date", "2024-02-29"), ("time", "09:05"),
    ("time", "23:59:59.123"), ("datetime-local", "2026-12-17T10:30"), ("datetime-local", "2026-12-17 10:30:15"),
    ("month", "2026-12"), ("week", "2026-W51"), ("week", "2020-W53"), ("range", "42"), ("range", "-3.5"),
    ("date", ""), ("time", ""),
])
def test_valid_values_pass(kind, value):
    assert fk.validate(kind, value) is None


@pytest.mark.parametrize("kind,value", [
    ("color", "red"), ("color", "#fff"), ("color", "#GG0000"), ("color", ""), ("date", "2026-02-30"),
    ("date", "17/12/2026"), ("date", "2025-13-01"), ("time", "24:00"), ("time", "9:5"),
    ("datetime-local", "2026-12-17"), ("datetime-local", "2026-12-17T25:00"), ("month", "2026-13"),
    ("week", "2025-W53"), ("week", "2026-W00"), ("range", "abc"), ("range", "nan"), ("range", "inf"), ("range", ""),
])
def test_invalid_values_are_refused(kind, value):
    assert fk.validate(kind, value) is not None


def test_spelling_differences_are_not_differences():
    assert fk.same_value("color", "#FF00AA", "#ff00aa")
    assert fk.same_value("time", "10:30:00", "10:30")
    assert fk.same_value("datetime-local", "2026-12-17 10:30:00", "2026-12-17T10:30")
    assert fk.same_value("range", "50.0", "50")
    assert not fk.same_value("range", "150", "100")
    assert not fk.same_value("date", "2026-12-17", "2026-12-18")


def test_length_words():
    assert fk.length_words("abcde", None) == "5-char"
    # one emoji: 1 code point, 2 code units
    assert fk.length_words("\U0001F600", 1) == "1-char (2 UTF-16 code units, 1 grapheme)"
    assert "not measured" in fk.length_words("e\u0301", None)
    assert fk.is_plain("héllo wörld")
    assert not fk.is_plain("\U0001F468\u200D\U0001F469")
