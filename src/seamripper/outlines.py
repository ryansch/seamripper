"""Chain one page's PDF strokes into closed piece outlines.

Pattern pieces are drawn as several open strokes meeting end to end; a dashed
fold/join line may stop a few mm short of the solid sides. Pages are windows onto
one large drawing, so a loop is kept only on the page its bbox centre lies on.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise

from shapely import make_valid
from shapely.geometry import Polygon

from seamripper.pdfpaths import Stroke

Point = tuple[float, float]
Edge = tuple[Point, Point]

_MAX_SEARCH_STEPS = 10_000  # backtracking budget per starting stroke
_RECT_FILL = 0.98  # polygon area / bbox area at or above this → axis-aligned rectangle
_SQUARE_REL_TOL = 0.02  # |w - h| within this fraction of the larger side → square
_FRAME_FRACTION = 0.9


@dataclass
class Outline:
    page: int
    polygon: Polygon
    dashed_edges: list[Edge] = field(default_factory=list)


@dataclass(frozen=True)
class _Piece:
    """An open stroke to chain (points in drawing order)."""

    points: tuple[Point, ...]
    dashed: bool


def chain_outlines(
    strokes: list[Stroke],
    page_size_mm: tuple[float, float],
    join_tol_mm: float = 0.2,
    gap_tol_mm: float = 8.0,
    min_size_mm: float = 15.0,
) -> list[Outline]:
    """Closed piece outlines from the strokes of one page (mm, top-left origin, y down)."""
    if not strokes:
        return []
    page = strokes[0].page
    loops: list[tuple[list[Point], list[Edge]]] = []
    pieces: list[_Piece] = []
    for stroke in strokes:
        if stroke.closed:
            loops.append((list(stroke.points), []))
            continue
        loop = _self_loop(stroke.points, join_tol_mm)
        if loop is not None:
            loops.append((loop, _own_dash(stroke)))
        else:
            pieces.append(_Piece(stroke.points, stroke.dashed))
    loops.extend(_chain(pieces, join_tol_mm, gap_tol_mm))

    outlines = []
    for points, dashed_edges in loops:
        polygon = _polygon(points)
        if polygon is not None and _keep(polygon, page_size_mm, min_size_mm):
            outlines.append(Outline(page, polygon, dashed_edges))
    return outlines


def _own_dash(stroke: Stroke) -> list[Edge]:
    return [(stroke.points[0], stroke.points[-1])] if stroke.dashed else []


def _dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _self_loop(points: tuple[Point, ...], tol: float) -> list[Point] | None:
    """An open stroke that closes on itself, possibly with a tick drawn past the join.

    Returns the loop's points, or None. Either the stroke ends on its start, or it
    passes back through its start (or its end lies on an earlier vertex) and the rest
    is a short spur that is discarded.
    """
    n = len(points)
    if n < 3:
        return None
    if n >= 4 and _dist(points[0], points[-1]) <= tol:
        return list(points[:-1])
    # passes back through its start, then runs on (a tick tail)
    for i in range(3, n - 1):
        if _dist(points[i], points[0]) <= tol:
            return list(points[:i])
    # a tick leading into the loop: the end lands on an earlier vertex
    for i in range(1, n - 3):
        if _dist(points[i], points[-1]) <= tol:
            return list(points[i:-1])
    return None


def _chain(
    pieces: list[_Piece], join_tol: float, gap_tol: float
) -> list[tuple[list[Point], list[Edge]]]:
    """Chain open strokes end to end into closed loops (each stroke used at most once).

    Ends within `join_tol` join directly. An end with no direct partner is "free"; two
    free ends of different strokes up to `gap_tol` apart may be bridged with a straight
    segment when at least one of the strokes is dashed. Candidates are tried nearest
    first, direct joins before gaps, with backtracking, so a stub beside a dashed line
    is left as a spur when only skipping it closes the loop.
    """
    ends = [(i, e) for i in range(len(pieces)) for e in (0, 1)]

    def point(end: tuple[int, int]) -> Point:
        i, e = end
        pts = pieces[i].points
        return pts[0] if e == 0 else pts[-1]

    direct: dict[tuple[int, int], list[tuple[float, tuple[int, int]]]] = {x: [] for x in ends}
    for a in ends:
        for b in ends:
            if a[0] != b[0]:
                d = _dist(point(a), point(b))
                if d <= join_tol:
                    direct[a].append((d, b))
    gaps: dict[tuple[int, int], list[tuple[float, tuple[int, int]]]] = {x: [] for x in ends}
    free = [x for x in ends if not direct[x]]
    for a in free:
        for b in free:
            if a[0] != b[0] and (pieces[a[0]].dashed or pieces[b[0]].dashed):
                d = _dist(point(a), point(b))
                if d <= gap_tol:
                    gaps[a].append((d, b))
    candidates = {
        x: [b for _, b in sorted(direct[x])] + [b for _, b in sorted(gaps[x])] for x in ends
    }

    used: set[int] = set()
    loops = []
    # Longest strokes first: a piece's main curve is a better start than a stub.
    order = sorted(range(len(pieces)), key=lambda i: -_length(pieces[i].points))
    for start in order:
        if start in used:
            continue
        path = _search(start, candidates, used)
        if path is None:
            continue
        used.update(i for i, _ in path)
        points: list[Point] = []
        dashed_edges: list[Edge] = []
        for i, entry in path:
            pts = pieces[i].points if entry == 0 else pieces[i].points[::-1]
            if points and _dist(points[-1], pts[0]) <= join_tol:
                pts = pts[1:]
            points.extend(pts)
            if pieces[i].dashed:
                dashed_edges.append((pieces[i].points[0], pieces[i].points[-1]))
        if len(points) > 1 and _dist(points[0], points[-1]) <= join_tol:
            points.pop()
        loops.append((points, dashed_edges))
    return loops


def _search(start: int, candidates, used: set[int]) -> list[tuple[int, int]] | None:
    """Depth-first search for a cycle of strokes starting at `start` (entered at end 0).

    Returns [(stroke index, entry end)], or None.
    """
    head = (start, 0)
    path = [(start, 0)]
    on_path = {start}
    steps = 0

    def extend() -> bool:
        nonlocal steps
        steps += 1
        if steps > _MAX_SEARCH_STEPS:
            return False
        i, entry = path[-1]
        tail = (i, 1 - entry)
        for nxt in candidates[tail]:
            if nxt == head and len(path) >= 2:
                return True
            j = nxt[0]
            if j in on_path or j in used:
                continue
            path.append(nxt)
            on_path.add(j)
            if extend():
                return True
            path.pop()
            on_path.discard(j)
        return False

    return path if extend() else None


def _length(points) -> float:
    return sum(_dist(a, b) for a, b in pairwise(points))


def _polygon(points: list[Point]) -> Polygon | None:
    if len(points) < 3:
        return None
    polygon = Polygon(points)
    if not polygon.is_valid:
        fixed = make_valid(polygon)
        parts = [g for g in getattr(fixed, "geoms", [fixed]) if isinstance(g, Polygon)]
        if not parts:
            return None
        polygon = max(parts, key=lambda g: g.area)
    if polygon.is_empty or polygon.area <= 0:
        return None
    return polygon


def _keep(polygon: Polygon, page_size: tuple[float, float], min_size: float) -> bool:
    minx, miny, maxx, maxy = polygon.bounds
    w, h = maxx - minx, maxy - miny
    if w < min_size and h < min_size:
        return False  # notches, ticks, letters, small test squares
    rectangle = polygon.area >= _RECT_FILL * w * h
    if rectangle and abs(w - h) <= _SQUARE_REL_TOL * max(w, h):
        return False  # test square
    page_w, page_h = page_size
    if rectangle and w >= _FRAME_FRACTION * page_w and h >= _FRAME_FRACTION * page_h:
        return False  # page frame
    cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
    return 0 <= cx < page_w and 0 <= cy < page_h
