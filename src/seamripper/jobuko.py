"""Read a JOBUKO pattern PDF into true-size pieces.

Each page's test squares are checked first. Every page then gives closed outlines
(`chain_outlines`) and text runs; a piece's labels are the runs inside its outline
(number "2A", name "BEAK", count "CUT 1" / "Trace 2"). Parts printed separately (an
unlabelled outline with a dashed edge, e.g. the goose's neck) are joined to the
labelled outline of the same size at their dashed lines.

Pages are windows onto one drawing, so a piece may close only on a page whose area
doesn't hold its labels (they sit on a neighbouring page). When an outline has no
number on its own page, other pages of the same size that print one of its strokes
identically, shifted by a pure translation, lend their runs, shifted back.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import pikepdf
from shapely.geometry import Point

from seamripper.outlines import JoinError, Outline, chain_outlines, dedupe, join_at_dashes
from seamripper.pattern import ImportedPattern, Piece
from seamripper.pdfpaths import Stroke, TextRun, read_strokes, read_text
from seamripper.testsquare import check_page
from seamripper.units import PT_TO_MM

_HEADING = re.compile(r"(\d+(?:\.\d+)?)\s*[”\"]\s*/\s*\d+\s*cm")
_NUMBER = re.compile(r"^\d+[A-Z]?$")
_NAME = re.compile(r"^[A-Z]{3,}$")
_COUNT = re.compile(r"^(CUT|TRACE)\s*(\d+)$", re.IGNORECASE)
_IGNORED_TEXT = {"goose pattern", "by", "leave open", "test square"}
_SINGLE_LETTER = re.compile(r"^[A-E]$")

_MIN_DASH_MM = 1.0  # as in outlines.join_at_dashes: shorter dashed edges don't count
# A stroke lends its page's labels only when it is long enough to be a piece's own line
# (ticks and short straight segments repeat everywhere) and matches point for point.
_MATCH_MIN_POINTS = 3
_MATCH_MIN_LENGTH_MM = 15.0
_MATCH_TOL_MM = 0.05


class PatternError(Exception):
    """The PDF can't be read as a pattern; nothing should be saved."""


@dataclass
class _Labels:
    number: str | None = None
    name: str | None = None
    count: tuple[str, int] | None = None  # ("cut" | "trace", n)
    texts: list[str] = field(default_factory=list)


@dataclass
class _Shape:
    size: str
    outline: Outline
    labels: _Labels


def read_pattern(pdf_path: Path, slug: str) -> ImportedPattern:
    pdf_path = Path(pdf_path)
    sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    with pikepdf.open(pdf_path) as pdf:
        title = str(pdf.docinfo.get("/Title", "")).strip() or pdf_path.stem
        page_sizes = [_page_size_mm(page) for page in pdf.pages]
    strokes = read_strokes(pdf_path)
    runs = read_text(pdf_path)
    n_pages = len(page_sizes)

    checks = []
    for page in range(n_pages):
        checks.extend(check_page(page, strokes, runs))

    page_size = _page_sizes(runs, n_pages)
    sizes = list(dict.fromkeys(page_size))

    strokes_by_page: list[list[Stroke]] = [[] for _ in range(n_pages)]
    for s in strokes:
        strokes_by_page[s.page].append(s)
    runs_by_page: list[list[TextRun]] = [[] for _ in range(n_pages)]
    for r in runs:
        runs_by_page[r.page].append(r)
    outlines_by_page = [chain_outlines(strokes_by_page[p], page_sizes[p]) for p in range(n_pages)]

    shapes: list[_Shape] = []
    for p in range(n_pages):
        outlines = outlines_by_page[p]
        own = _own_labels(outlines, runs_by_page[p])
        for i, outline in enumerate(outlines):
            labels = own[i]
            if labels.number is None:
                borrowed = _borrowed_labels(
                    i, outlines, p, page_size, strokes_by_page, runs_by_page
                )
                if borrowed is not None:
                    labels = borrowed
            shapes.append(_Shape(page_size[p], outline, labels))

    labelled, unlabelled = _dedupe(shapes)
    pieces = _pieces(labelled, unlabelled)
    ignored = [
        f"ignored: unlabelled shape on page {s.outline.page + 1}, {_dims(s.outline)} mm"
        for s in unlabelled
        if not _dashes(s.outline)
    ]
    order = {size: i for i, size in enumerate(sizes)}
    pieces.sort(key=lambda pc: (order[pc.size], *_number_key(pc.number), pc.name))
    return ImportedPattern(slug, title, sha, sizes, pieces, checks, ignored)


def _page_size_mm(page: pikepdf.Page) -> tuple[float, float]:
    x0, y0, x1, y1 = (float(v) for v in page.mediabox)
    return (abs(x1 - x0) * PT_TO_MM, abs(y1 - y0) * PT_TO_MM)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _page_sizes(runs: list[TextRun], n_pages: int) -> list[str]:
    """Each page's size from its heading ("18.5” / 47 cm"); later pages inherit it."""
    headings: dict[int, str] = {}
    for r in runs:
        m = _HEADING.search(_norm(r.text))
        if m and r.page not in headings:
            headings[r.page] = f"{m.group(1)}in"
    if 0 not in headings:
        raise PatternError("page 1 has no size heading (like 15” / 38 cm)")
    out = []
    for p in range(n_pages):
        out.append(headings.get(p, out[-1] if out else ""))
    return out


def _parse(texts: list[str], where: str) -> _Labels:
    labels = _Labels(texts=texts)
    for t in texts:
        if t.lower() in _IGNORED_TEXT or _SINGLE_LETTER.match(t):
            continue
        if _NUMBER.match(t):
            labels.number = _one(labels.number, t, "number", where)
        elif m := _COUNT.match(t):
            mode = "trace" if m.group(1).upper() == "TRACE" else "cut"
            labels.count = _one(labels.count, (mode, int(m.group(2))), "count", where)
        elif _NAME.match(t):
            labels.name = _one(labels.name, t, "name", where)
    return labels


def _one(current, new, what: str, where: str):
    if current is not None and current != new:
        raise PatternError(f"{where}: one shape has two {what} labels ({current} and {new})")
    return new


def _own_labels(outlines: list[Outline], runs: list[TextRun]) -> list[_Labels]:
    """Each run goes to the smallest outline (on its page) containing its origin."""
    texts: list[list[str]] = [[] for _ in outlines]
    for r in runs:
        i = _smallest_containing(outlines, r.origin)
        if i is not None:
            texts[i].append(_norm(r.text))
    return [_parse(t, f"page {o.page + 1}") for o, t in zip(outlines, texts, strict=True)]


def _smallest_containing(outlines: list[Outline], point) -> int | None:
    best = None
    pt = Point(point)
    for i, o in enumerate(outlines):
        if o.polygon.contains(pt) and (
            best is None or o.polygon.area < outlines[best].polygon.area
        ):
            best = i
    return best


def _borrowed_labels(
    index: int,
    outlines: list[Outline],
    page: int,
    page_size: list[str],
    strokes_by_page: list[list[Stroke]],
    runs_by_page: list[list[TextRun]],
) -> _Labels | None:
    """Labels for an outline from same-size pages that print one of its strokes shifted.

    Returns None if no such page gives it a number; raises if two shifts disagree.
    """
    outline = outlines[index]
    found: _Labels | None = None
    for other in range(len(strokes_by_page)):
        if other == page or page_size[other] != page_size[page]:
            continue
        for dx, dy in _shifts(outline.sources, strokes_by_page[other]):
            texts = []
            for r in runs_by_page[other]:
                origin = (r.origin[0] - dx, r.origin[1] - dy)
                if _smallest_containing(outlines, origin) == index:
                    texts.append(_norm(r.text))
            where = f"page {page + 1} (labels on page {other + 1})"
            labels = _parse(texts, where)
            if labels.number is None:
                continue
            if found is not None and (found.number, found.name, found.count) != (
                labels.number,
                labels.name,
                labels.count,
            ):
                raise PatternError(f"{where}: labels disagree with another page's")
            found = labels
    return found


def _shifts(sources, others: list[Stroke]) -> list[tuple[float, float]]:
    """Distinct translations (other − own) under which a long source stroke reappears."""
    shifts: list[tuple[float, float]] = []
    for src in sources:
        if len(src) < _MATCH_MIN_POINTS or _length(src) < _MATCH_MIN_LENGTH_MM:
            continue
        for s in others:
            d = _translation(src, s.points)
            if d is not None and not any(math.dist(d, e) <= _MATCH_TOL_MM for e in shifts):
                shifts.append(d)
    return shifts


def _translation(a, b) -> tuple[float, float] | None:
    if len(a) != len(b):
        return None
    dx, dy = b[0][0] - a[0][0], b[0][1] - a[0][1]
    for p, q in zip(a, b, strict=True):
        if abs(q[0] - p[0] - dx) > _MATCH_TOL_MM or abs(q[1] - p[1] - dy) > _MATCH_TOL_MM:
            return None
    return (dx, dy)


def _length(points) -> float:
    return sum(math.dist(a, b) for a, b in pairwise(points))


def _dashes(outline: Outline):
    return [e for e in outline.dashed_edges if math.dist(*e) >= _MIN_DASH_MM]


def _dims(outline: Outline) -> str:
    minx, miny, maxx, maxy = outline.polygon.bounds
    return f"{maxx - minx:.0f} x {maxy - miny:.0f}"


def _dedupe(shapes: list[_Shape]) -> tuple[list[_Shape], list[_Shape]]:
    """One shape per copy printed on several pages; only same-size, same-label copies merge."""
    groups: dict[tuple, list[_Shape]] = {}
    for s in shapes:
        lb = s.labels
        key = (s.size, (lb.number, lb.name)) if lb.number is not None else (s.size, None)
        groups.setdefault(key, []).append(s)
    labelled, unlabelled = [], []
    for key, group in groups.items():
        by_id = {id(s.outline): s for s in group}
        kept = [by_id[id(o)] for o in dedupe([s.outline for s in group])]
        if key[1] is None:
            unlabelled.extend(kept)
            continue
        counts = {s.labels.count for s in group}
        if len(counts) > 1:
            pages = ", ".join(str(s.outline.page + 1) for s in group)
            raise PatternError(
                f"{_who(group[0])}: copies give different cut/trace counts (pages {pages})"
            )
        if len(kept) > 1:
            pages = ", ".join(str(s.outline.page + 1) for s in kept)
            raise PatternError(
                f"{_who(kept[0])}: printed as {len(kept)} different shapes (pages {pages})"
            )
        labelled.extend(kept)
    return labelled, unlabelled


def _who(s: _Shape) -> str:
    return f"{s.size} {s.labels.number} {s.labels.name}"


def _pieces(labelled: list[_Shape], unlabelled: list[_Shape]) -> list[Piece]:
    for s in labelled:
        if s.labels.name is None or s.labels.count is None:
            missing = "name" if s.labels.name is None else "cut/trace count"
            raise PatternError(
                f"{s.size}: piece {s.labels.number} on page {s.outline.page + 1} has no {missing}"
            )
    polygons = {id(s): s.outline.polygon for s in labelled}
    taken: set[int] = set()
    for part in (s for s in unlabelled if _dashes(s.outline)):
        candidates = [
            s for s in labelled if s.size == part.size and id(s) not in taken and _dashes(s.outline)
        ]
        if not candidates:
            raise PatternError(
                f"{part.size}: piece part on page {part.outline.page + 1} has no matching dashed edge"
            )
        (part_dash,) = _dashes(part.outline)[:1]
        partner = min(
            candidates,
            key=lambda s: min(
                abs(math.dist(*e) - math.dist(*part_dash)) for e in _dashes(s.outline)
            ),
        )
        try:
            polygons[id(partner)] = join_at_dashes(moving=partner.outline, fixed=part.outline)
        except JoinError as e:
            raise PatternError(f"{_who(partner)}: {e}") from e
        taken.add(id(partner))
    for s in labelled:
        if _dashes(s.outline) and id(s) not in taken:
            # Saving it alone would leave half a piece with an open dashed edge.
            raise PatternError(
                f"{_who(s)}: dashed edge on page {s.outline.page + 1} has no matching part"
            )
    return [
        Piece(
            size=s.size,
            number=s.labels.number,
            name=s.labels.name,
            cut_count=s.labels.count[1],
            mode=s.labels.count[0],
            polygon=polygons[id(s)],
            page=s.outline.page,
        )
        for s in labelled
    ]


def _number_key(number: str) -> tuple[int, str]:
    m = re.match(r"(\d+)(.*)", number)
    return (int(m.group(1)), m.group(2)) if m else (0, number)
