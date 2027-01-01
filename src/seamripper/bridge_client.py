"""Talks to the cutter bridge on bobbin (contract/bridge-v1.yaml), using only urllib.

Every failure is a BridgeError whose message is one plain sentence, fit to show as-is.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

CHUNK = 1024 * 1024

BAD_REPLY = "The cutter bridge sent an answer seamripper doesn't understand."
TIMEOUT = "The cutter bridge didn't finish in time. Check the cutter's screen."
CUT_SHORT = "The scan didn't arrive whole. Try again."


class BridgeError(Exception):
    def __init__(
        self, code: str, message: str, status: int | None = None, body: dict | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.body = body if body is not None else {}


class BridgeClient:
    def __init__(self, base_url: str, token: str | None, timeout_s: float = 10) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_s = timeout_s

    def health(self) -> dict:
        return self._json("GET", "/v1/health")

    def cutter(self) -> dict:
        return self._json("GET", "/v1/cutter")

    def start_send(self, data: bytes, name: str, force: bool = False) -> dict:
        """Queue one mat's cut file; returns the send job."""
        path = "/v1/sends?force=true" if force else "/v1/sends"
        # The name travels as percent-encoded UTF-8 (the contract); bobbin unquotes it.
        label = quote(name.replace("\r", "").replace("\n", ""), safe="")
        headers = {"Content-Type": "application/octet-stream", "Seamripper-Name": label}
        return self._json("POST", path, data, headers)

    def start_scan(self, mat: str, dpi: int = 300) -> dict:
        """Queue a scan of the mat; returns the scan job."""
        data = json.dumps({"mat": mat, "dpi": dpi}).encode()
        return self._json("POST", "/v1/scans", data, {"Content-Type": "application/json"})

    def job(self, kind: str, job_id: str) -> dict:
        return self._json("GET", f"/v1/{kind}s/{quote(job_id, safe='')}")

    def wait(self, job: dict, timeout_s: float, poll_s: float = 0.5, on_poll=None) -> dict:
        """Follow a job until it's done (returned) or failed (raised as its BridgeError)."""
        deadline = time.monotonic() + timeout_s
        while True:
            if job["state"] == "done":
                return job
            if job["state"] == "failed":
                error = dict(job.get("error") or {})
                if job.get("cutter_reply") and "cutter_reply" not in error:
                    error["cutter_reply"] = job["cutter_reply"]
                if not isinstance(error.get("error"), str) or "message" not in error:
                    raise BridgeError("bad_reply", BAD_REPLY, None, error)
                raise BridgeError(error["error"], error["message"], None, error)
            if time.monotonic() >= deadline:
                raise BridgeError("timeout", TIMEOUT)
            time.sleep(poll_s)
            job = self.job(job["kind"], job["id"])
            if on_poll is not None:
                on_poll(job)

    def save_scan(self, job_id: str, out: Path) -> int:
        """Stream a finished scan's image to `out`; returns the bytes written."""
        out = Path(out)
        part = out.with_suffix(".part")
        path = f"/v1/scans/{quote(job_id, safe='')}/image"
        written = 0
        try:
            with self._open("GET", path) as response, open(part, "wb") as f:
                buffer = bytearray(CHUNK)
                view = memoryview(buffer)
                while n := self._readinto(response, view):
                    f.write(view[:n])
                    written += n
                promised = response.headers.get("Content-Length")
                if promised and promised.strip().isdigit() and int(promised) != written:
                    raise BridgeError("unreachable", CUT_SHORT)
            os.replace(part, out)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        return written

    # Plumbing

    def _json(
        self, method: str, path: str, data: bytes | None = None, headers: dict | None = None
    ) -> dict:
        with self._open(method, path, data, headers) as response:
            try:
                raw = response.read()
            except (OSError, http.client.HTTPException) as e:
                raise self._unreachable() from e
        body = _parse(raw)
        if body is None:
            raise BridgeError("bad_reply", BAD_REPLY, response.status)
        return body

    def _open(self, method: str, path: str, data: bytes | None = None, headers: dict | None = None):
        try:
            request = urllib.request.Request(
                self.base_url + path, data=data, headers=dict(headers or {}), method=method
            )
            if self.token:
                # Unredirected: a redirect elsewhere must not carry this laptop's token.
                request.add_unredirected_header("Authorization", f"Bearer {self.token}")
            return urllib.request.urlopen(request, timeout=self.timeout_s)
        except urllib.error.HTTPError as e:
            with e:
                try:
                    raw = e.read()
                except (OSError, http.client.HTTPException):
                    raw = b""
            body = _parse(raw)
            if body is None or not isinstance(body.get("error"), str) or "message" not in body:
                raise BridgeError("bad_reply", BAD_REPLY, e.code, body or {}) from None
            raise BridgeError(body["error"], body["message"], e.code, body) from None
        except (OSError, http.client.HTTPException, ValueError) as e:
            # URLError, refused connections, timeouts and resets are all OSErrors; a malformed
            # bridge address is a ValueError (bad URL) or http.client.InvalidURL (bad port).
            raise self._unreachable() from e

    def _readinto(self, response, view: memoryview) -> int:
        try:
            return response.readinto(view)
        except http.client.IncompleteRead as e:
            raise BridgeError("unreachable", CUT_SHORT) from e
        except (OSError, http.client.HTTPException) as e:
            raise self._unreachable() from e

    def _unreachable(self) -> BridgeError:
        return BridgeError(
            "unreachable",
            f"Can't reach the cutter bridge at {self.base_url}. "
            "Is bobbin switched on and on the Wi-Fi?",
        )


def _parse(raw: bytes) -> dict | None:
    """A JSON object, or None when the bytes aren't one."""
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None
