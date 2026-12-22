"""screenshot(region="changed" | "content" | "mark"): a crop the server chooses.

"changed" crops to the pixels that differ from a baseline, "content" trims the uniform margins,
"mark" records a baseline and returns no picture. Three decisions here were made by measuring on
local pages (headless, 1280x800):

  Baseline. The last picture this tab returned: a screenshot (the capture it already took, kept as
  the encoded bytes and decoded only when a comparison asks), the last frame of a
  screenshot_burst, or a mark. The per-click path pays nothing extra for it but one viewport
  measurement.

  Noise. A pixel counts as changed when any channel moves by more than THRESHOLD of 255 (a
  JPEG baseline: the current capture is first put through the same JPEG quality, see below). Changed pixels
  are grouped (a gap under MERGE_GAP CSS px joins them), and a group with fewer than MIN_AREA
  changed CSS px squared is ignored, which is what a blinking caret (1 to 2 px wide, about
  18 px tall) is. The ignored groups are counted in the result, never hidden. A group's area is
  weighted by how much of each pixel changed, so the anti-aliased edge of a caret drawn at a phone's
  page scale does not push it over the limit.

  Several areas. One box around all the groups that count, because the caller asked for one
  picture, and the result lists the largest groups' own boxes so a second, tighter shot is one call.
"""
from __future__ import annotations

import math
import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Optional

MODES = ("changed", "content", "mark")
THRESHOLD = 24
MIN_AREA = 40.0          # changed CSS px squared in a group
SCROLLBAR = 8.0          # CSS px: a longer strip no wider than this on the right or bottom edge is a scrollbar
MERGE_GAP = 12.0         # CSS px: changed pixels closer than this are one group
PADDING = 12.0           # CSS px added round the changed box
CONTENT_PADDING = 8.0    # CSS px kept round the content
CONTENT_TOLERANCE = 12   # of 255, from the margin colour
EDGE_SHARE = 0.6         # of the viewport's outer ring that must be one colour
SPECK_PIXELS = 4         # a content blob under this many device px is dust, not content
MAX_LISTED = 4

BASELINES: dict[str, "Baseline"] = {}


@dataclass
class Baseline:
    rect: dict                       # x, y, w, h in viewport CSS px
    inner: tuple[float, float]       # window.innerWidth, innerHeight when it was taken
    dpr: float
    scroll: tuple[float, float]
    label: str
    quality: Optional[int] = None    # the JPEG quality the baseline file was saved at; None: lossless
    raw: Optional[bytes] = None      # the encoded capture, decoded on demand
    img: Any = None                  # or the decoded frame
    taken: float = field(default_factory=time.time)

    def image(self) -> Any:
        if self.img is None:
            self.img = decode(self.raw or b"")
            self.raw = None
        return self.img

    @property
    def ppc(self) -> float:
        return self.image().shape[1] / self.rect["w"]


class ShotRegionError(Exception):
    pass


def decode(data: bytes) -> Any:
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ShotRegionError("a picture could not be decoded")
    return img


def encode(img: Any, fmt: str, quality: Optional[int]) -> bytes:
    import cv2
    if fmt == "jpeg":
        okay, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(quality or 80)])
    else:
        okay, buf = cv2.imencode(".png", img)
    if not okay:
        raise ShotRegionError("the crop could not be encoded")
    return buf.tobytes()


def remember(key: str, *, rect: dict, ctx: dict, label: str, raw: Optional[bytes] = None,
             img: Any = None, quality: Optional[int] = None) -> None:
    """Keep this picture as the tab's baseline. Never raises: no baseline is the safe answer."""
    try:
        BASELINES[key] = Baseline(
            rect={k: float(rect[k]) for k in ("x", "y", "w", "h")},
            inner=(float(ctx["innerW"]), float(ctx["innerH"])), dpr=float(ctx.get("dpr") or 1),
            scroll=(float(ctx.get("pageLeft") or 0), float(ctx.get("pageTop") or 0)),
            label=label, quality=quality, raw=raw, img=img)
    except Exception:
        BASELINES.pop(key, None)


def forget(key: str) -> None:
    BASELINES.pop(key, None)


def age_text(seconds: float) -> str:
    return f"{seconds:.1f} s ago" if seconds < 100 else f"{seconds / 60:.0f} min ago"


# ── the comparison ─────────────────────────────────────────────────────────

def check_within(within: Any) -> tuple[float, float, float, float]:
    """`within` as (x, y, width, height) CSS px, or ValueError saying what is wrong with it."""
    if (not isinstance(within, (list, tuple)) or len(within) != 4
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in within)):
        raise ValueError(f"within must be [x, y, width, height] in viewport CSS px, got {within!r}")
    x, y, w, h = (float(v) for v in within)
    if w <= 0 or h <= 0:
        raise ValueError(f"within must have a positive width and height, got {w:g}x{h:g}")
    return x, y, w, h


_IFRAME_BOXES_JS = """JSON.stringify([...document.querySelectorAll('iframe,frame')].filter(f => {
  try { return !f.contentDocument; } catch (e) { return true; } }).map(f => {
  const r = f.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })
  .filter(b => b[2] > 0 && b[3] > 0))"""


def _clip_css(box: tuple, rect: dict, ppc: float, width: int, height: int) -> Optional[tuple[int, int, int, int]]:
    """A viewport CSS box (x, y, w, h) as an image-pixel box in the compared area, or None when the two
    do not overlap."""
    x0 = max(0, int(math.floor((box[0] - rect["x"]) * ppc)))
    y0 = max(0, int(math.floor((box[1] - rect["y"]) * ppc)))
    x1 = min(width, int(math.ceil((box[0] + box[2] - rect["x"]) * ppc)))
    y1 = min(height, int(math.ceil((box[1] + box[3] - rect["y"]) * ppc)))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _scrollbar_strip(mask: Any, ppc: float) -> tuple[bool, bool]:
    """Whether the changed pixels on the right edge, and on the bottom edge, are an overlay scrollbar fading in or out:
    a strip at least 40 CSS px long along the edge with nothing changed just inside it."""
    wide, long = max(2, int(math.ceil(SCROLLBAR * ppc))), 40 * ppc

    def strip(m: Any) -> bool:
        edge, inside = m[:, -wide:], m[:, -3 * wide:-wide]
        rows = edge.any(axis=1)
        # The box on the page may reach under the bar, so only rows with no change beside them are the bar's own.
        return int((rows & ~inside.any(axis=1)).sum()) >= max(long, 0.5 * int(rows.sum()))
    return strip(mask), strip(mask.T)


def changed_groups(base: Any, cur: Any, ppc: float, threshold: int,
                   keep_box: Optional[tuple] = None, skip_boxes: tuple = ()) -> dict:
    """Groups of changed pixels. Boxes are in image pixels: (x0, y0, x1, y1), x1 and y1 exclusive.
    keep_box limits the comparison to that box, and skip_boxes leave theirs out."""
    import cv2
    import numpy as np
    if base.shape != cur.shape:
        raise ShotRegionError(f"the compared area is {cur.shape[1]}x{cur.shape[0]} px now and "
                              f"{base.shape[1]}x{base.shape[0]} px in the baseline")
    diff = np.abs(base.astype(np.int16) - cur.astype(np.int16)).max(axis=2)
    mask = diff > threshold
    if keep_box is not None:
        inside = np.zeros_like(mask)
        inside[keep_box[1]:keep_box[3], keep_box[0]:keep_box[2]] = True
        mask &= inside
    for sk in skip_boxes:
        mask[sk[1]:sk[3], sk[0]:sk[2]] = False
    bars = []
    if keep_box is None:
        right, bottom = _scrollbar_strip(mask, ppc)
        wide = max(2, int(math.ceil(SCROLLBAR * ppc)))
        if right:
            mask[:, -wide:] = False
            bars.append("right")
        if bottom:
            mask[-wide:, :] = False
            bars.append("bottom")
    total = int(mask.sum())
    out: dict = {"scrollbars": bars, "changed_pixels": total, "groups": [], "ignored_groups": 0, "ignored_pixels": 0, "box": None,
                 "ignored_list": []}
    if not total:
        return out
    gap = max(1, int(round(MERGE_GAP * ppc)))
    k = gap | 1
    near = cv2.dilate(mask.astype(np.uint8), np.ones((k, k), np.uint8))
    n, labels = cv2.connectedComponents(near, connectivity=8)
    ys, xs = np.nonzero(mask)
    lab = labels[ys, xs]
    counts = np.bincount(lab, minlength=n)
    need = MIN_AREA * ppc * ppc
    keep = counts >= need
    keep[0] = False
    # Pixels count by how much of the pixel changed. A 2x18 CSS px caret at a page scale of 0.4
    # (a phone) is drawn 3 px wide and 23 px tall because its edges are anti-aliased: 69 pixels
    # against a limit of 58, when it covers 52. A group's area is the sum of its pixels' diff
    # against the group's own strong diff (its 90th percentile), at most 1 each, so an edge pixel
    # that is a third changed counts a third. A flat change still counts every pixel.
    dvals = diff[ys, xs]
    for i in np.nonzero(keep)[0]:
        vals = dvals[lab == i].astype(np.float64)
        strong = max(float(np.percentile(vals, 90)), 1.0)
        if float(np.minimum(vals / strong, 1.0).sum()) < need:
            keep[i] = False
    out["ignored_groups"] = int(((counts > 0) & ~keep).sum())   # every changed pixel has a group (label 0 is empty)
    out["ignored_pixels"] = int(counts[~keep].sum())
    for i in [int(i) for i in np.argsort(-counts) if counts[i] > 0 and not keep[i]][:3]:
        s_ = lab == i
        out["ignored_list"].append({"pixels": int(counts[i]), "box": (
            int(xs[s_].min()), int(ys[s_].min()), int(xs[s_].max()) + 1, int(ys[s_].max()) + 1)})
    sel = keep[lab]
    if not sel.any():
        return out
    out["box"] = (int(xs[sel].min()), int(ys[sel].min()), int(xs[sel].max()) + 1, int(ys[sel].max()) + 1)
    order = [int(i) for i in np.argsort(-counts) if keep[i]][:MAX_LISTED]
    for i in order:
        s = lab == i
        out["groups"].append({"pixels": int(counts[i]),
                              "box": (int(xs[s].min()), int(ys[s].min()), int(xs[s].max()) + 1, int(ys[s].max()) + 1)})
    out["kept_groups"] = int(keep.sum())
    return out


def pad_box(box: tuple, pad_px: float, width: int, height: int) -> tuple[int, int, int, int]:
    p = int(math.ceil(pad_px))
    return max(0, box[0] - p), max(0, box[1] - p), min(width, box[2] + p), min(height, box[3] + p)


def css_box(box: tuple, rect: dict, ppc: float) -> dict:
    """An image-pixel box as a viewport CSS box {x, y, width, height}."""
    return {"x": round(rect["x"] + box[0] / ppc, 2), "y": round(rect["y"] + box[1] / ppc, 2),
            "width": round((box[2] - box[0]) / ppc, 2), "height": round((box[3] - box[1]) / ppc, 2)}


def box_text(b: dict) -> str:
    return f"x={b['x']:g} y={b['y']:g} {b['width']:g}x{b['height']:g}"


# ── content ────────────────────────────────────────────────────────────────

def content_box(img: Any) -> dict:
    """The box (image pixels) that holds everything that is not the margin colour.

    The margin colour is the commonest colour on the outermost ring of pixels, and it must cover
    EDGE_SHARE of it: a page whose edges differ (a banner across the top) has no uniform margin to trim.
    """
    import cv2
    import numpy as np
    h, w = img.shape[:2]
    ring = np.concatenate([img[0, :], img[-1, :], img[:, 0], img[:, -1]])
    quant = (ring // 8).astype(np.int32)
    keys = quant[:, 0] * 1024 + quant[:, 1] * 32 + quant[:, 2]
    vals, cnt = np.unique(keys, return_counts=True)
    top = vals[int(cnt.argmax())]
    near = ring[keys == top]
    bg = np.median(near, axis=0).astype(np.int16)
    share = float((np.abs(ring.astype(np.int16) - bg).max(axis=1) <= CONTENT_TOLERANCE).mean())
    colour = "#%02x%02x%02x" % (int(bg[2]), int(bg[1]), int(bg[0]))
    if share < EDGE_SHARE:
        return {"found": False, "why": f"the viewport's edge is not one colour (the commonest, {colour}, "
                                       f"covers {share:.0%} of it, under {EDGE_SHARE:.0%})"}
    mask = (np.abs(img.astype(np.int16) - bg).max(axis=2) > CONTENT_TOLERANCE).astype(np.uint8)
    if not mask.any():
        return {"found": False, "why": f"the whole viewport is one colour ({colour})"}
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    good = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= SPECK_PIXELS]
    if not good:
        return {"found": False, "why": f"only specks differ from the margin colour {colour}"}
    x0 = min(int(stats[i, cv2.CC_STAT_LEFT]) for i in good)
    y0 = min(int(stats[i, cv2.CC_STAT_TOP]) for i in good)
    x1 = max(int(stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH]) for i in good)
    y1 = max(int(stats[i, cv2.CC_STAT_TOP] + stats[i, cv2.CC_STAT_HEIGHT]) for i in good)
    return {"found": True, "box": (x0, y0, x1, y1), "colour": colour, "share": share}


# ── one look at the screen, for screenshot(region=...) ─────────────────────

@dataclass
class Look:
    """What screenshot does with a string region. `text` set: answer with it and no picture.
    `crop` set: the picture to return, taken from `frame`, and `region` its box in CSS px."""
    text: Optional[str] = None
    region: Optional[dict] = None
    crop: Any = None
    frame: Any = None        # the whole compared area, as captured now
    ctx: Optional[dict] = None
    rect: Optional[dict] = None
    frame_scale: float = 1.0  # the clip scale `frame` was captured at
    notes: list = field(default_factory=list)


def size_mismatch(width: int, height: int, expected_w: float, expected_h: float) -> bool:
    """A capture whose size is not the clip's size at the page's pixel ratio (two px or 2% of slack for rounding).
    Chrome leaves a tab's view at the size of one clip after two captures overlapped, and a capture then comes
    out at the wrong size."""
    return (abs(width - expected_w) > max(2.0, 0.02 * expected_w)
            or abs(height - expected_h) > max(2.0, 0.02 * expected_h))


async def _capture(tab: Any, rect: dict, ctx: dict, scale: float) -> Any:
    from nodriver.cdp import page as cdp_page
    import base64
    from . import image_output
    from .server import _wait
    clip = image_output.viewport_clip({"x": rect["x"], "y": rect["y"], "width": rect["w"], "height": rect["h"]}, ctx)
    dpr = float(ctx.get("dpr") or 1)
    for attempt in (1, 2):
        data = await _wait(tab.send(cdp_page.capture_screenshot(
            format_="png", clip=cdp_page.Viewport(**clip, scale=scale), capture_beyond_viewport=True)),
            timeout=10.0, what="screenshot (region)")
        img = decode(base64.b64decode(data))
        if not size_mismatch(img.shape[1], img.shape[0], rect["w"] * dpr * scale, rect["h"] * dpr * scale):
            return img
        if attempt == 1:
            await asyncio.sleep(0.15)
    raise ShotRegionError(
        f"a capture of {rect['w']:g}x{rect['h']:g} CSS px came out {img.shape[1]}x{img.shape[0]} px, not "
        f"{rect['w'] * dpr * scale:.0f}x{rect['h'] * dpr * scale:.0f} (devicePixelRatio {dpr:g}, scale {scale:g}), twice: "
        f"the tab's view is at another size than its viewport (navigating the tab resets it)")


def _nothing_to_compare(why: str, key: str) -> Look:
    forget(key)
    return Look(notes=[f"{why}; nothing was compared, so this is the whole viewport, and it is the new baseline"])


async def look(tab: Any, mode: str, key: str, scale: float, within: Optional[tuple] = None,
               ignore_iframes: bool = False) -> Look:
    """Capture the viewport once and decide the crop. The caller stores the baseline. `within` (x, y, w, h
    in viewport CSS px) and `ignore_iframes` narrow what "changed" compares."""
    from . import image_output
    ctx = await image_output.viewport_context(tab, timeout=3.0)
    iw, ih = float(ctx.get("innerW") or 0), float(ctx.get("innerH") or 0)
    if iw < 1 or ih < 1:
        raise ShotRegionError("the viewport has no size, so there is nothing to look at")
    full = {"x": 0.0, "y": 0.0, "w": iw, "h": ih}
    dpr = float(ctx.get("dpr") or 1)
    scroll = (float(ctx.get("pageLeft") or 0), float(ctx.get("pageTop") or 0))

    if mode == "mark":
        frame = await _capture(tab, full, ctx, 1.0)
        remember(key, rect=full, ctx=ctx, label="the mark", img=frame)
        return Look(text=(f"baseline set: the viewport as it is now ({iw:g}x{ih:g} CSS px, scroll "
                          f"{scroll[0]:g},{scroll[1]:g}). No picture. screenshot(region='changed') now shows "
                          f"what changes from here."))

    if mode == "content":
        frame = await _capture(tab, full, ctx, scale)
        ppc = frame.shape[1] / iw
        res = content_box(frame)
        out = Look()
        out.frame, out.ctx, out.rect, out.frame_scale = frame, ctx, full, scale
        if not res["found"]:
            out.notes.append(f"region='content': nothing was trimmed, {res['why']}; this is the whole viewport")
            return out
        h, w = frame.shape[:2]
        box = pad_box(res["box"], CONTENT_PADDING * ppc, w, h)
        if box == (0, 0, w, h):
            out.notes.append(f"region='content': nothing was trimmed, the content reaches every edge "
                             f"(margin colour {res['colour']}); this is the whole viewport")
            return out
        out.crop = frame[box[1]:box[3], box[0]:box[2]]
        out.region = css_box(box, full, ppc)
        out.notes.append(
            f"region='content': kept {box_text(out.region)} CSS px of the {iw:g}x{ih:g} viewport "
            f"(margin colour {res['colour']}, tolerance {CONTENT_TOLERANCE} of 255, {CONTENT_PADDING:g} px "
            f"left round the content); trimmed left {out.region['x']:g}, top {out.region['y']:g}, "
            f"right {iw - out.region['x'] - out.region['width']:g}, bottom {ih - out.region['y'] - out.region['height']:g}")
        return out

    # changed
    base = BASELINES.get(key)
    if base is None:
        out = Look(notes=["region='changed': this tab has no baseline yet (no picture taken before), so this is the "
                          "whole viewport, and it is now the baseline: call region='changed' again after the action"])
        return out
    age = time.time() - base.taken
    ref = f"{base.label}, {age_text(age)}"
    if (abs(base.inner[0] - iw) > 0.5 or abs(base.inner[1] - ih) > 0.5 or abs(base.dpr - dpr) > 1e-6):
        return _nothing_to_compare(
            f"region='changed': the viewport changed since the baseline ({ref}): {base.inner[0]:g}x{base.inner[1]:g} "
            f"at devicePixelRatio {base.dpr:g} then, {iw:g}x{ih:g} at {dpr:g} now", key)
    if abs(base.scroll[0] - scroll[0]) > 0.5 or abs(base.scroll[1] - scroll[1]) > 0.5:
        return _nothing_to_compare(
            f"region='changed': the page scrolled since the baseline ({ref}): from {base.scroll[0]:g},{base.scroll[1]:g} "
            f"to {scroll[0]:g},{scroll[1]:g}, and every pixel would read as changed", key)
    ppc = base.ppc
    bw, bh = base.image().shape[1], base.image().shape[0]
    keep_box: Optional[tuple] = None
    skip: list = []
    narrowed = ""
    if within is not None:
        keep_box = _clip_css(within, base.rect, ppc, bw, bh)
        if keep_box is None:
            raise ShotRegionError(
                f"within {box_text({'x': within[0], 'y': within[1], 'width': within[2], 'height': within[3]})} "
                f"does not overlap the area the baseline covers "
                f"({box_text(css_box((0, 0, bw, bh), base.rect, ppc))} CSS px)")
        shown = css_box(keep_box, base.rect, ppc)
        narrowed += f" Compared only inside within={box_text(shown)} CSS px; changes outside it were not looked at."
    if ignore_iframes:
        try:
            raw = await tab.evaluate(_IFRAME_BOXES_JS, return_by_value=True)
            raw = getattr(raw, "value", raw)
            import json as _json
            boxes = _json.loads(str(raw))
        except Exception as exc:
            boxes = None
            narrowed += f" ignore_iframes could not read the iframes ({type(exc).__name__}), so none were left out."
        if boxes is not None:
            for b in boxes:
                clipped = _clip_css(tuple(b), base.rect, ppc, bw, bh)
                if clipped is not None:
                    skip.append(clipped)
            narrowed += (f" {len(skip)} cross-origin iframe box{'es' if len(skip) != 1 else ''} in the compared area "
                         f"left out ({'; '.join(box_text(css_box(b, base.rect, ppc)) for b in skip[:4])}"
                         f"{'; ...' if len(skip) > 4 else ''}); same-origin iframes were compared."
                         if skip else " ignore_iframes: no cross-origin iframe overlaps the compared area, so nothing was left out.")
    frame = await _capture(tab, base.rect, ctx, ppc / dpr)
    threshold = THRESHOLD
    try:
        bimg = base.image()
        if frame.shape != bimg.shape and abs(frame.shape[0] - bimg.shape[0]) <= 2 and abs(frame.shape[1] - bimg.shape[1]) <= 2:
            import cv2  # a screencast crop rounds to whole pixels; one or two px of rounding is not a viewport change
            frame = cv2.resize(frame, (bimg.shape[1], bimg.shape[0]), interpolation=cv2.INTER_AREA)
        if base.quality:
            # A JPEG baseline differs from a lossless capture by up to 130 of 255 at the edge of text
            # (measured). Chrome's JPEG and OpenCV's give the same pixels at the same quality (max diff 0
            # at 60, 80 and 90), so the capture goes through the baseline's own quality first.
            import cv2
            frame = cv2.imdecode(cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, base.quality])[1], cv2.IMREAD_COLOR)
        res = changed_groups(bimg, frame, ppc, threshold, keep_box=keep_box, skip_boxes=tuple(skip))
    except ShotRegionError as exc:
        return _nothing_to_compare(f"region='changed': {exc} (baseline {ref})", key)
    seen = f"the baseline's area {box_text(css_box((0, 0, frame.shape[1], frame.shape[0]), base.rect, ppc))} CSS px"
    ignored = (f"; {res['ignored_groups']} small change{'s' if res['ignored_groups'] != 1 else ''} "
               f"({res['ignored_pixels']} px, under {MIN_AREA:g} CSS px squared each, a text caret or similar) ignored"
               + (" (largest: " + "; ".join(f"{box_text(css_box(g['box'], base.rect, ppc))} CSS px, {g['pixels']} px"
                                            for g in res["ignored_list"]) + "; screenshot(region=...) shows one)"
                  if res["ignored_list"] else "")
               if res["ignored_groups"] else "")
    if res["scrollbars"]:
        ignored += (f"; a change only in the last {SCROLLBAR:g} CSS px of the {' and '.join(res['scrollbars'])} edge, "
                    "as a scrollbar fading in or out makes, ignored")
    whole = base.rect["w"] >= iw - 0.5 and base.rect["h"] >= ih - 0.5
    scope = "" if whole else (f" Only {seen} was compared: the baseline was a region screenshot, and the "
                              f"rest of the screen was not looked at (screenshot(region='mark') records the whole viewport).")
    scope += narrowed
    if res["box"] is None:
        return Look(text=(f"no change since {ref}: compared {seen}; threshold {threshold} of 255 per channel"
                          f"{ignored}.{scope} No picture; the baseline is unchanged."))
    h, w = frame.shape[:2]
    box = pad_box(res["box"], PADDING * ppc, w, h)
    out = Look()
    out.frame, out.ctx, out.rect, out.frame_scale = frame, ctx, base.rect, ppc / dpr
    out.crop = frame[box[1]:box[3], box[0]:box[2]]
    out.region = css_box(box, base.rect, ppc)
    changed_css = css_box(res["box"], base.rect, ppc)
    listed = ""
    if res.get("kept_groups", 1) > 1:
        parts = "; ".join(box_text(css_box(g["box"], base.rect, ppc)) for g in res["groups"])
        listed = (f" {res['kept_groups']} separate areas changed, one box holds them all"
                  f" (the largest{' ' + str(len(res['groups'])) if len(res['groups']) > 1 else ''}: {parts}).")
    out.notes.append(
        f"region='changed': changed since {ref}: {res['changed_pixels']} px in {box_text(changed_css)} CSS px, "
        f"{PADDING:g} px padding added, crop {box_text(out.region)} (threshold {threshold} of 255 per channel"
        f"{ignored}).{listed}{scope} The baseline is now the screen as of this call.")
    return out
