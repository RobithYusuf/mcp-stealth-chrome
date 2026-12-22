"""Page masks: parts of a site the person marked as never to be read by the agent.

The person writes them (`mcp-stealth-chrome settings`, or the settings file); the agent may add one with
`page_mask` and can never remove or weaken one. This module is where they are enforced, before a result
reaches the agent. Rules and measurements are in docs/agents/page-masks.md.

Pages with no matching mask cost one stat of the settings file and a URL match. On a matching page the
masked elements are measured (every frame the snapshot walk reaches, scroll honoured) and used three ways:

- images: the rectangles are filled black in the picture itself, at the CDP layer (`patches.py` for every
  Page.captureScreenshot, `screencast_data` for screencast frames), so no tool can skip it;
- text: pieces of text found inside masked elements are replaced by `[masked: label]` in every string result
  (`after_call`), and the snapshot walk issues no ref for a masked element;
- refusals (`before_call`): scripts the filter cannot make safe, raw HTTP fetches of a masked site, and whole
  page reads on a page where a selector mask matches nothing (the page may have changed).
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import fnmatch
import html
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, NamedTuple, Optional
from urllib.parse import urlsplit

from . import settings
from .page_mask_tools import FETCH_TOOLS, HTTP_TOOLS, OPAQUE_TOOLS, READER_TOOLS, SCRIPT_TOOLS  # noqa: F401

ENV = "MCP_STEALTH_PAGE_MASKS"
BLACK = (0, 0, 0)

# Readers that are judged by the address they name (or a stored request's), not by the pages open.
URL_READERS = frozenset({"http_request_status", "http_session_cookies"})
# Tools that answer whether a text is on the page: a probe for the text of a masked part is refused.
PROBE_TOOLS = {"assert_text_present": "text", "wait_for": "text", "wait_for_change": "text",
               "search_page": "text", "assert_element_visible": "text"}


def _narrow(*names: str):
    def check(args: dict) -> bool:
        return any(args.get(n) not in (None, "", {}) for n in names)
    return check


def _region_dict(args: dict) -> bool:
    region = args.get("region")
    return isinstance(region, dict) or bool(args.get("regions")) or bool(args.get("region_selector"))


def _never(_args: dict) -> bool:
    return False


# Tools that read the whole page when they are not narrowed (name -> is this call narrowed). A narrowed read
# still works on a page where a selector mask matches nothing; a whole one is refused there.
WHOLE_PAGE_READS = {
    "screenshot": _region_dict, "screenshot_burst": _region_dict, "wait_for_pixel": _region_dict, "steer": _region_dict,
    "find_by_image": _region_dict, "click_at_image": _region_dict, "record_start": _never,
    "vision_describe": _narrow("selector"), "vision_check": _narrow("selector"), "vision_locate": _never,
    "vision_ocr": lambda a: _narrow("selector")(a) or isinstance(a.get("region"), dict),
    "inspect_image": _narrow("selector", "url"),
    "get_text": _narrow("selector", "ref"), "get_html": _narrow("selector"), "describe_page": _never,
    "scrape_page": _never, "browser_snapshot": _narrow("container_selector"), "accessibility_snapshot": _never,
    "search_page": _never, "get_links": _never, "navigate_and_snapshot": _narrow("container_selector"),
    "form_introspect": _narrow("selector", "form_selector"), "detect_content_pattern": _never,
    "extract_structured": _never, "extract_table": _never,
}

MAX_PIECES = 3000
HISTORY_SECONDS = 0.5
# After a scroll that hits its end macOS lets the page bounce: the picture is shifted (2 to 8 px measured) while the
# page's own numbers already say it is at rest. Masks that follow the page are drawn this much larger for that long.
BOUNCE_PX = 16
BOUNCE_SECONDS = 1.5
TRACKER_SECONDS = 90.0      # a screen that sends no frame for this long is not watched any more


class MaskRefused(RuntimeError):
    """A capture or read that cannot be made safe on a masked page; the text says why."""


class Mask(NamedTuple):
    site: str
    path: str
    selector: Optional[str]
    box: Optional[tuple]
    label: str
    problem: str = ""       # a mask that could not be read: it hides the whole site until fixed


@dataclass
class Loaded:
    masks: tuple = ()
    key: Any = None


_LOADED = Loaded()


def _default_label(item: dict) -> str:
    if item.get("selector"):
        return str(item["selector"])[:40]
    box = item.get("box") or []
    return "area " + ",".join(f"{v:g}" for v in box) if box else "masked area"


def _from_dict(item: dict) -> Mask:
    box = tuple(item["box"]) if item.get("box") else None
    return Mask(item["site"], item.get("path") or "*", item.get("selector"), box,
                item.get("label") or _default_label(item))


def _tolerant(raw: Any, source: str) -> list:
    """Masks from a value that may be wrong. A wrong entry is not skipped: it becomes a mask that hides its
    whole site (or every site when no site can be read), so a typo never shows what the person hid."""
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw) if raw.strip() else []
        except ValueError:
            data = None
    if not isinstance(data, (list, tuple)):
        return [Mask("*", "*", None, None, "masks", f"{source}: the page_masks value is not a list")]
    out = []
    for item in data:
        ok, mask = settings.parse_mask(item)
        if ok:
            out.append(_from_dict(mask))
            continue
        site = settings.normalize_site(item.get("site")) if isinstance(item, dict) else ""
        out.append(Mask(site or "*", "*", None, None, "masks",
                        f"{source}: a mask entry is not valid ({str(item)[:60]})"))
    return out[:settings.MASK_COUNT * 2]


def _reads_as_empty(target: Any) -> bool:
    """Whether a settings file that settings.read_file gave nothing for is really empty (no text, or an empty JSON
    object), and not a file that failed to parse or that the reader refuses (a link, someone else's file)."""
    try:
        if os.path.islink(target) or not os.path.isfile(target):
            return False
        with open(target, "r", encoding="utf-8") as handle:
            text = handle.read()
        return not text.strip() or json.loads(text) == {}
    except (OSError, ValueError):
        return False


def load() -> tuple:
    """Every mask in force: the environment's and the settings file's together (both only hide more)."""
    env = os.environ.get(ENV, "").strip()
    target = settings.path()
    try:
        info = os.stat(target)
        stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
    except OSError:
        stamp = None
    key = (env, str(target), stamp)
    if _LOADED.key == key:
        return _LOADED.masks
    masks: list = []
    if env:
        masks += _tolerant(env, "MCP_STEALTH_PAGE_MASKS")
    if stamp is not None:
        data = settings.read_file(target)
        if "page_masks" in data:
            masks += _tolerant(data["page_masks"], "the settings file")
        elif not data and not _reads_as_empty(target):    # a file that does not read: it may hold masks
            masks.append(Mask("*", "*", None, None, "masks", "the settings file cannot be read"))
    _LOADED.masks, _LOADED.key = tuple(masks), key
    return _LOADED.masks


def configured() -> bool:
    return bool(load())


def _host_path(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        if ":" in host:
            host = f"[{host}]"
        return host, parts.path or "/"
    except ValueError:
        return "", "/"


def matching(url: Any, masks: Optional[tuple] = None) -> list:
    """The masks that apply to a URL: the site matches its host or a parent domain, the path its glob."""
    masks = load() if masks is None else masks
    if not masks or not isinstance(url, str) or not url:
        return []
    host, path = _host_path(url)
    if not host:
        return []
    out = []
    for mask in masks:
        site = mask.site
        if site != "*" and host != site and not host.endswith("." + site):
            continue
        if mask.path not in ("*", "") and not fnmatch.fnmatchcase(path, mask.path):
            continue
        out.append(mask)
    return out


def url_of(tab: Any) -> str:
    target = getattr(tab, "target", None)
    return str(getattr(target, "url", "") or "")


def tab_masks(tab: Any) -> list:
    """The masks that apply to a tab: those matching its address, then those matching the address of a frame inside
    it (a masked site embedded in another page), as `refresh_frames` last found them."""
    top = matching(url_of(tab))
    st = _TABS.get(_key(tab))
    if st is not None and st.framed:
        top = top + [m for m in st.framed if m not in top]
    return top


async def refresh_frames(tab: Any) -> None:
    """Look at the addresses of the tab's frames and remember the masks that match one of them. The frame tree gives
    the frames that share the page's process; a frame in another process (a masked site is one, when another site
    embeds it) is an iframe target of the browser, tied to its page by its parent frame. Both are asked at once.
    A look that fails keeps what was known."""
    if not configured():
        return
    try:
        from nodriver import cdp
        from . import refs
        tree, targets = await asyncio.wait_for(asyncio.gather(
            tab.send(cdp.page.get_frame_tree()), tab.send(cdp.target.get_targets())), 1.5)
        frames = refs._flatten_frames(tree)
    except Exception:
        return
    st = _TABS.get(_key(tab))
    urls = [str(getattr(f, "url", "") or "") for f in frames[1:]]
    known = {str(f.id_) for f in frames}
    pages = [t for t in targets if str(getattr(getattr(t, "type_", ""), "value", getattr(t, "type_", ""))) == "page"]
    remote = [t for t in targets if str(getattr(getattr(t, "type_", ""), "value", getattr(t, "type_", ""))) == "iframe"]
    taken: set = set()
    grew = True
    while grew:                       # a remote frame is ours when its parent frame is one of ours
        grew = False
        for t in remote:
            tid = str(t.target_id)
            parent = str(getattr(t, "parent_frame_id", "") or "")
            if tid in taken or not (parent in known or (not parent and len(pages) == 1)):
                continue
            taken.add(tid)
            known.add(tid)
            urls.append(str(getattr(t, "url", "") or ""))
            grew = True
    if len(urls) == 0 and st is None:
        return
    top = matching(url_of(tab))
    found: list = []
    for url in urls:
        for mk in matching(url):
            if mk not in top and mk not in found:
                found.append(mk)
    if found or st is not None:
        state_of(tab).framed = tuple(found)


def _site_may_match(url: str) -> bool:
    """Whether a mask names this URL's site, whatever the path (a page can move to a masked path without a
    navigation, and the address the browser object holds is then old)."""
    host, _path = _host_path(url) if url else ("", "")
    if not host:
        return False
    return any(m.site == "*" or host == m.site or host.endswith("." + m.site) for m in load())


async def refresh_url(tab: Any) -> None:
    """Take the tab's address from the browser itself. `tab.target.url` follows target events, and a history change
    (pushState) did not always reach it (nodriver 0.50), which let a page move into a masked path unseen."""
    if not configured():
        return
    target = getattr(tab, "target", None)
    if target is None or not _site_may_match(str(getattr(target, "url", "") or "")):
        return
    try:
        from nodriver import cdp
        info = await asyncio.wait_for(tab.send(cdp.target.get_target_info(target.target_id)), 2.0)
        url = getattr(info, "url", None)
        if isinstance(url, str) and url:
            target.url = url
    except Exception:
        pass


# ── measuring a page ─────────────────────────────────────────────────────────────────────────

_MEASURE_JS = r"""(() => {
  const P = __PARAMS__;
  const out = {iw: innerWidth, ih: innerHeight, sx: scrollX, sy: scrollY, dpr: devicePixelRatio,
               href: location.href, hits: {}, bad: [], rects: [], pieces: [], urls: [], cut: false};
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const roots = [document];
  // A closed shadow root is handed to this world by the snapshot walk's helper (refs._hand_over_closed_roots).
  const closedMap = globalThis.__mcpClosedRoots;
  const rootOf = (n) => n.shadowRoot || (closedMap && closedMap.get(n)) || null;
  const seekShadow = (root) => {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = w.nextNode())) { const sr = rootOf(n); if (sr) { roots.push(sr); seekShadow(sr); } }
  };
  seekShadow(document);
  const masked = new Map();               // masked root element -> mask index
  if (P.all >= 0) {
    if (document.documentElement) masked.set(document.documentElement, P.all);
  } else {
    for (const s of P.sels) {
      let count = 0;
      try {
        for (const r of roots) for (const el of r.querySelectorAll(s.s)) {
          count++;
          if (!masked.has(el)) masked.set(el, s.i);
        }
      } catch (e) { out.bad.push(s.i); continue; }
      out.hits[s.i] = count;
    }
  }
  const range = document.createRange();
  const boxIndex = (node) => {
    if (!P.boxes.length) return -1;
    let r;
    try { range.selectNodeContents(node); r = range.getBoundingClientRect(); } catch (e) { return -1; }
    if (!r || (!r.width && !r.height)) return -1;
    for (const b of P.boxes) {
      if (r.left < b.x + b.w && r.right > b.x && r.top < b.y + b.h && r.bottom > b.y) return b.i;
    }
    return -1;
  };
  const boxIndexEl = (el) => {
    if (!P.boxes.length) return -1;
    const r = el.getBoundingClientRect();
    if (!r.width && !r.height) return -1;
    for (const b of P.boxes) {
      if (r.left < b.x + b.w && r.right > b.x && r.top < b.y + b.h && r.bottom > b.y) return b.i;
    }
    return -1;
  };
  const boxHolds = (el, bi) => {           // the element lies wholly inside box bi (it is not a big container)
    const r = el.getBoundingClientRect();
    for (const b of P.boxes) {
      if (b.i === bi && r.left >= b.x - 1 && r.top >= b.y - 1 && r.right <= b.x + b.w + 1 && r.bottom <= b.y + b.h + 1)
        return true;
    }
    return false;
  };
  const pieces = new Map();                // text -> mask index
  const addPiece = (t, i) => {
    t = norm(t);
    if (!t || t.length > 2000 || pieces.has(t) || pieces.size >= 600) return;
    pieces.set(t, i);
  };
  const addSplits = (el, i) => {           // the pieces of an element's text, also as its text nodes give them
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let n, whole = '';
    while ((n = w.nextNode())) {
      const p = n.parentNode;
      if (p && SKIP[p.tagName]) continue;
      whole += n.data;
    }
    addPiece(whole, i);
    addPiece(whole.replace(/\s+/g, ''), i);       // the same text with no gap, as another tool may join it
  };
  const unmasked = [];
  const urls = new Set();
  let seen = 0;
  const SKIP = {SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1};
  const URLISH = {href: 1, src: 1, action: 1, srcset: 1, formaction: 1, 'xlink:href': 1, poster: 1};
  // Attributes that carry words a person reads or a value; the rest (type, role, class, id...) are page structure,
  // and putting "text" or "button" in the net would blank those words everywhere.
  const WORDY = {title: 1, alt: 1, placeholder: 1, value: 1, label: 1, content: 1, abbr: 1, summary: 1};
  const ARIA_STRUCT = /^aria-(hidden|expanded|checked|disabled|selected|pressed|live|current|haspopup|controls|owns|labelledby|describedby|atomic|busy|modal|multiline|multiselectable|readonly|required|relevant|orientation|sort|level|posinset|setsize|rowcount|colcount|rowindex|colindex|activedescendant|errormessage|flowto|details|invalid|autocomplete)$/;
  const wordyAttr = (n) => WORDY[n] === 1 || (n.indexOf('aria-') === 0 && !ARIA_STRUCT.test(n)) || n.indexOf('data-') === 0;
  const attrs = (el, i) => {
    for (const a of el.attributes) {
      if (!wordyAttr(a.name) || URLISH[a.name]) continue;
      const v = (a.value || '').trim();
      if (v && v !== 'true' && v !== 'false') addPiece(v, i);
    }
    // What a person typed is a property, not an attribute (a password too: it is inside the mask).
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') {
      if (el.type !== 'file' && el.type !== 'checkbox' && el.type !== 'radio') addPiece(el.value, i);
      if (el.tagName === 'SELECT') for (const o of el.selectedOptions || []) addPiece(o.text, i);
    }
  };
  const mediaUrls = (el) => {
    if (urls.size > 300) return;
    for (const k of ['currentSrc', 'src', 'poster']) {
      const v = el[k];
      if (v && typeof v === 'string' && v.indexOf('data:') !== 0) urls.add(v);
    }
    try {
      const bg = getComputedStyle(el).backgroundImage || '';
      for (const mm of bg.matchAll(/url\(["']?([^"')]+)["']?\)/g)) urls.add(new URL(mm[1], location.href).href);
    } catch (e) {}
  };
  const rectOut = (el, i, own) => {
    const r = el.getBoundingClientRect();
    if (r.width < 0.5 && r.height < 0.5) return;
    if (own && r.left >= own.left - 0.5 && r.top >= own.top - 0.5 && r.right <= own.right + 0.5 &&
        r.bottom <= own.bottom + 0.5) return;
    if (out.rects.length < 600) out.rects.push([r.left, r.top, r.width, r.height, i]);
  };
  const walk = (node, mi, own) => {
    for (let c = node.firstChild; c; c = c.nextSibling) {
      if (++seen > 60000) { out.cut = true; return; }
      if (c.nodeType === 3) {
        if (mi >= 0) addPiece(c.data, mi);
        else {
          const b = boxIndex(c);
          if (b >= 0) addPiece(c.data, b); else { const t = norm(c.data); if (t) unmasked.push(t); }
        }
      } else if (c.nodeType === 1) {
        if (SKIP[c.tagName]) continue;
        let m = mi, o = own;
        if (m < 0 && masked.has(c)) {
          m = masked.get(c);
          const r = c.getBoundingClientRect();
          o = r;
          if (r.width >= 0.5 || r.height >= 0.5) out.rects.push([r.left, r.top, r.width, r.height, m]);
          addPiece(c.innerText, m);
          for (const line of String(c.innerText || '').split('\n')) addPiece(line, m);
          addSplits(c, m);
        } else if (m >= 0) {
          rectOut(c, m, o);
        }
        if (m < 0) {
          const b = boxIndexEl(c);
          if (b >= 0 && (c.children.length === 0 || boxHolds(c, b))) { attrs(c, b); addSplits(c, b); }
        } else { attrs(c, m); mediaUrls(c); }
        walk(c, m, o);
        const sr = rootOf(c);
        if (sr) walk(sr, m, o);
      }
    }
  };
  walk(document, -1, null);
  out.urls = Array.from(urls);
  const blob = unmasked.join('\n').toLowerCase();
  // A piece is left out of the net only when it is a plain word of 4 characters or more that the page also shows
  // in text no mask covers (a label such as "Balance:"). A short piece, or one with a digit, is always in it: left
  // out, it would print where the masked element is, and the place says what it is.
  const holdsWord = (t) => {
    t = t.toLowerCase();
    let at = blob.indexOf(t);
    while (at >= 0) {
      const before = at ? blob[at - 1] : ' ', after = blob[at + t.length] || ' ';
      if (!/[\w]/.test(before) && !/[\w]/.test(after)) return true;
      at = blob.indexOf(t, at + 1);
    }
    return false;
  };
  for (const [t, i] of pieces) {
    const plain = t.length >= 4 && !/\d/.test(t);
    out.pieces.push([t, i, plain && holdsWord(t) ? 1 : 0]);
  }
  return out;
})()"""


@dataclass
class Measurement:
    url: str
    masks: tuple
    at: float = field(default_factory=time.monotonic)
    iw: float = 0.0
    ih: float = 0.0
    sx: float = 0.0
    sy: float = 0.0
    dpr: float = 1.0
    rects: list = field(default_factory=list)       # (x, y, w, h, mask index) in the root viewport, CSS px
    pieces: dict = field(default_factory=dict)      # text -> label
    hits: dict = field(default_factory=dict)        # mask index -> elements matched (a box counts 1)
    unresolved: list = field(default_factory=list)  # masks that matched nothing or could not be used
    incomplete: list = field(default_factory=list)  # why part of the page could not be measured
    shared: int = 0                                 # pieces left in the text because the page shows them elsewhere
    urls: set = field(default_factory=set)          # addresses of pictures and media inside masked parts
    bounce: int = 0                                 # px the page may be shifted by, just after a scroll

    @property
    def parts(self) -> int:
        return sum(self.hits.values())

    @property
    def labels(self) -> list:
        seen: list = []
        for index, mask in enumerate(self.masks):
            if self.hits.get(index) and mask.label not in seen:
                seen.append(mask.label)
        return seen

    def box_masks(self) -> list:
        return [i for i, m in enumerate(self.masks) if m.box]

    def refusal(self) -> str:
        """Why whole-page reads are refused here, or ""."""
        if self.unresolved:
            names = ", ".join(sorted({f'"{m.label}"' for m in self.unresolved}))
            return (f"page mask {names} matched nothing on this page (or could not be read), so the page may "
                    "have changed and the part it hides cannot be told from the rest")
        if self.incomplete:
            return ("part of the page could not be measured for its page masks: "
                    + "; ".join(self.incomplete[:3]))
        return ""


def _frame_world_script(params: dict) -> str:
    return _MEASURE_JS.replace("__PARAMS__", json.dumps(params))


async def _owners(conn: Any, frame: Any, base: tuple) -> list:
    """(frame id, (x, y, w, h) in the root viewport) of the frames whose <iframe> sits in `frame`."""
    from nodriver import cdp
    from . import refs
    ctx = await refs._isolated_world(conn, frame)
    group = refs.new_object_group()
    try:
        parts = await refs.evaluate_parts(conn, refs._OWNERS_JS, group, context_id=ctx)
        nodes = await refs._backend_ids(conn, parts.get("owners"))
        found = []
        for node in nodes:
            if node is None or not node.frame_id:
                continue
            try:
                box = await conn.send(cdp.dom.get_box_model(backend_node_id=node.backend_node_id))
                q = box.content
                found.append((str(node.frame_id), (base[0] + q[0], base[1] + q[1],
                                                     abs(q[2] - q[0]), abs(q[5] - q[1]))))
            except Exception:
                found.append((str(node.frame_id), (base[0], base[1], 0.0, 0.0)))
        return found
    finally:
        await refs.release_group(conn, group)


async def _walk_frames(tab: Any, incomplete: list) -> list:
    """[(connection, frame, (dx, dy) of its viewport in the root viewport, owner box or None)], parents first."""
    from nodriver import cdp
    from . import refs
    out: list = []

    async def visit(conn: Any, base: tuple) -> None:
        tree = await asyncio.wait_for(conn.send(cdp.page.get_frame_tree()), refs._FRAME_TIMEOUT)
        frames = refs._flatten_frames(tree)
        ids = {str(f.id_) for f in frames}
        placed: dict = {}
        oopifs: list = []
        for index, frame in enumerate(frames):
            if len(out) >= refs.MAX_FRAMES:
                incomplete.append(f"more than {refs.MAX_FRAMES} frames")
                return
            box = None if index == 0 else placed.get(str(frame.id_))
            if index and box is None:
                incomplete.append(f"the position of a frame ({str(frame.url or '')[:60]}) is unknown")
                continue
            offset = base if index == 0 else (box[0], box[1])
            out.append((conn, frame, offset, box))
            try:
                for frame_id, rect in await asyncio.wait_for(_owners(conn, frame, base), refs._FRAME_TIMEOUT):
                    placed[frame_id] = rect
                    if frame_id not in ids:
                        oopifs.append((frame_id, rect))
            except Exception as exc:
                if not refs.frame_is_gone(exc):
                    incomplete.append(f"frames inside {str(frame.url or '')[:60]} could not be listed")
        for frame_id, rect in oopifs:
            try:
                child = await refs._frame_conn(tab, frame_id)
                if child is None:
                    raise LookupError("no CDP target for this frame")
                await visit(child, (rect[0], rect[1]))
            except Exception as exc:
                if not refs.frame_is_gone(exc):
                    incomplete.append(f"a frame could not be reached ({str(exc)[:60] or type(exc).__name__})")

    await visit(tab, (0.0, 0.0))
    return out


def _covers(rects: list, box: Optional[tuple]) -> int:
    """The mask index of a rectangle in `rects` that holds the whole of `box` (a frame's <iframe>), else -1.
    A frame only partly under a mask is read part by part inside the frame."""
    if not box or box[2] <= 0 or box[3] <= 0:
        return -1
    for x, y, w, h, i in rects:
        if x - 2 <= box[0] and y - 2 <= box[1] and box[0] + box[2] <= x + w + 2 and box[1] + box[3] <= y + h + 2:
            return i
    return -1


CLOSED_LIMIT = 40000        # documents larger than this are not searched for closed shadow roots
_CLOSED_SEEN: dict = {}


async def _hand_closed_roots(conn: Any, frame: Any, ctx: int, incomplete: list, quick: bool) -> None:
    """Make this frame's closed shadow roots reachable by the measuring script (as the snapshot walk does), so a mask
    holds what sits in them. A document too large to search, or a search that fails, is `incomplete`: a closed root
    inside a masked element could not be told from none. `quick` skips the search while the element count is the
    same as at the last one (a tracker looks every few milliseconds)."""
    from nodriver import cdp
    from . import refs
    group = refs.new_object_group()
    try:
        size, exc = await asyncio.wait_for(conn.send(cdp.runtime.evaluate(
            "document.getElementsByTagName('*').length", context_id=ctx, return_by_value=True)), refs._FRAME_TIMEOUT)
        count = size.value if exc is None else None
        if not isinstance(count, int):
            raise RuntimeError("the elements could not be counted")
        if count > CLOSED_LIMIT:
            incomplete.append(f"a frame of {count} elements is too large to search for closed shadow roots")
            return
        key = (refs.target_key(conn), str(frame.id_), ctx)
        if quick and _CLOSED_SEEN.get(key) == count:
            return
        await asyncio.wait_for(refs._hand_over_closed_roots(conn, ctx, frame, group, limit=CLOSED_LIMIT),
                               refs._FRAME_TIMEOUT * 2)
        if len(_CLOSED_SEEN) > 256:
            _CLOSED_SEEN.clear()
        _CLOSED_SEEN[key] = count
    except Exception as exc:
        if not refs.frame_is_gone(exc):
            incomplete.append("closed shadow roots in a frame could not be searched for "
                              f"({str(exc)[:50] or type(exc).__name__})")
    finally:
        await refs.release_group(conn, group)


async def _scroll_now(tab: Any) -> Optional[tuple]:
    from nodriver import cdp
    try:
        view = (await asyncio.wait_for(tab.send(cdp.page.get_layout_metrics()), 1.0))[4]    # cssVisualViewport
        return float(view.page_x), float(view.page_y)
    except Exception:
        return None


async def measure(tab: Any, masks: Optional[list] = None, quick: bool = False) -> Measurement:
    """Where the masked parts of the tab's page are now, and the text inside them. Never raises for a frame
    that cannot be read: that is `incomplete`, and whole-page reads are refused on it."""
    from nodriver import cdp
    from . import refs
    url = url_of(tab)
    masks = tuple(masks if masks is not None else tab_masks(tab))
    m = Measurement(url=url, masks=masks)
    sels = [{"i": i, "s": mk.selector} for i, mk in enumerate(masks) if mk.selector and not mk.problem]
    top_masks = matching(url)
    framed_idx = {i for i, mk in enumerate(masks) if mk not in top_masks}     # these apply inside matching frames only
    for i, mk in enumerate(masks):
        if mk.problem:
            m.unresolved.append(mk)
        elif mk.box and i not in framed_idx:
            m.hits[i] = 1
    box_rects = [(mk.box[0], mk.box[1], mk.box[2], mk.box[3], i) for i, mk in enumerate(masks)
                 if mk.box and not mk.problem and i not in framed_idx]
    m.rects.extend(box_rects)
    frames: list = []
    drift = (0.0, 0.0)          # how far the page scrolled between the look at the frames' places and its own
    scroll_before = await _scroll_now(tab)
    try:
        frames = await asyncio.wait_for(_walk_frames(tab, m.incomplete), 12.0)
    except Exception as exc:
        m.incomplete.append(f"the frames could not be listed ({str(exc)[:80] or type(exc).__name__})")
    if not frames:
        # The main frame alone, measured where it is: a page whose frame tree cannot be read still gets its masks.
        try:
            tree = await tab.send(cdp.page.get_frame_tree())
            frames = [(tab, tree.frame, (0.0, 0.0), None)]
        except Exception as exc:
            m.incomplete.append(f"the page could not be read ({str(exc)[:80] or type(exc).__name__})")
    sel_hits = {i: 0 for i in (s["i"] for s in sels)}
    bad: set = set()
    shared = 0
    known_rects = list(box_rects)
    active: dict = {}          # frame id -> the framed masks in force there (its own address, or an ancestor's)
    for position, (conn, frame, offset, owner_box) in enumerate(frames):
        covered = _covers(known_rects, owner_box) if position else -1
        in_force: set = set()
        if position and framed_idx:
            in_force = set(active.get(str(getattr(frame, "parent_id", None)), ()))
            frame_url = str(getattr(frame, "url", "") or "")
            in_force |= {i for i in framed_idx if matching(frame_url, (masks[i],))}
        active[str(getattr(frame, "id_", ""))] = in_force
        here_boxes = [(offset[0] + masks[i].box[0], offset[1] + masks[i].box[1], masks[i].box[2], masks[i].box[3], i)
                      for i in sorted(in_force) if masks[i].box and not masks[i].problem]
        params = {
            "sels": [] if covered >= 0 else [s for s in sels if s["i"] not in framed_idx or s["i"] in in_force],
            "all": covered,
            "boxes": ([{"i": i, "x": x - offset[0], "y": y - offset[1], "w": w, "h": h}
                       for (x, y, w, h, i) in box_rects + here_boxes] if covered < 0 else []),
        }
        here_boxes = [_spread(rect, drift) for rect in here_boxes]
        for rect in here_boxes:
            m.rects.append(rect)
            known_rects.append(rect)
            m.hits[rect[4]] = 1
        try:
            ctx = await refs._isolated_world(conn, frame)
            await _hand_closed_roots(conn, frame, ctx, m.incomplete, quick)
            remote, exc = await asyncio.wait_for(conn.send(cdp.runtime.evaluate(
                _frame_world_script(params), context_id=ctx, return_by_value=True)), refs._FRAME_TIMEOUT)
            if exc is not None:
                raise RuntimeError(getattr(exc, "text", "script threw"))
            data = remote.value
            if not isinstance(data, dict):
                raise RuntimeError("the measuring script returned nothing")
        except Exception as exc:
            if refs.frame_is_gone(exc):
                continue
            m.incomplete.append(f"a frame ({str(getattr(frame, 'url', '') or '')[:60]}) could not be read: "
                                f"{str(exc)[:60] or type(exc).__name__}")
            continue
        if position == 0:
            m.iw, m.ih = float(data.get("iw") or 0), float(data.get("ih") or 0)
            m.sx, m.sy = float(data.get("sx") or 0), float(data.get("sy") or 0)
            m.dpr = float(data.get("dpr") or 1)
            if scroll_before is not None:
                drift = (scroll_before[0] - m.sx, scroll_before[1] - m.sy)
            m.bounce = _note_scroll(state_of(tab), m.sx, m.sy)
        if covered >= 0:
            m.hits[covered] = m.hits.get(covered, 0) + 1
            known_rects.append(_spread((offset[0], offset[1], owner_box[2], owner_box[3], covered), drift))
        for key, count in (data.get("hits") or {}).items():
            sel_hits[int(key)] = sel_hits.get(int(key), 0) + int(count)
        bad.update(int(i) for i in data.get("bad") or [])
        if data.get("cut"):
            m.incomplete.append("a page with more than 60000 nodes was only read in part")
        for x, y, w, h, i in data.get("rects") or []:
            rect = (x + offset[0], y + offset[1], w, h, int(i))
            if position:
                rect = _spread(rect, drift)
            m.rects.append(rect)
            known_rects.append(rect)
        m.urls.update(str(u) for u in data.get("urls") or [])
        for text, i, dupe in data.get("pieces") or []:
            label = masks[int(i)].label if 0 <= int(i) < len(masks) else "masked area"
            if dupe:
                shared += 1
            elif len(m.pieces) < settings.MASK_COUNT * 20:
                m.pieces[text] = label
    m.shared = shared
    for i, count in sel_hits.items():
        if count:
            m.hits[i] = m.hits.get(i, 0) + count
    for i in sel_hits:
        if i in bad or not sel_hits[i]:
            if masks[i] not in m.unresolved:
                m.unresolved.append(masks[i])
    return m


# ── per tab state ────────────────────────────────────────────────────────────────────────────

class TabState:
    def __init__(self) -> None:
        self.url = ""
        self.masks: tuple = ()
        self.pieces: dict = {}
        self.urls: set = set()
        self.history: list = []      # Measurement, newest last, for a moving element between two looks
        self.last: Optional[Measurement] = None
        self.framed: tuple = ()      # masks that match a frame inside the page, not the page itself
        self.tracker: Optional[asyncio.Task] = None
        self.wanted = 0.0
        self.scroll: Optional[tuple] = None
        self.scrolled_at = -BOUNCE_SECONDS


_TABS: dict = {}


def _spread(rect: tuple, drift: tuple) -> tuple:
    """The rectangle stretched over the way it may have moved."""
    x, y, w, h, i = rect
    return (min(x, x + drift[0]), min(y, y + drift[1]), w + abs(drift[0]), h + abs(drift[1]), i)


def _note_scroll(st: TabState, sx: float, sy: float) -> int:
    """Remember where the page is scrolled to; the px a mask needs around it because it was elsewhere just before."""
    now = time.monotonic()
    if st.scroll is not None and (abs(st.scroll[0] - sx) > 0.5 or abs(st.scroll[1] - sy) > 0.5):
        st.scrolled_at = now
    st.scroll = (sx, sy)
    return BOUNCE_PX if now - st.scrolled_at < BOUNCE_SECONDS else 0


def note_wheel(tab: Any) -> None:
    """A wheel event goes out. At the end of the page it moves nothing, but the page still bounces."""
    if configured():
        state_of(tab).scrolled_at = time.monotonic()


def _key(tab: Any) -> str:
    target = getattr(tab, "target", None)
    return str(getattr(target, "target_id", None) or id(tab))


def state_of(tab: Any) -> TabState:
    st = _TABS.get(_key(tab))
    if st is None:
        st = _TABS[_key(tab)] = TabState()
    return st


def forget(keys: Any) -> None:
    for key in keys:
        st = _TABS.pop(str(key), None)
        if st is not None and st.tracker is not None:
            st.tracker.cancel()


def _record(tab: Any, m: Measurement) -> None:
    st = state_of(tab)
    host_path = _host_path(m.url)
    if st.url != "|".join(host_path) or st.masks != m.masks:
        # Another page, or the person changed the masks: what was found under the old ones is not carried over.
        st.url, st.masks = "|".join(host_path), m.masks
        st.pieces, st.urls, st.history = {}, set(), []
    for text, label in m.pieces.items():
        if len(st.pieces) < MAX_PIECES:
            st.pieces[text] = label
    st.urls |= m.urls
    st.last = m
    st.history.append(m)
    cutoff = time.monotonic() - HISTORY_SECONDS
    st.history = [h for h in st.history if h.at >= cutoff][-40:]


async def current(tab: Any, max_age: float = 0.0) -> Optional[Measurement]:
    """The measurement of the tab's page, or None when no mask applies to its URL. A measurement newer than
    `max_age` seconds is reused."""
    masks = tab_masks(tab)
    if not masks:
        return None
    st = state_of(tab)
    last = st.last
    if max_age > 0 and last is not None and time.monotonic() - last.at <= max_age and last.url == url_of(tab):
        return last
    m = await measure(tab, masks)
    _record(tab, m)
    return m


# ── pictures ─────────────────────────────────────────────────────────────────────────────────

def _decode(data: bytes):
    import cv2
    import numpy as np
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)


def fill_black(image: Any, rects: list) -> int:
    """Fill pixel rectangles (x, y, w, h) black in place; the number that touched the picture."""
    height, width = image.shape[:2]
    channels = 1 if image.ndim == 2 else image.shape[2]
    color = 0 if channels == 1 else (0, 0, 0, 255) if channels == 4 else (0, 0, 0)
    touched = 0
    for x, y, w, h in rects:
        x0, y0 = max(0, int(x) - 1), max(0, int(y) - 1)
        x1, y1 = min(width, int(x + w) + 2), min(height, int(y + h) + 2)
        if x1 > x0 and y1 > y0:
            image[y0:y1, x0:x1] = color
            touched += 1
    return touched


def _encode(image: Any, fmt: str, quality: Optional[int]) -> bytes:
    import cv2
    fmt = (fmt or "png").lower()
    if fmt in ("jpeg", "jpg"):
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, int(quality or 90)])
    elif fmt == "webp":
        ok, buf = cv2.imencode(".webp", image, [cv2.IMWRITE_WEBP_QUALITY, int(quality or 90)])
    else:
        ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise MaskRefused("the picture could not be re-encoded after its page masks were drawn")
    return buf.tobytes()


def _union(measurements: list) -> list:
    rects: list = []
    for m in measurements:
        rects.extend(m.rects)
    return rects


def pixel_rects(measurements: list, size: tuple, clip: Optional[dict]) -> list:
    """The masked rectangles as pixels of a picture `size` = (width, height): of the viewport when `clip` is
    None, else of that clip of the page (CSS px, page coordinates)."""
    width, height = size
    first = measurements[0]
    out = []

    def around(m: Measurement) -> list:      # a box is a place in the viewport: it does not move with the page
        return [(x - m.bounce, y - m.bounce, w + 2 * m.bounce, h + 2 * m.bounce) if m.bounce and m.masks[i].selector
                else (x, y, w, h) for (x, y, w, h, i) in m.rects]
    if clip is None:
        fx, fy = width / (first.iw or width), height / (first.ih or height)
        for m in measurements:
            out += [(x * fx, y * fy, w * fx, h * fy) for (x, y, w, h) in around(m)]
        return out
    cx, cy = float(clip["x"]), float(clip["y"])
    cw, ch = float(clip["width"]), float(clip["height"])
    fx, fy = width / (cw or width), height / (ch or height)
    for m in measurements:
        out += [((x + m.sx - cx) * fx, (y + m.sy - cy) * fy, w * fx, h * fy) for (x, y, w, h) in around(m)]
    return out


def _clip_of(params: dict) -> Optional[dict]:
    clip = params.get("clip")
    if clip is None:
        return None
    get = clip.get if isinstance(clip, dict) else lambda k: getattr(clip, k, None)
    try:
        return {"x": float(get("x")), "y": float(get("y")), "width": float(get("width")),
                "height": float(get("height"))}
    except (TypeError, ValueError):
        return None


def mask_picture(data: bytes, fmt: str, quality: Optional[int], measurements: list, clip: Optional[dict],
                 beyond: bool = False) -> bytes:
    """The picture with every masked rectangle black. Raises MaskRefused when a box mask (a place in the
    viewport) meets a capture larger than the viewport. `beyond`: captureBeyondViewport with no clip, which
    saves the whole page from its top left corner at the device pixel ratio."""
    image = _decode(data)
    if image is None:
        raise MaskRefused("the picture could not be read to draw its page masks on it")
    height, width = image.shape[:2]
    if clip is None and beyond:
        dpr = measurements[0].dpr or 1.0
        clip = {"x": 0.0, "y": 0.0, "width": width / dpr, "height": height / dpr}
    if clip is not None and any(m.box_masks() for m in measurements):
        first = measurements[0]
        if (clip["x"] < first.sx - 1 or clip["y"] < first.sy - 1
                or clip["x"] + clip["width"] > first.sx + first.iw + 1
                or clip["y"] + clip["height"] > first.sy + first.ih + 1):
            raise MaskRefused("a page mask is a box in the viewport, and this capture is larger than the viewport, "
                              "so there is no one place for the box; capture the viewport or part of it")
    rects = pixel_rects(measurements, (width, height), clip)
    # A part that moved while the picture was taken is somewhere in the range it moved over: where every look put
    # each rectangle (the two around the capture and the tracker's recent ones) is held by one box, and a little more.
    looks = [m for m in measurements if len(m.rects) == len(measurements[-1].rects)]
    if len(looks) > 1:
        spans = [pixel_rects([m], (width, height), clip) for m in looks]
        for index in range(len(spans[0])):
            column = [row[index] for row in spans]
            left = min(x for x, _y, _w, _h in column)
            top = min(y for _x, y, _w, _h in column)
            right = max(x + w for x, _y, w, _h in column)
            bottom = max(y + h for _x, y, _w, h in column)
            travel = max((right - left) - column[0][2], (bottom - top) - column[0][3])
            if travel > 0.5:
                # The picture is made some time after a look, and a part that moves goes on moving: it may be as far
                # again beyond the range seen as the range is long (a part found 20 px past it was measured).
                pad = 8 + travel
                rects.append((left - pad, top - pad, right - left + 2 * pad, bottom - top + 2 * pad))
    fill_black(image, [(x - 3, y - 3, w + 6, h + 6) for (x, y, w, h) in rects])
    return _encode(image, fmt, quality)


async def after_capture(conn: Any, params: dict, result: Any, early: "asyncio.Future") -> Any:
    """Called by the patched Connection.send with a finished Page.captureScreenshot: `result` is the base64
    picture. Returns it with the masks drawn on. `early` measured the page while the capture ran."""
    import base64
    before = None
    with contextlib.suppress(Exception):
        before = await early
    if before is None:
        return result
    after = await measure(conn, list(before.masks))
    recent = [h for h in state_of(conn).history if time.monotonic() - h.at <= 0.4 and h.url == before.url]
    _record(conn, after)
    fmt = str(getattr(params.get("format_"), "value", params.get("format_")) or "png")
    clip = _clip_of(params)
    raw = base64.b64decode(result if isinstance(result, str) else result[0])
    drawn = mask_picture(raw, fmt, params.get("quality"), recent + [before, after], clip,
                         beyond=bool(params.get("capture_beyond_viewport")))
    return base64.b64encode(drawn).decode("ascii")


def capture_start(conn: Any) -> Optional["asyncio.Future"]:
    """Before a Page.captureScreenshot: a task that measures the page's masks while it runs, or None when no
    mask applies to this tab. Only a page tab is handled; a frame target's capture is left alone."""
    if not configured():
        return None
    target = getattr(conn, "target", None)
    kind = str(getattr(getattr(target, "type_", None), "value", getattr(target, "type_", "page")) or "page")
    if kind not in ("page", "tab"):
        return None
    masks = tab_masks(conn)
    if not masks:
        return None
    return asyncio.ensure_future(measure(conn, masks))


# ── a screencast: frames arrive as events, so the last looks are used ─────────────────────────

def screencast_data(tab: Any, data: str, meta: Any = None) -> str:
    """The base64 JPEG of a screencast frame with the masks drawn on, using what the tracker last measured.
    A frame with no recent look is drawn wholly black: nothing is shown that was not checked."""
    out = screencast_frame(tab, data, meta, strict=False)
    return data if out is None else out


STRICT_SPAN = 0.12          # the looks a stream frame rests on must cover this long, all agreeing
STRICT_WAIT = 0.35          # how long a stream frame waits for a look taken after it arrived
STRICT_PAD = 4              # px drawn around each masked part in a stream frame
STRICT_LOOK_AGE = 0.4       # a stream frame needs a look this recent, and the one before it the same


def _same_places(older: "Measurement", newer: "Measurement") -> bool:
    """Whether every masked rectangle is where it was, in the viewport (a fixed part) or on the page (a part that
    scrolls with it): nothing moved between the two looks except by scrolling."""
    if len(older.rects) != len(newer.rects):
        return False
    for (x0, y0, w0, h0, _i0), (x1, y1, w1, h1, _i1) in zip(older.rects, newer.rects):
        if abs(w0 - w1) > 0.5 or abs(h0 - h1) > 0.5:
            return False
        in_view = abs(x0 - x1) <= 0.5 and abs(y0 - y1) <= 0.5
        on_page = abs((x0 + older.sx) - (x1 + newer.sx)) <= 0.5 and abs((y0 + older.sy) - (y1 + newer.sy)) <= 0.5
        if not (in_view or on_page):
            return False
    return True


def screencast_frame(tab: Any, data: str, meta: Any = None, strict: bool = False,
                     after: float = 0.0) -> Optional[str]:
    """A screencast frame with the masks drawn on, or None for a frame that a stream (`strict`) must not use.

    Not strict (a recording, which keeps its own timeline): masks are placed from the recent looks, carried on by
    their motion, and a frame with no look is black. Strict (wait_for_pixel, screenshot_burst, find_by_image): a frame
    is drawn only when its masks can be placed with certainty, that is when the last two looks are recent, complete
    and agree on where each masked part is (a part that moves with the scroll is placed by the frame's own scroll
    offset). Otherwise None, and the caller drops the frame and counts it."""
    if not configured():
        return data
    masks = tab_masks(tab)
    st = state_of(tab)
    st.wanted = time.monotonic()
    _ensure_tracker(tab, st)         # also keeps watching the address and the frames of a page no mask applies to
    if not masks:
        return data
    import base64
    now = time.monotonic()
    history = [h for h in st.history if now - h.at <= HISTORY_SECONDS]
    if strict:
        # A part that sits still gives the same place in every look over a stretch of time; one that moves (or just
        # started) does not. Two equal looks are not enough: a page paints only when a frame is made, so a part
        # that moves can read the same twice.
        if (len(history) < 3 or now - history[-1].at > STRICT_LOOK_AGE or history[-1].at < after
                or history[-1].at - history[0].at < STRICT_SPAN
                or not all(_same_places(history[0], h) for h in history[1:])
                or any(h.incomplete for h in history)):
            return None
        scrolled = any(abs(h.sy - history[0].sy) > 0.5 or abs(h.sx - history[0].sx) > 0.5 for h in history)
        if scrolled and getattr(meta, "scroll_offset_y", None) is None:
            return None              # the frame cannot say where the page was scrolled to
        recent = _with_scroll(history[-2:], meta)
        pad = STRICT_PAD
    else:
        recent = _with_scroll(_with_motion(history, now), meta)
        pad = 0
    fx, fy = getattr(meta, "scroll_offset_x", None), getattr(meta, "scroll_offset_y", None)
    if fx is not None and fy is not None:
        pad = max(pad, _note_scroll(st, float(fx), float(fy)))
    raw = base64.b64decode(data)
    image = _decode(raw)
    if image is None:
        return None if strict else data
    height, width = image.shape[:2]
    if not recent or recent[-1].incomplete or recent[-1].unresolved and not recent[-1].rects:
        if strict:
            return None
        image[:] = 0
    else:
        fill_black(image, [(x - pad, y - pad, w + 2 * pad, h + 2 * pad)
                           for (x, y, w, h) in pixel_rects(recent, (width, height), None)])
    return base64.b64encode(_encode(image, "jpeg", 85)).decode("ascii")


def strict_needs_wait(tab: Any) -> bool:
    """Whether a stream frame of this tab has to wait for a look taken after it arrived."""
    return configured() and bool(tab_masks(tab))


async def strict_frame(tab: Any, data: str, meta: Any, arrived: float) -> Optional[str]:
    """A stream frame with the masks drawn, placed only when a look taken after the frame arrived agrees with the
    ones before it: the frame was made before it arrived, so a part that moved on its own is caught by the later
    look. None when no such look comes in time or the looks disagree."""
    deadline = arrived + STRICT_WAIT
    st = state_of(tab)
    while time.monotonic() < deadline:
        if st.history and st.history[-1].at > arrived:
            break
        st.wanted = time.monotonic()
        await asyncio.sleep(0.02)
    return screencast_frame(tab, data, meta, strict=True, after=arrived)


def _with_scroll(recent: list, meta: Any) -> list:
    """A frame carries the scroll offset the compositor had when it was drawn; the page's own script sees it only
    after a commit, so during a scrolling animation every look is of an offset the frame has already left. Each look
    is repeated as the frame shows it (kept both ways, since a fixed element does not move with the scroll)."""
    try:
        fx, fy = float(meta.scroll_offset_x), float(meta.scroll_offset_y)
    except (AttributeError, TypeError, ValueError):
        return recent
    out = list(recent)
    for m in recent:
        dx, dy = m.sx - fx, m.sy - fy
        if abs(dx) < 0.5 and abs(dy) < 0.5:
            continue
        moved = Measurement(url=m.url, masks=m.masks, at=m.at, iw=m.iw, ih=m.ih, sx=m.sx, sy=m.sy, dpr=m.dpr)
        moved.rects = [(x + dx, y + dy, w, h, i) for (x, y, w, h, i) in m.rects if m.masks[i].selector]
        out.append(moved)
    return out


def _with_motion(recent: list, now: float) -> list:
    """The recent measurements plus one that looks ahead: a frame is shown at `now`, the last look is older, and
    a part that is moving (a scroll, an animation) has gone on since. Each rectangle is carried on by the way it
    moved between the last two looks; when the two do not line up, every rectangle is grown by a margin."""
    if not recent:
        return recent
    last = recent[-1]
    ahead = Measurement(url=last.url, masks=last.masks, iw=last.iw, ih=last.ih, sx=last.sx, sy=last.sy, dpr=last.dpr)
    lag = max(0.0, now - last.at) + 0.06
    prev = recent[-2] if len(recent) > 1 else None
    for index, (x, y, w, h, i) in enumerate(last.rects):
        if prev is not None and len(prev.rects) == len(last.rects) and last.at > prev.at:
            px, py = prev.rects[index][0], prev.rects[index][1]
            k = lag / (last.at - prev.at)
            nx, ny = x + (x - px) * k, y + (y - py) * k
            ahead.rects.append((min(x, nx), min(y, ny), w + abs(nx - x), h + abs(ny - y), i))
        else:
            ahead.rects.append((x - 40, y - 40, w + 80, h + 80, i))
    return recent + [ahead]


async def prime(tab: Any) -> None:
    """Before a screencast starts: measure the page once and keep the tracker going, so the first frame is drawn
    on and not blacked out."""
    if not configured() or not tab_masks(tab):
        return
    st = state_of(tab)
    st.wanted = time.monotonic()
    with contextlib.suppress(Exception):
        await current(tab)
    _ensure_tracker(tab, st)


def _ensure_tracker(tab: Any, st: TabState) -> None:
    if st.tracker is not None and not st.tracker.done():
        return

    async def run() -> None:
        while time.monotonic() - st.wanted < TRACKER_SECONDS:
            try:
                await refresh_url(tab)
                await refresh_frames(tab)
                masks = tab_masks(tab)
                if not masks:
                    await asyncio.sleep(0.1)       # watching: the page may move to a masked address or frame
                    continue
                note_visit()
                _record(tab, await measure(tab, masks, quick=True))
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.005 if time.monotonic() - st.wanted < 1.0 else 0.1)

    with contextlib.suppress(RuntimeError):
        st.tracker = asyncio.ensure_future(run())


# ── text ────────────────────────────────────────────────────────────────────────────────────

_SEP = r"(?:\s|\\n|\\t|\\r|&nbsp;|\xa0)+"
# A short piece must stand alone: not inside a longer word or number, a path or an assignment. A full stop, comma or
# colon ends it unless a digit follows (then the number goes on): "42." and "42," are 42, "42.5" is not.
# In a JSON reply a new line is a backslash and an "n", which is no letter of the word after it: a piece of 4 to 7
# letters at the start of a line got through the net there.
_LINE_START = r"(?<=\\[nrt])"
_EDGE_BEFORE = r"(?:" + _LINE_START + r"|(?<![\w#/=-])(?<!\d[.,:]))"
_EDGE_AFTER = r"(?![\w/=-])(?![.,:]\d)"
_NET_CACHE: dict = {}


def _variants(piece: str) -> list:
    out = [piece]
    for variant in (html.escape(piece, quote=True), html.escape(piece, quote=False),
                    json.dumps(piece)[1:-1]):
        if variant not in out:
            out.append(variant)
    return out


def _net(pieces: dict) -> tuple:
    """(compiled regex, group index -> label) for a set of masked pieces; cached by the set."""
    key = hash(frozenset(pieces.items()))
    hit = _NET_CACHE.get(key)
    if hit is not None:
        return hit
    parts, labels = [], []
    for piece in sorted(pieces, key=len, reverse=True):
        for variant in _variants(piece):
            tokens = variant.split()
            if not tokens:
                continue
            body = _SEP.join(re.escape(t) for t in tokens)
            if len(piece) < 4:
                body = _EDGE_BEFORE + body + _EDGE_AFTER
            elif len(piece) < 8:
                body = r"(?:" + _LINE_START + r"|(?<!\w))" + body + r"(?!\w)"
            parts.append(f"(?P<g{len(labels)}>{body})")
            labels.append(pieces[piece])
    compiled = re.compile("|".join(parts), re.IGNORECASE) if parts else None
    if len(_NET_CACHE) > 20:
        _NET_CACHE.clear()
    _NET_CACHE[key] = (compiled, labels)
    return _NET_CACHE[key]


def redact(text: str, pieces: dict) -> tuple:
    """(text with every masked piece replaced by [masked: label], how many replacements)."""
    if not pieces or not text:
        return text, 0
    compiled, labels = _net(pieces)
    if compiled is None:
        return text, 0
    count = 0

    def swap(match: "re.Match") -> str:
        nonlocal count
        count += 1
        return f"[masked: {labels[int(match.lastgroup[1:])]}]"
    text = compiled.sub(swap, text)
    text, cut = _redact_cut(text, pieces)
    return text, count + cut


# Where a tool's shortened text can begin or end: a quote, a line, or an ellipsis.
_CUT_ENDS = ('"', "\n", "\\n", "\u2026", "...", "\\u2026", "\\u22ef")
_CUT_MIN = 12       # a piece's shorter start or end is left alone, unless it holds a digit
_CUT_HEAD = 4


def _cut_length(text: str, at: int, piece: str) -> int:
    """How many characters of `text` from `at` are the start of `piece`, any run of spaces counting as one."""
    i, j = at, 0
    while i < len(text) and j < len(piece):
        if piece[j].isspace():
            if not text[i].isspace():
                break
            while i < len(text) and text[i].isspace():
                i += 1
            while j < len(piece) and piece[j].isspace():
                j += 1
            continue
        if text[i] != piece[j]:
            break
        i, j = i + 1, j + 1
    return i - at


def _redact_cut(text: str, pieces: dict) -> tuple:
    """Replace the start or the end of a masked piece where a tool shortened the text ("Balance of acc...")."""
    count = 0
    for backwards in (False, True):
        def turn(s: str) -> str:
            return s[::-1] if backwards else s

        heads: dict[str, list] = {}
        for piece, label in pieces.items():
            low = turn(" ".join(piece.split()).lower())
            if len(low) > _CUT_HEAD:
                heads.setdefault(low[:_CUT_HEAD], []).append((low, label))
        if not heads:
            return text, count
        body, ends = turn(text), tuple(turn(e) for e in _CUT_ENDS)
        lower = body.lower()
        if len(lower) != len(body):     # a letter whose lower case is longer: positions would not match
            continue
        out, done = [], 0
        for match in re.finditer("|".join(re.escape(h) for h in heads), lower):
            at = match.start()
            inside_a_word = (at and lower[at].isalnum() and lower[at - 1].isalnum()
                             and lower[max(0, at - 2):at] not in ("\\n", "\\r", "\\t"))
            if at < done or inside_a_word:
                continue
            for low, label in heads[match.group()]:
                size = _cut_length(lower, at, low)
                end = at + size
                if (size >= _CUT_MIN or any(c.isdigit() for c in lower[at:end])) and (
                        end == len(lower) or lower.startswith(ends, end)):
                    out += [body[done:at], turn(f"[masked: {label}]")]
                    done, count = end, count + 1
                    break
        text = turn("".join(out) + body[done:])
    return text, count


def redact_text(tab: Any, text: str) -> str:
    """Page text with the masked parts replaced, for a tool that then cuts it. The gate has measured the page."""
    return redact(text, state_of(tab).pieces)[0] if configured() and tab_masks(tab) else text


def probe_hits(text: Any, pieces: dict) -> str:
    """The label of a masked piece that a probe text would find (a piece holds it, or it holds a piece)."""
    needle = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    if not needle:
        return ""
    if len(needle) < 4:
        # A short probe is an oracle for a short masked piece (a digit, a currency sign): refused when it is one of
        # the words of a piece.
        for piece, label in pieces.items():
            if needle in re.split(r"[\s,;:()\[\]{}\"']+", piece.lower()):
                return label
        return ""
    for piece, label in pieces.items():
        low = piece.lower()
        if needle in low or (len(low) >= 4 and low in needle):
            return label
    return ""


def note_for(m: Measurement, redacted: int = 0) -> str:
    labels = m.labels
    where = f" ({', '.join(labels[:5])}{', ...' if len(labels) > 5 else ''})" if labels else ""
    line = f"[page masks] {m.parts} parts hidden at the person's request{where}."
    if m.unresolved:
        line += (" Not found on this page: "
                 + ", ".join(sorted({f'"{u.label}"' for u in m.unresolved}))
                 + "; whole-page reads are refused until it is found or the person changes the mask.")
    if m.incomplete:
        line += " Not measured: " + "; ".join(m.incomplete[:2]) + "."
    if redacted:
        line += f" {redacted} piece(s) of masked text were replaced in this result."
    return line


# ── the gate and the net, called around every tool ───────────────────────────────────────────

def _call_tab(args: dict) -> Any:
    from .state import BrowserState
    index = args.get("tab") if isinstance(args, dict) else None
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(BrowserState.tabs):
        return BrowserState.tabs[index]
    return BrowserState.active_tab()


def _urls_of(args: dict) -> list:
    return [args[k] for k in ("url", "target_url") if isinstance(args.get(k), str)]


def _quiet_tab(args: dict) -> Optional[Any]:
    from .state import BrowserState
    try:
        if not BrowserState.is_up():
            return None
        return _call_tab(args)
    except Exception:
        return None


_ALLOW: contextvars.ContextVar = contextvars.ContextVar("page_mask_allow", default=False)
_LEFT_OUT: contextvars.ContextVar = contextvars.ContextVar("page_mask_left_out", default=None)
_VISITED: set = set()           # (session, browser) pairs that showed a masked page


def _session_id() -> Any:
    from .state import BrowserState
    try:
        return (BrowserState.session_key(), id(BrowserState.browser))
    except Exception:
        return None


def note_visit() -> None:
    sid = _session_id()
    if sid is not None:
        _VISITED.add(sid)


def fetch_blocked(url: Any) -> bool:
    """For code that fetches an address inside the server: True when the address is on a site with page masks and the
    call did not pass allow_on_masked_page. The host is remembered, and the reply says it was left out."""
    if not configured() or _ALLOW.get() or not isinstance(url, str) or not matching(url):
        return False
    left = _LEFT_OUT.get()
    if left is None:
        left = []
        _LEFT_OUT.set(left)
    host = _host_path(url)[0]
    if host not in left:
        left.append(host)
    return True


def leave_out(results: list) -> list:
    """The search results whose address is not on a site with page masks (the others are counted, and named in the
    reply)."""
    if not configured():
        return results
    return [r for r in results if not (isinstance(r, dict) and fetch_blocked(str(r.get("url") or "")))]


def _fetch_target(name: str, args: dict) -> str:
    """The one address a single-address fetch tool reads, from its arguments."""
    if name == "youtube_read":
        video = str(args.get("video") or "").strip()
        return video if "://" in video else f"https://www.youtube.com/watch?v={video}"
    if name == "github_read":
        repo = str(args.get("repo") or "").strip()
        return repo if "://" in repo else f"https://api.github.com/repos/{repo}"
    return ""


def _stored_urls(name: str, args: dict) -> list:
    """The addresses of the stored HTTP requests a call reads (http_request_status, http_request_retry)."""
    try:
        from .tools import network_http
        wanted = args.get("request_id")
        records = ([network_http._tracked_for_caller(str(wanted))] if wanted
                   else list(network_http._own_tracked()))
        return [str((rec.spec or {}).get("url") or "") for rec in records if rec is not None]
    except Exception:
        return []


def _fetch_refusal(name: str, url: str, hit: list) -> str:
    labels = ", ".join(sorted({m.label for m in hit})[:4])
    return (f"Error: {name} is refused: {settings.normalize_site(url) or url} has page masks "
            f"({labels}), and masks apply only to the browser view. A raw HTTP fetch returns what the "
            "server sends, hidden parts included. Pass allow_on_masked_page=True to fetch it anyway "
            "(the masks will not be applied to that answer), or read the page with the browser tools.")


def _session_labels() -> list:
    """Labels of the masks of every open tab, and a line for a masked page this session showed earlier."""
    from .state import BrowserState
    labels: list = []
    try:
        tabs = list(BrowserState.tabs) if BrowserState.browser is not None else []
    except Exception:
        tabs = []
    for tab in tabs:
        for mask in tab_masks(tab):
            if mask.label not in labels:
                labels.append(mask.label)
    if not labels and _session_id() in _VISITED:
        labels.append("a page opened earlier in this session")
    return labels


async def _reader_refusal(name: str, args: dict, allow: bool) -> Optional[str]:
    """A refusal for a reader of captured or stored data (READER_TOOLS) once a masked site is, or was, open."""
    from .state import BrowserState
    if name in URL_READERS:
        urls = ([str(args.get("url") or "")] if name == "http_session_cookies" else _stored_urls(name, args))
        hit = [m for u in urls for m in matching(u)]
        if hit and not allow:
            return _fetch_refusal(name, next(u for u in urls if matching(u)), hit)
        return None
    try:
        tabs = list(BrowserState.tabs) if BrowserState.browser is not None else []
    except Exception:
        tabs = []
    for tab in tabs:
        await refresh_url(tab)
        await refresh_frames(tab)
    labels = _session_labels()
    if labels and not allow:
        return (f"Error: {name} is refused: this browser has a page with page masks ({', '.join(labels[:4])}) open or "
                "shown earlier in this session, and what it returns (console, traffic, cookies, storage, traces) "
                "cannot be traced to the masked parts, so it may hold what they hide. Pass allow_on_masked_page=True "
                "to read it anyway; the answer may then hold masked content. Nothing was read.")
    return None


async def before_call(name: str, args: dict) -> Optional[str]:
    """A refusal text for a call that cannot be made safe on a masked page, or None to let it run."""
    if not configured():
        return None
    args = args if isinstance(args, dict) else {}
    allow = args.get("allow_on_masked_page") is True
    _ALLOW.set(allow)
    _LEFT_OUT.set([])
    if name not in HTTP_TOOLS:
        fresh = _quiet_tab(args)
        if fresh is not None:
            await refresh_url(fresh)
            await refresh_frames(fresh)
            if tab_masks(fresh):
                note_visit()
    if name in READER_TOOLS:
        return await _reader_refusal(name, args, allow)
    if name in FETCH_TOOLS:
        target = _fetch_target(name, args)
        hit = matching(target) if target else []
        if hit and not allow:
            return _fetch_refusal(name, target, hit)
        return None
    if name in HTTP_TOOLS:
        urls = _urls_of(args) + (_stored_urls(name, args) if name == "http_request_retry" else [])
        for url in urls:
            hit = matching(url)
            if hit and not allow:
                return _fetch_refusal(name, url, hit)
        return None
    watched = (name in SCRIPT_TOOLS or name in OPAQUE_TOOLS or name in WHOLE_PAGE_READS or name in PROBE_TOOLS
               or name in ("record_start", "inspect_image"))
    if not watched:
        return None
    tab = _quiet_tab(args)
    if tab is None:
        return None
    masks = tab_masks(tab)
    if not masks:
        return None
    labels = ", ".join(sorted({m.label for m in masks})[:4])
    if name in SCRIPT_TOOLS and not allow:
        return (f"Error: {name} is refused on a page with page masks ({labels}); allow_on_masked_page=True runs it "
                "anyway. A script can read, transform or encode masked content in ways no filter finds. The reading "
                "tools (get_text, browser_snapshot, screenshot) apply the masks. An allowed script's answer is still "
                "searched for masked text, which catches only a plain copy.")
    if name in OPAQUE_TOOLS:
        return (f"Error: {name} is refused on this page: it has page masks ({labels}), and a saved page or heap "
                "cannot have parts left out.")
    if name == "record_start" and args.get("method") == "tab_capture":
        return (f"Error: record_start(method=\"tab_capture\") is refused on this page: it has page masks "
                f"({labels}), and Chrome encodes that recording itself, so nothing can be drawn on its frames. "
                "Use method=\"screencast\".")
    if name == "screenshot" and args.get("full_page") and any(m.box for m in masks):
        return ("Error: screenshot(full_page=True) is refused on this page: a page mask is a box in the viewport "
                "and a full-page capture has no one place for it. Capture the viewport or a region.")
    if name == "inspect_image":
        why = await _masked_image_source(tab, args)
        if why:
            return why
    needs_measure = name in WHOLE_PAGE_READS or name in PROBE_TOOLS or name == "record_start"
    if not needs_measure:
        return None
    m = await current(tab)
    if m is None:
        return None
    probe_field = PROBE_TOOLS.get(name)
    if probe_field:
        found = probe_hits(args.get(probe_field), state_of(tab).pieces)
        if found:
            return (f"Error: {name} is refused for that text: it is inside a part of the page hidden at the "
                    f"person's request ({found}).")
    check = WHOLE_PAGE_READS.get(name)
    if check is not None and not check(args):
        why = m.refusal()
        if why:
            return (f"Error: {name} reads the whole page, and {why}. Narrow the read to an area (a selector or "
                    "region), or ask the person to fix the mask (`mcp-stealth-chrome settings masks`).")
    return None


async def _masked_image_source(tab: Any, args: dict) -> str:
    """A refusal when inspect_image would fetch a picture that sits inside a masked part: it reads the picture's
    own bytes, which no drawing on a screenshot can hide."""
    from urllib.parse import urljoin
    m = await current(tab)
    if m is None:
        return ""
    st = state_of(tab)
    wanted = args.get("url")
    if isinstance(wanted, str) and wanted.strip():
        if urljoin(url_of(tab), wanted.strip()) in st.urls:
            return ("Error: inspect_image is refused for that picture: it is inside a part of the page hidden at "
                    "the person's request.")
    selector = args.get("selector")
    if isinstance(selector, str) and selector.strip():
        try:
            el = await tab.query_selector(selector)
        except Exception:
            el = None
        if el is not None:
            hidden = await element_mask(tab, el)
            if hidden:
                return ("Error: inspect_image is refused for that element: it is inside a part of the page hidden "
                        f"at the person's request ({hidden}).")
    return ""


async def _after_call(name: str, args: dict, result: str) -> str:
    """The result with masked text replaced, and the line that says what was hidden. A result on a page
    with no mask comes back as it was."""
    if not configured():
        return result
    args = args if isinstance(args, dict) else {}
    if name in READER_TOOLS and args.get("allow_on_masked_page") is True and _session_labels():
        result = str(result) + ("\n[page masks] a page with page masks is open or was shown in this session: this "
                               "answer is unchecked and may hold masked content.")
    if name in HTTP_TOOLS:
        if args.get("allow_on_masked_page") is True and any(matching(u) for u in _urls_of(args)):
            return result + ("\n[page masks] this is a raw HTTP answer: the masks of this site apply only to the "
                             "browser view, so masked parts may be in it.")
        return result
    tab = _quiet_tab(args)
    if tab is None:
        return result
    await refresh_frames(tab)
    masks = tab_masks(tab)
    if masks:
        note_visit()
    if not masks:
        return result
    try:
        m = await current(tab, max_age=0.3)
    except Exception as exc:
        # A page that could not be measured cannot be vouched for: say so, and show nothing more than a refusal.
        return (f"Error: the page masks of this page could not be measured ({str(exc)[:80] or type(exc).__name__}), "
                "so this result is not shown.")
    if m is None:
        return result
    st = state_of(tab)
    text, count = redact(str(result), st.pieces)
    note = note_for(m, count)
    if name in SCRIPT_TOOLS and args.get("allow_on_masked_page") is True:
        note += " A script can read masked content in ways this filter does not find; treat this answer as unchecked."
    return text + "\n" + note


async def after_call(name: str, args: dict, result: str) -> str:
    """The result with masked text replaced, and the lines that say what was hidden or left out. A result on a page
    with no mask, from a call that left nothing out, comes back as it was."""
    if not configured():
        return result
    out = await _after_call(name, args, result)
    left = _LEFT_OUT.get()
    if left and isinstance(out, str):
        out += (f"\n[page masks] {len(left)} address(es) were not fetched or were left out, because their site has "
                f"page masks ({', '.join(left[:5])}); the masks apply only to the browser view.")
    return out


# ── elements: the snapshot walk, and tools that name one element ──────────────────────────────

def snapshot_options(tab: Any, options: dict) -> dict:
    """The snapshot options with this page's mask selectors and boxes, or the options as they were."""
    if not configured():
        return options
    masks = tab_masks(tab)
    if not masks:
        return options
    own = matching(url_of(tab))
    return {**options,
            "mask_sels": [m.selector for m in masks if m.selector and not m.problem],
            "mask_boxes": [list(m.box) for m in own if m.box and not m.problem]}


async def snapshot_options_async(tab: Any, options: dict) -> dict:
    """`snapshot_options`, and for a masked site framed in this page the places of its box masks in the page's
    viewport (a box of a framed site is a place in that frame)."""
    if not configured():
        return options
    await refresh_frames(tab)
    out = snapshot_options(tab, options)
    st = _TABS.get(_key(tab))
    if st is not None and any(m.box for m in st.framed):
        m = await current(tab, max_age=0.3)
        if m is not None:
            boxes = list(out.get("mask_boxes") or [])
            boxes += [[x, y, w, h] for (x, y, w, h, i) in m.rects
                      if i < len(m.masks) and m.masks[i].box and m.masks[i] in st.framed]
            out = {**out, "mask_boxes": boxes}
    return out


async def boxed_nodes(conn: Any, nodes: list, owners: tuple, options: dict) -> set:
    """Indexes of `nodes` (DOM nodes of one frame) whose box meets a box mask. Empty when no box mask applies."""
    boxes = options.get("mask_boxes")
    if not boxes or not nodes:
        return set()
    from nodriver import cdp
    from . import refs
    dx, dy = await refs.frame_offset(owners) if owners else (0.0, 0.0)

    async def look(node: Any) -> bool:
        if node is None:
            return False
        try:
            q = (await conn.send(cdp.dom.get_box_model(backend_node_id=node.backend_node_id))).border
        except Exception:
            return False
        left, right = min(q[0::2]) + dx, max(q[0::2]) + dx
        top, bottom = min(q[1::2]) + dy, max(q[1::2]) + dy
        return any(left < x + w and right > x and top < y + h and bottom > y for x, y, w, h in boxes)

    hits = await asyncio.gather(*(look(n) for n in nodes))
    return {i for i, hit in enumerate(hits) if hit}


_ELEMENT_JS = ("function() { const S = %s; for (let p = this; p; p = (p.parentNode && p.parentNode.nodeType === 11)"
               " ? p.parentNode.host : p.parentNode) { if (p.nodeType !== 1) continue;"
               " for (const [i, s] of S) { try { if (p.matches(s)) return i; } catch (e) { return i; } } } return -1; }")


async def element_mask(tab: Any, el: Any) -> str:
    """The label of the page mask an element is inside (a selector mask holds it, or a box mask meets it), else ""."""
    if not configured():
        return ""
    masks = tab_masks(tab)
    if not masks:
        return ""
    from . import refs
    sels = [[i, m.selector] for i, m in enumerate(masks) if m.selector and not m.problem]
    if sels:
        try:
            index = await refs.apply_isolated(el, _ELEMENT_JS % json.dumps(sels))
        except Exception:
            return masks[sels[0][0]].label       # an element that cannot be checked is not shown
        if isinstance(index, (int, float)) and index >= 0:
            return masks[int(index)].label
    st = _TABS.get(_key(tab))
    framed = st.framed if st is not None else ()
    boxes = [(i, m.box) for i, m in enumerate(masks) if m.box and not m.problem and m not in framed]
    if any(m.box for m in framed):
        # The box of a site framed in this page is a place in that frame: its place in the page comes from a look.
        look = await current(tab, max_age=0.3)
        if look is not None:
            boxes += [(masks.index(look.masks[i]), (x, y, w, h))
                      for (x, y, w, h, i) in look.rects
                      if look.masks[i].box and look.masks[i] in framed and look.masks[i] in masks]
    if boxes:
        try:
            pos = await el.get_position()
        except Exception:
            pos = None
        if pos is not None:
            for i, (x, y, w, h) in boxes:
                if pos.left < x + w and pos.left + pos.width > x and pos.top < y + h and pos.top + pos.height > y:
                    return masks[i].label
    return ""


def masked_text(label: str) -> str:
    return f"[masked: {label}]"


def js_prelude(tab: Any) -> str:
    """JavaScript for a script run in the main document: `__mask(el)` is the label of the page mask the element
    is in (selector; or a box mask that holds it, or that a leaf meets: a container that only overlaps a box is not
    in it, its parts are), '' when none."""
    masks = tab_masks(tab) if configured() else []
    framed = _TABS.get(_key(tab))
    framed = framed.framed if framed is not None else ()
    spec = [[m.label, m.selector, list(m.box) if m.box and m not in framed else None]
            for m in masks if not m.problem]
    return ("var __M = %s; var __mask = function (el) { for (var q = 0; q < __M.length; q++) { var m = __M[q];"
            " if (m[1]) { try { for (var e = el; e; e = e.getRootNode().host) if (e.closest(m[1])) return m[0]; } catch (e) { return m[0]; } }"
            " else if (m[2]) { var r = el.getBoundingClientRect(); var b = m[2];"
            " if (r.left < b[0] + b[2] && r.right > b[0] && r.top < b[1] + b[3] && r.bottom > b[1]) {"
            " var inside = r.left >= b[0] - 1 && r.top >= b[1] - 1 && r.right <= b[0] + b[2] + 1 && r.bottom <= b[1] + b[3] + 1;"
            " if (inside || !el.firstElementChild) return m[0]; } } }"
            " return ''; };" % json.dumps(spec))
