"""Builds the 100 mm calibration square SVG used to verify physical cut scale."""

SQUARE_MM = 100.0
MARGIN_MM = 10.0
MAT_12X12_CUT_AREA_MM = (296.67, 298.80)


def _num(value: float) -> str:
    """Format a millimetre value without a trailing `.0` (100.0 -> "100").

    Only for the calibration constants in this module. The `:g` format keeps just 6
    significant digits, so it must not be reused for pattern geometry.
    """
    return f"{value:g}"


def calibration_svg() -> str:
    """Return an SVG document with one closed SQUARE_MM square, inset by MARGIN_MM.

    One user unit is one millimetre: width/height in mm equal the viewBox extent.
    """
    size = _num(SQUARE_MM + 2 * MARGIN_MM)
    near = _num(MARGIN_MM)
    far = _num(MARGIN_MM + SQUARE_MM)
    d = f"M {near} {near} H {far} V {far} H {near} Z"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}mm" height="{size}mm"'
        f' viewBox="0 0 {size} {size}">\n'
        f'  <path d="{d}" fill="none" stroke="#000000" stroke-width="0.1"/>\n'
        "</svg>\n"
    )
