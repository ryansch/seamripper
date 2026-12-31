"""Command-line entry point for seamripper."""

import argparse
import dataclasses
import os
import re
import sys
from pathlib import Path

import pikepdf

from seamripper import library
from seamripper.calibration import calibration_svg
from seamripper.jobuko import PatternError, read_pattern
from seamripper.layout import MATS, DoesNotFit, cut_outline, layout, mat_svg
from seamripper.library import LibraryError, LibraryPiece
from seamripper.testsquare import TestSquareError
from seamripper.units import fmt_mm


class _Stop(Exception):
    """An expected failure: printed as `seamripper: <message>`, exit code 2."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="seamripper",
        description="Turn PDF sewing patterns into ScanNCut cut files.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    calibrate = subparsers.add_parser(
        "calibrate", help="write a 100 x 100 mm calibration square SVG"
    )
    calibrate.add_argument(
        "--out", required=True, type=Path, metavar="PATH", help="SVG file to write"
    )

    def with_library(sub: argparse.ArgumentParser) -> argparse.ArgumentParser:
        sub.add_argument(
            "--library",
            type=Path,
            default=library.DEFAULT_LIBRARY,
            metavar="PATH",
            help=f"piece library folder (default: {library.DEFAULT_LIBRARY})",
        )
        return sub

    imp = with_library(
        subparsers.add_parser("import", help="check a pattern PDF and save its pieces")
    )
    imp.add_argument("pdf", type=Path, metavar="PDF", help="pattern PDF to import")
    imp.add_argument(
        "--name", metavar="SLUG", help="pattern name in the library (default: from the filename)"
    )

    pieces = with_library(subparsers.add_parser("pieces", help="list pieces in the library"))
    pieces.add_argument("queries", nargs="*", metavar="QUERY", help="only pieces matching these")

    allowance = with_library(
        subparsers.add_parser("allowance", help="set the seam allowance of pieces")
    )
    allowance.add_argument("queries", nargs="+", metavar="QUERY")
    allowance.add_argument(
        "--mm", required=True, type=float, metavar="N", help="millimetres (0 means included)"
    )

    mode = with_library(subparsers.add_parser("mode", help="cut pieces or trace them by hand"))
    mode.add_argument("queries", nargs="+", metavar="QUERY")
    mode.add_argument("--set", required=True, choices=library.MODES, dest="mode")

    cut = with_library(subparsers.add_parser("cut", help="lay pieces out on mats as SVG files"))
    cut.add_argument("queries", nargs="+", metavar="QUERY")
    cut.add_argument("--mat", required=True, choices=list(MATS))
    cut.add_argument(
        "--out",
        required=True,
        type=Path,
        metavar="PATH",
        help="SVG file to write (PATH-1.svg, PATH-2.svg, ... for several mats)",
    )
    return parser


def _check_folder(folder: Path) -> None:
    if not folder.exists():
        raise _Stop(f"folder does not exist: {folder}")
    if not folder.is_dir():
        raise _Stop(f"not a folder: {folder}")


def calibrate(out: Path) -> int:
    _check_folder(out.parent)
    try:
        out.write_text(calibration_svg(), encoding="utf-8")
    except OSError as e:
        raise _Stop(f"cannot write {out}: {e.strerror}") from e
    print(f"wrote {out} (100 x 100 mm square)")
    return 0


def default_slug(filename: str) -> str:
    """The library name for a PDF: its lower-cased stem, non-alphanumeric runs as "-"."""
    return re.sub(r"[^a-z0-9]+", "-", Path(filename).stem.lower()).strip("-")


def _how(piece: LibraryPiece) -> str:
    if piece.mode == "trace":
        return "trace by hand"
    if piece.cut_count == 2:
        return "cut 2 (1 mirrored)"
    return f"cut {piece.cut_count}"


def _allowance(piece: LibraryPiece) -> str:
    if piece.allowance_mm == 0:
        return "allowance included"
    return f"allowance {fmt_mm(piece.allowance_mm)} mm"


def _dims(piece: LibraryPiece) -> str:
    """The piece's size as it will be cut: after its seam allowance."""
    minx, miny, maxx, maxy = cut_outline(piece).bounds
    return f"{fmt_mm(maxx - minx)} x {fmt_mm(maxy - miny)} mm"


def _smallest_mat(piece: LibraryPiece) -> str:
    one = dataclasses.replace(piece, mode="cut", cut_count=1)
    for mat in MATS:
        try:
            layout([one], mat)
        except DoesNotFit:
            continue
        return mat
    return "too big"


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 1)]
    return ["  ".join(c.ljust(w) for c, w in zip(r, widths)) + "  " + r[-1] for r in rows]


def import_pdf(pdf: Path, name: str | None, root: Path) -> int:
    slug = name if name is not None else default_slug(pdf.name)
    try:
        pattern = read_pattern(pdf, slug)
    except FileNotFoundError as e:
        raise _Stop(f"no such file: {pdf}") from e
    except OSError as e:
        raise _Stop(f"cannot read {pdf}: {e.strerror}") from e
    except pikepdf.PdfError as e:
        raise _Stop(f"cannot read {pdf} as a PDF: {e}") from e
    pieces = library.save_pattern(root, pattern)

    pages = sorted({c.page for c in pattern.checks})
    print(
        f"{pattern.title}: {len(pattern.sizes)} sizes, {len(pieces)} pieces "
        f"(test squares OK on {len(pages)} pages)"
    )
    for page in pages:
        found = ", ".join(
            f"{c.label} measures {fmt_mm(c.measured_mm)} mm"
            for c in pattern.checks
            if c.page == page
        )
        print(f"  page {page + 1}: {found}")
    for line in pattern.ignored:
        print(line)
    rows = [["size", "piece", "cut", "size (mm)", "fits"]]
    rows += [[p.size, f"{p.number} {p.name}", _how(p), _dims(p), _smallest_mat(p)] for p in pieces]
    for line in _table(rows):
        print(line)
    print(f"saved {len(pieces)} pieces to {root / pattern.slug}")
    return 0


def list_pieces(queries: list[str], root: Path) -> int:
    pieces = library.select(root, queries) if queries else library.load_all(root)
    if not pieces:
        print(f"no pieces in {root}")
        return 0
    for line in _table([[p.id, _how(p), _allowance(p), _dims(p)] for p in pieces]):
        print(line)
    return 0


def set_allowance(queries: list[str], mm: float, root: Path) -> int:
    for piece in library.set_allowance(root, queries, mm):
        print(f"{piece.id}: {_allowance(piece)}")
    return 0


def set_mode(queries: list[str], mode: str, root: Path) -> int:
    for piece in library.set_mode(root, queries, mode):
        print(f"{piece.id}: {_how(piece)}")
    return 0


def cut(queries: list[str], mat: str, out: Path, root: Path) -> int:
    if out.suffix != ".svg":
        raise _Stop(f"the cut file must end in .svg: {out}")
    _check_folder(out.parent)
    pieces = library.select(root, queries)
    mats = layout(pieces, mat)  # DoesNotFit stops here, before any file is touched
    if not mats:
        raise _Stop("nothing to cut: every selected piece is traced by hand")

    print(f"{len(pieces)} pieces selected:")
    for p in pieces:
        print(f"  {p.id}: {_how(p)}" + (", skipped" if p.mode == "trace" else ""))

    stem = out.stem
    paths = (
        [out]
        if len(mats) == 1
        else [out.with_name(f"{stem}-{n}.svg") for n in range(1, len(mats) + 1)]
    )
    for path, placed in zip(paths, mats, strict=True):
        try:
            path.write_text(mat_svg(placed, mat), encoding="utf-8")
        except OSError as e:
            raise _Stop(f"cannot write {path}: {e.strerror}") from e
        print(f"wrote {path} ({mat} mat):")
        for p in placed:
            notes = [n for n, on in (("mirrored", p.mirrored), ("turned 90°", p.rotated)) if on]
            print(f"  {p.piece_id} copy {p.copy}" + (f" ({', '.join(notes)})" if notes else ""))

    ours = re.compile(rf"{re.escape(stem)}(-\d+)?\.svg")
    written = {p.name for p in paths}
    for old in sorted(out.parent.iterdir()):
        if ours.fullmatch(old.name) and old.name not in written and old.is_file():
            try:
                old.unlink()
            except OSError as e:
                raise _Stop(f"cannot remove {old}: {e.strerror}") from e
            print(f"removed {old}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        match args.command:
            case "calibrate":
                return calibrate(args.out)
            case "import":
                return import_pdf(args.pdf, args.name, args.library)
            case "pieces":
                return list_pieces(args.queries, args.library)
            case "allowance":
                return set_allowance(args.queries, args.mm, args.library)
            case "mode":
                return set_mode(args.queries, args.mode, args.library)
            case "cut":
                return cut(args.queries, args.mat, args.out, args.library)
    except (_Stop, PatternError, TestSquareError, LibraryError, DoesNotFit) as e:
        print(f"seamripper: {e}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        # stdout was closed early (e.g. piped into `head`): not an error worth a message.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass  # stdout has no file descriptor (e.g. captured)
        return 1
    except OSError as e:  # the library (or cut's folder) can't be read or written
        verb = "read" if args.command in ("pieces", "cut") else "write"
        where = e.filename
        if where is None:
            where = getattr(args, "library", None) or getattr(args, "out", "")
        print(f"seamripper: cannot {verb} {where}: {e.strerror or e}", file=sys.stderr)
        return 2
    raise AssertionError(f"unhandled command {args.command}")
