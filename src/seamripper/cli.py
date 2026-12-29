"""Command-line entry point for seamripper."""

import argparse
import sys
from pathlib import Path

from seamripper.calibration import calibration_svg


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
    return parser


def calibrate(out: Path) -> int:
    if not out.parent.exists():
        print(f"seamripper: folder does not exist: {out.parent}", file=sys.stderr)
        return 2
    if not out.parent.is_dir():
        print(f"seamripper: not a folder: {out.parent}", file=sys.stderr)
        return 2
    try:
        out.write_text(calibration_svg(), encoding="utf-8")
    except OSError as e:
        print(f"seamripper: cannot write {out}: {e.strerror}", file=sys.stderr)
        return 2
    print(f"wrote {out} (100 x 100 mm square)")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # "calibrate" is the only subcommand, and argparse requires one.
    return calibrate(args.out)
