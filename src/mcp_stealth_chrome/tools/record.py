"""record_start and record_stop: the active tab as an MP4 with tutorial annotations.

The engine is recording.py; this module is the two tool surfaces.
"""
from __future__ import annotations

import json
from typing import Literal, Optional

from .. import recording as _rec
from .. import recording_audio as _audio
from ..helpers import err, ok
from .._app import mcp
from ..state import BrowserState


@mcp.tool()
async def record_start(
    fps: int = 10,
    max_width: int = 1280,
    annotate: bool = True,
    max_seconds: float = 300,
    filename: Optional[str] = None,
    max_idle: Optional[float] = None,
    captions: Literal["below", "over", "off"] = "below",
    audio: bool = False,
) -> str:
    """Start recording the active tab as an MP4, for a tutorial or a bug report.

    Call it before the first step and call record_stop at the end. It records the tab that is
    active now, even if you switch tabs later; one recording per browser instance, and starting a
    second one is an error that names the first. The file goes to the recordings folder in the
    data folder (mode 0600; filename picks the name, it must be a plain name ending .mp4).

    fps: 1 to 30 (default 10); the file has a constant rate, and a picture the page did not change
        is repeated. Chrome sends at most about 25 frames a second (a playing video, headless), so 30
        repeats some. max_width: widest frame, 320 to 3840 (default 1280); a frame is never wider than the
        page's pixels. For a 1920x1080 page launch with window_width=1920, window_height=1168: the window
        keeps about 87 px for its own bar, headless too (1080 gave a 992 px page). For sharper text launch
        headless with extra_args=["--force-device-scale-factor=2"] (a headed window on a Retina screen
        already draws at 2x) and set max_width to the page's width times 2, or 1920 for a smaller file.
        At 3840 wide a playing video drops frames (the result counts them). max_seconds: the recording
        stops and saves itself at this length (default 300, at most 1800).
    max_idle: seconds of a still picture the video keeps (default 2.0, and 0 with audio; 0 keeps real
        time, else 0.5 to 60). An agent thinks for seconds between steps; any stretch with no click ring, no new caption and
        no real change of the picture longer than this is shortened to it. A blinking text caret is not
        a change. The result says how much was cut (idle_cut_s, idle_cuts) and the session's real length
        (session_s) against the video's (duration_s).
    annotate: draws on the frames in the server, never in the page: an orange ring where the agent
        presses and a caption for each action, in a strip added below the page so it never covers it ("Click \"Sign in\"", "Type into Email: john@...",
        "Open example.com/signup"). A password field, or a field with a secret name or a card or code
        field, shows no value, and so does a field the server could not read. The video still shows
        whatever the page itself shows, so a secret the page displays is in the file. Captions use
        plain ASCII letters.
    captions: where the captions go when annotate is on. "below" (default): a strip added below the
        page, so the file is taller than the page and nothing is covered. "over": a bar over the page's
        bottom rows, only while a caption shows; the file is the page's size, and the bar can hide what
        is at the bottom of the page then. "off": no captions and no strip; the click rings stay.
    audio: also record the tab's sound (default false). Needs a browser launched with
        browser_launch(record_audio=True) (or spawn_browser(record_audio=True)) and not muted, and keeps real
        time (max_idle 0). It uses Chrome's own tab capture, started in an isolated world the page's scripts
        cannot see; video with DRM is captured too. While it records, the sound does not play on the
        speakers. Each navigation ends the page's recorder and a new one starts on the next page, so about a
        second around a navigation has no sound. Starting it gives the page a user activation, as a click
        would. With ffmpeg installed, record_stop puts the sound into the MP4; without it the sound is kept as
        .webm file(s) beside the MP4 and the result says how to install ffmpeg. The result says whether the
        capture started (audio.armed) and why not.

    The result says whether a first frame arrived. The file is written when record_stop runs, or
    when the browser is closed, or at max_seconds.
    """
    try:
        browser = BrowserState.browser
        if browser is None or not BrowserState.is_up():
            return err("record_start: no browser is running; call browser_launch first")
        tab = BrowserState.active_tab()
        rec = await _rec.start(tab, fps=fps, max_width=max_width, annotate=annotate,
                               max_seconds=max_seconds, filename=filename, max_idle=max_idle, captions=captions,
                               audio=audio)
        out = {
            "recording": True, "path": str(rec.path), "fps": rec.fps, "max_width": rec.max_width,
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


@mcp.tool()
async def record_stop() -> str:
    """Stop the recording, write the MP4 and say what it holds.

    Returns JSON: path, bytes, codec (h264 as avc1 where this machine can write it, else mp4v),
    fps, duration_s (the video), session_s (real time), idle_cut_s, idle_cuts, frames_received, frames_written (repeats included), frames_dropped, the longest
    gap with no real change of the picture, annotations drawn, the start and end URL of the recorded tab, and notes
    (the tab closed, frames stopped, the limit was hit). With audio: audio.merged (the sound is in the MP4),
    audio.files (kept beside it, each with starts_at_s, when ffmpeg is missing or the merge failed),
    audio.max_volume_db, and a note when the sound is silent. The file is read back before the result
    says it is readable. With no frame at all it is an error and no file is left. After a recording
    that stopped by itself (max_seconds, or the browser closed) it returns that result once.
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
