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
    """Start recording the active tab as an MP4, for a tutorial or a bug report.

    Call it before the first step and call record_stop at the end. It records the tab that is
    active now, even if you switch tabs later; one recording per browser instance, and starting a
    second one is an error that names the first. The file goes to the recordings folder in the
    data folder (mode 0600; filename picks the name, it must be a plain name ending .mp4).

    method: "screencast" (default) or "tab_capture".
        "screencast": Chrome sends the server a picture each time the page changes, and the server writes
        the MP4, drawing the click rings and captions (annotate) and cutting idle time (max_idle). Up to 60
        frames a second at 1920 wide and below (a 60 fps video: 59.7 arrived); at 3840 wide Chrome sends
        only about 25 a second, so a higher fps repeats frames there.
        "tab_capture": Chrome encodes the tab itself (H.264, and AAC with audio=True, in one MP4). 59 frames
        a second at 3840x2160 and at 1920x1080 (measured on a 60 fps page; a playing 4K60 video gave 52), the sound from the same
        recorder (0.09 to 0.13 s behind the picture, steady), and video with DRM is captured too. It needs a browser launched with
        browser_launch(record_audio=True) (or spawn_browser), keeps real time, and draws no ring or caption
        (annotate=True is refused). Each navigation ends the page's recorder and the next page gets a new one:
        with ffmpeg installed the parts are joined in one MP4 and about half a second to a second around each
        navigation is missing; without ffmpeg each page is its own MP4. Starting it gives the page a user
        activation, as a click would. The file has as many frames as the page painted, up to fps
        (fps_in_file in the result): a still page gives few.
    fps: frames a second, 1 to 60. Default 10 for "screencast" (a constant rate: a picture the page did not
        change is repeated), 60 for "tab_capture".
    max_width: widest frame, 320 to 3840; a frame is never wider than the page's pixels. Default 1280 for
        "screencast", 3840 for "tab_capture" (the page's own size, never scaled up). For a 1920x1080 page
        launch with window_width=1920, window_height=1167: the window keeps 87 px for its own bar, headless
        too (1080 gave a 992 px page); 3840x2247 gives a 3840x2160 page. A page of odd height is recorded
        one row shorter, and with tab_capture also a pixel or two narrower (Chrome keeps its shape). For sharper text launch headless with
        extra_args=["--force-device-scale-factor=2"] (a headed window on a Retina screen already draws at 2x)
        and set max_width to the page's width times 2, or 1920 for a smaller file. max_seconds: the recording
        stops and saves itself at this length (default 300, at most 1800).
    max_idle: seconds of a still picture the video keeps (default 2.0, and 0 with audio; 0 keeps real
        time, else 0.5 to 60). An agent thinks for seconds between steps; any stretch with no click ring, no new caption and
        no real change of the picture longer than this is shortened to it. A blinking text caret is not
        a change. The result says how much was cut (idle_cut_s, idle_cuts) and the session's real length
        (session_s) against the video's (duration_s).
    annotate: "screencast" only (default on there, off for "tab_capture"). Draws on the frames in the
        server, never in the page: an orange ring where the agent
        presses and a caption for each action, in a strip added below the page so it never covers it ("Click \"Sign in\"", "Type into Email: john@...",
        "Open example.com/signup"). A password field, or a field with a secret name or a card or code
        field, shows no value, and so does a field the server could not read. The video still shows
        whatever the page itself shows, so a secret the page displays is in the file. Captions use
        plain ASCII letters.
    captions: where the captions go when annotate is on. "below" (default): a strip added below the
        page, so the file is taller than the page and nothing is covered. "over": a bar over the page's
        bottom rows, only while a caption shows; the file is the page's size, and the bar can hide what
        is at the bottom of the page then. "off": no captions and no strip; the click rings stay.
    audio: also record the tab's sound (default false). With "tab_capture" the sound is in the same
        recorder as the picture and in the MP4 without ffmpeg. With "screencast" it needs a browser launched with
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

    Returns JSON: method, path, bytes, codec (h264 as avc1 where this machine can write it, else mp4v),
    fps, duration_s (the video), session_s (real time), idle_cut_s, idle_cuts, frames_received, frames_written (repeats included), frames_dropped, the longest
    gap with no real change of the picture, annotations drawn, the start and end URL of the recorded tab, and notes
    (the tab closed, frames stopped, the limit was hit). With audio: audio.merged (the sound is in the MP4),
    audio.files (kept beside it, each with starts_at_s, when ffmpeg is missing or the merge failed),
    audio.max_volume_db, and a note when the sound is silent. With method="tab_capture": fps_in_file (the
    frames the page painted, up to fps), parts and part_log (one per page), joined_by_ffmpeg, files when
    the parts are separate MP4s, parts_lost and a warning when a part could not be kept; no frame or annotation
    counts. A file that does not read back as video is an error naming it. The file is read back before the result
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
