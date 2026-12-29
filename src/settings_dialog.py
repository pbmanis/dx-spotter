"""Settings dialog for DX Spotter.

Provides :class:`SettingsDialog`, a modal ``QDialog`` that lets the user
configure the log source (ADIF file vs. RumLogNG), the operator's grid square,
and the WSJT-X UDP network settings.

Result values are exposed as read-only properties and consumed by
:meth:`~dxspotter.DXSpotter._open_settings` after the dialog is accepted.
"""

from __future__ import annotations

from pathlib import Path

import pyqtgraph as pg
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QButtonGroup,
    QWidget,
)

from adif_log import RUMLOGNG_DB_PATH
from browser_tabs import browser_choices, platform_default_browser


class SettingsDialog(QDialog):
    """Modal dialog for editing persistent DX Spotter settings.

    Presents three groups of controls:

    * **Log Source** — radio buttons to choose between an ADIF file and the
      RumLogNG CloudKit database.  The RumLogNG option is disabled when the
      database file cannot be found on disk.
    * **Station** — operator's Maidenhead grid square (6 characters).
    * **UDP Network (WSJT-X and WSPR)** — UDP multicast address and port
      number, shared by WSJT-X and the K2K3 Controller's WSPR spots.
    * **WSJT-X** and **WSPR** — which decodes and reports are shown.
    * **Databases** — country file, FCC database, cluster spotter locations,
      LoTW user list (with the LoTW upload cutoff).
    * **Online Services** — the QRZ.com login and the NASA DONKI API key
      for the space-weather readout.

    Result values are read back through the read-only properties
    :attr:`my_grid`, :attr:`log_source`, :attr:`adif_path`,
    :attr:`udp_address`, and :attr:`udp_port` after :meth:`exec` returns
    ``Accepted``.
    """

    #: Emitted when the user requests an FCC database rebuild.
    fcc_update_requested = pyqtSignal()
    #: Emitted when the user requests a LoTW user list download.
    lotw_update_requested = pyqtSignal()
    #: Emitted when the user requests a refresh of the spotter locations.
    spotter_refresh_requested = pyqtSignal()

    def __init__(
        self,
        log_source: str,
        adif_path: str,
        udp_address: str,
        udp_port: int,
        my_call: str = "",
        my_grid: str = "FM05kw",
        rx_grid_prefixes: list[str] | None = None,
        wsjt_reshow_secs: int = 300,
        wsjt_no_spot_mins: int = 2,
        wsjt_show_decodes: bool = True,
        wspr_show_decodes: bool = True,
        wspr_show_heard: bool = True,
        rig_control_enabled: bool = False,
        rig_track_band: bool = True,
        rig_backend: str = "commander",
        commander_port: int = 52002,
        commander_timeout: float = 0.2,
        commander_verify_delay: float = 0.75,
        rigctld_port: int = 4532,
        rigctld_timeout: float = 0.2,
        rigctld_verify_delay: float = 0.75,
        telnet1_enabled: bool = False,
        telnet1_host: str = "",
        telnet1_port: int = 7300,
        telnet1_callsign: str = "",
        telnet1_command: str = "",
        telnet2_enabled: bool = False,
        telnet2_host: str = "",
        telnet2_port: int = 7300,
        telnet2_callsign: str = "",
        telnet2_command: str = "",
        telnet3_enabled: bool = False,
        telnet3_host: str = "",
        telnet3_port: int = 7300,
        telnet3_callsign: str = "",
        telnet3_command: str = "",
        telnet4_enabled: bool = False,
        telnet4_host: str = "",
        telnet4_port: int = 7300,
        telnet4_callsign: str = "",
        telnet4_command: str = "",
        telnet_us_ca_spotters_only: bool = False,
        pskr_enabled: bool = True,
        pskr_host: str = "mqtt.pskreporter.info",
        pskr_port: int = 1883,
        pskr_service_name: str = "PSK Reporter",
        pskr_reshow_secs: int = 300,
        pskr_no_spot_mins: int = 3,
        cty_path: str = "",
        snr_plot_background: str = "black",
        hide_time_column: bool = False,
        qrz_username: str = "",
        qrz_password: str = "",
        lotw_cutoff_days: int = 365,
        qrz_browser: str = "",
        space_weather_api_key: str = "DEMO-KEY",
        parent=None,
    ) -> None:
        """Build and populate the settings dialog.

        Parameters
        ----------
        log_source : str
            Current log source key: ``'adif'`` or ``'rumlogng'``.
        adif_path : str
            Current path to the ADIF log file (pre-fills the file field).
        udp_address : str
            Current WSJT-X UDP multicast address (pre-fills the address field).
        udp_port : int
            Current WSJT-X UDP port (pre-fills the port spinner).
        my_call : str, optional
            Operator's callsign (default empty: none).  The ``-c``/``--call``
            option overrides it.
        my_grid : str, optional
            Operator's Maidenhead grid square (default ``'FM05kw'``).
        rx_grid_prefixes : list[str] or None, optional
            Two-character Maidenhead grid prefixes used to restrict PSK Reporter
            spots by reporter location.  Shown as a space-separated string.
            ``None`` uses the default list.
        wsjt_reshow_secs : int, optional
            Minimum seconds between successive table entries for the same WSJT-X
            callsign.  Default is ``300``.
        wsjt_no_spot_mins : int, optional
            Minutes without any Decode packet before the WSJT-X status turns
            yellow.  Default is ``2``.
        wsjt_show_decodes : bool, optional
            Whether WSJT-X decodes are added to the spot table and (when
            ``-t``/``--terminal`` is active) printed to the terminal.
            Default ``True``.
        wspr_show_decodes : bool, optional
            Whether WSPR spots (such as those from the K2K3 Controller's WSPR
            panel) are added to the spot table and map.  Default ``True``.
        wspr_show_heard : bool, optional
            Whether stations that heard this callsign's WSPR transmissions are
            fetched from wspr.live and shown.  Default ``True``.
        rig_control_enabled : bool, optional
            Whether rig control (double-click QSY) is active.  Applies to
            whichever backend ``rig_backend`` selects.  Default ``False``.
        rig_track_band : bool, optional
            Whether the active backend's reported VFO frequency is allowed to
            override the Band filter.  Independent of ``rig_control_enabled``
            so it can be turned off if the backend misreports frequency,
            without losing double-click QSY.  Default ``True``.
        rig_backend : str, optional
            Which rig-control backend to use: ``'commander'`` or
            ``'rigctld'``.  Default ``'commander'``.
        commander_port : int, optional
            TCP port Commander listens on.  Default ``52002``.
        commander_timeout : float, optional
            Per-query TCP receive timeout in seconds.  Default ``0.2``.
        commander_verify_delay : float, optional
            Seconds to wait after a set command before reading back rig state.
            Default ``0.75``.
        rigctld_port : int, optional
            TCP port rigctld listens on.  Default ``4532``.
        rigctld_timeout : float, optional
            Per-query TCP receive timeout in seconds.  Default ``0.2``.
        rigctld_verify_delay : float, optional
            Seconds to wait after a set command before reading back rig state.
            Default ``0.75``.
        telnet1_enabled : bool, optional
            Whether DX Cluster 1 is enabled.  Default ``False``.
        telnet1_host : str, optional
            Hostname or IP address for cluster 1.  Default ``''``.
        telnet1_port : int, optional
            TCP port for cluster 1.  Default ``7300``.
        telnet1_callsign : str, optional
            Login callsign for cluster 1.  Default ``''``.
        telnet1_command : str, optional
            Command sent to cluster 1 after login (e.g. ``'sh/dx/50'``).
            Default ``''``.
        telnet2_enabled : bool, optional
            Whether DX Cluster 2 is enabled.  Default ``False``.
        telnet2_host : str, optional
            Hostname or IP address for cluster 2.  Default ``''``.
        telnet2_port : int, optional
            TCP port for cluster 2.  Default ``7300``.
        telnet2_callsign : str, optional
            Login callsign for cluster 2.  Default ``''``.
        telnet2_command : str, optional
            Command sent to cluster 2 after login.  Default ``''``.
        telnet3_enabled : bool, optional
            Whether DX Cluster 3 is enabled.  Default ``False``.
        telnet3_host : str, optional
            Hostname or IP address for cluster 3.  Default ``''``.
        telnet3_port : int, optional
            TCP port for cluster 3.  Default ``7300``.
        telnet3_callsign : str, optional
            Login callsign for cluster 3.  Default ``''``.
        telnet3_command : str, optional
            Command sent to cluster 3 after login.  Default ``''``.
        telnet4_enabled : bool, optional
            Whether DX Cluster 4 is enabled.  Default ``False``.
        telnet4_host : str, optional
            Hostname or IP address for cluster 4.  Default ``''``.
        telnet4_port : int, optional
            TCP port for cluster 4.  Default ``7300``.
        telnet4_callsign : str, optional
            Login callsign for cluster 4.  Default ``''``.
        telnet4_command : str, optional
            Command sent to cluster 4 after login.  Default ``''``.
        telnet_us_ca_spotters_only : bool, optional
            Whether to discard DX Cluster spots whose reporting station is
            outside the US/Canada.  Default ``False``.
        pskr_enabled : bool, optional
            Whether the PSK Reporter MQTT connection is enabled.  Default ``True``.
        pskr_host : str, optional
            PSK Reporter MQTT broker hostname.  Default ``'mqtt.pskreporter.info'``.
        pskr_port : int, optional
            PSK Reporter MQTT broker port.  Default ``1883``.
        pskr_service_name : str, optional
            Free-text label for the PSK Reporter connection, for reference only.
            Default ``'PSK Reporter'``.
        pskr_reshow_secs : int, optional
            Minimum seconds between successive table entries for the same
            PSK Reporter callsign.  Default is ``300``.
        pskr_no_spot_mins : int, optional
            Minutes with no broker messages after which the PSK Reporter status
            indicator warns (yellow).  Default is ``3``.
        cty_path : str, optional
            Path to the current cached CTY plist file (used only for display).
            Default ``''``.
        snr_plot_background : str, optional
            Background color of the command-click SNR history plot (a Qt
            color name or ``'#rrggbb'``).  Default ``'black'``.
        hide_time_column : bool, optional
            Whether the spot table's Time column is hidden.  Default
            ``False``.
        qrz_username : str, optional
            QRZ.com username.  Default ``''`` (no QRZ lookups).
        qrz_password : str, optional
            QRZ.com password (from the keychain).  Default ``''``.
        lotw_cutoff_days : int, optional
            Maximum age in days of a station's last LoTW upload for it to
            count as a LoTW user; ``0`` accepts any upload.  Default ``365``.
        qrz_browser : str, optional
            Browser key for the "Open on QRZ.com" button (see
            :func:`browser_tabs.browser_choices`).  Default ``''``, or a key
            not offered on this platform: the platform default.
        space_weather_api_key : str, optional
            NASA DONKI API key for the space-weather readout.  Default
            ``'DEMO-KEY'``.
        parent : QWidget or None, optional
            Optional Qt parent widget.
        """
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # ── Log source ────────────────────────────────────────────────────────
        src_box = QGroupBox("Log Source  (read-only)")
        src_layout = QVBoxLayout(src_box)

        self._src_group = QButtonGroup(self)
        self._rb_adif = QRadioButton("ADIF file")
        self._rb_rum = QRadioButton("RumLogNG (CloudKit database)")
        self._src_group.addButton(self._rb_adif, 0)
        self._src_group.addButton(self._rb_rum, 1)
        src_layout.addWidget(self._rb_adif)
        src_layout.addWidget(self._rb_rum)

        rumlogng_exists = Path(RUMLOGNG_DB_PATH).exists()
        self._rb_rum.setEnabled(rumlogng_exists)
        if not rumlogng_exists:
            self._rb_rum.setText(
                "RumLogNG (CloudKit database)  — not found on this machine"
            )

        # ADIF path row (shown only when ADIF source is selected)
        self._adif_row_widget = QGroupBox("ADIF Log File")
        adif_row = QHBoxLayout(self._adif_row_widget)
        self._adif_edit = QLineEdit(adif_path)
        browse_btn = QPushButton("Browse…")
        browse_btn.setFixedWidth(80)
        browse_btn.clicked.connect(self._browse_adif)
        adif_row.addWidget(self._adif_edit)
        adif_row.addWidget(browse_btn)

        src_layout.addWidget(self._adif_row_widget)

        # RumLogNG path info label (shown only when RumLogNG selected)
        self._rum_info = QLabel(f"Database path (read-only):\n{RUMLOGNG_DB_PATH}")
        self._rum_info.setWordWrap(True)
        self._rum_info.setStyleSheet("color: #aaaaaa; font-size: 10pt;")
        src_layout.addWidget(self._rum_info)

        # set initial state
        if log_source == "rumlogng" and rumlogng_exists:
            self._rb_rum.setChecked(True)
        else:
            self._rb_adif.setChecked(True)
        self._update_log_source_ui()

        self._src_group.idToggled.connect(
            lambda _id, checked: self._update_log_source_ui() if checked else None
        )

        # ── Station ───────────────────────────────────────────────────────────
        station_box = QGroupBox("Station")
        station_form = QFormLayout(station_box)
        self._call_edit = QLineEdit(my_call.upper())
        self._call_edit.setMaxLength(12)
        self._call_edit.setPlaceholderText("e.g. NC3G")
        self._call_edit.setToolTip(
            "Used for the WSPR map and wspr.live reports; the -c option overrides it"
        )
        station_form.addRow("My Callsign:", self._call_edit)
        self._grid_edit = QLineEdit(my_grid.upper())
        self._grid_edit.setMaxLength(6)
        self._grid_edit.setPlaceholderText("e.g. FM05kw")
        station_form.addRow("My Grid Square:", self._grid_edit)

        # ── Display ───────────────────────────────────────────────────────────
        display_box = QGroupBox("Display")
        display_form = QFormLayout(display_box)
        self._snr_background_button = pg.ColorButton(color=snr_plot_background)
        self._snr_background_button.setToolTip(
            "Background of the SNR history plot (command-click on the World Map)"
        )
        display_form.addRow("SNR Plot Background:", self._snr_background_button)
        self._hide_time_cb = QCheckBox("Hide the Time column (Spot Age stays)")
        self._hide_time_cb.setChecked(hide_time_column)
        display_form.addRow("", self._hide_time_cb)

        # ── UDP network, WSJT-X and WSPR ─────────────────────────────────────
        udp_box = QGroupBox("UDP Network (WSJT-X and WSPR)")
        udp_form = QFormLayout(udp_box)
        wsjt_box = QGroupBox("WSJT-X")
        wsjt_form = QFormLayout(wsjt_box)
        wspr_box = QGroupBox("WSPR (K2K3 Controller)")
        wspr_form = QFormLayout(wspr_box)
        self._addr_edit = QLineEdit(udp_address)
        self._port_spin = QSpinBox()
        self._port_spin.setRange(1024, 65535)
        self._port_spin.setValue(udp_port)

        _prefixes = (
            rx_grid_prefixes
            if rx_grid_prefixes is not None
            else ["FM", "FN", "FL", "EL", "EN", "EM"]
        )
        self._rx_grid_edit = QLineEdit(" ".join(_prefixes))
        self._rx_grid_edit.setPlaceholderText(
            "e.g. FM FN FL  (blank = accept all reporters)"
        )

        self._reshow_spin = QSpinBox()
        self._reshow_spin.setRange(0, 3600)
        self._reshow_spin.setSuffix(" s")
        self._reshow_spin.setValue(wsjt_reshow_secs)

        self._no_spot_spin = QSpinBox()
        self._no_spot_spin.setRange(1, 60)
        self._no_spot_spin.setSuffix(" min")
        self._no_spot_spin.setValue(wsjt_no_spot_mins)

        self._wsjt_show_cb = QCheckBox("Show WSJT-X decodes (table + terminal)")
        self._wsjt_show_cb.setChecked(wsjt_show_decodes)
        self._wspr_show_cb = QCheckBox("Show WSPR decodes (table + map)")
        self._wspr_show_cb.setChecked(wspr_show_decodes)
        self._wspr_heard_cb = QCheckBox("Show who heard me (wspr.live)")
        self._wspr_heard_cb.setChecked(wspr_show_heard)
        self._wspr_heard_cb.setToolTip(
            "Shows stations that heard your WSPR transmissions. Reports forwarded by "
            "the K2K3 Controller arrive on the WSJT-X UDP port; DX Spotter's own "
            "wspr.live polling (every 5 minutes) needs your callsign (-c CALL)."
        )

        udp_form.addRow("UDP Server Address:", self._addr_edit)
        udp_form.addRow("UDP Port:", self._port_spin)
        wsjt_form.addRow("Reporter Grid Prefixes:", self._rx_grid_edit)
        wsjt_form.addRow("Call Re-show Interval:", self._reshow_spin)
        wsjt_form.addRow("No-decode warning after:", self._no_spot_spin)
        wsjt_form.addRow("", self._wsjt_show_cb)
        wspr_form.addRow("", self._wspr_show_cb)
        wspr_form.addRow("", self._wspr_heard_cb)

        udp_note = QLabel(
            "Use 224.0.0.1 (multicast) so multiple apps (RUMlogNG, GridTracker…) "
            "each receive their own copy.  WSPR spots arrive on the same address "
            "and port; set them in the K2K3 Controller's Settings, WSPR tab, "
            '"Send spots to".  UDP changes take effect on next launch.'
        )
        udp_note.setWordWrap(True)
        udp_note.setStyleSheet("color: #999999; font-size: 10pt;")

        # ── Communication (rig control) ───────────────────────────────────────
        cmd_box = QGroupBox("Communication  (Rig Control)")
        cmd_layout = QVBoxLayout(cmd_box)

        common_form = QFormLayout()
        self._cmd_enabled = QCheckBox("Enable rig control for CW / SSB spots")
        self._cmd_enabled.setChecked(rig_control_enabled)

        self._cmd_track_band = QCheckBox("Track Band filter from VFO")
        self._cmd_track_band.setChecked(rig_track_band)

        self._backend_group = QButtonGroup(self)
        self._rb_backend_commander = QRadioButton("DX Lab Commander")
        self._rb_backend_rigctld = QRadioButton("rigctld (Hamlib / K2K3Controller)")
        self._backend_group.addButton(self._rb_backend_commander, 0)
        self._backend_group.addButton(self._rb_backend_rigctld, 1)
        if rig_backend == "rigctld":
            self._rb_backend_rigctld.setChecked(True)
        else:
            self._rb_backend_commander.setChecked(True)
        backend_row = QHBoxLayout()
        backend_row.addWidget(self._rb_backend_commander)
        backend_row.addWidget(self._rb_backend_rigctld)

        common_form.addRow("", self._cmd_enabled)
        common_form.addRow("", self._cmd_track_band)
        common_form.addRow("Backend:", backend_row)
        cmd_layout.addLayout(common_form)

        # -- Commander-specific settings --
        self._cmd_settings_box = QGroupBox("DX Lab Commander Settings")
        cmd_form = QFormLayout(self._cmd_settings_box)

        self._cmd_port_spin = QSpinBox()
        self._cmd_port_spin.setRange(1024, 65535)
        self._cmd_port_spin.setValue(commander_port)

        self._cmd_timeout_spin = QDoubleSpinBox()
        self._cmd_timeout_spin.setRange(0.05, 5.0)
        self._cmd_timeout_spin.setSingleStep(0.05)
        self._cmd_timeout_spin.setDecimals(2)
        self._cmd_timeout_spin.setSuffix(" s")
        self._cmd_timeout_spin.setValue(commander_timeout)

        self._cmd_delay_spin = QDoubleSpinBox()
        self._cmd_delay_spin.setRange(0.1, 10.0)
        self._cmd_delay_spin.setSingleStep(0.05)
        self._cmd_delay_spin.setDecimals(2)
        self._cmd_delay_spin.setSuffix(" s")
        self._cmd_delay_spin.setValue(commander_verify_delay)

        cmd_form.addRow("TCP Port:", self._cmd_port_spin)
        cmd_form.addRow("Query timeout:", self._cmd_timeout_spin)
        cmd_form.addRow("Verify delay:", self._cmd_delay_spin)
        cmd_layout.addWidget(self._cmd_settings_box)

        # -- rigctld-specific settings --
        self._rigctld_settings_box = QGroupBox("rigctld Settings")
        rigctld_form = QFormLayout(self._rigctld_settings_box)

        self._rigctld_port_spin = QSpinBox()
        self._rigctld_port_spin.setRange(1024, 65535)
        self._rigctld_port_spin.setValue(rigctld_port)

        self._rigctld_timeout_spin = QDoubleSpinBox()
        self._rigctld_timeout_spin.setRange(0.05, 5.0)
        self._rigctld_timeout_spin.setSingleStep(0.05)
        self._rigctld_timeout_spin.setDecimals(2)
        self._rigctld_timeout_spin.setSuffix(" s")
        self._rigctld_timeout_spin.setValue(rigctld_timeout)

        self._rigctld_delay_spin = QDoubleSpinBox()
        self._rigctld_delay_spin.setRange(0.1, 10.0)
        self._rigctld_delay_spin.setSingleStep(0.05)
        self._rigctld_delay_spin.setDecimals(2)
        self._rigctld_delay_spin.setSuffix(" s")
        self._rigctld_delay_spin.setValue(rigctld_verify_delay)

        rigctld_form.addRow("TCP Port:", self._rigctld_port_spin)
        rigctld_form.addRow("Query timeout:", self._rigctld_timeout_spin)
        rigctld_form.addRow("Verify delay:", self._rigctld_delay_spin)
        cmd_layout.addWidget(self._rigctld_settings_box)

        self._update_rig_backend_ui()
        self._backend_group.idToggled.connect(
            lambda _id, checked: self._update_rig_backend_ui() if checked else None
        )

        cmd_note = QLabel(
            "Only one backend talks to the rig at a time — pick the one "
            "actually connected to it.  Verify delay must cover at least one "
            'backend poll cycle (~0.7 s minimum).  Uncheck "Track Band '
            'filter" if the backend reports a stale or incorrect VFO '
            "frequency — it was overriding manual band selection."
        )
        cmd_note.setWordWrap(True)
        cmd_note.setStyleSheet("color: #999999; font-size: 10pt;")

        # ── Country Lookup File (CTY) ─────────────────────────────────────────
        self._cty_refreshed: bool = False
        cty_box = QGroupBox("Country Lookup File (CTY)")
        cty_layout = QVBoxLayout(cty_box)
        self._cty_status_label = QLabel()
        self._cty_refresh_btn = QPushButton("Refresh CTY…")
        self._cty_refresh_btn.clicked.connect(self._refresh_cty)
        cty_layout.addWidget(self._cty_status_label)
        cty_layout.addWidget(self._cty_refresh_btn)
        self._update_cty_label()

        # ── FCC Amateur Call Database ─────────────────────────────────────────
        fcc_box = QGroupBox("FCC Amateur Call Database")
        fcc_layout = QVBoxLayout(fcc_box)
        self._fcc_status_label = QLabel()
        self._fcc_update_btn = QPushButton("Update FCC Database…")
        self._fcc_update_btn.clicked.connect(self._request_fcc_update)
        fcc_layout.addWidget(self._fcc_status_label)
        fcc_layout.addWidget(self._fcc_update_btn)
        fcc_note = QLabel(
            "Downloads and indexes the FCC ULS amateur license database "
            "(~30 MB).  Used to compute reporter distance for DX Cluster "
            "spots.  The download runs in the background; progress appears "
            "in the main window status bar."
        )
        fcc_note.setWordWrap(True)
        fcc_note.setStyleSheet("color: #999999; font-size: 10pt;")
        fcc_layout.addWidget(fcc_note)
        self._update_fcc_label()

        # ── Cluster Spotter Locations ─────────────────────────────────────────
        spotter_box = QGroupBox("Cluster Spotter Locations")
        spotter_layout = QVBoxLayout(spotter_box)
        self._spotter_status_label = QLabel()
        self._spotter_refresh_btn = QPushButton("Refresh Spotter Locations…")
        self._spotter_refresh_btn.clicked.connect(self._request_spotter_refresh)
        spotter_layout.addWidget(self._spotter_status_label)
        spotter_layout.addWidget(self._spotter_refresh_btn)
        spotter_note = QLabel(
            "Grids of DX Cluster spotters outside the FCC database, for the "
            "range filter: the Reverse Beacon Network skimmer list, plus QRZ "
            "lookups (XML subscription needed) of other spotters as they "
            "appear.  Refresh downloads the RBN list again and repeats the "
            "QRZ lookups as spotters reappear."
        )
        spotter_note.setWordWrap(True)
        spotter_note.setStyleSheet("color: #999999; font-size: 10pt;")
        spotter_layout.addWidget(spotter_note)
        self._update_spotter_label()

        # ── LoTW User Activity ────────────────────────────────────────────────
        lotw_box = QGroupBox("LoTW User Activity (ARRL)")
        lotw_layout = QVBoxLayout(lotw_box)
        self._lotw_status_label = QLabel()
        self._lotw_cutoff_spin = QSpinBox()
        self._lotw_cutoff_spin.setRange(0, 3650)
        self._lotw_cutoff_spin.setSuffix(" days")
        self._lotw_cutoff_spin.setSpecialValueText("no cutoff")
        self._lotw_cutoff_spin.setValue(lotw_cutoff_days)
        self._lotw_update_btn = QPushButton("Update LoTW User List…")
        self._lotw_update_btn.clicked.connect(self._request_lotw_update)
        lotw_form = QFormLayout()
        lotw_form.addRow("Last upload within:", self._lotw_cutoff_spin)
        lotw_layout.addWidget(self._lotw_status_label)
        lotw_layout.addLayout(lotw_form)
        lotw_layout.addWidget(self._lotw_update_btn)
        lotw_note = QLabel(
            "ARRL's public list of LoTW users and their last upload date (~6 MB, "
            "no login needed), refreshed at startup when more than a day old.  "
            'The spot table\'s "L" column marks stations whose last upload is '
            "within the cutoff; the DX Call right-click popup shows the date."
        )
        lotw_note.setWordWrap(True)
        lotw_note.setStyleSheet("color: #999999; font-size: 10pt;")
        lotw_layout.addWidget(lotw_note)
        self._update_lotw_label()

        # ── QRZ.com XML Lookup ────────────────────────────────────────────────
        qrz_box = QGroupBox("QRZ.com Lookup")
        qrz_layout = QVBoxLayout(qrz_box)
        qrz_form = QFormLayout()
        self._qrz_user_edit = QLineEdit(qrz_username)
        self._qrz_user_edit.setPlaceholderText("QRZ.com username (blank = no lookups)")
        self._qrz_password_edit = QLineEdit(qrz_password)
        self._qrz_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        qrz_form.addRow("Username:", self._qrz_user_edit)
        qrz_form.addRow("Password:", self._qrz_password_edit)
        self._qrz_browser_combo = QComboBox()
        choices = browser_choices()
        for key, label in choices:
            self._qrz_browser_combo.addItem(label, key)
        keys = [key for key, _ in choices]
        selected = qrz_browser if qrz_browser in keys else platform_default_browser()
        self._qrz_browser_combo.setCurrentIndex(keys.index(selected))
        qrz_form.addRow("Open QRZ pages in:", self._qrz_browser_combo)
        qrz_layout.addLayout(qrz_form)
        qrz_test_row = QHBoxLayout()
        qrz_test_btn = QPushButton("Test Login")
        qrz_test_btn.clicked.connect(self._test_qrz_login)
        self._qrz_status_label = QLabel()
        qrz_test_row.addWidget(qrz_test_btn)
        qrz_test_row.addWidget(self._qrz_status_label, 1)
        qrz_layout.addLayout(qrz_test_row)
        qrz_note = QLabel(
            "Used by the DX Call right-click popup.  A free QRZ.com account "
            "gives basic data (name, city, country); an XML Logbook Data "
            "subscription gives the full record.  The account type is "
            "detected at login.  The password is stored in the macOS Keychain, "
            "not in the config file.\n\n"
            "macOS: Safari, Chrome, Edge and Brave reuse a tab already showing "
            "qrz.com (else open one); macOS asks once for permission to control "
            "the browser.  Windows and the system default browser always open a "
            "new tab."
        )
        qrz_note.setWordWrap(True)
        qrz_note.setStyleSheet("color: #999999; font-size: 10pt;")
        qrz_layout.addWidget(qrz_note)

        # ── Space Weather ─────────────────────────────────────────────────────
        space_weather_box = QGroupBox("Space Weather (NASA DONKI)")
        space_weather_layout = QVBoxLayout(space_weather_box)
        space_weather_form = QFormLayout()
        self._space_weather_key_edit = QLineEdit(space_weather_api_key)
        self._space_weather_key_edit.setPlaceholderText("DEMO-KEY")
        space_weather_form.addRow("API key:", self._space_weather_key_edit)
        space_weather_layout.addLayout(space_weather_form)
        space_weather_note = QLabel(
            "Used for the geomagnetic storm level in the space-weather readout "
            "at the top of the window.  DEMO-KEY is NASA's demo key, which is "
            "rate-limited, so the storm level is fetched hourly; with a free "
            "personal key from api.nasa.gov it is fetched every 15 minutes.  "
            "The other indices are fetched hourly either way."
        )
        space_weather_note.setWordWrap(True)
        space_weather_note.setStyleSheet("color: #999999; font-size: 10pt;")
        space_weather_layout.addWidget(space_weather_note)

        # ── DX Cluster (Telnet) ───────────────────────────────────────────────
        telnet_filter_box = QGroupBox("DX Cluster Filtering")
        telnet_filter_layout = QVBoxLayout(telnet_filter_box)
        self._telnet_us_ca_only = QCheckBox("Only show spots from US/Canada spotters")
        self._telnet_us_ca_only.setChecked(telnet_us_ca_spotters_only)
        telnet_filter_layout.addWidget(self._telnet_us_ca_only)
        telnet_filter_note = QLabel(
            "When checked, a spot is shown only if the reporting/spotting "
            "station (not the DX station) is in the US or Canada.  Uncheck "
            "to see spots from any spotter worldwide."
        )
        telnet_filter_note.setWordWrap(True)
        telnet_filter_note.setStyleSheet("color: #999999; font-size: 10pt;")
        telnet_filter_layout.addWidget(telnet_filter_note)

        telnet_box = QGroupBox("DX Cluster (Telnet)")
        telnet_layout = QGridLayout(telnet_box)

        def _build_cluster_box(
            title: str,
            enabled: bool,
            host: str,
            port: int,
            callsign: str,
            command: str,
            host_placeholder: str,
        ) -> tuple[QGroupBox, QCheckBox, QLineEdit, QSpinBox, QLineEdit, QLineEdit]:
            # Build one "Cluster N" group box; returns the box plus its widgets.
            box = QGroupBox(title)
            form = QFormLayout(box)
            enabled_cb = QCheckBox("Enable")
            enabled_cb.setChecked(enabled)
            host_edit = QLineEdit(host)
            host_edit.setPlaceholderText(host_placeholder)
            port_spin = QSpinBox()
            port_spin.setRange(1, 65535)
            port_spin.setValue(port)
            call_edit = QLineEdit(callsign.upper())
            call_edit.setPlaceholderText("Your callsign")
            call_edit.setToolTip(
                "Login callsign for this cluster.\n\n"
                "DXSpider nodes (e.g. W3LPL, many others) allow only ONE session "
                "per callsign across the whole interconnected cluster network. "
                "Using the same bare callsign on two DXSpider clusters makes them "
                "repeatedly disconnect each other.\n\n"
                "To avoid this, give each cluster a distinct SSID suffix such as "
                "NC3G-1, NC3G-2, etc. If you enter a bare callsign with no '-SSID', "
                "DX Spotter automatically appends this cluster's index (e.g. "
                "'NC3G' on Cluster 3 logs in as 'NC3G-3') so connections never "
                "collide. The login SSID does not affect displayed spots."
            )
            cmd_edit = QLineEdit(command)
            cmd_edit.setPlaceholderText("e.g. sh/dx/50 (optional)")
            form.addRow("", enabled_cb)
            form.addRow("Host:", host_edit)
            form.addRow("Port:", port_spin)
            form.addRow("Callsign:", call_edit)
            form.addRow("Login cmd:", cmd_edit)
            return box, enabled_cb, host_edit, port_spin, call_edit, cmd_edit

        (
            c1_box,
            self._t1_enabled,
            self._t1_host,
            self._t1_port,
            self._t1_call,
            self._t1_cmd,
        ) = _build_cluster_box(
            "Cluster 1",
            telnet1_enabled,
            telnet1_host,
            telnet1_port,
            telnet1_callsign,
            telnet1_command,
            "e.g. dxc.k0xm.net",
        )
        (
            c2_box,
            self._t2_enabled,
            self._t2_host,
            self._t2_port,
            self._t2_call,
            self._t2_cmd,
        ) = _build_cluster_box(
            "Cluster 2",
            telnet2_enabled,
            telnet2_host,
            telnet2_port,
            telnet2_callsign,
            telnet2_command,
            "e.g. dxc.w3lpl.net",
        )
        (
            c3_box,
            self._t3_enabled,
            self._t3_host,
            self._t3_port,
            self._t3_call,
            self._t3_cmd,
        ) = _build_cluster_box(
            "Cluster 3",
            telnet3_enabled,
            telnet3_host,
            telnet3_port,
            telnet3_callsign,
            telnet3_command,
            "e.g. dxc.ve7cc.net",
        )
        (
            c4_box,
            self._t4_enabled,
            self._t4_host,
            self._t4_port,
            self._t4_call,
            self._t4_cmd,
        ) = _build_cluster_box(
            "Cluster 4",
            telnet4_enabled,
            telnet4_host,
            telnet4_port,
            telnet4_callsign,
            telnet4_command,
            "e.g. dxc.nc7j.com",
        )

        # 2x2 grid: cluster 1/2 on the top row, 3/4 on the bottom row.
        telnet_layout.addWidget(c1_box, 0, 0)
        telnet_layout.addWidget(c2_box, 0, 1)
        telnet_layout.addWidget(c3_box, 1, 0)
        telnet_layout.addWidget(c4_box, 1, 1)

        # ── PSK Reporter ──────────────────────────────────────────────────────
        pskr_box = QGroupBox("PSK Reporter (MQTT)")
        pskr_form = QFormLayout(pskr_box)
        self._pskr_enabled = QCheckBox("Enable")
        self._pskr_enabled.setChecked(pskr_enabled)
        self._pskr_host = QLineEdit(pskr_host)
        self._pskr_host.setPlaceholderText("e.g. mqtt.pskreporter.info")
        self._pskr_port = QSpinBox()
        self._pskr_port.setRange(1, 65535)
        self._pskr_port.setValue(pskr_port)
        self._pskr_service_name = QLineEdit(pskr_service_name)
        self._pskr_service_name.setPlaceholderText("e.g. PSK Reporter")
        self._pskr_reshow_spin = QSpinBox()
        self._pskr_reshow_spin.setRange(0, 3600)
        self._pskr_reshow_spin.setSuffix(" s")
        self._pskr_reshow_spin.setValue(pskr_reshow_secs)
        self._pskr_no_spot_spin = QSpinBox()
        self._pskr_no_spot_spin.setRange(1, 60)
        self._pskr_no_spot_spin.setSuffix(" min")
        self._pskr_no_spot_spin.setValue(pskr_no_spot_mins)
        pskr_form.addRow("", self._pskr_enabled)
        pskr_form.addRow("MQTT Host:", self._pskr_host)
        pskr_form.addRow("MQTT Port:", self._pskr_port)
        pskr_form.addRow("Service Name:", self._pskr_service_name)
        pskr_form.addRow("Call Re-show Interval:", self._pskr_reshow_spin)
        pskr_form.addRow("No-spot warning after:", self._pskr_no_spot_spin)

        pskr_note = QLabel(
            "Service Name is for reference only (shown in this dialog); it has "
            "no effect on the MQTT connection itself.  Call Re-show Interval "
            "limits how often the same callsign can jump back to the top of "
            "the spot table (0 = no limit)."
        )
        pskr_note.setWordWrap(True)
        pskr_note.setStyleSheet("color: #999999; font-size: 10pt;")

        # ── buttons ───────────────────────────────────────────────────────────
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        tabs = QTabWidget()

        tab_log = QWidget()
        tab_log_layout = QVBoxLayout(tab_log)
        tab_log_layout.addWidget(src_box)
        tab_log_layout.addWidget(station_box)
        tab_log_layout.addWidget(display_box)
        tab_log_layout.addStretch()
        tabs.addTab(tab_log, "Log & Station")

        tab_wsjt = QWidget()
        tab_wsjt_layout = QVBoxLayout(tab_wsjt)
        tab_wsjt_layout.addWidget(udp_box)
        tab_wsjt_layout.addWidget(wsjt_box)
        tab_wsjt_layout.addWidget(wspr_box)
        tab_wsjt_layout.addWidget(udp_note)
        tab_wsjt_layout.addStretch()
        tabs.addTab(tab_wsjt, "WSJT-X / WSPR")

        tab_pskr = QWidget()
        tab_pskr_layout = QVBoxLayout(tab_pskr)
        tab_pskr_layout.addWidget(pskr_box)
        tab_pskr_layout.addWidget(pskr_note)
        tab_pskr_layout.addStretch()
        tabs.addTab(tab_pskr, "PSK Reporter")

        tab_cmd = QWidget()
        tab_cmd_layout = QVBoxLayout(tab_cmd)
        tab_cmd_layout.addWidget(cmd_box)
        tab_cmd_layout.addWidget(cmd_note)
        tab_cmd_layout.addStretch()
        tabs.addTab(tab_cmd, "Communication")

        tab_cluster = QWidget()
        tab_cluster_layout = QVBoxLayout(tab_cluster)
        tab_cluster_layout.addWidget(telnet_filter_box)
        tab_cluster_layout.addWidget(telnet_box)
        tab_cluster_layout.addStretch()
        tabs.addTab(tab_cluster, "DX Cluster")

        tab_db = QWidget()
        tab_db_layout = QVBoxLayout(tab_db)
        tab_db_layout.addWidget(cty_box)
        tab_db_layout.addWidget(fcc_box)
        tab_db_layout.addWidget(spotter_box)
        tab_db_layout.addWidget(lotw_box)
        tab_db_layout.addStretch()
        tabs.addTab(tab_db, "Databases")

        tab_online = QWidget()
        tab_online_layout = QVBoxLayout(tab_online)
        tab_online_layout.addWidget(qrz_box)
        tab_online_layout.addWidget(space_weather_box)
        tab_online_layout.addStretch()
        tabs.addTab(tab_online, "Online Services")

        layout.addWidget(tabs)
        layout.addWidget(buttons)

    # -- helpers ---------------------------------------------------------------

    def _update_log_source_ui(self) -> None:
        adif_selected = self._rb_adif.isChecked()
        self._adif_row_widget.setVisible(adif_selected)
        self._rum_info.setVisible(not adif_selected)

    def _update_rig_backend_ui(self) -> None:
        commander_selected = self._rb_backend_commander.isChecked()
        self._cmd_settings_box.setEnabled(commander_selected)
        self._rigctld_settings_box.setEnabled(not commander_selected)

    def _browse_adif(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select ADIF Log File",
            self._adif_edit.text(),
            "ADIF Files (*.adif *.adi);;All Files (*)",
        )
        if path:
            self._adif_edit.setText(path)

    def _update_cty_label(self) -> None:
        import cty_cache as _cty

        age = _cty.cty_age_days()
        if age is None:
            text = "Not downloaded yet."
        else:
            days = int(age)
            text = (
                f"Age: {days} day{'s' if days != 1 else ''}  —  {_cty.cty_plist_path()}"
            )
        self._cty_status_label.setText(text)

    def _update_fcc_label(self) -> None:
        import fcc_db as _fcc

        age = _fcc.fcc_db_age_days()
        count = _fcc.fcc_db_entry_count()
        if age is None:
            text = "Not downloaded."
        else:
            days = int(age)
            text = (
                f"Age: {days} day{'s' if days != 1 else ''}  —  "
                f"{count:,} callsigns  —  {_fcc.fcc_db_path()}"
            )
        self._fcc_status_label.setText(text)

    def _update_spotter_label(self) -> None:
        from call_grids import SPOTTER_GRIDS

        self._spotter_status_label.setText(
            f"{SPOTTER_GRIDS.count('rbn'):,} RBN skimmers, "
            f"{SPOTTER_GRIDS.count('qrz'):,} from QRZ  —  {SPOTTER_GRIDS.path}"
        )

    def _request_spotter_refresh(self) -> None:
        self._spotter_refresh_btn.setEnabled(False)
        self._spotter_refresh_btn.setText("Refreshing (background)…")
        self.spotter_refresh_requested.emit()

    def _update_lotw_label(self) -> None:
        import lotw_users as _lotw

        age = _lotw.lotw_age_days()
        if age is None:
            text = "Not downloaded yet."
        else:
            days = int(age)
            text = (
                f"Age: {days} day{'s' if days != 1 else ''}  —  "
                f"{_lotw.lotw_user_count():,} callsigns loaded  —  "
                f"{_lotw.lotw_csv_path()}"
            )
        self._lotw_status_label.setText(text)

    def _request_lotw_update(self) -> None:
        self._lotw_update_btn.setEnabled(False)
        self._lotw_update_btn.setText("Updating (background)…")
        self.lotw_update_requested.emit()

    def _test_qrz_login(self) -> None:
        # Log in with the entered username and password and show the account
        # type or the error.
        from PyQt6.QtCore import Qt

        from qrz_lookup import QrzClient, QrzError

        if not self.qrz_username or not self.qrz_password:
            self._qrz_status_label.setText("Enter a username and password.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            text = QrzClient(self.qrz_username, self.qrz_password).login()
        except (QrzError, OSError) as exc:
            text = f"Login failed: {exc}"
        finally:
            QApplication.restoreOverrideCursor()
        self._qrz_status_label.setText(text)

    def _request_fcc_update(self) -> None:
        self._fcc_update_btn.setEnabled(False)
        self._fcc_update_btn.setText("Updating (background)…")
        self.fcc_update_requested.emit()

    def _refresh_cty(self) -> None:
        from PyQt6.QtCore import Qt
        import cty_cache as _cty

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            _cty.download_cty()
            self._cty_refreshed = True
        except Exception as exc:
            QMessageBox.warning(self, "CTY Refresh", f"Download failed:\n{exc}")
        finally:
            QApplication.restoreOverrideCursor()
        self._update_cty_label()

    # -- result properties -----------------------------------------------------

    @property
    def my_call(self) -> str:
        """Operator's callsign entered in the dialog (stripped, upper-case)."""
        return self._call_edit.text().strip().upper()

    @property
    def my_grid(self) -> str:
        """Operator's Maidenhead grid square entered in the dialog (stripped, upper-case)."""
        return self._grid_edit.text().strip().upper()

    @property
    def log_source(self) -> str:
        """Selected log source: ``'rumlogng'`` or ``'adif'``."""
        return "rumlogng" if self._rb_rum.isChecked() else "adif"

    @property
    def adif_path(self) -> str:
        """Filesystem path to the ADIF log file (stripped)."""
        return self._adif_edit.text().strip()

    @property
    def udp_address(self) -> str:
        """UDP server address entered in the dialog (stripped)."""
        return self._addr_edit.text().strip()

    @property
    def udp_port(self) -> int:
        """UDP port number selected in the dialog."""
        return self._port_spin.value()

    @property
    def rx_grid_prefixes(self) -> list[str]:
        """List of two-character Maidenhead grid prefixes from the dialog (upper-cased)."""
        raw = self._rx_grid_edit.text().strip().upper()
        if not raw:
            return []
        return [t for t in raw.split() if t]

    @property
    def wsjt_reshow_secs(self) -> int:
        """Minimum seconds between successive WSJT-X table entries for the same call."""
        return self._reshow_spin.value()

    @property
    def wsjt_no_spot_mins(self) -> int:
        """Minutes without a Decode packet before the WSJT-X status indicator turns yellow."""
        return self._no_spot_spin.value()

    @property
    def wsjt_show_decodes(self) -> bool:
        """Whether WSJT-X decodes should be shown in the table and terminal."""
        return self._wsjt_show_cb.isChecked()

    @property
    def wspr_show_decodes(self) -> bool:
        """Whether WSPR spots should be shown in the table and map."""
        return self._wspr_show_cb.isChecked()

    @property
    def wspr_show_heard(self) -> bool:
        """Whether stations that heard this callsign's WSPR transmissions are shown."""
        return self._wspr_heard_cb.isChecked()

    @property
    def rig_control_enabled(self) -> bool:
        """Whether rig control (double-click QSY) is enabled."""
        return self._cmd_enabled.isChecked()

    @property
    def rig_track_band(self) -> bool:
        """Whether the Band filter should follow the active backend's reported VFO frequency."""
        return self._cmd_track_band.isChecked()

    @property
    def rig_backend(self) -> str:
        """Selected rig-control backend: ``'commander'`` or ``'rigctld'``."""
        return "rigctld" if self._rb_backend_rigctld.isChecked() else "commander"

    @property
    def commander_port(self) -> int:
        """TCP port Commander listens on."""
        return self._cmd_port_spin.value()

    @property
    def commander_timeout(self) -> float:
        """Per-query TCP receive timeout in seconds."""
        return self._cmd_timeout_spin.value()

    @property
    def commander_verify_delay(self) -> float:
        """Seconds to wait after a set command before reading back rig state."""
        return self._cmd_delay_spin.value()

    @property
    def rigctld_port(self) -> int:
        """TCP port rigctld listens on."""
        return self._rigctld_port_spin.value()

    @property
    def rigctld_timeout(self) -> float:
        """Per-query TCP receive timeout in seconds."""
        return self._rigctld_timeout_spin.value()

    @property
    def rigctld_verify_delay(self) -> float:
        """Seconds to wait after a set command before reading back rig state."""
        return self._rigctld_delay_spin.value()

    @property
    def telnet1_enabled(self) -> bool:
        """Whether DX Cluster 1 is enabled."""
        return self._t1_enabled.isChecked()

    @property
    def telnet1_host(self) -> str:
        """Hostname or IP address for DX Cluster 1."""
        return self._t1_host.text().strip()

    @property
    def telnet1_port(self) -> int:
        """TCP port for DX Cluster 1."""
        return self._t1_port.value()

    @property
    def telnet1_callsign(self) -> str:
        """Login callsign for DX Cluster 1 (stripped, upper-case)."""
        return self._t1_call.text().strip().upper()

    @property
    def telnet1_command(self) -> str:
        """Optional command sent to DX Cluster 1 after login (stripped)."""
        return self._t1_cmd.text().strip()

    @property
    def telnet2_enabled(self) -> bool:
        """Whether DX Cluster 2 is enabled."""
        return self._t2_enabled.isChecked()

    @property
    def telnet2_host(self) -> str:
        """Hostname or IP address for DX Cluster 2."""
        return self._t2_host.text().strip()

    @property
    def telnet2_port(self) -> int:
        """TCP port for DX Cluster 2."""
        return self._t2_port.value()

    @property
    def telnet2_callsign(self) -> str:
        """Login callsign for DX Cluster 2 (stripped, upper-case)."""
        return self._t2_call.text().strip().upper()

    @property
    def telnet2_command(self) -> str:
        """Optional command sent to DX Cluster 2 after login (stripped)."""
        return self._t2_cmd.text().strip()

    @property
    def telnet3_enabled(self) -> bool:
        """Whether DX Cluster 3 is enabled."""
        return self._t3_enabled.isChecked()

    @property
    def telnet3_host(self) -> str:
        """Hostname or IP address for DX Cluster 3."""
        return self._t3_host.text().strip()

    @property
    def telnet3_port(self) -> int:
        """TCP port for DX Cluster 3."""
        return self._t3_port.value()

    @property
    def telnet3_callsign(self) -> str:
        """Login callsign for DX Cluster 3 (stripped, upper-case)."""
        return self._t3_call.text().strip().upper()

    @property
    def telnet3_command(self) -> str:
        """Optional command sent to DX Cluster 3 after login (stripped)."""
        return self._t3_cmd.text().strip()

    @property
    def telnet4_enabled(self) -> bool:
        """Whether DX Cluster 4 is enabled."""
        return self._t4_enabled.isChecked()

    @property
    def telnet4_host(self) -> str:
        """Hostname or IP address for DX Cluster 4."""
        return self._t4_host.text().strip()

    @property
    def telnet4_port(self) -> int:
        """TCP port for DX Cluster 4."""
        return self._t4_port.value()

    @property
    def telnet4_callsign(self) -> str:
        """Login callsign for DX Cluster 4 (stripped, upper-case)."""
        return self._t4_call.text().strip().upper()

    @property
    def telnet4_command(self) -> str:
        """Optional command sent to DX Cluster 4 after login (stripped)."""
        return self._t4_cmd.text().strip()

    @property
    def telnet_us_ca_spotters_only(self) -> bool:
        """Whether to discard DX Cluster spots from non-US/Canada spotters."""
        return self._telnet_us_ca_only.isChecked()

    @property
    def pskr_enabled(self) -> bool:
        """Whether the PSK Reporter MQTT connection is enabled."""
        return self._pskr_enabled.isChecked()

    @property
    def pskr_host(self) -> str:
        """PSK Reporter MQTT broker hostname (stripped)."""
        return self._pskr_host.text().strip()

    @property
    def pskr_port(self) -> int:
        """PSK Reporter MQTT broker port."""
        return self._pskr_port.value()

    @property
    def pskr_service_name(self) -> str:
        """Free-text reference label for the PSK Reporter connection (stripped)."""
        return self._pskr_service_name.text().strip()

    @property
    def pskr_reshow_secs(self) -> int:
        """Minimum seconds between successive table entries for the same PSK Reporter call."""
        return self._pskr_reshow_spin.value()

    @property
    def pskr_no_spot_mins(self) -> int:
        """Minutes with no broker messages before the PSK Reporter indicator warns."""
        return self._pskr_no_spot_spin.value()

    @property
    def snr_plot_background(self) -> str:
        """Background color chosen for the SNR history plot, as ``'#rrggbb'``."""
        return self._snr_background_button.color().name()

    @property
    def hide_time_column(self) -> bool:
        """Whether the spot table's Time column should be hidden."""
        return self._hide_time_cb.isChecked()

    @property
    def qrz_username(self) -> str:
        """QRZ.com username entered in the dialog (stripped)."""
        return self._qrz_user_edit.text().strip()

    @property
    def qrz_password(self) -> str:
        """QRZ.com password entered in the dialog."""
        return self._qrz_password_edit.text()

    @property
    def qrz_browser(self) -> str:
        """Browser key chosen for the "Open on QRZ.com" button."""
        return self._qrz_browser_combo.currentData()

    @property
    def space_weather_api_key(self) -> str:
        """NASA DONKI API key entered in the dialog; ``'DEMO-KEY'`` if blank."""
        return self._space_weather_key_edit.text().strip() or "DEMO-KEY"

    @property
    def lotw_cutoff_days(self) -> int:
        """Maximum age in days of a LoTW upload; ``0`` for no cutoff."""
        return self._lotw_cutoff_spin.value()

    @property
    def cty_refreshed(self) -> bool:
        """True if the user clicked Refresh CTY during this dialog session."""
        return self._cty_refreshed
