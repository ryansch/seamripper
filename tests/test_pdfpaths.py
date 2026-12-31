import math
from itertools import pairwise

import pikepdf
from pdfgen import make_pdf, mm, square_ops

from seamripper.pdfpaths import Stroke, read_strokes

H = 763.654  # default page height in pt


def _read(tmp_path, *pages):
    return read_strokes(make_pdf(tmp_path / "t.pdf", list(pages)))


def _close(a, b, tol=1e-6):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def test_line_reads_as_one_stroke_in_mm_top_left_origin(tmp_path):
    strokes = _read(tmp_path, f"0 {H} m 72 {H} l S")
    assert len(strokes) == 1
    s = strokes[0]
    assert isinstance(s, Stroke)
    assert s.page == 0
    assert len(s.points) == 2
    assert _close(s.points[0], (0, 0)) and _close(s.points[1], (25.4, 0))
    assert s.dashed is False
    assert s.closed is False


def test_rect_stroke_is_closed_with_four_corners(tmp_path):
    strokes = _read(tmp_path, square_ops(10, 20, 30))
    assert len(strokes) == 1
    s = strokes[0]
    assert s.closed is True
    assert len(s.points) == 4
    expected = {(10, 20), (40, 20), (40, 50), (10, 50)}
    for e in expected:
        assert any(_close(p, e, 1e-4) for p in s.points)


def test_dash_pattern_sets_and_resets_dashed(tmp_path):
    strokes = _read(
        tmp_path,
        f"[3 3] 0 d 0 {H} m 72 {H} l S [] 0 d 0 {H - 72} m 72 {H - 72} l S",
    )
    assert [s.dashed for s in strokes] == [True, False]


def test_dash_restored_by_Q(tmp_path):
    strokes = _read(tmp_path, f"q [3 3] 0 d 0 {H} m 72 {H} l S Q 0 {H} m 72 {H} l S")
    assert [s.dashed for s in strokes] == [True, False]


def test_cm_shifts_and_Q_restores(tmp_path):
    strokes = _read(
        tmp_path,
        f"q 1 0 0 1 72 0 cm 0 {H} m 72 {H} l S Q 0 {H} m 72 {H} l S",
    )
    a, b = strokes
    assert _close(a.points[0], (25.4, 0)) and _close(a.points[1], (50.8, 0))
    assert _close(b.points[0], (0, 0)) and _close(b.points[1], (25.4, 0))


def _bezier(p0, p1, p2, p3, t):
    u = 1 - t
    return tuple(
        u**3 * p0[i] + 3 * u * u * t * p1[i] + 3 * u * t * t * p2[i] + t**3 * p3[i]
        for i in range(2)
    )


def _dist_to_polyline(p, pts):
    best = math.inf
    for a, b in pairwise(pts):
        ax, ay = a
        dx, dy = b[0] - ax, b[1] - ay
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
        best = min(best, math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy))
    return best


def test_cubic_is_flattened_within_tolerance(tmp_path):
    strokes = _read(tmp_path, f"0 {H} m 0 {H - 72} 72 {H - 72} 72 {H} c S")
    assert len(strokes) == 1
    pts = strokes[0].points
    assert _close(pts[0], (0, 0)) and _close(pts[-1], (25.4, 0))
    # The midpoint of this curve is 54 pt (19.05 mm) below the start.
    assert _dist_to_polyline((12.7, 19.05), pts) <= 0.05
    ctrl = [(0, 0), (0, 25.4), (25.4, 25.4), (25.4, 0)]
    for k in range(201):
        q = _bezier(*ctrl, k / 200)
        assert _dist_to_polyline(q, pts) <= 0.05
    # every flattened point lies on (or very near) the true curve
    dense = [_bezier(*ctrl, k / 5000) for k in range(5001)]
    for p in pts:
        assert _dist_to_polyline(p, dense) <= 0.05


def test_fill_only_and_clip_paths_give_no_stroke(tmp_path):
    strokes = _read(
        tmp_path,
        "0 0 72 72 re f 0 0 72 72 re W n 0 0 72 72 re f* 0 0 72 72 re W* n",
    )
    assert strokes == []


def test_fill_and_stroke_gives_one_stroke(tmp_path):
    for op in ("B", "B*", "b", "b*", "s"):
        strokes = _read(tmp_path, f"0 0 72 72 re {op}")
        assert len(strokes) == 1, op
        assert strokes[0].closed is True


def test_v_and_y_curves(tmp_path):
    strokes = _read(
        tmp_path,
        f"0 {H} m 72 {H - 72} 72 {H} v S 0 {H} m 0 {H - 72} 72 {H} y S",
    )
    assert len(strokes) == 2
    for s in strokes:
        assert _close(s.points[0], (0, 0)) and _close(s.points[-1], (25.4, 0))
        assert max(p[1] for p in s.points) > 5  # bulges downward on the page
    # v: first control point = current point; curve stays on the start side longer
    v_ctrl = [(0, 0), (0, 0), (25.4, 25.4), (25.4, 0)]
    y_ctrl = [(0, 0), (0, 25.4), (25.4, 0), (25.4, 0)]
    for s, ctrl in zip(strokes, (v_ctrl, y_ctrl)):
        for k in range(101):
            assert _dist_to_polyline(_bezier(*ctrl, k / 100), s.points) <= 0.05


def test_h_closes_subpath(tmp_path):
    strokes = _read(tmp_path, f"0 {H} m 72 {H} l 72 {H - 72} l h S")
    assert len(strokes) == 1
    assert strokes[0].closed is True
    assert len(strokes[0].points) == 3


def test_open_subpath_not_closed_and_multiple_subpaths(tmp_path):
    strokes = _read(tmp_path, f"0 {H} m 72 {H} l 0 {H - 72} m 72 {H - 72} l h S")
    assert [s.closed for s in strokes] == [False, True]


def test_pages_are_numbered_from_zero(tmp_path):
    strokes = _read(tmp_path, square_ops(1, 1, 1), square_ops(2, 2, 2))
    assert [s.page for s in strokes] == [0, 1]


def test_mediabox_height_used_for_y(tmp_path):
    path = make_pdf(tmp_path / "t.pdf", ["0 100 m 72 100 l S"], size_pt=(200, 300))
    (s,) = read_strokes(path)
    assert _close(s.points[0], (0, 200 * 25.4 / 72))


def test_form_xobject_is_followed_with_its_matrix(tmp_path):
    path = make_pdf(tmp_path / "t.pdf", [f"q 1 0 0 1 {mm(10)} 0 cm /Fx Do Q"])
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        form = pdf.make_stream(
            f"0 {H} m 72 {H} l S".encode(),
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form,
            BBox=[0, 0, 1000, 1000],
            Matrix=[1, 0, 0, 1, 0, -72],
        )
        page = pdf.pages[0]
        page.obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Fx=form))
        pdf.save(path)
    (s,) = read_strokes(path)
    assert _close(s.points[0], (10, 25.4), 1e-6)
    assert _close(s.points[1], (35.4, 25.4), 1e-6)


def test_end_path_without_paint_gives_nothing(tmp_path):
    assert _read(tmp_path, "0 0 m 72 72 l n") == []


def _with_form(tmp_path, page_ops, form_ops):
    path = make_pdf(tmp_path / "t.pdf", [page_ops])
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        form = pdf.make_stream(
            form_ops.encode(),
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form,
            BBox=[0, 0, 1000, 1000],
        )
        pdf.pages[0].obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Fx=form))
        pdf.save(path)
    return read_strokes(path)


def test_stray_Q_in_form_does_not_raise(tmp_path):
    strokes = _with_form(tmp_path, "/Fx Do", f"Q 0 {H} m 72 {H} l S")
    assert len(strokes) == 1


def test_stray_Q_in_form_keeps_caller_state(tmp_path):
    strokes = _with_form(
        tmp_path,
        f"q 1 0 0 1 72 0 cm [3 3] 0 d /Fx Do 0 {H} m 72 {H} l S Q",
        "Q Q",
    )
    (s,) = strokes
    assert _close(s.points[0], (25.4, 0)) and s.dashed is True


def test_stray_Q_at_page_level_is_ignored(tmp_path):
    strokes = _read(tmp_path, f"Q 1 0 0 1 72 0 cm Q 0 {H} m 72 {H} l S")
    (s,) = strokes
    assert _close(s.points[0], (25.4, 0))


def test_closing_paint_ops_close_open_path_and_B_does_not(tmp_path):
    path_ops = f"0 {H} m 72 {H} l 72 {H - 72} l"
    for op, closed in (("s", True), ("b", True), ("b*", True), ("B", False), ("S", False)):
        (s,) = _read(tmp_path, f"{path_ops} {op}")
        assert s.closed is closed, op
