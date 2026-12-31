"""Check a page's printed test squares against their labels ("1 x 1 cm", "2cmx2cm", ...).

Sizes are never assumed: each square's expected side comes from its printed label.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from seamripper.pdfpaths import Stroke, TextRun

SIDE_EQUAL_TOL_MM = 0.5  # a candidate square's sides agree within this
AXIS_TOL_MM = 0.2  # an edge's off-axis drift allowed for "axis-aligned"
NEARBY_MM = 5.0  # a label's square contains it or has an edge this close
_CLOSE_EPS_MM = 0.01  # a path ending this near its start is closed

_UNIT_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "inch": 25.4, "inches": 25.4}
_UNIT = r"(mm|cm|inch(?:es)?|in)"
_NUM = r"(\d+(?:\.\d+)?)"
_LABEL = re.compile(rf"{_NUM}\s*(?:{_UNIT})?\s*[x\u00d7]\s*{_NUM}\s*{_UNIT}", re.IGNORECASE)


def parse_square_label(text: str) -> float | None:
    """Side in mm for labels like `1 x 1 cm`, `1 × 1 cm`, `2cmx2cm`, `2 x 2 in`; None for other text."""
    m = _LABEL.fullmatch(re.sub(r"\s+", " ", text).strip())
    if m is None:
        return None
    a, unit_a, b, unit_b = m.groups()
    unit_b = unit_b.lower()
    if unit_a is not None and _UNIT_MM[unit_a.lower()] != _UNIT_MM[unit_b]:
        return None
    if float(a) != float(b):
        return None
    return float(a) * _UNIT_MM[unit_b]


@dataclass
class SquareCheck:
    page: int  # 0-based, like Stroke.page / TextRun.page
    label: str
    expected_mm: float
    measured_mm: float


class TestSquareError(Exception):
    __test__ = False  # not a pytest test class


@dataclass(frozen=True)
class _Square:
    x0: float
    y0: float
    x1: float
    y1: float
    side: float  # mean side length, mm
    sides: tuple[float, ...]  # each side's length, mm

    def distance(self, p: tuple[float, float]) -> float:
        """0 if p is inside, else the distance from p to the square."""
        dx = max(self.x0 - p[0], 0.0, p[0] - self.x1)
        dy = max(self.y0 - p[1], 0.0, p[1] - self.y1)
        return math.hypot(dx, dy)


def _as_square(stroke: Stroke) -> _Square | None:
    pts = list(stroke.points)
    closed = stroke.closed
    if len(pts) == 5 and math.dist(pts[0], pts[-1]) <= _CLOSE_EPS_MM:
        pts = pts[:4]
        closed = True  # e.g. `m l l l l S`: back at the start without `h`
    if not closed or len(pts) != 4:
        return None
    sides = []
    for a, b in zip(pts, pts[1:] + pts[:1]):
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if min(dx, dy) > AXIS_TOL_MM:
            return None
        sides.append(math.hypot(dx, dy))
    if max(sides) - min(sides) > SIDE_EQUAL_TOL_MM:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return _Square(min(xs), min(ys), max(xs), max(ys), sum(sides) / 4, tuple(sides))


def check_page(
    page: int, strokes: list[Stroke], runs: list[TextRun], tol_mm: float = 0.1
) -> list[SquareCheck]:
    """Match each test-square label on `page` (0-based) to its drawn square and check the size.

    Raises TestSquareError (naming the page 1-based) if the page has no label, a label has
    no nearby square, or a square is off by more than `tol_mm`.
    """
    n = page + 1
    labels = [
        (" ".join(run.text.split()), run, value)
        for run in runs
        if run.page == page and (value := parse_square_label(run.text)) is not None
    ]
    if not labels:
        raise TestSquareError(f"page {n}: no labelled test square found")
    squares = [sq for s in strokes if s.page == page and (sq := _as_square(s)) is not None]

    # Every (label, nearby square) pair, best size match first; take each label and square once.
    pairs = sorted(
        (abs(sq.side - value), li, si)
        for li, (_, run, value) in enumerate(labels)
        for si, sq in enumerate(squares)
        if sq.distance(run.origin) <= NEARBY_MM
    )
    chosen: dict[int, int] = {}
    used: set[int] = set()
    for _, li, si in pairs:
        if li not in chosen and si not in used:
            chosen[li] = si
            used.add(si)

    checks = []
    for li, (label, _, value) in enumerate(labels):
        if li not in chosen:
            raise TestSquareError(f'page {n}: no square drawn for label "{label}"')
        # Every side must match: a stretch along one axis must not hide in the mean.
        measured = max(squares[chosen[li]].sides, key=lambda side: abs(side - value))
        if abs(measured - value) > tol_mm:
            raise TestSquareError(
                f'page {n}: test square "{label}" measures {measured:.2f} mm, '
                f"expected {value:.2f} mm"
            )
        checks.append(SquareCheck(page, label, value, measured))
    return checks
