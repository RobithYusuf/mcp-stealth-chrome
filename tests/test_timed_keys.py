"""press_value: what the page may ask for, checked before a key goes out."""
import pytest

from mcp_stealth_chrome import timed_keys


def test_keys_come_soonest_first_with_their_holds():
    got = timed_keys.plan([{"key": "b", "in_ms": 200, "hold_ms": 50}, {"key": "a", "in_ms": 20}, {"key": "c"}])
    assert [(k[0], k[1], k[3]) for k in got] == [(0.0, "c", None), (20.0, "a", None), (200.0, "b", 50.0)]


@pytest.mark.parametrize("value,said", [
    ([], "non-empty list"), ({"key": "a"}, "non-empty list"), (True, "non-empty list"),
    ([{"in_ms": 5}], "key 0 must be"), ([{"key": "a", "in_ms": -1}], "in_ms must be a number from 0"),
    ([{"key": "a", "in_ms": True}], "in_ms must be"), ([{"key": "a", "in_ms": 60_001}], "in_ms must be"),
    ([{"key": "a", "hold_ms": 99_999}], "hold_ms must be"), ([{"key": "a", "ms": 5}], "unknown fields ['ms']"),
    ([{"key": "NoSuchKey"}], "NoSuchKey"), ([{"key": "a"}] * 201, "more than the 200")])
def test_a_bad_plan_is_named(value, said):
    with pytest.raises(ValueError) as e:
        timed_keys.plan(value)
    assert said in str(e.value)
