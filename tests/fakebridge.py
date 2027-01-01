"""An in-process fake of the cutter bridge on bobbin, for testing the Mac side.

Every JSON body it sends is checked against contract/bridge-v1.yaml first, so the fake can't
drift from the contract. A contract fault is kept and raised again when the `with` block ends.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, unquote, urlsplit

import checker

CHUNK = 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
DPIS = (100, 150, 200, 300, 400)
MATS = ("12x12", "12x24")

ROUTES = [
    ("GET", re.compile(r"^/v1/health$"), "/v1/health"),
    ("GET", re.compile(r"^/v1/cutter$"), "/v1/cutter"),
    ("POST", re.compile(r"^/v1/sends$"), "/v1/sends"),
    ("GET", re.compile(r"^/v1/sends/(?P<id>[^/]+)$"), "/v1/sends/{id}"),
    ("POST", re.compile(r"^/v1/scans$"), "/v1/scans"),
    ("GET", re.compile(r"^/v1/scans/(?P<id>[^/]+)$"), "/v1/scans/{id}"),
    ("GET", re.compile(r"^/v1/scans/(?P<id>[^/]+)/image$"), "/v1/scans/{id}/image"),
]

READY_CUTTER = {
    "connected": True,
    "usb": {
        "vendor_id": "04f9",
        "product_id": "2050",
        "product": "ScanNCut SDX125e",
        "serial": "FAKE0001",
    },
    "identity": {"a1": "SDX125", "firmware": "1.10", "a3": "0", "a4": "0"},
    "ready": True,
    "ready_raw": 1,
    "busy": False,
}


def error_body(code: str, message: str, **extra) -> dict:
    return {"error": code, "message": message, **extra}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeBridge:
    """Run with `with FakeBridge() as bridge:`; point a client at `bridge.url`, `bridge.token`."""

    def __init__(self) -> None:
        self.token = "fake-token-" + secrets.token_hex(4)
        self.laptop = "test"
        self.cutter: dict = json.loads(json.dumps(READY_CUTTER))
        self.errors: dict[str, list[tuple[int, dict]]] = {}
        # Replies that aren't the contract's JSON at all (to test the client's handling of a
        # broken bridge or a proxy in the way), sent as-is: route key -> [(status, bytes)].
        self.raw: dict[str, list[tuple[int, bytes]]] = {}
        self.polls_until_done = 0
        self.fail_with: dict | None = None
        self.image = b"\x89PNG\r\n\x1a\nfake image"
        # Promise the whole image's Content-Length, send only this many bytes, then hang up.
        self.image_cut_at: int | None = None
        self.scan_size = (4672, 9507)
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.jobs: dict[str, dict] = {}
        self.faults: list[AssertionError] = []
        self._polls: dict[str, int] = {}
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        assert self._server is not None, "FakeBridge isn't running"
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> Self:
        bridge = self

        class Handler(_Handler):
            fake = bridge

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
        if self.faults and exc[0] is None:
            raise self.faults[0]

    # The bridge's behaviour, one method per route. Each returns (status, body).

    def get_health(self, request) -> tuple[int, dict]:
        return 200, {"server_version": "fake", "contract": "1"}

    def get_cutter(self, request) -> tuple[int, dict]:
        return 200, self.cutter

    def post_sends(self, request) -> tuple[int, dict]:
        data = request.body
        if "seamripper-name" not in request.headers:
            return 400, error_body("bad_request", "A send needs a Seamripper-Name header.")
        if len(data) > MAX_FILE:
            return 413, error_body("too_large", "That cut file is too big to send (over 8 MB).")
        if not data.startswith(b"#FCM"):
            return 400, error_body("bad_file", "That isn't a ScanNCut cut file (.fcm).")
        job = self._new_job("send")
        job.update(
            name=unquote(request.headers["seamripper-name"]),
            bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )
        return 202, job

    def post_scans(self, request) -> tuple[int, dict]:
        try:
            asked = json.loads(request.body)
        except ValueError:
            asked = None
        if not isinstance(asked, dict):
            return 400, error_body("bad_request", "That request isn't a scan request.")
        if asked.get("mat") not in MATS:
            return 400, error_body("unknown_mat", "There are no scan settings for that mat.")
        dpi = asked.get("dpi", 300)
        if dpi not in DPIS:
            return 400, error_body("bad_request", "That dpi isn't one the cutter can scan at.")
        job = self._new_job("scan")
        job.update(mat=asked["mat"], dpi=dpi, width_px=None, height_px=None)
        return 202, job

    def get_job(self, request) -> tuple[int, dict]:
        job = self.jobs.get(request.params["id"])
        if job is None or job["kind"] != request.template.split("/")[2][:-1]:
            return 404, error_body("not_found", "There's no such job.")
        self._advance(job)
        return 200, job

    def get_image(self, request) -> tuple[int, dict | None]:
        job = self.jobs.get(request.params["id"])
        if job is None or job["kind"] != "scan":
            return 404, error_body("not_found", "There's no such job.")
        if job["state"] != "done":
            return 409, error_body("not_ready", "That scan isn't finished yet.")
        return 200, None

    def _new_job(self, kind: str) -> dict:
        with self._lock:
            job_id = f"{kind}-{len(self.jobs) + 1}"
            job = {
                "id": job_id,
                "kind": kind,
                "state": "queued",
                "laptop": self.laptop,
                "created_at": _now(),
                "started_at": None,
                "finished_at": None,
                "error": None,
                "cutter_reply": None,
            }
            self.jobs[job_id] = job
            self._polls[job_id] = 0
        return job

    def _advance(self, job: dict) -> None:
        """One poll: `running` polls_until_done times, then `done` (or `failed`)."""
        if job["state"] in ("done", "failed"):
            return
        with self._lock:
            self._polls[job["id"]] += 1
            polls = self._polls[job["id"]]
        job["started_at"] = job["started_at"] or _now()
        if polls <= self.polls_until_done:
            job["state"] = "running"
            return
        job["finished_at"] = _now()
        if self.fail_with is not None:
            job["state"] = "failed"
            job["error"] = dict(self.fail_with)
            job["cutter_reply"] = self.fail_with.get("cutter_reply")
            return
        job["state"] = "done"
        if job["kind"] == "scan":
            job["width_px"], job["height_px"] = self.scan_size


class _Request:
    def __init__(self, template: str, params: dict, headers: dict, body: bytes, query: dict):
        self.template = template
        self.params = params
        self.headers = headers
        self.body = body
        self.query = query


class _Handler(BaseHTTPRequestHandler):
    fake: FakeBridge
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args) -> None:
        pass

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def _handle(self, method: str) -> None:
        fake = self.fake
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        headers = {key.lower(): value for key, value in self.headers.items()}
        fake.requests.append((method, self.path, headers, body))

        split = urlsplit(self.path)
        for route_method, pattern, template in ROUTES:
            match = pattern.match(split.path)
            if route_method == method and match:
                break
        else:
            # Not a contract path, so check the body against an operation that lists 404.
            reply = error_body("not_found", "No such path.")
            try:
                checker.check_response("GET", "/v1/sends/{id}", 404, reply)
            except AssertionError as fault:
                fake.faults.append(fault)
                self._reply_raw(500, b"contract fault in the fake bridge")
                return
            self._reply_raw(404, json.dumps(reply).encode(), "application/json")
            return

        raw = fake.raw.get(f"{method} {template}")
        if raw:
            status, data = raw.pop(0)
            self._reply_raw(status, data)
            return

        try:
            status, reply = self._dispatch(method, template, match.groupdict(), headers, body)
            checker.check_response(method, template, status, reply)
        except AssertionError as fault:
            fake.faults.append(fault)
            self._reply_raw(500, b"contract fault in the fake bridge")
            return

        if status == 200 and template == "/v1/scans/{id}/image":
            self._reply_image()
        else:
            self._reply_raw(status, json.dumps(reply).encode(), "application/json")

    def _dispatch(self, method, template, params, headers, body) -> tuple[int, dict | None]:
        fake = self.fake
        token_ok = headers.get("authorization") == f"Bearer {fake.token}"
        if template != "/v1/health" and not token_ok:
            return 401, error_body("unauthorized", "bobbin didn't accept this laptop's token.")
        queued = fake.errors.get(f"{method} {template}")
        if queued:
            return queued.pop(0)
        request = _Request(template, params, headers, body, parse_qs(urlsplit(self.path).query))
        handler = {
            "/v1/health": fake.get_health,
            "/v1/cutter": fake.get_cutter,
            "/v1/sends": fake.post_sends,
            "/v1/sends/{id}": fake.get_job,
            "/v1/scans": fake.post_scans,
            "/v1/scans/{id}": fake.get_job,
            "/v1/scans/{id}/image": fake.get_image,
        }[template]
        return handler(request)

    def _reply_raw(self, status: int, data: bytes, content_type: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _reply_image(self) -> None:
        image = memoryview(self.fake.image)
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(image)))
        self.end_headers()
        if self.fake.image_cut_at is not None:
            self.wfile.write(image[: self.fake.image_cut_at])
            self.wfile.flush()
            self.close_connection = True
            return
        for start in range(0, len(image), CHUNK):
            self.wfile.write(image[start : start + CHUNK])
