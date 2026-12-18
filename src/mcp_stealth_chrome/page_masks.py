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

ENV = "MCP_STEALTH_PAGE_MASKS"
BLACK = (0, 0, 0)

# Tools that run the agent's own script: it can read, transform or encode masked content, so no filter
# is reliable. Refused on a masked page unless the call passes allow_on_masked_page=True.
SCRIPT_TOOLS = frozenset({"evaluate", "frame_evaluate", "wait_for_function", "inject_init_script", "app_state"})
# Tools that fetch a URL without the browser: the server's answer is the whole page, masked parts included.
HTTP_TOOLS = frozenset({"http_request", "http_request_with_session", "smart_fetch", "scrape_markdown",
                        "session_warmup"})
# Pages saved whole, which no mask can be drawn on: refused on a masked page.
OPAQUE_TOOLS = frozenset({"save_pdf", "memory_heap_snapshot"})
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
    "screenshot": _region_dict, "screenshot_burst": _region_dict, "wait_for_pixel": _region_dict,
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
  const seekShadow = (root) => {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = w.nextNode())) if (n.shadowRoot) { roots.push(n.shadowRoot); seekShadow(n.shadowRoot); }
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
  const pieces = new Map();                // text -> {i, d}
  const addPiece = (t, i) => {
    t = norm(t);
    if (!t || t.length > 2000 || pieces.has(t) || pieces.size >= 600) return;
    pieces.set(t, i);
  };
  const unmasked = [];
  const urls = new Set();
  let seen = 0;
  const SKIP = {SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEMPLATE: 1};
  const URLISH = {href: 1, src: 1, action: 1, srcset: 1, formaction: 1, 'xlink:href': 1, poster: 1};
  const attrs = (el, i) => {
    for (const a of el.attributes) {
      if (a.name === 'class' || a.name === 'style' || a.name === 'id' || URLISH[a.name]) continue;
      if (a.value && a.value.length >= 3) addPiece(a.value, i);
    }
    if ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') && el.type !== 'password') {
      addPiece(el.value, i);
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
        } else if (m >= 0) {
          rectOut(c, m, o);
        }
        if (m < 0) {
          const b = boxIndexEl(c);
          if (b >= 0 && c.children.length === 0) attrs(c, b);
        } else { attrs(c, m); mediaUrls(c); }
        walk(c, m, o);
        if (c.shadowRoot) walk(c.shadowRoot, m, o);
      }
    }
  };
  walk(document, -1, null);
  out.urls = Array.from(urls);
  const blob = unmasked.join('\n').toLowerCase();
  for (const [t, i] of pieces) out.pieces.push([t, i, blob.includes(t.toLowerCase()) ? 1 : 0]);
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


async def measure(tab: Any, masks: Optional[list] = None) -> Measurement:
    """Where the masked parts of the tab's page are now, and the text inside them. Never raises for a frame
    that cannot be read: that is `incomplete`, and whole-page reads are refused on it."""
    from nodriver import cdp
    from . import refs
    url = url_of(tab)
    masks = tuple(masks if masks is not None else matching(url))
    m = Measurement(url=url, masks=masks)
    sels = [{"i": i, "s": mk.selector} for i, mk in enumerate(masks) if mk.selector and not mk.problem]
    for i, mk in enumerate(masks):
        if mk.problem:
            m.unresolved.append(mk)
        elif mk.box:
            m.hits[i] = 1
    box_rects = [(mk.box[0], mk.box[1], mk.box[2], mk.box[3], i) for i, mk in enumerate(masks)
                 if mk.box and not mk.problem]
    m.rects.extend(box_rects)
    frames: list = []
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
    for position, (conn, frame, offset, owner_box) in enumerate(frames):
        covered = _covers(known_rects, owner_box) if position else -1
        params = {
            "sels": [] if covered >= 0 else sels, "all": covered,
            "boxes": [{"i": i, "x": x - offset[0], "y": y - offset[1], "w": w, "h": h}
                      for (x, y, w, h, i) in box_rects] if covered < 0 else [],
        }
        try:
            ctx = await refs._isolated_world(conn, frame)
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
        if covered >= 0:
            m.hits[covered] = m.hits.get(covered, 0) + 1
            known_rects.append((offset[0], offset[1], owner_box[2], owner_box[3], covered))
        for key, count in (data.get("hits") or {}).items():
            sel_hits[int(key)] = sel_hits.get(int(key), 0) + int(count)
        bad.update(int(i) for i in data.get("bad") or [])
        if data.get("cut"):
            m.incomplete.append("a page with more than 60000 nodes was only read in part")
        for x, y, w, h, i in data.get("rects") or []:
            rect = (x + offset[0], y + offset[1], w, h, int(i))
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
        self.tracker: Optional[asyncio.Task] = None
        self.wanted = 0.0


_TABS: dict = {}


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
    masks = matching(url_of(tab))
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
    if clip is None:
        fx, fy = width / (first.iw or width), height / (first.ih or height)
        for m in measurements:
            out += [(x * fx, y * fy, w * fx, h * fy) for (x, y, w, h, _i) in m.rects]
        return out
    cx, cy = float(clip["x"]), float(clip["y"])
    cw, ch = float(clip["width"]), float(clip["height"])
    fx, fy = width / (cw or width), height / (ch or height)
    for m in measurements:
        out += [((x + m.sx - cx) * fx, (y + m.sy - cy) * fy, w * fx, h * fy) for (x, y, w, h, _i) in m.rects]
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
    fill_black(image, pixel_rects(measurements, (width, height), clip))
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
    _record(conn, after)
    fmt = str(getattr(params.get("format_"), "value", params.get("format_")) or "png")
    clip = _clip_of(params)
    raw = base64.b64decode(result if isinstance(result, str) else result[0])
    drawn = mask_picture(raw, fmt, params.get("quality"), [before, after], clip,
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
    masks = matching(url_of(conn))
    if not masks:
        return None
    return asyncio.ensure_future(measure(conn, masks))


# ── a screencast: frames arrive as events, so the last looks are used ─────────────────────────

def screencast_data(tab: Any, data: str, meta: Any = None) -> str:
    """The base64 JPEG of a screencast frame with the masks drawn on, using what the tracker last measured.
    A frame with no recent look is drawn wholly black: nothing is shown that was not checked."""
    if not configured():
        return data
    masks = matching(url_of(tab))
    if not masks:
        return data
    import base64
    st = state_of(tab)
    st.wanted = time.monotonic()
    _ensure_tracker(tab, st)
    now = time.monotonic()
    recent = _with_scroll(_with_motion([h for h in st.history if now - h.at <= HISTORY_SECONDS], now), meta)
    raw = base64.b64decode(data)
    image = _decode(raw)
    if image is None:
        return data
    height, width = image.shape[:2]
    if not recent or recent[-1].incomplete or recent[-1].unresolved and not recent[-1].rects:
        image[:] = 0
    else:
        fill_black(image, pixel_rects(recent, (width, height), None))
    return base64.b64encode(_encode(image, "jpeg", 85)).decode("ascii")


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
    if not configured() or not matching(url_of(tab)):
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
                masks = matching(url_of(tab))
                if not masks:
                    return
                _record(tab, await measure(tab, masks))
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.005 if time.monotonic() - st.wanted < 1.0 else 0.1)

    with contextlib.suppress(RuntimeError):
        st.tracker = asyncio.ensure_future(run())


# ── text ────────────────────────────────────────────────────────────────────────────────────

_SEP = r"(?:\s|\\n|\\t|\\r|&nbsp;|\xa0)+"
_EDGE_BEFORE = r"(?<![\w.,:=/#-])"
_EDGE_AFTER = r"(?![\w.,:=/-])"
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
                body = r"(?<!\w)" + body + r"(?!\w)"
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
    return compiled.sub(swap, text), count


def probe_hits(text: Any, pieces: dict) -> str:
    """The label of a masked piece that a probe text would find (a piece holds it, or it holds a piece)."""
    needle = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    if len(needle) < 4:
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


async def before_call(name: str, args: dict) -> Optional[str]:
    """A refusal text for a call that cannot be made safe on a masked page, or None to let it run."""
    if not configured():
        return None
    args = args if isinstance(args, dict) else {}
    allow = args.get("allow_on_masked_page") is True
    if name not in HTTP_TOOLS:
        fresh = _quiet_tab(args)
        if fresh is not None:
            await refresh_url(fresh)
    if name in HTTP_TOOLS:
        for url in _urls_of(args):
            hit = matching(url)
            if hit and not allow:
                labels = ", ".join(sorted({m.label for m in hit})[:4])
                return (f"Error: {name} is refused: {settings.normalize_site(url) or url} has page masks "
                        f"({labels}), and masks apply only to the browser view. A raw HTTP fetch returns what the "
                        "server sends, hidden parts included. Pass allow_on_masked_page=True to fetch it anyway "
                        "(the masks will not be applied to that answer), or read the page with the browser tools.")
        return None
    watched = (name in SCRIPT_TOOLS or name in OPAQUE_TOOLS or name in WHOLE_PAGE_READS or name in PROBE_TOOLS
               or name in ("record_start", "inspect_image"))
    if not watched:
        return None
    tab = _quiet_tab(args)
    if tab is None:
        return None
    masks = matching(url_of(tab))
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


async def after_call(name: str, args: dict, result: str) -> str:
    """The result with masked text replaced, and the line that says what was hidden. A result on a page
    with no mask comes back as it was."""
    if not configured():
        return result
    args = args if isinstance(args, dict) else {}
    if name in HTTP_TOOLS:
        if args.get("allow_on_masked_page") is True and any(matching(u) for u in _urls_of(args)):
            return result + ("\n[page masks] this is a raw HTTP answer: the masks of this site apply only to the "
                             "browser view, so masked parts may be in it.")
        return result
    tab = _quiet_tab(args)
    if tab is None:
        return result
    masks = matching(url_of(tab))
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


# ── elements: the snapshot walk, and tools that name one element ──────────────────────────────

def snapshot_options(tab: Any, options: dict) -> dict:
    """The snapshot options with this page's mask selectors and boxes, or the options as they were."""
    if not configured():
        return options
    masks = matching(url_of(tab))
    if not masks:
        return options
    return {**options,
            "mask_sels": [m.selector for m in masks if m.selector and not m.problem],
            "mask_boxes": [list(m.box) for m in masks if m.box and not m.problem]}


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
    masks = matching(url_of(tab))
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
    boxes = [(i, m.box) for i, m in enumerate(masks) if m.box and not m.problem]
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
    is in (selector, or its box meets a box mask), '' when none."""
    masks = matching(url_of(tab)) if configured() else []
    spec = [[m.label, m.selector, list(m.box) if m.box else None] for m in masks if not m.problem]
    return ("var __M = %s; var __mask = function (el) { for (var q = 0; q < __M.length; q++) { var m = __M[q];"
            " if (m[1]) { try { if (el.closest(m[1])) return m[0]; } catch (e) { return m[0]; } }"
            " else if (m[2]) { var r = el.getBoundingClientRect(); var b = m[2];"
            " if (r.left < b[0] + b[2] && r.right > b[0] && r.top < b[1] + b[3] && r.bottom > b[1]) return m[0]; } }"
            " return ''; };" % json.dumps(spec))
