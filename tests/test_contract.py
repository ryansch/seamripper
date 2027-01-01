import re

import pytest
from checker import check_response, load
from jsonschema import Draft202012Validator

OPERATIONS = {
    ("/v1/health", "get"),
    ("/v1/cutter", "get"),
    ("/v1/sends", "post"),
    ("/v1/sends/{id}", "get"),
    ("/v1/scans", "post"),
    ("/v1/scans/{id}", "get"),
    ("/v1/scans/{id}/image", "get"),
}

ERROR_CODES = {
    "cutter_absent",
    "cutter_not_ready",
    "cutter_busy",
    "already_sent",
    "bad_file",
    "too_large",
    "not_enabled",
    "unknown_mat",
    "bad_request",
    "cutter_said_no",
    "usb_error",
    "maybe_sent",
    "not_found",
    "not_ready",
    "unauthorized",
}

SHA = "ab" * 32


def send_job(**changes):
    job = {
        "id": "j1",
        "kind": "send",
        "state": "done",
        "laptop": "ryan",
        "created_at": "2026-12-31T10:00:00Z",
        "started_at": "2026-12-31T10:00:01Z",
        "finished_at": "2026-12-31T10:00:05Z",
        "error": None,
        "cutter_reply": None,
        "name": "goose 15in mat 2",
        "bytes": 1234,
        "sha256": SHA,
    }
    job.update(changes)
    return job


def scan_job(**changes):
    job = {
        "id": "j2",
        "kind": "scan",
        "state": "running",
        "laptop": "ryan",
        "created_at": "2026-12-31T10:00:00Z",
        "started_at": "2026-12-31T10:00:01Z",
        "finished_at": None,
        "error": None,
        "cutter_reply": None,
        "mat": "12x12",
        "dpi": 300,
        "width_px": None,
        "height_px": None,
    }
    job.update(changes)
    return job


def test_contract_parses_and_names_v1():
    doc = load()
    assert doc["openapi"].startswith("3.1")
    assert doc["info"]["version"] == "1"
    assert " ".join(doc["info"]["description"].split()) == (
        "Any operation may also answer 400 bad_request for a request bobbin can't read, "
        "and 502 usb_error for an unexpected failure."
    )
    found = {(path, method) for path, ops in doc["paths"].items() for method in ops}
    assert OPERATIONS <= found


def test_component_schemas_are_valid_json_schema():
    for schema in load()["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)


def test_every_error_code_listed():
    schema = load()["components"]["schemas"]["Error"]
    assert set(schema["properties"]["error"]["enum"]) == ERROR_CODES


def test_good_bodies_pass():
    check_response("GET", "/v1/health", 200, {"server_version": "0.1.0", "contract": "1"})
    check_response(
        "GET",
        "/v1/cutter",
        200,
        {
            "connected": False,
            "usb": None,
            "identity": None,
            "ready": None,
            "ready_raw": None,
            "busy": False,
        },
    )
    check_response("GET", "/v1/sends/{id}", 200, send_job())
    check_response("GET", "/v1/scans/{id}", 200, scan_job())
    check_response(
        "POST",
        "/v1/sends",
        409,
        {"error": "already_sent", "message": "x", "earlier_job_id": "abc"},
    )
    check_response("GET", "/v1/scans/{id}/image", 200, None)


@pytest.mark.parametrize(
    "method, path, status, body, names",
    [
        ("GET", "/v1/sends/{id}", 200, send_job(state="finished"), "$.state"),
        ("GET", "/v1/scans/{id}", 200, scan_job(mat="8x8"), "$.mat"),
        ("POST", "/v1/sends", 409, {"error": "oops", "message": "x"}, "$.error"),
        ("GET", "/v1/sends/{id}", 200, send_job(sha256="a" * 63), "$.sha256"),
        ("GET", "/v1/cutter", 418, {"error": "bad_request", "message": "x"}, "418"),
    ],
    ids=["unknown-state", "unknown-mat", "unknown-error-code", "short-sha256", "unlisted-status"],
)
def test_bad_bodies_fail(method, path, status, body, names):
    with pytest.raises(AssertionError, match=re.escape(names)):
        check_response(method, path, status, body)


def test_mismatch_inside_a_nullable_object_names_the_field():
    cutter = {
        "connected": True,
        "usb": {"vendor_id": 0x04F9, "product_id": "0x0001", "product": None, "serial": None},
        "identity": None,
        "ready": True,
        "ready_raw": 1,
        "busy": False,
    }
    with pytest.raises(AssertionError, match=re.escape("$.usb.vendor_id")):
        check_response("GET", "/v1/cutter", 200, cutter)


def test_json_response_without_a_body_fails():
    with pytest.raises(AssertionError, match="expected a JSON body"):
        check_response("GET", "/v1/sends/{id}", 200, None)
