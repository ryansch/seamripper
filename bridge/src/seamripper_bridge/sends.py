"""The record of recent sends the resend guard reads, kept in <state_dir>/sends.json.

It survives a restart of the service or of bobbin, so a restart can't open a window for sending
the same mat twice. A missing file is an empty history; one that can't be read is moved to
sends.json.bad and logged, and the history starts empty.
"""

import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

GUARD_S = 600
KEEP_S = 86_400
COUNTS_AS_SENT = ("done", "maybe_sent")
_FIELDS = {"job_id": str, "sha256": str, "name": str, "laptop": str, "outcome": str}


def _valid(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    at = entry.get("at")
    if not isinstance(at, int | float) or isinstance(at, bool):
        return False
    return all(isinstance(entry.get(key), kind) for key, kind in _FIELDS.items())


class SendLog:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: list[dict] = self._load()

    def _load(self) -> list[dict]:
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            return []
        try:
            data = json.loads(raw)
            entries = data["sends"]
            if not isinstance(entries, list) or not all(_valid(e) for e in entries):
                raise ValueError("not a list of sends")
        except (ValueError, KeyError, TypeError):
            bad = self._path.with_name(self._path.name + ".bad")
            try:
                os.replace(self._path, bad)
            except OSError as e:
                log.warning(
                    "Couldn't read %s or move it aside (%s); starting empty.", self._path, e
                )
            else:
                log.warning("Couldn't read %s; moved it to %s and started empty.", self._path, bad)
            return []
        return entries

    def recent(self, sha256: str) -> dict | None:
        """The newest send of this file that reached (or may have reached) the cutter in the
        last 600 seconds, or None."""
        now = self._clock()
        with self._lock:
            for entry in reversed(self._entries):
                if (
                    entry["sha256"] == sha256
                    and entry["outcome"] in COUNTS_AS_SENT
                    and now - entry["at"] < GUARD_S
                ):
                    return dict(entry)
        return None

    def record(self, job_id: str, sha256: str, name: str, laptop: str, outcome: str) -> None:
        """Remember a send (as `maybe_sent` when it starts). Memory is updated first, so the guard holds even if the
        file can't be written (that OSError is raised to the caller)."""
        now = self._clock()
        entry = {
            "job_id": job_id,
            "sha256": sha256,
            "name": name,
            "laptop": laptop,
            "outcome": outcome,
            "at": now,
        }
        with self._lock:
            self._entries = [e for e in self._entries if now - e["at"] <= KEEP_S]
            self._entries.append(entry)
            self._write(list(self._entries))

    def update(self, job_id: str, outcome: str) -> None:
        """Change a recorded send's outcome, timed from now. OSError as for `record`."""
        now = self._clock()
        with self._lock:
            self._entries = [
                {**e, "outcome": outcome, "at": now} if e["job_id"] == job_id else e
                for e in self._entries
            ]
            self._write(list(self._entries))

    def forget(self, job_id: str) -> None:
        """Remove a recorded send: it never reached the cutter. OSError as for `record`."""
        with self._lock:
            self._entries = [e for e in self._entries if e["job_id"] != job_id]
            self._write(list(self._entries))

    def _write(self, entries: list[dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".sends.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"sends": entries}, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
