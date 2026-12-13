"""record_start(audio=True): the recorded tab's sound, through Chrome's own tab capture.

`getDisplayMedia({preferCurrentTab})` runs in an isolated world of the tab's main frame, so the
page's scripts never see the call, the stream or the recorder. Chrome must have been started with
CAPTURE_FLAG (the tab-sharing prompt is accepted with no person) and without MUTE_FLAG (a muted
Chrome captures pure silence, -91 dB measured). `suppressLocalAudioPlayback` keeps the sound off
the speakers while it is captured. A cross-document navigation destroys the world and its
recorder, so a poller arms a new one on each new document: the sound comes in segments, each with
its start on the video's clock. record_stop merges them into the MP4 with ffmpeg when it is
installed, and otherwise keeps them as .webm files beside it. See docs/agents/recording.md.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .helpers import _private_sibling, private_staging

CAPTURE_FLAG = "--auto-accept-this-tab-capture"
MUTE_FLAG = "--mute-audio"
POLL_SECONDS = 0.5           # how often recorded sound is drained out of the page's world
TIMESLICE_MS = 250           # MediaRecorder hands over data this often
ARM_TIMEOUT = 5.0
DRAIN_TIMEOUT = 5.0
AUDIO_BITRATE = "160k"       # AAC in the merged MP4
SILENT_DB = -90.0            # ffmpeg reports -91 dB for digital silence
SEGMENT_LOG_CAP = 50
_KEY = "__mcpStealthAudio"

ARM_JS = """(async () => {
  if (globalThis.%(key)s) return JSON.stringify({error: 'already armed in this document'});
  if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia)
    return JSON.stringify({error: 'this page cannot capture (not a secure context: an http page other than localhost)'});
  let s;
  try {
    s = await navigator.mediaDevices.getDisplayMedia({video: true, preferCurrentTab: true, selfBrowserSurface: 'include',
      audio: {suppressLocalAudioPlayback: true, echoCancellation: false, noiseSuppression: false,
              autoGainControl: false, channelCount: 2}});
  } catch (e) { return JSON.stringify({error: String((e && e.name) || e) + ': ' + String((e && e.message) || '')}); }
  s.getVideoTracks().forEach(t => t.stop());
  const tracks = s.getAudioTracks();
  if (!tracks.length) return JSON.stringify({error: 'the tab capture came without an audio track'});
  const rec = new MediaRecorder(new MediaStream(tracks), {mimeType: 'audio/webm;codecs=opus', audioBitsPerSecond: 128000});
  const st = {rec: rec, track: tracks[0], stream: s, chunks: [], err: ''};
  rec.ondataavailable = e => { if (e.data && e.data.size) st.chunks.push(e.data); };
  rec.onerror = e => { st.err = String((e && e.error) || e); };
  globalThis.%(key)s = st;
  const started = new Promise(r => { rec.onstart = () => r(Date.now() / 1000); });
  rec.start(%(slice)d);
  return JSON.stringify({t: await started});
})()""" % {"key": _KEY, "slice": TIMESLICE_MS}

# FileReader encodes in the browser's own code: a video's megabytes a drain, where a loop of
# String.fromCharCode would hold the page's main thread. The isolated world has its own FileReader,
# which the page's scripts cannot replace.
_TAKE_JS = """
  const parts = st.chunks.splice(0);
  let b64 = '';
  if (parts.length) {
    const url = await new Promise((ok, no) => { const f = new FileReader(); f.onload = () => ok(f.result);
                                                 f.onerror = () => no(f.error); f.readAsDataURL(new Blob(parts)); });
    b64 = url.slice(url.indexOf(',') + 1);
  }
  return JSON.stringify({b64: b64, state: st.rec.state, track: st.track.readyState, err: st.err});
"""
DRAIN_JS = ("(async () => {\n  const st = globalThis.%s;\n  if (!st) return JSON.stringify({gone: true});\n" % _KEY
            + _TAKE_JS + "})()")
STOP_JS = ("(async () => {\n  const st = globalThis.%s;\n  if (!st) return JSON.stringify({gone: true});\n" % _KEY
           + "  if (st.rec.state !== 'inactive') { const done = new Promise(r => { st.rec.onstop = r; }); "
             "st.rec.stop(); await done; }\n  (st.stream ? st.stream.getTracks() : [st.track]).forEach(t => t.stop());\n"
             "  delete globalThis.%s;\n" % _KEY
           + _TAKE_JS + "})()")


# ── pure pieces (unit tested) ─────────────────────────────────────────────────────────────────

def launch_args(browser: Any) -> Optional[list[str]]:
    """The switches this server started the browser with, or None when it did not start it
    (an attached browser): nodriver's Config keeps them."""
    config = getattr(browser, "config", None)
    if config is None:
        return None
    args = list(getattr(config, "_default_browser_args", None) or []) + list(getattr(config, "_browser_args", None) or [])
    return [str(a) for a in args] if args or hasattr(config, "_browser_args") else None


def capture_refusal(browser: Any, what: str = "audio=True", sound: bool = True) -> str:
    """Why this browser cannot run Chrome's tab capture for `what` (with its sound when `sound`),
    or "" when it can. A muted Chrome still captures the picture."""
    args = launch_args(browser)
    if args is None:
        return (f"{what} needs a browser this server started with browser_launch(record_audio=True) "
                "(or spawn_browser(record_audio=True)); this one was not started that way")
    names = {a.split("=", 1)[0] for a in args}
    if CAPTURE_FLAG not in names:
        return (f"{what} needs a browser started with record_audio=True: Chrome otherwise asks a person "
                "which tab to share. Relaunch with browser_launch(record_audio=True), then record again")
    if sound and MUTE_FLAG in names:
        return ("this browser was started muted (--mute-audio, which profile_mode=\"light\", testing_mode and "
                "extra_args can add), and a muted Chrome records only silence. Relaunch with "
                "record_audio=True and without those")
    return ""


def audio_refusal(browser: Any) -> str:
    """Why this browser cannot record its sound, or "" when it can."""
    return capture_refusal(browser, "audio=True", sound=True)


def ffmpeg_path() -> Optional[str]:
    return shutil.which("ffmpeg")


def install_hint(goal: str = "to get the sound inside the MP4") -> str:
    if sys.platform == "darwin":
        how = "brew install ffmpeg"
    elif sys.platform.startswith("win"):
        how = "winget install ffmpeg"
    else:
        how = "sudo apt install ffmpeg (or your system's package manager)"
    return f"install ffmpeg ({how}) {goal}"


def merge_command(ffmpeg: str, video: Path, segments: list[tuple[Path, float]], duration: float,
                  out: Path) -> list[str]:
    """ffmpeg arguments that put each (file, start on the video's clock) under the video.

    A segment that starts after the video's zero is delayed to its place; one that started before
    loses the part before zero. Segments never overlap (one recorder per document), so they are mixed
    without level changes (normalize=0). The video stream is copied, not re-encoded, and the file
    keeps the video's length."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(video)]
    for path, _start in segments:
        cmd += ["-i", str(path)]
    chains = []
    for k, (_path, start) in enumerate(segments, 1):
        if start >= 0:
            chains.append(f"[{k}:a]adelay={int(round(start * 1000))}:all=1[a{k}]")
        else:
            chains.append(f"[{k}:a]atrim=start={-start:.3f},asetpts=PTS-STARTPTS[a{k}]")
    if len(segments) == 1:
        chains.append("[a1]anull[aout]")
    else:
        chains.append("".join(f"[a{k}]" for k in range(1, len(segments) + 1))
                      + f"amix=inputs={len(segments)}:duration=longest:normalize=0:dropout_transition=0[aout]")
    cmd += ["-filter_complex", ";".join(chains), "-map", "0:v", "-map", "[aout]", "-c:v", "copy",
            "-c:a", "aac", "-b:a", AUDIO_BITRATE, "-t", f"{max(duration, 0.1):.3f}", "-movflags", "+faststart",
            "-f", "mp4", str(out)]
    return cmd


def parse_volume(stderr: str) -> Optional[float]:
    found = re.search(r"max_volume:\s*(-?[\d.]+|-inf)\s*dB", stderr or "")
    if not found:
        return None
    return float("-inf") if found.group(1) == "-inf" else float(found.group(1))


def sound_level(ffmpeg: str, path: Path) -> Optional[float]:
    """The loudest sample of the file's sound in dBFS, None when it could not be measured."""
    try:
        run = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:a", "-af",
                              "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=120)
    except Exception:
        return None
    return parse_volume(run.stderr)


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1][:300] if lines else "no message"


# ── the capture ───────────────────────────────────────────────────────────────────────────────

@dataclass
class Segment:
    start: float                 # monotonic time its recorder started
    tmp: Path
    handle: Any
    bytes: int = 0
    last_data: Optional[float] = None
    ended: str = ""
    kept: Optional[Path] = None


@dataclass
class AudioCapture:
    """Arms a recorder in each document of the tab, drains it, and keeps each one's sound in a
    private file. One per recording; everything runs on the server's event loop."""
    tab: Any
    path: Path                   # the recording's MP4
    segments: list = field(default_factory=list)
    current: Optional[Segment] = None
    ctx: Any = None
    loader: str = ""
    failed_loader: str = ""
    errors: list = field(default_factory=list)
    closing: bool = False
    task: Optional[asyncio.Future] = None
    drains: int = 0

    # CDP, kept in three small methods so tests can stand in for the page -------------------
    async def _main_frame(self) -> tuple[Any, str]:
        from nodriver import cdp
        tree = await self.tab.send(cdp.page.get_frame_tree())
        return tree.frame.id_, str(getattr(tree.frame, "loader_id", "") or "")

    async def _new_world(self, frame_id: Any) -> Any:
        from nodriver import cdp
        return await self.tab.send(cdp.page.create_isolated_world(frame_id=frame_id))

    async def _eval(self, expression: str, timeout: float) -> dict:
        from nodriver import cdp
        result, exc = await asyncio.wait_for(self.tab.send(cdp.runtime.evaluate(
            expression, context_id=self.ctx, await_promise=True, return_by_value=True)), timeout=timeout)
        if exc is not None:
            raise RuntimeError(exc.exception.description if exc.exception else exc.text)
        return json.loads(result.value)

    # what a subclass changes (recording_tab.VideoCapture records the picture too) -------------
    def _arm_js(self) -> str:
        return ARM_JS

    def _part_name(self, number: int) -> Path:
        return self.path.with_name(f"{self.path.stem}.audio-{number}.webm")

    def _on_armed(self, reply: dict) -> None:
        """The arm's answer, for a subclass that keeps more of it."""

    def _poll(self) -> float:
        return POLL_SECONDS

    def _what(self) -> str:
        return "the sound"

    # arming and draining ----------------------------------------------------------------------
    async def arm(self) -> bool:
        """A recorder in the tab's current document. False when it could not be armed (said in
        `errors`, once per document)."""
        try:
            frame_id, loader = await self._main_frame()
        except Exception as exc:  # noqa: BLE001
            self._error(f"the tab's frame could not be read ({type(exc).__name__}: {exc})")
            return False
        if loader and loader == self.failed_loader:
            return False
        try:
            self.ctx = await self._new_world(frame_id)
            reply = await self._eval(self._arm_js(), ARM_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            reply = {"error": f"{type(exc).__name__}: {exc}"}
        if "error" in reply or "t" not in reply:
            self.ctx = None
            self.failed_loader = loader
            self._error(f"{self._what()} could not be captured on this page: {reply.get('error', 'no answer')}")
            return False
        self.loader = loader
        self._on_armed(reply)
        start = float(reply["t"]) - (time.time() - time.monotonic())
        fd, tmp = _private_sibling(self._part_name(len(self.segments) + 1))
        self.current = Segment(start=start, tmp=tmp, handle=os.fdopen(fd, "wb"))
        self.segments.append(self.current)
        return True

    def _error(self, text: str) -> None:
        if text not in self.errors and len(self.errors) < 10:
            self.errors.append(text)

    def _take(self, reply: dict) -> None:
        seg = self.current
        if seg is None:
            return
        data = base64.b64decode(reply.get("b64") or "")
        if data:
            seg.handle.write(data)
            seg.handle.flush()
            seg.bytes += len(data)
            seg.last_data = time.monotonic()
        if reply.get("err"):
            self._error(f"the page's recorder reported: {reply['err']}")

    def _end_segment(self, why: str) -> None:
        seg, self.current, self.ctx = self.current, None, None
        if seg is not None:
            seg.ended = why
            with contextlib.suppress(Exception):
                seg.handle.close()

    async def drain(self) -> None:
        try:
            reply = await self._eval(DRAIN_JS, DRAIN_TIMEOUT)
        except Exception:  # noqa: BLE001 - the document went away with its world
            self._end_segment("the page changed")
            return
        self.drains += 1
        if reply.get("gone"):
            self._end_segment("the page changed")
            return
        self._take(reply)
        if reply.get("track") == "ended" or reply.get("state") == "inactive":
            self._end_segment("the capture ended")

    async def run(self) -> None:
        """Drain while a recorder runs; arm one on each new document."""
        while not self.closing:
            poll = self._poll()
            if self.ctx is None:
                await self.arm()
                await asyncio.sleep(poll)
            else:
                await self.drain()
                # The page changed: look for the next one soon. Always a real sleep, so a drain that
                # fails at once can never spin the event loop.
                await asyncio.sleep(poll if self.ctx is not None else min(poll, 0.05))

    def start_loop(self) -> None:
        self.task = asyncio.ensure_future(self.run())

    async def stop(self) -> None:
        """Stop the recorder with its last data, and the loop. Bounded; never raises."""
        self.closing = True
        if self.task is not None and not self.task.done():
            # Let the loop finish the drain it is in: cancelling it there drops the data that drain took
            # out of the page. It sees `closing` after its sleep.
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(asyncio.shield(self.task), timeout=self._poll() + DRAIN_TIMEOUT + 1.0)
            if not self.task.done():
                self.task.cancel()
                with contextlib.suppress(BaseException):
                    await self.task
        if self.ctx is not None:
            try:
                reply = await self._eval(STOP_JS, DRAIN_TIMEOUT)
                if not reply.get("gone"):
                    self._take(reply)
            except Exception:  # noqa: BLE001
                pass
        self._end_segment("the recording stopped")

    def close_files(self) -> None:
        """Without an event loop (server exit): keep what was drained."""
        self.closing = True
        self._end_segment("the recording stopped")

    def discard(self) -> None:
        self.close_files()
        for seg in self.segments:
            with contextlib.suppress(OSError):
                seg.tmp.unlink()

    # the file ---------------------------------------------------------------------------------
    def _keep_beside(self, seg: Segment, index: int, alone: bool) -> Optional[Path]:
        stem = self.path.stem
        names = [f"{stem}.audio.webm"] if alone else []
        names += [f"{stem}.audio-{index}.webm"] + [f"{stem}.audio-{index}-{n}.webm" for n in range(2, 50)]
        for name in names:
            target = self.path.with_name(name)
            if target.exists() or target.is_symlink():
                continue
            try:
                os.link(seg.tmp, target)       # fails rather than replace a file that appeared meanwhile
                seg.tmp.unlink()
                return target
            except FileExistsError:
                continue
            except OSError:
                with contextlib.suppress(OSError):
                    os.replace(seg.tmp, target)
                    return target
                return None
        return None

    def finish(self, video: Path, t0: Optional[float], duration: float) -> tuple[dict, list[str]]:
        """Put the sound into the published video, or keep it beside it. Runs in a worker thread
        after the video was published. Returns (the result's `audio`, notes)."""
        notes: list[str] = []
        self.close_files()
        segs = [s for s in self.segments if s.bytes > 0]
        for s in self.segments:
            if s.bytes == 0:
                with contextlib.suppress(OSError):
                    s.tmp.unlink()
        ff = ffmpeg_path()
        base0 = t0 if t0 is not None else (segs[0].start if segs else 0.0)
        info: dict[str, Any] = {
            "enabled": True, "merged": False, "segments": len(segs),
            "ffmpeg": bool(ff),
            "segment_log": [{"starts_at_s": round(s.start - base0, 2),
                             "seconds_about": round(max(0.0, (s.last_data or s.start) - s.start), 1),
                             "bytes": s.bytes, "ended": s.ended} for s in segs[:SEGMENT_LOG_CAP]],
        }
        if self.errors:
            info["errors"] = list(self.errors)
        if not segs:
            notes.append("no sound was captured: " + ("; ".join(self.errors) if self.errors else
                         "the recorder in the page gave no data"))
            return info, notes
        if len(self.segments) > 1:
            notes.append(f"the sound was captured in {len(segs)} part(s), one per page: each navigation ends "
                         "the page's recorder and a new one starts on the next page, so up to about a second "
                         "around each navigation has no sound")
        if ff:
            try:
                # private_staging publishes the merged file at the video's path only when ffmpeg
                # succeeded and wrote something; on an error it removes it and the video stays.
                with private_staging(video) as tmp:
                    run = subprocess.run(merge_command(ff, video, [(s.tmp, s.start - base0) for s in segs],
                                                       duration, tmp),
                                         capture_output=True, text=True, timeout=max(120.0, duration * 4))
                    if run.returncode != 0:
                        raise RuntimeError(f"ffmpeg exited {run.returncode}: {_last_line(run.stderr)}")
                info["merged"] = True
            except Exception as exc:  # noqa: BLE001
                notes.append(f"the sound could not be merged into the MP4 ({exc}); it is kept beside it")
            if info["merged"]:
                for s in segs:
                    with contextlib.suppress(OSError):
                        s.tmp.unlink()
                level = sound_level(ff, video)
                info["max_volume_db"] = None if level is None else (round(level, 1) if level != float("-inf")
                                                                    else "-inf")
                if level is None:
                    notes.append("the sound's level could not be measured")
                elif level <= SILENT_DB:
                    notes.append(f"the sound in the file is silent (loudest {info['max_volume_db']} dB): the page "
                                 "played nothing while it was recorded, or its sound did not reach the capture")
                return info, notes
        else:
            notes.append(f"ffmpeg was not found, so the sound is kept as separate .webm file(s) beside the MP4; "
                         f"{install_hint()}")
        kept = []
        for i, s in enumerate(segs, 1):
            target = self._keep_beside(s, i, alone=len(segs) == 1)
            if target is None:
                notes.append(f"part {i} of the sound could not be kept beside the video")
                with contextlib.suppress(OSError):
                    s.tmp.unlink()
                continue
            s.kept = target
            kept.append({"path": str(target), "starts_at_s": round(s.start - base0, 2), "bytes": s.bytes})
        info["files"] = kept
        if kept:
            notes.append("each sound file starts at the video time given by its starts_at_s")
        return info, notes
