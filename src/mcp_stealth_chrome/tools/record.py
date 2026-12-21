"""record_start and record_stop: the active tab as an MP4 with tutorial annotations.

The engines are recording.py (the screencast, with rings and captions) and recording_tab.py (Chrome's
own tab capture, up to 60 frames a second at 4K); this module is the two tool surfaces.
"""
from __future__ import annotations

import json
from typing import Literal, Optional

from .. import recording as _rec
from .. import recording_audio as _audio
from .. import recording_tab as _tab
from ..helpers import err, ok
from .._app import mcp
from ..state import BrowserState


@mcp.tool()
async def record_start(
    fps: Optional[int] = None,
    max_width: Optional[int] = None,
    annotate: Optional[bool] = None,
    max_seconds: float = 300,
    filename: Optional[str] = None,
    max_idle: Optional[float] = None,
    captions: Literal["below", "over", "off"] = "below",
    audio: bool = False,
    method: Literal["screencast", "tab_capture"] = "screencast",
) -> str:
    """Record the active tab as an MP4; call record_stop to write it (also written at browser close or max_seconds).
    One recording per instance; it stays on the tab that was active at the start.

    method: "screencast" (default: the server draws click rings and captions, cuts idle time) or "tab_capture"
    (Chrome encodes, up to 60 fps at 4K, keeps real time, no rings or captions; needs a browser launched with
    record_audio=True; each navigation starts a new part, joined by ffmpeg).
    fps: 1-60 (default 10 screencast, 60 tab_capture). max_width: 320-3840 (default 1280 / 3840).
    max_seconds: auto stop (default 300, at most 1800). filename: plain name ending .mp4.
    max_idle: seconds of still picture kept (default 2.0, 0 = real time; 0 with audio).
    annotate: screencast only, default on; draws rings and captions on the frames, never in the page. Secret
    fields show no value, but whatever the page displays is in the video.
    captions: "below" (default), "over" or "off" (rings stay).
    audio: record the tab's sound too; screencast needs record_audio=True and keeps real time, and the sound
    does not play on the speakers meanwhile. Without ffmpeg the sound stays in separate files.

    The result says whether a first frame arrived and audio started. The video is in the recordings folder.

    More: tool_help("record_start")
    """
    try:
        browser = BrowserState.browser
        if browser is None or not BrowserState.is_up():
            return err("record_start: no browser is running; call browser_launch first")
        tab = BrowserState.active_tab()
        if method == "tab_capture":
            return _tab_start_result(await _tab.start(tab, fps=fps, max_width=max_width, annotate=annotate,
                                                      max_seconds=max_seconds, filename=filename,
                                                      max_idle=max_idle, audio=audio))
        if method != "screencast":
            return err(f'record_start: method must be "screencast" or "tab_capture", not {method!r}')
        fps = _rec.DEFAULT_FPS if fps is None else fps
        max_width = _rec.DEFAULT_MAX_WIDTH if max_width is None else max_width
        annotate = True if annotate is None else annotate
        rec = await _rec.start(tab, fps=fps, max_width=max_width, annotate=annotate,
                               max_seconds=max_seconds, filename=filename, max_idle=max_idle, captions=captions,
                               audio=audio)
        out = {
            "recording": True, "method": "screencast", "path": str(rec.path), "fps": rec.fps,
            "max_width": rec.max_width,
            "annotate": rec.annotate, "captions": rec.caption_mode if rec.annotate else "off",
            "max_idle": rec.max_idle, "max_seconds": rec.max_seconds, "tab_url": rec.start_url,
            "first_frame_arrived": rec.received > 0,
            "note": "the file appears when record_stop runs, the browser closes, or max_seconds is reached",
        }
        if rec.load_s >= 1.0:
            out["video_library_load_s"] = round(rec.load_s, 1)
            out["note"] += (f"; the video library took {rec.load_s:.1f} s to load (its first load after an "
                            "install is slow), the only time it does in this server")
        if rec.received == 0:
            out["warning"] = ("no frame has arrived from the tab yet. Chrome sends frames only for a tab it is "
                              "painting; if the tab is in the background of a headed window, tab_focus it")
        if rec.fps > 30 and rec.max_width > 1920:
            out["note"] += (f"; above 1920 wide Chrome sends about 25 frames a second here, so fps={rec.fps} repeats "
                            'frames: method="tab_capture" records up to 60 at 3840 wide')
        if rec.audio is not None:
            ff = _audio.ffmpeg_path() is not None
            sound: dict = {"armed": rec.audio_armed, "ffmpeg": ff}
            if not rec.audio_armed:
                sound["error"] = "; ".join(rec.audio.errors) or "the capture did not start"
                sound["note"] = "the video is recording; a new page tries the sound again"
            sound["merge"] = ("record_stop puts the sound into the MP4" if ff else
                              "ffmpeg was not found: the sound will be kept as separate .webm file(s) beside the "
                              "MP4; " + _audio.install_hint())
            out["audio"] = sound
        return ok(json.dumps(out, indent=2))
    except _rec.RecordingError as exc:
        return err(f"record_start: {exc}")
    except Exception as exc:
        return err(f"record_start: {type(exc).__name__}: {exc}")


def _tab_start_result(rec: "_tab.TabRecording") -> str:
    cap = rec.capture
    ff = _audio.ffmpeg_path() is not None
    out: dict = {
        "recording": True, "method": "tab_capture", "path": str(rec.path), "fps": rec.fps, "max_width": rec.max_width,
        "capture": {"width": cap.width, "height": cap.height, "page_pixels": list(cap.page), "fps": cap.frame_rate,
                    "mime": cap.mime, "bitrate_asked_bps": cap.bps},
        "annotate": False, "captions": "off", "max_idle": 0.0, "max_seconds": rec.max_seconds,
        "tab_url": rec.start_url, "ffmpeg": ff,
        "note": ("Chrome records the tab itself; the file appears when record_stop runs, the browser closes, or "
                 "max_seconds is reached. Each navigation starts a new part"
                 + (", joined at the end." if ff else
                    "; without ffmpeg each part stays its own MP4: " + _audio.install_hint("to get them joined"))),
    }
    if rec.sound:
        out["audio"] = {"armed": True, "in_recording": True,
                        "codec": "aac" if "mp4a" in cap.mime else "opus"}
    return ok(json.dumps(out, indent=2))


@mcp.tool()
async def record_stop() -> str:
    """Stop the recording, write the MP4 and say what it holds.

    Returns JSON with path, duration_s, session_s, idle time cut, frames, notes and, with audio, audio.merged
    (false when ffmpeg is missing: files kept beside it). A file that does not read back, or no frame, is an
    error. After a recording that stopped by itself it returns that result once.

    More: tool_help("record_stop")
    """
    try:
        rec = _rec.active_for(BrowserState.browser)
        key = (BrowserState.session_key(), BrowserState.current_instance_id)
        if rec is None:
            finished = _rec.take_finished(*key)
            if finished is None:
                return err("record_stop: nothing is recording on this browser; record_start begins one")
            result = finished
        else:
            result = await rec.finish("record_stop")
            _rec.take_finished(*key)
        if not result.get("ok"):
            return err("record_stop: " + str(result.get("error")) + (" " + result["hint"] if result.get("hint") else ""))
        return ok(json.dumps(result, indent=2))
    except Exception as exc:
        return err(f"record_stop: {type(exc).__name__}: {exc}")
