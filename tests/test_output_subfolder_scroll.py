"""Managed output names with a subfolder, and scroll that has nowhere to go.

The helper tests are fast. The E2E ones run on real Chrome, headless, a throwaway profile, local pages
(MCP_E2E=1).
"""
import asyncio
import http.server
import os
import stat
import sys
import threading
import time

import pytest

from mcp_stealth_chrome.helpers import confined_output_path

E2E = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits and symlinks")


def test_subfolder_is_made_inside_the_root_only(tmp_path):
    root = tmp_path / "shots"
    root.mkdir()
    path = confined_output_path(root, "a/b/x.png", make_parents=True)
    assert path == root.resolve() / "a" / "b" / "x.png" and path.parent.is_dir()
    # without the flag nothing is created
    confined_output_path(root, "c/y.png")
    assert not (root / "c").exists()


@POSIX
def test_subfolder_is_mode_700(tmp_path):
    root = tmp_path / "shots"
    root.mkdir()
    confined_output_path(root, "a/b/x.png", make_parents=True)
    assert stat.S_IMODE((root / "a").stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "a" / "b").stat().st_mode) == 0o700


def test_dotdot_and_absolute_names_still_escape_nothing(tmp_path):
    root = tmp_path / "shots"
    root.mkdir()
    for bad in ("../x.png", "a/../../x.png", str(tmp_path / "abs.png"), "..", "a/.."):
        with pytest.raises(ValueError):
            confined_output_path(root, bad, make_parents=True)
    assert [p.name for p in tmp_path.iterdir()] == ["shots"]


@POSIX
def test_a_symlinked_subfolder_is_refused_even_when_it_points_back_inside(tmp_path):
    root = tmp_path / "shots"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "evil").symlink_to(outside)
    with pytest.raises(ValueError):
        confined_output_path(root, "evil/x.png", make_parents=True)
    (root / "real").mkdir()
    (root / "alias").symlink_to(root / "real")
    with pytest.raises(ValueError, match="link"):
        confined_output_path(root, "alias/x.png", make_parents=True)
    assert list(outside.iterdir()) == []


def test_a_file_where_a_folder_is_needed_is_refused(tmp_path):
    root = tmp_path / "shots"
    root.mkdir()
    (root / "f").write_text("x")
    with pytest.raises(ValueError, match="not a folder"):
        confined_output_path(root, "f/x.png", make_parents=True)


SCROLLY = """<!doctype html><body style="margin:0"><div style="height:3000px;background:#ddd">tall</div></body>"""
SHORT = "<!doctype html><body>short</body>"
# A feed: 200 ms after the window comes within 150 px of the bottom, 1000 px more is appended (5 times).
FEED = """<!doctype html><body style="margin:0"><div id=f style="height:1400px;background:#ddd"></div><script>
let loads = 0, busy = false;
function near() { return scrollY + innerHeight > document.documentElement.scrollHeight - 150; }
addEventListener('scroll', () => { if (near() && !busy && loads < 5) { busy = true;
  setTimeout(() => { f.style.height = (f.offsetHeight + 1000) + 'px'; loads++; busy = false; }, 200); } });
</script></body>"""
# A chat: a scroller under the viewport centre at its top; a wheel up there prepends 20 older items
# 200 ms later. The window itself cannot scroll, and no scroll event fires at the top.
CHAT = """<!doctype html><body style="margin:0;overflow:hidden"><div id=c style="position:absolute;left:0;top:0;
right:0;bottom:0;overflow:auto"></div><script>
window.loaded = 0;
function add(n) { for (let i = 0; i < n; i++) { const d = document.createElement('div');
  d.style.cssText = 'height:50px'; d.textContent = 'msg'; c.insertBefore(d, c.firstChild); } }
add(40); c.scrollTop = 0;
c.addEventListener('wheel', e => { if (e.deltaY < 0 && c.scrollTop === 0 && window.loaded < 3) {
  window.loaded++; setTimeout(() => add(20), 200); } });
</script></body>"""


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        body = self.server.pages.get(self.path.split("?")[0])
        if body is None:
            self.send_error(404)
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    srv.pages = {"/tall": SCROLLY, "/short": SHORT, "/feed": FEED, "/chat": CHAT}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture(scope="module")
def loop():
    lp = asyncio.new_event_loop()
    asyncio.set_event_loop(lp)
    yield lp
    lp.run_until_complete(asyncio.sleep(0.3))
    for t in [t for t in asyncio.all_tasks(lp) if not t.done()]:
        t.cancel()
    lp.close()


def run(lp, name, *args, **kwargs):
    from mcp_stealth_chrome.server import mcp
    return lp.run_until_complete(mcp._tool_manager._tools[name].fn(*args, **kwargs))


@pytest.fixture(scope="module")
def shots(tmp_path_factory):
    from mcp_stealth_chrome import image_output
    from mcp_stealth_chrome.tools import page as tools_page
    folder = tmp_path_factory.mktemp("shots")
    mp = pytest.MonkeyPatch()
    mp.setattr(tools_page, "SCREENSHOT_DIR", folder)
    mp.setattr(image_output, "SCREENSHOT_DIR", folder)
    yield folder
    mp.undo()


@pytest.fixture(scope="module")
def browser(loop, shots):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


def open_(loop, server, path):
    out = run(loop, "navigate", f"http://localhost:{server.server_port}{path}", auto_verify=False, focus=False)
    assert out.startswith("Navigated"), out


@E2E
def test_screenshot_into_a_subfolder_writes_it_and_a_symlink_cannot_leave(loop, browser, server, shots, tmp_path):
    open_(loop, server, "/tall")
    out = run(loop, "screenshot", filename="sub/deep/x.png")
    assert not out.startswith("Error") and (shots / "sub" / "deep" / "x.png").stat().st_size > 0, out
    outside = tmp_path / "outside"
    outside.mkdir()
    (shots / "evil").symlink_to(outside)
    bad = run(loop, "screenshot", filename="evil/x.png")
    assert bad.startswith("Error"), bad
    assert list(outside.iterdir()) == []
    assert run(loop, "screenshot", filename="../x.png").startswith("Error")


@E2E
def test_scroll_up_at_the_top_stops_after_the_settle_window_not_after_all_chunks(loop, browser, server):
    open_(loop, server, "/tall")
    run(loop, "evaluate", "window.wheels = 0; addEventListener('wheel', () => window.wheels++, true)")
    t = time.monotonic()
    out = run(loop, "scroll", direction="up", amount=3000)
    took = time.monotonic() - t
    assert "did not move" in out and "stopped early" in out, out
    assert took < 1.5, took  # 13.4 s when it sent all 3000 px in chunks
    assert 1 <= int(run(loop, "evaluate", "window.wheels")) < 15  # the wheel was sent, a few events


@E2E
def test_scroll_down_on_a_page_with_nothing_to_scroll(loop, browser, server):
    open_(loop, server, "/short")
    t = time.monotonic()
    out = run(loop, "scroll", direction="down", amount=2000)
    assert "did not move" in out and time.monotonic() - t < 1.5, out


@E2E
def test_scroll_still_moves_and_reports_the_end(loop, browser, server):
    open_(loop, server, "/tall")
    out = run(loop, "scroll", direction="down", amount=300, humanize=False)
    assert "scrollY 0→300" in out, out
    out = run(loop, "scroll", direction="down", amount=200)
    assert "scrollY 300→500" in out, out
    t = time.monotonic()
    out = run(loop, "scroll", direction="down", amount=9000, humanize=False)
    y = int(run(loop, "evaluate", "window.scrollY"))
    assert y == 3000 - int(run(loop, "evaluate", "innerHeight")), (y, out)
    again = run(loop, "scroll", direction="down", amount=500)
    assert "did not move" in again, again
    up = run(loop, "scroll", direction="up", amount=100)
    assert "scrolled up" in up, up


@E2E
def test_scroll_goes_on_into_a_feed_that_loads_near_the_bottom(loop, browser, server):
    open_(loop, server, "/feed")
    inner = int(run(loop, "evaluate", "innerHeight"))
    room = 1400 - inner
    out = run(loop, "scroll", direction="down", amount=3000)
    y = int(run(loop, "evaluate", "window.scrollY"))
    assert y > room + 500, (y, room, out)  # it scrolled past the original end, into loaded content
    assert "grew" in out, out


@E2E
def test_scroll_up_at_the_top_of_a_chat_lets_the_wheel_load_older_messages(loop, browser, server):
    open_(loop, server, "/chat")
    t = time.monotonic()
    out = run(loop, "scroll", direction="up", amount=300)
    assert run(loop, "evaluate", "window.loaded") == "1" or int(run(loop, "evaluate", "window.loaded")) >= 1, out
    assert "grew" in out or "changed under the wheel" in out, out
    assert int(run(loop, "evaluate", "c.children.length")) >= 60
    assert time.monotonic() - t < 3
