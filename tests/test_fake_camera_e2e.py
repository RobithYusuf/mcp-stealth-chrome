"""The fake camera without a relaunch, and a grant for one origin (neal.fun finding #37).

Real Chrome, headless, local pages. The fake device switch is on in every launch, so no
getUserMedia call here can reach a real camera. Needs MCP_E2E=1 for the browser tests.
"""
from __future__ import annotations

import http.server
import json
import os
import threading

import pytest

from _protocol import Client, SAFE_ARGS

from mcp_stealth_chrome import server

needs_chrome = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# Opens the camera, reads one pixel of a frame, closes it: [width, height, r, g, b, label].
FRAME = """(async()=>{const s=await navigator.mediaDevices.getUserMedia({video:true});
const v=document.createElement('video');v.srcObject=s;v.muted=true;await v.play();
await new Promise(r=>setTimeout(r,700));const c=document.createElement('canvas');
c.width=v.videoWidth;c.height=v.videoHeight;const x=c.getContext('2d');x.drawImage(v,0,0);
const d=x.getImageData(5,5,1,1).data;const l=s.getVideoTracks()[0].label;
s.getTracks().forEach(t=>t.stop());return JSON.stringify([c.width,c.height,d[0],d[1],d[2],l])})()"""


def write_y4m(path, rgb, width=64, height=48, frames=30):
    r, g, b = rgb
    y = int(0.299 * r + 0.587 * g + 0.114 * b)
    u = int(128 - 0.169 * r - 0.331 * g + 0.5 * b)
    v = int(128 + 0.5 * r - 0.419 * g - 0.081 * b)
    with open(path, "wb") as f:
        f.write(f"YUV4MPEG2 W{width} H{height} F10:1 Ip A1:1 C420jpeg\n".encode())
        for _ in range(frames):
            f.write(b"FRAME\n" + bytes([y]) * (width * height) + bytes([u]) * (width * height // 4)
                    + bytes([v]) * (width * height // 4))


def replace_y4m(path, rgb, **kw):
    """Write a sibling and rename it over the file: a reader never sees a half-written one."""
    tmp = str(path) + ".new"
    write_y4m(tmp, rgb, **kw)
    os.replace(tmp, path)


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b"<!doctype html><title>cam</title><p>local</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def served():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port
    srv.shutdown()


@pytest.fixture
def cam(tmp_path, served):
    y4m = tmp_path / "cam.y4m"
    write_y4m(y4m, (255, 0, 0))
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path / "data")})
    launched = client.call(
        "browser_launch", url=f"http://127.0.0.1:{served}/", headless=True, persistent=False,
        auto_verify=False,
        extra_args=SAFE_ARGS + ["--use-fake-device-for-media-stream", f"--use-file-for-fake-video-capture={y4m}"])
    assert not launched.failed, launched.text
    yield client, y4m, served
    client.call("close_all_instances", _timeout=40)
    client.close()


def frame(client):
    out = client.call("evaluate", expression=FRAME, await_promise=True)
    return out.text if out.failed else json.loads(json.loads(out.text) if out.text.startswith('"') else out.text)


def dominant(px):
    r, g, b = px[2:5]
    return "red" if r > 200 and g < 60 and b < 60 else "blue" if b > 200 and r < 60 and g < 60 else \
        "green" if g > 200 and r < 60 and b < 60 else f"other{px[2:5]}"


@needs_chrome
def test_one_origin_gets_the_frames_and_another_does_not(cam):
    client, y4m, port = cam
    assert "NotAllowedError" in frame(client)  # not granted yet: no prompt, no frames
    out = client.call("set_permission", name="camera", state="granted")
    assert not out.failed and "the page now reads granted" in out.text, out.text
    px = frame(client)
    assert dominant(px) == "red" and px[:2] == [64, 48] and px[5] == str(y4m)
    client.call("navigate", url=f"http://localhost:{port}/")  # another origin, same server
    assert "NotAllowedError" in frame(client)


@needs_chrome
def test_replacing_the_file_changes_the_next_call_without_a_relaunch(cam):
    client, y4m, _ = cam
    assert not client.call("set_permission", name="camera", state="granted").failed
    assert dominant(frame(client)) == "red"
    replace_y4m(y4m, (0, 0, 255), width=128, height=96)
    px = frame(client)
    assert dominant(px) == "blue" and px[:2] == [128, 96]
    replace_y4m(y4m, (0, 255, 0))
    assert dominant(frame(client)) == "green"


def test_browser_launch_says_what_the_three_switches_do():
    doc = server.browser_launch.__doc__ or ""
    for needle in ("--use-fake-device-for-media-stream", "--use-file-for-fake-video-capture",
                   "--use-fake-ui-for-media-stream", "EVERY page", "set_permission"):
        assert needle in doc, needle
    # The details sit with set_permission (browse profile), not in browser_launch (core).
    from mcp_stealth_chrome.tools import permissions
    detail = permissions.set_permission.__doc__ or ""
    for needle in ("--use-fake-device-for-media-stream", "--use-file-for-fake-video-capture",
                   "--use-fake-ui-for-media-stream", "EVERY page", "os.replace"):
        assert needle in detail, needle


def test_the_fake_camera_switches_pass_the_launch_guard():
    args = ["--use-fake-device-for-media-stream", "--use-file-for-fake-video-capture=/tmp/x.y4m",
            "--use-fake-ui-for-media-stream"]
    assert server._dangerous_switch_refusal(args) == ""
