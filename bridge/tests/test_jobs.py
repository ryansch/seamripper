import hashlib
import itertools
import re
import threading

import checker
import pytest
from seamripper_bridge.config import Config
from seamripper_bridge.cutter import Cutter
from seamripper_bridge.errors import BridgeError
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.jobs import Jobs
from seamripper_bridge.sends import SendLog
from seamripper_bridge.wire import fcm_header

FCM = b"#FCM" + b"x" * 100
ALL = frozenset({"identify", "ready", "send", "scan"})
ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$")


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def ticking_clock(step=0.001):
    counter = itertools.count()
    return lambda: next(counter) * step


class Rig:
    def __init__(self, tmp_path, enabled=ALL, sends_cls=SendLog):
        self.clock = Clock()
        self.mono = Clock(now=5_000.0)
        self.fake = FakeCutter()
        self.cutter = Cutter(self.fake, frozenset({1}), clock=ticking_clock())
        self.config = Config(state_dir=tmp_path, enabled=enabled)
        self.sends = sends_cls(tmp_path / "sends.json", self.clock)
        self.jobs = Jobs(
            self.cutter, self.config, self.sends, clock=self.clock, monotonic=self.mono
        )


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def raises_code(code, fn, *args, **kwargs):
    with pytest.raises(BridgeError) as info:
        fn(*args, **kwargs)
    assert info.value.code == code
    return info.value


def check(job):
    body = job.to_json()
    path = "/v1/sends/{id}" if job.kind == "send" else "/v1/scans/{id}"
    checker.check_response("GET", path, 200, body)
    assert ISO.match(body["created_at"])
    for key in ("started_at", "finished_at"):
        assert body[key] is None or ISO.match(body[key])
    return body


def test_send_happy_path(rig):
    job = rig.jobs.submit_send(FCM, "goose mat 2", "ryan", False)
    body = check(job)
    assert body["state"] == "queued"
    assert body["started_at"] is None
    assert rig.jobs.busy()
    rig.jobs.run_once()
    assert not rig.jobs.busy()
    done = rig.jobs.get(job.id)
    body = check(done)
    assert body["state"] == "done"
    assert body["sha256"] == hashlib.sha256(FCM).hexdigest()
    assert body["bytes"] == len(FCM)
    assert body["name"] == "goose mat 2"
    assert body["laptop"] == "ryan"
    assert body["error"] is None
    assert "REASON=SUCCESS" in body["cutter_reply"]
    assert body["created_at"].endswith("Z")
    assert rig.fake.received == [FCM]


def test_resend_is_already_sent_unless_forced(rig):
    first = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    rig.clock.now += 150
    error = raises_code("already_sent", rig.jobs.submit_send, FCM, "m", "kim", False)
    assert error.extra["earlier_job_id"] == first.id
    assert error.message == "That mat was already sent to the cutter 2 minutes ago."
    again = rig.jobs.submit_send(FCM, "m", "kim", True)
    rig.jobs.run_once()
    assert check(rig.jobs.get(again.id))["state"] == "done"
    assert rig.fake.received == [FCM, FCM]


def test_already_sent_says_at_least_one_minute(rig):
    rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    error = raises_code("already_sent", rig.jobs.submit_send, FCM, "m", "ryan", False)
    assert "1 minute ago" in error.message


def test_maybe_sent_blocks_a_resend(rig):
    rig.fake.silent = True
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["state"] == "failed"
    assert body["error"]["error"] == "maybe_sent"
    rig.fake.silent = False
    error = raises_code("already_sent", rig.jobs.submit_send, FCM, "m", "ryan", False)
    assert error.extra["earlier_job_id"] == job.id


def test_failed_send_does_not_block_a_resend(rig):
    rig.fake.nack = True
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["error"]["error"] == "cutter_said_no"
    assert "NACK" in body["cutter_reply"]
    rig.fake.nack = False
    rig.jobs.submit_send(FCM, "m", "ryan", False)


def test_two_laptops_at_once(rig):
    barrier = threading.Barrier(8)
    jobs, codes = [], []
    lock = threading.Lock()

    def press(i):
        barrier.wait()
        try:
            job = rig.jobs.submit_send(FCM, "m", f"laptop{i}", False)
            with lock:
                jobs.append(job)
        except BridgeError as e:
            with lock:
                codes.append(e.code)

    threads = [threading.Thread(target=press, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(jobs) == 1
    assert len(codes) == 7
    assert set(codes) <= {"cutter_busy", "already_sent"}
    rig.jobs.run_once()
    rig.jobs.run_once()  # nothing else was queued
    assert rig.fake.received == [FCM]


def test_send_is_recorded_before_the_job_stops_being_busy(tmp_path):
    seen = []

    class Watching(SendLog):
        def record(self, *args, **kwargs):
            seen.append(rig.jobs.busy())
            super().record(*args, **kwargs)

    rig = Rig(tmp_path, sends_cls=Watching)
    rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    assert seen == [True]


def test_busy_names_the_kind_and_laptop(rig):
    rig.jobs.submit_scan("12x12", 100, "ryan")
    error = raises_code("cutter_busy", rig.jobs.submit_send, FCM, "m", "kim", False)
    assert error.message == "The cutter is busy with a scan started from ryan's laptop."
    active = rig.jobs.active()
    assert (active.kind, active.laptop, active.state) == ("scan", "ryan", "queued")
    check(active)


def test_scan_cooldown(rig):
    rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    rig.mono.now += 10
    error = raises_code("cutter_busy", rig.jobs.submit_scan, "12x12", 100, "ryan")
    assert error.message == "The cutter needs a moment after a scan. Try again in 20 seconds."
    rig.mono.now += 9.5
    error = raises_code("cutter_busy", rig.jobs.submit_scan, "12x12", 100, "ryan")
    assert "Try again in 11 seconds." in error.message
    rig.jobs.submit_send(FCM, "m", "kim", False)  # the pause is for scans only
    rig.jobs.run_once()
    rig.mono.now += 11.5  # 31 s after the scan finished
    rig.jobs.submit_scan("12x12", 100, "ryan")


def test_scan_cooldown_ignores_the_wall_clock(rig):
    rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    rig.clock.now += 3600  # the wall clock jumps (e.g. the time syncs after boot)
    raises_code("cutter_busy", rig.jobs.submit_scan, "12x12", 100, "ryan")
    rig.clock.now -= 7200
    rig.mono.now += 31
    rig.jobs.submit_scan("12x12", 100, "ryan")


def test_failed_scan_also_cools_down(rig):
    rig.fake.nack = True
    rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    rig.mono.now += 5
    raises_code("cutter_busy", rig.jobs.submit_scan, "12x12", 100, "ryan")


def test_scan_12x24_at_400_dpi(rig, tmp_path):
    job = rig.jobs.submit_scan("12x24", 400, "ryan")
    body = check(job)
    assert (body["mat"], body["dpi"], body["width_px"], body["height_px"]) == (
        "12x24",
        400,
        None,
        None,
    )
    raises_code("not_ready", rig.jobs.image_path, job.id)
    rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["state"] == "done"
    assert (body["width_px"], body["height_px"]) == (4672, 9507)
    path = rig.jobs.image_path(job.id)
    assert path == tmp_path / "scans" / f"{job.id}.png"
    with open(path, "rb") as f:
        assert f.read(8) == b"\x89PNG\r\n\x1a\n"
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_scan_refusals(rig):
    raises_code("unknown_mat", rig.jobs.submit_scan, "9x9", 100, "ryan")
    error = raises_code("bad_request", rig.jobs.submit_scan, "12x12", 600, "ryan")
    assert error.message == "That scan resolution isn't available."
    raises_code("bad_request", rig.jobs.submit_scan, "12x12", 250, "ryan")
    assert not rig.jobs.busy()


def test_not_enabled(tmp_path):
    rig = Rig(tmp_path, enabled=frozenset({"identify", "ready", "send"}))
    error = raises_code("not_enabled", rig.jobs.submit_scan, "12x12", 100, "ryan")
    assert error.message == "Scan isn't switched on for this cutter yet."
    rig = Rig(tmp_path, enabled=frozenset({"identify", "ready", "scan"}))
    error = raises_code("not_enabled", rig.jobs.submit_send, FCM, "m", "ryan", False)
    assert error.message == "Send isn't switched on for this cutter yet."


def test_bad_files(rig):
    raises_code("bad_file", rig.jobs.submit_send, b"", "m", "ryan", False)
    raises_code("bad_file", rig.jobs.submit_send, b"PK\x03\x04", "m", "ryan", False)
    raises_code("too_large", rig.jobs.submit_send, b"#FCM" + bytes(8_388_605), "m", "ryan", False)
    rig.jobs.submit_send(b"#FCM" + bytes(8_388_604), "m", "ryan", False)


def test_absent_at_submit(rig):
    rig.fake.absent = True
    raises_code("cutter_absent", rig.jobs.submit_send, FCM, "m", "ryan", False)
    raises_code("cutter_absent", rig.jobs.submit_scan, "12x12", 100, "ryan")
    assert not rig.jobs.busy()


def test_unplugged_mid_send_then_replugged(rig):
    rig.fake.unplug_after_out_bytes = len(fcm_header(len(FCM))) + 10
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["state"] == "failed"
    assert body["error"]["error"] == "maybe_sent"
    assert body["finished_at"] is not None
    rig.fake.absent = False
    other = b"#FCM" + b"y" * 50
    nxt = rig.jobs.submit_send(other, "m2", "ryan", False)
    rig.jobs.run_once()
    assert check(rig.jobs.get(nxt.id))["state"] == "done"
    assert rig.fake.received == [other]


def test_unexpected_exception_in_a_send_is_maybe_sent(rig, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr(rig.cutter, "send", boom)
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["error"]["error"] == "maybe_sent"
    assert body["cutter_reply"] is None
    monkeypatch.undo()
    # Nobody knows how far it got, so the guard holds.
    raises_code("already_sent", rig.jobs.submit_send, FCM, "m", "ryan", False)


def test_unexpected_exception_in_a_scan_fails_with_usb_error(rig, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr(rig.cutter, "scan", boom)
    job = rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    assert check(rig.jobs.get(job.id))["error"]["error"] == "usb_error"


def test_retention(rig, tmp_path):
    scan = rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    image = rig.jobs.image_path(scan.id)
    assert image.exists()
    rig.clock.now += 86_401
    rig.jobs.submit_send(FCM, "m", "ryan", False)
    raises_code("not_found", rig.jobs.get, scan.id)
    raises_code("not_found", rig.jobs.image_path, scan.id)
    assert not image.exists()


def test_not_found(rig):
    raises_code("not_found", rig.jobs.get, "nope")
    raises_code("not_found", rig.jobs.image_path, "nope")
    send = rig.jobs.submit_send(FCM, "m", "ryan", False)
    raises_code("not_found", rig.jobs.image_path, send.id)


def test_get_returns_a_snapshot(rig):
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    snapshot = rig.jobs.get(job.id)
    rig.jobs.run_once()
    assert snapshot.state == "queued"
    assert rig.jobs.get(job.id).state == "done"


def test_leftover_images_from_before_a_restart_are_cleared(tmp_path):
    scans = tmp_path / "scans"
    scans.mkdir()
    (scans / "old.png").write_bytes(b"x")
    rig = Rig(tmp_path)
    rig.jobs.start()
    try:
        assert not (scans / "old.png").exists()
    finally:
        rig.jobs.stop()


def test_worker_thread(tmp_path):
    rig = Rig(tmp_path)
    rig.jobs.start()
    try:
        job = rig.jobs.submit_send(FCM, "m", "ryan", False)
        for _ in range(2000):
            if rig.jobs.get(job.id).state == "done":
                break
            threading.Event().wait(0.005)
        assert rig.jobs.get(job.id).state == "done"
    finally:
        rig.jobs.stop()


def test_start_twice_is_one_worker_and_clears_scans_once(tmp_path):
    rig = Rig(tmp_path)
    rig.jobs.start()
    try:
        first = rig.jobs._thread
        scans = tmp_path / "scans"
        scans.mkdir(exist_ok=True)
        (scans / "keep.png").write_bytes(b"x")
        rig.jobs.start()
        assert rig.jobs._thread is first
        assert (scans / "keep.png").exists()
        assert [t.name for t in threading.enumerate()].count("cutter-jobs") == 1
    finally:
        rig.jobs.stop()
    rig.jobs.start()  # a restart of the same object doesn't clear either
    try:
        assert (tmp_path / "scans" / "keep.png").exists()
    finally:
        rig.jobs.stop()


def test_cleanup_failure_never_fails_a_submit(rig, monkeypatch, caplog):
    scan = rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    rig.clock.now += 86_401

    def stuck(self, missing_ok=False):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr("pathlib.Path.unlink", stuck)
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    assert job.state == "queued"
    raises_code("not_found", rig.jobs.get, scan.id)
    assert "Permission denied" in caplog.text


def test_base_exception_still_ends_the_job(rig, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(rig.cutter, "send", interrupted)
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    with pytest.raises(KeyboardInterrupt):
        rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["state"] == "failed"
    assert body["error"]["error"] == "usb_error"
    assert not rig.jobs.busy()


def test_scan_that_cant_be_saved(rig, monkeypatch, tmp_path):
    def full_disk(path, *args):
        open(path, "wb").close()
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("seamripper_bridge.jobs.write_png", full_disk)
    job = rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    body = check(rig.jobs.get(job.id))
    assert body["state"] == "failed"
    assert body["error"] == {
        "error": "usb_error",
        "message": "bobbin couldn't save the scan (its disk may be full).",
    }
    assert list((tmp_path / "scans").iterdir()) == []


# Final review fixes


def test_already_sent_says_minutes_after_the_first(rig):
    rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    rig.clock.now += 61
    error = raises_code("already_sent", rig.jobs.submit_send, FCM, "m", "ryan", False)
    assert error.message == "That mat was already sent to the cutter 1 minute ago."


def test_send_is_logged_as_maybe_sent_before_any_usb_write(rig, tmp_path, monkeypatch):
    """If bobbin dies mid-send, what's on disk must already hold the guard."""
    sha = hashlib.sha256(FCM).hexdigest()
    seen = {}
    real_send = rig.cutter.send

    def send(data, *args, **kwargs):
        assert rig.fake.out_bytes == 0
        after_a_crash = SendLog(tmp_path / "sends.json", rig.clock)
        seen["entry"] = after_a_crash.recent(sha)
        return real_send(data, *args, **kwargs)

    monkeypatch.setattr(rig.cutter, "send", send)
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    assert seen["entry"]["job_id"] == job.id
    assert seen["entry"]["outcome"] == "maybe_sent"
    [entry] = SendLog(tmp_path / "sends.json", rig.clock)._entries
    assert (entry["job_id"], entry["outcome"]) == (job.id, "done")


def test_send_refused_before_the_file_leaves_no_log_entry(rig, tmp_path):
    rig.fake.ready_byte = 7
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    assert check(rig.jobs.get(job.id))["error"]["error"] == "cutter_not_ready"
    assert SendLog(tmp_path / "sends.json", rig.clock)._entries == []
    rig.fake.ready_byte = 1
    rig.jobs.submit_send(FCM, "m", "ryan", False)


def test_maybe_sent_stays_in_the_log(rig, tmp_path):
    rig.fake.silent = True
    job = rig.jobs.submit_send(FCM, "m", "ryan", False)
    rig.jobs.run_once()
    [entry] = SendLog(tmp_path / "sends.json", rig.clock)._entries
    assert (entry["job_id"], entry["outcome"]) == (job.id, "maybe_sent")


def test_scan_cutter_vanishes_then_the_next_scan_works(rig):
    real_bulk_in = rig.fake.bulk_in
    reads = itertools.count()

    def bulk_in(timeout_s):
        if rig.fake.commands and next(reads) == 2:
            rig.fake.absent = True
        return real_bulk_in(timeout_s)

    rig.fake.bulk_in = bulk_in
    job = rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    assert check(rig.jobs.get(job.id))["error"]["error"] == "cutter_absent"
    rig.fake.absent = False
    rig.fake.bulk_in = real_bulk_in
    raises_code("cutter_busy", rig.jobs.submit_scan, "12x12", 100, "ryan")
    rig.mono.now += 31
    nxt = rig.jobs.submit_scan("12x12", 100, "ryan")
    rig.jobs.run_once()
    body = check(rig.jobs.get(nxt.id))
    assert body["state"] == "done"
    assert body["width_px"] == 1168
