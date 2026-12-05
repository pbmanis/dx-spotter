"""Grayline map pane for DX Spotter.

:class:`GraylineView` shows a :class:`~world_map.WorldMapWidget` centered on
the operator in one of three modes, chosen with the "Show" control:

* **Log** — the historical grayline display of :mod:`find_grayline_qsos`:
  logged QSOs inside a grayline path opening, for the date range chosen with
  the "Range" control (:data:`DATE_RANGES`).  The whole log is analyzed once,
  in a background thread, the first time it is needed; changing the range
  only re-filters the result.
* **Spots** — the spots of the Spots table that its filters show, each drawn from the reporter (triangle) to the DX station
  (circle) in the row's table color; the table's grays are drawn in
  :data:`SALIENT_GRAY_COLOR` so they stand out on the map.  The path (short
  or long) is chosen with :func:`find_grayline_qsos.classify_path` from the
  reporter's location at the spot time.  The table keeps one row per call,
  and a newer spot may replace a drawable one with one that cannot be drawn
  (e.g. a cluster spotter of unknown location), so each call's last drawable
  spot on each band is remembered (filtered rows and other bands included)
  and drawn instead while the call is in the table, and for :data:`SPOT_PERSIST_MINUTES` after it was
  last heard once it has left the table.  The table's filters are applied
  when drawing, so the map follows them, and a filter change redraws it
  (:meth:`GraylineView.refresh_spots`) without forgetting any spots.
* **WSPR** — the WSPR spots of wspr.live in which the operator's callsign
  was the transmitter or the receiver, for the period chosen with the
  "Window" control (:data:`WSPR_WINDOWS`), each drawn from the receiver
  (triangle) to the transmitter (circle) in the color of its SNR
  (:data:`WSPR_SNR_COLORS`).  The "Bands" control of Log mode picks the
  bands drawn, and the "Spotting me" and "I heard" checkboxes the
  directions (stations that heard the operator, stations the operator
  heard).  The query (:func:`wspr_live.fetch_map_spots`) runs in a
  background thread.

In all modes paths are thin unless the DX station is near its sunrise or
sunset, then up to 3 times wider
(:func:`find_grayline_qsos.sun_window_width_factor`); for WSPR spots the DX
station is the one at the far end from the operator.

Log mode is for analyzing past contacts, so it changes only on request: the
"Refresh" button re-reads and re-analyzes the log and re-applies the date
range from the current time.  Spots and WSPR modes are for monitoring
current conditions: "Refresh" redraws the spots now (WSPR: queries wspr.live
again), and the "Auto refresh" interval (default
:data:`DEFAULT_REFRESH_MINUTES`, "Off" for none) does so periodically.  Nothing is redrawn while the pane is hidden.

In Spots and WSPR modes a command-click on paths (lines or end markers) pops up a plot
of the recent WSJT-X, PSK Reporter and cluster SNR reports of their DX
stations (:class:`~snr_history.SnrHistoryPopup`), one color per station.

The map needs the Natural Earth GeoJSON files, which are not kept in the
repository: :func:`offer_map_download` explains this and offers to download
them, and :class:`MapFilesPlaceholder` stands in for the map until they are
present.

The "Day/Night" checkbox shades the night side of the Earth
(:meth:`world_map.WorldMapWidget.set_night_shading`) for the time of the last
redraw, shown in the title.
"""

from __future__ import annotations

import datetime
import threading
import time
from typing import Callable

import pyqtgraph as pg
from pyhamtools import Callinfo
from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QShowEvent
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

import fcc_db
from adif_log import QsoRecord
from find_grayline_qsos import (
    APPROX_MARK,
    APPROXIMATE_SOURCES,
    FAR_MARKER_FACTOR,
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
from snr_history import DEFAULT_BACKGROUND, SnrHistoryPopup
from spot_window import snr_text
from tools.fetch_naturalearth import (
    NATURAL_EARTH_FILES,
    NATURAL_EARTH_REPO,
    download_files,
    missing_files,
)
from world_map import NATURAL_EARTH_DIR, WorldMapWidget
from wspr_live import fetch_map_spots

MODES: tuple[str, ...] = ("Log", "Spots", "WSPR")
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
# Spot modes whose tip shows the audio offset (dHz) instead of the frequency
OFFSET_MODES: frozenset[str] = frozenset({"FT8", "FT4", "FT2"})
SPOT_LEGEND_COLOR: str = SALIENT_GRAY_COLOR
# A call's last drawable spot stays on the map at least this long after the
# call was last heard, even if the call has left the Spots table.
SPOT_PERSIST_MINUTES: float = 5.0
# WSPR-mode look-back periods: label -> minutes before now
WSPR_WINDOWS: dict[str, int] = {
    "Last 15 min": 15,
    "Last hour": 60,
    "Last 3 hours": 180,
    "Last 6 hours": 360,
    "Last 24 hours": 1440,
}
DEFAULT_WSPR_WINDOW: str = "Last hour"
# World-map layers of the WSPR spots: stations that heard the operator, and
# stations the operator heard
WSPR_SPOTTING_ME_LAYER: str = "wspr_spotting_me"
WSPR_I_HEARD_LAYER: str = "wspr_i_heard"
# Auto refresh queries wspr.live at most this often (WSPR slots are 2 minutes).
WSPR_MIN_QUERY_SECONDS: float = 120.0
# WSPR path colors, weak to strong: (SNR upper bound in dB, exclusive; color).
# The last color is for every SNR at or above the last bound.
WSPR_SNR_COLORS: tuple[tuple[int, str], ...] = (
    (-20, "#0000cd"),
    (-15, "#8b008b"),
    (-10, "#006400"),
    (-5, "#ff8c00"),
)
WSPR_SNR_TOP_COLOR: str = "#dc143c"


class _DownloadCanceled(Exception):
    # Raised from the download progress hook when the user cancels.
    pass


def _map_files_text(missing: list[str]) -> str:
    # Why the map files are needed and where they come from.
    size_mb: float = sum(NATURAL_EARTH_FILES[name] for name in missing) / 1e6
    return (
        "The Grayline pane draws a world map from Natural Earth map data"
        " (land, lakes, coastlines, country and state borders, place names)."
        " These files are not included with DX Spotter because they are too"
        " large for its source repository.\n\n"
        f"{len(missing)} map file{'s' if len(missing) != 1 else ''} (about {size_mb:.0f} MB, public domain) can be"
        f" downloaded from {NATURAL_EARTH_REPO} into {NATURAL_EARTH_DIR}."
    )


def map_files_missing() -> list[str]:
    """Return the Natural Earth map files that still need to be downloaded.

    Returns
    -------
    list of str
        File names without the ``.geojson`` extension; empty when the map
        can be drawn.
    """
    return missing_files(NATURAL_EARTH_DIR)


def offer_map_download(parent: QWidget | None, ask: bool = True) -> bool:
    """Download the missing Natural Earth map files, asking the user first.

    Explains why the files are needed and where they come from, then (if the
    user agrees) downloads them with a cancelable progress dialog.

    Parameters
    ----------
    parent : QWidget or None
        Parent of the dialogs.
    ask : bool, optional
        Ask before downloading; False when the user has already asked for the
        download (e.g. with the placeholder's button).

    Returns
    -------
    bool
        True if all map files are present afterwards.
    """
    missing: list[str] = map_files_missing()
    if not missing:
        return True
    if ask:
        answer = QMessageBox.question(
            parent,
            "Download map files?",
            f"{_map_files_text(missing)}\n\nDownload them now? Without them the"
            " Grayline pane has no map; it can also be downloaded later from"
            " that pane.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
    total: int = sum(NATURAL_EARTH_FILES[name] for name in missing)
    dialog: QProgressDialog = QProgressDialog(
        "Downloading Natural Earth map files…", "Cancel", 0, total, parent
    )
    dialog.setWindowTitle("Map files")
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setMinimumDuration(0)

    def report(received: int) -> None:
        dialog.setValue(received)
        QApplication.processEvents()
        if dialog.wasCanceled():
            raise _DownloadCanceled

    try:
        download_files(missing, NATURAL_EARTH_DIR, progress=report)
    except _DownloadCanceled:
        return False
    except OSError as exc:
        QMessageBox.warning(
            parent, "Map download failed", f"The map files were not downloaded:\n{exc}"
        )
        return False
    finally:
        dialog.close()
    return True


class MapFilesPlaceholder(QWidget):
    """Stand-in for the Grayline map while the Natural Earth files are missing.

    Explains why the map is missing and offers a button to download the
    files.

    Parameters
    ----------
    parent : QWidget or None, optional
        Parent widget.
    """

    # The map files were downloaded; the map can now be built
    map_files_ready = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        label: QLabel = QLabel(_map_files_text(map_files_missing()))
        label.setWordWrap(True)
        label.setMaximumWidth(600)
        button: QPushButton = QPushButton("Download map files")
        button.clicked.connect(self._on_download_clicked)
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.addStretch()
        layout.addWidget(label, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()

    def _on_download_clicked(self) -> None:
        if offer_map_download(self, ask=False):
            self.map_files_ready.emit()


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


def _wspr_snr_color(snr: int) -> str:
    # Path color of a WSPR spot's SNR (WSPR_SNR_COLORS).
    for bound, color in WSPR_SNR_COLORS:
        if snr < bound:
            return color
    return WSPR_SNR_TOP_COLOR


def _add_wspr_snr_legend(legend: pg.LegendItem, width: float) -> None:
    # One legend line per WSPR SNR color, weak to strong.
    lower: int | None = None
    for bound, color in WSPR_SNR_COLORS:
        label: str = (
            f"SNR below {bound} dB"
            if lower is None
            else f"SNR {lower} to {bound - 1} dB"
        )
        legend.addItem(pg.PlotDataItem(pen=pg.mkPen(color, width=width)), label)
        lower = bound
    legend.addItem(
        pg.PlotDataItem(pen=pg.mkPen(WSPR_SNR_TOP_COLOR, width=width)),
        f"SNR {lower} dB and up",
    )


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
    approximate: bool,
) -> str:
    # Click tip for a spot path: time, DX call and grid, the audio offset
    # (FT8/FT4/FT2) or the frequency (other modes; the band if unknown), mode,
    # SNR, reporter (de), distance (LP: long path) and the sun at the DX
    # station (sun_state_text).  Without a usable DX grid (US state center or
    # DXCC entity position) the grid is blank and the distance has APPROX_MARK.
    mode: str = spot.get("md", "")
    abs_freq_hz: int = spot.get("abs_freq_hz", 0)
    if mode in OFFSET_MODES:
        frequency: str = f"{spot.get('freq_offset', 0)} Hz"
    elif abs_freq_hz > 0:
        frequency = f"{abs_freq_hz / 1e6:.4f} MHz"
    else:
        frequency = spot.get("b", "")
    head: str = (
        f"{when:%H:%M}Z  {spot['call']:<10}"
        f" {'' if approximate else spot.get('loc', '')[:6]:<6}"
        f" {frequency:>11} {mode:<4} {snr_text(spot.get('rp', '')):>7}"
        f"  de {spot.get('rc', ''):<9}"
    )
    distance_km: float = (
        result.distance_km if result else great_circle_distance_km(reporter, target)
    )
    long_path: bool = result is not None and result.path == "long"
    return (
        f"{head}  {(APPROX_MARK if approximate else '') + f'{distance_km:,.0f}':>7} km"
        f"{' LP' if long_path else '   '}"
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
        Returns the spots of all Spots-table rows, filtered ones included
        (:meth:`~main_window.MainWindow.table_spots`).  Called from the Qt
        main thread.
    spot_hidden : callable
        Returns whether the Spots-table filters hide a spot, including a
        remembered one whose row is gone
        (:meth:`~main_window.MainWindow.spot_is_hidden`); hidden spots are
        not drawn.
    mode : str, optional
        Initial "Show" mode, one of :data:`MODES` (e.g. the mode saved at the
        last quit); an unknown value falls back to the first mode.
    snr_history_provider : callable or None, optional
        Returns the recent ``(unix_time, snr, source, mode)`` reports of a callsign
        (:meth:`~main_window.MainWindow.snr_history`), plotted on a
        command-click on a spot path; None disables the plot.
    callinfo : Callinfo or None, optional
        pyhamtools callsign lookup for DXCC entity positions of stations
        without a usable locator.
    snr_plot_background : str, optional
        Background color of the SNR history plot; see
        :meth:`set_snr_plot_background`.
    wspr_callsign_provider : callable or None, optional
        Returns the operator's callsign (empty if unknown) for the WSPR-mode
        query; None, or an empty callsign, leaves WSPR mode empty.
    parent : QWidget or None, optional
        Parent widget.
    """

    # (log generation, grayline QSOs, other QSOs) from the background analysis
    _log_analyzed = pyqtSignal(int, object, object)
    # (WSPR query generation, callsign, spots, error text) from the query thread
    _wspr_fetched = pyqtSignal(int, str, object, str)

    def __init__(
        self,
        center_grid: str,
        log_loader: Callable[[], list[QsoRecord]],
        spots_provider: Callable[[], list[dict]],
        spot_hidden: Callable[[dict], bool],
        mode: str = MODES[0],
        snr_history_provider: Callable[[str], list[tuple[float, int, str, str]]]
        | None = None,
        callinfo: Callinfo | None = None,
        snr_plot_background: str = DEFAULT_BACKGROUND,
        wspr_callsign_provider: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_loader = log_loader
        self._spots_provider = spots_provider
        self._spot_hidden = spot_hidden
        self._snr_history_provider = snr_history_provider
        self._wspr_callsign_provider = wspr_callsign_provider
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
        # Spots mode: (call, band) -> (last drawable spot, reporter location,
        # DX location and its source, time the call was last heard there)
        self._recent_spots: dict[
            tuple[str, str],
            tuple[dict, tuple[float, float], tuple[tuple[float, float], str], float],
        ] = {}
        # WSPR mode: spots of the last query (None: none for the current
        # window yet) and the callsign queried; the generation counts query
        # invalidations so a stale result is discarded.
        self._wspr_spots: list[dict] | None = None
        self._wspr_call: str = ""
        self._wspr_error: str = ""
        self._wspr_generation: int = 0
        self._wspr_loading: bool = False
        self._wspr_drawn: bool = False
        self._wspr_query_time: float = 0.0  # Unix time the last query started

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
        if mode in MODES:
            self._mode_box.setCurrentText(mode)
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
        self._range_box: QComboBox = QComboBox()
        self._range_box.addItems(DATE_RANGES)
        self._range_box.setCurrentText(DEFAULT_DATE_RANGE)
        self._wspr_window_box: QComboBox = QComboBox()
        self._wspr_window_box.addItems(WSPR_WINDOWS)
        self._wspr_window_box.setCurrentText(DEFAULT_WSPR_WINDOW)
        # Controls shown only in the listed modes
        self._mode_controls: list[tuple[QWidget, tuple[str, ...]]] = [
            (
                self.world.add_control("Auto refresh", self._interval_box),
                ("Spots", "WSPR"),
            ),
            (self.world.add_control("Range", self._range_box), ("Log",)),
            (self.world.add_control("Window", self._wspr_window_box), ("WSPR",)),
            (
                self.world.add_category_filter("Bands", MAP_BANDS, GRAYLINE_BANDS),
                ("Log", "WSPR"),
            ),
            (
                self.world.add_layer_toggle("other", "Other QSOs", shown=False),
                ("Log",),
            ),
            (
                self.world.add_layer_toggle(WSPR_SPOTTING_ME_LAYER, "Spotting me"),
                ("WSPR",),
            ),
            (
                self.world.add_layer_toggle(WSPR_I_HEARD_LAYER, "I heard"),
                ("WSPR",),
            ),
        ]
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.world)
        self._snr_popup: SnrHistoryPopup = SnrHistoryPopup(
            self.world.plot_widget.viewport(), snr_plot_background
        )

        self._mode_box.currentTextChanged.connect(self._on_mode_changed)
        self._night_box.toggled.connect(self._on_night_toggled)
        self._range_box.currentTextChanged.connect(self._on_range_changed)
        self._wspr_window_box.currentTextChanged.connect(self._on_wspr_window_changed)
        self._log_analyzed.connect(self._on_log_analyzed)
        self._wspr_fetched.connect(self._on_wspr_fetched)
        self.world.paths_command_clicked.connect(self._on_paths_command_clicked)
        self._refresh_timer: QTimer = QTimer(self)
        self._refresh_timer.timeout.connect(self._on_refresh_timer)
        self._interval_box.valueChanged.connect(self._on_interval_changed)
        self._on_interval_changed(self._interval_box.value())
        self._on_mode_changed(self._mode_box.currentText())

    @property
    def mode(self) -> str:
        """The current "Show" mode, one of :data:`MODES`."""
        return self._mode_box.currentText()

    def set_snr_plot_background(self, color: str) -> None:
        """Set the background color of the SNR history plot.

        Parameters
        ----------
        color : str
            A Qt color name or ``'#rrggbb'``; see
            :meth:`~snr_history.SnrHistoryPopup.set_background`.
        """
        self._snr_popup.set_background(color)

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

        The next refresh (the Refresh button, the auto refresh, or a mode,
        range or window change) re-projects the map around the new location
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

    def refresh_spots(self) -> None:
        """Redraw the Spots-mode map now (e.g. after a Spots-table filter change).

        Does nothing in Log mode or while the pane is hidden.
        """
        if self._mode_box.currentText() == "Spots":
            self._refresh()

    def clear_spots(self) -> None:
        """Forget the remembered spots (e.g. when the Spots table is cleared).

        The Spots-mode map is redrawn from the current table now.
        """
        self._recent_spots.clear()
        self._refresh()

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
        # Swap the legend and the mode's controls, then redraw for the new
        # mode (WSPR: from a new query).
        for control, modes in self._mode_controls:
            control.setVisible(mode in modes)
        self._legend.clear()
        if mode == "Log":
            add_grayline_legend(self._legend, NEAR_MINUTES, with_others=True)
        else:
            if mode == "WSPR":
                _add_wspr_snr_legend(self._legend, SPOT_THIN_STYLE[0] * 2)
            add_sun_window_legend(self._legend, SPOT_LEGEND_COLOR, SPOT_THIN_STYLE[0])
        self.world.clear_paths()
        self._log_drawn = False
        self._invalidate_wspr()

    def _on_wspr_window_changed(self, _label: str) -> None:
        self._invalidate_wspr()

    def _invalidate_wspr(self) -> None:
        # Discard the WSPR spots so the next refresh queries wspr.live again.
        self._wspr_generation += 1
        self._wspr_spots = None
        self._wspr_drawn = False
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
        # Auto refresh keeps Spots and WSPR modes current; Log mode changes
        # only on request.
        mode: str = self._mode_box.currentText()
        if mode == "Spots":
            self._refresh()
        elif (
            mode == "WSPR"
            and time.time() - self._wspr_query_time >= WSPR_MIN_QUERY_SECONDS
        ):
            self._invalidate_wspr()

    def _on_refresh_clicked(self) -> None:
        # Spots: redraw now; WSPR: query again; Log: re-read and re-analyze
        # the log, then redraw with the date range measured from the current
        # time.
        mode: str = self._mode_box.currentText()
        if mode == "Log":
            self.invalidate_log()
        elif mode == "WSPR":
            self._invalidate_wspr()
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
            self._wspr_drawn = False
        mode: str = self._mode_box.currentText()
        if mode == "Spots":
            self._draw_spots()
        elif mode == "WSPR":
            if self._wspr_spots is None:
                self._start_wspr_fetch()
            elif not self._wspr_drawn:
                self._draw_wspr()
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

    def _update_recent_spots(self) -> None:
        # Remember the last drawable spot of each call on each band in the
        # table (hidden rows and other bands included), with the row's
        # current color, filter data and last-heard time; forget entries that
        # left the table more than SPOT_PERSIST_MINUTES after last heard.
        shown: dict[tuple[str, str], dict] = {
            (spot["call"], spot.get("b", "")): spot
            for spot in self._spots_provider()
            if spot.get("unix_time")
        }
        for key, spot in shown.items():
            reporter: tuple[float, float] | None = _reporter_location(spot)
            located: tuple[tuple[float, float], str] | None = worked_location(
                spot["call"], spot.get("loc", ""), self._callinfo
            )
            if reporter is not None and located is not None:
                self._recent_spots[key] = (spot, reporter, located, spot["unix_time"])
            elif key in self._recent_spots:
                drawn_spot, reporter, located, _ = self._recent_spots[key]
                self._recent_spots[key] = (
                    {
                        **drawn_spot,
                        "color": spot["color"],
                        "row_info": spot["row_info"],
                    },
                    reporter,
                    located,
                    spot["unix_time"],
                )
        cutoff: float = time.time() - SPOT_PERSIST_MINUTES * 60.0
        self._recent_spots = {
            key: entry
            for key, entry in self._recent_spots.items()
            if key in shown or entry[3] >= cutoff
        }

    def _draw_spots(self) -> None:
        # Draw the remembered spots that the table filters show, from reporter
        # to DX, colored as the table.
        self.world.clear_paths()
        self._update_recent_spots()
        drawn: int = 0
        near_sun: int = 0
        for spot, reporter, located, _ in self._recent_spots.values():
            if self._spot_hidden(spot):
                continue
            target: tuple[float, float] = located[0]
            approximate: bool = located[1] in APPROXIMATE_SOURCES  # no usable grid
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
                marker_size=marker_size * max(factor, FAR_MARKER_FACTOR),
                tip=_spot_tip(spot, when, reporter, target, result, approximate),
                z_value=z_value + factor,  # wider paths on top
                open_end=approximate,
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

    def _start_wspr_fetch(self) -> None:
        if self._wspr_loading:
            return
        call: str = (
            self._wspr_callsign_provider().strip().upper()
            if self._wspr_callsign_provider is not None
            else ""
        )
        if not call:
            self._set_title("WSPR: no callsign set (Settings > My Callsign, or -c)")
            return
        self._wspr_loading = True
        self._wspr_query_time = time.time()
        label: str = self._wspr_window_box.currentText()
        self._set_title(f"Querying wspr.live for {call}, {label.lower()} …")
        threading.Thread(
            target=self._fetch_wspr,
            args=(self._wspr_generation, call, WSPR_WINDOWS[label]),
            daemon=True,
            name="grayline-wspr",
        ).start()

    def _fetch_wspr(self, generation: int, call: str, window_minutes: int) -> None:
        # Background thread: query wspr.live for the spots to or from call.
        try:
            spots: list[dict] = fetch_map_spots(call, window_minutes)
            error: str = ""
        except (OSError, ValueError) as exc:
            spots, error = [], str(exc)
        self._wspr_fetched.emit(generation, call, spots, error)

    def _on_wspr_fetched(
        self, generation: int, call: str, spots: list[dict], error: str
    ) -> None:
        self._wspr_loading = False
        if generation == self._wspr_generation:
            self._wspr_spots = spots
            self._wspr_call = call
            self._wspr_error = error
            self._wspr_drawn = False
        self._refresh()  # a stale result starts a new query instead

    def _draw_wspr(self) -> None:
        # Draw the queried WSPR spots on the map bands from receiver to
        # transmitter, colored by SNR, in the layer of their direction; the
        # far station (not the operator) is the DX end for the path width and
        # the tip's sun.
        self.world.clear_paths()
        spotting_me: int = 0
        i_heard: int = 0
        near_sun: int = 0
        for spot in self._wspr_spots or []:
            if spot["band"].upper() not in MAP_BANDS:
                continue
            try:
                receiver: tuple[float, float] = maidenhead_to_latlon(spot["rx_grid"])
                transmitter: tuple[float, float] = maidenhead_to_latlon(spot["tx_grid"])
            except ValueError:
                continue
            if receiver == transmitter:
                continue
            heard_me: bool = spot["tx_call"] == self._wspr_call
            near, far = (transmitter, receiver) if heard_me else (receiver, transmitter)
            when: datetime.datetime = datetime.datetime.fromtimestamp(
                spot["unix_time"], datetime.UTC
            )
            result: GraylinePath | None = classify_path(
                receiver, transmitter, when, DELTA_MINUTES
            )
            factor: float = sun_window_width_factor(far, when)
            width, marker_size, z_value = SPOT_THIN_STYLE
            tip_spot: dict = {
                "call": spot["tx_call"],
                "loc": spot["tx_grid"],
                "md": "WSPR",
                "abs_freq_hz": spot["freq_hz"],
                "rp": f"{spot['snr']:+d}",
                "rc": spot["rx_call"],
            }
            self.world.add_path(
                path_points(
                    receiver,
                    transmitter,
                    long_path=result is not None and result.path == "long",
                ),
                _wspr_snr_color(spot["snr"]),
                width=width * factor,
                marker_size=marker_size * max(factor, FAR_MARKER_FACTOR),
                tip=_spot_tip(tip_spot, when, near, far, result, False)
                + f"  {spot['dbm']} dBm",
                z_value=z_value + factor,  # wider paths on top
                layer=WSPR_SPOTTING_ME_LAYER if heard_me else WSPR_I_HEARD_LAYER,
                category=spot["band"].upper(),
                key=spot["rx_call"] if heard_me else spot["tx_call"],
            )
            spotting_me += heard_me
            i_heard += not heard_me
            near_sun += factor > 1.0
        self._update_night_shading()
        label: str = self._wspr_window_box.currentText().lower()
        if self._wspr_error:
            self._set_title(f"WSPR: wspr.live query failed: {self._wspr_error}")
        else:
            self._set_title(
                f"WSPR {self._wspr_call}, {label}, all bands: {spotting_me}"
                f" spotting me, {i_heard} I heard, {near_sun} with the DX within"
                f" {SUN_EVENT_WINDOW_MINUTES:.0f} min of sunrise/sunset"
            )
        self._wspr_drawn = True

    def _on_paths_command_clicked(self, calls: list[str], at: QPoint) -> None:
        # Plot the recent SNR reports of the command-clicked DX calls; in
        # WSPR mode, their WSPR spots over the whole window.
        if self._mode_box.currentText() == "WSPR":
            self._snr_popup.show_reports(
                {call: self._wspr_reports(call) for call in calls},
                at,
                period_minutes=WSPR_WINDOWS[self._wspr_window_box.currentText()],
            )
            return
        if self._snr_history_provider is None:
            return
        self._snr_popup.show_reports(
            {call: self._snr_history_provider(call) for call in calls}, at
        )

    def _wspr_reports(self, call: str) -> list[tuple[float, int, str, str]]:
        # (unix_time, snr, source, band) of the queried WSPR spots with call
        # as the far station: source "wsprlive" if it heard the operator,
        # "wspr" if the operator heard it.  The band takes the place of the
        # mode so each band is its own series in the SNR plot.
        reports: list[tuple[float, int, str, str]] = []
        for spot in self._wspr_spots or []:
            heard_me: bool = spot["tx_call"] == self._wspr_call
            if (spot["rx_call"] if heard_me else spot["tx_call"]) == call:
                reports.append(
                    (
                        spot["unix_time"],
                        spot["snr"],
                        "wsprlive" if heard_me else "wspr",
                        spot["band"].upper(),
                    )
                )
        return reports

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
