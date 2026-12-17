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


SCROLLY = """<!doctype html><body style="margin:0"><div style="height:3000px;background:#ddd">tall</div>
<div id=box style="position:fixed;left:0;top:0;width:100px;height:100px;overflow:auto;display:none">
<div style="height:900px"></div></div></body>"""
SHORT = "<!doctype html><body>short</body>"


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
    srv.pages = {"/tall": SCROLLY, "/short": SHORT}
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
def test_scroll_up_at_the_top_answers_at_once_without_wheel_events(loop, browser, server):
    open_(loop, server, "/tall")
    run(loop, "evaluate", "window.wheels = 0; addEventListener('wheel', () => window.wheels++, true)")
    t = time.monotonic()
    out = run(loop, "scroll", direction="up", amount=3000)
    took = time.monotonic() - t
    assert "did not move" in out and "no wheel event was sent" in out, out
    assert took < 2, took
    assert run(loop, "evaluate", "window.wheels") == "0"


@E2E
def test_scroll_down_on_a_page_with_nothing_to_scroll(loop, browser, server):
    open_(loop, server, "/short")
    t = time.monotonic()
    out = run(loop, "scroll", direction="down", amount=2000)
    assert "did not move" in out and time.monotonic() - t < 2, out


@E2E
def test_scroll_still_moves_and_is_clamped_to_the_room(loop, browser, server):
    open_(loop, server, "/tall")
    out = run(loop, "scroll", direction="down", amount=300, humanize=False)
    assert "scrollY 0→300" in out, out
    out = run(loop, "scroll", direction="down", amount=200)
    assert "scrollY 300→500" in out, out
    # more than the room: moves to the end and does not wait out the chunks beyond it
    t = time.monotonic()
    out = run(loop, "scroll", direction="down", amount=9000, humanize=False)
    y = int(run(loop, "evaluate", "window.scrollY"))
    assert y == 3000 - int(run(loop, "evaluate", "innerHeight")), (y, out)
    assert time.monotonic() - t < 3
    again = run(loop, "scroll", direction="down", amount=500)
    assert "did not move" in again and "bottom" in again, again
    up = run(loop, "scroll", direction="up", amount=100)
    assert "scrolled up" in up, up
