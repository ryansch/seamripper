import pytest
from pdfgen import DEFAULT_SIZE_PT, make_pdf, mm, square_ops

from seamripper.pdfpaths import Stroke, TextRun, read_strokes, read_text
from seamripper.testsquare import (
    SquareCheck,
    TestSquareError,
    check_page,
    parse_square_label,
)

H = DEFAULT_SIZE_PT[1]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1 x 1 cm", 10.0),
        ("1 x 1 inch", 25.4),
        ("2cmx2cm", 20.0),
        ("2 x 2 in", 50.8),
        ("50 x 50 mm", 50.0),
        ("1  X  1   CM", 10.0),
        ("1 x 1 Inch", 25.4),
    ],
)
def test_parse_square_label(text, expected):
    assert parse_square_label(text) == pytest.approx(expected)


@pytest.mark.parametrize(
    "text",
    ["TEST SQUARE", "Goose Pattern", "CUT 1", "15” / 38 cm", "1 x 2 cm", "2cmx2mm", ""],
)
def test_parse_square_label_rejects_other_text(text):
    assert parse_square_label(text) is None


def _text(x_mm, y_mm, s):
    return f"BT /F1 6 Tf {mm(x_mm):.6f} {H - mm(y_mm):.6f} Td ({s}) Tj ET\n"


def _scaled(content, factor, cx_mm, cy_mm):
    """Scale content by `factor` about the point (cx_mm, cy_mm) from the page's top-left."""
    cx, cy = mm(cx_mm), H - mm(cy_mm)
    return (
        f"q {factor} 0 0 {factor} {cx * (1 - factor):.6f} {cy * (1 - factor):.6f} cm\n{content}Q\n"
    )


def _cm_and_inch_layout(x=100.0, y=20.0):
    """A 25.4 mm square holding a centred 10 mm square, labels above and below the inner one."""
    ix, iy = x + 7.7, y + 7.7
    return (
        square_ops(x, y, 25.4)
        + square_ops(ix, iy, 10)
        + _text(ix - 1.4, iy - 1.0, "1 x 1 cm")
        + _text(ix - 2.3, y + 24.3, "1 x 1 inch")
    )


def _page(tmp_path, content, pages_before=0):
    path = make_pdf(tmp_path / "t.pdf", ["" for _ in range(pages_before)] + [content])
    return read_strokes(path), read_text(path)


def test_nested_cm_and_inch_layout_passes(tmp_path):
    strokes, runs = _page(tmp_path, _cm_and_inch_layout())
    checks = check_page(0, strokes, runs)
    assert len(checks) == 2
    by_label = {c.label: c for c in checks}
    cm, inch = by_label["1 x 1 cm"], by_label["1 x 1 inch"]
    assert isinstance(cm, SquareCheck)
    assert cm.page == 0
    assert cm.expected_mm == pytest.approx(10.0)
    assert cm.measured_mm == pytest.approx(10.0, abs=0.01)
    assert inch.expected_mm == pytest.approx(25.4)
    assert inch.measured_mm == pytest.approx(25.4, abs=0.01)


def test_scaled_page_fails_naming_page_and_measurement(tmp_path):
    strokes, runs = _page(tmp_path, _scaled(_cm_and_inch_layout(), 1.04, 112.7, 32.7))
    with pytest.raises(TestSquareError) as err:
        check_page(0, strokes, runs)
    msg = str(err.value)
    assert "page 1" in msg
    assert "measures" in msg


def test_scaled_message_format(tmp_path):
    strokes, runs = _page(tmp_path, _scaled(_cm_and_inch_layout(), 1.04, 112.7, 32.7))
    with pytest.raises(
        TestSquareError,
        match=r"page 1: test square \"1 x 1 cm\" measures 10\.40 mm, expected 10\.00 mm",
    ):
        check_page(0, strokes, runs)


def test_no_label_raises(tmp_path):
    strokes, runs = _page(tmp_path, square_ops(100, 20, 25.4) + _text(10, 10, "TEST SQUARE"))
    with pytest.raises(TestSquareError, match="page 1: no labelled test square"):
        check_page(0, strokes, runs)


def test_single_square_with_compact_label_passes(tmp_path):
    strokes, runs = _page(tmp_path, square_ops(50, 50, 20) + _text(53, 61, "2cmx2cm"))
    (check,) = check_page(0, strokes, runs)
    assert check.label == "2cmx2cm"
    assert check.expected_mm == pytest.approx(20.0)
    assert check.measured_mm == pytest.approx(20.0, abs=0.01)


def test_label_without_nearby_square_raises(tmp_path):
    strokes, runs = _page(tmp_path, square_ops(50, 50, 20) + _text(150, 200, "2cmx2cm"))
    with pytest.raises(TestSquareError, match='page 1: no square drawn for label "2cmx2cm"'):
        check_page(0, strokes, runs)


def test_label_just_outside_square_within_5mm_is_nearby(tmp_path):
    # Label sits 4 mm below the square's bottom edge.
    strokes, runs = _page(tmp_path, square_ops(50, 50, 20) + _text(52, 74, "2 x 2 cm"))
    (check,) = check_page(0, strokes, runs)
    assert check.expected_mm == pytest.approx(20.0)


def test_other_pages_are_ignored_and_message_is_one_based(tmp_path):
    path = make_pdf(
        tmp_path / "t.pdf",
        [_cm_and_inch_layout(), _scaled(_cm_and_inch_layout(), 1.04, 112.7, 32.7)],
    )
    strokes, runs = read_strokes(path), read_text(path)
    assert len(check_page(0, strokes, runs)) == 2
    with pytest.raises(TestSquareError, match="page 2: "):
        check_page(1, strokes, runs)


def test_square_drawn_with_lines_and_closing_duplicate():
    pts = ((10.0, 10.0), (30.0, 10.0), (30.0, 30.0), (10.0, 30.0), (10.0, 10.0))
    strokes = [Stroke(0, pts, False, True), Stroke(0, pts[:4], False, True)]
    runs = [TextRun(0, "2 x 2 cm", (12.0, 20.0)), TextRun(0, "2 x 2 cm", (14.0, 22.0))]
    checks = check_page(0, strokes, runs)
    assert [c.measured_mm for c in checks] == pytest.approx([20.0, 20.0])


def test_each_square_is_used_once():
    sq = ((10.0, 10.0), (30.0, 10.0), (30.0, 30.0), (10.0, 30.0))
    strokes = [Stroke(0, sq, False, True)]
    runs = [TextRun(0, "2 x 2 cm", (12.0, 20.0)), TextRun(0, "2 x 2 cm", (14.0, 22.0))]
    with pytest.raises(TestSquareError, match="no square drawn"):
        check_page(0, strokes, runs)


def test_non_square_shapes_are_not_candidates():
    rect = ((10.0, 10.0), (30.0, 10.0), (30.0, 31.0), (10.0, 31.0))  # sides differ by 1 mm
    diamond = ((20.0, 5.0), (35.0, 20.0), (20.0, 35.0), (5.0, 20.0))  # not axis-aligned
    open_sq = ((10.0, 10.0), (30.0, 10.0), (30.0, 30.0), (10.0, 30.0))
    strokes = [
        Stroke(0, rect, False, True),
        Stroke(0, diamond, False, True),
        Stroke(0, open_sq, False, False),
    ]
    runs = [TextRun(0, "2 x 2 cm", (20.0, 20.0))]
    with pytest.raises(TestSquareError, match="no square drawn"):
        check_page(0, strokes, runs)


def test_off_by_tolerance_boundary():
    def sq(side):
        return ((10.0, 10.0), (10.0 + side, 10.0), (10.0 + side, 10.0 + side), (10.0, 10.0 + side))

    runs = [TextRun(0, "2 x 2 cm", (15.0, 15.0))]
    check_page(0, [Stroke(0, sq(20.09), False, True)], runs)
    with pytest.raises(TestSquareError, match="measures 20.11 mm, expected 20.00 mm"):
        check_page(0, [Stroke(0, sq(20.11), False, True)], runs)


def test_label_whitespace_is_normalised():
    sq = ((10.0, 10.0), (20.0, 10.0), (20.0, 20.0), (10.0, 20.0))
    (check,) = check_page(0, [Stroke(0, sq, False, True)], [TextRun(0, "1  x  1 cm", (12.0, 15.0))])
    assert check.label == "1 x 1 cm"


def _rect(w, h):
    return ((10.0, 10.0), (10.0 + w, 10.0), (10.0 + w, 10.0 + h), (10.0, 10.0 + h))


def test_square_stretched_along_one_axis_fails():
    runs = [TextRun(0, "2cmx2cm", (15.0, 15.0))]
    with pytest.raises(TestSquareError, match="measures 20.15 mm, expected 20.00 mm"):
        check_page(0, [Stroke(0, _rect(20.0, 20.15), False, True)], runs)


def test_measured_size_is_the_side_furthest_off():
    runs = [TextRun(0, "2cmx2cm", (15.0, 15.0))]
    (check,) = check_page(0, [Stroke(0, _rect(19.95, 20.08), False, True)], runs)
    assert check.measured_mm == pytest.approx(20.08)


def test_square_returning_to_start_without_h_is_closed(tmp_path):
    x, y, s = mm(50), H - mm(70), mm(20)
    ops = f"{x} {y} m {x + s} {y} l {x + s} {y + s} l {x} {y + s} l {x} {y} l S\n"
    strokes, runs = _page(tmp_path, ops + _text(53, 61, "2cmx2cm"))
    assert not strokes[0].closed and len(strokes[0].points) == 5
    (check,) = check_page(0, strokes, runs)
    assert check.measured_mm == pytest.approx(20.0, abs=0.01)


def test_multiplication_sign_label(tmp_path):
    assert parse_square_label("1 × 1 cm") == pytest.approx(10.0)
    assert parse_square_label("2cm×2cm") == pytest.approx(20.0)
    strokes, runs = _page(tmp_path, square_ops(50, 50, 10) + _text(52, 56, "1 × 1 cm"))
    (check,) = check_page(0, strokes, runs)
    assert check.label == "1 × 1 cm"
