"""Write an 8-bit RGB PNG one row at a time, so a 133 MB scan is never copied whole."""

import struct
import zlib
from pathlib import Path

SIGNATURE = b"\x89PNG\r\n\x1a\n"
_IDAT_SIZE = 64 * 1024
_NO_FILTER = b"\x00"


def _chunk(f, kind: bytes, data: bytes | bytearray) -> None:
    f.write(struct.pack(">I", len(data)))
    f.write(kind)
    f.write(data)
    f.write(struct.pack(">I", zlib.crc32(data, zlib.crc32(kind))))


def write_png(path: Path, width: int, height: int, rgb: bytes | bytearray | memoryview) -> None:
    pixels = memoryview(rgb).cast("B")
    row = width * 3
    if width <= 0 or height <= 0 or len(pixels) != row * height:
        raise ValueError(f"{len(pixels)} bytes isn't a {width} x {height} RGB image")

    compressor = zlib.compressobj(6)
    pending = bytearray()
    with open(path, "wb") as f:
        f.write(SIGNATURE)
        _chunk(f, b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        for start in range(0, len(pixels), row):
            pending += compressor.compress(_NO_FILTER)
            pending += compressor.compress(pixels[start : start + row])
            if len(pending) >= _IDAT_SIZE:
                _chunk(f, b"IDAT", pending)
                pending.clear()
        pending += compressor.flush()
        _chunk(f, b"IDAT", pending)
        _chunk(f, b"IEND", b"")
