"""The click point under CSS transforms, and the buttons bitmask, without a browser."""
import math

import pytest

from mcp_stealth_chrome.humanize import button_mask
from mcp_stealth_chrome.quad import QuadPosition, centre_of, edge_distance, edge_note, point_of


def rotated_square(cx, cy, size, degrees):
    """The quad Chrome gives: own top-left, top-right, bottom-right, bottom-left, turned about the centre."""
    a = math.radians(degrees)
    h = size / 2
    pts = []
    for dx, dy in ((-h, -h), (h, -h), (h, h), (-h, h)):
        pts += [cx + dx * math.cos(a) - dy * math.sin(a), cy + dx * math.sin(a) + dy * math.cos(a)]
    return QuadPosition(pts)


def test_button_mask_values():
    assert [button_mask(b) for b in ("left", "right", "middle", "back", "forward")] == [1, 2, 4, 8, 16]
    assert button_mask("none") == 0 and button_mask("nonsense") == 0 and button_mask("") == 0
    from nodriver.cdp.input_ import MouseButton
    assert button_mask(MouseButton.RIGHT) == 2


@pytest.mark.parametrize("degrees", [0, 45, 90, 180, 270, 33])
def test_centre_is_the_middle_whatever_the_rotation(degrees):
    pos = rotated_square(713.5, 405.5, 145, degrees)
    cx, cy = centre_of(pos)
    assert abs(cx - 713.5) < 1e-6 and abs(cy - 405.5) < 1e-6
    assert pos.center == pos.centre


def test_270_degree_tile_does_not_press_on_the_right_edge():
    # The reported case: a 145 px tile at left 641, top 333, rotate(270deg). Chrome's quad starts
    # at the element's own top-left corner, which a quarter turn put at the bottom-left.
    pos = QuadPosition([641, 478, 641, 333, 786, 333, 786, 478])
    assert centre_of(pos) == (713.5, 405.5)
    assert (pos.left, pos.top, pos.width, pos.height) == (641, 333, 145, 145)
    assert pos.transformed


def test_fraction_follows_the_elements_own_corners():
    pos = rotated_square(100, 100, 100, 90)  # own top-left is now the top-right of the bounding box
    x, y = point_of(pos, 0, 0)
    assert (round(x), round(y)) == (150, 50)
    x, y = point_of(pos, 1, 0)  # end of its own top edge
    assert (round(x), round(y)) == (150, 150)
    x, y = point_of(pos, 0.5, 0.5)
    assert (round(x), round(y)) == (100, 100)
    assert round(pos.own_width) == 100 and round(pos.own_height) == 100


def test_upright_rectangle_matches_the_old_arithmetic():
    pos = QuadPosition([10, 20, 110, 20, 110, 70, 10, 70])
    assert not pos.transformed
    assert (pos.left, pos.top, pos.width, pos.height) == (10, 20, 100, 50)
    assert point_of(pos, 0.25, 0.5) == (35, 45)


def test_scale_and_skew_centres():
    scaled = QuadPosition([75, 75, 125, 75, 125, 125, 75, 125])
    assert centre_of(scaled) == (100, 100)
    skewed = QuadPosition([20, 0, 120, 0, 100, 50, 0, 50])  # skewX
    assert centre_of(skewed) == (60, 25)
    assert (skewed.left, skewed.right) == (0, 120)


def test_stand_in_without_a_quad_still_has_a_centre():
    class Plain:
        left, top, width, height = 10, 20, 100, 50
    assert centre_of(Plain) == (60, 45)
    assert point_of(Plain, 0.1, 0.2) == (20, 30)


def test_edge_distance_uses_the_outline_not_the_bounding_box():
    diamond = rotated_square(100, 100, 100, 45)
    # The corner of the bounding box is outside a diamond, far from its outline.
    inside, dist = edge_distance(diamond, diamond.left + 2, diamond.top + 2)
    assert not inside and dist > 20
    assert edge_note(diamond, diamond.left + 2, diamond.top + 2) == ""
    # A point 1.5 px in from the diamond's left corner is on an edge.
    note = edge_note(diamond, diamond.left + 1.5, 100)
    assert note.startswith("EDGE CLICK") and "rotated or skewed" in note
    flat = QuadPosition([0, 0, 100, 0, 100, 100, 0, 100])
    assert edge_note(flat, 1, 50).startswith("EDGE CLICK")
    assert edge_note(flat, 50, 50) == ""
    assert edge_note(flat, 98.5, 50).startswith("EDGE CLICK")
    assert edge_note(flat, 95, 50) == ""
    assert edge_note(None, 1, 1) == ""


def project(h, u, v):
    """Apply a 3x3 homography to a point of the unit square."""
    x = h[0][0] * u + h[0][1] * v + h[0][2]
    y = h[1][0] * u + h[1][1] * v + h[1][2]
    w = h[2][0] * u + h[2][1] * v + h[2][2]
    return x / w, y / w


PERSPECTIVE = [[700.0, 40.0, 300.0], [20.0, 500.0, 100.0], [0.006, 0.004, 1.0]]


def perspective_quad(h=PERSPECTIVE):
    pts = []
    for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)):
        pts += list(project(h, u, v))
    return QuadPosition(pts)


def test_centre_is_where_the_diagonals_cross_under_perspective():
    pos = perspective_quad()
    cx, cy = centre_of(pos)
    ex, ey = project(PERSPECTIVE, 0.5, 0.5)
    assert abs(cx - ex) < 1e-6 and abs(cy - ey) < 1e-6
    mean = (sum(c[0] for c in pos.corners) / 4, sum(c[1] for c in pos.corners) / 4)
    assert abs(mean[0] - ex) > 1  # the mean of the corners would have been off


def test_point_is_a_projective_map_under_perspective():
    pos = perspective_quad()
    for fx, fy in ((0, 0), (1, 0), (1, 1), (0, 1), (0.25, 0.25), (0.75, 0.2), (0.4, 0.7), (0.5, 0.5)):
        x, y = point_of(pos, fx, fy)
        ex, ey = project(PERSPECTIVE, fx, fy)
        assert abs(x - ex) < 1e-6 and abs(y - ey) < 1e-6, (fx, fy, (x, y), (ex, ey))


def test_degenerate_quads_do_not_raise():
    edge_on = QuadPosition([100, 50, 100, 50, 100, 200, 100, 200])  # zero width
    assert len(centre_of(edge_on)) == 2 and len(point_of(edge_on, 0.3, 0.6)) == 2
    point = QuadPosition([5, 5, 5, 5, 5, 5, 5, 5])
    assert centre_of(point) == (5, 5) and point_of(point, 0.5, 0.5) == (5, 5)
