"""Send and scan jobs: one at a time across every laptop, run by one worker thread.

Every submit checks and creates its job under one lock, so two laptops pressing Send together
get one job and one refusal. A send is written to the send log as `maybe_sent` before it touches
the cutter, then marked `done` or removed (refused before the file) while its job still counts
as busy, so no second send can slip in and a crash mid-send still holds the guard.

Nothing here touches the cutter while a job is queued or running except the worker: `get`,
`busy`, `active` and `image_path` read memory only, and a submit asks `cutter.connected()` only
after it has found nothing busy.
"""

import collections
import dataclasses
import hashlib
import logging
import math
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .config import Config
from .cutter import Cutter
from .errors import BridgeError
from .png import write_png
from .sends import SendLog
from .wire import scan_geometry

log = logging.getLogger(__name__)

MAX_FCM = 8 * 1024 * 1024
FCM_MAGIC = b"#FCM"
COOL_S = 30
KEEP_S = 86_400
_FINISHED = ("done", "failed")


def _iso(t: float | None) -> str | None:
    if t is None:
        return None
    stamp = datetime.fromtimestamp(t, UTC).isoformat(timespec="milliseconds")
    return stamp.replace("+00:00", "Z")


@dataclass
class Job:
    id: str
    kind: str  # "send" or "scan"
    laptop: str
    created_at: float
    state: str = "queued"
    started_at: float | None = None
    finished_at: float | None = None
    error: dict | None = None
    cutter_reply: str | None = None
    # send
    name: str | None = None
    bytes: int | None = None
    sha256: str | None = None
    # scan
    mat: str | None = None
    dpi: int | None = None
    width_px: int | None = None
    height_px: int | None = None

    def to_json(self) -> dict:
        body = {
            "id": self.id,
            "kind": self.kind,
            "state": self.state,
            "laptop": self.laptop,
            "created_at": _iso(self.created_at),
            "started_at": _iso(self.started_at),
            "finished_at": _iso(self.finished_at),
            "error": self.error,
            "cutter_reply": self.cutter_reply,
        }
        if self.kind == "send":
            body.update(name=self.name, bytes=self.bytes, sha256=self.sha256)
        else:
            body.update(
                mat=self.mat, dpi=self.dpi, width_px=self.width_px, height_px=self.height_px
            )
        return body


def _check_fcm(data: bytes) -> None:
    if len(data) > MAX_FCM:
        raise BridgeError.too_large()
    if not data.startswith(FCM_MAGIC):
        raise BridgeError.bad_file()


class Jobs:
    def __init__(
        self,
        cutter: Cutter,
        config: Config,
        sends: SendLog,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._cutter = cutter
        self._config = config
        self._sends = sends
        self._clock = clock
        # The scan cooldown runs on this, so a wall clock set after boot can't stretch it.
        self._monotonic = monotonic
        self._scans = Path(config.state_dir) / "scans"
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._jobs: dict[str, Job] = {}
        self._queue: collections.deque[tuple[Job, bytes | None]] = collections.deque()
        self._last_scan_finished: float | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._started = False

    # Submitting

    def submit_send(self, data: bytes, name: str, laptop: str, force: bool) -> Job:
        _check_fcm(data)
        sha256 = hashlib.sha256(data).hexdigest()
        with self._lock:
            self._refuse_if_unavailable("send")
            if not force:
                earlier = self._sends.recent(sha256)
                if earlier is not None:
                    minutes = (self._clock() - earlier["at"]) / 60
                    raise BridgeError.already_sent(minutes, earlier["job_id"])
            self._refuse_if_absent()
            job = self._new_job("send", laptop, name=name, bytes=len(data), sha256=sha256)
            self._enqueue(job, data)
            return dataclasses.replace(job)

    def submit_scan(self, mat: str, dpi: int, laptop: str) -> Job:
        with self._lock:
            self._refuse_if_unavailable("scan")
            if self._last_scan_finished is not None:
                left = COOL_S - (self._monotonic() - self._last_scan_finished)
                if left > 0:
                    raise BridgeError.cooling(math.ceil(left))
            try:
                scan_geometry(mat, dpi)
            except KeyError:
                raise BridgeError.unknown_mat() from None
            if dpi not in self._config.scan_dpis:
                raise BridgeError.bad_request("That scan resolution isn't available.")
            self._refuse_if_absent()
            job = self._new_job("scan", laptop, mat=mat, dpi=dpi)
            self._enqueue(job, None)
            return dataclasses.replace(job)

    def _refuse_if_unavailable(self, command: str) -> None:
        if command not in self._config.enabled:
            raise BridgeError.not_enabled(command)
        active = self._active()
        if active is not None:
            raise BridgeError.busy(active.kind, active.laptop)

    def _refuse_if_absent(self) -> None:
        # Safe to take the cutter's lock here: nothing is queued or running.
        if not self._cutter.connected():
            raise BridgeError.absent()

    def _new_job(self, kind: str, laptop: str, **fields) -> Job:
        self._drop_old()
        job = Job(id=uuid.uuid4().hex, kind=kind, laptop=laptop, created_at=self._clock(), **fields)
        self._jobs[job.id] = job
        return job

    def _enqueue(self, job: Job, data: bytes | None) -> None:
        self._queue.append((job, data))
        self._wake.notify()

    def _drop_old(self) -> None:
        now = self._clock()
        for job in list(self._jobs.values()):
            if job.state in _FINISHED and now - job.created_at > KEEP_S:
                del self._jobs[job.id]
                if job.kind == "scan":
                    try:
                        self._image(job.id).unlink(missing_ok=True)
                    except OSError:
                        log.exception("Couldn't delete the image of old scan %s", job.id)

    # Reading (memory only, never the cutter)

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise BridgeError.not_found()
            return dataclasses.replace(job)

    def image_path(self, job_id: str) -> Path:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.kind != "scan":
                raise BridgeError.not_found()
            if job.state != "done":
                raise BridgeError.not_ready_image()
            return self._image(job_id)

    def busy(self) -> bool:
        with self._lock:
            return self._active() is not None

    def active(self) -> Job | None:
        """A copy of the queued or running job, if there is one."""
        with self._lock:
            job = self._active()
            return None if job is None else dataclasses.replace(job)

    def _active(self) -> Job | None:
        for job in self._jobs.values():
            if job.state not in _FINISHED:
                return job
        return None

    def _image(self, job_id: str) -> Path:
        return self._scans / f"{job_id}.png"

    # The worker

    def start(self) -> None:
        """Start the worker. Calling it again while it runs does nothing."""
        if self._thread is not None and self._thread.is_alive():
            return
        if not self._started:
            # Jobs live in memory, so images left from before a restart can never be asked for.
            self._started = True
            self._clear_scans()
        with self._lock:
            self._stopping = False
        self._thread = threading.Thread(target=self._loop, name="cutter-jobs", daemon=True)
        self._thread.start()

    def _clear_scans(self) -> None:
        if not self._scans.is_dir():
            return
        for leftover in self._scans.iterdir():
            try:
                if leftover.is_file():
                    leftover.unlink(missing_ok=True)
            except OSError:
                log.exception("Couldn't delete leftover scan file %s", leftover)

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            self._wake.notify_all()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def _loop(self) -> None:
        while True:
            with self._lock:
                while not self._queue and not self._stopping:
                    self._wake.wait()
                if self._stopping:
                    return
                job, data = self._queue.popleft()
            self._run(job, data)

    def run_once(self) -> bool:
        """Run the next queued job here and now. False if there was none."""
        with self._lock:
            if not self._queue:
                return False
            job, data = self._queue.popleft()
        self._run(job, data)
        return True

    def _run(self, job: Job, data: bytes | None) -> None:
        with self._lock:
            job.state = "running"
            job.started_at = self._clock()
        try:
            if job.kind == "send":
                self._run_send(job, data)
            else:
                self._run_scan(job)
        except Exception:
            log.exception("Job %s failed unexpectedly", job.id)
        finally:
            # A job always ends, even on KeyboardInterrupt or SystemExit (which carry on up).
            with self._lock:
                unfinished = job.state == "running"
            if unfinished:
                self._finish(job, error=BridgeError.usb_error())

    def _run_send(self, job: Job, data: bytes) -> None:
        # Logged as maybe_sent before anything goes to the cutter, so if bobbin dies mid-send
        # the guard still holds after it restarts. The job is still running while the log
        # changes, so no new send can be submitted in between.
        self._log_send(self._sends.record, job.id, job.sha256, job.name, job.laptop, "maybe_sent")
        try:
            reply = self._cutter.send(data)
        except BridgeError as e:
            if e.code != "maybe_sent":
                self._log_send(self._sends.forget, job.id)
            self._finish(job, error=e)
            return
        except Exception:
            # Unforeseen, so the cutter may hold the mat: the guard keeps holding.
            log.exception("Send %s failed unexpectedly", job.id)
            self._finish(job, error=BridgeError.maybe_sent())
            return
        self._log_send(self._sends.update, job.id, "done")
        self._finish(job, reply=reply)

    @staticmethod
    def _log_send(change: Callable[..., None], job_id: str, *args) -> None:
        try:
            change(job_id, *args)
        except OSError:
            log.exception("Couldn't write the send log for job %s; it's kept in memory", job_id)

    def _run_scan(self, job: Job) -> None:
        try:
            result = self._cutter.scan(job.mat, job.dpi)
        except BridgeError as e:
            self._finish(job, error=e)
            return
        image = self._image(job.id)
        tmp = image.with_name(image.name + ".tmp")
        try:
            self._scans.mkdir(parents=True, exist_ok=True)
            write_png(tmp, result.width, result.height, result.rgb)
            os.replace(tmp, image)
        except OSError:
            log.exception("Couldn't save the image of scan %s", job.id)
            self._remove_quietly(tmp)
            self._finish(job, error=BridgeError.save_failed())
            return
        except BaseException:
            self._remove_quietly(tmp)
            raise
        finally:
            result.rgb = bytearray()  # let the 133 MB go before the next job
        self._finish(job, reply=result.reply_text, width=result.width, height=result.height)

    @staticmethod
    def _remove_quietly(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.exception("Couldn't remove %s", path)

    def _finish(
        self,
        job: Job,
        *,
        reply: str | None = None,
        error: BridgeError | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        with self._lock:
            now = self._clock()
            job.finished_at = now
            if error is None:
                job.state = "done"
                job.cutter_reply = reply
            else:
                job.state = "failed"
                job.error = error.to_body()
                job.cutter_reply = error.extra.get("cutter_reply")
            if width is not None:
                job.width_px, job.height_px = width, height
            if job.kind == "scan":
                self._last_scan_finished = self._monotonic()
