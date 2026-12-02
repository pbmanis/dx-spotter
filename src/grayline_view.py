"""Grayline map pane for DX Spotter.

:class:`GraylineView` shows a :class:`~world_map.WorldMapWidget` centered on
the operator in one of two modes, chosen with the "Show" control:

* **Log** — the historical grayline display of :mod:`find_grayline_qsos`:
  logged QSOs inside a grayline path opening, for the date range chosen with
  the "Range" control (:data:`DATE_RANGES`).  The whole log is analyzed once,
  in a background thread, the first time it is needed; changing the range
  only re-filters the result.
* **Spots** — the spots currently shown in the Spots table (after all of its
  filters), each drawn from the reporter (triangle) to the DX station
  (circle) in the row's table color; the table's grays are drawn in
  :data:`SALIENT_GRAY_COLOR` so they stand out on the map.  The path (short
  or long) is chosen with :func:`find_grayline_qsos.classify_path` from the
  reporter's location at the spot time.

In both modes paths are thin unless the DX station is near its sunrise or
sunset, then up to 3 times wider
(:func:`find_grayline_qsos.sun_window_width_factor`).

Log mode is for analyzing past contacts, so it changes only on request: the
"Refresh" button re-reads and re-analyzes the log and re-applies the date
range from the current time.  Spots mode is for monitoring current
conditions: "Refresh" redraws the spots now, and the "Auto refresh" interval
(Spots mode only; default :data:`DEFAULT_REFRESH_MINUTES`, "Off" for none)
redraws them periodically.  Nothing is redrawn while the pane is hidden.

In Spots mode a command-click on paths (lines or end markers) pops up a plot
of the recent WSJT-X, PSK Reporter and cluster SNR reports of their DX
stations (:class:`~snr_history.SnrHistoryPopup`), one color per station.

The "Day/Night" checkbox shades the night side of the Earth
(:meth:`world_map.WorldMapWidget.set_night_shading`) for the time of the last
redraw, shown in the title.
"""

from __future__ import annotations

import datetime
import threading
from typing import Callable

import pyqtgraph as pg
from pyhamtools import Callinfo
from PyQt6.QtCore import QPoint, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QShowEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import fcc_db
from adif_log import QsoRecord
from find_grayline_qsos import (
    GRAYLINE_BANDS,
    HOME_GRID,
    MAP_BANDS,
    GraylinePath,
    GraylineQso,
    LocatedQso,
    add_grayline_legend,
    add_grayline_qso_paths,
    add_sun_window_legend,
    classify_path,
    find_grayline_qsos,
    sun_state_text,
    sun_window_width_factor,
    worked_location,
)
from get_propagation import (
    SUN_EVENT_WINDOW_MINUTES,
    great_circle_distance_km,
    maidenhead_to_latlon,
    path_points,
)
from snr_history import SnrHistoryPopup
from spot_window import snr_text
from world_map import WorldMapWidget

MODES: tuple[str, ...] = ("Log", "Spots")
# Log-mode date ranges: label -> look-back period from now (None: whole log)
DATE_RANGES: dict[str, datetime.timedelta | None] = {
    "All": None,
    "Last 24 hours": datetime.timedelta(hours=24),
    "Last 7 days": datetime.timedelta(days=7),
    "Last month": datetime.timedelta(days=30),
    "Last year": datetime.timedelta(days=365),
}
DEFAULT_DATE_RANGE: str = "Last month"
DELTA_MINUTES: int = 10  # time margin at each end of a path (classify_path)
NEAR_MINUTES: float = 30.0  # "near" the station end's sunrise/sunset, minutes
DEFAULT_REFRESH_MINUTES: int = 1  # auto refresh interval; 0 = off
MAX_REFRESH_MINUTES: int = 60
# Thin (factor 1) spot path style: (line width px, start/end marker size px,
# z value); wider by sun_window_width_factor near the DX sunrise/sunset.
SPOT_THIN_STYLE: tuple[float, float, float] = (0.7, 3.0, 10.0)
# Table row colors with an HSV saturation below this (0-255) are grays
# (confirmed / n/a rows, dimmed or not); they are drawn in SALIENT_GRAY_COLOR
# because dark gray is hard to see on the map.
GRAY_SATURATION_MAX: int = 40
SALIENT_GRAY_COLOR: str = "#000000"
SPOT_LEGEND_COLOR: str = SALIENT_GRAY_COLOR


def _reporter_location(spot: dict) -> tuple[float, float] | None:
    # Reporter (lat, lon): its grid when valid, else for cluster spots the
    # spotter's FCC database location (ZIP centroid); None if unknown.
    try:
        return maidenhead_to_latlon(spot.get("rl", ""))
    except ValueError:
        pass
    if spot.get("source", "").startswith("telnet"):
        return fcc_db.lookup_location(spot.get("rc", ""))
    return None


def _salient_color(color: str) -> str:
    # The row's table color, with grays replaced by SALIENT_GRAY_COLOR.
    if QColor(color).hsvSaturation() < GRAY_SATURATION_MAX:
        return SALIENT_GRAY_COLOR
    return color


def _spot_tip(
    spot: dict,
    when: datetime.datetime,
    reporter: tuple[float, float],
    target: tuple[float, float],
    result: GraylinePath | None,
    by_prefix: bool,
) -> str:
    # Click tip for a spot path: time, call, band, mode, SNR, reporter (de), a
    # note when the DX has no grid (located by prefix), distance (LP: long
    # path) and the sun at the DX station (sun_state_text).
    head: str = (
        f"{when:%H:%M}Z  {spot['call']:<10} {spot.get('b', ''):>5}"
        f" {spot.get('md', ''):<4} {snr_text(spot.get('rp', '')):>7}"
        f"  de {spot.get('rc', ''):<9} {spot.get('rl', ''):<6}"
    )
    if by_prefix:
        head += "  DX by prefix"
    distance_km: float = (
        result.distance_km if result else great_circle_distance_km(reporter, target)
    )
    long_path: bool = result is not None and result.path == "long"
    return (
        f"{head}  {distance_km:>6,.0f} km{' LP' if long_path else '   '}"
        f"  DX {sun_state_text(target, when)}"
    )


class GraylineView(QWidget):
    """Grayline world map showing either logged QSOs or the current spots.

    Parameters
    ----------
    center_grid : str
        Operator Maidenhead locator at the map center; an invalid locator
        falls back to :data:`find_grayline_qsos.HOME_GRID`.
    log_loader : callable
        Returns every logged QSO (e.g. :func:`adif_log.read_qso_records` for
        the current config).  Called from a background thread.
    spots_provider : callable
        Returns the spots shown in the Spots table
        (:meth:`~main_window.MainWindow.visible_spots`).  Called from the Qt
        main thread.
    snr_history_provider : callable or None, optional
        Returns the recent ``(unix_time, snr, source)`` reports of a callsign
        (:meth:`~main_window.MainWindow.snr_history`), plotted on a
        command-click on a spot path; None disables the plot.
    callinfo : Callinfo or None, optional
        pyhamtools callsign lookup for DXCC entity positions of stations
        without a usable locator.
    parent : QWidget or None, optional
        Parent widget.
    """

    # (log generation, grayline QSOs, other QSOs) from the background analysis
    _log_analyzed = pyqtSignal(int, object, object)

    def __init__(
        self,
        center_grid: str,
        log_loader: Callable[[], list[QsoRecord]],
        spots_provider: Callable[[], list[dict]],
        snr_history_provider: Callable[[str], list[tuple[float, int, str]]]
        | None = None,
        callinfo: Callinfo | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_loader = log_loader
        self._spots_provider = spots_provider
        self._snr_history_provider = snr_history_provider
        self._callinfo: Callinfo | None = callinfo
        # Whole-log analysis (None: not analyzed yet); the generation counts
        # log invalidations so a stale background result is discarded.
        self._log_found: list[GraylineQso] | None = None
        self._log_others: list[LocatedQso] = []
        self._log_generation: int = 0
        self._log_loading: bool = False
        self._log_drawn: bool = False  # map shows the log for the current range
        # New map center from set_center_grid, applied at the next refresh
        self._pending_center: tuple[float, float] | None = None

        try:
            center: tuple[float, float] = maidenhead_to_latlon(center_grid)
        except ValueError:
            center = maidenhead_to_latlon(HOME_GRID)
        self.world: WorldMapWidget = WorldMapWidget(center)
        self._legend: pg.LegendItem = self.world.plot_widget.addLegend(
            offset=(10, -10), labelTextColor="k", brush=(255, 255, 255, 200), pen="k"
        )
        self._mode_box: QComboBox = QComboBox()
        self._mode_box.addItems(MODES)
        self.world.add_control("Show", self._mode_box)
        refresh_button: QPushButton = QPushButton("Refresh")
        refresh_button.clicked.connect(self._on_refresh_clicked)
        self.world.add_control("", refresh_button)
        self._night_box: QCheckBox = QCheckBox("Day/Night")
        self._night_box.setChecked(True)
        self.world.add_control("", self._night_box)
        self._title_text: str = ""  # title without the night-shading time
        self._night_time: datetime.datetime | None = None
        self._interval_box: QSpinBox = QSpinBox()
        self._interval_box.setRange(0, MAX_REFRESH_MINUTES)
        self._interval_box.setSuffix(" min")
        self._interval_box.setSpecialValueText("Off")  # shown for 0
        self._interval_box.setValue(DEFAULT_REFRESH_MINUTES)
        # Spots mode only (hidden in Log mode)
        self._auto_refresh_control: QWidget = self.world.add_control(
            "Auto refresh", self._interval_box
        )
        self._range_box: QComboBox = QComboBox()
        self._range_box.addItems(DATE_RANGES)
        self._range_box.setCurrentText(DEFAULT_DATE_RANGE)
        # Controls that apply to Log mode only (hidden in Spots mode)
        self._log_controls: list[QWidget] = [
            self.world.add_control("Range", self._range_box),
            self.world.add_category_filter("Bands", MAP_BANDS, GRAYLINE_BANDS),
            self.world.add_layer_toggle("other", "Other QSOs", shown=False),
        ]
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.world)
        self._snr_popup: SnrHistoryPopup = SnrHistoryPopup(
            self.world.plot_widget.viewport()
        )

        self._mode_box.currentTextChanged.connect(self._on_mode_changed)
        self._night_box.toggled.connect(self._on_night_toggled)
        self._range_box.currentTextChanged.connect(self._on_range_changed)
        self._log_analyzed.connect(self._on_log_analyzed)
        self.world.paths_command_clicked.connect(self._on_paths_command_clicked)
        self._refresh_timer: QTimer = QTimer(self)
        self._refresh_timer.timeout.connect(self._on_refresh_timer)
        self._interval_box.valueChanged.connect(self._on_interval_changed)
        self._on_interval_changed(self._interval_box.value())
        self._on_mode_changed(self._mode_box.currentText())

    def set_callinfo(self, callinfo: Callinfo | None) -> None:
        """Replace the callsign lookup (e.g. after the CTY file is refreshed).

        Parameters
        ----------
        callinfo : Callinfo or None
            New pyhamtools callsign lookup.
        """
        self._callinfo = callinfo

    def set_center_grid(self, grid: str) -> None:
        """Re-center the map on a new operator locator at the next refresh.

        The next refresh (the Refresh button, the Spots-mode auto refresh, or
        a mode or range change) re-projects the map around the new location
        and redraws the paths, night shading and range circle for it.

        Parameters
        ----------
        grid : str
            New operator Maidenhead locator; an invalid locator is ignored.
        """
        try:
            self._pending_center = maidenhead_to_latlon(grid)
        except ValueError:
            print(f"Grayline: invalid station grid {grid!r}; map not re-centered")

    def set_max_range(self, range_km: int | None) -> None:
        """Show the spot range filter as a circle around the operator.

        Parameters
        ----------
        range_km : int or None
            Maximum reporter range in kilometers; None or 0 (no range
            filter) hides the circle.
        """
        self.world.set_range_circle(range_km)

    def invalidate_log(self) -> None:
        """Discard the log analysis so it is redone from the reloaded log.

        The analysis runs again the next time Log mode is shown.
        """
        self._log_generation += 1
        self._log_found = None
        self._log_others = []
        self._log_drawn = False
        self._refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._refresh()

    def _on_mode_changed(self, mode: str) -> None:
        # Swap the legend and Log-only controls, then redraw for the new mode.
        log_mode: bool = mode == "Log"
        for control in self._log_controls:
            control.setVisible(log_mode)
        self._auto_refresh_control.setVisible(not log_mode)
        self._legend.clear()
        if log_mode:
            add_grayline_legend(self._legend, NEAR_MINUTES, with_others=True)
        else:
            add_sun_window_legend(self._legend, SPOT_LEGEND_COLOR, SPOT_THIN_STYLE[0])
        self.world.clear_paths()
        self._log_drawn = False
        self._refresh()

    def _on_range_changed(self, _label: str) -> None:
        self._log_drawn = False
        self._refresh()

    def _on_interval_changed(self, minutes: int) -> None:
        if minutes > 0:
            self._refresh_timer.start(minutes * 60_000)
        else:
            self._refresh_timer.stop()

    def _on_refresh_timer(self) -> None:
        # Auto refresh keeps Spots mode current; Log mode changes only on request.
        if self._mode_box.currentText() == "Spots":
            self._refresh()

    def _on_refresh_clicked(self) -> None:
        # Spots: redraw now; Log: re-read and re-analyze the log, then redraw
        # with the date range measured from the current time.
        if self._mode_box.currentText() == "Log":
            self.invalidate_log()
        else:
            self._refresh()

    def _refresh(self) -> None:
        # Bring the map up to date for the current mode; skipped while the
        # pane is hidden (showEvent refreshes when it is raised).
        if not self.isVisible():
            return
        if self._pending_center is not None:
            self.world.set_center(self._pending_center)  # also removes the paths
            self._pending_center = None
            self._log_drawn = False
        if self._mode_box.currentText() == "Spots":
            self._draw_spots()
        elif self._log_found is None:
            self._start_log_analysis()
        elif not self._log_drawn:
            self._draw_log()

    def _start_log_analysis(self) -> None:
        if self._log_loading:
            return
        self._log_loading = True
        self._set_title("Analyzing log for grayline QSOs …")
        threading.Thread(
            target=self._analyze_log,
            args=(self._log_generation,),
            daemon=True,
            name="grayline-log",
        ).start()

    def _analyze_log(self, generation: int) -> None:
        # Background thread: classify every QSO on the map bands (all dates).
        try:
            found, others, _ = find_grayline_qsos(
                self._log_loader(),
                datetime.date.min,
                datetime.date.max,
                DELTA_MINUTES,
                bands=MAP_BANDS,
                callinfo=self._callinfo,
            )
        except Exception as exc:
            print(f"Grayline: log analysis failed: {exc}")
            found, others = [], []
        self._log_analyzed.emit(generation, found, others)

    def _on_log_analyzed(
        self, generation: int, found: list[GraylineQso], others: list[LocatedQso]
    ) -> None:
        self._log_loading = False
        if generation == self._log_generation:
            self._log_found = found
            self._log_others = others
            self._log_drawn = False
        self._refresh()  # a stale result starts a new analysis instead

    def _draw_log(self) -> None:
        # Draw the analyzed log QSOs inside the selected date range.
        label: str = self._range_box.currentText()
        period: datetime.timedelta | None = DATE_RANGES[label]
        cutoff: datetime.datetime | None = (
            None if period is None else datetime.datetime.now(datetime.UTC) - period
        )
        found: list[GraylineQso] = [
            item
            for item in self._log_found or []
            if cutoff is None or item.qso.timestamp >= cutoff
        ]
        others: list[LocatedQso] = [
            item
            for item in self._log_others
            if cutoff is None or item.qso.timestamp >= cutoff
        ]
        self.world.clear_paths()
        add_grayline_qso_paths(self.world, found, others, NEAR_MINUTES)
        self._update_night_shading()
        self._set_title(
            f"Grayline QSOs, {label.lower()}: {len(found)} in an opening,"
            f" {len(others)} other"
        )
        self._log_drawn = True

    def _draw_spots(self) -> None:
        # Draw the Spots-table spots from reporter to DX, colored as the table.
        self.world.clear_paths()
        drawn: int = 0
        near_sun: int = 0
        for spot in self._spots_provider():
            reporter: tuple[float, float] | None = _reporter_location(spot)
            located: tuple[tuple[float, float], str] | None = worked_location(
                spot["call"], spot.get("loc", ""), self._callinfo
            )
            if reporter is None or located is None or not spot.get("unix_time"):
                continue
            target: tuple[float, float] = located[0]
            by_prefix: bool = located[1] == "callsign"  # no usable DX grid
            when: datetime.datetime = datetime.datetime.fromtimestamp(
                spot["unix_time"], datetime.UTC
            )
            result: GraylinePath | None = classify_path(
                reporter, target, when, DELTA_MINUTES
            )
            factor: float = sun_window_width_factor(target, when)
            width, marker_size, z_value = SPOT_THIN_STYLE
            self.world.add_path(
                path_points(
                    reporter,
                    target,
                    long_path=result is not None and result.path == "long",
                ),
                _salient_color(spot["color"]),
                width=width * factor,
                marker_size=marker_size * factor,
                tip=_spot_tip(spot, when, reporter, target, result, by_prefix),
                z_value=z_value + factor,  # wider paths on top
                open_end=by_prefix,
                key=spot["call"],
            )
            drawn += 1
            near_sun += factor > 1.0
        self._update_night_shading()
        self._set_title(
            f"Current spots: {drawn} drawn, {near_sun} with the DX within"
            f" {SUN_EVENT_WINDOW_MINUTES:.0f} min of sunrise/sunset;"
            " colors as in the Spots table"
        )

    def _on_paths_command_clicked(self, calls: list[str], at: QPoint) -> None:
        # Plot the recent SNR reports of the command-clicked DX calls.
        if self._snr_history_provider is None:
            return
        self._snr_popup.show_reports(
            {call: self._snr_history_provider(call) for call in calls}, at
        )

    def _on_night_toggled(self, _checked: bool) -> None:
        self._update_night_shading()
        self._set_title(self._title_text)

    def _update_night_shading(self) -> None:
        # Shade the night side for now, or remove the shading if unchecked.
        self._night_time = (
            datetime.datetime.now(datetime.UTC) if self._night_box.isChecked() else None
        )
        self.world.set_night_shading(self._night_time)

    def _set_title(self, text: str) -> None:
        # Map title, with the night-shading time appended when shading is on.
        self._title_text = text
        if self._night_time is not None:
            text = f"{text};  night shown for {self._night_time:%H:%M}Z"
        self.world.plot_widget.setTitle(text, color="k")
