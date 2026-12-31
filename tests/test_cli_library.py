import json
import re

import pytest
from goosegen import make_goose_pdf, square_pair, text
from pdfgen import make_pdf

from seamripper import cli, library
from seamripper.cli import build_parser, default_slug, main

BODY = "goose/15in/1-body"
HEADING = text((28.0, 50.0), "15\\224 / 38 cm")


@pytest.fixture(scope="module")
def pdf(tmp_path_factory):
    return make_goose_pdf(tmp_path_factory.mktemp("pdf") / "Letter Goose.pdf")


@pytest.fixture
def lib(tmp_path):
    return tmp_path / "Library"


@pytest.fixture
def imported(pdf, lib, capsys):
    assert main(["import", str(pdf), "--name", "goose", "--library", str(lib)]) == 0
    capsys.readouterr()
    return lib


def run(capsys, *argv):
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- import ---------------------------------------------------------------


def test_import_saves_pattern(pdf, lib, capsys):
    code, out, err = run(capsys, "import", str(pdf), "--library", str(lib))
    assert code == 0, err
    assert (lib / "letter-goose" / "pattern.json").exists()
    assert len(library.load_all(lib)) == 4
    assert out.strip().endswith(f"saved 4 pieces to {lib / 'letter-goose'}")


def test_import_output(pdf, lib, capsys):
    code, out, _ = run(capsys, "import", str(pdf), "--name", "goose", "--library", str(lib))
    assert code == 0
    assert "2 sizes, 4 pieces (test squares OK on 3 pages)" in out
    assert "page 1: 1 x 1 cm measures 10 mm, 1 x 1 inch measures 25.4 mm" in out
    assert "15in" in out and "18.5in" in out
    body = next(r for r in out.splitlines() if "1 BODY" in r)
    assert body.startswith("15in")
    assert "cut 2 (1 mirrored)" in body
    assert "90 x 170 mm" in body
    assert body.rstrip().endswith("12x12")
    leg = next(r for r in out.splitlines() if "3 LEG" in r)
    assert "trace by hand" in leg
    beak = next(r for r in out.splitlines() if "2A BEAK" in r)
    assert "cut 1 " in beak


def test_import_mat_column_uses_kept_allowance(pdf, imported, capsys):
    assert main(["allowance", BODY, "--mm", "70", "--library", str(imported)]) == 0
    capsys.readouterr()
    code, out, _ = run(capsys, "import", str(pdf), "--name", "goose", "--library", str(imported))
    assert code == 0
    body = next(r for r in out.splitlines() if "1 BODY" in r)
    assert re.search(r"229\.9\d x 309\.9\d mm", body)  # round joins, polygonised
    assert body.rstrip().endswith("12x24")


def test_import_too_big_for_any_mat(pdf, imported, capsys):
    assert main(["allowance", BODY, "--mm", "250", "--library", str(imported)]) == 0
    capsys.readouterr()
    _, out, _ = run(capsys, "import", str(pdf), "--name", "goose", "--library", str(imported))
    body = next(r for r in out.splitlines() if "1 BODY" in r)
    assert body.rstrip().endswith("too big")


def test_import_scaled_squares_fails(tmp_path, lib, capsys):
    bad = make_goose_pdf(tmp_path / "scaled.pdf", scale_square=1.05)
    code, _, err = run(capsys, "import", str(bad), "--library", str(lib))
    assert code == 2
    assert err.startswith("seamripper: page 1")
    assert "Traceback" not in err
    assert not lib.exists() or not list(lib.iterdir())


def test_import_with_no_pieces_leaves_pattern_untouched(tmp_path, imported, capsys):
    before = (imported / "goose" / "pattern.json").read_bytes()
    empty = make_pdf(tmp_path / "empty.pdf", [HEADING + square_pair(1.0)])
    code, _, err = run(capsys, "import", str(empty), "--name", "goose", "--library", str(imported))
    assert code == 2
    assert err == "seamripper: no pieces found\n"
    assert (imported / "goose" / "pattern.json").read_bytes() == before
    assert len(library.load_all(imported)) == 4


def test_import_library_is_a_file(pdf, tmp_path, capsys):
    not_a_folder = tmp_path / "Library"
    not_a_folder.write_text("")
    code, _, err = run(capsys, "import", str(pdf), "--library", str(not_a_folder))
    assert code == 2
    assert err.startswith(f"seamripper: cannot write {not_a_folder}: ")
    assert "Traceback" not in err


def test_import_missing_pdf(tmp_path, lib, capsys):
    code, _, err = run(capsys, "import", str(tmp_path / "nope.pdf"), "--library", str(lib))
    assert code == 2
    assert err.startswith("seamripper: ")
    assert "nope.pdf" in err


def test_import_not_a_pdf(tmp_path, lib, capsys):
    junk = tmp_path / "junk.pdf"
    junk.write_text("hello")
    code, _, err = run(capsys, "import", str(junk), "--library", str(lib))
    assert code == 2
    assert err.startswith("seamripper: ")
    assert "Traceback" not in err


def test_import_bad_name(pdf, lib, capsys):
    code, _, err = run(capsys, "import", str(pdf), "--name", "Bad Name", "--library", str(lib))
    assert code == 2
    assert "not a valid pattern name" in err


@pytest.mark.parametrize(
    ("filename", "slug"),
    [
        ("Letter Goose Pattern by A Maker.pdf", "letter-goose-pattern-by-a-maker"),
        ("--Goose__v2!.pdf", "goose-v2"),
        ("goose.1.pdf", "goose-1"),
        ("!!!.pdf", ""),
    ],
)
def test_default_slug(filename, slug):
    assert default_slug(filename) == slug


def test_library_defaults_to_documents():
    for argv in (["import", "x.pdf"], ["pieces"], ["mode", "q", "--set", "cut"]):
        assert build_parser().parse_args(argv).library == library.DEFAULT_LIBRARY


# --- pieces, allowance, mode ----------------------------------------------


def test_pieces_lists_all(imported, capsys):
    code, out, _ = run(capsys, "pieces", "--library", str(imported))
    assert code == 0
    lines = out.strip().splitlines()
    ids = [line.split()[0] for line in lines]
    assert ids == [
        "goose/15in/1-body",
        "goose/15in/2a-beak",
        "goose/15in/3-leg",
        "goose/18.5in/2a-beak",
    ]
    assert "cut 2 (1 mirrored)" in lines[0]
    assert "trace by hand" in lines[2]
    assert "allowance included" in lines[0]
    assert "90 x 170 mm" in lines[0]


def test_pieces_query(imported, capsys):
    code, out, _ = run(capsys, "pieces", "beak", "--library", str(imported))
    assert code == 0
    assert [line.split()[0] for line in out.strip().splitlines()] == [
        "goose/15in/2a-beak",
        "goose/18.5in/2a-beak",
    ]


def test_pieces_empty_library(lib, capsys):
    code, out, _ = run(capsys, "pieces", "--library", str(lib))
    assert code == 0
    assert out == f"no pieces in {lib}\n"


def test_allowance(imported, capsys):
    code, out, _ = run(capsys, "allowance", "15in/2a", "--mm", "5", "--library", str(imported))
    assert code == 0
    assert out == "goose/15in/2a-beak: allowance 5 mm\n"
    _, out, _ = run(capsys, "pieces", "15in/2a", "--library", str(imported))
    assert "allowance 5 mm" in out


def test_allowance_library_is_a_file(tmp_path, capsys):
    not_a_folder = tmp_path / "Library"
    not_a_folder.write_text("")
    code, _, err = run(capsys, "allowance", "body", "--mm", "5", "--library", str(not_a_folder))
    assert code == 2
    assert err.startswith("seamripper: ")


def test_allowance_unwritable_pattern_folder(imported, capsys, monkeypatch):
    def denied(src, dst):
        raise PermissionError(13, "Permission denied", str(src))

    monkeypatch.setattr("seamripper.library.os.replace", denied)
    code, _, err = run(capsys, "allowance", "body", "--mm", "5", "--library", str(imported))
    tmp = imported / "goose" / ".pattern.json.tmp"
    assert code == 2
    assert err == f"seamripper: cannot write {tmp}: Permission denied\n"


def test_allowance_zero_means_included(imported, capsys):
    run(capsys, "allowance", "15in/2a", "--mm", "5", "--library", str(imported))
    code, out, _ = run(capsys, "allowance", "15in/2a", "--mm", "0", "--library", str(imported))
    assert code == 0
    assert out == "goose/15in/2a-beak: allowance included\n"


def test_allowance_negative(imported, capsys):
    code, _, err = run(capsys, "allowance", "15in/2a", "--mm=-1", "--library", str(imported))
    assert code == 2
    assert err.startswith("seamripper: seam allowance must be 0 or more")


def test_mode(imported, capsys):
    code, out, _ = run(capsys, "mode", "leg", "--set", "cut", "--library", str(imported))
    assert code == 0
    assert out == "goose/15in/3-leg: cut 2 (1 mirrored)\n"
    code, out, _ = run(capsys, "mode", "leg", "--set", "trace", "--library", str(imported))
    assert out == "goose/15in/3-leg: trace by hand\n"


def test_unknown_query(imported, capsys):
    code, _, err = run(capsys, "mode", "wing", "--set", "cut", "--library", str(imported))
    assert code == 2
    assert err == 'seamripper: no piece matches "wing"\n'


# --- cut ------------------------------------------------------------------


def cut(capsys, lib, out, *queries, mat="12x24"):
    return run(capsys, "cut", *queries, "--mat", mat, "--out", str(out), "--library", str(lib))


def test_cut_one_mat(imported, tmp_path, capsys):
    out = tmp_path / "out" / "goose.svg"
    out.parent.mkdir()
    code, stdout, err = cut(capsys, imported, out, "15in")
    assert code == 0, err
    assert sorted(p.name for p in out.parent.iterdir()) == ["goose.svg"]
    # body x2 and the beak; the traced leg is skipped
    assert out.read_text().count("<path") == 3
    assert "goose/15in/3-leg: trace by hand, skipped" in stdout
    assert f"wrote {out} (12x24 mat):" in stdout
    assert "goose/15in/1-body copy 2 (mirrored)" in stdout


def test_cut_several_mats_and_stale_files(imported, tmp_path, capsys):
    out = tmp_path / "goose.svg"
    decoys = ["goose-notes.svg", "goosey.svg", "goose-1.txt", "other.svg", "goose-.svg"]
    for name in decoys:
        (tmp_path / name).write_text("keep")
    out.write_text("old single")
    run(capsys, "allowance", BODY, "--mm", "50", "--library", str(imported))

    code, stdout, err = cut(capsys, imported, out, "15in", mat="12x12")
    assert code == 0, err
    assert not out.exists()  # stale single-mat file
    assert (tmp_path / "goose-1.svg").exists() and (tmp_path / "goose-2.svg").exists()
    assert f"removed {out}" in stdout
    (tmp_path / "goose-3.svg").write_text("older run")

    code, stdout, err = cut(capsys, imported, out, "15in/2a", mat="12x12")
    assert code == 0, err
    assert out.read_text().count("<path") == 1
    for n in (1, 2, 3):
        assert not (tmp_path / f"goose-{n}.svg").exists()
        assert f"removed {tmp_path / f'goose-{n}.svg'}" in stdout
    for name in decoys:
        assert (tmp_path / name).read_text() == "keep"


def test_cut_prints_every_match(imported, tmp_path, capsys):
    code, stdout, _ = cut(capsys, imported, tmp_path / "b.svg", "beak")
    assert code == 0
    assert "goose/15in/2a-beak" in stdout and "goose/18.5in/2a-beak" in stdout
    assert (tmp_path / "b.svg").read_text().count("<path") == 2


def test_cut_missing_folder(imported, tmp_path, capsys):
    out = tmp_path / "nope" / "goose.svg"
    code, _, err = cut(capsys, imported, out, "15in")
    assert code == 2
    assert err == f"seamripper: folder does not exist: {out.parent}\n"


def test_cut_parent_is_file(imported, tmp_path, capsys):
    parent = tmp_path / "afile"
    parent.write_text("x")
    code, _, err = cut(capsys, imported, parent / "goose.svg", "15in")
    assert code == 2
    assert err == f"seamripper: not a folder: {parent}\n"


def test_cut_out_must_be_svg(imported, tmp_path, capsys):
    code, _, err = cut(capsys, imported, tmp_path / "goose.txt", "15in")
    assert code == 2
    assert err.startswith("seamripper: ")
    assert ".svg" in err


def test_cut_unknown_query(imported, tmp_path, capsys):
    code, _, err = cut(capsys, imported, tmp_path / "g.svg", "wing")
    assert code == 2
    assert "no piece matches" in err


def test_cut_does_not_fit(imported, tmp_path, capsys):
    out = tmp_path / "goose.svg"
    out.write_text("previous")
    run(capsys, "allowance", BODY, "--mm", "70", "--library", str(imported))
    code, _, err = cut(capsys, imported, out, "15in/1", mat="12x12")
    assert code == 2
    assert re.fullmatch(
        rf"seamripper: {BODY} is 229\.9\d x 309\.9\d mm and does not fit the 12x12 mat\n", err
    )
    assert out.read_text() == "previous"
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".svg") == ["goose.svg"]


def test_cut_only_traced(imported, tmp_path, capsys):
    out = tmp_path / "goose.svg"
    out.write_text("previous")
    (tmp_path / "goose-2.svg").write_text("previous 2")
    code, _, err = cut(capsys, imported, out, "leg")
    assert code == 2
    assert err == "seamripper: nothing to cut: every selected piece is traced by hand\n"
    assert out.read_text() == "previous"
    assert (tmp_path / "goose-2.svg").read_text() == "previous 2"


def test_library_json_untouched_by_cut(imported, tmp_path, capsys):
    before = json.loads((imported / "goose" / "pattern.json").read_text())
    cut(capsys, imported, tmp_path / "g.svg", "15in")
    assert json.loads((imported / "goose" / "pattern.json").read_text()) == before


def test_pieces_size_ignores_holes_opened_by_allowance(tmp_path, capsys, monkeypatch):
    # The size column comes from the same cut outline as the layout.
    calls = []
    real = cli.cut_outline

    def spy(piece):
        calls.append(piece.id)
        return real(piece)

    monkeypatch.setattr(cli, "cut_outline", spy)
    lib = tmp_path / "Library"
    assert main(["import", str(make_goose_pdf(tmp_path / "g.pdf")), "--library", str(lib)]) == 0
    capsys.readouterr()
    calls.clear()
    assert main(["pieces", "body", "--library", str(lib)]) == 0
    assert calls == ["g/15in/1-body"]


def test_os_error_without_filename_names_the_output(tmp_path, capsys, monkeypatch):
    def broken(out):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(cli, "calibrate", broken)
    out = tmp_path / "c.svg"
    code, _, err = run(capsys, "calibrate", "--out", str(out))
    assert code == 2
    assert err == f"seamripper: cannot write {out}: Input/output error\n"


def test_broken_pipe_on_stdout_exits_quietly(imported, capsys, monkeypatch):
    # e.g. `seamripper pieces | head -1`: not a library error.
    def closed(queries, root):
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(cli, "list_pieces", closed)
    code, _, err = run(capsys, "pieces", "--library", str(imported))
    assert code == 1
    assert err == ""
