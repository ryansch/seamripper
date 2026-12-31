"""The ScanNCut's USB command protocol, without USB.

Commands go out one piece per bulk write: every word, every space, every `=`, then `\\r`.
`write_command` is the only code allowed to write to bulk OUT, and it refuses anything but the
three commands the bridge needs (see `guard`). Replies come back as `@BCCL <COMMAND> KEY=VALUE...`
ending at `\\r`, or at ` DATA=` followed by exactly `SIZE` raw bytes and the rest of the header.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

ACK = "@BCCL ACK"
_FCMDOWNLOAD = "@BCCL EXECUTE FUNCTION=FCMDOWNLOAD "
_ALLOWED_PREFIXES = (
    _FCMDOWNLOAD,
    "@BCCL EXECUTE FUNCTION=PCSCAN ",
)
_DATA_SLICE = 1024 * 1024
_MAX_HEADER = 4096
_MAX_SIZE = 512 * 1024 * 1024
_DATA_MARK = b" DATA="
_TOKEN = re.compile(r"[^ =]+| |=")

ASSUMPTIONS: tuple[str, ...] = (
    (
        "FCMDOWNLOAD is sent with the same word-by-word writes as PCSCAN, "
        "with the raw FCM bytes written right after DATA=."
    ),
    (
        "FCMDOWNLOAD answers ACK and then COMPLETE FUNCTION=FCMDOWNLOAD REASON=SUCCESS, "
        "and an ACK followed by silence until the deadline also counts as success."
    ),
    "The ready byte reads 0x01 on the Home screen; what its other values mean is not yet known.",
)


class Forbidden(Exception):
    """A command the bridge must never send to the cutter."""


@dataclass(frozen=True)
class ScanGeometry:
    offset_x: int
    offset_y: int
    width: int
    height: int


BASE_200 = {
    "12x12": ScanGeometry(23, 514, 2336, 2353),
    "12x24": ScanGeometry(23, 514, 2336, 4753),
}


@dataclass
class Reply:
    command: str
    fields: dict[str, str]
    data: bytearray | None
    text: str


def split_tokens(text: str) -> list[bytes]:
    """Split a command into the pieces the cutter wants as separate writes."""
    return [token.encode("ascii") for token in _TOKEN.findall(text)]


def guard(text: str) -> None:
    """Raise `Forbidden` unless `text` is one of the commands the bridge may send."""
    if "FIRMUPDATE" in text.upper():
        raise Forbidden("firmware update commands are never sent")
    if any(not " " <= c <= "~" for c in text):
        raise Forbidden("a command may only hold printable ASCII")
    if text != ACK and not text.startswith(_ALLOWED_PREFIXES):
        raise Forbidden(f"not a command the bridge sends: {text!r}")


def write_command(out: Callable[[bytes], None], text: str, data: bytes | None = None) -> None:
    """Write one command to bulk OUT through `out`: each token, then `data`, then `\\r`."""
    guard(text)
    if text.startswith(_FCMDOWNLOAD):
        if data is None or text != fcm_header(len(data)):
            raise ValueError("FCMDOWNLOAD must be exactly fcm_header(len(data)), with the data")
    elif data is not None:
        raise ValueError("data can only follow an FCMDOWNLOAD command")
    for token in split_tokens(text):
        out(token)
    if data is not None:
        for start in range(0, len(data), _DATA_SLICE):
            out(data[start : start + _DATA_SLICE])
    out(b"\r")


def scan_geometry(mat: str, dpi: int) -> ScanGeometry:
    """The scan area for `mat` at `dpi`: the 200 dpi values scaled, width a multiple of 16."""
    base = BASE_200[mat]

    def scaled(v: int) -> int:
        # floor(v * dpi / 200 + 0.5), in integers
        return (2 * v * dpi + 200) // 400

    return ScanGeometry(
        offset_x=scaled(base.offset_x),
        offset_y=scaled(base.offset_y),
        width=base.width * dpi // (200 * 16) * 16,
        height=scaled(base.height),
    )


def pcscan_command(g: ScanGeometry, dpi: int) -> str:
    return (
        f"@BCCL EXECUTE FUNCTION=PCSCAN RESOLUTION={dpi} OFFSET_X={g.offset_x} "
        f"OFFSET_Y={g.offset_y} SIZE_X={g.width} SIZE_Y={g.height} "
        "COLORPARAM=1 SKEWCORRECTION=ON FORMAT=RGB"
    )


def fcm_header(size: int) -> str:
    return f"@BCCL EXECUTE FUNCTION=FCMDOWNLOAD SIZE={size} DATA="


def _parse_fields(words: list[str]) -> dict[str, str]:
    fields = {}
    for word in words:
        key, sep, value = word.partition("=")
        if sep:
            fields[key] = value
    return fields


class ReplyReader:
    """Reads replies from bulk IN, one `next()` per reply, keeping any bytes left over."""

    def __init__(
        self,
        read: Callable[[float], bytes],
        clock: Callable[[], float] = time.monotonic,
    ):
        self._read = read
        self._clock = clock
        self._buf = bytearray()
        # The header of the latest reply, set before its data is read, so a caller can still
        # finish the exchange (ACK a COMPLETE) when the data then fails.
        self.last_header: Reply | None = None

    def _chunk(self, deadline: float) -> bytes:
        """The next non-empty chunk from bulk IN, or `TimeoutError` past `deadline`."""
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise TimeoutError("the cutter did not answer in time")
            try:
                chunk = self._read(remaining)
            except TimeoutError:
                continue
            if chunk:
                return chunk

    def _header(self, deadline: float, stop_at_data: bool) -> tuple[str, bool]:
        """Take header text up to `\\r` (or ` DATA=`); return it and whether data follows."""
        while True:
            cr = self._buf.find(b"\r")
            mark = self._buf.find(_DATA_MARK) if stop_at_data else -1
            if mark != -1 and (cr == -1 or mark < cr):
                end = mark + len(_DATA_MARK)
                text = self._buf[:mark].decode("ascii", "replace")
                del self._buf[:end]
                return text, True
            if cr != -1:
                text = self._buf[:cr].decode("ascii", "replace")
                del self._buf[: cr + 1]
                return text, False
            if len(self._buf) > _MAX_HEADER:
                raise ValueError("reply header is too long")
            self._buf += self._chunk(deadline)

    def next(self, deadline: float) -> Reply:
        head, has_data = self._header(deadline, stop_at_data=True)
        words = head.split(" ")
        if words[:1] == ["@BCCL"]:
            words = words[1:]
        command = words[0] if words else ""
        fields = _parse_fields(words[1:])
        self.last_header = Reply(command=command, fields=dict(fields), data=None, text=head)
        if not has_data:
            return Reply(command=command, fields=fields, data=None, text=head)

        try:
            size = int(fields["SIZE"])
        except (KeyError, ValueError):
            raise ValueError(f"reply with data has no usable SIZE: {head!r}") from None
        if size < 0 or size > _MAX_SIZE:
            raise ValueError(f"reply SIZE out of range: {size}")

        data = bytearray(size)
        view = memoryview(data)
        filled = min(size, len(self._buf))
        view[:filled] = self._buf[:filled]
        del self._buf[:filled]
        while filled < size:
            chunk = self._chunk(deadline)
            take = min(size - filled, len(chunk))
            view[filled : filled + take] = chunk[:take]
            filled += take
            if take < len(chunk):
                self._buf += chunk[take:]
        view.release()

        tail, _ = self._header(deadline, stop_at_data=False)
        fields.update(_parse_fields(tail.split(" ")))
        return Reply(command=command, fields=fields, data=data, text=head + tail)
