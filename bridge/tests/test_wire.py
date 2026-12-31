import time

import pytest
from seamripper_bridge import wire
from seamripper_bridge.wire import (
    ACK,
    ASSUMPTIONS,
    Forbidden,
    ReplyReader,
    ScanGeometry,
    fcm_header,
    guard,
    pcscan_command,
    scan_geometry,
    split_tokens,
    write_command,
)

MIB = 1024 * 1024

PCSCAN_12X12_200 = (
    "@BCCL EXECUTE FUNCTION=PCSCAN RESOLUTION=200 OFFSET_X=23 OFFSET_Y=514 "
    "SIZE_X=2336 SIZE_Y=2353 COLORPARAM=1 SKEWCORRECTION=ON FORMAT=RGB"
)


class Recorder:
    def __init__(self):
        self.writes = []

    def __call__(self, chunk):
        self.writes.append(bytes(chunk))


def chunked_read(chunks):
    """A bulk-IN reader that hands out the given chunks, then times out."""
    queue = list(chunks)

    def read(timeout_s):
        if not queue:
            raise TimeoutError
        return queue.pop(0)

    return read


def test_split_tokens():
    assert pcscan_command(scan_geometry("12x12", 200), 200) == PCSCAN_12X12_200
    tokens = split_tokens(PCSCAN_12X12_200)
    assert b"".join(tokens) == PCSCAN_12X12_200.encode("ascii")
    assert tokens[:7] == [b"@BCCL", b" ", b"EXECUTE", b" ", b"FUNCTION", b"=", b"PCSCAN"]
    out = Recorder()
    write_command(out, PCSCAN_12X12_200)
    assert len(out.writes) == 40  # 39 tokens and the closing \r, as sent on the machine

    assert split_tokens(ACK) == [b"@BCCL", b" ", b"ACK"]
    out = Recorder()
    write_command(out, ACK)
    assert out.writes == [b"@BCCL", b" ", b"ACK", b"\r"]


@pytest.mark.parametrize(
    ("mat", "dpi", "expected"),
    [
        ("12x12", 200, (23, 514, 2336, 2353)),
        ("12x12", 300, (35, 771, 3504, 3530)),
        ("12x24", 300, (35, 771, 3504, 7130)),
        ("12x24", 400, (46, 1028, 4672, 9506)),
        ("12x24", 100, (12, 257, 1168, 2377)),
        ("12x24", 150, (17, 386, 1744, 3565)),
    ],
)
def test_scan_geometry_matches_the_machine(mat, dpi, expected):
    assert scan_geometry(mat, dpi) == ScanGeometry(*expected)


def test_scan_geometry_unknown_mat():
    with pytest.raises(KeyError):
        scan_geometry("8x8", 200)


@pytest.mark.parametrize(
    "text",
    [
        "@BCCL EXECUTE FUNCTION=FIRMUPDATE SIZE=1 DATA=",
        "@BCCL EXECUTE FUNCTION=PCSCAN FIRMUPDATE=1",
        "@bccl execute function=firmupdate",
        "@BCCL EXECUTE FUNCTION=GET",
        "@BCCL GET KIND=X",
        "@BCCL ACK\r@BCCL EXECUTE FUNCTION=FIRMUPDATE",
        "@BCCL NACK",
        "",
        "@BCCL ACK\r",
        "@BCCL EXECUTE FUNCTION=PCSCAN RESOLUTION=200\n",
        "@BCCL EXECUTE FUNCTION=FCMDOWNLOAD SIZE=1\x00 DATA=",
        "@BCCL EXECUTE FUNCTION=PCSCAN RESOLUTION=200\tFORMAT=RGB",
        "@BCCL EXECUTE FUNCTION=PCSCAN \x1b[0m",
        "@BCCL EXECUTE FUNCTION=PCSCAN RESOLUTION=200 FORMAT=RGB\u00e9",
    ],
)
def test_guard_refuses(text):
    with pytest.raises(Forbidden):
        guard(text)
    out = Recorder()
    with pytest.raises(Forbidden):
        write_command(out, text, b"x" if text.endswith("DATA=") else None)
    assert out.writes == []


def test_guard_allows():
    guard(ACK)
    guard(pcscan_command(scan_geometry("12x24", 300), 300))
    guard(fcm_header(10))
    assert fcm_header(10) == "@BCCL EXECUTE FUNCTION=FCMDOWNLOAD SIZE=10 DATA="


def test_write_command_sends_data_after_header():
    out = Recorder()
    write_command(out, fcm_header(3), b"a\rb")
    header = [b"@BCCL", b" ", b"EXECUTE", b" ", b"FUNCTION", b"=", b"FCMDOWNLOAD", b" "]
    header += [b"SIZE", b"=", b"3", b" ", b"DATA", b"="]
    assert len(header) == 14
    assert out.writes == [*header, b"a\rb", b"\r"]

    payload = bytes(range(256)) * (5 * MIB // 2 // 256)
    out = Recorder()
    write_command(out, fcm_header(len(payload)), payload)
    data_writes = out.writes[14:-1]
    assert [len(w) for w in data_writes] == [MIB, MIB, MIB // 2]
    assert b"".join(data_writes) == payload
    assert out.writes[-1] == b"\r"


def test_write_command_rejects_data_without_DATA():
    out = Recorder()
    with pytest.raises(ValueError):
        write_command(out, ACK, b"x")
    assert out.writes == []


def test_write_command_sends_data_only_with_FCMDOWNLOAD():
    out = Recorder()
    with pytest.raises(ValueError):
        write_command(out, "@BCCL EXECUTE FUNCTION=PCSCAN DATA=", b"x")
    assert out.writes == []


def test_write_command_needs_SIZE_to_match_the_data():
    out = Recorder()
    with pytest.raises(ValueError):
        write_command(out, fcm_header(10), b"abc")
    with pytest.raises(ValueError):
        write_command(out, "@BCCL EXECUTE FUNCTION=FCMDOWNLOAD DATA=", b"abc")
    assert out.writes == []


def test_reader_plain_reply():
    reply = ReplyReader(chunked_read([b"@BCCL AC", b"", b"K\r"])).next(time.monotonic() + 5)
    assert reply.command == "ACK"
    assert reply.fields == {}
    assert reply.data is None
    assert reply.text == "@BCCL ACK"


def test_reader_scan_reply_with_cr_inside_data():
    stream = b"@BCCL COMPLETE FUNCTION=PCSCAN SIZE=6 DATA=" + b"\r\r\rabc" + b" REASON=SUCCESS\r"
    cuts = [3, 20, 41, 44, 45, 47, 50, 51, 60]
    chunks = [stream[a:b] for a, b in zip([0, *cuts], [*cuts, len(stream)])]
    reply = ReplyReader(chunked_read(chunks)).next(time.monotonic() + 5)
    assert reply.command == "COMPLETE"
    assert reply.fields == {"FUNCTION": "PCSCAN", "SIZE": "6", "REASON": "SUCCESS"}
    assert bytes(reply.data) == b"\r\r\rabc"
    assert "\r" not in reply.text and "abc" not in reply.text
    assert reply.text.startswith("@BCCL COMPLETE FUNCTION=PCSCAN SIZE=6")
    assert reply.text.endswith("REASON=SUCCESS")


def test_reader_keeps_bytes_after_a_reply_for_the_next():
    reader = ReplyReader(chunked_read([b"@BCCL ACK\r@BCCL COMPLETE FUNCTION=PCSCAN REASON=X\r"]))
    assert reader.next(time.monotonic() + 5).command == "ACK"
    assert reader.next(time.monotonic() + 5).fields == {"FUNCTION": "PCSCAN", "REASON": "X"}


def test_reader_notaccept():
    reader = ReplyReader(chunked_read([b"@BCCL COMPLETE FUNCTION=PCSCAN REASON=NOTACCEPT\r"]))
    reply = reader.next(time.monotonic() + 5)
    assert reply.command == "COMPLETE"
    assert reply.fields == {"FUNCTION": "PCSCAN", "REASON": "NOTACCEPT"}
    assert reply.data is None
    assert reply.text == "@BCCL COMPLETE FUNCTION=PCSCAN REASON=NOTACCEPT"


def test_reader_deadline():
    def read(timeout_s):
        raise TimeoutError

    reader = ReplyReader(read, clock=lambda: 100.0)
    with pytest.raises(TimeoutError):
        reader.next(deadline=99.0)


def test_reader_deadline_while_reads_keep_timing_out():
    now = [0.0]

    def read(timeout_s):
        now[0] += 1.0
        raise TimeoutError

    reader = ReplyReader(read, clock=lambda: now[0])
    with pytest.raises(TimeoutError):
        reader.next(deadline=3.0)


def test_reader_refuses_an_endless_header():
    reader = ReplyReader(chunked_read([b"@BCCL " + b"X" * 5000]))
    with pytest.raises(ValueError):
        reader.next(time.monotonic() + 5)


def test_reader_refuses_a_huge_size():
    header = f"@BCCL COMPLETE FUNCTION=PCSCAN SIZE={512 * MIB + 1} DATA=".encode()
    reader = ReplyReader(chunked_read([header]))
    with pytest.raises(ValueError):
        reader.next(time.monotonic() + 5)


def test_reader_big_payload_is_preallocated():
    size = 4672 * 9507 * 3
    payload = bytes(range(256)) * (size // 256) + bytes(size % 256)
    stream = (
        f"@BCCL COMPLETE FUNCTION=PCSCAN SIZE={size} DATA=".encode()
        + payload
        + b" REASON=SUCCESS\r"
    )
    view = memoryview(stream)
    pos = [0]

    def read(timeout_s):
        if pos[0] >= len(stream):
            raise TimeoutError
        chunk = view[pos[0] : pos[0] + 4096].tobytes()
        pos[0] += 4096
        return chunk

    started = time.monotonic()
    reply = ReplyReader(read).next(time.monotonic() + 60)
    elapsed = time.monotonic() - started
    assert len(reply.data) == 133250112
    assert reply.data == payload
    assert reply.fields["REASON"] == "SUCCESS"
    assert elapsed < 5


def test_assumptions_are_listed():
    assert len(ASSUMPTIONS) == 3
    assert all(isinstance(a, str) and a.endswith(".") for a in ASSUMPTIONS)
    assert wire.BASE_200["12x24"] == ScanGeometry(23, 514, 2336, 4753)


def test_write_command_needs_FCMDOWNLOAD_to_be_exactly_the_header():
    out = Recorder()
    with pytest.raises(ValueError):
        write_command(out, "@BCCL EXECUTE FUNCTION=FCMDOWNLOAD SIZE=3 SIZE=10 DATA=", b"x" * 10)
    with pytest.raises(ValueError):
        write_command(out, fcm_header(10))
    assert out.writes == []
