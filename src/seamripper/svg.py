"""SVG path text for pieces: true size, millimetres, 0.01 mm precision."""

from __future__ import annotations

from shapely.affinity import translate
from shapely.geometry import Polygon

from seamripper.units import fmt_mm


def _ring_d(coords) -> str:
    pts = list(coords)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    head = f"M {fmt_mm(pts[0][0])} {fmt_mm(pts[0][1])}"
    rest = "".join(f" L {fmt_mm(x)} {fmt_mm(y)}" for x, y in pts[1:])
    return f"{head}{rest} Z"


def polygon_path_d(poly: Polygon) -> str:
    """`M x y L … Z` for the exterior, then one subpath per hole."""
    rings = [poly.exterior, *poly.interiors]
    return " ".join(_ring_d(r.coords) for r in rings)


def parse_path_d(d: str) -> Polygon:
    """Inverse of `polygon_path_d` (our own output only: M, L, Z with absolute numbers)."""
    rings: list[list[tuple[float, float]]] = []
    tokens = d.split()
    i = 0
    current: list[tuple[float, float]] | None = None
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("M", "L"):
            if i + 2 >= len(tokens):
                raise ValueError(f"truncated path data: {d!r}")
            point = (float(tokens[i + 1]), float(tokens[i + 2]))
            if tok == "M":
                current = [point]
            elif current is None:
                raise ValueError(f"path data does not start with M: {d!r}")
            else:
                current.append(point)
            i += 3
        elif tok == "Z":
            if current is None:
                raise ValueError(f"Z without a subpath: {d!r}")
            rings.append(current)
            current = None
            i += 1
        else:
            raise ValueError(f"unexpected path token {tok!r}")
    if current is not None or not rings:
        raise ValueError(f"path data is not closed: {d!r}")
    return Polygon(rings[0], rings[1:])


def piece_svg(poly: Polygon) -> str:
    """One piece as a standalone true-size SVG, moved so its bbox starts at (0, 0)."""
    minx, miny, maxx, maxy = poly.bounds
    moved = translate(poly, -minx, -miny)
    w, h = fmt_mm(maxx - minx), fmt_mm(maxy - miny)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" '
        f'viewBox="0 0 {w} {h}">\n'
        f'  <path fill="none" stroke="#000000" stroke-width="0.1" d="{polygon_path_d(moved)}"/>\n'
        "</svg>\n"
    )
