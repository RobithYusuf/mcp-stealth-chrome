"""paste_text(html=...): the parts that need no browser."""
import asyncio

from mcp_stealth_chrome import rich_paste as rp
from mcp_stealth_chrome.state import BrowserState


def test_compare_tags_counts_what_the_editor_gained():
    asked = {"strong": 1, "em": 1, "a": 1, "p": 1}
    kept, lost = rp.compare_tags(asked, {"strong": 1}, {"strong": 2, "em": 1, "p": 3}, replace=False)
    assert kept == ["em", "strong"] and lost == ["a"]
    # a tag already in the editor does not count as kept when the paste added none
    kept, lost = rp.compare_tags({"strong": 1}, {"strong": 1}, {"strong": 1}, replace=False)
    assert lost == ["strong"]
    # replacing: what was there is gone, so the editor's own count is what was kept
    kept, lost = rp.compare_tags({"strong": 1}, {"strong": 5}, {"strong": 1}, replace=True)
    assert kept == ["strong"]


def test_landed_needs_the_text_and_growth():
    assert rp.landed("hi there", "start", "start hi there", False)
    assert not rp.landed("hi there", "start", "start", False)
    assert not rp.landed("hi there", "start hi there", "start hi there", False)
    assert rp.landed("hi there", "hi there", "hi  there", True)


def test_wanted_mode():
    assert rp.wanted_mode("auto", True) == "paste"
    assert rp.wanted_mode("auto", False) == "drop"
    assert rp.wanted_mode("drop", True) == "drop"
    assert rp.wanted_mode("nope", True) is None


def test_a_headed_browser_is_never_pasted_through_the_clipboard(monkeypatch):
    from mcp_stealth_chrome.tools import action_kit
    monkeypatch.setattr(BrowserState, "current_headless", False)
    out = asyncio.run(action_kit._trusted_paste(None, None, "x", "<b>x</b>", "paste", False, False))
    assert out.startswith("Error") and "person's own system clipboard" in out
