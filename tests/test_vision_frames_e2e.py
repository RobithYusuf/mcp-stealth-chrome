"""vision_ocr(frames=N) over a real MCP client, on real Chrome, against a stub provider on 127.0.0.1.

The stub answers from a script, keyed by the frame number the tool writes in each prompt, so the test
knows which read belongs to which frame. It also records what it was sent (how many calls, whether the
frames differ from each other). No real provider is called and no key is used: the client's environment
carries a placeholder the stub never checks. Pages are local; headless; persistent=False. Needs MCP_E2E=1.
"""
import base64
import hashlib
import http.server
import json
import os
import re
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

LETTERS = """<!doctype html><body style="margin:0;background:#fff"><canvas id=c width=500 height=200></canvas><script>
const x = c.getContext('2d'); const S = 'TEXT_HERE';
function f(t) { x.fillStyle = '#fff'; x.fillRect(0, 0, 500, 200); x.fillStyle = '#000';
  x.font = 'bold 80px sans-serif'; x.textBaseline = 'middle';
  for (let i = 0; i < S.length; i++) { MOTION }
  requestAnimationFrame(f); }
requestAnimationFrame(f);</script></body>"""
WOBBLE = LETTERS.replace("TEXT_HERE", "WVUGYQ").replace(
    "MOTION", "x.save(); x.translate(30 + i * 70, 100 + 22 * Math.sin(t / 90 + i)); x.rotate(0.3 * Math.sin(t / 70 + i)); x.fillText(S[i], 0, 0); x.restore();")
SPIN = LETTERS.replace("TEXT_HERE", "IFVA6N").replace(
    "MOTION", "x.save(); x.translate(30 + i * 70, 100); x.scale(Math.max(0.25, Math.abs(Math.cos(t / 400 + i * 0.5))), 1); x.fillText(S[i], 0, 0); x.restore();")
STILL = """<!doctype html><body style="margin:0;background:#fff"><div style="font:bold 80px sans-serif;padding:40px">STILL42</div></body>"""
BLANK = """<!doctype html><body style="margin:0;background:#202020"></body>"""

TALL = """<!doctype html><body style="margin:0;background:#fff;height:4000px"><div id=box
style="position:absolute;top:1500px;left:50px;width:200px;height:100px;background:rgb(255,0,0)"></div></body>"""


class Stub(http.server.ThreadingHTTPServer):
    daemon_threads = True


class Handler(http.server.BaseHTTPRequestHandler):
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

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(n))
        parts = req["messages"][0]["content"]
        prompt = next(p["text"] for p in parts if p["type"] == "text")
        url = next(p["image_url"]["url"] for p in parts if p["type"] == "image_url")
        raw = base64.b64decode(url.split(",", 1)[1])
        m = re.search(r"frame (\d+) of (\d+)", prompt)
        index = int(m.group(1)) if m else 1
        with self.server.lock:
            self.server.calls.append({"frame": index, "prompt": prompt, "sha": hashlib.sha1(raw).hexdigest(),
                                      "png": raw, "path": self.path})
        script = self.server.script
        answer = script.get(index, script.get("any", ""))
        if isinstance(answer, tuple):  # ("sleep", seconds, answer): a provider that answers slowly
            time.sleep(answer[1])
            answer = answer[2]
        if answer is None:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"scripted failure"}')
            return
        data = json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def stub():
    srv = Stub(("127.0.0.1", 0), Handler)
    srv.pages = {"/wobble": WOBBLE, "/spin": SPIN, "/still": STILL, "/blank": BLANK, "/tall": TALL}
    srv.calls, srv.script, srv.lock = [], {}, threading.Lock()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(stub):
    client = Client(env={"OPENAI_API_KEY": "placeholder-for-the-local-stub", "OPENAI_MODEL": "stub",
                         "OPENAI_BASE_URL": f"http://127.0.0.1:{stub.server_port}/v1"})
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def look(mcp, stub, path, script, **args):
    reply = mcp.call("navigate", url=f"http://127.0.0.1:{stub.server_port}{path}")
    assert not reply.failed, reply.text
    stub.calls.clear()
    stub.script = script
    return mcp.call("vision_ocr", _timeout=90, **args)


def test_a_wobbling_string_is_read_from_five_frames_and_voted(mcp, stub):
    script = {1: "wwugyq", 2: "WVUGYQ", 3: "WVUGYQ", 4: "WVUGYO", 5: "WVUGYQ"}
    r = look(mcp, stub, "/wobble", script, frames=5, interval_ms=130)
    assert not r.failed, r.text
    out = r.json()
    assert out["text"] == "WVUGYQ" and out["confidence"] == "majority", out
    assert out["disagreed_frames"] == [1, 4] and out["agreement"] == 0.6, out
    assert [x["frame"] for x in out["reads"]] == [1, 2, 3, 4, 5]
    assert out["provider_calls"] == len(stub.calls) == 5
    assert out["source"] == "screencast", out
    # the frames really differ (the page moves), so the vote is over five looks, not one
    assert len({c["sha"] for c in stub.calls}) >= 4, "frames were not distinct"
    assert all(c["path"] == "/v1/chat/completions" for c in stub.calls)


def test_a_turning_string_where_no_frame_is_right_is_still_recovered_by_position(mcp, stub):
    script = {1: "1FLA9N", 2: "IFVA6N", 3: "IFLA6N", 4: "IFVA9N", 5: "1FVA6N"}
    out = look(mcp, stub, "/spin", script, frames=5, interval_ms=150).json()
    assert out["text"] == "IFVA6N" and out["confidence"] == "majority", out
    assert out["agreement"] == 0.2 and out["disagreed_frames"] == [1, 3, 4, 5]
    assert [s["position"] for s in out["split_positions"]] == [0, 2, 4]
    assert "not a check against the page" in " ".join(out["notes"])


def test_a_read_of_another_length_is_outvoted_and_named(mcp, stub):
    script = {1: "WVUGYQ", 2: "WVGYQ", 3: "WVUGYQ", 4: "WVUGYQ"}
    out = look(mcp, stub, "/wobble", script, frames=4, interval_ms=100).json()
    assert out["text"] == "WVUGYQ" and out["other_length_frames"] == [{"frame": 2, "length": 5}]


def test_failed_reads_are_listed_per_frame_and_the_text_comes_from_the_rest(mcp, stub):
    script = {1: "WVUGYQ", 2: None, 3: "WVUGYQ", 4: "", 5: "WVUGYQ"}
    out = look(mcp, stub, "/wobble", script, frames=5, interval_ms=100).json()
    errors = {x["frame"]: x["error"] for x in out["reads"] if "error" in x}
    assert set(errors) == {2, 4} and "500" in errors[2] and "empty" in errors[4], errors
    assert out["text"] == "WVUGYQ" and out["reads_voted"] == 3
    assert any("2 of 5 reads failed" in n for n in out["notes"]), out["notes"]


def test_every_read_failing_is_an_error_not_an_answer(mcp, stub):
    r = look(mcp, stub, "/wobble", {"any": None}, frames=3, interval_ms=100)
    assert r.failed and "every read failed" in r.text and "no text is known" in r.text


def test_a_still_page_is_read_once_and_says_so(mcp, stub):
    out = look(mcp, stub, "/still", {"any": "STILL42"}, frames=5, interval_ms=100).json()
    assert len(stub.calls) == 1 and out["provider_calls"] == 1 and out["text"] == "STILL42"
    assert out["frames_taken"] == 5 and out["moved_share_max"] < 0.002
    assert "same picture" in " ".join(out["notes"])
    assert out["confidence"] == "single read, not voted"


def test_an_empty_region_is_not_sent_to_the_provider(mcp, stub):
    out = look(mcp, stub, "/blank", {"any": "SHOULD NOT BE ASKED"}, frames=3, interval_ms=50).json()
    assert out["text"] is None and out["provider_calls"] == 0 and stub.calls == []
    assert out["result"] == "empty region" and "one flat colour" in " ".join(out["notes"])


def test_a_region_is_cropped_and_clipped(mcp, stub):
    out = look(mcp, stub, "/still", {"any": "STILL42"}, frames=2, interval_ms=50,
               region={"x": 20, "y": 20, "width": 300, "height": 120}).json()
    assert out["region"]["w"] == 300 and out["region"]["h"] == 120
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(stub.calls[0]["png"], np.uint8), cv2.IMREAD_COLOR)
    assert img.shape[1] in (300, 600) and img.shape[0] in (120, 240), img.shape
    out = look(mcp, stub, "/still", {"any": "x"}, frames=2, interval_ms=50,
               region={"x": 9000, "y": 0, "width": 50, "height": 50})
    assert out.failed and "outside the viewport" in out.text and stub.calls == []


def test_the_caps_refuse_before_any_provider_call(mcp, stub):
    for args, word in (({"frames": 10}, "from 1 to 9"), ({"frames": 0, "region": {"x": 0, "y": 0, "width": 9, "height": 9}}, "from 1 to 9"),
                       ({"frames": 9, "interval_ms": 2001}, "from 0 to 2000"),
                       ({"frames": 3, "selector": "body"}, "selector")):
        r = look(mcp, stub, "/still", {"any": "x"}, **args)
        assert r.failed and word in r.text, (args, r.text)
        assert stub.calls == [], args


def test_one_frame_without_a_region_is_the_old_single_screenshot_read(mcp, stub):
    r = look(mcp, stub, "/still", {"any": "STILL42"})
    assert not r.failed, r.text
    assert len(stub.calls) == 1 and "Extract all visible text exactly" in stub.calls[0]["prompt"]
    assert r.json()["description"] == "STILL42"


def test_slow_reads_time_out_are_not_votes_and_the_call_stays_within_its_bound(mcp, stub):
    # frames 2, 4 and 6 hang for 6 s; read_timeout_s=2 gives them up. Seven frames, three at a time.
    slow = ("sleep", 6, "WVUGYQ")
    script = {1: "WVUGYQ", 2: slow, 3: "WVUGYQ", 4: slow, 5: "WVUGYO", 6: slow, 7: "WVUGYQ"}
    t0 = time.monotonic()
    r = look(mcp, stub, "/wobble", script, frames=7, interval_ms=100, read_timeout_s=2)
    took = time.monotonic() - t0
    assert not r.failed, r.text
    assert r.text.lstrip().startswith("{") and '"provider_timeouts": "provider timed out on 3 of 7 reads' in r.text[:200], r.text[:300]
    out = r.json()
    assert out["text"] == "WVUGYQ" and out["reads_voted"] == 4, out
    assert [x["frame"] for x in out["reads"] if "error" in x] == [2, 4, 6]
    assert all("timed out after 2 s" in x["error"] for x in out["reads"] if "error" in x)
    assert 4 not in [f for f in out["disagreed_frames"]] and 2 not in out["disagreed_frames"]
    # three waves of at most 2 s each plus capture, never the 6 s a hung provider would hold
    assert took < 14, took


def test_every_read_hanging_is_an_error_that_says_so(mcp, stub):
    r = look(mcp, stub, "/wobble", {"any": ("sleep", 5, "X")}, frames=2, interval_ms=50, read_timeout_s=2)
    assert r.failed and "provider timed out on 2 of 2 reads" in r.text, r.text


def test_read_timeout_s_is_bounded(mcp, stub):
    for bad in (0, 1, 61, "5", True):
        r = mcp.call("vision_ocr", frames=2, read_timeout_s=bad)
        assert r.failed and "read_timeout_s" in r.text or "validation" in r.text.lower(), (bad, r.text)


@pytest.mark.parametrize("scroll", [0, 1450])
def test_an_element_is_pictured_where_it_is_on_a_scrolled_page(mcp, stub, scroll):
    """The clip once took the viewport position as a page position: scrolled, it pictured blank page."""
    import cv2
    import numpy as np

    assert not mcp.call("navigate", url=f"http://127.0.0.1:{stub.server_port}/tall").failed
    mcp.call("evaluate", expression=f"window.scrollTo(0, {scroll})")
    stub.calls.clear()
    stub.script = {"any": "a red box"}
    reply = mcp.call("vision_describe", _timeout=60, selector="#box")
    assert not reply.failed and "a red box" in reply.text, reply.text
    image = cv2.imdecode(np.frombuffer(stub.calls[-1]["png"], np.uint8), cv2.IMREAD_COLOR)
    assert image.reshape(-1, 3).mean(axis=0).round().tolist() == [0, 0, 255], image.shape
