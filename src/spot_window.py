"""Spot table widget and supporting helpers for DX Spotter.

The central UI component is :class:`SpotTable`, a ``QWidget`` wrapping a
``QTableWidget`` that displays incoming DX spots from PSK Reporter and WSJT-X,
colors rows by DXCC award status, and provides right-click QSO-detail context
menus.

Module-level constants
----------------------
COLUMNS : list[str]
    Ordered list of column header strings for the spot table.
SPOT_AGE_COL, QSL_COL, CALL_COL, DX_GRID_COL, LOTW_COL : int
    Pre-computed column indices for the Age, QSL, DX Call, DX Grid, and LoTW
    ("L") columns.
AWARD_COLORS : dict[str, tuple[str, str]]
    Maps award status → ``(background_hex, foreground_hex)`` color pairs.
_US_CANADA_AK_HI_DXCC : frozenset[int]
    ADIF DXCC entity numbers for mainland US (291), Canada (1), Alaska (6),
    and Hawaii (110) — the entities shown by the ``'us_canada'`` display
    filter.
_MAINLAND_US_DXCC : int
    ADIF DXCC entity number for mainland US (291), excluded by the
    ``'dxcc_only'`` display filter.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import math
import os
import re
import time
from typing import TYPE_CHECKING

from pyhamtools.locator import calculate_distance as qth_distance
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QMenu, QTableWidget, QTableWidgetItem, QAbstractItemView,
)
from PyQt6.QtCore import QPoint, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontDatabase, QIcon, QPixmap

from call_grids import DX_GRIDS
import fcc_db
import lotw_users
from wsjtx_listener import NOT_GRIDS

if TYPE_CHECKING:
    from adif_log import ADIFLog


COLUMNS = ["DX Call", "SNR", "Entity", "DX Grid", "Time", "L", "Spot Age",
           "dHz", "Dist", "Mode", "Band", "Src", "Reporter", "Rptr Grid",
           "Range", "QSL"]

# DXCC entity numbers shown by the 'us_canada' filter: Canada, mainland US,
# Alaska, and Hawaii.
_US_CANADA_AK_HI_DXCC: frozenset[int] = frozenset({1, 6, 110, 291})

# DXCC entity number excluded by the 'dxcc_only' filter: mainland US only.
_MAINLAND_US_DXCC: int = 291

SPOT_AGE_COL = COLUMNS.index("Spot Age")
QSL_COL      = COLUMNS.index("QSL")
CALL_COL     = COLUMNS.index("DX Call")
DX_GRID_COL  = COLUMNS.index("DX Grid")
ENTITY_COL   = COLUMNS.index("Entity")
REPORTER_COL = COLUMNS.index("Reporter")
RPTR_GRID_COL = COLUMNS.index("Rptr Grid")
TIME_COL     = COLUMNS.index("Time")
SNR_COL      = COLUMNS.index("SNR")
LOTW_COL     = COLUMNS.index("L")

# Separate role for the spot-action dict on CALL_COL (avoids collision with
# the dxcc/band/mode dict stored in UserRole on the same cell).
_SPOT_ROLE = Qt.ItemDataRole.UserRole + 1

# Source abbreviations shown in the Src column.
_SRC_ABBR: dict[str, str] = {
    'psk': 'P', 'wsjt': 'W', 'wspr': 'R', 'wsprlive': 'H',
    'telnet1': 'T1', 'telnet2': 'T2', 'telnet3': 'T3', 'telnet4': 'T4',
}
# Brightness of a dimmed row (call in a QSO) relative to its normal colors
_DIM_FACTOR: float = 0.75
# Order of the sources in a combined Src label (e.g. "W+P+T1")
_SOURCE_ORDER: tuple[str, ...] = (
    'wsjt', 'wspr', 'wsprlive', 'psk', 'telnet1', 'telnet2', 'telnet3', 'telnet4'
)

# Columns visible in Laptop Mode.
_LAPTOP_COLS: frozenset[str] = frozenset(
    {"DX Call", "SNR", "Entity", "DX Grid", "Time", "L", "Mode", "Src", "Reporter",
     "QSL"}
)

# 3-state award color scheme
# confirmed = gray (already in the log for this award)
# worked    = orange (QSO in log, need confirmation)
# new       = red (never worked, needed for award)
AWARD_COLORS: dict[str, tuple[str, str]] = {
    'confirmed': ("#505050", "#d0d0d0"),
    'worked':    ("#05a995", "#ffffff"),
    'new':       ("#8b0000", "#ffffff"),
    'n/a':       ("#505050", "#808080"),  # same bg as confirmed, dimmer text
    'over100':   ("#C47A65", "#00e0e0"),  # 5BD-only: band already ≥100 confirmed
    'was_new':   ("#ca653a", "#ffff00"),  # WAS: state not yet worked on this band
}

_CRIT_ABBR: dict[str, str] = {
    '5bd':     '5BD',
    'warc':    'WARC',
    'cw':      'CW',
    'mixed':   'Mix',
    'digital': 'Dig',
    'ssb':     'SSB',
    '6m':      '6M',
    'was':     'WAS',
}


def make_app_icon() -> QIcon:
    """Load and return the DX Spotter application icon.

    The source PNG is 1024×1024 px.  Loading it as a single ``QIcon`` tells
    macOS the icon's natural size is 1024 logical points, so the dock shows
    it larger than other icons when the app registers itself at runtime.

    Instead, pre-scale the source into the standard macOS icon sizes and add
    each as a separate pixmap.  Qt builds a multi-representation ``NSImage``
    from these, macOS picks the representation closest to the current dock
    tile size, and the icon appears the same apparent size as every other
    dock icon — identical behavior to a bundle ``.icns`` file.

    Returns
    -------
    QIcon
        Multi-resolution icon for the dock and title bar.
    """
    from PyQt6.QtCore import Qt as _Qt
    path = os.path.join(os.path.dirname(__file__), "icons", "dxspot.png")
    src = QPixmap(path)  # 1024×1024 master
    icon = QIcon()
    for size in (16, 32, 64, 128, 256, 512):
        icon.addPixmap(
            src.scaled(size, size,
                       _Qt.AspectRatioMode.KeepAspectRatio,
                       _Qt.TransformationMode.SmoothTransformation)
        )
    return icon


def is_skimmer_reporter(reporter: str) -> bool:
    """Return whether a reporter callsign belongs to a skimmer.

    Parameters
    ----------
    reporter : str
        Reporter (spotter) callsign as received from the spot source.

    Returns
    -------
    bool
        ``True`` if the callsign ends in ``-#`` (skimmer convention).
    """
    return reporter.strip().endswith("-#")


@dataclass
class DataFilter:
    """Display-time data filters shared by the spot table and the bandmap.

    The filters hide spots without discarding them, so they can be changed
    dynamically.

    Attributes
    ----------
    modes : frozenset of str or None
        Modes to show; ``None`` shows every mode.
    max_range_km : int or None
        Hide spots whose range exceeds this many km; ``None`` or ``0`` shows all.
    decode_filter : str
        WSJT-X decode filter: ``'CQ'``, ``'ALL'`` or ``'ME'``.  Applies to
        WSJT-X spots only.
    show_skimmers : bool
        Show spots whose reporter callsign ends in ``-#``.
    band : str or None
        Band to show (e.g. ``'40m'``); ``None`` shows every band.  Spots of
        other bands are kept, so they reappear when their band is selected
        again.
    """

    modes: frozenset[str] | None = None
    max_range_km: int | None = None
    decode_filter: str = 'CQ'
    show_skimmers: bool = False
    band: str | None = None

    def hides(self, mode: str, range_km: int, reporter: str, source: str,
              kinds: set[str], band: str) -> bool:
        """Return whether a spot with these properties should be hidden.

        Parameters
        ----------
        mode : str
            Spot mode (e.g. ``'FT8'``).
        range_km : int
            Distance in km used by the range filter (``0`` if unknown).
        reporter : str
            Reporter callsign.
        source : str
            Spot source tag (``'psk'``, ``'wsjt'``, ``'telnet1'``, ...).
        kinds : set of str
            WSJT-X message kinds (``'cq'``, ``'me'``, ``'other'``) seen for
            this call.
        band : str
            Spot band (e.g. ``'40m'``).

        Returns
        -------
        bool
            ``True`` if any active filter hides the spot.
        """
        if self.band is not None and band != self.band:
            return True
        if self.modes is not None and mode not in self.modes:
            return True
        if self.max_range_km and range_km > self.max_range_km:
            return True
        if not self.show_skimmers and is_skimmer_reporter(reporter):
            return True
        if source == 'wsjt':
            wanted = {'CQ': 'cq', 'ME': 'me'}.get(self.decode_filter.upper())
            if wanted is not None and wanted not in kinds:
                return True
        return False


def snr_value(rp: str | float) -> float:
    """Return a spot's reported SNR as a number.

    Parameters
    ----------
    rp : str or float
        The spot's ``rp`` field: a signed number string (e.g. ``'+5'``), a
        number, or NaN (a cluster spot without an SNR).

    Returns
    -------
    float
        The SNR in dB, or NaN if the spot has no SNR (or it is not a number,
        e.g. ``'N/A'``).
    """
    try:
        return float(str(rp).replace('+', ''))
    except ValueError:
        return math.nan


def snr_text(rp: str | float) -> str:
    """Return a spot's SNR for display.

    Parameters
    ----------
    rp : str or float
        The spot's ``rp`` field (see :func:`snr_value`).

    Returns
    -------
    str
        ``'<rp> dB'``, or ``''`` if the spot has no SNR.
    """
    return '' if math.isnan(snr_value(rp)) else f"{rp} dB"


def _format_age(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        m, s = divmod(seconds, 60)
        return f"{m}m {s:02d}s"
    h, rem = divmod(seconds, 3600)
    return f"{h}h {rem // 60:02d}m"


# Spot sources whose gridless spots take the call's earlier grid from the
# table (cluster spots carry no grid and no distance).
_GRID_LOOKBACK_SOURCES: frozenset[str] = frozenset({'wsjt', 'psk'})


def _with_earlier_grid(spot: dict, grid: str) -> dict:
    # Copy of a gridless WSJT-X or PSK Reporter spot with the call's earlier
    # grid and the distance from it to the reporter; the spot itself if the
    # earlier grid is empty or invalid.
    if not grid:
        return spot
    try:
        distance: int = int(qth_distance(grid, spot['rl']))
    except (ValueError, KeyError):
        return spot
    return {**spot, 'loc': grid, 'distance': distance}


def _with_grid(spot: dict, grid: str) -> dict:
    # Copy of a gridless spot with a grid from a QRZ lookup, and the distance
    # from it to the reporter when the reporter's grid is known (cluster
    # spots have none and keep their distance).
    try:
        distance: int = int(qth_distance(grid, spot.get('rl', '')))
    except ValueError:
        distance = spot.get('distance', 0)
    return {**spot, 'loc': grid, 'distance': distance}


def _filter_info(spot: dict) -> dict:
    # The data a spot is filtered on (SpotTable._info_is_hidden), also kept
    # in a row's DX Call cell (UserRole) for the spot the row shows.
    return {
        'dxcc': spot.get('dxcc', -1), 'band': spot.get('b', ''),
        'mode': spot.get('md', ''), 'range': spot.get('range', 0),
        'reporter': spot.get('rc', ''), 'source': spot.get('source', ''),
        'kinds': spot.get('kinds', set()),
    }


def select_display_spot(
    spots: dict[str, dict], passes: Callable[[dict], bool],
) -> tuple[dict, list[str]]:
    """Choose the spot a row shows from a call's latest spot per source on a band.

    Parameters
    ----------
    spots : dict[str, dict]
        Latest spot of each source (``'wsjt'``, ``'psk'``, ``'telnet1'``,
        ...) for one call on one band; not empty.
    passes : callable
        Returns whether the current filters show a spot.

    Returns
    -------
    spot : dict
        The newest spot that passes the filters; the newest spot overall if
        none passes.
    sources : list of str
        The sources whose spots pass, WSJT-X first (see
        :data:`_SOURCE_ORDER`); empty if none passes, so the row is hidden.
    """
    passing: list[dict] = [spot for spot in spots.values() if passes(spot)]
    newest: dict = max(passing or spots.values(), key=lambda s: s.get('unix_time', 0.0))
    sources: list[str] = sorted(
        (spot.get('source', '') for spot in passing),
        key=lambda src: _SOURCE_ORDER.index(src) if src in _SOURCE_ORDER else len(_SOURCE_ORDER),
    )
    return newest, sources


def _fmt_date(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d


def _effective_status(status: str, criterion: str, band: str, adif) -> str:
    """For 5BD only: promote 'new' to 'over100' when the band already has ≥100 confirmed."""
    if status == 'new' and criterion == '5bd' and adif is not None:
        if adif.confirmed_5bd_count(band) >= 100:
            return 'over100'
    return status


def _award_qsl_label(status: str, criterion: str, band: str,
                     conf_list: list[dict[str, str]],
                     wkd_list: list[dict[str, str]]) -> str:
    """Build the QSL column text for the given award status and criterion."""
    abbr = _CRIT_ABBR.get(criterion, criterion.upper())
    if criterion == '5bd' and band:
        abbr = f"5BD/{band.lower()}"
    elif criterion == 'warc' and band:
        abbr = f"WARC/{band.lower()}"

    if status == 'confirmed' and conf_list:
        first = conf_list[0]
        n = len(conf_list)
        cnt = f"({n})" if n > 1 else ""
        return f"Conf{cnt}[{abbr}]: {first['call']} {first['band'].lower()}/{first['mode']} {_fmt_date(first['date'])}"
    if status == 'worked' and wkd_list:
        first = wkd_list[0]
        n = len(wkd_list)
        cnt = f"({n})" if n > 1 else ""
        return f"Wkd{cnt}[{abbr}]: {first['call']} {first['band'].lower()}/{first['mode']} {_fmt_date(first['date'])}"
    if status == 'confirmed':
        return f"Conf [{abbr}]"
    if status == 'worked':
        return f"Wkd [{abbr}]"
    if status == 'n/a':
        return f"— [{abbr}]"
    if status == 'over100':
        return f"New &  band>100 [{abbr}]"
    return f"New [{abbr}]"


def _was_qsl_label(status: str, state: str, band: str) -> str:
    """Build the QSL column text for the WAS criterion."""
    abbr = f"WAS/{band.lower()}" if band else "WAS"
    state_part = f": {state}" if state else ""
    if status == 'confirmed':
        return f"Conf [{abbr}]{state_part}"
    if status == 'worked':
        return f"Wkd [{abbr}]{state_part}"
    if status == 'n/a':
        return f"— [{abbr}]"
    return f"New [{abbr}]{state_part}"


class _AgeItem(QTableWidgetItem):
    """Age column item: displays human-readable age, sorts by unix_time stored in UserRole.

    Overrides ``__lt__`` so that Qt's built-in sort compares by Unix timestamp
    (larger timestamp = more recent = smaller displayed age) rather than by the
    human-readable text string.
    """

    def __lt__(self, other: QTableWidgetItem) -> bool:
        my_ts = self.data(Qt.ItemDataRole.UserRole)
        other_ts = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(my_ts, (int, float)) and isinstance(other_ts, (int, float)):
            return my_ts > other_ts   # larger timestamp = more recent = smaller age
        return super().__lt__(other)


class _SnrItem(QTableWidgetItem):
    """SNR column item: displays ``"<snr> dB"``, sorts by the numeric SNR value.

    Overrides ``__lt__`` so Qt's built-in sort compares the signed SNR number
    stored in UserRole rather than the displayed text, which would order values
    lexically (e.g. ``-7`` after ``-17``).
    """

    def __lt__(self, other: QTableWidgetItem) -> bool:
        my_val = self.data(Qt.ItemDataRole.UserRole)
        other_val = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(my_val, (int, float)) and isinstance(other_val, (int, float)):
            return my_val < other_val
        return super().__lt__(other)


class SpotTable(QWidget):
    """Scrollable spot table designed to be embedded in a DockArea dock.

    Spots arrive via :meth:`add_spot` (called from the Qt main thread through
    the :attr:`~main_window.MainWindow.new_spot` signal) and are buffered in
    ``_pending_spots``.  A 1 s :class:`~PyQt6.QtCore.QTimer` flushes the
    buffer in batch, keeping the most recent spot of each source for each
    (call, band); one row per (call, band) shows the newest spot that passes
    the filters (:func:`select_display_spot`).

    A separate 15 s timer updates the Age column and removes rows that have
    exceeded ``_max_age_secs``.

    Each row is colored according to the active DXCC award criterion and the
    spot's mode, using the :data:`AWARD_COLORS` palette.  When the criterion
    or ADIF log changes, :meth:`set_criterion` and :meth:`set_adif_log` trigger
    a full re-style pass.

    Signals
    -------
    spot_activated : pyqtSignal(dict)
        Emitted when the user double-clicks a spot row.  The dict contains
        the spot-action fields stored in ``_SPOT_ROLE`` on the DX Call cell.
    filter_changed : pyqtSignal()
        Emitted after the rows are re-filtered for a new display filter, data
        filter or award criterion (see :meth:`spot_is_hidden`).
    snr_history_requested : pyqtSignal(str, str, QPoint)
        Emitted with ``(call, band, global_pos)`` on a right-click on an SNR
        or Spot Age cell, to plot the row's SNR history at that point.
    call_info_requested : pyqtSignal(str, QPoint)
        Emitted with ``(call, global_pos)`` on a right-click on a DX Call
        cell, to show the call's QRZ record and LoTW status at that point.
    """

    spot_activated = pyqtSignal(dict)        # double-click on a row → DXSpotter
    filter_changed = pyqtSignal()            # rows re-filtered → grayline map
    # right-click on SNR / Spot Age → SNR history plot (call, band, global pos)
    snr_history_requested = pyqtSignal(str, str, QPoint)
    # right-click on DX Call → QRZ / LoTW popup (call, global pos)
    call_info_requested = pyqtSignal(str, QPoint)

    _MODE_SORT: dict[str, int] = {"CW": 0, "SSB": 1, "FT4": 2, "FT8": 3, "FT2": 4}

    def __init__(self, parent: QWidget | None = None) -> None:
        """Create the spot table widget and start internal timers.

        Parameters
        ----------
        parent : QWidget or None, optional
            Optional Qt parent widget.
        """
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.verticalHeader().setVisible(False)  # type: ignore[union-attr]
        self.table.horizontalHeader().setStretchLastSection(True)  # type: ignore[union-attr]
        lotw_header = self.table.horizontalHeaderItem(LOTW_COL)
        if lotw_header is not None:
            lotw_header.setToolTip("L = LoTW user with an upload within the cutoff "
                                   "(Settings → Databases)")

        fixed_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fixed_font.setPointSize(12)
        self.table.setFont(fixed_font)
        self._fixed_font = fixed_font

        italic_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        italic_font.setPointSize(12)
        italic_font.setItalic(True)
        self._italic_font = italic_font

        bold_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        bold_font.setPointSize(12)
        bold_font.setBold(True)
        self._bold_font = bold_font

        bold_italic_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        bold_italic_font.setPointSize(12)
        bold_italic_font.setBold(True)
        bold_italic_font.setItalic(True)
        self._bold_italic_font = bold_italic_font

        self.table.setSortingEnabled(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.itemDoubleClicked.connect(self._on_double_click)
        layout.addWidget(self.table)

        age_timer = QTimer(self)
        age_timer.timeout.connect(self._update_ages)
        age_timer.start(15_000)

        self._pending_spots: list[dict] = []
        # (call, band) -> source -> latest spot of that source; one row per
        # key shows the spot chosen by select_display_spot
        self._spots: dict[tuple[str, str], dict[str, dict]] = {}
        batch_timer = QTimer(self)
        batch_timer.timeout.connect(self._flush_pending)
        batch_timer.start(1000)

        self._adif_log: ADIFLog | None = None
        self._criterion: str = 'mixed'
        self._display_filter: str = 'all'
        self._dimmed_calls: set[str] = set()
        self._selected_call: str = ''
        self._max_age_secs: int = 30 * 60  # 0 = no expiry
        self._laptop_mode: bool = False
        self._time_hidden: bool = False
        self._lotw_cutoff_days: int = 365  # 0 = any LoTW upload
        self._data_filter: DataFilter = DataFilter()

    # -- public interface -----------------------------------------------------

    def add_spot(self, spot: dict) -> None:
        """Queue a spot for the next batch-flush cycle.

        This method is called from the Qt main thread via the
        :attr:`~main_window.MainWindow.new_spot` signal.  The spot is not
        inserted into the table immediately; it is appended to
        ``_pending_spots`` and processed by :meth:`_flush_pending` every second.

        Parameters
        ----------
        spot : dict
            Spot payload dict (see module docstring for key descriptions).
        """
        self._pending_spots.append(spot)

    def clear(self) -> None:
        """Remove all rows from the table and reset transient state."""
        self._pending_spots.clear()
        self._spots.clear()
        self._dimmed_calls.clear()
        self._selected_call = ''
        self.table.setRowCount(0)

    def dim_call(self, call: str) -> None:
        """Dim all rows for this callsign (call entered a QSO, no longer actively CQ-ing)."""
        if call in self._dimmed_calls:
            return
        self._dimmed_calls.add(call)
        if call == self._selected_call:
            self._selected_call = ''
        for row in range(self.table.rowCount()):
            item = self.table.item(row, CALL_COL)
            if item is None or item.text() != call:
                continue
            self._set_row_font(row, bold=False)
            self._dim_row(row)

    def _dim_row(self, row: int) -> None:
        # Darken the row's background and text colors by _DIM_FACTOR (call in
        # a QSO).
        for col in range(self.table.columnCount()):
            cell = self.table.item(row, col)
            if cell is None:
                continue
            for color, setter in (
                (cell.background().color(), cell.setBackground),
                (cell.foreground().color(), cell.setForeground),
            ):
                setter(QColor(int(color.red() * _DIM_FACTOR),
                              int(color.green() * _DIM_FACTOR),
                              int(color.blue() * _DIM_FACTOR)))

    def undim_call(self, call: str) -> None:
        """Restore full award colors for a callsign that has returned to calling CQ."""
        self._dimmed_calls.discard(call)
        adif = self._adif_log
        criterion = self._criterion
        for row in range(self.table.rowCount()):
            item = self.table.item(row, CALL_COL)
            if item is None or item.text() != call:
                continue
            data = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(data, dict):
                continue
            dxcc = data.get('dxcc', -1)
            band = data.get('band', '')
            mode = data.get('mode', '')
            if adif is not None:
                if criterion == 'was':
                    status = adif.was_status(adif.resolve_was_state(call, dxcc), band)
                elif adif.mode_matches_criterion(mode, criterion):
                    status = _effective_status(adif.award_status(dxcc, band, criterion),
                                               criterion, band, adif)
                else:
                    status = 'n/a'
            else:
                status = 'new'
            color_key = 'was_new' if criterion == 'was' and status == 'new' else status
            bg_hex, fg_hex = AWARD_COLORS.get(color_key, AWARD_COLORS['new'])
            bg = QColor(bg_hex)
            fg = QColor(fg_hex)
            for col in range(self.table.columnCount()):
                cell = self.table.item(row, col)
                if cell is not None:
                    cell.setBackground(bg)
                    cell.setForeground(fg)

    def update_snr(self, call: str, band: str, snr: int) -> None:
        """Record the latest WSJT-X SNR report of a call on a band.

        Repeat WSJT-X decodes within the reshow interval are not added as
        spots, so without this the call's WSJT-X spot (and its row's SNR,
        and the grayline map, which reads the row) would keep the SNR of the
        first decode.  Nothing changes if the call has no WSJT-X spot on the
        band.

        Parameters
        ----------
        call : str
            Callsign of the decoded station.
        band : str
            Band of the decode (e.g. ``'20m'``).
        snr : int
            Decoded signal-to-noise ratio in dB.
        """
        key: tuple[str, str] = (call, band)
        wsjt_spot: dict | None = self._spots.get(key, {}).get('wsjt')
        if wsjt_spot is None:
            return
        wsjt_spot['rp'] = f"{snr:+d}"  # the stored copy, not a shared dict
        row: int = self._find_row(key)
        if row >= 0:
            with self._frozen():  # so the row does not move
                self._refill_row(row, key)

    def table_spots(self) -> list[dict]:
        """Return the spots in all rows, including those hidden by the filters.

        Returns
        -------
        list of dict
            One dict per row, top to bottom: the spot-action fields
            (``call``, ``md``, ``b``, ``unix_time``, ``rp``, ``loc``,
            ``source``, ...) plus ``rc`` (reporter callsign), ``rl``
            (reporter grid, empty if unknown), ``color`` (the row's
            background color as ``'#rrggbb'``, including dimming) and
            ``row_info`` (the row's filter data, for :meth:`spot_is_hidden`).
        """
        spots: list[dict] = []
        for row in range(self.table.rowCount()):
            call_item = self.table.item(row, CALL_COL)
            grid_item = self.table.item(row, RPTR_GRID_COL)
            if call_item is None:
                continue
            spot = call_item.data(_SPOT_ROLE)
            info = call_item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(spot, dict) or not isinstance(info, dict):
                continue
            spots.append({
                **spot,
                'rc': info.get('reporter', ''),
                'rl': grid_item.text() if grid_item is not None else '',
                'color': call_item.background().color().name(),
                'row_info': info,
            })
        return spots

    def saved_spots(self) -> list[dict]:
        """Return the spots of all rows (every band) for saving.

        Returns
        -------
        list of dict
            The latest spot of each source for each call and band (as given
            to :meth:`add_spot`, a WSJT-X spot with the message ``kinds``
            seen for the call); pass them to :meth:`restore_spots` to rebuild
            the rows.
        """
        return [spot for spots in self._spots.values() for spot in spots.values()]

    def restore_spots(self, spots: list[dict]) -> None:
        """Queue saved spots (see :meth:`saved_spots`) to rebuild their rows.

        Spots older than the maximum spot age are dropped at the next
        batch flush, as for new spots.

        Parameters
        ----------
        spots : list of dict
            Saved spot dicts.
        """
        self._pending_spots.extend(spots)

    def apply_qrz_grid(self, call: str, grid: str) -> bool:
        """Give a call's spots a grid found by a QRZ lookup, if none has a grid.

        The grid is applied only when no stored spot of the call (on any
        band) has a grid from the spot itself or from WSJT-X; the call's
        rows are then redrawn with it.

        Parameters
        ----------
        call : str
            Callsign as shown in the table.
        grid : str
            Maidenhead locator from QRZ.

        Returns
        -------
        bool
            ``True`` if the grid was applied (the call has spots and none
            had a grid).
        """
        keys: list[tuple[str, str]] = [key for key in self._spots if key[0] == call]
        if not keys or any(
            spot.get('loc') for key in keys for spot in self._spots[key].values()
        ):
            return False
        with self._frozen():
            for key in keys:
                self._spots[key] = {
                    src: _with_grid(spot, grid) for src, spot in self._spots[key].items()
                }
                row: int = self._find_row(key)
                if row >= 0:
                    self._refill_row(row, key)
        return True

    def table_state(self) -> dict[str, str]:
        """Return a summary of the table's state, for the error log.

        Call from the Qt main thread only.

        Returns
        -------
        dict[str, str]
            Label -> value: row counts, stored and pending spots, whether
            repaints and sorting are on, and the display settings.
        """
        rows: int = self.table.rowCount()
        hidden: int = sum(1 for row in range(rows) if self.table.isRowHidden(row))
        return {
            'table': (
                f"rows={rows} hidden={hidden} stored={len(self._spots)} "
                f"pending={len(self._pending_spots)} "
                f"updates={self.table.updatesEnabled()} "
                f"sorting={self.table.isSortingEnabled()}"
            ),
            'display': (
                f"filter={self._display_filter} max_age={self._max_age_secs // 60} min "
                f"data_filter={self._data_filter}"
            ),
        }

    def spot_is_hidden(self, spot: dict) -> bool:
        """Return whether the current filters would hide a spot's row.

        Parameters
        ----------
        spot : dict
            A spot from :meth:`table_spots` (its ``call`` and ``row_info``
            are used), possibly from a row that has since been removed.

        Returns
        -------
        bool
            True if the display filter, data filter or award criterion
            hides the row.
        """
        return self._info_is_hidden(spot['call'], spot.get('row_info', {}))

    def set_adif_log(self, adif_log: 'ADIFLog | None') -> None:
        """Replace the contact log used for award-status coloring.

        Parameters
        ----------
        adif_log : ADIFLog or None
            New log instance, or ``None`` to clear (all spots colored as
            ``'new'``).  Call :meth:`set_criterion` after this to trigger a
            re-style pass.
        """
        self._adif_log = adif_log

    def set_criterion(self, criterion: str) -> None:
        """Set the active award criterion and restyle all visible rows.

        Also re-applies the display filter because the ``'unconfirmed'``
        filter depends on the current criterion.

        Parameters
        ----------
        criterion : str
            Award criterion key (see :meth:`~adif_log.ADIFLog.award_status`).
        """
        self._criterion = criterion
        self._restyle_all()
        self._apply_display_filter()  # 'unconfirmed' depends on criterion

    def set_max_age(self, minutes: int) -> None:
        """Set the maximum spot age; older rows are removed on the next timer tick.

        Parameters
        ----------
        minutes : int
            Spots older than this many minutes are expired.  ``0`` disables
            expiry (rows are kept indefinitely).
        """
        self._max_age_secs = minutes * 60
        self._update_ages()

    def set_data_filter(self, data_filter: DataFilter) -> None:
        """Apply the data filters (mode, range, decode, skimmer) to the shown rows.

        Rows are hidden or shown in place; no spots are discarded.

        Parameters
        ----------
        data_filter : DataFilter
            The new filter settings.
        """
        self._data_filter = data_filter
        self._apply_display_filter()

    def set_display_filter(self, filter_str: str) -> None:
        """Apply a row-visibility filter to the spot table.

        Parameters
        ----------
        filter_str : str
            One of ``'all'`` (no filtering), ``'dxcc_only'`` (hide US/Canada
            entities), or ``'unconfirmed'`` (hide confirmed-DXCC rows).
        """
        self._display_filter = filter_str
        self._apply_display_filter()

    def set_laptop_mode(self, enabled: bool) -> None:
        """Toggle laptop mode: show only essential columns and abbreviated timestamps.

        Parameters
        ----------
        enabled : bool
            When ``True``, hides non-essential columns and displays only the
            ``HH:MM:SS`` portion of each spot timestamp.  When ``False``,
            restores all columns and full timestamps.
        """
        self._laptop_mode = enabled
        for r in range(self.table.rowCount()):
            item = self.table.item(r, TIME_COL)
            if item is not None:
                full_ts: str = item.data(Qt.ItemDataRole.UserRole) or item.text()
                item.setText(full_ts[-8:] if enabled else full_ts)
        self._apply_column_visibility()

    def set_time_column_hidden(self, hidden: bool) -> None:
        """Hide or show the Time column (the Spot Age column stays).

        Parameters
        ----------
        hidden : bool
            When ``True``, the Time column is hidden, also in laptop mode.
        """
        self._time_hidden = hidden
        self._apply_column_visibility()

    def set_lotw_cutoff(self, days: int) -> None:
        """Set the LoTW upload cutoff for the "L" column and refresh the column.

        Parameters
        ----------
        days : int
            A row shows "L" when its call uploaded to LoTW within this many
            days; ``0`` accepts any upload.
        """
        self._lotw_cutoff_days = days
        self.refresh_lotw()

    def refresh_lotw(self) -> None:
        """Recompute the "L" (LoTW user) column of every row.

        Call after the LoTW user list has been (re)loaded; see
        :func:`lotw_users.load_lotw_users`.
        """
        for row in range(self.table.rowCount()):
            call_item = self.table.item(row, CALL_COL)
            lotw_item = self.table.item(row, LOTW_COL)
            if call_item is not None and lotw_item is not None:
                lotw_item.setText(self._lotw_text(call_item.text()))

    def _lotw_text(self, call: str) -> str:
        # "L" for a LoTW user with an upload within the cutoff, else empty.
        return "L" if lotw_users.uploaded_within(call, self._lotw_cutoff_days) else ""

    def _apply_column_visibility(self) -> None:
        # Hide the columns not shown in laptop mode, and the Time column when
        # the "hide Time column" setting is on.
        for i, name in enumerate(COLUMNS):
            hidden: bool = (self._laptop_mode and name not in _LAPTOP_COLS) or (
                self._time_hidden and i == TIME_COL
            )
            self.table.setColumnHidden(i, hidden)
        self.table.resizeColumnsToContents()

    def _apply_display_filter(self) -> None:
        # Re-choose each row's spot for the new filters (a hidden spot may
        # now show, or the shown one be hidden), then notify the map.
        with self._frozen():
            for row in range(self.table.rowCount()):
                key: tuple[str, str] | None = self._row_key(row)
                if key in self._spots:
                    self._refill_row(row, key)
        self.filter_changed.emit()

    @contextmanager
    def _frozen(self) -> Iterator[None]:
        # Turn off sorting and repaints for a batch of row edits, and always
        # turn them back on: pyqtgraph's excepthook lets a slot that raises
        # return normally, which would otherwise leave the table unpainted
        # (stale) for the rest of the session.
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        try:
            yield
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.setSortingEnabled(True)

    def _spot_passes(self, spot: dict) -> bool:
        # Whether the current filters show a spot.
        return not self._info_is_hidden(spot['call'], _filter_info(spot))

    def _info_is_hidden(self, call: str, data: dict) -> bool:
        # Filter test on a row's UserRole data dict (dxcc, band, mode, range,
        # reporter, source, kinds) and its callsign.
        if self._data_filter.hides(
            data.get('mode', ''), data.get('range', 0), data.get('reporter', ''),
            data.get('source', ''), data.get('kinds', set()), data.get('band', ''),
        ):
            return True
        if self._display_filter == 'all':
            return False
        dxcc = data.get('dxcc', -1)
        band = data.get('band', '')
        mode = data.get('mode', '')
        if self._display_filter == 'us_canada':
            return dxcc not in _US_CANADA_AK_HI_DXCC
        if self._display_filter == 'dxcc_only':
            return dxcc == _MAINLAND_US_DXCC
        if self._display_filter == 'unconfirmed':
            adif = self._adif_log
            if adif is None:
                return False
            if self._criterion == 'was':
                status = adif.was_status(adif.resolve_was_state(call, dxcc), band)
            elif adif.mode_matches_criterion(mode, self._criterion):
                status = adif.award_status(dxcc, band, self._criterion)
            else:
                status = 'n/a'
            return status == 'confirmed'
        return False

    # -- private: batch flush -------------------------------------------------

    def _flush_pending(self) -> None:
        if not self._pending_spots:
            return
        now = time.time()
        spots, self._pending_spots = self._pending_spots, []
        if self._max_age_secs > 0:
            spots = [s for s in spots
                     if now - s.get('unix_time', now) <= self._max_age_secs]
        # Store oldest first, so each source keeps its most recently heard
        # spot even when a batch arrives out of order.
        keys: set[tuple[str, str]] = set()
        for spot in sorted(spots, key=lambda s: s.get('unix_time', 0.0)):
            key: tuple[str, str] | None = self._store_spot(spot)
            if key is not None:
                keys.add(key)
        if not keys:
            return
        with self._frozen():  # re-enabling sorting may reorder rows
            for key in keys:
                # Move the call's row on this band to the top (rows of the call
                # on other bands are separate)
                row: int = self._find_row(key)
                if row >= 0:
                    self.table.removeRow(row)
                self.table.insertRow(0)
                self._refill_row(0, key)
        self.table.resizeColumnsToContents()
        self.table.scrollToTop()

    def _store_spot(self, spot: dict) -> tuple[str, str] | None:
        # Keep the spot as its source's latest for the call and band; return
        # the (call, band) key, or None if that source has a newer spot.  A
        # message token such as RR73 reported as the DX grid is not a
        # location; a WSJT-X or PSK Reporter spot without a grid (e.g.
        # "... RR73") takes the grid the call reported earlier on the band.
        # A WSJT-X spot accumulates the message kinds seen for the call.
        key: tuple[str, str] = (spot['call'], spot.get('b', ''))
        stored: dict[str, dict] = self._spots.setdefault(key, {})
        src: str = spot.get('source', 'psk')
        previous: dict | None = stored.get(src)
        if previous is not None and previous.get('unix_time', 0.0) > spot.get('unix_time', 0.0):
            return None
        if spot['loc'].upper() in NOT_GRIDS:
            spot = {**spot, 'loc': '', 'distance': 0}
        if src in _GRID_LOOKBACK_SOURCES and not spot['loc']:
            earlier: str = next((s['loc'] for s in stored.values() if s.get('loc')), '')
            spot = _with_earlier_grid(spot, earlier[:6])
        if not spot['loc']:
            qrz_grid: str | None = DX_GRIDS.grid(spot['call'], exact=True)
            if qrz_grid:
                spot = _with_grid(spot, qrz_grid)
        kinds: set[str] = set(spot.get('kinds', ()))
        if src == 'wsjt':
            if previous is not None:
                kinds |= previous.get('kinds', set())
            if spot.get('wsjt_kind'):
                kinds.add(spot['wsjt_kind'])
        stored[src] = {**spot, 'kinds': kinds}  # a copy: the dict is shared with the bandmap
        return key

    def _row_key(self, row: int) -> tuple[str, str] | None:
        # (call, band) of a row, or None for an empty row.
        call_item = self.table.item(row, CALL_COL)
        info = call_item.data(Qt.ItemDataRole.UserRole) if call_item is not None else None
        if not isinstance(info, dict):
            return None
        return call_item.text(), info.get('band', '')

    def _find_row(self, key: tuple[str, str]) -> int:
        # Row of a (call, band) key, or -1.
        for row in range(self.table.rowCount()):
            if self._row_key(row) == key:
                return row
        return -1

    def _refill_row(self, row: int, key: tuple[str, str]) -> None:
        # Show the key's chosen spot (select_display_spot) in a row, hidden
        # when no spot passes the filters.  Sorting must be off.
        spots: dict[str, dict] = self._spots[key]
        spot, sources = select_display_spot(spots, self._spot_passes)
        self._fill_row(row, spot, sources, spots.get('wsjt'))
        self.table.setRowHidden(row, not sources)

    def _fill_row(
        self, row: int, spot: dict, sources: list[str], wsjt_spot: dict | None,
    ) -> None:
        # Fill a row's cells from a spot.  When the call's WSJT-X spot passes
        # the filters along with other sources, Src lists them all (e.g.
        # "W+P+T1") and SNR is the WSJT-X SNR; otherwise both are the
        # spot's own.
        dxcc = spot.get('dxcc', -1)
        band = spot.get('b', '')
        mode = spot.get('md', '')
        call = spot['call']

        adif = self._adif_log
        criterion = self._criterion
        state = ''
        if criterion == 'was':
            conf_list, wkd_list = [], []
            if adif is None:
                status = 'new'
            else:
                state = adif.resolve_was_state(call, dxcc)
                status = adif.was_status(state, band)
        elif adif is not None:
            if adif.mode_matches_criterion(mode, criterion):
                status = _effective_status(adif.award_status(dxcc, band, criterion),
                                           criterion, band, adif)
                conf_list, wkd_list = adif.criterion_qso_details(dxcc, band, criterion)
            else:
                status, conf_list, wkd_list = 'n/a', [], []
        else:
            status, conf_list, wkd_list = 'new', [], []

        color_key = 'was_new' if criterion == 'was' and status == 'new' else status
        bg_hex, fg_hex = AWARD_COLORS.get(color_key, AWARD_COLORS['new'])
        bg = QColor(bg_hex)
        fg = QColor(fg_hex)

        src = spot.get('source', 'psk')
        with_wsjt: bool = 'wsjt' in sources and wsjt_spot is not None
        if with_wsjt and len(sources) > 1:
            src_text = '+'.join(_SRC_ABBR.get(s, s[:1].upper()) for s in sources)
        else:
            src_text = _SRC_ABBR.get(src, src[:1].upper() if src else '?')
        rp = wsjt_spot['rp'] if with_wsjt else spot['rp']
        ts = spot['timestamp']
        range_km = spot.get('range', 0)
        if criterion == 'was':
            qsl_text = _was_qsl_label(status, state, band)
        else:
            qsl_text = _award_qsl_label(status, criterion, band, conf_list, wkd_list)

        # WAS mode: replace Entity with "US <state>" for US stations.
        orig_country = spot['country']
        country_display = orig_country
        if criterion == 'was' and dxcc == 291:
            was_state = state if state else ('?' if '/' in call else '')
            country_display = f"US {was_state}" if was_state else "US"

        values = [
            spot['call'],                                                    # DX Call
            snr_text(rp),                                                    # SNR
            country_display,                                                 # Entity
            spot['loc'][:6],                                                 # DX Grid
            ts[-8:] if self._laptop_mode else ts,                           # Time
            self._lotw_text(call),                                           # L (LoTW)
            _format_age(int(time.time() - spot['unix_time'])),              # Spot Age
            str(spot['freq_offset']),                                        # dHz
            str(spot['distance']),                                           # Dist
            spot['md'],                                                      # Mode
            spot['b'],                                                       # Band
            src_text,                                                        # Src
            spot['rc'],                                                      # Reporter
            spot['rl'][:6],                                                  # Rptr Grid
            f"{range_km}",                                                   # Range
            qsl_text,                                                        # QSL
        ]

        snr_val = snr_value(rp)
        if math.isnan(snr_val):
            snr_val = -math.inf  # no SNR: sorts below every report

        wsjt = src == 'wsjt'
        for col, val in enumerate(values):
            if col == SPOT_AGE_COL:
                item = _AgeItem(val)
            elif col == SNR_COL:
                item = _SnrItem(val)
            else:
                item = QTableWidgetItem(val)
            item.setBackground(bg)
            item.setForeground(fg)
            if wsjt:
                item.setFont(self._italic_font)
            if col == SPOT_AGE_COL:
                item.setData(Qt.ItemDataRole.UserRole, spot['unix_time'])
            elif col == SNR_COL:
                item.setData(Qt.ItemDataRole.UserRole, snr_val)
            elif col == CALL_COL:
                item.setData(Qt.ItemDataRole.UserRole, _filter_info(spot))
            elif col == TIME_COL:
                item.setData(Qt.ItemDataRole.UserRole, ts)
            elif col == ENTITY_COL:
                item.setData(Qt.ItemDataRole.UserRole, orig_country)
            self.table.setItem(row, col, item)

        # store spot-action dict on CALL_COL using _SPOT_ROLE (UserRole is
        # already used for the filter data dict set in the loop above)
        counter_item = self.table.item(row, CALL_COL)
        if counter_item is not None:
            counter_item.setData(_SPOT_ROLE, {
                'call':        spot['call'],
                'md':          mode,
                'b':           spot.get('b', ''),
                'freq_offset': spot.get('freq_offset', 0),
                'abs_freq_hz': spot.get('abs_freq_hz', 0),
                'unix_time':   spot.get('unix_time', 0.0),
                'rp':          spot.get('rp', '0'),
                'msg':         spot.get('msg', ''),
                'delta_t':     spot.get('delta_t', 0.0),
                'loc':         spot.get('loc', ''),
                'source':      src,
            })

        # Re-apply bold if this call is selected, dimming if it is in a QSO
        if call == self._selected_call:
            self._set_row_font(row, bold=True)
        if call in self._dimmed_calls:
            self._dim_row(row)

    # -- single-click: bold selection -----------------------------------------

    def _set_row_font(self, row: int, bold: bool) -> None:
        counter_item = self.table.item(row, CALL_COL)
        is_wsjt = False
        if counter_item is not None:
            data = counter_item.data(_SPOT_ROLE)
            if isinstance(data, dict):
                is_wsjt = data.get('source') == 'wsjt'
        if bold:
            font = self._bold_italic_font if is_wsjt else self._bold_font
        else:
            font = self._italic_font if is_wsjt else self._fixed_font
        for col in range(self.table.columnCount()):
            cell = self.table.item(row, col)
            if cell is not None:
                cell.setFont(font)

    def _on_cell_clicked(self, row: int, _col: int) -> None:
        call_item = self.table.item(row, CALL_COL)
        new_call = call_item.text() if call_item else ''
        if new_call == self._selected_call:
            return
        if self._selected_call:
            for r in range(self.table.rowCount()):
                item = self.table.item(r, CALL_COL)
                if item is not None and item.text() == self._selected_call:
                    self._set_row_font(r, bold=False)  # every band's row
        self._selected_call = new_call
        self._set_row_font(row, bold=True)

    # -- double-click handler -------------------------------------------------

    def _on_double_click(self, item: QTableWidgetItem) -> None:
        counter_item = self.table.item(item.row(), CALL_COL)
        if counter_item is None:
            return
        spot_data = counter_item.data(_SPOT_ROLE)
        if isinstance(spot_data, dict):
            self.spot_activated.emit(spot_data)

    # -- restyle on criterion change ------------------------------------------

    def _restyle_all(self) -> None:
        adif = self._adif_log
        criterion = self._criterion
        with self._frozen():
            for row in range(self.table.rowCount()):
                call_item = self.table.item(row, CALL_COL)
                if call_item is None:
                    continue
                data = call_item.data(Qt.ItemDataRole.UserRole)
                if not isinstance(data, dict):
                    continue
                dxcc = data.get('dxcc', -1)
                band = data.get('band', '')
                mode = data.get('mode', '')
                call = call_item.text()

                state = ''
                if criterion == 'was':
                    conf_list, wkd_list = [], []
                    if adif is None:
                        status = 'new'
                    else:
                        state = adif.resolve_was_state(call, dxcc)
                        status = adif.was_status(state, band)
                elif adif is not None:
                    if adif.mode_matches_criterion(mode, criterion):
                        status = _effective_status(adif.award_status(dxcc, band, criterion),
                                                   criterion, band, adif)
                        conf_list, wkd_list = adif.criterion_qso_details(dxcc, band, criterion)
                    else:
                        status, conf_list, wkd_list = 'n/a', [], []
                else:
                    status, conf_list, wkd_list = 'new', [], []

                color_key = 'was_new' if criterion == 'was' and status == 'new' else status
                bg_hex, fg_hex = AWARD_COLORS.get(color_key, AWARD_COLORS['new'])
                bg = QColor(bg_hex)
                fg = QColor(fg_hex)

                for col in range(self.table.columnCount()):
                    item = self.table.item(row, col)
                    if item is not None:
                        item.setBackground(bg)
                        item.setForeground(fg)

                qsl_item = self.table.item(row, QSL_COL)
                if qsl_item is not None:
                    if criterion == 'was':
                        qsl_item.setText(_was_qsl_label(status, state, band))
                    else:
                        qsl_item.setText(_award_qsl_label(status, criterion, band, conf_list, wkd_list))

                # Update Entity column: show "US <state>" for WAS, restore original otherwise.
                country_item = self.table.item(row, ENTITY_COL)
                if country_item is not None:
                    orig_country: str = country_item.data(Qt.ItemDataRole.UserRole) or country_item.text()
                    if criterion == 'was' and dxcc == 291:
                        was_state = state if state else ('?' if '/' in call else '')
                        country_item.setText(f"US {was_state}" if was_state else "US")
                    else:
                        country_item.setText(orig_country)

    # -- age update -----------------------------------------------------------

    def _update_ages(self) -> None:
        # Update the Spot Age column, and drop each source's spot after the
        # maximum spot age: a row whose spots have all expired is removed,
        # and one that lost some re-chooses its spot from those left.
        now = time.time()
        changed: list[tuple[int, tuple[str, str]]] = []  # rows to update
        for row in range(self.table.rowCount()):
            key: tuple[str, str] | None = self._row_key(row)
            if key not in self._spots:
                continue
            spots: dict[str, dict] = self._spots[key]
            if self._max_age_secs > 0 and any(
                now - s.get('unix_time', now) > self._max_age_secs for s in spots.values()
            ):
                changed.append((row, key))
                continue
            item = self.table.item(row, SPOT_AGE_COL)
            unix_time = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if unix_time is not None:
                item.setText(_format_age(int(now - unix_time)))
        if not changed:
            return
        with self._frozen():
            for row, key in reversed(changed):  # bottom up: removals keep the rows above in place
                live: dict[str, dict] = {
                    src: s for src, s in self._spots[key].items()
                    if now - s.get('unix_time', now) <= self._max_age_secs
                }
                if live:
                    self._spots[key] = live
                    self._refill_row(row, key)
                else:
                    del self._spots[key]
                    self.table.removeRow(row)

    # -- context menu ---------------------------------------------------------

    @staticmethod
    def _band_sort_key(band: str) -> int:
        m = re.match(r'(\d+)', band)
        return -int(m.group(1)) if m else 0

    def _on_context_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        if item is None:
            return

        col = item.column()

        # ── SNR / Spot Age columns: SNR history plot of the row's call and band
        if col in (SNR_COL, SPOT_AGE_COL):
            call_item = self.table.item(item.row(), CALL_COL)
            info = call_item.data(Qt.ItemDataRole.UserRole) if call_item else None
            if isinstance(info, dict):
                self.snr_history_requested.emit(
                    call_item.text(), info.get('band', ''),
                    self.table.viewport().mapToGlobal(pos),
                )
            return

        # ── DX Call column: QRZ record and LoTW status ───────────────────────
        if col == CALL_COL:
            self.call_info_requested.emit(
                item.text(), self.table.viewport().mapToGlobal(pos)
            )
            return

        # ── Reporter column: FCC licensee lookup ──────────────────────────────
        if col == REPORTER_COL:
            self._show_reporter_info(pos, item.row())
            return

        # ── QSL column: worked/confirmed QSO details ──────────────────────────
        if col != QSL_COL:
            return
        if self._adif_log is None:
            return

        call_item = self.table.item(item.row(), CALL_COL)
        if call_item is None:
            return
        row_data = call_item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(row_data, dict):
            return

        dxcc = row_data.get('dxcc', -1)
        band = row_data.get('band', '')
        call = call_item.text()
        criterion = self._criterion

        if criterion == 'was':
            was_state = self._adif_log.resolve_was_state(call, dxcc)
            if not was_state:
                return
            conf_list, wkd_list = self._adif_log.was_qso_details(was_state, band)
        else:
            was_state = ''
            conf_list, wkd_list = self._adif_log.criterion_qso_details(dxcc, band, criterion)

        if not conf_list and not wkd_list:
            return

        fixed_family = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: #1a1a2e;
                color: #ffffff;
                border: 1px solid #006080;
                font-family: {fixed_family};
                font-size: 12pt;
            }}
            QMenu::item {{ color: #ffffff; }}
            QMenu::item:disabled {{ color: #cccccc; }}
            QMenu::separator {{ background: #006080; height: 1px; margin: 4px 8px; }}
        """)

        def _add(s: str) -> None:
            a = menu.addAction(s)
            if a is not None:
                a.setEnabled(False)

        crit_label = _CRIT_ABBR.get(criterion, criterion.upper())
        header = f"Call: {call}  [{crit_label}]"
        if was_state:
            header += f"  State: {was_state}"
        _add(header)
        menu.addSeparator()

        def _entry_line(entry: dict[str, str]) -> str:
            grid_part = f"  {entry['grid']}" if entry.get('grid') else ''
            return f"  {entry['band'].lower()}/{entry['mode']}: {entry['call']}  {_fmt_date(entry['date'])}{grid_part}"

        if conf_list:
            _add("Confirmed:")
            sorted_conf = sorted(conf_list, key=lambda e: (
                self._band_sort_key(e['band']), self._MODE_SORT.get(e['mode'], 99)
            ))
            for entry in sorted_conf:
                _add(_entry_line(entry))

        if wkd_list and conf_list:
            menu.addSeparator()

        if wkd_list:
            _add("Worked (unconfirmed):")
            sorted_wkd = sorted(wkd_list, key=lambda e: (
                self._band_sort_key(e['band']), self._MODE_SORT.get(e['mode'], 99)
            ))
            for entry in sorted_wkd:
                _add(_entry_line(entry))

        menu.exec(self.table.viewport().mapToGlobal(pos))  # type: ignore[union-attr]

    def _show_reporter_info(self, pos, row: int) -> None:
        # Show FCC licensee details for the reporter callsign in a right-click popup.
        rc_item = self.table.item(row, REPORTER_COL)
        if rc_item is None:
            return
        reporter = rc_item.text().strip()
        if not reporter:
            return

        fixed_family = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: #1a1a2e;
                color: #ffffff;
                border: 1px solid #006080;
                font-family: {fixed_family};
                font-size: 11pt;
            }}
            QMenu::item {{ color: #ffffff; }}
            QMenu::item:disabled {{ color: #cccccc; }}
            QMenu::separator {{ background: #006080; height: 1px; margin: 4px 8px; }}
        """)

        def _add(s: str) -> None:
            a = menu.addAction(s)
            if a is not None:
                a.setEnabled(False)

        _add(f"Reporter: {reporter}")
        menu.addSeparator()

        if not fcc_db.fcc_db_path().exists():
            _add("FCC database not downloaded.")
            _add("Use Settings → Update FCC Database.")
        else:
            info = fcc_db.lookup_callsign_info(reporter)
            if info is None:
                _add("Not found in FCC database.")
            else:
                _add(f"Name:    {info['name']}")
                _add(f"Class:   {info['license_class']}")
                _add(f"City:    {info['city']}, {info['state']}")

        menu.exec(self.table.viewport().mapToGlobal(pos))  # type: ignore[union-attr]
