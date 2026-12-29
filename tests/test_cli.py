import pytest

from seamripper.calibration import calibration_svg
from seamripper.cli import main


def test_calibrate_writes_file(tmp_path):
    out = tmp_path / "calibrate.svg"
    assert main(["calibrate", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == calibration_svg()


def test_calibrate_overwrites_existing(tmp_path):
    out = tmp_path / "calibrate.svg"
    out.write_text("old")
    assert main(["calibrate", "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == calibration_svg()


def test_missing_folder_is_clean_error(tmp_path, capsys):
    out = tmp_path / "nope" / "calibrate.svg"
    assert main(["calibrate", "--out", str(out)]) == 2
    err = capsys.readouterr().err
    assert err == f"seamripper: folder does not exist: {out.parent}\n"


def test_parent_is_a_file_is_clean_error(tmp_path, capsys):
    parent = tmp_path / "afile"
    parent.write_text("not a folder")
    out = parent / "calibrate.svg"
    assert main(["calibrate", "--out", str(out)]) == 2
    assert capsys.readouterr().err == f"seamripper: not a folder: {parent}\n"


def test_unwritable_out_is_clean_error(tmp_path, capsys):
    assert main(["calibrate", "--out", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("seamripper: cannot write")
    assert "Traceback" not in err


def test_success_message(tmp_path, capsys):
    out = tmp_path / "calibrate.svg"
    assert main(["calibrate", "--out", str(out)]) == 0
    assert capsys.readouterr().out == f"wrote {out} (100 x 100 mm square)\n"


def test_no_subcommand_prints_usage(capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_calibrate_requires_out(capsys):
    with pytest.raises(SystemExit) as e:
        main(["calibrate"])
    assert e.value.code == 2
