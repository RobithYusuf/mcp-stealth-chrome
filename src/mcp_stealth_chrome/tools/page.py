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
from collections import Counter
from typing import Any, Literal, Optional, Union

from nodriver.cdp import runtime as cdp_runtime

from .. import image_output as _image_output
from .. import marks as _marks
from .. import scroll_track
from .. import shot_region as _shot_region
from .._app import mcp
from ..helpers import (
    confined_output_path, cut_url, err, get_url, ok, parse_json, select_tab,
    short_url,
    ts_filename,
    write_private,
)
from .. import page_masks
from ..page_text import deep_all, field_texts, visible_text, with_fields
from ..refs import MAX_FRAMES, all_frames, collect_snapshot, frame_world, resolve_ref
from ..result_types import structured_json
from .. import server as _srv
from ..snapshot import (
    diff_elements,
    element_fingerprint,
    new_rows,
    format_changes,
    format_gone,
    format_new_text,
    format_snapshot,
    new_text_lines,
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
    changes_only: bool = False,
) -> str:
    """Ref-indexed list of the interactive elements on the active tab, including iframes and open shadow roots
    (closed roots cannot be measured). Every snapshot replaces all refs; a stale ref fails saying so. Rows marked
    `role=clickable?` or `role=option?` are guesses that click like others; the reply counts what was
    measured and omitted.

    mode: "interactive_compact" (default), "full", "fast" (quicker, less detail), "viewport".
    diff_from_last: skip re-sending an unchanged list (default True). delta: mark new or changed rows with * (default True).
    max_elements: cap, 0 = none. container_selector: only inside this CSS. viewport_only: drop offscreen ones.
    role: comma roles ("button,link", "clickable", "option"). name_contains: substring of the name or label.
    include_hidden: add unrendered ones, marked hidden. include_frames: False = main frame only.
    changes_only: True = only what differs from this tab's last snapshot with the same filters (added, changed,
        gone, new page text), refs kept. The cheap way to read what an action did; the full list, with the reason,
        when there is nothing to compare.

    More: tool_help("browser_snapshot")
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
        cache_key = _srv._target_key(tab)
        scope_sig = snapshot_scope_signature(options)
        scopes = _SNAPSHOT_CACHE.setdefault(cache_key, {})
        last = scopes.get(scope_sig)
        keep = None
        if changes_only and last:
            keep = {ident: ref for ref, ident in last["idents"].items()}
        walk = await _srv._wait(collect_snapshot(tab, options, keep), what="browser_snapshot")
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
        # A matching hash on a DIFFERENT document is not "unchanged": the page
        # was reloaded or navigated, every ref was reissued, and answering
        # "unchanged; details omitted" would leave the caller holding refs that
        # no longer exist while believing nothing moved.
        same_document = bool(doc_token) and bool(last) and last.get("doc") == doc_token
        if (
            diff_from_last
            and not changes_only
            # "details omitted" tells the caller to keep its refs, which a list numbered
            # around kept refs would not give back.
            and last and not last["renumbered"]
            and same_document
            and last["url"] == url
            and last["hash"] == h
        ):
            last["idents"] = walk.idents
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
        fresh_rows = new_rows(elements, last.get("tally") or {}) if same_document else set(range(len(elements)))
        changed = fingerprints - previous if same_document else fingerprints
        scopes.pop(scope_sig, None)  # reinserted last: the eviction below drops the oldest
        scopes[scope_sig] = {
            "rows": {el["ref"]: el for el in elements},
            "idents": walk.idents,
            "renumbered": list(walk.refs) != [f"e{i}" for i in range(len(walk.refs))],
            "main_doc": walk.loaders[:1],
            "lines": walk.lines,
            "live": walk.live,
            "url": url,
            "hash": h,
            "doc": doc_token,
            "fingerprints": fingerprints,
            "tally": Counter(element_fingerprint(el) for el in elements),
            "count": len(elements),
        }
        # Bound the per-target cache: distinct option sets are cheap to create
        # and would otherwise accumulate for the life of the tab.
        while len(scopes) > _SNAPSHOT_CACHE_SCOPES_PER_TAB:
            scopes.pop(next(iter(scopes)))
        why_full = brief = None
        marked, rows = (changed, fresh_rows) if delta else (None, None)
        if changes_only:
            if last is None:
                why_full = ("the earlier snapshots of this tab used other filters" if len(scopes) > 1
                            else "there is no earlier snapshot of this tab")
                marked = None
            elif last["main_doc"] != walk.loaders[:1]:
                why_full = "the page was navigated or reloaded since that snapshot"
                marked = None
            else:
                before = last["rows"]
                added, altered, gone = diff_elements(before, elements)
                shown = added + [el for el, _note in altered]
                baseline, current, unread = await _masked_text(tab, last, walk)
                text = unread + format_new_text(new_text_lines(baseline, *current, shown))
                brief = format_changes(
                    _changes_header(url, title, last["url"], walk, counts, options),
                    before, elements, added, altered, gone, text)
                marked = {element_fingerprint(el) for el in shown}
                refs = {el["ref"] for el in shown}
                rows = {i for i, el in enumerate(elements) if el["ref"] in refs}
        report = format_snapshot(
            elements,
            url,
            title,
            mode=mode,
            changed_fingerprints=marked,
            changed_rows=rows,
            counts=counts,
            options=options,
        )
        if brief is not None:
            # A page that changed wholesale is cheaper, and clearer, read whole.
            whole = "\n".join([
                "Full list, not only changes: it is the shorter answer; unchanged elements keep their refs.",
                report, *format_gone(gone, last["rows"]), *text])
            report = min(brief, whole, key=len)
        elif why_full:
            report = f"Full list, not only changes: {why_full}.\n{report}"
        return ok(report)
    except Exception as e:
        return err(str(e))


def _changes_header(url: str, title: str, was_url: str, walk: Any, counts: dict, options: dict) -> list[str]:
    """The lines above a list of changes: the page, and whatever makes the comparison partial."""
    lines = [f"Page: {title}", f"URL: {short_url(url)}"]
    if url != was_url:
        lines.append(f"URL was: {short_url(was_url)} (same document)")
    if counts.get("truncated"):
        lines.append(f"TRUNCATED: only the first {counts.get('returned')} eligible elements are compared "
                     f"(max_elements={options.get('max_elements')}); a 'gone' one may only be past the cap.")
    if walk.failed or walk.skipped:
        lines.append(f"Frames NOT measured: {len(walk.failed) + walk.skipped}; their elements show as gone.")
    if walk.text_cut:
        lines.append("Page text is very long: new text was looked for in its first part only.")
    return lines


async def _masked_text(tab: Any, last: dict, walk: Any) -> tuple[dict, tuple, list[str]]:
    """The baseline's text and this walk's (lines, live), page masks applied to whole lines before
    any of them is compared or cut."""
    if not (page_masks.configured() and page_masks.tab_masks(tab)):
        return last, (walk.lines, walk.live), []
    try:
        await page_masks.current(tab, max_age=0.3)
    except Exception:
        return {}, ([], []), ["New text on the page is not shown: the page masks could not be measured."]
    pieces = page_masks.state_of(tab).pieces

    def hide(lines: list) -> list:
        return [page_masks.redact(line, pieces)[0] for line in lines]
    return ({"lines": hide(last["lines"]), "live": hide(last["live"])},
            (hide(walk.lines), hide(walk.live)), [])


# Per-tab snapshot state for diff_from_last (cleared on browser_close / reset).
# Two levels: target key -> option-scope signature -> {url, hash, doc,
# fingerprints, count, and what changes_only compares: rows, idents, lines, live, main_doc}. _clear_tab_scoped_state pops the whole target.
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
    marks: bool = False,
) -> str:
    """Screenshot the active tab, saved to ~/.mcp-stealth/screenshots/.

    filename: default timestamped. full_page: the whole page height. format: "auto", "png", "jpeg";
    quality: JPEG 1-100 (default 80). return_base64: add the base64 body (refused when too large).
    output_mode: how the picture comes back ("inline_image" returns it). tab: tab index.
    region: {x, y, width, height} viewport CSS px, or "changed" (crop to what changed since this tab's last
    picture; first call only records), "mark" (record only), "content" (trim the plain margin).
    region_selector: crop to the first element matching this CSS; wins over region.
    scale: 0.1-4, only with a region, multiplies resolution. max_dimension: shrink longer side (default 1920; 0 =
    off; applied after scale).
    within: [x, y, width, height], with region="changed", compare only there. ignore_iframes: with "changed",
    skip cross-origin iframes such as ads. Very small changes are listed rather than returned.
    marks: number the clickable elements in view; number 7 is ref e7 for click(ref="e7").

    More: tool_help("screenshot")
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
        if marks and (full_page or isinstance(region, str)):
            return err("marks numbers what is in view: use it with the whole viewport, region={x, y, width, height} or "
                       "region_selector. Nothing was captured")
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
            region, note = await _region_from_selector(tab, region_selector)
            if region is None:
                return err(note)
            format_notes.append(note)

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

        numbered = None
        if marks:
            scopes = _SNAPSHOT_CACHE.get(shot_key) or {}
            last = scopes[next(reversed(scopes))] if scopes else {}
            numbered = await _srv._wait(_marks.look(tab, last.get("idents"), region), what="screenshot (marks)")
            base_ctx = await _image_output.viewport_context(tab)
            scrolled = base_ctx["pageLeft"], base_ctx["pageTop"]

        # Region clip → use raw CDP; nodriver's save_screenshot doesn't expose clip
        if region:
            if looked is not None and looked.crop is not None and abs(looked.frame_scale - scale) < 1e-6:
                data = _shot_region.encode(looked.crop, fmt, quality)
                base_ctx = looked.ctx
            else:
                # A clip is PAGE space, and region is viewport space, so on a scrolled page the raw
                # numbers capture some other strip.
                base_ctx = await _image_output.viewport_context(tab)
                page_box = _image_output.viewport_clip(region, base_ctx)
                data = await _image_output.capture(tab, clip=page_box, scale=scale, context=base_ctx, fmt=fmt,
                                                   quality=quality, what="screenshot (region)")
                raw_capture = data
            write_private(path, data)
        else:
            if not full_page:
                # The viewport as the capture will see it, for the baseline region="changed" compares with.
                try:
                    base_ctx = await _image_output.viewport_context(tab, timeout=2.0)
                except Exception:
                    base_ctx = None
            try:
                data = await _image_output.capture_tab(tab, fmt=fmt, quality=quality, full_page=full_page)
                write_private(path, data)
            except page_masks.MaskRefused as refusal:
                return err(str(refusal))
            except Exception as exc:
                return err(f"screenshot failed: Page.captureScreenshot: {type(exc).__name__}: {exc}. "
                           + await _capture_failure_hint(tab, exc))
            if not full_page:
                raw_capture = data

        if numbered is not None:
            format_notes.extend(await _draw_marks(tab, path, fmt, quality, numbered, region, base_ctx, scrolled))
        resized_info, resize_scale, final_size = _downscale(path, fmt, quality, max_dimension)
        _remember_baseline(shot_key, path, full_page=full_page, looked=looked, base_ctx=base_ctx,
                           raw=raw_capture, region=region, fmt=fmt, quality=quality)
        moved = _image_output.moved_note(tab)
        if moved:
            format_notes.insert(0, moved)
        with contextlib.suppress(Exception):  # a click by coordinates compares with where this picture was taken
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
        await _image_output.refresh_target_info(tab)    # the reply names the tab's URL
        return _screenshot_reply(path, fmt, "base64" if return_base64 else output_mode, format_notes,
                                 {**({"full_page": True} if full_page else {}),
                                  **({"region": True} if region else {}), "page": _image_output.page_of(tab)})
    except Exception as e:
        return err(str(e))


async def _draw_marks(tab, path, fmt: str, quality: Optional[int], numbered, region: Optional[dict],
                      ctx: Optional[dict], scrolled: tuple) -> list[str]:
    """Put the numbers on the saved picture. The capture itself stays the baseline of region="changed"."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    wide = float(region["width"]) if region else float((ctx or {}).get("innerW") or 0)
    if img is None or not wide:
        return ["marks: NOT drawn, the picture or the viewport size could not be read"]
    origin = (float(region.get("x", 0)), float(region.get("y", 0))) if region else (0.0, 0.0)
    img = _marks.draw(img, numbered, origin, img.shape[1] / wide)
    write_private(path, _shot_region.encode(img, fmt, quality))
    said = _marks.notes(numbered)
    now = await _image_output.viewport_context(tab)
    if (now["pageLeft"], now["pageTop"]) != scrolled:
        said.insert(0, "the page scrolled while the picture was taken: the boxes may sit beside their elements; the "
                       "numbers are still the right refs")
    return said


async def _region_from_selector(tab, selector: str) -> tuple[Optional[dict], str]:
    """(the viewport box of the first element matching `selector`, the note saying which), or (None, error)."""
    expr = ("(() => { const all = document.querySelectorAll(%s); const e = all[0]; if (!e) return '';"
            " const r = e.getBoundingClientRect();"
            " let d = e.tagName.toLowerCase(); if (e.id) d += '#' + e.id;"
            " const c = typeof e.className === 'string' ? e.className.trim().split(/\\s+/).filter(Boolean) : [];"
            " if (c.length) d += '.' + c.slice(0, 3).join('.') + (c.length > 3 ? '...' : '');"
            " return JSON.stringify({x: r.left, y: r.top, width: r.width,"
            " height: r.height, matches: all.length, desc: d.slice(0, 120)}); })()"
            % json.dumps(selector))
    v = await tab.evaluate(expr, return_by_value=True)
    v = v.value if hasattr(v, "value") and not isinstance(v, str) else v
    if not v:
        return None, f"region_selector not found: {selector}"
    box = json.loads(v)
    if box["width"] <= 0 or box["height"] <= 0:
        return None, (f"region_selector {selector!r} has zero size "
                      f"({box['width']}×{box['height']}) — element is not rendered"
                      + (f"; it is the first of {box['matches']} matches in document order"
                         if box.get("matches", 1) > 1 else ""))
    matches = box.pop("matches", 1)
    desc = box.pop("desc", selector)
    note = (f"region_selector matched {matches} element{'s' if matches != 1 else ''}; "
            + ("the first in document order was used: " if matches > 1 else "used: ")
            + f"{desc} at x={box['x']:.0f} y={box['y']:.0f} {box['width']:.0f}×{box['height']:.0f} "
              "CSS px (viewport)"
            + ("; narrow the selector to capture another" if matches > 1 else ""))
    return box, note


async def _capture_failure_hint(tab, error: Any = None) -> str:
    """What to say after a failed capture: whether JS still answers, and on which page. If evaluate() works,
    the screenshot path itself is the bottleneck (CDP / GPU / profile-state issue), not page JS."""
    if isinstance(error, OSError) and error.filename:
        return f"the picture could not be written to {error.filename}: {error.strerror}. The browser is fine."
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
        if not rs:
            return f"page JS unresponsive too. {hint}"
        # about:blank has no paintable content — common foot-gun
        # right after browser_launch with default URL.
        if current_url in ("about:blank", "", "chrome://newtab/"):
            return (f"page is {current_url or 'about:blank'} — nothing to paint. "
                    "navigate() to a real URL first, then screenshot().")
        return (f"page JS responsive (readyState={rs}, url={current_url}) — "
                f"CDP screenshot path is stuck. {hint}")
    except Exception:
        return f"page JS also unresponsive (evaluate timed out). {hint}"


def _downscale(path, fmt: str, quality: Optional[int],
               max_dimension: int) -> tuple[str, float, Optional[tuple[int, int]]]:
    """Shrink the saved file in place when a side exceeds max_dimension.
    Returns (the "[resized ...]" note or "", the scale applied, the saved size when it was read)."""
    final_size: tuple[int, int] | None = None
    if not (max_dimension and max_dimension > 0):
        return "", 1.0, final_size
    try:
        # cv2 is already a dep via opencv-python. INTER_AREA = best for shrinking.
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
                return f" [resized {w}×{h} → {new_w}×{new_h}]", new_w / w, (new_w, new_h)
    except Exception:
        # Resizing is best-effort; original file is already saved.
        pass
    return "", 1.0, final_size


def _remember_baseline(shot_key, path, *, full_page: bool, looked, base_ctx: Optional[dict],
                       raw: Optional[bytes], region: Optional[dict], fmt: str, quality: Optional[int]) -> None:
    """The baseline for region="changed" is the capture as taken (before any shrink), kept as bytes."""
    try:
        if full_page:
            _shot_region.forget(shot_key)
        elif looked is not None and looked.frame is not None:
            _shot_region.remember(shot_key, rect=looked.rect, ctx=looked.ctx, img=looked.frame,
                                  label=f"{path.name}")
        elif base_ctx is not None and raw is not None:
            if region:
                rect = {"x": region.get("x", 0), "y": region.get("y", 0),
                        "w": region["width"], "h": region["height"]}
            else:
                rect = {"x": 0, "y": 0, "w": base_ctx["innerW"], "h": base_ctx["innerH"]}
            _shot_region.remember(shot_key, rect=rect, ctx=base_ctx, raw=raw,
                                  label=path.name,
                                  quality=int(quality or 80) if fmt == "jpeg" else None)
        else:
            _shot_region.forget(shot_key)
    except Exception:
        _shot_region.forget(shot_key)


def _screenshot_reply(path, fmt: str, mode: str, format_notes: list, facts: dict) -> str:
    """The saved file as the result, in the requested output mode."""
    data = path.read_bytes()
    mime = "image/png" if fmt == "png" else "image/jpeg"
    if mode == "base64":
        inline, inline_mime, note = _image_output.shrink_for_inline(data, mime, limit=B64_INLINE_LIMIT)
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
        path, data, mode=mode, mime=mime, facts=facts, notes=format_notes or None,
    )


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


# What a person sees in a form field is its value; innerText of one is "". The rule of browser_snapshot:
# a password is never given, only its length. null: a field without a text. A list: no field itself, but what
# the fields inside it hold.
_FIELD_TEXT_JS = """function() {
  if (this instanceof HTMLSelectElement) return [...this.selectedOptions].map((o) => o.text.trim()).join('\\n');
  if (this instanceof HTMLTextAreaElement) return this.value;
  if (!(this instanceof HTMLInputElement)) return %s;
  if (['checkbox', 'radio', 'file', 'image', 'hidden'].includes(this.type)) return null;
  return this.type === 'password' ? (this.value ? '[password field: ' + this.value.length + ' characters, hidden]' : '')
    : this.value;
}""" % field_texts("this")


async def _visible_text_of(tab, el) -> str:
    """innerText of a resolved element (no script, style or hidden nodes), then what the fields inside it hold.

    nodriver's `Element.text_all` is textContent-based, so on script-heavy pages
    it returns inlined JS/JSON that a human never sees. innerText is the
    rendering-aware equivalent. Falls back to text_all if the JS call fails.
    """
    try:
        field = await _srv.apply_isolated(el, _FIELD_TEXT_JS)
        if isinstance(field, str):
            return field
        v = await el.apply("function() { return " + visible_text("this") + "; }")
        v = v.value if hasattr(v, "value") and not isinstance(v, str) else v
        if v is not None:
            return with_fields(str(v), field)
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
    reason. frames=False returns the top document only. What visible text fields hold (never a
    password) comes after the text, each named; a field picked by ref or selector gives its value.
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
        expr = "document.body.textContent" if raw else visible_text()
        result = await _srv._wait(page.evaluate(expr, return_by_value=True), what="get_text")
        text = result.value if hasattr(result, "value") and not isinstance(result, str) else result
        text = str(text or "")
        if not raw:
            try:
                fields = await _srv._wait(_srv.evaluate_isolated(page, field_texts()), what="get_text form fields")
            except Exception as e:
                fields = [f"not read: {str(e)[:160] or type(e).__name__}"]
            text = with_fields(text, fields)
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
                  " return {rendered, text: (rendered || %s) ? (%s || '') : '', fields: rendered ? %s : []}; })()")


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
                _FRAME_TEXT_JS % ("true" if raw else "false", "b.textContent" if raw else visible_text("b"),
                                  "[]" if raw else field_texts("b")),
                context_id=ctx, return_by_value=True)), what="get_text frame")
            if exc is not None:
                parts.append(f"{head} not read: {exc.text}")
                continue
            value = getattr(remote, "value", None)
            value = value if isinstance(value, dict) else {"rendered": True, "text": value}
            if not value.get("rendered", True) and not raw:
                hidden.append(f"{seen} ({label})")
                continue
            body = with_fields(str(value.get("text") or "").strip(), value.get("fields"))
        except Exception as e:
            parts.append(f"{head} not read: {str(e)[:160] or type(e).__name__}")
            continue
        if body:
            parts.append(f"{head}\n{body}")
    if hidden:
        parts.append(f"[hidden frames, not rendered, so not read: {', '.join(hidden)}]")
    return ("\n\n" + "\n\n".join(parts)) if parts else ""


# masked(root): a copy of an element with each masked part in it replaced by a comment.
_MASKED_HTML_JS = """%s const masked = (root) => {
  const c = root.cloneNode(true), live = root.querySelectorAll('*'), copy = c.querySelectorAll('*'), hide = [];
  for (let i = 0; i < live.length; i++) { const h = __mask(live[i]); if (h) hide.push([copy[i], h]); }
  for (const [el, h] of hide) if (c.contains(el)) el.replaceWith(document.createComment('[masked: ' + h + ']'));
  return c; };"""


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
            part = "outerHTML" if outer else "innerHTML"
            if page_masks.tab_masks(tab):
                return ok(await el.apply("function() { " + _MASKED_HTML_JS % page_masks.js_prelude(tab)
                                         + f" return masked(this).{part}; }}") or "")
            html = await el.apply("function() { return this.%s; }" % part)
            return ok(html or "")
        if page_masks.tab_masks(tab):
            html = await tab.evaluate(
                "(() => { " + _MASKED_HTML_JS % page_masks.js_prelude(tab)
                + " return masked(document.documentElement).outerHTML; })()", return_by_value=True)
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
    """Count of the elements matching a CSS selector, and for each its tag, text, href, id, class and position.
    An image also has src (cut past 300 characters), alt, w and h on the page, and natural size [w, h] ([0, 0]: not
    loaded)."""
    try:
        tab = BrowserState.active_tab()
        result = await _srv._eval_checked(
            tab,
            f"(() => {{ {page_masks.js_prelude(tab)} var els = document.querySelectorAll({json.dumps(selector)}); "
            f"var out = []; for(var i=0;i<Math.min(els.length,{limit});i++){{"
            "var el=els[i]; var hid=__mask(el); if(hid){out.push({tag:el.tagName.toLowerCase(), masked:hid}); continue;} "
            "var r=el.getBoundingClientRect(); "
            "var row={tag:el.tagName.toLowerCase(), text:(el.innerText||'').slice(0,80), "
            "href:typeof el.href==='string'?el.href:(el.href&&el.href.baseVal)||'', id:el.id||'', "
            "class:el.getAttribute('class')||'', x:r.x, y:r.y}; "
            "if(el instanceof HTMLImageElement){var src=el.currentSrc||el.src||''; "
            "row.src=src.length>300?src.slice(0,300)+'... ['+src.length+' characters]':src; row.alt=el.alt; "
            "row.w=Math.round(r.width); row.h=Math.round(r.height); row.natural=[el.naturalWidth,el.naturalHeight];} "
            "out.push(row); }"
            "return JSON.stringify({count:els.length,items:out}); })()",
        )
        return ok(str(result))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def get_links(same_origin: bool = False, limit: int = 200) -> str:
    """List the page's <a> links as [{text, href}].

    limit: at most this many. When the page has more, the reply is {links, total, shown} instead of the bare list.
    """
    try:
        tab = BrowserState.active_tab()
        js = (
            "(() => { " + page_masks.js_prelude(tab) + " var origin = location.origin; var links = "
            + deep_all("'a[href]'") + ".filter(a=>!__mask(a)).map(a=>({"
            "text:(a.innerText||'').trim().slice(0,100), href:a.href}))"
            f".filter(l => l.href && (!{str(same_origin).lower()} || l.href.startsWith(origin)))"
            f"; var shown = links.slice(0, {limit}); return JSON.stringify(shown.length === links.length ? shown"
            " : {links: shown, total: links.length, shown: shown.length}); })()"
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
    """Run JS in the first child frame whose URL matches a regex; a cross-origin frame runs it in an isolated
    world (DOM only; the result says which). Top-level await works.

    frame_url_pattern, expression. allow_on_masked_page: a masked page refuses this unless True.

    More: tool_help("frame_evaluate")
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
    """Extract a <table> as {headers, rows}, rows keyed by the first row's cells (include_headers=False: lists).

    A cell spanning rows or columns is repeated in each place it covers. A nested table stays the text of its
    cell. Rows the page hides are left out and counted in hidden_rows; a repeated header gets " (2)".
    """
    try:
        tab = BrowserState.active_tab()
        js = r"""
        (() => {
          var t = document.querySelector(""" + json.dumps(selector) + r""");
          if (!t) return JSON.stringify({error:'table not found'});
          if (t.tagName !== 'TABLE') return JSON.stringify({error:'not a <table> but <' + t.tagName.toLowerCase() + '>'});
          var all = [...t.rows];  // its own rows only, not a nested table's
          var rows = all.filter(r => getComputedStyle(r).display !== 'none');
          var headers = [];
          var out = [];
          var held = {};  // column -> {text, left}: a rowspan from a row above
          rows.forEach((r, i) => {
            var cells = [], next = {}, own = [...r.cells], group = r.parentNode, below = 0;
            for (var n = i; n < rows.length && rows[n].parentNode === group; n++) below++;
            var col = 0;
            var carry = () => { while (held[col]) { cells[col] = held[col].text;
              if (held[col].left > 1) next[col] = {text: held[col].text, left: held[col].left - 1}; col++; } };
            carry();
            own.forEach(c => {
              var text = c.innerText.trim(), down = Math.min(c.rowSpan || below, below);
              for (var s = 0; s < c.colSpan; s++) {
                cells[col] = text;
                if (down > 1) next[col] = {text: text, left: down - 1};
                delete held[col]; col++;
              }
              carry();
            });
            Object.keys(held).map(Number).filter(k => k > col).forEach(k => { cells[k] = held[k].text;
              if (held[k].left > 1) next[k] = {text: held[k].text, left: held[k].left - 1}; });
            held = next;
            cells = Array.from(cells, c => c === undefined ? '' : c);
            if (i === 0 && """ + ('true' if include_headers else 'false') + r""") {
              var used = new Set();
              headers = cells.map(h => { var name = h, k = 2;
                while (h && used.has(name)) name = `${h} (${k++})`;
                used.add(name); return name; });
            } else if (headers.length) {
              var obj = {}; cells.forEach((c, j) => obj[headers[j]||`col${j}`] = c);
              out.push(obj);
            } else out.push(cells);
          });
          var reply = {headers: headers, rows: out};
          if (rows.length < all.length) reply.hidden_rows = all.length - rows.length;
          return JSON.stringify(reply);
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
            "(() => { const root = " + ("document.querySelector(\'main,article,[role=main]\') || document.body" if only_main_content else "document.body") + "; return JSON.stringify({contentType: document.contentType || \'\', title: document.title, url: location.href, body: " + visible_text("root") + "}); })()",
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
