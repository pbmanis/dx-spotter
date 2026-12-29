"""Main controller for DX Spotter.

This module wires together the MQTT connection to PSK Reporter, the optional
WSJT-X UDP listener, two telnet cluster connections, the Qt GUI (:class:`~main_window.MainWindow`), and the
ADIF / RumLogNG contact log.  Application entry point is :func:`main`.
"""

import argparse
import atexit
import html
import math
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import ClassVar

import spacewx
from colorama import Fore, Style
from pyhamtools import Callinfo, LookupLib
from pyhamtools.locator import calculate_distance as qth_distance
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

import connection_log
import cty_cache
import error_log
import fcc_db
import lotw_users
from adif_log import ADIFLog, read_qso_records
from appconfig import AppConfig, config_path, load_config, save_config
from call_grids import SPOTTER_GRIDS
from callsign_corrections import correct_entity, split_state, w1aw_station
from commander_client import CommanderClient
from commander_client import is_available as commander_available
from grayline_view import GraylineView, MapFilesPlaceholder, offer_map_download
from main_window import MainWindow, make_app_icon
from mqtt_listener import MqttListener
from power_events import PowerEventMonitor
from qrz_lookup import load_qrz_password, save_qrz_password
from rigctld_client import RigctldClient
from rigctld_client import is_available as rigctld_available
from settings_dialog import SettingsDialog
from spot_store import load_spot_data, save_spot_data
from spot_window import DataFilter, snr_value
from spotter_locations import SpotterLocator
from telnet_cluster import TelnetCluster
from version import __version__
from wsjtx_listener import WsjtxListener, freq_to_band
from wspr_live import WsprLivePoller

# Ham band frequency boundaries in kHz; used to map the rig-control VFO to band string.
_BAND_RANGES: list[tuple[float, float, str]] = [
    (1800.0, 2000.0, "160m"),
    (3500.0, 4000.0, "80m"),
    (5330.0, 5410.0, "60m"),
    (7000.0, 7300.0, "40m"),
    (10100.0, 10150.0, "30m"),
    (14000.0, 14350.0, "20m"),
    (18068.0, 18168.0, "17m"),
    (21000.0, 21450.0, "15m"),
    (24890.0, 24990.0, "12m"),
    (28000.0, 29700.0, "10m"),
    (50000.0, 54000.0, "6m"),
    (144000.0, 148000.0, "2m"),
    (222000.0, 225000.0, "1.25m"),
    (420000.0, 450000.0, "70cm"),
    (902000.0, 928000.0, "33cm"),
    (1240000.0, 1300000.0, "23cm"),
]

# Network Status Symbols
CONNECTED = "\U0001f310"  # 🌐
CONNECTING = "\U0001f4e1"  # 📡
DISCONNECTED = "\U0001f6ab"  # 🚫


class DXSpotter:
    """Top-level application controller for DX Spotter.

    Owns the MQTT client (PSK Reporter), an optional :class:`~wsjtx_listener.WsjtxListener`
    (WSJT-X UDP), up to four telnet cluster connections, the :class:`~main_window.MainWindow` Qt window, and the loaded
    :class:`~adif_log.ADIFLog`.  Coordinates data flow between all components:

    * Incoming PSK Reporter MQTT messages are decoded in :meth:`_on_psk_spot` and
      forwarded to the spot table via :attr:`~main_window.MainWindow.new_spot`.
    * Incoming WSJT-X decodes arrive on a background thread via
      :meth:`_on_wsjt_spot` and are forwarded to the same signal.
    * Settings changes from the GUI are applied live in :meth:`_apply_settings`.
    * Double-clicks on the spot table trigger :meth:`_on_spot_activated`; depending
      on the mode, these are sent to:

      - FT8/FT4/FT2: sends a Reply / Configure message back to WSJT-X.
      - CW, SSB: sends a command to the active rig-control backend
        (DX Lab Commander or rigctld — see :attr:`~appconfig.AppConfig.rig_backend`)
        to set the radio frequency and mode.

    Attributes
    ----------
    freqs : dict[str, dict[str, int]]
        Standard digital-mode dial frequencies (Hz) keyed by band then mode.
        Used to compute the audio frequency offset (DF) shown in the ``dHz``
        column and passed to :meth:`_qsy_rigctld`.
    args : argparse.Namespace or None
        Parsed command-line arguments merged with config-file values.
    cinfo : Callinfo or None
        pyhamtools callsign lookup object (country file backend).
    topic : str or None
        Active PSK Reporter MQTT subscription topic string.
    my_grid : str
        Operator's Maidenhead grid square (e.g. ``'FM05kw'``).
    window : MainWindow or None
        The main Qt window; ``None`` until :meth:`run` creates it.
    adif_log : ADIFLog or None
        Loaded contact log; ``None`` when no log file is configured.
    wsjt_listener : WsjtxListener or None
        Active WSJT-X UDP listener; ``None`` when WSJT-X is disabled.
    """

    freqs = {
        "2m": {"FT2": 144_177_000, "FT8": 144_174_000},
        "70cm": {"FT8": 432_174_000},  # FT4/FT2 have no settled 70cm standard
        "6m": {"FT2": 50_316_000, "FT4": 50_318_000, "FT8": 50_313_000},
        "10m": {"FT2": 28_184_000, "FT4": 28_180_000, "FT8": 28_074_000},
        "15m": {"FT2": 21_144_000, "FT4": 21_140_000, "FT8": 21_074_000},
        "17m": {"FT2": 18_108_000, "FT4": 18_104_000, "FT8": 18_100_000},
        "20m": {"FT2": 14_084_000, "FT4": 14_080_000, "FT8": 14_074_000},
        "30m": {"FT2": 10_144_000, "FT4": 10_140_000, "FT8": 10_136_000},
        "40m": {"FT2": 7_062_000, "FT4": 7_047_500, "FT8": 7_074_000},
        "80m": {"FT2": 3_578_000, "FT4": 3_575_000, "FT8": 3_573_000},
    }

    def __init__(self) -> None:
        """Initialize instance variables; call :meth:`run` to start the application."""
        self.args: argparse.Namespace | None = None
        self.cinfo: Callinfo | None = None
        # Reports received, by band and source ('psk', 'wsjt', 'telnet1', ...),
        # for the Reports panel; filtered and repeated reports included, and
        # unchanged when spots expire.  The total numbers the spots.
        self._report_counts: dict[str, dict[str, int]] = {}
        self._report_total: int = 0
        self.topic: str | None = None
        self.my_grid: str = "FM05kw"
        self.window: MainWindow | None = None
        self._grayline_view: GraylineView | None = None
        self.adif_log: ADIFLog | None = None
        self.wsjt_listener: WsjtxListener | None = None
        # Open DX cluster sessions by index (1-4); a cluster whose session the
        # node closed stays here (dropped_by_server) until reconnected or closed.
        self._telnet_clusters: dict[int, TelnetCluster] = {}
        self._telnet_drops_shown: set[int] = set()  # drop popup already shown
        self._mqtt_listener: MqttListener | None = None
        self._pskr_refusal_shown: bool = False
        # Sleep / wake: sources closed before sleep, reopened after wake
        self._power_monitor: PowerEventMonitor | None = None
        self._wake_timer: QTimer | None = None
        self._telnet_resume: set[int] = set()
        self._pskr_resume: bool = False
        self._exit_report_shown: bool = False
        self._fatal_error: bool = False  # an unhandled exception is exiting the app
        # Polls wspr.live for stations that heard this callsign's WSPR transmissions.
        self._wspr_live: WsprLivePoller | None = None
        # Spot ids of "who heard me" reports already shown; reports arrive from
        # both the poller and the K2K3 Controller (on two threads), so each is
        # shown once.
        self._wspr_heard_ids: set[int] = set()
        self._wspr_heard_lock = threading.Lock()
        self._psk_call_times: dict[
            str, float
        ] = {}  # call -> last-shown epoch (reshow gate)
        self._current_adif_path: str = ""
        self._criterion: str = "mixed"
        self._config: AppConfig = AppConfig()
        self._cli_call: str | None = None  # -c/--call, which overrides cfg.my_call
        self._last_wsjt_heartbeat: float = 0.0  # epoch of most recent HB from WSJT-X
        self._rig_freq_khz: float = (
            0.0  # latest RX freq from the active rig-control backend (GIL-safe)
        )
        self._rig_reachable: bool = (
            False  # True when the rig-control backend answered the last poll (GIL-safe)
        )
        self._rig_poll_stop_event: threading.Event = threading.Event()
        self._rig_poll_thread: threading.Thread | None = None
        self._rig_status_message: str = ""  # QSY diagnostics; written by worker threads
        self._fcc_build_thread: threading.Thread | None = None
        self._fcc_status_message: str = ""  # written by worker, read by timer tick
        self._lotw_load_thread: threading.Thread | None = None
        self._lotw_status_message: str = ""  # written by worker, read by timer tick
        self._lotw_loaded: bool = (
            False  # set by worker; timer tick refreshes "L" column
        )
        # Cluster spotter locations (range filter); uses self.cinfo when set
        self._spotter_locator: SpotterLocator = SpotterLocator(self._country_center)
        self._spotter_thread: threading.Thread | None = None
        self._spotter_status_message: str = ""  # written by worker, read by timer tick

    # -- radio control --------------------------------------------------------

    def _qsy_rigctld(self, band: str) -> None:
        """Set radio frequency via rigctld (localhost:port) for the given band."""
        band_freqs = self.freqs.get(band, {})
        if not band_freqs:
            print(f"rigctld: no frequency mapping for {band!r}")
            return
        mode = (getattr(self.args, "mode", None) or "FT8").upper()
        if mode in ("FC", "FCS"):
            mode = "FT8"
        elif mode == "CS":
            mode = "CW"

    def _rig_backend_settings(
        self,
    ) -> tuple[type, Callable[[str, int], bool], str, int, float, float]:
        """Return connection settings for the active rig-control backend.

        Returns
        -------
        tuple
            ``(client_cls, is_available_fn, host, port, timeout, verify_delay)``
            for whichever backend :attr:`~appconfig.AppConfig.rig_backend`
            selects.  ``client_cls`` exposes ``get_rx_freq_khz()`` and
            ``set_freq_and_mode(freq_khz, mode, verify_delay=...)``, matching
            interfaces shared by :class:`~commander_client.CommanderClient`
            and :class:`~rigctld_client.RigctldClient`.
        """
        if self._config.rig_backend == "rigctld":
            return (
                RigctldClient,
                rigctld_available,
                self._config.rigctld_host,
                self._config.rigctld_port,
                self._config.rigctld_timeout,
                self._config.rigctld_verify_delay,
            )
        return (
            CommanderClient,
            commander_available,
            self._config.commander_host,
            self._config.commander_port,
            self._config.commander_timeout,
            self._config.commander_verify_delay,
        )

    def _digital_mode_str(self) -> str:
        """Return the active backend's mode string for USB-data (FT8/FT4/FT2) QSY."""
        return "PKTUSB" if self._config.rig_backend == "rigctld" else "DATA-U"

    # -- helpers --------------------------------------------------------------

    def get_base_freq(self, band: str, mode: str) -> int:
        """Return the standard dial frequency in Hz for a band/mode combination.

        Parameters
        ----------
        band : str
            Band string (e.g. ``'20m'``).
        mode : str
            Mode string (e.g. ``'FT8'``).

        Returns
        -------
        int
            Dial frequency in Hz, or ``0`` when the combination is not in
            :attr:`freqs`.
        """
        if band not in self.freqs:
            return 0
        if mode not in self.freqs[band]:
            return 0
        return self.freqs[band][mode]

    def get_freq_offset(self, freq: int, band: str, mode: str) -> int:
        """Return the audio frequency offset (DF) relative to the standard dial frequency.

        Parameters
        ----------
        freq : int
            Absolute frequency in Hz (the ``f`` field from the PSK Reporter
            MQTT payload).
        band : str
            Band string (e.g. ``'20m'``).
        mode : str
            Mode string (e.g. ``'FT8'``).

        Returns
        -------
        int
            DF in Hz — positive means above the standard frequency.  Returns
            ``freq`` unchanged when ``band``/``mode`` are not in :attr:`freqs`
            (base frequency is 0).
        """
        return freq - self.get_base_freq(band, mode)

    def get_country_text(self, call: str) -> str:
        """Look up the country/territory name for a callsign.

        Parameters
        ----------
        call : str
            Amateur radio callsign.

        Returns
        -------
        str
            Country or territory name (e.g. ``'United States'``), or
            ``'Unknown'`` when the callsign cannot be resolved.
        """
        if self.cinfo is None:
            return "Unknown"
        call = split_state(call)[0]  # 'W1AW/4 GA' -> 'W1AW/4'
        try:
            if self.cinfo.check_if_mm(call):
                return "Maritime Mobile"
            if self.cinfo.check_if_am(call):
                return "Aeronautical Mobile"
            info = self.cinfo.get_all(call)
            return correct_entity(call, info).get("country", "Unknown")
        except Exception:
            return "Unknown"

    def get_dxcc(self, call: str) -> int:
        """Return the ADIF DXCC entity number for a callsign.

        Parameters
        ----------
        call : str
            Amateur radio callsign.

        Returns
        -------
        int
            ADIF DXCC entity number, or ``-1`` when the lookup fails.
        """
        if self.cinfo is None:
            return -1
        call = split_state(call)[0]  # 'W1AW/4 GA' -> 'W1AW/4'
        try:
            if self.cinfo.check_if_mm(call) or self.cinfo.check_if_am(call):
                return -1
            info = self.cinfo.get_all(call)
            return correct_entity(call, info)["adif"]
        except Exception:
            return -1

    def build_topic(self) -> str:
        """Build the PSK Reporter MQTT subscription topic string from current filter settings.

        The topic uses MQTT wildcards (``+`` = any single level, ``#`` = any
        subtree) so the broker delivers only spots on the configured band.
        The levels after the band (mode, sender and receiver call, locator
        and country) are all wildcards: the mode filter is applied at display
        time so it can change without a resubscribe, and the operator's own
        TX reports are recognized by their sender call in the payload.

        Returns
        -------
        str
            MQTT topic in the PSK Reporter v2 filter format:
            ``pskr/filter/v2/{band}/#``.
        """
        assert self.args is not None
        band = self.args.band if self.args.band else "+"
        return f"pskr/filter/v2/{band}/#"

    # -- settings / restart (called from Qt main thread via signals) ----------

    def _apply_settings(self, settings: dict) -> None:
        # Apply a settings dict emitted by MainWindow.settings_changed.
        # Resubscribes MQTT if the band changed.  Band, mode, range, decode
        # filter and skimmer settings are display-time filters (no clear;
        # each band keeps its spots); the WSJT-X listener is reconfigured as
        # needed.
        assert self.args is not None

        old_band = self.args.band

        self.args.band = settings["band"]
        self.args.mode = settings["mode"]
        self.args.range = settings["range"]
        self.args.wsjt_filter = settings["wsjt_filter"]
        self.args.enable_skimmer_spots = settings["enable_skimmer_spots"]
        self._push_data_filter()

        # Apply max spot age to table immediately
        if self.window is not None:
            self.window.set_max_spot_age(settings.get("max_spot_age", 30))

        # Rebuild MQTT topic and resubscribe if it changed
        new_topic = self.build_topic()
        if new_topic != self.topic and self._mqtt_listener is not None:
            self.topic = new_topic
            self._mqtt_listener.resubscribe(self.topic)

        # Each band keeps its spots: the new band's spots are shown again by
        # the band data filter (_push_data_filter).  Reset the reshow gates
        # so the new band's stations are shown promptly.
        if self.args.band != old_band:
            self._psk_call_times.clear()
            if self.wsjt_listener is not None:
                self.wsjt_listener.reset_call_times()

        # When the band changes, QSY the radio via rigctld
        if self.args.band != old_band and self.args.band is not None:
            self._qsy_rigctld(self.args.band)

        # Auto-select criterion when switching to 6m
        if (
            self.args.band == "6m"
            and self.args.band != old_band
            and self.window is not None
        ):
            df = self.window.get_display_filter()
            self.window.set_criterion("was" if df == "all" else "6m")

        # Start / stop WSJT-X listener.  Only do a full restart (socket rebind)
        # when the port changes; for filter/call changes, update in place to
        # avoid a race where the old socket still holds the port for up to 1 s.
        want_wsjt = self._config.wsjt_enabled
        new_port = self._config.wsjt_port
        new_call = self.args.call
        if want_wsjt:
            if self.wsjt_listener is None or self.wsjt_listener.port != new_port:
                if self.wsjt_listener is not None:
                    self.wsjt_listener.stop()
                self._last_wsjt_heartbeat = 0.0
                self.wsjt_listener = WsjtxListener(
                    port=new_port,
                    my_call=new_call,
                    on_spot=self._on_wsjt_spot,
                    on_call_busy=self._on_call_busy,
                    on_call_active=self._on_call_active,
                    on_heartbeat=self._on_wsjt_heartbeat,
                    on_decode=self._on_wsjt_decode,
                    mcast_addr=self._config.udp_address,
                    reshow_secs=self._config.wsjt_reshow_secs,
                    on_wspr_spot=self._on_wspr_spot,
                    on_wspr_heard=self._on_wspr_heard,
                )
                self.wsjt_listener.start()
            else:
                self.wsjt_listener.my_call = new_call.upper() if new_call else None
        else:
            if self.wsjt_listener is not None:
                self.wsjt_listener.stop()
                self.wsjt_listener = None

    def _push_data_filter(self) -> None:
        # Send the current mode / range / decode / skimmer settings to the
        # window, which hides or shows rows in place without clearing them.
        assert self.args is not None
        if self.window is None:
            return
        self.window.set_data_filter(
            DataFilter(
                band=self.args.band,
                modes=self._MODE_FILTER.get((self.args.mode or "").upper()),
                max_range_km=self.args.range,
                decode_filter=self.args.wsjt_filter or "CQ",
                show_skimmers=self.args.enable_skimmer_spots,
            )
        )
        if self._grayline_view is not None:
            self._grayline_view.set_max_range(self.args.range)

    def _restart(self) -> None:
        """Clear the table and re-subscribe to the current topic."""
        self._report_counts.clear()
        self._report_total = 0
        self._psk_call_times.clear()
        if self.wsjt_listener is not None:
            self.wsjt_listener.reset_call_times()
        if self.window is not None:
            self.window.clear_table()
        if self._grayline_view is not None:
            self._grayline_view.clear_spots()
        if self._mqtt_listener is not None and self.topic:
            self._mqtt_listener.resubscribe(self.topic)
            print(f"Restarted — subscribed to: {self.topic}")

    # -- data-source connections ------------------------------------------------

    _TELNET_INDICES: ClassVar[tuple[int, ...]] = (1, 2, 3, 4)
    # After wake, wait for the network (Wi-Fi rejoin, DHCP) before reconnecting
    _WAKE_RECONNECT_DELAY_MS: ClassVar[int] = 15_000

    def _start_telnet(self, index: int) -> None:
        # (Re)open DX cluster <index> from the config, closing any existing
        # session first; leaves it closed when disabled or incomplete.
        self._stop_telnet(index)
        self._telnet_drops_shown.discard(index)
        cfg = self._config
        prefix = f"telnet{index}_"
        host: str = getattr(cfg, prefix + "host")
        callsign: str = getattr(cfg, prefix + "callsign")
        if not (getattr(cfg, prefix + "enabled") and host and callsign):
            return
        cluster = TelnetCluster(
            host,
            getattr(cfg, prefix + "port"),
            callsign,
            on_spot=lambda raw, i=index: self._on_telnet_spot(raw, i),
            index=index,
            command=getattr(cfg, prefix + "command"),
        )
        self._telnet_clusters[index] = cluster
        cluster.start()

    def _stop_telnet(self, index: int) -> str:
        # Log out of DX cluster <index> and forget it.  Returns a line for the
        # exit report, or "" if it was not open.
        cluster = self._telnet_clusters.pop(index, None)
        if cluster is None:
            return ""
        if cluster.dropped_by_server:
            state = "already closed by the node"
        elif cluster.connected:
            state = "logged out (bye) and closed"
        else:
            state = "connection attempts stopped"
        cluster.stop()
        address = f"{cluster.host}:{cluster.port}"
        return f"T{index}  {address} as {cluster.login_callsign}: {state}"

    def _start_pskr(self) -> None:
        # (Re)open the PSK Reporter MQTT connection, or leave it closed when
        # PSKR is disabled.
        self._stop_pskr()
        self._pskr_refusal_shown = False
        if not self._config.pskr_enabled:
            return
        assert self.topic is not None
        self._mqtt_listener = MqttListener(
            host=self._config.pskr_host,
            port=self._config.pskr_port,
            topic=self.topic,
            on_spot=self._on_psk_spot,
        )
        self._mqtt_listener.start()

    def _stop_pskr(self) -> str:
        # Disconnect from PSK Reporter.  Returns a line for the exit report,
        # or "" if it was not open.
        listener = self._mqtt_listener
        if listener is None:
            return ""
        self._mqtt_listener = None
        if listener.refused_reason:
            state = "connection was refused by the broker"
        elif listener.connected:
            state = "disconnected"
        else:
            state = "connection attempts stopped"
        listener.stop()
        return f"PSKR  {listener.host}:{listener.port}: {state}"

    def _close_sources(self) -> list[str]:
        """Close every network data source: clusters, PSKR, wspr.live, WSJT-X.

        Called on every kind of exit (``aboutToQuit``, the unhandled-exception
        hook, and ``atexit``); safe to call more than once.

        Returns
        -------
        list of str
            One line per source that was open, for the exit report.  Empty if
            everything was already closed.
        """
        if self._wake_timer is not None:
            self._wake_timer.stop()
        if self._power_monitor is not None:
            self._power_monitor.stop()
        self._rig_poll_stop_event.set()
        lines: list[str] = [
            self._stop_telnet(index) for index in sorted(self._telnet_clusters)
        ]
        lines.append(self._stop_pskr())
        if self._wspr_live is not None:
            self._wspr_live.stop()
            self._wspr_live = None
            lines.append("WSPR  wspr.live poller: stopped")
        if self.wsjt_listener is not None:
            port = self.wsjt_listener.port
            self.wsjt_listener.stop()
            self.wsjt_listener = None
            lines.append(f"WSJT-X  UDP port {port}: closed")
        lines = [line for line in lines if line]
        for line in lines:
            print(f"Closed: {line}")
        return lines

    def _show_exit_report(self, lines: list[str], error: str = "") -> None:
        # Modal list of the connections closed at exit; waits for OK.  Shown
        # once, without a parent because the main window may already be gone.
        if self._exit_report_shown or QApplication.instance() is None:
            return
        self._exit_report_shown = True
        closed = "\n".join(f"•  {line}" for line in lines)
        box = QMessageBox()
        if error:
            box.setIcon(QMessageBox.Icon.Critical)
            box.setWindowTitle("DX Spotter stopped on an error")
            box.setText("DX Spotter stopped because of an unexpected error.")
            box.setDetailedText(error)
        else:
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("DX Spotter is closing")
            box.setText("DX Spotter is closing.")
        box.setInformativeText(
            f"Connections closed:\n{closed}" if lines else "No connections were open."
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def _on_unhandled_exception(self, exc_type, exc_value, exc_tb) -> None:
        # sys.excepthook.  Without it PyQt6 aborts on an exception raised in a
        # slot, which skips aboutToQuit and leaves the sessions to time out on
        # the nodes.  Print the traceback, close every connection, show the
        # report, then exit (aboutToQuit then saves the config).  A second
        # exception while shutting down is only printed.
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        print(text, file=sys.stderr)
        if self._fatal_error:
            return
        self._fatal_error = True
        self._show_exit_report(self._close_sources(), error=text)
        QApplication.exit(1)

    def _on_will_sleep(self) -> None:
        # Before system sleep: log out of the clusters and disconnect from
        # PSKR, so the nodes see a clean logout rather than a session that
        # times out.  Sources halted by the server (dropped / refused) stay
        # closed after wake.  The space-weather checks are paused, so they do
        # not run before the network is back; wspr.live (a poll) and WSJT-X
        # (local UDP) are left as they are.
        if self._wake_timer is not None:
            self._wake_timer.stop()
        if self.window is not None:
            self.window.set_space_weather_paused(True)
        for index, cluster in list(self._telnet_clusters.items()):
            if not cluster.dropped_by_server:
                self._telnet_resume.add(index)
                self._stop_telnet(index)
        listener = self._mqtt_listener
        if listener is not None and not listener.refused_reason:
            self._pskr_resume = True
            self._stop_pskr()
        print("System sleep: cluster and PSKR connections closed")

    def _on_did_wake(self) -> None:
        # After wake: reopen the sources closed for sleep once the network is up.
        if self._wake_timer is None:
            return
        print(f"System wake: reconnecting in {self._WAKE_RECONNECT_DELAY_MS // 1000} s")
        self._wake_timer.start(self._WAKE_RECONNECT_DELAY_MS)

    def _resume_after_wake(self) -> None:
        # Reopen the cluster and PSKR connections closed by _on_will_sleep,
        # and resume the space-weather checks.
        if self.window is not None:
            self.window.set_space_weather_paused(False)
        for index in sorted(self._telnet_resume):
            self._start_telnet(index)
        self._telnet_resume.clear()
        if self._pskr_resume:
            self._start_pskr()
            self._pskr_resume = False

    def _show_telnet_drop(self, index: int) -> None:
        # Tell the user that DX cluster <index> closed the session and offer
        # to reconnect; DX Spotter does not retry such a session on its own.
        cluster = self._telnet_clusters.get(index)
        if self.window is None or cluster is None or not cluster.dropped_by_server:
            return
        box = QMessageBox(self.window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(f"T{index}: DX cluster closed the session")
        box.setText(
            f"<b>{html.escape(cluster.host)}:{cluster.port}</b> closed the "
            f"session for <b>{html.escape(cluster.login_callsign)}</b>."
        )
        box.setInformativeText(
            "This usually means the same login is already in use, for example "
            "by DX Spotter running on another computer. The node may also "
            "have rejected the login, or be restarting.\n\n"
            "Close the other session, or change the login callsign (e.g. a "
            "different -SSID) in Settings. DX Spotter will not reconnect to "
            "this cluster until you choose Reconnect."
        )
        recent = "\n".join(line for _, line in cluster.recent_lines())
        if recent:
            box.setDetailedText(f"Last lines from the node:\n{recent}")
        reconnect_btn = box.addButton("Reconnect", QMessageBox.ButtonRole.AcceptRole)
        settings_btn = box.addButton(
            "Open Settings…", QMessageBox.ButtonRole.ActionRole
        )
        box.addButton("Leave Disconnected", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is reconnect_btn:
            self._start_telnet(index)
        elif box.clickedButton() is settings_btn:
            self._open_settings()

    def _show_pskr_refused(self) -> None:
        # Tell the user that the PSK Reporter broker refused the connection
        # and offer to try again; it is not retried automatically.
        listener = self._mqtt_listener
        if self.window is None or listener is None or not listener.refused_reason:
            return
        box = QMessageBox(self.window)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("PSK Reporter refused the connection")
        box.setText(
            f"<b>{html.escape(listener.host)}:{listener.port}</b> refused the "
            f"connection: {html.escape(listener.refused_reason)}."
        )
        box.setInformativeText(
            "DX Spotter will not reconnect to PSK Reporter until you choose "
            "Reconnect (or change the PSKR settings)."
        )
        reconnect_btn = box.addButton("Reconnect", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Leave Disconnected", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is reconnect_btn:
            self._start_pskr()

    # -- PSK Reporter spot callback -------------------------------------------

    def _on_psk_spot(self, payload: dict) -> None:
        """Process one raw PSK Reporter JSON payload from :class:`~mqtt_listener.MqttListener`.

        Applies mode / range / geographic grid filters, performs callsign and
        DXCC lookups, and emits an enriched spot dict to the Qt spot table via
        :attr:`~main_window.MainWindow.new_spot`.

        PSK Reporter payload fields used:

        * ``t``  — Unix timestamp of the spot.
        * ``f``  — absolute frequency in Hz.
        * ``b``  — band string (e.g. ``'20m'``).
        * ``md`` — mode (e.g. ``'FT8'``).
        * ``rp`` — reported SNR in dB.
        * ``sc`` — sender callsign (DX station being heard).
        * ``sl`` — sender locator (DX station's grid square).
        * ``rc`` — reporter callsign (receiving station).
        * ``rl`` — reporter locator (receiving station's grid square).

        Parameters
        ----------
        payload : dict
            Parsed JSON dict from :class:`~mqtt_listener.MqttListener`.
            Invoked from the Paho network thread; emits via a queued Qt signal.
        """
        assert self.args is not None
        total: int = self._count_report(payload["b"], "psk")
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(payload["t"]))
        scall = payload["sc"].replace(".", "/")

        if payload["md"] == "CW":
            colorline = Fore.GREEN
        elif payload["md"] in ["FT4", "FT8", "FT2"]:
            colorline = Fore.CYAN
        elif payload["md"] == "RTTY":
            colorline = Fore.BLUE
        elif payload["md"] == "SSB":
            colorline = Fore.MAGENTA
        else:
            colorline = Fore.YELLOW

        if (
            self.args.call is not None
            and scall == self.args.call.replace(".", "/").upper()
        ):
            call = payload["rc"].replace(".", "/")
            loc = payload["rl"]
            direction = "TX"
            color = colorline + "| TX"
        else:
            call = scall
            loc = payload["sl"]
            direction = "RX"
            color = colorline + "| RX"
        call = w1aw_station(call)  # 'W1AW/4GA' -> 'W1AW/4 GA'

        country = self.get_country_text(call)

        freq_offset = self.get_freq_offset(payload["f"], payload["b"], payload["md"])
        try:
            distance = int(qth_distance(payload["sl"], payload["rl"]))
            range_km = int(qth_distance(self.my_grid, payload["rl"]))
        except Exception:
            return

        if payload["rp"] is None:
            payload["rp"] = "N/A"

        rx_grids = self._config.rx_grid_prefixes
        if rx_grids and not any(payload["rl"].startswith(g) for g in rx_grids):
            return

        # Every report that passes the filters goes to the SNR history, even
        # when the reshow gate below keeps it out of the table.  RX only: a TX
        # report is how the reporter hears this station, not the reverse.
        if direction == "RX" and isinstance(payload["rp"], (int, float)):
            self._emit_snr_report(
                call,
                payload["b"],
                int(payload["rp"]),
                payload["t"],
                "psk",
                payload["md"],
            )

        now = time.time()
        if now - self._psk_call_times.get(call, 0.0) < self._config.pskr_reshow_secs:
            return  # suppress table update; call was shown too recently
        self._psk_call_times[call] = now

        dxcc = self.get_dxcc(call)

        if self.args.terminal:
            print(
                f"{total:06d} | {color} | {timestamp:19} | {call:10} | {loc:10} | {payload['rp']:3} dB | "
                f"{country:20} | {freq_offset:4} Hz | {distance:5} km | {payload['md']:5} | {payload['b']:4} | "
                f" {payload['rc']:10} | {payload['rl']:10} | {range_km:5}"
                f"{Style.RESET_ALL}"
            )

        if self.window is not None:
            self.window.new_spot.emit(
                {
                    "counter": total,
                    "direction": direction,
                    "timestamp": timestamp,
                    "call": call,
                    "loc": loc,
                    "rp": payload["rp"],
                    "country": country,
                    "freq_offset": freq_offset,
                    "distance": distance,
                    "md": payload["md"],
                    "b": payload["b"],
                    "rc": payload["rc"],
                    "rl": payload["rl"],
                    "range": range_km,
                    "unix_time": payload["t"],
                    "dxcc": dxcc,
                    "source": "psk",
                    "abs_freq_hz": payload["f"],
                }
            )

    # -- WSJT-X callback ------------------------------------------------------

    def _on_wsjt_spot(
        self,
        dx_call: str,
        dx_grid: str,
        snr: int,
        df: int,
        mode: str,
        band: str,
        unix_time: float,
        msg: str = "",
        delta_t: float = 0.0,
        abs_freq_hz: int = 0,
        kind: str = "cq",
    ) -> None:
        # Called from the WsjtxListener background thread when a new decode
        # passes the RESHOW_SECS gate. No range filter is applied: we decoded
        # the signal directly so the station is reachable by definition.
        # Emits the spot dict to MainWindow.new_spot (thread-safe Qt signal).
        assert self.args is not None
        if not self._config.wsjt_show_decodes:
            return

        country = self.get_country_text(dx_call)

        dist_km = 0
        if dx_grid:
            try:
                dist_km = int(qth_distance(self.my_grid, dx_grid))
            except Exception:
                dist_km = 0
        # No range filter for WSJT-X spots: we decoded the signal directly,
        # so the station is reachable by definition regardless of km distance.

        dxcc = self.get_dxcc(dx_call)
        total: int = self._report_total  # this decode was counted in _on_wsjt_decode
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(unix_time))

        if self.args.terminal:
            print(
                f"{total:06d} | WSJT | {timestamp} | {dx_call:10} | "
                f"{dx_grid:6} | {snr:+3d} dB | {country:20} | {df:4} Hz | "
                f"{dist_km:5} km | {mode:5} | {band:4}"
            )

        if self.window is not None:
            self.window.new_spot.emit(
                {
                    "counter": total,
                    "direction": "RX",
                    "timestamp": timestamp,
                    "call": dx_call,
                    "loc": dx_grid,
                    "rp": f"{snr:+d}",
                    "country": country,
                    "freq_offset": df,
                    "distance": dist_km,
                    "md": mode,
                    "b": band,
                    "rc": self.args.call or "WSJT-X",
                    "rl": self.my_grid,
                    "range": 0,
                    "unix_time": unix_time,
                    "dxcc": dxcc,
                    "source": "wsjt",
                    "msg": msg,
                    "delta_t": delta_t,
                    "wsjt_kind": kind,  # 'cq' / 'me' / 'other' — decode filter
                    "abs_freq_hz": abs_freq_hz,  # absolute Hz — used by BandMap
                }
            )

    def _on_wspr_spot(
        self,
        dx_call: str,
        dx_grid: str,
        snr: int,
        band: str,
        unix_time: float,
        delta_t: float,
        freq_hz: int,
        dbm: int,
    ) -> None:
        # Called from the WsjtxListener background thread for a WSPR spot
        # (WSPRDecode, type 10) that passes the reshow gate. As with WSJT-X
        # decodes, no range filter applies: this station received the signal.
        assert self.args is not None
        if not self._config.wspr_show_decodes:
            return
        total = self._count_report(band, "wspr")
        self._emit_snr_report(dx_call, band, snr, unix_time, "wspr", "WSPR")
        dist_km = 0
        if dx_grid:
            try:
                dist_km = int(qth_distance(self.my_grid, dx_grid))
            except Exception:
                dist_km = 0
        country = self.get_country_text(dx_call)
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(unix_time))
        if self.args.terminal:
            print(
                f"{total:06d} | WSPR | {timestamp} | {dx_call:10} | "
                f"{dx_grid:6} | {snr:+3d} dB | {country:20} | {dbm:2d} dBm | "
                f"{dist_km:5} km | {band:4}"
            )
        if self.window is not None:
            self.window.new_spot.emit(
                {
                    "counter": total,
                    "direction": "RX",
                    "timestamp": timestamp,
                    "call": dx_call,
                    "loc": dx_grid,
                    "rp": f"{snr:+d}",
                    "country": country,
                    "freq_offset": 0,
                    "distance": dist_km,
                    "md": "WSPR",
                    "b": band,
                    "rc": self.args.call or "WSPR",
                    "rl": self.my_grid,
                    "range": 0,
                    "unix_time": unix_time,
                    "dxcc": self.get_dxcc(dx_call),
                    "source": "wspr",
                    "msg": f"{dx_call} {dx_grid} {dbm}".strip(),
                    "delta_t": delta_t,
                    "abs_freq_hz": freq_hz,  # absolute Hz, used by BandMap
                }
            )

    def _restart_wspr_live(self) -> None:
        # (Re)start the wspr.live poller for the current callsign, or leave it
        # stopped when "who heard me" is off or no callsign was given (-c).
        if self._wspr_live is not None:
            self._wspr_live.stop()
            self._wspr_live = None
        assert self.args is not None
        if self._config.wspr_show_heard and self.args.call:
            self._wspr_live = WsprLivePoller(
                callsign=self.args.call.replace(".", "/"),
                on_report=self._on_wspr_heard,
            )
            self._wspr_live.start()

    def _on_wspr_heard(self, report: dict) -> None:
        # Called from the wspr.live poller thread or the WSJT-X listener thread
        # (reports forwarded by the K2K3 Controller) for each report of this
        # station's WSPR transmission.  Like a PSK Reporter TX report, the row
        # shows the receiving station at its grid (direction "TX").  The range
        # is 0 so the local-range filter does not hide distant receivers.
        assert self.args is not None
        if not self._config.wspr_show_heard:
            return
        with self._wspr_heard_lock:
            if report["id"] in self._wspr_heard_ids:
                return
            if len(self._wspr_heard_ids) > 20000:
                self._wspr_heard_ids.clear()
            self._wspr_heard_ids.add(report["id"])
        call = report["rx_call"]
        loc = report["rx_grid"]
        band = report["band"]
        total = self._count_report(band, "wsprlive")
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(report["unix_time"]))
        country = self.get_country_text(call)
        if self.args.terminal:
            print(
                f"{total:06d} | HEARD | {timestamp} | {call:10} | {loc:6} | "
                f"{report['snr']:+3d} dB | {country:20} | {report['distance_km']:5} km | "
                f"{band:4}"
            )
        if self.window is not None:
            self.window.new_spot.emit(
                {
                    "counter": total,
                    "direction": "TX",
                    "timestamp": timestamp,
                    "call": call,
                    "loc": loc,
                    "rp": f"{report['snr']:+d}",
                    "country": country,
                    "freq_offset": 0,
                    "distance": report["distance_km"],
                    "md": "WSPR",
                    "b": band,
                    "rc": call,
                    "rl": loc,
                    "range": 0,
                    "unix_time": report["unix_time"],
                    "dxcc": self.get_dxcc(call),
                    "source": "wsprlive",
                    "msg": f"heard {self.args.call or 'me'} at {report['dbm']} dBm",
                    "abs_freq_hz": report["freq_hz"],  # absolute Hz, used by BandMap
                }
            )

    # Mode filter name → set of displayed modes (see DataFilter.modes)
    _MODE_FILTER: dict[str, frozenset[str]] = {
        "FT8": frozenset({"FT8"}),
        "FT4": frozenset({"FT4"}),
        "FT2": frozenset({"FT2"}),
        "CW": frozenset({"CW"}),
        "SSB": frozenset({"SSB"}),
        "FT": frozenset({"FT4", "FT8", "FT2"}),
        "FC": frozenset({"CW", "FT4", "FT8", "FT2"}),
        "FCS": frozenset({"CW", "FT4", "FT8", "FT2", "SSB"}),
        "CS": frozenset({"CW", "SSB"}),
        "RTTY": frozenset({"RTTY"}),
    }

    def _on_telnet_spot(self, raw: dict, index: int) -> None:
        # Massage a raw TelnetCluster spot dict and forward it to the spot table.
        # Called from a TelnetCluster background thread — only uses Qt signals
        # (thread-safe) for all GUI interactions.
        assert self.args is not None
        # 'W1AW/4 GA' arrives as the call 'W1AW/4' and a comment 'GA ...'
        call = w1aw_station(raw["call"], raw.get("comment", ""))
        freq_hz = raw["abs_freq_hz"]
        mode = raw.get("md", "")

        band = freq_to_band(freq_hz)
        if not band:
            if self.args.terminal:
                print(f"telnet spot dropped: out of band ({freq_hz} Hz)")
            return  # frequency outside recognized ham bands

        # Apply band filter when a specific band is selected
        if self.args.band is not None and band != self.args.band:
            if self.args.terminal:
                print(f"telnet spot dropped: out of selected band ({band})")
            return
        # Count every report on the band, including those dropped below
        total: int = self._count_report(band, f"telnet{index}")

        # Optionally hide telnet-derived spots from outside the US or Canada
        # (Settings → DX Cluster → "Only show spots from US/Canada spotters").
        spotter = raw["rc"]
        spotter = spotter.removesuffix("-#")
        if self._config.telnet_us_ca_spotters_only and self.get_dxcc(spotter) not in (
            291,
            1,
        ):
            if self.args.terminal:
                print(f"telnet spot dropped: spotter {spotter} outside US/Canada")
            return

        # Spotter lat/lon (see spotter_locations) and its distance from the
        # operator; 0 (range filter bypassed) only when it cannot be located.
        spotter_pos = self._spotter_locator.location(spotter)
        if spotter_pos is not None:
            op_lat, op_lon = fcc_db.grid_to_latlon(self.my_grid)
            range_km = int(fcc_db.haversine_km(op_lat, op_lon, *spotter_pos))
        else:
            range_km = 0
        dxcc = self.get_dxcc(call)
        # Drop cluster spots whose callsign cannot be resolved to a DXCC entity.
        # Clusters occasionally deliver corrupted or mistyped calls (e.g. a
        # digit lost in transit, turning "KC5SCK" into the invalid "KCSCK"),
        # which are not real stations.  Only applied when the lookup library is
        # available, so a missing cty file does not drop every cluster spot.
        if self.cinfo is not None and dxcc < 0:
            if self.args.terminal:
                print(f"telnet spot dropped: unresolvable callsign {call!r}")
            return
        country = self.get_country_text(call)
        freq_offset = self.get_freq_offset(freq_hz, band, mode)
        unix_time = raw["unix_time"]
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(unix_time))

        if self.args.terminal:
            print(
                f"{total:06d} | TLN{index} | {timestamp} | {call:10} | "
                f"{raw['rp']} dB | {country:20} | "
                f"{freq_hz / 1000:.1f} kHz | {mode:5} | {band:4} | "
                f"{raw['rc']:10}"
            )

        cluster_snr = snr_value(raw["rp"])  # NaN: the spot carries no SNR
        if not math.isnan(cluster_snr):
            self._emit_snr_report(
                call, band, int(cluster_snr), unix_time, "cluster", mode
            )

        if self.window is not None:
            self.window.new_spot.emit(
                {
                    "counter": total,
                    "direction": "RX",
                    "timestamp": timestamp,
                    "call": call,
                    "loc": "",
                    "rp": raw["rp"],
                    "country": country,
                    "freq_offset": freq_offset,
                    "distance": 0,
                    "md": mode,
                    "b": band,
                    "rc": raw["rc"],
                    "rl": raw.get("rl", ""),
                    "range": range_km,
                    "unix_time": unix_time,
                    "dxcc": dxcc,
                    "source": f"telnet{index}",
                    "abs_freq_hz": freq_hz,
                    "msg": raw.get("comment", ""),
                    "delta_t": 0.0,
                }
            )

    _WSJT_DIGITAL = frozenset({"FT8", "FT4", "FT2"})

    def _on_spot_activated(self, spot_data: dict) -> None:
        # Route a double-clicked spot to the appropriate radio-control path.
        # Mode drives routing; source tag (psk / wsjt / telnet / …) does not.
        if spot_data.get("source") in ("wspr", "wsprlive"):
            return  # WSPR beacons and reports are not worked; nothing to tune or reply to
        mode = spot_data.get("md", "").upper()
        print(
            f"Double-click: call={spot_data.get('call')!r} mode={mode!r} "
            f"source={spot_data.get('source')!r} "
            f"freq_offset={spot_data.get('freq_offset')!r} "
            f"-> {'digital/WSJT-X' if mode in self._WSJT_DIGITAL else 'rig QSY'}"
        )
        if mode in self._WSJT_DIGITAL:
            self._activate_digital_spot(spot_data)
        else:
            self._activate_rig_spot(spot_data)

    def _activate_digital_spot(self, spot_data: dict) -> None:
        # Route a digital spot to WSJT-X.  For non-wsjt sources, check whether
        # the station is currently visible in WSJT-X and prompt if not.
        if self.wsjt_listener is None:
            print("Double-click: WSJT-X listener not active")
            return
        call = spot_data.get("call", "")
        if spot_data.get("source") != "wsjt":
            if self.wsjt_listener.get_latest_decode(call) is None:
                self._prompt_wsjt_not_visible(spot_data)
                return
        self._send_to_wsjt(spot_data)

    def _send_to_wsjt(self, spot_data: dict) -> None:
        # Send a spot to WSJT-X via Configure + Reply.
        # Prefers a fresh WSJT-X decode; falls back to stored spot-row values.
        if self.wsjt_listener is None:
            return
        call = spot_data.get("call", "")
        # The call as WSJT-X writes it ('W1AW/4 GA' -> 'W1AW/4GA')
        wsjt_call: str = call.replace(" ", "")
        source = spot_data.get("source", "psk")

        # Prefer the freshest WSJT-X decode — updated every 15 s regardless
        # of the 5-minute display gate, so Reply always has exact fields.
        # The cached decode is always one the DX station transmitted, so the
        # Reply below makes WSJT-X set Tx even/1st to the opposite slot.
        latest = self.wsjt_listener.get_latest_decode(call)
        low_confidence = False
        if latest:
            time_ms = latest["ms"]
            snr = latest["snr"]
            df = latest["df"]
            delta_t = latest["delta_t"]
            mode = latest["mode"]
            reply_mode = latest["raw_mode"]
            msg = latest["msg"]
            low_confidence = latest.get("low_confidence", False)
            print(
                f"Double-click: {call} ({source}) — fresh decode "
                f"ms={time_ms} df={df} dt={delta_t:.2f}s "
                f"snr={snr:+d} lc={low_confidence} msg={msg!r}"
            )
            self._report_tx_slot(call, time_ms, mode)
        else:
            unix_time = spot_data.get("unix_time", 0.0)
            time_ms = int(round((unix_time % 86400) * 1000))
            try:
                snr = int(str(spot_data.get("rp", "0")).lstrip("+"))
            except ValueError:
                snr = 0
            df = spot_data.get("freq_offset", 0)
            delta_t = spot_data.get("delta_t", 0.0)
            mode = spot_data.get("md", "FT8").upper()
            reply_mode = mode
            msg = spot_data.get("msg", "")
            if not msg:
                loc = spot_data.get("loc", "")
                msg = f"CQ {wsjt_call} {loc[:4]}".strip() if call else ""
            print(
                f"Double-click: {call} ({source}) — no cached WSJT-X decode, "
                f"using spot-row values"
            )

        loc = spot_data.get("loc", "")

        # QSY the rig to the standard FT8/FT4/FT2 dial frequency so the rig-
        # control backend does not leave the radio on the previous CW/SSB
        # frequency.
        if self._config.rig_control_enabled:
            band = spot_data.get("b", "")
            dial_hz = self.get_base_freq(band, mode)
            if dial_hz > 0:
                dial_khz = dial_hz / 1000.0
                client_cls, avail_fn, _host, _port, _timeout, _verify_delay = (
                    self._rig_backend_settings()
                )
                digital_mode = self._digital_mode_str()
                _call = call

                def _qsy_digital() -> None:
                    if not avail_fn(_host, _port):
                        self._report_rig(
                            f"Rig unreachable at {_host}:{_port} — is the bridge up?"
                        )
                        return
                    try:
                        client = client_cls(host=_host, port=_port, timeout=_timeout)
                        result = client.set_freq_and_mode(
                            dial_khz, digital_mode, verify_delay=_verify_delay
                        )
                    except (OSError, ValueError) as exc:
                        self._report_rig(f"Rig QSY error for {_call}: {exc}")
                        return
                    if result.success:
                        self._report_rig(
                            f"Rig QSY: {_call} → {dial_khz:.3f} kHz "
                            f"{digital_mode} ({mode})"
                        )
                    else:
                        self._report_rig(
                            f"Rig QSY failed for {_call}: {'; '.join(result.errors)}"
                        )

                threading.Thread(target=_qsy_digital, daemon=True).start()

        self.wsjt_listener.highlight_call(wsjt_call, bg=(255, 200, 0), fg=(0, 0, 0))
        # Configure sets DX call, Rx DF, and generates standard messages
        # without needing a band-activity match (unlike Reply).
        self.wsjt_listener.configure(
            rx_df=df,
            dx_call=wsjt_call,
            dx_grid=loc,
            generate_messages=True,
        )
        # Reply double-clicks the matching band-activity row, which also sets
        # Tx even/1st from that row's timestamp (no other UDP command can).
        self.wsjt_listener.reply_to_decode(
            time_ms=time_ms,
            snr=snr,
            df=df,
            mode=reply_mode,
            message=msg,
            delta_t=delta_t,
            low_confidence=low_confidence,
        )

    _TR_PERIOD_S: ClassVar[dict[str, float]] = {"FT8": 15.0, "FT4": 7.5}

    def _report_tx_slot(self, call: str, time_ms: int, mode: str) -> None:
        # Show which slot WSJT-X should pick after the Reply.  Mirrors
        # WSJT-X processMessage: Tx first when the decode's whole-second time
        # is not on an even-period boundary (the DX station sends 2nd/odd).
        period_s = self._TR_PERIOD_S.get(mode)
        if period_s is None:
            return
        tx_first: bool = math.fmod(time_ms // 1000, 2 * period_s) != 0
        dx_slot: str = "2nd/odd" if tx_first else "1st/even"
        our_slot: str = "1st/even" if tx_first else "2nd/odd"
        message: str = (
            f"WSJT-X: {call} transmits {dx_slot} — expect Tx even/1st "
            f"{'ON' if tx_first else 'OFF'} (we transmit {our_slot})"
        )
        print(message)
        self.window.statusBar().showMessage(message, 8000)

    def _prompt_wsjt_not_visible(self, spot_data: dict) -> None:
        # Ask the user whether to send a spot that isn't in the WSJT-X decoded list.
        call = spot_data.get("call", "")
        box = QMessageBox(self.window)
        box.setWindowTitle("Spot not visible in WSJT-X")
        box.setText(f"<b>{call}</b> is not currently visible in WSJT-X.")
        box.setInformativeText(
            "The station may not be audible on this band.  "
            "Send the spot to WSJT-X anyway?"
        )
        send_btn = box.addButton("Send to WSJT-X", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is send_btn:
            self._send_to_wsjt(spot_data)

    def _update_pskr_status(self) -> None:
        if self.window is None:
            return
        if not self._config.pskr_enabled:
            self.window.set_pskr_status("PSKR: disabled", ok=None)
            return
        listener = self._mqtt_listener
        if listener is not None and listener.refused_reason:
            self.window.set_pskr_status(f"PSKR: {DISCONNECTED} refused", ok=False)
            if not self._pskr_refusal_shown:
                self._pskr_refusal_shown = True
                QTimer.singleShot(0, self._show_pskr_refused)
            return
        if listener is None or not listener.connected:
            self.window.set_pskr_status(f"PSKR: {DISCONNECTED}", ok=None)
            return
        # Connected — warn (yellow) when the broker has been silent, which
        # signals a connected-but-dead feed (e.g. a PSK Reporter MQTT outage)
        # rather than a quiet band.
        now = time.time()
        no_msg_secs = self._config.pskr_no_spot_mins * 60
        last_msg = listener.last_message_time
        if last_msg == 0.0 or (now - last_msg) > no_msg_secs:
            self.window.set_pskr_status(f"PSKR: {CONNECTED} no data", ok="warn")
        else:
            self.window.set_pskr_status(f"PSKR: {CONNECTED}", ok=True)

    def _update_telnet_status(self) -> None:
        # Poll each cluster's connected property and update the T1-T4 status bar labels.
        # A cluster whose session the node closed gets a one-time popup.
        if self.window is None:
            return
        for index in self._TELNET_INDICES:
            cluster = self._telnet_clusters.get(index)
            if cluster is None:
                self.window.set_telnet_status(
                    index, f"T{index}: {DISCONNECTED}", ok=None
                )
            elif cluster.connected:
                self.window.set_telnet_status(index, f"T{index}: {CONNECTED}", ok=True)
            elif cluster.dropped_by_server:
                self.window.set_telnet_status(
                    index, f"T{index}: {DISCONNECTED} dropped", ok=False
                )
                if index not in self._telnet_drops_shown:
                    self._telnet_drops_shown.add(index)
                    QTimer.singleShot(0, lambda i=index: self._show_telnet_drop(i))
            else:
                self.window.set_telnet_status(
                    index, f"T{index}: {CONNECTING}", ok=False
                )

    def _show_telnet_info(self, index: int) -> None:
        # Build the right-click tooltip for status-bar label T<index>: address,
        # login, state, post-login command, and the latest lines from the node.
        # For a session the node closed, show the drop popup instead, which
        # offers to reconnect.
        if self.window is None:
            return
        cluster = self._telnet_clusters.get(index)
        if cluster is not None and cluster.dropped_by_server:
            self._show_telnet_drop(index)
            return
        if cluster is None:
            host = getattr(self._config, f"telnet{index}_host", "")
            port = getattr(self._config, f"telnet{index}_port", 0)
            rows = [
                f"Address: {html.escape(host or '(not set)')}:{port}",
                "Status: disabled",
            ]
            recent: list[tuple[float, str]] = []
        else:
            if cluster.connected:
                status = "connected"
            elif cluster.retry_time:
                retry_utc = time.strftime("%H:%M:%SZ", time.gmtime(cluster.retry_time))
                status = f"connection lost; retrying at {retry_utc}"
            else:
                status = "connecting…"
            rows = [
                f"Address: {html.escape(cluster.host)}:{cluster.port}",
                f"Login: {html.escape(cluster.login_callsign)}",
                f"Status: {status}",
                f"Command: {html.escape(cluster.command or '(none)')}",
            ]
            recent = cluster.recent_lines()
        if recent:
            last_time = recent[-1][0]
            age_secs = int(time.time() - last_time)
            last_utc = time.strftime("%H:%M:%SZ", time.gmtime(last_time))
            rows.append(f"Last received: {last_utc} ({age_secs} s ago)")
            lines = "\n".join(html.escape(line) for _, line in recent)
            response = f"<pre>{lines}</pre>"
        else:
            rows.append("Last received: (nothing yet)")
            response = ""
        body = "<br>".join(rows)
        self.window.show_telnet_info(
            index, f"<b>T{index} — DX Cluster</b><br>{body}{response}"
        )

    def _on_wsjt_heartbeat(self) -> None:
        """Called from the WSJT-X listener thread on first packet and each incoming Heartbeat."""
        self._last_wsjt_heartbeat = time.time()

    def _update_wsjt_status(self) -> None:
        """Polled from the main-thread QTimer; updates the status bar WSJT-X indicator."""
        if self.window is None or self.wsjt_listener is None:
            return
        now = time.time()
        port = self.wsjt_listener.port
        elapsed_hb = now - self._last_wsjt_heartbeat
        if self._last_wsjt_heartbeat == 0.0:
            self.window.set_wsjt_status(f"WSJT-X :{port} {CONNECTING}", ok=None)
        elif elapsed_hb >= 45:
            self.window.set_wsjt_status(
                f"WSJT-X :{port} no signal ({int(elapsed_hb)}s)", ok=False
            )
        else:
            # Connected — check whether any Decode packets have arrived recently.
            no_spot_secs = self._config.wsjt_no_spot_mins * 60
            last_dec = self.wsjt_listener.last_decode_time
            if last_dec == 0.0 or (now - last_dec) > no_spot_secs:
                self.window.set_wsjt_status(f"WSJT-X :{port} {CONNECTED}", ok="warn")
            else:
                self.window.set_wsjt_status(f"WSJT-X :{port} {CONNECTED}", ok=True)

    def _build_grayline_view(self) -> None:
        # Build the Grayline map pane (the map files must be present).
        assert self.window is not None and self.args is not None
        self._grayline_view = GraylineView(
            self.my_grid,
            log_loader=lambda: read_qso_records(self._config),
            spots_provider=self.window.table_spots,
            spot_hidden=self.window.spot_is_hidden,
            mode=self._config.grayline_mode,
            snr_history_provider=self.window.snr_history,
            snr_plot_background=self._config.snr_plot_background,
            callinfo=self.cinfo,
            wspr_callsign_provider=lambda: (self.args.call or "").replace(".", "/"),
        )
        self._grayline_view.set_max_range(self.args.range)
        self.window.spot_filter_changed.connect(self._grayline_view.refresh_spots)
        self.window.set_grayline_view(self._grayline_view)

    def _on_call_busy(self, call: str) -> None:
        """Called from WSJT-X listener thread when a CQ caller enters a QSO."""
        if self.window is not None:
            self.window.call_busy.emit(call)

    def _on_call_active(self, call: str) -> None:
        """Called from WSJT-X listener thread when a station resumes calling CQ."""
        if self.window is not None:
            self.window.call_active.emit(call)

    def _on_wsjt_decode(
        self, call: str, band: str, snr: int, unix_time: float, mode: str
    ) -> None:
        # Called from the WSJT-X listener thread for every decode of a station;
        # counts it for the Reports panel and forwards it to the SNR history
        # and the spot table's SNR column.
        self._count_report(band, "wsjt")
        self._emit_snr_report(call, band, snr, unix_time, "wsjt", mode)

    def _count_report(self, band: str, source: str) -> int:
        # Add one report to the band's tally for the Reports panel; return the
        # running total of all reports (numbers the spots).  Called from the
        # listener threads (GIL-safe enough for display counters).
        counts: dict[str, int] = self._report_counts.setdefault(band, {})
        counts[source] = counts.get(source, 0) + 1
        self._report_total += 1
        return self._report_total

    def _band_report_counts(self) -> dict[str, int]:
        # Reports received on the selected band by source; all bands summed
        # when no band is selected.
        assert self.args is not None
        if self.args.band is not None:
            return dict(self._report_counts.get(self.args.band, {}))
        totals: dict[str, int] = {}
        for counts in list(self._report_counts.values()):
            for source, count in list(counts.items()):
                totals[source] = totals.get(source, 0) + count
        return totals

    def _emit_snr_report(
        self,
        call: str,
        band: str,
        snr: int,
        unix_time: float,
        source: str,
        mode: str,
    ) -> None:
        # Forward one SNR report to the main-thread SNR history (thread-safe signal).
        if self.window is not None:
            self.window.snr_report.emit(call, band, snr, float(unix_time), source, mode)

    def _activate_rig_spot(self, spot_data: dict) -> None:
        # QSY the rig to a CW/SSB spot via the active rig-control backend.
        # Runs in a daemon thread so the post-set verify delay (~0.75 s) does
        # not block the Qt main thread.
        # For PSK/telnet CW and SSB spots, freq_offset is the absolute
        # frequency in Hz (self.freqs has no entry for these modes, so
        # get_freq_offset returns payload['f'] - 0 = payload['f']).
        call = spot_data.get("call", "")
        if not self._config.rig_control_enabled:
            self._report_rig(f"Rig control disabled — enable it in Settings ({call})")
            return
        psk_mode = spot_data.get("md", "").upper()
        freq_khz = spot_data.get("freq_offset", 0) / 1000.0
        if freq_khz <= 0.0:
            self._report_rig(f"Rig QSY: no frequency for {call} (mode {psk_mode!r})")
            return
        rig_mode = self._psk_mode_to_rig_mode(psk_mode, freq_khz)
        if rig_mode is None:
            self._report_rig(f"Rig QSY: mode {psk_mode!r} not supported ({call})")
            return
        client_cls, avail_fn, host, port, timeout, verify_delay = (
            self._rig_backend_settings()
        )

        def _run() -> None:
            if not avail_fn(host, port):
                self._report_rig(
                    f"Rig unreachable at {host}:{port} — is the bridge up?"
                )
                return
            try:
                client = client_cls(host=host, port=port, timeout=timeout)
                result = client.set_freq_and_mode(
                    freq_khz, rig_mode, verify_delay=verify_delay
                )
            except (OSError, ValueError) as exc:
                self._report_rig(f"Rig QSY error for {call}: {exc}")
                return
            if result.success:
                self._report_rig(f"Rig QSY: {call} → {freq_khz:.3f} kHz {rig_mode}")
            else:
                self._report_rig(
                    f"Rig QSY failed for {call}: {'; '.join(result.errors)}"
                )

        threading.Thread(target=_run, daemon=True).start()

    def _report_rig(self, message: str) -> None:
        # Surface a rig-control diagnostic both to the terminal and to the GUI
        # status bar. Writing the str is GIL-safe; the 250 ms timer displays it.
        print(message)
        self._rig_status_message = message

    @staticmethod
    def _psk_mode_to_rig_mode(psk_mode: str, freq_khz: float) -> str | None:
        # Map a spot-table mode string to a rig-control mode string. Shared by
        # both backends: Commander and rigctld (Hamlib) both accept the same
        # names for CW/AM/FM/LSB/USB. SSB is split into LSB (below 10 MHz /
        # 40 m and lower) and USB above. Digital modes return None — they are
        # handled via WSJT-X, not rig control.
        if psk_mode == "CW":
            return "CW"
        if psk_mode == "SSB":
            return "LSB" if freq_khz < 10_000.0 else "USB"
        if psk_mode in ("AM", "FM", "LSB", "USB"):
            return psk_mode
        return None

    @staticmethod
    def _freq_to_band(freq_khz: float) -> str | None:
        for lo, hi, band in _BAND_RANGES:
            if lo <= freq_khz <= hi:
                return band
        return None

    def _rig_poll_loop(self) -> None:
        # Background daemon thread: query the active rig-control backend for
        # RX frequency every 1 s. Writes result to _rig_freq_khz (GIL-safe
        # float); 0.0 on error.
        while not self._rig_poll_stop_event.is_set():
            if self._config.rig_control_enabled:
                client_cls, _avail, host, port, _timeout, _delay = (
                    self._rig_backend_settings()
                )
                try:
                    client = client_cls(host=host, port=port, timeout=0.15)
                    self._rig_freq_khz = client.get_rx_freq_khz()
                    self._rig_reachable = True
                except OSError:
                    self._rig_freq_khz = 0.0
                    self._rig_reachable = False
            else:
                self._rig_freq_khz = 0.0
                self._rig_reachable = False
            self._rig_poll_stop_event.wait(1.0)

    def _update_rig_band(self) -> None:
        # Called from the 250 ms Qt timer.  If the active rig-control backend
        # has seen a new band, update the Band parameter — which triggers the
        # normal settings-change chain (MQTT resubscribe, table clear, WAS
        # label update).
        if (
            not self._config.rig_control_enabled
            or not self._config.rig_track_band
            or self.window is None
        ):
            return
        freq = self._rig_freq_khz
        if freq <= 0.0:
            return
        band = self._freq_to_band(freq)
        if band is None or band == self.args.band:
            return
        if self.args.terminal:
            print(
                f"Rig VFO override: reported {freq:.1f} kHz -> band {band!r} "
                f"(replacing filter {self.args.band!r})"
            )
        self.window._params.child("Data Filters").child("Band").setValue(band)

    def _update_rig_status_indicator(self) -> None:
        # Called from the 250 ms Qt timer.  Refresh the left-side rig-control
        # status label from the reachability flag updated by _rig_poll_loop.
        if self.window is None:
            return
        _cls, _avail, host, port, _timeout, _delay = self._rig_backend_settings()
        backend = "rigctld" if self._config.rig_backend == "rigctld" else "Commander"
        if not self._config.rig_control_enabled:
            self.window.set_rig_status("Rig: off", None)
        elif self._rig_reachable:
            freq = self._rig_freq_khz
            if freq > 0:
                self.window.set_rig_status(
                    f"Rig: {backend} {freq / 1000.0:.3f} MHz", True
                )
            else:
                self.window.set_rig_status(f"Rig: {backend} connected", True)
        else:
            self.window.set_rig_status(
                f"Rig: {backend} unreachable ({host}:{port})", False
            )

    def _effective_bandmap_band(self) -> str | None:
        # Determine the band the bandmap should display, in priority order:
        # 1. Explicit band filter (args.band) — set by user or rig-control tracking.
        # 2. Active rig-control backend's VFO frequency (if connected).
        # 3. WSJT-X dial frequency (if listener is active and tuned).
        # 4. None — bandmap shows nothing.
        if self.args is None:
            return None
        if self.args.band is not None:
            return self.args.band
        if self._rig_freq_khz > 0:
            return self._freq_to_band(self._rig_freq_khz)
        if self.wsjt_listener is not None and self.wsjt_listener.dial_freq > 0:
            return freq_to_band(self.wsjt_listener.dial_freq)
        return None

    def _on_criterion_changed(self, criterion: str) -> None:
        # Slot connected to MainWindow.criterion_changed.
        # Updates the stored criterion and asks the spot table to restyle all rows.
        self._criterion = criterion
        if self.window is not None:
            self.window.restyle_spots(self.adif_log, criterion)

    # -- entry point ----------------------------------------------------------

    def run(self) -> None:
        """Load configuration, build the Qt window, connect to MQTT, and enter the event loop.

        This is the single entry point for the application.  It performs, in
        order:

        1. Load persisted :class:`~appconfig.AppConfig` from the config file.
        2. Parse command-line arguments (CLI values override config values).
        3. Initialize the pyhamtools callsign lookup library.
        4. Load the contact log (ADIF or RumLogNG).
        5. Create the Qt application and :class:`~main_window.MainWindow`.
        6. Connect signals between the window and this controller.
        7. Connect to the PSK Reporter MQTT broker and start the network loop.
        8. Optionally start the :class:`~wsjtx_listener.WsjtxListener`.
        9. Register a cleanup callback that saves config and tears down sockets
           when the Qt event loop exits.
        10. Enter ``app.exec()`` (blocks until the window is closed).
        """
        # Load persisted config first so argparse defaults reflect saved state.
        _first_run = not config_path().exists()
        self._config = load_config()
        cfg = self._config

        parser = argparse.ArgumentParser()
        parser.add_argument(
            "-c", "--call", required=False, default=None, help="Call sign"
        )
        parser.add_argument(
            "-b",
            "--band",
            required=False,
            choices=[
                "2m",
                "6m",
                "10m",
                "15m",
                "17m",
                "20m",
                "30m",
                "40m",
                "80m",
                "160m",
            ],
            help="Band (e.g. 20m)",
        )
        parser.add_argument(
            "-m",
            "--mode",
            required=False,
            choices=["FT8", "FT4", "FT2", "CW", "SSB", "FC", "FCS", "CS", "FT", "RTTY"],
            help="Mode (e.g. FT8)",
        )
        parser.add_argument(
            "-r",
            "--range",
            required=False,
            type=int,
            help="Maximum rx station range from my grid in km (0 = no limit)",
        )
        parser.add_argument(
            "-t",
            "--terminal",
            action="store_true",
            default=False,
            help="Print spots to the terminal (default: off)",
        )
        parser.add_argument(
            "-W",
            "--wsjt",
            action="store_true",
            default=None,
            help="Enable WSJT-X UDP listener",
        )
        parser.add_argument(
            "-wf",
            "--wsjt-filter",
            choices=["CQ", "all", "me"],
            help="WSJT-X decode filter",
        )
        parser.add_argument("--wsjt-port", type=int, help="WSJT-X UDP port")
        parser.add_argument(
            "--cty-plist",
            required=False,
            default=None,
            help="Local filename of CTY Plist from country-code",
        )
        # macOS passes -psn_XXXXXXXX when launching as a .app bundle; strip it.
        argv = [a for a in sys.argv[1:] if not a.startswith("-psn")]
        cli = parser.parse_args(argv)

        # Merge: CLI wins over config when explicitly provided.
        self._cli_call = cli.call
        cli.call = cli.call or cfg.my_call or None
        cli.my_grid = cfg.my_grid
        cli.max_spot_age = cfg.max_spot_age
        cli.enable_skimmer_spots = cfg.enable_skimmer_spots
        cli.band = cli.band or cfg.band
        cli.mode = cli.mode or cfg.mode
        cli.range = cli.range if cli.range is not None else cfg.max_range
        cli.wsjt = cli.wsjt if cli.wsjt is not None else cfg.wsjt_enabled
        cli.wsjt_filter = cli.wsjt_filter or cfg.decode_filter
        cli.wsjt_port = cli.wsjt_port if cli.wsjt_port is not None else cfg.wsjt_port
        self.args = cli
        self.my_grid = cfg.my_grid
        self._criterion = cfg.criterion
        # print(self.args)

        print("Loading lookup directory")
        cty_path = self.args.cty_plist or str(cty_cache.ensure_cty())
        try:
            lookuplib = LookupLib(lookuptype="countryfile", filename=cty_path)
            self.cinfo = Callinfo(lookuplib)
        except Exception as exc:
            # A malformed or unmappable cty.plist (e.g. a country renamed
            # upstream to a spelling pyhamtools does not know) must not abort
            # startup.  Degrade gracefully: DXCC lookups return -1 until the
            # cty file is fixed (see cty_cache._sanitize_cty).
            print(
                f"Error: could not load country lookup from {cty_path}: {exc}\n"
                "DXCC award coloring and spotter filtering are disabled until "
                'the CTY file is updated (Settings → "Refresh CTY…").'
            )
            self.cinfo = None

        if self.cinfo is not None and self.args.call is not None:
            if not self.cinfo.is_valid_callsign(self.args.call.replace(".", "/")):
                print(f"Error: Callsign {self.args.call} is not valid!")
                sys.exit(1)

        age = fcc_db.fcc_db_age_days()
        count = fcc_db.fcc_db_entry_count()
        if age is None:
            print("FCC DB: not found — use Settings → Update FCC Database to download")
        else:
            print(f"FCC DB: {count:,} callsigns, age {age:.1f} days")

        self.topic = self.build_topic()

        adif_path = cfg.adif_path
        self._current_adif_path = adif_path
        self.adif_log = self._load_log(cfg)

        app = QApplication(sys.argv)
        app.setStyle("Fusion")
        # Every exit closes the network connections: Ctrl-C / SIGTERM quit
        # through aboutToQuit (the 250 ms timer below lets Python see the
        # signal), unhandled exceptions go through the excepthook, and atexit
        # is the backstop for anything else that ends the interpreter.
        signal.signal(signal.SIGINT, lambda *_: app.quit())
        signal.signal(signal.SIGTERM, lambda *_: app.quit())
        sys.excepthook = self._on_unhandled_exception
        atexit.register(self._close_sources)
        # After the excepthook above: the session log's hook records an
        # unhandled exception, then chains to it (close sources and exit)
        error_log.start_session(self._error_state, __version__)
        # Space-weather requests go to File -> Logging Connections (SpaceWx)
        # and its failures to the session log
        spacewx.set_loggers(
            traffic=lambda direction, text: connection_log.log(
                "SpaceWx", direction, text
            ),
            error=error_log.log_event,
        )
        # For PyInstaller bundles (sys.frozen=True) the dock icon comes from the
        # bundle's ICNS via Info.plist.  Calling setWindowIcon() here would
        # override it with a PyQt6-created NSImage sized incorrectly by macOS.
        # Only set the icon programmatically for source-tree runs.
        if not getattr(sys, "frozen", False):
            app.setWindowIcon(make_app_icon())

        self.window = MainWindow(
            initial_args=self.args,
            initial_criterion=cfg.criterion,
            initial_display_filter=cfg.display_filter,
            space_weather_api_key=cfg.space_weather_api_key,
        )
        self.window.settings_changed.connect(self._apply_settings)
        self.window.restart_requested.connect(self._restart)
        self.window.criterion_changed.connect(self._on_criterion_changed)
        self.window.spot_activated.connect(self._on_spot_activated)
        self.window.settings_requested.connect(self._open_settings)
        self.window.reload_log_requested.connect(self._reload_log)
        self.window.telnet_info_requested.connect(self._show_telnet_info)
        self.window.restyle_spots(self.adif_log, self._criterion)
        self.window.set_snr_plot_background(cfg.snr_plot_background)
        self.window.set_time_column_hidden(cfg.hide_time_column)
        self.window.set_lotw_cutoff_days(cfg.lotw_cutoff_days)
        qrz_password: str = load_qrz_password(cfg.qrz_username)
        self.window.set_qrz_login(cfg.qrz_username, qrz_password)
        self._spotter_locator.set_qrz_login(cfg.qrz_username, qrz_password)
        self.window.set_qrz_browser(cfg.qrz_browser)
        self.window.set_max_spot_age(cfg.max_spot_age)
        self._push_data_filter()
        # Spots, SNR reports and report tallies saved at the last quit
        saved: dict = load_spot_data()
        self.window.restore_spot_data(saved)
        self._report_counts = {
            band: dict(counts)
            for band, counts in saved.get("report_counts", {}).items()
        }
        self._report_total = sum(sum(c.values()) for c in self._report_counts.values())
        self.window.set_log_info(self._log_info_text(cfg, self.adif_log))
        self.window.set_station_info(self.args.call or "", self.my_grid)
        self.window.update_paper_only_list(self._build_paper_only_list(self.adif_log))
        if offer_map_download(None):
            self._build_grayline_view()
        else:
            placeholder = MapFilesPlaceholder()
            placeholder.map_files_ready.connect(self._build_grayline_view)
            self.window.set_grayline_view(placeholder)
        self.window.show()
        self._start_lotw_load()
        if SPOTTER_GRIDS.count("rbn") == 0:
            self._start_spotter_refresh(rbn_only=True)

        if _first_run:
            QTimer.singleShot(0, self._open_settings)

        self._count_timer = QTimer()

        def _tick():
            assert self.window is not None
            counts: dict[str, int] = self._band_report_counts()
            self.window.update_counts(
                counts.get("psk", 0),
                counts.get("wsjt", 0),
                counts.get("telnet1", 0),
                counts.get("telnet2", 0),
                counts.get("telnet3", 0),
                counts.get("telnet4", 0),
            )
            self._update_wsjt_status()
            self._update_pskr_status()
            self._update_telnet_status()
            self._update_rig_band()
            self._update_rig_status_indicator()
            self.window.set_bandmap_band(self._effective_bandmap_band())
            if self._rig_status_message:
                self.window.statusBar().showMessage(self._rig_status_message, 8000)
                self._rig_status_message = ""
            if self._fcc_status_message:
                self.window.statusBar().showMessage(self._fcc_status_message, 6000)
                self._fcc_status_message = ""
            if self._lotw_loaded:
                self._lotw_loaded = False
                self.window.refresh_lotw()
            if self._lotw_status_message:
                self.window.statusBar().showMessage(self._lotw_status_message, 6000)
                self._lotw_status_message = ""
            if self._spotter_status_message:
                self.window.statusBar().showMessage(self._spotter_status_message, 6000)
                self._spotter_status_message = ""

        self._count_timer.timeout.connect(_tick)
        self._count_timer.start(250)

        self._rig_poll_thread = threading.Thread(
            target=self._rig_poll_loop,
            daemon=True,
            name="rig-band-poll",
        )
        self._rig_poll_thread.start()

        self._start_pskr()
        self._restart_wspr_live()

        if self.args.wsjt:
            self.wsjt_listener = WsjtxListener(
                port=self.args.wsjt_port,
                my_call=self.args.call,
                on_spot=self._on_wsjt_spot,
                on_call_busy=self._on_call_busy,
                on_call_active=self._on_call_active,
                on_heartbeat=self._on_wsjt_heartbeat,
                on_decode=self._on_wsjt_decode,
                mcast_addr=cfg.udp_address,
                reshow_secs=cfg.wsjt_reshow_secs,
                on_wspr_spot=self._on_wspr_spot,
                on_wspr_heard=self._on_wspr_heard,
            )
            self.wsjt_listener.start()
            self.window.set_wsjt_status("WSJT-X: waiting…", ok=None)
        else:
            self.window.set_wsjt_status("WSJT-X: disabled", ok=None)

        # Start DX cluster telnet connections if configured
        for index in self._TELNET_INDICES:
            self._start_telnet(index)

        self._power_monitor = PowerEventMonitor()
        self._power_monitor.will_sleep.connect(self._on_will_sleep)
        self._power_monitor.did_wake.connect(self._on_did_wake)
        if self._power_monitor.start():
            print("Sleep/wake monitoring enabled")
        self._wake_timer = QTimer()
        self._wake_timer.setSingleShot(True)
        self._wake_timer.timeout.connect(self._resume_after_wake)

        def _save_and_cleanup():
            self._save_config()
            if self.window is not None:
                save_spot_data(
                    {**self.window.spot_data(), "report_counts": self._report_counts}
                )
            self._show_exit_report(self._close_sources())

        app.aboutToQuit.connect(_save_and_cleanup)
        sys.exit(app.exec())

    @staticmethod
    def _load_log(cfg) -> "ADIFLog | None":
        """Load the log from whichever source the config specifies (read-only)."""
        if cfg.log_source == "rumlogng":
            print("Loading RumLogNG CloudKit database (read-only)")
            return ADIFLog.from_rumlogng(config=cfg)
        if cfg.adif_path:
            print("Loading ADIF log")
            return ADIFLog(cfg.adif_path)
        return None

    def _build_paper_only_list(self, log: "ADIFLog | None") -> list[dict]:
        # Return country-enriched, country-sorted confirmed QSOs for paper-only DXCC entities.
        if log is None:
            return []
        entries = log.paper_only_confirmed_entries()
        result = []
        for entry in entries:
            country = self.get_country_text(entry["call"])
            result.append({**entry, "country": country})
        result.sort(key=lambda x: (x["country"].lower(), x["call"].upper()))
        return result

    @staticmethod
    def _log_info_text(cfg, log: "ADIFLog | None") -> str:
        if log is None:
            return "No log loaded"
        if cfg.log_source == "rumlogng":
            source = "RUMlogNG"
        else:
            from pathlib import Path

            source = Path(cfg.adif_path).name if cfg.adif_path else "ADIF"
        total = log.confirmed_dxcc_count
        lotw = log.confirmed_lotw_dxcc_count
        paper = log.confirmed_paper_only_dxcc_count
        conf_str = f"{total} DXCC confirmed  ({lotw} LoTW,  {paper} paper only)"
        return f"Log: {source}   |   {log.total_qsos:,} QSOs   |   {conf_str}"

    def _save_config(self) -> None:
        """Collect current UI state into self._config and write to disk."""
        if self.window is None or self.args is None:
            return
        s = self.window._collect_settings()
        cfg = self._config
        cfg.my_grid = self.my_grid
        cfg.band = s.get("band") or cfg.band
        cfg.mode = s.get("mode", cfg.mode)
        cfg.decode_filter = s.get("wsjt_filter", cfg.decode_filter)
        cfg.max_range = s.get("range") or 0
        cfg.max_spot_age = s.get("max_spot_age", cfg.max_spot_age)
        cfg.enable_skimmer_spots = s.get(
            "enable_skimmer_spots", cfg.enable_skimmer_spots
        )
        cfg.criterion = self.window.get_criterion()
        cfg.display_filter = self.window.get_display_filter()
        if self._grayline_view is not None:  # None: map files not downloaded
            cfg.grayline_mode = self._grayline_view.mode
        save_config(cfg)
        print(f"Config saved to {config_path()}")

    def _reload_log(self) -> None:
        """Re-parse the current log source and refresh all spot colors."""
        if self.window is None:
            return
        cfg = self._config
        self.adif_log = self._load_log(cfg)
        self.window.restyle_spots(self.adif_log, self._criterion)
        self.window.set_log_info(self._log_info_text(cfg, self.adif_log))
        self.window.update_paper_only_list(self._build_paper_only_list(self.adif_log))
        if self._grayline_view is not None:
            self._grayline_view.invalidate_log()
        src = "RumLogNG" if cfg.log_source == "rumlogng" else cfg.adif_path
        print(f"Log reloaded: {src}")

    def _reinit_cinfo(self) -> None:
        # Reload LookupLib from the (just-refreshed) cache file.  Sanitize
        # first in case the refresh downloaded a plist with a country name
        # pyhamtools cannot map, and degrade gracefully if the load fails.
        cty_path = cty_cache.cty_plist_path()
        cty_cache._sanitize_cty(cty_path)
        try:
            lookuplib = LookupLib(lookuptype="countryfile", filename=str(cty_path))
            self.cinfo = Callinfo(lookuplib)
            print(f"CTY reloaded: {cty_path}")
        except Exception as exc:
            print(f"Error: could not reload country lookup from {cty_path}: {exc}")
            self.cinfo = None
        if self._grayline_view is not None:
            self._grayline_view.set_callinfo(self.cinfo)

    def _start_fcc_update(self) -> None:
        # Start a background FCC database build if one is not already running.
        if self._fcc_build_thread is not None and self._fcc_build_thread.is_alive():
            return
        if self.window is not None:
            self.window.statusBar().showMessage(
                "FCC database download started — check console for progress …"
            )
        self._fcc_build_thread = threading.Thread(
            target=self._fcc_build_worker,
            daemon=True,
            name="fcc-db-build",
        )
        self._fcc_build_thread.start()

    def _fcc_build_worker(self) -> None:
        # Run in a daemon thread; sets _fcc_status_message when done (GIL-safe).
        try:
            fcc_db.build_fcc_db(progress_cb=lambda msg: print(msg))
            count = fcc_db.fcc_db_entry_count() or 0
            self._fcc_status_message = f"FCC database updated: {count:,} callsigns."
        except Exception as exc:
            self._fcc_status_message = f"FCC database update failed: {exc}"

    def _start_lotw_load(self, force_download: bool = False) -> None:
        # Start loading the LoTW user list in the background (downloading it
        # if stale or forced) unless a load is already running.
        if self._lotw_load_thread is not None and self._lotw_load_thread.is_alive():
            return
        self._lotw_load_thread = threading.Thread(
            target=self._lotw_load_worker,
            args=(force_download,),
            daemon=True,
            name="lotw-load",
        )
        self._lotw_load_thread.start()

    def _lotw_load_worker(self, force_download: bool) -> None:
        # Run in a daemon thread; sets _lotw_loaded and _lotw_status_message
        # for the timer tick (GIL-safe).
        try:
            count = lotw_users.load_lotw_users(force_download)
            self._lotw_status_message = f"LoTW user list loaded: {count:,} callsigns."
            self._lotw_loaded = True
        except Exception as exc:
            self._lotw_status_message = f"LoTW user list load failed: {exc}"
        print(self._lotw_status_message)

    def _start_spotter_refresh(self, rbn_only: bool = False) -> None:
        # Download the RBN skimmer list in the background; unless rbn_only,
        # also drop the QRZ-derived spotter grids (see SpotterLocator.refresh).
        if self._spotter_thread is not None and self._spotter_thread.is_alive():
            return
        self._spotter_thread = threading.Thread(
            target=self._spotter_refresh_worker,
            args=(rbn_only,),
            daemon=True,
            name="spotter-refresh",
        )
        self._spotter_thread.start()

    def _spotter_refresh_worker(self, rbn_only: bool) -> None:
        # Run in a daemon thread; sets _spotter_status_message for the timer tick.
        locator = self._spotter_locator
        try:
            count = locator.load_rbn_skimmers() if rbn_only else locator.refresh()
            self._spotter_status_message = (
                f"Spotter locations updated: {count:,} RBN skimmers."
            )
        except OSError as exc:
            self._spotter_status_message = f"RBN skimmer list download failed: {exc}"
            error_log.log_event(self._spotter_status_message)
        print(self._spotter_status_message)

    def _country_center(self, call: str) -> tuple[float, float] | None:
        # (lat, lon) of a call's DXCC entity center from the country file, or
        # None; the last-resort spotter location.
        if self.cinfo is None:
            return None
        try:
            info: dict = self.cinfo.get_all(call)
            return float(info["latitude"]), float(info["longitude"])
        except Exception:  # noqa: BLE001 - pyhamtools raises KeyError and others
            return None

    def _error_state(self) -> dict[str, str]:
        # App state recorded with each entry of the session error log; called
        # from the thread reporting the error.  Widget state is read only on
        # the main thread.
        args = self.args
        state: dict[str, str] = {}
        if args is not None:
            state["filters"] = (
                f"band={args.band} mode={args.mode} range={args.range} "
                f"decode={args.wsjt_filter} skimmers={args.enable_skimmer_spots} "
                f"criterion={self._criterion}"
            )
        mqtt = self._mqtt_listener
        if mqtt is None:
            state["PSKR"] = "off"
        else:
            last: float = mqtt.last_message_time
            age: str = f"{time.time() - last:.0f} s ago" if last else "never"
            state["PSKR"] = (
                f"connected={mqtt.connected} last message {age} topic={mqtt.topic}"
            )
        for index, cluster in sorted(self._telnet_clusters.items()):
            state[f"T{index}"] = (
                f"{cluster.host}:{cluster.port} connected={cluster.connected}"
            )
        wsjt = self.wsjt_listener
        if wsjt is not None:
            heartbeat: float = self._last_wsjt_heartbeat
            state["WSJT-X"] = f"port={wsjt.port} last heartbeat " + (
                f"{time.time() - heartbeat:.0f} s ago" if heartbeat else "never"
            )
        if self._config.rig_control_enabled:
            state["rig"] = (
                f"{self._config.rig_backend} reachable={self._rig_reachable} "
                f"freq={self._rig_freq_khz:.1f} kHz"
            )
        state["reports"] = str(self._report_total)
        if (
            self.window is not None
            and threading.current_thread() is threading.main_thread()
        ):
            state.update(self.window.table_state())
        return state

    def _open_settings(self) -> None:
        """Open the Settings dialog; apply changes immediately where possible."""
        if self.window is None:
            return
        assert self.args is not None
        cfg = self._config
        dlg = SettingsDialog(
            log_source=cfg.log_source,
            adif_path=self._current_adif_path,
            udp_address=cfg.udp_address,
            udp_port=cfg.wsjt_port,
            my_call=cfg.my_call,
            my_grid=self.my_grid,
            rx_grid_prefixes=cfg.rx_grid_prefixes,
            wsjt_reshow_secs=cfg.wsjt_reshow_secs,
            wsjt_no_spot_mins=cfg.wsjt_no_spot_mins,
            wsjt_show_decodes=cfg.wsjt_show_decodes,
            wspr_show_decodes=cfg.wspr_show_decodes,
            wspr_show_heard=cfg.wspr_show_heard,
            rig_control_enabled=cfg.rig_control_enabled,
            rig_track_band=cfg.rig_track_band,
            rig_backend=cfg.rig_backend,
            commander_port=cfg.commander_port,
            commander_timeout=cfg.commander_timeout,
            commander_verify_delay=cfg.commander_verify_delay,
            rigctld_port=cfg.rigctld_port,
            rigctld_timeout=cfg.rigctld_timeout,
            rigctld_verify_delay=cfg.rigctld_verify_delay,
            telnet1_enabled=cfg.telnet1_enabled,
            telnet1_host=cfg.telnet1_host,
            telnet1_port=cfg.telnet1_port,
            telnet1_callsign=cfg.telnet1_callsign,
            telnet1_command=cfg.telnet1_command,
            telnet2_enabled=cfg.telnet2_enabled,
            telnet2_host=cfg.telnet2_host,
            telnet2_port=cfg.telnet2_port,
            telnet2_callsign=cfg.telnet2_callsign,
            telnet2_command=cfg.telnet2_command,
            telnet3_enabled=cfg.telnet3_enabled,
            telnet3_host=cfg.telnet3_host,
            telnet3_port=cfg.telnet3_port,
            telnet3_callsign=cfg.telnet3_callsign,
            telnet3_command=cfg.telnet3_command,
            telnet4_enabled=cfg.telnet4_enabled,
            telnet4_host=cfg.telnet4_host,
            telnet4_port=cfg.telnet4_port,
            telnet4_callsign=cfg.telnet4_callsign,
            telnet4_command=cfg.telnet4_command,
            telnet_us_ca_spotters_only=cfg.telnet_us_ca_spotters_only,
            pskr_enabled=cfg.pskr_enabled,
            pskr_host=cfg.pskr_host,
            pskr_port=cfg.pskr_port,
            pskr_service_name=cfg.pskr_service_name,
            pskr_reshow_secs=cfg.pskr_reshow_secs,
            pskr_no_spot_mins=cfg.pskr_no_spot_mins,
            cty_path=str(cty_cache.cty_plist_path()),
            snr_plot_background=cfg.snr_plot_background,
            hide_time_column=cfg.hide_time_column,
            qrz_username=cfg.qrz_username,
            qrz_password=load_qrz_password(cfg.qrz_username),
            lotw_cutoff_days=cfg.lotw_cutoff_days,
            qrz_browser=cfg.qrz_browser,
            space_weather_api_key=cfg.space_weather_api_key,
            parent=self.window,
        )
        dlg.fcc_update_requested.connect(self._start_fcc_update)
        dlg.spotter_refresh_requested.connect(self._start_spotter_refresh)
        dlg.lotw_update_requested.connect(
            lambda: self._start_lotw_load(force_download=True)
        )
        if dlg.exec() != SettingsDialog.DialogCode.Accepted:
            return

        if dlg.cty_refreshed:
            self._reinit_cinfo()

        cfg.udp_address = dlg.udp_address
        cfg.wsjt_port = dlg.udp_port
        self.args.wsjt_port = dlg.udp_port
        self.my_grid = dlg.my_grid
        cfg.my_grid = dlg.my_grid
        cfg.my_call = dlg.my_call
        call_changed: bool = (
            not self._cli_call and (cfg.my_call or None) != self.args.call
        )
        if call_changed:
            self.args.call = cfg.my_call or None
            if self.wsjt_listener is not None:
                self.wsjt_listener.my_call = self.args.call
        self.window.set_station_info(self.args.call or "", self.my_grid)
        if self._grayline_view is not None:
            self._grayline_view.set_center_grid(self.my_grid)
        cfg.snr_plot_background = dlg.snr_plot_background
        self.window.set_snr_plot_background(cfg.snr_plot_background)
        if self._grayline_view is not None:
            self._grayline_view.set_snr_plot_background(cfg.snr_plot_background)
        cfg.hide_time_column = dlg.hide_time_column
        self.window.set_time_column_hidden(cfg.hide_time_column)
        cfg.lotw_cutoff_days = dlg.lotw_cutoff_days
        self.window.set_lotw_cutoff_days(cfg.lotw_cutoff_days)
        # QRZ password: keychain only; drop the old username's entry on a change
        if dlg.qrz_username != cfg.qrz_username:
            save_qrz_password(cfg.qrz_username, "")
        if dlg.qrz_password != load_qrz_password(dlg.qrz_username):
            save_qrz_password(dlg.qrz_username, dlg.qrz_password)
        cfg.qrz_username = dlg.qrz_username
        self.window.set_qrz_login(cfg.qrz_username, dlg.qrz_password)
        self._spotter_locator.set_qrz_login(cfg.qrz_username, dlg.qrz_password)
        cfg.qrz_browser = dlg.qrz_browser
        self.window.set_qrz_browser(cfg.qrz_browser)
        cfg.space_weather_api_key = dlg.space_weather_api_key
        self.window.set_space_weather_api_key(cfg.space_weather_api_key)
        cfg.rx_grid_prefixes = dlg.rx_grid_prefixes
        cfg.wsjt_reshow_secs = dlg.wsjt_reshow_secs
        cfg.wsjt_no_spot_mins = dlg.wsjt_no_spot_mins
        cfg.wsjt_show_decodes = dlg.wsjt_show_decodes
        cfg.wspr_show_decodes = dlg.wspr_show_decodes
        if dlg.wspr_show_heard != cfg.wspr_show_heard or call_changed:
            cfg.wspr_show_heard = dlg.wspr_show_heard
            self._restart_wspr_live()
        cfg.rig_control_enabled = dlg.rig_control_enabled
        cfg.rig_track_band = dlg.rig_track_band
        cfg.rig_backend = dlg.rig_backend
        cfg.commander_port = dlg.commander_port
        cfg.commander_timeout = dlg.commander_timeout
        cfg.commander_verify_delay = dlg.commander_verify_delay
        cfg.rigctld_port = dlg.rigctld_port
        cfg.rigctld_timeout = dlg.rigctld_timeout
        cfg.rigctld_verify_delay = dlg.rigctld_verify_delay

        # Reconnect a telnet cluster only when its address, login or enabled
        # state changed; a new post-login command applies at the next login.
        for index in self._TELNET_INDICES:
            prefix = f"telnet{index}_"
            reconnect = any(
                getattr(cfg, prefix + key) != getattr(dlg, prefix + key)
                for key in ("enabled", "host", "port", "callsign")
            )
            for key in ("enabled", "host", "port", "callsign", "command"):
                setattr(cfg, prefix + key, getattr(dlg, prefix + key))
            if reconnect:
                self._start_telnet(index)
            elif index in self._telnet_clusters:
                self._telnet_clusters[index].command = getattr(cfg, prefix + "command")

        # No reconnect needed — this only affects per-spot filtering in _on_telnet_spot.
        cfg.telnet_us_ca_spotters_only = dlg.telnet_us_ca_spotters_only

        # Restart the PSK Reporter MQTT connection if any of its settings changed
        pskr_changed = (
            cfg.pskr_enabled != dlg.pskr_enabled
            or cfg.pskr_host != dlg.pskr_host
            or cfg.pskr_port != dlg.pskr_port
        )
        cfg.pskr_enabled = dlg.pskr_enabled
        cfg.pskr_host = dlg.pskr_host
        cfg.pskr_port = dlg.pskr_port
        cfg.pskr_service_name = dlg.pskr_service_name
        cfg.pskr_reshow_secs = dlg.pskr_reshow_secs
        cfg.pskr_no_spot_mins = dlg.pskr_no_spot_mins
        if pskr_changed:
            self._start_pskr()

        new_source = dlg.log_source
        new_adif = dlg.adif_path
        source_changed = new_source != cfg.log_source
        adif_changed = new_adif != self._current_adif_path

        if source_changed or adif_changed:
            cfg.log_source = new_source
            cfg.adif_path = new_adif
            self._current_adif_path = new_adif
            self.adif_log = self._load_log(cfg)
            self.window.restyle_spots(self.adif_log, self._criterion)
            self.window.set_log_info(self._log_info_text(cfg, self.adif_log))
            self.window.update_paper_only_list(
                self._build_paper_only_list(self.adif_log)
            )
            if self._grayline_view is not None:
                self._grayline_view.invalidate_log()
            src_label = "RumLogNG" if new_source == "rumlogng" else f"ADIF: {new_adif}"
            print(f"Log source changed → {src_label}")


def main() -> None:
    """Application entry point registered in ``pyproject.toml``.

    Creates a :class:`DXSpotter` instance and calls :meth:`~DXSpotter.run`.
    """
    DXSpotter().run()


if __name__ == "__main__":
    main()
