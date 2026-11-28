"""Tests for keeping keys and config text out of the uploaded logs."""

import configparser
import json

import pytest
from pydantic import BaseModel, ValidationError

from shippy.core.redact import (
    REDACTED,
    describe_config_error,
    describe_validation_error,
    scrub_secrets,
)

from ..maps_errors import MAPS_KEY, leaks, transport_error


def test_scrub_secrets_removes_a_maps_request_query_and_its_key():
    scrubbed = scrub_secrets(str(transport_error()))

    assert not leaks(scrubbed)
    assert f"/maps/api/geocode/json?{REDACTED}" in scrubbed
    assert "maps.googleapis.com" in scrubbed  # What failed is still there.


@pytest.mark.parametrize(
    "text",
    [
        "GET https://example.test/x?a=1&key=hunter2&b=2",
        "apikey=hunter2",
        "api_key=hunter2 then more",
        "?token=hunter2",
        f"a key on its own: {MAPS_KEY}",
        "an EasyPost key: EZAKhunter2hunter2hunter2hunter2",
    ],
)
def test_scrub_secrets_removes_keys(text):
    scrubbed = scrub_secrets(text)

    assert "hunter2" not in scrubbed and MAPS_KEY not in scrubbed
    assert REDACTED in scrubbed


def test_scrub_secrets_keeps_json_valid_and_ordinary_text():
    line = '{"msg": "IBP server request failed", "exc": "url: /api/x?key=s3cret\\n"}'

    assert scrub_secrets(line) == (
        '{"msg": "IBP server request failed", "exc": "url: /api/x?key=[redacted]\\n"}'
    )
    plain = "monkey=1 printer_key=2 http://ibp.test/api/requests/TEX-00012345-0"
    assert scrub_secrets(plain) == plain


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password: hunter2 next", "password: [redacted] next"),
        ("passwd=hunter2;", "passwd=[redacted];"),
        ("secret=hunter2", "secret=[redacted]"),
        ("token: hunter2", "token: [redacted]"),
        ("api_key: hunter2", "api_key: [redacted]"),
        ("x-api-key: hunter2", "x-api-key: [redacted]"),
        ("db_password = hunter2", "db_password = [redacted]"),
        ('password: "hunter2 horse battery" next', 'password: "[redacted]" next'),
        (
            "{'password': 'hunter2 horse', 'user': 'jane'}",
            "{'password': '[redacted]', 'user': 'jane'}",
        ),
        ('client_secret: "hunter2 horse"', 'client_secret: "[redacted]"'),
        ('password: "hunter2 never closed', 'password: "[redacted]"'),
        ("Cookie: sid=hunter2", "Cookie: [redacted]"),
        ("Set-Cookie: hunter2; Path=/", "Set-Cookie: [redacted]; Path=/"),
        ("session=hunter2", "session=[redacted]"),
        ("session_id: hunter2", "session_id: [redacted]"),
        ("sessionid=hunter2", "sessionid=[redacted]"),
        ("auth: hunter2", "auth: [redacted]"),
        ("signature=hunter2", "signature=[redacted]"),
        ("credential: hunter2", "credential: [redacted]"),
        ("Authorization: Bearer hunter2hunter2", "Authorization: [redacted]"),
        ("Authorization: Basic aHVudGVyMjpodW50ZXIy", "Authorization: [redacted]"),
        (
            "{'Authorization': 'Bearer hunter2hunter2'}",
            "{'Authorization': '[redacted]'}",
        ),
        ("sent Bearer hunter2hunter2 to", "sent Bearer [redacted] to"),
        ("sent Basic aHVudGVyMjpodW50ZXIy=", "sent Basic [redacted]"),
        ("https://jane:hunter2@db.example/x", "https://jane:[redacted]@db.example/x"),
        (
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJodW50ZXIyIn0.c2lnbmF0dXJlaHVudGVy",
            "jwt [redacted]",
        ),
    ],
)
def test_scrub_secrets_removes_credentials(text, expected):
    assert scrub_secrets(text) == expected
    assert scrub_secrets(expected) == expected  # Twice is the same as once.


def test_scrub_secrets_keeps_inmate_details_and_diagnostics():
    text = (
        "IBP server answered 404 for TEX-00012345-0: Jane Doe #00012345, "
        "Rt 2 Box 4400, Gatesville TX 76597 | printer_key=2 monkey=1 "
        "http://ibp.test:8000/api/x tokenizer ok, the password was wrong "
        "session_count=3 sessions=2 author=jane cookies_seen=1 a shipping session"
    )

    assert scrub_secrets(text) == text


def test_scrub_secrets_keeps_a_json_line_valid():
    """A .jsonl record: values scrubbed in place, a credential's field whole."""
    record = {
        "msg": 'login failed: password: "hunter2 horse", user Jane Doe',
        "level": "ERROR",
        "exc": "Traceback ...\nValueError: Authorization: Bearer hunter2hunter2",
        "data": {"password": "hunter2", "api_key": 12345, "code": "TEX-00012345-0"},
    }

    scrubbed = scrub_secrets(json.dumps(record, ensure_ascii=False))

    assert "hunter2" not in scrubbed and "12345," not in scrubbed
    assert json.loads(scrubbed) == {
        "msg": 'login failed: password: "[redacted]", user Jane Doe',
        "level": "ERROR",
        "exc": "Traceback ...\nValueError: Authorization: [redacted]",
        "data": {"password": REDACTED, "api_key": REDACTED, "code": "TEX-00012345-0"},
    }
    # Short opaque values under a session or cookie name go whole; counts stay.
    data = {
        "session": "a1",
        "session_id": "a2",
        "sessionId": "a3",
        "cookie": "a4",
        "set-cookie": "a5",
        "auth": "a6",
        "signature": "a7",
        "credential": "a8",
        "session_count": 3,
        "author": "jane",
    }
    assert json.loads(scrub_secrets(json.dumps({"data": data})))["data"] == {
        **{key: REDACTED for key in list(data)[:8]},
        "session_count": 3,
        "author": "jane",
    }
    # A credential's value goes whole, whatever its type.
    data = {
        "cookie": ["sid=a1", "csrf=a2"],
        "session": {"id": "a3", "user": "a4"},
        "token": None,
        "auth": True,
        "signature": 1.5,
        "headers": {"Set-Cookie": ["a5"], "accept": "json"},
    }
    line = scrub_secrets(json.dumps({"data": data}))
    assert json.loads(line)["data"] == {
        "cookie": REDACTED,
        "session": REDACTED,
        "token": REDACTED,
        "auth": REDACTED,
        "signature": REDACTED,
        "headers": {"Set-Cookie": REDACTED, "accept": "json"},
    }
    assert not any(f"a{n}" in line for n in range(1, 6))
    # A credential's name ending a JSON string doesn't take the next field.
    line = '{"msg": "password:", "level": "ERROR"}'
    assert scrub_secrets(line) == line


def _parse(text: str) -> configparser.Error:
    parser = configparser.ConfigParser()
    with pytest.raises(configparser.Error) as raised:
        parser.read_string(text)
    return raised.value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[easypost]\napikey EZAKSECRET\n", "ParsingError at line 2"),
        ("apikey = EZAKSECRET\n", "MissingSectionHeaderError at line 1"),
        (
            "[easypost]\napikey = a\napikey = EZAKSECRET\n",
            "DuplicateOptionError at line 3",
        ),
    ],
)
def test_describe_config_error_drops_the_lines(text, expected):
    error = _parse(text)

    assert describe_config_error(error) == expected
    assert "SECRET" not in describe_config_error(error)


def test_a_parsing_error_repeats_the_line():
    """Why the line numbers alone are logged."""
    assert "EZAKSECRET" in str(_parse("[easypost]\napikey EZAKSECRET\n"))


class _Keys(BaseModel):
    apikey: int


def test_describe_config_error_drops_the_values():
    with pytest.raises(ValidationError) as raised:
        _Keys.model_validate({"apikey": "EZAKSECRET"})

    described = describe_config_error(raised.value)
    assert described == f"ValidationError: {describe_validation_error(raised.value)}"
    assert described.startswith("ValidationError: apikey: ")
    assert "SECRET" not in described


def test_describe_config_error_of_other_errors():
    assert describe_config_error(PermissionError(13, "Permission denied", "x")) == (
        "PermissionError: Permission denied"
    )
    assert describe_config_error(RuntimeError("EZAKSECRET")) == "RuntimeError"
