"""Reading the page: snapshot, text, HTML, links, attributes, screenshot, PDF, element
inspection, frames and scraping.

Moved out of server.py unchanged. The snapshot writes nothing to the page: it runs in an
isolated world and refs live on the server.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import re
from typing import Any, Literal, Optional, Union

from nodriver.cdp import runtime as cdp_runtime

from .. import image_output as _image_output
from .. import scroll_track
from .. import shot_region as _shot_region
from .._app import mcp
from ..helpers import (
    confined_output_path, cut_url, err, get_url, ok, parse_json, private_staging, select_tab,
    short_url,
    ts_filename,
    write_private,
)
from .. import page_masks
from ..refs import MAX_FRAMES, all_frames, collect_snapshot, frame_world, resolve_ref
from ..result_types import structured_json
from .. import server as _srv
from ..snapshot import (
    element_fingerprint,
    format_snapshot,
    snapshot_hash,
    snapshot_options,
    snapshot_scope_signature,
)
from ..top_level_await import evaluate_repl, is_await_syntax_error
from ..state import EXPORT_DIR, SCREENSHOT_DIR, BrowserState, ensure_dirs

# Ceiling for base64 image bodies inlined into a tool result. Clients reject
# oversized results outright, which throws away the whole call — better to hand
# back the file path and tell the caller how to shrink the shot.
B64_INLINE_LIMIT = int(os.environ.get("B64_INLINE_LIMIT", "60000"))


# ══════════════════════════════════════════════════════════════════════════
# 3. DOM / CONTENT
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def browser_snapshot(
    mode: Literal["interactive_compact", "full", "fast", "viewport"] = "interactive_compact",
    diff_from_last: bool = True,
    delta: bool = True,
    max_elements: int = 100,
    container_selector: Optional[str] = None,
    viewport_only: bool = False,
    role: Optional[str] = None,
    name_contains: Optional[str] = None,
    include_hidden: bool = False,
    include_frames: bool = True,
) -> str:
    """Ref-indexed list of the interactive elements on the active tab.

    Reaches into iframes (cross-origin too) and open shadow roots, marked `frame=fN` / `shadow`; their refs
    work like any other. Closed shadow roots cannot be measured. A field carries its label as label="..."
    (from <label for>, a label around it, or aria-labelledby); name_contains matches it. Rows that would print
    the same get in="..." (nearest region or heading, or those of their iframe); the options of an open list with
    no ARIA roles show as `role=option?` (guessed), with refs that click like any other. An element with no role or
    tabindex that shows a pointer cursor its parent lacks, or has an onclick, shows as `role=clickable?` with
    `at=x,y` (its middle): a checkbox drawn as a div, the tiles of a grid. Not for a box over 40% of the viewport,
    one that holds interactive elements or three or more alike pointer children, or anything inside a button or
    link; at most 60. Ad and tracker frames (a fixed host list) are counted in one line, not walked.

    Refs (e0, e1, ...) live on the server, mapped to CDP node ids; the snapshot runs in an isolated world and
    writes nothing to the page. EVERY snapshot replaces all refs; a superseded ref, or one whose element is
    gone, fails saying so instead of hitting the wrong element. The report states matched / measured /
    eligible / returned / omitted for the walk that made the list, so a filtered result never reads as
    "this page has nothing on it". The filters below compose (all given ones apply together), and nothing
    is left out in silence.

    Args:
        mode: "interactive_compact" (default): full fidelity minus non-interactive elements with no accessible
            name (a nameless ``<img alt="">``) and the row of a label whose field is listed, each drop counted.
            "full": same shape as mcp-camoufox, keeps those. "fast": reduced selector, no getComputedStyle,
            minimal attrs (2-3× faster, less per element). "viewport": full fidelity, only elements inside the
            current scroll viewport (pair with scroll to read segment by segment).
        diff_from_last: True (default) caches the DOM hash per tab and per option scope; when the same scope
            on the same document and URL hashes the same, the list is not re-serialized. A reload or a return
            to the same URL never reports "unchanged": the refs held died with the old document.
        delta: True (default) prefixes elements added or changed since this tab's previous snapshot in the same
            scope with ``*``. A scope's first snapshot marks everything.
        max_elements: cap on returned elements; 0 = no cap. Elements past it are counted as `omitted`.
        container_selector: measure only inside the elements matching this CSS. Matching nothing is reported
            as an empty scope, not an empty page. Invalid CSS is an error (`:has-text()` is Playwright, not CSS).
        viewport_only: drop elements fully outside the current viewport.
        role: comma-separated roles to keep, explicit or implicit ("button,link"); "clickable" keeps only the
            guessed role=clickable? rows, "option" the guessed options.
        name_contains: case-insensitive substring of the accessible name (aria-label / alt / title / text /
            value / placeholder).
        include_hidden: also return elements that are not rendered, marked `hidden` (counted either way).
        include_frames: False measures the main frame only. max_elements covers the whole page, main frame
            first; viewport_only judges frame content against its own frame's viewport.
    """
    try:
        tab = BrowserState.active_tab()
        options = snapshot_options(
            mode=mode,
            container_selector=container_selector,
            viewport_only=viewport_only,
            role=role,
            name_contains=name_contains,
            include_hidden=include_hidden,
            max_elements=max_elements,
            include_frames=include_frames,
        )
        walk = await _srv._wait(collect_snapshot(tab, options), what="browser_snapshot")
        elements = walk.elements
        counts = dict(walk.counts)
        counts["frames"] = {
            "walked": walk.frames, "failed": walk.failed,
            "skipped": walk.skipped, "limit": MAX_FRAMES,
            "gone": walk.gone, "ads": walk.ads,
        }
        url, title = await _srv._page_facts_for_report(tab)
        h = snapshot_hash(elements)
        doc_token = walk.doc_token()
        cache_key = _srv._target_key(tab)
        scope_sig = snapshot_scope_signature(options)
        scopes = _SNAPSHOT_CACHE.setdefault(cache_key, {})
        last = scopes.get(scope_sig)
        # A matching hash on a DIFFERENT document is not "unchanged": the page
        # was reloaded or navigated, every ref was reissued, and answering
        # "unchanged; details omitted" would leave the caller holding refs that
        # no longer exist while believing nothing moved.
        same_document = bool(doc_token) and bool(last) and last.get("doc") == doc_token
        if (
            diff_from_last
            and last
            and same_document
            and last["url"] == url
            and last["hash"] == h
        ):
            return ok(format_snapshot(
                [], url, title, mode=mode, unchanged_from=h,
                changed_fingerprints=set() if delta else None,
                total_count=int(last.get("count", len(elements))),
                options=options,
            ))
        fingerprints = {element_fingerprint(el) for el in elements}
        # Only compare against a previous snapshot of the SAME document; after a
        # reload every element is legitimately new.
        previous = set(last.get("fingerprints", ())) if same_document else set()
        changed = fingerprints - previous if same_document else fingerprints
        scopes[scope_sig] = {
            "url": url,
            "hash": h,
            "doc": doc_token,
            "fingerprints": fingerprints,
            "count": len(elements),
        }
        # Bound the per-target cache: distinct option sets are cheap to create
        # and would otherwise accumulate for the life of the tab.
        while len(scopes) > _SNAPSHOT_CACHE_SCOPES_PER_TAB:
            scopes.pop(next(iter(scopes)))
        return ok(format_snapshot(
            elements,
            url,
            title,
            mode=mode,
            changed_fingerprints=changed if delta else None,
            counts=counts,
            options=options,
        ))
    except Exception as e:
        return err(str(e))


# Per-tab snapshot state for diff_from_last (cleared on browser_close / reset).
# Two levels: target key -> option-scope signature -> {url, hash, doc,
# fingerprints, count}. _clear_tab_scoped_state pops the whole target.
_SNAPSHOT_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_SNAPSHOT_CACHE_SCOPES_PER_TAB = 8


@mcp.tool()
async def screenshot(
    filename: Optional[str] = None,
    full_page: bool = False,
    return_base64: bool = False,
    format: Literal["auto", "png", "jpeg"] = "auto",
    quality: Optional[int] = None,
    region: Optional[Union[dict, Literal["changed", "content", "mark"]]] = None,
    region_selector: Optional[str] = None,
    max_dimension: int = 1920,
    output_mode: Literal["artifact", "inline_image", "path", "base64"] = "artifact",
    tab: Optional[int] = None,
    scale: float = 1.0,
    within: Optional[list[float]] = None,
    ignore_iframes: bool = False,
) -> str:
    """Screenshot the active tab, saved to ~/.mcp-stealth/screenshots/.

    Args:
        filename: output name (default timestamped)
        full_page: stitch the entire page height (slower, larger file)
        return_base64: append the base64 body (for vision models). Refused, with the path and advice, when the
            encoded body would exceed B64_INLINE_LIMIT.
        format: "auto" (from extension, default), "png" (lossless), or "jpeg" (smaller)
        quality: JPEG quality 1-100 (default 80), ignored for PNG
        region: clip to {x, y, width, height} in CSS pixels relative to the viewport (as getBoundingClientRect()
            and mouse_click_xy), NOT device/captured pixels; 2-5× faster for small crops. Or "changed" (crop to
            what changed since this tab's last picture; no picture when nothing did; the first call only
            records a baseline), "mark" (record one, no picture), "content" (trim the plain margin).
        region_selector: CSS selector to crop to; its bounding box is measured for you. Prefer it to `region`
            (no manual coordinates); it wins if both are given. With a list ("a, b") or any selector that
            matches several elements, the FIRST in document order is cropped, and the result names it (tag,
            id, classes, rect) and the match count.
        max_dimension: if width or height exceeds this (px), the image is resized proportionally (OpenCV
            INTER_AREA). The default 1920 stays under the 2000 px per-side limit of model image inputs, also
            for long full_page captures or hi-DPR emulation. 0 turns resizing off. It is applied after `scale`
            and wins: a scaled region larger than max_dimension is shrunk back, and the result says so (pass
            max_dimension=0 to keep the enlarged size).
        scale: for `region` or `region_selector` only: multiplies the captured resolution on top of the page's
            DPR, from 0.1 to 4 (default 1; outside that, or without a region, it is refused). scale=2 on a
            200x100 CSS px region at DPR 1 gives 400x200 px, rendered at that size and not stretched. The
            result names the scale and the output size. `screenshot_element` has `scale` too.
        within: [x, y, width, height] in viewport CSS pixels, for region="changed" only: compare only inside this
            box, so a change elsewhere (an animated ad, a clock) cannot be the one that is returned. The box is
            clipped to the area the baseline covers; one that does not overlap it is refused. The result names
            what it looked at.
        ignore_iframes: for region="changed" only: leave out the boxes of cross-origin iframes (ads, embeds,
            whose content a page script cannot read) from the comparison. Same-origin iframes are still compared
            (use `within` to leave one out). The result says how many boxes were left out. A change the diff
            drops for being under the minimum area (40 CSS px squared) is listed with its box, so a small real
            change is not lost silently: aim `within` at it.
    """
    try:
        try:
            scale = _image_output.check_scale(scale)
        except ValueError as exc:
            return err(str(exc))
        if scale != 1.0 and not (region or region_selector):
            return err("scale applies to region or region_selector only; "
                       "pass one, or use screenshot_element(scale=...). Nothing was captured")
        if output_mode not in ("artifact", "inline_image", "path", "base64"):
            return err("output_mode must be artifact, inline_image, path, or base64")
        tab = select_tab(tab)
        mode: Optional[str] = None
        if isinstance(region, str):
            mode, region = region, None
            if mode not in _shot_region.MODES:
                return err(f"region must be an object {{x, y, width, height}} or one of "
                           f"{', '.join(repr(m) for m in _shot_region.MODES)}, got {mode!r}")
            if region_selector or full_page:
                return err(f"region={mode!r} looks at the viewport; it cannot be combined with "
                           f"{'region_selector' if region_selector else 'full_page'}. Nothing was captured")
        if (within is not None or ignore_iframes) and mode != "changed":
            return err("within and ignore_iframes narrow region='changed' (the difference since the last "
                       "picture); pass region='changed' with them, or use region={x, y, width, height} to crop. "
                       "Nothing was captured")
        if within is not None:
            try:
                within = _shot_region.check_within(within)
            except ValueError as exc:
                return err(f"{exc}. Nothing was captured")
        shot_key = _srv._target_key(tab)
        if mode == "mark":
            try:
                return ok((await _shot_region.look(tab, "mark", shot_key, scale)).text or "")
            except _shot_region.ShotRegionError as exc:
                return err(f"{exc}; nothing was recorded")
        ensure_dirs()
        # quality only means something for JPEG, so asking for it with no name and no format
        # is asking for a JPEG. It used to give shot-<ts>.png and drop the quality unsaid.
        wants_jpeg = format == "auto" and quality is not None and not filename
        fname = filename or ts_filename("shot", "jpg" if wants_jpeg else "png")
        path = confined_output_path(SCREENSHOT_DIR, fname, make_parents=True)
        ext = path.suffix.lower().lstrip(".")
        if format == "auto":
            fmt = "png" if ext == "png" else "jpeg"
        else:
            fmt = format
        format_notes = []
        if quality is not None and fmt == "png":
            why = "format='png'" if format == "png" else "from the .png name"
            format_notes.append(
                f"quality={quality} not applied: the file is PNG, which is lossless ({why}); "
                "pass format='jpeg' or a .jpg filename for a JPEG at that quality")
        # Resolve region_selector → region. Measuring the box here is what makes
        # the "which coordinate space?" question disappear for the caller.
        if region_selector:
            expr = ("(() => { const all = document.querySelectorAll(%s); const e = all[0]; if (!e) return '';"
                    " const r = e.getBoundingClientRect();"
                    " let d = e.tagName.toLowerCase(); if (e.id) d += '#' + e.id;"
                    " const c = typeof e.className === 'string' ? e.className.trim().split(/\\s+/).filter(Boolean) : [];"
                    " if (c.length) d += '.' + c.slice(0, 3).join('.') + (c.length > 3 ? '...' : '');"
                    " return JSON.stringify({x: r.left, y: r.top, width: r.width,"
                    " height: r.height, matches: all.length, desc: d.slice(0, 120)}); })()"
                    % json.dumps(region_selector))
            v = await tab.evaluate(expr, return_by_value=True)
            v = v.value if hasattr(v, "value") and not isinstance(v, str) else v
            if not v:
                return err(f"region_selector not found: {region_selector}")
            box = json.loads(v)
            if box["width"] <= 0 or box["height"] <= 0:
                return err(f"region_selector {region_selector!r} has zero size "
                           f"({box['width']}×{box['height']}) — element is not rendered"
                           + (f"; it is the first of {box['matches']} matches in document order"
                              if box.get("matches", 1) > 1 else ""))
            matches = box.pop("matches", 1)
            desc = box.pop("desc", region_selector)
            format_notes.append(
                f"region_selector matched {matches} element{'s' if matches != 1 else ''}; "
                + ("the first in document order was used: " if matches > 1 else "used: ")
                + f"{desc} at x={box['x']:.0f} y={box['y']:.0f} {box['width']:.0f}×{box['height']:.0f} "
                  "CSS px (viewport)"
                + ("; narrow the selector to capture another" if matches > 1 else ""))
            region = box

        # region="changed" / "content": one look at the viewport decides the crop and also is the capture.
        looked = None
        if mode:
            try:
                looked = await _shot_region.look(tab, mode, shot_key, scale, within=within,
                                                ignore_iframes=ignore_iframes)
            except _shot_region.ShotRegionError as exc:
                return err(f"{exc}; nothing was captured")
            if looked.text:
                return ok(looked.text)
            format_notes.extend(looked.notes)
            region = looked.region
            if looked.crop is None and scale != 1.0:
                format_notes.append(f"scale {scale:g} not applied: the whole viewport was returned (scale is for a region)")
                scale = 1.0
        base_ctx: Optional[dict] = None
        raw_capture: Optional[bytes] = None

        # Region clip → use raw CDP; nodriver's save_screenshot doesn't expose clip
        if region:
            from nodriver.cdp import page as cdp_page
            if looked is not None and looked.crop is not None and abs(looked.frame_scale - scale) < 1e-6:
                data = _shot_region.encode(looked.crop, fmt, quality)
                base_ctx = looked.ctx
            else:
                # capture_beyond_viewport makes the clip PAGE space, and region is viewport
                # space, so on a scrolled page the raw numbers capture some other strip.
                base_ctx = await _image_output.viewport_context(tab)
                page_box = _image_output.viewport_clip(region, base_ctx)
                clip = cdp_page.Viewport(**page_box, scale=scale)
                kwargs: dict[str, Any] = {"format_": fmt, "clip": clip, "capture_beyond_viewport": True}
                if fmt == "jpeg" and quality is not None:
                    kwargs["quality"] = int(quality)
                b64 = await _srv._wait(tab.send(cdp_page.capture_screenshot(**kwargs)),
                                  what="screenshot (region)")
                data = base64.b64decode(b64)
                raw_capture = data
            write_private(path, data)
        else:
            if not full_page:
                # The viewport as the capture will see it, for the baseline region="changed" compares with.
                try:
                    base_ctx = await _image_output.viewport_context(tab, timeout=2.0)
                except Exception:
                    base_ctx = None
            # Multi-strategy capture — pages with stuck JS / heavy SPAs can
            # make tab.save_screenshot hang because nodriver's wrapper waits
            # for paint stability and file IO. We try fastest viewport
            # capture first, then full_page if requested.
            save_kwargs: dict[str, Any] = {
                "filename": str(path),
                "format": fmt,
                "full_page": full_page,
            }
            if fmt == "jpeg" and quality is not None:
                save_kwargs["quality"] = int(quality)
            # Collect per-strategy errors so the final message tells the
            # caller exactly which paths failed and how — no more single
            # "last error" mystery.
            strategy_errors: list[str] = []
            captured = False
            try:
                # nodriver opens the file itself: it writes a private temporary file, which
                # replaces `path` only once it holds the capture.
                with private_staging(path) as staged:
                    await _srv._wait(tab.save_screenshot(**{**save_kwargs, "filename": str(staged)}),
                                timeout=15.0, what="screenshot (nodriver)")
                captured = True
            except page_masks.MaskRefused as refusal:
                return err(str(refusal))
            except Exception as e1:
                strategy_errors.append(f"nodriver(15s): {type(e1).__name__}: {e1}")
            if not captured:
                # Fallback 1: raw CDP Page.captureScreenshot — bypasses
                # nodriver's paint-wait hooks.
                try:
                    from nodriver.cdp import page as cdp_page
                    cdp_kwargs: dict[str, Any] = {"format_": fmt,
                                                    "capture_beyond_viewport": bool(full_page)}
                    if fmt == "jpeg" and quality is not None:
                        cdp_kwargs["quality"] = int(quality)
                    b64 = await _srv._wait(
                        tab.send(cdp_page.capture_screenshot(**cdp_kwargs)),
                        timeout=10.0, what="screenshot (CDP raw)",
                    )
                    write_private(path, base64.b64decode(b64))
                    captured = True
                except page_masks.MaskRefused as refusal:
                    return err(str(refusal))
                except Exception as e2:
                    strategy_errors.append(f"cdp_raw(10s): {type(e2).__name__}: {e2}")
            if not captured:
                # Fallback 2: viewport-only JPEG (smallest payload, no
                # full-page stitching). Last resort before giving up.
                try:
                    from nodriver.cdp import page as cdp_page
                    b64 = await _srv._wait(
                        tab.send(cdp_page.capture_screenshot(
                            format_="jpeg", quality=60,
                            capture_beyond_viewport=False,
                        )),
                        timeout=8.0, what="screenshot (viewport JPEG)",
                    )
                    write_private(path, base64.b64decode(b64))
                    captured = True
                except page_masks.MaskRefused as refusal:
                    return err(str(refusal))
                except Exception as e3:
                    strategy_errors.append(f"viewport_jpeg(8s): {type(e3).__name__}: {e3}")
            if captured and not full_page:
                try:
                    raw_capture = path.read_bytes()
                except OSError:
                    raw_capture = None
            if not captured:
                # Probe whether JS is actually responsive — if evaluate()
                # works, the screenshot path itself is the bottleneck (CDP /
                # GPU / profile-state issue), not page JS.
                hint = "browser_recover() to force-restart, or browser_close() + browser_launch(persistent=False)"
                current_url = ""
                try:
                    current_url = await _srv._wait(tab.evaluate("location.href"),
                                              timeout=2.0, what="url probe") or ""
                except Exception:
                    pass
                try:
                    rs = await _srv._wait(tab.evaluate("document.readyState"),
                                      timeout=2.0, what="js probe")
                    if rs:
                        # about:blank has no paintable content — common foot-gun
                        # right after browser_launch with default URL.
                        if current_url in ("about:blank", "", "chrome://newtab/"):
                            hint = (f"page is {current_url or 'about:blank'} — nothing to paint. "
                                    "navigate() to a real URL first, then screenshot().")
                        else:
                            hint = (f"page JS responsive (readyState={rs}, url={current_url}) — "
                                    f"CDP screenshot path is stuck. {hint}")
                    else:
                        hint = f"page JS unresponsive too. {hint}"
                except Exception:
                    hint = f"page JS also unresponsive (evaluate timed out). {hint}"
                return err(
                    "screenshot failed across all 3 strategies. "
                    + " | ".join(strategy_errors) + ". " + hint
                )

        # Auto-downscale if either dimension exceeds max_dimension.
        # Uses cv2 (already a dep via opencv-python). INTER_AREA = best for shrinking.
        resized_info = ""
        resize_scale = 1.0
        final_size: tuple[int, int] | None = None
        if max_dimension and max_dimension > 0:
            try:
                import cv2
                img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
                if img is not None:
                    h, w = img.shape[:2]
                    final_size = (w, h)
                    longest = max(h, w)
                    if longest > max_dimension:
                        shrink = max_dimension / longest
                        new_w = int(round(w * shrink))
                        new_h = int(round(h * shrink))
                        resized = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)
                        params = ([cv2.IMWRITE_JPEG_QUALITY, int(quality or 85)]
                                  if fmt == "jpeg" else [])
                        encoded, buf = cv2.imencode(path.suffix or ".png", resized, params)
                        if not encoded:
                            raise ValueError("resize could not be encoded")
                        write_private(path, buf.tobytes())
                        resized_info = f" [resized {w}×{h} → {new_w}×{new_h}]"
                        resize_scale = new_w / w
                        final_size = (new_w, new_h)
            except Exception:
                # Resizing is best-effort; original file is already saved.
                pass
        # The baseline for region="changed" is the capture as taken (before any shrink), kept as bytes.
        try:
            if full_page:
                _shot_region.forget(shot_key)
            elif looked is not None and looked.frame is not None:
                _shot_region.remember(shot_key, rect=looked.rect, ctx=looked.ctx, img=looked.frame,
                                      label=f"{path.name}")
            elif base_ctx is not None and raw_capture is not None:
                if region:
                    rect = {"x": region.get("x", 0), "y": region.get("y", 0),
                            "w": region["width"], "h": region["height"]}
                else:
                    rect = {"x": 0, "y": 0, "w": base_ctx["innerW"], "h": base_ctx["innerH"]}
                _shot_region.remember(shot_key, rect=rect, ctx=base_ctx, raw=raw_capture,
                                      label=path.name,
                                      quality=int(quality or 80) if fmt == "jpeg" else None)
            else:
                _shot_region.forget(shot_key)
        except Exception:
            _shot_region.forget(shot_key)
        if scroll_track.known(tab):  # a click by coordinates compares with where this picture was taken
            with contextlib.suppress(Exception):
                await scroll_track.note(tab, "the last screenshot")
        format_notes.extend(await _coordinate_note(
            tab, resize_scale * scale, final_size, region if region else None, full_page))
        if resized_info:
            format_notes.insert(0, resized_info.strip())
        if region and scale != 1.0:
            out_w, out_h = final_size or _image_output.image_dimensions(path.read_bytes())[:2]
            line = (f"scale {scale:g}: region {float(region['width']):g}×{float(region['height']):g} CSS px "
                    f"saved as {out_w}×{out_h} px")
            if resized_info:
                line += f"; max_dimension={max_dimension} shrank it from the {scale:g}x capture (max_dimension=0 keeps it)"
            format_notes.insert(0, line)
        data = path.read_bytes()
        mode = "base64" if return_base64 else output_mode
        if mode == "base64":
            inline, inline_mime, note = _image_output.shrink_for_inline(
                data, "image/png" if fmt == "png" else "image/jpeg", limit=B64_INLINE_LIMIT
            )
            if inline is None:
                return _image_output.image_response(
                    path, data, mode="path", notes=[note, "base64 omitted after bounded downscaling"]
                )
            notes = list(format_notes)
            if note:
                notes.insert(0, "auto-shrunk: " + note if "re-encoded" in note else note)
            return _image_output.image_response(
                path, data, mode="base64", mime=inline_mime, b64_body=inline, notes=notes
            )
        return _image_output.image_response(
            path, data, mode=mode, mime=("image/png" if fmt == "png" else "image/jpeg"),
            facts={"full_page": full_page, "region": bool(region), "tab": tab},
            notes=format_notes or None,
        )
    except Exception as e:
        return err(str(e))


async def _coordinate_note(tab, resize_scale: float, size: Optional[tuple[int, int]],
                           region: Optional[dict], full_page: bool) -> list[str]:
    """How a point in the saved image maps to mouse_click_xy, when it is not 1:1.

    A capture is taken at devicePixelRatio and then shrunk to max_dimension, so a point read
    off the image is not a CSS pixel: a 2560 px wide viewport saved at 1920 px put every click
    a quarter off, and the result only said "[resized ...]".
    """
    try:
        ctx = await _image_output.viewport_context(tab, timeout=2.0)
        dpr = float(ctx.get("dpr") or 1)
    except Exception as exc:
        if resize_scale == 1.0:
            return []
        return [f"image resized by {resize_scale:.4g}; devicePixelRatio not measured "
                f"({type(exc).__name__}), so CSS coordinates = image coordinates / "
                f"({resize_scale:.4g} × devicePixelRatio)"]
    css_per_px = 1.0 / (dpr * resize_scale)
    one_to_one = abs(css_per_px - 1.0) < 1e-3
    # A region or a full page has an offset to add or take off even at a scale of 1.
    if one_to_one and not region and not full_page:
        return []
    r = f"{css_per_px:.4g}"
    head = (f"coordinates: 1 image px = {r} CSS px (devicePixelRatio {dpr:g}, "
            f"resize scale {resize_scale:.4g}"
            + (f", saved {size[0]}×{size[1]}" if size else "") + ")")
    if region:
        x0, y0 = float(region.get("x", 0)), float(region.get("y", 0))
        how = (f"mouse_click_xy(x={x0:g} + image_x × {r}, y={y0:g} + image_y × {r}), "
               "the region's viewport offset added")
    elif full_page:
        left = float(ctx.get("pageLeft") or 0)
        top = float(ctx.get("pageTop") or 0)
        how = (f"page point = (image_x × {r}, image_y × {r}); mouse_click_xy needs the viewport "
               f"point: mouse_click_xy(x=image_x × {r} − {left:g}, y=image_y × {r} − {top:g}), "
               "the scroll offset taken off both")
    else:
        how = (f"mouse_click_xy(x=image_x × {r}, y=image_y × {r}) "
               f"(viewport CSS px, origin at the viewport's top left)")
    return [f"{head}: {how}"]


async def _visible_text_of(tab, el) -> str:
    """innerText of a resolved element — excludes script/style/hidden nodes.

    nodriver's `Element.text_all` is textContent-based, so on script-heavy pages
    it returns inlined JS/JSON that a human never sees. innerText is the
    rendering-aware equivalent. Falls back to text_all if the JS call fails.
    """
    try:
        v = await el.apply("function() { return this.innerText; }")
        v = v.value if hasattr(v, "value") and not isinstance(v, str) else v
        if v is not None:
            return str(v)
    except Exception:
        pass
    return el.text_all or ""


@mcp.tool()
async def get_text(
    selector: Optional[str] = None,
    ref: Optional[str] = None,
    raw: bool = False,
    tab: Optional[int] = None,
    frames: bool = True,
) -> str:
    """Return visible text without changing active tab selection or focus.

    For the whole page, the text of every iframe follows the page's own, each under a
    line naming the frame (cross-origin and nested frames too, read in an isolated world,
    so nothing is written to the page). A frame that could not be read is named with the
    reason. frames=False returns the top document only.
    """
    try:
        page = select_tab(tab)
        if ref:
            el = await resolve_ref(ref, page)
            if el is None:
                return err(f"ref {ref} not found")
            hidden = await page_masks.element_mask(page, el)
            if hidden:
                return ok(page_masks.masked_text(hidden))
            if raw:
                return ok(el.text_all or "")
            return ok(await _visible_text_of(page, el))
        if selector:
            el = await page.query_selector(selector)
            if el is None:
                return err(f"selector not found: {selector}")
            hidden = await page_masks.element_mask(page, el)
            if hidden:
                return ok(page_masks.masked_text(hidden))
            if raw:
                return ok(el.text_all or "")
            return ok(await _visible_text_of(page, el))
        expr = "document.body.textContent" if raw else "document.body.innerText"
        result = await _srv._wait(page.evaluate(expr, return_by_value=True), what="get_text")
        text = result.value if hasattr(result, "value") and not isinstance(result, str) else result
        text = str(text or "")
        if frames:
            text += await _frame_texts(page, raw)
        return ok(text)
    except Exception as e:
        return err(str(e))


# innerText of a document that is not rendered (an iframe with display:none, such as a
# payment provider's hidden helper frame) is its textContent, script bodies included: Google
# Pay's payframe read as a page of minified JS. Such a frame is named, not read.
_FRAME_TEXT_JS = ("(() => { const b = document.body; if (!b) return {rendered: true, text: ''};"
                  " const rendered = b.getClientRects().length > 0;"
                  " return {rendered, text: (rendered || %s) ? (b.%s || '') : ''}; })()")


async def _frame_texts(page, raw: bool) -> str:
    """The text of each child frame, under a line naming it; "" when the page has none.
    Read in each frame's isolated world: the DOM is shared, nothing is added to the page."""
    try:
        found = await _srv._wait(all_frames(page), what="get_text frames")
    except Exception as e:
        return f"\n\n[frames not read: {str(e)[:160] or type(e).__name__}]"
    parts, hidden, seen = [], [], 0
    for record in found:
        if record.get("depth", 0) == 0:
            continue
        seen += 1
        if seen > MAX_FRAMES:
            parts.append(f"[{len([r for r in found if r.get('depth', 0)]) - MAX_FRAMES} more frames not read]")
            break
        frame, conn = record.get("frame"), record.get("conn")
        label = short_url(getattr(frame, "url", "") or "") if frame is not None else "a frame"
        head = f"[frame {seen}, depth {record.get('depth')}: {label}]"
        if conn is None or frame is None:
            parts.append(f"{head} not read: {record.get('scan_error') or 'unreachable'}")
            continue
        try:
            ctx = await frame_world(conn, frame)
            remote, exc = await _srv._wait(conn.send(cdp_runtime.evaluate(
                _FRAME_TEXT_JS % ("true" if raw else "false", "textContent" if raw else "innerText"),
                context_id=ctx, return_by_value=True)), what="get_text frame")
            if exc is not None:
                parts.append(f"{head} not read: {exc.text}")
                continue
            value = getattr(remote, "value", None)
            value = value if isinstance(value, dict) else {"rendered": True, "text": value}
            if not value.get("rendered", True) and not raw:
                hidden.append(f"{seen} ({label})")
                continue
            body = str(value.get("text") or "").strip()
        except Exception as e:
            parts.append(f"{head} not read: {str(e)[:160] or type(e).__name__}")
            continue
        if body:
            parts.append(f"{head}\n{body}")
    if hidden:
        parts.append(f"[hidden frames, not rendered, so not read: {', '.join(hidden)}]")
    return ("\n\n" + "\n\n".join(parts)) if parts else ""


@mcp.tool()
async def get_html(selector: Optional[str] = None, outer: bool = False) -> str:
    """Return innerHTML of an element, its outerHTML with outer=True, or the whole document."""
    try:
        tab = BrowserState.active_tab()
        if selector:
            el = await tab.query_selector(selector)
            if el is None:
                return err(f"selector not found: {selector}")
            hidden = await page_masks.element_mask(tab, el)
            if hidden:
                return ok(page_masks.masked_text(hidden))
            html = await el.apply(
                "function() { return this.%s; }" % ("outerHTML" if outer else "innerHTML")
            )
            return ok(html or "")
        if page_masks.matching(page_masks.url_of(tab)):
            # A page with masks: the document with each masked element replaced by a comment.
            html = await tab.evaluate(
                "(() => { " + page_masks.js_prelude(tab) + " const c = document.documentElement.cloneNode(true);"
                " const live = document.documentElement.querySelectorAll('*'), copy = c.querySelectorAll('*');"
                " const hide = []; for (let i = 0; i < live.length; i++) { const h = __mask(live[i]);"
                " if (h) hide.push([copy[i], h]); }"
                " for (const [el, h] of hide) { if (el.isConnected || c.contains(el)) {"
                " el.replaceWith(document.createComment('[masked: ' + h + ']')); } }"
                " return c.outerHTML; })()", return_by_value=True)
            html = getattr(html, "value", html)
            return ok(html or "")
        html = await tab.get_content()
        return ok(html or "")
    except Exception as e:
        return err(str(e))


@mcp.tool(name="get_url")
async def get_current_url() -> str:
    """Return current URL of active tab."""
    try:
        tab = BrowserState.active_tab()
        return ok(await get_url(tab, strict=True))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def save_pdf(filename: Optional[str] = None, landscape: bool = False) -> str:
    """Save current page as PDF via CDP Page.printToPDF."""
    try:
        tab = BrowserState.active_tab()
        ensure_dirs()
        fname = filename or ts_filename("page", "pdf")
        path = confined_output_path(EXPORT_DIR, fname, make_parents=True)
        from nodriver.cdp import page as cdp_page
        result = await tab.send(cdp_page.print_to_pdf(landscape=landscape))
        # result[0] is base64 data per CDP spec
        data = result[0] if isinstance(result, tuple) else result
        write_private(path, base64.b64decode(data))
        return ok(str(path))
    except Exception as e:
        return err(str(e))


# ══════════════════════════════════════════════════════════════════════════
# 11. INSPECTION
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def inspect_element(ref: Optional[str] = None, selector: Optional[str] = None) -> str:
    """Return tag, attributes, position, text for an element."""
    try:
        tab = BrowserState.active_tab()
        el = await resolve_ref(ref) if ref else (await tab.query_selector(selector) if selector else None)
        if el is None:
            return err("element not found")
        hidden = await page_masks.element_mask(tab, el)
        if hidden:
            return ok(page_masks.masked_text(hidden))
        pos = await el.get_position()
        info = {
            "tag": el.tag_name,
            "attributes": dict(el.attrs) if el.attrs else {},
            "text": (el.text_all or "")[:200],
            "position": {
                "x": pos.left, "y": pos.top,
                "width": pos.width, "height": pos.height,
            } if pos else None,
        }
        return ok(json.dumps(info, indent=2, default=str))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def get_attribute(
    name: str, ref: Optional[str] = None, selector: Optional[str] = None,
) -> str:
    """Get attribute value of element."""
    try:
        tab = BrowserState.active_tab()
        if ref:
            el = await resolve_ref(ref)
            hidden = await page_masks.element_mask(tab, el)
            if hidden:
                return ok(page_masks.masked_text(hidden))
            value = await el.apply(
                f"function() {{ var v = this.getAttribute({json.dumps(name)}); "
                f"return v === null ? '__MCP_NULL__' : v; }}"
            )
            return ok("(attribute not set)" if value == "__MCP_NULL__" else str(value))
        sel_for_js = selector
        if not sel_for_js:
            return err("ref or selector required")
        # IIFE: null-check the element (raw querySelector(...).getAttribute
        # throws on a missing element) and map JS null to a non-falsy sentinel
        # so nodriver doesn't hand back a RemoteObject we'd str()-dump.
        js = (
            f"(() => {{ {page_masks.js_prelude(tab)} var el = document.querySelector({json.dumps(sel_for_js)}); "
            f"if (!el) return '__MCP_NO_EL__'; var hid = __mask(el); if (hid) return '[masked: ' + hid + ']'; "
            f"var v = el.getAttribute({json.dumps(name)}); "
            f"return v === null ? '__MCP_NULL__' : v; }})()"
        )
        result = await tab.evaluate(js, return_by_value=True)
        if hasattr(result, "value") and not isinstance(result, (str, int, float, bool, list, dict)):
            result = result.value
        if result == "__MCP_NO_EL__":
            return err("element not found")
        if result == "__MCP_NULL__" or result is None:
            return ok("null")
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def query_selector_all(selector: str, limit: int = 50) -> str:
    """Return count + attrs of all elements matching CSS selector."""
    try:
        tab = BrowserState.active_tab()
        result = await _srv._eval_checked(
            tab,
            f"(() => {{ {page_masks.js_prelude(tab)} var els = document.querySelectorAll({json.dumps(selector)}); "
            f"var out = []; for(var i=0;i<Math.min(els.length,{limit});i++){{"
            "var el=els[i]; var hid=__mask(el); if(hid){out.push({tag:el.tagName.toLowerCase(), masked:hid}); continue;} "
            "var r=el.getBoundingClientRect(); "
            "out.push({tag:el.tagName.toLowerCase(), text:(el.innerText||'').slice(0,80), "
            "href:el.href||'', id:el.id||'', class:el.className||'', x:r.x, y:r.y}); }"
            "return JSON.stringify({count:els.length,items:out}); })()",
        )
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def get_links(same_origin: bool = False, limit: int = 200) -> str:
    """List all <a> links on page."""
    try:
        tab = BrowserState.active_tab()
        js = (
            "(() => { " + page_masks.js_prelude(tab) + " var origin = location.origin; var links = "
            "[...document.querySelectorAll('a[href]')].filter(a=>!__mask(a)).map(a=>({"
            "text:(a.innerText||'').trim().slice(0,100), href:a.href}))"
            f".filter(l => l.href && (!{str(same_origin).lower()} || l.href.startsWith(origin)))"
            f".slice(0, {limit}); return JSON.stringify(links); }})()"
        )
        result = await tab.evaluate(js, return_by_value=True)
        return ok(str(result))
    except Exception as e:
        return err(str(e))


# ══════════════════════════════════════════════════════════════════════════
# 12. FRAMES
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def list_frames(max_url_len: int = 200) -> str:
    """List every frame on the active tab, cross-origin (out-of-process) ones included.

    Args:
        max_url_len: frame URLs longer than this are cut, and the row says by how much
            (`url_cut`): a payment frame's ?config=<base64>&signature=... runs to thousands
            of characters. 0 returns every URL whole.
    """
    if max_url_len < 0:
        return err("max_url_len must be >= 0 (0 = whole URLs)")
    try:
        tab = BrowserState.active_tab()
        frames = await _srv._wait(all_frames(tab), what="list_frames")
        rows = []
        for f in frames:
            if f["frame"] is None:
                rows.append({"id": f["frame_id"], "url": None, "depth": f["depth"],
                             "error": f"not reachable: {f['scan_error']}"})
                continue
            row = {"id": str(f["frame"].id_), "url": f["frame"].url, "depth": f["depth"],
                   "out_of_process": f["conn"] is not tab}
            if f["scan_error"]:
                row["error"] = f"child frames not checked: {f['scan_error']}"
            rows.append(cut_url(row, max_url_len))
        return ok(json.dumps(rows, indent=2, default=str))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def frame_evaluate(frame_url_pattern: str, expression: str, allow_on_masked_page: bool = False) -> str:
    """Run JS inside the first child frame whose URL matches a regex.

    A same-origin frame runs it in the page's own context. A cross-origin frame
    (reCAPTCHA bframe, payment widgets, third-party embeds) refuses that, so it
    runs in an isolated world instead: the DOM is the same, but the frame's own
    JS globals are not visible. The result says which one happened.

    Top-level `await` works. In a same-origin frame `await expr` runs in the frame's own context; code with
    several statements and an await runs in the isolated world, in Chrome's REPL mode (the result says so).

    allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
        the masks hide. True runs it anyway, and the result says it is unchecked.
    """
    try:
        tab = BrowserState.active_tab()
        pattern = re.compile(frame_url_pattern)
        # Build the matcher from a string via new RegExp(...) so slashes and
        # other regex/JS-special chars in the pattern can't break the JS literal.
        # Awaited, or a rejected promise stringifies to "{}" and reads as a result.
        result = await tab.evaluate(
            f"(async () => {{ var re = new RegExp({json.dumps(frame_url_pattern)}); "
            f"var iframes = document.querySelectorAll('iframe'); "
            f"for (var f of iframes) {{ if (re.test(f.src)) {{ "
            f"try {{ return JSON.stringify(await f.contentWindow.eval({json.dumps(expression)})); }} "
            f"catch(e){{ if (e && e.name === 'SyntaxError' && /await is only valid/.test(e.message)) {{ "
            f"try {{ var AF = f.contentWindow.eval('(async function(){{}})').constructor; "
            f"return JSON.stringify(await new AF('return (' + {json.dumps(expression)} + '\\n)')()); }} "
            f"catch(e2){{ if (e2 && e2.name === 'SyntaxError') return 'NEEDS_REPL'; return 'ERR:'+e2.name+':'+e2.message; }} }} "
            f"return 'ERR:'+e.name+':'+e.message; }} }} }} return 'no frame matched'; }})()",
            await_promise=True, return_by_value=True,
        )
        if isinstance(result, cdp_runtime.ExceptionDetails):
            return err(f"frame_evaluate could not run: {_srv._js_exception_text(result)}")
        result = result.value if hasattr(result, "value") and not isinstance(result, str) else result
        text = str(result)
        cross_origin = text.startswith("ERR:") and (
            "cross-origin" in text.lower() or "SecurityError" in text)
        needs_repl = text == "NEEDS_REPL"
        if not cross_origin and not needs_repl and text != "no frame matched":
            if text.startswith("ERR:"):
                return err(f"frame script threw: {text[4:]}")
            return ok(text)
        for found in await _srv._wait(all_frames(tab), what="frame_evaluate"):
            if found["frame"] is None:
                continue
            if found["depth"] == 0 or not pattern.search(str(found["frame"].url or "")):
                continue
            ctx = await frame_world(found["conn"], found["frame"])
            remote, exc = await _srv._wait(found["conn"].send(cdp_runtime.evaluate(
                expression, context_id=ctx, return_by_value=True, await_promise=True,
            )), what="frame_evaluate")
            if exc is not None and is_await_syntax_error(exc):
                # Refused at compile time, so nothing ran: again in Chrome's REPL mode.
                remote, exc = await _srv._wait(
                    evaluate_repl(found["conn"], expression, context_id=ctx), what="frame_evaluate")
            if exc is not None:
                detail = getattr(exc.exception, "description", None) if exc.exception else None
                return err(f"frame script threw: {detail or exc.text}")
            return ok(f"{json.dumps(remote.value, default=str)}\n"
                      f"(ran in an isolated world of {short_url(found['frame'].url)}: DOM shared, "
                      f"the frame's own JS globals not visible)")
        return err(f"no frame matched {frame_url_pattern!r}")
    except Exception as e:
        return err(str(e))


# ══════════════════════════════════════════════════════════════════════════
# 18. SCRAPING
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def detect_content_pattern() -> str:
    """Heuristically detect the most likely repeating container on page.

    Useful for scraping job listings, product cards, search results.
    Returns top-3 candidate CSS selectors ranked by child-similarity.
    """
    try:
        tab = BrowserState.active_tab()
        js = r"""
        (() => {
          var groups = {};
          var els = document.querySelectorAll('div,li,article,section');
          for (var el of els) {
            var parent = el.parentElement;
            if (!parent || parent.children.length < 3) continue;
            var sig = parent.tagName + '>' + el.tagName + '.' + (el.className||'').split(' ').slice(0,2).join('.');
            groups[sig] = groups[sig] || {count: 0, sample: el, parent: parent};
            groups[sig].count++;
          }
          var ranked = Object.entries(groups)
            .filter(([,v]) => v.count >= 3)
            .sort((a,b) => b[1].count - a[1].count).slice(0,3);
          return JSON.stringify(ranked.map(([sig,v]) => ({
            signature: sig, count: v.count,
            sample_selector: v.sample.tagName.toLowerCase() +
              (v.sample.className ? '.'+v.sample.className.split(' ').slice(0,2).join('.') : ''),
            parent_selector: v.parent.tagName.toLowerCase() +
              (v.parent.id?'#'+v.parent.id:'') +
              (v.parent.className ? '.'+v.parent.className.split(' ').slice(0,2).join('.') : '')
          })));
        })()
        """
        result = await tab.evaluate(js, return_by_value=True)
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def extract_structured(
    container_selector: str,
    fields: list[dict],
    limit: int = 100,
) -> str:
    """Extract structured data from repeating containers.

    fields: [{name: "title", selector: ".job-title", attribute: "text|href|src|..."}]
    "text" is the element's visible text; "direct_text_only" only its own text nodes (no
    child fields mixed in). href, src and other URL attributes come back absolute, resolved
    against the page; "raw:href" returns the attribute exactly as written.
    """
    if not isinstance(fields, list):
        fields = parse_json(fields, [])
    try:
        tab = BrowserState.active_tab()
        fields_json = json.dumps(fields)
        js = r"""
        (() => {
          var SELECT = """ + json.dumps(container_selector) + r""";
          var FIELDS = """ + fields_json + r""";
          var LIMIT = """ + str(limit) + r""";
          var URL_ATTRS = ['href', 'src', 'action', 'formaction', 'poster', 'cite', 'data'];

          // Filter top-level — skip containers nested inside another same-selector match
          var all = Array.from(document.querySelectorAll(SELECT));
          var tops = all.filter(el => {
            var p = el.parentElement;
            while (p) { if (all.includes(p)) return false; p = p.parentElement; }
            return true;
          }).slice(0, LIMIT);

          function directText(el) {
            var out = '';
            for (var n of el.childNodes) if (n.nodeType === 3) out += n.textContent;
            return out.trim();
          }

          var rows = tops.map(container => {
            var row = {};
            for (var f of FIELDS) {
              var target = container.querySelector(f.selector);
              if (!target) { row[f.name] = null; continue; }
              var attr = f.attribute || 'text';
              if (attr === 'text') row[f.name] = (target.innerText || '').trim();
              else if (attr === 'direct_text_only') row[f.name] = directText(target);
              else if (attr === 'html') row[f.name] = target.innerHTML;
              else {
                var raw = target.getAttribute(attr);
                // href="/p/1" is useless outside the page: resolve URL attributes against it,
                // as evaluate's el.href does. "raw:href" keeps the attribute as written.
                if (attr.indexOf('raw:') === 0) row[f.name] = target.getAttribute(attr.slice(4));
                else if (raw !== null && URL_ATTRS.indexOf(attr) >= 0) {
                  try { row[f.name] = new URL(raw, document.baseURI).href; }
                  catch (e) { row[f.name] = raw; }
                } else row[f.name] = raw;
              }
            }
            return row;
          });
          return JSON.stringify(rows);
        })()
        """
        result = await _srv._eval_checked(tab, js)
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def extract_table(selector: str = "table", include_headers: bool = True) -> str:
    """Extract a <table> as JSON rows with optional header keys."""
    try:
        tab = BrowserState.active_tab()
        js = r"""
        (() => {
          var t = document.querySelector(""" + json.dumps(selector) + r""");
          if (!t) return JSON.stringify({error:'table not found'});
          if (t.tagName !== 'TABLE') return JSON.stringify({error:'not a <table> but <' + t.tagName.toLowerCase() + '>'});
          var rows = [...t.querySelectorAll('tr')];
          var headers = [];
          var out = [];
          rows.forEach((r, i) => {
            var cells = [...r.children].map(c => c.innerText.trim());
            if (i === 0 && """ + ('true' if include_headers else 'false') + r""") headers = cells;
            else if (headers.length) {
              var obj = {}; cells.forEach((c, j) => obj[headers[j]||`col${j}`] = c);
              out.push(obj);
            } else out.push(cells);
          });
          return JSON.stringify({headers: headers, rows: out});
        })()
        """
        result = await _srv._eval_checked(tab, js)
        problem = (parse_json(result, {}) or {}).get("error")
        if problem:
            return err(f"extract_table: {problem} ({selector})")
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def scrape_page(
    only_main_content: bool = True,
    max_chars: int = 8000,
    return_mode: Literal["auto", "json", "text", "markdown"] = "auto",
) -> str:
    """Extract readable content, preserving JSON endpoints as native structured data.

    ``return_mode=json`` requires a valid JSON document and returns its parsed value;
    ``auto`` selects that mode when the document content type is JSON. ``text`` and
    ``markdown`` retain the readable envelope used by existing callers.
    """
    if return_mode not in ("auto", "json", "text", "markdown"):
        return err("return_mode must be auto, json, text, or markdown")
    try:
        tab = BrowserState.active_tab()
        raw = await _srv._wait(tab.evaluate(
            "(() => { const root = " + ("document.querySelector(\'main,article,[role=main]\') || document.body" if only_main_content else "document.body") + "; return JSON.stringify({contentType: document.contentType || \'\', title: document.title, url: location.href, body: root ? root.innerText : \'\'}); })()",
            return_by_value=True,
        ), what="scrape_page")
        raw = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
        page = parse_json(raw, {})
        if not isinstance(page, dict):
            return err("scrape_page returned invalid page metadata")
        content_type = str(page.get("contentType") or "").lower()
        body = str(page.get("body") or "")
        wants_json = return_mode == "json" or (return_mode == "auto" and "application/json" in content_type)
        if wants_json:
            value = parse_json(body)
            if value is None and body.strip() not in ("null",):
                return err("JSON response could not be parsed; use return_mode='text' to inspect it")
            return structured_json({
                "data": value,
                "status": None,
                "headers": {},
                "url": page.get("url"),
                "content_type": page.get("contentType"),
                "status_measured": False,
            })
        if return_mode == "markdown":
            return ok(body[:max_chars] if max_chars > 0 else body)
        text = body
        if max_chars > 0 and len(text) > max_chars:
            cut = text.rfind("\n", 0, max_chars)
            if cut <= 0:  # no newline in range: -1 would slice almost the whole body back
                cut = max_chars
            text = text[:cut] + f"\n\n[truncated at {cut}/{len(body)} chars]"
        return ok(json.dumps({
            "title": page.get("title"), "url": page.get("url"), "text": text,
            "content_type": page.get("contentType"), "status": None,
            "status_measured": False,
        }, indent=2, default=str))
    except Exception as e:
        return err(str(e))
