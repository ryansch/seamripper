"""This Mac's cutter bridge settings: where bobbin is and this laptop's token.

Kept in ~/Library/Application Support/seamripper/config.toml, readable only by the user.
"""

from __future__ import annotations

import os
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_PATH = Path.home() / "Library/Application Support/seamripper/config.toml"
DEFAULT_BRIDGE_URL = "http://bobbin.local:8125"

_URL = re.compile(r'https?://[^\s"\\]+')
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")


@dataclass
class Settings:
    bridge_url: str = DEFAULT_BRIDGE_URL
    token: str | None = None


def load(path: Path = CONFIG_PATH) -> Settings:
    """The saved settings; defaults for a missing file or a missing key. Unknown keys are ignored."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        return Settings()
    settings = Settings()
    if isinstance(data.get("bridge_url"), str):
        settings.bridge_url = data["bridge_url"]
    if isinstance(data.get("token"), str):
        settings.token = data["token"]
    return settings


def save(s: Settings, path: Path = CONFIG_PATH) -> None:
    """Write the settings, mode 0600, replacing the old file in one step."""
    if not _URL.fullmatch(s.bridge_url):
        raise ValueError(f"{s.bridge_url!r} isn't an http:// or https:// address.")
    if s.token is not None and not _TOKEN.fullmatch(s.token):
        raise ValueError("A token is letters, digits, '-' and '_' only.")
    lines = [f'bridge_url = "{s.bridge_url}"']
    if s.token is not None:
        lines.append(f'token = "{s.token}"')
    text = "\n".join(lines) + "\n"

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
