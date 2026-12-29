"""Main application window for DX Spotter.

Provides :class:`MainWindow`, a :class:`~PyQt6.QtWidgets.QMainWindow` that
combines a pyqtgraph :class:`~pyqtgraph.dockarea.DockArea` layout with:

* a left dock containing a :class:`~pyqtgraph.parametertree.ParameterTree`
  (band / mode / range / ADIF path controls), award-criteria radio buttons,
  display-filter radio buttons, and a live report counter panel.
  Actions live in the menu bar (File, Mode, Preferences).
* a right dock containing the :class:`~spot_window.SpotTable`.

All inter-component communication uses Qt signals so that MQTT / WSJT-X
background threads can safely call into the UI via the signal/slot mechanism.
"""

import argparse
import threading
from datetime import UTC, datetime, timedelta

from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtBoundSignal, pyqtSignal
from PyQt6.QtGui import QAction, QCursor, QFontDatabase, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFormLayout,
    QGroupBox,
    QHeaderView,
    QLabel,
    QMainWindow,
    QRadioButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from pyqtgraph.dockarea import Dock, DockArea
from pyqtgraph.parametertree import Parameter, ParameterTree
from spacewx.panel import SpaceWeatherPanel

from band_map import BandMap
from call_grids import DX_GRIDS, is_grid
from call_info_popup import CallInfoPopup
from connection_log_window import ConnectionLogWindow
from get_propagation import (
    SUN_EVENT_WINDOW_MINUTES,
    maidenhead_to_latlon,
    sun_event_offset_text,
    sun_times,
)
from qrz_lookup import QrzClient, QrzResult
from snr_history import SnrHistory, SnrHistoryPopup
from spot_window import DataFilter, SpotTable, make_app_icon  # noqa: F401 (re-exported)
from version import __version__

_BANDS = [
    "All",
    "160m",
    "80m",
    "60m",
    "40m",
    "30m",
    "20m",
    "17m",
    "15m",
    "12m",
    "10m",
    "6m",
    "2m",
    "1.25m",
    "70cm",
    "33cm",
    "23cm",
]
_MODES = ["FT8", "FT4", "FT2", "CW", "SSB", "FC", "FCS", "FT", "RTTY", "CS"]
_WSJT_FILTERS = ["CQ", "all"]

# Award criteria: internal key → display label (controls QSL column coloring only)
_CRITERIA: list[tuple[str, str]] = [
    ("5bd", "5 Band DXCC  (80/40/20/15/10m)"),
    ("warc", "DXCC WARC  (30/17/12m)"),
    ("cw", "DXCC CW"),
    ("mixed", "DXCC Mixed"),
    ("digital", "DXCC Digital"),
    ("ssb", "DXCC SSB"),
    ("6m", "DXCC 6M"),
    ("was", "WAS (current band) (current grid)"),
]
_DEFAULT_CRITERION = "mixed"

# Display filter: controls which rows are visible in the spot table
_DISPLAY_FILTERS: list[tuple[str, str]] = [
    ("all", "All"),
    ("us_canada", "US, AK, HI, VE"),
    ("dxcc_only", "DXCC only  (no mainland US)"),
    ("unconfirmed", "Unconfirmed or New"),
]
_DEFAULT_DISPLAY_FILTER = "all"

# Network Status Symbols
CONNECTED = "\U0001f310"  # 🌐
CONNECTING = "\U0001f4e1"  # 📡
DISCONNECTED = "\U0001f6ab"  # 🚫


class MainWindow(QMainWindow):
    """Main application window: ParameterTree settings dock (left) + spot table dock (right).

    Layout
    ------
    Left dock (280 px wide)
        * :class:`~pyqtgraph.parametertree.ParameterTree` — band, mode, range,
          ADIF path, terminal-output toggle.
        * Award Criteria radio group — selects which DXCC award colors the QSL
          column (emits :attr:`criterion_changed`).
        * Display Filter radio group — hides/shows rows by DXCC status.
        * Reports panel — live PSK Reporter / WSJT-X / total spot counts.

    Right dock (remainder)
        * :class:`~spot_window.SpotTable`.

    Signals
    -------
    new_spot : pyqtSignal(dict)
        Emitted by the MQTT / WSJT-X thread (via :meth:`~DXSpotter.on_message`
        / :meth:`~DXSpotter._on_wsjt_spot`) to add a spot to the table.
        Thread-safe because Qt queues cross-thread signals automatically.
    call_busy : pyqtSignal(str)
        WSJT-X listener detected that this callsign entered a QSO; dims the
        corresponding rows in the spot table.
    call_active : pyqtSignal(str)
        The previously busy callsign is calling CQ again; restores full colors.
    snr_report : pyqtSignal(str, str, int, float, str, str)
        One SNR report ``(call, band, snr, unix_time, source, mode)`` with
        source ``'wsjt'``, ``'psk'`` or ``'cluster'``, including reports kept out of
        the table by the reshow gates; recorded in the SNR history, and for
        WSJT-X shown as the latest SNR in the call's WSJT-X row.
    restart_requested : pyqtSignal()
        Restart menu item chosen → :meth:`~DXSpotter._restart`.
    settings_changed : pyqtSignal(dict)
        Any parameter-tree value changed → :meth:`~DXSpotter._apply_settings`.
    criterion_changed : pyqtSignal(str)
        Award-criteria radio button clicked → :meth:`~DXSpotter._on_criterion_changed`.
    spot_activated : pyqtSignal(dict)
        Spot row double-clicked → :meth:`~DXSpotter._on_spot_activated`.
    settings_requested : pyqtSignal()
        Preferences menu item chosen → :meth:`~DXSpotter._open_settings`.
    telnet_info_requested : pyqtSignal(int)
        Right-click on a T1-T4 status-bar label (carries the cluster index)
        → :meth:`~DXSpotter._show_telnet_info`.
    """

    new_spot = pyqtSignal(dict)  # MQTT/WSJT-X thread → table (thread-safe)
    call_busy = pyqtSignal(str)  # WSJT-X thread → dim call in table
    call_active = pyqtSignal(str)  # WSJT-X thread → undim call in table
    # listener threads → SNR history
    snr_report = pyqtSignal(str, str, int, float, str, str)
    restart_requested = pyqtSignal()  # File → Restart → DXSpotter
    settings_changed = pyqtSignal(dict)  # any param change → DXSpotter
    criterion_changed = pyqtSignal(str)  # award criteria radio button → DXSpotter
    spot_activated = pyqtSignal(dict)  # double-click on spot row → DXSpotter
    settings_requested = pyqtSignal()  # Preferences → DXSpotter
    reload_log_requested = pyqtSignal()  # File → Reload Log → DXSpotter
    telnet_info_requested = pyqtSignal(int)  # right-click T1-T4 label → DXSpotter
    _qrz_result_ready = pyqtSignal(object)  # QRZ lookup thread → call info popup

    def __init__(
        self,
        initial_args: argparse.Namespace,
        initial_criterion: str = "mixed",
        initial_display_filter: str = "all",
        space_weather_api_key: str = "",
    ) -> None:
        """Create the main window and all child widgets.

        Parameters
        ----------
        initial_args : argparse.Namespace
            Parsed CLI / config arguments.  Used to populate the parameter tree
            with the band, mode, range, and terminal-output initial values.
        initial_criterion : str, optional
            Award criterion to pre-select in the radio group (default
            ``'mixed'``).
        initial_display_filter : str, optional
            Display filter to pre-select in the radio group (default ``'all'``).
        space_weather_api_key : str, optional
            NASA DONKI API key for the space-weather readout; empty (default)
            for NASA's demo key.
        """
        super().__init__()
        self.setWindowTitle(f"DX Spotter V{__version__}")
        self.resize(1400, 700)

        # ── Top toolbar: log info (left), station call/grid + GMT clock (right) ──
        clock_bar = QToolBar()
        clock_bar.setMovable(False)

        self._sb_log = QLabel("No log loaded")
        self._sb_log.setStyleSheet("padding: 0 6px;")
        clock_bar.addWidget(self._sb_log)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        clock_bar.addWidget(spacer)

        self._station_label = QLabel()
        self._station_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._station_label.setStyleSheet("padding: 0 10px;")
        clock_bar.addWidget(self._station_label)

        # Today's sunrise/sunset at the station grid (UTC and local time)
        self._sun_label = QLabel()
        self._sun_label.setStyleSheet("padding: 0 10px;")
        clock_bar.addWidget(self._sun_label)
        self._station_grid: str = ""
        self._sun_minute: str | None = None  # local minute the sun label is for

        self._clock_label = QLabel()
        self._clock_label.setStyleSheet("padding: 0 10px;")
        # Fixed-pitch font so the digit glyphs are all the same width and the
        # label doesn't shift horizontally as the seconds tick over.
        clock_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        clock_font.setPointSize(13)
        clock_font.setBold(True)
        self._clock_label.setFont(clock_font)
        clock_bar.addWidget(self._clock_label)

        self.addToolBar(clock_bar)

        # ── Second toolbar row: space weather, right-aligned under the sun times ──
        self.addToolBarBreak()
        space_weather_bar = QToolBar()
        space_weather_bar.setMovable(False)
        space_weather_spacer = QWidget()
        space_weather_spacer.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        space_weather_bar.addWidget(space_weather_spacer)
        self._space_weather = SpaceWeatherPanel(space_weather_api_key, self.statusBar())
        space_weather_bar.addWidget(self._space_weather)
        self.addToolBar(space_weather_bar)

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start(1000)
        self._update_clock()

        area = DockArea()
        self.setCentralWidget(area)

        # ── Status bar ────────────────────────────────────────────────────────
        # Status labels are all disconnected until setup is complete and connections are established.
        self._sb_t1 = QLabel(f"T1: {DISCONNECTED}")
        self._sb_t2 = QLabel(f"T2: {DISCONNECTED}")
        self._sb_t3 = QLabel(f"T3: {DISCONNECTED}")
        self._sb_t4 = QLabel(f"T4: {DISCONNECTED}")
        self._sb_pskr = QLabel(f"PSKR: {DISCONNECTED}")
        self._sb_wsjt = QLabel(f"WSJT-X: {DISCONNECTED}")
        self._sb_t1.setStyleSheet("padding: 0 6px; color: #888888;")
        self._sb_t2.setStyleSheet("padding: 0 6px; color: #888888;")
        self._sb_t3.setStyleSheet("padding: 0 6px; color: #888888;")
        self._sb_t4.setStyleSheet("padding: 0 6px; color: #888888;")
        self._sb_pskr.setStyleSheet("padding: 0 6px; color: #888888;")
        self._sb_wsjt.setStyleSheet("padding: 0 6px;")
        self._sb_telnet = {
            1: self._sb_t1,
            2: self._sb_t2,
            3: self._sb_t3,
            4: self._sb_t4,
        }
        # Right-click on a T1-T4 label asks DXSpotter for that cluster's details
        for index, label in self._sb_telnet.items():
            label.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            label.customContextMenuRequested.connect(
                lambda _pos, i=index: self.telnet_info_requested.emit(i)
            )

        # Rig-control indicator — pinned to the LEFT side of the status bar.
        self._sb_rig = QLabel("Rig: off")
        self._sb_rig.setStyleSheet("padding: 0 6px; color: #888888;")
        self.statusBar().addWidget(self._sb_rig)  # left: rig control

        self.statusBar().addPermanentWidget(self._sb_t1)  # right: T1
        self.statusBar().addPermanentWidget(self._sb_t2)  # right: T2
        self.statusBar().addPermanentWidget(self._sb_t3)  # right: T3
        self.statusBar().addPermanentWidget(self._sb_t4)  # right: T4
        self.statusBar().addPermanentWidget(self._sb_pskr)  # right: PSKR
        self.statusBar().addPermanentWidget(self._sb_wsjt)  # right: WSJT-X

        left_dock = Dock("Settings", size=(300, 700))
        right_dock = Dock("Spots", size=(1100, 525))
        self._grayline_dock = Dock("World Map", size=(1100, 525))
        paper_dock = Dock("Paper QSL Only", size=(1100, 525))
        bandmap_dock = Dock("Band Map", size=(1100, 175))
        area.addDock(left_dock, "left")
        area.addDock(right_dock, "right", relativeTo=left_dock)
        # 'below' tabs each dock after its neighbor: Spots, Grayline, Paper QSL Only
        area.addDock(self._grayline_dock, "below", relativeTo=right_dock)
        area.addDock(paper_dock, "below", relativeTo=self._grayline_dock)
        area.addDock(bandmap_dock, "bottom", relativeTo=right_dock)
        right_dock.raiseDock()  # make the Spots dock the default visible one

        # ── build pyqtgraph Parameter tree
        self._params = self._build_params(initial_args)

        pt = ParameterTree(showHeader=False)
        pt.setParameters(self._params, showTop=False)
        self._clear_action_labels(pt)
        self._params.sigTreeStateChanged.connect(self._on_params_changed)

        # ── Award criteria radio buttons
        criteria_box = QGroupBox("Award Criteria")
        crit_layout = QVBoxLayout(criteria_box)
        crit_layout.setContentsMargins(6, 4, 6, 4)
        crit_layout.setSpacing(2)

        self._crit_group = QButtonGroup(self)
        self._was_rb: QRadioButton | None = None
        for key, label in _CRITERIA:
            rb = QRadioButton(label)
            if key == initial_criterion:
                rb.setChecked(True)
            self._crit_group.addButton(rb)
            rb.setProperty("criterion", key)
            crit_layout.addWidget(rb)
            if key == "was":
                self._was_rb = rb

        self._crit_group.buttonClicked.connect(self._on_criterion_clicked)
        self._update_was_label()

        # ── Display filter radio buttons ──────────────────────────────────────
        display_filter_box = QGroupBox("Display Filter")
        df_layout = QVBoxLayout(display_filter_box)
        df_layout.setContentsMargins(6, 4, 6, 4)
        df_layout.setSpacing(2)

        self._display_filter_group = QButtonGroup(self)
        for key, label in _DISPLAY_FILTERS:
            rb = QRadioButton(label)
            if key == initial_display_filter:
                rb.setChecked(True)
            self._display_filter_group.addButton(rb)
            rb.setProperty("display_filter", key)
            df_layout.addWidget(rb)

        self._display_filter_group.buttonClicked.connect(
            self._on_display_filter_clicked
        )

        # ── Reports panel ────────────────────────────────────────────────────
        reports_box = QGroupBox("Reports")
        rpt_layout = QFormLayout(reports_box)
        rpt_layout.setContentsMargins(4, 4, 4, 4)
        rpt_layout.setSpacing(2)
        self._lbl_psk = QLabel("0")
        self._lbl_wsjt = QLabel("0")
        self._lbl_telnet = QLabel("T1   0 T2   0 T3   0 T4   0")
        self._lbl_total = QLabel("0")
        rpt_layout.addRow("PSK:", self._lbl_psk)
        rpt_layout.addRow("WSJT-X:", self._lbl_wsjt)
        rpt_layout.addRow("Telnet:", self._lbl_telnet)
        rpt_layout.addRow("Total:", self._lbl_total)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(2, 2, 2, 2)
        left_layout.setSpacing(4)
        left_layout.addWidget(pt)
        left_layout.addWidget(criteria_box)
        left_layout.addWidget(display_filter_box)
        left_layout.addWidget(reports_box)
        left_dock.addWidget(left_widget)

        # ── Spot table ────────────────────────────────────────────────────────
        self._spot_table = SpotTable()
        right_dock.addWidget(self._spot_table)
        # File → Logging Connections…; made on first use, then reshown
        self._connection_log_window: ConnectionLogWindow | None = None
        self._build_menus()
        self.new_spot.connect(self._spot_table.add_spot)
        self.call_busy.connect(self._spot_table.dim_call)
        self.call_active.connect(self._spot_table.undim_call)
        self._snr_history = SnrHistory()
        self._spot_band: str | None = None  # band of the data filter; None = all
        self.snr_report.connect(self._on_snr_report)
        self._spot_table.spot_activated.connect(self.spot_activated)
        # SNR history plot for a right-click on an SNR or Spot Age cell; over
        # the whole window, so a short spot table dock does not clip it
        self._table_snr_popup = SnrHistoryPopup(self)
        self._spot_table.snr_history_requested.connect(self._on_snr_history_requested)
        # QRZ record and LoTW status for a right-click on a DX Call cell
        self._call_info_popup = CallInfoPopup(self)
        self._spot_table.call_info_requested.connect(self._on_call_info_requested)
        self._qrz_client: QrzClient | None = None  # None: no QRZ login set
        self._lotw_cutoff_days: int = 365
        self._qrz_result_ready.connect(self._on_qrz_result)
        if initial_display_filter != "all":
            self._spot_table.set_display_filter(initial_display_filter)

        # ── Band map ──────────────────────────────────────────────────────────
        self._band_map = BandMap()
        bandmap_dock.addWidget(self._band_map)
        self.new_spot.connect(self._band_map.add_spot)
        self._band_map.spot_activated.connect(self.spot_activated)
        self._band_map.set_band(initial_args.band)
        if initial_display_filter != "all":
            self._band_map.set_display_filter(initial_display_filter)

        # ── Paper QSL-only list ───────────────────────────────────────────────
        _PAPER_COLS = ["Entity", "Call", "Date", "Time", "Band"]
        _PAPER_COL_WIDTHS = [220, 100, 90, 65, 55]
        self._paper_table = QTableWidget(0, len(_PAPER_COLS))
        self._paper_table.setHorizontalHeaderLabels(_PAPER_COLS)
        self._paper_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._paper_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._paper_table.setAlternatingRowColors(True)
        self._paper_table.setSortingEnabled(True)
        _vh = self._paper_table.verticalHeader()
        if _vh is not None:
            _vh.setVisible(False)
        _hdr = self._paper_table.horizontalHeader()
        if _hdr is not None:
            for _col, _w in enumerate(_PAPER_COL_WIDTHS):
                _hdr.setSectionResizeMode(_col, QHeaderView.ResizeMode.Interactive)
                self._paper_table.setColumnWidth(_col, _w)
            _hdr.setStretchLastSection(False)
        paper_dock.addWidget(self._paper_table)

    # -- menu bar -------------------------------------------------------------

    def _build_menus(self) -> None:
        # Build the menu bar.  On macOS Qt moves the Preferences and Quit
        # actions (by menu role) into the application menu.
        menu_bar = self.menuBar()
        assert menu_bar is not None

        act_preferences = QAction("Preferences…", self)
        act_preferences.setMenuRole(QAction.MenuRole.PreferencesRole)
        act_preferences.setShortcut(QKeySequence.StandardKey.Preferences)
        act_preferences.triggered.connect(lambda: self.settings_requested.emit())

        act_reload = QAction("Reload Log", self)
        act_reload.triggered.connect(lambda: self.reload_log_requested.emit())
        act_restart = QAction("Restart", self)
        act_restart.triggered.connect(lambda: self.restart_requested.emit())
        act_connection_log = QAction("Logging Connections…", self)
        act_connection_log.triggered.connect(self._show_connection_log)
        act_quit = QAction("Quit", self)
        act_quit.setMenuRole(QAction.MenuRole.QuitRole)
        act_quit.setShortcut(QKeySequence.StandardKey.Quit)
        # aboutToQuit (connected in DXSpotter) writes the config on the way out
        act_quit.triggered.connect(lambda: QApplication.instance().quit())  # type: ignore[union-attr]

        file_menu = menu_bar.addMenu("File")
        assert file_menu is not None
        file_menu.addAction(act_reload)
        file_menu.addAction(act_restart)
        file_menu.addSeparator()
        file_menu.addAction(act_connection_log)
        file_menu.addSeparator()
        file_menu.addAction(act_quit)
        file_menu.addAction(act_preferences)

        # Laptop mode is intentionally not persisted in the config.
        act_laptop = QAction("Laptop Mode", self)
        act_laptop.setCheckable(True)
        act_laptop.toggled.connect(self._spot_table.set_laptop_mode)
        mode_menu = menu_bar.addMenu("Mode")
        assert mode_menu is not None
        mode_menu.addAction(act_laptop)

    def _show_connection_log(self) -> None:
        # Show (or bring forward) the non-modal Logging Connections window.
        if self._connection_log_window is None:
            self._connection_log_window = ConnectionLogWindow(self)
        self._connection_log_window.show()
        self._connection_log_window.raise_()
        self._connection_log_window.activateWindow()

    # -- parameter tree -------------------------------------------------------

    @staticmethod
    def _clear_action_labels(pt: ParameterTree) -> None:
        def _visit(item) -> None:
            if (
                getattr(getattr(item, "param", None), "type", lambda: None)()
                == "action"
            ):
                item.setText(0, "")
            for i in range(item.childCount()):
                _visit(item.child(i))

        _visit(pt.invisibleRootItem())

    @staticmethod
    def _build_params(args: argparse.Namespace) -> Parameter:
        return Parameter.create(
            name="root",
            type="group",
            children=[
                dict(
                    name="Data Filters",
                    type="group",
                    children=[
                        dict(
                            name="Band",
                            type="list",
                            limits=_BANDS,
                            value=args.band or "10m",
                        ),
                        dict(
                            name="Mode",
                            type="list",
                            limits=_MODES,
                            value=args.mode or "FC",
                        ),
                        dict(
                            name="Decode Filter",
                            type="list",
                            limits=_WSJT_FILTERS,
                            value=getattr(args, "wsjt_filter", "CQ"),
                            tip="WSJT-X: CQ=CQ calls only, all=all decodes, me=calls to my call",
                        ),
                        dict(
                            name="Max Range (km)",
                            type="int",
                            value=args.range or 0,
                            min=0,
                            tip="0 = no range limit",
                        ),
                        dict(
                            name="Max Spot Age (min)",
                            type="int",
                            value=getattr(args, "max_spot_age", 30),
                            min=0,
                            tip="Remove spots older than this many minutes; 0 = keep forever",
                        ),
                        dict(
                            name="Enable Skimmer Spots",
                            type="bool",
                            value=getattr(args, "enable_skimmer_spots", False),
                            tip="Show spots from skimmer reporters (callsign ending in -#)",
                        ),
                    ],
                ),
            ],
        )

    def _collect_settings(self) -> dict:
        # Read all parameter-tree values into a flat dict consumed by
        # DXSpotter._apply_settings.  'All' band is mapped to None.
        df = self._params.child("Data Filters")
        band_str = df.child("Band").value()
        range_km = df.child("Max Range (km)").value()
        return {
            "band": None if band_str == "All" else band_str,
            "mode": df.child("Mode").value(),
            "range": range_km if range_km > 0 else None,
            "wsjt_filter": df.child("Decode Filter").value(),
            "max_spot_age": df.child("Max Spot Age (min)").value(),
            "enable_skimmer_spots": df.child("Enable Skimmer Spots").value(),
        }

    def _on_params_changed(self, _root, changes) -> None:
        for _param, change, _data in changes:
            if change == "value":
                self._update_was_label()
                self.settings_changed.emit(self._collect_settings())
                return

    def _update_clock(self) -> None:
        # refresh the GMT clock in the top toolbar, called every second, and
        # the sunrise/sunset label each minute (relative times, new date)
        self._clock_label.setText(datetime.now(UTC).strftime("%H:%M:%S") + "Z")
        minute: str = datetime.now().strftime("%Y%m%d%H%M")
        if self._sun_minute is not None and minute != self._sun_minute:
            self._update_sun_times()

    def _update_sun_times(self) -> None:
        # Show the sunrise and sunset of the current local date at the station
        # grid, in UTC and local time, each followed by the time relative to
        # it when within SUN_EVENT_WINDOW_MINUTES (e.g. "(SS-10)"); "—" for
        # polar day/night, empty if the grid is not valid.
        now: datetime = datetime.now().astimezone()
        self._sun_minute = now.strftime("%Y%m%d%H%M")
        local_noon: datetime = now.replace(hour=12, minute=0, second=0, microsecond=0)
        try:
            lat, lon = maidenhead_to_latlon(self._station_grid)
        except ValueError:
            self._sun_label.setText("")
            return
        utc_noon: datetime = local_noon.astimezone(UTC)
        utc_midnight: datetime = utc_noon.replace(hour=0)
        times: dict[str, float | None] = sun_times(lat, lon, utc_noon)
        parts: list[str] = []
        for label, key in (("Sunrise", "sunrise"), ("Sunset", "sunset")):
            minutes = times[key]
            if minutes is None:
                parts.append(f"{label} —")
                continue
            event_utc: datetime = utc_midnight + timedelta(minutes=minutes)
            event_local: datetime = event_utc.astimezone()
            text: str = f"{label} {event_utc:%H:%M}Z / {event_local:%H:%M %Z}"
            offset_minutes: float = (now - event_utc).total_seconds() / 60.0
            if abs(offset_minutes) < SUN_EVENT_WINDOW_MINUTES:
                text += f" ({sun_event_offset_text(key, offset_minutes)})"
            parts.append(text)
        self._sun_label.setText("    ".join(parts))

    def _update_was_label(self) -> None:
        if self._was_rb is None:
            return
        band = self._params.child("Data Filters").child("Band").value()
        label = "WAS (all bands)" if band == "All" else f"WAS ({band})"
        self._was_rb.setText(label)

    def _on_criterion_clicked(self, button: QRadioButton) -> None:
        key = button.property("criterion")
        if key:
            self.criterion_changed.emit(key)

    def _on_display_filter_clicked(self, button: QRadioButton) -> None:
        key = button.property("display_filter")
        if key:
            self._spot_table.set_display_filter(key)
            self._band_map.set_display_filter(key)

    # -- public interface -----------------------------------------------------

    def update_counts(
        self,
        psk_count: int,
        wsjt_count: int,
        telnet1_count: int = 0,
        telnet2_count: int = 0,
        telnet3_count: int = 0,
        telnet4_count: int = 0,
    ) -> None:
        """Refresh the Reports panel counters.

        The counts are the reports received on the selected band, including
        reports hidden by the filters or kept out of the table as repeats.

        Parameters
        ----------
        psk_count : int
            Number of PSK Reporter reports received.
        wsjt_count : int
            Number of WSJT-X decodes received.
        telnet1_count : int, optional
            Number of DX Cluster 1 spots received.
        telnet2_count : int, optional
            Number of DX Cluster 2 spots received.
        telnet3_count : int, optional
            Number of DX Cluster 3 spots received.
        telnet4_count : int, optional
            Number of DX Cluster 4 spots received.
        """
        self._lbl_psk.setText(str(psk_count))
        self._lbl_wsjt.setText(str(wsjt_count))
        self._lbl_telnet.setText(
            f"T1: {telnet1_count:>3}  T2: {telnet2_count:>3}  "
            f"T3: {telnet3_count:>3}  T4: {telnet4_count:>3}"
        )
        total = (
            psk_count
            + wsjt_count
            + telnet1_count
            + telnet2_count
            + telnet3_count
            + telnet4_count
        )
        self._lbl_total.setText(str(total))

    def clear_table(self) -> None:
        """Clear the spot table, the bandmap and the SNR history (every band)."""
        self._spot_table.clear()
        self._band_map.clear()
        self._snr_history.clear()

    def _on_snr_report(
        self,
        call: str,
        band: str,
        snr: int,
        unix_time: float,
        source: str,
        mode: str,
    ) -> None:
        # Record the report; a WSJT-X decode also updates the call's table row.
        self._snr_history.add(call, band, unix_time, snr, source, mode)
        if source == "wsjt":
            self._spot_table.update_snr(call, band, snr)

    def _on_snr_history_requested(
        self, call: str, band: str, global_pos: QPoint
    ) -> None:
        # Plot the call's SNR reports on the row's band at the right-click point.
        self._table_snr_popup.show_reports(
            {call: self._snr_history.reports(call, band)},
            self.mapFromGlobal(global_pos),
        )

    def set_snr_plot_background(self, color: str) -> None:
        """Set the background color of the spot table's SNR history plot.

        Parameters
        ----------
        color : str
            A Qt color name or ``'#rrggbb'``; see
            :meth:`~snr_history.SnrHistoryPopup.set_background`.
        """
        self._table_snr_popup.set_background(color)

    def set_space_weather_api_key(self, api_key: str) -> None:
        """Set the NASA DONKI API key of the space-weather readout.

        Parameters
        ----------
        api_key : str
            API key; empty for NASA's demo key.
        """
        self._space_weather.set_api_key(api_key)

    def set_space_weather_paused(self, paused: bool) -> None:
        """Pause the space-weather checks (system sleep) or resume them.

        Parameters
        ----------
        paused : bool
            ``True`` to stop the checks; ``False`` to restart them and
            refresh now.
        """
        self._space_weather.set_paused(paused)

    def set_qrz_login(self, username: str, password: str) -> None:
        """Set the QRZ.com login used by the DX Call right-click popup.

        Parameters
        ----------
        username : str
            QRZ.com username; with *password* empty, QRZ lookups are off.
        password : str
            QRZ.com password.
        """
        self._qrz_client = (
            QrzClient(username, password) if username and password else None
        )

    def set_qrz_browser(self, browser: str) -> None:
        """Set the browser the call info popup opens QRZ pages in.

        Parameters
        ----------
        browser : str
            Browser key from :func:`browser_tabs.browser_choices`.
        """
        self._call_info_popup.set_browser(browser)

    def set_lotw_cutoff_days(self, days: int) -> None:
        """Set the LoTW upload cutoff for the "L" column and the call info popup.

        Parameters
        ----------
        days : int
            Uploads older than this many days do not count; ``0`` accepts
            any upload.
        """
        self._lotw_cutoff_days = days
        self._spot_table.set_lotw_cutoff(days)

    def set_time_column_hidden(self, hidden: bool) -> None:
        """Hide or show the spot table's Time column (Spot Age stays).

        Parameters
        ----------
        hidden : bool
            ``True`` hides the Time column.
        """
        self._spot_table.set_time_column_hidden(hidden)

    def refresh_lotw(self) -> None:
        """Recompute the spot table's "L" column after the LoTW list is (re)loaded."""
        self._spot_table.refresh_lotw()

    def _on_call_info_requested(self, call: str, global_pos: QPoint) -> None:
        # Show the call's LoTW status at once, and start a QRZ lookup in a
        # background thread; its result comes back through _qrz_result_ready.
        client: QrzClient | None = self._qrz_client
        message: str = (
            "Looking up on QRZ…"
            if client is not None
            else "QRZ: no login set (Settings → Online Services)"
        )
        self._call_info_popup.show_call(
            call, self.mapFromGlobal(global_pos), self._lotw_cutoff_days, message
        )
        if client is not None:
            threading.Thread(
                target=lambda: self._qrz_result_ready.emit(client.lookup(call)),
                daemon=True,
                name="qrz-lookup",
            ).start()

    def _on_qrz_result(self, result: QrzResult) -> None:
        # Main thread: show a finished QRZ lookup in the popup.  The record's
        # grid goes to the call's rows, and is saved for later spots, when no
        # spot of the call has a grid; not for a home-call record (a portable
        # call is elsewhere).
        self._call_info_popup.show_qrz_result(result, self._station_grid)
        grid: str = result.fields.get("grid", "")
        if (
            result.found
            and result.record_call.upper() == result.call
            and is_grid(grid)
            and self._spot_table.apply_qrz_grid(result.call, grid)
        ):
            DX_GRIDS.set(result.call, grid, "qrz")

    def snr_history(self, call: str) -> list[tuple[float, int, str, str]]:
        """Return a callsign's recent SNR reports (WSJT-X, PSK Reporter, cluster) on the selected band.

        Parameters
        ----------
        call : str
            Callsign to look up.

        Returns
        -------
        list of tuple[float, int, str, str]
            ``(unix_time, snr, source, mode)`` reports on the data-filter
            band (every band if none is selected); see
            :meth:`~snr_history.SnrHistory.reports`.
        """
        return self._snr_history.reports(call, self._spot_band)

    def spot_data(self) -> dict:
        """Return the spots of every band and the SNR history, for saving.

        Returns
        -------
        dict
            ``{"spots": [...], "snr_reports": [...]}``: the spot dicts of
            :meth:`~spot_window.SpotTable.saved_spots` and the report tuples
            of :meth:`~snr_history.SnrHistory.all_reports`.
        """
        return {
            "spots": self._spot_table.saved_spots(),
            "snr_reports": self._snr_history.all_reports(),
        }

    def restore_spot_data(self, data: dict) -> None:
        """Restore saved spots and SNR reports (see :meth:`spot_data`).

        Spots past the maximum spot age, and SNR reports past the history
        period, are dropped as usual.

        Parameters
        ----------
        data : dict
            Saved data; missing keys restore nothing.
        """
        spots: list[dict] = data.get("spots", [])
        self._spot_table.restore_spots(spots)
        for spot in spots:
            self._band_map.add_spot(spot)
        for call, band, unix_time, snr, source, mode in data.get("snr_reports", []):
            self._snr_history.add(call, band, unix_time, snr, source, mode)

    def set_data_filter(self, data_filter: DataFilter) -> None:
        """Push the data filters (mode, range, decode, skimmer) to the table and bandmap.

        Parameters
        ----------
        data_filter : DataFilter
            Filter settings; spots are hidden or shown in place, never cleared
            (including the spots of other bands than ``data_filter.band``).
        """
        self._spot_band = data_filter.band
        self._spot_table.set_data_filter(data_filter)
        self._band_map.set_data_filter(data_filter)

    def restyle_spots(self, adif_log, criterion: str) -> None:
        """Push a new ADIF log and award criterion into the spot table and bandmap and restyle.

        Parameters
        ----------
        adif_log : ADIFLog or None
            The newly loaded contact log, or ``None`` if no log is available.
        criterion : str
            Award criterion key (see :meth:`~adif_log.ADIFLog.award_status`).
        """
        self._spot_table.set_adif_log(adif_log)
        self._spot_table.set_criterion(criterion)
        self._band_map.set_adif_log(adif_log)
        self._band_map.set_criterion(criterion)

    def set_bandmap_band(self, band: str | None) -> None:
        """Update the band the bandmap displays.

        Called from the 250 ms tick in :class:`~dxspotter.DXSpotter` with
        the effective band derived from the user filter, Commander VFO, or
        WSJT-X dial frequency.

        Parameters
        ----------
        band : str or None
            Band string (e.g. ``'20m'``), or ``None`` to clear the bandmap.
        """
        self._band_map.set_band(band)

    def get_criterion(self) -> str:
        """Return the currently selected award criterion key.

        Returns
        -------
        str
            The ``criterion`` property of the checked radio button, or
            ``'mixed'`` if none is checked.
        """
        for btn in self._crit_group.buttons():
            if btn.isChecked():
                return btn.property("criterion")
        return _DEFAULT_CRITERION

    def set_criterion(self, key: str) -> None:
        """Programmatically select an award criterion and emit criterion_changed.

        Parameters
        ----------
        key : str
            Criterion key (e.g. ``'6m'``, ``'was'``).  No-op if *key* is not
            found among the radio buttons.
        """
        for btn in self._crit_group.buttons():
            if btn.property("criterion") == key:
                btn.setChecked(True)
                self.criterion_changed.emit(key)
                return

    def get_display_filter(self) -> str:
        """Return the currently selected display filter key.

        Returns
        -------
        str
            The ``display_filter`` property of the checked radio button, or
            ``'all'`` if none is checked.
        """
        for btn in self._display_filter_group.buttons():
            if btn.isChecked():
                return btn.property("display_filter")
        return _DEFAULT_DISPLAY_FILTER

    def set_grayline_view(self, view: QWidget) -> None:
        """Place the grayline map widget in the Grayline dock.

        Parameters
        ----------
        view : QWidget
            The :class:`~grayline_view.GraylineView` built by DXSpotter, or
            the :class:`~grayline_view.MapFilesPlaceholder` shown until the
            map files are downloaded.  Replaces the widget placed earlier.
        """
        for old in self._grayline_dock.widgets:
            old.hide()
            old.deleteLater()
        self._grayline_dock.widgets.clear()
        self._grayline_dock.addWidget(view)

    def table_spots(self) -> list[dict]:
        """Return the spots in all Spots-table rows, including filtered ones.

        Returns
        -------
        list of dict
            See :meth:`~spot_window.SpotTable.table_spots`.
        """
        return self._spot_table.table_spots()

    def table_state(self) -> dict[str, str]:
        """Return a summary of the Spots table's state, for the error log.

        Call from the Qt main thread only.

        Returns
        -------
        dict[str, str]
            See :meth:`~spot_window.SpotTable.table_state`.
        """
        return self._spot_table.table_state()

    def spot_is_hidden(self, spot: dict) -> bool:
        """Return whether the Spots-table filters would hide a spot.

        Parameters
        ----------
        spot : dict
            A spot from :meth:`table_spots`.

        Returns
        -------
        bool
            See :meth:`~spot_window.SpotTable.spot_is_hidden`.
        """
        return self._spot_table.spot_is_hidden(spot)

    @property
    def spot_filter_changed(self) -> pyqtBoundSignal:
        """Signal emitted when the Spots-table rows are re-filtered."""
        return self._spot_table.filter_changed

    def update_paper_only_list(self, entries: list[dict]) -> None:
        """Populate the Paper QSL-only dock table.

        Parameters
        ----------
        entries : list[dict]
            Each dict must have keys ``country``, ``call``, ``date``, ``time``,
            and ``band``.  Expected to be pre-sorted alphabetically by country.
            ``date`` is ``YYYYMMDD`` and ``time`` is ``HHMMSS``; both are
            reformatted for display.
        """
        self._paper_table.setSortingEnabled(False)
        self._paper_table.setRowCount(0)
        for row, entry in enumerate(entries):
            self._paper_table.insertRow(row)
            date_raw = entry.get("date", "")
            date_display = (
                f"{date_raw[:4]}-{date_raw[4:6]}-{date_raw[6:8]}"
                if len(date_raw) == 8
                else date_raw
            )
            time_raw = entry.get("time", "")
            time_display = (
                f"{time_raw[:2]}:{time_raw[2:4]}Z" if len(time_raw) >= 4 else time_raw
            )
            for col, text in enumerate(
                [
                    entry.get("country", ""),
                    entry.get("call", ""),
                    date_display,
                    time_display,
                    entry.get("band", "").lower(),
                ]
            ):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self._paper_table.setItem(row, col, item)
        self._paper_table.setSortingEnabled(True)

    def set_max_spot_age(self, minutes: int) -> None:
        """Forward the max-spot-age setting to the spot table and bandmap.

        Parameters
        ----------
        minutes : int
            Remove spots older than this many minutes.  ``0`` disables expiry.
        """
        self._spot_table.set_max_age(minutes)
        self._band_map.set_max_age(minutes)

    def set_log_info(self, text: str) -> None:
        """Set the log-info text in the left side of the top toolbar.

        Parameters
        ----------
        text : str
            Summary string displayed in the top toolbar (e.g. QSO count,
            confirmed DXCC count).
        """
        self._sb_log.setText(text)

    def set_station_info(self, call: str, grid: str) -> None:
        """Set the operator callsign/grid square shown centered in the top toolbar.

        Parameters
        ----------
        call : str
            Operator callsign, or ``''`` if not yet known.
        grid : str
            Maidenhead grid square, or ``''`` if not yet known.
        """
        parts = [p.upper() for p in (call, grid) if p]
        self._station_label.setText("  ".join(parts))
        self._station_grid = grid
        self._update_sun_times()

    def set_pskr_status(self, text: str, ok: bool | str | None = None) -> None:
        """Update the PSK Reporter connection status indicator in the status bar.

        Parameters
        ----------
        text : str
            Status text to display (e.g. ``'PSKR: connected'``).
        ok : bool or str or None, optional
            ``True``    → green text (connected, messages arriving).
            ``'warn'``  → yellow text (connected but broker silent).
            ``False``   → orange text (error / reconnecting).
            ``None``    → gray text (unknown / not yet connected).
        """
        if ok is True:
            color = "#55cc55"
        elif ok == "warn":
            color = "#cccc44"
        elif ok is False:
            color = "#cc8800"
        else:
            color = "#888888"
        self._sb_pskr.setStyleSheet(f"padding: 0 6px; color: {color};")
        self._sb_pskr.setText(text)

    def set_wsjt_status(self, text: str, ok: bool | str | None = None) -> None:
        """Update the WSJT-X connection status indicator in the status bar.

        Parameters
        ----------
        text : str
            Status text to display (e.g. ``'WSJT-X: connected'``).
        ok : bool or str or None, optional
            ``True``    → green text  (connected, decodes arriving).
            ``'warn'``  → yellow text (connected but no recent decodes).
            ``False``   → red text    (no heartbeat for > 45 s).
            ``None``    → gray text   (disabled or waiting for first packet).
        """
        if ok is True:
            color = "#55cc55"
        elif ok == "warn":
            color = "#cccc44"
        elif ok is False:
            color = "#cc4444"
        else:
            color = "#888888"
        self._sb_wsjt.setStyleSheet(f"padding: 0 6px; color: {color};")
        self._sb_wsjt.setText(text)

    def set_rig_status(self, text: str, ok: bool | None = None) -> None:
        """Update the rig-control status indicator on the left of the status bar.

        Parameters
        ----------
        text : str
            Status text to display (e.g. ``'Rig: rigctld 14.025 MHz'``).
        ok : bool or None, optional
            ``True``  → green text (backend reachable).
            ``False`` → red text (enabled but unreachable).
            ``None``  → gray text (rig control disabled).
        """
        if ok is True:
            color = "#55cc55"
        elif ok is False:
            color = "#cc4444"
        else:
            color = "#888888"
        self._sb_rig.setStyleSheet(f"padding: 0 6px; color: {color};")
        self._sb_rig.setText(text)

    def set_telnet_status(self, index: int, text: str, ok: bool | None = None) -> None:
        """Update a DX cluster telnet connection status indicator in the status bar.

        Parameters
        ----------
        index : int
            Cluster index: ``1``-``4`` for T1-T4.
        text : str
            Status text to display (e.g. ``'T1: connected'``).
        ok : bool or None, optional
            ``True``  → green text (TCP session established).
            ``False`` → orange text (connecting / reconnecting).
            ``None``  → gray text (disabled).
        """
        if ok is True:
            color = "#55cc55"
        elif ok is False:
            color = "#cc8800"
        else:
            color = "#888888"
        label = self._sb_telnet.get(index)
        if label is None:
            return
        label.setStyleSheet(f"padding: 0 6px; color: {color};")
        label.setText(text)

    def show_telnet_info(self, index: int, html: str) -> None:
        """Show DX cluster details in a tooltip at the mouse pointer.

        The tooltip stays up while the pointer remains over the cluster's
        status-bar label.

        Parameters
        ----------
        index : int
            Cluster index: ``1``-``4`` for T1-T4.
        html : str
            Rich-text tooltip body.
        """
        label = self._sb_telnet.get(index)
        if label is None:
            return
        QToolTip.showText(QCursor.pos(), html, label, label.rect(), 30_000)
