import math

import pytest
from pdfgen import make_pdf, square_ops
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon
from shapely.ops import unary_union

from seamripper.outlines import JoinError, Outline, chain_outlines, dedupe, join_at_dashes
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


@pytest.mark.parametrize("side", [20.0, 25.4, 50.8, 50.4])
def test_standard_test_square_is_dropped(side):
    strokes = [_s((20, 20), (20 + side, 20), (20 + side, 20 + side), (20, 20 + side), closed=True)]

    assert chain_outlines(strokes, PAGE) == []


@pytest.mark.parametrize("side", [30.0, 60.0])
def test_square_of_another_size_is_kept(side):
    # Only squares the size of a 1 cm / 1 inch / 2 cm / 2 inch test square are dropped.
    strokes = [_s((20, 20), (20 + side, 20), (20 + side, 20 + side), (20, 20 + side), closed=True)]

    assert len(chain_outlines(strokes, PAGE)) == 1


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
    assert sorted(len(o.sources) for o in outlines) == [1, 3]  # the strokes each came from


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


def _rotated_outline(polygon, dash, angle, dx, dy):
    """An Outline of `polygon` with dashed edge `dash`, rotated about the origin and moved."""
    moved = translate(rotate(polygon, angle, origin=(0, 0)), dx, dy)
    ends = translate(rotate(Polygon([*dash, dash[0]]), angle, origin=(0, 0)), dx, dy)
    a, b = list(ends.exterior.coords)[:2]
    return Outline(0, moved, [(a, b)])


def _body(dash_len=40.0):
    """A 40 x 60 body (x 0..40, y 30..90) whose top edge is dashed (centred)."""
    inset = (40 - dash_len) / 2
    body = Polygon([(0, 30), (40, 30), (40, 90), (0, 90)])
    return Outline(0, body, [((inset, 30), (40 - inset, 30))])


def _neck(dash_len=40.0, angle=30.0):
    """A 40 x 30 neck whose bottom edge is dashed, rotated and placed elsewhere."""
    neck = Polygon([(0, 0), (40, 0), (40, 30), (0, 30)])
    inset = (40 - dash_len) / 2
    return _rotated_outline(neck, ((inset, 30), (40 - inset, 30)), angle, 150, 70)


def test_join_at_dashes_joins_rotated_neck_to_body():
    body = _body()
    neck = _neck()
    joined = join_at_dashes(moving=neck, fixed=body)
    assert isinstance(joined, Polygon)
    minx, miny, maxx, maxy = joined.bounds
    assert maxx - minx == pytest.approx(40, abs=0.05)
    assert maxy - miny == pytest.approx(90, abs=0.05)
    assert (minx, miny) == pytest.approx((0, 0), abs=0.05)  # fixed did not move
    assert joined.area == pytest.approx(3600, rel=0.005)


def test_join_at_dashes_keeps_fixed_orientation_when_body_moves():
    joined = join_at_dashes(moving=_body(), fixed=_neck())
    neck = _neck().polygon
    assert joined.area == pytest.approx(3600, rel=0.005)
    # the neck stays where it was printed, and the body lies outside it
    assert joined.intersection(neck).area == pytest.approx(neck.area, rel=0.005)


def test_join_at_dashes_never_reflects():
    # an asymmetric body (notch on its lower left), rotated 50 degrees before joining
    body = Polygon([(0, 30), (40, 30), (40, 90), (20, 90), (20, 70), (0, 70)])
    moving = _rotated_outline(body, ((0, 30), (40, 30)), 50, -20, 10)
    fixed = _neck(angle=0.0)  # x 150..190, y 70..100, dashed bottom edge
    joined = join_at_dashes(moving=moving, fixed=fixed)
    expected = translate(Polygon([(0, 0), (40, 0), (40, 90), (20, 90), (20, 70), (0, 70)]), 150, 70)
    assert joined.symmetric_difference(expected).area < 0.005 * expected.area


@pytest.mark.parametrize(("neck_len", "ok"), [(41.5, False), (40.6, True)])
def test_join_at_dashes_checks_dash_lengths(neck_len, ok):
    body = _body(40.0)
    neck = Outline(
        0, Polygon([(0, 0), (41.5, 0), (41.5, 30), (0, 30)]), [((0, 30), (neck_len, 30))]
    )
    if ok:
        join_at_dashes(moving=neck, fixed=body, len_tol_mm=1.0)
    else:
        with pytest.raises(JoinError):
            join_at_dashes(moving=neck, fixed=body, len_tol_mm=1.0)


def test_join_at_dashes_requires_a_dashed_edge():
    plain = Outline(0, Polygon([(0, 0), (40, 0), (40, 30), (0, 30)]), [])
    with pytest.raises(JoinError):
        join_at_dashes(moving=plain, fixed=_body())


def test_join_at_dashes_ignores_zero_length_dashed_edges():
    body = _body()
    body.dashed_edges.append(((5, 50), (5.0001, 50)))
    joined = join_at_dashes(moving=_neck(), fixed=body)
    assert joined.area == pytest.approx(3600, rel=0.005)


def test_join_at_dashes_rejects_two_dashed_edges():
    body = _body()
    body.dashed_edges.append(((0, 90), (40, 90)))
    with pytest.raises(JoinError):
        join_at_dashes(moving=_neck(), fixed=body)


def test_join_at_dashes_closes_slit_where_dash_stops_short_of_the_sides():
    # As in the real file: the dash stops 4 mm short of the right side, and the two
    # parts bridge that gap differently, leaving a thin wedge between them at the seam.
    neck = Outline(0, Polygon([(0, 0), (40, 0), (40, 30), (0, 30)]), [((0, 30), (36, 30))])
    body = Polygon([(0, 30), (36, 30), (40, 30.8), (40, 90), (0, 90)])
    joined = join_at_dashes(moving=Outline(0, body, [((0, 30), (36, 30))]), fixed=neck)
    rectangle = Polygon([(0, 0), (40, 0), (40, 90), (0, 90)])
    assert joined.symmetric_difference(rectangle).area < 0.01  # no notch left
    assert joined.exterior.hausdorff_distance(rectangle.exterior) < 0.01


@pytest.mark.parametrize(
    "far_edge",
    [
        # a 1.5 mm wide, 10 mm deep slot in the bottom edge, 50 mm from the seam
        [(40, 90), (20.75, 90), (20.75, 80), (19.25, 80), (19.25, 90), (0, 90)],
        # a V-dart 1 mm wide at its mouth and 30 mm deep
        [(40, 90), (20.5, 90), (20, 60), (19.5, 90), (0, 90)],
    ],
)
def test_join_at_dashes_keeps_narrow_features_away_from_the_seam(far_edge):
    neck = Outline(0, Polygon([(0, 0), (40, 0), (40, 30), (0, 30)]), [((0, 30), (40, 30))])
    body = Polygon([(0, 30), (40, 30), *far_edge])
    joined = join_at_dashes(moving=Outline(0, body, [((0, 30), (40, 30))]), fixed=neck)
    raw = unary_union([neck.polygon, body])
    assert joined.exterior.hausdorff_distance(raw.exterior) < 0.01


def test_join_at_dashes_rejects_a_hole():
    ring = Polygon([(0, 0), (40, 0), (40, 30), (0, 30)], [[(10, 5), (30, 5), (30, 15), (10, 15)]])
    neck = Outline(0, ring, [((0, 30), (40, 30))])
    with pytest.raises(JoinError, match="hole"):
        join_at_dashes(moving=_body(), fixed=neck)


def test_figure_eight_records_the_dropped_lobe():
    # Crosses itself at (46.67, 46.67): a 533 mm² lobe and a 2133 mm² lobe.
    strokes = [_s((20, 20), (100, 100), (100, 20), (20, 60), closed=True)]

    (outline,) = chain_outlines(strokes, PAGE)

    assert outline.polygon.area == pytest.approx(2133.3, abs=0.5)
    assert outline.dropped_area_mm2 == pytest.approx(533.3, abs=0.5)


def test_tiny_crossing_loop_is_fixed_silently():
    # A 40 x 60 mm loop whose last corner overshoots, leaving a 1 x 1 mm crossing loop.
    strokes = [_s((20, 20), (60, 20), (60, 80), (19, 80), (19, 81), (20, 81), closed=True)]

    (outline,) = chain_outlines(strokes, PAGE)

    assert outline.polygon.area == pytest.approx(40 * 60)
    assert outline.dropped_area_mm2 == 0.0


def test_simple_outline_drops_nothing():
    (outline,) = chain_outlines([_s((20, 20), (80, 20), (50, 80), closed=True)], PAGE)

    assert outline.dropped_area_mm2 == 0.0


def test_ring_of_many_separate_segments_chains_without_recursion_error():
    n = 1500
    r = 300.0
    ring = [
        (400 + r * math.cos(2 * math.pi * k / n), 400 + r * math.sin(2 * math.pi * k / n))
        for k in range(n)
    ]
    strokes = [_s(ring[k], ring[(k + 1) % n]) for k in range(n)]

    outlines = chain_outlines(strokes, (800.0, 800.0))

    assert len(outlines) == 1
    assert outlines[0].polygon.area == pytest.approx(math.pi * r * r, rel=0.001)


def test_figure_eight_with_a_spike_still_records_the_dropped_lobe():
    # make_valid gives GeometryCollection([MultiPolygon, LineString]) here.
    stroke = _s((20, 20), (100, 100), (100, 20), (20, 60), (10, 65), (20, 60), closed=True)

    (outline,) = chain_outlines([stroke], PAGE)

    assert outline.polygon.area == pytest.approx(2133.3, abs=0.5)
    assert outline.dropped_area_mm2 == pytest.approx(533.3, abs=0.5)
