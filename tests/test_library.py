import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from goosegen import make_goose_pdf
from shapely.affinity import translate

from seamripper.jobuko import read_pattern
from seamripper.library import (
    DEFAULT_LIBRARY,
    LibraryError,
    load_all,
    save_pattern,
    select,
    set_allowance,
    set_mode,
)


@pytest.fixture(scope="module")
def goose(tmp_path_factory):
    pdf = make_goose_pdf(tmp_path_factory.mktemp("goose") / "g.pdf")
    return read_pattern(pdf, "letter-goose")


@pytest.fixture
def lib(tmp_path, goose):
    root = tmp_path / "Library"
    save_pattern(root, goose)
    return root


def _normalised(poly):
    minx, miny, _, _ = poly.bounds
    return translate(poly, -minx, -miny)


def _close(a, b, tol):
    ra = [list(a.exterior.coords)] + [list(r.coords) for r in a.interiors]
    rb = [list(b.exterior.coords)] + [list(r.coords) for r in b.interiors]
    assert len(ra) == len(rb)
    for x, y in zip(ra, rb, strict=True):
        assert len(x) == len(y)
        for (ax, ay), (bx, by) in zip(x, y, strict=True):
            assert abs(ax - bx) <= tol and abs(ay - by) <= tol


def test_default_library():
    assert DEFAULT_LIBRARY.parts[-3:] == ("Documents", "seamripper", "Library")


def test_save_writes_layout(lib, goose):
    pat = lib / "letter-goose"
    data = json.loads((pat / "pattern.json").read_text())
    assert set(data) == {"title", "source_sha256", "pieces"}
    assert data["title"] == goose.title
    assert data["source_sha256"] == goose.source_sha256
    ids = [p["id"] for p in data["pieces"]]
    assert ids == [
        "letter-goose/15in/1-body",
        "letter-goose/15in/2a-beak",
        "letter-goose/15in/3-leg",
        "letter-goose/18.5in/2a-beak",
    ]
    body = data["pieces"][0]
    assert body == {
        "id": "letter-goose/15in/1-body",
        "size": "15in",
        "number": "1",
        "name": "BODY",
        "cut_count": 2,
        "mode": "cut",
        "allowance_mm": 0.0,
        "page": body["page"],
        "svg": "15in/1-body.svg",
    }
    assert data["pieces"][2]["mode"] == "trace"
    for p in data["pieces"]:
        assert (pat / p["svg"]).is_file()
    for size in ("15in", "18.5in"):
        preview = (pat / size / "preview.svg").read_text()
        assert "<text" in preview
    p15 = (pat / "15in" / "preview.svg").read_text()
    assert "1 BODY · cut 2 (1 mirrored)" in p15
    assert "2A BEAK · cut 1" in p15
    assert "3 LEG · trace by hand" in p15
    assert not [c for c in lib.iterdir() if c.name != "letter-goose"]


def test_save_returns_pieces(tmp_path, goose):
    pieces = save_pattern(tmp_path, goose)
    assert pieces[0].id == "letter-goose/15in/1-body"
    assert pieces[0].cut_count == 2 and pieces[0].allowance_mm == 0.0


def test_load_all_round_trips(lib, goose):
    loaded = {p.id: p for p in load_all(lib)}
    assert len(loaded) == 4
    for piece in goose.pieces:
        lp = loaded[f"letter-goose/{piece.size}/{piece.slug}"]
        assert (lp.number, lp.name, lp.cut_count, lp.mode, lp.page) == (
            piece.number,
            piece.name,
            piece.cut_count,
            piece.mode,
            piece.page,
        )
        _close(lp.polygon, _normalised(piece.polygon), 0.01)


def test_load_all_missing_root(tmp_path):
    assert load_all(tmp_path / "nope") == []


def test_select_pattern_and_size(lib):
    assert [p.id for p in select(lib, ["goose/15in"])] == [
        "letter-goose/15in/1-body",
        "letter-goose/15in/2a-beak",
        "letter-goose/15in/3-leg",
    ]


def test_select_piece_across_sizes(lib):
    assert [p.id for p in select(lib, ["2a"])] == [
        "letter-goose/15in/2a-beak",
        "letter-goose/18.5in/2a-beak",
    ]


@pytest.mark.parametrize(
    "query,count",
    [
        ("15in", 3),
        ("15IN/1-BODY", 1),
        ("goose/18.5in/2a", 1),
        ("goose/beak", 2),
        ("18.5in/goose", 0),  # out of order
        ("goose/goose", 0),  # parts must be distinct
    ],
)
def test_select_queries(lib, query, count):
    if count:
        assert len(select(lib, [query])) == count
    else:
        with pytest.raises(LibraryError):
            select(lib, [query])


def test_select_union_in_library_order(lib):
    ids = [p.id for p in select(lib, ["18.5in", "1-body", "2a"])]
    assert ids == [
        "letter-goose/15in/1-body",
        "letter-goose/15in/2a-beak",
        "letter-goose/18.5in/2a-beak",
    ]


def test_select_nothing_names_query(lib):
    with pytest.raises(LibraryError, match='no piece matches "nothing"'):
        select(lib, ["nothing"])


def test_select_too_many_parts(lib):
    with pytest.raises(LibraryError):
        select(lib, ["a/b/c/d"])


def test_allowance_survives_resave(lib, goose):
    changed = set_allowance(lib, ["15in/1-body"], 5)
    assert [p.allowance_mm for p in changed] == [5.0]
    save_pattern(lib, goose)
    loaded = {p.id: p for p in load_all(lib)}
    assert loaded["letter-goose/15in/1-body"].allowance_mm == 5.0
    assert loaded["letter-goose/15in/2a-beak"].allowance_mm == 0.0


def test_mode_survives_resave(lib, goose):
    set_mode(lib, ["15in/2a"], "trace")
    save_pattern(lib, goose)
    loaded = {p.id: p for p in load_all(lib)}
    assert loaded["letter-goose/15in/2a-beak"].mode == "trace"
    assert loaded["letter-goose/18.5in/2a-beak"].mode == "cut"
    assert "2A BEAK · trace by hand" in (lib / "letter-goose" / "15in" / "preview.svg").read_text()


def test_negative_allowance_rejected(lib):
    with pytest.raises(LibraryError):
        set_allowance(lib, ["2a"], -1)


def test_bad_mode_rejected(lib):
    with pytest.raises(LibraryError):
        set_mode(lib, ["2a"], "sew")


def test_resave_without_leg_removes_it(lib, goose):
    no_leg = dataclasses.replace(goose, pieces=[p for p in goose.pieces if p.name != "LEG"])
    save_pattern(lib, no_leg)
    pat = lib / "letter-goose"
    assert not (pat / "15in" / "3-leg.svg").exists()
    ids = [p["id"] for p in json.loads((pat / "pattern.json").read_text())["pieces"]]
    assert "letter-goose/15in/3-leg" not in ids
    assert len(ids) == 3
    assert not [c for c in lib.iterdir() if c.name != "letter-goose"]


def test_malformed_pattern_json(lib):
    (lib / "letter-goose" / "pattern.json").write_text("{not json")
    with pytest.raises(LibraryError):
        load_all(lib)


@pytest.mark.parametrize(
    "slug", ["..", ".", "a/b", "../x", "", ".hidden", "Goose", "a b", "goose\n"]
)
def test_bad_slug_rejected(tmp_path, goose, slug):
    root = tmp_path / "Library"
    with pytest.raises(LibraryError, match="not a valid pattern name"):
        save_pattern(root, dataclasses.replace(goose, slug=slug))
    assert not root.exists() or not list(root.iterdir())


@pytest.mark.parametrize("mm", [float("inf"), float("-inf"), float("nan")])
def test_non_finite_allowance_rejected(lib, mm):
    with pytest.raises(LibraryError):
        set_allowance(lib, ["2a"], mm)


def _corrupt_allowance(lib, value):
    path = lib / "letter-goose" / "pattern.json"
    data = json.loads(path.read_text())
    data["pieces"][0]["allowance_mm"] = value
    path.write_text(json.dumps(data))


@pytest.mark.parametrize("value", ["5", -1, None, True, [1]])
def test_bad_stored_allowance_on_load(lib, value):
    _corrupt_allowance(lib, value)
    with pytest.raises(LibraryError, match="seam allowance"):
        load_all(lib)


def test_non_finite_stored_allowance_on_load(lib):
    path = lib / "letter-goose" / "pattern.json"
    path.write_text(path.read_text().replace('"allowance_mm": 0.0', '"allowance_mm": Infinity', 1))
    with pytest.raises(LibraryError, match="seam allowance"):
        load_all(lib)


@pytest.mark.parametrize("value", ["x", -2])
def test_bad_stored_allowance_on_reimport(lib, goose, value):
    _corrupt_allowance(lib, value)
    with pytest.raises(LibraryError, match="seam allowance"):
        save_pattern(lib, goose)


def test_failed_resave_keeps_old_pattern(lib, goose, monkeypatch):
    set_allowance(lib, ["15in/1-body"], 3)
    before = [(p.id, p.allowance_mm) for p in load_all(lib)]

    def boom(poly):
        raise RuntimeError("disk full")

    monkeypatch.setattr("seamripper.library.piece_svg", boom)
    with pytest.raises(RuntimeError):
        save_pattern(lib, goose)
    assert [(p.id, p.allowance_mm) for p in load_all(lib)] == before
    assert [c.name for c in lib.iterdir()] == ["letter-goose"]


def test_failed_swap_puts_old_pattern_back(lib, goose, monkeypatch):
    set_allowance(lib, ["15in/1-body"], 3)
    before = [(p.id, p.allowance_mm) for p in load_all(lib)]
    real_rename = os.rename

    def rename(src, dst):
        if Path(src).name.startswith(".letter-goose.new-"):
            raise OSError(28, "No space left on device", str(dst))
        real_rename(src, dst)

    monkeypatch.setattr("seamripper.library.os.rename", rename)
    with pytest.raises(OSError):
        save_pattern(lib, goose)
    assert [(p.id, p.allowance_mm) for p in load_all(lib)] == before
    assert [c.name for c in lib.iterdir()] == ["letter-goose"]


def test_library_files_are_utf8_whatever_the_locale(tmp_path):
    # Any text read or written without an explicit encoding fails here.
    script = f"""
import sys
sys.path[:0] = {[str(Path(__file__).parent), *sys.path]!r}
from pathlib import Path
from shapely.geometry import Polygon
from seamripper.library import load_all, save_pattern, set_allowance, set_mode
from seamripper.pattern import ImportedPattern, Piece

square = Polygon([(0, 0), (40, 0), (40, 30), (0, 30)])
piece = Piece("15in", "1", "BODY", 2, "cut", square, 0)
pattern = ImportedPattern("g", "Gänsemuster ✂", "0" * 64, ["15in"], [piece], [], [])
root = Path({str(tmp_path / "Library")!r})
save_pattern(root, pattern)
set_allowance(root, ["body"], 5)
set_mode(root, ["body"], "trace")
save_pattern(root, pattern)
assert [(p.allowance_mm, p.mode) for p in load_all(root)] == [(5.0, "trace")]
"""
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "warn_default_encoding",
            "-W",
            "error::EncodingWarning",
            "-c",
            script,
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
