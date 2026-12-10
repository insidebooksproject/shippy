"""What shippy-gui logs, and at which level, for the error digest."""

import logging
import sys
from unittest import mock

import googlemaps  # type: ignore[import-not-found]
import pytest
from PySide6.QtCore import QObject, QRunnable, QThread, QThreadPool, Signal
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QWidget

from shippy.core import log
from shippy.gui import __main__ as gui_main
from shippy.gui.core.config_manager import ConfigManager
from shippy.gui.shipping_coordinators import (
    AddressLookupCoordinator,
    ShippingStatusPresenter,
)
from shippy.gui.widgets.address_form import AddressForm
from shippy.gui.widgets.autocomplete import GoogleMapsLookupWorker

from ..log_files import fail_to_open, read_jsonl
from ..maps_errors import MAPS_KEY, TYPED, leaks, transport_error


@pytest.fixture(name="qapp", scope="module")
def fixture_qapp():
    """The test run's QApplication."""
    return QApplication.instance() or QApplication([])


@pytest.fixture(name="error_log")
def fixture_error_log(app_log_dir):
    """shippy-gui's real logging, in a temporary folder; its error log's path."""
    sys.excepthook = mock.Mock()  # Python's own hook would print to stderr.
    log.start_logging(log.GUI_APP)
    return app_log_dir / "errors-shippy-gui.jsonl"


def uncaught(error_log) -> list[str]:
    """The exception lines of the uncaught exceptions logged so far."""
    return [
        record["exc"].splitlines()[-1]
        for record in read_jsonl(error_log)
        if record["msg"] == "uncaught exception"
    ]


class Emitter(QObject):  # pylint: disable=too-few-public-methods
    """A signal to connect a failing slot to."""

    fired = Signal()


def test_exception_in_a_slot_is_logged(
    qapp, error_log
):  # pylint: disable=unused-argument
    emitter = Emitter()

    def slot():
        raise RuntimeError("slot failed")

    emitter.fired.connect(slot)
    emitter.fired.emit()

    assert uncaught(error_log) == ["RuntimeError: slot failed"]


def test_exception_in_a_qthread_is_logged(
    qapp, error_log
):  # pylint: disable=unused-argument
    class Worker(QThread):  # pylint: disable=too-few-public-methods
        """Fails on its own thread."""

        def run(self):
            raise RuntimeError("worker failed")

    worker = Worker()
    worker.start()
    assert worker.wait(5000)

    assert uncaught(error_log) == ["RuntimeError: worker failed"]


def test_exception_in_a_qrunnable_is_logged(
    qapp, error_log
):  # pylint: disable=unused-argument
    class Task(QRunnable):  # pylint: disable=too-few-public-methods
        """Fails in the thread pool."""

        def run(self):
            raise RuntimeError("task failed")

    pool = QThreadPool()
    pool.start(Task())
    assert pool.waitForDone(5000)

    assert uncaught(error_log) == ["RuntimeError: task failed"]


def test_main_starts_logging_before_qt_and_the_config(monkeypatch):
    calls = []
    monkeypatch.setattr(gui_main, "start_logging", calls.append)
    monkeypatch.setattr(
        gui_main, "QApplication", lambda _argv: calls.append("qt") or mock.Mock()
    )

    def stop(_path):
        calls.append("config")
        raise SystemExit(1)

    monkeypatch.setattr(gui_main, "_load_required_config", stop)

    with pytest.raises(SystemExit):
        gui_main.main()

    assert calls == ["shippy-gui", "qt", "config"]


def test_main_opens_its_window_without_log_files(
    tmp_path, app_log_dir, monkeypatch, caplog
):
    """A locked or read-only log folder must not keep shippy-gui closed."""
    fail_to_open(monkeypatch)
    monkeypatch.setattr(logging.getLogger(), "level", logging.getLogger().level)
    sys.excepthook = mock.Mock()
    qt_app = mock.Mock()
    qt_app.exec.return_value = 0
    monkeypatch.setattr(gui_main, "QApplication", lambda _argv: qt_app)
    monkeypatch.setattr(gui_main, "_load_required_config", lambda _path: mock.Mock())
    monkeypatch.setattr(
        gui_main,
        "resolve_log_path",
        lambda _path, _config: str(tmp_path / "shippy.log"),
    )
    monkeypatch.setattr(gui_main, "apply_font_size", lambda *_args: None)
    window = mock.Mock()
    monkeypatch.setattr(gui_main, "MainWindow", lambda **_kwargs: window)

    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as exited:
        gui_main.main()

    assert exited.value.code == 0
    window.show.assert_called_once()
    assert log._hooks_installed  # pylint: disable=protected-access
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelname == "WARNING" and r.name.startswith(("shippy", "ibp_printing."))
    ]
    assert [w.split(f" {tmp_path}")[0] for w in warnings] == [
        "could not open the printer-shippy-gui.log in",
        "could not open the printer-shippy-gui.jsonl in",
        "could not open the errors-shippy-gui.jsonl in",
        "could not open shippy-gui's log",
    ]
    assert not app_log_dir.joinpath("errors-shippy-gui.jsonl").exists()


def test_invalid_config_is_logged_as_error_without_its_values(
    tmp_path, monkeypatch, caplog
):
    """The dialog repeats the bad value; the log names the setting only."""
    config_path = tmp_path / "config.ini"
    config_path.write_text(
        "[ibp]\nurl = not-a-url-SECRET\n\n"
        "[easypost]\napikey = EZTK-test\n\n[googlemaps]\napikey = gmaps-test\n"
    )
    shown = []
    monkeypatch.setattr(gui_main, "_show_config_error", shown.append)
    monkeypatch.setattr(gui_main, "_run_settings_dialog", lambda _path: False)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit):
        gui_main._load_required_config(  # pylint: disable=protected-access
            str(config_path)
        )

    assert "not-a-url-SECRET" in shown[0]
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert errors[0].getMessage().startswith("config.ini is invalid or incomplete: ")
    assert "ibp.url" in errors[0].getMessage()
    assert "SECRET" not in errors[0].getMessage()


def test_new_config_is_not_an_error(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(gui_main, "_show_config_error", lambda _message: None)
    monkeypatch.setattr(gui_main, "_run_settings_dialog", lambda _path: False)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit):
        gui_main._load_required_config(  # pylint: disable=protected-access
            str(tmp_path / "config.ini")
        )

    assert [r.levelname for r in caplog.records] == ["INFO"]


def _lookup(parser):
    status_label = QLabel()
    search_input = QLineEdit()
    search_input.setText("123 Main")
    coordinator = AddressLookupCoordinator(
        parent_widget=QWidget(),
        search_input=search_input,
        address_form=AddressForm(),
        status_presenter=ShippingStatusPresenter(status_label),
        get_address_parser=lambda: parser,
        get_address_completer=lambda: None,
    )
    return coordinator, status_label


@pytest.mark.parametrize(
    ("error", "described", "frames"),
    [
        (googlemaps.exceptions.ApiError("REQUEST_DENIED"), "REQUEST_DENIED", False),
        (googlemaps.exceptions.Timeout(), "Timeout", False),
        (transport_error(), "TransportError (ConnectionError)", False),
        (KeyError("street_number"), "unexpectedly: KeyError", True),
    ],
)
def test_failed_address_search_is_logged_as_error(
    qapp, caplog, error, described, frames
):  # pylint: disable=unused-argument,too-many-arguments,too-many-positional-arguments
    coordinator, status_label = _lookup(mock.Mock(side_effect=error))

    with (
        mock.patch("shippy.gui.shipping_coordinators.QMessageBox.critical") as box,
        caplog.at_level(logging.INFO, logger="shippy.gui"),
    ):
        coordinator.load_address()

    box.assert_called_once()
    assert status_label.text() == "Address search failed"
    assert [r.levelname for r in caplog.records] == ["ERROR"]
    record = caplog.records[0]
    # A Google Maps error's text holds the request URL, any other's can
    # repeat the address: never in the log. Any other's frames are.
    text = logging.Formatter().format(record)
    assert ("Traceback (most recent call last)" in text) == frames
    assert described in record.getMessage()
    assert not leaks(text)
    assert "123 Main" not in text
    assert "street_number" not in text


def test_unexpected_address_search_error_logs_its_frames_not_its_text(
    qapp, error_log
):  # pylint: disable=unused-argument
    """An error whose text repeats the address reaches the log as type and frames."""

    def parse(query):
        raise ValueError(f"no unit in {query!r}")

    coordinator, _ = _lookup(parse)

    with mock.patch("shippy.gui.shipping_coordinators.QMessageBox.critical") as box:
        coordinator.load_address()

    assert "123 Main" in box.call_args.args[2]  # The volunteer still sees it.
    assert "123 Main" not in error_log.read_text("utf-8")
    records = [r for r in read_jsonl(error_log) if r["level"] == "ERROR"]
    assert len(records) == 1
    record = records[0]
    assert record["msg"] == "Address search failed unexpectedly: ValueError"
    # In ``exc``, where the error digest reads a stack: the traceback, ending
    # in the bare type.
    lines = record["exc"].splitlines()
    assert lines[0] == "Traceback (most recent call last):"
    assert any("in load_address" in line for line in lines)
    assert any("in parse" in line for line in lines)
    assert lines[-1] == "ValueError"


def test_address_search_that_finds_nothing_is_not_an_error(
    qapp, caplog
):  # pylint: disable=unused-argument
    coordinator, _ = _lookup(mock.Mock(return_value=None))

    with (
        mock.patch("shippy.gui.shipping_coordinators.QMessageBox.warning") as box,
        caplog.at_level(logging.INFO, logger="shippy.gui"),
    ):
        coordinator.load_address()

    box.assert_called_once()
    assert [r.levelname for r in caplog.records] == ["INFO"]
    assert "123 Main" not in caplog.records[0].getMessage()


def test_address_search_without_google_maps_is_logged_as_error(
    qapp, caplog
):  # pylint: disable=unused-argument
    coordinator, _ = _lookup(None)

    with (
        mock.patch("shippy.gui.shipping_coordinators.QMessageBox.critical") as box,
        caplog.at_level(logging.INFO, logger="shippy.gui"),
    ):
        coordinator.load_address()

    box.assert_called_once()
    assert [r.levelname for r in caplog.records] == ["ERROR"]


@pytest.mark.parametrize(
    ("error", "level"),
    [
        (transport_error("/maps/api/place/autocomplete/json"), "WARNING"),
        (
            googlemaps.exceptions.ApiError("REQUEST_DENIED", f"bad key {MAPS_KEY}"),
            "ERROR",
        ),
    ],
)
def test_failed_address_suggestions_reach_the_error_log_without_key_or_input(
    qapp, error_log, error, level
):  # pylint: disable=unused-argument
    """A Wi-Fi blip or a revoked key while a volunteer types in the search."""
    gmaps = mock.Mock()
    gmaps.places_autocomplete.side_effect = error
    worker = GoogleMapsLookupWorker(gmaps, TYPED, request_id=1)
    emitted = []
    worker.error_occurred.connect(lambda *args: emitted.append(args))

    worker.run()  # On this thread: the lookup itself, not the QThread.

    assert len(emitted) == 1 and not leaks(emitted[0][1])
    text = error_log.read_text("utf-8")
    assert not leaks(text)
    records = read_jsonl(error_log)
    assert [r["level"] for r in records] == [level]
    assert records[0]["msg"].startswith("Google Maps address suggestions failed: ")


def test_unreadable_config_is_logged_without_its_lines(tmp_path, monkeypatch, caplog):
    """configparser repeats the line it can't parse, e.g. a key missing '='."""
    config_path = tmp_path / "config.ini"
    config_path.write_text("[easypost]\napikey EZAKSECRETSECRETSECRET1234\n")
    shown = []
    monkeypatch.setattr(gui_main, "_show_config_error", shown.append)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit):
        gui_main._load_required_config(  # pylint: disable=protected-access
            str(config_path)
        )

    assert "SECRET" in shown[0]  # The dialog is unchanged.
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert [r.getMessage() for r in errors] == [
        "Could not read config.ini: ParsingError at line 2"
    ]
    assert errors[0].exc_info is None


def test_config_manager_logs_config_errors_without_their_text(tmp_path, caplog):
    config_path = tmp_path / "config.ini"
    config_path.write_text("[easypost]\napikey EZAKSECRETSECRETSECRET1234\n")

    with caplog.at_level(logging.ERROR, logger="shippy.gui.core.config_manager"):
        assert ConfigManager(str(config_path)).load() is False

    assert [r.getMessage() for r in caplog.records] == [
        "Config Load Error: ParsingError at line 2"
    ]
    assert caplog.records[0].exc_info is None
