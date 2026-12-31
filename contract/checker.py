"""Check HTTP responses against the cutter bridge contract (bridge-v1.yaml).

Both halves test against this: the bridge validates its own replies, and the Mac's fake
bridge validates every body it sends.
"""

from functools import cache
from pathlib import Path
from urllib.parse import quote

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError, best_match, relevance
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

CONTRACT = Path(__file__).resolve().parent / "bridge-v1.yaml"
URI = "urn:seamripper:bridge-v1"


def load() -> dict:
    """The parsed contract (a fresh copy each call)."""
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


@cache
def _document() -> dict:
    return load()


@cache
def _registry() -> Registry:
    resource = Resource.from_contents(_document(), default_specification=DRAFT202012)
    return Registry().with_resource(URI, resource)


def _pointer(*parts: str) -> str:
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in parts)


def _first_fault(errors) -> ValidationError | None:
    """The error to report: inside a oneOf, the fault in the branch the body came closest to.

    jsonschema's best_match reports a oneOf's faults from whichever branch sorts first: for a
    send job with a short sha256 it names the ScanJob branch's `kind` mismatch, and for a bad
    `usb` object it says the object isn't null. Here a branch whose type doesn't fit the value
    at all is passed over, then the branch with the fewest errors wins.
    """
    error = max(errors, key=relevance, default=None)
    if error is None:
        return None
    if error.validator != "oneOf" or not error.context:
        return best_match([error])
    branches: dict[int, list[ValidationError]] = {}
    for sub in error.context:
        branches.setdefault(sub.relative_schema_path[0], []).append(sub)

    def closeness(faults: list[ValidationError]) -> tuple[bool, int]:
        wrong_type = any(f.validator == "type" and not f.relative_path for f in faults)
        return wrong_type, len(faults)

    ranked = sorted(branches.values(), key=closeness)
    if len(ranked) > 1 and closeness(ranked[0]) == closeness(ranked[1]):
        return error
    return _first_fault(ranked[0])


def check_response(method: str, path_template: str, status: int, body: dict | None) -> None:
    """Raise AssertionError naming the first way this response breaks the contract.

    Non-JSON responses (the scan image) are checked by status only; pass body=None.
    """
    where = f"{method.upper()} {path_template} {status}"
    doc = _document()
    operation = doc["paths"].get(path_template, {}).get(method.lower())
    if operation is None:
        raise AssertionError(f"{method.upper()} {path_template} is not in the contract")

    response = operation["responses"].get(str(status))
    if response is None:
        raise AssertionError(f"{where}: status {status} is not listed for this operation")
    pointer = _pointer("paths", path_template, method.lower(), "responses", str(status))
    ref = response.get("$ref")
    if ref is not None:
        pointer = ref.removeprefix("#")
        response = doc
        for part in pointer.split("/")[1:]:
            response = response[part.replace("~1", "/").replace("~0", "~")]

    content = response.get("content", {})
    if "application/json" not in content:
        return
    if body is None:
        raise AssertionError(f"{where}: expected a JSON body, got none")

    schema_pointer = pointer + _pointer("content", "application/json", "schema")
    validator = Draft202012Validator(
        {"$ref": f"{URI}#{quote(schema_pointer)}"}, registry=_registry()
    )
    error = _first_fault(validator.iter_errors(body))
    if error is not None:
        raise AssertionError(f"{where}: {error.message} at {error.json_path}")
