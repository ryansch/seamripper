import itertools
import re

import pytest
from shapely.affinity import rotate, scale, translate
from shapely.geometry import Polygon, box

from seamripper.layout import MATS, DoesNotFit, Placed, cut_outline, layout, mat_svg
from seamripper.library import LibraryPiece


def _piece(poly, pid="pat/15in/1-body", cut=1, mode="cut", allowance=0.0):
    return LibraryPiece(
        id=pid,
        size="15in",
        number="1",
        name="Body",
        cut_count=cut,
        mode=mode,
        allowance_mm=allowance,
        page=1,
        polygon=poly,
    )


def _size(poly):
    minx, miny, maxx, maxy = poly.bounds
    return maxx - minx, maxy - miny


def _assert_valid(mats, mat, margin=1.0, gap=6.0):
    w, h = MATS[mat]
    area = box(margin, margin, w - margin, h - margin)
    for placed in mats:
        for p in placed:
            minx, miny, maxx, maxy = p.polygon.bounds
            assert minx >= margin - 1e-9 and miny >= margin - 1e-9, p.piece_id
            assert maxx <= w - margin + 1e-9 and maxy <= h - margin + 1e-9, p.piece_id
            assert area.buffer(1e-9).contains(p.polygon)
        for a, b in itertools.combinations(placed, 2):
            assert a.polygon.distance(b.polygon) >= gap - 0.01, (a.piece_id, b.piece_id)


def _l_shape(w, h, leg):
    """An L: full-height leg on the left, foot along the bottom."""
    return Polygon([(0, 0), (leg, 0), (leg, h - leg), (w, h - leg), (w, h), (0, h)])


def test_two_squares_share_one_mat():
    sq = box(0, 0, 100, 100)
    mats = layout([_piece(sq, "p/a/1"), _piece(sq, "p/a/2")], "12x12")
    assert len(mats) == 1
    assert len(mats[0]) == 2
    _assert_valid(mats, "12x12")
    for p in mats[0]:
        minx, miny, maxx, maxy = p.polygon.bounds
        assert 1 <= minx and maxx <= 295.67 and 1 <= miny and maxy <= 297.80
    a, b = mats[0]
    assert a.polygon.distance(b.polygon) >= 6.0


def test_twenty_inch_body_fits_long_mat_unrotated():
    mats = layout([_piece(box(0, 0, 293, 522))], "12x24")
    assert len(mats) == 1
    (p,) = mats[0]
    assert not p.rotated
    assert _size(p.polygon) == pytest.approx((293, 522))
    _assert_valid(mats, "12x24")


def test_cut_two_mirrors_second_copy():
    mats = layout([_piece(_l_shape(218, 394, 50), cut=2)], "12x24")
    assert len(mats) == 2
    (first,), (second,) = mats
    assert (first.copy, first.mirrored) == (1, False)
    assert (second.copy, second.mirrored) == (2, True)
    assert not first.rotated and not second.rotated
    _assert_valid(mats, "12x24")

    def leg_on_left(p):
        minx, miny, _, _ = p.polygon.bounds
        # A point in the upper part, near the left edge, lies inside only if the leg is left.
        return p.polygon.contains(box(minx + 1, miny + 1, minx + 2, miny + 2))

    assert leg_on_left(first)
    assert not leg_on_left(second)
    # A reflection keeps the size and area exactly.
    assert _size(second.polygon) == pytest.approx((218, 394))
    assert second.polygon.area == pytest.approx(first.polygon.area)


def test_wide_piece_fits_only_rotated():
    mats = layout([_piece(box(0, 0, 400, 100))], "12x24")
    (p,) = mats[0]
    assert p.rotated
    assert _size(p.polygon) == pytest.approx((100, 400))
    _assert_valid(mats, "12x24")


def test_too_big_raises_with_id_and_size():
    big = _piece(box(0, 0, 300, 300), "pat/20in/1-body")
    with pytest.raises(DoesNotFit) as err:
        layout([_piece(box(0, 0, 50, 50), "pat/20in/2-wing"), big], "12x12")
    e = err.value
    assert e.piece_id == "pat/20in/1-body"
    assert e.width_mm == pytest.approx(300)
    assert e.height_mm == pytest.approx(300)
    assert e.mat == "12x12"
    assert str(e) == "pat/20in/1-body is 300 x 300 mm and does not fit the 12x12 mat"


def test_allowance_grows_bbox():
    mats = layout([_piece(box(0, 0, 100, 100), allowance=5)], "12x12")
    (p,) = mats[0]
    assert _size(p.polygon) == pytest.approx((110, 110))
    _assert_valid(mats, "12x12")


def test_allowance_counts_toward_fit():
    with pytest.raises(DoesNotFit) as err:
        layout([_piece(box(0, 0, 290, 290), allowance=5)], "12x12")
    assert str(err.value) == "pat/15in/1-body is 300 x 300 mm and does not fit the 12x12 mat"


def test_zero_allowance_keeps_vertices():
    poly = _l_shape(80, 120, 30)
    (p,) = layout([_piece(poly)], "12x12")[0]
    minx, miny, _, _ = p.polygon.bounds
    got = [(round(x - minx, 9), round(y - miny, 9)) for x, y in p.polygon.exterior.coords]
    assert got == list(poly.exterior.coords)


def test_trace_piece_is_skipped():
    mats = layout(
        [_piece(box(0, 0, 50, 50), "p/a/1"), _piece(box(0, 0, 50, 50), "p/a/2", mode="trace")],
        "12x12",
    )
    assert [p.piece_id for p in mats[0]] == ["p/a/1"]


def test_only_trace_pieces_give_no_mats():
    assert layout([_piece(box(0, 0, 50, 50), mode="trace")], "12x12") == []


def test_trace_piece_too_big_is_not_an_error():
    assert layout([_piece(box(0, 0, 999, 999), mode="trace")], "12x12") == []


def test_unknown_mat():
    with pytest.raises(ValueError, match="12x18"):
        layout([_piece(box(0, 0, 50, 50))], "12x18")


def test_mixed_shapes_never_overlap_and_stay_inside():
    tri = Polygon([(0, 0), (120, 0), (0, 90)])
    ring = box(0, 0, 70, 70).difference(box(20, 20, 50, 50))
    pieces = [
        _piece(box(0, 0, 200, 60), "p/a/strip", cut=2),
        _piece(_l_shape(140, 180, 40), "p/a/ell", cut=2),
        _piece(tri, "p/a/tri", cut=2),
        _piece(ring, "p/a/ring"),
        _piece(box(0, 0, 30, 250), "p/a/tall", allowance=3),
        _piece(box(0, 0, 280, 40), "p/a/wide", cut=2, allowance=2),
        _piece(box(0, 0, 45, 45), "p/a/small", cut=2),
        _piece(box(0, 0, 400, 50), "p/a/rot"),
    ]
    # The 400 mm piece fits 12x24 only when turned, and 12x12 not at all.
    for mat, chosen, mat_count in (("12x12", pieces[:-1], 3), ("12x24", pieces, 2)):
        mats = layout(chosen, mat)
        assert len(mats) == mat_count
        _assert_valid(mats, mat)
        placed = [p for m in mats for p in m]
        assert all(isinstance(p, Placed) for p in placed)
        assert len(placed) == sum(p.cut_count for p in chosen)


def test_placed_area_equals_source_area():
    poly = _l_shape(140, 180, 40)
    mats = layout([_piece(poly, cut=2), _piece(box(0, 0, 400, 50), "p/a/rot")], "12x24")
    areas = sorted(round(p.polygon.area, 6) for m in mats for p in m)
    assert areas == sorted([round(poly.area, 6)] * 2 + [20000.0])


def test_layout_is_deterministic():
    pieces = [
        _piece(_l_shape(140, 180, 40), "p/a/ell", cut=2),
        _piece(box(0, 0, 200, 60), "p/a/strip", cut=2),
        _piece(box(0, 0, 45, 45), "p/a/small", cut=2),
    ]
    one = layout(pieces, "12x12")
    two = layout(pieces, "12x12")
    assert [mat_svg(m, "12x12") for m in one] == [mat_svg(m, "12x12") for m in two]


def test_mat_svg_canvas_and_paths():
    mats = layout(
        [_piece(_l_shape(218, 394, 50), cut=2), _piece(box(0, 0, 40, 40), "p/a/sq")], "12x24"
    )
    total = sum(len(m) for m in mats)
    svgs = [mat_svg(m, "12x24") for m in mats]
    for svg, placed in zip(svgs, mats, strict=True):
        assert 'width="296.67mm"' in svg
        assert 'height="603.6mm"' in svg
        assert 'viewBox="0 0 296.67 603.6"' in svg
        assert svg.count("<path") == len(placed)
        assert "<text" not in svg
    assert sum(s.count("<path") for s in svgs) == total


def test_mat_svg_12x12_canvas():
    svg = mat_svg([], "12x12")
    assert 'width="296.67mm"' in svg and 'height="298.8mm"' in svg
    assert re.search(r'viewBox="0 0 296.67 298.8"', svg)


def test_piece_that_must_turn_sorts_by_its_turned_height():
    # 400 x 50 must stand 400 tall, so it is placed first (tallest) and shares the mat.
    pieces = [_piece(box(0, 0, 200, 300), "p/a/big"), _piece(box(0, 0, 400, 50), "p/a/rot")]
    mats = layout(pieces, "12x24")
    assert len(mats) == 1
    assert [p.piece_id for p in mats[0]] == ["p/a/rot", "p/a/big"]
    _assert_valid(mats, "12x24")


def test_turn_is_a_rotation_not_a_reflection():
    ell = _l_shape(400, 100, 30)
    (p,) = layout([_piece(ell)], "12x24")[0]
    assert p.rotated

    def norm(g):
        minx, miny, _, _ = g.bounds
        return translate(g, -minx, -miny)

    got = norm(p.polygon)
    flipped = scale(ell, xfact=-1, origin="center")
    assert any(got.equals(norm(rotate(ell, a, origin="center"))) for a in (90, -90))
    assert not any(got.equals(norm(rotate(flipped, a, origin="center"))) for a in (90, -90))


# A 60 x 60 mm C (10 mm walls round a 40 x 40 mm cavity) whose mouth is 4 mm wide:
# a 5 mm allowance closes the mouth and would leave the cavity as a hole.
C_SHAPE = Polygon(
    [
        (0, 0),
        (60, 0),
        (60, 28),
        (50, 28),
        (50, 10),
        (10, 10),
        (10, 50),
        (50, 50),
        (50, 32),
        (60, 32),
        (60, 60),
        (0, 60),
    ]
)


def test_allowance_never_opens_a_hole_in_the_cut_line():
    assert C_SHAPE.buffer(5, join_style="round").interiors  # the hole this guards against

    cut = cut_outline(_piece(C_SHAPE, allowance=5))

    assert list(cut.interiors) == []
    assert cut.exterior.equals(C_SHAPE.buffer(5, join_style="round").exterior)
    (placed,) = layout([_piece(C_SHAPE, allowance=5)], "12x12")
    assert [list(p.polygon.interiors) for p in placed] == [[]]


def test_cut_outline_without_allowance_is_the_piece():
    assert cut_outline(_piece(C_SHAPE)) is C_SHAPE
