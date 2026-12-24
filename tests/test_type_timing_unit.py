"""_lag_picker is deterministic from a seed and refuses bad ranges."""
import pytest

from mcp_stealth_chrome.server import _lag_picker


def test_a_seeded_range_gives_the_same_values_twice():
    pa = _lag_picker([2, 12], 11); a = [pa() for _ in range(20)]
    pb = _lag_picker([2, 12], 11); b = [pb() for _ in range(20)]
    assert a == b and len(set(round(v * 1000) for v in a)) >= 8 and all(0.002 <= v <= 0.012 for v in a)


def test_a_fixed_int_always_returns_the_same_seconds():
    pick = _lag_picker(7, None)
    assert pick() == 0.007 and pick() == 0.007


@pytest.mark.parametrize("bad", [201, -1, True, [1], [5, 3], [1, 500], [-1, 5], "7", [1, "5"]])
def test_out_of_range_inputs_raise(bad):
    with pytest.raises(ValueError, match="must be"):
        _lag_picker(bad, None)


def test_none_gives_none():
    assert _lag_picker(None, 11) is None
