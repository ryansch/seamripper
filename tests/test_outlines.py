import pytest
from pdfgen import make_pdf, square_ops
from shapely.affinity import translate
from shapely.geometry import Polygon

from seamripper.outlines import Outline, chain_outlines, dedupe
from seamripper.pdfpaths import Stroke, read_strokes

PAGE = (205.9, 269.4)


def _s(*points, dashed=False, closed=False, page=0):
    return Stroke(page, tuple(points), dashed, closed)


def _u_with_dash(short_by):
    """A 40 x 60 mm U (open at the top, y = 20) and a dashed line across its top."""
    sides = [
        _s((20, 20), (20, 80)),
        _s((20, 80), (60, 80)),
        _s((60, 80), (60, 20)),
    ]
    dash = _s((20 + short_by, 20), (60 - short_by, 20), dashed=True)
    return [*sides, dash]


def test_open_strokes_chain_into_triangle_in_any_order_and_direction():
    strokes = [
        _s((80, 20), (20, 20)),  # reversed
        _s((50, 80), (20, 20)),  # given out of order
        _s((80, 20), (50, 80)),
    ]

    outlines = chain_outlines(strokes, PAGE)

    assert len(outlines) == 1
    assert isinstance(outlines[0], Outline)
    assert outlines[0].page == 0
    assert outlines[0].polygon.area == pytest.approx(0.5 * 60 * 60)
    assert outlines[0].dashed_edges == []


def test_join_within_tolerance_but_not_beyond():
    near = [_s((20, 20), (80, 20)), _s((80.1, 20), (50, 80)), _s((50, 80), (20, 20.1))]
    far = [_s((20, 20), (80, 20)), _s((81, 20), (50, 80)), _s((50, 80), (20, 20))]

    assert len(chain_outlines(near, PAGE)) == 1
    assert chain_outlines(far, PAGE) == []


def test_dashed_stroke_short_of_both_sides_closes_the_gaps():
    outlines = chain_outlines(_u_with_dash(4), PAGE)

    assert len(outlines) == 1
    assert outlines[0].polygon.area == pytest.approx(40 * 60)
    assert len(outlines[0].dashed_edges) == 1
    assert sorted(outlines[0].dashed_edges[0]) == [(24, 20), (56, 20)]


def test_dashed_stroke_too_far_short_gives_nothing():
    assert chain_outlines(_u_with_dash(12), PAGE) == []


def test_solid_gaps_are_not_closed():
    strokes = [_s((20, 20), (20, 80)), _s((20, 80), (60, 80)), _s((60, 80), (60, 20))]
    strokes.append(_s((24, 20), (56, 20)))  # solid, 4 mm short each side

    assert chain_outlines(strokes, PAGE) == []


def test_stub_short_of_solid_end_is_left_as_a_spur():
    # Like the goose bodies: a short solid stub sits beside the dashed line, ~1 mm off
    # the solid curve's end. The dashed end is nearest the stub, but only the jump to
    # the solid end closes the loop.
    strokes = [
        _s((20, 20), (20, 80)),
        _s((20, 80), (60, 80)),
        _s((60, 80), (60, 20)),
        _s((20, 20), (22, 20)),  # stub joined to the left side
        _s((26, 20), (52, 20), dashed=True),
        _s((54, 20), (59, 20.8)),  # stub ~1 mm off the right side's end
    ]

    outlines = chain_outlines(strokes, PAGE)

    assert len(outlines) == 1
    assert outlines[0].polygon.area == pytest.approx(40 * 60, rel=0.01)
    assert len(outlines[0].dashed_edges) == 1
    assert sorted(outlines[0].dashed_edges[0]) == [(26, 20), (52, 20)]


def test_open_stroke_returning_to_its_start_with_a_tick_tail_is_a_loop():
    # Like the goose legs: the path goes round, back through its start, then 3 mm on.
    stroke = _s((40, 80), (20, 80), (20, 20), (60, 20), (60, 80), (40, 80), (40, 77))

    outlines = chain_outlines([stroke], PAGE)

    assert len(outlines) == 1
    assert outlines[0].polygon.area == pytest.approx(40 * 60)
    # the same path drawn backwards: the tick leads into the loop
    reverse = _s(*stroke.points[::-1])
    assert chain_outlines([reverse], PAGE)[0].polygon.area == pytest.approx(40 * 60)


def test_already_closed_stroke_is_a_loop():
    stroke = _s((20, 20), (80, 20), (50, 80), closed=True)

    assert len(chain_outlines([stroke], PAGE)) == 1


def test_small_notch_triangle_is_dropped():
    notch = [_s((20, 20), (26, 20)), _s((26, 20), (23, 25)), _s((23, 25), (20, 20))]

    assert chain_outlines(notch, PAGE) == []


def test_long_thin_loop_is_kept():
    # Small on one side only: kept.
    strokes = [_s((20, 20), (100, 20), (100, 30), (20, 32), closed=True)]

    assert len(chain_outlines(strokes, PAGE)) == 1


def test_test_square_from_re_is_dropped(tmp_path):
    pdf = make_pdf(tmp_path / "sq.pdf", [square_ops(30, 30, 25.4)])
    strokes = read_strokes(pdf)
    assert len(strokes) == 1

    assert chain_outlines(strokes, PAGE) == []


def test_large_axis_aligned_square_is_dropped():
    strokes = [_s((20, 20), (80, 20), (80, 80), (20, 80), closed=True)]

    assert chain_outlines(strokes, PAGE) == []


def test_non_square_rectangle_is_kept():
    strokes = [_s((20, 20), (80, 20), (80, 60), (20, 60), closed=True)]

    assert len(chain_outlines(strokes, PAGE)) == 1


def test_loop_centred_off_page_is_dropped_and_on_page_is_kept():
    def triangle(dy):
        return [_s((20, 20 + dy), (80, 20 + dy), (50, 80 + dy), closed=True)]

    # bbox y 270–330 → centre y 300 on a 269.4 mm page
    assert chain_outlines(triangle(250), PAGE) == []
    assert len(chain_outlines(triangle(0), PAGE)) == 1


def test_loop_straddling_page_edge_kept_by_its_centre():
    # bbox x 180–240: centre x 210 > 205.9, so it belongs to the next page.
    off = [_s((180, 20), (240, 20), (210, 80), closed=True)]
    # bbox x 160–220: centre x 190, on this page.
    on = [_s((160, 20), (220, 20), (190, 80), closed=True)]

    assert chain_outlines(off, PAGE) == []
    assert len(chain_outlines(on, PAGE)) == 1


def test_page_frame_rectangle_is_dropped():
    frame = [_s((0, 0), (206, 0), (206, 269), (0, 269), closed=True)]

    assert chain_outlines(frame, PAGE) == []


def test_unclosable_strokes_are_ignored():
    strokes = [_s((10, 10), (60, 10)), _s((100, 100), (150, 150), (100, 200))]

    assert chain_outlines(strokes, PAGE) == []


def test_two_pieces_on_one_page():
    a = [_s((20, 20), (80, 20)), _s((80, 20), (50, 80)), _s((50, 80), (20, 20))]
    b = [_s((100, 120), (160, 120), (130, 200), closed=True)]

    outlines = chain_outlines(a + b, PAGE)

    assert len(outlines) == 2


def test_loop_centred_off_page_but_with_a_stroke_wholly_on_page_is_kept():
    # Like the 18.5in body on its second page: long solids run off the page to the
    # left (centre off-page), but the dashed line and stubs lie wholly on this page.
    strokes = [
        _s((-150, 20), (-150, 200)),
        _s((-150, 200), (60, 200)),
        _s((-150, 20), (20, 20)),
        _s((60, 200), (60, 30)),
        _s((24, 20), (56, 26), dashed=True),
    ]

    outlines = chain_outlines(strokes, PAGE)

    assert len(outlines) == 1
    assert len(outlines[0].dashed_edges) == 1


def test_leaked_loop_with_every_stroke_off_page_is_dropped():
    strokes = [
        _s((20, 300), (80, 300)),
        _s((80, 300), (50, 360)),
        _s((50, 360), (20, 300)),
    ]

    assert chain_outlines(strokes, PAGE) == []


def test_closed_stroke_crossing_page_edge_with_centre_on_page_is_kept():
    strokes = [_s((150, 20), (230, 20), (190, 100), closed=True)]

    assert len(chain_outlines(strokes, PAGE)) == 1


def _outline(page, poly, overlap):
    return Outline(page, poly, [], page_overlap=overlap)


def test_dedupe_keeps_one_of_translated_copies_preferring_most_on_page():
    shape = Polygon([(150, 20), (260, 20), (200, 120)])
    first = _outline(0, shape, overlap=10.0)
    second = _outline(1, translate(shape, -205.9, 0), overlap=99.0)

    kept = dedupe([first, second])

    assert kept == [second]


def test_dedupe_keeps_different_shapes():
    a = _outline(0, Polygon([(20, 20), (80, 20), (50, 80)]), overlap=1.0)
    b = _outline(1, Polygon([(20, 20), (90, 20), (50, 80)]), overlap=1.0)

    assert len(dedupe([a, b])) == 2


def test_dedupe_records_page_overlap_from_chaining():
    on = chain_outlines([_s((150, 20), (230, 20), (190, 100), closed=True)], PAGE)[0]
    assert on.page_overlap == pytest.approx((205.9 - 150) * 80)
