"""click_text prefers a match a person could click, and says which ones it passed over.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback only. The page holds the same button
text four times before the visible one in document order: in a fixed card above the screen, in
a transparent box, in a box moved off screen by a transform, and the visible one.
"""
import http.server
import os
import pathlib
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIX = pathlib.Path(__file__).parent / "fixtures"


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        name = self.path.split("?")[0].lstrip("/")
        path = (FIX / name).resolve()
        if FIX.resolve() not in path.parents or not path.is_file():
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript" if name.endswith(".js") else "text/html")
        self.end_headers()
        self.wfile.write(path.read_bytes())


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=base + "/share_card.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _out(mcp):
    return mcp.evaluate("document.getElementById('out').textContent")


def _reset(mcp, base):
    mcp.call("navigate", url=base + "/share_card.html")
    assert _out(mcp) == "idle"


def test_the_visible_button_is_taken_and_every_skipped_match_is_named(mcp, base):
    _reset(mcp, base)
    reply = mcp.call("click_text", text="Main lagi")
    assert not reply.failed, reply.text
    assert _out(mcp) == "REAL CLICK", (_out(mcp), reply.text)
    text = reply.text
    assert "button#real" in text and "(scrolled into view)" not in text, text
    assert "passed over 4 other match(es)" in text, text
    assert "<button#share-btn> (in a fixed box outside the screen" in text, text
    assert "<button#ghost-btn> (inside a transparent container" in text, text
    assert "<button#moved-btn> (above or left of the start of the page" in text, text
    assert "<button#clipped-btn> (clipped by <div#clip>" in text, text


def test_a_match_below_the_fold_is_taken_when_the_others_cannot_be_reached(mcp, base):
    _reset(mcp, base)
    mcp.evaluate("(() => { const r = document.getElementById('real'); r.style.top = '2500px'; return 1; })()")
    reply = mcp.call("click_text", text="Main lagi")
    assert not reply.failed, reply.text
    assert _out(mcp) == "REAL CLICK", (_out(mcp), reply.text)
    assert "(scrolled into view)" in reply.text and "passed over 4 other match(es)" in reply.text, reply.text


def test_a_visible_match_wins_over_one_that_needs_scrolling(mcp, base):
    _reset(mcp, base)
    mcp.evaluate("(() => { const b = document.createElement('button'); b.id = 'far'; b.textContent = 'Main lagi';"
                 " b.style.cssText = 'position:absolute;top:2600px;left:20px';"
                 " b.onclick = () => { document.getElementById('out').textContent = 'FAR CLICK'; };"
                 " document.body.insertBefore(b, document.getElementById('card')); return 1; })()")
    reply = mcp.call("click_text", text="Main lagi")
    assert _out(mcp) == "REAL CLICK", (_out(mcp), reply.text)
    assert mcp.evaluate("String(window.scrollY)") == "0", "scrolled although a match was on screen"


def test_nothing_reachable_says_why_for_each_and_leaves_the_scroll_alone(mcp, base):
    _reset(mcp, base)
    mcp.evaluate("document.getElementById('real').remove(); 1")
    reply = mcp.call("click_text", text="Main lagi")
    assert reply.failed and "NOT clicked" in reply.text, reply.text
    assert "fixed box outside the screen" in reply.text and "transparent container" in reply.text, reply.text
    assert _out(mcp) == "idle"
    assert mcp.evaluate("String(window.scrollY)") == "0"


def test_the_first_match_inside_a_transparent_container_is_not_pressed(mcp, base):
    _reset(mcp, base)
    # Put the transparent box in view and first in the document: find returns it, it is on screen.
    mcp.evaluate("(() => { const c = document.getElementById('card'); c.remove();"
                 " const g = document.getElementById('ghostbox'); g.style.top = '40px'; return 1; })()")
    reply = mcp.call("click_text", text="Main lagi")
    assert _out(mcp) == "REAL CLICK", (_out(mcp), reply.text)
    assert "transparent container" in reply.text, reply.text


def test_a_scroll_that_found_nothing_is_undone(mcp, base):
    _reset(mcp, base)
    # Everything on screen is under a full-screen layer, and the one match below the fold is too:
    # the scan scrolls to it, finds it covered and must put the page back where it was.
    mcp.evaluate("(() => { document.getElementById('real').remove();"
                 " const o = document.createElement('div'); o.style.cssText = 'position:fixed;inset:0;z-index:99;background:#fff';"
                 " document.body.append(o);"
                 " const b = document.createElement('button'); b.textContent = 'Main lagi';"
                 " b.style.cssText = 'position:absolute;top:2600px;left:20px;z-index:1'; document.body.append(b);"
                 " window.scrollTo(0, 120); return 1; })()")
    reply = mcp.call("click_text", text="Main lagi")
    assert reply.failed and "NOT clicked" in reply.text, reply.text
    assert "covered by <div>" in reply.text, reply.text
    assert mcp.evaluate("String(window.scrollY)") == "120", "the page was left scrolled by a scan that clicked nothing"
