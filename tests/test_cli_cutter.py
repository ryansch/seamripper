import io
import socket

import pytest
from fakebridge import FakeBridge, error_body

from seamripper import cli, settings
from seamripper.cli import main
from seamripper.settings import Settings

FCM = b"#FCM" + b"\0" * 60
ALREADY = "That mat was already sent to the cutter 3 minutes ago."
MAYBE = "The cutter may have received that mat. Check its screen before sending it again."
SETUP_HINT = 'Run "seamripper cutter setup".'


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    path = tmp_path / "config" / "config.toml"
    monkeypatch.setattr(settings, "CONFIG_PATH", path)
    monkeypatch.setattr(cli, "POLL_S", 0.01)
    return path


@pytest.fixture
def bridge(config):
    with FakeBridge() as fake:
        settings.save(Settings(fake.url, fake.token), config)
        yield fake


class _Tty(io.StringIO):
    def isatty(self):
        return True


def _sends(fake):
    return [r for r in fake.requests if r[0] == "POST" and r[1].startswith("/v1/sends")]


# cutter


def test_cutter_connected_and_ready(bridge, capsys):
    bridge.cutter["usb"]["product"] = "Brother ScanNCut Machine"
    bridge.cutter["identity"].update(a1="3864301288", firmware="1.87")
    assert main(["cutter"]) == 0
    assert capsys.readouterr().out == (
        "Cutter: connected, ready\n"
        "Machine: Brother ScanNCut Machine, serial 3864301288, firmware 1.87\n"
    )


def test_cutter_not_ready_and_busy(bridge, capsys):
    bridge.cutter.update(ready=False, ready_raw=0, busy=True)
    bridge.cutter["usb"]["product"] = None
    bridge.cutter["identity"].update(a1="42", firmware="2.00")
    assert main(["cutter"]) == 0
    assert capsys.readouterr().out == (
        "Cutter: connected, not ready\nMachine: serial 42, firmware 2.00\nBusy: a job is running.\n"
    )


def test_cutter_ready_unknown_without_identity(bridge, capsys):
    bridge.cutter.update(ready=None, ready_raw=None, identity=None)
    bridge.cutter["usb"]["product"] = "Brother ScanNCut Machine"
    assert main(["cutter"]) == 0
    assert capsys.readouterr().out == (
        "Cutter: connected, ready unknown\nMachine: Brother ScanNCut Machine\n"
    )


def test_cutter_not_connected_is_exit_0(bridge, capsys):
    bridge.cutter.update(connected=False, usb=None, identity=None, ready=None, ready_raw=None)
    assert main(["cutter"]) == 0
    assert capsys.readouterr().out == "Cutter: not connected. Check that it's switched on.\n"


def test_bridge_option_overrides_saved_url(bridge, config, capsys):
    settings.save(Settings("http://192.0.2.1:9", bridge.token), config)
    assert main(["cutter", "--bridge", bridge.url]) == 0
    assert capsys.readouterr().out.startswith("Cutter: connected, ready\n")


# cutter setup


def test_setup_with_options_saves_and_checks(config, capsys):
    with FakeBridge() as fake:
        assert main(["cutter", "setup", "--url", fake.url, "--token", fake.token]) == 0
        assert [r[1] for r in fake.requests] == ["/v1/cutter"]
    assert settings.load(config) == Settings(fake.url, fake.token)
    assert capsys.readouterr().out == "Saved. The bridge answered: cutter connected\n"


def test_setup_asks_for_what_was_not_given(config, capsys, monkeypatch):
    with FakeBridge() as fake:
        monkeypatch.setattr("sys.stdin", _Tty(f"{fake.url}\n{fake.token}\n"))
        assert main(["cutter", "setup"]) == 0
    assert settings.load(config) == Settings(fake.url, fake.token)
    out = capsys.readouterr().out
    assert out == (
        "Bridge address [http://bobbin.local:8125]: "
        'Token from "seamripper-bridge add-laptop": '
        "Saved. The bridge answered: cutter connected\n"
    )


def test_setup_blank_address_keeps_default(config, monkeypatch):
    # Never look up the real bobbin.local from a test.
    asked = []
    monkeypatch.setattr(
        "seamripper.bridge_client.BridgeClient.cutter",
        lambda self: asked.append(self.base_url) or {"connected": False},
    )
    monkeypatch.setattr("sys.stdin", _Tty("\n"))
    assert main(["cutter", "setup", "--token", "abc"]) == 0
    assert settings.load(config) == Settings(settings.DEFAULT_BRIDGE_URL, "abc")
    assert asked == [settings.DEFAULT_BRIDGE_URL]


def test_setup_offers_the_saved_address(config, capsys, monkeypatch):
    settings.save(Settings("http://10.0.0.5:8125", "old"), config)
    monkeypatch.setattr(
        "seamripper.bridge_client.BridgeClient.cutter", lambda self: {"connected": False}
    )
    monkeypatch.setattr("sys.stdin", _Tty("\n"))
    assert main(["cutter", "setup", "--token", "new"]) == 0
    assert settings.load(config) == Settings("http://10.0.0.5:8125", "new")
    assert capsys.readouterr().out == (
        "Bridge address [http://10.0.0.5:8125]: Saved. The bridge answered: cutter not connected\n"
    )


def test_setup_still_saves_when_the_bridge_refuses(config, capsys):
    with FakeBridge() as fake:
        assert main(["cutter", "setup", "--url", fake.url, "--token", "wrong"]) == 2
    assert settings.load(config) == Settings(fake.url, "wrong")
    captured = capsys.readouterr()
    assert captured.out == "Saved.\n"
    assert captured.err == f"seamripper: bobbin didn't accept this laptop's token. {SETUP_HINT}\n"


def test_setup_bad_url_is_plain_error(config, capsys):
    assert main(["cutter", "setup", "--url", "bobbin", "--token", "abc"]) == 2
    assert capsys.readouterr().err == (
        "seamripper: 'bobbin' isn't an http:// or https:// address.\n"
    )
    assert not config.exists()


# send


def test_send_uses_file_stem_as_name(bridge, tmp_path, capsys):
    bridge.polls_until_done = 2
    fcm = tmp_path / "goose mat 1.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 0
    assert capsys.readouterr().out == (
        'Sending "goose mat 1"…\nsent "goose mat 1" to the cutter — press Start on the machine\n'
    )
    [(_, path, _headers, body)] = _sends(bridge)
    assert path == "/v1/sends"
    assert body == FCM
    assert bridge.jobs["send-1"]["name"] == "goose mat 1"


def test_send_name_option(bridge, tmp_path, capsys):
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm), "--name", "Goose body"]) == 0
    assert 'sent "Goose body" to the cutter' in capsys.readouterr().out
    assert bridge.jobs["send-1"]["name"] == "Goose body"


def test_send_already_sent_without_tty_stops(bridge, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    bridge.errors["POST /v1/sends"] = [
        (409, error_body("already_sent", ALREADY, earlier_job_id="send-0"))
    ]
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 2
    assert capsys.readouterr().err == f"seamripper: {ALREADY}\nUse --force to send it again.\n"
    assert len(_sends(bridge)) == 1


def test_send_already_sent_on_tty_resends_with_force(bridge, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", _Tty("y\n"))
    bridge.errors["POST /v1/sends"] = [
        (409, error_body("already_sent", ALREADY, earlier_job_id="send-0"))
    ]
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 0
    out = capsys.readouterr().out
    assert "That mat was already sent. Send it again anyway? [y/N] " in out
    assert out.endswith('sent "a" to the cutter — press Start on the machine\n')
    assert [r[1] for r in _sends(bridge)] == ["/v1/sends", "/v1/sends?force=true"]


def test_send_already_sent_on_tty_declined(bridge, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", _Tty("\n"))
    bridge.errors["POST /v1/sends"] = [
        (409, error_body("already_sent", ALREADY, earlier_job_id="send-0"))
    ]
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 1
    assert capsys.readouterr().out.endswith("[y/N] Not sent.\n")
    assert len(_sends(bridge)) == 1


def test_send_force_option(bridge, tmp_path):
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm), "--force"]) == 0
    assert [r[1] for r in _sends(bridge)] == ["/v1/sends?force=true"]


def test_send_maybe_sent_fails(bridge, tmp_path, capsys):
    bridge.fail_with = error_body("maybe_sent", MAYBE)
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 2
    captured = capsys.readouterr()
    assert captured.out == 'Sending "a"…\n'
    assert captured.err == f"seamripper: {MAYBE}\n"


def test_send_missing_file(bridge, tmp_path, capsys):
    assert main(["send", str(tmp_path / "nope.fcm")]) == 2
    assert capsys.readouterr().err == f"seamripper: no such file: {tmp_path / 'nope.fcm'}\n"
    assert bridge.requests == []


# scan


def test_scan_saves_image_and_prints_size(bridge, tmp_path, capsys):
    bridge.polls_until_done = 1
    bridge.image = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 10
    bridge.scan_size = (2336, 4753)
    out = tmp_path / "o.png"
    assert main(["scan", "--mat", "12x24", "--out", str(out)]) == 0
    assert out.read_bytes() == bridge.image
    assert capsys.readouterr().out == (
        f"Scanning the 12x24 mat at 300 dpi…\nSaved a 2336 x 4753 scan to {out}\n"
    )
    assert bridge.jobs["scan-1"]["dpi"] == 300


def test_scan_dpi_option(bridge, tmp_path, capsys):
    out = tmp_path / "o.png"
    assert main(["scan", "--mat", "12x12", "--dpi", "200", "--out", str(out)]) == 0
    assert capsys.readouterr().out.startswith("Scanning the 12x12 mat at 200 dpi…\n")
    assert bridge.jobs["scan-1"]["dpi"] == 200


def test_scan_missing_folder_stops_before_scanning(bridge, tmp_path, capsys):
    out = tmp_path / "nope" / "o.png"
    assert main(["scan", "--mat", "12x12", "--out", str(out)]) == 2
    assert capsys.readouterr().err == f"seamripper: folder does not exist: {out.parent}\n"
    assert bridge.requests == []


def test_scan_unwritable_out_is_plain_error(bridge, tmp_path, capsys, monkeypatch):
    def refuse(self, job_id, out):
        raise OSError(28, "No space left on device", str(out))

    monkeypatch.setattr("seamripper.bridge_client.BridgeClient.save_scan", refuse)
    out = tmp_path / "o.png"
    assert main(["scan", "--mat", "12x12", "--out", str(out)]) == 2
    err = capsys.readouterr().err
    assert err == f"seamripper: cannot write {out}: No space left on device\n"


# shared failures


@pytest.mark.parametrize(
    "argv",
    [["cutter"], ["send", "x.fcm"], ["scan", "--mat", "12x12", "--out", "o.png"]],
)
def test_no_token_asks_for_setup_before_any_request(config, capsys, argv):
    with FakeBridge() as fake:
        assert main([*argv, "--bridge", fake.url]) == 2
        assert fake.requests == []
    assert capsys.readouterr().err == (
        f"seamripper: This laptop isn't set up for the cutter yet. {SETUP_HINT}\n"
    )


def test_unauthorized_adds_setup_hint(bridge, config, capsys):
    settings.save(Settings(bridge.url, "removed"), config)
    assert main(["cutter"]) == 2
    assert capsys.readouterr().err == (
        f"seamripper: bobbin didn't accept this laptop's token. {SETUP_HINT}\n"
    )


def test_unreachable_bridge(config, capsys):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    settings.save(Settings(url, "abc"), config)
    assert main(["cutter"]) == 2
    err = capsys.readouterr().err
    assert err == (
        f"seamripper: Can't reach the cutter bridge at {url}. "
        "Is bobbin switched on and on the Wi-Fi?\n"
    )


def test_damaged_config_is_plain_error(config, capsys):
    config.parent.mkdir(parents=True)
    config.write_text("bridge_url = [\n")
    assert main(["cutter"]) == 2
    assert capsys.readouterr().err == (
        f"seamripper: The cutter settings file is damaged: {config}. {SETUP_HINT}\n"
    )


def test_unreadable_config_is_plain_error(config, capsys, monkeypatch):
    def refuse(path=None):
        raise PermissionError(13, "Permission denied", str(config))

    monkeypatch.setattr(settings, "load", refuse)
    assert main(["cutter"]) == 2
    assert capsys.readouterr().err == f"seamripper: cannot read {config}: Permission denied\n"


def test_calibrate_works_with_no_config(config, tmp_path):
    assert not config.exists()
    assert main(["calibrate", "--out", str(tmp_path / "x.svg")]) == 0
    assert not config.exists()


def test_setup_replaces_a_damaged_config(config, capsys):
    config.parent.mkdir(parents=True)
    config.write_text("bridge_url = [\n")
    with FakeBridge() as fake:
        assert main(["cutter", "setup", "--url", fake.url, "--token", fake.token]) == 0
    assert settings.load(config) == Settings(fake.url, fake.token)


def _interrupt(self, job, timeout_s, poll_s=0.5, on_poll=None):
    raise KeyboardInterrupt


def test_ctrl_c_while_sending(bridge, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("seamripper.bridge_client.BridgeClient.wait", _interrupt)
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 130
    assert capsys.readouterr().err == (
        "Stopped waiting. The cutter may still get that mat; "
        "check its screen before sending it again.\n"
    )


def test_ctrl_c_while_scanning(bridge, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("seamripper.bridge_client.BridgeClient.wait", _interrupt)
    out = tmp_path / "o.png"
    assert main(["scan", "--mat", "12x12", "--out", str(out)]) == 130
    assert capsys.readouterr().err == "Stopped waiting. The scan may still finish on the cutter.\n"
    assert not out.exists()


def test_setup_blank_token_saves_nothing(config, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", _Tty("  \n"))
    assert main(["cutter", "setup", "--url", "http://10.0.0.5:8125"]) == 2
    assert capsys.readouterr().err == (
        'seamripper: Setup needs the token from "seamripper-bridge add-laptop".\n'
    )
    assert not config.exists()


def test_bridge_help_points_setup_at_url(capsys):
    with pytest.raises(SystemExit):
        main(["cutter", "--help"])
    assert "setup uses --url" in " ".join(capsys.readouterr().out.split())


# final review fixes


def test_scan_cut_short_is_plain_error(bridge, tmp_path, capsys):
    bridge.image = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 100
    bridge.image_cut_at = 500
    out = tmp_path / "o.png"
    assert main(["scan", "--mat", "12x12", "--out", str(out)]) == 2
    assert capsys.readouterr().err == "seamripper: The scan didn't arrive whole. Try again.\n"
    assert not out.exists()
    assert not out.with_suffix(".part").exists()


def test_send_too_big_is_refused_before_upload(bridge, tmp_path, capsys):
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(b"#FCM" + bytes(8 * 1024 * 1024 - 3))
    assert main(["send", str(fcm)]) == 2
    assert capsys.readouterr().err == "seamripper: That cut file is too big to send (over 8 MB).\n"
    assert bridge.requests == []


def test_send_exactly_8_mb_is_allowed(bridge, tmp_path):
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(b"#FCM" + bytes(8 * 1024 * 1024 - 4))
    assert main(["send", str(fcm)]) == 0


@pytest.mark.parametrize("data", [b"", b"PK\x03\x04 not a cut file", b"#FC"])
def test_send_not_a_cut_file_is_refused_before_upload(bridge, tmp_path, capsys, data):
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(data)
    assert main(["send", str(fcm)]) == 2
    assert capsys.readouterr().err == "seamripper: That isn't a ScanNCut cut file (.fcm).\n"
    assert bridge.requests == []


def test_scan_waits_six_minutes():
    assert cli.SCAN_WAIT_S == 360


def test_send_job_forgotten_by_a_restart_is_maybe_sent(bridge, tmp_path, capsys):
    bridge.polls_until_done = 3
    bridge.errors["GET /v1/sends/{id}"] = [(404, error_body("not_found", "There's no such job."))]
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm)]) == 2
    assert capsys.readouterr().err == f"seamripper: {MAYBE}\n"


def _ctrl_c(*args, **kwargs):
    raise KeyboardInterrupt


@pytest.mark.parametrize(
    ("argv", "target"),
    [
        (["cutter"], "cutter"),
        (["send", "FILE"], "start_send"),
        (["scan", "--mat", "12x12", "--out", "OUT"], "start_scan"),
    ],
)
def test_ctrl_c_elsewhere_says_stopped(bridge, tmp_path, capsys, monkeypatch, argv, target):
    monkeypatch.setattr(f"seamripper.bridge_client.BridgeClient.{target}", _ctrl_c)
    fcm = tmp_path / "a.fcm"
    fcm.write_bytes(FCM)
    argv = [{"FILE": str(fcm), "OUT": str(tmp_path / "o.png")}.get(a, a) for a in argv]
    assert main(argv) == 130
    assert capsys.readouterr().err == "Stopped.\n"


def test_ctrl_c_while_saving_a_scan_leaves_no_part_file(bridge, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("seamripper.bridge_client.BridgeClient._readinto", _ctrl_c)
    out = tmp_path / "o.png"
    assert main(["scan", "--mat", "12x12", "--out", str(out)]) == 130
    assert capsys.readouterr().err == "Stopped.\n"
    assert not out.exists()
    assert not out.with_suffix(".part").exists()


@pytest.mark.parametrize("name", ["", "   ", "\r\n", "\x07\t"])
def test_send_blank_name_falls_back_to_the_file_stem(bridge, tmp_path, capsys, name):
    fcm = tmp_path / "goose mat 1.fcm"
    fcm.write_bytes(FCM)
    assert main(["send", str(fcm), "--name", name]) == 0
    assert bridge.jobs["send-1"]["name"] == "goose mat 1"
