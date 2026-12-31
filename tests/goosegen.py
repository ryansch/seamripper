"""A small synthetic goose pattern PDF drawn as vector lines (no real pattern content).

Coordinates are mm from the page's top-left, y down (converted to PDF points here).

Layout (default page size, 205.9 x 269.4 mm):
- Page 1 (15in): heading, test squares, the neck part (a trapezoid open at the bottom
  whose dashed bottom stops 4 mm short of the solid sides), beak 2A, leg 3 (rotated
  labels, "Trace 2"), and a shape leaked from below the page (dropped).
- Page 2 (15in): test squares, a page-frame rectangle, the body (rotated labels) with
  a matching dashed edge, printed at an angle, and a copy of the beak shifted −206 mm.
- Page 3 (18.5in): heading, test squares, beak 2A.
"""

import math
from pathlib import Path

from pdfgen import DEFAULT_SIZE_PT, make_pdf, mm

H = DEFAULT_SIZE_PT[1]

NECK_DASH = ((126.0, 100.0), (154.0, 100.0))  # page 1; the neck's interior is above it
NECK = [(122.0, 100.0), (130.0, 40.0), (150.0, 40.0), (158.0, 100.0)]
# The body in its own frame: opening along y = 0 from x = 0 to 36, interior below.
BODY = [
    (36.0, 0.0),
    (60.0, 20.0),
    (70.0, 80.0),
    (30.0, 110.0),
    (-10.0, 90.0),
    (-20.0, 30.0),
    (0.0, 0.0),
]
BODY_DASH = ((4.0, 0.0), (32.0, 0.0))
BODY_ANGLE = 35.0  # degrees, as printed on page 2
BODY_AT = (95.0, 60.0)  # where the body frame's origin is printed on page 2
# The upright join: the body frame moved so its dash lies on the neck's (no rotation).
JOIN_OFFSET = (122.0, 100.0)
BEAK = [(25.0, 90.0), (50.0, 62.0), (90.0, 70.0), (95.0, 100.0), (60.0, 120.0), (30.0, 115.0)]
LEG = [(20.0, 215.0), (60.0, 205.0), (150.0, 210.0), (168.0, 230.0), (150.0, 250.0), (60.0, 255.0)]
LEAK = [(60.0, 262.0), (100.0, 262.0), (80.0, 318.0)]  # bbox centre below the page
CIRCLE_CENTRE, CIRCLE_R = (60.0, 170.0), 20.0
SQUARES_AT = (170.0, 10.0)
# The `neighbour_labels` variant: page 4 (18.5in) holds beak 2B, whose labels and left
# stroke page 3 prints (page-3 point = page-4 point + NEIGHBOUR_OFFSET).
NEIGHBOUR_OFFSET = (200.0, 0.0)
BEAK_2B_LEFT = [
    (10.0, 150.0),
    (-20.0, 148.0),
    (-50.0, 155.0),
    (-70.0, 175.0),
    (-50.0, 195.0),
    (-20.0, 200.0),
    (10.0, 200.0),
]
BEAK_2B_RIGHT = [(10.0, 200.0), (40.0, 190.0), (50.0, 175.0), (40.0, 158.0), (10.0, 150.0)]


def _pt(p):
    return f"{mm(p[0]):.6f} {H - mm(p[1]):.6f}"


def polyline(points, dashed=False, closed=False) -> str:
    ops = [f"{_pt(points[0])} m"] + [f"{_pt(p)} l" for p in points[1:]]
    dash = "[3 2] 0 d" if dashed else "[] 0 d"
    return f"q {dash} 0.5 w {' '.join(ops)} {'s' if closed else 'S'} Q\n"


def circle(centre, r) -> str:
    """A stroked circle from four Bézier arcs."""
    k = 0.5523 * r
    cx, cy = centre
    segs = [
        ((cx + r, cy + k), (cx + k, cy + r), (cx, cy + r)),
        ((cx - k, cy + r), (cx - r, cy + k), (cx - r, cy)),
        ((cx - r, cy - k), (cx - k, cy - r), (cx, cy - r)),
        ((cx + k, cy - r), (cx + r, cy - k), (cx + r, cy)),
    ]
    ops = [f"{_pt((cx + r, cy))} m"] + [f"{_pt(a)} {_pt(b)} {_pt(c)} c" for a, b, c in segs]
    return f"q [] 0 d {' '.join(ops)} h S Q\n"


def text(p, s, angle=0.0) -> str:
    """A text run with its origin at p, rotated `angle` degrees (counter-clockwise on paper)."""
    a = math.radians(angle)
    c, n = math.cos(a), math.sin(a)
    return f"BT /F1 6 Tf {c:.6f} {n:.6f} {-n:.6f} {c:.6f} {_pt(p)} Tm ({s}) Tj ET\n"


def body_point(p):
    """A point of the body frame as printed on page 2 (rotated, then moved)."""
    a = math.radians(BODY_ANGLE)
    x, y = p
    return (
        BODY_AT[0] + x * math.cos(a) - y * math.sin(a),
        BODY_AT[1] + x * math.sin(a) + y * math.cos(a),
    )


def _shift(points, dx, dy=0.0):
    return [(x + dx, y + dy) for x, y in points]


def square_pair(scale):
    """The 1 inch square holding the 1 cm one (25.4 mm and 10 mm), scaled about their centre by `scale`."""
    x, y = SQUARES_AT
    cx, cy = x + 12.7, y + 12.7

    def sq(left, top, side):
        corners = [(left, top), (left + side, top), (left + side, top + side), (left, top + side)]
        return polyline(
            [(cx + (px - cx) * scale, cy + (py - cy) * scale) for px, py in corners], closed=True
        )

    ix, iy = x + 7.7, y + 7.7
    return (
        sq(x, y, 25.4)
        + sq(ix, iy, 10)
        + text((ix - 1.4, iy - 1.0), "1 x 1 cm")
        + text((ix - 2.3, y + 24.3), "1 x 1 inch")
        + text((x - 2.0, y + 2.0 - 4.0), "TEST SQUARE")
    )


def _beak(dx=0.0, number="2A"):
    return (
        polyline(_shift(BEAK, dx), closed=True)
        + text((52.0 + dx, 85.0), number)
        + text((50.0 + dx, 92.0), "BEAK")
        + text((50.0 + dx, 99.0), "CUT 1")
        + text((35.0 + dx, 95.0), "C")
        + text((85.0 + dx, 95.0), "E")
        + text((55.0 + dx, 75.0), "Goose Pattern")
    )


def make_goose_pdf(
    path: Path,
    scale_square: float = 1.0,
    break_join: bool = False,
    *,
    extra_circle: bool = False,
    neighbour_labels: bool = False,
    drop_neck: bool = False,
) -> Path:
    """Write the goose fixture. `break_join` shortens the body's dashed edge by 2 mm.

    `extra_circle` adds an unlabelled 40 x 40 mm circle on page 1. `neighbour_labels`
    adds page 4 (18.5in), where beak 2B closes only on page 4 (its bbox centre off that
    page), while its labels and its left stroke are printed only on page 3. `drop_neck`
    leaves out the neck part (its strokes and letters), so the body has no partner.
    """
    squares = square_pair(scale_square)
    neck = (
        polyline(NECK)
        + polyline(NECK_DASH, dashed=True)
        + text((135.0, 60.0), "A")
        + text((140.0, 85.0), "B")
    )

    page1 = (
        text((28.0, 50.0), "15\\224 / 38 cm")
        + text((8.0, 19.0), "Goose Pattern")
        + text((8.0, 36.0), "by")
        + squares
        + ("" if drop_neck else neck)
        + _beak()
        + polyline(LEG, closed=True)
        + text((80.0, 232.0), "3", angle=90)
        + text((70.0, 236.0), "LEG", angle=90)
        + text((60.0, 236.0), "Trace 2", angle=90)
        + polyline(LEAK, closed=True)
    )
    if extra_circle:
        page1 += circle(CIRCLE_CENTRE, CIRCLE_R)

    dash = BODY_DASH
    if break_join:
        dash = ((dash[0][0] + 1.0, 0.0), (dash[1][0] - 1.0, 0.0))
    page2 = (
        squares
        + polyline([(5.0, 5.0), (200.9, 5.0), (200.9, 264.4), (5.0, 264.4)], closed=True)
        + polyline([body_point(p) for p in BODY])
        + polyline([body_point(p) for p in dash], dashed=True)
        + text(body_point((20.0, 40.0)), "1", angle=-BODY_ANGLE)
        + text(body_point((14.0, 50.0)), "BODY", angle=-BODY_ANGLE)
        + text(body_point((14.0, 60.0)), "CUT 2", angle=-BODY_ANGLE)
        + text(body_point((10.0, 75.0)), "Goose Pattern", angle=-BODY_ANGLE)
        + _beak(dx=-206.0)
    )

    page3 = text((28.5, 52.7), "18.5\\224 / 47 cm") + squares + _beak()
    pages = [page1, page2, page3]

    if neighbour_labels:
        ox, oy = NEIGHBOUR_OFFSET
        pages[2] += (
            polyline(_shift(BEAK_2B_LEFT, ox, oy))
            + text((-45.0 + ox, 168.0 + oy), "2B")
            + text((-50.0 + ox, 175.0 + oy), "BEAK")
            + text((-50.0 + ox, 182.0 + oy), "CUT 1")
        )
        pages.append(squares + polyline(BEAK_2B_LEFT) + polyline(BEAK_2B_RIGHT))

    return make_pdf(path, pages)
