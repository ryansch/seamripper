"""The piece library: one folder per pattern, one true-size SVG per piece, plus pattern.json.

Layout under the library root:
    <pattern-slug>/pattern.json
    <pattern-slug>/<size>/<piece-slug>.svg
    <pattern-slug>/<size>/preview.svg
A piece's id is `<pattern-slug>/<size>/<piece-slug>`.
"""

from __future__ import annotations

import itertools
import json
import math
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from shapely.affinity import translate
from shapely.geometry import Polygon

from seamripper.pattern import ImportedPattern
from seamripper.svg import parse_path_d, piece_svg, polygon_path_d
from seamripper.units import fmt_mm

DEFAULT_LIBRARY = Path.home() / "Documents" / "seamripper" / "Library"

MODES = ("cut", "trace")
_PREVIEW_GAP = 10.0  # mm between pieces in preview.svg
_PREVIEW_TEXT = 6.0  # mm font size for preview labels
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_PATH_D = re.compile(r'<path\b[^>]*\bd="([^"]*)"')


class LibraryError(Exception):
    pass


@dataclass
class LibraryPiece:
    id: str
    size: str
    number: str
    name: str
    cut_count: int
    mode: str
    allowance_mm: float
    page: int
    polygon: Polygon


def _normalised(poly: Polygon) -> Polygon:
    minx, miny, _, _ = poly.bounds
    return translate(poly, -minx, -miny)


def _allowance(value, where: str) -> float:
    """A stored allowance: a finite number, 0 or more."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LibraryError(f"{where} has a bad seam allowance {value!r}")
    mm = float(value)
    if not math.isfinite(mm) or mm < 0:
        raise LibraryError(f"{where} has a bad seam allowance {value!r}")
    return mm


def _entry(piece: LibraryPiece) -> dict:
    _, size, piece_slug = piece.id.split("/")
    return {
        "id": piece.id,
        "size": piece.size,
        "number": piece.number,
        "name": piece.name,
        "cut_count": piece.cut_count,
        "mode": piece.mode,
        "allowance_mm": piece.allowance_mm,
        "page": piece.page,
        "svg": f"{size}/{piece_slug}.svg",
    }


def _label(piece: LibraryPiece) -> str:
    head = f"{piece.number} {piece.name}"
    if piece.mode == "trace":
        return f"{head} · trace by hand"
    mirrored = " (1 mirrored)" if piece.cut_count == 2 else ""
    return f"{head} · cut {piece.cut_count}{mirrored}"


def _preview_svg(pieces: list[LibraryPiece]) -> str:
    """All pieces of one size, true size, left to right, each labelled above."""
    top = _PREVIEW_TEXT * 1.5
    x = 0.0
    height = top
    parts = []
    for piece in pieces:
        poly = translate(piece.polygon, x, top)
        _, _, maxx, maxy = poly.bounds
        parts.append(
            f'  <text x="{fmt_mm(x)}" y="{fmt_mm(_PREVIEW_TEXT)}" '
            f'font-family="Helvetica, Arial, sans-serif" font-size="{fmt_mm(_PREVIEW_TEXT)}">'
            f"{escape(_label(piece))}</text>\n"
            f'  <path fill="none" stroke="#000000" stroke-width="0.3" '
            f'd="{polygon_path_d(poly)}"/>\n'
        )
        label_w = len(_label(piece)) * _PREVIEW_TEXT * 0.6
        x = max(maxx, x + label_w) + _PREVIEW_GAP
        height = max(height, maxy)
    w, h = fmt_mm(max(x - _PREVIEW_GAP, 0.0)), fmt_mm(height)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" '
        f'viewBox="0 0 {w} {h}">\n' + "".join(parts) + "</svg>\n"
    )


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_previews(folder: Path, pieces: list[LibraryPiece]) -> None:
    for size in dict.fromkeys(p.size for p in pieces):
        (folder / size / "preview.svg").write_text(
            _preview_svg([p for p in pieces if p.size == size]), encoding="utf-8"
        )


def _read_json(folder: Path) -> dict:
    path = folder / "pattern.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LibraryError(f"{path} is not a valid pattern file: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("pieces"), list):
        raise LibraryError(f"{path} is not a valid pattern file: no pieces list")
    return data


def _load_pattern(folder: Path) -> tuple[dict, list[LibraryPiece]]:
    data = _read_json(folder)
    pieces = []
    for entry in data["pieces"]:
        try:
            svg_path = folder / entry["svg"]
            match = _PATH_D.search(svg_path.read_text(encoding="utf-8"))
            if match is None:
                raise ValueError(f"no path in {svg_path}")
            pieces.append(
                LibraryPiece(
                    id=str(entry["id"]),
                    size=str(entry["size"]),
                    number=str(entry["number"]),
                    name=str(entry["name"]),
                    cut_count=int(entry["cut_count"]),
                    mode=str(entry["mode"]),
                    allowance_mm=_allowance(entry["allowance_mm"], str(entry["id"])),
                    page=int(entry["page"]),
                    polygon=parse_path_d(match.group(1)),
                )
            )
        except (OSError, KeyError, TypeError, ValueError) as e:
            raise LibraryError(f"{folder / 'pattern.json'} has a bad piece entry: {e}") from e
        if pieces[-1].mode not in MODES:
            raise LibraryError(f'{pieces[-1].id} has unknown mode "{pieces[-1].mode}"')
    return data, pieces


def _pattern_folders(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        (d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")),
        key=lambda d: d.name,
    )


def save_pattern(root: Path, pattern: ImportedPattern) -> list[LibraryPiece]:
    """Write (or replace) one pattern's folder. Keeps allowance and mode for surviving ids."""
    if not _SLUG.fullmatch(pattern.slug):
        raise LibraryError(
            f'"{pattern.slug}" is not a valid pattern name '
            "(lowercase letters, digits, '.', '_' and '-', starting with a letter or digit)"
        )
    root.mkdir(parents=True, exist_ok=True)
    final = root / pattern.slug
    previous: dict[str, dict] = {}
    if (final / "pattern.json").exists():
        previous = {e.get("id"): e for e in _read_json(final)["pieces"] if isinstance(e, dict)}

    pieces = []
    for p in pattern.pieces:
        pid = f"{pattern.slug}/{p.size}/{p.slug}"
        old = previous.get(pid, {})
        pieces.append(
            LibraryPiece(
                id=pid,
                size=p.size,
                number=p.number,
                name=p.name,
                cut_count=p.cut_count,
                mode=old["mode"] if old.get("mode") in MODES else p.mode,
                allowance_mm=_allowance(old["allowance_mm"], pid) if "allowance_mm" in old else 0.0,
                page=p.page,
                polygon=_normalised(p.polygon),
            )
        )
    ids = [p.id for p in pieces]
    if len(set(ids)) != len(ids):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        raise LibraryError(f"pattern has more than one piece with id {', '.join(dupes)}")

    tmp = Path(tempfile.mkdtemp(dir=root, prefix=f".{pattern.slug}.new-"))
    old_aside = None
    try:
        for piece in pieces:
            path = tmp / _entry(piece)["svg"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(piece_svg(piece.polygon), encoding="utf-8")
        _write_previews(tmp, pieces)
        _write_json(
            tmp / "pattern.json",
            {
                "title": pattern.title,
                "source_sha256": pattern.source_sha256,
                "pieces": [_entry(p) for p in pieces],
            },
        )
        if final.exists():
            old_aside = Path(tempfile.mkdtemp(dir=root, prefix=f".{pattern.slug}.old-"))
            os.rmdir(old_aside)
            os.rename(final, old_aside)
        os.rename(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        if old_aside is not None and old_aside.exists() and not final.exists():
            os.rename(old_aside, final)  # put the old pattern back
        raise
    if old_aside is not None:
        shutil.rmtree(old_aside, ignore_errors=True)
    return pieces


def load_all(root: Path) -> list[LibraryPiece]:
    """Every piece, patterns sorted by slug, pieces in pattern.json order."""
    pieces = []
    for folder in _pattern_folders(root):
        if (folder / "pattern.json").exists():
            pieces.extend(_load_pattern(folder)[1])
    return pieces


def _matches(query_parts: list[str], id_parts: list[str]) -> bool:
    return any(
        all(q in id_parts[i] for q, i in zip(query_parts, chosen, strict=True))
        for chosen in itertools.combinations(range(len(id_parts)), len(query_parts))
    )


def _query_parts(query: str) -> list[str]:
    parts = query.lower().split("/")
    if not 1 <= len(parts) <= 3 or any(not p for p in parts):
        raise LibraryError(f'"{query}" is not a valid selection (1 to 3 parts joined by /)')
    return parts


def select(root: Path, queries: list[str]) -> list[LibraryPiece]:
    """Pieces matching any query, in library order. A query matching nothing is an error."""
    pieces = load_all(root)
    parsed = [(q, _query_parts(q)) for q in queries]
    chosen: set[str] = set()
    for query, parts in parsed:
        hits = [p.id for p in pieces if _matches(parts, p.id.lower().split("/"))]
        if not hits:
            raise LibraryError(f'no piece matches "{query}"')
        chosen.update(hits)
    return [p for p in pieces if p.id in chosen]


def _update(root: Path, queries: list[str], field: str, value) -> list[LibraryPiece]:
    selected = select(root, queries)
    ids = {p.id for p in selected}
    for folder in _pattern_folders(root):
        if not any(i.startswith(f"{folder.name}/") for i in ids):
            continue
        data, pieces = _load_pattern(folder)
        for entry in data["pieces"]:
            if entry["id"] in ids:
                entry[field] = value
        for piece in pieces:
            if piece.id in ids:
                setattr(piece, field, value)
        _write_json(folder / "pattern.json", data)
        _write_previews(folder, pieces)
    for piece in selected:
        setattr(piece, field, value)
    return selected


def set_allowance(root: Path, queries: list[str], mm: float) -> list[LibraryPiece]:
    mm = float(mm)
    if not math.isfinite(mm) or mm < 0:
        raise LibraryError(f"seam allowance must be 0 or more, not {fmt_mm(mm)} mm")
    return _update(root, queries, "allowance_mm", mm)


def set_mode(root: Path, queries: list[str], mode: str) -> list[LibraryPiece]:
    if mode not in MODES:
        raise LibraryError(f'mode must be "cut" or "trace", not "{mode}"')
    return _update(root, queries, "mode", mode)
