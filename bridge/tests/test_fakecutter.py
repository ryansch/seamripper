import itertools

import pytest
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.transport import CutterAbsent, Transport
from seamripper_bridge.wire import (
    ACK,
    ReplyReader,
    fcm_header,
    pcscan_command,
    scan_geometry,
    write_command,
)

PAYLOAD = b"#FCM" + b"x" * 100
FAR = 1e9  # the ticking clock reads once per chunk; a full scan is thousands of chunks


def ticking_clock():
    """A clock that moves on one second each time it is read, so silence ends without sleeping."""
    counter = itertools.count()
    return lambda: float(next(counter))


def reader(cutter):
    return ReplyReader(cutter.bulk_in, clock=ticking_clock())


def send_scan(cutter, mat="12x24", dpi=150):
    write_command(cutter.bulk_out, pcscan_command(scan_geometry(mat, dpi), dpi))


def send_fcm(cutter, payload=PAYLOAD):
    write_command(cutter.bulk_out, fcm_header(len(payload)), payload)


def test_fake_cutter_is_a_transport():
    assert isinstance(FakeCutter(), Transport)


def test_identify_answers_decode():
    cutter = FakeCutter()
    answers = [cutter.control_in(request, 32) for request in (0xA1, 0xA2, 0xA3, 0xA4)]
    assert all(len(a) == 32 for a in answers)
    assert [a.rstrip(b"\0").decode("ascii") for a in answers] == ["3864301288", "1.87", "01", "00"]


def test_ready_byte_defaults_to_1_and_can_be_changed():
    cutter = FakeCutter()
    assert cutter.control_in(0xA0, 1) == b"\x01"
    cutter.ready_byte = 3
    assert cutter.control_in(0xA0, 1) == b"\x03"


def test_usb_info():
    info = FakeCutter().usb_info()
    assert info["vendor_id"] == "04f9"
    assert info["product_id"] == "210f"
    assert set(info) == {"vendor_id", "product_id", "product", "serial"}


def test_pcscan_replies_ack_then_complete_with_rounded_width_and_an_extra_row():
    cutter = FakeCutter()
    send_scan(cutter, "12x24", 150)
    replies = reader(cutter)

    ack = replies.next(deadline=FAR)
    assert ack.command == "ACK"
    done = replies.next(deadline=FAR)
    assert done.command == "COMPLETE"
    assert done.fields["FUNCTION"] == "PCSCAN"
    assert done.fields["REASON"] == "SUCCESS"
    assert len(done.data) == 1744 * 3566 * 3
    assert int(done.fields["SIZE"]) == len(done.data)
    assert cutter.commands == [pcscan_command(scan_geometry("12x24", 150), 150)]


def test_bulk_in_chunks_are_at_most_4096_bytes():
    cutter = FakeCutter()
    send_scan(cutter, "12x12", 100)
    sizes = []
    while True:
        try:
            sizes.append(len(cutter.bulk_in(1.0)))
        except TimeoutError:
            break
    assert max(sizes) == 4096
    assert sum(sizes) > 4096


def test_empty_queue_times_out_immediately():
    with pytest.raises(TimeoutError):
        FakeCutter().bulk_in(5.0)


def test_host_ack_is_recorded_without_reply():
    cutter = FakeCutter()
    write_command(cutter.bulk_out, ACK)
    assert cutter.acks == [ACK]
    assert cutter.commands == [ACK]
    with pytest.raises(TimeoutError):
        cutter.bulk_in(1.0)


def test_fcmdownload_replies_ack_then_complete_and_keeps_the_file():
    cutter = FakeCutter()
    send_fcm(cutter)
    replies = reader(cutter)

    assert replies.next(deadline=FAR).command == "ACK"
    done = replies.next(deadline=FAR)
    assert done.command == "COMPLETE"
    assert done.fields == {"FUNCTION": "FCMDOWNLOAD", "REASON": "SUCCESS"}
    assert cutter.received == [PAYLOAD]
    assert cutter.commands == [fcm_header(len(PAYLOAD))]


def test_fcmdownload_data_may_hold_carriage_returns():
    payload = b"#FCM\r\r DATA=\r"
    cutter = FakeCutter()
    send_fcm(cutter, payload)
    replies = reader(cutter)
    assert replies.next(deadline=FAR).command == "ACK"
    assert replies.next(deadline=FAR).fields["REASON"] == "SUCCESS"
    assert cutter.received == [payload]


def test_ack_only_answers_fcmdownload_with_ack_and_then_silence():
    cutter = FakeCutter()
    cutter.ack_only = True
    send_fcm(cutter)
    replies = reader(cutter)
    assert replies.next(deadline=FAR).command == "ACK"
    with pytest.raises(TimeoutError):
        replies.next(deadline=10)
    assert cutter.received == [PAYLOAD]


@pytest.mark.parametrize(("send", "function"), [(send_scan, "PCSCAN"), (send_fcm, "FCMDOWNLOAD")])
def test_not_on_home_refuses_with_notaccept(send, function):
    cutter = FakeCutter()
    cutter.not_on_home = True
    send(cutter)
    replies = reader(cutter)
    assert replies.next(deadline=FAR).command == "ACK"
    done = replies.next(deadline=FAR)
    assert done.command == "COMPLETE"
    assert done.fields == {"FUNCTION": function, "REASON": "NOTACCEPT"}
    assert done.data is None


def test_nack_mode():
    cutter = FakeCutter()
    cutter.nack = True
    send_scan(cutter)
    reply = reader(cutter).next(deadline=FAR)
    assert reply.command == "NACK"
    assert reply.fields == {"REASON": "ERROR"}


def test_silent_mode_never_answers():
    cutter = FakeCutter()
    cutter.silent = True
    send_scan(cutter)
    with pytest.raises(TimeoutError):
        reader(cutter).next(deadline=10)
    assert len(cutter.commands) == 1


def test_absent_cutter_raises_from_every_call_but_present():
    cutter = FakeCutter()
    cutter.absent = True
    assert cutter.present() is False
    with pytest.raises(CutterAbsent):
        cutter.control_in(0xA1, 32)
    with pytest.raises(CutterAbsent):
        cutter.usb_info()
    with pytest.raises(CutterAbsent):
        cutter.bulk_out(b"@BCCL")
    with pytest.raises(CutterAbsent):
        cutter.bulk_in(1.0)


def test_unplug_after_out_bytes_raises_on_the_write_that_reaches_it():
    cutter = FakeCutter()
    cutter.unplug_after_out_bytes = 20
    cutter.bulk_out(b"x" * 19)
    assert cutter.present()
    with pytest.raises(CutterAbsent):
        cutter.bulk_out(b"y")
    assert cutter.present() is False
    with pytest.raises(CutterAbsent):
        cutter.control_in(0xA0, 1)


def test_unplug_mid_send_then_replug_starts_clean():
    cutter = FakeCutter()
    cutter.unplug_after_out_bytes = 20
    with pytest.raises(CutterAbsent):
        send_fcm(cutter)
    assert cutter.received == []

    cutter.absent = False
    cutter.unplug_after_out_bytes = None
    send_fcm(cutter)
    replies = reader(cutter)
    assert replies.next(deadline=FAR).command == "ACK"
    assert replies.next(deadline=FAR).fields["REASON"] == "SUCCESS"
    assert cutter.received == [PAYLOAD]


def test_unplugging_drops_half_read_replies_and_half_written_commands():
    cutter = FakeCutter()
    send_scan(cutter, "12x12", 100)
    replies = reader(cutter)
    assert replies.next(deadline=FAR).command == "ACK"
    cutter.bulk_out(b"@BCCL")  # the start of a command, never finished
    cutter.absent = True
    cutter.absent = False

    send_scan(cutter, "12x12", 200)
    fresh = reader(cutter)
    assert fresh.next(deadline=FAR).command == "ACK"
    done = fresh.next(deadline=FAR)
    assert len(done.data) == 2336 * 2354 * 3
    assert cutter.commands[-1] == pcscan_command(scan_geometry("12x12", 200), 200)
    with pytest.raises(TimeoutError):
        cutter.bulk_in(1.0)


def test_silent_cutter_still_keeps_a_fully_written_file():
    cutter = FakeCutter()
    cutter.silent = True
    send_fcm(cutter)
    assert cutter.received == [PAYLOAD]
    with pytest.raises(TimeoutError):
        cutter.bulk_in(1.0)


def test_unplug_fires_once_so_plugging_back_in_just_needs_absent_false():
    cutter = FakeCutter()
    cutter.unplug_after_out_bytes = 20
    with pytest.raises(CutterAbsent):
        send_fcm(cutter)
    assert cutter.unplug_after_out_bytes is None

    cutter.absent = False
    send_fcm(cutter)
    assert cutter.received == [PAYLOAD]
