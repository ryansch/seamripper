import http.client
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import checker
import pytest
from seamripper_bridge import __version__
from seamripper_bridge.config import Config
from seamripper_bridge.cutter import Cutter
from seamripper_bridge.fakecutter import FakeCutter
from seamripper_bridge.jobs import Jobs
from seamripper_bridge.sends import SendLog
from seamripper_bridge.server import make_server
from seamripper_bridge.tokens import Tokens

FCM = b"#FCM" + b"x" * 100
ALL = frozenset({"identify", "ready", "send", "scan"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class GatedCutter(FakeCutter):
    """A fake cutter whose replies wait for `gate`, so a job holds the cutter's lock."""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()
        self.waiting = threading.Event()

    def bulk_in(self, timeout_s):
        if not self.gate.is_set():
            self.waiting.set()
            self.gate.wait()
        return super().bulk_in(timeout_s)


class Bridge:
    def __init__(self, tmp_path, enabled=ALL):
        self.fake = GatedCutter()
        self.cutter = Cutter(self.fake, frozenset({1}))
        self.config = Config(state_dir=tmp_path, enabled=enabled, tokens=tmp_path / "tokens.toml")
        self.tokens = Tokens(self.config.tokens)
        self.token = self.tokens.add("ryan")
        self.sends = SendLog(tmp_path / "sends.json")
        self.jobs = Jobs(self.cutter, self.config, self.sends)
        self.jobs.start()
        self.server = make_server(
            self.config, self.cutter, self.jobs, self.tokens, host="127.0.0.1", port=0
        )
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def close(self):
        self.fake.gate.set()
        self.server.shutdown()
        self.server.server_close()
        self.jobs.stop()

    def request(self, method, path, body=None, headers=None, token=True, raw=False):
        headers = dict(headers or {})
        if token is True:
            headers["Authorization"] = f"Bearer {self.token}"
        elif token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status, data, resp_headers = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            status, data, resp_headers = e.code, e.read(), e.headers
        if raw:
            return status, data, resp_headers
        return status, json.loads(data)

    def send(self, body=FCM, name="goose 15in mat 2", query=""):
        headers = {"Content-Type": "application/octet-stream"}
        if name is not None:
            headers["Seamripper-Name"] = urllib.parse.quote(name)
        return self.request("POST", "/v1/sends" + query, body, headers)

    def scan(self, body):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        return self.request("POST", "/v1/scans", body, {"Content-Type": "application/json"})

    def wait(self, kind, job_id, state="done"):
        path = f"/v1/{kind}s/{job_id}"
        deadline = time.monotonic() + 10
        while True:
            status, body = self.request("GET", path)
            check("GET", f"/v1/{kind}s/{{id}}", status, body)
            if body["state"] in ("done", "failed"):
                assert body["state"] == state, body
                return body
            assert time.monotonic() < deadline, body
            time.sleep(0.01)


def check(method, template, status, body):
    checker.check_response(method, template, status, body)


@pytest.fixture
def bridge(tmp_path):
    b = Bridge(tmp_path)
    yield b
    b.close()


def test_health_needs_no_token(bridge):
    status, body = bridge.request("GET", "/v1/health", token=False)
    check("GET", "/v1/health", status, body)
    assert status == 200
    assert body == {"server_version": __version__, "contract": "1"}


def test_server_header_names_the_bridge(bridge):
    _, _, headers = bridge.request("GET", "/v1/health", token=False, raw=True)
    assert headers["Server"] == f"seamripper-bridge/{__version__}"


def test_cutter_needs_a_known_token(bridge):
    for token in (False, "not-a-token"):
        status, body = bridge.request("GET", "/v1/cutter", token=token)
        check("GET", "/v1/cutter", status, body)
        assert status == 401
        assert body == {
            "error": "unauthorized",
            "message": "bobbin didn't accept this laptop's token.",
        }


def test_only_bearer_tokens_count(bridge):
    status, body = bridge.request(
        "GET", "/v1/cutter", token=False, headers={"Authorization": f"Basic {bridge.token}"}
    )
    check("GET", "/v1/cutter", status, body)
    assert (status, body["error"]) == (401, "unauthorized")


def test_a_broken_tokens_file_is_unauthorized_not_a_crash(bridge, caplog):
    bridge.config.tokens.write_text("[laptops\n")
    with caplog.at_level(logging.ERROR):
        status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert status == 401
    assert "Can't read" in caplog.text


def test_an_unreadable_tokens_file_is_unauthorized(bridge, monkeypatch):
    def unreadable(token):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(bridge.tokens, "who", unreadable)
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert status == 401
    assert body["error"] == "unauthorized"


def test_a_token_added_while_running_is_accepted(bridge):
    token = bridge.tokens.add("kate")
    status, body = bridge.request("GET", "/v1/cutter", token=token)
    check("GET", "/v1/cutter", status, body)
    assert status == 200


def test_cutter_with_everything_enabled(bridge):
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert status == 200
    assert body["connected"] is True
    assert body["usb"]["product"] == "Brother ScanNCut Machine"
    assert body["identity"]["firmware"] == "1.87"
    assert body["ready"] is True
    assert body["ready_raw"] == 1
    assert body["busy"] is False


def test_cutter_not_on_home(bridge):
    bridge.fake.ready_byte = 0
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert (body["ready"], body["ready_raw"]) == (False, 0)


def test_cutter_with_identify_and_ready_off(tmp_path):
    b = Bridge(tmp_path, enabled=frozenset())
    try:
        status, body = b.request("GET", "/v1/cutter")
        check("GET", "/v1/cutter", status, body)
        assert body["connected"] is True
        assert body["usb"] is not None
        assert body["identity"] is None
        assert body["ready"] is None
        assert body["ready_raw"] is None
    finally:
        b.close()


def test_cutter_absent(bridge):
    bridge.fake.absent = True
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert status == 200
    assert body == {
        "connected": False,
        "usb": None,
        "identity": None,
        "ready": None,
        "ready_raw": None,
        "busy": False,
    }


def test_cutter_unplugged_during_the_reads(bridge, monkeypatch):
    def identify():
        bridge.fake.absent = True
        return Cutter.identify(bridge.cutter)

    monkeypatch.setattr(bridge.cutter, "identify", identify)
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert body["connected"] is False
    assert body["usb"] is None and body["identity"] is None


def test_cutter_unplugged_during_the_ready_read(bridge, monkeypatch):
    def ready_byte():
        bridge.fake.absent = True
        return Cutter.ready_byte(bridge.cutter)

    monkeypatch.setattr(bridge.cutter, "ready_byte", ready_byte)
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert body == {
        "connected": False,
        "usb": None,
        "identity": None,
        "ready": None,
        "ready_raw": None,
        "busy": False,
    }


def hold_a_job(bridge):
    """Start a send that holds the cutter's lock until the gate opens."""
    bridge.fake.gate.clear()
    status, job = bridge.send()
    assert status == 202
    assert bridge.fake.waiting.wait(5)
    return job


def test_cutter_answers_at_once_while_a_job_runs(bridge):
    bridge.request("GET", "/v1/cutter")  # an idle read fills the cache
    job = hold_a_job(bridge)
    started = time.monotonic()
    status, body = bridge.request("GET", "/v1/cutter")
    assert time.monotonic() - started < 2
    check("GET", "/v1/cutter", status, body)
    assert body["busy"] is True
    assert body["connected"] is True
    assert body["ready"] is None and body["ready_raw"] is None
    assert body["identity"]["firmware"] == "1.87"
    assert body["usb"]["product"] == "Brother ScanNCut Machine"
    bridge.fake.gate.set()
    bridge.wait("send", job["id"])


def test_cutter_while_busy_with_nothing_cached(bridge):
    job = hold_a_job(bridge)
    status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert body["busy"] is True and body["connected"] is True
    assert body["usb"] is None and body["identity"] is None
    bridge.fake.gate.set()
    bridge.wait("send", job["id"])


def test_busy_while_a_job_runs(bridge):
    job = hold_a_job(bridge)
    status, body = bridge.send(b"#FCM other")
    check("POST", "/v1/sends", status, body)
    assert status == 409
    assert body["error"] == "cutter_busy"
    assert body["message"] == "The cutter is busy with a send started from ryan's laptop."
    bridge.fake.gate.set()
    bridge.wait("send", job["id"])


def test_send_then_already_sent_then_forced(bridge):
    status, job = bridge.send()
    check("POST", "/v1/sends", status, job)
    assert status == 202
    assert job["laptop"] == "ryan"
    assert job["name"] == "goose 15in mat 2"
    done = bridge.wait("send", job["id"])
    assert bridge.fake.received == [FCM]
    assert done["bytes"] == len(FCM)

    status, body = bridge.send()
    check("POST", "/v1/sends", status, body)
    assert status == 409
    assert body["error"] == "already_sent"
    assert body["earlier_job_id"] == job["id"]

    status, forced = bridge.send(query="?force=true")
    check("POST", "/v1/sends", status, forced)
    assert status == 202
    bridge.wait("send", forced["id"])
    assert bridge.fake.received == [FCM, FCM]


def test_send_refusals(bridge):
    status, body = bridge.send(b"hello")
    check("POST", "/v1/sends", status, body)
    assert (status, body["error"]) == (400, "bad_file")

    for name in (None, "", "\r\n\t"):
        status, body = bridge.send(name=name)
        check("POST", "/v1/sends", status, body)
        assert (status, body["error"]) == (400, "bad_request")
    assert bridge.fake.received == []


def test_too_large_is_refused_before_reading(bridge):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
    try:
        conn.putrequest("POST", "/v1/sends")
        conn.putheader("Authorization", f"Bearer {bridge.token}")
        conn.putheader("Seamripper-Name", "big")
        conn.putheader("Content-Length", str(9 * 1024 * 1024))
        conn.endheaders()
        resp = conn.getresponse()
        body = json.loads(resp.read())
    finally:
        conn.close()
    check("POST", "/v1/sends", resp.status, body)
    assert (resp.status, body["error"]) == (413, "too_large")


def test_too_large_with_the_whole_body_sent(bridge):
    # Over the 8 MiB limit but within the 9 MiB the server reads and throws away.
    status, body = bridge.send(b"#FCM" + b"x" * (8 * 1024 * 1024))
    check("POST", "/v1/sends", status, body)
    assert (status, body["error"]) == (413, "too_large")


def test_send_without_a_length_is_a_bad_request(bridge):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
    try:
        conn.putrequest("POST", "/v1/sends", skip_accept_encoding=True)
        conn.putheader("Authorization", f"Bearer {bridge.token}")
        conn.putheader("Seamripper-Name", "x")
        conn.endheaders()
        resp = conn.getresponse()
        body = json.loads(resp.read())
    finally:
        conn.close()
    check("POST", "/v1/sends", resp.status, body)
    assert (resp.status, body["error"]) == (400, "bad_request")


def test_send_name_is_decoded_cleaned_and_cut_to_80(bridge):
    status, job = bridge.send(name="Kate’s\x07 mat " + "é" * 100)
    check("POST", "/v1/sends", status, job)
    assert status == 202
    assert job["name"] == ("Kate’s mat " + "é" * 100)[:80]
    assert len(job["name"]) == 80
    bridge.wait("send", job["id"])


def test_scan_then_image(bridge):
    status, job = bridge.scan({"mat": "12x12", "dpi": 200})
    check("POST", "/v1/scans", status, job)
    assert status == 202
    assert (job["mat"], job["dpi"]) == ("12x12", 200)
    done = bridge.wait("scan", job["id"])
    assert done["width_px"] == 2336

    status, data, headers = bridge.request("GET", f"/v1/scans/{job['id']}/image", raw=True)
    check("GET", "/v1/scans/{id}/image", status, None)
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    assert data.startswith(PNG_SIGNATURE)
    path = bridge.config.state_dir / "scans" / f"{job['id']}.png"
    assert int(headers["Content-Length"]) == len(data) == path.stat().st_size
    assert data == path.read_bytes()


def test_scan_dpi_defaults_to_300(bridge):
    status, job = bridge.scan({"mat": "12x12"})
    check("POST", "/v1/scans", status, job)
    assert status == 202
    assert job["dpi"] == 300
    bridge.wait("scan", job["id"])


def test_image_before_the_scan_is_done(bridge):
    bridge.fake.gate.clear()
    status, job = bridge.scan({"mat": "12x12", "dpi": 100})
    assert status == 202
    assert bridge.fake.waiting.wait(5)
    status, body = bridge.request("GET", f"/v1/scans/{job['id']}/image")
    check("GET", "/v1/scans/{id}/image", status, body)
    assert (status, body["error"]) == (409, "not_ready")
    bridge.fake.gate.set()
    bridge.wait("scan", job["id"])


def test_image_gone_from_disk_is_not_found(bridge):
    status, job = bridge.scan({"mat": "12x12", "dpi": 100})
    bridge.wait("scan", job["id"])
    (bridge.config.state_dir / "scans" / f"{job['id']}.png").unlink()
    status, body = bridge.request("GET", f"/v1/scans/{job['id']}/image")
    check("GET", "/v1/scans/{id}/image", status, body)
    assert status == 404


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"mat": "8x8"}, "unknown_mat"),
        ({"mat": "12x12", "dpi": 600}, "bad_request"),
        ({"mat": "12x12", "dpi": 0}, "bad_request"),
        ({"mat": "12x12", "dpi": -1}, "bad_request"),
        ({"mat": "12x12", "dpi": 123}, "bad_request"),
        ({"mat": "12x12", "dpi": True}, "bad_request"),
        ({"mat": "12x12", "dpi": "300"}, "bad_request"),
        ({"mat": ["12x12"]}, "bad_request"),
        ({"dpi": 300}, "bad_request"),
        (["12x12"], "bad_request"),
        (b"not json", "bad_request"),
        (b"", "bad_request"),
        (b"\xff\xfe", "bad_request"),
    ],
)
def test_scan_refusals(bridge, body, code):
    status, reply = bridge.scan(body)
    check("POST", "/v1/scans", status, reply)
    assert (status, reply["error"]) == (400, code)


def test_jobs_of_the_other_kind_are_not_found(bridge):
    status, send = bridge.send()
    bridge.wait("send", send["id"])
    status, scan = bridge.scan({"mat": "12x12", "dpi": 100})
    bridge.wait("scan", scan["id"])
    for path in (
        f"/v1/scans/{send['id']}",
        f"/v1/sends/{scan['id']}",
        f"/v1/scans/{send['id']}/image",
    ):
        status, body = bridge.request("GET", path)
        template = "/v1/scans/{id}/image" if path.endswith("/image") else "/v1/sends/{id}"
        check("GET", template, status, body)
        assert (status, body["error"]) == (404, "not_found"), path


def test_unknown_jobs_paths_and_methods(bridge):
    status, body = bridge.request("GET", "/v1/sends/nope")
    check("GET", "/v1/sends/{id}", status, body)
    assert (status, body["error"]) == (404, "not_found")

    for method, path in (
        ("DELETE", "/v1/sends"),
        ("PUT", "/v1/cutter"),
        ("PATCH", "/v1/scans"),
        ("GET", "/v1/sends"),
        ("GET", "/v2/health"),
        ("GET", "/v1/scans/x/image/more"),
        ("POST", "/v1/health"),
    ):
        status, body = bridge.request(method, path)
        # Off-contract routes: check the body as the contract's own 404.
        check("GET", "/v1/sends/{id}", status, body)
        assert (status, body["error"]) == (404, "not_found"), (method, path)


def test_unknown_paths_still_need_a_token(bridge):
    status, body = bridge.request("DELETE", "/v1/sends", token=False)
    check("GET", "/v1/sends/{id}", status, body)
    assert (status, body["error"]) == (401, "unauthorized")


def test_an_unparseable_target_is_still_a_json_answer(bridge):
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as sock:
        sock.sendall(
            f"GET http://[/x HTTP/1.1\r\nAuthorization: Bearer {bridge.token}\r\n"
            "Connection: close\r\n\r\n".encode()
        )
        resp = http.client.HTTPResponse(sock)
        resp.begin()
        body = json.loads(resp.read())
    check("GET", "/v1/sends/{id}", resp.status, body)
    assert (resp.status, body["error"]) == (404, "not_found")


def raw_exchange(bridge, request: bytes):
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as sock:
        sock.sendall(request)
        resp = http.client.HTTPResponse(sock)
        resp.begin()
        return resp.status, json.loads(resp.read())


@pytest.mark.parametrize(
    "request_bytes",
    [
        b"GET /" + b"a" * 70_000 + b" HTTP/1.1\r\n\r\n",  # stdlib: 414
        b"GET /v1/health HTTP/1.1\r\n" + b"X: y\r\n" * 150 + b"\r\n",  # stdlib: 431
        b"GET /v1/health HTTP/2.0\r\n\r\n",  # stdlib: 505
        b"NONSENSE\r\n\r\n",  # stdlib: 400
    ],
)
def test_requests_http_server_rejects_are_bad_requests(bridge, request_bytes):
    status, body = raw_exchange(bridge, request_bytes)
    check("POST", "/v1/sends", status, body)
    assert (status, body["error"]) == (400, "bad_request")


def expect_continue(bridge, headers: str) -> bytes:
    """Send headers with Expect: 100-continue and no body; return the first answer line."""
    with socket.create_connection(("127.0.0.1", bridge.port), timeout=10) as sock:
        sock.sendall(
            (
                "POST /v1/sends HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\n"
                f"Seamripper-Name: big\r\n{headers}\r\n"
            ).encode()
        )
        reader = sock.makefile("rb")
        status_line = reader.readline()
        while reader.readline() not in (b"\r\n", b""):
            pass
        return status_line


def test_expect_continue_gets_the_refusal_before_the_upload(bridge):
    line = expect_continue(bridge, f"Content-Length: {9 * 1024 * 1024}\r\n")
    assert line.startswith(b"HTTP/1.1 401 "), line
    line = expect_continue(
        bridge,
        f"Authorization: Bearer {bridge.token}\r\nContent-Length: {9 * 1024 * 1024}\r\n",
    )
    assert line.startswith(b"HTTP/1.1 413 "), line


def test_head_gets_no_body(bridge):
    conn = http.client.HTTPConnection("127.0.0.1", bridge.port, timeout=10)
    try:
        conn.request("HEAD", "/v1/health", headers={"Authorization": f"Bearer {bridge.token}"})
        resp = conn.getresponse()
        assert resp.status == 404
        assert resp.read() == b""
    finally:
        conn.close()


def test_unexpected_errors_are_usb_error_not_500(bridge, monkeypatch, caplog):
    def boom():
        raise RuntimeError("something odd")

    monkeypatch.setattr(bridge.cutter, "usb_info", boom)
    with caplog.at_level(logging.ERROR):
        status, body = bridge.request("GET", "/v1/cutter")
    check("GET", "/v1/cutter", status, body)
    assert status == 502
    assert body == {
        "error": "usb_error",
        "message": "The cutter stopped answering. Switch it off and on, then try again.",
    }
    assert "something odd" in caplog.text


def test_log_lines_name_the_laptop_never_the_token(bridge, caplog):
    with caplog.at_level(logging.INFO, logger="seamripper_bridge.server"):
        bridge.request("GET", "/v1/cutter")
        bridge.send()
        bridge.request("GET", "/v1/cutter", token="wrong-token")
    lines = [r.getMessage() for r in caplog.records if r.name == "seamripper_bridge.server"]
    assert any(line == "GET /v1/cutter 200 ryan" for line in lines), lines
    assert any(line == "POST /v1/sends 202 ryan" for line in lines), lines
    assert any(line == "GET /v1/cutter 401 -" for line in lines), lines
    assert bridge.token not in caplog.text
    assert "wrong-token" not in caplog.text
    assert "#FCM" not in caplog.text
