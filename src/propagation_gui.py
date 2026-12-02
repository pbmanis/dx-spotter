"""Grayline propagation GUI: settings, spot table and SNR plot docks."""

from __future__ import annotations

import datetime
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

import numpy as np
import pyqtgraph as pg
import requests
from pyhamtools import Callinfo, LookupLib
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from pyqtgraph.dockarea import Dock, DockArea
from pyqtgraph.parametertree import Parameter, ParameterTree

import cty_cache
from appconfig import load_config
from get_propagation import (
    GRAYLINE_MAX,
    GRAYLINE_MIN,
    wspr_params,
    Spot,
    grayline_intervals,
    load_spots,
    load_wspr_spots,
    maidenhead_to_latlon,
    select_grayline_spots,
    select_path_spots,
)

SOURCE_WSPR: str = "WSPR (wspr.live)"
SOURCE_PSKR: str = "PSKReporter"
TARGET_GRID: str = "Maidenhead"
TARGET_ENTITY: str = "DXCC Entity"
GRAYLINE_BOTH: str = "Both ends"
GRAYLINE_EITHER: str = "Either end"
TABLE_COLUMNS: list[str] = [
    "Time (UTC)",
    "TX Call",
    "RX Call",
    "Freq (MHz)",
    "Mode",
    "SNR",
]
# Alternating (background, text) colors for table rows.
ROW_COLORS: tuple[tuple[QColor, QColor], ...] = (
    (QColor("black"), QColor("white")),
    (QColor("lightgray"), QColor("black")),
)
# Receive-station series: fixed-order categorical hues (dark-surface steps)
# paired with symbols. 8 colors x 7 symbols (coprime) gives 56 distinct pairs,
# and neighboring stations differ in both color and symbol.
SERIES_COLORS: tuple[str, ...] = (
    "#3987e5",
    "#d95926",
    "#199e70",
    "#c98500",
    "#d55181",
    "#008300",
    "#9085e9",
    "#e66767",
)
SERIES_SYMBOLS: tuple[str, ...] = ("o", "s", "t", "d", "t1", "h", "p")
# Translucent shading for grayline periods at the TX end and at my station.
TX_GRAYLINE_BRUSH: QColor = QColor(255, 255, 255, 30)
STATION_GRAYLINE_BRUSH: QColor = QColor(255, 210, 80, 40)
# Reports from one receive station farther apart than this are not connected.
MAX_GAP_SECONDS: float = 3600.0


def load_entities(lookup: LookupLib) -> dict[str, tuple[float, float]]:
    """Return DXCC entity names mapped to their (latitude, longitude).

    Parameters
    ----------
    lookup : LookupLib
        pyhamtools lookup library loaded from the CTY country file.

    Returns
    -------
    dict[str, tuple[float, float]]
        Entity centroids from the CTY country file, sorted by name.
    """
    entities: dict[str, tuple[float, float]] = {
        info["country"]: (info["latitude"], info["longitude"])
        for info in lookup._prefixes.values()
    }
    return dict(sorted(entities.items()))


class PropagationWindow(QMainWindow):
    """Main window: grayline search parameters and the resulting spot table."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Grayline Propagation")
        lookup = LookupLib(
            lookuptype="countryfile", filename=str(cty_cache.ensure_cty())
        )
        self.callinfo: Callinfo = Callinfo(lookup)
        self.tx_entities: dict[str, str | None] = {}  # TX call -> DXCC entity
        self.entities: dict[str, tuple[float, float]] = load_entities(lookup)
        self.spots: list[Spot] = []
        self.selected_tx: str = ""  # TX call shown in the plot
        # (target, station) locations from the last successful filter.
        self.locations: tuple[tuple[float, float], tuple[float, float]] | None = None

        self.params: Parameter = Parameter.create(
            name="params", type="group", children=self._parameter_spec()
        )
        tree = ParameterTree(showHeader=False)
        tree.setParameters(self.params, showTop=False)

        self.status: QLabel = QLabel()
        self.summary: QLabel = QLabel()
        self.table: QTableWidget = QTableWidget(0, len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(TABLE_COLUMNS)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.cellClicked.connect(self._on_row_clicked)
        table_panel = QWidget()
        layout = QVBoxLayout(table_panel)
        layout.addWidget(self.table)
        layout.addWidget(self.status)
        layout.addWidget(self.summary)

        self.plot: pg.PlotWidget = pg.PlotWidget(
            axisItems={"bottom": pg.DateAxisItem(utcOffset=0)}
        )
        self.plot.setLabel("left", "SNR (dB)")
        self.plot.setLabel("bottom", "Time (UTC)")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.addLegend(offset=(-10, 10))  # upper right corner

        area = DockArea()
        settings_dock = Dock("Settings", size=(350, 700))
        table_dock = Dock("Grayline Spots", size=(550, 700))
        plot_dock = Dock("SNR vs Time", size=(700, 700))
        settings_dock.addWidget(tree)
        table_dock.addWidget(table_panel)
        plot_dock.addWidget(self.plot)
        area.addDock(settings_dock, "left")
        area.addDock(table_dock, "right", relativeTo=settings_dock)
        area.addDock(plot_dock, "right", relativeTo=table_dock)
        self.setCentralWidget(area)
        self.resize(1600, 700)

        self.params.param("Target", "Type").sigValueChanged.connect(
            self._update_target_visibility
        )
        for name in ("Source", "Band"):
            self.params.param("Data", name).sigValueChanged.connect(
                self._on_source_changed
            )
        self.params.param("Data", "Download").sigActivated.connect(
            lambda: self._load(force_refresh=True)
        )
        self.params.sigTreeStateChanged.connect(self._apply_filter)
        self._load(force_refresh=False)

    def _parameter_spec(self) -> list[dict]:
        # ParameterTree definition; the station grid defaults to the app config.
        names: list[str] = list(self.entities)
        return [
            {
                "name": "Data",
                "type": "group",
                "children": [
                    {
                        "name": "Source",
                        "type": "list",
                        "limits": [SOURCE_WSPR, SOURCE_PSKR],
                        "value": SOURCE_WSPR,
                    },
                    {
                        "name": "Band",
                        "type": "list",
                        "limits": list(wspr_params["bands"]),
                        "value": "80m",
                    },
                    {"name": "Download", "type": "action"},
                ],
            },
            {
                "name": "My Station",
                "type": "group",
                "children": [
                    {"name": "Grid", "type": "str", "value": load_config().my_grid},
                    {
                        "name": "Radius (km)",
                        "type": "int",
                        "value": 2000,
                        "limits": (1, 20000),
                        "step": 100,
                    },
                ],
            },
            {
                "name": "Target",
                "type": "group",
                "children": [
                    {
                        "name": "Type",
                        "type": "list",
                        "limits": [TARGET_GRID, TARGET_ENTITY],
                        "value": TARGET_GRID,
                    },
                    {"name": "Grid", "type": "str", "value": ""},
                    {
                        "name": "Entity",
                        "type": "list",
                        "limits": names,
                        "value": names[0],
                        "visible": False,
                    },
                    {
                        "name": "Radius (km)",
                        "type": "int",
                        "value": 1000,
                        "limits": (1, 20000),
                        "step": 100,
                    },
                ],
            },
            {
                "name": "Grayline",
                "type": "group",
                "children": [
                    {
                        "name": "Min Sun Elevation (deg)",
                        "type": "float",
                        "value": GRAYLINE_MIN,
                        "limits": (-90.0, 90.0),
                    },
                    {
                        "name": "Max Sun Elevation (deg)",
                        "type": "float",
                        "value": GRAYLINE_MAX,
                        "limits": (-90.0, 90.0),
                    },
                    {
                        "name": "Required At",
                        "type": "list",
                        "limits": [GRAYLINE_BOTH, GRAYLINE_EITHER],
                        "value": GRAYLINE_BOTH,
                    },
                ],
            },
        ]

    def _on_source_changed(self) -> None:
        # The band applies to WSPR only; load the cached (or new) data set.
        is_wspr: bool = self.params.param("Data", "Source").value() == SOURCE_WSPR
        self.params.param("Data", "Band").setOpts(visible=is_wspr)
        self._load(force_refresh=False)

    def _update_target_visibility(self) -> None:
        # Show the grid or the entity selector depending on the target type.
        is_grid: bool = self.params.param("Target", "Type").value() == TARGET_GRID
        self.params.param("Target", "Grid").setOpts(visible=is_grid)
        self.params.param("Target", "Entity").setOpts(visible=not is_grid)

    def _load(self, force_refresh: bool) -> None:
        # Load (or re-query) the spots, then refresh the table and summary.
        # WSPR downloads are limited to receivers within the station radius.
        self.status.setText("Loading spots...")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if self.params.param("Data", "Source").value() == SOURCE_WSPR:
                self.spots = load_wspr_spots(
                    self.params.param("Data", "Band").value(),
                    maidenhead_to_latlon(
                        self.params.param("My Station", "Grid").value()
                    ),
                    self.params.param("My Station", "Radius (km)").value(),
                    force_refresh,
                )
            else:
                self.spots = load_spots(force_refresh)
        except (requests.RequestException, OSError, ValueError, ET.ParseError) as err:
            # Network, file, grid or parse errors are shown, not fatal.
            self.spots = []
            self.status.setText(f"Load failed: {err}")
            return
        finally:
            QApplication.restoreOverrideCursor()
            self._show_summary()
            self._update_entity_list()
        self._apply_filter()

    def _tx_entity(self, call: str) -> str | None:
        # DXCC entity name for a TX call, or None if the lookup fails.
        try:
            return self.callinfo.get_country_name(call)
        except KeyError:
            return None

    def _update_entity_list(self) -> None:
        # Look up the entity of each loaded TX call, then limit the Entity
        # dropdown to those entities, labeled with their spot counts (all
        # entities, unlabeled, if none are loaded). The tree-change signal is
        # held off so the change does not trigger an extra filter pass.
        self.tx_entities = {
            call: self._tx_entity(call)
            for call in {spot.tx_call for spot in self.spots}
        }
        spot_counts: Counter[str | None] = Counter(
            self.tx_entities[spot.tx_call] for spot in self.spots
        )
        labels: dict[str, str] = {
            f"{name} ({spot_counts[name]:,})": name
            for name in sorted(n for n in spot_counts if n in self.entities)
        } or {name: name for name in self.entities}
        entity_param = self.params.param("Target", "Entity")
        self.params.sigTreeStateChanged.disconnect(self._apply_filter)
        try:
            entity_param.setLimits(labels)
            if entity_param.value() not in labels.values():
                entity_param.setValue(next(iter(labels.values())))
        finally:
            self.params.sigTreeStateChanged.connect(self._apply_filter)

    def _target_tx_calls(self) -> set[str] | None:
        # In entity mode, the loaded TX calls whose callsign belongs to the
        # target entity; None (no callsign check) for a Maidenhead target.
        target = self.params.param("Target")
        if target.child("Type").value() != TARGET_ENTITY:
            return None
        entity: str = target.child("Entity").value()
        return {call for call, name in self.tx_entities.items() if name == entity}

    def _show_summary(self) -> None:
        # Summarize the loaded data set: time span, spot and station counts.
        if not self.spots:
            self.summary.setText("Data set: no spots loaded")
            return
        times: list[datetime.datetime] = [spot.timestamp for spot in self.spots]
        tx_calls: set[str] = {spot.tx_call for spot in self.spots}
        rx_calls: set[str] = {spot.rx_call for spot in self.spots}
        self.summary.setText(
            f"Data set: {min(times):%Y-%m-%d %H:%M} to {max(times):%Y-%m-%d %H:%M}"
            f" UTC | {len(self.spots):,} spots | {len(tx_calls)} TX,"
            f" {len(rx_calls)} RX stations ({len(tx_calls | rx_calls)} unique)"
        )

    def _target_location(self) -> tuple[float, float]:
        # Target center as (lat, lon); raises ValueError for an invalid grid.
        target = self.params.param("Target")
        if target.child("Type").value() == TARGET_ENTITY:
            return self.entities[target.child("Entity").value()]
        return maidenhead_to_latlon(target.child("Grid").value())

    def _apply_filter(self) -> None:
        # Re-run the grayline selection with the current parameters.
        try:
            station: tuple[float, float] = maidenhead_to_latlon(
                self.params.param("My Station", "Grid").value()
            )
            target: tuple[float, float] = self._target_location()
        except ValueError as err:
            self.table.setRowCount(0)
            self.status.setText(str(err))
            self.locations = None
            self._update_plot()
            return
        self.locations = (target, station)
        selected: list[Spot] = select_grayline_spots(
            self.spots,
            target,
            self.params.param("Target", "Radius (km)").value(),
            station,
            self.params.param("My Station", "Radius (km)").value(),
            self.params.param("Grayline", "Min Sun Elevation (deg)").value(),
            self.params.param("Grayline", "Max Sun Elevation (deg)").value(),
            self.params.param("Grayline", "Required At").value() == GRAYLINE_BOTH,
            self._target_tx_calls(),
        )
        self._fill_table(selected)
        self.status.setText(
            f"{len(selected)} grayline spots of {len(self.spots)} total"
            " (click a row to plot that TX call)"
        )
        self._update_plot()

    def _on_row_clicked(self, row: int, _column: int) -> None:
        # Plot the TX call of the clicked table row.
        self.selected_tx = self.table.item(row, TABLE_COLUMNS.index("TX Call")).text()
        self._update_plot()

    def _target_label(self) -> str:
        # Target name for the plot title: entity name or Maidenhead grid.
        target = self.params.param("Target")
        if target.child("Type").value() == TARGET_ENTITY:
            return target.child("Entity").value()
        return target.child("Grid").value().strip()

    def _update_plot(self) -> None:
        # SNR vs time for the selected TX call, one series per receive station.
        # Uses all path spots (TX near target, RX near me) over the whole data
        # set, not only grayline spots; grayline periods at the TX end and at
        # my station are shaded.
        self.plot.clear()  # also removes the legend entries
        self.plot.setTitle("")
        if not self.selected_tx or self.locations is None or not self.spots:
            return
        target, station = self.locations
        target_radius: float = self.params.param("Target", "Radius (km)").value()
        station_radius: float = self.params.param("My Station", "Radius (km)").value()
        snr_by_rx: dict[str, list[Spot]] = defaultdict(list)
        for spot in select_path_spots(
            self.spots,
            target,
            target_radius,
            station,
            station_radius,
            self._target_tx_calls(),
        ):
            if spot.tx_call == self.selected_tx:
                snr_by_rx[spot.rx_call].append(spot)
        self.plot.setTitle(
            f"{self.selected_tx} | Target: {self._target_label()}"
            f" ({target_radius:.0f} km) | RX: "
            f"{self.params.param('My Station', 'Grid').value().strip()}"
            f" ({station_radius:.0f} km)"
        )
        if not snr_by_rx:
            return

        grayline = self.params.param("Grayline")
        elev_min: float = grayline.child("Min Sun Elevation (deg)").value()
        elev_max: float = grayline.child("Max Sun Elevation (deg)").value()
        start: datetime.datetime = min(spot.timestamp for spot in self.spots)
        end: datetime.datetime = max(spot.timestamp for spot in self.spots)
        tx_grid: str = next(iter(snr_by_rx.values()))[0].tx_grid
        shading: list[tuple[str, tuple[float, float], QColor]] = [
            (
                f"TX grayline ({tx_grid})",
                maidenhead_to_latlon(tx_grid),
                TX_GRAYLINE_BRUSH,
            ),
            ("My grayline", station, STATION_GRAYLINE_BRUSH),
        ]
        for label, location, brush in shading:
            for begin, finish in grayline_intervals(
                location, start, end, elev_min, elev_max
            ):
                region = pg.LinearRegionItem(
                    (begin.timestamp(), finish.timestamp()),
                    brush=brush,
                    pen=pg.mkPen(None),
                    movable=False,
                )
                region.setZValue(-10)
                self.plot.addItem(region)
            # Legend sample only (no data).
            self.plot.plot(
                [],
                [],
                pen=None,
                symbol="s",
                symbolBrush=brush,
                symbolPen=None,
                name=label,
            )

        for index, rx_call in enumerate(sorted(snr_by_rx)):
            rx_spots: list[Spot] = sorted(
                snr_by_rx[rx_call], key=lambda spot: spot.timestamp
            )
            times: np.ndarray = np.array(
                [spot.timestamp.timestamp() for spot in rx_spots]
            )
            # connect[i] joins point i to i + 1; break the line at long gaps.
            connect: np.ndarray = np.append(np.diff(times) <= MAX_GAP_SECONDS, False)
            color: str = SERIES_COLORS[index % len(SERIES_COLORS)]
            self.plot.plot(
                times,
                [spot.snr for spot in rx_spots],
                pen=pg.mkPen(color, width=2),
                connect=connect,
                symbol=SERIES_SYMBOLS[index % len(SERIES_SYMBOLS)],
                symbolSize=8,
                symbolBrush=color,
                symbolPen=pg.mkPen("black", width=1),
                name=rx_call,
            )

    def _fill_table(self, spots: list[Spot]) -> None:
        # Populate the table in the order given (already sorted by mode, time).
        self.table.setRowCount(len(spots))
        for row, spot in enumerate(spots):
            cells: list[str] = [
                spot.timestamp.strftime("%m-%d %H:%M"),
                spot.tx_call,
                spot.rx_call,
                f"{spot.freq_mhz:.4f}",
                spot.mode,
                str(spot.snr),
            ]
            background, foreground = ROW_COLORS[row % 2]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setBackground(background)
                item.setForeground(foreground)
                self.table.setItem(row, col, item)
        self.table.resizeColumnsToContents()


def main() -> None:
    """Run the grayline propagation GUI."""
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = PropagationWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
