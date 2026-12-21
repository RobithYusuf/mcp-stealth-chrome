"""app_state: the state a single-page app keeps behind an element (the engine is ../app_state.py)."""

import json
from typing import Literal, Optional, Union

from .. import app_state as _engine
from .. import server as _srv
from .._app import mcp
from ..helpers import BODY_REVEAL_NOTE, err, ok, reveal_mode
from ..refs import resolve_ref
from ..state import BrowserState


@mcp.tool()
async def app_state(
    ref: Optional[str] = None,
    selector: Optional[str] = None,
    path: Optional[str] = None,
    depth: int = 3,
    limit: int = 50,
    max_chars: int = 20000,
    min_size: int = 10,
    reveal_values: Union[bool, Literal["body"]] = False,
    allow_on_masked_page: bool = False,
) -> str:
    """Read the state a React or Vue app keeps behind an element, without calling its code. Use it when the DOM lags
    the app (a table drawn from a store). Lists large arrays, objects and strings, each with a path; pass a path
    back to read it in full.

    ref: snapshot ref. selector: CSS (neither: the page). path: from an earlier overview.
    depth: levels to expand (default 3). limit: items per array or object (default 50). max_chars: cap
    (default 20000). min_size: overview lists collections of at least this size (default 10).
    reveal_values: secret-named values read "*** (N chars)" unless True ("body": only under a secret parent).
    allow_on_masked_page: a masked page refuses this; True runs it unchecked.

    Vue 3 production builds and Angular, Svelte, Preact may show less or nothing; not found is not proof of no
    state. A snapshot of one moment.

    More: tool_help("app_state")
    """
    try:
        reveal = reveal_mode(reveal_values)
    except ValueError as exc:
        return err(f"app_state: {exc}; nothing was read")
    bad = _engine.bad_numbers(depth, limit, max_chars, min_size)
    if bad:
        return err(f"app_state: {bad}; nothing was read")
    if path is not None and not _engine._ANCHOR.match(path.strip()):
        return err(f"app_state: path {path!r} does not start like react:0, vue3:0, vue2:0, vue2:store or "
                   f"vue3:pinia; take one from the overview (call app_state without path); nothing was read")
    try:
        tab = BrowserState.active_tab()
        if ref:
            el = await resolve_ref(ref)
        else:
            el = await tab.query_selector(selector or "body")
        if el is None:
            return err(f"app_state: no element for {selector or 'body'!r}; nothing was read")
        options = {"path": path.strip() if path else "", "depth": depth, "limit": limit,
                   "max_chars": max_chars, "min_size": min_size}
        raw = await _srv._wait(el.apply(_engine.script(options)), timeout=15.0, what="app_state read")
        try:
            report = json.loads(raw) if isinstance(raw, str) else None
        except ValueError:
            report = None
        if not isinstance(report, dict):
            return err("app_state: the page did not answer with a readable result (the page may have "
                       "navigated while it ran); nothing was read. Call it again")
        where = "the element" if (ref or selector) else "the page body"
        if path:
            if "error" in report:
                extra = {k: v for k, v in report.items() if k != "error"}
                return err(f"app_state: {report['error']}" + (f" {json.dumps(extra, ensure_ascii=False)}" if extra else ""))
            report = _engine.mask_read(report, path.strip(), reveal)
        else:
            if not report.get("frameworks"):
                return ok(json.dumps({"found": False, "reason": _engine.no_framework_text(report, where),
                                      "other_frameworks_seen": report.get("other_frameworks_seen") or []},
                                     indent=2, ensure_ascii=False))
            report = _engine.mask_overview(report, reveal)
            report["found"] = True
            if report.get("large_total", 0) > len(report.get("large") or []):
                report["note_more"] = (f"{report['large_total']} large values found, "
                                       f"{len(report['large'])} listed: raise min_size or read a component's path")
            if not report.get("large"):
                report["note_empty"] = ("no array or object of at least min_size items in these components: "
                                        "lower min_size, or read a path from components[].keys")
        if reveal == "body":
            report["reveal_values"] = "body"
            report["reveal_note"] = BODY_REVEAL_NOTE
        elif reveal == "all":
            report["reveal_values"] = True
        return ok(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    except Exception as e:
        return err(f"app_state: {e}")
