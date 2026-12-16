"""What press_key and a drag claim, on pages built to fool a DOM fingerprint.

Enter in a field the page does not handle, an animated canvas that changes attributes every
frame, a panorama that redraws from a drag without touching a node. Real Chrome, local pages,
headless, a temporary profile. Needs MCP_E2E=1.
"""
import asyncio
import functools
import http.server
import json
import os
import pathlib
import threading

import pytest

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
E2E = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


def tool(name):
    from mcp_stealth_chrome.server import mcp
    return mcp._tool_manager._tools[name].fn


def run(lp, name, *args, **kwargs):
    return lp.run_until_complete(tool(name)(*args, **kwargs))


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def base_url():
    handler = functools.partial(_Quiet, directory=str(FIXTURES))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def loop():
    lp = asyncio.new_event_loop()
    asyncio.set_event_loop(lp)
    try:
        yield lp
    finally:
        lp.run_until_complete(asyncio.sleep(0.4))
        pending = [t for t in asyncio.all_tasks(lp) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            lp.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        lp.close()


@pytest.fixture(scope="module")
def chrome(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False)
    assert not out.startswith("Error:"), out
    yield loop
    run(loop, "browser_close")


def page(lp, base_url, name):
    out = run(lp, "navigate", f"{base_url}/{name}")
    assert not out.startswith("Error:"), out


# ── press_key: Enter ──────────────────────────────────────────────────────


@E2E
def test_enter_in_an_input_nothing_handles_says_no_submit_and_no_navigation(chrome, base_url):
    page(chrome, base_url, "key_noform.html")
    run(chrome, "click", selector="#solo")
    out = run(chrome, "press_key", "Enter", settle_ms=300)
    assert "page changed" not in out, out
    assert "no submit event and no navigation" in out and 'name="answer"' in out, out


@E2E
def test_enter_in_a_real_form_reports_the_submit_and_the_navigation(chrome, base_url):
    page(chrome, base_url, "keys.html")
    run(chrome, "click", selector="#q")
    run(chrome, "type_text", "monitor")
    out = run(chrome, "press_key", "Enter")
    # Either the listener was read in time, or the page was already replaced and Chrome's own
    # note of a form navigation says it: both are the answer, "no submit" never is.
    assert (("a submit event fired on <form#search" in out and "was not cancelled" in out)
            or "started a form navigation (formSubmissionGet)" in out), out
    assert "no submit event" not in out, out
    assert "navigated to" in out and "q=monitor" in out, out


@E2E
def test_enter_in_a_form_whose_page_cancels_the_submit_says_so(chrome, base_url):
    page(chrome, base_url, "key_forms.html")
    run(chrome, "click", selector="#a")
    out = run(chrome, "press_key", "Enter", settle_ms=300)
    assert "a submit event fired on <form#cancelled" in out and "cancelled it" in out, out
    assert "navigated to" not in out, out


@E2E
def test_enter_in_an_invalid_form_says_the_browser_refused_it(chrome, base_url):
    page(chrome, base_url, "key_forms.html")
    run(chrome, "click", selector="#r")
    out = run(chrome, "press_key", "Enter", settle_ms=300)
    assert "no submit event: the browser refused the form (1 invalid field(s))" in out, out


@E2E
def test_the_pages_own_world_sees_none_of_the_watch(chrome, base_url):
    """The listeners live in the isolated world: the page's capture listeners on window fire
    for the same events (shared DOM), and the page finds no trace of the watch while it is armed."""
    from mcp_stealth_chrome import key_outcome
    from mcp_stealth_chrome.server import BrowserState
    page(chrome, base_url, "key_forms.html")
    run(chrome, "click", selector="#a")
    tab = BrowserState.active_tab()
    info = chrome.run_until_complete(key_outcome.install_submit_watch(tab))
    assert info and info["field"], info
    try:
        armed = run(chrome, "evaluate", "typeof globalThis.__mcpKeyWatch")
        assert "undefined" in armed, armed
    finally:
        chrome.run_until_complete(key_outcome.drop_submit_watch(tab))
    run(chrome, "press_key", "Enter", settle_ms=100)
    assert "submit" in run(chrome, "evaluate", "JSON.stringify(window.mainWorldSaw)")


@E2E
def test_enter_on_a_page_that_only_animates_is_not_a_meaningful_change(chrome, base_url):
    page(chrome, base_url, "key_animated.html")
    run(chrome, "click", selector="#solo")
    out = run(chrome, "press_key", "Enter", settle_ms=600)
    assert "page changed" not in out and "NO meaningful page change" in out, out
    assert "kept changing by themselves" in out and "no submit event and no navigation" in out, out


@E2E
def test_a_class_toggle_alone_is_reported_as_an_attribute_change(chrome, base_url):
    page(chrome, base_url, "key_noform.html")
    run(chrome, "evaluate", "document.getElementById('solo').addEventListener('keydown', "
        "() => document.getElementById('log').className = 'on')")
    run(chrome, "click", selector="#solo")
    out = run(chrome, "press_key", "Enter", settle_ms=600)
    assert "only element attributes changed" in out and "page changed" not in out, out


# ── canvas pixels ─────────────────────────────────────────────────────────


@E2E
def test_a_drag_that_redraws_a_canvas_reports_pixels_changed(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "drag_and_drop", 100, 100, 220, 100)
    assert "canvas pixels changed" in out, out
    assert "NO page change" not in out, out  # the DOM did not move, and the picture did


@E2E
def test_a_drag_on_a_static_canvas_reports_pixels_did_not_change(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "drag_and_drop", 400, 100, 520, 100)
    assert "canvas pixels did not change" in out, out


@E2E
def test_a_canvas_that_animates_by_itself_is_reported_as_already_changing(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "drag_and_drop", 700, 100, 800, 100)
    assert "already changing before the action, so its change proves nothing" in out, out
    assert "canvas pixels changed" not in out, out


@E2E
def test_a_click_on_a_canvas_element_that_repaints_reports_pixels_changed(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "click", selector="#clicker")
    assert "canvas pixels changed" in out and "NO page change" not in out, out


@E2E
def test_a_drag_off_every_canvas_is_not_measured_at_all(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "drag_and_drop", 20, 520, 120, 520)
    assert "canvas" not in out and "pixels" not in out, out


@E2E
def test_the_canvas_check_works_on_a_scrolled_page(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    run(chrome, "evaluate", "document.body.style.height='3000px'; document.querySelectorAll('canvas:not(#clicker)')"
        ".forEach(c => c.style.top = '600px'); document.getElementById('catcher').style.top='600px'; "
        "window.scrollTo(0, 500); 1")
    out = run(chrome, "drag_and_drop", 100, 200, 220, 200)
    assert "canvas pixels changed" in out, out


@E2E
def test_added_cost_per_action_on_and_off_a_canvas(chrome, base_url, monkeypatch):
    import time
    from mcp_stealth_chrome import canvas_pixels
    page(chrome, base_url, "canvas_drag.html")
    spent = {"before": [], "before (off a canvas)": [], "after": []}
    for name in ("before", "after"):
        def wrap(real, name=name):
            async def timed(*a, **k):
                t0 = time.monotonic()
                result = await real(*a, **k)
                spent[name + (" (off a canvas)" if name == "before" and not result else "")].append(
                    (time.monotonic() - t0) * 1000)
                return result
            return timed
        monkeypatch.setattr(canvas_pixels, name, wrap(getattr(canvas_pixels, name)))
    timings = {"off": [], "static": [], "view": []}
    for _ in range(5):
        for label, args in (("off", (20, 520, 120, 520)), ("static", (400, 100, 520, 100)),
                            ("view", (100, 100, 220, 100))):
            started = time.monotonic()
            run(chrome, "drag_and_drop", *args)
            timings[label].append(time.monotonic() - started)
    median = {k: sorted(v)[len(v) // 2] * 1000 for k, v in timings.items()}
    print("drag_and_drop median ms:", {k: round(x) for k, x in median.items()})
    print("canvas_pixels ms per call (median):",
          {k: round(sorted(v)[len(v) // 2]) for k, v in spent.items() if v})
    assert median["static"] - median["off"] < 600, median
