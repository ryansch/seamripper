"""What the bridge asks of the cutter: who it is, whether it's ready, scan a mat, take a cut file.

Every USB use holds one lock, and every failure leaves here as a `BridgeError` with the plain
sentence the Mac shows. A send that fails after any byte of the file went out is `maybe_sent`:
the cutter may already hold the mat.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from .errors import BridgeError
from .transport import CutterAbsent, Transport, UsbFailure
from .wire import ACK, Reply, ReplyReader, fcm_header, pcscan_command, scan_geometry, write_command

_READY = 0xA0
_IDENTIFY = (("a1", 0xA1), ("firmware", 0xA2), ("a3", 0xA3), ("a4", 0xA4))
_IDENTIFY_LENGTH = 32
# Before a command, replies left over from an earlier exchange are read off and dropped.
_DRAIN_READS = 16
_DRAIN_TIMEOUT_S = 0.05
# Errors from the link or the reply framing that mean "the cutter stopped making sense".
_LINK_ERRORS = (UsbFailure, TimeoutError, ValueError)


log = logging.getLogger(__name__)


@dataclass
class ScanResult:
    width: int
    height: int
    rgb: bytearray
    reply_text: str


def _is_scan_complete(reply: Reply) -> bool:
    return reply.command == "COMPLETE" and reply.fields.get("FUNCTION") == "PCSCAN"


def _is_send_complete(reply: Reply) -> bool:
    return reply.command == "COMPLETE" and reply.fields.get("FUNCTION") == "FCMDOWNLOAD"


@contextmanager
def _plain_errors() -> Iterator[None]:
    """Turn transport errors into the bridge's own: absent, or the cutter stopped answering."""
    try:
        yield
    except BridgeError:
        raise
    except CutterAbsent as e:
        raise BridgeError.absent() from e
    except _LINK_ERRORS as e:
        raise BridgeError.usb_error() from e


class Cutter:
    def __init__(
        self,
        transport: Transport,
        ready_values: frozenset[int],
        clock: Callable[[], float] = time.monotonic,
    ):
        self._transport = transport
        self._ready_values = frozenset(ready_values)
        self._clock = clock
        self._lock = threading.Lock()

    def connected(self) -> bool:
        with self._lock:
            return self._transport.present()

    def usb_info(self) -> dict:
        with self._lock, _plain_errors():
            return self._transport.usb_info()

    def identify(self) -> dict:
        with self._lock, _plain_errors():
            return {
                key: self._transport.control_in(request, _IDENTIFY_LENGTH)
                .split(b"\0", 1)[0]
                .decode("ascii", "replace")
                .strip()
                for key, request in _IDENTIFY
            }

    def ready_byte(self) -> int:
        with self._lock, _plain_errors():
            return self._ready_byte()

    def check_ready(self) -> None:
        with self._lock:
            self._check_ready()

    def _ready_byte(self) -> int:
        answer = self._transport.control_in(_READY, 1)
        if not answer:
            raise UsbFailure("the cutter sent no ready byte")
        return answer[0]

    def _check_ready(self) -> None:
        with _plain_errors():
            ready = self._ready_byte()
        if ready not in self._ready_values:
            raise BridgeError.not_ready()

    def _drain(self) -> None:
        """Read off anything the cutter left on bulk IN, so it can't pass as this command's
        answer. Stops at the first silence."""
        for _ in range(_DRAIN_READS):
            try:
                stale = self._transport.bulk_in(_DRAIN_TIMEOUT_S)
            except TimeoutError:
                return
            if stale:
                log.warning("Dropped a leftover reply from the cutter: %r", stale[:200])

    def _reader(self) -> ReplyReader:
        return ReplyReader(self._transport.bulk_in, self._clock)

    def scan(self, mat: str, dpi: int, deadline_s: float = 300) -> ScanResult:
        try:
            geometry = scan_geometry(mat, dpi)
        except KeyError:
            raise BridgeError.unknown_mat() from None
        if geometry.width <= 0:
            raise BridgeError.bad_request("That scan resolution isn't available.")
        with self._lock:
            self._check_ready()
            with _plain_errors():
                self._drain()
                write_command(self._transport.bulk_out, pcscan_command(geometry, dpi))
                deadline = self._clock() + deadline_s
                replies = self._reader()
                try:
                    while True:
                        reply = replies.next(deadline)
                        if reply.command == "NACK":
                            raise BridgeError.said_no(reply.text)
                        if _is_scan_complete(reply):
                            break
                except Exception:
                    # A COMPLETE whose data then failed: finish the exchange anyway, or the
                    # cutter can stay stuck on its scanning screen.
                    if replies.last_header is not None and _is_scan_complete(replies.last_header):
                        self._ack_quietly()
                    raise
                # The cutter waits for this after every COMPLETE, whatever it said.
                write_command(self._transport.bulk_out, ACK)

            reason = reply.fields.get("REASON")
            if reason == "NOTACCEPT":
                raise BridgeError.not_ready()
            if reason != "SUCCESS":
                raise BridgeError.said_no(reply.text)
            row = geometry.width * 3
            if not reply.data or len(reply.data) % row:
                raise BridgeError.usb_error()
            return ScanResult(
                width=geometry.width,
                height=len(reply.data) // row,
                rgb=reply.data,
                reply_text=reply.text,
            )

    def _ack_quietly(self) -> None:
        try:
            write_command(self._transport.bulk_out, ACK)
        except (CutterAbsent, UsbFailure, TimeoutError):
            pass  # best effort; the scan has already failed

    def send(self, fcm: bytes, deadline_s: float = 60) -> str:
        header = fcm_header(len(fcm))
        header_bytes = len(header.encode("ascii"))
        handed = 0  # bytes handed to bulk_out so far, header included

        def counting_out(chunk: bytes) -> None:
            nonlocal handed
            handed += len(chunk)
            self._transport.bulk_out(chunk)

        with self._lock:
            self._check_ready()
            try:
                self._drain()
                write_command(counting_out, header, fcm)
                return self._send_replies(deadline_s)
            except BridgeError:
                raise
            except (CutterAbsent, *_LINK_ERRORS) as e:
                if handed > header_bytes:
                    raise BridgeError.maybe_sent() from e
                if isinstance(e, CutterAbsent):
                    raise BridgeError.absent() from e
                raise BridgeError.usb_error() from e
            except Exception as e:
                # Anything unforeseen: once a file byte went out, the cutter may hold the mat.
                log.exception("The send failed unexpectedly")
                if handed > header_bytes:
                    raise BridgeError.maybe_sent() from e
                raise BridgeError.usb_error() from e

    def _send_replies(self, deadline_s: float) -> str:
        deadline = self._clock() + deadline_s
        replies = self._reader()
        acked: str | None = None
        while True:
            try:
                reply = replies.next(deadline)
            except TimeoutError:
                if acked is not None:
                    return acked  # wire.ASSUMPTIONS: ACK then silence counts as success
                raise
            if reply.command == "ACK":
                acked = reply.text
            elif reply.command == "NACK":
                raise BridgeError.said_no(reply.text)
            elif reply.command == "COMPLETE" and not _is_send_complete(reply):
                log.warning("Skipped a COMPLETE that isn't for the send: %s", reply.text)
            elif reply.command == "COMPLETE":
                reason = reply.fields.get("REASON")
                if reason == "SUCCESS":
                    return reply.text
                if reason == "NOTACCEPT":
                    raise BridgeError.not_ready()
                raise BridgeError.said_no(reply.text)
