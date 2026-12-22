"""Real Chrome download lifecycle tests against a loopback-only fixture."""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import threading
import time

import pytest

from _protocol import Client, SAFE_ARGS

pytestmark = pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="needs a real Chrome")

PAYLOAD = b"attachment payload for download tests\n"
BIG = b"x" * 32_768


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, body: bytes, *, attachment: str | None = None, slow: bool = False):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        if attachment is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        if slow:
            for i in range(0, len(body), 1024):
                self.wfile.write(body[i:i + 1024])
                self.wfile.flush()
                time.sleep(0.03)
        else:
            self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            body = (b"<a id='attachment' href='/attachment'>attachment</a>"
                    b"<a id='same1' href='/same1'>same one</a>"
                    b"<a id='same2' href='/same2'>same two</a>"
                    b"<a id='unsafe' href='/unsafe'>unsafe</a>"
                    b"<a id='none' href='/none'>nothing</a>"
                    b"<a id='slow' href='/slow'>slow</a>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/attachment":
            self._send(PAYLOAD, attachment="payload.txt")
        elif path in ("/same1", "/same2"):
            self._send(PAYLOAD + path.encode(), attachment="same.txt")
        elif path == "/unsafe":
            self._send(PAYLOAD, attachment="../nested\\unsafe.txt")
        elif path == "/slow":
            self._send(BIG, attachment="too-big.bin", slow=True)
        elif path == "/none":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "12")
            self.end_headers()
            self.wfile.write(b"not a download")
        else:
            self.send_error(404)


@pytest.fixture(scope="module")
def served():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def mcp(tmp_path, served):
    # Never use Browser.setDownloadBehavior default in tests: it writes to the person's
    # real ~/Downloads. The server's headless manager always uses allowAndName under this root.
    data = tmp_path / "data"
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(data)})
    launched = client.call("browser_launch", url=f"{served}/", headless=True,
                           persistent=False, extra_args=SAFE_ARGS, auto_verify=False)
    assert not launched.failed, launched.text
    yield client, data
    client.call("close_all_instances", _timeout=40)
    client.close()


def _click(mcp, selector: str, **kwargs):
    out = mcp.call("click_and_wait", selector=selector, **kwargs)
    return out


def _assert_managed_path(path: str, data):
    p = os.path.abspath(path)
    root = os.path.abspath(data / "downloads")
    assert os.path.commonpath([p, root]) == root
    assert os.path.exists(p)
    assert not os.path.islink(p)
    assert os.stat(p).st_mode & 0o777 == 0o600


def test_attachment_path_bytes_sha256_and_expect_download(mcp):
    client, data = mcp
    out = _click(client, "#attachment", expect="download", timeout=5)
    assert not out.failed, out.text
    result = out.json()["observed"]["evidence"]
    _assert_managed_path(result["path"], data)
    assert result["filename"] == "payload.txt"
    assert result["bytes"] == len(PAYLOAD)
    assert result["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
    assert result["state"] == "completed"


def test_link_that_downloads_nothing_times_out_honestly(mcp):
    client, _ = mcp
    out = _click(client, "#none", expect="download", timeout=0.4)
    assert out.failed
    assert '"no effect observed"' in out.text, out.text
    assert "no download started" in out.text, out.text
    listed = client.call("download_list").json()
    assert listed == []


def test_completed_download_reports_terminal_state(mcp):
    client, _ = mcp
    out = _click(client, "#attachment", expect="download", timeout=5)
    assert not out.failed, out.text
    result = out.json()["observed"]["evidence"]
    assert result["state"] == "completed"


def test_canceled_download_reports_terminal_state_and_reason(tmp_path, served):
    data = tmp_path / "data"
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(data), "MCP_STEALTH_DOWNLOAD_MAX_BYTES": "64"})
    try:
        launched = client.call("browser_launch", url=f"{served}/", headless=True,
                               persistent=False, extra_args=SAFE_ARGS, auto_verify=False)
        assert not launched.failed, launched.text
        out = _click(client, "#slow", expect="download", timeout=5)
        assert not out.failed, out.text
        result = out.json()["observed"]["evidence"]
        assert result["state"] == "canceled"
        assert "size cap" in result["reason"]
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_size_cap_cancels_slow_download(tmp_path, served):
    data = tmp_path / "data"
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(data), "MCP_STEALTH_DOWNLOAD_MAX_BYTES": "64"})
    try:
        launched = client.call("browser_launch", url=f"{served}/", headless=True,
                               persistent=False, extra_args=SAFE_ARGS, auto_verify=False)
        assert not launched.failed, launched.text
        out = _click(client, "#slow", expect="download", timeout=5)
        assert not out.failed, out.text
        result = out.json()["observed"]["evidence"]
        assert result["state"] == "canceled"
        assert "size cap" in result["reason"]
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_same_name_downloads_do_not_overwrite(mcp):
    client, data = mcp
    first = _click(client, "#same1", expect="download", timeout=5).json()["observed"]["evidence"]
    second = _click(client, "#same2", expect="download", timeout=5).json()["observed"]["evidence"]
    assert first["path"] != second["path"]
    assert open(first["path"], "rb").read() == PAYLOAD + b"/same1"
    assert open(second["path"], "rb").read() == PAYLOAD + b"/same2"
    assert len(list((data / "downloads").rglob("same*.txt"))) == 2


def test_filename_path_parts_stay_confined(mcp):
    client, data = mcp
    result = _click(client, "#unsafe", expect="download", timeout=5).json()["observed"]["evidence"]
    _assert_managed_path(result["path"], data)
    assert ".." not in result["filename"]
    assert "/" not in result["filename"] and "\\" not in result["filename"]


def test_headed_tracking_does_not_claim_confinement(tmp_path):
    # No headed Chrome is started here: the user's display is reserved for their browser.
    from mcp_stealth_chrome import downloads
    own = str(tmp_path / "Chrome Downloads" / "file.txt")
    result = downloads._public({"guid": "g", "filename": "file.txt", "path": own,
                                "bytes": 1, "sha256": "x", "state": "completed",
                                "url": "http://127.0.0.1/file", "total": 1, "mime": None})
    assert result["path"] == own
    assert "confined" not in json.dumps(result)


@pytest.mark.parametrize("tool", ["tab_new", "navigate"])
def test_opening_an_address_that_downloads_names_the_file(mcp, served, tool):
    """tab_new said "the page did not load" while the file was saved."""
    client, data = mcp
    out = client.call(tool, url=f"{served}/attachment")
    assert not out.failed and "is a download, 'payload.txt'" in out.text and "did not load" not in out.text, out.text
    deadline = time.monotonic() + 5
    while not (listed := client.call("download_list").json()) or listed[0]["state"] != "completed":
        assert time.monotonic() < deadline, listed
        time.sleep(0.1)
    assert len(listed) == 1
    _assert_managed_path(listed[0]["path"], data)
