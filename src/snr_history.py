"""Recent SNR reports per station, and a popup plot of them.

:class:`SnrHistory` keeps the SNR reports of the last
:data:`SNR_HISTORY_MINUTES` minutes, by callsign and band: every WSJT-X
decode, and the PSK Reporter and DX cluster reports that pass the app's
filters, including those the reshow gates keep out of the spot table.
:class:`SnrHistoryPopup` plots those reports over a parent widget (the
grayline map), one color per station, against minutes relative to the time
the plot was made (0 at the right, history negative); in the map's WSPR
mode it plots the queried wspr.live spots over the whole WSPR window
instead.  WSJT-X reports are
circles joined by a line; PSK Reporter and cluster reports are symbols by
mode (:data:`MODE_SYMBOLS`), and WSPR map reports by band
(:data:`BAND_SYMBOLS`), open for stations this station heard and filled for
stations spotting it, which are also joined by a line per band
(:data:`LINE_SOURCES`).  The local WSJT-X reports are the most salient:
for a station with WSJT-X reports, they are drawn on top and its PSK
Reporter and cluster symbols are partly transparent
(:data:`SECONDARY_ALPHA`).  The SNR axis starts at :data:`SNR_RANGE_DB`, and
the background color is set with :meth:`SnrHistoryPopup.set_background`.
The plot zooms and pans like any pyqtgraph plot, and hides when the mouse
leaves it or on a command-click on it.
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
# SNR axis range (dB) when the popup is shown; zoom and pan can change it.
SNR_RANGE_DB: tuple[float, float] = (-30.0, 10.0)
# Report source -> legend label, in drawing order.  "wspr": WSPR stations
# this station heard; "wsprlive": stations that heard this station's WSPR
# transmissions (wspr.live).
SOURCE_LABELS: dict[str, str] = {
    "wsjt": "WSJT-X",
    "wspr": "I heard",
    "wsprlive": "spotting me",
    "psk": "PSKR",
    "cluster": "Cluster",
}
# WSJT-X reports share one receiver (this station); they are drawn as
# circles whatever the mode.
WSJT_SYMBOL: str = "o"
# Sources whose reports are joined by a line per series: WSJT-X, and the
# reports of one station spotting this station's WSPR transmissions on one
# band (WSPR map).
LINE_SOURCES: frozenset[str] = frozenset({"wsjt", "wsprlive"})
# PSK Reporter and cluster report symbols by mode; other modes use
# OTHER_MODE_SYMBOL.
MODE_SYMBOLS: dict[str, str] = {
    "CW": "t",
    "FT8": "s",
    "FT4": "s",
    "FT2": "s",
    "SSB": "star",
}
OTHER_MODE_SYMBOL: str = "d"
# WSPR map report symbols by band (the band takes the place of the mode)
BAND_SYMBOLS: dict[str, str] = {
    "160M": "h",
    "80M": "p",
    "60M": "t3",
    "40M": "t2",
    "30M": "arrow_down",
    "20M": "s",
    "17M": "t",
    "15M": "d",
    "12M": "star",
    "10M": "t1",
    "6M": "o",
}
# Sources drawn as open symbols in the station color (WSPR stations this
# station heard), so they differ from the filled "spotting me" symbols.
OPEN_SYMBOL_SOURCES: frozenset[str] = frozenset({"wspr"})
SYMBOL_SIZE_PX: int = 7
SYMBOL_SIZES_PX: dict[str, int] = {"star": 10}  # symbols that look small at 7 px
DEFAULT_BACKGROUND: str = "black"
# Vertical spacing between legend rows (px); negative tightens the rows.
LEGEND_ROW_SPACING_PX: int = -8
# Opacity of a station's PSK Reporter and cluster symbols when it also has
# WSJT-X reports, so the local WSJT-X reports stand out (drawn on top).
SECONDARY_ALPHA: float = 0.63


def _tick_step(span_min: float, max_ticks: int) -> int:
    # Smallest step in TICK_STEPS_MIN giving at most max_ticks over the span.
    for step in TICK_STEPS_MIN:
        if span_min / step <= max_ticks:
            return step
    return TICK_STEPS_MIN[-1]


def _period_text(minutes: int) -> str:
    # "45 min", or whole hours from 2 hours on ("24 h").
    return f"{minutes // 60} h" if minutes >= 120 else f"{minutes} min"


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
    """Recent SNR reports by callsign and band, tagged with their source and mode.

    Parameters
    ----------
    max_age_secs : float, optional
        Reports older than this many seconds are dropped.
    """

    def __init__(self, max_age_secs: float = SNR_HISTORY_MINUTES * 60.0) -> None:
        self._max_age_secs: float = max_age_secs
        # (call, band) -> (unix_time, snr, source, mode) reports, oldest first
        self._reports: dict[tuple[str, str], deque[tuple[float, int, str, str]]] = {}
        self._last_prune: float = 0.0

    def add(
        self, call: str, band: str, unix_time: float, snr: int, source: str, mode: str
    ) -> None:
        """Record one SNR report.

        Parameters
        ----------
        call : str
            Callsign of the station heard.
        band : str
            Band of the report (e.g. ``'40m'``).
        unix_time : float
            Time of the report (Unix seconds).
        snr : int
            Signal-to-noise ratio in dB.
        source : str
            Report source, a key of :data:`SOURCE_LABELS`.
        mode : str
            Mode of the report (e.g. ``'FT8'``, ``'CW'``; may be empty).
        """
        self._reports.setdefault((call, band), deque()).append(
            (unix_time, snr, source, mode)
        )
        now: float = time.time()
        if now - self._last_prune >= PRUNE_INTERVAL_SECS:
            self._prune(now)

    def reports(
        self, call: str, band: str | None = None
    ) -> list[tuple[float, int, str, str]]:
        """Return the recent reports for a callsign on a band, oldest first.

        Parameters
        ----------
        call : str
            Callsign to look up.
        band : str or None, optional
            Band of the reports; ``None`` returns the reports of every band.

        Returns
        -------
        list of tuple[float, int, str, str]
            ``(unix_time, snr, source, mode)`` reports within the history
            period, by time; empty if the station has not been heard on the
            band in that time.
        """
        cutoff: float = time.time() - self._max_age_secs
        return sorted(
            report
            for (report_call, report_band), band_reports in self._reports.items()
            if report_call == call and (band is None or report_band == band)
            for report in band_reports
            if report[0] >= cutoff
        )

    def all_reports(self) -> list[tuple[str, str, float, int, str, str]]:
        """Return every recent report, for saving.

        Returns
        -------
        list of tuple[str, str, float, int, str, str]
            ``(call, band, unix_time, snr, source, mode)`` reports within the
            history period; pass each to :meth:`add` to restore it.
        """
        cutoff: float = time.time() - self._max_age_secs
        return [
            (call, band, *report)
            for (call, band), band_reports in self._reports.items()
            for report in band_reports
            if report[0] >= cutoff
        ]

    def clear(self) -> None:
        """Forget all reports."""
        self._reports.clear()

    def _prune(self, now: float) -> None:
        # Drop expired reports, and (call, band) entries left with none.
        self._last_prune = now
        cutoff: float = now - self._max_age_secs
        for key in list(self._reports):
            reports: deque[tuple[float, int, str, str]] = self._reports[key]
            while reports and reports[0][0] < cutoff:
                reports.popleft()
            if not reports:
                del self._reports[key]


class SnrHistoryPopup(QFrame):
    """Popup plot of recent SNR reports: one color per station, symbols by source and mode.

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
    background : str, optional
        Plot background color (a Qt color name or ``'#rrggbb'``); see
        :meth:`set_background`.
    """

    def __init__(self, parent: QWidget, background: str = DEFAULT_BACKGROUND) -> None:
        super().__init__(parent)
        self._area_widget: QWidget = parent
        self.setFrameShape(QFrame.Shape.Box)
        self.plot: pg.PlotWidget = pg.PlotWidget(axisItems={"bottom": _MinutesAxis()})
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setMenuEnabled(False)
        self._legend: pg.LegendItem = self.plot.addLegend(
            offset=(-10, 10), labelTextSize="8pt", verSpacing=LEGEND_ROW_SPACING_PX
        )
        self._foreground: QColor = QColor("white")
        self.set_background(background)
        self.plot.scene().sigMouseClicked.connect(self._on_clicked)
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addWidget(self.plot)
        self.resize(*POPUP_SIZE_PX)
        self.hide()

    def set_background(self, color: str) -> None:
        """Set the plot background color.

        Text, axes, the legend frame and symbol outlines are drawn in white
        on a dark background and in black on a light one.

        Parameters
        ----------
        color : str
            A Qt color name or ``'#rrggbb'``; an invalid color falls back to
            :data:`DEFAULT_BACKGROUND`.
        """
        background: QColor = QColor(color)
        if not background.isValid():
            background = QColor(DEFAULT_BACKGROUND)
        self._foreground = QColor("white" if background.lightnessF() < 0.5 else "black")
        self.setStyleSheet(f"SnrHistoryPopup {{ background: {background.name()}; }}")
        self.plot.setBackground(background)
        for name in ("left", "bottom"):
            axis: pg.AxisItem = self.plot.getAxis(name)
            axis.setPen(self._foreground)
            axis.setTextPen(self._foreground)
        self.plot.setLabel("left", "SNR (dB)", color=self._foreground.name())
        legend_fill: QColor = QColor(background)
        legend_fill.setAlpha(170)
        self._legend.setBrush(legend_fill)
        self._legend.setPen(self._foreground)
        self._legend.setLabelTextColor(self._foreground)

    def show_reports(
        self,
        reports: dict[str, list[tuple[float, int, str, str]]],
        at: QPoint,
        period_minutes: int | None = None,
    ) -> None:
        """Plot the reports of each station and show the popup at a point.

        Parameters
        ----------
        reports : dict[str, list[tuple[float, int, str, str]]]
            ``(unix_time, snr, source, mode)`` reports by callsign.  Each
            station is drawn in its own color: its WSJT-X reports as circles
            joined by a line, its PSK Reporter and cluster reports as symbols
            by mode (:data:`MODE_SYMBOLS`); stations spotting this station
            on WSPR are joined by a line per band.  Each (station, source) series,
            and for PSK Reporter and cluster each mode, is named in the
            legend.  Times are shown in minutes relative to now.  For a
            station with WSJT-X reports, those are drawn on top and its
            other reports with :data:`SECONDARY_ALPHA` opacity.
        at : QPoint
            Click point in the parent's coordinates.
        period_minutes : int or None, optional
            Period of the reports (e.g. the WSPR map window), shown in the
            title and spanned by the time axis; None for the
            :data:`SNR_HISTORY_MINUTES` of :class:`SnrHistory`, with the time
            axis spanning the reports shown.
        """
        self.plot.clear()  # also removes the legend entries
        now: float = time.time()
        earliest: float = now
        self.plot.setLabel(
            "bottom",
            f"Minutes relative to {time.strftime('%H:%M:%S', time.gmtime(now))} UTC",
            color=self._foreground.name(),
        )
        heard: dict[str, list[tuple[float, int, str, str]]] = {
            call: call_reports for call, call_reports in reports.items() if call_reports
        }
        # (call, color, source, mode, reports) per series: WSJT-X one per
        # station, PSK Reporter and cluster one per station and mode
        all_series: list[
            tuple[str, str, str, str, list[tuple[float, int, str, str]]]
        ] = []
        for index, (call, call_reports) in enumerate(heard.items()):
            color: str = SERIES_COLORS[index % len(SERIES_COLORS)]
            for source in SOURCE_LABELS:
                source_reports: list[tuple[float, int, str, str]] = sorted(
                    report for report in call_reports if report[2] == source
                )
                if source == "wsjt":
                    if source_reports:
                        all_series.append((call, color, source, "", source_reports))
                    continue
                for mode in sorted({report[3] for report in source_reports}):
                    all_series.append(
                        (
                            call,
                            color,
                            source,
                            mode,
                            [report for report in source_reports if report[3] == mode],
                        )
                    )
        # Set before the entries are added: changing it afterwards keeps the
        # old rows' spacing.
        self._legend.setColumnCount(1 if len(all_series) <= LEGEND_ROWS else 2)
        with_wsjt: set[str] = {
            series[0] for series in all_series if series[2] == "wsjt"
        }
        for call, color, source, mode, series in all_series:
            wsjt: bool = source == "wsjt"
            times: np.ndarray = np.array([report[0] for report in series])
            # connect[i] joins point i to i + 1; break the line at long gaps.
            connect: np.ndarray = np.append(np.diff(times) <= MAX_GAP_SECONDS, False)
            alpha: float = SECONDARY_ALPHA if call in with_wsjt and not wsjt else 1.0
            fill: QColor = pg.mkColor(color)
            fill.setAlphaF(alpha)
            outline: QColor = QColor(self._foreground)
            outline.setAlphaF(alpha)
            symbol: str = (
                WSJT_SYMBOL
                if wsjt
                else MODE_SYMBOLS.get(
                    mode.upper(), BAND_SYMBOLS.get(mode.upper(), OTHER_MODE_SYMBOL)
                )
            )
            open_symbol: bool = source in OPEN_SYMBOL_SOURCES
            item: pg.PlotDataItem = self.plot.plot(
                (times - now) / 60.0,
                [report[1] for report in series],
                pen=pg.mkPen(color, width=2) if source in LINE_SOURCES else None,
                connect=connect,
                symbol=symbol,
                symbolSize=SYMBOL_SIZES_PX.get(symbol, SYMBOL_SIZE_PX),
                symbolBrush=None if open_symbol else fill,
                symbolPen=pg.mkPen(fill, width=1.5)
                if open_symbol
                else pg.mkPen(outline, width=1),
                name=(
                    f"{call} {SOURCE_LABELS[source]}"
                    if wsjt
                    else f"{call} {SOURCE_LABELS[source]} {mode or '?'}"
                ),
            )
            if wsjt:
                item.setZValue(1)  # above the PSK Reporter and cluster symbols
            earliest = min(earliest, float(times[0]))
        unheard: list[str] = [call for call in reports if call not in heard]
        title: str = (
            f"SNR reports, last {_period_text(period_minutes or SNR_HISTORY_MINUTES)}"
        )
        if unheard:
            title += f"; none for: {', '.join(unheard)}"
        self.plot.setTitle(title, color=self._foreground.name(), size="9pt")
        self.plot.setYRange(*SNR_RANGE_DB, padding=0.0)  # also undoes an earlier zoom
        span_min: float = (
            period_minutes if period_minutes is not None else (now - earliest) / 60.0
        )
        self.plot.setXRange(-_axis_start(span_min), 0.0, padding=TIME_AXIS_PADDING)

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
