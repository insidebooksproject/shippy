"""Keeping API keys and what was typed out of the logs the stations upload.

The stations copy ibp-printing's whole log directory (the printer logs and
``errors-<app>.jsonl``) to ``ibp-server``, so nothing written there may carry
an API key, a config.ini line or an address a volunteer typed. Code that logs
an exception whose text can hold one describes it with a helper here instead;
:func:`scrub_secrets` is the backstop that every record written to that
directory goes through.
"""

import configparser
import json
import re
import typing

from pydantic import ValidationError

REDACTED = "[redacted]"

# Query parameters that carry a credential, e.g. the ``key=`` of every
# Google Maps request URL (which a requests error repeats).
_SECRET_PARAM = re.compile(
    r"(?i)\b((?:api_?)?key|signature|client_secret|(?:access_)?token)="
    r"[^&\s\"'\\<>]+"
)
# The query string of a Google Maps request also holds what was typed.
_MAPS_QUERY = re.compile(r"(/maps/api/[^\s?\"'\\]*)\?[^\s\"'\\<>]+")
# The shapes of the keys shippy holds, wherever they turn up.
_KNOWN_KEYS = re.compile(r"\b(?:AIza[0-9A-Za-z_-]{30,}|EZ[AT]K[0-9A-Za-z]{16,})")
# The password in a URL's user:password@.
_URL_PASSWORD = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s/:@\"'<>]*):[^\s/@\"'<>]+@")
# An HTTP credential after its scheme, e.g. ``Bearer <token>``.
_AUTH_SCHEME = re.compile(r"\b([Bb]earer|[Bb]asic|[Dd]igest)\s+[A-Za-z0-9._~+/-]{8,}=*")
# A JSON Web Token: three base64url parts, the first a JSON object.
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")
# The names a credential goes by: password, passwd, secret, token, api_key,
# authorization, cookie, session (id), auth, signature, also with a prefix
# (``client_secret``, ``x-api-key``, ``set-cookie``, ``user_session``). Only
# a name that is or ends in one of them: ``session_count`` isn't one.
_CREDENTIAL_NAME = (
    r"(?:[\w-]*[_-])?(?:password|passwd|passphrase|pwd|secrets?|tokens?"
    r"|api[_-]?key|apikey|credentials?|cookies?|session(?:[_-]?id)?|sessid"
    r"|auth|signature)|(?:proxy-)?authorization"
)
_CREDENTIAL_KEY = re.compile(rf"(?i)^(?:{_CREDENTIAL_NAME})$")
# ``name: value`` or ``name=value``, the name maybe quoted (a dict or JSON in
# the text) and the value quoted (all of it, spaces too) or bare (up to a
# space or punctuation, after an HTTP scheme such as ``Bearer``); a quote
# that isn't closed, to the end of the line.
_CREDENTIAL_PAIR = re.compile(
    rf"(?i)(?<![\w-])((?:{_CREDENTIAL_NAME})[\"']?\s*[:=]\s*)"
    r"(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|[\"'][^\n]*"
    r"|(?:(?:bearer|basic|digest|token)\s+)?[^\s\"'\\,;&<>(){}\[\]]+)"
)


def _redact_pair(match: re.Match[str]) -> str:
    value = match.group(0)[len(match.group(1)) :]
    quote = value[0] if value[0] in "\"'" else ""
    return f"{match.group(1)}{quote}{REDACTED}{quote}"


def _scrub_text(text: str) -> str:
    text = _MAPS_QUERY.sub(rf"\1?{REDACTED}", text)
    text = _SECRET_PARAM.sub(rf"\1={REDACTED}", text)
    text = _URL_PASSWORD.sub(rf"\1:{REDACTED}@", text)
    text = _CREDENTIAL_PAIR.sub(_redact_pair, text)
    text = _AUTH_SCHEME.sub(rf"\1 {REDACTED}", text)
    text = _JWT.sub(REDACTED, text)
    return _KNOWN_KEYS.sub(REDACTED, text)


def _scrub_value(value: typing.Any) -> typing.Any:
    """A decoded JSON value with its credentials redacted."""
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    if isinstance(value, dict):
        return {
            key: (
                REDACTED
                if _CREDENTIAL_KEY.match(str(key))
                and isinstance(value[key], (str, int, float))
                else _scrub_value(value[key])
            )
            for key in value
        }
    return value


def scrub_secrets(text: str) -> str:
    """``text`` with credentials redacted, inmate details and the rest kept.

    API keys (``key=``, the shapes shippy's keys have), Google Maps request
    queries, ``password:``/``secret=``/``token:``/``api_key:`` style values
    (a quoted one whole), ``Authorization:`` and ``Bearer``/``Basic``
    credentials, a URL's ``user:password@`` and JSON Web Tokens. A JSON object
    (a line of a ``.jsonl`` log) is scrubbed value by value, so it stays valid
    JSON, and a value under a credential's name (``"password": ...``) is
    redacted whole.
    """
    if text.startswith("{"):
        try:
            record = json.loads(text)
        except ValueError:
            record = None
        if isinstance(record, dict):
            return json.dumps(_scrub_value(record), default=repr, ensure_ascii=False)
    return _scrub_text(text)


def describe_validation_error(error: ValidationError) -> str:
    """The failing settings and why, for the log, without the values.

    ``str(error)`` repeats each bad value, which can be an API key.
    """
    problems = [
        f"{'.'.join(str(part) for part in item['loc']) or 'config'}: {item['msg']}"
        for item in error.errors(include_url=False, include_input=False)
    ]
    return "; ".join(problems) or "invalid"


def describe_config_error(error: BaseException) -> str:
    """Why config.ini could not be read, for the log, without its text.

    A ``configparser`` error repeats the line it could not parse (e.g.
    ``apikey EZAK...`` with no ``=``) and a ``ValidationError`` the values,
    so only the type, the line numbers and the failing settings are kept.
    """
    name = type(error).__name__
    if isinstance(error, ValidationError):
        return f"{name}: {describe_validation_error(error)}"
    if isinstance(error, configparser.Error):
        lines = [lineno for lineno, _line in getattr(error, "errors", None) or []]
        lineno = getattr(error, "lineno", None)
        if isinstance(lineno, int):
            lines.append(lineno)
        if lines:
            return f"{name} at line {', '.join(str(n) for n in sorted(set(lines)))}"
        return name
    if isinstance(error, OSError) and error.strerror:
        return f"{name}: {error.strerror}"
    return name
