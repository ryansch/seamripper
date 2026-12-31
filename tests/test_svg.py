from shapely.geometry import Polygon

from seamripper.svg import parse_path_d, piece_svg, polygon_path_d


def _coords(poly: Polygon) -> list[list[tuple[float, float]]]:
    return [list(poly.exterior.coords)] + [list(r.coords) for r in poly.interiors]


def test_round_trip_with_hole_within_half_a_hundredth():
    poly = Polygon(
        [(0.123456, 0.0), (100.004, 0.0), (100.0, 50.0), (-3.33333, 50.0)],
        [[(10.0, 10.0), (20.0, 10.0), (20.0, 20.0001), (10.0, 20.0)]],
    )
    back = parse_path_d(polygon_path_d(poly))
    assert len(back.interiors) == 1
    for ring_a, ring_b in zip(_coords(poly), _coords(back), strict=True):
        assert len(ring_a) == len(ring_b)
        for (ax, ay), (bx, by) in zip(ring_a, ring_b, strict=True):
            assert abs(ax - bx) <= 0.005 + 1e-9
            assert abs(ay - by) <= 0.005 + 1e-9


def test_path_d_format():
    d = polygon_path_d(Polygon([(0, 0), (10.5, 0), (10.5, 2.25)]))
    assert d == "M 0 0 L 10.5 0 L 10.5 2.25 Z"


def test_piece_svg_moves_bbox_to_origin_true_size():
    svg = piece_svg(Polygon([(30, 40), (130, 40), (130, 90), (30, 90)]))
    assert 'width="100mm" height="50mm" viewBox="0 0 100 50"' in svg
    assert 'fill="none" stroke="#000000" stroke-width="0.1"' in svg
    assert 'd="M 0 0 L 100 0 L 100 50 L 0 50 Z"' in svg
