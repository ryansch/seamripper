"""Lay library pieces onto cutting mats, true size, and write one cut SVG per mat.

Geometry is never scaled: each copy is moved, reflected (copy 2 of "cut 2") or
turned by 90°, nothing else. Pieces go in shelves (rows) left to right, top to
bottom, tallest first. A piece that can't fit an empty mat stops the layout.
"""

from __future__ import annotations

from dataclasses import dataclass

from shapely.affinity import affine_transform, scale, translate
from shapely.geometry import Polygon

from seamripper.library import LibraryPiece
from seamripper.svg import polygon_path_d
from seamripper.units import fmt_mm

# Cut area (width, height) in mm.
MATS = {"12x12": (296.67, 298.80), "12x24": (296.67, 603.60)}

_EPS = 1e-9


class DoesNotFit(Exception):
    def __init__(self, piece_id: str, width_mm: float, height_mm: float, mat: str):
        self.piece_id = piece_id
        self.width_mm = width_mm
        self.height_mm = height_mm
        self.mat = mat
        super().__init__(
            f"{piece_id} is {fmt_mm(width_mm)} x {fmt_mm(height_mm)} mm "
            f"and does not fit the {mat} mat"
        )


@dataclass
class Placed:
    piece_id: str
    copy: int
    mirrored: bool
    rotated: bool
    polygon: Polygon  # mat cut-area coordinates, mm, y down


@dataclass
class _Copy:
    piece_id: str
    copy: int
    mirrored: bool
    polygon: Polygon  # normalised, printed orientation


@dataclass
class _Shelf:
    y: float
    height: float
    x: float  # next free x


def _normalised(poly: Polygon) -> Polygon:
    minx, miny, _, _ = poly.bounds
    return translate(poly, -minx, -miny)


def _size(poly: Polygon) -> tuple[float, float]:
    minx, miny, maxx, maxy = poly.bounds
    return maxx - minx, maxy - miny


def _rotated(poly: Polygon) -> Polygon:
    """Turned by exactly 90° ((x, y) -> (-y, x)), then normalised."""
    return _normalised(affine_transform(poly, [0, -1, 1, 0, 0, 0]))


def cut_outline(piece: LibraryPiece) -> Polygon:
    """The line the cutter follows: the piece grown by its seam allowance (round corners).

    Only the outer boundary is kept: where the allowance closes a narrow opening it
    would enclose a hole, and that hole must not be cut out.
    """
    if piece.allowance_mm > 0:
        return Polygon(piece.polygon.buffer(piece.allowance_mm, join_style="round").exterior)
    return piece.polygon


def _copies(piece: LibraryPiece) -> list[_Copy]:
    base = _normalised(cut_outline(piece))
    out = []
    for n in range(1, piece.cut_count + 1):
        mirrored = n == 2
        poly = _normalised(scale(base, xfact=-1, origin="center")) if mirrored else base
        out.append(_Copy(piece.id, n, mirrored, poly))
    return out


def _mat_size(mat: str) -> tuple[float, float]:
    try:
        return MATS[mat]
    except KeyError:
        raise ValueError(f'unknown mat "{mat}" (choose {", ".join(MATS)})') from None


def _fits(w: float, h: float, area_w: float, area_h: float) -> bool:
    return w <= area_w + _EPS and h <= area_h + _EPS


def _place(shelves: list[_Shelf], w: float, h: float, limits, gap: float):
    """Where a w x h box goes on this mat (x, y), updating the shelves, or None."""
    left, top, right, bottom = limits
    for i, shelf in enumerate(shelves):
        last = i == len(shelves) - 1
        tall_enough = h <= shelf.height + _EPS or (last and shelf.y + h <= bottom + _EPS)
        if tall_enough and shelf.x + w <= right + _EPS:
            x = shelf.x
            shelf.x += w + gap
            shelf.height = max(shelf.height, h)
            return x, shelf.y
    y = shelves[-1].y + shelves[-1].height + gap if shelves else top
    if y + h <= bottom + _EPS and left + w <= right + _EPS:
        shelves.append(_Shelf(y=y, height=h, x=left + w + gap))
        return left, y
    return None


def layout(
    pieces: list[LibraryPiece], mat: str, margin_mm: float = 1.0, gap_mm: float = 6.0
) -> list[list[Placed]]:
    """Every copy of every `cut` piece, packed onto as many mats as needed (one list per mat)."""
    mat_w, mat_h = _mat_size(mat)
    limits = (margin_mm, margin_mm, mat_w - margin_mm, mat_h - margin_mm)
    area_w, area_h = limits[2] - limits[0], limits[3] - limits[1]

    copies: list[tuple[float, _Copy]] = []  # (height as it will first be tried, copy)
    for piece in pieces:
        if piece.mode == "trace":
            continue
        piece_copies = _copies(piece)
        if not piece_copies:
            continue
        w, h = _size(piece_copies[0].polygon)
        if _fits(w, h, area_w, area_h):
            height = h
        elif _fits(h, w, area_w, area_h):
            height = w  # only fits turned, so it stands this tall
        else:
            raise DoesNotFit(piece.id, w, h, mat)
        copies.extend((height, c) for c in piece_copies)

    # Tallest first. The sort is stable: equal heights keep library order (deterministic).
    copies.sort(key=lambda hc: -hc[0])

    def try_place(c: _Copy, shelves: list[_Shelf]):
        # Printed orientation anywhere on the mat beats a turned one.
        for rotated, poly in ((False, c.polygon), (True, _rotated(c.polygon))):
            w, h = _size(poly)
            xy = _place(shelves, w, h, limits, gap_mm)
            if xy is not None:
                return rotated, translate(poly, *xy)
        return None

    mats: list[list[Placed]] = []
    shelves: list[_Shelf] = []
    for _, c in copies:
        spot = try_place(c, shelves) if mats else None
        if spot is None:  # fits nowhere on the current mat: open a new one
            mats.append([])
            shelves = []
            spot = try_place(c, shelves)
            assert spot is not None  # fit on an empty mat was checked above
        rotated, poly = spot
        mats[-1].append(Placed(c.piece_id, c.copy, c.mirrored, rotated, poly))
    return mats


def mat_svg(placed: list[Placed], mat: str) -> str:
    """One mat as a true-size SVG: canvas = cut area, one cut path per placed copy, no text."""
    mat_w, mat_h = _mat_size(mat)
    w, h = fmt_mm(mat_w), fmt_mm(mat_h)
    paths = "".join(
        f'  <path fill="none" stroke="#000000" stroke-width="0.1" '
        f'd="{polygon_path_d(p.polygon)}"/>\n'
        for p in placed
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" '
        f'viewBox="0 0 {w} {h}">\n' + paths + "</svg>\n"
    )
