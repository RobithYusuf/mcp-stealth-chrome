"""screenshot and the vision tools take their picture with Page.captureScreenshot and nothing before it.

nodriver's Tab.save_screenshot and Element.save_screenshot sleep 1 s first: screenshot() took 1.05 s every time.
"""
from __future__ import annotations

import asyncio
import base64

import pytest

from test_sweep_fixes import _CdpTab, _png, _tool


class _Tab(_CdpTab):
    """A tab on which every nodriver helper with a wait in it fails the test."""

    def __init__(self):
        super().__init__()
        self.waits = []
        self.replies["Page.captureScreenshot"] = lambda _t: base64.b64encode(_png(40, 20)).decode()

    # Recorded, not only raised: a caller that catches the error and captures another way would pass.
    async def save_screenshot(self, *_a, **_k):
        self.waits.append("save_screenshot")
        raise AssertionError("save_screenshot sleeps 1 s")

    async def sleep(self, *_a, **_k):
        self.waits.append("sleep")

    wait = sleep


class _Element:
    async def get_position(self):
        from types import SimpleNamespace

        return SimpleNamespace(x=1.0, y=2.0, width=30.0, height=10.0)

    async def save_screenshot(self, *_a, **_k):
        raise AssertionError("save_screenshot sleeps 1 s")


@pytest.fixture
def shot(monkeypatch, tmp_path):
    from mcp_stealth_chrome.tools import page

    tab = _Tab()
    monkeypatch.setattr(page, "SCREENSHOT_DIR", tmp_path)
    monkeypatch.setattr(page, "ensure_dirs", lambda: None)
    monkeypatch.setattr(page, "select_tab", lambda _tab=None: tab)
    return tab


def _captures(tab):
    return [r["params"] for r in tab.sent if r["method"] == "Page.captureScreenshot"]


@pytest.mark.parametrize("full_page", [False, True])
def test_screenshot_captures_over_cdp_at_once(shot, full_page):
    out = asyncio.run(_tool("screenshot")(filename="s.png", output_mode="path", full_page=full_page))
    assert not out.startswith("Error"), out
    assert shot.waits == []
    assert _captures(shot) == [{"format": "png", "captureBeyondViewport": full_page}]


def test_screenshot_passes_the_jpeg_quality_to_the_one_capture(shot):
    """save_screenshot took no quality: it raised TypeError and a second path captured instead."""
    out = asyncio.run(_tool("screenshot")(filename="s.jpg", quality=50, output_mode="path", max_dimension=0))
    assert not out.startswith("Error"), out
    assert _captures(shot) == [{"format": "jpeg", "quality": 50, "captureBeyondViewport": False}]


def test_a_failed_capture_is_one_attempt_named_with_the_probe(shot, tmp_path):
    shot.fail = {"Page.captureScreenshot"}

    async def evaluate(expression, **_k):
        return "complete" if "readyState" in expression else "https://x.test/"

    shot.evaluate = evaluate
    out = asyncio.run(_tool("screenshot")(filename="s.png"))
    assert out.startswith("Error: screenshot failed: Page.captureScreenshot: RuntimeError"), out
    assert "readyState=complete, url=https://x.test/" in out
    assert not (tmp_path / "s.png").exists()


def test_an_empty_picture_is_not_saved(shot, tmp_path):
    shot.replies["Page.captureScreenshot"] = lambda _t: ""
    out = asyncio.run(_tool("screenshot")(filename="s.png"))
    assert "empty picture" in out and out.startswith("Error"), out
    assert not (tmp_path / "s.png").exists()


@pytest.mark.parametrize("scope,selector", [("viewport", None), ("page", None), ("viewport", "#a")])
def test_the_vision_scope_capture_has_no_fixed_wait(monkeypatch, tmp_path, scope, selector):
    from mcp_stealth_chrome.tools import vision

    tab = _Tab()

    async def query_selector(_selector):
        return _Element()

    tab.query_selector = query_selector
    monkeypatch.setattr(vision, "SCREENSHOT_DIR", tmp_path)
    monkeypatch.setattr(vision, "ensure_dirs", lambda: None)
    data, path = asyncio.run(vision._vision_scope(scope, selector, tab))
    assert data == _png(40, 20) and open(path, "rb").read() == data
    [params] = _captures(tab)
    assert params["captureBeyondViewport"] is (scope == "page" or selector is not None)
    if selector:
        assert params["clip"] == {"x": 1.0, "y": 2.0, "width": 30.0, "height": 10.0, "scale": 1.0}


def test_vision_tools_never_call_save_screenshot():
    """vision_locate and solve_recaptcha_ai need a model to run; this holds their call sites."""
    from pathlib import Path

    from mcp_stealth_chrome.tools import page, vision

    for module in (page, vision):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert ".save_screenshot(" not in source, module.__name__
