"""Managed image output — MCP-native delivery, exact element capture, native assets.

Three problems this module exists to fix, all of them observed in real use:

1. A screenshot came back as a viewport-sized PNG of a *browser window showing*
   a 4:5 asset, not the asset. `inspect_image` fetches the bytes the page
   fetched and reports the native width/height/MIME/size/checksum, so a review
   looks at the pixels that were shipped, not at Chrome's wrapper.
2. `Page.captureScreenshot`'s `clip` is in PAGE coordinates (scroll included) —
   verified against a real Chrome, not inferred. Passing a
   `getBoundingClientRect()` rect straight through silently captures the wrong
   strip as soon as the page is scrolled, and the result looks like a valid
   screenshot. `element_clip()` is the single place that conversion happens.
3. A tool result carrying a raw base64 body is unusable for review and burns
   the context it lands in. `ImageResult` keeps the *text* compact and hands the
   bytes over through MCP's own content blocks (an image block, or a resource
   link into the managed screenshot/asset directories).

Nothing here degrades quietly: a capture that comes back viewport-sized when an
element or full page was requested is reported as a failure with the partial
file named, never as a success.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import math
import os
import re
import struct
import time
import urllib.parse
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.request import url2pathname

from ._app import mcp
from .helpers import confined_output_path, err, ok, select_tab, target_key, ts_filename, write_private
from .state import SCREENSHOT_DIR, ensure_dirs

# Native assets fetched by inspect_image live beside the screenshots, under the
# same ~/.mcp-stealth root. Declared here rather than in state.py so this module
# stays additive.
ASSET_DIR = SCREENSHOT_DIR.parent / "assets"

# The only directories an image resource / vision scope may read from. Both are
# managed output roots; every name that reaches them goes through
# confined_output_path first, so `..` cannot walk out.
MANAGED_IMAGE_ROOTS: dict[str, Path] = {
    "screenshots": SCREENSHOT_DIR,
    "assets": ASSET_DIR,
}

IMAGE_RESOURCE_SCHEME = "stealth-image"

# Ceiling for an inline image content block, in base64 characters. Clients
# reject oversized results outright and the whole call is wasted, so the inline
# copy is downscaled to fit while the saved file keeps its full resolution.
INLINE_IMAGE_B64_LIMIT = int(os.environ.get("INLINE_IMAGE_B64_LIMIT", "1400000"))
# Longest side of an inline copy. 1568 px is the point above which the major
# vision APIs downscale anyway, so anything larger is bytes spent for nothing.
INLINE_IMAGE_MAX_DIM = int(os.environ.get("INLINE_IMAGE_MAX_DIM", "1568"))
# Hard ceiling on an asset pulled through CDP. Marshalling a huge body as
# base64 over the websocket is how you hang a session.
ASSET_MAX_BYTES = int(os.environ.get("ASSET_MAX_BYTES", str(40 * 1024 * 1024)))

OutputMode = Literal["artifact", "inline_image", "path", "base64"]

_MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
    ".avif": "image/avif", ".svg": "image/svg+xml", ".ico": "image/x-icon",
}
_EXT_BY_MIME = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
    "image/gif": ".gif", "image/bmp": ".bmp", "image/avif": ".avif",
    "image/svg+xml": ".svg", "image/x-icon": ".ico",
}


def ensure_image_dirs() -> None:
    ensure_dirs()
    ASSET_DIR.mkdir(parents=True, exist_ok=True)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def human_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


# ── format sniffing ────────────────────────────────────────────────────────
# Header parsing rather than a decode: it is exact, costs nothing, and works
# for formats OpenCV cannot read (SVG, AVIF) where a decode would just report
# "unknown" and make a real asset look unmeasurable.

def sniff_mime(data: bytes) -> Optional[str]:
    """MIME from magic bytes — the only trustworthy source for fetched bytes."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"
    head = data[:400].lstrip()
    if head[:5] == b"<?xml" and b"<svg" in data[:2000] or head[:4] == b"<svg":
        return "image/svg+xml"
    return None


def image_dimensions(data: bytes, mime: Optional[str] = None) -> tuple[Optional[int], Optional[int], str]:
    """Native pixel size of an encoded image. Returns (width, height, source)."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h), "png header"
        if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
            w, h = struct.unpack("<HH", data[6:10])
            return int(w), int(h), "gif header"
        if data[:2] == b"BM" and len(data) >= 26:
            w, h = struct.unpack("<ii", data[18:26])
            return int(w), abs(int(h)), "bmp header"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X" and len(data) >= 30:
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
                return w, h, "webp header"
            if chunk == b"VP8 " and len(data) >= 30:
                w = int.from_bytes(data[26:28], "little") & 0x3FFF
                h = int.from_bytes(data[28:30], "little") & 0x3FFF
                return w, h, "webp header"
            if chunk == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1, "webp header"
        if data[:3] == b"\xff\xd8\xff":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg_len = int.from_bytes(data[i + 2:i + 4], "big")
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h = int.from_bytes(data[i + 5:i + 7], "big")
                    w = int.from_bytes(data[i + 7:i + 9], "big")
                    return w, h, "jpeg header"
                i += 2 + seg_len
    except Exception:
        pass
    # OpenCV as a fallback only — it decodes the whole image and still cannot
    # read SVG/AVIF, so it is the slower and narrower of the two paths.
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
        if img is not None:
            return int(img.shape[1]), int(img.shape[0]), "opencv decode"
    except Exception:
        pass
    return None, None, "unmeasured"


def b64_len(n_bytes: int) -> int:
    return (n_bytes + 2) // 3 * 4


def shrink_for_inline(
    data: bytes,
    mime: str,
    limit: int = INLINE_IMAGE_B64_LIMIT,
    max_dim: int = INLINE_IMAGE_MAX_DIM,
) -> tuple[Optional[str], str, str]:
    """Base64 body for an inline image block. Returns (b64, mime, note).

    The saved file is never touched — only the inlined copy shrinks. Returns
    (None, mime, reason) when even the smallest encoding cannot fit, so the
    caller reports that instead of emitting a block the client will reject.
    """
    if b64_len(len(data)) <= limit:
        w, h, _ = image_dimensions(data, mime)
        if not max_dim or not w or not h or max(w, h) <= max_dim:
            return base64.b64encode(data).decode(), mime, f"inline_bytes={len(data):,}"
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None, mime, f"cannot re-encode {mime} to fit the inline limit"
        h0, w0 = img.shape[:2]
        for dim, quality in ((max_dim or 1568, 85), (1280, 75), (1024, 65),
                             (800, 60), (640, 50), (480, 40)):
            longest = max(h0, w0)
            if longest > dim:
                scale = dim / longest
                small = cv2.resize(img, (max(1, int(w0 * scale)), max(1, int(h0 * scale))),
                                   interpolation=cv2.INTER_AREA)
            else:
                small = img
            enc_ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if not enc_ok:
                continue
            candidate = buf.tobytes()
            if b64_len(len(candidate)) <= limit:
                sh, sw = small.shape[:2]
                note = f"inline_bytes={len(candidate):,}"
                if (sw, sh) != (w0, h0) or mime != "image/jpeg":
                    note += (f"; inline copy re-encoded to {sw}×{sh} jpeg q{quality} "
                            f"to fit the {limit:,}-char inline limit; "
                            f"the saved file is untouched")
                    if sw != w0:
                        note += (f"; a point read off the inline copy × {w0 / sw:.4g} "
                                 f"is the point in the saved image")
                return base64.b64encode(candidate).decode(), "image/jpeg", note
    except Exception as exc:
        return None, mime, f"inline downscale failed: {type(exc).__name__}: {exc}"
    return None, mime, (f"~{b64_len(len(data)):,} base64 chars still exceeds the "
                        f"{limit:,} inline limit even after downscaling; inline_bytes=0")


# ── managed resource plumbing ──────────────────────────────────────────────

def managed_area(path: Path) -> Optional[str]:
    """Which managed root holds this file, if any."""
    resolved = Path(path).resolve()
    for area, root in MANAGED_IMAGE_ROOTS.items():
        try:
            if root.resolve() in resolved.parents:
                return area
        except OSError:
            continue
    return None


def resource_uri_for(path: Path) -> Optional[str]:
    area = managed_area(path)
    if not area:
        return None
    return f"{IMAGE_RESOURCE_SCHEME}://{area}/{urllib.parse.quote(Path(path).name)}"


def read_managed_image(area: str, name: str) -> bytes:
    """Read one file out of a managed image root. Rejects any path escape."""
    root = MANAGED_IMAGE_ROOTS.get(area)
    if root is None:
        raise ValueError(f"unknown image area {area!r}; expected one of "
                         f"{', '.join(sorted(MANAGED_IMAGE_ROOTS))}")
    target = confined_output_path(root, urllib.parse.unquote(name))
    if target.parent.resolve() != root.resolve():
        raise ValueError(f"image name must be a direct child of {root}: {name!r}")
    if not target.is_file():
        raise ValueError(f"no such managed image: {area}/{name}")
    return target.read_bytes()


def _register_image_resource(suffix: str, mime: str, fn_name: str) -> None:
    """One resource template per extension — the read result's mimeType is fixed
    at registration time, so a single template would have to lie about JPEGs."""

    @mcp.resource(
        f"{IMAGE_RESOURCE_SCHEME}://{{area}}/{{name}}{suffix}",
        name=fn_name,
        description=(f"A managed {mime} image under ~/.mcp-stealth/<area>/ "
                     f"(area is 'screenshots' or 'assets'). Read-only; names "
                     f"cannot escape their directory."),
        mime_type=mime,
    )
    def _read(area: str, name: str) -> bytes:  # pragma: no cover - thin wrapper
        return read_managed_image(area, f"{name}{suffix}")

    _read.__name__ = fn_name


for _suffix, _mime in ((".png", "image/png"), (".jpg", "image/jpeg"),
                       (".jpeg", "image/jpeg"), (".webp", "image/webp"),
                       (".gif", "image/gif")):
    _register_image_resource(_suffix, _mime, f"managed_image{_suffix.replace('.', '_')}")


class ImageResult(str):
    """A tool result that is text first and an image second.

    Every tool in this server is annotated `-> str` and returns through
    `ok()`/`err()`; that contract is what keeps FastMCP from raising, so this is
    a `str` subclass rather than a new return type. The string body is the
    compact, human-readable summary — path, dimensions, size, checksum — and
    never a base64 blob. `to_mcp_content()` is what turns it into real MCP
    content blocks (the app layer calls it when it sees one of these).
    """

    __slots__ = ("path", "mime", "width", "height", "size_bytes", "sha256",
                 "delivery", "inline_b64", "resource_uri", "facts")

    def __new__(
        cls,
        text: str,
        *,
        path: Optional[str] = None,
        mime: str = "image/png",
        width: Optional[int] = None,
        height: Optional[int] = None,
        size_bytes: Optional[int] = None,
        sha256: Optional[str] = None,
        delivery: str = "artifact",
        inline_b64: Optional[str] = None,
        resource_uri: Optional[str] = None,
        facts: Optional[dict[str, Any]] = None,
    ) -> "ImageResult":
        obj = super().__new__(cls, text)
        obj.path = path
        obj.mime = mime
        obj.width = width
        obj.height = height
        obj.size_bytes = size_bytes
        obj.sha256 = sha256
        obj.delivery = delivery
        obj.inline_b64 = inline_b64
        obj.resource_uri = resource_uri
        obj.facts = facts or {}
        return obj

    def to_mcp_content(self) -> list[Any]:
        """MCP content blocks: metadata text, then the image itself.

        - inline_image → TextContent + ImageContent (bytes in the image block,
          never in the text).
        - artifact     → TextContent + ResourceLink to the managed file, so the
          client can fetch the pixels on demand and the transcript stays small.
        - path/base64  → TextContent only; those modes are already self-contained.
        """
        from mcp.types import ImageContent, ResourceLink, TextContent

        blocks: list[Any] = [TextContent(type="text", text=str(self))]
        if self.delivery == "inline_image" and self.inline_b64:
            blocks.append(ImageContent(type="image", data=self.inline_b64,
                                       mimeType=self.mime))
        elif self.delivery == "artifact" and self.resource_uri:
            name = Path(self.path).name if self.path else "image"
            description = f"{self.width or '?'}×{self.height or '?'} {self.mime}"
            if self.facts.get("scope"):
                description += f" · {self.facts['scope']}"
            blocks.append(ResourceLink(
                type="resource_link",
                uri=self.resource_uri,
                name=name,
                mimeType=self.mime,
                description=description,
                size=self.size_bytes,
            ))
        return blocks


# What a workflow_run or batch_actions reply carries of the inline pictures its screenshot steps took.
# Four pictures: a client puts every image of a reply in front of the model, and a run of 121
# screenshot steps (a page walked with the mouse) would hand it 121. About 2 MB of base64 in all:
# one picture may be up to INLINE_IMAGE_B64_LIMIT (1.4 MB), so a second large one still fits and
# four small crops are never cut by size. The rest stay files, named by path in the text.
MAX_REPLY_IMAGES = 4
MAX_REPLY_IMAGE_B64 = 2_000_000


class ImagesResult(str):
    """A workflow_run or batch_actions reply: its text, then the inline pictures its steps took.

    A str subclass for the same reason as ImageResult (every tool is annotated `-> str`). The app
    layer turns it into content blocks and adds the {"result": text} structured content that every
    tool's output schema requires.
    """

    __slots__ = ("images",)

    def __new__(cls, text: str, images: list["ImageResult"]) -> "ImagesResult":
        obj = super().__new__(cls, text)
        obj.images = list(images)
        return obj

    def to_mcp_content(self) -> list[Any]:
        from mcp.types import ImageContent, TextContent

        blocks: list[Any] = [TextContent(type="text", text=str(self))]
        for image in self.images:
            blocks.append(ImageContent(type="image", data=image.inline_b64, mimeType=image.mime))
        return blocks


class ReplyImages:
    """The inline pictures one workflow_run or batch_actions call collects from its steps."""

    def __init__(self) -> None:
        self.kept: list[ImageResult] = []
        self.left_out: list[tuple[str, str]] = []  # (path, why)
        self._b64 = 0

    def offer(self, result: Any) -> None:
        """Take a step's result when it is an inline picture; anything else is ignored."""
        if not isinstance(result, ImageResult) or result.delivery != "inline_image" or not result.inline_b64:
            return
        where = result.path or "(no file)"
        if len(self.kept) >= MAX_REPLY_IMAGES:
            self.left_out.append((where, f"more than {MAX_REPLY_IMAGES} pictures"))
        elif self._b64 + len(result.inline_b64) > MAX_REPLY_IMAGE_B64:
            self.left_out.append((where, f"over {MAX_REPLY_IMAGE_B64:,} base64 characters in all"))
        else:
            self.kept.append(result)
            self._b64 += len(result.inline_b64)

    def summary(self) -> dict[str, Any]:
        """The facts the reply's text carries; {} when no step asked for an inline picture."""
        if not self.kept and not self.left_out:
            return {}
        info: dict[str, Any] = {"attached": [i.path for i in self.kept]}
        if self.left_out:
            info["not_attached"] = [{"path": p, "why": why} for p, why in self.left_out]
            info["note"] = (f"only the first {MAX_REPLY_IMAGES} inline pictures (about "
                            f"{MAX_REPLY_IMAGE_B64:,} base64 characters) go with the reply; the "
                            "others are saved at the paths named")
        return info

    def line(self) -> str:
        """The same facts as one text line for batch_actions; "" when there are none."""
        info = self.summary()
        if not info:
            return ""
        text = f"inline pictures: {len(self.kept)} attached to this reply"
        if self.kept:
            text += " (" + ", ".join(str(p) for p in info["attached"]) + ")"
        if self.left_out:
            text += (f"; {len(self.left_out)} not attached ({info['note']}): "
                     + ", ".join(p for p, _ in self.left_out))
        return text

    def wrap(self, text: str) -> str:
        """The reply: its text with the kept pictures behind it, or the plain text when none."""
        return ImagesResult(text, self.kept) if self.kept else text


def image_response(
    path: Path,
    data: bytes,
    *,
    mode: str = "artifact",
    mime: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    facts: Optional[dict[str, Any]] = None,
    notes: Optional[list[str]] = None,
    b64_body: Optional[str] = None,
) -> str:
    """Render one saved image as a tool result in the requested output mode.

    The first line is always the file path: every existing caller (and test)
    that greps the result for a filename keeps working.
    """
    mime = mime or sniff_mime(data) or _MIME_BY_EXT.get(path.suffix.lower(), "image/png")
    if width is None or height is None:
        width, height, _ = image_dimensions(data, mime)
    facts = dict(facts or {})
    notes = list(notes or [])

    detail = (f"image: {width or '?'}×{height or '?'} px · {mime} · "
              f"{human_bytes(len(data))} · sha256:{sha256_hex(data)[:16]}")
    lines = [str(path), detail]
    if facts:
        lines.append(" · ".join(f"{k}={v}" for k, v in facts.items()))
    uri = resource_uri_for(path)

    if mode == "path":
        lines.extend(notes)
        return ok("\n".join(lines))

    if mode == "base64":
        body = b64_body if b64_body is not None else base64.b64encode(data).decode()
        lines.extend(notes)
        return ok("\n".join(lines) + f"\n---base64---\n{body}")

    if mode == "inline_image":
        inline, inline_mime, note = shrink_for_inline(data, mime)
        if note:
            notes.append(note)
        if inline is None:
            notes.append("delivered as an artifact link instead of an inline image")
            lines.extend(notes)
            if uri:
                lines.append(f"resource: {uri}")
            return ImageResult(
                "\n".join(lines), path=str(path), mime=mime, width=width,
                height=height, size_bytes=len(data), sha256=sha256_hex(data),
                delivery="artifact", resource_uri=uri, facts=facts,
            )
        lines.extend(notes)
        if uri:
            lines.append(f"resource: {uri}")
        return ImageResult(
            "\n".join(lines), path=str(path), mime=inline_mime, width=width,
            height=height, size_bytes=len(data), sha256=sha256_hex(data),
            delivery="inline_image", inline_b64=inline, resource_uri=uri, facts=facts,
        )

    # artifact (default): compact text + a link the client can fetch.
    if uri:
        lines.append(f"resource: {uri}")
    else:
        notes.append("file is outside the managed image roots — no resource link")
    lines.extend(notes)
    return ImageResult(
        "\n".join(lines), path=str(path), mime=mime, width=width, height=height,
        size_bytes=len(data), sha256=sha256_hex(data), delivery="artifact",
        resource_uri=uri, facts=facts,
    )


# ── capture geometry ───────────────────────────────────────────────────────

_BOX_BODY_JS = """
  if (!el) return JSON.stringify({found: false});
  if (%(scroll)s) {
    // behavior:'instant' beats a smooth scroll-behavior without touching the
    // page's style attribute, which a MutationObserver would see.
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
  }
  const r = el.getBoundingClientRect();
  const vv = window.visualViewport;
  const body = document.body;
  return JSON.stringify({
    found: true,
    x: r.left, y: r.top, w: r.width, h: r.height,
    pageLeft: vv ? vv.pageLeft : window.scrollX,
    pageTop: vv ? vv.pageTop : window.scrollY,
    dpr: window.devicePixelRatio || 1,
    innerW: window.innerWidth, innerH: window.innerHeight,
    docW: Math.max(root_w(), body ? body.scrollWidth : 0),
    docH: Math.max(root_h(), body ? body.scrollHeight : 0),
    tag: (el.tagName || '').toLowerCase(),
    naturalW: el.naturalWidth || null, naturalH: el.naturalHeight || null,
    src: el.currentSrc || el.src || null,
    hidden: !(r.width > 0 && r.height > 0),
    desc: element_desc(el),
    matches: typeof matched_count === 'number' ? matched_count : null
  });
  function element_desc(e) {
    let d = (e.tagName || '').toLowerCase();
    if (e.id) d += '#' + e.id;
    const c = typeof e.className === 'string' ? e.className.trim().split(/\\s+/).filter(Boolean) : [];
    if (c.length) d += '.' + c.slice(0, 3).join('.') + (c.length > 3 ? '...' : '');
    return d.length > 120 ? d.slice(0, 117) + '...' : d;
  }
  function root_w() { return document.documentElement.scrollWidth; }
  function root_h() { return document.documentElement.scrollHeight; }
"""
_BOX_JS = "(() => { const matched_count = %(count)s; const el = %(expr)s;" + _BOX_BODY_JS + "})()"
_BOX_FN_JS = "function() { const el = this;" + _BOX_BODY_JS + "}"


async def _to_root_viewport(tab: Any, el: Any, box: dict[str, Any], frame_offset: Any) -> dict[str, Any]:
    """Express a box measured inside a frame in the root page's coordinates.

    A capture clip is relative to the top page, so a frame's local rect, scroll and
    viewport would clip the wrong region. Main-frame boxes pass through unchanged.
    """
    entry = getattr(el, "ref_entry", None)
    if not box.get("found") or entry is None or not entry.frame_label:
        return box
    pos = await el.get_position()
    if pos is None:
        return {**box, "w": 0, "h": 0, "hidden": True}
    context = await viewport_context(tab)
    return {
        **box,
        "x": pos.left, "y": pos.top, "w": pos.width, "h": pos.height,
        "pageLeft": context.get("pageLeft", 0), "pageTop": context.get("pageTop", 0),
        "dpr": context.get("dpr", box.get("dpr")),
        "innerW": context.get("innerW", box.get("innerW")),
        "innerH": context.get("innerH", box.get("innerH")),
        "docW": context.get("docW", box.get("docW")),
        "docH": context.get("docH", box.get("docH")),
    }


def _unwrap(value: Any) -> Any:
    """nodriver hands back a RemoteObject even with return_by_value=True."""
    return value.value if hasattr(value, "value") and not isinstance(value, str) else value


async def measure_box(
    tab: Any,
    *,
    selector: Optional[str] = None,
    ref: Optional[str] = None,
    scroll_into_view: bool = True,
    timeout: Optional[float] = None,
) -> dict[str, Any]:
    """Measure an element's box plus the scroll/DPR context a clip needs."""
    from .server import _wait

    if ref and not selector:
        from .refs import frame_offset, resolve_ref

        el = await resolve_ref(ref, tab)
        js = _BOX_FN_JS % {"scroll": "true" if scroll_into_view else "false"}
        raw = _unwrap(await _wait(el.apply(js), timeout=timeout,
                                  what="element box measurement"))
        try:
            box = json.loads(str(raw))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"could not measure element box: {exc}; got {str(raw)[:160]!r}") from exc
        return await _to_root_viewport(tab, el, box, frame_offset)
    elif selector:
        expr = f"document.querySelector({json.dumps(selector)})"
        count = f"document.querySelectorAll({json.dumps(selector)}).length"
    else:
        raise ValueError("selector or ref is required")
    js = _BOX_JS % {"expr": expr, "count": count, "scroll": "true" if scroll_into_view else "false"}
    raw = _unwrap(await _wait(tab.evaluate(js, return_by_value=True),
                              timeout=timeout, what="element box measurement"))
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"could not measure element box: {exc}; got {str(raw)[:160]!r}") from exc


async def viewport_context(tab: Any, timeout: Optional[float] = None) -> dict[str, Any]:
    """Scroll offsets, DPR and document size — the inputs a page-space clip needs."""
    from .server import _wait

    js = ("JSON.stringify({pageLeft: window.visualViewport ? window.visualViewport.pageLeft"
          " : window.scrollX, pageTop: window.visualViewport ? window.visualViewport.pageTop"
          " : window.scrollY, dpr: window.devicePixelRatio || 1,"
          " innerW: window.innerWidth, innerH: window.innerHeight,"
          " scrollX: window.scrollX, scrollY: window.scrollY,"
          " zoomW: window.visualViewport && visualViewport.scale > 1 ? visualViewport.width : 0,"
          " zoomH: window.visualViewport && visualViewport.scale > 1 ? visualViewport.height : 0,"
          " docW: document.documentElement.scrollWidth,"
          " docH: document.documentElement.scrollHeight})")
    raw = _unwrap(await _wait(tab.evaluate(js, return_by_value=True),
                              timeout=timeout, what="viewport measurement"))
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return {"pageLeft": 0, "pageTop": 0, "dpr": 1, "innerW": 0, "innerH": 0}


def element_clip(box: dict[str, Any], *, exact_bounds: bool = True,
                 padding: float = 0.0) -> dict[str, float]:
    """Viewport-space rect + scroll offset → the PAGE-space clip CDP expects.

    Verified against Chrome (see the module docstring): a clip built from a bare
    getBoundingClientRect() captures the wrong strip the moment the page is
    scrolled, and the wrong strip still looks like a valid screenshot.
    """
    x = float(box["x"]) + float(box.get("pageLeft", 0) or 0)
    y = float(box["y"]) + float(box.get("pageTop", 0) or 0)
    w = float(box["w"])
    h = float(box["h"])
    if not exact_bounds:
        x, y = x - padding, y - padding
        w, h = w + 2 * padding, h + 2 * padding
        x, y = float(int(x)), float(int(y))
        w, h = float(int(w + 0.999)), float(int(h + 0.999))
    return {"x": max(0.0, x), "y": max(0.0, y), "width": w, "height": h}


def viewport_clip(region: dict[str, Any], context: dict[str, Any]) -> dict[str, float]:
    """Caller-supplied viewport-relative region → page-space clip."""
    return {
        "x": max(0.0, float(region.get("x", 0)) + float(context.get("pageLeft", 0) or 0)),
        "y": max(0.0, float(region.get("y", 0)) + float(context.get("pageTop", 0) or 0)),
        "width": float(region["width"]),
        "height": float(region["height"]),
    }


def in_view(clip: dict[str, float], context: dict[str, Any]) -> bool:
    """Whether a page-space clip lies wholly in what the viewport shows now. False when that is not known."""
    left, top = float(context.get("pageLeft", 0) or 0), float(context.get("pageTop", 0) or 0)
    width = float(context.get("zoomW") or context.get("innerW") or 0)
    height = float(context.get("zoomH") or context.get("innerH") or 0)
    slack = 0.5         # a fractional scroll position
    return (clip["x"] >= left - slack and clip["y"] >= top - slack
            and clip["x"] + clip["width"] <= left + width + slack
            and clip["y"] + clip["height"] <= top + height + slack)


# target key -> what a capture did to the page's scroll position and could not undo; read once by the reply
_MOVED: dict[str, str] = {}


def moved_note(tab: Any) -> str:
    return _MOVED.pop(target_key(tab), "")


async def capture(tab: Any, *, clip: Optional[dict[str, float]] = None, scale: float = 1.0, full_page: bool = False,
                  context: Optional[dict[str, Any]] = None, fmt: str = "png", quality: Optional[int] = None,
                  timeout: Optional[float] = None, what: str = "screenshot") -> bytes:
    """Page.captureScreenshot of the viewport, a page-space clip or the whole page, leaving the page where it was.

    captureBeyondViewport lays the page out in another size for the capture: it gets resize events with an
    innerWidth of 1, and a page whose height follows the viewport is shorter for a moment, which clamps its
    scroll position (2300 became 2001, and the reply's coordinates were wrong as it arrived). It is asked for only
    when the clip reaches outside the viewport, and the position is put back after it."""
    from nodriver.cdp import page as cdp_page

    from .server import _wait

    kwargs: dict[str, Any] = {"format_": fmt, "capture_beyond_viewport": full_page}
    if fmt == "jpeg" and quality is not None:
        kwargs["quality"] = int(quality)
    if (clip is not None or full_page) and context is None:
        with contextlib.suppress(Exception):    # not known: captured as before, with no position to go back to
            context = await viewport_context(tab, timeout=timeout or 5.0)
    if clip is not None:
        kwargs["clip"] = cdp_page.Viewport(x=float(clip["x"]), y=float(clip["y"]), width=float(clip["width"]),
                                           height=float(clip["height"]), scale=float(scale))
        kwargs["capture_beyond_viewport"] = not in_view(clip, context or {})
    try:
        body = await _wait(tab.send(cdp_page.capture_screenshot(**kwargs)), timeout=timeout, what=what)
    finally:
        if kwargs["capture_beyond_viewport"] and context and "scrollY" in context:
            await _put_scroll_back(tab, float(context["scrollX"] or 0), float(context["scrollY"] or 0))
    if not body:
        raise RuntimeError("Chrome returned an empty picture")
    return base64.b64decode(body)


async def _put_scroll_back(tab: Any, x: float, y: float) -> None:
    """Undo a scroll position the capture clamped. Only one that got smaller: a page scrolling on by itself is not
    pulled back."""
    from .server import _wait
    js = ("(() => { const was = [scrollX, scrollY]; if (was[0] < %f - 1 || was[1] < %f - 1) "
          "scrollTo({left: Math.max(was[0], %f), top: Math.max(was[1], %f), behavior: 'instant'}); "
          "return JSON.stringify([was[1], scrollY, was[0], scrollX]); })()" % (x, y, x, y))
    _MOVED.pop(target_key(tab), None)
    try:
        _was_y, now_y, _was_x, now_x = json.loads(str(_unwrap(await _wait(
            tab.evaluate(js, return_by_value=True), timeout=3.0, what="scroll position"))))
    except Exception:
        _MOVED[target_key(tab)] = ("whether the capture moved the page's scroll position could not be read; read it "
                                   "before using coordinates")
        return
    if now_y < y - 1 or now_x < x - 1:
        _MOVED[target_key(tab)] = (f"the capture MOVED the page: scrollY {y:g} before, {now_y:g} now, scrollX {x:g} "
                                   f"before, {now_x:g} now, and it could not be put back")


CLIP_SCALE_MIN = 0.1
CLIP_SCALE_MAX = 4.0


def check_scale(scale: Any) -> float:
    """The scale of a clipped capture (screenshot region, screenshot_element), or ValueError.
    Chrome multiplies the clip by devicePixelRatio and by this; past 4 a 2000 px element is
    a 16000 px image, and below 0.1 it is a speck. A bool or a non-number is refused: True
    would otherwise pass as 1."""
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale):
        raise ValueError(f"scale must be a number from {CLIP_SCALE_MIN:g} to {CLIP_SCALE_MAX:g}, got {scale!r}")
    if not CLIP_SCALE_MIN <= scale <= CLIP_SCALE_MAX:
        raise ValueError(f"scale must be from {CLIP_SCALE_MIN:g} to {CLIP_SCALE_MAX:g}, got {scale!r}; "
                         "nothing was captured")
    return float(scale)


async def capture_clip(
    tab: Any,
    clip: dict[str, float],
    *,
    fmt: str = "png",
    quality: Optional[int] = None,
    scale: float = 1.0,
    timeout: Optional[float] = None,
) -> bytes:
    """Capture one page-space clip. Coordinates must already be page-space."""
    return await capture(tab, clip=clip, scale=scale, fmt=fmt, quality=quality, timeout=timeout,
                         what="clipped screenshot")


async def capture_tab(
    tab: Any,
    *,
    fmt: str = "png",
    quality: Optional[int] = None,
    full_page: bool = False,
    timeout: float = 15.0,
) -> bytes:
    """One picture of the tab (the viewport, or the whole page) as bytes.

    Not nodriver's save_screenshot: it sleeps 1 s before every capture (measured: 1.05 s against 0.1 s for the
    same Page.captureScreenshot), takes no jpeg quality and writes the file itself.
    """
    return await capture(tab, full_page=bool(full_page), fmt=fmt, quality=quality, timeout=timeout)


def page_of(tab: Any) -> str:
    """The address of the tab's page, for the line under a picture (nodriver's own text for a tab adds its target id)."""
    from .helpers import short_url
    return short_url(getattr(getattr(tab, "target", None), "url", "") or "")


async def refresh_target_info(tab: Any) -> None:
    """Read the tab's own URL and title again, for a reply that names them.

    From nodriver 0.50 a navigation is only seen by update_targets, which the capture no longer runs (it was
    inside save_screenshot's sleep): the reply named the page the tab had before a link click. Best effort.
    """
    from nodriver.cdp import target as cdp_target

    from .server import _wait

    with contextlib.suppress(Exception):
        info = await _wait(tab.send(cdp_target.get_target_info(tab.target.target_id)),
                           timeout=2.0, what="tab URL")
        if info is not None:
            try:
                tab.target = info
            except AttributeError:      # a read-only property over _target, up to 0.48
                tab._target = info


def verify_capture(
    data: bytes,
    clip: dict[str, float],
    dpr: float,
    scale: float,
    context: dict[str, Any],
) -> tuple[Optional[int], Optional[int], Optional[str]]:
    """Did we get the box we asked for? Returns (width, height, complaint).

    Chrome scales a clipped capture by the device pixel ratio (measured, not
    assumed), so the expected size is clip × dpr × scale. A capture that comes
    back viewport-sized is the failure mode this guards: it looks like a good
    screenshot and is not the element.
    """
    width, height, _ = image_dimensions(data)
    if width is None or height is None:
        return width, height, None
    expected_w = round(clip["width"] * dpr * scale)
    expected_h = round(clip["height"] * dpr * scale)
    if abs(width - expected_w) <= 2 and abs(height - expected_h) <= 2:
        return width, height, None
    # Browser zoom moves window.devicePixelRatio (a profile that once zoomed a host
    # to 90% reports 0.9 there) without changing how a clip is rasterised, so the
    # measured DPR overstates the difference. A capture at the clip's own CSS size
    # is the box that was asked for; only reject it when it is not.
    if (abs(width - round(clip["width"] * scale)) <= 2
            and abs(height - round(clip["height"] * scale)) <= 2):
        return width, height, None
    vw = round(float(context.get("innerW") or 0) * dpr)
    vh = round(float(context.get("innerH") or 0) * dpr)
    if vw and vh and abs(width - vw) <= 2 and abs(height - vh) <= 2:
        return width, height, (
            f"capture came back viewport-sized ({width}×{height}px) instead of the "
            f"requested {expected_w}×{expected_h}px clip — this is a viewport "
            f"screenshot, not the region you asked for"
        )
    return width, height, (
        f"capture is {width}×{height}px but the requested clip is "
        f"{clip['width']:.0f}×{clip['height']:.0f} CSS px at dpr {dpr:g} "
        f"(expected {expected_w}×{expected_h}px)"
    )


# ── scope capture (shared with the vision tools) ───────────────────────────

async def capture_scope(
    tab: Any,
    *,
    scope: str = "viewport",
    selector: Optional[str] = None,
    ref: Optional[str] = None,
    image_path: Optional[str] = None,
    fmt: str = "png",
    quality: Optional[int] = None,
    timeout: Optional[float] = None,
) -> tuple[bytes, str, dict[str, Any]]:
    """Bytes for one review scope. Returns (data, mime, meta).

    scope="image" reads a file that is already in a managed root — that is how a
    native asset from `inspect_image` gets reviewed instead of a screenshot of
    the browser window wrapped around it.
    """


    meta: dict[str, Any] = {"scope": scope}
    if scope == "image":
        if not image_path:
            raise ValueError("scope='image' needs image_path")
        path = Path(image_path).expanduser()
        area = managed_area(path)
        if area is None:
            raise ValueError(
                f"image_path must be inside a managed image root "
                f"({', '.join(str(p) for p in MANAGED_IMAGE_ROOTS.values())}); "
                f"capture it with screenshot()/inspect_image() first"
            )
        data = read_managed_image(area, path.name)
        mime = sniff_mime(data) or _MIME_BY_EXT.get(path.suffix.lower(), "image/png")
        meta.update({"source": str(path), "area": area})
        return data, mime, meta

    if scope == "element":
        if not (selector or ref):
            raise ValueError("scope='element' needs selector or ref")
        box = await measure_box(tab, selector=selector, ref=ref, timeout=timeout)
        if not box.get("found"):
            raise ValueError(f"element not found: {selector or ref!r}")
        if box.get("hidden"):
            raise ValueError(
                f"element {selector or ref!r} has zero size "
                f"({box['w']}×{box['h']}) — nothing to capture")
        clip = element_clip(box)
        data = await capture_clip(tab, clip, fmt=fmt, quality=quality, timeout=timeout)
        width, height, complaint = verify_capture(
            data, clip, float(box.get("dpr") or 1), 1.0, box)
        if complaint:
            raise RuntimeError(complaint)
        meta.update({"selector": selector or ref, "css_box": f"{box['w']:.0f}×{box['h']:.0f}",
                     "captured": f"{width}×{height}", "dpr": box.get("dpr")})
        return data, "image/png" if fmt == "png" else "image/jpeg", meta

    full = scope == "full_page"
    data = await capture(tab, full_page=full, fmt=fmt, quality=quality, timeout=timeout, what=f"{scope} screenshot")
    width, height, _ = image_dimensions(data)
    meta.update({"captured": f"{width}×{height}"})
    if full:
        context = await viewport_context(tab, timeout=timeout)
        dpr = float(context.get("dpr") or 1)
        expected_h = round(float(context.get("docH") or 0) * dpr)
        viewport_h = round(float(context.get("innerH") or 0) * dpr)
        if (height and expected_h and viewport_h and expected_h - viewport_h > 4
                and abs(height - viewport_h) <= 2 and abs(height - expected_h) > 4):
            raise RuntimeError(
                f"full_page capture came back viewport-sized ({width}×{height}px); "
                f"the document is {context.get('docH')} CSS px tall — the capture "
                f"silently fell back to the viewport")
    return data, "image/png" if fmt == "png" else "image/jpeg", meta


# ══════════════════════════════════════════════════════════════════════════
# TOOLS
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def screenshot_element(
    selector: Optional[str] = None,
    ref: Optional[str] = None,
    exact_bounds: bool = True,
    padding: int = 0,
    scroll_into_view: bool = True,
    filename: Optional[str] = None,
    format: Literal["png", "jpeg"] = "png",
    quality: Optional[int] = None,
    scale: float = 1.0,
    tab: Optional[int] = None,
    output: OutputMode = "artifact",
) -> str:
    """Capture exactly one element's box, correct for scroll and DPR.

    selector or ref: the element. exact_bounds: exact border box (default); False rounds outward and allows
    padding (CSS px). scroll_into_view: scroll it to the middle first. filename: output name. format, quality:
    as screenshot. scale: 0.1-4 resolution multiplier. tab: tab index, without switching.
    output: "artifact" (default: text and resource link), "inline_image", "path", "base64".

    More: tool_help("screenshot_element")
    """
    from .server import TOOL_ACTION_TIMEOUT

    try:
        if not (selector or ref):
            return err("screenshot_element needs a selector or a snapshot ref")
        try:
            target = select_tab(tab)
        except ValueError as exc:
            return err(str(exc))
        try:
            scale = check_scale(scale)
        except ValueError as exc:
            return err(str(exc))
        ensure_image_dirs()
        fmt = format
        fname = filename or ts_filename("element", "png" if fmt == "png" else "jpg")
        path = confined_output_path(SCREENSHOT_DIR, fname, make_parents=True)

        box = await measure_box(target, selector=selector, ref=ref,
                                scroll_into_view=scroll_into_view)
        if not box.get("found"):
            return err(f"element not found: {selector or ref!r}")
        if box.get("hidden"):
            return err(f"element {selector or ref!r} has zero size "
                       f"({box['w']}×{box['h']}) — it is not rendered, so there is "
                       f"nothing to capture")
        clip = element_clip(box, exact_bounds=exact_bounds, padding=float(padding))
        data = await capture_clip(target, clip, fmt=fmt, quality=quality,
                                  scale=scale, timeout=TOOL_ACTION_TIMEOUT)
        dpr = float(box.get("dpr") or 1)
        width, height, complaint = verify_capture(data, clip, dpr, float(scale), box)
        write_private(path, data)
        if complaint:
            return err(f"{complaint}. The partial capture is saved at {path} so you "
                       f"can look at it, but do NOT treat it as "
                       f"{selector or ref!r}.")
        facts = {
            "scope": f"element {selector or ('ref=' + str(ref))}",
            "css_box": f"{box['w']:.0f}×{box['h']:.0f}",
            "dpr": f"{dpr:g}",
            "page_clip": f"({clip['x']:.0f},{clip['y']:.0f})",
        }
        notes = [moved] if (moved := moved_note(target)) else []
        if box.get("desc"):
            facts["element"] = box["desc"]
        if box.get("matches") is not None:
            facts["matches"] = box["matches"]
            if box["matches"] > 1:
                notes.append(f"{box['matches']} elements matched {selector!r}; the first in document order "
                             f"was captured ({box.get('desc')}). Narrow the selector to capture another.")
        if tab is not None:
            facts["page"] = page_of(tab)
        return image_response(path, data, mode=output, width=width, height=height,
                              facts=facts, notes=notes or None)
    except Exception as exc:
        return err(str(exc))


@mcp.tool()
async def inspect_image(
    url: Optional[str] = None,
    selector: Optional[str] = None,
    tab: Optional[int] = None,
    filename: Optional[str] = None,
    fit: Literal["none", "contain"] = "none",
    max_dimension: int = 0,
    output: OutputMode = "artifact",
    max_bytes: int = ASSET_MAX_BYTES,
    timeout_s: float = 60.0,
) -> str:
    """Fetch an image's native bytes in the page (with its cookies), not a screenshot of it.

    url: image URL (local files only under screenshots/ or assets/), or selector of an <img>. tab: tab index.
    filename: name under ~/.mcp-stealth/assets/. fit: "none" (default, saved byte for byte) or "contain"
    (inline copy scaled to max_dimension). output: "artifact" (default), "inline_image", "path", "base64".
    max_bytes: refuse larger. timeout_s: fetch limit.
    Returns source URL, status, MIME, size, bytes, sha256, path.

    More: tool_help("inspect_image")
    """

    try:
        try:
            target = select_tab(tab)
        except ValueError as exc:
            return err(str(exc))
        ensure_image_dirs()

        source, displayed, hints = await _resolve_image_source(target, url, selector)
        if not source:
            return err(hints)
        if urllib.parse.urlsplit(source).scheme == "file" and (selector or not url):
            return err("page-selected images may not read local files; nothing was saved")

        data, fetch_meta = await _fetch_image_bytes(
            target, source, max_bytes=max_bytes, timeout_s=timeout_s)
        if isinstance(fetch_meta, str):
            return err(fetch_meta)

        sniffed = sniff_mime(data)
        header_mime = (fetch_meta.get("mime") or "").split(";")[0].strip()
        if sniffed is None:
            return err(
                f"Source did not return an image: {len(data)} bytes, "
                f"content-type {header_mime or 'unknown'!r}, status "
                f"{fetch_meta.get('status', '?')}. Nothing was saved."
            )
        mime = sniffed
        width, height, dim_source = image_dimensions(data, mime)

        stem = _asset_filename(source, mime)
        path = confined_output_path(ASSET_DIR, filename or stem, make_parents=True)
        write_private(path, data)

        facts: dict[str, Any] = {
            "source": source,
            "status": fetch_meta.get("status", "?"),
            "native": f"{width or '?'}×{height or '?'}",
            "fit": fit,
            "dims_from": dim_source,
        }
        if tab is not None:
            facts["page"] = page_of(tab)
        notes: list[str] = []
        if header_mime and header_mime != mime:
            notes.append(f"content-type header said {header_mime}, the bytes are {mime}")
        if displayed:
            facts["displayed"] = f"{displayed.get('dispW')}×{displayed.get('dispH')}"
            nat_w = displayed.get("naturalW")
            nat_h = displayed.get("naturalH")
            if nat_w and width and int(nat_w) != int(width):
                notes.append(f"the DOM reports naturalWidth {nat_w} but the bytes decode "
                             f"to {width} — the page may be showing a different asset")
            elif nat_w and nat_h:
                facts["dom_natural"] = f"{nat_w}×{nat_h}"
        if fit == "none":
            notes.append("fit=none: saved byte-for-byte, checksum is the asset's own")
        elif max_dimension:
            notes.append(f"fit=contain: the saved file is still untouched; only an "
                         f"inline copy is limited to {max_dimension}px")
        if hints:
            notes.append(hints)
        return image_response(path, data, mode=output, mime=mime, width=width,
                              height=height, facts=facts, notes=notes)
    except Exception as exc:
        return err(str(exc))


_SOURCE_JS = """
(() => {
  const out = {docUrl: location.href, contentType: document.contentType || '',
               imgCount: (document.images || []).length};
  const first = (document.images || [])[0];
  if (first) out.first = {src: first.currentSrc || first.src || '',
                          naturalW: first.naturalWidth || null,
                          naturalH: first.naturalHeight || null,
                          dispW: first.clientWidth, dispH: first.clientHeight};
  return JSON.stringify(out);
})()
"""

_SELECTOR_SRC_JS = """
(() => {
  const el = document.querySelector(%s);
  if (!el) return JSON.stringify({found: false});
  let src = el.currentSrc || el.src || el.href || '';
  if (!src) {
    const bg = getComputedStyle(el).backgroundImage || '';
    const m = bg.match(/url\\(["']?(.*?)["']?\\)/);
    if (m) src = m[1];
  }
  return JSON.stringify({found: true, src: src ? new URL(src, location.href).href : '',
                         naturalW: el.naturalWidth || null, naturalH: el.naturalHeight || null,
                         dispW: el.clientWidth, dispH: el.clientHeight,
                         tag: el.tagName.toLowerCase()});
})()
"""


async def _resolve_image_source(
    tab: Any, url: Optional[str], selector: Optional[str],
) -> tuple[Optional[str], Optional[dict[str, Any]], str]:
    """Work out which image to fetch. Returns (url, displayed_info, note_or_error)."""
    from .server import _wait

    if selector:
        raw = _unwrap(await _wait(
            tab.evaluate(_SELECTOR_SRC_JS % json.dumps(selector), return_by_value=True),
            what="image selector lookup"))
        info = json.loads(str(raw))
        if not info.get("found"):
            return None, None, f"selector not found: {selector!r}"
        if not info.get("src"):
            return None, None, (f"{selector!r} ({info.get('tag')}) has no src/href/"
                                f"background-image to fetch")
        if str(info["src"]).startswith("file://"):
            return None, None, "page-selected image sources may not be local file:// URLs"
        return info["src"], info, ""
    if url:
        if url.startswith(("http://", "https://", "data:", "file://", "blob:")):
            return url, None, ""
        page_url = _unwrap(await _wait(tab.evaluate("location.href", return_by_value=True),
                                       what="page url"))
        try:
            return urllib.parse.urljoin(str(page_url), url), None, ""
        except Exception:
            return url, None, ""

    raw = _unwrap(await _wait(tab.evaluate(_SOURCE_JS, return_by_value=True),
                              what="image document probe"))
    info = json.loads(str(raw))
    content_type = str(info.get("contentType") or "")
    first = info.get("first") or {}
    if content_type.startswith("image/") and first.get("src"):
        return first["src"], first, ""
    if info.get("imgCount") == 1 and first.get("src"):
        return first["src"], first, ("no url/selector given — used the page's only "
                                     "<img>; pass selector= to be explicit")
    detail = content_type or "not an image document"
    return None, None, (
        f"nothing to inspect: {info.get('docUrl')} is {detail} and has "
        f"{info.get('imgCount', 0)} <img> elements. Pass url= or selector=."
    )


_FETCH_JS = """
(async () => {
  const url = %(url)s;
  try {
    const resp = await fetch(url, {credentials: 'include'});
    const buf = new Uint8Array(await resp.arrayBuffer());
    if (buf.length > %(max)d) {
      return JSON.stringify({ok: false, tooBig: true, len: buf.length,
                             status: resp.status});
    }
    let s = '';
    const CH = 0x8000;
    for (let i = 0; i < buf.length; i += CH) {
      s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
    }
    window.__mcpAssetB64 = btoa(s);
    return JSON.stringify({ok: true, status: resp.status, len: buf.length,
                           b64len: window.__mcpAssetB64.length,
                           mime: resp.headers.get('content-type') || '',
                           finalUrl: resp.url});
  } catch (e) {
    return JSON.stringify({ok: false, error: String(e && e.message || e)});
  }
})()
"""

_B64_CHUNK = 700_000


async def _fetch_image_bytes(
    tab: Any, source: str, *, max_bytes: int, timeout_s: float,
) -> tuple[bytes, Any]:
    """Fetch the asset's real bytes. Returns (data, meta) or (b"", error string)."""
    from .server import _wait

    if source.startswith("data:"):
        head, _, body = source.partition(",")
        try:
            data = base64.b64decode(body) if ";base64" in head else urllib.parse.unquote_to_bytes(body)
        except Exception as exc:
            return b"", f"could not decode the data: URI: {exc}"
        mime = head[5:].split(";")[0]
        return data, {"status": "data:", "mime": mime, "final_url": "data:"}

    parsed = urllib.parse.urlsplit(source)
    if parsed.scheme == "file":
        # Reject remote file authorities and UNC paths before touching the filesystem.
        raw = url2pathname(parsed.path)
        if parsed.netloc not in ("", "localhost") or raw.replace("\\", "/").startswith("//"):
            return b"", "local image sources must be inside a managed image directory"
        path = Path(raw).resolve()
        if managed_area(path) is None:
            return b"", "local image sources must be inside a managed image directory"
        if not path.is_file():
            return b"", "managed local image source does not exist"
        size = path.stat().st_size
        if size > max_bytes:
            return b"", f"managed local image is {human_bytes(size)}, over the {human_bytes(max_bytes)} limit"
        return path.read_bytes(), {"status": "file://", "mime": "", "final_url": source}

    raw = _unwrap(await _wait(
        tab.evaluate(_FETCH_JS % {"url": json.dumps(source), "max": int(max_bytes)},
                     await_promise=True, return_by_value=True),
        timeout=timeout_s, what="in-page asset fetch"))
    try:
        meta = json.loads(str(raw))
    except (TypeError, ValueError):
        return b"", f"in-page fetch returned no JSON: {str(raw)[:200]!r}"
    if meta.get("tooBig"):
        return b"", (f"{source} is {human_bytes(int(meta['len']))}, over the "
                     f"{human_bytes(max_bytes)} max_bytes limit — raise max_bytes "
                     f"if you really want it")
    if not meta.get("ok"):
        return b"", (f"in-page fetch of {source} failed: {meta.get('error', 'unknown')}"
                     f" — a cross-origin asset without CORS headers cannot be read "
                     f"this way; open it in a tab and inspect_image() there")

    total = int(meta.get("b64len") or 0)
    chunks: list[str] = []
    for start in range(0, total, _B64_CHUNK):
        piece = _unwrap(await _wait(
            tab.evaluate(f"window.__mcpAssetB64.slice({start},{start + _B64_CHUNK})",
                         return_by_value=True),
            timeout=timeout_s, what="asset chunk read"))
        chunks.append(str(piece or ""))
    try:
        await tab.evaluate("void (delete window.__mcpAssetB64)", return_by_value=True)
    except Exception:
        pass
    body = "".join(chunks)
    if len(body) != total:
        return b"", (f"asset transfer incomplete: got {len(body)} of {total} base64 "
                     f"chars from {source} — nothing was saved")
    try:
        data = base64.b64decode(body)
    except Exception as exc:
        return b"", f"asset base64 from {source} did not decode: {exc}"
    if len(data) != int(meta.get("len") or len(data)):
        return b"", (f"asset size mismatch: the page read {meta.get('len')} bytes but "
                     f"{len(data)} arrived — nothing was saved")
    return data, {"status": meta.get("status", "?"), "mime": meta.get("mime", ""),
                  "final_url": meta.get("finalUrl", source)}


def _asset_filename(source: str, mime: str) -> str:
    """A managed, collision-free name derived from the source URL."""
    parsed = urllib.parse.urlparse(source)
    stem = Path(urllib.parse.unquote(parsed.path or "")).stem or "asset"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem)[:60].strip("-.") or "asset"
    ext = _EXT_BY_MIME.get(mime, ".bin")
    return f"{stem}-{int(time.time() * 1000)}{ext}"
