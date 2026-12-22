"""record_start / record_stop: the active tab as an MP4, with tutorial annotations.

Frames come from CDP `Page.startScreencast` on the tab's own session. Chrome sends a frame only
when the page changes, so the file is written at a constant rate by repeating the last frame up
to each new frame's arrival. Decoding, drawing and encoding run in one worker thread behind a
bounded queue; the CDP listener only stamps, queues and acknowledges. Annotations (a ring at each
press, a caption bar per action) are drawn on the decoded frames here and never put in the page.
See docs/agents/recording.md for the invariants.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import math
import os
import queue
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .helpers import is_secret_name, private_staging, target_key
from .state import BrowserState, data_root

DEFAULT_FPS = 10
MAX_FPS = 60
DEFAULT_MAX_WIDTH = 1280
MIN_WIDTH, MAX_WIDTH = 320, 3840
# Chrome's JPEG quality for screencast frames. 90 against 80, on a form and a scrolled landing page re-encoded
# by the writer (x264 CRF 23): 0.4 to 0.7 dB closer to the lossless page, files 2 to 9% smaller (less JPEG
# noise to encode), 20 to 30% more bytes per frame over CDP, decode 1.2 to 1.9 ms (13 Dec 2026).
SCREENCAST_JPEG_QUALITY = 90
DEFAULT_MAX_SECONDS = 300.0
HARD_MAX_SECONDS = 1800.0
QUEUE_FRAMES = 24          # compressed frames waiting for the worker; a full queue drops
RING_SECONDS = 0.6
CAPTION_MIN_SECONDS = 1.5
CAPTION_HOLD_SECONDS = 0.8
DEFAULT_MAX_IDLE = 2.0
MAX_IDLE_LIMIT = 60.0
CHANGE_LEVEL = 40            # a grey level difference above this counts a pixel
CARET_MAX_WIDTH = 3          # columns: a blinking caret is one pixel wide
CHANGE_BIG_PIXELS = 150      # this many pixels is a change whatever its shape
LONG_GAP_NOTE_SECONDS = 3.0
LOG_CAP = 100
VALUE_CHARS = 40
# BGR. A ring with a white halo, easy to find on a page and in a test.
RING_BGR = (0, 80, 255)
STRIP_BGR = (28, 28, 28)

_LOCK = threading.RLock()
_ACTIVE: dict[int, "Recording"] = {}                  # id(browser) -> the recording
_FINISHED: dict[tuple[str, str], dict] = {}           # (session, instance) -> a result nobody has read
_NOTICES: dict[str, list[str]] = {}                   # session -> said once on its next result


_ENDED_BY = {"browser_closed": "its browser was closed", "server_exit": "the server exited"}


# Where captions go: a strip added below the page (the default), a bar over the page's bottom rows only
# while a caption shows (the file is the page's size, but the bar can cover what the step is about), or none.
CAPTION_MODES = ("below", "over", "off")


class RecordingError(Exception):
    """A refusal that goes to the caller as the tool's error."""


# ── pure pieces (unit tested) ─────────────────────────────────────────────────────────────────

def repeat_count(next_index: int, fps: float, elapsed: float) -> int:
    """How many frames of the held picture to write before a new one that arrived `elapsed`
    seconds after the first. Frame i is shown at i / fps, so the held picture owns every index
    whose time is before the arrival."""
    return max(0, math.ceil(elapsed * fps - 1e-9) - next_index)


def map_point(x: float, y: float, meta: Any, frame_w: int, frame_h: int) -> tuple[float, float]:
    """A point in viewport CSS pixels (where input is sent) to a pixel of the screencast frame.

    The frame shows `device_width` DIP across `frame_w` pixels, so one scale serves both axes
    (it keeps the aspect). The page scale factor and the top offset come from the frame's own
    metadata; scrolling does not matter, since input and frame are both the viewport.
    Measured with an offset of 0 and a scale of 1 only (headless Chrome 158)."""
    device_w = float(getattr(meta, "device_width", 0) or 0)
    scale = frame_w / device_w if device_w > 0 else 1.0
    psf = float(getattr(meta, "page_scale_factor", 1) or 1)
    top = float(getattr(meta, "offset_top", 0) or 0)
    return x * psf * scale, (y * psf + top) * scale


def plan_stretch(pos: float, end: float, acts: list, idle_kept: float, max_idle: float) -> tuple[list, float]:
    """How a stretch [pos, end) of real time, held on one picture, goes into the video.

    `acts` are the activity windows (a, b) in real time: a click ring, a caption's first
    CAPTION_MIN_SECONDS, a real change of the picture (a == b). Any run with no activity is kept
    for `max_idle` seconds in all (`idle_kept` is what an earlier stretch already kept of the
    current run) and the rest is cut; 0 keeps everything. Returns ([("keep"|"cut", a, b)], the
    idle seconds kept so far in the run that is still open)."""
    out: list = []

    def add(kind: str, a: float, b: float) -> None:
        if b <= a:
            return
        if out and out[-1][0] == kind and out[-1][2] == a:
            out[-1] = (kind, out[-1][1], b)
        else:
            out.append((kind, a, b))

    def gap(a: float, b: float, kept: float) -> float:
        if max_idle <= 0:
            add("keep", a, b)
            return kept
        keep = min(b - a, max(0.0, max_idle - kept))
        add("keep", a, a + keep)
        add("cut", a + keep, b)
        return kept + keep

    cursor = pos
    for a, b in sorted(acts):
        a, b = max(a, pos), min(b, end)
        if b < a or a >= end:
            continue
        if a > cursor:
            idle_kept = gap(cursor, a, idle_kept)
            cursor = a
        if b > cursor:
            add("keep", cursor, b)
            cursor = b
        idle_kept = 0.0
    if end > cursor:
        idle_kept = gap(cursor, end, idle_kept)
    return out, idle_kept


def grey_copy(img: Any) -> Any:
    import cv2
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def is_real_change(a: Any, b: Any) -> bool:
    """Whether two grey frames differ by more than a blinking caret. A focused text field makes Chrome
    send a frame about every half second, and the caret is a line one or two pixels wide: measured on a
    1280 px frame it is 20 pixels in a box 1 px wide, while one typed character is 46 to 86 pixels in a
    box 4 to 11 px wide. A change is real when the pixels past CHANGE_LEVEL span more than CARET_MAX_WIDTH
    columns, or are as many as CHANGE_BIG_PIXELS."""
    import cv2
    import numpy as np
    if a is None or b is None or a.shape != b.shape:
        return True
    mask = cv2.absdiff(a, b) > CHANGE_LEVEL
    count = int(np.count_nonzero(mask))
    if count == 0:
        return False
    if count >= CHANGE_BIG_PIXELS:
        return True
    cols = np.flatnonzero(mask.any(axis=0))
    return int(cols[-1] - cols[0]) + 1 > CARET_MAX_WIDTH


def field_is_secret(field: Optional[dict]) -> bool:
    """Whether what is typed into this field must not be shown in a caption. A field that could
    not be read counts as secret: the value shows only when the field is known to be ordinary."""
    if not field:
        return True
    if str(field.get("type") or "").lower() in ("password", "hidden"):
        return True
    auto = str(field.get("autocomplete") or "").lower()
    if (auto.startswith("cc-") or "password" in auto or "one-time-code" in auto
            or auto in ("off-secret",)):
        return True
    for key in ("name", "id", "label", "placeholder", "aria"):
        text = str(field.get(key) or "")
        if text and (is_secret_name(text) or _EXTRA_SECRET.search(text)):
            return True
    return False


# Words a payment or identity form uses for a value that must not end up in a shareable video.
_EXTRA_SECRET = re.compile(
    r"card|cvv|cvc|expir|ssn|social.?security|iban|routing|account.?number|passport|"
    r"one.?time|verification.?code|security.?code|secret|token|credential|api.?key|private.?key",
    re.IGNORECASE)


def shorten(text: Any, limit: int = VALUE_CHARS) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[: max(1, limit - 3)].rstrip() + "..."


def field_name(field: Optional[dict]) -> str:
    """What a person calls this field: its label, else placeholder, title, name, id."""
    field = field or {}
    for key in ("label", "placeholder", "title", "text", "name", "id"):
        value = shorten(field.get(key), 30).rstrip(": \u00a0\t")
        if value:
            return value
    return str(field.get("tag") or "field")


def page_label(url: Any) -> str:
    """host/path of a URL for a caption: no scheme, no credentials, no query, no fragment."""
    from urllib.parse import urlsplit
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text if "://" in text or text.startswith(("about:", "data:")) else "http://" + text)
    except ValueError:
        return shorten(text.split("?")[0].split("#")[0], 50)
    if parts.scheme in ("about", "data", "javascript", "blob"):
        return parts.scheme + ":..."
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    path = parts.path if parts.path not in ("", "/") else ""
    return shorten(host + path, 50)


def caption_text(name: str, args: dict, field: Optional[dict] = None) -> Optional[str]:
    """The short phrase for a tool call, or None for a tool that has none. Never a secret: a
    typed value shows only for a field known to be ordinary (`field_is_secret`)."""
    args = args or {}
    q = lambda s: f'"{shorten(s, 40)}"'  # noqa: E731
    if name in ("navigate", "navigate_and_snapshot"):
        where = page_label(args.get("url"))
        return f"Open {where}" if where else "Open a page"
    if name == "tab_new":
        where = page_label(args.get("url"))
        return f"Open {where} in a new tab" if where and not where.startswith("about:") else "Open a new tab"
    if name == "go_back":
        return "Go back"
    if name == "go_forward":
        return "Go forward"
    if name == "reload":
        return "Reload the page"
    if name == "click_text":
        return f"Click {q(args.get('text'))}" if args.get("text") else "Click"
    if name == "click_role":
        label = args.get("name") or args.get("role")
        return f"Click {q(label)}" if label else "Click"
    if name in ("click", "click_and_wait", "click_at_corner", "click_element_offset"):
        label = args.get("text") if name == "click_and_wait" and args.get("text") else None
        label = label or (field_name(field) if field else None)
        return f"Click {q(label)}" if label else "Click"
    if name in ("mouse_click_xy", "wait_and_click"):
        return "Click"
    if name == "hover":
        return f"Hover over {q(field_name(field))}" if field else "Hover"
    if name == "check":
        return f"Tick {q(field_name(field))}" if field else "Tick the box"
    if name == "uncheck":
        return f"Untick {q(field_name(field))}" if field else "Untick the box"
    if name == "select_option":
        choice = args.get("label") or args.get("value")
        return f"Select {q(choice)}" if choice else "Choose an option"
    if name == "press_key":
        key = str(args.get("key") or "")
        # A single character typed into a password field is a secret one letter at a time.
        return f"Press {shorten(key, 24)}" if len(key) > 1 else "Press a key"
    if name in ("fill", "type_text", "humanize_type", "paste_text"):
        value = args.get("value") if name == "fill" else args.get("text")
        target = field_name(field) if field else "the field"
        if value is None or str(value) == "":
            return f"Clear {target}" if name == "fill" else f"Type into {target}"
        if field_is_secret(field):
            return f"Type into {target}" + (" (hidden)" if field else "")
        verb = "Paste into" if name == "paste_text" else "Type into"
        return f"{verb} {target}: {shorten(value)}"
    if name in ("fill_form", "smart_fill"):
        return "Fill in the form"
    if name == "scroll":
        return "Scroll " + ("up" if str(args.get("direction") or "down").lower() == "up" else "down")
    if name == "upload_file":
        return "Upload a file"
    if name == "drag_and_drop":
        return "Drag and drop"
    return None


def ascii_text(text: str) -> str:
    """Text the built-in drawing font can show: accents folded, anything else a question mark."""
    folded = unicodedata.normalize("NFKD", text)
    return "".join(ch if 32 <= ord(ch) < 127 else ("?" if not unicodedata.combining(ch) else "")
                   for ch in folded)


# ── reading the target of a caption (only while a recording runs) ─────────────────────────────

_FIELD_JS = """function() {
  const e = this, d = e.ownerDocument || document;
  const clean = s => (s || '').replace(/\\s+/g, ' ').trim().slice(0, 80);
  const own = n => { const c = n.cloneNode(true);
    c.querySelectorAll('input,select,textarea,option,script,style').forEach(x => x.remove());
    return clean(c.textContent); };
  const tag = e.tagName ? e.tagName.toLowerCase() : '';
  let aria = clean(e.getAttribute && e.getAttribute('aria-label'));
  let label = aria;
  if (!label && e.getAttribute) {
    const ids = (e.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
    label = clean(ids.map(i => { const n = d.getElementById(i); return n ? own(n) : ''; }).join(' '));
  }
  if (!label && e.labels && e.labels.length) label = own(e.labels[0]);
  if (!label && e.closest) { const w = e.closest('label'); if (w) label = own(w); }
  const control = /^(input|textarea|select)$/.test(tag);
  let text = '';
  if (tag === 'input' && /^(button|submit|reset)$/.test(e.type)) text = clean(e.value);
  else if (!control) text = clean(e.innerText || e.textContent);
  return JSON.stringify({tag, type: e.type || '', name: e.name || '', id: e.id || '',
    autocomplete: (e.getAttribute && e.getAttribute('autocomplete')) || '', label, aria,
    placeholder: clean(e.placeholder), title: clean(e.title || e.alt), text});
}"""

_NEEDS_ELEMENT = frozenset({"click", "click_and_wait", "hover", "check", "uncheck", "fill", "paste_text",
                            "click_at_corner", "click_element_offset"})
_NEEDS_FOCUSED = frozenset({"type_text", "humanize_type"})
_CAPTIONED = frozenset({
    "navigate", "navigate_and_snapshot", "tab_new", "go_back", "go_forward", "reload", "click", "click_text",
    "click_role", "click_and_wait", "click_at_corner", "click_element_offset", "mouse_click_xy", "wait_and_click", "hover",
    "check", "uncheck", "select_option", "press_key", "fill", "type_text", "humanize_type", "paste_text",
    "fill_form", "smart_fill", "scroll", "upload_file", "drag_and_drop",
})
_ELEMENT_BUDGET = 1.0  # seconds a caption may wait for its element before the tool goes ahead


async def _read_field(tab: Any, name: str, args: dict) -> Optional[dict]:
    """The element a call is about, as a small dict, or None when it could not be read in time."""
    from . import refs
    try:
        el = None
        if name in _NEEDS_FOCUSED or (name == "paste_text" and not args.get("ref") and not args.get("selector")):
            el = await refs.active_element(tab)
        elif args.get("ref"):
            el = await refs.resolve_ref(str(args["ref"]), tab)
        elif args.get("selector"):
            el = await tab.query_selector(str(args["selector"]))
        if el is None:
            return None
        raw = await refs.apply_isolated(el, _FIELD_JS)
        data = json.loads(raw) if isinstance(raw, str) else None
        return data if isinstance(data, dict) else None
    except Exception:
        return None


@dataclass
class _Caption:
    start: float
    text: str
    end: float = math.inf
    until: float = math.inf      # the next caption's start: this one is replaced then


async def begin_call(name: str, arguments: dict) -> Optional[tuple]:
    """Called around every tool: opens a caption for an action while a recording with annotations
    runs on the current browser. Costs one dict lookup when nothing records."""
    if not _ACTIVE or name not in _CAPTIONED:
        return None
    rec = _ACTIVE.get(id(BrowserState.browser))
    if rec is None or not rec.annotate or rec.caption_mode == "off" or rec.closing:
        return None
    args = arguments or {}
    field = None
    if name in _NEEDS_ELEMENT or name in _NEEDS_FOCUSED or name == "paste_text":
        with contextlib.suppress(Exception):
            field = await asyncio.wait_for(_read_field(rec.tab, name, args), timeout=_ELEMENT_BUDGET)
    text = caption_text(name, args, field)
    if not text:
        return None
    now = time.monotonic()
    caption = _Caption(now, text)
    with rec.ev_lock:
        # It appears at its action's start, never later, and stays until the next one starts.
        if rec.captions:
            rec.captions[-1].until = min(rec.captions[-1].until, now)
        rec.captions.append(caption)
    return (rec, caption)


def end_call(token: Optional[tuple]) -> None:
    if token is None:
        return
    _rec, caption = token
    now = time.monotonic()
    caption.end = max(caption.start + CAPTION_MIN_SECONDS, now + CAPTION_HOLD_SECONDS)


def note_click(tab: Any, x: float, y: float) -> None:
    """A mouse press was sent at (x, y) in viewport CSS pixels: a ring is drawn there for a moment.
    Called beside every place that presses (nodriver's mouse_click, the humanized press, a drag)."""
    if not _ACTIVE:
        return
    rec = _ACTIVE.get(id(getattr(tab, "browser", None)))
    if rec is None or not rec.annotate or rec.closing:
        return
    with contextlib.suppress(Exception):
        if target_key(tab) != rec.tab_key:
            return
        with rec.ev_lock:
            rec.clicks.append((time.monotonic(), float(x), float(y)))


# ── drawing ───────────────────────────────────────────────────────────────────────────────────

def draw_ring(img: Any, cx: float, cy: float, age: float) -> None:
    import cv2
    h, w = img.shape[:2]
    scale = max(0.6, w / 1280)
    grow = min(1.0, age / RING_SECONDS)
    radius = int((14 + 16 * grow) * scale)
    centre = (int(round(cx)), int(round(cy)))
    cv2.circle(img, centre, radius, (255, 255, 255), max(2, int(round(7 * scale))), cv2.LINE_AA)
    cv2.circle(img, centre, radius, RING_BGR, max(2, int(round(4 * scale))), cv2.LINE_AA)
    cv2.circle(img, centre, max(2, int(round(3 * scale))), RING_BGR, -1, cv2.LINE_AA)


def _caption_font(w: int) -> tuple[int, float, int]:
    import cv2
    return cv2.FONT_HERSHEY_SIMPLEX, max(0.5, w / 1280 * 0.85), (2 if w >= 900 else 1)


def caption_strip_height(w: int) -> int:
    """Height of the caption strip for a frame `w` pixels wide; even, as the encoder needs."""
    import cv2
    font, scale, thick = _caption_font(w)
    (_tw, th), base = cv2.getTextSize("Ag", font, scale, thick)
    bar = th + base + int(26 * max(0.6, w / 1280))
    return bar + (bar % 2)


def draw_caption(img: Any, text: str) -> None:
    """The caption in the bottom caption_strip_height(w) rows of img. A recording adds those rows
    below the page, so a caption never covers it."""
    import cv2
    h, w = img.shape[:2]
    font, scale, thick = _caption_font(w)
    text = ascii_text(text)
    while text and cv2.getTextSize(text, font, scale, thick)[0][0] > w - 40:
        text = text[:-4].rstrip() + "..." if not text.endswith("...") else text[:-6].rstrip() + "..."
    (tw, th), base = cv2.getTextSize(text, font, scale, thick)
    bar = caption_strip_height(w)
    top = h - bar
    band = img[top:h, 0:w]
    dark = band.copy()
    dark[:] = (28, 28, 28)
    cv2.addWeighted(dark, 0.78, band, 0.22, 0, band)
    cv2.putText(img, text, (max(12, (w - tw) // 2), top + (bar + th) // 2 - base // 2 + 1), font, scale,
                (255, 255, 255), thick, cv2.LINE_AA)


def _with_strip(img: Any, strip: int) -> Any:
    """The page with an empty caption strip of `strip` rows below it."""
    import numpy as np
    h, w = img.shape[:2]
    out = np.empty((h + strip, w, 3), dtype=img.dtype)
    out[:h] = img
    out[h:] = STRIP_BGR
    return out


# ── codec ─────────────────────────────────────────────────────────────────────────────────────

def probe_codec(folder: Path, width: int, height: int, fps: int) -> str:
    """The first of H.264 (avc1) and MPEG-4 Part 2 (mp4v) whose writer opens, takes frames and
    reads back, tried on a few frames of the real size. Raises when neither does."""
    import cv2
    import numpy as np
    import tempfile
    frame = np.zeros((height, width, 3), np.uint8)
    frame[:] = (200, 200, 200)
    cv2.rectangle(frame, (10, 10), (width // 2, height // 2), (40, 120, 200), -1)
    for name in ("avc1", "mp4v"):
        fd, tmp = tempfile.mkstemp(prefix=".probe-", suffix=".mp4", dir=str(folder))
        os.close(fd)
        try:
            writer = cv2.VideoWriter(tmp, cv2.VideoWriter_fourcc(*name), fps, (width, height))
            if not writer.isOpened():
                writer.release()
                continue
            for _ in range(3):
                writer.write(frame)
            writer.release()
            cap = cv2.VideoCapture(tmp)
            try:
                if cap.isOpened() and cap.read()[0]:
                    return name
            finally:
                cap.release()
        except Exception:
            continue
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    raise RuntimeError("OpenCV could neither write H.264 (avc1) nor MPEG-4 (mp4v) video here")


# ── the recording ─────────────────────────────────────────────────────────────────────────────

class Recording:
    def __init__(self, *, browser: Any, tab: Any, session_key: str, instance_id: str, path: Path,
                 fps: int, max_width: int, annotate: bool, max_seconds: float,
                 max_idle: float = 0.0, caption_mode: str = "below") -> None:
        self.browser, self.tab = browser, tab
        self.caption_mode = caption_mode
        self.max_idle = float(max_idle)
        self.tab_key = target_key(tab)
        self.session_key, self.instance_id = session_key, instance_id
        self.path = path
        self.fps, self.max_width, self.annotate, self.max_seconds = fps, max_width, annotate, max_seconds
        self.started = time.monotonic()
        self.started_wall = time.time()
        self.start_url = ""
        self.end_url = ""
        self.closing = False
        self.stop_failed = False
        self.tab_gone = False
        self.stop_reason = ""
        self.notes: list[str] = []
        # listener side (event loop thread)
        self.received = 0
        self.load_s = 0.0
        self.dropped = 0
        self.ack_failures = 0
        self.first_arrival: Optional[float] = None
        self.last_arrival: Optional[float] = None
        # worker side: gaps between real changes, and the idle cuts
        self.max_gap = 0.0
        self.max_gap_at = 0.0
        self.last_change: Optional[float] = None
        self.ref_grey: Any = None
        self.pos = 0.0
        self.cut_total = 0.0
        self.idle_kept = 0.0
        self.idle_cuts = 0
        self.cut_seconds = 0.0
        self.last_cut_end: Optional[float] = None
        self.changes = 0
        self.queue: "queue.Queue" = queue.Queue(maxsize=QUEUE_FRAMES)
        self.handler = None
        # annotation events: written by the loop thread, read by the worker
        self.ev_lock = threading.Lock()
        self.clicks: list[tuple[float, float, float]] = []
        self.captions: list[_Caption] = []
        # worker side
        self.thread: Optional[threading.Thread] = None
        self.cur: Any = None
        self.cur_meta: Any = None
        self.t0: Optional[float] = None
        self.writer: Any = None
        self.codec = ""
        self.size: tuple[int, int] = (0, 0)          # the video's frames
        self.page: tuple[int, int] = (0, 0)          # the page in them; annotate adds a caption strip below
        self.strip = 0
        self.source: tuple[int, int] = (0, 0)
        self.written = 0
        self.undecodable = 0
        self.resized = 0
        self.worker_error = ""
        self.drawn_rings: set[int] = set()
        self.drawn_captions: set[int] = set()
        self.log: list[dict] = []
        self.staging: Optional[contextlib.ExitStack] = None
        self.tmp: Optional[Path] = None
        self._finish_task: Optional[asyncio.Future] = None
        self._limit_task: Optional[asyncio.Future] = None
        self.result: Optional[dict] = None
        self.audio: Any = None                       # recording_audio.AudioCapture with audio=True
        self.audio_armed = False

    # listener -----------------------------------------------------------------------------
    def on_frame(self, event: Any, conn: Any = None) -> None:
        """A screencast frame. Nothing here may block or fail: stamp, queue, acknowledge."""
        now = time.monotonic()
        # Acknowledged first and always: Chrome sends no further frame until it is.
        with contextlib.suppress(Exception):
            task = asyncio.ensure_future(self.tab.send(self._ack(event.session_id)))
            task.add_done_callback(self._ack_done)
        if self.closing:
            return
        from . import page_masks
        event.data = page_masks.screencast_data(self.tab, event.data, event.metadata)    # page masks drawn black
        self.received += 1
        if self.last_arrival is None:
            self.first_arrival = now
        self.last_arrival = now
        try:
            self.queue.put_nowait(("frame", now, event.data, event.metadata))
        except queue.Full:
            self.dropped += 1

    @staticmethod
    def _ack(session_id: int):
        from nodriver import cdp
        return cdp.page.screencast_frame_ack(session_id)

    def _ack_done(self, task: "asyncio.Future") -> None:
        if task.cancelled() or task.exception() is not None:
            self.ack_failures += 1

    # worker -------------------------------------------------------------------------------
    def _run(self) -> None:
        failed = False
        while True:
            item = self.queue.get()
            kind = item[0]
            if kind == "end":
                if not failed:
                    try:
                        self._finish_writing(item[1])
                    except BaseException as exc:  # noqa: BLE001 - reported in the result
                        self.worker_error = self.worker_error or f"{type(exc).__name__}: {exc}"
                self._release()
                return
            if failed:
                continue
            try:
                self._on_frame(item[1], item[2], item[3])
            except BaseException as exc:  # noqa: BLE001
                failed = True
                self.worker_error = f"{type(exc).__name__}: {exc}"
                self._release()

    def _decode(self, data: str) -> Any:
        import cv2
        import numpy as np
        raw = base64.b64decode(data)
        return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)

    def _on_frame(self, t: float, data: str, meta: Any) -> None:
        import cv2
        img = self._decode(data)
        if img is None or img.size == 0:
            self.undecodable += 1
            return
        if self.writer is None and self.t0 is None:
            h, w = img.shape[:2]
            w, h = w - (w % 2), h - (h % 2)
            if w < 2 or h < 2:
                self.undecodable += 1
                return
            # The caption strip goes below the page, never over it: a bar over the bottom rows hid PXP's
            # country field and its list in the very steps a tutorial is for (13 Dec 2026).
            self.strip = caption_strip_height(w) if self.annotate and self.caption_mode == "below" else 0
            self.page = (w, h)
            self.size = (w, h + self.strip)
            self.source = (img.shape[1], img.shape[0])
            self.codec = probe_codec(self.path.parent, w, h + self.strip, self.fps)
            self.writer = cv2.VideoWriter(str(self.tmp), cv2.VideoWriter_fourcc(*self.codec), self.fps, self.size)
            if not self.writer.isOpened():
                raise RuntimeError(f"the {self.codec} writer did not open")
            self.t0 = t
            self.pos = t
            self.last_change = t
        else:
            self._advance(t)
        w, h = self.page
        if (img.shape[1], img.shape[0]) == self.source:
            img = img[:h, :w]            # the even-sized crop the encoder needs, not a resize
        elif img.shape[1] != w or img.shape[0] != h:
            # A page of 1440x913 scaled to 960 wide is 608 or 609 px high from frame to frame: rounding, no resize.
            if max(abs(img.shape[1] - self.source[0]), abs(img.shape[0] - self.source[1])) > 2:
                self.resized += 1
            img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
        self.cur, self.cur_meta = img, meta
        grey = grey_copy(img)
        if self.ref_grey is None or is_real_change(grey, self.ref_grey):
            # A real change of the picture. A blinking caret is not one (see is_real_change), so it
            # keeps an idle stretch idle.
            self.ref_grey = grey
            self.changes += 1
            self.idle_kept = 0.0
            if self.last_change is not None and t - self.last_change > self.max_gap:
                self.max_gap, self.max_gap_at = t - self.last_change, self.last_change - (self.first_arrival or t)
            self.last_change = t

    def _advance(self, end: float) -> None:
        """Write the held picture for the real time [pos, end), cutting idle stretches."""
        if end <= self.pos or self.t0 is None:
            return
        with self.ev_lock:
            acts = [(c[0], c[0] + RING_SECONDS) for c in self.clicks if c[0] < end and c[0] + RING_SECONDS > self.pos]
            acts += [(c.start, c.start + CAPTION_MIN_SECONDS) for c in self.captions
                     if c.start < end and c.start + CAPTION_MIN_SECONDS > self.pos]
        plan, self.idle_kept = plan_stretch(self.pos, end, acts, self.idle_kept, self.max_idle)
        for kind, a, b in plan:
            if kind == "keep":
                self._emit_until(b - self.t0 - self.cut_total)
            else:
                self.cut_total += b - a
                self.cut_seconds += b - a
                if self.last_cut_end != a:
                    self.idle_cuts += 1
                self.last_cut_end = b
        self.pos = end

    def _emit_until(self, elapsed: float) -> None:
        for _ in range(repeat_count(self.written, self.fps, elapsed)):
            self._write_one()

    def _write_one(self) -> None:
        when = self.written / self.fps
        frame = self.cur
        if self.annotate:
            frame = self._annotated(self.cur, when)
        self.writer.write(frame)
        self.written += 1

    def _annotated(self, img: Any, when: float) -> Any:
        t = (self.t0 or 0.0) + self.cut_total + when      # the real time this frame stands for
        with self.ev_lock:
            clicks = [(i, c) for i, c in enumerate(self.clicks) if c[0] <= t < c[0] + RING_SECONDS]
            caption = None
            index = -1
            for i, cap in enumerate(self.captions):
                if cap.start <= t < min(cap.end, cap.until):
                    caption, index = cap, i
        out = img.copy() if not self.strip else _with_strip(img, self.strip)
        if not clicks and caption is None:
            return out
        h, w = img.shape[:2]
        for i, (tc, x, y) in clicks:
            fx, fy = map_point(x, y, self.cur_meta, w, h)
            draw_ring(out, fx, fy, t - tc)
            if i not in self.drawn_rings:
                self.drawn_rings.add(i)
                if len(self.log) < LOG_CAP * 2:
                    self.log.append({"kind": "click", "t_s": round(when, 2), "viewport_x": round(x, 1),
                                     "viewport_y": round(y, 1), "frame_x": round(fx, 1), "frame_y": round(fy, 1)})
        if caption is not None:
            draw_caption(out, caption.text)
            if index not in self.drawn_captions:
                self.drawn_captions.add(index)
                if len(self.log) < LOG_CAP * 2:
                    self.log.append({"kind": "caption", "t_s": round(when, 2), "text": caption.text})
        return out

    def _finish_writing(self, end_t: float) -> None:
        if self.writer is None or self.cur is None or self.t0 is None:
            return
        self._advance(end_t)
        if self.written == 0:
            self._write_one()

    def _release(self) -> None:
        writer, self.writer = self.writer, None
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.release()

    # lifecycle ----------------------------------------------------------------------------
    async def finish(self, reason: str) -> dict:
        """Stop, write what is held, publish the file (or leave none), and return the result.
        Safe to call twice and from two tasks: both get the same result."""
        if self._finish_task is None:
            self._finish_task = asyncio.ensure_future(self._finish(reason))
        return await asyncio.shield(self._finish_task)

    async def _finish(self, reason: str) -> dict:
        from nodriver import cdp
        self.stop_reason = reason
        if self._limit_task is not None and reason != "max_seconds":
            self._limit_task.cancel()   # the limit's own task is the one waiting on this finish
        end_t = time.monotonic()
        if self.audio is not None:
            await self.audio.stop()      # bounded; takes the recorder's last data first
        self.closing = True
        try:
            await asyncio.wait_for(self.tab.send(cdp.page.stop_screencast()), timeout=2.0)
        except Exception as exc:
            self.stop_failed = True
            self.notes.append(f"Page.stopScreencast failed ({type(exc).__name__}: {exc}); the recorded tab may "
                              "have been closed or its connection lost before the recording ended")
        with contextlib.suppress(Exception):
            self.tab.handlers[cdp.page.ScreencastFrame].remove(self.handler)
        self.end_url = await self._url_now()
        if not self.end_url and self.stop_failed and self.last_arrival is not None:
            # Neither the stop nor a URL read was answered: the tab is gone. The video ends just
            # after its last frame rather than holding a picture of a closed tab until now.
            self.tab_gone = True
            end_t = min(end_t, self.last_arrival + 0.5)
        await asyncio.to_thread(self._join, end_t)
        result = await asyncio.to_thread(self._publish, end_t)
        self.result = result
        with _LOCK:
            if _ACTIVE.get(id(self.browser)) is self:
                _ACTIVE.pop(id(self.browser), None)
            if reason != "record_stop":
                _FINISHED[(self.session_key, self.instance_id)] = result
        return result

    async def _url_now(self) -> str:
        return await url_now(self.tab)

    def _join(self, end_t: float) -> None:
        if self.thread is None:
            return
        try:
            self.queue.put(("end", end_t), timeout=30)
        except queue.Full:
            self.worker_error = self.worker_error or "the writer thread did not take the end of the recording"
            return
        self.thread.join(timeout=60)
        if self.thread.is_alive():
            self.worker_error = self.worker_error or "the writer thread did not finish within 60 s"

    def finish_sync(self, reason: str) -> dict:
        """The server is exiting, with no event loop: finalize from this thread."""
        self.stop_reason = reason
        self.closing = True
        self._join(time.monotonic())
        result = self._publish(time.monotonic())
        self.result = result
        with _LOCK:
            _ACTIVE.pop(id(self.browser), None)
        return result

    def _publish(self, end_t: float) -> dict:
        """Publish the file when it holds frames, drop it when it does not, and describe it."""
        notes = list(self.notes)
        stack, self.staging = self.staging, None
        base: dict[str, Any] = {"stopped_by": self.stop_reason, "start_url": self.start_url or None,
                                "end_url": self.end_url or None, "fps": self.fps}
        if self.tab_gone:
            at = (self.last_arrival or 0) - (self.first_arrival or 0)
            notes.append(f"the recorded tab was closed or lost: its last frame came {at:.1f} s into the video, "
                         "which ends 0.5 s after it; the tab's end URL is unknown")
        elif not self.end_url:
            notes.append("the tab's URL could not be read at the end; the recording holds what it showed")
        used = self.received - self.dropped
        error = self.worker_error
        if error or self.written == 0:
            if stack is not None:
                with contextlib.suppress(BaseException):
                    stack.__exit__(RuntimeError, RuntimeError("no recording"), None)
            if self.audio is not None:
                self.audio.discard()     # no video to put it in
            if error:
                what = (f"the recording failed ({error}) after {self.written} frame(s) were written; "
                        "no file was kept")
            else:
                what = ("nothing was recorded: no frame arrived from the tab" if self.received == 0 else
                        f"nothing was recorded: {self.received} frame(s) arrived but none could be written"
                        + (f" ({self.undecodable} could not be decoded)" if self.undecodable else "")
                        + "; no file was written")
            base.update({"ok": False, "error": what,
                         "frames_received": self.received, "frames_dropped": self.dropped})
            if self.received == 0:
                base["hint"] = ("Chrome sends a frame only for a tab it is painting: a tab in the background of a "
                                "headed window, or a browser with no window, sends none. Bring the tab to the "
                                "front (tab_focus) and record again.")
            return base
        try:
            if stack is not None:
                stack.close()           # private_staging publishes the temporary file at the path
        except BaseException as exc:  # noqa: BLE001
            base.update({"ok": False, "error": f"the recording was written but could not be published: {exc}",
                         "frames_received": self.received, "frames_written": self.written})
            if self.audio is not None:
                self.audio.discard()
            return base
        audio_info, audio_notes = None, []
        if self.audio is not None:
            # Before the size and the read-back, so both describe the file as it ends up.
            audio_info, audio_notes = self.audio.finish(self.path, self.t0, self.written / self.fps)
        size = self.path.stat().st_size if self.path.exists() else 0
        readable, in_file = self._read_back()
        duration = self.written / self.fps
        if not readable:
            notes.append("the file could not be read back with OpenCV, so it may not play")
        elif in_file is not None and abs(in_file - self.written) > 1:
            notes.append(f"the file reads back with {in_file} frames, not the {self.written} written")
        if self.resized:
            notes.append(f"{self.resized} frame(s) had another size than the first (the window was resized) "
                         f"and were scaled to {self.page[0]}x{self.page[1]}")
        if self.undecodable:
            notes.append(f"{self.undecodable} frame(s) could not be decoded and were skipped")
        if self.dropped:
            notes.append(f"{self.dropped} frame(s) were dropped because the writer could not keep up; the "
                         "previous picture stayed on screen for that time")
        if self.ack_failures:
            notes.append(f"{self.ack_failures} frame acknowledgement(s) failed")
        last = self.last_change if self.last_change is not None else end_t
        trailing = max(0.0, end_t - last)
        gap, gap_at = (trailing, last - (self.first_arrival or last)) if trailing > self.max_gap else (
            self.max_gap, self.max_gap_at)
        if gap >= LONG_GAP_NOTE_SECONDS:
            notes.append(f"the picture did not change for {gap:.1f} s, from {gap_at:.1f} s into the session"
                         + (" until the end" if gap is trailing else "")
                         + ". A page that did not change sends none; a tab that stopped being painted looks "
                           "the same, so check the video there")
        if self.idle_cuts:
            notes.append(f"{self.cut_seconds:.1f} s of idle time was cut in {self.idle_cuts} place(s) "
                         f"(max_idle={self.max_idle:g}); the video is shorter than the session")
        if self.stop_reason == "max_seconds":
            notes.append(f"the recording stopped by itself at max_seconds={self.max_seconds:g}")
        elif self.stop_reason in _ENDED_BY:
            notes.append(f"the recording was ended because {_ENDED_BY[self.stop_reason]}")
        if self.codec == "mp4v":
            notes.append("H.264 was not available here, so the file is MPEG-4 Part 2 (mp4v): QuickTime plays "
                         "it, most web browsers do not")
        clicks = len(self.drawn_rings)
        captions = len(self.drawn_captions)
        pressed = len(self.clicks)
        if self.annotate and len(self.captions) > captions:
            notes.append(f"{len(self.captions) - captions} caption(s) were replaced by the next action before "
                         "one frame could show them")
        if self.annotate and pressed > clicks:
            notes.append(f"{pressed - clicks} press(es) were sent but fall outside the recorded time, so no ring "
                         "was drawn for them")
        base.update({
            "ok": True, "path": str(self.path), "bytes": size, "codec": self.codec, "fps": self.fps,
            "width": self.size[0], "height": self.size[1], "caption_strip_px": self.strip,
            "duration_s": round(duration, 2),
            "session_s": round(end_t - self.started, 2), "max_idle": self.max_idle,
            "idle_cut_s": round(self.cut_seconds, 2), "idle_cuts": self.idle_cuts,
            "first_frame_after_s": round((self.first_arrival or self.started) - self.started, 2),
            "frames_received": self.received, "frames_written": self.written, "frames_dropped": self.dropped,
            "frames_from_page": used, "longest_gap_s": round(gap, 2), "longest_gap_at_s": round(gap_at, 2),
            "frames_in_file": in_file, "readable": readable,
            "annotations": {"enabled": self.annotate, "captions_mode": self.caption_mode if self.annotate else "off",
                            "click_rings": clicks, "captions": captions,
                            "log": self.log[:LOG_CAP * 2]},
            "notes": notes + audio_notes,
        })
        if audio_info is not None:
            base["audio"] = audio_info
        return base

    def _read_back(self) -> tuple[bool, Optional[int]]:
        try:
            import cv2
            cap = cv2.VideoCapture(str(self.path))
            try:
                if not cap.isOpened():
                    return False, None
                count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                ok, _frame = cap.read()
                return bool(ok), count
            finally:
                cap.release()
        except Exception:
            return False, None

    async def _watch_limit(self) -> None:
        await watch_limit(self)

    def progress(self) -> str:
        return f"{self.received} frame(s) so far"


async def url_now(tab: Any) -> str:
    """The tab's current URL from its navigation history: no script runs in the page."""
    from nodriver import cdp
    try:
        index, entries = await asyncio.wait_for(tab.send(cdp.page.get_navigation_history()), timeout=2.0)
        return str(entries[index].url or "")
    except Exception:
        return ""


async def watch_limit(rec: Any) -> None:
    """Stop `rec` at its max_seconds and say so once on the session's next result."""
    try:
        await asyncio.sleep(rec.max_seconds)
    except asyncio.CancelledError:
        return
    with contextlib.suppress(Exception):
        await rec.finish("max_seconds")
    with _LOCK:
        _NOTICES.setdefault(rec.session_key, []).append(
            f"recording: it stopped by itself at max_seconds={rec.max_seconds:g}; record_stop returns its "
            "summary and the file path.")


# ── start, stop, and what the close paths call ────────────────────────────────────────────────

def recordings_dir() -> Path:
    return data_root() / "recordings"


def _prepare_folder() -> Path:
    root = recordings_dir()
    data = root.parent
    for path in (data, root):
        if path.is_symlink():
            raise RecordingError(f"refused a symlinked folder: {path}")
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise RecordingError(f"{root} is not a folder")
    with contextlib.suppress(OSError):
        os.chmod(root, 0o700)
    return root


def output_path(filename: Optional[str]) -> Path:
    from .helpers import confined_output_path
    name = (filename or "").strip()
    if not name:
        name = time.strftime("recording-%Y%m%d-%H%M%S") + ".mp4"
    if "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
        raise RecordingError(f"filename must be a plain file name inside the recordings folder, not {filename!r}")
    suffix = Path(name).suffix.lower()
    if not suffix:
        name += ".mp4"
    elif suffix != ".mp4":
        raise RecordingError(f"filename must end in .mp4 (the file is MP4), not {suffix}")
    try:
        return confined_output_path(_prepare_folder(), name)
    except ValueError as exc:
        raise RecordingError(str(exc)) from None


def active_for(browser: Any) -> Optional[Recording]:
    return _ACTIVE.get(id(browser)) if browser is not None else None


def describe_active(rec: Any) -> str:
    return (f"a recording is already running on this browser: {rec.path} (started "
            f"{time.monotonic() - rec.started:.0f} s ago, {rec.progress()})")


async def start(tab: Any, *, fps: int, max_width: int, annotate: bool, max_seconds: float,
                filename: Optional[str], max_idle: Optional[float] = DEFAULT_MAX_IDLE, captions: str = "below",
                audio: bool = False) -> Recording:
    from nodriver import cdp
    from . import recording_audio
    browser = BrowserState.browser
    with _LOCK:
        running = active_for(browser)
    if running is not None:
        raise RecordingError(f"{describe_active(running)}. record_stop ends it and returns the file.")
    if not isinstance(fps, int) or isinstance(fps, bool) or not 1 <= fps <= MAX_FPS:
        raise RecordingError(f"fps must be a whole number from 1 to {MAX_FPS}, not {fps!r}")
    if not isinstance(max_width, int) or isinstance(max_width, bool) or not MIN_WIDTH <= max_width <= MAX_WIDTH:
        raise RecordingError(f"max_width must be from {MIN_WIDTH} to {MAX_WIDTH}, not {max_width!r}")
    if isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)) or not 1 <= max_seconds <= HARD_MAX_SECONDS:
        raise RecordingError(f"max_seconds must be from 1 to {HARD_MAX_SECONDS:g} (the hard limit), "
                             f"not {max_seconds!r}")
    if audio:
        refusal = recording_audio.audio_refusal(browser)
        if refusal:
            raise RecordingError(refusal + "; nothing was recorded")
        if max_idle is not None and max_idle != 0:
            raise RecordingError("audio=True keeps real time: cutting idle stretches out of the picture would move "
                                 "the sound away from it. Leave max_idle out or pass 0; nothing was recorded")
        max_idle = 0.0
    elif max_idle is None:
        max_idle = DEFAULT_MAX_IDLE
    if (isinstance(max_idle, bool) or not isinstance(max_idle, (int, float))
            or not (max_idle == 0 or 0.5 <= max_idle <= MAX_IDLE_LIMIT)):
        raise RecordingError(f"max_idle must be 0 (keep real time) or from 0.5 to {MAX_IDLE_LIMIT:g} seconds, "
                             f"not {max_idle!r}")
    if captions not in CAPTION_MODES:
        raise RecordingError(f"captions must be one of {', '.join(CAPTION_MODES)}, not {captions!r}")
    path = output_path(filename)
    if path.exists():
        raise RecordingError(f"{path} already exists; nothing was recorded. Pick another filename or delete it")
    # The video library loads here, before the first frame, so its first load after an install (4.4 s
    # measured, holding every Python thread for 3.7 s) is part of this call, not a pause under a later step.
    loaded_at = time.monotonic()
    import cv2  # noqa: F401
    import numpy  # noqa: F401
    load_s = time.monotonic() - loaded_at
    rec = Recording(browser=browser, tab=tab, session_key=BrowserState.session_key(),
                    instance_id=BrowserState.current_instance_id, path=path, fps=fps, max_width=max_width,
                    annotate=annotate, max_seconds=float(max_seconds), max_idle=float(max_idle),
                    caption_mode=captions)
    rec.load_s = load_s
    rec.start_url = await rec._url_now()
    stack = contextlib.ExitStack()
    rec.tmp = stack.enter_context(private_staging(path))
    rec.staging = stack
    rec.thread = threading.Thread(target=rec._run, name="mcp-stealth-recording", daemon=True)
    rec.thread.start()
    rec.handler = rec.on_frame
    with _LOCK:
        _ACTIVE[id(browser)] = rec
        _FINISHED.pop((rec.session_key, rec.instance_id), None)
    try:
        from . import page_masks
        await page_masks.prime(tab)            # measured before the first frame, for a page with masks
        tab.add_handler(cdp.page.ScreencastFrame, rec.handler)
        await tab.send(cdp.page.start_screencast(format_="jpeg", quality=SCREENCAST_JPEG_QUALITY, max_width=max_width,
                                                 max_height=max_width * 3))
    except BaseException:
        with contextlib.suppress(Exception):
            tab.handlers[cdp.page.ScreencastFrame].remove(rec.handler)
        rec.closing = True
        with contextlib.suppress(Exception):
            await asyncio.to_thread(rec._join, time.monotonic())
        with _LOCK:
            _ACTIVE.pop(id(browser), None)
        with contextlib.suppress(BaseException):
            stack.__exit__(RuntimeError, RuntimeError("start failed"), None)
        raise
    rec._limit_task = asyncio.ensure_future(rec._watch_limit())
    # The first frame comes at once from a tab that is painting; say so when it did not.
    deadline = time.monotonic() + 3.0
    while rec.received == 0 and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    if audio:
        # After the first frame, so the sound starts after the video's zero. An arm that fails here
        # (a page that cannot capture) is said at start; the loop tries again on the next document.
        rec.audio = recording_audio.AudioCapture(tab=tab, path=path)
        rec.audio_armed = await rec.audio.arm()
        rec.audio.start_loop()
    return rec


def take_finished(session_key: str, instance_id: str) -> Optional[dict]:
    """A result of a recording that ended by itself or with its browser, once."""
    with _LOCK:
        result = _FINISHED.pop((session_key, instance_id), None)
        _NOTICES.pop(session_key, None)
    return result


async def stop_for(browser: Any, reason: str = "browser closed") -> str:
    """Finalize this browser's recording before the browser ends. Returns a sentence for the close
    result naming the file (or what was lost), "" when nothing was recording."""
    rec = active_for(browser)
    if rec is None:
        return ""
    try:
        result = await rec.finish("browser_closed")
    except Exception as exc:  # noqa: BLE001
        return f"WARNING: its recording could not be finalized ({type(exc).__name__}: {exc})"
    return summarize(result)


def summarize(result: dict) -> str:
    if not result.get("ok"):
        return f"its recording was lost: {result.get('error', 'no file')}"
    audio = result.get("audio") or {}
    sound = ""
    if audio.get("merged"):
        sound = ", with sound"
    elif audio.get("files"):
        sound = f", its sound in {len(audio['files'])} separate file(s) beside it"
    elif audio.get("enabled"):
        sound = ", no sound was captured"
    return (f"its recording was saved to {result['path']} ({result['duration_s']} s, {result['codec']}, "
            f"{result['bytes']} bytes{sound})")


def shutdown() -> None:
    """At the server's exit, with no event loop: finalize every running recording."""
    with _LOCK:
        running = list(_ACTIVE.values())
    for rec in running:
        with contextlib.suppress(Exception):
            rec.finish_sync("server_exit")


def result_notice(session_key: str, result: str) -> str:
    """Said once on the next tool result: a recording that stopped by itself."""
    with _LOCK:
        notes = _NOTICES.pop(session_key, None)
    if not notes:
        return result
    return f"{result} [{' '.join(notes)}]"
