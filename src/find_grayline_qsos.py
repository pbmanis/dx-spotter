"""List logged low-band QSOs that were made inside a grayline path opening.

Reads the operator's log (ADIF file or RumLogNG database, as configured for
DX Spotter), keeps QSOs on 160, 80 and 40 m between two dates, and reports
those whose time falls inside a short- or long-path
opening (see :func:`get_propagation.find_path_openings`), with the likely path
and how much of it was dark. No spot servers (WSPR, PSKReporter) are queried.
QSOs without a logged operator locator are placed at the operator's location
on the QSO date (:data:`MY_GRID_HISTORY`). The worked station is placed at its
logged locator; a 4-character locator is refined to the callsign's DXCC
entity position (cty.dat) when that position lies inside the grid square
(small islands), and QSOs without a locator use the entity position.
With ``--map``, the paths are also drawn on an azimuthal-equidistant world
map centered on the operator (:class:`world_map.WorldMapWidget`); the map
covers 160 to 6 m (:data:`MAP_BANDS`), with a band dropdown that starts at
160, 80 and 40 m.

Usage::

    python find_grayline_qsos.py --date-start 2025-11-01 --date-end 2025-12-31 --map
"""

from __future__ import annotations

import argparse
import bisect
import datetime
import math
from dataclasses import dataclass

import pyqtgraph as pg
from pyhamtools import Callinfo, LookupLib

import cty_cache
import fcc_db
from adif_log import QsoRecord, read_qso_records
from appconfig import load_config
from callsign_corrections import split_state
from get_propagation import (
    ANSI_RESET,
    EARTH_RADIUS_KM,
    SUN_EVENT_WINDOW_MINUTES,
    SUNRISE_ZENITH_ELEVATION,
    PathOpening,
    find_path_openings,
    great_circle_distance_km,
    maidenhead_to_latlon,
    path_darkness,
    path_points,
    sun_elevation,
    sun_event_offset_text,
    sun_times,
)
from world_map import WorldMapWidget

GRAYLINE_BANDS: tuple[str, ...] = ("160M", "80M", "40M")  # also the table order
# Bands analyzed for the map, in its band dropdown order.
MAP_BANDS: tuple[str, ...] = (
    "160M",
    "80M",
    "60M",
    "40M",
    "30M",
    "20M",
    "17M",
    "15M",
    "12M",
    "10M",
    "6M",
)
# ADIF DXCC entity number of the mainland US (left out unless --include-us).
MAINLAND_US_DXCC: int = 291
# ADIF DXCC entity number of Canada; with the mainland US, never in the map's
# layer of QSOs outside the grayline openings.
CANADA_DXCC: int = 1
# worked_location sources that are only approximate (no valid locator): the
# US state center and the DXCC entity position.  Marked with APPROX_MARK
# before the map tip distance and an open end circle.
APPROXIMATE_SOURCES: frozenset[str] = frozenset({"state", "callsign"})
APPROX_MARK: str = "\u2248"  # "≈"
# worked_location source -> find_grayline_qsos count
_SOURCE_COUNTS: dict[str, str] = {
    "refined": "grid_refined",
    "state": "state_center",
    "callsign": "callsign_only",
}
# Operator locator by date, used when a QSO's own grid is empty or invalid:
# (first UTC date at the location, locator), in date order. QSOs before the
# first date use the first locator.
MY_GRID_HISTORY: tuple[tuple[datetime.date, str], ...] = (
    (datetime.date(1976, 8, 15), "EL89uq"),  # Gainesville, FL (WB6ZEC)
    (datetime.date(1982, 9, 1), "EM66od"),  # Nashville, TN (WB6ZEC)
    (datetime.date(1985, 9, 1), "FM19qj"),  # Baltimore, MD (WB6ZEC, NC3G)
    (datetime.date(1991, 2, 1), "FM19ne"),  # Columbia, MD (NC3G)
    (datetime.date(1999, 7, 1), "FM05kw"),  # Chapel Hill, NC (NC3G)
)
HOME_GRID: str = MY_GRID_HISTORY[-1][1]  # current operator locator (map center)
# Known typos in the logged operator locator (upper case) -> correct locator.
MY_GRID_CORRECTIONS: dict[str, str] = {
    "FM0TKW": "FM05kw",
    "RM05KW": "FM05kw",
    "VM05KW": "FM05kw",
}
# Row colors for QSOs near the operator's sunrise / sunset.
TERMINATOR_COLORS: dict[str, str] = {
    "sunrise": "\033[38;5;208m",  # orange
    "sunset": "\033[35m",  # magenta
}
# Map path colors matching TERMINATOR_COLORS; other grayline QSOs are black.
MAP_TERMINATOR_COLORS: dict[str, str] = {"sunrise": "#ff8700", "sunset": "magenta"}
MAP_OTHER_COLOR: str = "#6fa8dc"  # light blue, still visible on the aqua ocean
# Thin (factor 1) map path widths and marker size, in pixels.
MAP_GRAYLINE_WIDTH: float = 0.7  # matches the Spots-mode thin width
MAP_OTHER_WIDTH: float = 1.0
MAP_MARKER_SIZE: float = 3.0
# Path width and marker size factors by how near the worked (DX) station is
# to its sunrise or sunset: (largest offset in minutes, factor), nearest
# window first; outside every window the factor is 1 (thin).
SUN_WINDOW_WIDTH_FACTORS: tuple[tuple[float, float], ...] = (
    (15.0, 3.0),
    (30.0, 2.33),
    (60.0, 1.67),
)
# Marker size factor outside every window (the markers grow with the width
# factor nearer sunrise or sunset): marker size is MAP_MARKER_SIZE (or the
# Spots-mode size) times max(width factor, FAR_MARKER_FACTOR).
FAR_MARKER_FACTOR: float = 1.5


@dataclass(frozen=True)
class GraylinePath:
    """Grayline classification of a path between two locations at one time.

    Attributes
    ----------
    path : str
        Likely path, ``'short'`` or ``'long'``.
    dark_label : str
        :func:`get_propagation.path_darkness` label for the likely path
        (``'darkness'``, ``'partial'``, ``'light'``, ``'day'``).
    dark_fraction : float
        Fraction of the likely path in darkness (0 to 1).
    terminator : str or None
        The station end's sunrise or sunset nearest the time (``'sunrise'``
        or ``'sunset'``), or None if there is none (polar day or night).
    terminator_offset_minutes : float or None
        Time minus that terminator, in minutes (negative: before it).
    distance_km : float
        Great-circle distance along the likely path, in kilometers.
    """

    path: str
    dark_label: str
    dark_fraction: float
    terminator: str | None
    terminator_offset_minutes: float | None
    distance_km: float


@dataclass(frozen=True)
class GraylineQso:
    """A QSO made inside a path opening, with its likely path.

    Attributes
    ----------
    qso : QsoRecord
        The logged QSO.
    station_grid : str
        Operator locator used for the path (from the QSO, or the config).
    path : str
        Likely path, ``'short'`` or ``'long'``.
    dark_label : str
        :func:`get_propagation.path_darkness` label for the likely path at
        the QSO time (``'darkness'``, ``'partial'``, ``'light'``, ``'day'``).
    dark_fraction : float
        Fraction of the likely path in darkness at the QSO time (0 to 1).
    terminator : str or None
        The operator's sunrise or sunset nearest the QSO (``'sunrise'`` or
        ``'sunset'``), or None if there is none (polar day or night).
    terminator_offset_minutes : float or None
        QSO time minus that terminator, in minutes (negative: before it).
    distance_km : float
        Great-circle distance along the likely path, in kilometers.
    target : tuple[float, float]
        Latitude and longitude used for the worked station, in degrees.
    target_approximate : bool
        True if the logged locator is missing or invalid, so ``target`` is
        only the state center (US, FCC database) or the callsign's DXCC
        entity position (cty.dat); see :data:`APPROXIMATE_SOURCES`.
    """

    qso: QsoRecord
    station_grid: str
    path: str
    dark_label: str
    dark_fraction: float
    terminator: str | None
    terminator_offset_minutes: float | None
    distance_km: float
    target: tuple[float, float]
    target_approximate: bool


@dataclass(frozen=True)
class LocatedQso:
    """A located QSO that is outside every grayline opening.

    Attributes
    ----------
    qso : QsoRecord
        The logged QSO.
    station_grid : str
        Operator locator used for the path.
    target : tuple[float, float]
        Latitude and longitude used for the worked station, in degrees.
    target_approximate : bool
        True if ``target`` is only approximate (see
        :attr:`GraylineQso.target_approximate`).
    """

    qso: QsoRecord
    station_grid: str
    target: tuple[float, float]
    target_approximate: bool


def nearest_terminator(
    location: tuple[float, float], when: datetime.datetime
) -> tuple[str, float] | None:
    """Find the sunrise or sunset at a location nearest to a time.

    Parameters
    ----------
    location : tuple[float, float]
        Latitude and longitude in degrees (east positive).
    when : datetime.datetime
        UTC time.

    Returns
    -------
    tuple[str, float] or None
        ``('sunrise' or 'sunset', when - terminator in minutes)``, or None if
        the sun neither rises nor sets within a day of ``when``.
    """
    events: list[tuple[float, str]] = []
    for offset in (-1, 0, 1):
        day: datetime.date = when.date() + datetime.timedelta(days=offset)
        midnight = datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.UTC)
        times: dict[str, float | None] = sun_times(
            *location, midnight + datetime.timedelta(hours=12)
        )
        for event in ("sunrise", "sunset"):
            minutes: float | None = times[event]
            if minutes is not None:
                terminator = midnight + datetime.timedelta(minutes=minutes)
                events.append(((when - terminator).total_seconds() / 60.0, event))
    if not events:
        return None
    offset_minutes, event = min(events, key=lambda item: abs(item[0]))
    return event, offset_minutes


def sun_state_text(
    location: tuple[float, float],
    when: datetime.datetime,
    window_minutes: float = SUN_EVENT_WINDOW_MINUTES,
) -> str:
    """Describe the sun at a location and time, for path tips.

    Parameters
    ----------
    location : tuple[float, float]
        Latitude and longitude in degrees (east positive).
    when : datetime.datetime
        UTC time.
    window_minutes : float
        Largest offset from the nearest sunrise or sunset, in minutes, for
        the time to be given relative to it.

    Returns
    -------
    str
        The offset from the nearest sunrise or sunset (e.g. ``'SR+12'``,
        ``'SS-10'``; see :func:`get_propagation.sun_event_offset_text`) when
        within ``window_minutes`` of it, else ``'daylight'`` or
        ``'nighttime'``.
    """
    terminator: tuple[str, float] | None = nearest_terminator(location, when)
    if terminator is not None and abs(terminator[1]) < window_minutes:
        return sun_event_offset_text(*terminator)
    elevation: float = sun_elevation(*location, when, quiet=True)
    return "daylight" if elevation >= SUNRISE_ZENITH_ELEVATION else "nighttime"


def sun_window_width_factor(
    location: tuple[float, float], when: datetime.datetime
) -> float:
    """Return the path width factor for the sun at a location and time.

    Parameters
    ----------
    location : tuple[float, float]
        Latitude and longitude in degrees (east positive), normally the
        worked (DX) station.
    when : datetime.datetime
        UTC time.

    Returns
    -------
    float
        The factor of the first :data:`SUN_WINDOW_WIDTH_FACTORS` window the
        offset from the nearest sunrise or sunset falls in, else 1.
    """
    terminator: tuple[str, float] | None = nearest_terminator(location, when)
    if terminator is not None:
        for window_minutes, factor in SUN_WINDOW_WIDTH_FACTORS:
            if abs(terminator[1]) < window_minutes:
                return factor
    return 1.0


def add_sun_window_legend(legend: pg.LegendItem, color: str, width: float) -> None:
    """Add the path widths of the DX sunrise/sunset windows to a map legend.

    Parameters
    ----------
    legend : pg.LegendItem
        The map's legend.
    color : str
        Line color of the legend entries.
    width : float
        Thin (factor 1) line width, in pixels.
    """
    lower_minutes: float = 0.0
    for window_minutes, factor in SUN_WINDOW_WIDTH_FACTORS:
        label: str = (
            f"DX {lower_minutes:.0f}–{window_minutes:.0f} min from SR/SS"
            if lower_minutes
            else f"DX within {window_minutes:.0f} min of SR/SS"
        )
        legend.addItem(
            pg.PlotDataItem(pen=pg.mkPen(color, width=width * factor)), label
        )
        lower_minutes = window_minutes
    legend.addItem(
        pg.PlotDataItem(pen=pg.mkPen(color, width=width)),
        f"DX over {lower_minutes:.0f} min from SR/SS",
    )


def classify_path(
    station: tuple[float, float],
    target: tuple[float, float],
    when: datetime.datetime,
    delta_minutes: int,
) -> GraylinePath | None:
    """Check whether a path is inside a short- or long-path opening at a time.

    The likely path is the type of the opening the time falls in. If it falls
    in both a short- and a long-path opening, the path that is darker at that
    time is used (ties: short path).

    Parameters
    ----------
    station : tuple[float, float]
        Latitude and longitude of the station end (operator or reporter), in
        degrees; its sunrise/sunset is used for
        :attr:`GraylinePath.terminator`.
    target : tuple[float, float]
        Latitude and longitude of the other end, in degrees.
    when : datetime.datetime
        UTC time.
    delta_minutes : int
        Time margin at each end of the path, in minutes.

    Returns
    -------
    GraylinePath or None
        The classification, or None if the time is outside every opening.
    """
    # Openings are returned for the UTC day they overlap; the previous day is
    # included so a long-path event just before midnight is not missed.
    openings: list[PathOpening] = [
        opening
        for day in (when.date() - datetime.timedelta(days=1), when.date())
        for opening in find_path_openings(station, target, day, delta_minutes)
        if opening.start <= when <= opening.end
    ]
    if not openings:
        return None
    darkness: dict[str, tuple[str, float]] = {
        kind: path_darkness(station, target, when, long_path=kind == "long")
        for kind in ("short", "long")
    }
    kinds: set[str] = {opening.kind for opening in openings}
    if len(kinds) == 1:
        path: str = kinds.pop()
    else:
        path = "long" if darkness["long"][1] > darkness["short"][1] else "short"
    label, dark_fraction = darkness[path]
    terminator: tuple[str, float] | None = nearest_terminator(station, when)
    short_km: float = great_circle_distance_km(station, target)
    return GraylinePath(
        path,
        label,
        dark_fraction,
        terminator[0] if terminator else None,
        terminator[1] if terminator else None,
        # The long path is the rest of the great circle.
        short_km if path == "short" else 2.0 * math.pi * EARTH_RADIUS_KM - short_km,
    )


def classify_qso(
    qso: QsoRecord,
    station_grid: str,
    target: tuple[float, float],
    delta_minutes: int,
    target_approximate: bool = False,
) -> GraylineQso | None:
    """Check whether a QSO falls inside a short- or long-path opening.

    See :func:`classify_path`, with the operator locator as the station end.

    Parameters
    ----------
    qso : QsoRecord
        The logged QSO.
    station_grid : str
        Operator Maidenhead locator for this QSO.
    target : tuple[float, float]
        Latitude and longitude of the worked station, in degrees.
    delta_minutes : int
        Time margin at each end of the path, in minutes.
    target_approximate : bool
        Whether ``target`` is only approximate (see
        :attr:`GraylineQso.target_approximate`).

    Returns
    -------
    GraylineQso or None
        The classification, or None if the QSO is outside every opening.

    Raises
    ------
    ValueError
        If ``station_grid`` is not a valid locator.
    """
    station: tuple[float, float] = maidenhead_to_latlon(station_grid)
    result: GraylinePath | None = classify_path(
        station, target, qso.timestamp, delta_minutes
    )
    if result is None:
        return None
    return GraylineQso(
        qso,
        station_grid,
        result.path,
        result.dark_label,
        result.dark_fraction,
        result.terminator,
        result.terminator_offset_minutes,
        result.distance_km,
        target,
        target_approximate,
    )


def _my_grid_on(day: datetime.date) -> str:
    # Operator locator from MY_GRID_HISTORY on a UTC date.
    index: int = bisect.bisect_right([start for start, _ in MY_GRID_HISTORY], day)
    return MY_GRID_HISTORY[max(index - 1, 0)][1]


def worked_location(
    call: str, locator: str, callinfo: Callinfo | None
) -> tuple[tuple[float, float], str] | None:
    """Locate a worked (or spotted) station from its locator and callsign.

    Parameters
    ----------
    call : str
        Station callsign.
    locator : str
        Maidenhead locator; empty or invalid if unknown.
    callinfo : Callinfo or None
        pyhamtools callsign lookup for the DXCC entity position; None to use
        the locator only.

    Returns
    -------
    tuple[tuple[float, float], str] or None
        ``((lat, lon), source)``, where source is ``'grid'`` (the locator
        center), ``'refined'`` (a 4-character locator replaced by the
        cty.dat entity position, which lies inside the square), ``'state'``
        (no valid locator, a mainland US call; the center of the state of a
        W1AW station in a state, ``'W1AW/4 GA'``, otherwise of its licensee's
        state from the FCC database) or ``'callsign'`` (no valid locator;
        entity position).  ``'state'`` and ``'callsign'`` are
        :data:`APPROXIMATE_SOURCES`.  None if neither is known.
    """
    call, station_state = split_state(call)  # 'W1AW/4 GA' -> 'W1AW/4', 'GA'
    entity_location: tuple[float, float] | None = None
    entity_dxcc: int = -1
    if callinfo is not None:
        try:
            entity: dict = callinfo.get_all(call)
            entity_location = (float(entity["latitude"]), float(entity["longitude"]))
            entity_dxcc = int(entity.get("adif", -1))
        except (KeyError, ValueError):
            entity_location = None
    try:
        grid_location: tuple[float, float] = maidenhead_to_latlon(locator)
    except ValueError:
        if entity_dxcc == MAINLAND_US_DXCC:
            state_center: tuple[float, float] | None = (
                fcc_db.us_state_center(station_state)
                if station_state
                else fcc_db.lookup_state_center(call)
            )
            if state_center is not None:
                return state_center, "state"
        return (entity_location, "callsign") if entity_location else None
    if (
        entity_location is not None
        and len(locator.strip()) == 4
        and abs(entity_location[0] - grid_location[0]) <= 0.5
        and abs(entity_location[1] - grid_location[1]) <= 1.0
    ):
        return entity_location, "refined"
    return grid_location, "grid"


def cty_cache_callinfo() -> Callinfo:
    """Make a pyhamtools callsign lookup from DX Spotter's cty.dat.

    Returns
    -------
    Callinfo
        Lookup using :func:`cty_cache.ensure_cty` (downloaded if stale).
    """
    return Callinfo(
        LookupLib(lookuptype="countryfile", filename=str(cty_cache.ensure_cty()))
    )


def find_grayline_qsos(
    qsos: list[QsoRecord],
    date_start: datetime.date,
    date_end: datetime.date,
    delta_minutes: int = 10,
    include_us: bool = False,
    bands: tuple[str, ...] = GRAYLINE_BANDS,
    callinfo: Callinfo | None = None,
) -> tuple[list[GraylineQso], list[LocatedQso], dict[str, int]]:
    """Select QSOs on some bands in a date range that fall inside an opening.

    Parameters
    ----------
    qsos : list[QsoRecord]
        QSOs from :func:`adif_log.read_qso_records`.
    date_start, date_end : datetime.date
        First and last UTC dates to include.
    delta_minutes : int
        Time margin at each end of the path, in minutes.
    include_us : bool
        If False, QSOs with mainland US stations (DXCC 291) are left out.
    bands : tuple[str, ...]
        Upper-case bands to include, in the order results are sorted.
    callinfo : Callinfo or None
        pyhamtools callsign lookup for DXCC entity positions; if None, one is
        made from DX Spotter's cty.dat (:func:`cty_cache_callinfo`).

    Returns
    -------
    tuple[list[GraylineQso], list[LocatedQso], dict[str, int]]
        The grayline QSOs sorted by band (``bands`` order) and then by time;
        the other located QSOs (outside every opening), in the same order,
        without mainland US and Canada stations; and counts: ``'in_range'`` (QSOs on the bands in the date range),
        ``'excluded_us'`` (of those, left out as mainland US),
        ``'located'`` (of the rest, with a worked-station position), of
        which ``'grid_refined'`` (4-character locator replaced by the entity
        position), ``'state_center'`` (no valid locator, US state center
        used) and ``'callsign_only'`` (no valid locator, entity position
        used); ``'corrected_grid'`` and ``'dated_grid'`` (of the located,
        with a corrected operator locator, or with ``my_grid`` empty or
        invalid and so placed by :data:`MY_GRID_HISTORY`), and ``'grayline'``.
    """
    if callinfo is None:
        callinfo = cty_cache_callinfo()
    counts: dict[str, int] = dict.fromkeys(
        (
            "in_range",
            "excluded_us",
            "located",
            "grid_refined",
            "callsign_only",
            "state_center",
            "corrected_grid",
            "dated_grid",
            "grayline",
        ),
        0,
    )
    found: list[GraylineQso] = []
    others: list[LocatedQso] = []
    for qso in sorted(
        qsos,
        key=lambda record: (
            bands.index(record.band) if record.band in bands else len(bands),
            record.timestamp,
        ),
    ):
        if qso.band not in bands:
            continue
        if not date_start <= qso.timestamp.date() <= date_end:
            continue
        counts["in_range"] += 1
        if not include_us and qso.dxcc == MAINLAND_US_DXCC:
            counts["excluded_us"] += 1
            continue
        location: tuple[tuple[float, float], str] | None = worked_location(
            qso.call, qso.locator, callinfo
        )
        if location is None:
            continue
        target, source = location
        counts["located"] += 1
        if source != "grid":
            counts[_SOURCE_COUNTS[source]] += 1
        station_grid: str = MY_GRID_CORRECTIONS.get(qso.my_grid.upper(), qso.my_grid)
        if station_grid != qso.my_grid:
            counts["corrected_grid"] += 1
        try:
            maidenhead_to_latlon(station_grid)
        except ValueError:
            station_grid = _my_grid_on(qso.timestamp.date())
            counts["dated_grid"] += 1
        result: GraylineQso | None = classify_qso(
            qso, station_grid, target, delta_minutes, source in APPROXIMATE_SOURCES
        )
        if result is not None:
            found.append(result)
        elif qso.dxcc not in (MAINLAND_US_DXCC, CANADA_DXCC):
            others.append(
                LocatedQso(qso, station_grid, target, source in APPROXIMATE_SOURCES)
            )
    counts["grayline"] = len(found)
    return found, others, counts


def near_terminator_event(
    item: GraylineQso | GraylinePath, near_minutes: float
) -> str | None:
    """Return the station end's sunrise or sunset if it is near the time.

    Parameters
    ----------
    item : GraylineQso or GraylinePath
        A classified QSO or path.
    near_minutes : float
        Largest offset from the sunrise or sunset, in minutes.

    Returns
    -------
    str or None
        ``'sunrise'`` or ``'sunset'`` within ``near_minutes``, or None.
    """
    if item.terminator is None or item.terminator_offset_minutes is None:
        return None
    if abs(item.terminator_offset_minutes) > near_minutes:
        return None
    return item.terminator


def _locator_text(qso: QsoRecord, approximate: bool) -> str:
    # Logged locator for the printed table, "*" if the position is approximate.
    return f"{qso.locator}{'*' if approximate else ''}"


def _map_tip_columns(
    qso: QsoRecord, approximate: bool, distance_km: float
) -> tuple[str, str]:
    # Map tip locator and distance columns: no locator and APPROX_MARK before
    # the distance when the position is approximate (as in Spots mode).
    locator: str = "" if approximate else qso.locator
    distance: str = (APPROX_MARK if approximate else "") + f"{distance_km:,.0f}"
    return f"{locator[:6]:<6}", f"{distance:>7} km"


def print_grayline_qsos(
    found: list[GraylineQso], counts: dict[str, int], near_minutes: float = 30.0
) -> None:
    """Print the grayline QSO table and the counts.

    QSOs within ``near_minutes`` of the operator's sunrise are colored
    orange, and of the operator's sunset magenta; the Near column shows the
    terminator and the offset for those QSOs.

    Parameters
    ----------
    found : list[GraylineQso]
        Grayline QSOs from :func:`find_grayline_qsos`.
    counts : dict[str, int]
        Counts from :func:`find_grayline_qsos`.
    near_minutes : float
        Largest offset from the operator's sunrise or sunset, in minutes,
        for a QSO to be marked as near it.
    """
    print(
        f"Near my terminator (within {near_minutes:.0f} min):"
        f" {TERMINATOR_COLORS['sunrise']}sunrise{ANSI_RESET}"
        f"  {TERMINATOR_COLORS['sunset']}sunset{ANSI_RESET}"
        "   * = no valid locator: position from the US state center (FCC"
        " database) or the callsign's DXCC entity (cty.dat)"
    )
    header: str = (
        f"{'Date':<10} {'Time':<5} {'Call':<12} {'Band':<5} {'Freq (MHz)':>10}"
        f" {'Mode':<5} {'Sent':>5} {'Rcvd':>5} {'Locator':<8} {'Path':<5}"
        f" {'Dist (km)':>9} {'Dark':<8} {'dark':>10}  {'Near':<13}"
    )
    # "% of path" right-aligned over the "dark" column (two-row heading).
    dark_column_end: int = header.index(" dark ") + len(" dark")
    header_top: str = f"{'% of path':>{dark_column_end}}"
    print(header_top)
    print(header)
    print("-" * len(header))
    near_counts: dict[str, int] = dict.fromkeys(TERMINATOR_COLORS, 0)
    for item in found:
        qso: QsoRecord = item.qso
        freq: str = f"{qso.freq_mhz:.4f}" if qso.freq_mhz else ""
        near: str = ""
        color: str = ""
        terminator: str | None = near_terminator_event(item, near_minutes)
        if terminator is not None:
            near = f"{terminator} {item.terminator_offset_minutes:+.0f}m"
            color = TERMINATOR_COLORS[terminator]
            near_counts[terminator] += 1
        print(
            f"{color}{qso.timestamp:%Y-%m-%d} {qso.timestamp:%H:%M} {qso.call:<12}"
            f" {qso.band:<5} {freq:>10} {qso.mode:<5} {qso.rst_sent:>5}"
            f" {qso.rst_rcvd:>5} {_locator_text(qso, item.target_approximate):<8} {item.path:<5}"
            f" {item.distance_km:>9,.0f} {item.dark_label:<8}"
            f" {item.dark_fraction:>10.0%}  {near:<13}"
            f"{ANSI_RESET if color else ''}"
        )
    print(
        f"\n{counts['in_range']} QSOs on {'/'.join(GRAYLINE_BANDS)} in the date"
        f" range, {counts['excluded_us']} mainland US left out,"
        f" {counts['located']} located ({counts['grid_refined']} 4-char"
        f" locators refined; without a locator, {counts['state_center']} placed"
        f" at the US state center and {counts['callsign_only']} from the callsign; my grid: {counts['corrected_grid']} corrected,"
        f" {counts['dated_grid']} from my location history),"
        f" {counts['grayline']} inside a grayline opening:"
        f" {near_counts['sunrise']} near my sunrise,"
        f" {near_counts['sunset']} near my sunset."
    )


def plot_grayline_map(
    found: list[GraylineQso],
    near_minutes: float = 30.0,
    center_grid: str = HOME_GRID,
    title: str = "",
    others: list[LocatedQso] | None = None,
    bands: tuple[str, ...] = MAP_BANDS,
    selected_bands: tuple[str, ...] = GRAYLINE_BANDS,
) -> WorldMapWidget:
    """Draw the grayline QSO paths on a world map centered on the operator.

    Each QSO is drawn along its likely path (short or long great circle) from
    the operator locator used for it to the worked station's position
    (:attr:`GraylineQso.target`). Paths of QSOs within
    ``near_minutes`` of the operator's sunrise are orange and of the
    operator's sunset magenta, as in the table; the others are black. Paths
    are thin unless the worked station is near its own sunrise or sunset,
    then up to 3 times wider (:func:`sun_window_width_factor`).
    Clicking on a path shows a tip with the contact: date and time, frequency,
    call, locator, reports sent/received, QSL status
    (:attr:`adif_log.QsoRecord.qsl`), distance along the path (``LP``: long
    path) and the sun at the worked station (:func:`sun_state_text`).

    The ``others`` QSOs (outside every opening) are drawn along the short
    path in light blue, under the grayline paths, and are shown with the
    "Other QSOs" checkbox (off at first).

    Parameters
    ----------
    found : list[GraylineQso]
        Grayline QSOs from :func:`find_grayline_qsos`.
    near_minutes : float
        Largest offset from the operator's sunrise or sunset, in minutes,
        for a QSO to be marked as near it.
    center_grid : str
        Maidenhead locator at the center of the map.
    title : str
        Map title.
    others : list[LocatedQso] or None
        Located QSOs outside every opening, from :func:`find_grayline_qsos`.
    bands : tuple[str, ...]
        Bands listed in the map's "Bands" dropdown (multiple selection, with
        "All"); paths are shown for the selected bands.
    selected_bands : tuple[str, ...]
        Bands selected at first.

    Returns
    -------
    WorldMapWidget
        The map widget (not shown), for a window or a dock.
    """
    world = WorldMapWidget(maidenhead_to_latlon(center_grid))
    world.plot_widget.setTitle(title, color="k")
    legend = world.plot_widget.addLegend(
        offset=(10, -10), labelTextColor="k", brush=(255, 255, 255, 200), pen="k"
    )
    add_grayline_legend(legend, near_minutes, bool(others))
    world.add_category_filter("Bands", bands, selected_bands)
    if others:
        world.add_layer_toggle("other", "Other QSOs", shown=False)
    add_grayline_qso_paths(world, found, others or [], near_minutes)
    return world


def add_grayline_legend(
    legend: pg.LegendItem, near_minutes: float, with_others: bool
) -> None:
    """Add the grayline QSO line colors and widths to a map legend.

    Parameters
    ----------
    legend : pg.LegendItem
        The map's legend.
    near_minutes : float
        Offset from the operator's sunrise or sunset, in minutes, shown in
        the labels.
    with_others : bool
        Whether to add the style of QSOs outside every opening.
    """
    color_width: float = MAP_GRAYLINE_WIDTH * SUN_WINDOW_WIDTH_FACTORS[0][1]
    for event in ("sunrise", "sunset"):
        legend.addItem(
            pg.PlotDataItem(
                pen=pg.mkPen(MAP_TERMINATOR_COLORS[event], width=color_width)
            ),
            f"near my {event} (≤ {near_minutes:.0f} min)",
        )
    legend.addItem(
        pg.PlotDataItem(pen=pg.mkPen("k", width=color_width)), "other grayline"
    )
    if with_others:
        legend.addItem(
            pg.PlotDataItem(pen=pg.mkPen(MAP_OTHER_COLOR, width=color_width)),
            "not in a grayline opening",
        )
    add_sun_window_legend(legend, "k", MAP_GRAYLINE_WIDTH)


def add_grayline_qso_paths(
    world: WorldMapWidget,
    found: list[GraylineQso],
    others: list[LocatedQso],
    near_minutes: float = 30.0,
) -> None:
    """Draw grayline QSO paths, and the other QSOs, on a world map.

    Styles and tips are as described in :func:`plot_grayline_map`; the
    ``others`` go in the ``'other'`` layer and each path's category is its
    band.

    Parameters
    ----------
    world : WorldMapWidget
        The map to draw on.
    found : list[GraylineQso]
        Grayline QSOs from :func:`find_grayline_qsos`.
    others : list[LocatedQso]
        Located QSOs outside every opening, from :func:`find_grayline_qsos`.
    near_minutes : float
        Largest offset from the operator's sunrise or sunset, in minutes,
        for a QSO to be marked as near it.
    """
    for other in others:
        qso: QsoRecord = other.qso
        freq: str = f"{qso.freq_mhz:.4f} MHz" if qso.freq_mhz else ""
        station: tuple[float, float] = maidenhead_to_latlon(other.station_grid)
        locator, distance = _map_tip_columns(
            qso,
            other.target_approximate,
            great_circle_distance_km(station, other.target),
        )
        tip: str = (
            f"{qso.timestamp:%Y-%m-%d %H:%M}  {freq:>12}  {qso.call:<10}"
            f"  {locator}  {qso.rst_sent:>3}/{qso.rst_rcvd:<3}  QSL {qso.qsl or '-':<2}"
            f"  {distance}     DX {sun_state_text(other.target, qso.timestamp)}"
        )
        factor: float = sun_window_width_factor(other.target, qso.timestamp)
        world.add_path(
            path_points(station, other.target),
            MAP_OTHER_COLOR,
            width=MAP_OTHER_WIDTH * factor,
            marker_size=MAP_MARKER_SIZE * max(factor, FAR_MARKER_FACTOR),
            tip=tip,
            z_value=5.0 + factor,  # wider on top, all under the grayline QSOs
            layer="other",
            category=qso.band,
            open_end=other.target_approximate,
        )
    for item in found:
        terminator: str | None = near_terminator_event(item, near_minutes)
        qso: QsoRecord = item.qso
        freq: str = f"{qso.freq_mhz:.4f} MHz" if qso.freq_mhz else ""
        locator, distance = _map_tip_columns(
            qso, item.target_approximate, item.distance_km
        )
        tip: str = (
            f"{qso.timestamp:%Y-%m-%d %H:%M}  {freq:>12}  {qso.call:<10}"
            f"  {locator}  {qso.rst_sent:>3}/{qso.rst_rcvd:<3}"
            f"  QSL {qso.qsl or '-':<2}  {distance}"
            f"{' LP' if item.path == 'long' else '   '}"
            f"  DX {sun_state_text(item.target, qso.timestamp)}"
        )
        factor = sun_window_width_factor(item.target, qso.timestamp)
        world.add_path(
            path_points(
                maidenhead_to_latlon(item.station_grid),
                item.target,
                long_path=item.path == "long",
            ),
            MAP_TERMINATOR_COLORS[terminator] if terminator else "k",
            width=MAP_GRAYLINE_WIDTH * factor,
            marker_size=MAP_MARKER_SIZE * max(factor, FAR_MARKER_FACTOR),
            tip=tip,
            z_value=(20.0 if terminator else 10.0) + factor,
            category=qso.band,
            open_end=item.target_approximate,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="List 160/80/40 m QSOs made inside grayline path openings"
    )
    parser.add_argument(
        "--date-start",
        type=datetime.date.fromisoformat,
        required=True,
        help="First UTC date, YYYY-MM-DD",
    )
    parser.add_argument(
        "--date-end",
        type=datetime.date.fromisoformat,
        required=True,
        help="Last UTC date (inclusive), YYYY-MM-DD",
    )
    parser.add_argument(
        "--delta",
        type=int,
        default=10,
        help="Time margin in minutes at each end of the path",
    )
    parser.add_argument(
        "--near",
        type=float,
        default=30.0,
        help="Mark QSOs within this many minutes of my sunrise (orange) or"
        " sunset (magenta)",
    )
    parser.add_argument(
        "--include-us",
        action="store_true",
        default=False,
        help="Include QSOs with mainland US stations (DXCC 291)",
    )
    parser.add_argument(
        "--map",
        action="store_true",
        default=False,
        help="Also draw the grayline QSO paths on a world map",
    )
    args = parser.parse_args()
    if args.date_end < args.date_start:
        parser.error("--date-end is before --date-start")

    log_qsos: list[QsoRecord] = read_qso_records(load_config())
    callinfo: Callinfo = cty_cache_callinfo()
    grayline_qsos, _, qso_counts = find_grayline_qsos(
        log_qsos,
        args.date_start,
        args.date_end,
        args.delta,
        args.include_us,
        callinfo=callinfo,
    )
    print_grayline_qsos(grayline_qsos, qso_counts, args.near)
    if args.map:
        # The map covers every band in MAP_BANDS; its dropdown picks the shown ones.
        map_grayline, map_others, _ = find_grayline_qsos(
            log_qsos,
            args.date_start,
            args.date_end,
            args.delta,
            args.include_us,
            MAP_BANDS,
            callinfo,
        )
        app = pg.mkQApp()
        app.setStyle("Fusion")
        world_map: WorldMapWidget = plot_grayline_map(
            map_grayline,
            args.near,
            HOME_GRID,
            f"Grayline QSOs, {args.date_start} to {args.date_end}",
            map_others,
        )
        world_map.resize(1000, 940)
        world_map.show()
        app.exec()
