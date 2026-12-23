"""Findings of a long real session, on small pages: SVG classes, a disabled button, a text that finishes. MCP_E2E=1."""
import asyncio
import json
import os
import time

import pytest

from mcp_stealth_chrome import server as srv

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs MCP_E2E=1 (real Chrome)")


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    run(loop, "browser_launch", url="about:blank", headless=True, persistent=False)
    yield loop
    run(loop, "browser_close")
    loop.close()


def run(loop, name, *args, **kw):
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp._tool_manager.get_tool(name).fn(*args, **kw), 60))
    return out if isinstance(out, str) else "\n".join(getattr(c, "text", "") for c in out.content)


def page(loop, html):
    run(loop, "navigate", "data:text/html,<!doctype html>" + html.replace("#", "%23"))


def test_the_class_and_link_of_an_svg_element_are_text(loop):
    page(loop, "<svg class='gem red'><a href='#x'><circle r=5 /></a></svg><p class='a b'>t</p>")
    rows = json.loads(run(loop, "query_selector_all", "svg, svg a, p"))["items"]
    assert [r["class"] for r in rows] == ["gem red", "", "a b"] and [r["href"] for r in rows] == ["", "#x", ""], rows


def test_a_disabled_button_names_the_wait_that_helps(loop):
    page(loop, "<button id=dis disabled>Pay</button><script>setTimeout(()=>dis.disabled=false,1500)</script>")
    for out in (run(loop, "click", selector="#dis"), run(loop, "click_text", "Pay")):
        assert "NOT clicked" in out and ":enabled" in out and "js_fallback" not in out and "overlay" not in out, out
    assert "appeared" in run(loop, "wait_for", selector="#dis:enabled")
    assert run(loop, "click", selector="#dis").startswith("click")


def test_an_obscured_button_keeps_its_own_advice(loop):
    page(loop, "<button id=b>Go</button><div style='position:fixed;inset:0;background:#fff'></div>")
    out = run(loop, "click", selector="#b")
    assert "NOT clicked" in out and "dismiss the overlay / js_fallback=True" in out and ":enabled" not in out, out


STREAM = ("<div id=log>hello</div><div id=clock></div><script>let n=0,t=setInterval(()=>{log.append(' word');"
          "if(++n==12)clearInterval(t)},100);setInterval(()=>clock.textContent=performance.now(),50)</script>")


def test_a_streamed_answer_is_waited_for_to_its_end(loop):
    page(loop, STREAM)
    out = run(loop, "wait_for_change", selector="#log", stable_ms=500, timeout=10)
    assert "has stayed the same for" in out and not out.startswith("Error"), out
    assert run(loop, "get_text", selector="#log").count("word") == 12
    assert "word" not in out        # lengths only: the text is read with the page masks applied


def test_a_text_that_never_rests_or_never_changes_is_an_error_that_says_which(loop):
    page(loop, STREAM)
    out = run(loop, "wait_for_change", stable_ms=600, timeout=2)
    assert out.startswith("Error") and "did not stay the same" in out, out
    out = run(loop, "wait_for_change", selector="#nowhere", stable_ms=100, timeout=0.6)
    assert out.startswith("Error") and "did not change" in out and "nothing matches" in out, out


def test_stable_ms_refuses_what_it_cannot_do(loop):
    started = time.monotonic()
    for kw in ({"text": "a", "stable_ms": 100}, {"gone": True, "stable_ms": 100}, {"stable_ms": 1}):
        assert "nothing was waited for" in run(loop, "wait_for_change", timeout=5, **kw)
    assert time.monotonic() - started < 1


def test_a_dead_button_and_a_drag_on_nothing_show_in_a_short_workflow_report(loop):
    page(loop, "<button id=b>Dead</button>")
    out = json.loads(run(loop, "workflow_run", output="failures", steps=[
        {"tool": "click", "args": {"selector": "#b"}},
        {"tool": "drag_and_drop", "args": {"start_x": 300, "start_y": 300, "end_x": 350, "end_y": 350}}]))
    assert out["no_page_change"] == {"click": 1, "drag_and_drop": 1} and len(out["shown"]) == 2, out
