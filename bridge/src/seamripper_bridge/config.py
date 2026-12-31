"""The bridge's settings, read from /etc/seamripper-bridge/config.toml. Missing means all off."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path("/etc/seamripper-bridge/config.toml")
COMMANDS = ("identify", "ready", "send", "scan")
KNOWN_DPIS = frozenset({100, 150, 200, 300, 400, 600})


class ConfigError(Exception):
    """The config file can't be used; the message is one plain sentence."""


@dataclass(frozen=True)
class Config:
    port: int = 8125
    state_dir: Path = Path("/var/lib/seamripper-bridge")
    tokens: Path = Path("/etc/seamripper-bridge/tokens.toml")
    enabled: frozenset[str] = frozenset()
    ready_values: frozenset[int] = frozenset({1})
    scan_dpis: frozenset[int] = frozenset({100, 150, 200, 300, 400})


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _int_list(path: Path, key: str, value: object) -> frozenset[int]:
    if not isinstance(value, list) or not all(_is_int(v) for v in value):
        raise ConfigError(f"In {path}, {key} must be a list of whole numbers.")
    return frozenset(value)


def _path(path: Path, key: str, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"In {path}, {key} must be a path in quotes.")
    if not Path(value).is_absolute():
        raise ConfigError(f"In {path}, {key} must be a full path starting with /.")
    return Path(value)


def load(path: Path) -> Config:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return Config()
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Can't read {path}: {e}.") from e

    known = Config.__dataclass_fields__.keys()
    for key in data:
        if key not in known:
            raise ConfigError(f"In {path}, {key} isn't a setting the bridge knows.")

    values: dict = {}
    if "port" in data:
        port = data["port"]
        if not _is_int(port) or not 1 <= port <= 65535:
            raise ConfigError(f"In {path}, port must be a whole number from 1 to 65535.")
        values["port"] = port
    for key in ("state_dir", "tokens"):
        if key in data:
            values[key] = _path(path, key, data[key])
    if "enabled" in data:
        enabled = data["enabled"]
        if not isinstance(enabled, list) or not all(isinstance(c, str) for c in enabled):
            raise ConfigError(f"In {path}, enabled must be a list of command names.")
        for command in enabled:
            if command not in COMMANDS:
                raise ConfigError(
                    f"In {path}, {command} isn't a command; use identify, ready, send or scan."
                )
        values["enabled"] = frozenset(enabled)
    if "ready_values" in data:
        ready = _int_list(path, "ready_values", data["ready_values"])
        for value in sorted(ready):
            if not 0 <= value <= 255:
                raise ConfigError(f"In {path}, ready value {value} isn't from 0 to 255.")
        values["ready_values"] = ready
    if "scan_dpis" in data:
        dpis = _int_list(path, "scan_dpis", data["scan_dpis"])
        for dpi in sorted(dpis):
            if not 100 <= dpi <= 600 or dpi not in KNOWN_DPIS:
                raise ConfigError(
                    f"In {path}, {dpi} dpi isn't one the cutter scans at "
                    "(100, 150, 200, 300, 400 or 600)."
                )
        values["scan_dpis"] = dpis

    config = Config(**values)
    for command in ("send", "scan"):
        if command in config.enabled and "ready" not in config.enabled:
            raise ConfigError(f"In {path}, {command} can't be switched on unless ready is too.")
    return config
