"""page_mask: the agent adds or lists page masks. It cannot remove or weaken one (docs/agents/page-masks.md)."""

import json
import os
from typing import Literal, Optional

from .. import page_masks, settings
from .._app import mcp
from ..helpers import err, ok
from ..state import BrowserState


async def _selector_error(selector: str) -> str:
    """"" when the selector parses as CSS in the open tab, or why not; "" too when no browser is open."""
    try:
        if not BrowserState.is_up():
            return ""
        from .. import refs
        valid = await refs.evaluate_isolated(
            BrowserState.active_tab(),
            "(() => { try { document.createDocumentFragment().querySelector(%s); return true; }"
            " catch (e) { return false; } })()" % json.dumps(selector))
        return "" if valid else "the selector is not valid CSS"
    except Exception:
        return ""


@mcp.tool()
async def page_mask(
    action: Literal["add", "list"] = "list",
    site: Optional[str] = None,
    selector: Optional[str] = None,
    box: Optional[list[float]] = None,
    path: Optional[str] = None,
    label: Optional[str] = None,
) -> str:
    """Hide a part of a site from yourself, or list what the person has hidden from you.

    A page mask is a part of a site (a sidebar, a balance, an ad column) that no tool shows you: on a page
    that matches it, screenshots, recordings and pixel searches draw it black, and text tools leave its text
    out as "[masked: label]". Every result on such a page says how many parts were hidden. The person writes
    masks in `mcp-stealth-chrome settings`; you may add one when they ask you to keep something out of your
    sight. A mask you add stays until the person removes it: no tool removes or changes one.

    action: "list" shows every mask, and what each matches on the open tab. "add" saves one.
    site: for add, the host: `example.com` covers its subdomains too.
    selector: CSS selector of the parts to hide (in every frame the snapshot walk reaches). Give selector or box.
    box: [x, y, width, height] in CSS pixels of the viewport, for a part with no selector (an ad in a frame).
        A box is a place in the viewport: a full-page capture has no one place for it and is refused.
    path: optional glob for the URL path (`/account/*`); the default is every path of the site.
    label: a short name for the hidden part, shown in results. Do not put the hidden text in it.

    A selector that matches nothing on a page of that site makes whole-page reads (a full screenshot, get_text
    without a selector, describe_page, snapshots, scrapes) refuse there and name the mask, since the page may have
    changed; reads narrowed to an area still work. evaluate, frame_evaluate and wait_for_function are refused on a
    masked page unless you pass allow_on_masked_page=True, and HTTP tools refuse a masked site the same way,
    because a script or a raw fetch can reach what the masks hide. Masks apply to what the browser shows; they do
    not cover console, network, storage, cookie or saved-page tools, which are listed in the person's guide.
    """
    try:
        if action == "list":
            masks = [m for m in page_masks.load()]
            lines = []
            for number, mask in enumerate(masks, 1):
                what = (f"selector {mask.selector}" if mask.selector else
                        ("box " + ", ".join(f"{v:g}" for v in mask.box)) if mask.box else
                        f"UNREADABLE: {mask.problem}")
                where = mask.site + (mask.path if mask.path != "*" else "")
                lines.append(f"{number}. {where}: {what} (label: {mask.label})")
            head = f"{len(masks)} page mask(s)." if masks else "No page masks."
            text = head + ("\n" + "\n".join(lines) if lines else "")
            tab = None
            try:
                tab = BrowserState.active_tab() if BrowserState.is_up() else None
            except Exception:
                tab = None
            if tab is not None and page_masks.matching(page_masks.url_of(tab)):
                m = await page_masks.current(tab)
                if m is not None:
                    text += "\n" + page_masks.note_for(m)
            text += "\nOnly the person removes a mask: mcp-stealth-chrome settings masks remove N."
            return ok(text)
        if action != "add":
            return err(f'page_mask: action must be "add" or "list", not {action!r}')
        if not site:
            return err("page_mask: site is required to add a mask (for example example.com)")
        if (selector is None) == (box is None):
            return err("page_mask: give exactly one of selector or box")
        entry: dict = {"site": site}
        if selector is not None:
            entry["selector"] = selector
        else:
            entry["box"] = box
        if path:
            entry["path"] = path
        if label:
            entry["label"] = label
        valid, mask = settings.parse_mask(entry)
        if not valid:
            return err("page_mask: not a valid mask: site must be a host, selector a CSS selector of at most "
                       f"{settings.MASK_SELECTOR_LENGTH} characters or box four numbers [x, y, width, height] "
                       "in CSS pixels with a positive width and height")
        if "selector" in mask:
            problem = await _selector_error(mask["selector"])
            if problem:
                return err(f"page_mask: {problem}; nothing was saved")
        number, where = settings.add_page_mask(mask)
        return ok(f"Mask {number} saved: {settings.describe_mask(mask)}. It applies from the next tool call, to "
                  f"every browser this person runs. Only the person can remove it (`mcp-stealth-chrome settings "
                  f"masks remove {number}`, or by editing {where}); no tool does. "
                  + ("The environment variable MCP_STEALTH_PAGE_MASKS is set too; both lists apply."
                     if os.environ.get(page_masks.ENV) else ""))
    except (ValueError, OSError) as exc:
        return err(f"page_mask: {exc}")
