import itertools

import pytest
from seamripper_bridge.cutter import Cutter, ScanResult
from seamripper_bridge.errors import BridgeError
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.transport import CutterAbsent, UsbFailure
from seamripper_bridge.wire import ACK, fcm_header, pcscan_command, scan_geometry

FCM = b"#FCM" + b"x" * 100
READY = frozenset({1})


def ticking_clock(step=0.001):
    """A clock that moves on `step` seconds each time it is read, so silence ends without
    sleeping. Small enough that a 133 MB scan (about 33,000 reads) fits in the scan deadline."""
    counter = itertools.count()
    return lambda: next(counter) * step


def make(fake=None, ready=READY):
    fake = fake or FakeCutter()
    return fake, Cutter(fake, ready, clock=ticking_clock())


def raises_code(code, fn, *args):
    with pytest.raises(BridgeError) as info:
        fn(*args)
    assert info.value.code == code
    return info.value


def test_identify():
    _, cutter = make()
    assert cutter.identify() == {"a1": "3864301288", "firmware": "1.87", "a3": "01", "a4": "00"}


def test_connected_and_usb_info():
    fake, cutter = make()
    assert cutter.connected()
    assert cutter.usb_info()["vendor_id"] == "04f9"
    fake.absent = True
    assert not cutter.connected()
    raises_code("cutter_absent", cutter.usb_info)
    raises_code("cutter_absent", cutter.identify)


def test_ready_byte_and_check_ready():
    fake, cutter = make()
    assert cutter.ready_byte() == 1
    cutter.check_ready()
    fake.ready_byte = 3
    raises_code("cutter_not_ready", cutter.check_ready)
    fake.absent = True
    raises_code("cutter_absent", cutter.check_ready)


def test_scan_400_dpi_shape():
    fake, cutter = make()
    result = cutter.scan("12x24", 400)
    assert isinstance(result, ScanResult)
    assert (result.width, result.height) == (4672, 9507)
    assert len(result.rgb) == 133250112
    assert "REASON=SUCCESS" in result.reply_text
    assert fake.commands[0] == pcscan_command(scan_geometry("12x24", 400), 400)
    assert fake.acks == [ACK]


def test_scan_width_rounded():
    _, cutter = make()
    result = cutter.scan("12x24", 150)
    assert result.width == 1744
    assert result.height == 3566


def test_scan_not_on_home():
    fake, cutter = make()
    fake.not_on_home = True
    raises_code("cutter_not_ready", cutter.scan, "12x12", 200)
    assert fake.acks == [ACK]


def test_scan_not_ready_byte():
    fake, cutter = make()
    fake.ready_byte = 0
    raises_code("cutter_not_ready", cutter.scan, "12x12", 200)
    assert fake.commands == []


def test_scan_nack():
    fake, cutter = make()
    fake.nack = True
    error = raises_code("cutter_said_no", cutter.scan, "12x12", 200)
    assert "NACK" in error.extra["cutter_reply"]
    assert "NACK" in error.to_body()["cutter_reply"]


def test_scan_silent():
    fake, cutter = make()
    fake.silent = True
    raises_code("usb_error", cutter.scan, "12x12", 200)


def test_scan_absent():
    fake, cutter = make()
    fake.absent = True
    raises_code("cutter_absent", cutter.scan, "12x12", 200)


def test_scan_data_not_whole_rows_is_usb_error(monkeypatch):
    fake, cutter = make()

    def odd(text):
        fake._queue(
            b"@BCCL ACK\r",
            b"@BCCL COMPLETE FUNCTION=PCSCAN SIZE=7 DATA=",
            b"1234567",
            b" REASON=SUCCESS\r",
        )

    monkeypatch.setattr(fake, "_scan", odd)
    raises_code("usb_error", cutter.scan, "12x12", 200)
    assert fake.acks == [ACK]


def test_scan_unknown_mat():
    fake, cutter = make()
    raises_code("unknown_mat", cutter.scan, "8x8", 200)
    assert fake.commands == []


def test_scan_cutter_vanishes_mid_scan():
    fake, cutter = make()
    real_bulk_in = fake.bulk_in
    reads = itertools.count()

    def bulk_in(timeout_s):
        if next(reads) == 3:
            fake.absent = True
        return real_bulk_in(timeout_s)

    fake.bulk_in = bulk_in
    raises_code("cutter_absent", cutter.scan, "12x12", 200)
    fake.absent = False
    assert cutter.scan("12x12", 100).width == 1168


def test_send_ok():
    fake, cutter = make()
    text = cutter.send(FCM)
    assert "REASON=SUCCESS" in text
    assert fake.received == [FCM]
    assert fake.commands == [fcm_header(len(FCM))]


def test_send_ack_only_counts_as_sent():
    fake, cutter = make()
    fake.ack_only = True
    text = cutter.send(FCM)
    assert "ACK" in text
    assert fake.received == [FCM]


def test_send_unplug_mid_file():
    fake, cutter = make()
    fake.unplug_after_out_bytes = len(fcm_header(len(FCM))) + 10
    raises_code("maybe_sent", cutter.send, FCM)


def test_send_unplug_during_header():
    fake, cutter = make()
    fake.unplug_after_out_bytes = 5
    raises_code("cutter_absent", cutter.send, FCM)
    fake.absent = False
    assert "REASON=SUCCESS" in cutter.send(FCM)


def test_send_not_on_home():
    fake, cutter = make()
    fake.not_on_home = True
    raises_code("cutter_not_ready", cutter.send, FCM)


def test_send_not_ready_byte():
    fake, cutter = make()
    fake.ready_byte = 2
    raises_code("cutter_not_ready", cutter.send, FCM)
    assert fake.commands == []


def test_send_nack():
    fake, cutter = make()
    fake.nack = True
    error = raises_code("cutter_said_no", cutter.send, FCM)
    assert "NACK" in error.extra["cutter_reply"]


def test_send_silent_after_file_is_maybe_sent():
    fake, cutter = make()
    fake.silent = True
    raises_code("maybe_sent", cutter.send, FCM)


def test_send_usb_failure_before_data_is_usb_error():
    fake, cutter = make()

    def broken(data):
        raise UsbFailure("stall")

    fake.bulk_out = broken
    raises_code("usb_error", cutter.send, FCM)


def test_send_vanishes_after_ack_is_maybe_sent():
    fake, cutter = make()
    fake.ack_only = True
    real_bulk_in = fake.bulk_in
    reads = itertools.count()

    def bulk_in(timeout_s):
        if next(reads) == 1:
            fake.absent = True
        return real_bulk_in(timeout_s)

    fake.bulk_in = bulk_in
    raises_code("maybe_sent", cutter.send, FCM)


@pytest.mark.parametrize(
    ("error", "status", "body"),
    [
        (
            BridgeError.absent(),
            503,
            {
                "error": "cutter_absent",
                "message": "The cutter isn't connected. Check that it's switched on.",
            },
        ),
        (
            BridgeError.busy("scan", "Ann"),
            409,
            {
                "error": "cutter_busy",
                "message": "The cutter is busy with a scan started from Ann's laptop.",
            },
        ),
        (
            BridgeError.cooling(12),
            409,
            {
                "error": "cutter_busy",
                "message": "The cutter needs a moment after a scan. Try again in 12 seconds.",
            },
        ),
        (
            BridgeError.already_sent(0.2, "j1"),
            409,
            {
                "error": "already_sent",
                "message": "That mat was already sent to the cutter 1 minutes ago.",
                "earlier_job_id": "j1",
            },
        ),
        (
            BridgeError.not_enabled("send"),
            403,
            {"error": "not_enabled", "message": "Send isn't switched on for this cutter yet."},
        ),
        (
            BridgeError.said_no("@BCCL NACK REASON=ERROR"),
            502,
            {
                "error": "cutter_said_no",
                "message": "The cutter refused that: @BCCL NACK REASON=ERROR.",
                "cutter_reply": "@BCCL NACK REASON=ERROR",
            },
        ),
        (
            BridgeError.not_ready_image(),
            409,
            {"error": "not_ready", "message": "The scan isn't finished yet."},
        ),
        (
            BridgeError.unauthorized(),
            401,
            {"error": "unauthorized", "message": "bobbin didn't accept this laptop's token."},
        ),
    ],
)
def test_error_bodies(error, status, body):
    assert error.status == status
    assert error.to_body() == body


def test_every_error_code_has_its_status():
    statuses = {
        e.code: e.status
        for e in (
            BridgeError.absent(),
            BridgeError.not_ready(),
            BridgeError.busy("send", "x"),
            BridgeError.already_sent(3, "j"),
            BridgeError.bad_file(),
            BridgeError.too_large(),
            BridgeError.not_enabled("scan"),
            BridgeError.unknown_mat(),
            BridgeError.bad_request("No."),
            BridgeError.said_no("x"),
            BridgeError.usb_error(),
            BridgeError.maybe_sent(),
            BridgeError.not_found(),
            BridgeError.not_ready_image(),
            BridgeError.unauthorized(),
        )
    }
    assert statuses == {
        "cutter_absent": 503,
        "cutter_not_ready": 409,
        "cutter_busy": 409,
        "already_sent": 409,
        "bad_file": 400,
        "too_large": 413,
        "not_enabled": 403,
        "unknown_mat": 400,
        "bad_request": 400,
        "cutter_said_no": 502,
        "usb_error": 502,
        "maybe_sent": 502,
        "not_found": 404,
        "not_ready": 409,
        "unauthorized": 401,
    }


def _answer_scan_with(fake, monkeypatch, *parts):
    monkeypatch.setattr(fake, "_scan", lambda text: fake._queue(b"@BCCL ACK\r", *parts))


def test_scan_data_cut_short_still_acks(monkeypatch):
    fake, cutter = make()
    _answer_scan_with(
        fake, monkeypatch, b"@BCCL COMPLETE FUNCTION=PCSCAN SIZE=100 DATA=", b"0123456789"
    )
    raises_code("usb_error", cutter.scan, "12x12", 200)
    assert fake.acks == [ACK]


def test_scan_bad_size_still_acks(monkeypatch):
    fake, cutter = make()
    _answer_scan_with(fake, monkeypatch, b"@BCCL COMPLETE FUNCTION=PCSCAN SIZE=lots DATA=")
    raises_code("usb_error", cutter.scan, "12x12", 200)
    assert fake.acks == [ACK]


def test_scan_ack_failure_after_cut_short_data_is_swallowed(monkeypatch):
    fake, cutter = make()
    _answer_scan_with(
        fake, monkeypatch, b"@BCCL COMPLETE FUNCTION=PCSCAN SIZE=100 DATA=", b"0123456789"
    )
    real_bulk_out = fake.bulk_out

    def bulk_out(data):
        if fake.commands:  # the PCSCAN went out; the cutter vanishes before the host ACK
            raise CutterAbsent("gone")
        real_bulk_out(data)

    fake.bulk_out = bulk_out
    # The data timeout is the failure reported, not the ACK that could not be written.
    raises_code("usb_error", cutter.scan, "12x12", 200)


def test_scan_without_complete_sends_no_ack():
    fake, cutter = make()
    fake.silent = True
    raises_code("usb_error", cutter.scan, "12x12", 200)
    assert fake.acks == []


def test_scan_resolution_too_low_for_any_width():
    fake, cutter = make()
    error = raises_code("bad_request", cutter.scan, "12x12", 1)
    assert error.message == "That scan resolution isn't available."
    assert fake.commands == []


def test_send_unplug_on_last_header_byte_is_absent():
    fake, cutter = make()
    fake.unplug_after_out_bytes = len(fcm_header(len(FCM)))
    raises_code("cutter_absent", cutter.send, FCM)


def test_send_unplug_on_first_file_byte_is_maybe_sent():
    fake, cutter = make()
    fake.unplug_after_out_bytes = len(fcm_header(len(FCM))) + 1
    raises_code("maybe_sent", cutter.send, FCM)


# Final review fixes


class _Boom(RuntimeError):
    pass


def _raise_after(fake, out_bytes):
    """Make bulk_out raise a surprise once `out_bytes` bytes have gone out."""
    real_bulk_out = fake.bulk_out

    def bulk_out(data):
        if fake.out_bytes + len(data) >= out_bytes:
            raise _Boom("surprise")
        real_bulk_out(data)

    fake.bulk_out = bulk_out


def test_send_surprise_after_first_file_byte_is_maybe_sent():
    fake, cutter = make()
    _raise_after(fake, len(fcm_header(len(FCM))) + 1)
    # The surprise hits while writing the first file byte: that chunk was handed over.
    error = raises_code("maybe_sent", cutter.send, FCM)
    assert isinstance(error.__cause__, _Boom)


def test_send_surprise_during_header_is_usb_error(caplog):
    fake, cutter = make()
    _raise_after(fake, 3)
    raises_code("usb_error", cutter.send, FCM)
    assert "surprise" in caplog.text


def test_send_surprise_while_reading_replies_is_maybe_sent():
    fake, cutter = make()

    real_bulk_in = fake.bulk_in

    def bulk_in(timeout_s):
        if fake.received:  # the whole file went out
            raise _Boom("surprise")
        return real_bulk_in(timeout_s)

    fake.bulk_in = bulk_in
    raises_code("maybe_sent", cutter.send, FCM)


STALE_SCAN = b"@BCCL COMPLETE FUNCTION=PCSCAN REASON=SUCCESS\r"


def test_send_skips_a_complete_for_another_function(monkeypatch, caplog):
    fake, cutter = make()
    real_complete = fake._complete

    def complete():
        if fake._text.startswith(b"@BCCL EXECUTE FUNCTION=FCMDOWNLOAD"):
            fake._queue(STALE_SCAN)
        real_complete()

    monkeypatch.setattr(fake, "_complete", complete)
    text = cutter.send(FCM)
    assert "FUNCTION=FCMDOWNLOAD" in text
    assert "PCSCAN" in caplog.text


def test_send_only_other_completes_is_not_success(monkeypatch):
    fake, cutter = make()
    fake.silent = True
    real_complete = fake._complete

    def complete():
        real_complete()
        fake._queue(STALE_SCAN)

    monkeypatch.setattr(fake, "_complete", complete)
    raises_code("maybe_sent", cutter.send, FCM)


def test_send_drains_a_stale_reply_first(caplog):
    fake, cutter = make()
    fake._queue(b"@BCCL ACK\r", STALE_SCAN.replace(b"PCSCAN", b"FCMDOWNLOAD"))
    fake.silent = True  # the real send gets no answer at all
    raises_code("maybe_sent", cutter.send, FCM)
    assert "FCMDOWNLOAD REASON=SUCCESS" in caplog.text


def test_scan_drains_a_stale_reply_first(caplog):
    fake, cutter = make()
    fake._queue(b"@BCCL COMPLETE FUNCTION=PCSCAN REASON=NOTACCEPT\r")
    assert cutter.scan("12x12", 100).width == 1168
    assert "NOTACCEPT" in caplog.text


def test_drain_stops_at_the_first_silence():
    fake, cutter = make()
    reads = []
    real_bulk_in = fake.bulk_in

    def bulk_in(timeout_s):
        reads.append(timeout_s)
        return real_bulk_in(timeout_s)

    fake.bulk_in = bulk_in
    fake.silent = True
    raises_code("maybe_sent", cutter.send, FCM)
    # One short drain read that timed out, then the reply reads with the long deadline.
    assert reads[0] < 1
    assert all(t > 1 for t in reads[1:2])


class _FakeUsbError(Exception):
    errno = None
    backend_error_code = None


class _FakeUsbTimeout(_FakeUsbError):
    pass


def _usb_transport(find):
    from types import SimpleNamespace

    from seamripper_bridge.transport import UsbTransport

    transport = object.__new__(UsbTransport)
    transport._core = SimpleNamespace(
        USBError=_FakeUsbError, USBTimeoutError=_FakeUsbTimeout, find=find
    )
    transport._util = SimpleNamespace(dispose_resources=lambda dev: None)
    transport._dev = None
    return transport


def test_usb_transport_maps_an_error_while_finding_the_device():
    def find(**kwargs):
        raise _FakeUsbError("access denied")

    with pytest.raises(UsbFailure):
        _usb_transport(find).bulk_out(b"x")


def test_usb_transport_maps_a_gone_device_while_finding_it():
    def find(**kwargs):
        error = _FakeUsbError("no device")
        error.backend_error_code = -4
        raise error

    with pytest.raises(CutterAbsent):
        _usb_transport(find).control_in(0xA0, 1)
