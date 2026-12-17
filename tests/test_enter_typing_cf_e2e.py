"""Round 3, builder O: Enter in a React-like form, type_text on a keydown div, fill(humanize),
the Turnstile script alone, and the viewport-change note. Real Chrome, local pages, headless,
persistent=False. Needs MCP_E2E=1."""
import asyncio
import functools
import http.server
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


def via_app(lp, name, **arguments):
    """The tool through StealthMCP.call_tool, where result notes are appended."""
    from mcp_stealth_chrome.server import mcp
    res = lp.run_until_complete(mcp.call_tool(name, arguments))
    blocks = res[0] if isinstance(res, tuple) else res
    return "\n".join(getattr(b, "text", "") for b in blocks)


def page(lp, base_url, name):
    out = run(lp, "navigate", f"{base_url}/{name}")
    assert not out.startswith("Error:"), out
    return out


# ── #29: Enter in a React-like form ───────────────────────────────────────


@E2E
def test_enter_in_a_react_like_form_that_swaps_the_view(chrome, base_url):
    page(chrome, base_url, "key_react_form.html?mode=submit")
    run(chrome, "click", selector="#answer")
    out = run(chrome, "press_key", "Enter", settle_ms=300)
    print(out)
    assert "no submit event" not in out, out
    assert "page changed" in out or "Level 2" in out, out


@E2E
def test_enter_handled_on_keydown_without_a_submit_is_not_called_no_submit(chrome, base_url):
    page(chrome, base_url, "key_react_form.html?mode=keydown")
    run(chrome, "click", selector="#answer")
    out = run(chrome, "press_key", "Enter", settle_ms=300)
    print(out)
    assert "no submit event and no navigation; page changed" not in out, out
    assert "submit not observed" in out and "no submit event" not in out, out


# ── #31: type_text on a focused element that is not a text field ──────────


@E2E
def test_type_text_sends_key_events_to_a_focused_div_and_says_so(chrome, base_url):
    page(chrome, base_url, "typing_div.html")
    run(chrome, "click", selector="#letters")
    out = run(chrome, "type_text", "abc")
    assert not out.startswith("Error:"), out
    assert "not a text field" in out and "only key events were sent" in out, out
    assert "read back" in out, out
    keys = run(chrome, "evaluate", "JSON.stringify(window.keys)")
    assert '"k":"a"' in keys and '"k":"c"' in keys and '"trusted":true' in keys, keys


@E2E
def test_type_text_on_a_div_refuses_a_newline(chrome, base_url):
    page(chrome, base_url, "typing_div.html")
    run(chrome, "click", selector="#letters")
    out = run(chrome, "type_text", "a\nb")
    assert out.startswith("Error:") and "nothing was typed" in out, out
    assert run(chrome, "evaluate", "window.keys.length") in ("0", 0, "0 (int)") or "0" in str(
        run(chrome, "evaluate", "window.keys.length"))


@E2E
def test_type_text_with_nothing_focused_is_still_refused(chrome, base_url):
    page(chrome, base_url, "typing_div.html")
    run(chrome, "evaluate", "document.activeElement && document.activeElement.blur(); 1")
    out = run(chrome, "type_text", "abc")
    assert out.startswith("Error:") and "no field has focus" in out, out


# ── fill(humanize) ────────────────────────────────────────────────────────


@E2E
def test_fill_humanize_types_with_delays_and_plain_fill_does_not(chrome, base_url):
    page(chrome, base_url, "typing_div.html")
    out = run(chrome, "fill", selector="#inp", value="hello world", humanize=True, mean_delay=0.1)
    assert out.startswith("filled"), out
    gaps = run(chrome, "evaluate",
               "JSON.stringify(window.stamps.slice(1).map((t, i) => t - window.stamps[i]))")
    import json as _json
    gaps = _json.loads(gaps.split("\n")[0].strip('"').replace('\\"', '"')) if isinstance(gaps, str) else gaps
    assert len(gaps) >= 10 and min(gaps) >= 15 and sum(gaps) / len(gaps) >= 60, gaps
    run(chrome, "evaluate", "window.stamps = []; 1")
    out = run(chrome, "fill", selector="#inp", value="hello world")
    assert out.startswith("filled"), out
    gaps = run(chrome, "evaluate",
               "JSON.stringify(window.stamps.slice(1).map((t, i) => t - window.stamps[i]))")
    gaps = _json.loads(gaps.split("\n")[0].strip('"').replace('\\"', '"')) if isinstance(gaps, str) else gaps
    assert sum(gaps) / len(gaps) < 30, gaps


# ── #25: the Turnstile script alone ───────────────────────────────────────


@E2E
def test_a_page_that_only_loads_the_turnstile_script_is_not_a_cf_detection(chrome, base_url):
    out = page(chrome, base_url, "turnstile_script_only.html")
    assert "auto-verify" not in out and "CF detected" not in out and "oscursor" not in out, out
    from mcp_stealth_chrome import server
    assert chrome.run_until_complete(server._has_cf_challenge(server.BrowserState.active_tab())) is False


# ── #32: the viewport changed under the agent ─────────────────────────────


@E2E
def test_a_viewport_that_changed_is_noted_once_on_the_next_acting_call(chrome, base_url):
    from nodriver.cdp import emulation
    from mcp_stealth_chrome.server import BrowserState
    page(chrome, base_url, "typing_div.html")
    out = via_app(chrome, "click", selector="#letters")
    assert "viewport changed" not in out, out
    tab = BrowserState.active_tab()
    chrome.run_until_complete(tab.send(emulation.set_device_metrics_override(
        width=900, height=700, device_scale_factor=1, mobile=False)))
    import time
    t0 = time.perf_counter()
    out = via_app(chrome, "click", selector="#letters")
    assert "viewport changed" in out and "->" in out and "900x700" in out, out
    out = via_app(chrome, "click", selector="#letters")
    assert "viewport changed" not in out, out
    from mcp_stealth_chrome import viewport_note
    t1 = time.perf_counter()
    for _ in range(20):
        chrome.run_until_complete(viewport_note.after_tool("click"))
    print("viewport read ms per call:", round((time.perf_counter() - t1) / 20 * 1000, 2))
    out = via_app(chrome, "get_url")
    assert "viewport changed" not in out, out
    chrome.run_until_complete(tab.send(emulation.clear_device_metrics_override()))


# ── #38: fill names a maxlength that cut the value ────────────────────────


@E2E
def test_fill_names_the_maxlength_that_cut_the_value(chrome, base_url):
    page(chrome, base_url, "typing_div.html")
    out = run(chrome, "fill", selector="#short", value="abcdefghij")
    assert out.startswith("Error:"), out
    assert "maxlength=5" in out and "first 5 characters" in out, out


@E2E
def test_fill_does_not_blame_maxlength_for_a_cut_by_the_pages_script(chrome, base_url):
    page(chrome, base_url, "typing_div.html")
    out = run(chrome, "fill", selector="#cutjs", value="abcdefghij")
    assert out.startswith("Error:") and "maxlength=" not in out and "rewrote or rejected" in out, out
