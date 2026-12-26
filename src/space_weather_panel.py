"""Space-weather readout with X-ray / Bz plots and MUF / foF2 maps.

Copied from the Elecraft K2/K3 controller
(``elecraftlib/gui/widgets/spacewx_annunciator.py``).  The readout shows the
indices from :func:`space_weather.fetch_space_weather`, refreshed every hour
with NASA's demo API key, or every minute with a personal key; the buttons
refresh it now, plot the recent GOES X-ray flux and solar-wind Bz, and show
the current KC2G MUF and foF2 maps, each in a non-modal window.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pyqtgraph as pg
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QFontDatabase
from PyQt6.QtSvgWidgets import QSvgWidget
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QSizePolicy,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from pyqtgraph.graphicsItems.DateAxisItem import DateAxisItem

import error_log
from space_weather import (
    SpaceWeatherData,
    fetch_prop_map,
    fetch_space_weather,
    map_title,
)

_DEMO_KEYS: frozenset[str] = frozenset({"DEMO-KEY", "DEMO_KEY"})
# DONKI errors that are rate limits or server outages, not worth a warning;
# HamQSL's geomagnetic value is used instead.
_TRANSIENT_DONKI_PREFIXES: tuple[str, ...] = tuple(
    f"NASA DONKI: HTTP {code}" for code in (429, 500, 502, 503, 504)
)
_SERIES_COLORS: dict[str, str] = {
    "GOES-18 long": "#4fc3f7",
    "GOES-18 short": "#0288d1",
    "GOES-19 long": "#ffb74d",
    "GOES-19 short": "#f4511e",
}
_XRAY_WINDOW_HOURS: int = 72
_BZ_WINDOW_HOURS: int = 24  # NOAA's rtsw_mag_1m feed keeps about a day


class _FetchSignals(QObject):
    # Carries fetch results from the worker threads to the GUI thread; lives
    # as long as the panel, so it is never freed while a worker emits.
    completed = pyqtSignal(object, object)  # SpaceWeatherData | None, error
    map_completed = pyqtSignal(str, object, object)  # kind, svg | None, error


def _fetch_space_weather_thread(signals: _FetchSignals, api_key: str) -> None:
    # Fetch the space-weather data off the GUI thread and report it.
    try:
        data, error = fetch_space_weather(api_key), None
    except Exception as exc:  # noqa: BLE001 - any failure must reach the GUI
        data, error = None, exc
    try:
        signals.completed.emit(data, error)
    except RuntimeError:
        pass  # the window closed during the fetch


def _fetch_map_thread(signals: _FetchSignals, kind: str) -> None:
    # Fetch one propagation map off the GUI thread and report it.
    try:
        svg, error = fetch_prop_map(kind), None
    except Exception as exc:  # noqa: BLE001 - any failure must reach the GUI
        svg, error = None, exc
    try:
        signals.map_completed.emit(kind, svg, error)
    except RuntimeError:
        pass  # the window closed during the fetch


class SpaceWeatherPlotWindow(QMainWindow):
    """Non-modal window plotting the recent GOES X-ray flux and solar-wind Bz.

    Parameters
    ----------
    parent : QWidget or None, optional
        Parent widget.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Space Weather — GOES X-Ray and Bz")
        self.resize(1000, 700)
        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        now: float = datetime.now(UTC).timestamp()

        self.xray_plot = pg.PlotWidget(
            axisItems={"bottom": DateAxisItem(orientation="bottom", utcOffset=0)},
            background="#151515",
        )
        self.xray_plot.setTitle(f"GOES X-Ray Flux (last {_XRAY_WINDOW_HOURS} hours)")
        self.xray_plot.setLabel("left", "Flux", units="W/m²")
        self.xray_plot.setLabel("bottom", "UTC")
        self.xray_plot.setLabel("right", "X-Ray class")
        self.xray_plot.showAxis("right")
        # Without this, pyqtgraph rescales the log axes and shows "mW/m²"
        # and "X-Ray class (x0.001)"
        for side in ("left", "right"):
            self.xray_plot.getAxis(side).enableAutoSIPrefix(False)
        self.xray_plot.setLogMode(y=True)
        self.xray_plot.getViewBox().setRange(
            xRange=(now - _XRAY_WINDOW_HOURS * 3600, now), yRange=(-9, -2), padding=0
        )
        self.xray_plot.getAxis("right").setTicks(
            [[(-8, "A"), (-7, "B"), (-6, "C"), (-5, "M"), (-4, "X")]]
        )
        self.xray_plot.showGrid(x=True, y=True, alpha=0.25)
        self.xray_plot.addLegend(offset=(10, 10), labelTextColor="white")
        layout.addWidget(self.xray_plot, stretch=3)

        self.bz_plot = pg.PlotWidget(
            axisItems={"bottom": DateAxisItem(orientation="bottom", utcOffset=0)},
            background="#151515",
        )
        self.bz_plot.setTitle(f"Solar-Wind Bz (GSM, last {_BZ_WINDOW_HOURS} hours)")
        self.bz_plot.setLabel("left", "Bz", units="nT")
        self.bz_plot.setLabel("bottom", "UTC")
        self.bz_plot.showGrid(x=True, y=True, alpha=0.25)
        self.bz_plot.getViewBox().setRange(
            xRange=(now - _BZ_WINDOW_HOURS * 3600, now), padding=0
        )
        layout.addWidget(self.bz_plot, stretch=2)

        self._empty_notice = QLabel("No plot data is available yet.")
        self._empty_notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty_notice)

    def set_data(self, data: SpaceWeatherData | None) -> None:
        """Plot the X-ray and Bz samples of a space-weather fetch.

        Parameters
        ----------
        data : SpaceWeatherData or None
            The latest data; ``None`` (nothing fetched yet) clears the plots.
        """
        self.xray_plot.clear()
        self.xray_plot.addLegend(offset=(10, 10), labelTextColor="white")
        self.bz_plot.clear()
        if data is None:
            self._empty_notice.show()
            return
        now: float = datetime.now(UTC).timestamp()
        xray_cutoff: float = now - timedelta(hours=_XRAY_WINDOW_HOURS).total_seconds()
        bz_cutoff: float = now - timedelta(hours=_BZ_WINDOW_HOURS).total_seconds()
        plotted: int = 0
        for name, color in _SERIES_COLORS.items():
            points: list[tuple[float, float]] = [
                (timestamp, flux)
                for timestamp, flux in data.xray_series.get(name, ())
                if timestamp >= xray_cutoff and flux > 0
            ]
            if not points:
                continue
            x_values, flux_values = zip(*points, strict=True)
            self.xray_plot.plot(
                x_values, flux_values, pen=pg.mkPen(color, width=1.5), name=name
            )
            plotted += 1
        bz_points: list[tuple[float, float]] = [
            (t, bz) for t, bz in data.bz_series if t >= bz_cutoff
        ]
        if bz_points:
            x_values, bz_values = zip(*bz_points, strict=True)
            self.bz_plot.plot(x_values, bz_values, pen=pg.mkPen("#80cbc4", width=1.5))
            plotted += 1
        self._empty_notice.setText(
            f"No GOES X-ray samples in the last {_XRAY_WINDOW_HOURS} hours or "
            f"Bz samples in the last {_BZ_WINDOW_HOURS} hours were returned."
        )
        self._empty_notice.setVisible(plotted == 0)
        self.xray_plot.getViewBox().setRange(
            xRange=(xray_cutoff, now), yRange=(-9, -2), padding=0
        )
        self.bz_plot.getViewBox().setRange(xRange=(bz_cutoff, now), padding=0)


class PropMapWindow(QMainWindow):
    """Non-modal window showing one KC2G propagation map at a time.

    Parameters
    ----------
    parent : QWidget or None, optional
        Parent widget.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.resize(900, 700)
        self._svg = QSvgWidget(self)
        self.setCentralWidget(self._svg)

    def show_map(self, kind: str, svg: bytes) -> None:
        """Show a map.

        Parameters
        ----------
        kind : str
            ``'muf'`` or ``'fof2'``.
        svg : bytes
            The map's SVG document.
        """
        self.setWindowTitle(f"Propagation — {map_title(kind)}")
        self._svg.load(svg)


class SpaceWeatherPanel(QWidget):
    """Space-weather readout with Update, Plot X/Bz, MUF Map and foF2 Map buttons.

    Data are fetched in background threads; failures are shown briefly in
    the status bar and listed in the readout's tooltip.

    Parameters
    ----------
    api_key : str
        NASA DONKI API key; empty or ``'DEMO-KEY'`` for NASA's demo key.
    status_bar : QStatusBar
        Status bar for fetch-failure messages.
    parent : QWidget or None, optional
        Parent widget.
    """

    def __init__(
        self,
        api_key: str,
        status_bar: QStatusBar,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._status_bar: QStatusBar = status_bar
        self._api_key: str = api_key.strip() or "DEMO-KEY"
        self._data: SpaceWeatherData | None = None
        self._fetching: bool = False
        self._plot_window: SpaceWeatherPlotWindow | None = None
        self._map_window: PropMapWindow | None = None
        self._signals = _FetchSignals(self)
        self._signals.completed.connect(self._on_fetch_completed)
        self._signals.map_completed.connect(self._on_map_fetch_completed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        fixed_font = QFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        fixed_font.setPointSize(11)
        fixed_font.setFixedPitch(True)
        self._readout = QLabel(self._format_readout(None))
        self._readout.setFont(fixed_font)  # fixed-width fields keep the width steady
        self._readout.setToolTip("Space-weather indices are loading.")
        layout.addWidget(self._readout)
        for text, tooltip, slot in (
            ("Update", "Refresh the space-weather indices now.", self.refresh),
            (
                "Plot X/Bz",
                (
                    f"Plot the last {_XRAY_WINDOW_HOURS} hours of GOES X-ray data "
                    f"and the last {_BZ_WINDOW_HOURS} hours of solar-wind Bz data."
                ),
                self._show_plot,
            ),
            (
                "MUF Map",
                "Show the current KC2G MUF map (refreshed at most every 15 minutes).",
                lambda: self._show_map("muf"),
            ),
            (
                "foF2 Map",
                "Show the current KC2G foF2 map (refreshed at most every 15 minutes).",
                lambda: self._show_map("fof2"),
            ),
        ):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(tooltip)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.clicked.connect(slot)
            layout.addWidget(button)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self.refresh)
        self._set_refresh_interval()
        QTimer.singleShot(0, self.refresh)

    def set_api_key(self, api_key: str) -> None:
        """Set the NASA DONKI API key, adjust the refresh interval, and refresh.

        Parameters
        ----------
        api_key : str
            NASA DONKI API key; empty or ``'DEMO-KEY'`` for NASA's demo key.
        """
        api_key = api_key.strip() or "DEMO-KEY"
        if api_key == self._api_key:
            return
        self._api_key = api_key
        self._set_refresh_interval()
        self.refresh()

    def refresh(self) -> None:
        """Fetch the space-weather data in a background thread.

        Does nothing while a fetch is already running.
        """
        if self._fetching:
            return
        self._fetching = True
        threading.Thread(
            target=_fetch_space_weather_thread,
            args=(self._signals, self._api_key),
            name="spacewx-fetch",
            daemon=True,
        ).start()

    def _set_refresh_interval(self) -> None:
        # Every minute with a personal key; hourly with NASA's demo key
        # (rate-limited to a few requests per hour per address).
        has_custom_key: bool = self._api_key.upper() not in _DEMO_KEYS
        self._refresh_timer.start(60_000 if has_custom_key else 3_600_000)

    def _on_fetch_completed(
        self, data: SpaceWeatherData | None, error: Exception | None
    ) -> None:
        # Show a finished fetch in the readout (and the plot window if open).
        self._fetching = False
        if error is not None:
            message: str = f"Space-weather refresh failed ({type(error).__name__})."
            self._readout.setToolTip(message)
            self._status_bar.showMessage(message, 8000)
            error_log.log_event(f"{message} {error}")
            return
        if data is None:
            return
        self._data = data
        self._readout.setText(self._format_readout(data))
        fetched_at: str = data.fetched_at.strftime("%Y-%m-%d %H:%M UTC")
        tooltip: str = f"Last updated {fetched_at}."
        if data.errors:
            tooltip += "\nSome sources failed:\n" + "\n".join(data.errors)
        self._readout.setToolTip(tooltip)
        serious: list[str] = [
            e for e in data.errors if not e.startswith(_TRANSIENT_DONKI_PREFIXES)
        ]
        if serious:
            self._status_bar.showMessage(
                "Some space-weather sources could not be refreshed; "
                "see the readout's tooltip.",
                8000,
            )
            error_log.log_event("Space weather: " + "; ".join(serious))
        if self._plot_window is not None:
            self._plot_window.set_data(data)

    @staticmethod
    def _format_readout(data: SpaceWeatherData | None) -> str:
        # Fixed-width readout text; "--" for values not yet fetched.
        if data is None:
            data = SpaceWeatherData(fetched_at=datetime.now(UTC))
            time_text: str = "--:--"
        else:
            time_text = data.fetched_at.strftime("%H:%M")
        return (
            f"{time_text:>5} "
            f"SFI:{data.sfi:>3.3} "
            f"SN:{data.sunspots:>3.3} "
            f"A:{data.a_index:>2.2} "
            f"K:{data.k_index:>2.2} "
            f"GeoM:{data.geomagnetic:>10.10} "
            f"P:{data.proton_flux:>5.5} "
            f"E:{data.electron_flux:>5.5} "
            f"X-Ray:{data.xray_class:>4.4} "
        )

    def _show_plot(self) -> None:
        # Open (or raise) the X-ray / Bz plot window with the latest data.
        if self._plot_window is None:
            self._plot_window = SpaceWeatherPlotWindow(self.window())
            self._plot_window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self._plot_window.destroyed.connect(self._on_plot_closed)
        self._plot_window.set_data(self._data)
        self._plot_window.show()
        self._plot_window.raise_()
        self._plot_window.activateWindow()

    def _on_plot_closed(self) -> None:
        self._plot_window = None

    def _show_map(self, kind: str) -> None:
        # Open (or raise) the map window and fetch the map in the background.
        if self._map_window is None:
            self._map_window = PropMapWindow(self.window())
            self._map_window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self._map_window.destroyed.connect(self._on_map_closed)
        self._map_window.show()
        self._map_window.raise_()
        self._map_window.activateWindow()
        threading.Thread(
            target=_fetch_map_thread,
            args=(self._signals, kind),
            name="spacewx-map-fetch",
            daemon=True,
        ).start()

    def _on_map_fetch_completed(
        self, kind: str, svg: bytes | None, error: Exception | None
    ) -> None:
        # Show a fetched map in the map window, if still open.
        if error is not None:
            message: str = f"{map_title(kind)} refresh failed ({type(error).__name__})."
            self._status_bar.showMessage(message, 8000)
            error_log.log_event(f"{message} {error}")
            return
        if svg is not None and self._map_window is not None:
            self._map_window.show_map(kind, svg)

    def _on_map_closed(self) -> None:
        self._map_window = None
