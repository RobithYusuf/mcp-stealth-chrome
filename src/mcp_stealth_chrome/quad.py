"""Where an element is on screen when CSS transforms turn, skew or flip it.

nodriver's `Position` reads the four points of DOM.getContentQuads as if they were a
rectangle: point 0 as the top-left, point 2 minus point 0 as the size. Chrome orders the
points by the element's own corners (its top-left, top-right, bottom-right, bottom-left),
and that order turns with the element. Under `rotate(270deg)` the same unpacking gave
left = x + width, so `click` pressed on the visual right edge of a 145 px tile.

`QuadPosition` keeps the four points and answers in the two terms callers need:

- left, top, right, bottom, width, height, x, y: the bounding rectangle of the four points,
  the same box getBoundingClientRect() gives. Unchanged for an element with no transform.
- centre: the visual centre, where the diagonals of the four points cross. A projection (CSS
  `perspective`, rotateX/rotateY) keeps straight lines straight, so the centre of the box lands
  where its diagonals cross; the mean of the four points does not (it was 3 to 12 px off on a card
  turned 35 to 70 degrees). For an affine transform (rotate, scale, skew, flip, nested) the two are
  the same point and equal the bounding rectangle's centre.
- own_width, own_height: the lengths of the element's own top and left edges after the transform
  (a scale changes them, a rotation does not); equal to width and height when upright.
- point(fx, fy): a fraction of the element's OWN box mapped through its transform, from its
  own top-left corner along its own top edge (fx) and left edge (fy), through the projective map
  of the four corners (bilinear is wrong under perspective). On a rotated element fx=1, fy=0 is
  where its top-right corner went, not the right edge of the bounding box.
"""
from __future__ import annotations

from typing import Iterable, Sequence

from nodriver.core.element import Position


def _diagonal_crossing(corners) -> "tuple[float, float] | None":
    """Where the diagonals (corner 0 to 2, corner 1 to 3) cross; None when they do not."""
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
    ax, ay = x2 - x0, y2 - y0
    bx, by = x3 - x1, y3 - y1
    det = ax * by - ay * bx
    if abs(det) < 1e-9:
        return None
    t = ((x1 - x0) * by - (y1 - y0) * bx) / det
    u = ((x1 - x0) * ay - (y1 - y0) * ax) / det
    if not (0 <= t <= 1 and 0 <= u <= 1):  # not a convex quad: the mean is the safer answer
        return None
    return x0 + t * ax, y0 + t * ay


class QuadPosition(Position):
    def __init__(self, points: Sequence[float]):
        pts = [float(v) for v in points]
        if len(pts) != 8:
            raise ValueError(f"a quad has 8 numbers, got {len(pts)}")
        list.__init__(self, pts)
        self.corners = [(pts[0], pts[1]), (pts[2], pts[3]), (pts[4], pts[5]), (pts[6], pts[7])]
        xs = [c[0] for c in self.corners]
        ys = [c[1] for c in self.corners]
        self.left, self.right = min(xs), max(xs)
        self.top, self.bottom = min(ys), max(ys)
        self.abs_x = 0
        self.abs_y = 0
        self.x, self.y = self.left, self.top
        self.width, self.height = self.right - self.left, self.bottom - self.top
        self.own_width = ((pts[2] - pts[0]) ** 2 + (pts[3] - pts[1]) ** 2) ** 0.5
        self.own_height = ((pts[6] - pts[0]) ** 2 + (pts[7] - pts[1]) ** 2) ** 0.5
        self.centre = _diagonal_crossing(self.corners) or (sum(xs) / 4, sum(ys) / 4)
        self.center = self.centre  # nodriver's spelling

    def point(self, fx: float = 0.5, fy: float = 0.5) -> tuple[float, float]:
        """A fraction of the element's own box, mapped through its transform (a projective map)."""
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = self.corners
        dx1, dx2, dx3 = x1 - x2, x3 - x2, x0 - x1 + x2 - x3
        dy1, dy2, dy3 = y1 - y2, y3 - y2, y0 - y1 + y2 - y3
        if abs(dx3) < 1e-9 and abs(dy3) < 1e-9:  # a parallelogram: the affine map
            return (x0 + (x1 - x0) * fx + (x3 - x0) * fy,
                    y0 + (y1 - y0) * fx + (y3 - y0) * fy)
        det = dx1 * dy2 - dx2 * dy1
        if abs(det) < 1e-9:  # a degenerate quad (an edge-on card): no projective map exists
            return (x0 + (x1 - x0) * fx + (x3 - x0) * fy,
                    y0 + (y1 - y0) * fx + (y3 - y0) * fy)
        g = (dx3 * dy2 - dx2 * dy3) / det
        h = (dx1 * dy3 - dx3 * dy1) / det
        w = g * fx + h * fy + 1
        if w <= 1e-9:
            return (x0 + (x1 - x0) * fx + (x3 - x0) * fy,
                    y0 + (y1 - y0) * fx + (y3 - y0) * fy)
        return (((x1 - x0 + g * x1) * fx + (x3 - x0 + h * x3) * fy + x0) / w,
                ((y1 - y0 + g * y1) * fx + (y3 - y0 + h * y3) * fy + y0) / w)

    @property
    def transformed(self) -> bool:
        """True when the element is not an upright rectangle (rotated, skewed or flipped)."""
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = self.corners
        return not (abs(y0 - y1) < 0.01 and abs(x1 - x2) < 0.01
                    and abs(y2 - y3) < 0.01 and abs(x3 - x0) < 0.01)

    def translated(self, dx: float, dy: float) -> "QuadPosition":
        out = QuadPosition([v + (dx if i % 2 == 0 else dy) for i, v in enumerate(self)])
        out.abs_x, out.abs_y = self.abs_x, self.abs_y
        return out

    def __repr__(self) -> str:
        return (f"<QuadPosition(x={self.left}, y={self.top}, width={self.width}, "
                f"height={self.height}, centre={self.centre})>")


def centre_of(pos) -> tuple[float, float]:
    """The visual centre of a position; a plain rectangle (or a stand-in) falls back to its middle."""
    c = getattr(pos, "centre", None)
    if c is not None:
        return c
    return pos.left + pos.width / 2, pos.top + pos.height / 2


def point_of(pos, fx: float, fy: float) -> tuple[float, float]:
    """A fraction of the element's own box on screen (see the module docstring)."""
    fn = getattr(pos, "point", None)
    if fn is not None:
        return fn(fx, fy)
    return pos.left + pos.width * fx, pos.top + pos.height * fy


def edge_distance(pos, x: float, y: float) -> tuple[bool, float]:
    """(inside, distance in px from the outline) of (x, y) against the element's quad.

    The outline is the quad itself, so a point near the corner of a bounding box that a
    rotated element does not reach is far from it, not near an edge.
    """
    corners = getattr(pos, "corners", None) or [
        (pos.left, pos.top), (pos.right, pos.top), (pos.right, pos.bottom), (pos.left, pos.bottom)]
    inside = True
    best = float("inf")
    sign = 0
    for i in range(4):
        ax, ay = corners[i]
        bx, by = corners[(i + 1) % 4]
        ex, ey = bx - ax, by - ay
        cross = ex * (y - ay) - ey * (x - ax)
        if cross != 0:
            if sign == 0:
                sign = 1 if cross > 0 else -1
            elif (cross > 0) != (sign > 0):
                inside = False
        length2 = ex * ex + ey * ey
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - ax) * ex + (y - ay) * ey) / length2))
        best = min(best, ((x - (ax + t * ex)) ** 2 + (y - (ay + t * ey)) ** 2) ** 0.5)
    return inside, best


EDGE_PX = 2.0


async def border_quad(conn, *, content_pos=None, **node) -> "QuadPosition | None":
    """The element's border box as a QuadPosition in the same coordinates as `content_pos`.

    `node` is backend_node_id= or object_id=. DOM.getBoxModel answers in the coordinates of the
    element's own document, so for an element inside a frame the offset is taken from its
    content quad, which get_position already moved into root coordinates. None when unreadable.
    """
    from nodriver import cdp
    try:
        box = await conn.send(cdp.dom.get_box_model(**node))
        border = list(box.border)
        dx = dy = 0.0
        if content_pos is not None:
            dx = content_pos.corners[0][0] - box.content[0]
            dy = content_pos.corners[0][1] - box.content[1]
        return QuadPosition(border).translated(dx, dy)
    except Exception:
        return None


def edge_note(border, x: float, y: float) -> str:
    """Plain words when the press is within EDGE_PX of the target's border box, else ''."""
    if border is None:
        return ""
    inside, dist = edge_distance(border, x, y)
    if dist > EDGE_PX:
        return ""
    where = "inside" if inside else "outside"
    return (f"EDGE CLICK: the press at ({x:.0f},{y:.0f}) is {dist:.1f} px {where} the edge of the "
            f"target's border box" + (" (its rotated or skewed outline)" if getattr(border, "transformed", False) else ""))


def install() -> None:
    """Make every Element.get_position return a QuadPosition (nodriver 0.48 to 0.50).

    Wraps the method instead of replacing nodriver's Position class: the quad's eight numbers
    survive in the list nodriver builds, whatever the version names its helper.
    """
    from nodriver.core.element import Element
    if getattr(Element, "_mcp_quad_position", False):
        return
    original = Element.get_position

    async def get_position(self, abs=False):
        pos = await original(self, abs)
        if pos is None or isinstance(pos, QuadPosition) or len(pos) != 8:
            return pos
        out = QuadPosition(list(pos))
        out.abs_x, out.abs_y = getattr(pos, "abs_x", 0), getattr(pos, "abs_y", 0)
        return out

    type.__setattr__(Element, "get_position", get_position)
    type.__setattr__(Element, "_mcp_quad_position", True)


def own_size(pos) -> tuple[float, float]:
    """The element's own width and height on screen, along its own edges."""
    return getattr(pos, "own_width", pos.width), getattr(pos, "own_height", pos.height)
