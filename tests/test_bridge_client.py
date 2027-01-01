import hashlib
import json
import tracemalloc
import urllib.error
from urllib.parse import quote, unquote

import fakebridge
import pytest
from fakebridge import FakeBridge, error_body

from seamripper import bridge_client
from seamripper.bridge_client import BridgeClient, BridgeError

FCM = b"#FCM0001 a small fake cut file"


@pytest.fixture
def bridge():
    with FakeBridge() as fake:
        yield fake


@pytest.fixture
def client(bridge):
    return BridgeClient(bridge.url, bridge.token)


def test_health_needs_no_token(bridge):
    assert BridgeClient(bridge.url, None).health()["contract"] == "1"
    assert "authorization" not in bridge.requests[-1][2]


def test_cutter_returns_the_body(bridge, client):
    bridge.cutter["ready"] = False
    bridge.cutter["ready_raw"] = 7
    assert client.cutter() == bridge.cutter


def test_token_header_is_sent(bridge, client):
    client.cutter()
    method, path, headers, _ = bridge.requests[-1]
    assert (method, path) == ("GET", "/v1/cutter")
    assert headers["authorization"] == f"Bearer {bridge.token}"


def test_trailing_slash_on_base_url_is_fine(bridge):
    BridgeClient(bridge.url + "/", bridge.token).cutter()
    assert bridge.requests[-1][1] == "/v1/cutter"


def test_start_send_sends_raw_bytes_and_the_name(bridge, client):
    job = client.start_send(FCM, "goose 15in mat 2")
    method, path, headers, body = bridge.requests[-1]
    assert (method, path) == ("POST", "/v1/sends")
    assert body == FCM
    assert headers["seamripper-name"] == "goose%2015in%20mat%202"
    assert job["name"] == "goose 15in mat 2"
    assert headers["content-type"] == "application/octet-stream"
    assert job["kind"] == "send"
    assert job["sha256"] == hashlib.sha256(FCM).hexdigest()


def test_start_send_forces_only_when_asked(bridge, client):
    client.start_send(FCM, "mat 1", force=True)
    assert bridge.requests[-1][1] == "/v1/sends?force=true"
    client.start_send(FCM, "mat 1")
    assert bridge.requests[-1][1] == "/v1/sends"


def test_start_scan_posts_json(bridge, client):
    job = client.start_scan("12x24", dpi=200)
    method, path, headers, body = bridge.requests[-1]
    assert json.loads(body) == {"mat": "12x24", "dpi": 200}
    assert (method, path) == ("POST", "/v1/scans")
    assert headers["content-type"] == "application/json"
    assert job["mat"] == "12x24"
    assert job["dpi"] == 200
    assert client.start_scan("12x12")["dpi"] == 300


def test_job_follows_a_job(bridge, client):
    job = client.start_send(FCM, "mat 1")
    assert client.job("send", job["id"])["id"] == job["id"]
    assert bridge.requests[-1][1] == f"/v1/sends/{job['id']}"


def test_wait_returns_the_done_job(bridge, client):
    bridge.polls_until_done = 3
    seen = []
    job = client.start_send(FCM, "mat 1")
    done = client.wait(job, timeout_s=10, poll_s=0, on_poll=seen.append)
    assert done["state"] == "done"
    assert done["id"] == job["id"]
    assert [j["state"] for j in seen] == ["running", "running", "running", "done"]


def test_wait_raises_the_jobs_error(bridge, client):
    bridge.fail_with = error_body(
        "maybe_sent",
        "The cutter may have received that mat. Check its screen before sending it again.",
    )
    job = client.start_send(FCM, "mat 1")
    with pytest.raises(BridgeError) as caught:
        client.wait(job, timeout_s=10, poll_s=0)
    assert caught.value.code == "maybe_sent"
    assert caught.value.message.startswith("The cutter may have received that mat.")
    assert str(caught.value) == caught.value.message


def test_wait_keeps_the_cutter_reply(bridge, client):
    bridge.fail_with = error_body(
        "cutter_said_no", "The cutter refused that: NACK.", cutter_reply="NACK"
    )
    job = client.start_send(FCM, "mat 1")
    with pytest.raises(BridgeError) as caught:
        client.wait(job, timeout_s=10, poll_s=0)
    assert caught.value.code == "cutter_said_no"
    assert caught.value.body["cutter_reply"] == "NACK"


def test_wait_times_out_with_a_fake_clock(bridge, client, monkeypatch):
    now = [1000.0]

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(bridge_client.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(bridge_client.time, "sleep", sleep)
    bridge.polls_until_done = 1000
    job = client.start_scan("12x12")
    with pytest.raises(BridgeError) as caught:
        client.wait(job, timeout_s=5, poll_s=0.5)
    assert caught.value.code == "timeout"
    assert caught.value.message == (
        "The cutter bridge didn't finish in time. Check the cutter's screen."
    )
    assert caught.value.status is None
    polls = [r for r in bridge.requests if r[1].startswith("/v1/scans/")]
    assert 9 <= len(polls) <= 11


def test_queued_already_sent_keeps_the_earlier_job(bridge, client):
    body = error_body(
        "already_sent",
        "That mat was already sent to the cutter 3 minutes ago.",
        earlier_job_id="send-0",
    )
    bridge.errors["POST /v1/sends"] = [(409, body)]
    with pytest.raises(BridgeError) as caught:
        client.start_send(FCM, "mat 1")
    assert caught.value.code == "already_sent"
    assert caught.value.status == 409
    assert caught.value.body["earlier_job_id"] == "send-0"
    assert caught.value.message == body["message"]


def test_queued_401_is_unauthorized(bridge, client):
    bridge.errors["GET /v1/cutter"] = [
        (401, error_body("unauthorized", "bobbin didn't accept this laptop's token."))
    ]
    with pytest.raises(BridgeError) as caught:
        client.cutter()
    assert caught.value.code == "unauthorized"
    assert caught.value.status == 401
    assert caught.value.message == "bobbin didn't accept this laptop's token."


def test_wrong_token_is_unauthorized(bridge):
    with pytest.raises(BridgeError) as caught:
        BridgeClient(bridge.url, "not-the-token").cutter()
    assert caught.value.code == "unauthorized"


def test_unknown_job_is_not_found(client):
    with pytest.raises(BridgeError) as caught:
        client.job("scan", "nope/../x")
    assert caught.value.code == "not_found"
    assert caught.value.status == 404


def test_save_scan_writes_the_image(bridge, client, tmp_path):
    bridge.image = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 10_000
    job = client.wait(client.start_scan("12x12"), timeout_s=10, poll_s=0)
    out = tmp_path / "mat.png"
    assert client.save_scan(job["id"], out) == len(bridge.image)
    assert out.read_bytes() == bridge.image
    assert [p.name for p in tmp_path.iterdir()] == ["mat.png"]


def test_save_scan_before_done_leaves_nothing(bridge, client, tmp_path):
    bridge.polls_until_done = 5
    job = client.start_scan("12x12")
    out = tmp_path / "mat.png"
    with pytest.raises(BridgeError) as caught:
        client.save_scan(job["id"], out)
    assert caught.value.code == "not_ready"
    assert list(tmp_path.iterdir()) == []


def test_save_scan_streams(bridge, client, tmp_path):
    size = 133_250_112  # 4672 x 9507 x 3: a 400 dpi 12x24 scan
    bridge.image = bytes(size)
    job = client.wait(client.start_scan("12x24", dpi=400), timeout_s=10, poll_s=0)
    out = tmp_path / "big.png"
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        written = client.save_scan(job["id"], out)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert written == size
    assert out.stat().st_size == size
    assert peak < 16 * 1024 * 1024
    assert not out.with_suffix(".part").exists()


def test_unreachable_bridge_says_so():
    client = BridgeClient("http://127.0.0.1:1", "t", timeout_s=2)
    with pytest.raises(BridgeError) as caught:
        client.cutter()
    assert caught.value.code == "unreachable"
    assert caught.value.message == (
        "Can't reach the cutter bridge at http://127.0.0.1:1. "
        "Is bobbin switched on and on the Wi-Fi?"
    )
    assert caught.value.status is None


def test_non_json_error_is_bad_reply(bridge, client):
    bridge.raw["GET /v1/cutter"] = [(500, b"<html>Internal Server Error</html>")]
    with pytest.raises(BridgeError) as caught:
        client.cutter()
    assert caught.value.code == "bad_reply"
    assert caught.value.status == 500
    assert caught.value.message == (
        "The cutter bridge sent an answer seamripper doesn't understand."
    )


@pytest.mark.parametrize(
    "status, data",
    [(200, b"not json"), (200, b"[1, 2]"), (409, b'{"message": "no code"}'), (502, b"[]")],
)
def test_other_odd_replies_are_bad_reply(bridge, client, status, data):
    bridge.raw["GET /v1/cutter"] = [(status, data)]
    with pytest.raises(BridgeError) as caught:
        client.cutter()
    assert caught.value.code == "bad_reply"


def test_the_fake_refuses_to_break_the_contract():
    with pytest.raises(AssertionError, match="GET /v1/cutter 200"), FakeBridge() as fake:
        del fake.cutter["busy"]
        with pytest.raises(BridgeError):
            BridgeClient(fake.url, fake.token).cutter()
    with pytest.raises(AssertionError, match="not listed"), FakeBridge() as fake:
        fake.errors["GET /v1/cutter"] = [(418, error_body("bad_request", "Teapot."))]
        with pytest.raises(BridgeError):
            BridgeClient(fake.url, fake.token).cutter()


@pytest.mark.parametrize(
    "name, sent",
    [("Mom\u2019s quilt", "Mom\u2019s quilt"), ("a\r\nX-Evil: 1", "aX-Evil: 1")],
)
def test_start_send_percent_encodes_the_name(bridge, client, name, sent):
    job = client.start_send(FCM, name)
    headers = bridge.requests[-1][2]
    assert headers["seamripper-name"] == quote(sent, safe="")
    assert unquote(headers["seamripper-name"]) == sent
    assert "x-evil" not in headers
    assert job["name"] == sent


def test_token_is_not_sent_on_redirects(monkeypatch):
    seen = []

    def urlopen(request, timeout):
        seen.append(request)
        raise urllib.error.URLError("no network in this test")

    monkeypatch.setattr(bridge_client.urllib.request, "urlopen", urlopen)
    with pytest.raises(BridgeError):
        BridgeClient("http://bobbin.local:8125", "tok").cutter()
    (request,) = seen
    assert request.unredirected_hdrs["Authorization"] == "Bearer tok"
    assert "Authorization" not in request.headers


@pytest.mark.parametrize("url", ["http://bobbin:abc", "bobbin.local:8125", "http://[::1"])
def test_malformed_bridge_url_is_unreachable(url):
    with pytest.raises(BridgeError) as caught:
        BridgeClient(url, "t", timeout_s=2).cutter()
    assert caught.value.code == "unreachable"
    assert caught.value.message == (
        f"Can't reach the cutter bridge at {url}. Is bobbin switched on and on the Wi-Fi?"
    )


def test_unknown_path_404_is_checked_against_the_contract(bridge, client, monkeypatch):
    checked = []
    real = fakebridge.checker.check_response

    def spy(method, template, status, body):
        checked.append((status, body))
        real(method, template, status, body)

    monkeypatch.setattr(fakebridge.checker, "check_response", spy)
    with pytest.raises(BridgeError) as caught:
        client._json("GET", "/v1/nowhere")
    assert caught.value.code == "not_found"
    assert caught.value.status == 404
    assert checked == [(404, caught.value.body)]


SHORT = "The scan didn't arrive whole. Try again."


def test_save_scan_cut_short_saves_nothing(bridge, client, tmp_path):
    bridge.image = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 100
    bridge.image_cut_at = 1000
    job = client.wait(client.start_scan("12x12"), timeout_s=10, poll_s=0)
    out = tmp_path / "mat.png"
    with pytest.raises(BridgeError) as caught:
        client.save_scan(job["id"], out)
    assert caught.value.message == SHORT
    assert list(tmp_path.iterdir()) == []


def test_save_scan_checks_the_length_it_was_promised(client, tmp_path):
    class Short:
        def __init__(self):
            self.headers = {"Content-Length": "10"}
            self.left = [b"12345"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def readinto(self, view):
            if not self.left:
                return 0
            data = self.left.pop()
            view[: len(data)] = data
            return len(data)

    client._open = lambda *args, **kwargs: Short()
    out = tmp_path / "mat.png"
    with pytest.raises(BridgeError) as caught:
        client.save_scan("scan-1", out)
    assert caught.value.message == SHORT
    assert list(tmp_path.iterdir()) == []
