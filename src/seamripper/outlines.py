"""Chain one page's PDF strokes into closed piece outlines.

Pattern pieces are drawn as several open strokes meeting end to end; a dashed
fold/join line may stop a few mm short of the solid sides. Pages are windows onto
one large drawing that leak onto each other: a loop is kept on a page when its
bbox centre lies on that page, or when one of its strokes lies wholly on the page
(producers omit content lying wholly outside a page, so that page really draws the
piece). A piece drawn whole on two pages can then come out twice; `dedupe` keeps one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise

from shapely import make_valid
from shapely.affinity import rotate, translate
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from seamripper.pdfpaths import Stroke

Point = tuple[float, float]
Edge = tuple[Point, Point]

_MAX_SEARCH_STEPS = 10_000  # backtracking budget per starting stroke
_RECT_FILL = 0.98  # polygon area / bbox area at or above this → axis-aligned rectangle
_FRAME_FRACTION = 0.9
_MIN_DASH_MM = 1.0  # shorter dashed edges (a self-closed dashed stroke) are ignored
# Grow then shrink by this (mitred, so corners stay sharp) to close the seam of a join:
# where a dash stops short of the solid sides, the parts bridge that gap differently and
# leave a thin wedge (≤ ~1 mm wide, ~4.5 mm long on the real file) between them.
_SEAM_CLOSE_MM = 1.0
_SEAM_MITRE_LIMIT = 10.0
# The close may only add area within this distance of the dash line, so narrow notches
# and darts elsewhere on the outline are kept exactly.
_SEAM_CORRIDOR_MM = 8.0
_SLIVER_HOLE_MM2 = 0.01  # zero-width holes left by overlay rounding along the seam
_JOIN_AREA_REL_TOL = 0.005
# A loop that crosses itself keeps only its largest part. Dropping the rest is silent
# only when it is a tick loop: under this fraction of the kept area and under this area.
_SILENT_DROP_REL = 0.01
_SILENT_DROP_MM2 = 5.0
# Squares this size (1 cm, 1 inch, 2 cm, 2 inch), within the tolerance, are test squares.
_TEST_SQUARE_SIDES_MM = (10.0, 25.4, 20.0, 50.8)
_TEST_SQUARE_TOL_MM = 0.5


@dataclass
class Outline:
    page: int
    polygon: Polygon
    dashed_edges: list[Edge] = field(default_factory=list)
    page_overlap: float = 0.0  # mm² of the bbox lying on the page (used by `dedupe`)
    sources: list[tuple[Point, ...]] = field(default_factory=list)  # strokes' points it came from
    # mm² lost when a loop crossing itself was cut down to its largest part (0 for tick loops)
    dropped_area_mm2: float = 0.0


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
    # (loop points, dashed edges, the strokes' points it was built from)
    loops: list[tuple[list[Point], list[Edge], list[tuple[Point, ...]]]] = []
    pieces: list[_Piece] = []
    for stroke in strokes:
        if stroke.closed:
            loops.append((list(stroke.points), [], [stroke.points]))
            continue
        loop = _self_loop(stroke.points, join_tol_mm)
        if loop is not None:
            loops.append((loop, _own_dash(stroke), [stroke.points]))
        else:
            pieces.append(_Piece(stroke.points, stroke.dashed))
    loops.extend(_chain(pieces, join_tol_mm, gap_tol_mm))

    outlines = []
    for points, dashed_edges, sources in loops:
        made = _polygon(points)
        if made is None:
            continue
        polygon, dropped = made
        if not _keep(polygon, page_size_mm, min_size_mm):
            continue
        if _centre_on_page(polygon, page_size_mm) or any(
            _wholly_on_page(src, page_size_mm) for src in sources
        ):
            overlap = _page_overlap(polygon, page_size_mm)
            outlines.append(Outline(page, polygon, dashed_edges, overlap, list(sources), dropped))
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
) -> list[tuple[list[Point], list[Edge], list[tuple[Point, ...]]]]:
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
        loops.append((points, dashed_edges, [pieces[i].points for i, _ in path]))
    return loops


def _search(start: int, candidates, used: set[int]) -> list[tuple[int, int]] | None:
    """Depth-first search for a cycle of strokes starting at `start` (entered at end 0).

    Returns [(stroke index, entry end)], or None. Iterative (an explicit stack of
    candidate iterators), so outlines drawn as thousands of segments don't recurse that
    deep. Each stroke stepped onto costs one step of the budget; once it is spent, no
    further stroke is stepped onto, but candidates already reached may still close.
    """
    head = (start, 0)
    path = [head]
    on_path = {start}
    steps = 1
    stack = [iter(candidates[(start, 1)])]
    while stack:
        for nxt in stack[-1]:
            if nxt == head and len(path) >= 2:
                return path
            j = nxt[0]
            if j in on_path or j in used:
                continue
            steps += 1
            if steps > _MAX_SEARCH_STEPS:
                continue
            path.append(nxt)
            on_path.add(j)
            stack.append(iter(candidates[(j, 1 - nxt[1])]))
            break
        else:
            stack.pop()
            on_path.discard(path.pop()[0])
    return None


def _length(points) -> float:
    return sum(_dist(a, b) for a, b in pairwise(points))


def _polygon(points: list[Point]) -> tuple[Polygon, float] | None:
    """The loop as a polygon, and the area dropped to make it valid (0 for tick loops)."""
    if len(points) < 3:
        return None
    polygon = Polygon(points)
    dropped = 0.0
    if not polygon.is_valid:
        parts = _polygon_parts(make_valid(polygon))
        if not parts:
            # make_valid keeps all the area, so no polygon part means the loop has none.
            return None
        polygon = max(parts, key=lambda g: g.area)
        dropped = sum(g.area for g in parts) - polygon.area
        if dropped < _SILENT_DROP_REL * polygon.area and dropped < _SILENT_DROP_MM2:
            dropped = 0.0
    if polygon.is_empty or polygon.area <= 0:
        return None
    return polygon, dropped


def _polygon_parts(geometry) -> list[Polygon]:
    """Every polygon in a geometry, however deeply nested in collections."""
    if isinstance(geometry, Polygon):
        return [geometry]
    return [p for g in getattr(geometry, "geoms", []) for p in _polygon_parts(g)]


def _keep(polygon: Polygon, page_size: tuple[float, float], min_size: float) -> bool:
    minx, miny, maxx, maxy = polygon.bounds
    w, h = maxx - minx, maxy - miny
    if w < min_size and h < min_size:
        return False  # notches, ticks, letters, small test squares
    rectangle = polygon.area >= _RECT_FILL * w * h
    if rectangle and _test_square_size(w, h):
        return False  # test square
    page_w, page_h = page_size
    frame = rectangle and w >= _FRAME_FRACTION * page_w and h >= _FRAME_FRACTION * page_h
    return not frame


def _test_square_size(w: float, h: float) -> bool:
    return any(
        abs(w - side) <= _TEST_SQUARE_TOL_MM and abs(h - side) <= _TEST_SQUARE_TOL_MM
        for side in _TEST_SQUARE_SIDES_MM
    )


def _centre_on_page(polygon: Polygon, page_size: tuple[float, float]) -> bool:
    minx, miny, maxx, maxy = polygon.bounds
    cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
    return 0 <= cx < page_size[0] and 0 <= cy < page_size[1]


def _wholly_on_page(points, page_size: tuple[float, float]) -> bool:
    w, h = page_size
    return all(0 <= x <= w and 0 <= y <= h for x, y in points)


def _page_overlap(polygon: Polygon, page_size: tuple[float, float]) -> float:
    minx, miny, maxx, maxy = polygon.bounds
    w = max(0.0, min(maxx, page_size[0]) - max(minx, 0.0))
    h = max(0.0, min(maxy, page_size[1]) - max(miny, 0.0))
    return w * h


def dedupe(outlines: list[Outline], tol_mm: float = 0.3) -> list[Outline]:
    """Keep one outline from each set that is congruent under translation.

    Two outlines match when their areas agree within 1% and, with their bbox minimums
    aligned, their boundaries are less than `tol_mm` apart (Hausdorff distance). Of a
    matching set, the copy whose bbox overlaps its page the most is kept. Order of the
    input is otherwise preserved.
    """
    ranked = sorted(range(len(outlines)), key=lambda i: -outlines[i].page_overlap)
    kept: list[int] = []
    for i in ranked:
        if not any(_congruent(outlines[i].polygon, outlines[k].polygon, tol_mm) for k in kept):
            kept.append(i)
    return [outlines[i] for i in sorted(kept)]


def _congruent(a: Polygon, b: Polygon, tol: float) -> bool:
    if abs(a.area - b.area) > 0.01 * max(a.area, b.area):
        return False
    a0 = translate(a, -a.bounds[0], -a.bounds[1])
    b0 = translate(b, -b.bounds[0], -b.bounds[1])
    return a0.exterior.hausdorff_distance(b0.exterior) < tol


class JoinError(Exception):
    """Two parts can't be joined at their dashed lines."""


def join_at_dashes(moving: Outline, fixed: Outline, len_tol_mm: float = 1.0) -> Polygon:
    """Join two parts along their matching dashed lines into one polygon.

    `moving` is rotated and translated (never reflected) so that its dashed edge's
    midpoint and direction match `fixed`'s, with its interior on the far side of the
    line; `fixed` is not moved or rotated. Gaps along the seam (narrower than twice
    `_SEAM_CLOSE_MM`) are filled, but only within `_SEAM_CORRIDOR_MM` of `fixed`'s dash
    line; there the outline may move slightly, elsewhere both parts' outlines are kept
    exactly. Raises `JoinError` unless the result is one polygon without holes whose area
    matches the parts' within 0.5%.
    """
    a = _the_dash(moving, "moving")
    b = _the_dash(fixed, "fixed")
    len_a, len_b = _dist(*a), _dist(*b)
    if abs(len_a - len_b) > len_tol_mm:
        raise JoinError(f"dashed lines differ in length: {len_a:.2f} mm and {len_b:.2f} mm")
    candidates = [_align(moving.polygon, a, b), _align(moving.polygon, a, (b[1], b[0]))]
    # interiors on opposite sides of the line ⇔ the parts don't overlap
    placed = min(candidates, key=lambda p: p.intersection(fixed.polygon).area)

    raw = unary_union([placed, fixed.polygon]).buffer(0)
    style = {"join_style": "mitre", "mitre_limit": _SEAM_MITRE_LIMIT}
    closed = raw.buffer(_SEAM_CLOSE_MM, **style).buffer(-_SEAM_CLOSE_MM, **style)
    corridor = LineString(b).buffer(_SEAM_CORRIDOR_MM)
    joined = unary_union([raw, closed.difference(raw).intersection(corridor)]).buffer(0)
    if isinstance(joined, Polygon):
        holes = [h for h in joined.interiors if Polygon(h).area >= _SLIVER_HOLE_MM2]
        joined = Polygon(joined.exterior, holes)
    if not isinstance(joined, Polygon):
        raise JoinError(f"joined parts form {joined.geom_type}, not one polygon")
    if joined.interiors:
        raise JoinError(f"joined parts enclose {len(joined.interiors)} hole(s)")
    expected = moving.polygon.area + fixed.polygon.area
    if abs(joined.area - expected) > _JOIN_AREA_REL_TOL * expected:
        raise JoinError(
            f"joined area {joined.area:.1f} mm² differs from the parts' {expected:.1f} mm²"
        )
    return joined


def _the_dash(outline: Outline, name: str) -> Edge:
    dashes = [e for e in outline.dashed_edges if _dist(*e) >= _MIN_DASH_MM]
    if len(dashes) != 1:
        raise JoinError(f"{name} part has {len(dashes)} dashed edges, expected exactly one")
    return dashes[0]


def _align(polygon: Polygon, src: Edge, dst: Edge) -> Polygon:
    """Rotate and translate `polygon` so edge `src` lies along `dst` (midpoints coincide)."""
    (p, q), (r, s) = src, dst
    angle = math.atan2(s[1] - r[1], s[0] - r[0]) - math.atan2(q[1] - p[1], q[0] - p[0])
    mid_src = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
    mid_dst = ((r[0] + s[0]) / 2, (r[1] + s[1]) / 2)
    turned = rotate(polygon, angle, origin=mid_src, use_radians=True)
    return translate(turned, mid_dst[0] - mid_src[0], mid_dst[1] - mid_src[1])
