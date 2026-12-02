"""World map widget on an azimuthal-equidistant projection, drawn with pyqtgraph.

The map is centered on a location, so distances and great-circle directions
from the center are true. It shows Natural Earth 1:50m land, lakes,
coastlines, country and state borders, and a graticule. Paths added with
:meth:`WorldMapWidget.add_path` show their tip text when clicked, and emit
:attr:`WorldMapWidget.paths_command_clicked` with their keys when
command-clicked; paths can be grouped in layers, shown or hidden with a checkbox from
:meth:`WorldMapWidget.add_layer_toggle`, and tagged with a category (e.g. a
band) chosen in a multiple-selection dropdown from
:meth:`WorldMapWidget.add_category_filter`.

A row of controls above the map sets the map width, graticule spacing, tip
count and duration, ocean/land/lake colors, place-name labels and lat/lon
labels. :meth:`WorldMapWidget.set_night_shading` shades the night side of the
Earth for a given time, and :meth:`WorldMapWidget.set_range_circle` marks a
distance from the center.

:class:`WorldMapWidget` is a QWidget, so it can be shown on its own or placed
in a pyqtgraph ``Dock``.

Map data: Natural Earth (public domain), GeoJSON files in
``data/naturalearth/`` from https://github.com/nvkelso/natural-earth-vector.
"""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QFontDatabase, QPainterPath, QShowEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGraphicsEllipseItem,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QMenu,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from pyqtgraph.GraphicsScene.mouseEvents import MouseClickEvent

from get_propagation import EARTH_RADIUS_KM, subsolar_point

NATURAL_EARTH_DIR: Path = Path(__file__).parent / "data" / "naturalearth"
MAP_WIDTH_KM: float = 38_000.0  # default map width and height
FULL_GLOBE_KM: int = int(2.0 * math.pi * EARTH_RADIUS_KM)  # antipode on all sides
# A line is split where consecutive projected points jump farther than this
# (it crossed the far edge of the projection, near the antipode).
MAP_BREAK_KM: float = 2_000.0
GRID_STEPS_DEG: tuple[int, ...] = (1, 5, 10, 15, 20, 30)  # Natural Earth graticules
GRATICULE_STEP_DEG: int = 20
GRATICULE_MAX_LAT: int = 80  # parallels and meridians stop at this latitude
LON_LABEL_LAT: float = -80.0  # longitude labels along this parallel
LAT_LABEL_LON: float = 180.0  # latitude labels along this meridian
STATE_LABEL_ZOOM: float = 2.0  # state/province labels shown above this zoom
MAX_STATE_LABELS: int = 300  # most state/province labels shown (lowest rank first)
# State/province labels are thinned to one per screen cell of this size
# (pixels), so they do not overlap.
STATE_LABEL_CELL_PX: tuple[int, int] = (70, 14)
PICK_RADIUS_PX: float = 4.0  # click distance from a path, pixels
START_SYMBOL: str = "t1"  # path start marker: upward triangle
END_SYMBOL: str = "o"  # path end marker: circle
OPEN_END_SCALE: float = 2.0  # open (approximate location) end circle size factor
MAX_TIPS: int = 8  # paths listed in the tip for one click
TIP_SHOW_MS: int = 15_000  # tip stays up this long unless the map is clicked
TIP_OFFSET_PX: int = 12  # tip offset from the click, pixels
MAX_FILTER_NAMES: int = 4  # category names shown on a filter button
CONTROL_SPACING_PX: tuple[int, int] = (14, 4)  # control row spacing (x, y)

# Night shading: light gray, transparent in daylight and ramping to
# NIGHT_SHADE_ALPHA (0-255) as the sun goes from the horizon to
# TWILIGHT_DEG below it (end of civil twilight), drawn as a
# NIGHT_SHADE_PIXELS-square image over the whole globe, above the land and
# below the paths.
NIGHT_SHADE_RGB: tuple[int, int, int] = (128, 128, 128)
NIGHT_SHADE_ALPHA: int = 110
TWILIGHT_DEG: float = 6.0
NIGHT_SHADE_PIXELS: int = 720
NIGHT_SHADE_Z: float = 3.0

# Range circle around the center: transparent cyan fill, with a darker edge
# so it stays visible over the aqua ocean; above the night shading, below
# the paths.
RANGE_FILL_RGBA: tuple[int, int, int, int] = (0, 255, 255, 70)
RANGE_EDGE_COLOR: str = "#008b8b"
RANGE_CIRCLE_Z: float = 4.0

OCEAN_COLOR: str = "aqua"
LAND_COLOR: str = "wheat"
LAKE_COLOR: str = "lightsteelblue"


def aeqd_project(
    lat: np.ndarray | float,
    lon: np.ndarray | float,
    center: tuple[float, float],
) -> tuple[np.ndarray, np.ndarray]:
    """Project points onto an azimuthal-equidistant map (spherical Earth).

    Parameters
    ----------
    lat, lon : np.ndarray or float
        Latitudes and longitudes in degrees (east positive).
    center : tuple[float, float]
        Latitude and longitude of the map center, in degrees.

    Returns
    -------
    tuple[np.ndarray, np.ndarray]
        Map x (east) and y (north) in kilometers from the center. The
        antipode of the center maps to NaN.
    """
    lat_0, lon_0 = np.radians(center)
    phi: np.ndarray = np.radians(np.asarray(lat, dtype=float))
    delta_lon: np.ndarray = np.radians(np.asarray(lon, dtype=float)) - lon_0
    cos_c: np.ndarray = np.clip(
        np.sin(lat_0) * np.sin(phi) + np.cos(lat_0) * np.cos(phi) * np.cos(delta_lon),
        -1.0,
        1.0,
    )
    c: np.ndarray = np.arccos(cos_c)  # angular distance from the center
    with np.errstate(invalid="ignore", divide="ignore"):
        scale: np.ndarray = EARTH_RADIUS_KM * np.where(c < 1e-12, 1.0, c / np.sin(c))
    x: np.ndarray = scale * np.cos(phi) * np.sin(delta_lon)
    y: np.ndarray = scale * (
        np.cos(lat_0) * np.sin(phi) - np.sin(lat_0) * np.cos(phi) * np.cos(delta_lon)
    )
    return x, y


def _aeqd_inverse(
    x: np.ndarray, y: np.ndarray, center: tuple[float, float]
) -> tuple[np.ndarray, np.ndarray]:
    # Latitude and longitude (radians) of azimuthal-equidistant map points
    # (km from the center); NaN beyond the antipode (off the globe).
    lat_0, lon_0 = np.radians(center)
    rho: np.ndarray = np.hypot(x, y)
    c: np.ndarray = rho / EARTH_RADIUS_KM  # angular distance from the center
    sin_c: np.ndarray = np.sin(c)
    cos_c: np.ndarray = np.cos(c)
    with np.errstate(invalid="ignore", divide="ignore"):
        lat: np.ndarray = np.arcsin(
            np.clip(
                cos_c * np.sin(lat_0)
                + np.where(rho > 0, y * sin_c * np.cos(lat_0) / rho, 0.0),
                -1.0,
                1.0,
            )
        )
    lon: np.ndarray = lon_0 + np.arctan2(
        x * sin_c, rho * np.cos(lat_0) * cos_c - y * np.sin(lat_0) * sin_c
    )
    off_globe: np.ndarray = c > np.pi
    lat[off_globe] = np.nan
    lon[off_globe] = np.nan
    return lat, lon


def _split_at_jumps(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    # Insert NaN where the projected line jumps across the far edge.
    jumps: np.ndarray = np.flatnonzero(
        ~(np.hypot(np.diff(x), np.diff(y)) <= MAP_BREAK_KM)
    )
    return np.insert(x, jumps + 1, np.nan), np.insert(y, jumps + 1, np.nan)


def _join_lines(
    lines: list[np.ndarray], center: tuple[float, float]
) -> tuple[np.ndarray, np.ndarray]:
    # Project (lon, lat) line arrays and join them, NaN-separated, for one curve.
    xs: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    for line in lines:
        x, y = _split_at_jumps(*aeqd_project(line[:, 1], line[:, 0], center))
        xs += [x, np.array([np.nan])]
        ys += [y, np.array([np.nan])]
    return np.concatenate(xs), np.concatenate(ys)


def _read_features(name: str) -> list[dict]:
    # Features of a Natural Earth GeoJSON file.
    path: Path = NATURAL_EARTH_DIR / f"{name}.geojson"
    if not path.is_file():
        raise FileNotFoundError(
            f"Natural Earth map file {path} is missing; download the map files"
            " with 'uv run fetch-naturalearth' (see README)."
        )
    with path.open(encoding="utf-8") as file:
        return json.load(file)["features"]


def _geojson_lines(name: str) -> list[np.ndarray]:
    # (lon, lat) arrays of the LineStrings in a GeoJSON file.
    lines: list[np.ndarray] = []
    for feature in _read_features(name):
        geometry: dict = feature["geometry"]
        parts: list = (
            [geometry["coordinates"]]
            if geometry["type"] == "LineString"
            else geometry["coordinates"]
        )
        lines += [np.array(part, dtype=float) for part in parts]
    return lines


def _geojson_polygons(name: str) -> list[list[np.ndarray]]:
    # Polygons of a GeoJSON file, each a list of (lon, lat) rings (outer first).
    polygons: list[list[np.ndarray]] = []
    for feature in _read_features(name):
        geometry: dict = feature["geometry"]
        parts: list = (
            [geometry["coordinates"]]
            if geometry["type"] == "Polygon"
            else geometry["coordinates"]
        )
        polygons += [[np.array(ring, dtype=float) for ring in part] for part in parts]
    return polygons


def _polygon_path(
    polygons: list[list[np.ndarray]], center: tuple[float, float]
) -> QPainterPath:
    # Fillable path of projected polygons (holes by odd-even fill). Polygons
    # that cross the far edge of the projection (near the antipode) are left
    # out.
    xs: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    connect: list[np.ndarray] = []
    for polygon in polygons:
        rings: list[tuple[np.ndarray, np.ndarray]] = [
            aeqd_project(ring[:, 1], ring[:, 0], center) for ring in polygon
        ]
        if any(
            not np.all(np.hypot(np.diff(x), np.diff(y)) <= MAP_BREAK_KM)
            for x, y in rings
        ):
            continue
        for x, y in rings:
            xs.append(x)
            ys.append(y)
            ring_connect: np.ndarray = np.ones(len(x), dtype=np.int32)
            ring_connect[-1] = 0  # do not join to the next ring
            connect.append(ring_connect)
    path: QPainterPath = pg.arrayToQPath(
        np.concatenate(xs), np.concatenate(ys), connect=np.concatenate(connect)
    )
    path.setFillRule(Qt.FillRule.OddEvenFill)
    return path


def _graticule_values(step: int) -> tuple[list[int], list[int]]:
    # Parallel latitudes (within GRATICULE_MAX_LAT) and meridian longitudes.
    lats: list[int] = [
        lat for lat in range(-90, 91, step) if abs(lat) <= GRATICULE_MAX_LAT
    ]
    return lats, list(range(-180, 180, step))


def _graticule_lines(step: int) -> list[np.ndarray]:
    # (lon, lat) arrays for the parallels and meridians every step degrees.
    lats, lons = _graticule_values(step)
    lon_samples: np.ndarray = np.arange(-180.0, 180.5, 1.0)
    lat_samples: np.ndarray = np.arange(
        -GRATICULE_MAX_LAT, GRATICULE_MAX_LAT + 0.5, 1.0
    )
    parallels: list[np.ndarray] = [
        np.column_stack([lon_samples, np.full_like(lon_samples, lat)]) for lat in lats
    ]
    meridians: list[np.ndarray] = [
        np.column_stack([np.full_like(lat_samples, lon), lat_samples]) for lon in lons
    ]
    return parallels + meridians


def _degree_label(value: int, positive: str, negative: str) -> str:
    # e.g. 40 -> "40°N", -60 -> "60°W", 0 -> "0°".
    if value % 180 == 0:
        return f"{abs(value)}°"
    return f"{abs(value)}°{positive if value > 0 else negative}"


def _distance_to_line(x: np.ndarray, y: np.ndarray, px: float, py: float) -> float:
    # Smallest distance from a point to a NaN-broken polyline (map units).
    ax, ay, dx, dy = x[:-1], y[:-1], np.diff(x), np.diff(y)
    length_sq: np.ndarray = dx * dx + dy * dy
    with np.errstate(invalid="ignore", divide="ignore"):
        t: np.ndarray = np.clip(
            np.where(length_sq > 0, ((px - ax) * dx + (py - ay) * dy) / length_sq, 0.0),
            0.0,
            1.0,
        )
    distances: np.ndarray = np.hypot(ax + t * dx - px, ay + t * dy - py)
    return float(np.nanmin(distances)) if np.any(np.isfinite(distances)) else np.inf


class _FlowLayout(QLayout):
    # Lays items out left to right at their natural sizes, wrapping to a new
    # row when the width runs out (rows are not justified).
    def __init__(self, spacing: tuple[int, int] = CONTROL_SPACING_PX) -> None:
        super().__init__()
        self._items: list[QLayoutItem] = []
        self._x_spacing, self._y_spacing = spacing

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size: QSize = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )

    # Split the items into rows that fit rect's width, center each item
    # vertically in its row (placing it if move), and return the height used.
    def _arrange(self, rect: QRect, move: bool) -> int:
        margins = self.contentsMargins()
        area: QRect = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        rows: list[list[QLayoutItem]] = [[]]
        x: int = area.x()
        for item in self._items:
            width: int = item.sizeHint().width()
            if rows[-1] and x + width > area.right() + 1:
                rows.append([])
                x = area.x()
            rows[-1].append(item)
            x += width + self._x_spacing
        y: int = area.y()
        for row in rows:
            row_height: int = max((item.sizeHint().height() for item in row), default=0)
            x = area.x()
            for item in row:
                hint: QSize = item.sizeHint()
                if move:
                    top: int = y + (row_height - hint.height()) // 2
                    item.setGeometry(QRect(QPoint(x, top), hint))
                x += hint.width() + self._x_spacing
            y += row_height + self._y_spacing
        return y - self._y_spacing - rect.y() + margins.bottom()


class WorldMapWidget(QWidget):
    """Azimuthal-equidistant world map with clickable paths and display controls.

    The map itself is :attr:`plot_widget` (a ``pg.PlotWidget``), for adding a
    title or legend.

    Parameters
    ----------
    center : tuple[float, float]
        Latitude and longitude of the map center, in degrees.
    width_km : float
        Initial width and height of the square map frame, in kilometers.
    parent : QWidget or None
        Parent widget.

    Signals
    -------
    paths_command_clicked : pyqtSignal(list, QPoint)
        Command-click (Ctrl elsewhere) on shown paths that have a key: the
        distinct keys (see :meth:`add_path`) and the click point in
        :attr:`plot_widget` viewport coordinates.  No tip is shown.
    """

    paths_command_clicked = pyqtSignal(list, QPoint)

    def __init__(
        self,
        center: tuple[float, float],
        width_km: float = MAP_WIDTH_KM,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.center: tuple[float, float] = center
        self.max_tips: int = MAX_TIPS
        self.tip_show_ms: int = TIP_SHOW_MS
        self._width_km: float = width_km
        self._view_reset: bool = False  # full frame set on first show
        # Paths as (x, y, tip, layer, category, key); per (layer, category), the
        # path curves and one scatter item of path start and end markers. Paths are
        # shown if their layer is not hidden and their category is selected
        # (no category filter, or category "": always).
        self._paths: list[tuple[np.ndarray, np.ndarray, str, str, str, str]] = []
        self._group_curves: dict[tuple[str, str], list[pg.PlotCurveItem]] = {}
        self._group_ends: dict[tuple[str, str], pg.ScatterPlotItem] = {}
        self._hidden_layers: set[str] = set()
        self._selected_categories: set[str] | None = None
        self._country_labels: list[pg.TextItem] = []  # built when first shown
        # State/province label points (built when first needed) and the
        # TextItems made so far, by point index.
        self._state_points: (
            tuple[list[str], np.ndarray, np.ndarray, np.ndarray] | None
        ) = None
        self._state_labels: dict[int, pg.TextItem] = {}
        self._grid_labels: list[pg.TextItem] = []
        self._night: pg.ImageItem | None = None  # made on first shading
        self._range_circle: QGraphicsEllipseItem | None = None  # made on first use

        self.plot_widget: pg.PlotWidget = pg.PlotWidget(background="w")
        self.plot_widget.setAntialiasing(True)
        self.plot_widget.hideAxis("left")
        self.plot_widget.hideAxis("bottom")
        self.plot_widget.hideButtons()
        self.plot_widget.setAspectLocked(True)
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._controls: _FlowLayout = _FlowLayout()
        self._controls.setContentsMargins(6, 4, 6, 0)
        self._add_standard_controls()
        layout.addLayout(self._controls)
        layout.addWidget(self.plot_widget)

        # Ocean frame; every map item is its child, clipped to the frame.
        self._frame: QGraphicsRectItem = QGraphicsRectItem()
        self._frame.setBrush(QBrush(QColor(OCEAN_COLOR)))
        self._frame.setPen(pg.mkPen("k", width=1))
        self._frame.setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemClipsChildrenToShape)
        self.plot_widget.addItem(self._frame)
        self._set_frame(width_km)
        # Base-map layers, projected for the center by _project_base_map
        self._areas: dict[str, QGraphicsPathItem] = {}
        for name, color in (("land", LAND_COLOR), ("lakes", LAKE_COLOR)):
            area: QGraphicsPathItem = QGraphicsPathItem()
            area.setBrush(QBrush(QColor(color)))
            area.setPen(pg.mkPen(None))
            area.setParentItem(self._frame)
            self._areas[name] = area
        self._line_curves: dict[str, pg.PlotCurveItem] = {}  # by GeoJSON name
        for name, pen in (
            ("ne_50m_coastline", pg.mkPen("k", width=0.5)),
            ("ne_50m_admin_0_boundary_lines_land", pg.mkPen("r", width=0.5)),
            (
                "ne_50m_admin_1_states_provinces_lines",
                pg.mkPen("darkgray", width=0.5, style=Qt.PenStyle.DashLine),
            ),
        ):
            curve = pg.PlotCurveItem(pen=pen, connect="finite", antialias=True)
            curve.setParentItem(self._frame)
            self._line_curves[name] = curve
        self._project_base_map()
        self._graticule = pg.PlotCurveItem(
            pen=pg.mkPen("k", width=0.5, style=Qt.PenStyle.DotLine),
            connect="finite",
            antialias=True,
        )
        self._graticule.setParentItem(self._frame)
        self._graticule_step: int = GRATICULE_STEP_DEG
        self._set_graticule(GRATICULE_STEP_DEG)
        star = pg.ScatterPlotItem(
            [0.0], [0.0], symbol="star", size=14, brush="r", pen=pg.mkPen("k")
        )
        star.setParentItem(self._frame)
        star.setZValue(40)

        # Tip box drawn over the map (a QToolTip closes on the click release).
        self._tip: QLabel = QLabel(self.plot_widget.viewport())
        self._tip.setTextFormat(Qt.TextFormat.PlainText)
        self._tip.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self._tip.setStyleSheet(
            "QLabel { background: lightyellow; color: black;"
            " border: 1px solid gray; padding: 4px; }"
        )
        self._tip.hide()
        self._tip_timer: QTimer = QTimer(self)
        self._tip_timer.setSingleShot(True)
        self._tip_timer.timeout.connect(self._tip.hide)
        self.plot_widget.scene().sigMouseClicked.connect(self._on_map_clicked)
        self.plot_widget.getViewBox().sigRangeChanged.connect(
            lambda *_: self._update_state_labels()
        )

    def _add_standard_controls(self) -> None:
        # Map Width, Grid, Tips, Tip Dur, Ocean/Land/Lake colors, Show Labels,
        # Lat/Lon controls, left to right.
        width: QSpinBox = QSpinBox()
        width.setRange(2_000, FULL_GLOBE_KM)
        width.setSingleStep(1_000)
        width.setValue(int(self._width_km))
        width.valueChanged.connect(self._on_width_changed)
        self.add_control("Map Width (km)", width)
        grid: QComboBox = QComboBox()
        for step in GRID_STEPS_DEG:
            grid.addItem(f"{step}°", step)
        grid.setCurrentIndex(GRID_STEPS_DEG.index(GRATICULE_STEP_DEG))
        grid.currentIndexChanged.connect(
            lambda index: self._set_graticule(GRID_STEPS_DEG[index])
        )
        self.add_control("Grid", grid)
        tips: QSpinBox = QSpinBox()
        tips.setRange(1, 50)
        tips.setValue(self.max_tips)
        tips.valueChanged.connect(lambda value: setattr(self, "max_tips", value))
        self.add_control("Tips", tips)
        tip_seconds: QDoubleSpinBox = QDoubleSpinBox()
        tip_seconds.setRange(1.0, 300.0)
        tip_seconds.setDecimals(0)
        tip_seconds.setSuffix(" s")
        tip_seconds.setValue(self.tip_show_ms / 1000.0)
        tip_seconds.valueChanged.connect(
            lambda value: setattr(self, "tip_show_ms", int(value * 1000))
        )
        self.add_control("Tip Dur", tip_seconds)
        for label, color, apply in (
            ("Ocean", OCEAN_COLOR, lambda c: self._frame.setBrush(QBrush(c))),
            ("Land", LAND_COLOR, lambda c: self._areas["land"].setBrush(QBrush(c))),
            ("Lake", LAKE_COLOR, lambda c: self._areas["lakes"].setBrush(QBrush(c))),
        ):
            button = pg.ColorButton(color=QColor(color))
            button.setFixedWidth(36)
            button.sigColorChanged.connect(lambda b, apply=apply: apply(b.color()))
            self.add_control(label, button)
        self._show_labels: QCheckBox = QCheckBox("Show Labels")
        self._show_labels.setChecked(True)
        self._show_labels.toggled.connect(self._on_show_labels)
        self.add_control("", self._show_labels)
        self._show_lat_lon: QCheckBox = QCheckBox("Lat/Lon")
        self._show_lat_lon.setChecked(True)
        self._show_lat_lon.toggled.connect(
            lambda shown: [label.setVisible(shown) for label in self._grid_labels]
        )
        self.add_control("", self._show_lat_lon)

    # Size the ocean frame and the pan/zoom limits to width_km.
    def _set_frame(self, width_km: float) -> None:
        half: float = width_km / 2.0
        self._width_km = width_km
        self._frame.setRect(-half, -half, width_km, width_km)
        view: pg.ViewBox = self.plot_widget.getViewBox()
        # Pan/zoom limits of twice the frame, so the whole frame fits in a
        # non-square view (white margins beside it).
        view.setLimits(xMin=-width_km, xMax=width_km, yMin=-width_km, yMax=width_km)

    # Show the whole frame.
    def _reset_view(self) -> None:
        half: float = self._width_km / 2.0
        self.plot_widget.setRange(
            xRange=(-half, half), yRange=(-half, half), padding=0.0
        )

    def _on_width_changed(self, width_km: int) -> None:
        self._set_frame(float(width_km))
        self._reset_view()

    # Show the whole frame once the widget has its real size (the locked aspect
    # would otherwise keep the range fitted to the default size).
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._view_reset:
            self._reset_view()
            self._view_reset = True
            self._on_show_labels(self._show_labels.isChecked())  # initial state

    # Project the land, lake and line layers for the current center.
    def _project_base_map(self) -> None:
        for name, area in self._areas.items():
            area.setPath(
                _polygon_path(_geojson_polygons(f"ne_50m_{name}"), self.center)
            )
        for name, curve in self._line_curves.items():
            curve.setData(
                *_join_lines(_geojson_lines(name), self.center), connect="finite"
            )

    def set_center(self, center: tuple[float, float]) -> None:
        """Re-center the map, re-projecting the base map and labels.

        Paths are removed, since they were projected for the old center; add
        them again with :meth:`add_path`.  Night shading is kept but stays
        projected for the old center until :meth:`set_night_shading` is
        called again.  The range circle needs no change (it is centered on
        the map center).

        Parameters
        ----------
        center : tuple[float, float]
            Latitude and longitude of the new map center, in degrees.
        """
        if center == self.center:
            return
        self.center = center
        self.clear_paths()
        self._project_base_map()
        self._set_graticule(self._graticule_step)
        # Place-name labels are rebuilt for the new center when next shown.
        self._remove_items(self._country_labels + list(self._state_labels.values()))
        self._country_labels = []
        self._state_labels = {}
        self._state_points = None
        if self._view_reset:
            self._on_show_labels(self._show_labels.isChecked())

    # Remove graphics items (children of the frame) from the map.
    def _remove_items(self, items: list[pg.GraphicsObject]) -> None:
        scene = self.plot_widget.scene()
        for item in items:
            item.setParentItem(None)
            scene.removeItem(item)

    # Redraw the graticule and its lat/lon labels every step degrees. Longitude
    # labels sit on LON_LABEL_LAT, latitude labels on LAT_LABEL_LON.
    def _set_graticule(self, step: int) -> None:
        self._graticule_step = step
        self._graticule.setData(
            *_join_lines(_graticule_lines(step), self.center), connect="finite"
        )
        self._remove_items(self._grid_labels)
        lats, lons = _graticule_values(step)
        texts: list[str] = [_degree_label(lon, "E", "W") for lon in lons] + [
            _degree_label(lat, "N", "S") for lat in lats
        ]
        x, y = aeqd_project(
            [LON_LABEL_LAT] * len(lons) + lats,
            lons + [LAT_LABEL_LON] * len(lats),
            self.center,
        )
        self._grid_labels = self._make_labels(texts, x, y, "#333333", 7)
        for label in self._grid_labels:
            label.setVisible(self._show_lat_lon.isChecked())

    # TextItems (children of the frame) at projected points; points at the
    # antipode (NaN) get none.
    def _make_labels(
        self,
        texts: list[str],
        x: np.ndarray,
        y: np.ndarray,
        color: str,
        point_size: int,
        bold: bool = False,
    ) -> list[pg.TextItem]:
        font: QFont = QFont()
        font.setPointSize(point_size)
        font.setBold(bold)
        labels: list[pg.TextItem] = []
        for text, label_x, label_y in zip(texts, x, y, strict=True):
            if not (np.isfinite(label_x) and np.isfinite(label_y)):
                continue
            label = pg.TextItem(text, color=color, anchor=(0.5, 0.5))
            label.setFont(font)
            label.setPos(float(label_x), float(label_y))
            label.setParentItem(self._frame)
            label.setZValue(25)
            labels.append(label)
        return labels

    # Show or hide country labels (and state labels, by zoom).
    def _on_show_labels(self, shown: bool) -> None:
        if shown and not self._country_labels:
            features: list[dict] = _read_features("ne_50m_admin_0_countries")
            x, y = aeqd_project(
                [feature["properties"]["LABEL_Y"] for feature in features],
                [feature["properties"]["LABEL_X"] for feature in features],
                self.center,
            )
            self._country_labels = self._make_labels(
                [feature["properties"]["NAME"] for feature in features],
                x,
                y,
                "#000080",
                8,
                bold=True,
            )
        for label in self._country_labels:
            label.setVisible(shown)
        self._update_state_labels()

    # Show state/province labels in view when labels are on and the map is
    # zoomed in past STATE_LABEL_ZOOM: one per STATE_LABEL_CELL_PX screen cell
    # and at most MAX_STATE_LABELS, lowest Natural Earth labelrank (most
    # important) first.
    def _update_state_labels(self) -> None:
        (x_min, x_max), (y_min, y_max) = self.plot_widget.getViewBox().viewRange()
        zoom: float = self._width_km / min(x_max - x_min, y_max - y_min)
        if not self._show_labels.isChecked() or zoom <= STATE_LABEL_ZOOM:
            for label in self._state_labels.values():
                label.setVisible(False)
            return
        if self._state_points is None:
            self._state_points = self._read_state_points()
        names, x, y, rank = self._state_points
        in_view: np.ndarray = np.flatnonzero(
            (x >= x_min) & (x <= x_max) & (y >= y_min) & (y <= y_max)
        )
        pixel_x, pixel_y = self.plot_widget.getViewBox().viewPixelSize()
        shown: set[int] = set()
        cells: set[tuple[int, int]] = set()
        for index in in_view[np.argsort(rank[in_view], kind="stable")].tolist():
            cell: tuple[int, int] = (
                int(x[index] / pixel_x // STATE_LABEL_CELL_PX[0]),
                int(y[index] / pixel_y // STATE_LABEL_CELL_PX[1]),
            )
            if cell in cells:
                continue
            cells.add(cell)
            shown.add(index)
            if len(shown) == MAX_STATE_LABELS:
                break
        for index in shown - self._state_labels.keys():
            self._state_labels[index] = self._make_labels(
                [names[index]], x[index : index + 1], y[index : index + 1], "#555555", 7
            )[0]
        for index, label in self._state_labels.items():
            label.setVisible(index in shown)

    # One label point per named state/province, projected: names, x, y and
    # Natural Earth labelrank. Points at the antipode are dropped.
    def _read_state_points(
        self,
    ) -> tuple[list[str], np.ndarray, np.ndarray, np.ndarray]:
        features: list[dict] = [
            feature
            for feature in _read_features("ne_10m_admin_1_label_points_details")
            if feature["properties"]["name"]
        ]
        lon, lat = np.array(
            [feature["geometry"]["coordinates"] for feature in features], dtype=float
        ).T
        x, y = aeqd_project(lat, lon, self.center)
        keep: np.ndarray = np.isfinite(x) & np.isfinite(y)
        names: list[str] = [
            feature["properties"]["name"]
            for feature, kept in zip(features, keep, strict=True)
            if kept
        ]
        rank: np.ndarray = np.array(
            [feature["properties"]["labelrank"] for feature in features], dtype=float
        )
        return names, x[keep], y[keep], rank[keep]

    def add_layer_toggle(self, layer: str, label: str, shown: bool = True) -> QWidget:
        """Add a checkbox to the control row that shows or hides a path layer.

        Parameters
        ----------
        layer : str
            Layer name, as passed to :meth:`add_path`.
        label : str
            Checkbox text.
        shown : bool
            Whether the layer starts shown.

        Returns
        -------
        QWidget
            The control added to the row (see :meth:`add_control`).
        """
        checkbox: QCheckBox = QCheckBox(label)
        checkbox.setChecked(shown)
        checkbox.toggled.connect(lambda checked: self._set_layer_shown(layer, checked))
        self._set_layer_shown(layer, shown)
        return self.add_control("", checkbox)

    def add_control(self, label: str, widget: QWidget) -> QWidget:
        """Add a widget, with its label (if any) kept beside it, to the controls.

        Parameters
        ----------
        label : str
            Text before the widget; empty for none.
        widget : QWidget
            The control.

        Returns
        -------
        QWidget
            The label-and-widget group placed in the row, for hiding or
            showing the control as a whole.
        """
        group: QWidget = QWidget()
        row: QHBoxLayout = QHBoxLayout(group)
        row.setContentsMargins(0, 0, 0, 0)
        if label:
            row.addWidget(QLabel(label))
        row.addWidget(widget)
        self._controls.addWidget(group)
        return group

    # Show or hide a layer's paths.
    def _set_layer_shown(self, layer: str, shown: bool) -> None:
        if shown:
            self._hidden_layers.discard(layer)
        else:
            self._hidden_layers.add(layer)
        self._update_path_visibility()

    def add_category_filter(
        self, label: str, categories: tuple[str, ...], selected: tuple[str, ...]
    ) -> QWidget:
        """Add a multiple-selection dropdown that shows paths by category.

        The dropdown lists ``"All"`` and then each category. Checking "All"
        selects every category and unchecking it clears them; "All" is checked
        whenever every category is. Paths with no category are always shown.

        Parameters
        ----------
        label : str
            Text before the dropdown.
        categories : tuple[str, ...]
            Categories in dropdown order, as passed to :meth:`add_path`.
        selected : tuple[str, ...]
            Categories selected at first.

        Returns
        -------
        QWidget
            The control added to the row (see :meth:`add_control`).
        """
        button: QToolButton = QToolButton()
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        button.setStyleSheet("QToolButton { padding-right: 14px; }")  # menu arrow
        menu: QMenu = QMenu(button)
        boxes: dict[str, QCheckBox] = {}
        for name in ("All", *categories):
            # A checkbox in the menu keeps the menu open while choosing.
            box: QCheckBox = QCheckBox(name)
            box.setStyleSheet("QCheckBox { padding: 2px 8px; }")
            action: QWidgetAction = QWidgetAction(menu)
            action.setDefaultWidget(box)
            menu.addAction(action)
            boxes[name] = box
        button.setMenu(menu)

        def apply() -> None:
            chosen: list[str] = [name for name in categories if boxes[name].isChecked()]
            boxes["All"].blockSignals(True)
            boxes["All"].setChecked(len(chosen) == len(categories))
            boxes["All"].blockSignals(False)
            if len(chosen) == len(categories):
                text: str = "All"
            elif len(chosen) > MAX_FILTER_NAMES:
                text = f"{len(chosen)} {label.lower()}"
            else:
                text = ", ".join(chosen) or "None"
            button.setText(text)
            self._selected_categories = set(chosen)
            self._update_path_visibility()

        def set_all(checked: bool) -> None:
            for name in categories:
                boxes[name].blockSignals(True)
                boxes[name].setChecked(checked)
                boxes[name].blockSignals(False)
            apply()

        for name in categories:
            boxes[name].setChecked(name in selected)
            boxes[name].toggled.connect(lambda _checked: apply())
        boxes["All"].toggled.connect(set_all)
        group: QWidget = self.add_control(label, button)
        apply()
        return group

    # Whether paths of a layer and category are shown (and so get tips).
    def _path_shown(self, layer: str, category: str) -> bool:
        return layer not in self._hidden_layers and (
            self._selected_categories is None
            or not category
            or category in self._selected_categories
        )

    # Apply layer and category visibility to path curves and start and end markers.
    def _update_path_visibility(self) -> None:
        for (layer, category), curves in self._group_curves.items():
            shown: bool = self._path_shown(layer, category)
            for curve in curves:
                curve.setVisible(shown)
            self._group_ends[layer, category].setVisible(shown)

    def set_night_shading(self, when: datetime.datetime | None) -> None:
        """Shade the night side of the Earth at a time, or remove the shading.

        The shading is light gray, fading in through civil twilight (sun 0 to
        :data:`TWILIGHT_DEG` degrees below the horizon), so the sunrise and
        sunset lines lie at its daylight edge.

        Parameters
        ----------
        when : datetime.datetime or None
            UTC time to shade for, or None to hide the shading.
        """
        if when is None:
            if self._night is not None:
                self._night.setVisible(False)
            return
        half: float = FULL_GLOBE_KM / 2.0  # the antipode is half away
        centers: np.ndarray = -half + (np.arange(NIGHT_SHADE_PIXELS) + 0.5) * (
            2.0 * half / NIGHT_SHADE_PIXELS
        )
        x, y = np.meshgrid(centers, centers, indexing="ij")  # [x index, y index]
        lat, lon = _aeqd_inverse(x, y, self.center)
        sun_lat, sun_lon = np.radians(subsolar_point(when))
        sin_elevation: np.ndarray = np.sin(lat) * np.sin(sun_lat) + np.cos(
            lat
        ) * np.cos(sun_lat) * np.cos(lon - sun_lon)
        with np.errstate(invalid="ignore"):
            elevation: np.ndarray = np.degrees(np.arcsin(sin_elevation))
        darkness: np.ndarray = np.nan_to_num(
            np.clip(-elevation / TWILIGHT_DEG, 0.0, 1.0)
        )
        rgba: np.ndarray = np.zeros(
            (NIGHT_SHADE_PIXELS, NIGHT_SHADE_PIXELS, 4), np.uint8
        )
        rgba[..., :3] = NIGHT_SHADE_RGB
        rgba[..., 3] = (darkness * NIGHT_SHADE_ALPHA).astype(np.uint8)
        if self._night is None:
            self._night = pg.ImageItem(axisOrder="col-major")
            self._night.setParentItem(self._frame)
            self._night.setZValue(NIGHT_SHADE_Z)
        self._night.setImage(rgba, autoLevels=False)
        self._night.setRect(QRectF(-half, -half, 2.0 * half, 2.0 * half))
        self._night.setVisible(True)

    def set_range_circle(self, radius_km: float | None) -> None:
        """Draw a filled circle of a radius around the map center, or remove it.

        On the azimuthal-equidistant projection, the circle is exactly the
        set of points ``radius_km`` from the center.

        Parameters
        ----------
        radius_km : float or None
            Circle radius in kilometers; None or 0 hides the circle.
        """
        if not radius_km:
            if self._range_circle is not None:
                self._range_circle.setVisible(False)
            return
        if self._range_circle is None:
            self._range_circle = QGraphicsEllipseItem()
            self._range_circle.setBrush(QBrush(QColor(*RANGE_FILL_RGBA)))
            self._range_circle.setPen(pg.mkPen(RANGE_EDGE_COLOR, width=1))
            self._range_circle.setParentItem(self._frame)
            self._range_circle.setZValue(RANGE_CIRCLE_Z)
        self._range_circle.setRect(
            QRectF(-radius_km, -radius_km, 2.0 * radius_km, 2.0 * radius_km)
        )
        self._range_circle.setVisible(True)

    def clear_paths(self) -> None:
        """Remove every path and its markers added with :meth:`add_path`.

        Layer visibility and category selections are kept.
        """
        self._remove_items(
            [curve for curves in self._group_curves.values() for curve in curves]
            + list(self._group_ends.values())
        )
        self._paths.clear()
        self._group_curves.clear()
        self._group_ends.clear()
        self._tip.hide()

    def add_path(
        self,
        points: list[tuple[float, float]],
        color: str,
        width: float = 0.5,
        marker_size: float = 3.0,
        tip: str = "",
        z_value: float = 10.0,
        layer: str = "",
        category: str = "",
        open_end: bool = False,
        key: str = "",
    ) -> None:
        """Draw a path with a triangle at its start and a circle at its end.

        Parameters
        ----------
        points : list[tuple[float, float]]
            (latitude, longitude) points along the path, in degrees, from
            start to end (e.g. from :func:`get_propagation.path_points`).
        color : str
            Line and marker color.
        width : float
            Line width in pixels.
        marker_size : float
            Size of the start (triangle) and end (circle) markers, in pixels.
        tip : str
            Text shown when the path is clicked.
        z_value : float
            Stacking order; paths with a higher value are drawn on top.
        layer : str
            Layer the path belongs to (see :meth:`add_layer_toggle`).
        category : str
            Category of the path (see :meth:`add_category_filter`).
        open_end : bool
            Draw the end circle unfilled and :data:`OPEN_END_SCALE` times
            larger (e.g. an approximate end location).
        key : str
            Identifier emitted by :attr:`paths_command_clicked` (e.g. the DX
            callsign); empty for none.
        """
        lat_lon: np.ndarray = np.asarray(points, dtype=float)
        x, y = _split_at_jumps(*aeqd_project(lat_lon[:, 0], lat_lon[:, 1], self.center))
        curve = pg.PlotCurveItem(
            x, y, pen=pg.mkPen(color, width=width), connect="finite", antialias=True
        )
        curve.setParentItem(self._frame)
        curve.setZValue(z_value)
        group: tuple[str, str] = (layer, category)
        shown: bool = self._path_shown(layer, category)
        curve.setVisible(shown)
        self._group_curves.setdefault(group, []).append(curve)
        if group not in self._group_ends:
            ends = pg.ScatterPlotItem(pxMode=True)
            ends.setParentItem(self._frame)
            ends.setZValue(30)
            ends.setVisible(shown)
            self._group_ends[group] = ends
        # Per-point lists: a single size/brush/pen would become the default of
        # the whole scatter item, recoloring every marker already in the group.
        self._group_ends[group].addPoints(
            [x[0], x[-1]],
            [y[0], y[-1]],
            size=[
                marker_size,
                marker_size * OPEN_END_SCALE if open_end else marker_size,
            ],
            symbol=[START_SYMBOL, END_SYMBOL],
            brush=[
                pg.mkBrush(color),
                pg.mkBrush(None) if open_end else pg.mkBrush(color),
            ],
            pen=[pg.mkPen(color)] * 2,
        )
        self._paths.append((x, y, tip, layer, category, key))

    # Left click: show the tips of the shown paths near the click, or hide
    # the tip if there are none; command-click (Ctrl elsewhere): emit the
    # keys of those paths instead.
    def _on_map_clicked(self, event: MouseClickEvent) -> None:
        view: pg.ViewBox = self.plot_widget.getViewBox()
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._tip.hide()
        if not view.sceneBoundingRect().contains(event.scenePos()):
            return
        point = view.mapSceneToView(event.scenePos())
        radius: float = PICK_RADIUS_PX * view.viewPixelSize()[0]
        picked: list[tuple[str, str]] = [
            (tip, key)
            for x, y, tip, layer, category, key in self._paths
            if self._path_shown(layer, category)
            and _distance_to_line(x, y, point.x(), point.y()) <= radius
        ]
        click: QPoint = self.plot_widget.mapFromScene(event.scenePos())
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            keys: list[str] = list(dict.fromkeys(key for _, key in picked if key))
            if keys:
                self.paths_command_clicked.emit(keys, click)
        elif picked:
            self._show_tip([tip for tip, _ in picked], click)

    def _show_tip(self, tips: list[str], click: QPoint) -> None:
        # Show the tips near the click point, kept inside the map.
        if len(tips) > self.max_tips:
            tips = tips[: self.max_tips] + [f"... {len(tips) - self.max_tips} more"]
        self._tip.setText("\n".join(tips))
        self._tip.adjustSize()
        area = self.plot_widget.viewport().rect()
        tip_x: int = min(
            click.x() + TIP_OFFSET_PX, area.width() - self._tip.width() - 2
        )
        tip_y: int = click.y() + TIP_OFFSET_PX
        if tip_y + self._tip.height() > area.height():
            tip_y = click.y() - TIP_OFFSET_PX - self._tip.height()
        self._tip.move(max(tip_x, 2), max(tip_y, 2))
        self._tip.raise_()
        self._tip.show()
        self._tip_timer.start(self.tip_show_ms)
