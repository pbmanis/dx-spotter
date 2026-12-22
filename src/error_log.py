"""Session error log for DX Spotter.

Each run of the app writes its own log file under the application-support
directory, holding only errors and connection events (not the console
output).  Each error entry carries its traceback and a snapshot of the app
state at that moment (filters, connection status, spot table state), taken
from a provider set by :func:`start_session`.  Only the most recent
:data:`KEEP_SESSIONS` session logs are kept.

Uncaught exceptions are captured through :data:`sys.excepthook` (which
includes exceptions in Qt slots) and :data:`threading.excepthook`.  The
hook installed by :func:`start_session` records the exception, then chains
to the hook installed before it (the app's, which closes the network
connections, shows the exit report and exits).  Code that catches an
exception itself reports it with :func:`log_exception`; connection events
are reported with :func:`log_event`.

Log location: ``~/Library/Application Support/DXSpotter/logs/session-<UTC>.log``
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from types import TracebackType

from appconfig import config_path

LOG_DIR: Path = config_path().parent / "logs"
KEEP_SESSIONS: int = 4

# Returns the app state as label -> value; may be called from any thread.
StateProvider = Callable[[], dict[str, str]]

_logger: logging.Logger = logging.getLogger("dxspotter.errors")
_logger.propagate = False
_logger.addHandler(logging.NullHandler())  # silent until start_session
_state_provider: StateProvider | None = None


def start_session(state_provider: StateProvider, version: str) -> Path:
    """Open this session's log file and capture uncaught exceptions.

    Older session logs beyond the newest :data:`KEEP_SESSIONS` are removed.
    Call once at startup, after pyqtgraph is imported (it replaces
    :data:`sys.excepthook`, and the hook installed here chains to it).

    Parameters
    ----------
    state_provider : StateProvider
        Returns the app state to record with each error, as label -> value.
        Called from the thread that reports the error.
    version : str
        App version, written in the log header.

    Returns
    -------
    Path
        The session log file.
    """
    global _state_provider
    _state_provider = state_provider
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path: Path = LOG_DIR / time.strftime("session-%Y%m%d-%H%M%SZ.log", time.gmtime())
    handler = logging.FileHandler(path, encoding="utf-8")
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    _logger.addHandler(handler)
    _logger.setLevel(logging.INFO)
    _logger.info("DX Spotter %s session started", version)
    _prune_old_sessions()

    previous_hook = sys.excepthook

    def _excepthook(
        exc_type: type[BaseException],
        exc: BaseException,
        tb: TracebackType | None,
    ) -> None:
        log_exception("Unhandled exception", (exc_type, exc, tb))
        previous_hook(exc_type, exc, tb)

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        name: str = args.thread.name if args.thread is not None else "?"
        log_exception(
            f"Unhandled exception in thread {name}",
            (args.exc_type, args.exc_value, args.exc_traceback),
        )
        threading.__excepthook__(args)

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook
    return path


def log_exception(
    context: str,
    exc_info: tuple[type[BaseException], BaseException | None, TracebackType | None]
    | None = None,
) -> None:
    """Record an exception with its traceback and the current app state.

    Parameters
    ----------
    context : str
        What was being done (e.g. ``'MQTT payload handling'``).
    exc_info : tuple, optional
        ``(type, value, traceback)``; defaults to the exception being
        handled (:func:`sys.exc_info`).
    """
    if exc_info is None:
        exc_info = sys.exc_info()  # type: ignore[assignment]
    assert exc_info is not None
    lines: list[str] = [f"{context} [thread {threading.current_thread().name}]"]
    lines += "".join(traceback.format_exception(*exc_info)).rstrip().splitlines()
    lines.append("App state:")
    lines += [f"  {label}: {value}" for label, value in _app_state().items()]
    _logger.error("\n    ".join(lines))


def log_event(message: str) -> None:
    """Record a connection event or other notable condition (no state snapshot).

    Parameters
    ----------
    message : str
        One-line description (e.g. ``'MQTT: disconnected (rc=7)'``).
    """
    _logger.warning(message)


def _app_state() -> dict[str, str]:
    # The provider's snapshot; a failing provider must not lose the error.
    if _state_provider is None:
        return {}
    try:
        return _state_provider()
    except Exception as exc:  # noqa: BLE001 - any failure is reported in the log
        return {"state unavailable": repr(exc)}


def _prune_old_sessions() -> None:
    # Remove all but the newest KEEP_SESSIONS logs (names sort by start time).
    logs: list[Path] = sorted(LOG_DIR.glob("session-*.log"))
    for old in logs[:-KEEP_SESSIONS]:
        try:
            old.unlink()
        except OSError as exc:
            print(f"Could not remove old log {old}: {exc}")
