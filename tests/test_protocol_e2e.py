"""Every tool below failed or lied over real MCP against real Chrome, with fakes staying green.

Needs MCP_E2E=1. Local fixture only, an ephemeral profile, headless. One test per defect, so
reverting a fix fails exactly the test that names it.
"""
import functools
import http.server
import json
import os
import pathlib
import struct
import sys
import threading
import time
import zlib

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
PAGES = {
    "/page2.html": "<!doctype html><title>Page Two</title><h1>Second</h1><button id=b2>Btn2</button>",
    "/tall.html": "<!doctype html><title>Short</title><p>not scrollable</p>",
    "/slowimg.html": '<!doctype html><title>Slow</title><h1>x</h1><img src="/slow.png">',
    "/turnstile.html": ('<!doctype html><title>Just a moment...</title>'
                        '<div class="cf-turnstile" data-sitekey="x" id="ts" style="width:300px;height:65px"></div>'
                        '<input name="cf-turnstile-response" type="hidden" id="tok">'),
    "/loadalert.html": "<!doctype html><title>Boot</title><script>alert('boot')</script><p id=p>after</p>",
    "/movealert.html": ('<!doctype html><title>Move</title><button id="b" style="width:200px;height:60px" '
                        'onmousemove="if(!window.done){window.done=1;alert(\'move\')}">Hot</button>'),
    "/movecount.html": ('<!doctype html><title>Count</title><button id="b" style="width:200px;height:60px" '
                        'onmousemove="window.moves=(window.moves||0)+1;'
                        'if(!window.done){window.done=1;alert(\'move\')}" '
                        'onmousedown="window.downs=(window.downs||0)+1">Hot</button>'),
    "/moment.html": ('<!doctype html><title>Just a moment...</title>'
                     '<div class="cf-turnstile" data-sitekey="x" style="width:300px;height:65px"></div>'),
    "/widget.html": ('<!doctype html><title>Login</title>'
                     '<div class="cf-turnstile" data-sitekey="x" style="width:300px;height:65px"></div>'
                     '<input name="cf-turnstile-response" type="hidden">'),
    "/solved.html": ('<!doctype html><title>Welcome</title>'
                     '<div class="cf-turnstile" data-sitekey="x" style="width:300px;height:65px" '
                     'onclick="document.getElementById(\'tok\').value=\'SYNTHTOKEN\';this.remove()"></div>'
                     '<input name="cf-turnstile-response" type="hidden" id="tok">'),
    "/latewidget.html": ('<!doctype html><title>Login</title><p>form</p><script>setTimeout(() => {'
                         'document.body.insertAdjacentHTML("beforeend", \'<div class="cf-turnstile" data-sitekey="x" '
                         'style="width:300px;height:65px"></div><input name="cf-turnstile-response" type="hidden">\');'
                         '}, 300); /* turnstile.render comes later */</script>'),
    "/late.html": ('<!doctype html><title>Late</title><p id="out">0</p>'
                   '<button id="now" onclick="out.textContent=\'now\'">Now</button>'
                   '<button id="late" onclick="setTimeout(() => out.textContent=\'late\', 300)">Late</button>'
                   '<button id="dead">Dead</button>'
                   '<button id="spin" onclick="document.body.classList.toggle(\'spin\')">Spin</button>'
                   '<button id="focusring" onclick="document.getElementById(\'dead\').focus()">Focus</button>'
                   '<button id="busy" onclick="document.body.setAttribute(\'aria-busy\',\'true\')">Busy</button>'
                   '<button id="post" onclick="fetch(\'/body-policy\',{method:\'POST\',body:\'x\'})">Post</button>'),
    # Polls /hb on a timer, as heartbeats and GraphQL polling do (?m=POST|GET&ms=interval).
    "/poll.html": ('<!doctype html><title>Poll</title><p id="out">0</p><button id="dead">Dead</button>'
                   '<button id="save" onclick="fetch(\'/hb\',{method:\'POST\',body:\'save\'})">Save</button>'
                   '<button id="other" onclick="fetch(\'/body-policy\',{method:\'POST\',body:\'x\'})">Other</button>'
                   '<button id="get" onclick="fetch(\'/data.json\')">Get</button>'
                   '<script>const q = new URLSearchParams(location.search), m = q.get("m") || "POST";'
                   'setInterval(() => fetch("/hb", m === "GET" ? {} : {method: m, body: "beat"}),'
                   ' +(q.get("ms") || 100));'
                   'if (q.get("fill")) for (let i = 0; i < 260; i++) fetch("/hb?i=" + i);</script>'),
    "/watched.html": (
        '<!doctype html><title>Watched</title><script>window.__calls = [];'
        'const own = location.origin;'
        'const wrap = (proto, name) => { const orig = proto[name]; proto[name] = function() {'
        ' const stack = String(new Error().stack).split("\\n").slice(2);'
        ' if (!stack.some(line => line.includes(own))) window.__calls.push(name);'
        ' return orig.apply(this, arguments); }; };'
        'for (const name of ["querySelector", "querySelectorAll", "getElementsByTagName", "elementFromPoint"])'
        ' wrap(Document.prototype, name);'
        'for (const name of ["querySelector", "querySelectorAll", "getBoundingClientRect", "getAttribute"])'
        ' wrap(Element.prototype, name);'
        'wrap(Node.prototype, "contains"); wrap(Node.prototype, "getRootNode"); wrap(window, "getComputedStyle");'
        '</script><p id="out">0</p><button id="b" onclick="out.textContent = +out.textContent + 1">Press</button>'
        '<div style="position:relative;margin-top:30px"><button id="under">Under</button>'
        '<div id="cover" style="position:absolute;inset:-5px 0 -5px 0;width:200px"></div></div>'),
    "/labels.html": (
        '<!doctype html><title>Labels</title>'
        '<p><label for="email">Email</label> <input id="email" type="email"></p>'
        '<p><label>Phone <input id="phone" type="tel"></label></p>'
        '<p><span id="cap">Postal code</span> <input id="zip" aria-labelledby="cap"></p>'
        '<p><label>Colour <select id="colour"><option>Red</option><option>Blue</option></select></label></p>'
        '<p><input id="dark" type="checkbox" style="display:none"><label for="dark">Dark mode</label></p>'
        '<p><input id="bare"></p><p><label>Orphan text</label></p>'),
    "/frames.html": ('<!doctype html><title>Frames</title><h1 id=h>Frames</h1>'
                     + "<iframe></iframe>" * 6),
    "/idb.html": ("<!doctype html><title>IDB</title><script>const r=indexedDB.open('protodb',1);"
                  "r.onupgradeneeded=()=>r.result.createObjectStore('o');r.onsuccess=()=>r.result.close();</script>"),
}


def _png(size: int = 64) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)
    rows = b"".join(
        b"\0" + b"".join(bytes((x * 4 % 256, y * 4 % 256, 90)) for x in range(size))
        for y in range(size)
    )
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class _Fixture(http.server.SimpleHTTPRequestHandler):
    requests: list = []
    loads = 0

    def log_message(self, *_args):
        pass

    def _reply(self, code, body=b"", ctype="text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path == "/hb":
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            return self._reply(200, b"{}", "application/json")
        if self.path == "/body-policy":
            body = self.rfile.read(int(self.headers["Content-Length"]))
            return self._reply(200, body, "application/json")
        self.send_error(404)

    def do_GET(self):
        if self.path.split("?")[0] == "/hb":
            return self._reply(200, b"{}", "application/json")
        _Fixture.requests.append({"path": self.path, "cookie": self.headers.get("Cookie")})
        path = self.path.split("?")[0]
        if path in PAGES:
            return self._reply(200, PAGES[path].encode())
        if path == "/counter.html":
            time.sleep(0.3)
            _Fixture.loads += 1
            return self._reply(200, f"<!doctype html><title>Count</title><p id=n>{_Fixture.loads}</p>".encode())
        if path == "/hang":
            time.sleep(40)
            return self._reply(200, b"late")
        if path == "/late-commit":
            # Just past the test's 0.1 s commit bound: the 0.5 s probe after the bound must still see
            # the document commit. With 0.3 s, CI runners (macOS and Windows) ran out of probe time in
            # all three attempts of a run, while a local run took 0.33 s end to end.
            time.sleep(0.15)
            return self._reply(200, b"<!doctype html><title>Late commit</title><p>ready</p>")
        if path == "/img.png":
            return self._reply(200, _png(), "image/png")
        if path == "/slow.png":
            time.sleep(2.0)
            return self._reply(200, b"", "image/png")
        if path == "/data.json":
            return self._reply(200, b'{"a": 1}', "application/json")
        if path == "/gone":
            return self._reply(404, b"short")
        return super().do_GET()


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_Fixture, directory=str(FIXTURES)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


def launch(mcp, url, **kw):
    return mcp.call("browser_launch", _timeout=90, url=url, headless=True, persistent=False,
                    extra_args=SAFE_ARGS, **kw)


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = launch(client, f"{base}/protocol.html")
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


@pytest.fixture
def page(mcp, base):
    """A fresh copy of the main fixture, and a clean mouse state."""
    if not mcp.call("server_status").json()["browser_running"]:
        launch(mcp, f"{base}/protocol.html")
    reply = mcp.call("navigate", url=f"{base}/protocol.html")
    assert not reply.failed, reply.text
    return mcp


def events(mcp, *kinds):
    seen = json.loads(mcp.evaluate("JSON.stringify(window.__ev)"))
    mcp.evaluate("window.__ev=[];1")
    return [e for e in seen if not kinds or e["t"] in kinds]


# ── results the client refuses ─────────────────────────────────────────────

# Windows CI, every run: the first screenshot a server process takes does not answer within 60 s
# (150 s in a probe), whatever its output_mode or the tool taking it (screenshot, click_turnstile's
# template match), and every later one takes about 1.2 s. Not the cv2 import (0.7 s in a fresh
# process there). The tool's own fallbacks (15 s, 10 s, ...) should have ended it, so something
# blocks the event loop. This test runs first and records it; the tests after it run as usual.
@pytest.mark.xfail(sys.platform == "win32", strict=False, reason=(
    "Windows: the first screenshot of a server process does not answer (open, see above)"))
def test_the_first_screenshot_of_a_server_answers(page):
    reply = page.call("screenshot", output_mode="inline_image")
    assert "image" in reply.kinds and reply.seconds < 30, (reply.seconds, reply.text[:200])


def test_image_tools_return_what_the_output_schema_promises(page):
    for name, kw in (("screenshot", {}), ("screenshot_element", {"selector": "#img"}),
                     ("inspect_image", {"selector": "#img"})):
        try:
            reply = page.call(name, **kw)  # the SDK raises on a reply the schema rejects
        except Exception as exc:  # TimeoutError or McpError("Timed out ...")
            pytest.fail(f"{name} did not answer: {type(exc).__name__}: {exc}")
        assert "resource_link" in reply.kinds, f"{name}: {reply.kinds}"
        assert isinstance((reply.structured or {}).get("result"), str)


@pytest.mark.parametrize("kw", [{}, {"region": {"x": 0, "y": 0, "width": 40, "height": 40}}])
def test_a_screenshot_after_a_link_click_names_the_new_url(page, base, kw):
    """The tab's URL was refreshed by the sleep inside save_screenshot; from nodriver 0.50 nothing else
    does it, and a region capture already named the page the click had left."""
    assert not page.evaluate("document.body.insertAdjacentHTML('afterbegin', "
                             "'<a id=away href=/page2.html>away</a>'); 1").startswith("Error")
    clicked = page.call("click", selector="#away")
    assert "page2.html" in clicked.text, clicked.text
    reply = page.call("screenshot", **kw)
    named = reply.text[reply.text.index("page="):].split("resource:")[0]
    assert f"{base}/page2.html" in named, reply.text


@pytest.fixture(scope="module")
def private_client(base, tmp_path_factory):
    root = tmp_path_factory.mktemp("private-artifacts")
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(root)})
    try:
        reply = launch(client, f"{base}/protocol.html")
        assert not reply.failed, reply.text
        yield client, root
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_image_file_policy(private_client, base, tmp_path):
    page, root = private_client
    # Use only a temporary fixture and an image the server produced itself.
    note = tmp_path / "note.txt"
    note.write_text("fixture text")
    reply = page.call("inspect_image", url=note.as_uri())
    assert reply.failed and "managed image directory" in reply.text and "fixture text" not in reply.text
    page.evaluate(f"document.querySelector('#img').src = {json.dumps(note.as_uri())}")
    reply = page.call("inspect_image", selector="#img")
    assert reply.failed and "page-selected" in reply.text and "fixture text" not in reply.text
    reply = page.call("inspect_image", url=f"{base}/gone")
    assert reply.failed and "5 bytes" in reply.text and "404" in reply.text and "short" not in reply.text
    saved = page.call("inspect_image", url=f"{base}/img.png", filename="roundtrip.png", output="path")
    assert not saved.failed
    managed = root / "assets" / "roundtrip.png"
    try:
        accepted = page.call("inspect_image", url=managed.as_uri(), output="path")
        assert not accepted.failed and "64×64" in accepted.text
        page.evaluate(f"document.querySelector('#img').src = {json.dumps(managed.as_uri())}")
        assert "page-selected" in page.call("inspect_image", selector="#img").text
        if sys.platform != "win32":
            link = managed.with_name("outside.png")
            link.symlink_to(note)
            assert "managed image directory" in page.call("inspect_image", url=link.as_uri()).text
        local_page = tmp_path / "image.html"
        local_page.write_text('<img src="note.txt">')
        assert not page.call("navigate", url=local_page.as_uri()).failed
        assert "managed image directory" in page.call("inspect_image", url="note.txt").text
        assert "page-selected" in page.call("inspect_image").text
    finally:
        managed.unlink(missing_ok=True)


def test_inline_image_block_passes_the_client_too(page):
    import base64
    import re

    reply = page.call("screenshot", output_mode="inline_image")
    assert "image" in reply.kinds and "inline_bytes=" in reply.text
    image = next(content for content in reply._raw_content if content.type == "image")
    reported = int(re.search(r"inline_bytes=(\d[\d,]*)", reply.text).group(1).replace(",", ""))
    assert reported == len(base64.b64decode(image.data))
    # The inline image is delivered as an MCP image block, not duplicated in the text.
    assert "---base64---" not in reply.text


def test_base64_screenshot_reports_the_inline_budget(page):
    reply = page.call("screenshot", return_base64=True)
    assert not reply.failed, reply.text
    assert "inline_bytes=" in reply.text or "base64 omitted" in reply.text


def test_scrape_page_of_a_json_document(page, base):
    page.call("navigate", url=f"{base}/data.json")
    reply = page.call("scrape_page")
    assert json.loads(reply.text)["data"] == {"a": 1}
    assert reply.structured["data"] == {"a": 1}


# ── evaluate ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("expression,expected", [
    ("({a:1})", {"a": 1}), ("[1,2]", [1, 2]), ("true", True), ("false", False),
    ("null", None), ("1+1", 2),
])
def test_evaluate_returns_the_value_as_json(page, expression, expected):
    assert json.loads(page.evaluate(expression)) == expected


def test_evaluate_says_undefined_and_describes_what_json_cannot(page):
    assert page.evaluate("undefined") == "undefined"
    assert page.evaluate("NaN") == "NaN"
    assert page.evaluate("'plain text'") == "plain text"
    assert "Error" not in page.evaluate("(()=>{})")


def test_batch_and_workflow_get_the_same_values(page):
    assert "[\n  1,\n  2\n]" in page.call("batch_actions", actions=[{"type": "evaluate", "expression": "[1,2]"}]).text


# ── dialogs ────────────────────────────────────────────────────────────────

def test_a_click_that_opens_an_alert_returns_and_can_be_answered(page):
    reply = page.call("click", selector="#alertbtn", _timeout=30)
    assert reply.seconds < 15, reply.seconds
    assert "alert" in reply.text and "dialog_handle" in reply.text, reply.text
    assert not reply.failed, "the click landed, so this is not the boundary stopping it"
    answered = page.call("dialog_handle", action="accept", _timeout=15)
    assert "answered" in answered.text, answered.text
    assert page.evaluate("document.getElementById('dlg').textContent") == "alert-done"


@pytest.mark.parametrize("tool,kw", [
    ("click", {"selector": "#b"}),
    ("mouse_click_xy", {"x": 50, "y": 30}),
    ("mouse_click_xy", {"x": 50, "y": 30, "humanize": True}),
    ("click", {"selector": "#b", "humanize": True}),
    ("click_element_offset", {"selector": "#b"}),
    ("click_at_corner", {"selector": "#b"}),
    ("hover", {"selector": "#b"}),
    ("mouse_move", {"x": 50, "y": 30}),
    ("drag_and_drop", {"start_x": 50, "start_y": 30, "end_x": 60, "end_y": 40}),
    ("mouse_replay", {"path_json": '[{"t":0,"x":50,"y":30}]'}),
])
def test_a_dialog_opened_by_the_pointer_moving_is_reported(mcp, base, tool, kw):
    """The move comes before the press, so the dialog can open before the click is even sent.

    It failed now and then on the macOS and Windows runners, with "<tool> stopped" from the guard in
    _app: the previous tool's path went on after dialog_handle, into this test's page, and opened
    its alert before this tool moved the pointer at all.
    """
    mcp.call("navigate", url=f"{base}/movealert.html")
    reply = mcp.call(tool, _timeout=25, **kw)
    # Answered before any assertion: a dialog left open fails every test after this one.
    answered = mcp.call("dialog_handle", action="accept", _timeout=10)
    assert reply.seconds < 15, reply.seconds
    assert "dialog_handle" in reply.text, reply.text
    assert f"{tool} stopped" not in reply.text, "the tool should see this itself, not be cut off"
    assert "answered" in answered.text, answered.text
    assert mcp.evaluate("1+1", timeout_ms=5000) == "2"


@pytest.mark.parametrize("tool,kw", [
    ("click", {"selector": "#b", "humanize": True}),
    ("mouse_click_xy", {"x": 50, "y": 30, "humanize": True}),
    ("click_element_offset", {"selector": "#b"}),
    ("mouse_move", {"x": 50, "y": 30, "humanize": True}),
])
def test_a_path_cut_short_by_a_dialog_sends_nothing_after_the_tool_returns(mcp, base, tool, kw):
    """The move that opened the dialog was answered by dialog_handle, and the rest of the path,
    with the humanized click's press after it, then went out into whatever page was open."""
    mcp.call("navigate", url=f"{base}/movecount.html")
    reply = mcp.call(tool, _timeout=25, **kw)
    answered = mcp.call("dialog_handle", action="accept", _timeout=10)
    assert "answered" in answered.text, answered.text
    time.sleep(1.5)  # a humanized path takes well under a second
    seen = json.loads(mcp.evaluate(
        "JSON.stringify({moves: window.moves || 0, downs: window.downs || 0})"))
    assert "dialog_handle" in reply.text and f"{tool} stopped" not in reply.text, reply.text
    if tool != "mouse_move":
        assert "NOT clicked" in reply.text, reply.text
    assert seen == {"moves": 1, "downs": 0}, f"input reached the page after {tool} returned: {seen}"


def test_a_tool_called_while_a_dialog_is_open_says_so_at_once(page):
    page.call("click", selector="#alertbtn", _timeout=25)
    for name, kw in (("get_text", {}), ("browser_snapshot", {}), ("get_html", {"selector": "#title"}),
                     ("query_selector_all", {"selector": "h1"}), ("wait_for", {"selector": "#title"})):
        reply = page.call(name, _timeout=10, **kw)
        assert reply.seconds < 2 and reply.failed and "dialog_handle" in reply.text, (name, reply.text)
    assert page.call("server_status").json()["browser_running"] is True
    assert "answered" in page.call("dialog_handle", action="accept", _timeout=10).text
    assert page.call("get_text", selector="#title", _timeout=10).text == "Sweep Heading"


def test_a_dialog_raised_while_loading_stops_navigate(page, base):
    reply = page.call("navigate", url=f"{base}/loadalert.html", _timeout=25)
    assert reply.seconds < 10 and reply.failed and "alert" in reply.text and "dialog_handle" in reply.text, reply.text
    assert "answered" in page.call("dialog_handle", action="accept", _timeout=10).text
    assert page.evaluate("document.readyState", timeout_ms=5000) in ("interactive", "complete")


def test_a_dialog_armed_in_advance_is_not_interrupted(page):
    page.call("dialog_handle", action="accept", text="typed")
    reply = page.call("click", selector="#promptbtn", _timeout=25)
    assert not reply.failed, reply.text
    assert page.evaluate("document.getElementById('dlg').textContent") == "prompt:typed"


def test_browser_close_works_with_a_dialog_open(base):
    client = Client()
    try:
        launch(client, f"{base}/protocol.html")
        client.call("click", selector="#alertbtn", _timeout=25)
        assert client.call("browser_close", _timeout=30).text.startswith("Browser closed")
    finally:
        client.close()


def test_auto_handle_answers_a_dialog_already_open(page):
    page.call("click", selector="#alertbtn", _timeout=25)
    assert not page.call("dialog_auto_handle", action="accept", _timeout=10).failed
    assert page.evaluate("document.getElementById('dlg').textContent", timeout_ms=5000) == "alert-done"
    page.call("dialog_auto_handle", enabled=False)


def test_auto_handle_is_named_in_the_click_result(page):
    assert not page.call("dialog_auto_handle", action="dismiss", _timeout=10).failed
    reply = page.call("click", selector="#alertbtn", _timeout=25)
    assert not reply.failed and "auto-handled" in reply.text and "alert" in reply.text
    assert "dismiss" in reply.text and "hi" in reply.text
    assert "during this action" in reply.text and "before this action" not in reply.text, reply.text
    # One that opened by itself between two calls belongs to neither.
    page.evaluate("setTimeout(() => alert('late one'), 200)")
    time.sleep(0.8)
    late = page.call("click", selector="#dlg", _timeout=25).text
    page.call("dialog_auto_handle", enabled=False)
    assert "late one" in late and "before this action" in late, late


def test_an_alert_opened_by_select_option_in_a_new_tab_is_named_and_answered(page):
    """Nothing watched a tab_new tab for dialogs until a click did: 15 s of silence, then no way to answer."""
    page.call("tab_new", url="data:text/html,<select id=s onchange=\"alert('no sorting')\"><option>A<option>B</select>")
    try:
        reply = page.call("select_option", selector="#s", label="B", _timeout=25)
        assert "no sorting" in reply.text and "dialog_handle" in reply.text and reply.seconds < 5, reply
        assert not page.call("dialog_handle", action="accept", _timeout=10).failed
        assert page.evaluate("s.value") == "B"
    finally:
        page.call("tab_close")
        page.call("tab_select", index=0)


def test_a_key_that_opens_a_dialog_returns_too(page):
    page.evaluate("document.addEventListener('keydown',e=>{if(e.key==='q')alert('k')});1")
    reply = page.call("press_key", key="q", _timeout=30)
    assert reply.seconds < 15 and "dialog_handle" in reply.text, reply.text
    page.call("dialog_handle", action="dismiss", _timeout=15)


def test_evaluate_that_opens_a_dialog_names_it(page):
    reply = page.call("evaluate", expression="alert('e')", timeout_ms=1500, _timeout=20)
    assert reply.failed and "dialog_handle" in reply.text, reply.text
    page.call("dialog_handle", action="accept", _timeout=15)


def test_a_reply_after_a_timeout_leaves_the_connection_working(page):
    """nodriver 0.48 killed its CDP listener on the late reply, and every later call hung."""
    assert page.call("evaluate", expression="new Promise(r=>setTimeout(r,800,'late'))",
                     timeout_ms=100, _timeout=10).failed
    time.sleep(1.2)
    assert page.call("evaluate", expression="1+1", timeout_ms=5000, _timeout=12).text == "2"


def test_invalid_dialog_arguments_are_refused_before_a_dialog_can_stick(page):
    assert page.call("dialog_handle", action="bogus").failed
    assert page.call("dialog_auto_handle", action="bogus").failed
    assert page.call("dialog_auto_handle", types=["notatype"]).failed
    page.call("dialog_handle", action="accept")
    page.call("click", selector="#confirmbtn", _timeout=20)
    assert page.evaluate("document.getElementById('dlg').textContent") == "confirm:true"


@pytest.mark.parametrize("text", ["null", '{"a":1}', "[1]", "123"])
def test_prompt_text_arrives_as_sent(page, text):
    page.call("dialog_handle", action="accept", text=text)
    page.call("click", selector="#promptbtn", _timeout=20)
    assert page.evaluate("document.getElementById('dlg').textContent") == f"prompt:{text}"


def test_inject_init_script_runs_on_a_fresh_tab(base):
    """A fresh client: evaluate enables the Page domain, and that hid this for anyone who
    had already called it."""
    client = Client()
    try:
        launch(client, f"{base}/page2.html")
        assert not client.call("inject_init_script", script="window.__i=7").failed
        client.call("navigate", url=f"{base}/tall.html")
        assert client.evaluate("String(window.__i)") == "7"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


# ── click reports ──────────────────────────────────────────────────────────

def test_same_length_text_change_is_a_page_change(page):
    for reply in (page.call("click", selector="#inc"), page.call("click", selector="#swap"),
                  page.call("click_text", text="Increment"), page.call("click", selector="#inc", humanize=True)):
        assert "NO page change" not in reply.text, reply.text
    assert page.evaluate("document.getElementById('count').textContent") == "3"


def test_a_dead_button_still_reads_as_dead(page):
    assert "NO page change" in page.call("click", selector="#dead").text


def test_focus_falling_to_body_is_not_a_page_reaction(page):
    page.call("click", selector="#dead")  # a button now holds focus
    assert page.evaluate("document.activeElement.id") == "dead"
    reply = page.call("click", selector="#plain")
    assert page.evaluate("document.activeElement.tagName") == "BODY"
    assert "NO page change" in reply.text, reply.text


def test_focus_arriving_on_another_element_is_a_page_reaction(page):
    reply = page.call("click", selector="#focuser")
    assert page.evaluate("document.activeElement.id") == "email"
    assert "NO page change" not in reply.text, reply.text


def test_keys_without_text_do_not_stall_the_mouse(page):
    for key in ("Escape", "ArrowDown", "Home", "F1"):
        page.call("press_key", key=key, verify=False)
        reply = page.call("mouse_click_xy", x=5, y=5, _timeout=20)
        assert reply.seconds < 2, (key, reply.seconds)


def test_click_role_finds_implicit_roles_without_a_name(page):
    reply = page.call("click_role", role="button")
    assert not reply.failed, reply.text
    reply = page.call("click_role", role="textbox")
    assert not reply.failed, reply.text


def test_click_role_name_reaches_the_control_not_its_label(page):
    reply = page.call("click_role", role="textbox", name="Full Name")
    assert "target=<input#name>" in reply.text, reply.text


def test_click_text_exact_refuses_a_partial_match(page):
    assert page.call("click_text", text="Inc", exact=True, _timeout=30).failed
    assert page.evaluate("document.getElementById('count').textContent") == "0"
    assert not page.call("click_text", text="Increment", exact=True).failed


def test_click_and_wait_rejects_attribute_only_auto_changes_and_accepts_sync_post(page, base):
    page.call("navigate", url=f"{base}/late.html")
    for selector in ("#spin", "#focusring", "#busy"):
        reply = page.call("click_and_wait", selector=selector, timeout=0.8)
        assert reply.failed and '"no effect observed"' in reply.text, reply.text
    reply = page.call("click_and_wait", selector="#post", timeout=2)
    assert not reply.failed and "Fetch" in reply.text and "POST" in reply.text, reply.text


@pytest.mark.parametrize("query", ["m=POST&ms=5", "m=POST&ms=100", "m=POST&ms=1200", "m=GET&ms=100"])
def test_click_and_wait_auto_does_not_take_the_pages_own_polling_for_the_click(page, base, query):
    """A dead button on a page that polls: the heartbeat after the click was reported as the
    click's request. Every 5 ms puts one inside the few ms between arming and the click, which
    was taken as the click's; slower than the arming it is known only from resource timing."""
    page.call("navigate", url=f"{base}/poll.html?{query}")
    time.sleep(2.5)  # older than _YOUNG_PAGE_MS, so this tests the polled URL, not the page's age
    reply = page.call("click_and_wait", selector="#dead", timeout=2.5)
    assert reply.failed and '"not verified"' in reply.text, reply.text
    assert "/hb" in reply.text and "may or may not have acted" in reply.text, reply.text


def test_click_and_wait_auto_tells_a_polled_url_from_a_new_one(page, base):
    """A POST to the URL the page polls cannot be told from the poll; a POST to a new URL is the
    click's; a GET alone, with no DOM change, is not proof."""
    page.call("navigate", url=f"{base}/poll.html?m=POST&ms=1200")
    time.sleep(2.5)  # older than _YOUNG_PAGE_MS: the page's own requests are known
    same = page.call("click_and_wait", selector="#save", timeout=1)
    assert same.failed and '"not verified"' in same.text and "POST" in same.text and "/hb" in same.text, same.text
    other = page.call("click_and_wait", selector="#other", timeout=2)
    assert not other.failed and "/body-policy" in other.text and "POST" in other.text, other.text
    page.call("navigate", url=f"{base}/poll.html?m=POST&ms=600000")
    get = page.call("click_and_wait", selector="#get", timeout=1)
    assert get.failed and '"no effect observed"' in get.text and "/data.json" in get.text, get.text
    # 260 requests fill the resource timing buffer (250): the page's history is unknown, so even
    # a POST to a new URL cannot be told from the page's own.
    page.call("navigate", url=f"{base}/poll.html?m=POST&ms=600000&fill=1")
    time.sleep(2.5)
    deadline = time.monotonic() + 30          # the Windows CI machine needs longer than 2.5 s for 260 requests
    while int(page.evaluate("performance.getEntriesByType('resource').length")) < 250:
        assert time.monotonic() < deadline, "the page's 260 requests did not fill the buffer in 30 s"
        time.sleep(0.2)
    full = page.call("click_and_wait", selector="#other", timeout=1.5)
    assert full.failed and '"not verified"' in full.text and "buffer is full" in full.text, full.text


def test_click_and_wait_auto_right_after_load_does_not_take_the_first_poll_for_the_click(page, base):
    """navigate, then click at once: the page's first heartbeat came 42 ms after the click and,
    with no history to compare it with, was reported as the click's request (benchmark, 0.34.0)."""
    page.call("navigate", url=f"{base}/poll.html?m=POST&ms=100")
    reply = page.call("click_and_wait", selector="#dead", timeout=1.5)
    assert reply.failed and '"not verified"' in reply.text, reply.text
    assert "/hb" in reply.text and "the page loaded" in reply.text, reply.text


def test_click_and_wait_auto_returns_when_the_dom_changes(page, base):
    """A click whose only effect is a DOM change 300 ms later: auto waited the whole timeout
    for a request first (8 s for a spinner seen after 92 ms, benchmark 0.34.0)."""
    page.call("navigate", url=f"{base}/late.html")
    started = time.monotonic()
    reply = page.call("click_and_wait", selector="#late", timeout=8)
    took = time.monotonic() - started
    assert not reply.failed and '"what": "dom_change"' in reply.text and "late" in reply.text, reply.text
    assert took < 4, f"click_and_wait took {took:.1f} s for a change after 300 ms"


def test_click_and_wait_checks_the_target_it_was_given(page):
    assert page.call("click_and_wait", selector="#dead", expect_text="never", timeout=0.5).failed
    assert page.call("click_and_wait", selector="#dead", expect_selector="#never", timeout=0.5).failed
    assert not page.call("click_and_wait", selector="#delay", expect_selector="#late", timeout=4).failed


def test_click_and_wait_reports_invalid_valid_and_dom_change(page):
    invalid = page.call("click_and_wait", selector="#submit", timeout=0.6)
    assert invalid.failed and '"no effect observed"' in invalid.text, invalid.text
    assert "invalid_fields" in invalid.text and "email" in invalid.text, invalid.text
    page.call("fill", selector="#email", value="agent@example.test")
    valid = page.call("click_and_wait", selector="#submit", expect="dom_change", timeout=1.5)
    assert not valid.failed and '"what": "dom_change"' in valid.text, valid.text
    assert '"valid": true' in valid.text, valid.text


def test_describe_page_ready_conditions_distinguish_quiet_from_ready(page, base):
    page.call("navigate", url=f"{base}/late.html", wait_until="none")
    page.evaluate("setTimeout(() => { const d=document.createElement('p'); d.textContent='Late text here'; document.body.appendChild(d); }, 700); 1")
    quiet = page.call("describe_page", wait_stable=True, max_wait=0.8, stable_ms=200)
    assert not quiet.failed
    quiet_data = quiet.json()
    assert quiet_data["stability"] == "quiet"
    assert "readiness was not checked" in quiet_data["stability_note"]
    ready = page.call("describe_page", wait_stable=True, ready_text="Late text here",
                      max_wait=2.0, stable_ms=200)
    assert not ready.failed
    ready_data = ready.json()
    assert ready_data["readiness"]["met"] is True
    assert any("Late text here" in h["text"] for h in ready_data["headings"]) is False
    assert "Late text here" in page.call("get_text").text


def test_hover_refuses_a_covered_element_and_reaches_a_far_one(page):
    assert page.call("hover", selector="#blocked").failed
    reply = page.call("hover", selector="#farbtn")
    assert not reply.failed and float(page.evaluate("scrollY")) > 0, reply.text
    assert page.call("hover", selector="#disabledbtn").text.startswith("hovered")


def test_point_clicks_refuse_what_they_would_miss(page):
    for reply in (page.call("click_element_offset", selector="#blocked", humanize=False),
                  page.call("click_at_corner", selector="#blocked", offset=4),
                  page.call("click_element_offset", selector="#cornerbox", x_percent=150),
                  page.call("click_at_corner", selector="#cornerbox", offset=5000)):
        assert reply.failed, reply.text
    assert page.evaluate("String(window.blockedClicked)") == "undefined"


def test_point_clicks_land_and_report_the_outcome(page):
    reply = page.call("click_at_corner", selector="#cornerbox", corner="bottom-right", offset=8)
    seen = json.loads(page.evaluate("document.getElementById('cornerout').textContent"))
    assert abs(seen["x"] - 192) <= 2 and abs(seen["y"] - 92) <= 2 and seen["t"] is True
    assert "page changed" in reply.text
    assert "NO page change" in page.call("click_element_offset", selector="#dead", humanize=False).text


def test_raw_points_outside_the_viewport_are_refused(page):
    for reply in (page.call("mouse_click_xy", x=-5, y=99999), page.call("mouse_click_xy", x=-50, y=-50, humanize=True),
                  page.call("mouse_move", x=-50, y=-60)):
        assert reply.failed and "viewport" in reply.text, reply.text


def test_mouse_buttons_still_work_after_the_input_change(page):
    box = json.loads(page.evaluate("JSON.stringify(document.getElementById('inc').getBoundingClientRect())"))
    x, y = int(box["x"] + box["width"] / 2), int(box["y"] + box["height"] / 2)
    assert not page.call("mouse_click_xy", x=x, y=y).failed
    assert page.evaluate("document.getElementById('count').textContent") == "1"
    page.call("mouse_click_xy", x=x, y=y, button="right")
    assert page.evaluate("document.getElementById('count').textContent") == "1"
    assert page.call("mouse_click_xy", x=x, y=y, button="bogus").failed


# ── typing ─────────────────────────────────────────────────────────────────

def test_typing_sends_real_keys(page):
    page.call("click", selector="#name")
    events(page)
    page.call("type_text", text="Ab1!")
    assert page.evaluate("document.getElementById('name').value") == "Ab1!"
    downs = [e["key"] for e in events(page, "keydown") if e["key"] != "Shift"]
    assert downs == ["A", "b", "1", "!"]
    assert not [e for e in events(page) if not e["tr"]]


def test_humanize_type_and_fill_send_real_keys_too(page):
    page.call("click", selector="#name")
    events(page)
    page.call("humanize_type", text="xy", mean_delay=0.01)
    assert len(events(page, "keydown")) == 2
    page.call("fill", selector="#email", value="zz")
    assert len(events(page, "keydown")) >= 2


def test_fill_reports_fields_that_are_not_editable(page):
    page.evaluate("""(()=>{
        document.body.insertAdjacentHTML('beforeend',
          '<input id="readonly-fill" readonly value="FIXED-123">' +
          '<input id="disabled-fill" disabled value="LOCKED">' +
          '<div id="ce-false" contenteditable="false">STATIC</div>');
        return 1;
    })()""")
    for selector, name, held in (("#readonly-fill", "readonly", "FIXED-123"),
                                  ("#disabled-fill", "disabled", "LOCKED"),
                                  ("#ce-false", "contenteditable=false", "STATIC")):
        reply = page.call("fill", selector=selector, value="changed")
        assert reply.failed and name in reply.text and repr(held) in reply.text, reply.text
    assert page.evaluate("document.getElementById('readonly-fill').value") == "FIXED-123"
    assert page.evaluate("document.getElementById('disabled-fill').value") == "LOCKED"
    assert page.evaluate("document.getElementById('ce-false').textContent") == "STATIC"

def test_typing_keeps_non_ascii_and_newlines(page):
    page.call("click", selector="#ta")
    page.call("type_text", text="é中\nl2")
    assert json.loads(page.evaluate("JSON.stringify(document.getElementById('ta').value)")) == "é中\nl2"


def test_typing_refuses_what_would_be_lost(page):
    page.evaluate("document.activeElement && document.activeElement.blur();1")
    assert page.call("type_text", text="nofocus").failed
    assert page.call("humanize_type", text="q", mean_delay=0.001).failed
    page.call("click", selector="#name")
    assert page.call("type_text", text="a\nb").failed
    assert page.evaluate("document.getElementById('name').value") == ""


def test_press_key_selects_all(page):
    page.call("fill", selector="#name", value="abcdef")
    page.call("click", selector="#name")
    for key in ("Meta+a", "Control+a"):
        page.evaluate("document.getElementById('name').setSelectionRange(6,6);1")
        page.call("press_key", key=key if sys.platform == "darwin" else "Control+a", verify=False)
        assert page.evaluate("(()=>{const e=document.getElementById('name');return e.selectionStart+'-'+e.selectionEnd})()") == "0-6"


def test_paste_text_reports_what_landed(page):
    assert not page.call("paste_text", text="ce text", selector="#ce").failed
    assert page.evaluate("document.getElementById('ce').textContent") == "ce text"
    assert page.call("paste_text", text="x", selector="#dead").failed
    page.evaluate("document.getElementById('name').disabled=true;document.getElementById('email').readOnly=true;1")
    assert page.call("paste_text", text="x", selector="#name").failed
    assert page.call("paste_text", text="x", selector="#email").failed
    assert page.evaluate("document.getElementById('name').value") == ""


def test_upload_file_refuses_what_is_not_a_file(page, tmp_path):
    good = tmp_path / "up.txt"
    good.write_text("hello")
    assert page.call("upload_file", file_path=str(tmp_path / "none.txt"), selector="#file").failed
    assert page.call("upload_file", file_path=str(tmp_path), selector="#file").failed
    assert page.call("upload_file", file_path="~/definitely-not-there-mcp.txt", selector="#file").failed
    secret = tmp_path / ".env"
    secret.write_text("TOKEN=do-not-upload")
    refused = page.call("upload_file", file_path=str(secret), selector="#file")
    assert refused.failed and "upload_files anywhere" in refused.text, refused.text
    assert "do-not-upload" not in refused.text
    assert page.evaluate("document.getElementById('file').files.length") == "0"
    assert not page.call("upload_file", file_path=str(good), selector="#file").failed
    assert page.evaluate("document.getElementById('fileinfo').textContent") == "up.txt:5"


# ── text arguments that look like JSON ─────────────────────────────────────

def test_wait_for_looks_for_the_text_null(page):
    assert page.call("wait_for", text="null", timeout=0.3).failed
    assert page.call("wait_for", selector="null", timeout=0.3).failed


def test_select_option_value_null(page):
    assert not page.call("select_option", selector="#sel", value="null").failed
    assert page.evaluate("document.getElementById('sel').value") == "null"


def test_storage_key_that_looks_like_json(page):
    page.evaluate("localStorage.clear();localStorage.setItem('[1]','v1');localStorage.setItem('null','v2');1")
    assert page.call("localstorage_get", key="[1]").text == "v1"
    assert page.call("localstorage_get", key="null").text == "v2"


def test_cookie_import_raw_json(page):
    page.call("cookie_import", raw_text='[{"name":"rawc","value":"V7","domain":"localhost"}]')
    assert "rawc=V7" in page.evaluate("document.cookie")


# ── waiting ────────────────────────────────────────────────────────────────

def test_wait_for_navigation_measures_instead_of_sleeping(page, base):
    page.call("navigate", url=f"{base}/page2.html")
    start = time.monotonic()
    assert not page.call("wait_for_navigation", timeout=5).failed
    assert time.monotonic() - start < 2
    page.call("navigate", url=f"{base}/slowimg.html", wait_until="none")
    assert page.call("wait_for_navigation", timeout=0.2).failed
    time.sleep(2.2)


def test_wait_for_navigation_does_not_call_an_old_page_a_navigation(page, base):
    """It once answered "navigated to" 0.3 s after the call on a page that had not moved."""
    page.call("navigate", url=base + "/page2.html")
    # Past the 10 s in which a page counts as the navigation just made.
    time.sleep(10.2)
    still = page.call("wait_for_navigation", timeout=1)
    assert still.failed and "no navigation within 1s" in still.text, still.text
    page.call("evaluate", expression="setTimeout(() => history.pushState({}, '', '/page2.html?routed'), 700), 0")
    routed = page.call("wait_for_navigation", timeout=8)
    assert not routed.failed and "/page2.html?routed" in routed.text, routed.text
    page.call("evaluate", expression="setTimeout(() => { location.href = '/page2.html?later' }, 900), 0")
    later = page.call("wait_for_navigation", timeout=8)
    assert not later.failed and "/page2.html?later" in later.text, later.text


def test_navigate_waits_for_load_and_validates_wait_until(page, base):
    reply = page.call("navigate", url=f"{base}/slowimg.html")
    assert "ready_state complete" in reply.text, reply.text
    assert page.call("navigate", url=f"{base}/page2.html", wait_until="bogus").failed


def test_navigate_and_snapshot_passes_navigation_and_snapshot_options(page, base):
    reply = page.call(
        "navigate_and_snapshot", url=f"{base}/protocol.html", wait_until="none",
        auto_verify=False, timeout=10, mode="fast", max_elements=5,
        container_selector="#cards", role="link", name_contains="open",
        include_hidden=False, include_frames=False,
    )
    assert not reply.failed, reply.text
    assert "Interactive elements" in reply.text and "open" in reply.text


def test_workflow_can_discover_then_extract_in_one_call(page):
    reply = page.call("workflow_run", steps=[
        {"tool": "detect_content_pattern", "save_as": "pattern"},
        {"tool": "extract_structured", "args": {
            "container_selector": ".card",
            "fields": [{"name": "title", "selector": ".ct"}],
        }},
    ])
    assert not reply.failed, reply.text
    assert "Card A" in reply.text and "detect_content_pattern" in reply.text


def test_wait_for_text_means_visible_text(page):
    assert page.call("wait_for", text="uniqueword123", timeout=1).text.endswith("found")
    assert page.call("wait_for", text="hiddenonlytext", timeout=0.3).failed
    assert page.call("wait_for", text="SCRIPTMARKER", timeout=0.3).failed


def test_a_page_that_did_not_load_is_counted_as_failed(page):
    bad = "http://nonexistent.invalid/"
    assert page.call("navigate", url=bad).failed
    assert "1 failed" in page.call("batch_actions", actions=[{"type": "navigate", "url": bad}]).text
    assert page.call("workflow_run", steps=[{"tool": "navigate", "args": {"url": bad}}]).failed


def test_network_get_says_when_nothing_is_listening(base):
    client = Client()
    try:
        launch(client, f"{base}/page2.html")
        assert client.call("network_get").failed
        client.call("network_start")
        reply = client.call("network_get")
        assert not reply.failed
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


# ── launch options ─────────────────────────────────────────────────────────

def test_lang_reaches_the_page_and_the_server(base):
    client = Client()
    try:
        _Fixture.requests.clear()
        launch(client, f"{base}/page2.html", lang="id-ID")
        assert client.evaluate("navigator.language") == "id-ID"
        assert client.evaluate("navigator.userAgentData.brands.length") != "0"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_spawn_browser_lang_too(base):
    client = Client()
    try:
        client.call("spawn_browser", _timeout=90, instance_id="langy", url=f"{base}/page2.html", headless=True,
                    persistent=False, extra_args=SAFE_ARGS, lang="id-ID")
        client.call("switch_instance", instance_id="langy")
        assert client.evaluate("navigator.language") == "id-ID"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


@pytest.mark.parametrize("option", [{"profile_mode": "light"}, {"testing_mode": True}])
def test_image_blocking_covers_the_first_page(base, option):
    client = Client()
    try:
        launch(client, f"{base}/protocol.html", **option)
        assert client.evaluate("document.getElementById('img').naturalWidth") == "0"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


# ── storage and cookies ────────────────────────────────────────────────────

def test_storage_tools_report_a_refused_write(page):
    page.call("navigate", url="about:blank")
    for reply in (page.call("localstorage_set", key="a", value="1"), page.call("localstorage_set", clear=True),
                  page.call("localstorage_set", key="a", value="1", area="session"),
                  page.call("localstorage_set", area="session", clear=True),
                  page.call("sessionstorage_get")):
        assert reply.failed, reply.text


@pytest.mark.parametrize("tool", ["network_get", "intercept_log", "auth_capture", "wait_for_request", "export_har"])
def test_capture_omits_unparseable_json(private_client, base, tool):
    page, root = private_client
    assert not page.call("navigate", url=f"{base}/page2.html").failed
    assert not page.call("network_start").failed
    if tool == "intercept_log":
        assert not page.call("intercept_start", url_pattern="*body-policy*", action="observe").failed
    try:
        payload = '{"token":"fixture-marker",'
        request = "fetch('/body-policy', {method:'POST', body:" + json.dumps(payload) + "}).then(r => r.text())"
        if tool in ("auth_capture", "wait_for_request"):
            page.evaluate(f"setTimeout(() => {request}, 800); 1")
            args = {"filter_url_pattern" if tool == "auth_capture" else "url_pattern": "/body-policy"}
            reply = page.call(tool, timeout=5, **args)
        else:
            page.evaluate(f"{request}.then(() => 1)", await_promise=True)
            if tool == "network_get":
                reply = page.call(tool, include_body=True, filter_url="/body-policy")
                assert "hidden" in reply.json()[-1]["response_body"]
            elif tool == "export_har":
                reply = page.call(tool, filename="policy.har")
            else:
                reply = page.call(tool)
        assert not reply.failed, reply.text
        text = (root / "exports" / "policy.har").read_text() if tool == "export_har" else reply.text
        assert "could not be safely masked" in text and "fixture-marker" not in text
    finally:
        if tool == "intercept_log":
            page.call("intercept_stop")


def test_storage_redirect_never_restores_to_a_different_origin(private_client, base, tmp_path):
    page, root = private_client
    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", base + "/page2.html")
            self.end_headers()

        def log_message(self, *_):
            pass

    state = tmp_path / "origins.json"
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as source:
        thread = threading.Thread(target=source.serve_forever, daemon=True)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{source.server_port}"
            state.write_text(json.dumps({"origins": {origin: {"theme": "green"}}}))
            report = page.call("storage_state_load", file_path=str(state)).text
            assert "0 origins restored" in report and "1 origins" in report and "NOT applied" in report
            assert f"reached {base}" in report
            assert page.evaluate("location.origin") == base
            assert page.evaluate("localStorage.getItem('theme') === null") == "true"
            state.write_text(json.dumps({"origins": {base: {"theme": "green"}}}))
            assert "1 origins restored" in page.call("storage_state_load", file_path=str(state)).text
            assert page.evaluate("localStorage.getItem('theme')") == "green"
            filename = "origin-roundtrip.json"
            assert "NOT saved" not in page.call("storage_state_save", filename=filename).text
            backup = root / "storage-states" / filename
            try:
                assert json.loads(backup.read_text())["origins"][base]["theme"] == "green"
            finally:
                backup.unlink(missing_ok=True)
            page.evaluate("localStorage.removeItem('theme')")
        finally:
            source.shutdown()
            thread.join()


def test_invalid_css_is_an_error(page):
    for reply in (page.call("query_selector_all", selector="[[["),
                  page.call("extract_structured", container_selector="[[[", fields=[{"name": "t", "selector": ".ct"}]),
                  page.call("wait_for_change", selector="[[[", timeout=0.5),
                  page.call("assert_element_visible", selector="[[[", timeout=0.5)):
        assert reply.failed and "valid selector" in reply.text, reply.text


def test_cookie_delete_really_deletes_and_says_otherwise(page):
    gone = lambda name: f'"{name}"' not in page.call("cookie_list").text  # noqa: E731
    page.call("cookie_set", name="dotted", value="x", domain=".localhost")
    assert not gone("dotted")
    assert not page.call("cookie_delete", name="dotted", domain=".localhost").failed
    assert gone("dotted")
    page.call("cookie_set", name="nodomain", value="x", domain="localhost")
    assert not page.call("cookie_delete", name="nodomain").failed
    assert gone("nodomain")
    page.call("cookie_set", name="deep", value="x", domain="localhost", path="/sub")
    assert not page.call("cookie_delete", name="deep", domain="localhost").failed
    assert gone("deep")
    assert page.call("cookie_delete", name="neverthere").failed
    assert page.call("cookie_set", name="", value="x", domain="localhost").failed


def test_http_request_sends_browser_cookies_on_localhost(page, base):
    page.evaluate("document.cookie='hrc=HRV';1")
    _Fixture.requests.clear()
    reply = page.call("http_request", url=f"{base}/page2.html?hr=1")
    seen = [r for r in _Fixture.requests if "hr=1" in r["path"]][-1]
    assert "hrc=HRV" in (seen["cookie"] or ""), reply.text[:300]


def test_indexeddb_delete_of_nothing_says_so(page, base):
    page.call("navigate", url=f"{base}/idb.html")
    time.sleep(0.3)
    assert page.call("indexeddb_delete", database_name="nosuchdb").failed
    assert not page.call("indexeddb_delete", database_name="protodb").failed


# ── Cloudflare ─────────────────────────────────────────────────────────────

def test_click_turnstile_reports_a_challenge_not_passed(page, base):
    page.call("navigate", url=f"{base}/turnstile.html", auto_verify=False)
    reply = page.call("click_turnstile")
    assert "clicked Turnstile" in reply.text and "NOT passed" in reply.text and "token empty" in reply.text, reply.text
    assert "solve_turnstile_oscursor" in reply.text, reply.text


def test_click_turnstile_reports_a_filled_token(page, base):
    page.call("navigate", url=f"{base}/solved.html", auto_verify=False)
    reply = page.call("click_turnstile")
    assert "token filled (10 chars)" in reply.text and "SYNTHTOKEN" not in reply.text, reply.text


def test_nothing_is_clicked_on_a_page_without_a_widget(page, base):
    page.call("navigate", url=f"{base}/page2.html", auto_verify=False)
    assert page.call("click_turnstile", fallback_template=True).failed
    assert page.call("verify_cf").failed
    assert page.call("verify_cf", template_image="/nonexistent/template.png").failed


def test_auto_verify_says_the_challenge_is_still_there(page, base):
    reply = page.call("navigate", url=f"{base}/turnstile.html", _timeout=50)
    assert "challenge still present" in reply.text, reply.text[:300]


def test_a_plain_page_is_not_kept_waiting_for_a_challenge(page, base):
    """navigate slept 0.6 s on every page in case a challenge appeared, and Tab.get another 0.5 s
    when the URL did not change: 1.13 s to reopen a local page that loads in 60 ms."""
    page.call("navigate", url=f"{base}/page2.html")
    times = [page.call("navigate", url=f"{base}/page2.html").seconds for _ in range(3)]
    assert max(times) < 0.45, times


def test_a_challenge_arriving_after_load_is_still_seen(page, base):
    """The widget is inserted 300 ms after load. The page's own script names turnstile, which is
    what keeps the short wait for it."""
    reply = page.call("navigate", url=f"{base}/latewidget.html", _timeout=50)
    assert "challenge still present" in reply.text, reply.text[:300]


def test_reopening_the_same_url_reads_the_new_document(page, base):
    """Without the fixed wait, the load must still be the new one: the server answers after 0.3 s
    with a number that goes up on every request."""
    first = page.call("navigate", url=f"{base}/counter.html")
    before = int(page.evaluate("document.getElementById('n').textContent").strip('"'))
    second = page.call("navigate", url=f"{base}/counter.html")
    after = int(page.evaluate("document.getElementById('n').textContent").strip('"'))
    assert after == before + 1, (before, after)
    for reply in (first, second):
        assert '"status": 200' in reply.text and '"ready_state": "complete"' in reply.text, reply.text
    assert second.seconds >= 0.3, second.seconds

def test_navigation_commit_timeout_reports_observation_and_leaves_tab_usable(page, base):
    reply = page.call("navigate", url=f"{base}/hang", _timeout=40)
    assert reply.failed, reply.text
    assert "did not answer within 30s" in reply.text
    assert "observed URL" in reply.text and "ready_state" in reply.text
    assert "earlier navigation was stopped" in reply.text, reply.text
    assert '"loading_stopped": true' in reply.text and '"tab_may_still_be_loading": false' in reply.text, reply.text
    recovered = page.call("navigate", url=f"{base}/page2.html", _timeout=20)
    assert not recovered.failed, recovered.text
    assert '"status": 200' in recovered.text and '"status_source": "cdp:Network.responseReceived"' in recovered.text, recovered.text


# Open on Windows runners (lockfree and e2e, 12 Dec 2026, in about half the runs): after the first
# page's commit timeout, the next navigate in that tab did not commit within its own 10 s bound,
# URL unmeasured. macOS and Ubuntu pass every run. Not reproduced off CI.
@pytest.mark.xfail(sys.platform == "win32", strict=False, reason=(
    "Windows runners: after a first-page commit timeout the next navigate (server._commit_navigation) "
    "sometimes does not commit within 10 s (open, see above)"))
@pytest.mark.parametrize("path", ["fresh", "reuse", "spawn", pytest.param("reattach", marks=
                         pytest.mark.skipif(os.name != "posix", reason="keep_alive is POSIX only"))])
def test_first_page_timeout_keeps_the_browser_usable(base, path, tmp_path):
    env = {"BROWSER_NAV_TIMEOUT": "1", "TOOL_ACTION_TIMEOUT": "15",
           "MCP_STEALTH_DATA_DIR": str(tmp_path / "data"), "MCP_STEALTH_KEEP_ALIVE_DIR": str(tmp_path / "keep")}
    client = Client(env=env)
    try:
        if path == "reuse":
            # This case needs a running browser. On windows-latest an ordinary page can take
            # longer than the 1 s bound set for the hang below; the browser still runs then.
            first = launch(client, f"{base}/protocol.html")
            assert not first.failed or ("Browser is running" in first.text
                                        and client.call("server_status").json()["browser_running"]), first.text
        url = f"{base}/hang?{path}"
        args = dict(url=url, headless=True, persistent=False, extra_args=SAFE_ARGS)
        if path == "reattach":
            args["persistent"] = True
            kept = client.call("browser_launch", **{**args, "url": "about:blank"}, keep_alive=True)
            assert not kept.failed, kept.text
            client.close()
            client = Client(env=env)
        if path == "spawn":
            reply = client.call("spawn_browser", instance_id="slow", **args, _timeout=15)
            assert "'slow'" in reply.text, reply.text
            assert not client.call("switch_instance", instance_id="slow").failed
        else:
            reply = client.call("browser_launch", **args, _timeout=15)
            if path == "reattach":
                assert "reattached" in reply.text.lower(), reply.text
        assert reply.failed and "running" in reply.text.lower(), reply.text
        assert "did not answer within 1s" in reply.text
        assert "earlier navigation was stopped" in reply.text
        assert '"loading_stopped": true' in reply.text
        assert '"tab_may_still_be_loading": false' in reply.text
        next_step = "switch_instance" if path == "spawn" else "navigate again"
        assert next_step in reply.text
        assert client.call("server_status").json()["browser_running"]
        # Usable means an ordinary page loads; it gets its own bound, not the 1 s meant for the hang.
        again = client.call("navigate", url=f"{base}/page2.html", timeout=10, _timeout=15)
        assert not again.failed and client.evaluate("document.title") == "Page Two", again.text
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


@pytest.mark.xfail(sys.platform == "win32", strict=False, reason=(
    "Windows runners: the 0.5 s probe after the commit bound (server._commit_navigation) timed out in "
    "all three attempts of a run even with the page answering at 0.15 s; macOS and Ubuntu pass"))
def test_navigation_timeout_that_loaded_is_success(base):
    client = Client(env={"BROWSER_NAV_TIMEOUT": "0.1"})
    try:
        # A busy runner can spend longer than the 0.5 s post-timeout probe before answering
        # about:blank. Once the browser is running, retry that transient observation until the
        # condition under test is measurable; a different launch failure stays immediate.
        blank = launch(client, "about:blank", auto_verify=False)
        for _attempt in range(3):
            if not (blank.failed and "observed URL '(unmeasured)'" in blank.text
                    and client.call("server_status").json()["browser_running"]):
                break
            blank = launch(client, "about:blank", auto_verify=False)
        assert not blank.failed, blank.text
        assert '"final_url": "about:blank"' in blank.text, blank.text
        # The same holds for the page itself: on windows-latest the 0.5 s probe after the bound
        # timed out in 2 of 3 runs, so the late answer could not be proved and the result said so
        # (honest, but not the case under test). Retry only that unmeasured outcome.
        for _attempt in range(3):
            reply = client.call("navigate", url=f"{base}/late-commit", auto_verify=False, _timeout=15)
            if not (reply.failed and "postcondition probe timed out" in reply.text):
                break
        assert not reply.failed, reply.text
        assert "status 200" in reply.text and "ready_state complete" in reply.text, reply.text
        assert "answer arrived after 0.1s bound" in reply.text, reply.text
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_tab_new_timeout_owns_and_selects_the_new_tab(base):
    client = Client(env={"BROWSER_NAV_TIMEOUT": "1"})
    try:
        assert not launch(client, "about:blank").failed
        opened = client.call("tab_new", url=f"{base}/hang?new", _timeout=15)
        assert opened.failed and "now active" in opened.text, opened.text
        assert client.call("server_status").json()["browser_running"]
        again = client.call("navigate", url=f"{base}/page2.html", _timeout=15)
        assert not again.failed, again.text
        tabs = client.call("tab_list").text
        assert "Active tab: 1" in tabs and "about:blank" in tabs, tabs
        assert client.evaluate("document.title") == "Page Two"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


@pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") == "true", reason=(
    "a 350 ms timing budget measured on a developer machine; a shared runner took 0.375 s once"))
def test_a_click_that_changed_the_page_is_reported_at_once(page, base):
    """Every click waited a fixed 350 ms before looking: 530 ms for a button that had already
    changed the page by the time the click was acknowledged."""
    page.call("navigate", url=f"{base}/late.html")
    times = []
    for _ in range(3):
        reply = page.call("click", selector="#now")
        assert "page changed" in reply.text, reply.text
        times.append(reply.seconds)
        page.evaluate("out.textContent = '0'; 1")
    assert max(times) < 0.35, times


def test_a_handler_that_reacts_late_is_not_reported_dead(page, base):
    """The page changes 300 ms after the click. Stopping early on a change must not shorten the
    wait for a page that has not changed yet."""
    page.call("navigate", url=f"{base}/late.html")
    for _ in range(3):
        reply = page.call("click", selector="#late")
        assert "page changed" in reply.text and "NO page change" not in reply.text, reply.text
        page.evaluate("out.textContent = '0'; 1")
        time.sleep(0.1)


def test_a_dead_button_still_gets_the_whole_wait(page, base):
    page.call("navigate", url=f"{base}/late.html")
    reply = page.call("click", selector="#dead")
    assert "NO page change detected within 450ms" in reply.text, reply.text
    assert reply.seconds >= 0.45, reply.seconds


def test_a_click_calls_nothing_the_page_can_replace(page, base):
    """The hit test and the before and after fingerprints ran in the page's own world: 18 calls
    to getBoundingClientRect, elementFromPoint, getComputedStyle and the like for one click,
    each of which a page can replace and so watch. The challenge look on every navigation
    handed a replaced querySelector the Turnstile selectors."""
    def calls():
        return json.loads(page.evaluate("JSON.stringify(window.__calls)"))

    assert not page.call("navigate", url=f"{base}/watched.html").failed
    assert calls() == [], "navigate"
    reply = page.call("click", selector="#b")
    assert "page changed" in reply.text and calls() == [], (reply.text, calls())
    reply = page.call("click_text", text="Press")
    assert "page changed" in reply.text and calls() == [], (reply.text, calls())
    assert not page.call("hover", selector="#b").failed and calls() == [], calls()
    reply = page.call("click", selector="#under")
    assert reply.failed and "obscured by <div#cover>" in reply.text and calls() == [], (reply.text, calls())
    assert page.evaluate("out.textContent").strip('"') == "2"


def _row(snapshot, needle):
    rows = [line for line in snapshot.splitlines() if needle in line]
    assert len(rows) == 1, (needle, rows)
    return rows[0]


def test_a_field_is_named_by_its_label_on_its_own_row(page, base):
    """An input with a <label for> read as a bare [input], its label on a row of its own: 75 of
    the 158 rows of a form, and nothing on the field's row to find it by."""
    page.call("navigate", url=f"{base}/labels.html")
    text = page.call("browser_snapshot", diff_from_last=False).text
    assert 'type=email label="Email"' in _row(text, "type=email"), text
    assert 'label="Phone"' in _row(text, "type=tel"), text          # a label around the field
    assert 'label="Postal code"' in text, text                      # aria-labelledby
    colour = _row(text, "[select]")
    assert 'label="Colour"' in colour, text                         # not "Colour Red Blue"
    for folded in ('[label] "Email"', '[label] "Phone', '[label] "Colour'):
        assert folded not in text, (folded, text)
    assert "3 label row(s)" in text, text


def test_a_label_without_a_listed_field_keeps_its_row(page, base):
    """The checkbox is display:none, as styled ones are: its label is the thing to click."""
    page.call("navigate", url=f"{base}/labels.html")
    text = page.call("browser_snapshot", diff_from_last=False).text
    assert '[label] type=checkbox "Dark mode"' in text and '[label] "Orphan text"' in text, text


def test_a_named_field_is_found_and_filled_by_that_name(page, base):
    page.call("navigate", url=f"{base}/labels.html")
    text = page.call("browser_snapshot", diff_from_last=False, name_contains="postal").text
    row = _row(text, 'label="Postal code"')
    ref = row.split("ref=")[1].split()[0]
    assert not page.call("fill", ref=ref, value="12345").failed
    assert page.evaluate("document.getElementById('zip').value").strip('"') == "12345"


def test_full_mode_keeps_the_label_rows(page, base):
    page.call("navigate", url=f"{base}/labels.html")
    text = page.call("browser_snapshot", diff_from_last=False, mode="full").text
    assert '[label] "Email"' in text and 'type=email label="Email"' in text, text


def _tab_count(mcp):
    return sum(1 for line in mcp.call("tab_list").text.splitlines() if line[1:2] == "[")


@pytest.mark.parametrize("new_window, where", [(True, "in its own window"), (False, "as a tab"),
                                               (None, "as a tab")])
def test_tab_new_headless_opens_where_it_was_asked(page, base, new_window, where):
    """Headless can open a window too; new_window=True used to have no way to ask for one."""
    count = _tab_count(page)
    kw = {} if new_window is None else {"new_window": new_window}
    try:
        reply = page.call("tab_new", url=f"{base}/page2.html", **kw)
        assert not reply.failed and f"] {where}:" in reply.text, reply.text
        assert _tab_count(page) == count + 1
        assert page.evaluate("document.title").strip('"') == "Page Two"
        assert page.evaluate("document.visibilityState").strip('"') == "visible"
    finally:
        page.call("tab_close")
        page.call("tab_select", index=0)
    assert _tab_count(page) == count


def test_an_empty_token_means_the_challenge_is_not_over(page, base):
    """The title reads normally here, so only the empty token says the widget is unsolved."""
    reply = page.call("navigate", url=f"{base}/widget.html", _timeout=50)
    assert "challenge still present" in reply.text, reply.text[:300]


def test_the_interstitial_title_means_the_challenge_is_not_over(page, base):
    """No token input and no text in the body: only the title gives this page away."""
    reply = page.call("navigate", url=f"{base}/moment.html", _timeout=50)
    assert "challenge still present" in reply.text, reply.text[:300]


def test_detect_and_bypass_does_not_claim_a_bypass_of_nothing(page):
    reply = page.call("detect_and_bypass").json()
    assert reply["bypassed"] is False and reply["needed"] is False


# ── the rest ───────────────────────────────────────────────────────────────

def test_session_warmup_of_an_unreachable_host(page):
    assert page.call("session_warmup", target_url="http://nonexistent.invalid/x", dwell_seconds=0.1).failed
    assert page.call("session_warmup", target_url="notaurl", dwell_seconds=0.1).failed


def test_browser_paths_do_not_sit_out_the_challenge_wait(page, base):
    reply = page.call("scrape_markdown", url=f"{base}/page2.html", use_browser=True)
    data = reply.json()
    assert data["elapsed_ms"] < 10000 and data["active_tab_navigated"] is True
    assert page.call("smart_fetch", url=f"{base}/gone").json()["path"] == "http"


def test_scroll_reports_what_moved(page, base):
    assert page.call("scroll", direction="sideways").failed
    moved = page.call("scroll", direction="down", amount=300, humanize=False)
    assert "scrollY 0→" in moved.text, moved.text
    page.call("navigate", url=f"{base}/tall.html")
    assert "did not move" in page.call("scroll", direction="down", amount=300, humanize=False).text


def test_scroll_to_refuses_and_settles(page):
    assert "block must be" in page.call("scroll_to", selector="#farbtn", block="bogus").text
    assert "not rendered" in page.call("scroll_to", selector="#hiddenbtn").text
    assert not page.call("scroll_to", selector="#farbtn", block="start").failed
    first = page.evaluate("document.getElementById('farbtn').getBoundingClientRect().top")
    time.sleep(0.5)
    assert page.evaluate("document.getElementById('farbtn').getBoundingClientRect().top") == first


def test_get_html_honours_outer(page):
    assert page.call("get_html", selector="#title").text == "Sweep Heading"
    assert page.call("get_html", selector="#title", outer=True).text.startswith("<h1")


def test_nonsense_arguments_are_refused(page):
    assert page.call("set_viewport_size", width=-5, height=0).failed
    assert page.call("mouse_drift", duration_seconds=-1, segments=-3).failed
    assert page.call("mouse_replay", path_json='[{"x":1}]').failed
    assert page.call("mouse_replay", path_json='[{"x":1,"y":1}]', speed=0).failed
    assert page.call("emulate_cpu", rate=0.1).failed
    assert page.call("smart_fill", fields={}).failed
    assert page.call("fill_form", fields=[{"selector": "#name"}]).failed
    assert page.call("frame_evaluate", frame_url_pattern="nomatch", expression="1").failed
    assert page.call("extract_table", selector="#none").failed
    assert page.call("extract_table", selector="#para").failed
    assert page.call("fingerprint_rotate").failed
    assert page.call("fingerprint_rotate", timezone="Not/AZone").failed


def test_a_refused_timezone_is_not_called_applied(page):
    """Chrome rejects a bad id only the first time. Once one override is set it accepts the
    call and keeps the old zone, so only reading it back shows nothing changed."""
    assert not page.call("fingerprint_rotate", timezone="Asia/Tokyo").failed
    reply = page.call("fingerprint_rotate", timezone="Not/AZone")
    assert reply.failed and "was not applied" in reply.text, reply.text
    assert not page.call("fingerprint_rotate", timezone="Asia/Jakarta").failed


def test_storage_state_load_of_a_list(page, tmp_path):
    state = tmp_path / "s.json"
    state.write_text("[1]")
    reply = page.call("storage_state_load", file_path=str(state))
    assert reply.failed and "not a storage state" in reply.text, reply.text


def test_emulated_phone_has_touch_points_and_desktop_resets_them(page, base):
    page.call("emulate_device", preset="iphone-15")
    page.call("reload")
    assert page.evaluate("navigator.maxTouchPoints") != "0"
    page.call("emulate_device", preset="desktop")
    page.call("reload")
    assert page.evaluate("navigator.maxTouchPoints") == "0"


# ── the idle reaper ────────────────────────────────────────────────────────

def test_an_instance_in_use_is_not_closed_by_its_idle_timeout(base):
    """tab_new, tab_select and switch_instance never counted as use, and a call running longer
    than the timeout did not either. On Windows CI an instance spawned with
    idle_timeout_seconds=2 was closed during tab_new, and tab_select then read the empty list
    and answered "tab 0 out of range". Left alone it still goes, and a call says why."""
    client = Client(env={"BROWSER_IDLE_REAPER_INTERVAL": "1"})
    try:
        spawned = client.call("spawn_browser", _timeout=90, instance_id="busy", headless=True,
                              persistent=False, extra_args=SAFE_ARGS, url=f"{base}/protocol.html",
                              idle_timeout_seconds=2)
        assert not spawned.failed, spawned.text
        assert not client.call("switch_instance", instance_id="busy").failed
        until = time.time() + 6
        while time.time() < until:
            for reply in (client.call("tab_new", url=f"{base}/page2.html"),
                          client.call("tab_select", index=0)):
                assert not reply.failed, reply.text
            time.sleep(0.5)
        held = client.call("evaluate", expression="new Promise(r => setTimeout(() => r(7), 4000))",
                           timeout_ms=10000, _timeout=30)
        assert not held.failed and "7" in held.text, held.text
        assert not client.call("tab_select", index=0).failed, "closed during the long call"
        assert not client.call("switch_instance", instance_id="main").failed  # main never ran
        deadline = time.time() + 30
        while time.time() < deadline and '"busy"' in client.call("list_instances").text:
            time.sleep(0.5)
        assert '"busy"' not in client.call("list_instances").text
        back = client.call("switch_instance", instance_id="busy")
        assert "idle_timeout_seconds=2" in back.text, back.text
        reply = client.call("tab_select", index=0)
        assert reply.failed and "idle_timeout_seconds=2" in reply.text, reply.text
        assert "out of range" not in reply.text, reply.text
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_navigate_reads_the_new_page_after_a_cross_site_navigation(page, base):
    """A cross-site navigation moves the tab to a new renderer, which numbers its contexts
    again. The isolated world kept for the tab then named another context of the new process,
    here an about:blank iframe, so navigate said final_url about:blank for a page that had
    loaded (8 of 8 runs from CNBC to a Kompas article, whose ad slots are such iframes)."""
    other = base.replace("localhost", "127.0.0.1")
    for _ in range(3):
        assert not page.call("navigate", url=f"{base}/page2.html").failed
        assert page.evaluate("document.title") == "Page Two"
        reply = page.call("navigate", url=f"{other}/frames.html")
        assert not reply.failed, reply.text
        assert reply.text.startswith(f"Navigated: {other}/frames.html "), reply.text
        assert page.evaluate("location.href") == f"{other}/frames.html"
