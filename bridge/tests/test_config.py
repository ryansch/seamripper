from pathlib import Path

import pytest
from seamripper_bridge.config import Config, ConfigError, load


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_missing_file_is_everything_off(tmp_path):
    config = load(tmp_path / "nope.toml")
    assert config == Config()
    assert config.port == 8125
    assert config.state_dir == Path("/var/lib/seamripper-bridge")
    assert config.tokens == Path("/etc/seamripper-bridge/tokens.toml")
    assert config.enabled == frozenset()
    assert config.ready_values == frozenset({1})
    assert config.scan_dpis == frozenset({100, 150, 200, 300, 400})


def test_full_example_loads(tmp_path):
    path = write(
        tmp_path,
        """
port = 9000
state_dir = "/srv/state"
tokens = "/srv/tokens.toml"
enabled = ["identify", "ready", "send", "scan"]
ready_values = [1, 2]
scan_dpis = [100, 600]
""",
    )
    assert load(path) == Config(
        port=9000,
        state_dir=Path("/srv/state"),
        tokens=Path("/srv/tokens.toml"),
        enabled=frozenset({"identify", "ready", "send", "scan"}),
        ready_values=frozenset({1, 2}),
        scan_dpis=frozenset({100, 600}),
    )


def test_empty_file_is_defaults(tmp_path):
    assert load(write(tmp_path, "")) == Config()


@pytest.mark.parametrize(
    "text, fragment",
    [
        ('colour = "blue"', "colour"),
        ('enabled = ["identify", "dance"]', "dance"),
        ('enabled = ["send"]', "ready"),
        ('enabled = ["identify", "scan"]', "ready"),
        ("scan_dpis = [50]", "50"),
        ("scan_dpis = [700]", "700"),
        ("scan_dpis = [250]", "250"),
        ("ready_values = [256]", "256"),
        ("ready_values = [-1]", "-1"),
        ('port = "8125"', "port"),
        ("port = 70000", "port"),
        ('enabled = "send"', "enabled"),
        ("ready_values = [true]", "ready_values"),
        ("state_dir = 5", "state_dir"),
        ('state_dir = "var/lib/bridge"', "state_dir"),
        ('tokens = "tokens.toml"', "tokens"),
        ("port = ", "config.toml"),
    ],
)
def test_bad_config_is_refused_with_a_plain_message(tmp_path, text, fragment):
    with pytest.raises(ConfigError) as caught:
        load(write(tmp_path, text))
    message = str(caught.value)
    assert fragment in message
    assert "\n" not in message
