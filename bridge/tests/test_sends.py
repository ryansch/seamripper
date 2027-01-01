import json
import logging

import pytest
from seamripper_bridge.sends import SendLog

SHA = "a" * 64
OTHER = "b" * 64


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def test_recent_within_600_seconds(tmp_path):
    clock = Clock()
    log = SendLog(tmp_path / "sends.json", clock)
    log.record("job1", SHA, "goose mat 2", "ryan", "done")
    clock.now += 599
    entry = log.recent(SHA)
    assert entry["job_id"] == "job1"
    assert entry["laptop"] == "ryan"
    assert entry["name"] == "goose mat 2"
    assert log.recent(OTHER) is None
    clock.now += 2
    assert log.recent(SHA) is None


def test_maybe_sent_counts_and_failed_never_does(tmp_path):
    clock = Clock()
    log = SendLog(tmp_path / "sends.json", clock)
    log.record("job1", SHA, "m", "ryan", "failed")
    assert log.recent(SHA) is None
    log.record("job2", SHA, "m", "ryan", "maybe_sent")
    assert log.recent(SHA)["job_id"] == "job2"


def test_recent_is_the_newest(tmp_path):
    clock = Clock()
    log = SendLog(tmp_path / "sends.json", clock)
    log.record("job1", SHA, "m", "ryan", "done")
    clock.now += 100
    log.record("job2", SHA, "m", "kim", "done")
    assert log.recent(SHA)["job_id"] == "job2"


def test_survives_a_restart(tmp_path):
    clock = Clock()
    path = tmp_path / "state" / "sends.json"
    SendLog(path, clock).record("job1", SHA, "m", "ryan", "done")
    clock.now += 300
    assert SendLog(path, clock).recent(SHA)["job_id"] == "job1"
    assert not list(path.parent.glob("*.tmp"))


def test_missing_file_is_empty(tmp_path):
    log = SendLog(tmp_path / "sends.json", Clock())
    assert log.recent(SHA) is None
    assert not (tmp_path / "sends.json").exists()


def test_drops_entries_older_than_a_day(tmp_path):
    clock = Clock()
    path = tmp_path / "sends.json"
    log = SendLog(path, clock)
    log.record("old", SHA, "m", "ryan", "done")
    clock.now += 86_401
    log.record("new", OTHER, "m", "ryan", "done")
    ids = [e["job_id"] for e in json.loads(path.read_text())["sends"]]
    assert ids == ["new"]


def test_corrupt_file_moves_aside(tmp_path, caplog):
    path = tmp_path / "sends.json"
    path.write_text("{not json")
    with caplog.at_level(logging.WARNING):
        log = SendLog(path, Clock())
    assert log.recent(SHA) is None
    assert (tmp_path / "sends.json.bad").read_text() == "{not json"
    assert not path.exists()
    assert "sends.json.bad" in caplog.text


def test_wrong_shape_counts_as_corrupt(tmp_path):
    path = tmp_path / "sends.json"
    path.write_text(json.dumps({"sends": [{"sha256": 5}]}))
    log = SendLog(path, Clock())
    assert log.recent(SHA) is None
    assert (tmp_path / "sends.json.bad").exists()
    log.record("job1", SHA, "m", "ryan", "done")
    assert SendLog(path, Clock()).recent(SHA)["job_id"] == "job1"


def test_failed_write_keeps_the_guard_in_memory(tmp_path, monkeypatch):
    log = SendLog(tmp_path / "sends.json", Clock())

    def full_disk(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("seamripper_bridge.sends.os.replace", full_disk)
    with pytest.raises(OSError):
        log.record("job1", SHA, "m", "ryan", "done")
    assert log.recent(SHA)["job_id"] == "job1"
    assert not list(tmp_path.iterdir())  # the temp file was cleaned up


def test_update_replaces_the_outcome_and_time(tmp_path):
    clock = Clock()
    path = tmp_path / "sends.json"
    log = SendLog(path, clock)
    log.record("job1", SHA, "m", "ryan", "maybe_sent")
    clock.now += 100
    log.update("job1", "done")
    [entry] = json.loads(path.read_text())["sends"]
    assert (entry["job_id"], entry["outcome"], entry["at"]) == ("job1", "done", clock.now)
    assert SendLog(path, clock).recent(SHA)["outcome"] == "done"


def test_forget_removes_only_that_job(tmp_path):
    clock = Clock()
    path = tmp_path / "sends.json"
    log = SendLog(path, clock)
    log.record("job1", SHA, "m", "ryan", "done")
    log.record("job2", OTHER, "m", "ryan", "maybe_sent")
    log.forget("job2")
    assert log.recent(OTHER) is None
    assert SendLog(path, clock).recent(OTHER) is None
    assert SendLog(path, clock).recent(SHA)["job_id"] == "job1"
