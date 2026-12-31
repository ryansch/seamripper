import hashlib

import pytest
from goosegen import (
    BODY,
    BODY_ANGLE,
    BODY_DASH,
    JOIN_OFFSET,
    NECK,
    NECK_DASH,
    body_point,
    make_goose_pdf,
    polyline,
    square_pair,
    text,
)
from pdfgen import make_pdf
from shapely.affinity import translate
from shapely.geometry import Polygon
from shapely.ops import unary_union

from seamripper.jobuko import PatternError, read_pattern
from seamripper.pattern import ImportedPattern, Piece
from seamripper.testsquare import TestSquareError


@pytest.fixture(scope="module")
def goose_pdf(tmp_path_factory):
    return make_goose_pdf(tmp_path_factory.mktemp("goose") / "goose.pdf")


@pytest.fixture(scope="module")
def goose(goose_pdf):
    return read_pattern(goose_pdf, "goose")


def _by_size(pattern: ImportedPattern, size: str) -> dict[str, Piece]:
    return {p.slug: p for p in pattern.pieces if p.size == size}


def _expected_body() -> Polygon:
    return unary_union([Polygon(NECK), translate(Polygon(BODY), *JOIN_OFFSET)])


def test_pattern_metadata(goose, goose_pdf):
    assert goose.slug == "goose"
    assert goose.title == "goose"  # no /Title in the fixture: the file stem
    assert goose.source_sha256 == hashlib.sha256(goose_pdf.read_bytes()).hexdigest()


def test_sizes(goose):
    assert goose.sizes == ["15in", "18.5in"]


def test_15in_pieces(goose):
    assert sorted(_by_size(goose, "15in")) == ["1-body", "2a-beak", "3-leg"]


def test_body_is_joined_in_the_necks_orientation(goose):
    body = _by_size(goose, "15in")["1-body"]
    assert (body.number, body.name, body.cut_count, body.mode) == ("1", "BODY", 2, "cut")
    expected = _expected_body()
    assert body.polygon.area == pytest.approx(expected.area, rel=0.005)
    assert body.polygon.bounds == pytest.approx((102, 40, 192, 210), abs=0.1)
    assert body.polygon.symmetric_difference(expected).area < 0.005 * expected.area
    assert body.page == 1  # 0-based page of the labelled part


def test_beak_and_leg(goose):
    pieces = _by_size(goose, "15in")
    beak = pieces["2a-beak"]
    assert (beak.number, beak.name, beak.cut_count, beak.mode, beak.page) == (
        "2A",
        "BEAK",
        1,
        "cut",
        0,
    )
    leg = pieces["3-leg"]
    assert (leg.number, leg.name, leg.cut_count, leg.mode) == ("3", "LEG", 2, "trace")


def test_18_5in_has_one_piece(goose):
    assert list(_by_size(goose, "18.5in")) == ["2a-beak"]


def test_checks_and_ignored(goose):
    assert len(goose.checks) == 6
    assert goose.ignored == []


def test_unlabelled_shape_is_listed_as_ignored(tmp_path):
    pattern = read_pattern(make_goose_pdf(tmp_path / "g.pdf", extra_circle=True), "g")
    assert len(pattern.ignored) == 1
    assert "unlabelled shape on page 1, 40 x 40 mm" in pattern.ignored[0]
    assert len(pattern.pieces) == 4


def test_scaled_squares_stop_the_import(tmp_path):
    with pytest.raises(TestSquareError, match="page 1"):
        read_pattern(make_goose_pdf(tmp_path / "g.pdf", scale_square=1.02), "g")


def test_failed_join_names_the_piece(tmp_path):
    with pytest.raises(PatternError, match="15in 1 BODY: dashed lines differ"):
        read_pattern(make_goose_pdf(tmp_path / "g.pdf", break_join=True), "g")


def test_labels_printed_on_a_neighbouring_page_are_found(tmp_path):
    pattern = read_pattern(make_goose_pdf(tmp_path / "g.pdf", neighbour_labels=True), "g")
    pieces = _by_size(pattern, "18.5in")
    assert sorted(pieces) == ["2a-beak", "2b-beak"]
    assert pieces["2b-beak"].page == 3
    assert pattern.ignored == []
    assert len(pattern.checks) == 8


# Hand-built PDFs for the remaining rules.


HEADING = text((28.0, 50.0), "15\\224 / 38 cm")
SQUARE = [(20.0, 100.0), (60.0, 100.0), (60.0, 130.0), (20.0, 130.0)]  # 40 x 30


def _labelled(points, number, dx=0.0):
    c = Polygon(points).centroid
    x, y = c.x + dx - 5, c.y
    return (
        polyline([(px + dx, py) for px, py in points], closed=True)
        + text((x, y - 7), number)
        + text((x, y), "BEAK")
        + text((x, y + 7), "CUT 1")
    )


def test_first_page_without_a_size_heading_is_an_error(tmp_path):
    pdf = make_pdf(tmp_path / "g.pdf", [square_pair(1.0)])
    with pytest.raises(PatternError, match="page 1"):
        read_pattern(pdf, "g")


def test_congruent_pieces_with_different_labels_both_survive(tmp_path):
    page = HEADING + square_pair(1.0) + _labelled(SQUARE, "2A") + _labelled(SQUARE, "2B", dx=80)
    pattern = read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")
    assert sorted(p.slug for p in pattern.pieces) == ["2a-beak", "2b-beak"]


def test_same_piece_on_two_pages_is_kept_once(tmp_path):
    page = HEADING + square_pair(1.0) + _labelled(SQUARE, "2A")
    pattern = read_pattern(
        make_pdf(tmp_path / "g.pdf", [page, square_pair(1.0) + _labelled(SQUARE, "2A")]), "g"
    )
    assert [p.slug for p in pattern.pieces] == ["2a-beak"]


def test_two_different_pieces_with_one_label_is_an_error(tmp_path):
    other = [(20.0, 150.0), (80.0, 150.0), (50.0, 200.0)]
    page = HEADING + square_pair(1.0) + _labelled(SQUARE, "2A") + _labelled(other, "2A")
    with pytest.raises(PatternError, match="15in 2A BEAK"):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")


def test_part_without_a_labelled_partner_is_an_error(tmp_path):
    neck = polyline(NECK) + polyline(((126.0, 100.0), (154.0, 100.0)), dashed=True)
    page = HEADING + square_pair(1.0) + neck
    with pytest.raises(
        PatternError, match="15in: piece part on page 1 has no matching dashed edge"
    ):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")


def test_body_without_its_neck_is_refused(tmp_path):
    with pytest.raises(
        PatternError, match="15in 1 BODY: dashed edge on page 2 has no matching part"
    ):
        read_pattern(make_goose_pdf(tmp_path / "g.pdf", drop_neck=True), "g")


def test_copies_with_different_counts_are_an_error(tmp_path):
    page1 = HEADING + square_pair(1.0) + _labelled(SQUARE, "2A")
    page2 = square_pair(1.0) + _labelled(SQUARE, "2A").replace("(CUT 1)", "(CUT 2)")
    with pytest.raises(PatternError, match="15in 2A BEAK: copies give different cut/trace counts"):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page1, page2]), "g")


def test_no_pieces_is_an_error(tmp_path):
    page = HEADING + square_pair(1.0)
    with pytest.raises(PatternError, match="no pieces found"):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")


# Crosses itself at (46.67, 46.67): a 533 mm² lobe (left) and a 2133 mm² lobe (right).
FIGURE_EIGHT = [(20.0, 20.0), (100.0, 100.0), (100.0, 20.0), (20.0, 60.0)]


def _figure_eight(number="1"):
    labels = text((85.0, 40.0), number) if number else ""
    return (
        polyline(FIGURE_EIGHT, closed=True)
        + labels
        + text((80.0, 50.0), "BODY")
        + text((80.0, 60.0), "CUT 1")
    )


def test_labelled_outline_crossing_itself_is_an_error(tmp_path):
    page = HEADING + square_pair(1.0) + _figure_eight()
    with pytest.raises(
        PatternError, match="15in 1 BODY: outline crosses itself; 533 mm² would be lost"
    ):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")


def test_unlabelled_outline_crossing_itself_is_ignored(tmp_path):
    page = HEADING + square_pair(1.0) + _figure_eight(number=None) + _labelled(SQUARE, "2A")
    pattern = read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")
    assert [p.slug for p in pattern.pieces] == ["2a-beak"]
    assert any("unlabelled shape on page 1" in line for line in pattern.ignored)


def test_label_outside_every_outline_is_listed_as_ignored(tmp_path):
    # Piece 4's outline is an open stroke, so it is dropped; its labels stay behind.
    wing = (
        polyline([(30.0, 160.0), (120.0, 160.0), (120.0, 220.0), (40.0, 215.0)])
        + text((60.0, 180.0), "4")
        + text((60.0, 187.0), "WING")
        + text((60.0, 194.0), "CUT 2")
    )
    footer = text((100.0, 262.0), "7")  # a page number: no name or count nearby
    page = HEADING + square_pair(1.0) + _labelled(SQUARE, "2A") + wing + footer
    pattern = read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")
    assert [p.slug for p in pattern.pieces] == ["2a-beak"]
    assert pattern.ignored == [
        'ignored: label "4" on page 1 is not inside any outline',
        'ignored: label "CUT 2" on page 1 is not inside any outline',
    ]


def test_malformed_drawing_is_a_pattern_error(tmp_path):
    page = HEADING + square_pair(1.0) + "q 10 10 m 20 l S Q\n"
    with pytest.raises(PatternError, match=r"g\.pdf: drawing can't be read \("):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")


def test_part_crossing_itself_is_an_error(tmp_path):
    # The neck with its top corners swapped: it crosses itself, losing a 214 mm² lobe.
    crossed = [NECK[0], NECK[2], NECK[1], NECK[3]]
    page1 = HEADING + square_pair(1.0) + polyline(crossed) + polyline(NECK_DASH, dashed=True)
    page2 = (
        square_pair(1.0)
        + polyline([body_point(p) for p in BODY])
        + polyline([body_point(p) for p in BODY_DASH], dashed=True)
        + text(body_point((20.0, 40.0)), "1", angle=-BODY_ANGLE)
        + text(body_point((14.0, 50.0)), "BODY", angle=-BODY_ANGLE)
        + text(body_point((14.0, 60.0)), "CUT 2", angle=-BODY_ANGLE)
    )
    with pytest.raises(
        PatternError, match="15in 1 BODY: outline crosses itself; 214 mm² would be lost"
    ):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page1, page2]), "g")


def test_labelled_figure_eight_with_a_spike_is_an_error(tmp_path):
    spiked = [*FIGURE_EIGHT, (10.0, 65.0), (20.0, 60.0)]
    page = (
        HEADING
        + square_pair(1.0)
        + _figure_eight().replace(
            polyline(FIGURE_EIGHT, closed=True), polyline(spiked, closed=True)
        )
    )
    with pytest.raises(
        PatternError, match="15in 1 BODY: outline crosses itself; 533 mm² would be lost"
    ):
        read_pattern(make_pdf(tmp_path / "g.pdf", [page]), "g")
