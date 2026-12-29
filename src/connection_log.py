"""Connection traffic tap for the Logging Connections window.

Each network data source reports what it sends and receives with
:func:`log`.  Received text reaches a viewer only while that source is
being logged (only one source is logged at a time), so a received line from
any other source costs one string comparison.  Sources that must format or
decode received text to log it should check :func:`is_logging` first.

Sent lines and connection events are low-volume and mostly happen when a
session opens (login, priming command), usually before a viewer is open.
They are therefore kept at all times in a short per-source history, which
:func:`start` returns so the viewer can show the session from its start.

:func:`log` is called from the sources' background threads; the sink passed
to :func:`start` must therefore be thread-safe (the window's sink emits a Qt
signal, which queues the line to the main thread).

Example usage::

    earlier = connection_log.start("T3", sink)  # sink(source, dir, text, t)
    connection_log.log("T3", connection_log.SENT, "NC3G-3")
    connection_log.stop()
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

# Source names, in the order the window offers them
SOURCES: tuple[str, ...] = (
    "PSKR",
    "T1",
    "T2",
    "T3",
    "T4",
    "WSPR",
    "WSJT-X",
    "Rig",
    "SpaceWx",
)

# Directions of a logged line
SENT: str = "sent"
RECEIVED: str = "received"
EVENT: str = "event"  # connection state changes and errors, not session text

# Sent lines and events kept per source while no viewer is logging it
HISTORY_LINES: int = 200

# Callable receiving (source, direction, text, unix time) for each logged line
TrafficSink = Callable[[str, str, str, float], None]

# One logged line: (unix time, direction, text)
LogEntry = tuple[float, str, str]

# The one source being logged and where its lines go; written by the main
# thread, read by the source threads (single-reference reads are GIL-safe).
# _lock keeps start()'s history snapshot and the live lines from overlapping.
_active_source: str = ""
_sink: TrafficSink | None = None
_history: dict[str, deque[LogEntry]] = {
    source: deque(maxlen=HISTORY_LINES) for source in SOURCES
}
_lock: threading.Lock = threading.Lock()


def start(source: str, sink: TrafficSink) -> list[LogEntry]:
    """Start logging one source, replacing any source logged before.

    Parameters
    ----------
    source : str
        One of :data:`SOURCES`.
    sink : TrafficSink
        Called with ``(source, direction, text, unix_time)`` for each line
        logged from now on, from the source's own thread; must be
        thread-safe.

    Returns
    -------
    list of LogEntry
        The source's sent lines and events logged before this call, oldest
        first, as ``(unix_time, direction, text)``; none of them is passed to
        *sink*.
    """
    global _active_source, _sink
    with _lock:
        _sink = sink
        _active_source = source
        return list(_history.get(source, ()))


def stop() -> None:
    """Stop logging; safe to call when nothing is being logged."""
    global _active_source, _sink
    with _lock:
        _active_source = ""
        _sink = None


def is_logging(source: str) -> bool:
    """Return ``True`` when *source* is the source being logged.

    Parameters
    ----------
    source : str
        Source name, one of :data:`SOURCES`.

    Returns
    -------
    bool
        ``True`` if lines logged for *source* reach a viewer.
    """
    return source == _active_source


def log(source: str, direction: str, text: str) -> None:
    """Record one line of a source's traffic.

    Sent lines and events are always kept in the source's history; every
    line is passed to the viewer while *source* is being logged.

    Parameters
    ----------
    source : str
        Source name, one of :data:`SOURCES`.
    direction : str
        :data:`SENT`, :data:`RECEIVED` or :data:`EVENT`.
    text : str
        The text sent or received (may span several lines), or a short
        description of the event.
    """
    if direction == RECEIVED and source != _active_source:
        return
    unix_time = time.time()
    with _lock:
        if direction != RECEIVED and source in _history:
            _history[source].append((unix_time, direction, text))
        if source == _active_source and _sink is not None:
            _sink(source, direction, text, unix_time)
