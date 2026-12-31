from pdfgen import make_pdf

from seamripper.pdfpaths import TextRun, read_text
from seamripper.units import PT_TO_MM

H = 763.654  # default page height in pt


def _read(tmp_path, *pages):
    return read_text(make_pdf(tmp_path / "t.pdf", list(pages)))


def _close(a, b, tol=1e-6):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def test_tj_gives_one_run_at_baseline_origin(tmp_path):
    runs = _read(tmp_path, "BT /F1 12 Tf 72 700 Td (1 x 1 cm) Tj ET")
    assert len(runs) == 1
    r = runs[0]
    assert isinstance(r, TextRun)
    assert r.page == 0
    assert r.text == "1 x 1 cm"
    assert _close(r.origin, (25.4, (H - 700) * PT_TO_MM))


def test_tj_array_strings_are_concatenated(tmp_path):
    runs = _read(tmp_path, "BT /F1 12 Tf 72 700 Td [(Goo) -10 (se)] TJ ET")
    assert [r.text for r in runs] == ["Goose"]


def test_rotated_text_matrix_origin(tmp_path):
    runs = _read(tmp_path, "BT /F1 12 Tf 0 1 -1 0 100 100 Tm (BODY) Tj ET")
    assert len(runs) == 1
    assert _close(runs[0].origin, (100 * PT_TO_MM, (H - 100) * PT_TO_MM))


def test_cm_shifts_text(tmp_path):
    runs = _read(
        tmp_path,
        "BT /F1 12 Tf 72 700 Td (A) Tj ET q 1 0 0 1 72 0 cm BT /F1 12 Tf 72 700 Td (B) Tj ET Q",
    )
    a, b = runs
    assert _close(b.origin, (a.origin[0] + 25.4, a.origin[1]))


def test_t_star_moves_down_by_leading(tmp_path):
    runs = _read(tmp_path, "BT /F1 12 Tf 14 TL 72 700 Td (one) Tj T* (two) Tj ET")
    one, two = runs
    assert _close(two.origin, (one.origin[0], one.origin[1] + 14 * PT_TO_MM))


def test_quote_operators_move_to_next_line(tmp_path):
    runs = _read(
        tmp_path,
        "BT /F1 12 Tf 10 TL 72 700 Td (a) Tj (b) ' 1 2 (c) \" ET",
    )
    assert [r.text for r in runs] == ["a", "b", "c"]
    y0 = runs[0].origin[1]
    assert _close(runs[1].origin, (25.4, y0 + 10 * PT_TO_MM))
    assert _close(runs[2].origin, (25.4, y0 + 20 * PT_TO_MM))


def test_capital_td_sets_leading(tmp_path):
    runs = _read(tmp_path, "BT /F1 12 Tf 72 700 Td (a) Tj 0 -20 TD (b) Tj T* (c) Tj ET")
    a, b, c = runs
    assert _close(b.origin, (25.4, a.origin[1] + 20 * PT_TO_MM))
    assert _close(c.origin, (25.4, a.origin[1] + 40 * PT_TO_MM))


def test_td_is_relative_to_line_start(tmp_path):
    runs = _read(tmp_path, "BT 1 0 0 1 72 700 Tm 10 -5 Td (a) Tj ET")
    assert _close(runs[0].origin, (82 * PT_TO_MM, (H - 695) * PT_TO_MM))


def test_bt_resets_text_matrix(tmp_path):
    runs = _read(tmp_path, "BT 72 700 Td (a) Tj ET BT (b) Tj ET")
    assert _close(runs[1].origin, (0, H * PT_TO_MM))


def test_consecutive_tj_share_origin_and_empty_runs_dropped(tmp_path):
    runs = _read(tmp_path, "BT 72 700 Td (CUT) Tj (  ) Tj ( 2 ) Tj ET")
    assert [r.text for r in runs] == ["CUT", "2"]
    assert runs[0].origin == runs[1].origin


def test_cp1252_decoding(tmp_path):
    runs = _read(tmp_path, "BT 72 700 Td (15\\224 / 38 cm) Tj ET")
    assert runs[0].text == "15\u201d / 38 cm"


def test_leading_is_restored_by_q_Q(tmp_path):
    runs = _read(tmp_path, "BT 5 TL q 30 TL Q 72 700 Td (a) Tj T* (b) Tj ET")
    a, b = runs
    assert _close(b.origin, (25.4, a.origin[1] + 5 * PT_TO_MM))


def test_run_on_second_page_has_page_index_one(tmp_path):
    runs = _read(tmp_path, "", "BT 72 700 Td (two) Tj ET")
    assert [(r.page, r.text) for r in runs] == [(1, "two")]
