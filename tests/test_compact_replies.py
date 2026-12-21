"""The agent gets JSON replies without indentation, and nothing in them changes (_app.without_indentation)."""
import json

from mcp_stealth_chrome._app import without_indentation

DATA = {"a": [1, 2.50, {"b": "two\n  lines"}], "empty": [], "none": None, "text": "x,\n y"}


def test_a_json_reply_loses_only_its_indentation():
    text = json.dumps(DATA, indent=2)
    short = without_indentation("describe_page", text)
    assert "\n" not in short and len(short) < len(text) and json.loads(short) == DATA


def test_words_around_the_json_stay():
    short = without_indentation("navigate", "Navigated: x [200]\n" + json.dumps(DATA, indent=2) + "\nnote\n  more")
    assert short.split("\n")[0] == "Navigated: x [200]" and short.endswith("}\nnote\n  more")
    assert json.loads(short.split("\n")[1]) == DATA


def test_a_failure_that_carries_json_is_shortened_too():
    short = without_indentation("click_and_wait", "Error: " + json.dumps(DATA, indent=2))
    assert short.startswith("Error: {") and json.loads(short[7:]) == DATA and "\n" not in short


def test_what_a_page_shows_and_what_is_not_json_is_left_alone():
    text = json.dumps(DATA, indent=2)
    assert without_indentation("get_text", text) == text
    for other in ("{\n  not json\n}", "plain\n  indented"):
        assert without_indentation("navigate", other) == other
