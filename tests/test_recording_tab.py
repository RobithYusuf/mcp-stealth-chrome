"""record_start(method="tab_capture") (recording_tab.py) and the screencast at up to 60 fps.

Units: the arm script, the ffmpeg join, the refusals, the drain loop against a stand-in page (a
navigation makes a part; a stop during a drain keeps that drain's data), and the file with and
without ffmpeg. With MCP_E2E=1, a real headless Chrome started with record_audio=True: a 60 fps
page recorded at its own size, the sound in step with the picture across a navigation, the close
and limit paths, and the screencast at fps=60 with nothing dropped.
"""
from __future__ import annotations

import asyncio
import base64
import http.server
import json
import os
import shutil
import stat
import sys
import subprocess
import threading
import time
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import recording, recording_audio, recording_tab
from mcp_stealth_chrome.helpers import _private_sibling

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")


def is_private(path) -> bool:
    """0600 where the OS keeps POSIX modes. Windows reports 0o666 for every file, so it cannot be checked there
    (the 0.38.0 CI failed on that alone)."""
    return sys.platform == "win32" or stat.S_IMODE(os.stat(path).st_mode) == 0o600


def fake_browser(*args):
    return SimpleNamespace(config=SimpleNamespace(_default_browser_args=["--no-first-run"], _browser_args=list(args)))


def start(**kw):
    args = dict(fps=None, max_width=None, annotate=None, max_seconds=60, filename="x.mp4", max_idle=None, audio=False)
    args.update(kw)
    return asyncio.run(recording_tab.start(object(), **args))


# ── the arm script and the join ────────────────────────────────────────────────────────────────

def test_the_arm_script_asks_for_the_pages_own_pixels_at_the_rate_with_short_fragments():
    js = recording_tab.video_arm_js(60, 3840, sound=False)
    assert "frameRate: {ideal: 60, max: 60}" in js
    assert "Math.min(1, 3840 / pw)" in js and "width: {ideal: tw, max: tw}" in js   # never scaled up
    assert "Math.floor(pw * th / ph / 2) * 2" in js                                # the page's shape, even sizes
    assert "videoKeyFrameIntervalDuration: 500" in js
    assert "audio: false" in js and "mp4a" not in js


def test_with_sound_the_arm_script_tries_aac_first_then_opus():
    js = recording_tab.video_arm_js(30, 1920, sound=True)
    assert js.index("avc1.640034,mp4a.40.2") < js.index("avc1.640034,opus")
    assert "suppressLocalAudioPlayback: true" in js


def test_one_part_is_rewritten_with_its_streams_copied(tmp_path):
    cmd = recording_tab.join_command("ffmpeg", [tmp_path / "a.mp4"], tmp_path / "out.mp4")
    assert cmd[cmd.index("-i") + 1] == str(tmp_path / "a.mp4")
    assert "-c" in cmd and cmd[cmd.index("-c") + 1] == "copy" and "+faststart" in cmd


def test_several_parts_are_joined_in_order_and_opus_becomes_aac(tmp_path):
    cmd = recording_tab.join_command("ffmpeg", [tmp_path / "a.mp4", tmp_path / "b.mp4"], tmp_path / "out.mp4",
                                     tmp_path / "list.txt", aac=False)
    assert cmd[cmd.index("-f") + 1] == "concat" and str(tmp_path / "list.txt") in cmd
    assert cmd[cmd.index("-c:v") + 1] == "copy" and cmd[cmd.index("-c:a") + 1] == "aac"
    with pytest.raises(ValueError):
        recording_tab.join_command("ffmpeg", [tmp_path / "a.mp4", tmp_path / "b.mp4"], tmp_path / "out.mp4")


def test_the_join_list_quotes_a_name_with_a_quote():
    # A POSIX path, so the text is the same on Windows (str(Path) gives backslashes there).
    assert recording_tab.concat_listing([PurePosixPath("/r/it's.mp4")]) == "file '/r/it'\\''s.mp4'\n"


# ── refusals ───────────────────────────────────────────────────────────────────────────────────

def test_tab_capture_needs_the_capture_switch_and_names_the_method(monkeypatch):
    monkeypatch.setattr(recording.BrowserState, "browser", fake_browser())
    with pytest.raises(recording.RecordingError, match='method="tab_capture" needs a browser started with record_audio'):
        start()


def test_a_muted_browser_records_the_picture_but_not_the_sound():
    muted = fake_browser(recording_audio.CAPTURE_FLAG, recording_audio.MUTE_FLAG)
    assert recording_audio.capture_refusal(muted, 'method="tab_capture"', sound=False) == ""
    assert "silence" in recording_audio.capture_refusal(muted, 'method="tab_capture"', sound=True)


@pytest.mark.parametrize("kw, words", [
    ({"annotate": True}, "cannot draw click rings"),
    ({"max_idle": 2.0}, "keeps real time"),
    ({"fps": 61}, "from 1 to 60"),
    ({"fps": 0}, "from 1 to 60"),
    ({"max_width": 4000}, "max_width must be"),
])
def test_tab_capture_refuses_what_it_cannot_do_before_anything_starts(monkeypatch, kw, words):
    monkeypatch.setattr(recording.BrowserState, "browser", fake_browser(recording_audio.CAPTURE_FLAG))
    with pytest.raises(recording.RecordingError, match=words):
        start(**kw)
    assert recording._ACTIVE == {}


@pytest.mark.parametrize("fps, accepted", [(60, True), (61, False), (0, False)])
def test_the_screencast_takes_up_to_60_frames_a_second(monkeypatch, tmp_path, fps, accepted):
    monkeypatch.setattr(recording.BrowserState, "browser", fake_browser())
    monkeypatch.setattr(recording, "output_path", lambda name: (_ for _ in ()).throw(recording.RecordingError("reached")))
    with pytest.raises(recording.RecordingError, match="reached" if accepted else "from 1 to 60"):
        asyncio.run(recording.start(object(), fps=fps, max_width=1280, annotate=True, max_seconds=60,
                                    filename="x.mp4", max_idle=None))


# ── the drain loop, against a stand-in page ────────────────────────────────────────────────────

class StandIn(recording_tab.VideoCapture):
    """The page as a script: each document arms and gives data until it goes; a drain can be slow."""

    def __init__(self, path, docs, drain_delay=0.0):
        super().__init__(tab=None, path=path)
        self.docs = docs
        self.doc = 0
        self.drain_delay = drain_delay
        self.draining = False

    async def _main_frame(self):
        return "main", self.docs[self.doc][0]

    async def _new_world(self, frame_id):
        return f"world-{self.doc}"

    async def _eval(self, expression, timeout):
        _loader, chunks = self.docs[self.doc]
        if expression == self._arm_js():
            return {"t": time.time(), "mime": "video/mp4;codecs=avc1.640034", "width": 640, "height": 360, "fps": 60,
                    "bps": 2_000_000, "page": [640, 360]}
        if self.ctx != f"world-{self.doc}":
            raise RuntimeError("Cannot find context with specified id")
        if expression == recording_audio.STOP_JS:
            data = b"".join(chunks)
            chunks.clear()
            return {"b64": base64.b64encode(data).decode(), "state": "inactive", "track": "ended", "err": ""}
        if not chunks:
            if self.doc + 1 < len(self.docs):
                self.doc += 1
                raise RuntimeError("Cannot find context with specified id")
            return {"b64": "", "state": "recording", "track": "live", "err": ""}
        data = chunks.pop(0)
        if self.drain_delay:
            self.draining = True
            await asyncio.sleep(self.drain_delay)
            self.draining = False
        return {"b64": base64.b64encode(data).decode(), "state": "recording", "track": "live", "err": ""}


def test_each_page_becomes_a_hidden_private_part(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_tab, "POLL_SECONDS", 0.01)
    cap = StandIn(tmp_path / "rec.mp4", [("L1", [b"aa", b"bb"]), ("L2", [b"cc"])])

    async def go():
        assert await cap.arm()
        cap.start_loop()
        await asyncio.sleep(0.3)
        await cap.stop()
    asyncio.run(go())
    assert [s.tmp.read_bytes() for s in cap.segments] == [b"aabb", b"cc"]
    assert all(s.tmp.name.startswith(".rec.part-") for s in cap.segments)
    assert all(is_private(s.tmp) for s in cap.segments)
    assert cap.width == 640 and cap.page == (640, 360) and cap.mime.endswith("avc1.640034")


def test_a_stop_during_a_drain_keeps_what_that_drain_took_out_of_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_tab, "POLL_SECONDS", 0.01)
    cap = StandIn(tmp_path / "rec.mp4", [("L1", [b"first", b"second", b"third"])], drain_delay=0.3)

    async def go():
        assert await cap.arm()
        cap.start_loop()
        for _ in range(200):
            if cap.draining:
                break
            await asyncio.sleep(0.005)
        assert cap.draining
        await cap.stop()
    asyncio.run(go())
    # The drain in flight returned "first" after the stop began; cancelling it there lost it.
    assert cap.segments[0].tmp.read_bytes() == b"firstsecondthird"


# ── the file, with and without ffmpeg ──────────────────────────────────────────────────────────

def make_video(path: Path, seconds: float = 1.0, fps: int = 30, size=(320, 240)) -> None:
    import cv2
    import numpy as np
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"avc1"), fps, size)
    if not writer.isOpened():
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
    for i in range(int(seconds * fps)):
        writer.write(np.full((size[1], size[0], 3), (i * 10) % 255, np.uint8))
    writer.release()


def make_fragmented(path: Path, seconds: float, sound: bool = True) -> None:
    """A part shaped like Chrome's: H.264 and AAC in fragmented MP4."""
    cmd = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=30:duration={seconds}"]
    if sound:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=1000:duration={seconds}", "-c:a", "aac"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", str(path)]
    run = subprocess.run(cmd, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def recording_with_parts(tmp_path, datas: list[bytes], sound=False) -> recording_tab.TabRecording:
    path = tmp_path / "tour.mp4"
    rec = recording_tab.TabRecording(browser=object(), tab=None, session_key="s", instance_id="main", path=path,
                                     fps=60, max_width=3840, sound=sound, max_seconds=60)
    rec.capture.mime = "video/mp4;codecs=avc1.640034" + (",mp4a.40.2" if sound else "")
    rec.stop_reason = "record_stop"
    for i, data in enumerate(datas, 1):
        fd, tmp = _private_sibling(rec.capture._part_name(i))
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        rec.capture.segments.append(recording_audio.Segment(start=rec.started + i, tmp=tmp, handle=None,
                                                            bytes=len(data), last_data=rec.started + i + 1))
    return rec


def test_without_ffmpeg_the_first_page_is_the_mp4_and_the_others_sit_beside_it(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    make_video(a)
    make_video(b)
    rec = recording_with_parts(tmp_path, [a.read_bytes(), b.read_bytes()])
    out = rec._publish(time.monotonic())
    assert out["ok"] and out["joined_by_ffmpeg"] is False and out["readable"], out
    assert [Path(f["path"]).name for f in out["files"]] == ["tour.mp4", "tour.part-2.mp4"]
    for f in out["files"]:
        assert is_private(f["path"])
    assert any("install ffmpeg" in n and "separate MP4" in n for n in out["notes"]), out["notes"]
    assert not list(tmp_path.glob(".*tmp*"))


def test_nothing_captured_is_an_error_with_the_reason_and_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    rec = recording_with_parts(tmp_path, [])
    rec.capture.errors.append("the picture could not be captured on this page: NotAllowedError")
    out = rec._publish(time.monotonic())
    assert out["ok"] is False and "NotAllowedError" in out["error"] and not rec.path.exists()



def test_an_ffmpeg_that_exits_0_with_a_bad_file_does_not_replace_chromes_parts(tmp_path, monkeypatch):
    # Found by an independent review: a join that exited 0 but wrote 3 bytes was published as a success.
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    make_video(a)
    make_video(b)
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: sys.executable)
    monkeypatch.setattr(recording_tab, "join_command", lambda ff, parts, out, listing=None, aac=True: [
        sys.executable, "-c", "import sys; open(sys.argv[1], 'wb').write(b'BAD')", str(out)])
    rec = recording_with_parts(tmp_path, [a.read_bytes(), b.read_bytes()])
    out = rec._publish(time.monotonic())
    assert out["ok"] and out["joined_by_ffmpeg"] is False and out["readable"], out
    assert rec.path.read_bytes() == a.read_bytes()
    assert [Path(f["path"]).name for f in out["files"]] == ["tour.mp4", "tour.part-2.mp4"]
    assert any("does not read back" in n for n in out["notes"]), out["notes"]


def test_a_recording_that_does_not_read_back_is_an_error_that_names_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    rec = recording_with_parts(tmp_path, [b"not a video at all"])
    out = rec._publish(time.monotonic())
    assert out["ok"] is False and str(rec.path) in out["error"] and "does not read back" in out["error"], out
    assert rec.path.exists()                                  # kept for a person to look at


def test_a_part_that_cannot_be_kept_is_counted_and_said(tmp_path, monkeypatch):
    # Found by an independent review: a lost second part gave ok, parts 2 and no files.
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    make_video(a)
    make_video(b)
    rec = recording_with_parts(tmp_path, [a.read_bytes(), b.read_bytes()])
    keep = rec._keep
    monkeypatch.setattr(rec, "_keep", lambda seg, n: None if n == 2 else keep(seg, n))
    out = rec._publish(time.monotonic())
    assert out["ok"] and out["parts"] == 2 and out["parts_lost"] == 1, out
    assert out["warning"].startswith("incomplete") and [Path(f["path"]).name for f in out["files"]] == ["tour.mp4"]
    assert "1 of the 2 parts could not be kept" in out["notes"][0], out["notes"]
    assert not list(tmp_path.glob(".*tmp*"))

@needs_ffmpeg
def test_with_ffmpeg_the_pages_are_joined_in_one_private_mp4_with_their_sound(tmp_path):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    make_fragmented(a, 1.0)
    make_fragmented(b, 2.0)
    rec = recording_with_parts(tmp_path, [a.read_bytes(), b.read_bytes()], sound=True)
    out = rec._publish(time.monotonic())
    assert out["ok"] and out["joined_by_ffmpeg"] is True and out["parts"] == 2, out
    assert abs(out["duration_s"] - 3.0) < 0.2 and out["frames_in_file"] in range(88, 93), out
    assert out["audio"]["merged"] is True and out["audio"]["codec"] == "aac" and out["audio"]["max_volume_db"] > -30
    assert is_private(rec.path)
    assert "files" not in out and not list(tmp_path.glob(".*tmp*"))
    assert any("2 parts" in n for n in out["notes"])


@needs_ffmpeg
def test_a_failed_join_keeps_the_recording_as_chrome_wrote_it(tmp_path, monkeypatch):
    a = tmp_path / "a.mp4"
    make_fragmented(a, 1.0, sound=False)
    monkeypatch.setattr(recording_tab, "join_command", lambda ff, *a, **k: [ff, "-v", "error", "-i", "/nonexistent/x"])
    rec = recording_with_parts(tmp_path, [a.read_bytes()])
    out = rec._publish(time.monotonic())
    assert out["ok"] and out["joined_by_ffmpeg"] is False and out["readable"], out
    assert rec.path.read_bytes() == a.read_bytes()
    assert any("could not be finished with ffmpeg" in n for n in out["notes"])


# ── real Chrome ────────────────────────────────────────────────────────────────────────────────

ANIM = b"""<!doctype html><title>anim</title><style>html,body{margin:0;height:100%;overflow:hidden;background:#123}
canvas{display:block;width:100vw;height:100vh}</style><canvas id=c></canvas><script>
const c = document.getElementById('c'), g = c.getContext('2d'); let n = 0;
c.width = innerWidth * devicePixelRatio; c.height = innerHeight * devicePixelRatio;
(function draw() { n++; g.fillStyle = n % 2 ? '#123' : '#234'; g.fillRect(0, 0, c.width, c.height);
  g.fillStyle = '#fc0'; g.fillRect((n * 9) % (c.width - 100), c.height / 3, 100, 100); requestAnimationFrame(draw); })();
</script>"""

SYNC = b"""<!doctype html><title>sync</title><body style="margin:0;background:#fff"><script>
window.startBeeps = (count) => {
  const ac = new AudioContext();
  const g = ac.createGain(); g.gain.value = 0.05; g.connect(ac.destination);
  let n = 0;
  const tick = () => {
    if (n++ >= count) return;
    const o = ac.createOscillator(); o.frequency.value = 1000; o.connect(g);
    o.start(); o.stop(ac.currentTime + 0.15);
    document.body.style.background = '#000';
    setTimeout(() => { document.body.style.background = '#fff'; }, 150);
    setTimeout(tick, 1000);
  };
  return ac.resume().then(() => { tick(); return 'beeping'; });
};
</script></body>"""


class Pages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        body = ANIM if self.path.startswith("/anim") else SYNC
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def client(tmp_path):
    from _protocol import Client
    env = {"MCP_STEALTH_DATA_DIR": str(tmp_path / "data"), "MCP_STEALTH_SETTINGS": str(tmp_path / "settings.json"),
           "MCP_STEALTH_ADBLOCK_DIR": str(tmp_path / "adblock")}
    c = Client(env=env)
    yield c
    c.call("close_all_instances", _timeout=40)
    c.close()


def launch(client, url, **kw):
    from _protocol import SAFE_ARGS
    reply = client.call("browser_launch", _timeout=90, url=url, headless=True, persistent=False,
                        extra_args=SAFE_ARGS, **kw)
    assert not reply.failed, reply.text


@e2e
def test_tab_capture_needs_a_browser_launched_for_it(client, site):
    launch(client, site + "/anim")
    reply = client.call("record_start", method="tab_capture", _timeout=30)
    assert reply.failed and 'method="tab_capture"' in reply.text and "record_audio=True" in reply.text, reply.text
    assert client.call("record_stop", _timeout=30).failed


@e2e
def test_a_60_fps_page_is_recorded_near_60_at_its_own_size(client, site):
    launch(client, site + "/anim", record_audio=True, window_width=1280, window_height=808)
    started = json.loads(client.call("record_start", method="tab_capture", filename="anim.mp4", _timeout=60).text)
    page = started["capture"]["page_pixels"]
    assert started["capture"]["height"] == page[1] - page[1] % 2 and started["capture"]["width"] <= page[0], started
    time.sleep(4)
    out = json.loads(client.call("record_stop", _timeout=120).text)
    assert out["ok"] and out["method"] == "tab_capture" and out["readable"], out
    assert out["fps_in_file"] >= 45, out                     # 57 to 59 measured on macOS, Chrome 158
    assert (out["width"], out["height"]) == (started["capture"]["width"], started["capture"]["height"])
    assert out["width"] <= 1280                               # the page's pixels, never scaled up
    assert is_private(out["path"])


def onsets(path: str):
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    times, dark = [], []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        times.append(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0)
        dark.append(frame[:400].mean() < 100)
    flashes = [times[k] for k in range(1, len(dark)) if dark[k] and not dark[k - 1]]
    pcm = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:a", "-ac", "1", "-ar", "8000", "-f", "s16le",
                          "-"], capture_output=True).stdout
    a = np.abs(np.frombuffer(pcm, np.int16).astype(float))
    env = np.array([a[j:j + 80].max() for j in range(0, len(a) - 80, 80)])
    loud = env > env.max() * 0.3
    beeps = [j * 0.01 for j in range(1, len(loud)) if loud[j] and not loud[j - 1]]
    return flashes, beeps


@e2e
@needs_ffmpeg
def test_the_sound_is_in_step_with_the_picture_across_a_navigation(client, site):
    launch(client, site + "/one", record_audio=True)
    started = json.loads(client.call("record_start", method="tab_capture", audio=True, filename="sync.mp4",
                                     _timeout=60).text)
    assert started["audio"]["armed"] is True and started["audio"]["codec"] == "aac", started
    # Played only once the capture runs: it keeps the sound off the speakers.
    assert "beeping" in client.call("evaluate", expression="window.startBeeps(3)", _timeout=30).text
    time.sleep(3.5)
    assert not client.call("navigate", url=site + "/two", _timeout=60).failed
    time.sleep(1.5)
    assert "beeping" in client.call("evaluate", expression="window.startBeeps(3)", _timeout=30).text
    time.sleep(3.5)
    out = json.loads(client.call("record_stop", _timeout=120).text)
    assert out["ok"] and out["parts"] == 2 and out["joined_by_ffmpeg"] is True, out
    assert out["audio"]["merged"] is True and out["audio"]["max_volume_db"] > -40, out
    assert out["end_url"].endswith("/two")
    flashes, beeps = onsets(out["path"])
    assert len(flashes) >= 5 and len(beeps) >= 5, (flashes, beeps)
    offsets = [min(beeps, key=lambda b: abs(b - f)) - f for f in flashes]
    # Measured 93 to 126 ms (the sound later) on macOS, Chrome 158, steady across the navigation; 0.2 s
    # either way is the bound, as for the screencast's sound.
    assert all(-0.2 < x < 0.2 for x in offsets), offsets


@e2e
def test_closing_the_browser_saves_a_tab_capture(client, site):
    launch(client, site + "/anim", record_audio=True)
    assert not client.call("record_start", method="tab_capture", filename="closed.mp4", _timeout=60).failed
    time.sleep(2)
    closed = client.call("browser_close", _timeout=120)
    assert not closed.failed and "its recording was saved to" in closed.text and "closed.mp4" in closed.text, closed.text
    out = json.loads(client.call("record_stop", _timeout=30).text)      # the result, once
    assert out["ok"] and out["stopped_by"] == "browser_closed" and out["readable"], out
    assert client.call("record_stop", _timeout=30).failed


@e2e
def test_a_tab_capture_stops_itself_at_max_seconds(client, site):
    launch(client, site + "/anim", record_audio=True)
    assert not client.call("record_start", method="tab_capture", max_seconds=2, filename="limit.mp4",
                           _timeout=60).failed
    time.sleep(4)
    out = json.loads(client.call("record_stop", _timeout=60).text)
    assert out["ok"] and out["stopped_by"] == "max_seconds" and 1.0 < out["duration_s"] < 3.0, out


@e2e
def test_the_screencast_writes_60_frames_a_second_at_1920_wide_without_dropping(client, site):
    launch(client, site + "/anim", window_width=1920, window_height=1168)
    assert not client.call("record_start", fps=60, max_width=1920, annotate=False, filename="sc60.mp4",
                           _timeout=60).failed
    time.sleep(5)
    out = json.loads(client.call("record_stop", _timeout=120).text)
    assert out["ok"] and out["fps"] == 60 and out["width"] == 1920, out
    assert out["frames_received"] >= 5 * 45, out             # 59.7 a second arrived for a 60 fps video
    assert out["frames_dropped"] <= out["frames_received"] * 0.05, out
    import cv2
    cap = cv2.VideoCapture(out["path"])
    assert round(cap.get(cv2.CAP_PROP_FPS)) == 60
    cap.release()
