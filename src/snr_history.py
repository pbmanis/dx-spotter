"""Recent SNR reports per station, and a popup plot of them.

:class:`SnrHistory` keeps the SNR reports of the last
:data:`SNR_HISTORY_MINUTES` minutes, by callsign and source: every WSJT-X
decode, and the PSK Reporter and DX cluster reports that pass the app's
filters, including those the reshow gates keep out of the spot table.
:class:`SnrHistoryPopup` plots those reports over a parent widget (the
grayline map), one color per station and one symbol per source
(:data:`SOURCE_STYLES`), against minutes relative to the time the plot was
made (0 at the right, history negative).  The local WSJT-X reports are the
most salient: for a station with WSJT-X reports, they are drawn on top and
its PSK Reporter and cluster symbols are partly transparent
(:data:`SECONDARY_ALPHA`).  It zooms and pans like any
pyqtgraph plot, and hides when the mouse leaves it or on a command-click on
it.
"""

from __future__ import annotations

import math
import time
from collections import deque

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFrame, QVBoxLayout, QWidget
from pyqtgraph.GraphicsScene.mouseEvents import MouseClickEvent

from propagation_gui import MAX_GAP_SECONDS, SERIES_COLORS

SNR_HISTORY_MINUTES: int = 60  # reports older than this are dropped
PRUNE_INTERVAL_SECS: float = 60.0  # stale calls are removed at most this often
POPUP_SIZE_PX: tuple[int, int] = (520, 320)
LEGEND_ROWS: int = 3  # the legend uses two columns beyond this many series
POPUP_MARGIN_PX: int = 10  # the click point lies this far inside the popup
# Minute steps for the time axis ticks.  Labeled major ticks use the smallest
# step giving at most MAX_MAJOR_TICKS over the shown span; unlabeled minor
# ticks at most MAX_MINOR_TICKS (every minute over the whole history).
TICK_STEPS_MIN: tuple[int, ...] = (1, 2, 5, 10, 15, 30, 60, 120, 240, 480, 1440)
MAX_MAJOR_TICKS: int = 8
MAX_MINOR_TICKS: int = 90
# Fraction of the span beyond each end of the time axis: room for half an end
# label, which pyqtgraph hides if it would extend past the axis.
TIME_AXIS_PADDING: float = 0.05
# Report source -> (legend label, symbol, joined by a line).  Only WSJT-X
# reports share one receiver (this station), so only they are joined.
SOURCE_STYLES: dict[str, tuple[str, str, bool]] = {
    "wsjt": ("WSJT-X", "o", True),
    "psk": ("PSKR", "s", False),
    "cluster": ("Cluster", "t", False),
}
# Opacity of a station's PSK Reporter and cluster symbols when it also has
# WSJT-X reports, so the local WSJT-X reports stand out (drawn on top).
SECONDARY_ALPHA: float = 0.63


def _tick_step(span_min: float, max_ticks: int) -> int:
    # Smallest step in TICK_STEPS_MIN giving at most max_ticks over the span.
    for step in TICK_STEPS_MIN:
        if span_min / step <= max_ticks:
            return step
    return TICK_STEPS_MIN[-1]


def _axis_start(span_min: float) -> int:
    # Minutes before the plot time at which the time axis starts: the span
    # rounded up to a whole number of major ticks, so both ends are labeled.
    start: int = max(math.ceil(span_min), 1)
    while start % (step := _tick_step(start, MAX_MAJOR_TICKS)):
        start += step - start % step
    return start


class _MinutesAxis(pg.AxisItem):
    # Time axis in minutes relative to the plot time, with labels on the
    # major ticks only; the tick steps follow the shown span (zoom).

    def __init__(self) -> None:
        super().__init__("bottom")
        self.setStyle(maxTextLevel=0)  # labels on the major ticks only

    def tickSpacing(
        self, minVal: float, maxVal: float, size: float
    ) -> list[tuple[float, float]]:
        span: float = maxVal - minVal
        return [
            (_tick_step(span, MAX_MAJOR_TICKS), 0.0),
            (_tick_step(span, MAX_MINOR_TICKS), 0.0),
        ]

    def tickStrings(
        self, values: list[float], scale: float, spacing: float
    ) -> list[str]:
        return [str(round(value)) for value in values]  # round() also drops "-0"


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
    the mouse leaves it or on a command-click on it.  The plot zooms and pans
    like any pyqtgraph plot (wheel, drag, right-drag, the "A" auto-range
    button); its context menu is off because opening it would move the mouse
    out of the popup and hide it.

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
            background="w", axisItems={"bottom": _MinutesAxis()}
        )
        self.plot.setLabel("left", "SNR (dB)")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setMenuEnabled(False)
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
            each (station, source) series is named in the legend.  Times are
            shown in minutes relative to now.  For a station with WSJT-X
            reports, those are drawn on top and its other reports with
            :data:`SECONDARY_ALPHA` opacity.
        at : QPoint
            Click point in the parent's coordinates.
        """
        self.plot.clear()  # also removes the legend entries
        now: float = time.time()
        earliest: float = now
        self.plot.setLabel(
            "bottom",
            f"Minutes relative to {time.strftime('%H:%M:%S', time.gmtime(now))} UTC",
        )
        heard: dict[str, list[tuple[float, int, str]]] = {
            call: call_reports for call, call_reports in reports.items() if call_reports
        }
        for index, (call, call_reports) in enumerate(heard.items()):
            color: str = SERIES_COLORS[index % len(SERIES_COLORS)]
            has_wsjt: bool = any(report[2] == "wsjt" for report in call_reports)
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
                alpha: float = SECONDARY_ALPHA if has_wsjt and source != "wsjt" else 1.0
                fill: QColor = pg.mkColor(color)
                fill.setAlphaF(alpha)
                outline: QColor = pg.mkColor("black")
                outline.setAlphaF(alpha)
                item: pg.PlotDataItem = self.plot.plot(
                    (times - now) / 60.0,
                    [report[1] for report in series],
                    pen=pg.mkPen(color, width=2) if joined else None,
                    connect=connect,
                    symbol=symbol,
                    symbolSize=7,
                    symbolBrush=fill,
                    symbolPen=pg.mkPen(outline, width=1),
                    name=f"{call} {label}",
                )
                if source == "wsjt":
                    item.setZValue(1)  # above the PSK Reporter and cluster symbols
                earliest = min(earliest, float(times[0]))
        self._legend.setColumnCount(1 if len(self._legend.items) <= LEGEND_ROWS else 2)
        unheard: list[str] = [call for call in reports if call not in heard]
        title: str = f"SNR reports, last {SNR_HISTORY_MINUTES} min"
        if unheard:
            title += f"; none for: {', '.join(unheard)}"
        self.plot.setTitle(title, color="k", size="9pt")
        self.plot.enableAutoRange(y=True)  # undo an earlier popup's zoom
        self.plot.setXRange(
            -_axis_start((now - earliest) / 60.0), 0.0, padding=TIME_AXIS_PADDING
        )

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
