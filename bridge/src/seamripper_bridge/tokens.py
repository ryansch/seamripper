"""Each laptop's named token, kept in tokens.toml and re-read whenever the file changes."""

import hmac
import os
import re
import secrets
import tempfile
import threading
import tomllib
from pathlib import Path

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]+$")


class TokensError(Exception):
    """A laptop can't be added or the tokens file can't be read; one plain sentence."""


class Tokens:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._seen: tuple[int, int, int] | None = None
        self._laptops: dict[str, str] = {}

    def add(self, name: str) -> str:
        if not NAME.fullmatch(name):
            raise TokensError(
                f'"{name}" can\'t be a laptop name; use up to 32 lowercase letters, '
                'digits and dashes, like "ryan".'
            )
        with self._lock:
            laptops = dict(self._current())
            if name in laptops:
                raise TokensError(f"There's already a laptop called {name}.")
            token = secrets.token_urlsafe(32)
            laptops[name] = token
            self._write(laptops)
            return token

    def remove(self, name: str) -> bool:
        with self._lock:
            laptops = dict(self._current())
            if laptops.pop(name, None) is None:
                return False
            self._write(laptops)
            return True

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._current())

    def who(self, token: str) -> str | None:
        offered = token.encode()
        with self._lock:
            laptops = self._current()
        found = None
        for name, known in laptops.items():
            if hmac.compare_digest(offered, known.encode()) and offered:
                found = name
        return found

    def _current(self) -> dict[str, str]:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            self._seen, self._laptops = None, {}
            return self._laptops
        seen = (st.st_ino, st.st_mtime_ns, st.st_size)
        if seen != self._seen:
            self._laptops = self._read()
            self._seen = seen
        return self._laptops

    def _read(self) -> dict[str, str]:
        try:
            with open(self.path, "rb") as f:
                data = tomllib.load(f)
        except FileNotFoundError:
            return {}
        except tomllib.TOMLDecodeError as e:
            raise TokensError(f"Can't read {self.path}: {e}.") from e
        laptops = data.get("laptops", {})
        if not isinstance(laptops, dict) or not all(
            NAME.fullmatch(name) and isinstance(token, str) and TOKEN.fullmatch(token)
            for name, token in laptops.items()
        ):
            raise TokensError(
                f'In {self.path}, [laptops] must list only name = "token" lines made by add-laptop.'
            )
        return dict(laptops)

    def _write(self, laptops: dict[str, str]) -> None:
        lines = ["[laptops]"] + [f'{name} = "{laptops[name]}"' for name in sorted(laptops)]
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
        fd_open = True
        try:
            os.fchmod(fd, 0o600)
            self._keep_owner(fd)
            f = os.fdopen(fd, "w")
            fd_open = False
            with f:
                f.write("\n".join(lines) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            if fd_open:
                os.close(fd)
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
        self._seen = None

    def _keep_owner(self, fd: int) -> None:
        """As root (e.g. under sudo), give the new file the owner the service user set up."""
        if os.geteuid() != 0:
            return
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            st = os.stat(self.path.parent)
        os.fchown(fd, st.st_uid, st.st_gid)
