"""Tests for the logging names and setup both apps share."""

import json
import logging
import pathlib
import sys
import threading
from unittest import mock

import pytest

from shippy.core import log

from ..log_files import fail_to_open, read_jsonl
from ..maps_errors import MAPS_KEY, leaks, transport_error

# The real function, before the fixture below replaces it, without its cache.
read_app_version = log.app_version.__wrapped__


@pytest.fixture(name="version", autouse=True)
def fixture_version() -> str:
    """A fixed app version, whatever is installed."""
    log.app_version.cache_clear()
    with mock.patch.object(log, "app_version", return_value="0.1.0+gabc1234"):
        yield "0.1.0+gabc1234"
    log.app_version.cache_clear()


def test_app_names_are_the_ones_existing_logs_and_journals_use():
    """printer-<app>.* file names and the journal's app= values never change."""
    assert (log.CLI_APP, log.GUI_APP, log.DIAG_APP) == ("shippy", "shippy-gui", "diag")


def test_shared_loggers_reach_ibp_printings_log_files():
    assert log.get_logger("shippy.core.x").name == "ibp_printing.shippy.core.x"


def test_configure_logging_never_logs_to_the_console(version):
    with mock.patch(
        "shippy.core.log.ibp_printing.configure_logging",
        return_value=pathlib.Path("logs"),
    ) as configure:
        assert log.configure_logging(log.GUI_APP) == pathlib.Path("logs")

    configure.assert_called_once_with(app="shippy-gui", version=version, console=False)


class FakeDistribution:  # pylint: disable=too-few-public-methods
    """Just enough of importlib.metadata.Distribution."""

    def __init__(self, direct_url):
        self.version = "0.1.0"
        self._direct_url = direct_url

    def read_text(self, name):
        assert name == "direct_url.json"
        return None if self._direct_url is None else json.dumps(self._direct_url)


@pytest.mark.parametrize(
    ("direct_url", "expected"),
    [
        (
            {
                "url": "https://github.com/insidebooksproject/shippy.git",
                "vcs_info": {
                    "vcs": "git",
                    "commit_id": "b8ac3af61da1ca430bbbb6d14212071235ff172c",
                    "requested_revision": "deploy",
                },
            },
            "0.1.0+gb8ac3af",
        ),
        ({"url": "file:///src/shippy", "dir_info": {"editable": True}}, "0.1.0"),
        (None, "0.1.0"),
    ],
)
def test_app_version_names_the_deployed_commit(direct_url, expected):
    """uv records the commit a git install came from; the version carries it."""
    with mock.patch.object(
        log.importlib.metadata,
        "distribution",
        return_value=FakeDistribution(direct_url),
    ):
        assert read_app_version() == expected


def test_app_version_without_an_installed_package():
    with mock.patch.object(
        log.importlib.metadata,
        "distribution",
        side_effect=log.importlib.metadata.PackageNotFoundError("shippy"),
    ):
        assert read_app_version() == "unknown"


def test_start_logging_writes_only_warnings_and_up_to_the_error_log(app_log_dir):
    assert log.start_logging(log.CLI_APP) == app_log_dir

    logging.getLogger("some.library").info("routine")
    logging.getLogger("some.library").warning("odd but handled")
    log.get_logger("shippy.x").error("failed for %s", "TEX-00012345-0")

    errors = read_jsonl(app_log_dir / "errors-shippy.jsonl")
    assert [(e["level"], e["logger"], e["msg"]) for e in errors] == [
        ("WARNING", "some.library", "odd but handled"),
        ("ERROR", "ibp_printing.shippy.x", "failed for TEX-00012345-0"),
    ]
    assert {(e["app"], e["version"]) for e in errors} == {("shippy", "0.1.0+gabc1234")}


def test_start_logging_logs_a_starting_line_with_the_version(app_log_dir):
    log.start_logging(log.GUI_APP)

    records = read_jsonl(app_log_dir / "printer-shippy-gui.jsonl")
    starting = [r for r in records if r["msg"] == "shippy-gui starting"]
    assert len(starting) == 1
    assert starting[0]["level"] == "INFO"
    assert starting[0]["version"] == "0.1.0+gabc1234"
    assert starting[0]["data"]["version"] == "0.1.0+gabc1234"
    # INFO: the error log holds warnings and errors only.
    assert read_jsonl(app_log_dir / "errors-shippy-gui.jsonl") == []


def test_start_logging_twice_adds_nothing(app_log_dir):
    log.start_logging(log.CLI_APP)
    handlers = len(logging.getLogger().handlers)
    hook = sys.excepthook

    log.start_logging(log.CLI_APP)

    assert len(logging.getLogger().handlers) == handlers
    assert sys.excepthook is hook
    logging.getLogger("x").error("once")
    assert len(read_jsonl(app_log_dir / "errors-shippy.jsonl")) == 1


def _raise(exc: BaseException):
    try:
        raise exc
    except BaseException:  # pylint: disable=broad-exception-caught
        return sys.exc_info()


def test_uncaught_exception_is_logged_and_still_shown(app_log_dir):
    shown = mock.Mock()
    sys.excepthook = shown
    log.start_logging(log.CLI_APP)

    sys.excepthook(*_raise(RuntimeError("boom")))

    shown.assert_called_once()
    errors = read_jsonl(app_log_dir / "errors-shippy.jsonl")
    assert [(e["level"], e["msg"]) for e in errors] == [
        ("CRITICAL", "uncaught exception")
    ]
    assert "RuntimeError: boom" in errors[0]["exc"]


def test_ctrl_c_is_shown_but_not_logged(app_log_dir):
    shown = mock.Mock()
    sys.excepthook = shown
    log.start_logging(log.CLI_APP)

    sys.excepthook(*_raise(KeyboardInterrupt()))

    shown.assert_called_once()
    assert read_jsonl(app_log_dir / "errors-shippy.jsonl") == []


def test_uncaught_exception_in_a_thread_is_logged_and_still_shown(app_log_dir):
    shown = mock.Mock()
    threading.excepthook = shown
    log.start_logging(log.CLI_APP)

    def fail():
        raise ValueError("in a thread")

    thread = threading.Thread(target=fail, name="worker-1")
    thread.start()
    thread.join()

    shown.assert_called_once()
    errors = read_jsonl(app_log_dir / "errors-shippy.jsonl")
    assert [(e["level"], e["msg"]) for e in errors] == [
        ("CRITICAL", "uncaught exception in thread worker-1")
    ]
    assert "ValueError: in a thread" in errors[0]["exc"]


def test_keys_in_a_message_or_traceback_never_reach_the_uploaded_logs(app_log_dir):
    """The backstop: e.g. a library's TransportError, logged with its traceback."""
    sys.excepthook = mock.Mock()
    log.start_logging(log.CLI_APP)
    error = transport_error()

    logging.getLogger("some.library").warning("request failed: %s", error)
    log.get_logger("shippy.x").error("lookup failed", exc_info=_raise(error))
    sys.excepthook(*_raise(error))

    files = [
        app_log_dir / name
        for name in (
            "errors-shippy.jsonl",
            "printer-shippy.jsonl",
            "printer-shippy.log",
        )
    ]
    for path in files:
        text = path.read_text("utf-8")
        assert MAPS_KEY not in text and not leaks(text), path.name
    errors = read_jsonl(files[0])  # Still valid JSON.
    assert [e["msg"].split(":")[0] for e in errors] == [
        "request failed",
        "lookup failed",
        "uncaught exception",
    ]
    assert "Max retries exceeded with url: /maps/api/geocode/json?" in errors[1]["exc"]
    printer = read_jsonl(files[1])
    assert [r["msg"] for r in printer if r["level"] == "ERROR"] == ["lookup failed"]


def test_credentials_never_reach_the_uploaded_logs(app_log_dir):
    """Every file in the folder: the error log, both printer logs."""
    sys.excepthook = mock.Mock()
    log.start_logging(log.CLI_APP)

    log.get_logger("shippy.x").error(
        'login for Jane Doe failed: password: "hunter2 horse" %s',
        "Authorization: Bearer hunter2hunter2",
        extra={"data": {"secret": "hunter2", "code": "TEX-00012345-0"}},
    )

    for name in ("errors-shippy.jsonl", "printer-shippy.jsonl", "printer-shippy.log"):
        text = (app_log_dir / name).read_text("utf-8")
        assert "hunter2" not in text, name
        assert "Jane Doe" in text and "TEX-00012345-0" in text, name
    errors = read_jsonl(app_log_dir / "errors-shippy.jsonl")  # Still valid JSON.
    assert errors[0]["msg"] == (
        'login for Jane Doe failed: password: "[redacted]" Authorization: [redacted]'
    )


def test_start_logging_twice_scrubs_once(app_log_dir):
    log.start_logging(log.CLI_APP)
    log.start_logging(log.CLI_APP)

    logging.getLogger("x").error("key=s3cret")

    errors = read_jsonl(app_log_dir / "errors-shippy.jsonl")
    assert [e["msg"] for e in errors] == ["key=[redacted]"]


def _unavailable(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "could not open the" in r.getMessage()
    ]


def test_a_locked_error_log_leaves_the_printer_logs_and_hooks(app_log_dir, monkeypatch):
    """errors-<app>.jsonl held by another program must not stop the app."""
    failed = fail_to_open(monkeypatch, "errors-shippy.jsonl")
    sys.excepthook = mock.Mock()

    assert log.start_logging(log.CLI_APP) == app_log_dir

    assert {pathlib.Path(path).name for path in failed} == {"errors-shippy.jsonl"}
    sys.excepthook(*_raise(RuntimeError("boom")))
    printer = read_jsonl(app_log_dir / "printer-shippy.jsonl")
    warnings = [r for r in printer if r["level"] == "WARNING"]
    # ibp-printing's own note when it met the busy file, then shippy's.
    assert [w["msg"].split(";")[0] for w in warnings] == [
        "log file could not be opened",
        f"could not open the errors-shippy.jsonl in {app_log_dir} yet",
    ]
    assert warnings[0]["data"]["file"] == "errors-shippy.jsonl"
    assert warnings[0]["data"]["error"]["type"] == "PermissionError"
    assert [r["msg"] for r in printer if r["level"] == "CRITICAL"] == [
        "uncaught exception"
    ]
    assert any(r["msg"] == "shippy starting" for r in printer)


def test_locked_printer_logs_leave_the_error_log_and_hooks(app_log_dir, monkeypatch):
    fail_to_open(monkeypatch, "printer-shippy.log", "printer-shippy.jsonl")
    sys.excepthook = mock.Mock()

    log.start_logging(log.CLI_APP)
    sys.excepthook(*_raise(RuntimeError("boom")))

    errors = read_jsonl(app_log_dir / "errors-shippy.jsonl")
    assert [(e["level"], e["msg"].split(";")[0]) for e in errors] == [
        ("WARNING", f"could not open the printer-shippy.log in {app_log_dir} yet"),
        ("WARNING", f"could not open the printer-shippy.jsonl in {app_log_dir} yet"),
        ("CRITICAL", "uncaught exception"),
    ]


@pytest.mark.parametrize("cause", ["locked", "no folder"])
def test_no_log_file_at_all_still_installs_the_hooks_and_warns_once(
    app_log_dir, monkeypatch, caplog, cause
):
    """With nothing open the warning goes to stderr (Python's last resort)."""
    if cause == "locked":
        fail_to_open(monkeypatch)
    else:  # The log folder can't be created: a file is in its way.
        app_log_dir.parent.mkdir(parents=True, exist_ok=True)
        app_log_dir.write_text("")
    shown = mock.Mock()
    sys.excepthook = shown

    with caplog.at_level(logging.WARNING):
        assert log.start_logging(log.GUI_APP) == app_log_dir
        log.configure_logging(log.GUI_APP)  # As shippy-gui does again later.
        sys.excepthook(*_raise(RuntimeError("boom")))

    shown.assert_called_once()
    expected = {
        # A busy file gets a handler that opens it later: one warning a file.
        "locked": [
            "could not open the printer-shippy-gui.log",
            "could not open the printer-shippy-gui.jsonl",
            "could not open the errors-shippy-gui.jsonl",
        ],
        "no folder": [
            "could not open the printer logs for shippy-gui",
            "could not open the errors-shippy-gui.jsonl",
        ],
    }
    assert [m.split(" in ")[0] for m in _unavailable(caplog)] == expected[cause]
    assert [r.getMessage() for r in caplog.records if r.levelname == "CRITICAL"] == [
        "uncaught exception"
    ]


class _Lookup(Exception):
    """An exception from a module other than builtins."""


def _fail_on(address: str) -> None:
    try:
        {}[address]  # pylint: disable=pointless-statement
    except KeyError as error:
        raise _Lookup(f"no facility at {address}") from error


def test_exc_info_without_text_keeps_the_type_and_frames_only():
    """Neither the error's text nor the one it was raised from is logged."""
    address = "123 Main St"  # Not in the call: the traceback quotes source lines.
    with pytest.raises(_Lookup) as raised:
        _fail_on(address)
    exc_info = log.exc_info_without_text(raised.value)

    text = logging.Formatter().formatException(exc_info)

    lines = text.splitlines()
    assert lines[0] == "Traceback (most recent call last):"
    assert any("in _fail_on" in line for line in lines)
    assert lines[-1] == f"{__name__}._Lookup"
    assert "123 Main" not in text
    assert "KeyError" not in text  # The cause, and its text, are left out.
