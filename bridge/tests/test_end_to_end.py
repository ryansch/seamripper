"""The Mac's BridgeClient against the real bridge server, driving a FakeCutter on localhost."""

import struct
import sys
import threading
from pathlib import Path

import pytest
from seamripper_bridge.config import Config
from seamripper_bridge.cutter import Cutter
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.jobs import Jobs
from seamripper_bridge.sends import SendLog
from seamripper_bridge.server import make_server
from seamripper_bridge.tokens import Tokens

# seamripper isn't installed into the bridge's environment; import it from the repo.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from seamripper.bridge_client import BridgeClient, BridgeError

FCM = b"#FCM" + bytes(200)
ALL = frozenset({"identify", "ready", "send", "scan"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
WAIT_S = 30
POLL_S = 0.01


class GatedCutter(FakeCutter):
    """A fake cutter whose replies wait for `gate`, so a job can be held on the cutter."""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()

    def bulk_in(self, timeout_s):
        self.gate.wait(WAIT_S)
        return super().bulk_in(timeout_s)


class Bridge:
    def __init__(self, tmp_path):
        self.fake = GatedCutter()
        cutter = Cutter(self.fake, frozenset({1}))
        config = Config(state_dir=tmp_path, enabled=ALL, tokens=tmp_path / "tokens.toml")
        self.tokens = Tokens(config.tokens)
        tokens = {name: self.tokens.add(name) for name in ("ryan", "kim")}
        self.jobs = Jobs(cutter, config, SendLog(tmp_path / "sends.json"))
        self.jobs.start()
        self.server = make_server(config, cutter, self.jobs, self.tokens, host="127.0.0.1", port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.ryan = BridgeClient(base, tokens["ryan"])
        self.kim = BridgeClient(base, tokens["kim"])

    def close(self):
        self.fake.gate.set()
        self.server.shutdown()
        self.server.server_close()
        self.jobs.stop()


@pytest.fixture
def bridge(tmp_path):
    b = Bridge(tmp_path)
    yield b
    b.close()


def wait(client, job):
    return client.wait(job, timeout_s=WAIT_S, poll_s=POLL_S)


def png_size(path):
    head = Path(path).read_bytes()[:24]
    assert head[:8] == PNG_SIGNATURE
    assert head[12:16] == b"IHDR"
    return struct.unpack(">II", head[16:24])


def test_send_then_already_sent_then_forced(bridge):
    job = bridge.ryan.start_send(FCM, "goose 15in mat 2 — façade")
    assert job["name"] == "goose 15in mat 2 — façade"
    assert job["laptop"] == "ryan"
    done = wait(bridge.ryan, job)
    assert done["state"] == "done"

    with pytest.raises(BridgeError) as e:
        bridge.kim.start_send(FCM, "goose 15in mat 2")
    assert e.value.code == "already_sent"
    assert e.value.status == 409
    assert e.value.body["earlier_job_id"] == job["id"]
    assert e.value.message == "That mat was already sent to the cutter 1 minute ago."

    forced = bridge.kim.start_send(FCM, "goose 15in mat 2", force=True)
    assert forced["laptop"] == "kim"
    assert wait(bridge.kim, forced)["state"] == "done"
    assert bridge.fake.received == [FCM, FCM]


def test_scan_12x24_at_300_saves_the_png(bridge, tmp_path):
    job = bridge.ryan.start_scan("12x24", 300)
    done = wait(bridge.ryan, job)
    assert done["state"] == "done"
    assert (done["width_px"], done["height_px"]) == (3504, 7131)

    out = tmp_path / "mat.png"
    written = bridge.ryan.save_scan(job["id"], out)
    assert written == out.stat().st_size
    assert png_size(out) == (3504, 7131)
    assert not out.with_suffix(".part").exists()


def test_a_queued_scan_makes_the_other_laptop_wait(bridge):
    bridge.fake.gate.clear()
    job = bridge.ryan.start_scan("12x12", 300)
    assert job["state"] == "queued"

    with pytest.raises(BridgeError) as e:
        bridge.kim.start_send(FCM, "goose 15in mat 2")
    assert e.value.code == "cutter_busy"
    assert e.value.status == 409
    assert e.value.message == "The cutter is busy with a scan started from ryan's laptop."

    bridge.fake.gate.set()
    assert wait(bridge.ryan, job)["state"] == "done"
    assert bridge.fake.received == []


def test_a_removed_laptop_is_unauthorized(bridge):
    assert bridge.kim.cutter()["connected"] is True
    assert bridge.tokens.remove("kim")

    with pytest.raises(BridgeError) as e:
        bridge.kim.cutter()
    assert e.value.code == "unauthorized"
    assert e.value.status == 401
    assert e.value.message == "bobbin didn't accept this laptop's token."
    assert bridge.ryan.cutter()["connected"] is True


def test_not_on_home_fails_the_scan_with_cutter_not_ready(bridge):
    bridge.fake.not_on_home = True
    job = bridge.ryan.start_scan("12x12", 300)

    with pytest.raises(BridgeError) as e:
        wait(bridge.ryan, job)
    assert e.value.code == "cutter_not_ready"
    assert e.value.message == (
        "The cutter isn't ready. Go to the Home screen on the cutter and try again."
    )
