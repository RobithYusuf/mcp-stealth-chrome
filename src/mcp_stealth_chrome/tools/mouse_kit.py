"""Precision mouse kit: offset and corner clicks, image-matched clicks, recorded and replayed
pointer paths, idle drift, and click_turnstile.

Moved out of server.py. Shared helpers are reached as _srv.<name> at call time, so a test
that patches server.<name> still reaches this code.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Literal, Optional

from .. import held_input
from .. import server as _srv
from .._app import mcp
from ..helpers import err, ok, parse_json
from ..humanize import check_gesture, hold_seconds, humanized_move, move_pointer
from ..quad import own_size
from ..refs import resolve_ref
from ..state import BrowserState


# ══════════════════════════════════════════════════════════════════════════
# 20. PRECISION MOUSE KIT (#1 differentiator)
# ══════════════════════════════════════════════════════════════════════════
#
# Other MCPs click at the CENTER of bounding boxes.
# We click where humans actually click — offset-calibrated positions
# for checkboxes, toggles, image-matched coordinates, recorded trajectories.
#
# Proven: these tools bypass Cloudflare Turnstile on dash.cloudflare.com (2026-04).


@mcp.tool()
async def click_turnstile(
    offset_x: int = 30,
    offset_y: Optional[int] = None,
    fallback_template: bool = True,
) -> str:
    """Auto-find and click the Cloudflare Turnstile checkbox.

    Detection, in order:
      1. iframe[src*=challenges.cloudflare.com], [data-sitekey], .cf-turnstile
      2. .turnstile, input[name=cf-turnstile-response] → nearest sized container
      3. if fallback_template=True: OpenCV template match via verify_cf, for out-of-process iframes (e.g.
         nopecha.com/captcha/turnstile)

    Args:
        offset_x: pixels from widget left edge (default 30, calibrated for CF checkbox)
        offset_y: vertical offset (default = container center)
        fallback_template: if selectors fail, try OpenCV template click (default True)

    Reports what the page shows afterwards: whether the cf-turnstile-response token filled, the title, and
    whether the challenge is still there. A click landing is not a challenge passed: a click can earn a
    cf_clearance cookie while the page still answers 403, and a test sitekey's token is a dummy.
    Does NOT work on a full-page "Just a moment..." challenge. Use
    solve_turnstile_oscursor, which clicks with the real OS cursor (needs the [os-cursor] extra and macOS
    Accessibility + Screen Recording; takes over the mouse), storage_state_load with a warm session, or
    solve_captcha.
    """
    try:
        tab = BrowserState.active_tab()
        # Wait a moment for widget to fully render if just navigated
        await asyncio.sleep(0.5)
        coords_raw = await tab.evaluate(
            """
            (() => {
              // Tier 1: standard CF attributes
              const primary = [
                'iframe[src*="challenges.cloudflare.com"]',
                'iframe[src*="turnstile"]',
                '[data-testid*="challenge-widget"]',
                '[data-testid*="turnstile"]',
                '[data-sitekey]',
                '.cf-turnstile',
              ];
              // Tier 2: common non-standard wrappers (nopecha, custom demos)
              const secondary = [
                '.turnstile',
                '[id*="turnstile" i]',
                '[id*="cf-chl"]',
                '[class*="turnstile" i]',
              ];
              const tryPick = (selectors, tier) => {
                for (const sel of selectors) {
                  const els = document.querySelectorAll(sel);
                  for (const el of els) {
                    const r = el.getBoundingClientRect();
                    if (r.width < 50 || r.height < 20) continue;
                    return {
                      tier, found: sel,
                      left: Math.round(r.left),
                      top: Math.round(r.top),
                      width: Math.round(r.width),
                      height: Math.round(r.height),
                    };
                  }
                }
                return null;
              };
              let hit = tryPick(primary, 'primary') || tryPick(secondary, 'secondary');
              if (hit) return JSON.stringify(hit);
              // Tier 2b: find hidden cf-turnstile-response input → walk up to sized ancestor
              const inp = document.querySelector('input[name="cf-turnstile-response"]');
              if (inp) {
                let el = inp.parentElement;
                while (el && el !== document.body) {
                  const r = el.getBoundingClientRect();
                  if (r.width >= 80 && r.height >= 30) {
                    return JSON.stringify({
                      tier: 'response-input-ancestor',
                      found: 'input[name="cf-turnstile-response"]→ancestor',
                      left: Math.round(r.left),
                      top: Math.round(r.top),
                      width: Math.round(r.width),
                      height: Math.round(r.height),
                    });
                  }
                  el = el.parentElement;
                }
              }
              return 'not_found';
            })()
            """,
            return_by_value=True,
        )
        data = parse_json(coords_raw, None)
        if isinstance(data, dict):
            target_x = data["left"] + offset_x
            target_y = data["top"] + (offset_y if offset_y is not None else data["height"] // 2)
            start_x = target_x + 180
            start_y = target_y - 80
            await _srv._dispatch_input(tab, humanized_move(tab, start_x, start_y, target_x, target_y))
            if _srv._dialog_note(tab):
                return err(f"click_turnstile: NOT clicked — moving the pointer there opened a "
                           f"dialog{_srv._dialog_note(tab)}")
            await asyncio.sleep(0.15)
            await _srv._dispatch_input(tab, tab.mouse_click(target_x, target_y, hold_ms=hold_seconds() * 1000))
            if _srv._dialog_note(tab):
                return ok(f"clicked Turnstile at ({target_x},{target_y}){_srv._dialog_note(tab)}")
            return ok(
                f"clicked Turnstile at ({target_x},{target_y}) — "
                f"found via {data['found']} [tier={data.get('tier','primary')}]; "
                f"{await _srv._cf_after_click(tab)}"
            )
        # Tier 3: fallback to OpenCV template matching
        if fallback_template:
            try:
                clicked, what = await _srv._cf_template_click(tab)
            except Exception as tpl_err:
                return err(
                    f"Turnstile widget not found via selectors ({coords_raw}); "
                    f"template fallback also failed: {tpl_err}"
                )
            if not clicked:
                return err(f"Turnstile widget not found via selectors or template: {what}")
            return ok(f"Turnstile {what}, after the selectors found nothing; "
                      f"{await _srv._cf_after_click(tab)}")
        return err(f"Turnstile widget not found on page ({coords_raw})")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def click_element_offset(
    x_percent: float = 50.0,
    y_percent: float = 50.0,
    ref: Optional[str] = None,
    selector: Optional[str] = None,
    humanize: bool = True,
) -> str:
    """Click inside element at percentage position (not center).

    The percentages are of the element's own box, followed through its CSS transform: x runs along
    its own top edge and y along its own left edge from its own top-left corner. On an element
    turned by rotate(90deg), x_percent=100 is where its top-right corner went on screen (the
    bottom-right of its bounding rectangle), not the right edge of that rectangle.

    Examples:
      x_percent=8          → checkbox at left edge of label
      x_percent=90         → right-side toggle slider
      y_percent=20         → top portion of a card
    """
    try:
        tab = BrowserState.active_tab()
        el = await resolve_ref(ref) if ref else (await tab.query_selector(selector) if selector else None)
        if el is None:
            return err("element not found")
        return await _srv._click_point_of(
            tab, el, f"click_element_offset {x_percent}% x {y_percent}%",
            x_percent / 100.0, y_percent / 100.0, approach=humanize,
        )
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def click_at_corner(
    corner: Literal["top-left", "top-right", "bottom-left", "bottom-right"] = "top-right",
    offset: int = 8,
    ref: Optional[str] = None,
    selector: Optional[str] = None,
) -> str:
    """Click at a corner of element (close X buttons, delete icons, dismiss).

    corner: top-left | top-right | bottom-left | bottom-right, of the element's own box. On a
        rotated or flipped element the corner turns with it: with rotate(90deg), "top-left" is where
        its own top-left corner went on screen, not the top-left of its bounding rectangle.
    offset: inset pixels from corner (default 8px — works for most X buttons), along the
        element's own edges
    """
    try:
        tab = BrowserState.active_tab()
        el = await resolve_ref(ref) if ref else (await tab.query_selector(selector) if selector else None)
        if el is None:
            return err("element not found")
        pos = await el.get_position()
        if pos is None:
            return err("element has no position")
        own_w, own_h = own_size(pos)  # along the element's own edges, which a rotation turns
        fx = offset / own_w if own_w else 2.0
        fy = offset / own_h if own_h else 2.0
        if "right" in corner:
            fx = 1 - fx
        if "bottom" in corner:
            fy = 1 - fy
        return await _srv._click_point_of(tab, el, f"click_at_corner {corner}", fx, fy)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def find_by_image(
    template_path: str,
    threshold: float = 0.85,
    region: Optional[dict] = None,
    timeout_ms: int = 0,
    poll_ms: int = 0,
) -> str:
    """Find an image on the page by OpenCV template matching, in memory (no file is written).

    region: {x, y, width, height} in viewport CSS pixels; only that area is captured and searched
    (default the viewport). The template is read as a screenshot of the page at its device pixel
    ratio would show it. timeout_ms 0 looks once. Above 0 it waits until the template appears and
    returns at once; poll_ms is the least gap between searches (0: every frame). A miss then is an
    error saying how many frames were searched and the best score.

    Returns JSON {"found": true, "x", "y" (centre, viewport CSS px for mouse_click_xy), "score",
    "waited_ms", "frames", "ms_per_frame", "source"}. A single look that finds nothing returns
    found false with the best score.
    """
    try:
        import cv2
        from .. import visual
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 0 <= timeout_ms <= 600_000:
            return err("find_by_image: timeout_ms must be a whole number from 0 to 600000")
        if isinstance(poll_ms, bool) or not isinstance(poll_ms, int) or not 0 <= poll_ms <= 60_000:
            return err("find_by_image: poll_ms must be a whole number from 0 to 60000")
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
            return err("find_by_image: threshold must be above 0 and at most 1")
        template = cv2.imread(template_path)
        if template is None:
            return err(f"could not read template at {template_path}")
        if float(template.std()) == 0.0:
            return err("find_by_image: the template is one flat colour, so a match means nothing")
        tab = BrowserState.active_tab()
        geo = await visual.geometry(tab)
        rect, notes = visual.clip_region(region, geo)
        started = time.monotonic()
        deadline = started + timeout_ms / 1000.0
        best, best_at, frames, fitted = -1.0, None, 0, None
        async with visual.FrameSource(tab, geo, rect, "capture" if not timeout_ms else "auto") as src:
            notes += src.notes
            frame = await src.current()
            while True:
                if fitted is None:
                    fitted, scale = visual.fit_template(template, src.px_per_css, float(geo.get("dpr") or 1))
                    if scale:
                        notes.append(f"the template was scaled by {scale:.3g} to the frame "
                                     f"({src.px_per_css:g} px per CSS px against devicePixelRatio {geo.get('dpr')})")
                th, tw = fitted.shape[:2]
                if th > frame.img.shape[0] or tw > frame.img.shape[1]:
                    return err(f"find_by_image: the template ({tw}x{th} px) is larger than the searched area "
                               f"({frame.img.shape[1]}x{frame.img.shape[0]} px)")
                frames += 1
                score, (mx, my) = visual.match_template(frame.img, fitted)
                if score > best:
                    best, best_at = score, src.to_css(mx + tw / 2, my + th / 2)
                if score >= threshold:
                    break
                if not timeout_ms or time.monotonic() >= deadline:
                    break
                if poll_ms:
                    await asyncio.sleep(min(poll_ms / 1000.0, max(0.0, deadline - time.monotonic())))
                frame = await src.next(max(0.001, deadline - time.monotonic()))
                if frame is None:
                    break
            waited = round((time.monotonic() - started) * 1000)
            facts = src.facts()
        common = {"template": template_path, "waited_ms": waited, "frames": frames, **facts,
                  **({"notes": notes} if notes else {})}
        if best >= threshold:
            return ok(json.dumps({"found": True, "x": int(round(best_at[0])), "y": int(round(best_at[1])),
                                  "score": best, **common}))
        at = f" at ({round(best_at[0])},{round(best_at[1])})" if best_at else ""
        if timeout_ms:
            per = "" if facts["ms_per_frame"] is None else f", {facts['ms_per_frame']} ms a frame"
            return err(f"find_by_image: {template_path} not found within {timeout_ms} ms: {frames} "
                       f"frame{'s' if frames != 1 else ''} searched ({facts['source']}{per}), best score "
                       f"{best:.3f}{at}, threshold {threshold}. A screen that stopped changing sends no "
                       f"new frames.")
        return ok(json.dumps({"found": False, "score": best, "threshold": threshold, **common}))
    except ImportError:
        return err("opencv-python not installed")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def click_at_image(
    template_path: str,
    threshold: float = 0.85,
    humanize: bool = True,
    verify: bool = True,
    region: Optional[dict] = None,
    timeout_ms: int = 0,
    poll_ms: int = 0,
) -> str:
    """Find image via template matching, then click its center.

    Combines find_by_image + humanize_move + mouse_click. Useful for visual
    CAPTCHAs, custom buttons without reliable selectors, or interacting with
    canvas-based UIs. verify compares the page before and after, as click does, and says
    so when nothing changed: a match on the wrong spot otherwise read as a click that worked.
    region, timeout_ms and poll_ms are find_by_image's: search one area, and wait for the image.
    """
    raw = await find_by_image(template_path=template_path, threshold=threshold, region=region,
                              timeout_ms=timeout_ms, poll_ms=poll_ms)
    data = parse_json(raw, {})
    if not isinstance(data, dict) or not data.get("found"):
        return err(f"image not found (result: {raw})")
    x, y = int(data["x"]), int(data["y"])
    try:
        tab = BrowserState.active_tab()
        before = await _srv._page_sig(tab, pages=True) if verify else {}
        if humanize:
            await _srv._dispatch_input(tab, humanized_move(tab, x + 150, y - 70, x, y))
            if _srv._dialog_note(tab):
                return err(f"click_at_image: NOT clicked — moving the pointer there opened a "
                           f"dialog{_srv._dialog_note(tab)}")
            await asyncio.sleep(0.1)
        await _srv._dispatch_input(tab, tab.mouse_click(
            x, y, **({"hold_ms": hold_seconds() * 1000} if humanize else {})))
        head = f"clicked image match at ({x},{y}) score={data['score']:.3f}"
        if _srv._dialog_note(tab) or not verify:
            return ok(f"{head}{_srv._dialog_note(tab)}")
        return _srv._click_outcome(tab, head, "method=cdp_mouse at the image match", before,
                                   await _srv._sig_after_action(tab, before, pages=True))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def mouse_drift(
    duration_seconds: float = 2.0,
    segments: int = 4,
) -> str:
    """Simulate idle mouse wandering to pass behavioral ML.

    Random Bezier segments across the viewport — mimics a user thinking.
    Call BEFORE a critical interaction (form submit, button click) to
    establish 'human' behavior pattern before the deterministic action.
    """
    if duration_seconds <= 0 or segments < 1:
        return err(f"mouse_drift: needs duration_seconds > 0 and segments >= 1, "
                   f"got {duration_seconds} and {segments}")
    try:
        import random
        tab = BrowserState.active_tab()
        # Get viewport
        vp = await tab.evaluate(
            "JSON.stringify({w: innerWidth, h: innerHeight})", return_by_value=True,
        )
        vp_data = parse_json(vp, {"w": 1280, "h": 800})
        w, h = vp_data.get("w", 1280), vp_data.get("h", 800)
        per_segment = duration_seconds / max(1, segments)
        cur_x, cur_y = random.randint(w // 4, 3 * w // 4), random.randint(h // 4, 3 * h // 4)
        for _ in range(segments):
            next_x = random.randint(int(w * 0.1), int(w * 0.9))
            next_y = random.randint(int(h * 0.1), int(h * 0.9))
            await _srv._dispatch_input(tab, humanized_move(tab, cur_x, cur_y, next_x, next_y, steps=int(per_segment * 40)))
            if _srv._dialog_note(tab):
                return err(f"mouse_drift interrupted{_srv._dialog_note(tab)}")
            cur_x, cur_y = next_x, next_y
            await asyncio.sleep(random.uniform(0.1, 0.4))
        return ok(f"drifted through {segments} segments over {duration_seconds}s")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def mouse_record(duration_seconds: float = 5.0) -> str:
    """Record real mouse movements from the page for later replay.

    Injects a listener that captures mousemove events during duration. Move
    your mouse naturally in the Chrome window while this runs. The recorded
    path can then be played back via mouse_replay() — highest-stealth
    behavioral pattern (indistinguishable from human).

    Returns: JSON array of {t, x, y} events.
    """
    try:
        tab = BrowserState.active_tab()
        await tab.evaluate(
            """
            (() => {
              window.__mcpMouseRec = [];
              const t0 = performance.now();
              window.__mcpMouseHandler = (e) => {
                window.__mcpMouseRec.push({t: Math.round(performance.now() - t0), x: e.clientX, y: e.clientY});
              };
              document.addEventListener('mousemove', window.__mcpMouseHandler, {passive: true});
            })()
            """,
            return_by_value=True,
        )
        try:
            await asyncio.sleep(duration_seconds)
            data = await tab.evaluate(
                """
                (() => {
                  document.removeEventListener('mousemove', window.__mcpMouseHandler);
                  const out = window.__mcpMouseRec || [];
                  delete window.__mcpMouseRec;
                  delete window.__mcpMouseHandler;
                  return JSON.stringify(out);
                })()
                """,
                return_by_value=True,
            )
            return ok(str(data))
        finally:
            # Guarantee teardown even on CancelledError / mid-sleep failure so
            # the mousemove listener + window globals don't leak on the page.
            try:
                await tab.evaluate(
                    "(() => { if (window.__mcpMouseHandler) {"
                    "document.removeEventListener('mousemove', window.__mcpMouseHandler);"
                    "delete window.__mcpMouseHandler; delete window.__mcpMouseRec; } })()",
                    return_by_value=True,
                )
            except Exception:
                pass
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def mouse_replay(path_json: str, speed: float = 1.0, button: Optional[str] = None) -> str:
    """Replay a recorded mouse path (from mouse_record).

    Without `button` this sends mouse MOVES ONLY: the pointer travels the path and no button is
    pressed, so nothing is drawn or dragged (pointermove with buttons=0, a hover). With a
    button it presses at the first point, moves through the path with that button's `buttons`
    mask on every move, and releases at the last point: a trusted stroke.

    Args:
        path_json: JSON array of {t, x, y} from mouse_record
        speed: 1.0 = original speed, 2.0 = 2x faster, 0.5 = slower
        button: left | right | middle to press for the whole path; left out, no button is pressed.
            The button is let go in every case (a dialog, Take over or an error).
    """
    if button is not None and button not in ("left", "right", "middle"):
        return err(f"mouse_replay: button must be left, right or middle, not {button!r}; "
                   f"nothing was replayed")
    try:
        tab = BrowserState.active_tab()
        events = parse_json(path_json, [])
        if not isinstance(events, list) or not events:
            return err("empty/invalid path")
        if speed <= 0:
            return err(f"mouse_replay: speed must be above 0, got {speed}")
        for ev in events:
            if not (isinstance(ev, dict) and isinstance(ev.get("x"), (int, float))
                    and isinstance(ev.get("y"), (int, float))):
                return err(f"mouse_replay: every point needs numeric x and y, got {ev!r}; "
                           f"nothing was replayed")
        if button is not None and button in held_input.held_buttons(tab):
            return err(f"mouse_replay: {button} is already held; mouse_up it first. Nothing was "
                       f"sent [{held_input.summary(tab)}]")
        prev_t = 0
        first, last = events[0], events[0]
        pressed = False
        if button is not None:
            async def press():
                nonlocal pressed
                await move_pointer(tab, int(first["x"]), int(first["y"]))
                check_gesture()
                pressed = True
                await held_input.press_button(tab, int(first["x"]), int(first["y"]), button)
            await _srv._dispatch_input(tab, press())
            if _srv._dialog_note(tab) and not pressed:
                return err(f"mouse_replay: NOT replayed — moving the pointer to the first point "
                           f"opened a dialog{_srv._dialog_note(tab)}. Nothing was pressed.")
        try:
            for ev in events:
                t = ev.get("t", prev_t)
                dt = max(0, (t - prev_t) / 1000.0 / speed)
                await asyncio.sleep(dt)
                await _srv._dispatch_input(tab, move_pointer(tab, int(ev.get("x", 0)), int(ev.get("y", 0))))
                if _srv._dialog_note(tab):
                    return err(f"mouse_replay interrupted{_srv._dialog_note(tab)}")
                prev_t = t
                last = ev
        finally:
            # Always let go: a button left down turns every later move into a drag.
            if pressed:
                await held_input.release_button(
                    tab, int(last.get("x", 0)), int(last.get("y", 0)), button)
        how = (f"with {button} pressed at the first point and released at the last"
               if button else "moves only, no button pressed")
        return held_input.suffix(tab, ok(f"replayed {len(events)} mouse events ({how})"))
    except Exception as e:
        return err(str(e))
