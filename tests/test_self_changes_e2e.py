"""Text a page changes by itself is no proof that an action did something, and what did change is named.

A dead button beside a clock read "page changed", click_and_wait took the tick for the click's effect, get_text left
out what was typed into a field, and a tab covered in the middle of a run took 10 s a click. Real Chrome, headless,
a temporary profile. Needs MCP_E2E=1.
"""
import asyncio
import http.server
import json
import os
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

CLOCK = """<!doctype html><title>clock</title><button id=dead>dead</button>
<button id=add onclick="total.textContent = +total.textContent + 1">add</button><p id=total>3</p>
<button id=toast onclick="const d = document.createElement('div'); d.className = 'note'; d.textContent = 'Saved'; document.body.append(d)">toast</button>
<button id=halt onclick="clearInterval(ticking)">halt</button>
<button id=set onclick="clock.textContent = 'set by the button'">set</button>
<p id=clock>95</p><p id=far></p><div id=box>w0 <button id=inner onclick="clearInterval(boxing); box.firstChild.data = 'stopped '">stop</button></div>
<script>let n = 95, k = 0;
const ticking = setInterval(() => { clock.textContent = ++n }, 200);
const boxing = setInterval(() => { box.firstChild.data = 'w' + (++k) + ' ' }, 200);</script>"""
OPENER = """<!doctype html><title>opener</title><button id=b onclick="window.n = (window.n || 0) + 1">b</button>
<a id=a href=/other target=_blank>open</a>"""
FIELDS = """<!doctype html><title>fields</title><div id=form>before
<textarea id=ta>one
two</textarea><input name=city value="Bandung"><input type=password id=pw value=secret-word><input type=hidden value=hidden-word>
<input id=gone style="display:none" value=unseen-word><input id=empty><input type=checkbox value=tick-word checked>
<select><option>red</option></select>after</div><div id=host></div><iframe src=/inside></iframe>
<script>host.attachShadow({mode: 'open'}).innerHTML = '<textarea aria-label="Shadow note">in the shadow</textarea>'</script>"""
PAGES = {"/clock": CLOCK, "/opener": OPENER, "/other": "<title>other</title>other", "/fields": FIELDS,
         "/inside": "<p>frame words</p><textarea id=ft>typed in the frame</textarea>"}


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        body = PAGES.get(self.path, "").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def call(lp, name, **args):
    """Through the server's own call_tool, so the hooks before a tool run as they do for a client."""
    from mcp_stealth_chrome.server import mcp
    answer = lp.run_until_complete(mcp.call_tool(name, args))
    return answer[1]["result"] if isinstance(answer, tuple) else answer[0].text


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def chrome():
    lp = asyncio.new_event_loop()
    asyncio.set_event_loop(lp)
    out = call(lp, "browser_launch", headless=True, persistent=False)
    assert not out.startswith("Error:"), out
    yield lp
    call(lp, "browser_close")
    lp.run_until_complete(asyncio.sleep(0.4))
    pending = [t for t in asyncio.all_tasks(lp) if not t.done()]
    for task in pending:
        task.cancel()
    if pending:
        lp.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
    lp.close()


@pytest.fixture()
def clock(chrome, site):
    """The page with two clocks, watched long enough to know them for what they are."""
    assert not call(chrome, "navigate", url=f"{site}/clock").startswith("Error:")
    assert "dead" in call(chrome, "get_text")
    chrome.run_until_complete(asyncio.sleep(1.8))
    return chrome


def test_a_dead_button_beside_a_clock_is_no_page_change(clock):
    # 95 to 105 passes from two digits to three: the size of the element's own tree must not count either.
    for _ in range(3):
        out = call(clock, "click", selector="#dead")
        assert "NO page change detected" in out and "already changing by itself before this action" in out, out
        assert '<p#clock> "' in out, out


def test_a_key_nothing_listens_to_is_no_page_change_beside_a_clock(clock):
    out = call(clock, "press_key", key="F8", settle_ms=500)
    assert "NO page change detected" in out and "already changing by itself before this action" in out, out


def test_what_an_action_did_change_is_named(clock):
    assert '<p#total> "3" → "4"' in call(clock, "click", selector="#add")
    assert '<div.note> added "Saved"' in call(clock, "click", selector="#toast")


def test_click_and_wait_does_not_take_a_tick_for_the_effect(clock):
    out = call(clock, "click_and_wait", selector="#dead", timeout=1.2)
    assert out.startswith("Error:") and "no effect observed" in out, out
    assert "<p#clock>" in json.loads(out[len("Error: "):])["detail"]["not_counted_changing_by_itself"], out
    seen = json.loads(call(clock, "click_and_wait", selector="#add", timeout=3))["observed"]
    assert seen["what"] == "dom_change" and seen["evidence"]["first"]["text"] == "4", seen


def test_a_first_tick_nobody_had_seen_before_is_said_to_be_unsure(chrome, site):
    assert not call(chrome, "navigate", url=f"{site}/clock").startswith("Error:")
    seen = json.loads(call(chrome, "click_and_wait", selector="#dead", timeout=3))["observed"]
    assert seen["what"] is None or "a clock looks the same" in seen["evidence"].get("unsure", ""), seen


def test_a_ticking_element_around_the_pressed_button_still_counts(clock):
    out = call(clock, "click", selector="#inner")
    assert "page changed" in out and '→ "stopped"' in out, out


def test_a_clock_that_stopped_counts_again(clock):
    call(clock, "click", selector="#halt")
    clock.run_until_complete(asyncio.sleep(1.5))
    out = call(clock, "click", selector="#set")
    assert "page changed" in out and '→ "set by the button"' in out, out


def test_a_masked_page_gets_names_without_words(clock, monkeypatch):
    from mcp_stealth_chrome import page_masks, server
    monkeypatch.setattr(page_masks, "configured", lambda: True)
    monkeypatch.setattr(page_masks, "tab_masks", lambda tab: [object()])
    tab = server.BrowserState.active_tab()

    async def around():
        before = await server._page_sig(tab, pages=True)
        await server.evaluate_isolated(tab, "document.getElementById('total').textContent = 'private'")
        await asyncio.sleep(0.5)
        return await server._page_sig(tab, pages=True, since=before["mark"])

    after = clock.run_until_complete(around())
    assert after["changed"] == [["<p#total>", "…", "…"]] and after["self"][0][1:] == ["…", "…"], after


def test_a_tab_covered_in_the_middle_of_a_run_is_not_held_5_s_a_mouse_event(chrome, site, monkeypatch):
    """As in a visible window, where no tab is kept awake before something covers it."""
    from nodriver.cdp import emulation
    from mcp_stealth_chrome import server
    assert not call(chrome, "navigate", url=f"{site}/opener").startswith("Error:")
    tab = server.BrowserState.active_tab()
    chrome.run_until_complete(tab.send(emulation.set_focus_emulation_enabled(False)))
    server.BrowserState.browser._mcp_awake_tab = None
    monkeypatch.setattr(server.BrowserState, "current_headless", False)
    press = {"tool": "click", "args": {"selector": "#b"}}
    began = time.monotonic()
    out = json.loads(call(chrome, "workflow_run", steps=[
        {"tool": "click", "args": {"selector": "#a"}}, {"tool": "sleep", "args": {"seconds": 0.5}}, press, press]))
    took = time.monotonic() - began
    monkeypatch.undo()
    assert out["counts"]["failed"] == 0 and took < 8, (took, out)      # one held event alone is 5 s, a click has two
    assert call(chrome, "evaluate", expression="window.n") == "2"
    call(chrome, "tab_close", index=1)


def test_get_text_says_what_the_fields_hold(chrome, site):
    assert not call(chrome, "navigate", url=f"{site}/fields").startswith("Error:")
    whole = call(chrome, "get_text")
    for said in ("<textarea#ta>: one\ntwo", '<input[name="city"]>: Bandung', '<textarea[aria-label="Shadow note"]>: in the shadow',
                 "<textarea#ft>: typed in the frame", "before", "frame words"):
        assert said in whole, whole
    for kept_back in ("secret-word", "hidden-word", "unseen-word", "tick-word", "#empty"):
        assert kept_back not in whole, whole
    part = call(chrome, "get_text", selector="#form")
    assert "<textarea#ta>: one\ntwo" in part and "Shadow note" not in part, part
    assert call(chrome, "get_text", selector="#ta") == "one\ntwo"
    assert "in form fields" not in call(chrome, "get_text", raw=True)


def test_waiting_for_words_does_not_find_them_in_a_field(chrome, site):
    """The agent typed them itself: a wait for the page's answer must not end on that."""
    assert not call(chrome, "navigate", url=f"{site}/fields").startswith("Error:")
    assert call(chrome, "wait_for", text="Bandung", timeout=1).startswith("Error:")
