"""Did the pixels under a <canvas> or <video> change? The DOM cannot say.

A WebGL panorama redraws from a drag and touches no node, so the DOM fingerprint of a click or
drag read "NO page change detected" for a view that had turned 46 to 65 degrees. When the
point of an action lies over a canvas (or video), the region is captured small, before and
after, and compared.

Honest about animation: two samples are taken before the action, `GAP` apart. A canvas that
differs between those two draws by itself, so its change after the action proves nothing and
the result says so.

The measure is the share of pixels whose grey value moved by more than `PIXEL_DELTA` of 255
(not the mean difference: a small bright patch that moves has a tiny mean). The region is
captured at most `MAX_SIDE` pixels on the long side, as PNG (lossless: JPEG noise would read as
change). The canvas counts as changed when at least `CHANGED_SHARE` of its pixels moved, and not
fewer than `MIN_PIXELS` of them. Limits: a change smaller than about 1/`MAX_SIDE` of the
canvas side can vanish in the downscale; an animation slower than `GAP`, or one that
pauses, is not seen before the action; the capture is what the screen shows over the canvas, so an
element drawn on top of it counts too; a canvas inside an iframe is not found from the
top document and is reported as not measured.
"""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any, Optional


GAP = 0.08
MAX_SIDE = 96
PIXEL_DELTA = 12
CHANGED_SHARE = 0.002
MIN_PIXELS = 3

# Every canvas or video under the point, topmost first, including ones under an overlay div
# (pannellum lays a transparent drag-catcher over its canvas) and inside open shadow roots.
_LOCATE_JS = """
(() => {
  const x = %(x)s, y = %(y)s;
  const seen = new Set(), found = [];
  const scan = (root) => {
    for (const el of root.elementsFromPoint(x, y)) {
      if (seen.has(el)) continue;
      seen.add(el);
      if (el.tagName === 'CANVAS' || el.tagName === 'VIDEO') found.push(el);
      if (el.shadowRoot) scan(el.shadowRoot);
    }
  };
  scan(document);
  const inFrame = seen.size && [...seen].some(e => e.tagName === 'IFRAME' || e.tagName === 'FRAME');
  if (!found.length) return JSON.stringify({found: false, iframe: !!inFrame});
  const el = found[0], r = el.getBoundingClientRect();
  const x0 = Math.max(0, r.left), y0 = Math.max(0, r.top);
  const x1 = Math.min(innerWidth, r.right), y1 = Math.min(innerHeight, r.bottom);
  return JSON.stringify({found: true, tag: el.tagName.toLowerCase(),
    x: x0, y: y0, w: x1 - x0, h: y1 - y0, sx: scrollX, sy: scrollY});
})()
"""

_RAF_JS = "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(1))))"


async def locate(tab: Any, x: float, y: float) -> dict:
    """{found, tag, x, y, w, h, sx, sy} for the canvas or video at a viewport point."""
    from . import server as _srv  # read at call time, so a patch on server.evaluate_isolated reaches it
    raw = await _srv.evaluate_isolated(tab, _LOCATE_JS % {"x": json.dumps(x), "y": json.dumps(y)})
    return json.loads(raw) if raw else {}


async def sample(tab: Any, region: dict) -> tuple[bytes, tuple[int, int]]:
    """The region as grey bytes at most MAX_SIDE across, and its (height, width)."""
    import cv2
    import numpy as np
    from nodriver.cdp import page as cdp_page
    w, h = float(region["w"]), float(region["h"])
    if w < 2 or h < 2:
        raise ValueError("the canvas has no visible area")
    scale = min(1.0, MAX_SIDE / max(w, h))
    clip = cdp_page.Viewport(x=float(region["x"]) + float(region.get("sx", 0)),
                             y=float(region["y"]) + float(region.get("sy", 0)),
                             width=w, height=h, scale=scale)
    data = await asyncio.wait_for(
        tab.send(cdp_page.capture_screenshot(format_="png", clip=clip)), 4.0)
    img = cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError("the capture could not be decoded")
    if max(img.shape) > MAX_SIDE:  # a device pixel ratio above 1 scales the capture up
        f = MAX_SIDE / max(img.shape)
        img = cv2.resize(img, (max(1, round(img.shape[1] * f)), max(1, round(img.shape[0] * f))),
                         interpolation=cv2.INTER_AREA)
    return img.tobytes(), (img.shape[0], img.shape[1])


def moved_share(a: bytes, b: bytes) -> float:
    """The share of pixels whose grey value differs by more than PIXEL_DELTA."""
    import numpy as np
    if len(a) != len(b) or not a:
        raise ValueError("the two captures differ in size")
    x = np.frombuffer(a, np.uint8).astype(np.int16)
    y = np.frombuffer(b, np.uint8).astype(np.int16)
    return float((np.abs(x - y) > PIXEL_DELTA).sum()) / len(a)


def is_change(share: float, pixels: int) -> bool:
    return share >= CHANGED_SHARE and share * pixels >= MIN_PIXELS - 1e-9


async def before(tab: Any, x: float, y: float) -> dict:
    """Two samples of the canvas under (x, y), GAP apart. {} when no canvas is there.

    Never raises: a canvas that could not be measured says why, so the outcome does not claim
    "did not change" for something that was not looked at.
    """
    try:
        loc = await locate(tab, x, y)
    except Exception as e:
        return {"error": f"the point could not be checked for a canvas ({type(e).__name__})"}
    if not loc.get("found"):
        if loc.get("iframe"):
            return {"error": "the point is over an iframe, and a canvas inside one is not measured"}
        return {}
    info = {"tag": loc["tag"], "region": loc}
    try:
        s0, shape = await sample(tab, loc)
        await asyncio.sleep(GAP)
        s1, shape1 = await sample(tab, loc)
        if shape != shape1:
            raise ValueError("the canvas changed size while it was sampled")
        info.update(s1=s1, shape=shape, animating=is_change(moved_share(s0, s1), len(s0)))
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
    return info


async def after(tab: Any, prior: dict, elapsed: float = 1.0) -> dict:
    """The verdict for the canvas sampled in `before`: changed, unchanged or unmeasured.

    Waits two animation frames first, so a view redrawn on the next frame is not read too
    early. `elapsed` is how long the action's own wait took; a quick one gets one more look.
    """
    out = {"tag": prior.get("tag"), "animating": bool(prior.get("animating"))}
    if prior.get("error") or "s1" not in prior:
        out.update(verdict="unmeasured", why=prior.get("error", "no sample before the action"))
        return out
    try:
        from . import server as _srv
        try:
            await asyncio.wait_for(_srv.evaluate_isolated(tab, _RAF_JS), 0.3)
        except Exception:
            pass  # a hidden tab runs no frames; the sample is still taken
        loc = prior["region"]
        now, shape = await sample(tab, loc)
        if shape != prior["shape"]:
            raise ValueError("the canvas changed size")
        share = moved_share(prior["s1"], now)
        if not is_change(share, len(now)) and elapsed < 0.15:
            await asyncio.sleep(0.12)
            now, shape = await sample(tab, loc)
            share = moved_share(prior["s1"], now)
        out.update(verdict="changed" if is_change(share, len(now)) else "unchanged",
                   share=round(share, 4))
    except Exception as e:
        out.update(verdict="unmeasured", why=f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)
    return out


def note(canvas: Optional[dict]) -> str:
    """A sentence for the outcome ('' when there was no canvas), without a leading separator."""
    if not canvas:
        return ""
    tag = canvas.get("tag") or "canvas"
    verdict = canvas.get("verdict")
    if verdict == "unmeasured":
        return f"{tag} pixels were not measured ({canvas.get('why')})"
    if canvas.get("animating"):
        return (f"the {tag} was already changing before the action, so its change proves nothing "
                f"({'its pixels differ again afterwards' if verdict == 'changed' else 'its pixels match the last sample'})")
    if verdict == "changed":
        return f"{tag} pixels changed ({canvas['share']:.1%} of the region)"
    return f"{tag} pixels did not change"
