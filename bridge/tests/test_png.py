import struct
import time
import zlib

import pytest
from seamripper_bridge.png import write_png

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def chunks(blob):
    assert blob[:8] == SIGNATURE
    i = 8
    while i < len(blob):
        (length,) = struct.unpack(">I", blob[i : i + 4])
        kind = blob[i + 4 : i + 8]
        data = blob[i + 8 : i + 8 + length]
        (crc,) = struct.unpack(">I", blob[i + 8 + length : i + 12 + length])
        assert crc == zlib.crc32(kind + data)
        yield kind, data
        i += 12 + length


def test_small_image_round_trips(tmp_path):
    rgb = bytes(range(18))  # 3 x 2 pixels
    path = tmp_path / "a.png"
    write_png(path, 3, 2, rgb)
    found = list(chunks(path.read_bytes()))
    kinds = [kind for kind, _ in found]
    assert kinds[0] == b"IHDR" and kinds[-1] == b"IEND"
    assert set(kinds[1:-1]) == {b"IDAT"}
    assert struct.unpack(">IIBBBBB", found[0][1]) == (3, 2, 8, 2, 0, 0, 0)
    raw = zlib.decompress(b"".join(data for kind, data in found if kind == b"IDAT"))
    assert raw == b"\x00" + rgb[:9] + b"\x00" + rgb[9:]


def test_accepts_bytearray_and_memoryview(tmp_path):
    rgb = bytearray(range(18))
    write_png(tmp_path / "a.png", 3, 2, rgb)
    write_png(tmp_path / "b.png", 3, 2, memoryview(rgb))
    assert (tmp_path / "a.png").read_bytes() == (tmp_path / "b.png").read_bytes()


def test_wrong_length_is_refused(tmp_path):
    with pytest.raises(ValueError):
        write_png(tmp_path / "a.png", 3, 2, bytes(17))


def test_400_dpi_12x24_is_fast(tmp_path):
    width, height = 4672, 9507
    rgb = bytearray(bytes(range(256)) * (width * height * 3 // 256 + 1))[: width * height * 3]
    path = tmp_path / "big.png"
    started = time.monotonic()
    write_png(path, width, height, rgb)
    assert time.monotonic() - started < 20
    with open(path, "rb") as f:
        assert f.read(8) == SIGNATURE
