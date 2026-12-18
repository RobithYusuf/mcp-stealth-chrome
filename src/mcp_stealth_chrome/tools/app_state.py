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
    """Read the state a React, Vue 2 or Vue 3 app keeps behind an element, without calling any of its code.

    Read this instead of the DOM when the DOM lags the app (a word list between two renders, a table
    drawn from a store). From the element (a snapshot ref, a CSS selector, or the whole page when both
    are left out) it walks the app's components, nearest first (or from the root down when the element
    is the app's container), and lists the large arrays, objects and long strings it finds, each with a
    path and a short preview. Pass a path as `path` to read that value in full.

    Where it reads from: React fibers (props, class state and the hook chain, and context providers'
    values), Vue 3 component instances (props, setup state, data; Pinia and Vuex when installed) and
    Vue 2 instances (props, data, Vuex). Paths look like react:2.hooks[3].words[0]: the third component
    up from the element, its fourth hook, a key, an item (vue3:0.props.rows, vue2:store.state.cart).
    Reading only: no setter, hook, render function, method or computed value is called, and a getter
    is shown as "[getter, not called]". The page's world is used for one read and nothing is left in it.

    What it cannot see, said in the result when it matters: production React keeps its fibers but
    minifies component names to short letters; Vue 3 production builds set no __vueParentComponent, so
    components are found through the mounted vnode tree, and a <script setup> component keeps its
    refs inside the render function (no setup state to read); Angular, Svelte and Preact are named when
    their markers are on the page but are not read; no framework found is said plainly and is not proof
    that the page holds no state. Page state is a snapshot of one moment: a framework that has not
    finished rendering shows the values it has.

    Args:
        ref: element ref from browser_snapshot.
        selector: CSS selector. With neither, the page body.
        path: a path from an earlier overview, read in full (up to the limits below).
        depth: how many levels of a path's value to expand (default 3, 1 to 12); deeper values are a
            short summary and the result lists where it cut.
        limit: items shown per array or object when reading a path (default 50, 1 to 10000); the result
            says how many there were.
        max_chars: the most characters of value returned for a path (default 20000, 200 to 200000).
        min_size: the overview lists arrays, objects, Maps and Sets of at least this many items
            (default 10); strings of 300 characters or more are listed too.
        reveal_values: values under secret-named keys (token, password, session, auth, cookie, ...)
            read "*** (N chars)" because tool output lands in the transcript, whatever depth they sit at;
            a credential under another name is not recognized. True shows them. "body" shows values
            under a secret-named parent and keeps those whose own key is secret-named hidden.

    allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
        the masks hide. True runs it anyway, and the result says it is unchecked.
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
