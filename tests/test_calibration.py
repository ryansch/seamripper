import xml.etree.ElementTree as ET

from seamripper.calibration import MAT_12X12_CUT_AREA_MM, calibration_svg

SVG = "{http://www.w3.org/2000/svg}"


def _root():
    return ET.fromstring(calibration_svg())


def test_root_is_svg_in_mm_with_matching_viewbox():
    root = _root()
    assert root.tag == f"{SVG}svg"
    assert root.get("width") == "120mm" and root.get("height") == "120mm"
    assert root.get("viewBox") == "0 0 120 120"


def test_exactly_one_path_and_nothing_else_drawn():
    root = _root()
    children = list(root.iter())[1:]
    assert [c.tag for c in children] == [f"{SVG}path"]


def _corners(d):
    tokens, pts, x, y = d.split(), [], 0.0, 0.0
    i = 0
    while i < len(tokens):
        cmd = tokens[i]
        if cmd == "M":
            x, y = float(tokens[i + 1]), float(tokens[i + 2])
            i += 3
        elif cmd == "H":
            x = float(tokens[i + 1])
            i += 2
        elif cmd == "V":
            y = float(tokens[i + 1])
            i += 2
        elif cmd == "Z":
            i += 1
            continue
        else:
            raise AssertionError(f"unexpected command {cmd}")
        pts.append((x, y))
    return pts


def test_square_is_100mm_each_side_and_closed():
    d = _root().find(f"{SVG}path").get("d")
    assert d.endswith("Z")
    pts = _corners(d)
    assert pts == [(10, 10), (110, 10), (110, 110), (10, 110)]
    sides = [abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(pts, pts[1:] + pts[:1])]
    assert sides == [100.0, 100.0, 100.0, 100.0]


def test_no_transform_anywhere():
    assert all(el.get("transform") is None for el in _root().iter())


def test_stroke_only():
    path = _root().find(f"{SVG}path")
    assert path.get("fill") == "none" and path.get("stroke") == "#000000"
    assert path.get("stroke-width") == "0.1"


def _mm(value):
    assert value.endswith("mm")
    return float(value.removesuffix("mm"))


def test_fits_12x12_cut_area():
    root = _root()
    mat_w, mat_h = MAT_12X12_CUT_AREA_MM
    assert _mm(root.get("width")) <= mat_w
    assert _mm(root.get("height")) <= mat_h
    min_x, min_y, vb_w, vb_h = (float(v) for v in root.get("viewBox").split())
    for x, y in _corners(root.find(f"{SVG}path").get("d")):
        assert min_x <= x <= min_x + vb_w
        assert min_y <= y <= min_y + vb_h
