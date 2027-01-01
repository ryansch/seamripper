"""The USB link to the cutter: one small interface, the real pyusb version, and its errors.

Everything above this module talks to a `Transport`, so tests swap in `FakeCutter`. Only
`wire.write_command` may call `bulk_out`.
"""

import errno
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

VENDOR_ID = 0x04F9
PRODUCT_ID = 0x210F
_INTERFACE = 0
_EP_OUT = 0x01
_EP_IN = 0x82
_CONTROL_IN = 0xC1
_CONTROL_TIMEOUT_MS = 2000
_WRITE_TIMEOUT_MS = 10000
_READ_SIZE = 4096
_LIBUSB_ERROR_NO_DEVICE = -4


class CutterAbsent(Exception):
    """The cutter is not plugged in or not switched on."""


class UsbFailure(Exception):
    """A USB transfer to or from the cutter failed."""


@runtime_checkable
class Transport(Protocol):
    def present(self) -> bool: ...

    def usb_info(self) -> dict: ...

    def control_in(self, request: int, length: int) -> bytes: ...

    def bulk_out(self, data: bytes) -> None: ...

    def bulk_in(self, timeout_s: float) -> bytes: ...


class UsbTransport:
    """The real cutter through pyusb. Finds the device again after it was unplugged."""

    def __init__(self):
        import usb.core
        import usb.util

        self._core = usb.core
        self._util = usb.util
        self._dev = None

    def _find(self):
        return self._core.find(idVendor=VENDOR_ID, idProduct=PRODUCT_ID)

    def _device(self):
        if self._dev is None:
            dev = self._find()
            if dev is None:
                raise CutterAbsent("the cutter is not connected")
            try:
                try:
                    dev.get_active_configuration()
                except self._core.USBError:
                    dev.set_configuration()
                try:
                    if dev.is_kernel_driver_active(_INTERFACE):
                        dev.detach_kernel_driver(_INTERFACE)
                except (NotImplementedError, self._core.USBError):
                    pass  # platforms without kernel drivers to detach
                self._util.claim_interface(dev, _INTERFACE)
            except self._core.USBError as e:
                self._util.dispose_resources(dev)
                raise self._failure(e) from e
            self._dev = dev
        return self._dev

    def _drop(self) -> None:
        if self._dev is not None:
            try:
                self._util.dispose_resources(self._dev)
            except self._core.USBError:
                pass
            self._dev = None

    @staticmethod
    def _gone(e: Exception) -> bool:
        return (
            getattr(e, "errno", None) == errno.ENODEV
            or getattr(e, "backend_error_code", None) == _LIBUSB_ERROR_NO_DEVICE
        )

    def _failure(self, e: Exception) -> Exception:
        if self._gone(e):
            self._drop()
            return CutterAbsent("the cutter went away")
        return UsbFailure(str(e))

    def _call(
        self,
        transfer: Callable[[Any], Any],
        timeout_is_silence: bool = False,
        retry_stale: bool = False,
    ) -> Any:
        """Run `transfer` on the device, mapping pyusb errors to ours.

        With `retry_stale`, a "device gone" error on a handle found by an earlier call (the
        cutter was switched off and on while idle) re-finds the device and tries once more.
        Never used for bulk OUT, which must not send anything twice.
        """
        cached = self._dev is not None
        try:
            return transfer(self._device())
        except self._core.USBTimeoutError as e:
            if timeout_is_silence:
                raise TimeoutError("no data from the cutter") from e
            raise UsbFailure(str(e)) from e
        except self._core.USBError as e:
            if not (retry_stale and cached and self._gone(e)):
                raise self._failure(e) from e
            self._drop()
        return self._call(transfer, timeout_is_silence)

    def present(self) -> bool:
        try:
            return self._find() is not None
        except self._core.USBError:
            return False

    def usb_info(self) -> dict:
        try:
            dev = self._device()
        except self._core.USBError as e:
            raise self._failure(e) from e

        def text(name: str) -> str | None:
            try:
                return getattr(dev, name)
            except (self._core.USBError, ValueError):
                return None

        return {
            "vendor_id": f"{dev.idVendor:04x}",
            "product_id": f"{dev.idProduct:04x}",
            "product": text("product"),
            "serial": text("serial_number"),
        }

    def control_in(self, request: int, length: int) -> bytes:
        return bytes(
            self._call(
                lambda dev: dev.ctrl_transfer(
                    _CONTROL_IN, request, 0, 0, length, _CONTROL_TIMEOUT_MS
                ),
                retry_stale=True,
            )
        )

    def bulk_out(self, data: bytes) -> None:
        written = self._call(lambda dev: dev.write(_EP_OUT, data, _WRITE_TIMEOUT_MS))
        if written != len(data):
            raise UsbFailure(f"the cutter took {written} of {len(data)} bytes")

    def bulk_in(self, timeout_s: float) -> bytes:
        # Blocks up to the timeout but returns as soon as any data arrives, so a long timeout
        # costs nothing when the cutter is talking.
        timeout_ms = max(1, int(timeout_s * 1000))
        return bytes(
            self._call(
                lambda dev: dev.read(_EP_IN, _READ_SIZE, timeout_ms),
                timeout_is_silence=True,
                retry_stale=True,
            )
        )
