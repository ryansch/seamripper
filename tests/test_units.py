from seamripper.units import PT_TO_MM, fmt_mm


def test_pt_to_mm():
    assert PT_TO_MM == 25.4 / 72


def test_whole_number_drops_dot():
    assert fmt_mm(10.0) == "10"


def test_two_decimals():
    assert fmt_mm(296.674) == "296.67"


def test_negative_zero_is_zero():
    assert fmt_mm(-0.001) == "0"


def test_rounding_follows_python_round():
    # round(0.105, 2) == 0.1 because 0.105 is stored as 0.10499999...
    assert fmt_mm(0.105) == "0.1"


def test_trailing_zero_stripped_and_negative_kept():
    assert fmt_mm(1.50) == "1.5"
    assert fmt_mm(-2.25) == "-2.25"
