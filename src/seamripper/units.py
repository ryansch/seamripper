"""Unit conversion and number formatting."""

PT_TO_MM = 25.4 / 72


def fmt_mm(x: float) -> str:
    """Format millimetres with 0.01 mm precision, trailing zeros stripped, no "-0"."""
    s = f"{round(x, 2):.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s
