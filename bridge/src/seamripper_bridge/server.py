"""The bridge's HTTP server: the routes in contract/bridge-v1.yaml, on the stdlib's http.server.

Every answer is JSON (or the scan's PNG). A `BridgeError` becomes its status and body; anything
else is logged and answered `502 usb_error`, never a 500 or a traceback.

While a job is queued or running, nothing here touches the cutter: its lock is held for the
whole job, so `GET /v1/cutter` answers from memory instead, using what the last idle read saw.
"""

import json
import logging
import os
import socketserver
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .config import Config
from .cutter import Cutter
from .errors import BridgeError
from .jobs import MAX_FCM, Jobs
from .tokens import Tokens, TokensError

log = logging.getLogger(__name__)

CONTRACT = "1"
NAME_MAX = 80
SCAN_REQUEST_MAX = 64 * 1024
IMAGE_CHUNK = 1024 * 1024
# A refused body is read and thrown away (so the client sees our answer, not a reset) up to
# this, just above the send limit; anything bigger is answered and the connection closed.
DRAIN_MAX = 9 * 1024 * 1024
_DRAIN_CHUNK = 64 * 1024


class _Busy(Exception):
    """A job started while GET /v1/cutter was reading; answer from memory instead."""


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, config: Config, cutter: Cutter, jobs: Jobs, tokens: Tokens):
        self.config = config
        self.cutter = cutter
        self.jobs = jobs
        self.tokens = tokens
        self._seen_lock = threading.Lock()
        self._seen: dict = {"usb": None, "identity": None}
        # Held while GET /v1/cutter reads an idle cutter and while a job is submitted, so no
        # job can start between that GET's busy check and its USB reads.
        self.idle_reads = threading.Lock()
        super().__init__(address, Handler)

    def server_bind(self):
        # HTTPServer.server_bind looks up the host's full name, which can stall for seconds.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name, self.server_port = host, port

    def remember(self, **facts) -> None:
        with self._seen_lock:
            self._seen.update(facts)

    def seen(self) -> dict:
        with self._seen_lock:
            return dict(self._seen)


def make_server(
    config: Config,
    cutter: Cutter,
    jobs: Jobs,
    tokens: Tokens,
    host: str = "0.0.0.0",
    port: int | None = None,
) -> ThreadingHTTPServer:
    return BridgeServer((host, config.port if port is None else port), config, cutter, jobs, tokens)


def _clean_name(raw: str | None) -> str:
    """The Seamripper-Name label: percent-decoded UTF-8, no control characters, at most 80."""
    if raw is None:
        return ""
    try:
        # http.server reads headers as Latin-1; undo that for a client that sent raw UTF-8.
        raw = raw.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass
    name = unquote(raw, errors="replace")
    name = "".join(c for c in name if unicodedata.category(c) != "Cc").strip()
    return name[:NAME_MAX].rstrip()


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _split(target: str) -> tuple[str, str]:
    """The request target's path and query; a target urlsplit can't parse is all path."""
    try:
        url = urlsplit(target)
    except ValueError:
        return target, ""
    return url.path, url.query


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    server_version = f"seamripper-bridge/{__version__}"
    protocol_version = "HTTP/1.1"
    timeout = 60

    def version_string(self) -> str:
        return self.server_version  # without the Python version

    # Every method goes to one dispatcher, so an unknown one is a JSON 404, not stdlib's 501.
    def __getattr__(self, name: str):
        if name.startswith("do_"):
            return self._handle
        raise AttributeError(name)

    # Plumbing

    def _handle(self) -> None:
        self._laptop: str | None = None
        self._responded = False
        self._unread = 0
        self._length: int | None = None
        try:
            try:
                self._read_length()
                self._route()
            except BridgeError as e:
                self._answer_error(e.status, e.to_body())
            except (BrokenPipeError, ConnectionResetError):
                raise
            except Exception:
                log.exception("Unexpected error answering %s %s", self.command, self._path_only())
                self._answer_error(502, BridgeError.usb_error().to_body())
            self._drain()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # the laptop hung up; nothing more to say

    def _answer_error(self, status: int, body: dict) -> None:
        if self._responded:
            # Too late for a JSON error (the image's headers are out): end the connection.
            self.close_connection = True
            return
        self._send_json(status, body)

    def _read_length(self) -> None:
        raw = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True  # a body we won't read; don't reuse the connection
        if raw is None:
            return
        try:
            length = int(raw.strip())
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            return
        self._length = length
        self._unread = length

    def _drain(self) -> None:
        """Throw away any body we didn't read, so the client can finish sending and read us."""
        if not self._unread:
            return
        self.close_connection = True
        if self._unread > DRAIN_MAX:
            return
        try:
            while self._unread > 0:
                chunk = self.rfile.read(min(self._unread, _DRAIN_CHUNK))
                if not chunk:
                    break
                self._unread -= len(chunk)
        except OSError:
            pass

    def _read_body(self, limit: int) -> bytes:
        if self._length is None:
            raise BridgeError.bad_request("bobbin needs the request's Content-Length.")
        if self._length > limit:
            raise BridgeError.bad_request("That request is too big.")
        try:
            data = self.rfile.read(self._length)
        except TimeoutError:
            data = b""
        self._unread = 0
        if len(data) != self._length:
            self.close_connection = True
            raise BridgeError.bad_request("The request ended before all of it arrived.")
        return data

    def _send_json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if self.close_connection or self._unread:
            self.send_header("Connection", "close")
        self.end_headers()
        self._responded = True
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        # Requests http.server can't parse at all (its 400, 414, 431, 505...): answer 400
        # bad_request in the contract's error shape, so status and code always agree.
        self.close_connection = True
        self._laptop = None
        self._unread = 0
        if code == 404:
            self._send_json(404, BridgeError.not_found().to_body())
            return
        self._send_json(
            400, {"error": "bad_request", "message": "bobbin couldn't read that request."}
        )

    def handle_expect_100(self) -> bool:
        # No "100 Continue": a client that waits for it gets our 401 or 413 before uploading,
        # and one that's allowed sends its body after its own short wait.
        return True

    def _path_only(self) -> str:
        return _printable(_split(getattr(self, "path", ""))[0])

    def log_request(self, code="-", size="-"):
        status = getattr(code, "value", code)
        method = _printable(getattr(self, "command", None) or "-")
        laptop = getattr(self, "_laptop", None) or "-"
        log.info("%s %s %s %s", method, self._path_only(), status, laptop)

    def log_message(self, format, *args):
        log.warning("%s: %s", self.client_address[0], _printable(format % args))

    # Routing

    def _route(self) -> None:
        path, query = _split(self.path)
        parts = path.split("/")[1:]  # "/v1/sends/x" -> ["v1", "sends", "x"]
        method = self.command
        if method == "GET" and parts == ["v1", "health"]:
            self._send_json(200, {"server_version": __version__, "contract": CONTRACT})
            return
        self._authenticate()
        if parts[:1] != ["v1"] or "" in parts:
            raise BridgeError.not_found()
        route = parts[1:]
        if method == "GET" and route == ["cutter"]:
            self._send_json(200, self._cutter_status())
        elif method == "POST" and route == ["sends"]:
            self._create_send(query)
        elif method == "POST" and route == ["scans"]:
            self._create_scan()
        elif method == "GET" and len(route) == 2 and route[0] in ("sends", "scans"):
            self._send_json(200, self._job(route[0][:-1], route[1]).to_json())
        elif method == "GET" and len(route) == 3 and route[0] == "scans" and route[2] == "image":
            self._send_image(route[1])
        else:
            raise BridgeError.not_found()

    def _authenticate(self) -> None:
        scheme, _, token = self.headers.get("Authorization", "").strip().partition(" ")
        token = token.strip()
        laptop = None
        if scheme.lower() == "bearer" and token:
            try:
                laptop = self.server.tokens.who(token)
            except (TokensError, OSError) as e:
                log.error("Can't check laptop tokens: %s", e)
        if laptop is None:
            raise BridgeError.unauthorized()
        self._laptop = laptop

    # Routes

    def _cutter_status(self) -> dict:
        server = self.server
        enabled = server.config.enabled
        jobs = server.jobs
        body = {
            "connected": False,
            "usb": None,
            "identity": None,
            "ready": None,
            "ready_raw": None,
            "busy": False,
        }

        def read(fn):
            # Never wait on the cutter's lock behind a job: check before every read.
            if jobs.busy():
                raise _Busy
            return fn()

        try:
            with server.idle_reads:
                if not read(server.cutter.connected):
                    server.remember(usb=None, identity=None)
                    return body
                usb = read(server.cutter.usb_info)
                server.remember(usb=usb)
                identity = None
                if "identify" in enabled:
                    identity = read(server.cutter.identify)
                    server.remember(identity=identity)
                ready = raw = None
                if "ready" in enabled:
                    raw = read(server.cutter.ready_byte)
                    ready = raw in server.config.ready_values
            body.update(connected=True, usb=usb, identity=identity, ready=ready, ready_raw=raw)
            return body
        except _Busy:
            seen = server.seen()
            # A job is only accepted while the cutter is connected.
            body.update(
                connected=True,
                usb=seen["usb"],
                identity=seen["identity"] if "identify" in enabled else None,
                busy=True,
            )
            return body
        except BridgeError as e:
            if e.code != "cutter_absent":
                raise
            server.remember(usb=None, identity=None)
            return body

    def _create_send(self, query: str) -> None:
        if self._length is None:
            raise BridgeError.bad_request("bobbin needs the request's Content-Length.")
        if self._length > MAX_FCM:
            raise BridgeError.too_large()
        name = _clean_name(self.headers.get("Seamripper-Name"))
        if not name:
            raise BridgeError.bad_request("Give the cut file a name in the Seamripper-Name header.")
        force = parse_qs(query).get("force", [""])[-1].lower() == "true"
        data = self._read_body(MAX_FCM)
        with self.server.idle_reads:
            job = self.server.jobs.submit_send(data, name, self._laptop, force)
        self._send_json(202, job.to_json())

    def _create_scan(self) -> None:
        data = self._read_body(SCAN_REQUEST_MAX)
        try:
            request = json.loads(data)
        except (ValueError, RecursionError):
            raise BridgeError.bad_request("The scan request must be JSON naming a mat.") from None
        if not isinstance(request, dict) or not isinstance(request.get("mat"), str):
            raise BridgeError.bad_request("The scan request must be JSON naming a mat.")
        dpi = request.get("dpi", 300)
        if not isinstance(dpi, int) or isinstance(dpi, bool):
            raise BridgeError.bad_request("That scan resolution isn't available.")
        with self.server.idle_reads:
            job = self.server.jobs.submit_scan(request["mat"], dpi, self._laptop)
        self._send_json(202, job.to_json())

    def _job(self, kind: str, job_id: str):
        job = self.server.jobs.get(job_id)
        if job.kind != kind:
            raise BridgeError.not_found()
        return job

    def _send_image(self, job_id: str) -> None:
        path = self.server.jobs.image_path(job_id)
        try:
            with open(path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                self._responded = True
                while chunk := f.read(IMAGE_CHUNK):
                    self.wfile.write(chunk)
        except FileNotFoundError:
            raise BridgeError.not_found() from None
