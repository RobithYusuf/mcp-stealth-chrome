"""record_start(method="tab_capture"): the tab's picture, and its sound, encoded by Chrome itself.

Chrome's tab capture (`getDisplayMedia({preferCurrentTab})`, as for the sound in recording_audio.py)
runs in an isolated world of the recorded tab, and a MediaRecorder there writes H.264 (with AAC when
the sound is on) in fragmented MP4, which a poller drains into a private file. Measured against the
screencast that `method="screencast"` uses: 59 frames a second at 3840x2160 where the screencast
stopped at 25.6, and the sound sits in the same file (0.09 to 0.13 s behind the picture, steady across a
navigation; the screencast's separate sound measured 0.05 to 0.09).

What it gives up: no click ring or caption (the frames never pass through the server), real time
only (no idle cuts), and a browser launched with record_audio=True. A cross-document navigation ends
the page's recorder like the sound's, so each page is a part: with ffmpeg the parts are joined into
one MP4 (the moment between them is not in it), without it they are kept as separate MP4 files.
See docs/agents/recording.md.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import recording as _rec
from . import recording_audio as _audio
from .helpers import _private_sibling, private_staging, target_key
from .state import BrowserState

DEFAULT_FPS = 60
MAX_FPS = 60
POLL_SECONDS = 0.25          # a video's data is megabytes a second: drained more often than the sound
KEYFRAME_MS = 500            # MediaRecorder hands over MP4 a fragment at a time, and a fragment ends at a
                             # keyframe: 1.7 s apart by default, so a navigation could lose 1.7 s
BITS_PER_PIXEL = 0.12        # per pixel per frame: 15 Mbit/s at 1920x1080x60, 60 at 3840x2160x60
MIN_BPS, MAX_BPS = 2_000_000, 80_000_000
PART_LOG_CAP = 50
_KEY = _audio._KEY

_VIDEO_ARM_JS = """(async () => {
  if (globalThis.%(key)s) return JSON.stringify({error: 'already armed in this document'});
  if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia)
    return JSON.stringify({error: 'this page cannot capture (not a secure context: an http page other than localhost)'});
  const types = %(types)s;
  const mime = types.find(t => MediaRecorder.isTypeSupported(t));
  if (!mime) return JSON.stringify({error: 'this Chrome cannot record H.264 in MP4 (' + types.join(', ') + ')'});
  // The page's own pixels, never more: Chrome scales a tab capture up to whatever size it is given
  // (a 1920x1080 page came as 3840x2160 under width {max: 3840}). Even sizes, as H.264 wants, and the
  // page's shape kept, as Chrome keeps it: a 1280x721 page comes as 1278x720, so that is what is asked.
  const dpr = window.devicePixelRatio || 1;
  const pw = Math.max(2, Math.round(innerWidth * dpr)), ph = Math.max(2, Math.round(innerHeight * dpr));
  const k = Math.min(1, %(width)d / pw);
  const th = Math.max(2, Math.floor(ph * k / 2) * 2);
  const tw = Math.max(2, Math.floor(pw * th / ph / 2) * 2);
  let s;
  try {
    s = await navigator.mediaDevices.getDisplayMedia({preferCurrentTab: true, selfBrowserSurface: 'include',
      video: {frameRate: {ideal: %(fps)d, max: %(fps)d}, width: {ideal: tw, max: tw}, height: {ideal: th, max: th},
              resizeMode: 'crop-and-scale'},
      audio: %(audio)s});
  } catch (e) { return JSON.stringify({error: String((e && e.name) || e) + ': ' + String((e && e.message) || '')}); }
  const fail = (why) => { s.getTracks().forEach(t => t.stop()); return JSON.stringify({error: why}); };
  const v = s.getVideoTracks()[0];
  const a = s.getAudioTracks();
  if (!v) return fail('the tab capture came without a picture');
  if (%(sound)s && !a.length) return fail('the tab capture came without an audio track');
  const set = v.getSettings();
  const bps = Math.round(Math.min(%(maxbps)d, Math.max(%(minbps)d,
    (set.width || 1280) * (set.height || 720) * (set.frameRate || %(fps)d) * %(bpp)s)));
  let rec;
  try {
    rec = new MediaRecorder(new MediaStream(%(sound)s ? [v, a[0]] : [v]), {mimeType: mime, videoBitsPerSecond: bps,
      audioBitsPerSecond: 160000, videoKeyFrameIntervalDuration: %(keyframe)d});
  } catch (e) { return fail('MediaRecorder: ' + String((e && e.message) || e)); }
  const st = {rec: rec, track: v, stream: s, chunks: [], err: ''};
  rec.ondataavailable = e => { if (e.data && e.data.size) st.chunks.push(e.data); };
  rec.onerror = e => { st.err = String((e && e.error) || e); };
  globalThis.%(key)s = st;
  const started = new Promise(r => { rec.onstart = () => r(Date.now() / 1000); });
  rec.start(%(slice)d);
  return JSON.stringify({t: await started, mime: mime, width: set.width, height: set.height, fps: set.frameRate, bps: bps,
                         page: [pw, ph]});
})()"""

_SOUND = ("{suppressLocalAudioPlayback: true, echoCancellation: false, noiseSuppression: false, "
          "autoGainControl: false, channelCount: 2}")


def video_arm_js(fps: int, max_width: int, sound: bool) -> str:
    """The script that arms the recorder in a document: picture at up to `fps` and `max_width`,
    with the tab's sound when `sound`. AAC first (QuickTime plays it); Opus where Chrome has no
    AAC encoder, which the join turns into AAC."""
    types = (["video/mp4;codecs=avc1.640034,mp4a.40.2", "video/mp4;codecs=avc1.640034,opus"] if sound
             else ["video/mp4;codecs=avc1.640034"])
    return _VIDEO_ARM_JS % {"key": _KEY, "types": json.dumps(types), "fps": int(fps), "width": int(max_width),
                            "audio": _SOUND if sound else "false", "sound": "true" if sound else "false",
                            "maxbps": MAX_BPS, "minbps": MIN_BPS, "bpp": repr(BITS_PER_PIXEL),
                            "keyframe": KEYFRAME_MS, "slice": _audio.TIMESLICE_MS}


def join_command(ffmpeg: str, parts: list[Path], out: Path, listing: Optional[Path] = None,
                 aac: bool = True) -> list[str]:
    """ffmpeg arguments that make one MP4 of the parts, streams copied (nothing re-encoded) except a
    sound that is not AAC yet. One part is only rewritten (index at the front); several are joined
    in order with the concat demuxer, whose list is `listing`."""
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-y"]
    if len(parts) == 1:
        cmd += ["-i", str(parts[0])]
    else:
        if listing is None:
            raise ValueError("several parts need a listing file")
        cmd += ["-f", "concat", "-safe", "0", "-i", str(listing)]
    cmd += ["-map", "0", "-c", "copy"] if aac else ["-map", "0", "-c:v", "copy", "-c:a", "aac", "-b:a", _audio.AUDIO_BITRATE]
    cmd += ["-movflags", "+faststart", "-f", "mp4", str(out)]
    return cmd


def concat_listing(parts: list[Path]) -> str:
    """The concat demuxer's list: one quoted path a line, a quote inside a name escaped."""
    return "".join("file '" + str(p).replace("'", "'\\''") + "'\n" for p in parts)


def probe_file(path: Path, ffmpeg: Optional[str]) -> dict:
    """What the file holds: width, height, frames, seconds, whether it has sound, readable. ffprobe when
    ffmpeg is installed (it sits beside it), else OpenCV."""
    info: dict[str, Any] = {"readable": False, "width": 0, "height": 0, "frames": None, "seconds": 0.0, "sound": None}
    probe = None
    if ffmpeg:
        candidate = Path(ffmpeg).with_name("ffprobe.exe" if ffmpeg.lower().endswith(".exe") else "ffprobe")
        probe = str(candidate) if candidate.exists() else None
    if probe:
        try:
            run = subprocess.run([probe, "-v", "error", "-count_packets", "-show_entries",
                                  "format=duration:stream=codec_type,width,height,nb_read_packets", "-of", "json",
                                  str(path)], capture_output=True, text=True, timeout=120)
            data = json.loads(run.stdout or "{}")
            streams = data.get("streams") or []
            video = next((s for s in streams if s.get("codec_type") == "video"), None)
            info["sound"] = any(s.get("codec_type") == "audio" for s in streams)
            if video is not None:
                info.update(width=int(video.get("width") or 0), height=int(video.get("height") or 0),
                            frames=int(video["nb_read_packets"]) if str(video.get("nb_read_packets", "")).isdigit() else None,
                            seconds=float((data.get("format") or {}).get("duration") or 0.0))
        except Exception:  # noqa: BLE001 - OpenCV below still says whether it reads
            pass
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        try:
            if cap.isOpened():
                ok, _frame = cap.read()
                info["readable"] = bool(ok)
                if not info["width"]:
                    info["width"] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                    info["height"] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                if info["frames"] is None:
                    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    rate = float(cap.get(cv2.CAP_PROP_FPS) or 0)
                    info["frames"] = count or None
                    if not info["seconds"] and count and rate:
                        info["seconds"] = count / rate
        finally:
            cap.release()
    except Exception:  # noqa: BLE001
        pass
    return info


# ── the capture ───────────────────────────────────────────────────────────────────────────────

@dataclass
class VideoCapture(_audio.AudioCapture):
    """The sound's capture, recording the picture too: one H.264 MP4 part per document."""
    fps: int = DEFAULT_FPS
    max_width: int = _rec.MAX_WIDTH
    sound: bool = False
    mime: str = ""
    width: int = 0
    height: int = 0
    frame_rate: float = 0.0
    bps: int = 0
    page: tuple = (0, 0)

    def _arm_js(self) -> str:
        return video_arm_js(self.fps, self.max_width, self.sound)

    def _part_name(self, number: int) -> Path:
        return self.path.with_name(f"{self.path.stem}.part-{number}.mp4")

    def _on_armed(self, reply: dict) -> None:
        self.mime = str(reply.get("mime") or self.mime)
        self.width = int(reply.get("width") or self.width or 0)
        self.height = int(reply.get("height") or self.height or 0)
        self.frame_rate = float(reply.get("fps") or self.frame_rate or 0)
        self.bps = int(reply.get("bps") or self.bps or 0)
        page = reply.get("page")
        if isinstance(page, list) and len(page) == 2:
            self.page = (int(page[0]), int(page[1]))

    def _poll(self) -> float:
        return POLL_SECONDS

    def _what(self) -> str:
        return "the picture"

    @property
    def bytes_so_far(self) -> int:
        return sum(s.bytes for s in self.segments)


# ── the recording ─────────────────────────────────────────────────────────────────────────────

class TabRecording:
    """One recording of a tab through Chrome's tab capture. It answers what the close paths, the
    caption hooks and record_stop ask of recording.Recording (finish, finish_sync, annotate, ...)."""

    method = "tab_capture"
    annotate = False
    caption_mode = "off"
    max_idle = 0.0
    load_s = 0.0
    audio = None                   # the screencast's separate sound; here the sound is in the recorder
    audio_armed = False

    def __init__(self, *, browser: Any, tab: Any, session_key: str, instance_id: str, path: Path,
                 fps: int, max_width: int, sound: bool, max_seconds: float) -> None:
        self.browser, self.tab = browser, tab
        self.tab_key = target_key(tab)
        self.session_key, self.instance_id = session_key, instance_id
        self.path = path
        self.fps, self.max_width, self.sound, self.max_seconds = fps, max_width, sound, max_seconds
        self.capture = VideoCapture(tab=tab, path=path, fps=fps, max_width=max_width, sound=sound)
        self.started = time.monotonic()
        self.start_url = ""
        self.end_url = ""
        self.closing = False
        self.stop_reason = ""
        self.notes: list[str] = []
        self.result: Optional[dict] = None
        self._finish_task: Optional[asyncio.Future] = None
        self._limit_task: Optional[asyncio.Future] = None

    @property
    def received(self) -> int:
        return self.capture.bytes_so_far

    def progress(self) -> str:
        return (f"{self.capture.bytes_so_far / 1e6:.1f} MB in {len(self.capture.segments)} part(s) so far, "
                "method=tab_capture")

    async def finish(self, reason: str) -> dict:
        if self._finish_task is None:
            self._finish_task = asyncio.ensure_future(self._finish(reason))
        return await asyncio.shield(self._finish_task)

    async def _finish(self, reason: str) -> dict:
        self.stop_reason = reason
        if self._limit_task is not None and reason != "max_seconds":
            self._limit_task.cancel()
        end_t = time.monotonic()
        await self.capture.stop()          # the recorder's last data first
        self.closing = True
        self.end_url = await _rec.url_now(self.tab)
        result = await asyncio.to_thread(self._publish, end_t)
        self._done(result, reason)
        return result

    def finish_sync(self, reason: str) -> dict:
        """The server is exiting, with no event loop: keep what was drained."""
        self.stop_reason = reason
        self.closing = True
        result = self._publish(time.monotonic())
        self._done(result, reason)
        return result

    def _done(self, result: dict, reason: str) -> None:
        self.result = result
        with _rec._LOCK:
            if _rec._ACTIVE.get(id(self.browser)) is self:
                _rec._ACTIVE.pop(id(self.browser), None)
            if reason != "record_stop":
                _rec._FINISHED[(self.session_key, self.instance_id)] = result

    async def _watch_limit(self) -> None:
        await _rec.watch_limit(self)

    # the file ---------------------------------------------------------------------------------
    def _keep(self, seg: Any, number: int) -> Optional[Path]:
        """A part published as it was recorded: the first at the path, the others beside it."""
        names = [self.path] if number == 1 else []
        names += [self.path.with_name(f"{self.path.stem}.part-{number}.mp4")]
        names += [self.path.with_name(f"{self.path.stem}.part-{number}-{n}.mp4") for n in range(2, 50)]
        for target in names:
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

    def _publish(self, end_t: float) -> dict:
        cap = self.capture
        cap.close_files()
        notes = list(self.notes)
        base: dict[str, Any] = {"method": self.method, "stopped_by": self.stop_reason,
                                "start_url": self.start_url or None, "end_url": self.end_url or None,
                                "fps": self.fps}
        parts = [s for s in cap.segments if s.bytes > 0]
        for s in cap.segments:
            if s.bytes == 0:
                with contextlib.suppress(OSError):
                    s.tmp.unlink()
        if not parts:
            why = "; ".join(cap.errors) if cap.errors else "the tab capture gave no data"
            base.update({"ok": False, "error": f"nothing was recorded: {why}; no file was written"})
            return base
        ff = _audio.ffmpeg_path()
        aac = "mp4a" in cap.mime or not self.sound
        joined = False
        found: Optional[dict] = None
        if ff:
            listing = None
            try:
                if len(parts) > 1:
                    fd, listing = _private_sibling(self.path.with_name(f"{self.path.stem}.parts.txt"))
                    with os.fdopen(fd, "w") as handle:
                        handle.write(concat_listing([s.tmp for s in parts]))
                seconds = max(60.0, (end_t - self.started) * 2)
                # private_staging publishes the joined file only when ffmpeg succeeded and wrote it.
                with private_staging(self.path) as tmp:
                    run = subprocess.run(join_command(ff, [s.tmp for s in parts], tmp, listing, aac=aac),
                                         capture_output=True, text=True, timeout=seconds)
                    if run.returncode != 0:
                        raise RuntimeError(f"ffmpeg exited {run.returncode}: {_audio._last_line(run.stderr)}")
                    # An exit code of 0 is not proof: the joined file replaces Chrome's parts only when it reads
                    # back as video (a wrapper that wrote 3 bytes and exited 0 was published as a success).
                    found = probe_file(tmp, ff)
                    if not found["readable"]:
                        raise RuntimeError("ffmpeg exited 0 but its file does not read back as video")
                joined = True
                for s in parts:
                    with contextlib.suppress(OSError):
                        s.tmp.unlink()
            except Exception as exc:  # noqa: BLE001
                found = None
                notes.append(f"the recording could not be finished with ffmpeg ({exc}); it is kept as Chrome "
                             "wrote it")
            finally:
                if listing is not None:
                    with contextlib.suppress(OSError):
                        listing.unlink()
        files: list[dict] = []
        if not joined:
            for i, s in enumerate(parts, 1):
                target = self._keep(s, i)
                if target is None:
                    notes.append(f"part {i} of the recording could not be kept")
                    with contextlib.suppress(OSError):
                        s.tmp.unlink()
                    continue
                files.append({"path": str(target), "starts_at_s": round(s.start - self.started, 2),
                              "bytes": s.bytes})
            if not files or Path(files[0]["path"]) != self.path:
                base.update({"ok": False, "error": "the recording was made but could not be published at "
                                                   f"{self.path}", "files": files})
                return base
            if len(files) > 1:
                notes.append(f"the {len(files)} parts (one per page) are separate MP4 files: the first at the path, "
                             "the others beside it (files). " + (_audio.install_hint("to get them joined in one file")
                                                                   if not ff else ""))
            if self.sound and not aac:
                notes.append("the sound is Opus, which QuickTime does not play; "
                             + _audio.install_hint("to get it as AAC"))
        lost = len(parts) - len(files) if not joined else 0
        if found is None:
            found = probe_file(self.path, ff)
        size = self.path.stat().st_size if self.path.exists() else 0
        if not found["readable"]:
            # The file is left where it is for a person to look at, but this is not a recording that plays.
            others = [f["path"] for f in files[1:]]
            base.update({"ok": False, "path": str(self.path), "bytes": size, "files": files or None,
                         "error": (f"the recording was written to {self.path} ({size} bytes) but it does not read back "
                                   "as video (OpenCV could not read a frame), so it may not play"
                                   + (f"; the other parts are {', '.join(others)}" if others else "")
                                   + (f"; {'; '.join(cap.errors)}" if cap.errors else ""))})
            return base
        session = end_t - self.started
        seconds = float(found["seconds"] or 0.0)
        frames = found["frames"]
        if lost:
            notes.insert(0, f"{lost} of the {len(parts)} parts could not be kept: the pages they recorded are not in "
                            "any file (files lists the parts that were kept)")
        if len(parts) > 1 and joined:
            first = parts[0].start - self.started
            missing = max(0.0, session - first - seconds)
            notes.append(f"the picture was captured in {len(parts)} parts, one per page: each navigation ends the "
                         f"page's recorder and a new one starts on the next page. They are joined in order; about "
                         f"{missing:.1f} s around the navigations is not in the file")
        if self.stop_reason == "max_seconds":
            notes.append(f"the recording stopped by itself at max_seconds={self.max_seconds:g}")
        elif self.stop_reason in _rec._ENDED_BY:
            notes.append(f"the recording was ended because {_rec._ENDED_BY[self.stop_reason]}")
        if cap.errors:
            notes.extend(f"capture: {e}" for e in cap.errors)
        measured = round(frames / seconds, 1) if frames and seconds > 0 else None
        if measured is not None and measured < self.fps * 0.8:
            notes.append(f"the file has {measured} frames a second where {self.fps} were asked: Chrome captures a "
                         "frame when the page paints one, so a page that changes less often, or a machine that "
                         "cannot keep up, gives fewer")
        sound: dict[str, Any] = {"enabled": self.sound}
        if self.sound:
            sound.update({"merged": bool(found["sound"]) if found["sound"] is not None else True,
                          "codec": "aac" if (joined or aac) else "opus", "in_recording": True})
            if ff:
                level = _audio.sound_level(ff, self.path)
                sound["max_volume_db"] = None if level is None else (round(level, 1) if level != float("-inf")
                                                                     else "-inf")
                if level is not None and level <= _audio.SILENT_DB:
                    notes.append(f"the sound in the file is silent (loudest {sound['max_volume_db']} dB): the page "
                                 "played nothing while it was recorded, or its sound did not reach the capture")
            if found["sound"] is False:
                notes.append("the file has no sound stream although audio=True")
        base.update({
            "ok": True, "path": str(self.path), "bytes": size, "codec": "h264", "fps": self.fps,
            "fps_in_file": measured, "width": found["width"] or cap.width, "height": found["height"] or cap.height,
            "duration_s": round(seconds, 2), "session_s": round(session, 2), "max_idle": 0.0,
            "idle_cut_s": 0.0, "idle_cuts": 0, "frames_in_file": frames, "readable": found["readable"],
            "bitrate_asked_bps": cap.bps or None,
            "parts": len(parts), "parts_lost": lost,
            "part_log": [{"starts_at_s": round(s.start - self.started, 2),
                          "seconds_about": round(max(0.0, (s.last_data or s.start) - s.start), 1),
                          "bytes": s.bytes, "ended": s.ended} for s in parts[:PART_LOG_CAP]],
            "joined_by_ffmpeg": joined,
            "annotations": {"enabled": False, "captions_mode": "off", "click_rings": 0, "captions": 0, "log": []},
            "audio": sound,
            "notes": notes,
        })
        if lost:
            base["warning"] = f"incomplete: {lost} of {len(parts)} part(s) could not be kept"
        if not joined and len(parts) > 1:
            base["files"] = files
        return base


# ── start ─────────────────────────────────────────────────────────────────────────────────────

async def start(tab: Any, *, fps: Optional[int], max_width: Optional[int], annotate: Optional[bool],
                max_seconds: float, filename: Optional[str], max_idle: Optional[float],
                audio: bool) -> TabRecording:
    browser = BrowserState.browser
    with _rec._LOCK:
        running = _rec.active_for(browser)
    if running is not None:
        raise _rec.RecordingError(f"{_rec.describe_active(running)}. record_stop ends it and returns the file.")
    fps = DEFAULT_FPS if fps is None else fps
    if not isinstance(fps, int) or isinstance(fps, bool) or not 1 <= fps <= MAX_FPS:
        raise _rec.RecordingError(f"fps must be a whole number from 1 to {MAX_FPS}, not {fps!r}")
    max_width = _rec.MAX_WIDTH if max_width is None else max_width
    if (not isinstance(max_width, int) or isinstance(max_width, bool)
            or not _rec.MIN_WIDTH <= max_width <= _rec.MAX_WIDTH):
        raise _rec.RecordingError(f"max_width must be from {_rec.MIN_WIDTH} to {_rec.MAX_WIDTH}, not {max_width!r}")
    if (isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float))
            or not 1 <= max_seconds <= _rec.HARD_MAX_SECONDS):
        raise _rec.RecordingError(f"max_seconds must be from 1 to {_rec.HARD_MAX_SECONDS:g} (the hard limit), "
                                  f"not {max_seconds!r}")
    if annotate:
        raise _rec.RecordingError(
            'method="tab_capture" cannot draw click rings or captions: Chrome encodes its frames itself and they '
            'never pass through the server. For a tutorial with rings and captions use method="screencast" (up to '
            "60 frames a second at 1920 wide); nothing was recorded")
    if max_idle is not None and max_idle != 0:
        raise _rec.RecordingError('method="tab_capture" keeps real time: Chrome writes the file as it goes, so idle '
                                  "stretches cannot be cut. Leave max_idle out or pass 0; nothing was recorded")
    refusal = _audio.capture_refusal(browser, 'method="tab_capture"', sound=bool(audio))
    if refusal:
        raise _rec.RecordingError(refusal + "; nothing was recorded")
    path = _rec.output_path(filename)
    if path.exists():
        raise _rec.RecordingError(f"{path} already exists; nothing was recorded. Pick another filename or delete it")
    rec = TabRecording(browser=browser, tab=tab, session_key=BrowserState.session_key(),
                       instance_id=BrowserState.current_instance_id, path=path, fps=fps, max_width=max_width,
                       sound=bool(audio), max_seconds=float(max_seconds))
    rec.start_url = await _rec.url_now(tab)
    with _rec._LOCK:
        _rec._ACTIVE[id(browser)] = rec
        _rec._FINISHED.pop((rec.session_key, rec.instance_id), None)
    try:
        armed = await rec.capture.arm()
    except BaseException:
        armed = False
    if not armed:
        rec.capture.discard()
        with _rec._LOCK:
            _rec._ACTIVE.pop(id(browser), None)
        why = "; ".join(rec.capture.errors) or "the capture did not start"
        raise _rec.RecordingError(f"the tab capture did not start: {why}; nothing was recorded")
    rec.capture.start_loop()
    rec._limit_task = asyncio.ensure_future(rec._watch_limit())
    return rec
