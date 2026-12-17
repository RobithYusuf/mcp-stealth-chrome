"""The vote behind vision_ocr(frames=N): pure, no browser, no provider."""
from mcp_stealth_chrome import ocr_vote as v


def reads(*texts):
    return [(i + 1, t) for i, t in enumerate(texts)]


def test_each_position_goes_to_the_most_common_character():
    r = v.vote(reads("1FLA9N", "IFVA6N", "IFLA6N", "IFVA9N", "1FVA6N"))
    assert r["text"] == "IFVA6N"
    assert r["exact_frames"] == [2] and r["agreement"] == 0.2
    assert r["disagreed_frames"] == [1, 3, 4, 5]
    assert [s["position"] for s in r["split_positions"]] == [0, 2, 4]
    assert v.confidence(r, 5) == "majority"


def test_case_counts():
    r = v.vote(reads("WVUGYQ", "wvugyq", "WVUGYQ"))
    assert r["text"] == "WVUGYQ" and r["disagreed_frames"] == [2]


def test_the_most_common_length_votes_and_other_lengths_are_listed_not_mixed_in():
    r = v.vote(reads("WVUGYQ", "WVGYQ", "WVUGYQ", "WVUGYQQ", "WVUGYO"))
    assert r["text"] == "WVUGYQ"
    assert r["frames_voting"] == [1, 3, 5]
    assert r["other_length_frames"] == [{"frame": 2, "length": 5}, {"frame": 4, "length": 7}]
    assert r["disagreed_frames"] == [2, 4, 5]


def test_a_tied_position_goes_to_the_earliest_frame_and_is_weak():
    r = v.vote(reads("AB", "AC"))
    assert r["text"] == "AB" and r["tied_positions"] == [1]
    assert v.confidence(r, 2) == "weak"


def test_a_tied_length_prefers_the_group_that_agrees_then_the_longer():
    r = v.vote(reads("ABCD", "ABCD", "ABCDE", "XBCDE"))
    assert r["length_tie"] and r["text"] == "ABCD"
    r = v.vote(reads("ABC", "ABCD"))
    assert r["length_tie"] and r["text"] == "ABCD"
    assert v.confidence(r, 2) == "weak"


def test_unanimous_and_single_read():
    r = v.vote(reads("HELLO", "HELLO", "HELLO"))
    assert v.confidence(r, 3) == "unanimous" and r["split_positions"] == []
    assert v.confidence(v.vote(reads("HELLO")), 1) == "single read, not voted"


def test_a_position_decided_by_half_or_less_is_weak():
    r = v.vote(reads("AX", "AY", "AZ"))  # three-way split: 1 of 3 is not a majority
    assert v.confidence(r, 3) == "weak"


def test_clean_strips_whitespace_and_one_pair_of_quotes():
    assert v.clean('  "WVUGYQ"\n') == "WVUGYQ"
    assert v.clean("'a'b'") == "a'b"
    assert v.clean("it's") == "it's"
