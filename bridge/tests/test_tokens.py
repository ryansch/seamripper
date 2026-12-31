import os
import stat
import tempfile
from pathlib import Path

import pytest
from seamripper_bridge import cli
from seamripper_bridge.tokens import Tokens, TokensError


def test_add_list_remove_round_trip(tmp_path):
    tokens = Tokens(tmp_path / "tokens.toml")
    assert tokens.names() == []
    ryan = tokens.add("ryan")
    wife = tokens.add("wife-mac")
    assert ryan != wife
    assert len(ryan) >= 40
    assert tokens.names() == ["ryan", "wife-mac"]
    assert tokens.remove("ryan") is True
    assert tokens.remove("ryan") is False
    assert tokens.names() == ["wife-mac"]
    assert Tokens(tmp_path / "tokens.toml").names() == ["wife-mac"]


def test_who_finds_the_right_name(tmp_path):
    tokens = Tokens(tmp_path / "tokens.toml")
    ryan = tokens.add("ryan")
    wife = tokens.add("wife")
    assert tokens.who(ryan) == "ryan"
    assert tokens.who(wife) == "wife"
    assert tokens.who("not-a-token") is None
    assert tokens.who("") is None
    assert tokens.who("ünïcode") is None


def test_who_on_missing_file_is_none(tmp_path):
    assert Tokens(tmp_path / "tokens.toml").who("anything") is None


def test_changes_from_another_object_apply_without_restart(tmp_path):
    path = tmp_path / "tokens.toml"
    server = Tokens(path)
    assert server.names() == []
    token = Tokens(path).add("ryan")
    assert server.who(token) == "ryan"
    Tokens(path).remove("ryan")
    assert server.who(token) is None
    assert server.names() == []


def test_file_is_private(tmp_path):
    path = tmp_path / "tokens.toml"
    Tokens(path).add("ryan")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["tokens.toml"]


@pytest.mark.parametrize(
    "name", ["Ryan Laptop", "", "-ryan", "a" * 33, 'ry"an', "ryan\n", "wife\n"]
)
def test_bad_names_are_refused(tmp_path, name):
    tokens = Tokens(tmp_path / "tokens.toml")
    with pytest.raises(TokensError):
        tokens.add(name)
    assert tokens.names() == []


def test_adding_an_existing_name_is_refused(tmp_path):
    tokens = Tokens(tmp_path / "tokens.toml")
    first = tokens.add("ryan")
    with pytest.raises(TokensError):
        tokens.add("ryan")
    assert tokens.who(first) == "ryan"


@pytest.mark.parametrize(
    "text",
    [
        "[laptops\n",
        '[laptops]\n"Ryan Laptop" = "abc"\n',
        '[laptops]\nryan = "a\\"b"\n',
        "[laptops]\nryan = 5\n",
        'laptops = "ryan"\n',
        '[laptops]\n"ryan\\n" = "abc"\n',
        '[laptops]\nryan = "abc\\n"\n',
    ],
)
def test_a_broken_file_is_a_plain_error(tmp_path, text):
    path = tmp_path / "tokens.toml"
    path.write_text(text)
    with pytest.raises(TokensError) as caught:
        Tokens(path).names()
    assert "\n" not in str(caught.value)


def test_a_refused_trailing_newline_name_leaves_the_file_readable(tmp_path):
    path = tmp_path / "tokens.toml"
    tokens = Tokens(path)
    token = tokens.add("ryan")
    with pytest.raises(TokensError):
        tokens.add("wife\n")
    fresh = Tokens(path)
    assert fresh.names() == ["ryan"]
    assert fresh.who(token) == "ryan"


def capture_fchown(monkeypatch, euid):
    calls = []
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: calls.append((uid, gid)))
    return calls


def test_as_root_a_rewrite_keeps_the_files_owner(tmp_path, monkeypatch):
    path = tmp_path / "tokens.toml"
    Tokens(path).add("ryan")
    real_stat = os.stat

    def fake_stat(p, *args, **kwargs):
        st = real_stat(p, *args, **kwargs)
        if Path(p) == path:
            fields = list(st)
            fields[stat.ST_UID], fields[stat.ST_GID] = 1234, 5678
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(os, "stat", fake_stat)
    calls = capture_fchown(monkeypatch, 0)
    Tokens(path).add("wife")
    assert calls == [(1234, 5678)]


def test_as_root_a_new_file_gets_the_directorys_owner(tmp_path, monkeypatch):
    path = tmp_path / "tokens.toml"
    real_stat = os.stat

    def fake_stat(p, *args, **kwargs):
        st = real_stat(p, *args, **kwargs)
        if Path(p) == tmp_path:
            fields = list(st)
            fields[stat.ST_UID], fields[stat.ST_GID] = 111, 222
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(os, "stat", fake_stat)
    calls = capture_fchown(monkeypatch, 0)
    Tokens(path).add("ryan")
    assert calls == [(111, 222)]


def test_not_as_root_ownership_is_left_alone(tmp_path, monkeypatch):
    calls = capture_fchown(monkeypatch, 1000)
    Tokens(tmp_path / "tokens.toml").add("ryan")
    assert calls == []


def test_no_fd_or_temp_file_leaks_when_fchmod_fails(tmp_path, monkeypatch):
    closed = []
    real_close = os.close

    def fail(fd, mode):
        raise PermissionError(1, "Operation not permitted")

    def track_close(fd):
        closed.append(fd)
        real_close(fd)

    opened = []
    real_mkstemp = tempfile.mkstemp

    def track_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        opened.append(fd)
        return fd, name

    monkeypatch.setattr(os, "fchmod", fail)
    monkeypatch.setattr(os, "close", track_close)
    monkeypatch.setattr(tempfile, "mkstemp", track_mkstemp)
    with pytest.raises(PermissionError):
        Tokens(tmp_path / "tokens.toml").add("ryan")
    assert opened and opened[0] in closed
    assert list(tmp_path.iterdir()) == []


def test_add_laptop_help_mentions_sudo_and_the_service_user(capsys):
    with pytest.raises(SystemExit):
        cli.main(["add-laptop", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "sudo" in out
    assert "service user" in out


def config_for(tmp_path):
    tokens = tmp_path / "tokens.toml"
    config = tmp_path / "config.toml"
    config.write_text(f'tokens = "{tokens}"\n')
    return str(config), tokens


def test_cli_add_laptop_prints_the_token_once(tmp_path, capsys):
    config, tokens = config_for(tmp_path)
    assert cli.main(["add-laptop", "ryan", "--config", config]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Token for ryan's laptop (shown once):"
    assert lines[2] == "On that Mac, run: seamripper cutter setup"
    assert len(lines) == 3
    assert Tokens(tokens).who(lines[1]) == "ryan"


def test_cli_adding_twice_exits_2(tmp_path, capsys):
    config, _ = config_for(tmp_path)
    assert cli.main(["add-laptop", "ryan", "--config", config]) == 0
    capsys.readouterr()
    assert cli.main(["add-laptop", "ryan", "--config", config]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("seamripper-bridge: ")
    assert "ryan" in captured.err


def test_cli_bad_name_exits_2(tmp_path, capsys):
    config, _ = config_for(tmp_path)
    assert cli.main(["add-laptop", "Ryan Laptop", "--config", config]) == 2
    assert capsys.readouterr().err.startswith("seamripper-bridge: ")


def test_cli_list_and_remove(tmp_path, capsys):
    config, _ = config_for(tmp_path)
    assert cli.main(["list-laptops", "--config", config]) == 0
    assert capsys.readouterr().out == "No laptops yet.\n"
    cli.main(["add-laptop", "wife", "--config", config])
    cli.main(["add-laptop", "ryan", "--config", config])
    capsys.readouterr()
    assert cli.main(["list-laptops", "--config", config]) == 0
    assert capsys.readouterr().out == "ryan\nwife\n"
    assert cli.main(["remove-laptop", "ryan", "--config", config]) == 0
    assert capsys.readouterr().out == "Removed ryan's laptop.\n"
    assert cli.main(["remove-laptop", "ryan", "--config", config]) == 2
    assert capsys.readouterr().err.startswith("seamripper-bridge: ")
    cli.main(["list-laptops", "--config", config])
    assert capsys.readouterr().out == "wife\n"


def test_cli_bad_config_exits_2(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text('enabled = ["send"]\n')
    assert cli.main(["list-laptops", "--config", str(config)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("seamripper-bridge: ")
    assert "Traceback" not in err


def test_cli_broken_tokens_file_exits_2(tmp_path, capsys):
    config, tokens = config_for(tmp_path)
    tokens.write_text("[laptops\n")
    assert cli.main(["list-laptops", "--config", config]) == 2
    assert capsys.readouterr().err.startswith("seamripper-bridge: ")
