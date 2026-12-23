"""screenshot(marks=True): a number on each clickable element in view, the number being its snapshot ref.

A picture with 7 on a button and click(ref="e7") leaves no coordinates to work out and no name to guess. The refs of an
earlier snapshot stay valid: the elements it listed keep their numbers here and new ones get the next free numbers.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Optional

from nodriver import cdp

from . import refs
from .helpers import target_key
from .snapshot import _row_parts, snapshot_options

MAX_MARKS = 60
MAX_FOUND = 400             # looked at, so that a region low on a dense page is not empty because the top took all 60
MAX_KEPT_REFS = 3000        # earlier refs kept beside the new ones; past it only the new ones stay
NAME_CHARS = 60
# Fill colours (BGR) that stay readable with white digits; neighbours differ, so a box is matched to its number.
COLOURS = ((40, 40, 200), (170, 80, 20), (30, 110, 20), (150, 30, 130), (20, 90, 180), (110, 90, 0))

# target key -> {ident: ref} of the refs marks handed out since the last snapshot
_IDENTS: dict[str, dict[tuple, str]] = {}


@dataclass
class Marks:
    rows: list[tuple[str, dict, tuple[float, float, float, float]]] = field(default_factory=list)
    covered: int = 0
    omitted: int = 0
    unmeasured: int = 0
    frames_unread: int = 0
    masked: int = 0
    drawn: list[str] = field(default_factory=list)
    # The boxes of clickable elements in the picture that got no number: a label must not sit on one of them either,
    # or it reads as that element's number (a grid with more tiles than MAX_MARKS).
    others: list[tuple[float, float, float, float]] = field(default_factory=list)
    # Something clickable in view has no known box: every number then stays inside its own element.
    blind: bool = False
    scan_cut: bool = False
    listeners_unread: bool = False


def _known(key: str, snapshot_idents: Optional[dict[str, tuple]]) -> dict[tuple, str]:
    """ident -> ref for the refs that still name the same element: a later snapshot numbers from e0 again."""
    live = refs._REF_MAPS.get(key) or {}
    found = {ident: ref for ref, ident in (snapshot_idents or {}).items()} | _IDENTS.get(key, {})
    return {ident: ref for ident, ref in found.items()
            if (entry := live.get(ref)) and entry.backend_node_id == ident[3] and entry.frame_id == ident[1]}


async def _box(entry: Any) -> Optional[tuple[float, float, float, float]]:
    """The element's place in the root viewport, CSS px."""
    try:
        quads = await asyncio.wait_for(entry.conn.send(
            cdp.dom.get_content_quads(backend_node_id=entry.backend_node_id)), 3.0)
        if not quads:
            return None
        dx, dy = await asyncio.wait_for(refs.frame_offset(entry.owners), 3.0) if entry.owners else (0.0, 0.0)
    except Exception:
        return None
    xs, ys = [q[i] for q in quads for i in (0, 2, 4, 6)], [q[i] for q in quads for i in (1, 3, 5, 7)]
    return min(xs) + dx, min(ys) + dy, max(xs) + dx, max(ys) + dy


async def look(tab: Any, snapshot_idents: Optional[dict[str, tuple]] = None, region: Optional[dict] = None) -> Marks:
    """The clickable elements in view (in `region` of it), each with a ref that works in click, fill and the rest."""
    key = target_key(tab)
    before = dict(refs._REF_MAPS.get(key) or {})
    known = _known(key, snapshot_idents)
    options = {**snapshot_options(mode="interactive_compact", viewport_only=True, max_elements=MAX_FOUND),
               "marks": True}
    walk = await refs.collect_snapshot(tab, options, known)
    kept = before if len(before) < MAX_KEPT_REFS else {}
    refs._REF_MAPS[key] = {**kept, **walk.refs}
    _IDENTS[key] = {**(known if kept else {}), **{ident: ref for ref, ident in walk.idents.items()}}
    out = Marks(omitted=int(walk.counts.get("omitted") or 0), scan_cut=bool(walk.counts.get("click_scan_cut")),
                listeners_unread=bool(walk.counts.get("listeners_unread")),
                frames_unread=len(walk.failed) + walk.skipped, masked=int(walk.counts.get("masked") or 0))
    boxes = await asyncio.gather(*(_box(walk.refs[el["ref"]]) for el in walk.elements))
    for el, box in zip(walk.elements, boxes):
        if box is None:
            out.unmeasured += 1
        elif region and not _overlap(box, (region.get("x", 0), region.get("y", 0), region.get("x", 0) + region["width"],
                                           region.get("y", 0) + region["height"])):
            continue
        elif el.get("_covered"):
            out.covered += 1
            out.others.append(box)
        elif len(out.rows) >= MAX_MARKS:
            out.omitted += 1
            out.others.append(box)
        else:
            out.rows.append((el["ref"], el, box))
    out.blind = bool(int(walk.counts.get("omitted") or 0) or out.unmeasured or out.scan_cut or out.frames_unread
                     or out.listeners_unread)
    return out


def forget(key: str) -> None:
    _IDENTS.pop(key, None)


def _overlap(a: tuple, b: tuple) -> float:
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def draw(img: Any, marks: Marks, origin: tuple[float, float], px: float) -> Any:
    """`img` with the boxes and numbers on it. origin: the viewport point of its top left corner; px: image pixels
    per CSS pixel. A label goes above its box, or where it covers the least of other labels and elements."""
    import cv2
    img = img[:, :, :3].copy()
    height, width = img.shape[:2]
    font, size, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.42 * max(px, 0.8), max(1, round(px))
    line, pad = max(1, round(1.5 * px)), max(1, round(2 * px))
    placed: list[tuple] = []
    labels = []
    boxes = [tuple(round((box[i] - origin[i % 2]) * px) for i in range(4))
             for box in [box for _ref, _el, box in marks.rows] + marks.others]
    for index, (ref, _el, _box_css) in enumerate(marks.rows):
        x0, y0, x1, y1 = own = boxes[index]
        if x1 <= 0 or y1 <= 0 or x0 >= width or y0 >= height:
            continue
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(width - 1, x1), min(height - 1, y1)
        colour = COLOURS[index % len(COLOURS)]
        cv2.rectangle(img, (x0, y0), (x1, y1), colour, line)
        (tw, th), _base = cv2.getTextSize(ref[1:], font, size, thick)
        own_size = size
        if marks.blind and tw + 2 * pad > x1 - x0:      # a long number on a small tile: smaller, down to 60%
            own_size = size * max(0.6, (x1 - x0 - 2 * pad) / tw)
            (tw, th), _base = cv2.getTextSize(ref[1:], font, own_size, thick)
        w, h = tw + 2 * pad, th + 2 * pad
        spots = []
        inside = ((x0, y0), (x1 - w, y1 - h)) if w <= x1 - x0 and h <= y1 - y0 else ((x0, y0),)
        for sx, sy in inside if marks.blind else ((x0, y0 - h), (x1 - w, y0 - h), (x0 - w, y0), (x1, y0), (x0, y1), *inside):
            sx, sy = min(max(0, sx), max(0, width - w)), min(max(0, sy), max(0, height - h))
            spots.append((sx, sy, sx + w, sy + h))
        near = [b for b in boxes if b is not own and _overlap(b, (x0 - 2 * w, y0 - 2 * h, x1 + 2 * w, y1 + 2 * h))
                and not (b[0] <= x0 and b[1] <= y0 and b[2] >= x1 and b[3] >= y1)]      # not what this one sits in
        spot = min(spots, key=lambda s: 4 * sum(_overlap(s, p) for p in placed) + sum(_overlap(s, b) for b in near)
                   + 0.5 * _overlap(s, own))      # the first of equals
        placed.append(spot)
        labels.append((ref, spot, th, colour, own_size))
    for ref, spot, th, colour, own_size in labels:        # after every box, so no line runs through a number
        cv2.rectangle(img, spot[:2], spot[2:], colour, -1)
        cv2.putText(img, ref[1:], (spot[0] + pad, spot[1] + pad + th), font, own_size, (255, 255, 255), thick, cv2.LINE_AA)
        marks.drawn.append(ref)
    return img


def _row(el: dict) -> str:
    parts = [p for p in _row_parts({**el, "href": "", "at": ""}, where=True) if p != "[button]" or not el.get("text")]
    text = " ".join(parts).replace("\n", " ")
    return text if len(text) <= NAME_CHARS + 20 else text[:NAME_CHARS + 17] + "..."


def notes(marks: Marks) -> list[str]:
    """The lines of the reply: what each number is and what has none."""
    drawn = set(marks.drawn)
    rows = [f"{ref[1:]}: {_row(el)}" for ref, el, _box in marks.rows if ref in drawn]
    if not rows:
        lines = ["marks: no clickable element to number in this picture"]
    else:
        lines = [f"marks: {len(rows)} numbered; number N is ref eN, so click(ref=\"{marks.drawn[0]}\") clicks the first. "
                 "Refs from an earlier snapshot still work"]
    left = [f"{n} {what}" for n, what in (
        (marks.covered, "covered by something else"), (marks.omitted, f"past the first {MAX_MARKS} (region=... numbers a part of the view)"),
        (marks.unmeasured, "whose place could not be read"), (marks.masked, "behind a page mask"),
        (marks.frames_unread, "frame(s) not read")) if n]
    if marks.scan_cut:
        left.append("whatever lies past the part of this very large page that was looked at")
    if marks.listeners_unread:
        left.append("elements only a script's listener makes clickable (their list could not be read whole)")
    if left:
        lines.append("not numbered: " + ", ".join(left))
    return lines + rows
