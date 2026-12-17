"""set_permission on real Chrome, over a real MCP client, headless, local pages only.

Fake camera (--use-fake-device-for-media-stream) so a grant never reaches a real device.
Needs MCP_E2E=1.
"""
from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time

import pytest

from _protocol import Client, SAFE_ARGS, run_mark

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FAKE = ["--use-fake-device-for-media-stream"]
GUM = ("navigator.mediaDevices.getUserMedia({video: true}).then("
       "s => { s.getTracks().forEach(t => t.stop()); return 'resolved'; }, e => 'rejected ' + e.name)")
QUERY = "navigator.permissions.query({name: %r}).then(r => r.state)"


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b"<!doctype html><title>perm</title><p>local</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def served():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def mcp(tmp_path, served):
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path / "data")})
    launched = client.call("browser_launch", url=f"{served}/", headless=True, persistent=False,
                           extra_args=SAFE_ARGS + FAKE, auto_verify=False)
    assert not launched.failed, launched.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _page(client, expression):
    return client.call("evaluate", expression=expression, await_promise=True).text.strip().strip('"')


def test_denied_then_prompt_for_camera(mcp):
    out = mcp.call("set_permission", name="camera", state="denied")
    assert not out.failed, out.text
    assert "the page now reads denied" in out.text and "session only" in out.text
    assert _page(mcp, QUERY % "camera") == "denied"
    assert _page(mcp, GUM) == "rejected NotAllowedError"
    out = mcp.call("set_permission", name="camera", state="prompt")
    assert "the page now reads prompt" in out.text
    assert _page(mcp, QUERY % "camera") == "prompt"


@pytest.mark.parametrize("name", ["microphone", "geolocation", "notifications", "clipboard-read"])
def test_other_names_follow_the_state(mcp, name):
    for state in ("denied", "prompt"):
        out = mcp.call("set_permission", name=name, state=state)
        assert not out.failed, out.text
        assert f"the page now reads {state}" in out.text, out.text
        assert _page(mcp, QUERY % name) == state


def test_granted_camera_resolves_with_the_fake_device_and_warns(mcp):
    out = mcp.call("set_permission", name="camera", state="granted")
    assert not out.failed, out.text
    assert "the page now reads granted" in out.text
    assert "real camera unless Chrome was started with --use-fake-device-for-media-stream" in out.text
    assert _page(mcp, GUM) == "resolved"


def test_wrong_name_and_state_are_refused_naming_the_valid_ones(mcp):
    out = mcp.call("set_permission", name="telepathy", state="denied")
    assert out.failed and "camera" in out.text and "geolocation" in out.text and "Nothing was set" in out.text
    out = mcp.call("set_permission", name="camera", state="maybe")
    assert out.failed and "denied, granted, prompt" in out.text and "Nothing was set" in out.text
    out = mcp.call("set_permission", name="camera", state="denied", origin="not an origin")
    assert out.failed and "scheme://host" in out.text


def test_other_origin_is_set_but_the_page_is_not_checked(mcp):
    out = mcp.call("set_permission", name="notifications", state="denied", origin="http://localhost:9")
    assert not out.failed, out.text
    assert "was not checked" in out.text and "http://localhost:9" in out.text
    assert _page(mcp, QUERY % "notifications") == "prompt"  # this origin was not touched


def test_blank_tab_has_no_origin_and_nothing_is_set(mcp, served):
    mcp.call("navigate", url="about:blank")
    out = mcp.call("set_permission", name="camera", state="denied")
    assert out.failed and "pass origin" in out.text and "Nothing was set" in out.text


def test_all_origins_reach_the_tab(mcp):
    out = mcp.call("set_permission", name="geolocation", state="denied", origin="*")
    assert not out.failed, out.text
    assert "every origin" in out.text and "the page now reads denied" in out.text


def test_setting_does_not_persist_in_the_profile_after_close(served):
    """Measured, not assumed: set on a directory this test owns, close, relaunch the same directory."""
    profile = tempfile.mkdtemp(prefix="perm-profile-")
    client = Client(env={"MCP_STEALTH_DATA_DIR": tempfile.mkdtemp(prefix="perm-data-")})
    try:
        args = SAFE_ARGS + FAKE
        first = client.call("browser_launch", url=f"{served}/", headless=True, user_data_dir=profile,
                            extra_args=args, auto_verify=False)
        assert not first.failed, first.text
        assert not client.call("set_permission", name="camera", state="denied").failed
        assert not client.call("set_permission", name="microphone", state="granted").failed
        assert _page(client, QUERY % "camera") == "denied"
        client.call("browser_close", _timeout=40)
        second = client.call("browser_launch", url=f"{served}/", headless=True, user_data_dir=profile,
                             extra_args=args, auto_verify=False)
        assert not second.failed, second.text
        assert _page(client, QUERY % "camera") == "prompt"
        assert _page(client, QUERY % "microphone") == "prompt"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()
        shutil.rmtree(profile, ignore_errors=True)


def test_attached_browser_refuses_all_origins_and_grants(served, tmp_path):
    """A Chrome this server did not start (attach_to_chrome) is the person's: only one-origin denials."""
    from mcp_stealth_chrome.state import find_chrome_binary
    binary = find_chrome_binary()
    if not binary:
        pytest.skip("no Chrome binary found")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    profile = tmp_path / "attached-profile"
    proc = subprocess.Popen(
        [binary, f"--remote-debugging-port={port}", f"--user-data-dir={profile}", "--headless=new",
         "--no-first-run", "--use-mock-keychain", *FAKE, *run_mark(), f"{served}/"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path / "data")})
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.3)
        attached = client.call("attach_to_chrome", port=port)
        assert not attached.failed, attached.text
        for kwargs in ({"name": "geolocation", "state": "denied", "origin": "*"},
                       {"name": "camera", "state": "granted"},
                       {"name": "camera", "state": "prompt"}):
            out = client.call("set_permission", **kwargs)
            assert out.failed and "this browser is the person's" in out.text, (kwargs, out.text)
            assert "Nothing was set" in out.text
        assert _page(client, QUERY % "camera") == "prompt"
        denied = client.call("set_permission", name="camera", state="denied")
        assert not denied.failed and "the page now reads denied" in denied.text
        assert "all their tabs of that origin" in denied.text
        back = client.call("set_permission", name="camera", state="prompt")  # what this server set
        assert not back.failed and "the page now reads prompt" in back.text
    finally:
        client.call("detach", _timeout=30)
        client.close()
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
