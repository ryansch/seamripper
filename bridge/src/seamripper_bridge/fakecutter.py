"""A stand-in for the ScanNCut that answers the way the real one did on 2026-12-31.

Tests set its mode attributes to make it refuse, stay silent, or vanish mid-transfer, then read
what the bridge sent from `commands`, `acks` and `received`. It never sleeps: with nothing
queued, `bulk_in` raises `TimeoutError` at once.

Unplugging (setting `absent`, or `unplug_after_out_bytes` firing) drops any half-written command
and every queued reply, as pulling the cable would. `unplug_after_out_bytes` fires once and then
resets to None, so `absent = False` plugs the cutter back in. In `silent` mode a fully written
FCMDOWNLOAD still lands in `received`: a real cutter that stays quiet may have taken the file.
"""

from collections import deque

from .transport import PRODUCT_ID, VENDOR_ID, CutterAbsent, UsbFailure

_IDENTIFY = {
    0xA1: b"3864301288",
    0xA2: b"1.87",
    0xA3: b"01",
    0xA4: b"00",
}
_READY = 0xA0
_CHUNK = 4096
_FCM_PREFIX = b"@BCCL EXECUTE FUNCTION=FCMDOWNLOAD "
_DATA_MARK = b" DATA="
_HOST_ACK = "@BCCL ACK"
_ACK = b"@BCCL ACK\r"
_NACK = b"@BCCL NACK REASON=ERROR\r"
_PATTERN = bytes(range(256)) * 16


def _fields(text: str) -> dict[str, str]:
    fields = {}
    for word in text.split(" "):
        key, sep, value = word.partition("=")
        if sep:
            fields[key] = value
    return fields


class FakeCutter:
    def __init__(self):
        self._absent = False
        self.not_on_home = False
        self.nack = False
        self.silent = False
        self.ack_only = False
        self.unplug_after_out_bytes: int | None = None
        self.ready_byte = 1
        self.extra_rows = 1

        self.commands: list[str] = []
        self.acks: list[str] = []
        self.received: list[bytes] = []
        self.out_bytes = 0

        self._replies: deque[memoryview] = deque()
        self._reset_command()

    @property
    def absent(self) -> bool:
        return self._absent

    @absent.setter
    def absent(self, value: bool) -> None:
        if value:
            self._reset_command()
            self._replies.clear()
        self._absent = value

    def _reset_command(self) -> None:
        self._text = bytearray()
        self._data: bytearray | None = None
        self._need = 0

    def _check_present(self) -> None:
        if self.absent:
            raise CutterAbsent("the fake cutter is unplugged")

    def present(self) -> bool:
        return not self.absent

    def usb_info(self) -> dict:
        self._check_present()
        return {
            "vendor_id": f"{VENDOR_ID:04x}",
            "product_id": f"{PRODUCT_ID:04x}",
            "product": "Brother ScanNCut Machine",
            "serial": "3864301288",
        }

    def control_in(self, request: int, length: int) -> bytes:
        self._check_present()
        if request == _READY:
            return bytes([self.ready_byte])[:length]
        if request in _IDENTIFY:
            return _IDENTIFY[request].ljust(32, b"\0")[:length]
        raise UsbFailure(f"the fake cutter stalls control request {request:#04x}")

    def bulk_out(self, data: bytes) -> None:
        self._check_present()
        self.out_bytes += len(data)
        if self.unplug_after_out_bytes is not None and (
            self.out_bytes >= self.unplug_after_out_bytes
        ):
            self.unplug_after_out_bytes = None
            self.absent = True
            raise CutterAbsent("the fake cutter was unplugged mid-write")

        data = bytes(data)
        i = 0
        while i < len(data):
            if self._data is not None and len(self._data) < self._need:
                take = min(self._need - len(self._data), len(data) - i)
                self._data += data[i : i + take]
                i += take
                continue
            cr = data.find(b"\r", i)
            end = len(data) if cr == -1 else cr
            self._text += data[i:end]
            i = end
            fcm = self._data is None and self._text.startswith(_FCM_PREFIX)
            if fcm and self._text.endswith(_DATA_MARK):
                self._need = int(_fields(self._text.decode("ascii"))["SIZE"])
                self._data = bytearray()
            if cr != -1:
                i = cr + 1
                self._complete()

    def bulk_in(self, timeout_s: float) -> bytes:
        self._check_present()
        if not self._replies:
            raise TimeoutError("the fake cutter has nothing to say")
        head = self._replies[0]
        chunk = bytes(head[:_CHUNK])
        if len(head) > _CHUNK:
            self._replies[0] = head[_CHUNK:]
        else:
            self._replies.popleft()
        return chunk

    def _queue(self, *parts: bytes) -> None:
        self._replies.extend(memoryview(part) for part in parts if part)

    def _complete(self) -> None:
        text = self._text.decode("ascii")
        data = self._data
        self._reset_command()
        self.commands.append(text)

        if text == _HOST_ACK:
            self.acks.append(text)
            return
        function = _fields(text).get("FUNCTION")
        if self.silent:
            if function == "FCMDOWNLOAD":
                self.received.append(bytes(data or b""))
            return
        if self.nack:
            self._queue(_NACK)
            return

        if function not in ("PCSCAN", "FCMDOWNLOAD"):
            self._queue(_NACK)
            return
        if self.not_on_home:
            self._queue(_ACK, f"@BCCL COMPLETE FUNCTION={function} REASON=NOTACCEPT\r".encode())
            return
        if function == "PCSCAN":
            self._scan(text)
        else:
            self.received.append(bytes(data or b""))
            self._queue(_ACK)
            if not self.ack_only:
                self._queue(b"@BCCL COMPLETE FUNCTION=FCMDOWNLOAD REASON=SUCCESS\r")

    def _scan(self, text: str) -> None:
        fields = _fields(text)
        width = int(fields["SIZE_X"]) // 16 * 16
        height = int(fields["SIZE_Y"]) + self.extra_rows
        size = width * height * 3
        pixels = bytearray(size)
        step = len(_PATTERN)
        for start in range(0, size - step + 1, step):
            pixels[start : start + step] = _PATTERN
        whole = size - size % step
        pixels[whole:] = _PATTERN[: size - whole]
        self._queue(
            _ACK,
            f"@BCCL COMPLETE FUNCTION=PCSCAN SIZE={size} DATA=".encode(),
            pixels,
            b" REASON=SUCCESS\r",
        )
