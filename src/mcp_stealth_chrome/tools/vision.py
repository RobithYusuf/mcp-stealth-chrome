"""Section 21 + 25 (vision parts) — AI vision captcha + element locator.

Two MCP tools:
- solve_recaptcha_ai: vision-LLM tile picker for reCAPTCHA v2 image grids
- vision_locate: NL → element coordinates via vision LLM

Both share the provider-resolution helper _resolve_vision_provider, which
auto-detects OpenAI-compat vs Anthropic from env (OPENAI_API_KEY /
OPENAI_BASE_URL / OPENAI_MODEL or ANTHROPIC_API_KEY / ANTHROPIC_MODEL),
or accepts explicit overrides per call.

Module-private helpers (still imported by tests / re-exported from
server.py for backward compat):
- _PROMPT_TEMPLATE              — tile-grid prompt for solve_recaptcha_ai
- _VISION_LOCATE_PROMPT         — NL-locator prompt
- _parse_tile_indices           — legacy bare-array fallback
- _parse_vision_response        — robust JSON extraction
- _claude_vision_pick_tiles     — Anthropic call
- _openai_compat_vision_pick_tiles — OpenAI-compat call
- _resolve_vision_provider      — env / arg resolution
"""
from __future__ import annotations

import asyncio
import base64 as _b64
import json
import os
import re as _re
import time
from pathlib import Path
from typing import Any, Literal, Optional

import httpx

from .._app import mcp
from ..helpers import err, ok, parse_json, private_staging, ts_filename
from ..humanize import humanized_move
from ..state import SCREENSHOT_DIR, BrowserState, ensure_dirs


_PROMPT_TEMPLATE = (
    "Image analysis task. The screenshot contains a tile grid overlay.\n"
    "At the top a blue banner states the target category.\n\n"
    "Two possible layouts:\n"
    "  3x3 layout — 9 separate photos (banner says 'all IMAGES with <X>')\n"
    "  4x4 layout — 16 segments of one photo (banner says 'all SQUARES with <X>')\n\n"
    "Identify the layout and return indices of every tile that visibly contains\n"
    "the target category. Include partial/edge matches.\n\n"
    "Tile indexing (row-major, 0-based, top-left = 0):\n"
    "  3x3: 0 1 2 / 3 4 5 / 6 7 8\n"
    "  4x4: 0 1 2 3 / 4 5 6 7 / 8 9 10 11 / 12 13 14 15\n\n"
    "Respond with ONLY this JSON (no explanation):\n"
    '  {\"grid\":\"3x3\",\"tiles\":[0,2,4]}\n'
    "  or\n"
    '  {\"grid\":\"4x4\",\"tiles\":[5,6,9,10]}\n\n'
    'If no grid overlay is visible: {\"grid\":\"unknown\",\"tiles\":[]}'
)

_VISION_LOCATE_PROMPT = (
    "You are an image locator. The screenshot shows a webpage at {viewport_w}x{viewport_h} pixels.\n"
    "Find the element best matching this description: {description}\n\n"
    "Reply with ONLY this JSON (no explanation):\n"
    '  {{"found": true, "x": 540, "y": 320, "confidence": "high"}}\n'
    "  or\n"
    '  {{"found": false}}\n\n'
    "Coordinates are pixel positions of the element CENTER in the screenshot. "
    "If multiple match, pick the most prominent / topmost. Confidence is "
    "'high' (clear single match), 'medium' (multiple plausible), or 'low' "
    "(uncertain)."
)


def _parse_tile_indices(text: str) -> list[int]:
    """Legacy: extract JSON array of ints from response (kept for compat)."""
    try:
        match = _re.search(r"\[[\d\s,]*\]", text)
        if not match:
            return []
        out = json.loads(match.group(0))
        return [int(x) for x in out if isinstance(x, (int, float)) and 0 <= int(x) < 100]
    except Exception:
        return []


def _parse_vision_response(text: str) -> tuple[str, list[int]]:
    """Parse {'grid': '3x3'|'4x4', 'tiles': [...]} from LLM response text.

    Returns (grid, tiles). Falls back to legacy array-only parse assuming 3x3.
    """
    obj_match = _re.search(r'\{[^{}]*"grid"[^{}]*"tiles"[^{}]*\}', text)
    if not obj_match:
        obj_match = _re.search(r'\{[^{}]*"tiles"[^{}]*"grid"[^{}]*\}', text)
    if obj_match:
        try:
            parsed = json.loads(obj_match.group(0))
            grid = str(parsed.get("grid", "3x3")).lower().strip()
            if grid not in ("3x3", "4x4"):
                grid = "3x3"
            tiles_raw = parsed.get("tiles", [])
            max_idx = 9 if grid == "3x3" else 16
            tiles = [int(x) for x in tiles_raw
                     if isinstance(x, (int, float)) and 0 <= int(x) < max_idx]
            return grid, tiles
        except Exception:
            pass
    tiles = _parse_tile_indices(text)
    return "3x3", tiles


async def _claude_vision_pick_tiles(
    api_key: str, target: str, image_b64: str,
    grid: str = "3x3", model: str = "claude-opus-4-7",
    base_url: str = "https://api.anthropic.com",
) -> tuple[str, list[int]]:
    """Anthropic vision tile picker. Returns (grid_detected, tiles)."""
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            base_url.rstrip("/") + "/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": 1500,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image_b64}},
                        {"type": "text", "text": _PROMPT_TEMPLATE},
                    ],
                }],
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"vision API {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        text = (data.get("content", [{}])[0]).get("text", "[]").strip()
        return _parse_vision_response(text)




def _normalized_base_url(value: str) -> tuple[str, str, int | None, str] | None:
    """Return the security-relevant URL parts, rejecting ambiguous authority."""
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if parsed.query or parsed.fragment:
            return None
        scheme = parsed.scheme.lower()
        host = parsed.hostname.lower().rstrip(".")
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 80
        path = parsed.path.rstrip("/") or "/"
        return scheme, host, port, path
    except (ValueError, UnicodeError):
        return None


def _same_base_url(left: str, right: str) -> bool:
    a = _normalized_base_url(left)
    b = _normalized_base_url(right)
    return a is not None and b is not None and a == b


def _custom_base_requires_key(base_url: Optional[str], configured_url: str) -> bool:
    """Whether a caller-supplied URL is outside the env key's allowed origin."""
    return base_url is not None and not _same_base_url(base_url, configured_url)


_OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
_ANTHROPIC_DEFAULT_BASE_URL = "https://api.anthropic.com"


def _resolve_vision_provider(
    provider: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
) -> tuple[str, str, str, str]:
    """Resolve provider config from explicit args, environment, then defaults.

    Resolution priority:
      1. Explicit args to solve_recaptcha_ai(provider, base_url, api_key, model)
      2. OPENAI_API_KEY / OPENAI_BASE_URL / OPENAI_MODEL
      3. AI_VISION_API_KEY / AI_VISION_BASE_URL / AI_VISION_MODEL (deprecated)
      4. ANTHROPIC_API_KEY / ANTHROPIC_MODEL

    The selected model must be multimodal and accept images. Environment keys
    are used only with their paired environment address or provider default;
    a different caller base_url requires an explicit api_key.

    Returns (provider, base_url, api_key, model), or raises ValueError when no
    safe provider configuration is available."""
    import warnings

    legacy_key = os.environ.get("AI_VISION_API_KEY")
    legacy_url = os.environ.get("AI_VISION_BASE_URL")
    legacy_model = os.environ.get("AI_VISION_MODEL")
    legacy_prov = os.environ.get("AI_VISION_PROVIDER")
    if any([legacy_key, legacy_url, legacy_model, legacy_prov]) and not os.environ.get("OPENAI_API_KEY"):
        warnings.warn(
            "AI_VISION_* env vars are deprecated. Use OPENAI_API_KEY / OPENAI_BASE_URL / "
            "OPENAI_MODEL (OpenAI SDK standard) instead; the old names still work.",
            DeprecationWarning,
            stacklevel=2,
        )

    prov = (provider or legacy_prov or "").lower().strip()
    openai_key = os.environ.get("OPENAI_API_KEY")
    openai_url = os.environ.get("OPENAI_BASE_URL")
    openai_env_url = openai_url or _OPENAI_DEFAULT_BASE_URL
    legacy_env_url = legacy_url or _OPENAI_DEFAULT_BASE_URL
    if not prov:
        if openai_key or legacy_key or os.environ.get("OPENAI_BASE_URL") or legacy_url:
            prov = "openai"
        elif os.environ.get("ANTHROPIC_API_KEY"):
            prov = "anthropic"

    if prov in ("anthropic", "claude"):
        env_key = os.environ.get("ANTHROPIC_API_KEY", "")
        key = api_key or env_key
        if not key:
            raise ValueError("ANTHROPIC_API_KEY not set and no api_key passed")
        configured_url = _ANTHROPIC_DEFAULT_BASE_URL
        if _custom_base_requires_key(base_url, configured_url) and not api_key:
            raise ValueError(
                "Environment API keys are only used with their own address (or the provider default). "
                "Pass api_key explicitly for a custom base_url, or omit base_url."
            )
        resolved_model = model or os.environ.get("ANTHROPIC_MODEL") or legacy_model or "claude-opus-4-7"
        return ("anthropic", base_url or configured_url, key, resolved_model)

    if prov in ("openai", "openai-compat", "generic"):
        if openai_key and legacy_url and not openai_url and not api_key:
            raise ValueError("OPENAI_BASE_URL must be set when AI_VISION_BASE_URL is present with OPENAI_API_KEY")
        if legacy_key and openai_url and not openai_key and not api_key:
            raise ValueError("AI_VISION_BASE_URL must be set when OPENAI_BASE_URL is present with AI_VISION_API_KEY")
        if openai_key:
            env_key, configured_url = openai_key, openai_env_url
            env_model = os.environ.get("OPENAI_MODEL")
        else:
            env_key, configured_url = legacy_key or "", legacy_env_url
            env_model = legacy_model
        key = api_key or env_key
        if not key:
            raise ValueError(
                "No API key found. Set OPENAI_API_KEY (standard) or "
                "ANTHROPIC_API_KEY, or pass api_key= to the tool."
            )
        if _custom_base_requires_key(base_url, configured_url) and not api_key:
            raise ValueError(
                "Environment API keys are only used with their own address (or the provider default). "
                "Pass api_key explicitly for a custom base_url, or omit base_url."
            )
        url = base_url or configured_url
        mdl = model or env_model or "gpt-4o"
        return ("openai", url, key, mdl)

    raise ValueError(
        "No vision provider configured. Set one of:\n"
        "  • OPENAI_API_KEY (+ optional OPENAI_BASE_URL, OPENAI_MODEL) — OpenAI-compat\n"
        "  • ANTHROPIC_API_KEY (+ optional ANTHROPIC_MODEL) — Claude\n"
        "Model must accept images. Text-only models fail."
    )






async def _openai_compat_vision_pick_tiles(
    api_key: str, base_url: str, model: str,
    target: str, image_b64: str, grid: str = "3x3",
) -> tuple[str, list[int]]:
    """OpenAI-compatible vision tile picker. Returns (grid_detected, tiles).

    Works with OpenAI, Groq, local Ollama, Together.ai and custom LLM gateways: any /v1/chat/completions
    endpoint that supports image_url content.
    """
    url = base_url.rstrip("/") + "/chat/completions"
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": 1500,
                "temperature": 0,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _PROMPT_TEMPLATE},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                    ],
                }],
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"vision API {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        try:
            text = data["choices"][0]["message"]["content"]
            if isinstance(text, list):
                text = "".join(c.get("text", "") for c in text if isinstance(c, dict))
        except (KeyError, IndexError, TypeError):
            return "3x3", []
        return _parse_vision_response(str(text))
@mcp.tool()
async def solve_recaptcha_ai(
    api_key: Optional[str] = None,
    max_rounds: int = 3,
    wait_between: float = 2.5,
    provider: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """Solve reCAPTCHA v2 image challenge using a vision-enabled LLM.
    Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key.

    Supports Anthropic (Claude) or any OpenAI-compatible API (OpenAI, Groq,
    local Ollama, Together.ai, Fireworks and others).

    ⚠️ MODEL MUST BE MULTIMODAL (vision-capable) — text-only models fail silently.
    Supported: any current model that accepts images. Text-only models fail.

    Env vars (OpenAI SDK standard — priority checked if args omitted):
        OPENAI_API_KEY + OPENAI_BASE_URL + OPENAI_MODEL  → OpenAI-compat
        ANTHROPIC_API_KEY + ANTHROPIC_MODEL              → Claude
        AI_VISION_* (deprecated, still read)             → backward-compat

    Explicit override:
        provider="anthropic" | "openai"
        base_url="https://your-provider.example.com/v1"
        api_key="..."
        model="your-vision-model"

    Cost: varies by provider (~$0.005-0.03 per solve).
    """
    try:
        resolved_provider, resolved_base_url, resolved_key, resolved_model = \
            _resolve_vision_provider(provider, base_url, api_key, model)
    except ValueError as e:
        return err(str(e))
    def _unwrap(v):
        """nodriver sometimes returns RemoteObject; extract .value if needed."""
        if hasattr(v, "value") and not isinstance(v, (str, int, float, bool, list, dict)):
            return v.value
        return v

    try:
        tab = BrowserState.active_tab()
        # Pre-flight: detect quota-exhausted reCAPTCHA pages so we fail fast
        # instead of burning 3 model calls on empty grids.
        quota_msg = _unwrap(await tab.evaluate(
            "(() => { const t = (document.body && document.body.innerText || '').toLowerCase(); "
            "return t.includes('exceeding') && t.includes('quota') ? 'quota_exhausted' : ''; })()",
            return_by_value=True,
        ))
        if quota_msg == "quota_exhausted":
            return err(
                "reCAPTCHA quota exhausted on this page (Google Enterprise free tier). "
                "Test on a real protected site, not a rate-limited demo."
            )

        for round_num in range(1, max_rounds + 1):
            # Step 1: locate challenge iframe (bframe). If hidden, auto-click
            # the anchor checkbox first so callers don't need a separate
            # mouse_click_xy step before invoking solve_recaptcha_ai.
            async def _find_bframe():
                return _unwrap(await tab.evaluate(
                    """
                    (() => {
                      const f = Array.from(document.querySelectorAll('iframe'))
                        .find(x => x.src.includes('recaptcha/api2/bframe') ||
                                   x.src.includes('recaptcha/enterprise/bframe'));
                      if (!f) return 'no_challenge';
                      const r = f.getBoundingClientRect();
                      // Hidden = too small OR positioned off-screen. reCAPTCHA
                      // parks the bframe at top:-9999 / left:-9999 before the
                      // user clicks the anchor checkbox.
                      if (r.width < 50 || r.height < 50) return 'challenge_hidden';
                      if (r.top < -1000 || r.left < -1000) return 'challenge_hidden';
                      if (r.bottom < 0 || r.right < 0) return 'challenge_hidden';
                      return JSON.stringify({
                        left: Math.round(r.left), top: Math.round(r.top),
                        width: Math.round(r.width), height: Math.round(r.height),
                      });
                    })()
                    """,
                    return_by_value=True,
                ))

            frame_info = str(await _find_bframe() or "")

            if frame_info == "challenge_hidden":
                # Auto-click the "I'm not a robot" anchor checkbox to open the
                # image challenge. The checkbox is a fixed offset inside the
                # anchor iframe (left+30, top+40 — calibrated for v2 default).
                anchor_raw = _unwrap(await tab.evaluate(
                    """
                    (() => {
                      const f = Array.from(document.querySelectorAll('iframe'))
                        .find(x => x.src.includes('recaptcha/api2/anchor') ||
                                   x.src.includes('recaptcha/enterprise/anchor'));
                      if (!f) return 'no_anchor';
                      const r = f.getBoundingClientRect();
                      return JSON.stringify({
                        left: Math.round(r.left), top: Math.round(r.top),
                        width: Math.round(r.width), height: Math.round(r.height),
                      });
                    })()
                    """,
                    return_by_value=True,
                ))
                anchor_info = parse_json(str(anchor_raw or ""), None)
                if not isinstance(anchor_info, dict):
                    return err("challenge hidden and no anchor iframe found")
                ax = int(anchor_info["left"] + 30)
                ay = int(anchor_info["top"] + anchor_info["height"] // 2)
                # Direct CDP click (no humanize) — humanize_move + mouse_click
                # races with the anchor iframe's load state in some sessions,
                # ending up registered as no-click. Raw mouse_click is reliable.
                await tab.mouse_click(ax, ay)
                await asyncio.sleep(wait_between)
                # Re-probe — challenge should now be visible
                frame_info = str(await _find_bframe() or "")

            if frame_info in ("no_challenge", "challenge_hidden", ""):
                token_raw = _unwrap(await tab.evaluate(
                    '(() => { var t = document.querySelector("textarea[name=g-recaptcha-response]"); return t && t.value ? t.value.length : 0; })()',
                    return_by_value=True,
                ))
                if isinstance(token_raw, (int, float)) and token_raw > 0:
                    return ok(f"solved on round {round_num} (token length={int(token_raw)}, no challenge needed)")
                return err(f"no reCAPTCHA challenge iframe visible (state: {frame_info!r})")

            finfo = parse_json(frame_info, {})
            if not finfo or finfo.get("width", 0) < 50:
                return err(f"bframe too small to screenshot: {finfo}")

            # Step 2: full-page screenshot. (Tried CDP clip-cropping in 0.2.10-dev
            # but the bframe's reported rect is unreliable right after click —
            # ends up clipping a 300×150 white box instead of the 480×580
            # challenge. Full-page screenshot is reliable; the model handles
            # the surrounding page content fine.)
            ensure_dirs()
            shot_path = SCREENSHOT_DIR / ts_filename(f"recaptcha-r{round_num}", "png")
            with private_staging(shot_path) as staged:  # 0600, published whole
                await tab.save_screenshot(filename=str(staged), format="png")
            try:
                img_bytes = shot_path.read_bytes()
                if not img_bytes:
                    return err(f"screenshot file empty: {shot_path}")
                img_b64 = _b64.b64encode(img_bytes).decode()
            except Exception as e:
                return err(f"screenshot read failed: {e}")

            # Step 3: target — skip cross-origin DOM read (unreliable across origins).
            # Prompt tells vision model to READ target from the challenge header itself.
            target = "the category shown in the blue header banner of the reCAPTCHA modal"

            # Step 4: ask vision model (returns grid + tile indices).
            # If empty, try refreshing the challenge up to max_refresh times —
            # model may refuse / under-identify ambiguous ones but next challenge works.
            grid_detected, tiles = "3x3", []
            max_refresh = 3
            refresh_read_err = None
            for refresh_attempt in range(max_refresh + 1):
                if resolved_provider == "anthropic":
                    grid_detected, tiles = await _claude_vision_pick_tiles(
                        resolved_key, target, img_b64, model=resolved_model,
                        base_url=resolved_base_url,
                    )
                else:
                    grid_detected, tiles = await _openai_compat_vision_pick_tiles(
                        resolved_key, resolved_base_url, resolved_model,
                        target, img_b64,
                    )
                if tiles:
                    break  # got valid picks, proceed
                if refresh_attempt < max_refresh:
                    reload_x = int(finfo["left"] + 25)
                    reload_y = int(finfo["top"] + finfo["height"] - 30)
                    await humanized_move(tab, reload_x + 60, reload_y - 40, reload_x, reload_y)
                    await asyncio.sleep(0.2)
                    await tab.mouse_click(reload_x, reload_y)
                    await asyncio.sleep(2.5)
                    shot_path = SCREENSHOT_DIR / ts_filename(
                        f"recaptcha-r{round_num}-refresh{refresh_attempt+1}", "png"
                    )
                    with private_staging(shot_path) as staged:
                        await tab.save_screenshot(filename=str(staged), format="png")
                    try:
                        img_bytes = shot_path.read_bytes()
                        if not img_bytes:
                            raise ValueError("empty refresh screenshot")
                        img_b64 = _b64.b64encode(img_bytes).decode()
                    except Exception as e:
                        # Fresh screenshot unreadable — don't re-query the model
                        # on the stale identical image; bail to the err() below.
                        refresh_read_err = e
                        break

            if not tiles:
                suffix = f"; refresh screenshot unreadable: {refresh_read_err}" if refresh_read_err else ""
                return err(
                    f"round {round_num}: {resolved_provider} ({resolved_model}) "
                    f"returned no tiles after {max_refresh} refresh attempts "
                    f"(grid={grid_detected!r}){suffix}"
                )

            # Step 5: dynamic grid math (supports 3x3 images OR 4x4 squares)
            n = 4 if grid_detected == "4x4" else 3
            max_valid = n * n
            grid_top = finfo["top"] + 120
            grid_bottom = finfo["top"] + finfo["height"] - 70
            grid_left = finfo["left"] + 10
            grid_right = finfo["left"] + finfo["width"] - 10
            tile_w = (grid_right - grid_left) / n
            tile_h = (grid_bottom - grid_top) / n

            # Filter invalid indices (model may overshoot when it thinks grid
            # is 4x4 but actual is 3x3 — index 9 in a 3x3 doesn't exist).
            valid_tiles = [
                idx for idx in tiles
                if isinstance(idx, int) and 0 <= idx < max_valid
            ]
            if not valid_tiles:
                pass  # fall through to verify click; let response steer next round
            clicked = []
            for idx in valid_tiles:
                row, col = idx // n, idx % n
                cx = int(grid_left + tile_w * col + tile_w / 2)
                cy = int(grid_top + tile_h * row + tile_h / 2)
                # Direct mouse_click without humanize_move — humanize was
                # racing with reCAPTCHA's per-tile fade-in animation, causing
                # some clicks to land in boundary regions which Google
                # treats as "click outside grid = clear selection".
                await tab.mouse_click(cx, cy)
                clicked.append(idx)
                # 700ms pause: long enough for reCAPTCHA's tile-selected
                # animation to finalize before the next click — too fast and
                # adjacent clicks can deselect previous picks.
                await asyncio.sleep(0.7)

            # Step 6: click Verify (bottom-right of iframe)
            verify_x = int(finfo["left"] + finfo["width"] - 50)
            verify_y = int(finfo["top"] + finfo["height"] - 30)
            await humanized_move(tab, verify_x - 100, verify_y - 50, verify_x, verify_y)
            await asyncio.sleep(0.2)
            await tab.mouse_click(verify_x, verify_y)
            await asyncio.sleep(wait_between)

            # Check if solved — properly unwrap RemoteObject
            token_len_raw = _unwrap(await tab.evaluate(
                '(() => { var t = document.querySelector("textarea[name=g-recaptcha-response]"); return t && t.value ? t.value.length : 0; })()',
                return_by_value=True,
            ))
            try:
                token_len = int(token_len_raw) if token_len_raw is not None else 0
            except (TypeError, ValueError):
                token_len = 0

            if token_len > 0:
                return ok(
                    f"solved on round {round_num}: picked tiles {clicked}, token={token_len}ch"
                )
            # Not solved — loop retries with fresh challenge

        return err(f"not solved after {max_rounds} rounds (last picked: {clicked})")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def vision_locate(
    description: str,
    click: bool = False,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
) -> str:
    """Find an element by natural-language description using a vision LLM.

    Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key.
    Uses the same provider as solve_recaptcha_ai (OPENAI_* / ANTHROPIC_* env).
    Reuses solve_recaptcha_ai's vision plumbing so any vision-capable model works.

    Args:
        description: NL description, e.g. "the red Create button at bottom right"
        click: if True, also dispatches a CDP mouse_click at the located point
        api_key/base_url/model/provider: explicit overrides (else from env)

    Returns JSON: {"found":true/false, "x":int, "y":int, "confidence":"high|medium|low"}.
    Use when CSS selectors are unreliable (visual-only differentiator, dynamic IDs).
    """
    # Late import of _wait — defined in server.py and only available after
    # server.py finishes its module body. Vision module is imported at the
    # end of server.py, so by call time _wait is bound on server.
    from ..server import _wait
    try:
        tab = BrowserState.active_tab()
        try:
            resolved_provider, resolved_base_url, resolved_key, resolved_model = \
                _resolve_vision_provider(provider, base_url, api_key, model)
        except ValueError as e:
            return err(str(e))
        # Get viewport for prompt context
        vp_raw = await _wait(tab.evaluate(
            "JSON.stringify({w: innerWidth, h: innerHeight})",
            return_by_value=True,
        ), what="vision_locate viewport")
        vp = parse_json(str(vp_raw.value if hasattr(vp_raw, "value") else vp_raw), {"w": 1280, "h": 800})
        # Take screenshot
        ensure_dirs()
        shot_path = SCREENSHOT_DIR / ts_filename("vision-locate", "png")
        with private_staging(shot_path) as staged:
            await _wait(tab.save_screenshot(filename=str(staged), format="png"),
                        what="vision_locate screenshot")
        img_b64 = _b64.b64encode(Path(str(shot_path)).read_bytes()).decode()
        prompt = _VISION_LOCATE_PROMPT.format(
            viewport_w=vp.get("w", 1280),
            viewport_h=vp.get("h", 800),
            description=description,
        )
        # Send to vision API
        if resolved_provider == "anthropic":
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    resolved_base_url.rstrip("/") + "/v1/messages",
                    headers={
                        "x-api-key": resolved_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": resolved_model,
                        "max_tokens": 600,
                        "messages": [{"role": "user", "content": [
                            {"type": "image", "source": {"type": "base64",
                                "media_type": "image/png", "data": img_b64}},
                            {"type": "text", "text": prompt},
                        ]}],
                    },
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"vision API {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                response_text = (data.get("content", [{}])[0]).get("text", "").strip()
        else:
            url = resolved_base_url.rstrip("/") + "/chat/completions"
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {resolved_key}",
                             "Content-Type": "application/json"},
                    json={
                        "model": resolved_model,
                        "max_tokens": 1500,
                        "temperature": 0,
                        "messages": [{"role": "user", "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {
                                "url": f"data:image/png;base64,{img_b64}"}},
                        ]}],
                    },
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"vision API {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                try:
                    response_text = data["choices"][0]["message"]["content"]
                    if isinstance(response_text, list):
                        response_text = "".join(c.get("text", "") for c in response_text
                                                 if isinstance(c, dict))
                except (KeyError, IndexError, TypeError):
                    response_text = ""
        # Parse response — extract JSON from possibly-wrapped text
        m = _re.search(r'\{[^{}]*"found"[^{}]*\}', str(response_text))
        if not m:
            return err(f"vision model returned no JSON: {str(response_text)[:200]}")
        result = parse_json(m.group(0), {})
        if not isinstance(result, dict) or not result.get("found"):
            return err(f"element not found: {description!r}")
        try:
            x = int(result["x"])
            y = int(result["y"])
        except (KeyError, TypeError, ValueError):
            return err(f"vision response missing coords: {result}")
        # Optionally click
        if click:
            try:
                await tab.mouse_click(x, y)
                BrowserState.last_mouse_xy = {"x": x, "y": y}
            except Exception as e:
                return err(f"located ({x},{y}) but click failed: {e}")
        result["clicked"] = bool(click)
        return ok(json.dumps(result, ensure_ascii=False))
    except Exception as e:
        return err(str(e))


async def _vision_text(image_b64: str, prompt: str, provider: str, base_url: str,
                       api_key: str, model: str, timeout: float = 60.0) -> str:
    """Ask the configured vision provider for free-form image analysis."""
    if provider == "anthropic":
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                base_url.rstrip("/") + "/v1/messages",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                         "content-type": "application/json"},
                json={"model": model, "max_tokens": 2000, "messages":[{"role":"user", "content":[
                    {"type":"image", "source":{"type":"base64", "media_type":"image/png", "data":image_b64}},
                    {"type":"text", "text":prompt},
                ]}]},
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"vision API {resp.status_code}: {resp.text[:300]}")
            return str((resp.json().get("content") or [{}])[0].get("text", ""))
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type":"application/json"},
            json={"model":model, "max_tokens":2000, "temperature":0,
                  "messages":[{"role":"user", "content":[{"type":"text", "text":prompt},
                      {"type":"image_url", "image_url":{"url":f"data:image/png;base64,{image_b64}"}}]}]},
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"vision API {resp.status_code}: {resp.text[:300]}")
        content = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        return "".join(str(part.get("text", "")) for part in content) if isinstance(content, list) else str(content)


async def _vision_scope(scope: str, selector: Optional[str], tab: Any) -> tuple[bytes, str]:
    """Capture a requested page scope without confusing it with asset inspection."""
    ensure_dirs()
    if scope not in ("viewport", "page"):
        raise ValueError("scope must be 'viewport' or 'page'")
    path = SCREENSHOT_DIR / ts_filename("vision-scope", "png")
    if selector:
        element = await tab.query_selector(selector)
        if element is None:
            raise ValueError(f"selector not found: {selector}")
        with private_staging(path) as staged:
            await element.save_screenshot(filename=str(staged), format="png")
    else:
        with private_staging(path) as staged:
            await tab.save_screenshot(filename=str(staged), format="png",
                                      full_page=scope == "page")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"vision scope screenshot is empty: {path}")
    return data, str(path)


@mcp.tool()
async def vision_describe(
    scope: Literal["viewport", "page"] = "viewport",
    prompt: str = "Describe the visual design, layout, typography, colors, and notable issues.",
    selector: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
) -> str:
    """Describe a screenshot or element; unlike vision_locate, this is captioning.

    Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key."""
    try:
        resolved = _resolve_vision_provider(provider, base_url, api_key, model)
        tab = BrowserState.active_tab()
        data, path = await _vision_scope(scope, selector, tab)
        answer = await _vision_text(_b64.b64encode(data).decode(), prompt, *resolved)
        if not answer.strip():
            return err("vision model returned an empty description")
        return ok(json.dumps({"scope": scope, "selector": selector, "screenshot": path, "description": answer}, ensure_ascii=False))
    except Exception as e:
        return err(str(e))


MAX_OCR_FRAMES = 9           # provider calls a single vision_ocr may make; odd, so a vote has a majority
OCR_CONCURRENCY = 3          # reads in flight at once
OCR_READ_TIMEOUT_S = 25.0    # default time one read of one frame may take, whole, before it is given up
OCR_READ_TIMEOUT_RANGE = (2.0, 60.0)
STATIC_SHARE = 0.002         # share of pixels that moved between frames below which the screen is still
BLANK_RANGE = 12             # brightness range (0 to 255) across all frames below which the region is empty
_OCR_PROMPT = "Extract all visible text exactly. Return only the text, preserving line breaks."
_OCR_FRAME_PROMPT = (
    "Read the text in this image exactly, character by character. Keep upper and lower case, digits "
    "and letters that look alike (0 and O, 1 and I and l, 6 and G) as you see them; do not correct "
    "spelling and do not guess a word. The text may be wavy, tilted or turned. Return only the text, "
    "preserving line breaks. If no text is visible, return exactly: NO TEXT. (This is frame {i} of "
    "{n} of the same text.)")


def _ocr_motion(imgs: list) -> tuple[float, int]:
    """(largest share of pixels that differ from the first frame by more than 24 of 255, the
    largest brightness range (max minus min) seen in any frame)."""
    import cv2
    import numpy as np
    grays = [cv2.cvtColor(i, cv2.COLOR_BGR2GRAY) for i in imgs]
    moved = max((float((cv2.absdiff(grays[0], g) > 24).mean()) for g in grays[1:]), default=0.0)
    span = max(int(g.max()) - int(g.min()) for g in grays)
    return moved, span


async def _ocr_frames(*, tab: Any, region: Optional[dict], frames: int, interval_ms: int,
                      resolved: tuple, read_timeout_s: float = OCR_READ_TIMEOUT_S) -> str:
    import cv2
    from .. import ocr_vote, visual
    notes: list[str] = []
    geo = await visual.geometry(tab)
    rect, clip_notes = visual.clip_region(region, geo)
    notes += clip_notes
    imgs: list = []
    stamps: list[float] = []
    async with visual.FrameSource(tab, geo, rect, "auto") as src:
        notes += src.notes
        t0 = time.monotonic()
        for i in range(frames):
            await asyncio.sleep(max(0.0, t0 + i * interval_ms / 1000.0 - time.monotonic()))
            imgs.append((await src.current()).img.copy())
            stamps.append(time.monotonic())
        facts = src.facts()
    moved, span = _ocr_motion(imgs)
    base = {"frames_taken": frames, "interval_requested_ms": interval_ms, "source": facts["source"],
            "region": {k: round(v, 1) for k, v in rect.items()}, "moved_share_max": round(moved, 4)}
    if span < BLANK_RANGE:
        return ok(json.dumps({**base, "text": None, "provider_calls": 0, "result": "empty region",
                              "notes": notes + [f"the region is one flat colour in all {frames} frames (brightness "
                              f"range {span} of 255), so nothing was sent to the provider and no text was read"]},
                             ensure_ascii=False, indent=2))
    todo = list(range(frames))
    if frames > 1 and moved < STATIC_SHARE:
        todo = [0]
        notes.append(f"the {frames} frames are the same picture (at most {moved:.2%} of pixels moved), so only "
                     f"frame 1 was read: one read is enough for text that does not move")
    sem = asyncio.Semaphore(OCR_CONCURRENCY)
    timed_out: set[int] = set()

    async def read(i: int) -> tuple[int, Optional[str], Optional[str]]:
        async with sem:
            try:
                okay, buf = cv2.imencode(".png", imgs[i])
                if not okay:
                    return i, None, "the frame could not be encoded"
                prompt = _OCR_FRAME_PROMPT.format(i=i + 1, n=frames) if frames > 1 else _OCR_PROMPT
                # wait_for bounds the whole read; httpx's own timeout only bounds each wait for bytes
                answer = await asyncio.wait_for(
                    _vision_text(_b64.b64encode(buf.tobytes()).decode(), prompt, *resolved,
                                 timeout=read_timeout_s), read_timeout_s)
            except (asyncio.TimeoutError, httpx.TimeoutException):
                timed_out.add(i + 1)
                return i, None, f"timed out after {read_timeout_s:g} s (not a vote)"
            except Exception as e:
                return i, None, f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            text = ocr_vote.clean(answer)
            if not text:
                return i, None, "the model returned an empty answer"
            return i, ("" if text == "NO TEXT" else text), None

    results = sorted(await asyncio.gather(*(read(i) for i in todo)))
    per_frame = [{"frame": i + 1, **({"text": t} if e is None else {"error": e})} for i, t, e in results]
    good = [(i + 1, t) for i, t, e in results if e is None]
    failed = [i + 1 for i, t, e in results if e is not None]
    gaps = [(b - a) * 1000 for a, b in zip(stamps, stamps[1:])]
    timeout_line = (f"provider timed out on {len(timed_out)} of {len(todo)} reads "
                    f"(read_timeout_s={read_timeout_s:g}; frames {sorted(timed_out)})") if timed_out else None
    out: dict[str, Any] = {**({"provider_timeouts": timeout_line} if timeout_line else {}),
                           **base, "provider_calls": len(todo), "reads": per_frame,
                           "interval_mean_ms": round(sum(gaps) / len(gaps), 1) if gaps else None}
    if not good:
        return err(("vision_ocr: " + timeout_line + "; " if timeout_line else "vision_ocr: ")
                   + "every read failed, so no text is known: "
                   + "; ".join(f"frame {r['frame']}: {r['error']}" for r in per_frame))
    if timeout_line:
        notes.insert(0, timeout_line + "; a read that timed out is not a vote")
    if failed:
        notes.append(f"{len(failed)} of {len(todo)} reads failed (frames {failed}); the answer is from the "
                     f"other {len(good)} only")
    if not any(t for _, t in good):
        out.update(text="", confidence="no text seen" if len(good) > 1 else "single read, not voted",
                   result="the model saw no text in the frames it read")
        return ok(json.dumps({**out, **({"notes": notes} if notes else {})}, ensure_ascii=False, indent=2))
    # a "no text" read is an answer, not a character string: it is outvoted, never mixed in
    texts = [(f, t) for f, t in good if t]
    blanks = [f for f, t in good if not t]
    if blanks:
        notes.append(f"frames {blanks} were read as showing no text and are not in the vote")
    v = ocr_vote.vote(texts)
    conf = ocr_vote.confidence(v, len(texts))
    out.update(text=v["text"], confidence=conf, agreement=v["agreement"], reads_voted=len(texts),
               disagreed_frames=v["disagreed_frames"], split_positions=v["split_positions"])
    if v["other_length_frames"]:
        out["other_length_frames"] = v["other_length_frames"]
    if v["tied_positions"]:
        notes.append(f"positions {v['tied_positions']} were tied; the character of the earliest frame was taken")
    if len(texts) == 1:
        notes.append("one read only: this is that read, not a vote")
    elif conf != "unanimous":
        notes.append("the reads differ; the text is a per-position vote of what the model read, and a "
                     "vote of reads is not a check against the page: when a wrong letter wins every "
                     "frame, nothing here shows it")
    if notes:
        out["notes"] = notes
    return ok(json.dumps(out, ensure_ascii=False, indent=2))


@mcp.tool()
async def vision_ocr(
    scope: Literal["viewport", "page"] = "viewport",
    selector: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    frames: int = 1,
    interval_ms: int = 120,
    region: Optional[dict] = None,
    read_timeout_s: float = OCR_READ_TIMEOUT_S,
) -> str:
    """Extract visible text from a screenshot or element with a vision model.

    One read of one screenshot is the default (scope, selector). For text that wobbles, turns or
    flickers, which one frame misreads, pass frames=N (2 to 9): N frames of the region are taken
    interval_ms apart (0 to 2000, so the longest look is 18 s; region is {x, y, width, height}
    in viewport CSS pixels, default the whole viewport) and each is read by the vision model in
    its own call, so N provider calls are made and billed. The reads are combined by a vote on
    each character position, case sensitive; a read of another length is outvoted, not mixed in
    (see ocr_vote). The result gives the text, confidence (unanimous, majority, weak), agreement
    (share of reads equal to the text), every frame's read, the frames that disagreed and the
    positions that split. A read that failed is listed with its error, and the text is then from
    the others. When the frames are the same picture only one is read and the result says so;
    a region of one flat colour is not sent to the provider at all. frames and region cannot be
    combined with selector or scope="page". read_timeout_s (2 to 60, default 25) is how long one
    frame's read may take in all; the frames are captured first on their schedule, then read three
    at a time, so the reads take at most ceil(frames / 3) x read_timeout_s. A read that timed out is
    listed with its error and is not a vote, and the result starts with "provider timed out on N of
    M reads" (provider_timeouts). It applies when frames or region is given; a plain one-screenshot read keeps its 60 s. A slow model on turning 3D letters is better served by a
    screenshot_burst sheet read by eye.

    Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key."""
    if frames == 1 and region is None:
        return await vision_describe(scope=scope, selector=selector, prompt=_OCR_PROMPT,
            api_key=api_key, base_url=base_url, model=model, provider=provider)
    try:
        if isinstance(frames, bool) or not isinstance(frames, int) or not 1 <= frames <= MAX_OCR_FRAMES:
            return err(f"vision_ocr: frames must be a whole number from 1 to {MAX_OCR_FRAMES} "
                       f"(each is a provider call), got {frames!r}")
        if isinstance(interval_ms, bool) or not isinstance(interval_ms, int) or not 0 <= interval_ms <= 2000:
            return err(f"vision_ocr: interval_ms must be a whole number from 0 to 2000, got {interval_ms!r}")
        if selector or scope != "viewport":
            return err("vision_ocr: frames and region read the viewport; selector and scope='page' read "
                       "one screenshot. Give a region, or leave frames at 1")
        lo, hi = OCR_READ_TIMEOUT_RANGE
        if (isinstance(read_timeout_s, bool) or not isinstance(read_timeout_s, (int, float))
                or not lo <= read_timeout_s <= hi):
            return err(f"vision_ocr: read_timeout_s must be a number from {lo:g} to {hi:g}, got {read_timeout_s!r}")
        resolved = _resolve_vision_provider(provider, base_url, api_key, model)
        from ..helpers import select_tab
        return await _ocr_frames(tab=select_tab(None), region=region, frames=frames,
                                 interval_ms=interval_ms, resolved=resolved,
                                 read_timeout_s=float(read_timeout_s))
    except Exception as e:
        return err(f"vision_ocr: {e}")


@mcp.tool()
async def vision_check(
    criteria: str,
    scope: Literal["viewport", "page"] = "viewport",
    selector: Optional[str] = None,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
) -> str:
    """Check visual criteria and return validated pass/fail JSON, never an invented pass. Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key."""
    try:
        resolved = _resolve_vision_provider(provider, base_url, api_key, model)
        tab = BrowserState.active_tab()
        data, path = await _vision_scope(scope, selector, tab)
        prompt = ("Evaluate this screenshot against these criteria: " + criteria +
                  " Return ONLY JSON: {\"pass\":true|false,\"findings\":[string]}.")
        answer = await _vision_text(_b64.b64encode(data).decode(), prompt, *resolved)
        match = _re.search(r"\{.*\}", answer, _re.DOTALL)
        parsed = parse_json(match.group(0), None) if match else None
        if not isinstance(parsed, dict) or not isinstance(parsed.get("pass"), bool) or not isinstance(parsed.get("findings"), list):
            return err("vision_check returned malformed result; pass/fail is unknown")
        return ok(json.dumps({"criteria": criteria, "scope": scope, "screenshot": path,
                              "pass": parsed["pass"], "findings": parsed["findings"]}, ensure_ascii=False))
    except Exception as e:
        return err(str(e))
