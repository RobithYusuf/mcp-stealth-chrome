"""fill on a rich editor and on input types that open a native picker, on real Chrome.

Local fixture, throwaway profile, headless. Needs MCP_E2E=1.
"""
import asyncio
import functools
import http.server
import json
import os
import pathlib
import threading

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


@pytest.fixture(scope="module")
def base_url():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(FIXTURES)))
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
        for task in pending:
            task.cancel()
        if pending:
            lp.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        lp.close()


def run(lp, name, *args, **kwargs):
    from mcp_stealth_chrome.server import mcp

    return lp.run_until_complete(mcp._tool_manager._tools[name].fn(*args, **kwargs))


def js(lp, expression):
    return run(lp, "evaluate", expression)


@pytest.fixture(scope="module")
def browser(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


@pytest.fixture()
def page(loop, browser, base_url):
    out = run(loop, "navigate", f"{base_url}/fill_kinds.html", auto_verify=False, focus=False)
    assert out.startswith("Navigated"), out


# ── a plain contenteditable ───────────────────────────────────────────────


def test_fill_replaces_the_text_of_a_plain_contenteditable(loop, page):
    out = run(loop, "fill", selector="#plain", value="new text")
    assert out == "filled", out
    assert js(loop, "plain.innerText") == "new text"


# ── an editor that keeps its own model (ProseMirror, TipTap) ──────────────


def test_fill_replaces_the_text_in_an_editor_with_its_own_model(loop, page):
    out = run(loop, "fill", selector="#pm", value="Fresh")
    assert out == "filled", out
    # The old "Pass!" is gone from the DOM and from the editor's model, not appended to.
    assert js(loop, "pm.innerText.trim()") == "Fresh"
    assert js(loop, "model_pm.model") == "Fresh"
    # The deletion and the typing came through trusted beforeinput events.
    assert js(loop, "String(model_pm.trusted.length > 0 && model_pm.trusted.every(Boolean))") == "true"


def test_fill_twice_in_an_editor_does_not_pile_up(loop, page):
    assert run(loop, "fill", selector="#pm", value="one") == "filled"
    assert run(loop, "fill", selector="#pm", value="two") == "filled"
    assert js(loop, "model_pm.model") == "two"


def test_fill_an_editor_by_its_paragraph_clears_the_whole_editor(loop, page):
    out = run(loop, "fill", selector="#pm p", value="Para")
    assert not out.startswith("Error"), out
    assert js(loop, "model_pm.model") == "Para"


def test_fill_says_so_when_the_editor_cannot_be_emptied(loop, page):
    out = run(loop, "fill", selector="#locked", value="x")
    assert out.startswith("Error") and "could not empty the editor" in out, out
    assert "Nothing was typed" in out, out
    assert js(loop, "locked_model_probe = model_locked.model") == "kept"


def test_fill_clears_an_editor_that_takes_the_select_all_key(loop, page):
    out = run(loop, "fill", selector="#guarded", value="after")
    assert out == "filled", out
    assert js(loop, "model_guarded.model") == "after"


def test_fill_a_multiline_value_in_an_editor(loop, page):
    out = run(loop, "fill", selector="#pm", value="a\nb")
    assert not out.startswith("Error"), out
    assert js(loop, "model_pm.model") == "a\nb"


# ── input types with a native picker ──────────────────────────────────────


def events(loop, ident):
    return json.loads(js(loop, f"JSON.stringify(events.filter(e => e.id === {ident!r}))"))


def test_fill_color_lowercases_and_says_what_it_did(loop, page):
    out = run(loop, "fill", selector="#color", value="#FF00AA")
    assert out.startswith("filled input type=color"), out
    assert "'#ff00aa'" in out and "lower case" in out, out
    assert "no native picker was opened" in out and "isTrusted=false" in out, out
    assert js(loop, "color.value") == "#ff00aa"
    seen = events(loop, "color")
    assert [e["type"] for e in seen] == ["input", "change"], seen
    assert not any(e["trusted"] for e in seen), seen  # said plainly above; never clicked or focused


def test_fill_color_refuses_a_name(loop, page):
    out = run(loop, "fill", selector="#color", value="red")
    assert out.startswith("Error") and "not a valid color" in out and "#rrggbb" in out, out
    assert js(loop, "color.value") == "#336699"
    assert events(loop, "color") == []


@pytest.mark.parametrize("ident,kind,value,held", [
    ("date", "date", "2026-12-17", "2026-12-17"),
    ("time", "time", "09:45", "09:45"),
    ("dtl", "datetime-local", "2026-12-17T10:30", "2026-12-17T10:30"),
    ("month", "month", "2026-11", "2026-11"),
    ("week", "week", "2026-W51", "2026-W51"),
])
def test_fill_temporal_inputs(loop, page, ident, kind, value, held):
    out = run(loop, "fill", selector=f"#{ident}", value=value)
    assert out.startswith(f"filled input type={kind}"), out
    assert js(loop, f"document.getElementById({ident!r}).value") == held
    assert [e["type"] for e in events(loop, ident)] == ["input", "change"]


def test_fill_datetime_local_with_zero_seconds_is_not_a_difference(loop, page):
    out = run(loop, "fill", selector="#dtl", value="2026-12-17T10:30:00")
    assert out.startswith("filled"), out
    assert js(loop, "dtl.value") == "2026-12-17T10:30"


def test_fill_refuses_an_invalid_date(loop, page):
    out = run(loop, "fill", selector="#date", value="2026-02-30")
    assert out.startswith("Error") and "not a valid date" in out and "Nothing was set" in out, out
    assert js(loop, "date.value") == ""
    assert events(loop, "date") == []


def test_fill_range_in_range(loop, page):
    out = run(loop, "fill", selector="#range", value="70")
    assert out.startswith("filled input type=range with '70'"), out
    assert js(loop, "range.value") == "70"


def test_fill_range_that_clamps_says_what_the_page_holds(loop, page):
    out = run(loop, "fill", selector="#range", value="150")
    assert out.startswith("Error") and "the range holds '100', not '150'" in out, out
    assert "min and max" in out and "step" in out, out
    assert js(loop, "range.value") == "100"
    out = run(loop, "fill", selector="#range", value="23")
    assert "holds '20'" in out or "holds '30'" in out, out  # snapped to the step


def test_fill_range_refuses_text(loop, page):
    out = run(loop, "fill", selector="#range", value="high")
    assert out.startswith("Error") and "not a valid range" in out, out


# ── lengths ───────────────────────────────────────────────────────────────


def test_fill_reports_graphemes_for_emoji(loop, page):
    out = run(loop, "fill", selector="#plaintext", value="ab\U0001F468\u200D\U0001F469\u200D\U0001F467")
    assert out.startswith("filled"), out
    assert "10 UTF-16 code units, 3 graphemes" in out, out


def test_fill_plain_text_adds_no_length_note(loop, page):
    assert run(loop, "fill", selector="#plaintext", value="hello") == "filled"
