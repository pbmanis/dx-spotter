"""Logging Connections window for DX Spotter (File → Logging Connections…).

A non-modal window that shows the live traffic of one connection, chosen
from a drop-down (PSKR, T1-T4, WSPR, WSJT-X, Rig): text sent in red, text
received in white, connection events in gray, each line stamped with the
UTC time.  Logging runs only while the window is shown; closing it (Exit,
the close box or Escape) stops logging, and showing it again resumes the
selected connection.  The text is kept until **Clear** is pressed.

Lines arrive from the sources' background threads through
:mod:`connection_log`; a queued Qt signal moves them to the main thread.
"""

from __future__ import annotations

import html
import time

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QFontDatabase, QHideEvent, QShowEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import connection_log

# Lines kept in the window; the oldest are dropped beyond this (PSKR can
# deliver many messages per second)
_MAX_LINES: int = 20_000

# (color, plain-text marker) per direction; the marker survives Copy
_STYLE: dict[str, tuple[str, str]] = {
    connection_log.SENT: ("#ff5555", ">>"),
    connection_log.RECEIVED: ("#ffffff", "<<"),
    connection_log.EVENT: ("#9a9a9a", "--"),
}
_TIME_COLOR: str = "#777777"
_BACKGROUND: str = "#1e1e1e"
_PLACEHOLDER: str = "Select a connection…"


def _visible(text: str) -> str:
    # Show control characters (e.g. the bell some nodes send) as \xNN.
    return "".join(
        c if c.isprintable() or c == "\t" else f"\\x{ord(c):02x}" for c in text
    )


class ConnectionLogWindow(QDialog):
    """Window showing the live sent / received text of one connection.

    Parameters
    ----------
    parent : QWidget or None, optional
        Parent window (the main window); the log window stays non-modal.
    """

    # (source, direction, text, unix time); emitted from source threads
    _traffic = pyqtSignal(str, str, str, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Logging Connections")
        self.setModal(False)
        self.resize(820, 520)
        # Time of the last line shown per source, so reopening the window
        # does not repeat history already shown
        self._shown_until: dict[str, float] = {}

        self._source_combo = QComboBox()
        self._source_combo.addItem(_PLACEHOLDER)
        self._source_combo.addItems(connection_log.SOURCES)
        self._source_combo.currentIndexChanged.connect(self._on_source_changed)

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setMaximumBlockCount(_MAX_LINES)
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self._text.setStyleSheet(
            f"QPlainTextEdit {{ background: {_BACKGROUND}; color: #ffffff; }}"
        )

        copy_btn = QPushButton("Copy")
        copy_btn.setToolTip("Copy all of the log text to the clipboard")
        copy_btn.clicked.connect(self._copy)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._text.clear)
        exit_btn = QPushButton("Exit")
        exit_btn.setToolTip("Close the window and stop logging")
        exit_btn.clicked.connect(self.close)

        top = QHBoxLayout()
        top.addWidget(QLabel("Connection:"))
        top.addWidget(self._source_combo)
        top.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        for button in (copy_btn, clear_btn, exit_btn):
            button.setAutoDefault(False)  # Return must not close the window
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self._text, 1)
        layout.addLayout(buttons)

        self._traffic.connect(self._append)

    @property
    def source(self) -> str:
        """Name of the selected connection, or ``''`` when none is selected."""
        if self._source_combo.currentIndex() <= 0:
            return ""
        return self._source_combo.currentText()

    # -- logging on / off ----------------------------------------------------

    def _start_logging(self) -> None:
        # Route the selected source's traffic to this window (or stop), after
        # showing the sent lines and events logged since this window last
        # showed the source (the session's login usually happened before).
        source = self.source
        if not source:
            connection_log.stop()
            return
        shown_until = self._shown_until.get(source, 0.0)
        earlier = [
            entry
            for entry in connection_log.start(source, self._on_traffic)
            if entry[0] > shown_until
        ]
        if earlier:
            self._append(
                source,
                connection_log.EVENT,
                f"{source}: earlier sent lines and events (received text is "
                f"logged only while this window is open)",
                earlier[0][0],
            )
            for unix_time, direction, text in earlier:
                self._append(source, direction, text, unix_time)
        self._append(source, connection_log.EVENT, f"logging {source}", time.time())

    def _on_traffic(
        self, source: str, direction: str, text: str, unix_time: float
    ) -> None:
        # connection_log sink; runs on the source's thread.
        self._traffic.emit(source, direction, text, unix_time)

    def _on_source_changed(self, _index: int) -> None:
        if self.isVisible():
            self._start_logging()

    def showEvent(self, event: QShowEvent | None) -> None:
        """Resume logging the selected connection when the window is shown."""
        super().showEvent(event)
        self._start_logging()

    def hideEvent(self, event: QHideEvent | None) -> None:
        """Stop logging when the window is closed (Exit, close box, Escape)."""
        connection_log.stop()
        super().hideEvent(event)

    # -- display -------------------------------------------------------------

    def _append(self, source: str, direction: str, text: str, unix_time: float) -> None:
        # Add one logged item; a multi-line item is time-stamped on its first
        # line only.  Lines queued for a source that is no longer selected are
        # dropped.
        if source != self.source:
            return
        self._shown_until[source] = unix_time
        color, marker = _STYLE.get(direction, _STYLE[connection_log.EVENT])
        stamp = time.strftime("%H:%M:%S", time.gmtime(unix_time))
        stamp += f".{int(unix_time * 1000) % 1000:03d}Z"
        indent = " " * len(stamp)
        for number, line in enumerate(text.splitlines() or [""]):
            prefix = stamp if number == 0 else indent
            self._text.appendHtml(
                f'<span style="white-space:pre; color:{_TIME_COLOR}">{prefix} '
                f'</span><span style="white-space:pre; color:{color}">'
                f"{html.escape(f'{marker} {_visible(line)}')}</span>"
            )

    def _copy(self) -> None:
        # Copy the whole log as plain text (the >> / << / -- markers show the
        # direction).
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._text.toPlainText())
