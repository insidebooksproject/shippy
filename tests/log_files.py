"""Reading the JSONL log files the apps write."""

import errno
import json
import logging
import os
import pathlib
import typing

import pytest


def read_jsonl(path: pathlib.Path) -> list[dict[str, typing.Any]]:
    """The records of a JSONL log file (none if it doesn't exist)."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def fail_to_open(monkeypatch: pytest.MonkeyPatch, *names: str) -> list[str]:
    """Make log files fail to open as when Windows has them locked.

    A sharing violation (another program holds the file) reaches Python as
    a ``PermissionError``. Fails the files named ``names``, or every log file
    when none are given. Returns the paths that failed.
    """
    real_open = logging.FileHandler._open  # pylint: disable=protected-access
    failed: list[str] = []

    def _open(handler: logging.FileHandler) -> typing.Any:
        if not names or os.path.basename(handler.baseFilename) in names:
            failed.append(handler.baseFilename)
            raise PermissionError(
                errno.EACCES,
                "The process cannot access the file because it is being used "
                "by another process",
                handler.baseFilename,
            )
        return real_open(handler)

    monkeypatch.setattr(logging.FileHandler, "_open", _open)
    return failed
