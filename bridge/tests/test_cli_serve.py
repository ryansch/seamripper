import json
import os
import signal
import socket
import threading
import time
import tomllib
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest
from seamripper_bridge import cli
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.tokens import Tokens


def write_config(tmp_path, text=""):
    path = tmp_path / "config.toml"
    path.write_text(
        f'state_dir = "{tmp_path / "state"}"\ntokens = "{tmp_path / "tokens.toml"}"\n' + text
    )
    return path


def get(port, path, token=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read())


class Serving:
    """`cli.main([... "serve" ...])` running in a thread, stopped by `stop`."""

    def __init__(self, argv):
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.result = []
        self.thread = threading.Thread(
            target=lambda: self.result.append(cli.main(argv, ready=self.ready, stop=self.stop)),
            daemon=True,
        )
        self.thread.start()
        assert self.ready.wait(10), "serve never said it was listening"
        self.port = self.ready.port

    def finish(self):
        self.stop.set()
        self.thread.join(10)
        assert not self.thread.is_alive(), "serve didn't stop"
        return self.result[0]


def refused(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def test_serve_with_a_fake_cutter_answers_and_stops(tmp_path, capsys, caplog):
    caplog.set_level("INFO")
    config = write_config(tmp_path, 'enabled = ["identify", "ready"]\n')
    token = Tokens(tmp_path / "tokens.toml").add("ryan")

    serving = Serving(
        ["serve", "--config", str(config), "--fake-cutter", "--host", "127.0.0.1", "--port", "0"]
    )
    status, body = get(serving.port, "/v1/health")
    assert status == 200
    assert body["contract"] == "1"
    status, body = get(serving.port, "/v1/cutter", token)
    assert status == 200
    assert body["connected"] is True
    assert body["ready"] is True

    assert serving.finish() == 0
    assert refused(serving.port)
    assert "Using a fake cutter: nothing is sent over USB." in capsys.readouterr().out
    assert f"Listening on http://127.0.0.1:{serving.port}" in caplog.text


def test_serve_without_fake_cutter_uses_usb(tmp_path, monkeypatch, capsys):
    made = []

    class StandInUsb(FakeCutter):
        def __init__(self):
            super().__init__()
            made.append(self)

    monkeypatch.setattr(cli, "UsbTransport", StandInUsb)
    config = write_config(tmp_path)
    serving = Serving(["serve", "--config", str(config), "--host", "127.0.0.1", "--port", "0"])
    assert get(serving.port, "/v1/health")[0] == 200
    assert serving.finish() == 0
    assert len(made) == 1
    assert "fake cutter" not in capsys.readouterr().out


def test_serve_stops_on_sigterm(tmp_path, monkeypatch):
    # Signal handlers can only be set on the main thread, so serve runs here and a timer
    # thread sends the signal once the server is listening.
    monkeypatch.setattr(cli, "UsbTransport", FakeCutter)
    config = write_config(tmp_path)
    ready = threading.Event()
    before = signal.getsignal(signal.SIGTERM)

    def kill_when_listening():
        if ready.wait(10):
            os.kill(os.getpid(), signal.SIGTERM)

    killer = threading.Thread(target=kill_when_listening, daemon=True)
    killer.start()
    code = cli.main(
        ["serve", "--config", str(config), "--host", "127.0.0.1", "--port", "0"], ready=ready
    )
    killer.join(10)
    assert code == 0
    assert refused(ready.port)
    assert signal.getsignal(signal.SIGTERM) is before


def test_serve_with_a_bad_config_exits_2(tmp_path, capsys):
    config = write_config(tmp_path, "port = 0\n")
    code = cli.main(["serve", "--config", str(config), "--fake-cutter"])
    assert code == 2
    err = capsys.readouterr().err
    assert "port must be a whole number from 1 to 65535" in err
    assert "Traceback" not in err


def test_serve_with_send_but_not_ready_exits_2(tmp_path, capsys):
    config = write_config(tmp_path, 'enabled = ["send"]\n')
    assert cli.main(["serve", "--config", str(config), "--fake-cutter"]) == 2
    assert "send can't be switched on unless ready is too" in capsys.readouterr().err


def test_serve_with_the_port_taken_exits_2(tmp_path, capsys):
    config = write_config(tmp_path)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        code = cli.main(
            ["serve", "--config", str(config), "--fake-cutter"]
            + ["--host", "127.0.0.1", "--port", str(port)]
        )
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("seamripper-bridge: ")
    assert "Traceback" not in err


@pytest.mark.parametrize("port", ["0", "65535"])
def test_serve_accepts_port_bounds(port):
    args = cli._parser().parse_args(["serve", "--port", port])
    assert args.port == int(port)


@pytest.mark.parametrize("port", ["-1", "65536", "x"])
def test_serve_rejects_a_bad_port(port, capsys):
    with pytest.raises(SystemExit) as e:
        cli._parser().parse_args(["serve", "--port", port])
    assert e.value.code == 2
    assert "argument --port" in capsys.readouterr().err


DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def test_example_config_loads_with_every_default_but_enabled():
    from seamripper_bridge.config import Config, load

    example = DEPLOY / "config.example.toml"
    keys = set(tomllib.loads(example.read_text()))
    assert keys == set(Config.__dataclass_fields__)
    loaded = load(example)
    assert loaded.enabled == frozenset({"identify", "ready", "scan"})
    assert replace(loaded, enabled=frozenset()) == Config()


def test_service_unit_runs_serve_as_the_service_user():
    lines = set((DEPLOY / "seamripper-bridge.service").read_text().splitlines())
    for line in [
        "User=seamripper-bridge",
        "Group=seamripper-bridge",
        "SupplementaryGroups=scanncut",
        "ExecStart=/opt/seamripper-bridge/bin/seamripper-bridge serve",
        "StateDirectory=seamripper-bridge",
        "Restart=on-failure",
        "RestartPreventExitStatus=2",
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "ReadWritePaths=/var/lib/seamripper-bridge /etc/seamripper-bridge",
        "Wants=time-sync.target",
        "After=time-sync.target",
    ]:
        assert line in lines


def test_a_second_signal_while_a_job_runs_quits_now(tmp_path, monkeypatch, caplog):
    # The first SIGTERM asks serve to stop and wait for the running send; the second restores
    # the default handler and raises the signal again (here recorded instead of delivered).
    caplog.set_level("INFO")
    gate = threading.Event()
    blocked = threading.Event()

    class SlowCutter(FakeCutter):
        def bulk_in(self, timeout_s):
            blocked.set()
            gate.wait(10)
            return super().bulk_in(timeout_s)

    quit_with = []

    def fake_quit(signum):
        quit_with.append((signum, signal.getsignal(signum)))
        gate.set()

    monkeypatch.setattr(cli, "UsbTransport", SlowCutter)
    monkeypatch.setattr(cli, "_quit_now", fake_quit)
    config = write_config(tmp_path, 'enabled = ["ready", "send"]\n')
    token = Tokens(tmp_path / "tokens.toml").add("ryan")
    ready = threading.Event()
    before = signal.getsignal(signal.SIGTERM)

    def drive():
        if not ready.wait(10):
            return
        req = urllib.request.Request(
            f"http://127.0.0.1:{ready.port}/v1/sends",
            data=b"#FCM" + b"x" * 10,
            headers={"Authorization": f"Bearer {token}", "Seamripper-Name": "sq"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=10).read()
        if not blocked.wait(10):
            return
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 10
        while "waiting for the current job" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)
        os.kill(os.getpid(), signal.SIGTERM)

    driver = threading.Thread(target=drive, daemon=True)
    driver.start()
    code = cli.main(
        ["serve", "--config", str(config), "--host", "127.0.0.1", "--port", "0"], ready=ready
    )
    driver.join(10)
    gate.set()
    assert code == 0
    assert (
        "Stopping: waiting for the current job to finish (press Ctrl-C again to quit now)."
        in caplog.text
    )
    assert quit_with == [(signal.SIGTERM, signal.SIG_DFL)]
    assert signal.getsignal(signal.SIGTERM) is before
