import stat

import pytest

from seamripper import settings
from seamripper.settings import DEFAULT_BRIDGE_URL, Settings, load, save


def test_config_path_is_in_application_support():
    assert settings.CONFIG_PATH.parts[-4:] == (
        "Library",
        "Application Support",
        "seamripper",
        "config.toml",
    )
    assert DEFAULT_BRIDGE_URL == "http://bobbin.local:8125"


def test_missing_file_gives_defaults(tmp_path):
    assert load(tmp_path / "nope" / "config.toml") == Settings(DEFAULT_BRIDGE_URL, None)


def test_save_then_load_round_trip(tmp_path):
    path = tmp_path / "seamripper" / "config.toml"
    s = Settings(bridge_url="http://192.168.1.20:8125", token="abc_DEF-123")
    save(s, path)
    assert load(path) == s
    text = path.read_text(encoding="utf-8")
    assert 'bridge_url = "http://192.168.1.20:8125"' in text
    assert 'token = "abc_DEF-123"' in text


def test_save_without_token_round_trips(tmp_path):
    path = tmp_path / "config.toml"
    save(Settings(), path)
    assert load(path) == Settings()
    assert "token" not in path.read_text(encoding="utf-8")


def test_unknown_keys_are_ignored(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('bridge_url = "http://x:1"\ncolour = "blue"\n', encoding="utf-8")
    assert load(path) == Settings("http://x:1", None)


def test_saved_file_is_private(tmp_path):
    path = tmp_path / "seamripper" / "config.toml"
    save(Settings(token="t"), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["config.toml"]


def test_save_replaces_an_existing_file(tmp_path):
    path = tmp_path / "config.toml"
    save(Settings(token="one"), path)
    save(Settings(token="two"), path)
    assert load(path).token == "two"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "url",
    [
        "bobbin.local:8125",
        "ftp://bobbin.local",
        'http://bob"bin',
        "http://bob\\bin",
        "http://bob bin",
        "http://bobbin\n",
        "http://",
    ],
)
def test_bad_url_is_refused(tmp_path, url):
    path = tmp_path / "config.toml"
    with pytest.raises(ValueError):
        save(Settings(bridge_url=url), path)
    assert not path.exists()


@pytest.mark.parametrize("token", ["", "has space", 'q"uote', "new\nline", "é"])
def test_bad_token_is_refused(tmp_path, token):
    with pytest.raises(ValueError):
        save(Settings(token=token), tmp_path / "config.toml")
