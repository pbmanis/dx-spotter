"""Recent SNR reports per station, and a popup plot of them.

:class:`SnrHistory` keeps the SNR reports of the last
:data:`SNR_HISTORY_MINUTES` minutes, by callsign and source: every WSJT-X
decode, and the PSK Reporter and DX cluster reports that pass the app's
filters, including those the reshow gates keep out of the spot table.
:class:`SnrHistoryPopup` plots those reports over a parent widget (the
grayline map), one color per station and one symbol per source
(:data:`SOURCE_STYLES`); it hides when the mouse leaves it or on a
command-click on it.
"""

from __future__ import annotations

import time
from collections import deque

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtWidgets import QFrame, QVBoxLayout, QWidget
from pyqtgraph.GraphicsScene.mouseEvents import MouseClickEvent

from propagation_gui import MAX_GAP_SECONDS, SERIES_COLORS

SNR_HISTORY_MINUTES: int = 60  # reports older than this are dropped
PRUNE_INTERVAL_SECS: float = 60.0  # stale calls are removed at most this often
POPUP_SIZE_PX: tuple[int, int] = (520, 320)
LEGEND_ROWS: int = 3  # the legend uses two columns beyond this many series
POPUP_MARGIN_PX: int = 10  # the click point lies this far inside the popup
# Report source -> (legend label, symbol, joined by a line).  Only WSJT-X
# reports share one receiver (this station), so only they are joined.
SOURCE_STYLES: dict[str, tuple[str, str, bool]] = {
    "wsjt": ("WSJT-X", "o", True),
    "psk": ("PSKR", "s", False),
    "cluster": ("Cluster", "t", False),
}


class SnrHistory:
    """Recent SNR reports by callsign, tagged with their source.

    Parameters
    ----------
    max_age_secs : float, optional
        Reports older than this many seconds are dropped.
    """

    def __init__(self, max_age_secs: float = SNR_HISTORY_MINUTES * 60.0) -> None:
        self._max_age_secs: float = max_age_secs
        self._reports: dict[str, deque[tuple[float, int, str]]] = {}
        self._last_prune: float = 0.0

    def add(self, call: str, unix_time: float, snr: int, source: str) -> None:
        """Record one SNR report.

        Parameters
        ----------
        call : str
            Callsign of the station heard.
        unix_time : float
            Time of the report (Unix seconds).
        snr : int
            Signal-to-noise ratio in dB.
        source : str
            Report source, a key of :data:`SOURCE_STYLES`.
        """
        self._reports.setdefault(call, deque()).append((unix_time, snr, source))
        now: float = time.time()
        if now - self._last_prune >= PRUNE_INTERVAL_SECS:
            self._prune(now)

    def reports(self, call: str) -> list[tuple[float, int, str]]:
        """Return the recent reports for a callsign, oldest first.

        Parameters
        ----------
        call : str
            Callsign to look up.

        Returns
        -------
        list of tuple[float, int, str]
            ``(unix_time, snr, source)`` reports within the history period,
            in arrival order; empty if the station has not been heard in
            that time.
        """
        cutoff: float = time.time() - self._max_age_secs
        return [report for report in self._reports.get(call, ()) if report[0] >= cutoff]

    def clear(self) -> None:
        """Forget all reports."""
        self._reports.clear()

    def _prune(self, now: float) -> None:
        # Drop expired reports, and calls left with none.
        self._last_prune = now
        cutoff: float = now - self._max_age_secs
        for call in list(self._reports):
            reports: deque[tuple[float, int, str]] = self._reports[call]
            while reports and reports[0][0] < cutoff:
                reports.popleft()
            if not reports:
                del self._reports[call]


class SnrHistoryPopup(QFrame):
    """Popup plot of recent SNR reports: one color per station, one symbol per source.

    The popup is placed over its parent widget with the click point just
    inside its top-left corner, so the mouse starts inside it.  It hides when
    the mouse leaves it or on a command-click on it.

    Parameters
    ----------
    parent : QWidget
        Widget the popup is drawn over (e.g. the map's viewport).
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._area_widget: QWidget = parent
        self.setFrameShape(QFrame.Shape.Box)
        self.setStyleSheet("SnrHistoryPopup { background: white; }")
        self.plot: pg.PlotWidget = pg.PlotWidget(
            background="w", axisItems={"bottom": pg.DateAxisItem(utcOffset=0)}
        )
        self.plot.setLabel("left", "SNR (dB)")
        self.plot.setLabel("bottom", "Time (UTC)")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self._legend: pg.LegendItem = self.plot.addLegend(
            offset=(-10, 10),
            labelTextColor="k",
            labelTextSize="8pt",
            brush=(255, 255, 255, 170),
            pen="k",
        )
        self.plot.scene().sigMouseClicked.connect(self._on_clicked)
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(self.plot)
        self.resize(*POPUP_SIZE_PX)
        self.hide()

    def show_reports(
        self, reports: dict[str, list[tuple[float, int, str]]], at: QPoint
    ) -> None:
        """Plot the reports of each station and show the popup at a point.

        Parameters
        ----------
        reports : dict[str, list[tuple[float, int, str]]]
            ``(unix_time, snr, source)`` reports by callsign.  Each station
            is drawn in its own color, each source with its own symbol, and
            each (station, source) series is named in the legend.
        at : QPoint
            Click point in the parent's coordinates.
        """
        self.plot.clear()  # also removes the legend entries
        now: float = time.time()
        earliest: float = now
        heard: dict[str, list[tuple[float, int, str]]] = {
            call: call_reports for call, call_reports in reports.items() if call_reports
        }
        for index, (call, call_reports) in enumerate(heard.items()):
            color: str = SERIES_COLORS[index % len(SERIES_COLORS)]
            for source, (label, symbol, joined) in SOURCE_STYLES.items():
                series: list[tuple[float, int, str]] = sorted(
                    report for report in call_reports if report[2] == source
                )
                if not series:
                    continue
                times: np.ndarray = np.array([report[0] for report in series])
                # connect[i] joins point i to i + 1; break the line at long gaps.
                connect: np.ndarray = np.append(
                    np.diff(times) <= MAX_GAP_SECONDS, False
                )
                self.plot.plot(
                    times,
                    [report[1] for report in series],
                    pen=pg.mkPen(color, width=2) if joined else None,
                    connect=connect,
                    symbol=symbol,
                    symbolSize=7,
                    symbolBrush=color,
                    symbolPen=pg.mkPen("black", width=1),
                    name=f"{call} {label}",
                )
                earliest = min(earliest, float(times[0]))
        self._legend.setColumnCount(1 if len(self._legend.items) <= LEGEND_ROWS else 2)
        unheard: list[str] = [call for call in reports if call not in heard]
        title: str = f"SNR reports, last {SNR_HISTORY_MINUTES} min"
        if unheard:
            title += f"; none for: {', '.join(unheard)}"
        self.plot.setTitle(title, color="k", size="9pt")
        self.plot.setXRange(earliest if earliest < now else now - 60.0, now)

        area = self._area_widget.rect()
        x: int = min(at.x() - POPUP_MARGIN_PX, area.width() - self.width() - 2)
        y: int = min(at.y() - POPUP_MARGIN_PX, area.height() - self.height() - 2)
        self.move(max(x, 2), max(y, 2))
        self.raise_()
        self.show()

    def leaveEvent(self, event: QEvent | None) -> None:
        super().leaveEvent(event)
        self.hide()

    def _on_clicked(self, event: MouseClickEvent) -> None:
        # A command-click (ControlModifier in Qt on macOS) on the plot hides it.
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.accept()
            self.hide()
