"""Command-line entry point for seamripper."""

import argparse
import dataclasses
import os
import re
import sys
import tomllib
import unicodedata
from pathlib import Path

import pikepdf

from seamripper import library, settings
from seamripper.bridge_client import BridgeClient, BridgeError
from seamripper.calibration import calibration_svg
from seamripper.layout import MATS, DoesNotFit, cut_outline, layout, mat_svg
from seamripper.library import LibraryError, LibraryPiece
from seamripper.testsquare import TestSquareError
from seamripper.units import fmt_mm
from seamripper.vector import PatternError, read_pattern


class _Stop(Exception):
    """An expected failure: printed as `seamripper: <message>`, exit code 2."""


POLL_S = 0.5
SEND_WAIT_S = 120
SCAN_WAIT_S = 360
SETUP_HINT = 'Run "seamripper cutter setup".'
INTERRUPTED = 130  # the shell's exit code for Ctrl-C
MAX_FCM = 8 * 1024 * 1024
MAYBE_SENT = "The cutter may have received that mat. Check its screen before sending it again."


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

    def with_bridge(sub: argparse.ArgumentParser) -> argparse.ArgumentParser:
        sub.add_argument(
            "--bridge",
            metavar="URL",
            help="cutter bridge address for this run (default: the saved one); "
            "setup uses --url instead",
        )
        return sub

    cutter = with_bridge(
        subparsers.add_parser("cutter", help="show the cutter's state, or set up the bridge")
    )
    cutter_commands = cutter.add_subparsers(dest="cutter_command")
    setup = cutter_commands.add_parser(
        "setup", help="save the bridge address and this laptop's token"
    )
    setup.add_argument("--url", metavar="URL", help="cutter bridge address")
    setup.add_argument("--token", metavar="TOKEN", help='token from "seamripper-bridge add-laptop"')

    send = with_bridge(subparsers.add_parser("send", help="send a cut file to the cutter"))
    send.add_argument("file", type=Path, metavar="FILE", help="ScanNCut cut file (.fcm)")
    send.add_argument("--force", action="store_true", help="send even if it was just sent")
    send.add_argument("--name", help="name shown for the job (default: the file name)")

    scan = with_bridge(subparsers.add_parser("scan", help="scan a mat on the cutter"))
    scan.add_argument("--mat", required=True, choices=list(MATS))
    scan.add_argument("--dpi", type=int, default=300, metavar="N", help="resolution (default: 300)")
    scan.add_argument("--out", required=True, type=Path, metavar="PATH", help="PNG file to write")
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


def _load_settings(damaged_ok: bool = False) -> settings.Settings:
    path = settings.CONFIG_PATH
    try:
        return settings.load(path)
    except tomllib.TOMLDecodeError as e:
        if damaged_ok:
            return settings.Settings()
        raise _Stop(f"The cutter settings file is damaged: {path}. {SETUP_HINT}") from e
    except OSError as e:
        raise _Stop(f"cannot read {e.filename or path}: {e.strerror or e}") from e


def _client(bridge: str | None) -> BridgeClient:
    """A client for this laptop; stops before any request if it has no token yet."""
    saved = _load_settings()
    if not saved.token:
        raise _Stop(f"This laptop isn't set up for the cutter yet. {SETUP_HINT}")
    return BridgeClient(bridge or saved.bridge_url, saved.token)


def show_cutter(bridge: str | None) -> int:
    state = _client(bridge).cutter()
    if not state["connected"]:
        print("Cutter: not connected. Check that it's switched on.")
        return 0
    ready = {True: "ready", False: "not ready"}.get(state["ready"], "ready unknown")
    print(f"Cutter: connected, {ready}")
    usb = state.get("usb") or {}
    identity = state.get("identity") or {}
    parts = [usb.get("product")]
    if identity.get("a1") is not None:
        parts.append(f"serial {identity['a1']}")
    if identity.get("firmware") is not None:
        parts.append(f"firmware {identity['firmware']}")
    parts = [p for p in parts if p]
    if parts:
        print(f"Machine: {', '.join(parts)}")
    if state["busy"]:
        print("Busy: a job is running.")
    return 0


def setup_cutter(url: str | None, token: str | None) -> int:
    current = _load_settings(damaged_ok=True)  # setup is how a damaged file gets replaced
    try:
        if url is None:
            url = input(f"Bridge address [{current.bridge_url}]: ").strip() or current.bridge_url
        if token is None:
            token = input('Token from "seamripper-bridge add-laptop": ').strip()
    except EOFError as e:
        raise _Stop(f"setup needs a bridge address and a token. {SETUP_HINT}") from e
    if not token:
        raise _Stop('Setup needs the token from "seamripper-bridge add-laptop".')
    new = settings.Settings(url, token)
    path = settings.CONFIG_PATH
    try:
        settings.save(new, path)
    except ValueError as e:
        raise _Stop(str(e)) from e
    except OSError as e:
        raise _Stop(f"cannot write {e.filename or path}: {e.strerror or e}") from e
    try:
        state = BridgeClient(new.bridge_url, new.token).cutter()
    except BridgeError:
        print("Saved.")
        raise
    answer = "cutter connected" if state.get("connected") else "cutter not connected"
    print(f"Saved. The bridge answered: {answer}")
    return 0


def _ask_to_resend() -> bool:
    try:
        answer = input("That mat was already sent. Send it again anyway? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def send_file(path: Path, name: str | None, force: bool, bridge: str | None) -> int:
    client = _client(bridge)
    try:
        data = path.read_bytes()
    except FileNotFoundError as e:
        raise _Stop(f"no such file: {path}") from e
    except OSError as e:
        raise _Stop(f"cannot read {path}: {e.strerror or e}") from e
    if len(data) > MAX_FCM:
        raise _Stop("That cut file is too big to send (over 8 MB).")
    if not data.startswith(b"#FCM"):
        raise _Stop("That isn't a ScanNCut cut file (.fcm).")
    if name is None or not _visible(name):
        name = path.stem
    print(f'Sending "{name}"…', flush=True)
    try:
        job = client.start_send(data, name, force=force)
    except BridgeError as e:
        if e.code != "already_sent" or force:
            raise
        if not sys.stdin.isatty():
            raise _Stop(f"{e.message}\nUse --force to send it again.") from e
        if not _ask_to_resend():
            print("Not sent.")
            return 1
        job = client.start_send(data, name, force=True)
    try:
        client.wait(job, SEND_WAIT_S, poll_s=POLL_S)
    except BridgeError as e:
        if e.code == "not_found":  # bobbin restarted and forgot the job mid-send
            raise _Stop(MAYBE_SENT) from e
        raise
    except KeyboardInterrupt:
        print(
            "Stopped waiting. The cutter may still get that mat; "
            "check its screen before sending it again.",
            file=sys.stderr,
        )
        return INTERRUPTED
    print(f'sent "{name}" to the cutter — press Start on the machine')
    return 0


def _visible(name: str) -> bool:
    """Whether a name has anything to show once control characters are taken out."""
    return bool("".join(c for c in name if unicodedata.category(c)[0] != "C").strip())


def scan_mat(mat: str, dpi: int, out: Path, bridge: str | None) -> int:
    client = _client(bridge)
    _check_folder(out.parent)
    print(f"Scanning the {mat} mat at {dpi} dpi…", flush=True)
    job = client.start_scan(mat, dpi)
    try:
        job = client.wait(job, SCAN_WAIT_S, poll_s=POLL_S)
    except KeyboardInterrupt:
        print("Stopped waiting. The scan may still finish on the cutter.", file=sys.stderr)
        return INTERRUPTED
    try:
        client.save_scan(job["id"], out)
    except OSError as e:  # BridgeError isn't an OSError: only the file write lands here
        raise _Stop(f"cannot write {e.filename or out}: {e.strerror or e}") from e
    print(f"Saved a {job['width_px']} x {job['height_px']} scan to {out}")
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
            case "cutter" if args.cutter_command == "setup":
                return setup_cutter(args.url, args.token)
            case "cutter":
                return show_cutter(args.bridge)
            case "send":
                return send_file(args.file, args.name, args.force, args.bridge)
            case "scan":
                return scan_mat(args.mat, args.dpi, args.out, args.bridge)
    except KeyboardInterrupt:
        if args.command not in ("cutter", "send", "scan"):
            raise
        print("Stopped.", file=sys.stderr)
        return INTERRUPTED
    except BridgeError as e:
        hint = f" {SETUP_HINT}" if e.code == "unauthorized" else ""
        print(f"seamripper: {e.message}{hint}", file=sys.stderr)
        return 2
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
