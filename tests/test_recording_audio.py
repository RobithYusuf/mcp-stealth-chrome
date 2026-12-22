"""record_start(audio=True): the tab's sound through Chrome's tab capture (recording_audio.py).

Units: the ffmpeg command, the refusals, the arm and drain loop against a stand-in page, and the
file paths with and without ffmpeg (the merge itself needs ffmpeg and skips without it). With
MCP_E2E=1: a real headless Chrome started with record_audio=True, a page that flashes and beeps
together, a navigation in the middle; the sound must be in the MP4 and in step with the picture.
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
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import recording, recording_audio, server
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


# ── refusals ───────────────────────────────────────────────────────────────────────────────────

def test_a_browser_without_the_capture_switch_is_refused_with_the_fix():
    text = recording_audio.audio_refusal(fake_browser("--window-size=1280,800"))
    assert "record_audio=True" in text and "asks a person" in text


def test_a_muted_browser_is_refused_because_it_records_only_silence():
    text = recording_audio.audio_refusal(fake_browser(recording_audio.CAPTURE_FLAG, "--mute-audio"))
    assert "muted" in text and "silence" in text


def test_a_browser_this_server_did_not_start_is_refused():
    assert "not started that way" in recording_audio.audio_refusal(SimpleNamespace())


def test_a_browser_started_for_audio_is_accepted():
    assert recording_audio.audio_refusal(fake_browser(recording_audio.CAPTURE_FLAG)) == ""


@pytest.mark.parametrize("testing_mode, mode, extra, named", [
    (True, "default", None, "testing_mode"),
    (False, "light", None, 'profile_mode="light"'),
    (False, "default", ["--mute-audio"], "--mute-audio in extra_args"),
])
def test_record_audio_is_refused_where_chrome_would_be_muted(testing_mode, mode, extra, named):
    text = server._record_audio_refusal(testing_mode, mode, extra)
    assert named in text and "Nothing was started" in text


def test_record_audio_is_accepted_on_an_ordinary_launch():
    assert server._record_audio_refusal(False, "default", ["--window-position=0,0"]) == ""


def test_record_audio_adds_the_switch_only_when_asked():
    assert server._NEW_CHROME_ONLY["record_audio"] is False
    assert recording_audio.CAPTURE_FLAG == "--auto-accept-this-tab-capture"


def test_audio_refuses_cut_idle_time_and_nothing_starts(monkeypatch):
    monkeypatch.setattr(recording.BrowserState, "browser", fake_browser(recording_audio.CAPTURE_FLAG))
    with pytest.raises(recording.RecordingError, match="keeps real time"):
        asyncio.run(recording.start(object(), fps=10, max_width=1280, annotate=True, max_seconds=60,
                                    filename="x.mp4", max_idle=2.0, audio=True))


def test_audio_on_a_browser_without_the_switch_is_refused_before_anything_starts(monkeypatch):
    monkeypatch.setattr(recording.BrowserState, "browser", fake_browser())
    with pytest.raises(recording.RecordingError, match="record_audio=True"):
        asyncio.run(recording.start(object(), fps=10, max_width=1280, annotate=True, max_seconds=60,
                                    filename="x.mp4", max_idle=None, audio=True))


# ── the ffmpeg command ─────────────────────────────────────────────────────────────────────────

def test_each_part_is_delayed_to_its_place_and_mixed_without_level_changes(tmp_path):
    cmd = recording_audio.merge_command("ffmpeg", tmp_path / "v.mp4",
                                        [(tmp_path / "1.webm", 0.5), (tmp_path / "2.webm", 3.25)], 8.4,
                                        tmp_path / "out.mp4")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "[1:a]adelay=500:all=1[a1]" in graph and "[2:a]adelay=3250:all=1[a2]" in graph
    assert "amix=inputs=2:duration=longest:normalize=0" in graph
    assert cmd[cmd.index("-c:v") + 1] == "copy"                     # the picture is not re-encoded
    assert cmd[cmd.index("-t") + 1] == "8.400"                      # the file keeps the video's length
    assert cmd[-1] == str(tmp_path / "out.mp4")


def test_a_part_that_started_before_the_video_loses_its_head(tmp_path):
    cmd = recording_audio.merge_command("ffmpeg", tmp_path / "v.mp4", [(tmp_path / "1.webm", -0.3)], 5.0,
                                        tmp_path / "out.mp4")
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "atrim=start=0.300" in graph and "amix" not in graph and "[a1]anull[aout]" in graph


def test_the_level_is_read_from_ffmpeg_and_silence_is_minus_infinity_or_minus_ninety_one():
    assert recording_audio.parse_volume("[Parsed_volumedetect_0 @ 0x1] max_volume: -25.9 dB") == -25.9
    assert recording_audio.parse_volume("max_volume: -inf dB") == float("-inf")
    assert recording_audio.parse_volume("nothing here") is None


def test_the_install_hint_names_a_command():
    assert "install ffmpeg (" in recording_audio.install_hint()


# ── the arm and drain loop, against a stand-in page ────────────────────────────────────────────

class StandIn(recording_audio.AudioCapture):
    """The page as a script: each document either arms or refuses, and gives data until it goes."""

    def __init__(self, path, docs):
        super().__init__(tab=None, path=path)
        self.docs = docs              # [(loader, armable, [b"chunk", ...])]
        self.doc = 0
        self.frame_reads = 0
        self.arm_calls = 0

    async def _main_frame(self):
        self.frame_reads += 1
        return "main", self.docs[self.doc][0]

    async def _new_world(self, frame_id):
        return f"world-{self.doc}"

    async def _eval(self, expression, timeout):
        loader, armable, chunks = self.docs[self.doc]
        if expression == recording_audio.ARM_JS:
            self.arm_calls += 1
            return {"t": time.time()} if armable else {"error": "NotAllowedError: refused"}
        if self.ctx != f"world-{self.doc}":
            raise RuntimeError("Cannot find context with specified id")
        if not chunks:
            if self.doc + 1 < len(self.docs):
                self.doc += 1                 # the page navigated: this world is gone
                raise RuntimeError("Cannot find context with specified id")
            return {"b64": "", "state": "recording", "track": "live", "err": ""}
        return {"b64": base64.b64encode(chunks.pop(0)).decode(), "state": "recording", "track": "live", "err": ""}


def run_loop(cap, seconds, until=None):
    """The loop for `seconds`; with `until`, as long as that needs (a CI machine took over 0.3 s), at most 20 s."""
    async def go():
        cap.start_loop()
        await asyncio.sleep(seconds)
        deadline = time.monotonic() + 20
        while until is not None and not until() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        cap.closing = True
        cap.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cap.task
        cap.close_files()
    asyncio.run(go())


def test_a_navigation_ends_a_part_and_the_next_page_gets_a_new_one(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "POLL_SECONDS", 0.01)
    cap = StandIn(tmp_path / "rec.mp4", [("L1", True, [b"aa", b"bb"]), ("L2", True, [b"cc"])])
    run_loop(cap, 0, until=lambda: [s.bytes for s in cap.segments] == [4, 2])
    assert [s.bytes for s in cap.segments] == [4, 2]
    assert cap.segments[0].ended == "the page changed"
    assert [s.tmp.read_bytes() for s in cap.segments] == [b"aabb", b"cc"]


def test_a_page_that_refuses_is_said_once_and_not_retried_until_the_next_page(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "POLL_SECONDS", 0.01)
    cap = StandIn(tmp_path / "rec.mp4", [("L1", False, [])])
    run_loop(cap, 0.2, until=lambda: cap.frame_reads > 3)
    assert cap.arm_calls == 1 and cap.frame_reads > 3             # it looked again, it did not arm again
    assert len(cap.errors) == 1 and "NotAllowedError" in cap.errors[0]
    assert cap.segments == []


# ── the file, with and without ffmpeg ──────────────────────────────────────────────────────────

def make_video(path: Path, seconds: float = 2.0, fps: int = 10) -> None:
    import cv2
    import numpy as np
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"avc1"), fps, (320, 240))
    if not writer.isOpened():
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
    for i in range(int(seconds * fps)):
        writer.write(np.full((240, 320, 3), (i * 10) % 255, np.uint8))
    writer.release()


def segment(cap, start: float, data: bytes):
    fd, tmp = _private_sibling(cap.path.with_name(f"{cap.path.stem}.audio-{len(cap.segments) + 1}.webm"))
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    seg = recording_audio.Segment(start=start, tmp=tmp, handle=None, bytes=len(data), last_data=start + 1)
    cap.segments.append(seg)
    return seg


def opus(seconds: float, source: str = "sine=frequency=1000") -> bytes:
    run = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"{source}:duration={seconds}" if "sine" in source
                          else source, "-t", str(seconds), "-c:a", "libopus", "-f", "webm", "-"], capture_output=True)
    assert run.returncode == 0, run.stderr
    return run.stdout


def test_without_ffmpeg_the_sound_is_kept_private_beside_the_video_with_its_start(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    video = tmp_path / "tour.mp4"
    video.write_bytes(b"video")
    cap = recording_audio.AudioCapture(tab=None, path=video)
    segment(cap, 10.5, b"one")
    segment(cap, 13.0, b"two")
    info, notes = cap.finish(video, 10.0, 5.0)
    assert info["merged"] is False and info["ffmpeg"] is False
    assert [Path(f["path"]).name for f in info["files"]] == ["tour.audio-1.webm", "tour.audio-2.webm"]
    assert [f["starts_at_s"] for f in info["files"]] == [0.5, 3.0]
    for f in info["files"]:
        assert is_private(f["path"])
    assert any("install ffmpeg" in n for n in notes)
    assert video.read_bytes() == b"video"
    assert not list(tmp_path.glob(".*tmp*"))                         # no hidden part is left


def test_one_part_without_ffmpeg_gets_the_plain_name(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    video = tmp_path / "tour.mp4"
    video.write_bytes(b"video")
    cap = recording_audio.AudioCapture(tab=None, path=video)
    segment(cap, 10.0, b"one")
    info, _notes = cap.finish(video, 10.0, 5.0)
    assert Path(info["files"][0]["path"]).name == "tour.audio.webm"


def test_no_data_at_all_is_said_with_the_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(recording_audio, "ffmpeg_path", lambda: None)
    cap = recording_audio.AudioCapture(tab=None, path=tmp_path / "v.mp4")
    cap.errors.append("the sound could not be captured on this page: NotAllowedError")
    info, notes = cap.finish(tmp_path / "v.mp4", 0.0, 1.0)
    assert info["segments"] == 0 and any("no sound was captured" in n and "NotAllowedError" in n for n in notes)


def test_a_video_that_failed_takes_its_sound_with_it(tmp_path):
    cap = recording_audio.AudioCapture(tab=None, path=tmp_path / "v.mp4")
    seg = segment(cap, 0.0, b"x")
    cap.discard()
    assert not seg.tmp.exists()


@needs_ffmpeg
def test_with_ffmpeg_the_sound_goes_into_the_mp4_at_its_place(tmp_path):
    video = tmp_path / "tour.mp4"
    make_video(video, 3.0)
    cap = recording_audio.AudioCapture(tab=None, path=video)
    first = segment(cap, 100.5, opus(1.0))
    info, notes = cap.finish(video, 100.0, 3.0)
    assert info["merged"] is True, notes
    assert not first.tmp.exists()
    assert is_private(video)
    assert -30 < info["max_volume_db"] < 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time,duration",
                            "-of", "json", str(video)], capture_output=True, text=True)
    streams = {s["codec_type"]: s for s in json.loads(probe.stdout)["streams"]}
    assert set(streams) == {"video", "audio"}
    assert abs(float(streams["video"]["duration"]) - 3.0) < 0.15
    # The tone sits from 0.5 s to 1.5 s: silence before it, sound inside it.
    pcm = subprocess.run([FFMPEG, "-v", "error", "-i", str(video), "-map", "0:a", "-ac", "1", "-ar", "8000", "-f",
                          "s16le", "-"], capture_output=True).stdout
    import numpy as np
    a = np.abs(np.frombuffer(pcm, np.int16).astype(float))
    assert a[:int(0.4 * 8000)].max() < 300 and a[int(0.7 * 8000):int(1.3 * 8000)].max() > 3000


@needs_ffmpeg
def test_a_silent_capture_is_said(tmp_path):
    video = tmp_path / "quiet.mp4"
    make_video(video, 2.0)
    cap = recording_audio.AudioCapture(tab=None, path=video)
    segment(cap, 0.0, opus(1.0, "anullsrc=r=48000:cl=stereo"))
    info, notes = cap.finish(video, 0.0, 2.0)
    assert info["merged"] is True and any("silent" in n for n in notes), (info, notes)


@needs_ffmpeg
def test_a_failed_merge_keeps_the_video_and_the_sound_beside_it(tmp_path, monkeypatch):
    video = tmp_path / "tour.mp4"
    make_video(video, 2.0)
    before = video.read_bytes()
    monkeypatch.setattr(recording_audio, "merge_command", lambda ff, *a: [ff, "-v", "error", "-i", "/nonexistent/x"])
    cap = recording_audio.AudioCapture(tab=None, path=video)
    segment(cap, 0.0, opus(1.0))
    info, notes = cap.finish(video, 0.0, 2.0)
    assert info["merged"] is False and info["files"], (info, notes)
    assert video.read_bytes() == before
    assert any("could not be merged" in n for n in notes)
    assert not list(tmp_path.glob(".*tmp*"))


# ── real Chrome ────────────────────────────────────────────────────────────────────────────────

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
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(SYNC)))
        self.end_headers()
        self.wfile.write(SYNC)


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port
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


def onsets(path: str):
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    dark = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        dark.append(frame[:400].mean() < 100)
    flashes = [k / fps for k in range(1, len(dark)) if dark[k] and not dark[k - 1]]
    pcm = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-map", "0:a", "-ac", "1", "-ar", "8000", "-f", "s16le",
                          "-"], capture_output=True).stdout
    a = np.abs(np.frombuffer(pcm, np.int16).astype(float))
    env = np.array([a[j:j + 80].max() for j in range(0, len(a) - 80, 80)])
    loud = env > env.max() * 0.3
    beeps = [j * 0.01 for j in range(1, len(loud)) if loud[j] and not loud[j - 1]]
    return flashes, beeps


@e2e
def test_audio_needs_a_browser_launched_for_it(client, site):
    from _protocol import SAFE_ARGS
    assert not client.call("browser_launch", _timeout=90, url=f"http://localhost:{site}/", headless=True,
                           persistent=False, extra_args=SAFE_ARGS).failed
    reply = client.call("record_start", audio=True, _timeout=30)
    assert reply.failed and "record_audio=True" in reply.text, reply.text
    assert client.call("record_stop", _timeout=30).failed            # nothing was started


@e2e
@needs_ffmpeg
def test_the_sound_is_in_the_mp4_in_step_with_the_picture_across_a_navigation(client, site):
    from _protocol import SAFE_ARGS
    base = f"http://localhost:{site}"
    assert not client.call("browser_launch", _timeout=90, url=base + "/one", headless=True, persistent=False,
                           record_audio=True, extra_args=SAFE_ARGS).failed
    started = json.loads(client.call("record_start", audio=True, fps=30, annotate=False, filename="sync.mp4",
                                     _timeout=60).text)
    assert started["audio"]["armed"] is True and started["max_idle"] == 0, started
    # Played only once the capture runs: it keeps the sound off the speakers.
    assert "beeping" in client.call("evaluate", expression="window.startBeeps(3)", _timeout=30).text
    time.sleep(3.5)
    assert not client.call("navigate", url=base + "/two", _timeout=60).failed
    time.sleep(2.0)
    assert "beeping" in client.call("evaluate", expression="window.startBeeps(3)", _timeout=30).text
    time.sleep(3.5)
    out = json.loads(client.call("record_stop", _timeout=120).text)
    assert out["ok"] and out["audio"]["merged"] is True and out["audio"]["segments"] == 2, out
    assert out["audio"]["max_volume_db"] > -40
    flashes, beeps = onsets(out["path"])
    assert len(flashes) >= 5 and len(beeps) >= 5, (flashes, beeps)
    offsets = [min(beeps, key=lambda b: abs(b - f)) - f for f in flashes]
    # Measured 50 to 93 ms (the sound later) on macOS, Chrome 158; 0.2 s either way is the bound.
    assert all(-0.2 < x < 0.2 for x in offsets), offsets
