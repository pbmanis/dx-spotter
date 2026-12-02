"""Grayline propagation analysis.

1. Given two locations, show whether a grayline path exists,
list when it is present, whether long or short path, the distance,
and the sun elevation at both ends.

2. Get reception reports from PSK reporter or wsjt-x, for a window
around the grayline times, and list them.

Reception reports for the last 24 hours are fetched from PSKReporter and cached
on disk (``propagation_last24h.xml``), so re-analysis does not repeat the query.
Spots are kept when the transmitter is near a target location, the receiver is
near the specified reception location, and both ends are in the grayline (low sun elevation) window.
"""

from __future__ import annotations

import argparse
import datetime
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests

# Define data sources.
sources = ["PSKReporter", "wspr.live"]
# Note: PSKR requests a rate limit of 1 query every 5 minutes max.
psk_url = "https://retrieve.pskreporter.info/query"
psk_min_probe_interval = 300  # 5 minutes, in seconds.
psk_cache_file = Path("psk_propagation_last24h.xml")  # Cache file name
psk_params: dict[str, str | int] = {
    "flowStartSeconds": -86400,  # get data for Last 24 hours
    "rronly": 1,  # Reception reports only
    "frange": "3500000-3600000",  # 80m band (in Hz)
    "appcontact": "pbmanis@bellsouth.net",  # Required polite identifier
}

# wspr.live ClickHouse database. Limit to 20 requests/minute.
wspr_url = "https://db1.wspr.live/"
wspr_min_probe_interval = 5  # in seconds (12/minute).
wspr_cache_file = Path(
    Path(__file__).parent, "wspr_propagation_last24h.xml"
)  # Cache file name

# Queries should filter on time and band to limit the returned data..
wspr_params: dict[str | int, str | int | dict[str | int, str | int]] = {
    # wspr.live band codes (first digits of the frequency in MHz).
    "bands": {
        "160m": 1,
        "80m": 3,
        "60m": 5,
        "40m": 7,
        "30m": 10,
        "20m": 14,
        "17m": 18,
        "15m": 21,
        "12m": 24,
        "10m": 28,
        "6m": 50,
    },
    # wspr.live 'code' column; other codes are shown as "code N".
    "modes": {1: "WSPR"},
}

# Flags and constants
FORCE_REFRESH: bool = False  # True to ignore the cache and query PSKReporter again
EARTH_RADIUS_KM: float = 6371.0
GRAYLINE_MIN: float = -12.0  # degrees
GRAYLINE_MAX: float = 6.0  # degrees, low sun


GRID_RE: re.Pattern[str] = re.compile(r"^[A-R]{2}\d{2}([A-X]{2})?$", re.IGNORECASE)

maidenhead_map = {
    "japan": [
        "PM95",
        "PM96",
        "PM97",
        "PM98",
        "PM74",
        "PM75",
        "PM53",
        "PM63",
        "QN02",
        "PM85",
        "PM86",
        "PM94",
        "QM06",
        "QM07",
        "QM08",
        "QM09",
        "QN00",
        "QN01",
        "QN03",
        "QN13",
        "QN22",
        "PM64",
        "PM65",
        "PM54",
        "PM42",
        "PM52",
        "PM51",
        "PL36",
    ],
    "korea": [
        "PM48",
        "PM47",
        "PM46",
        "PM45",
        "PM44",
        "PM37",
        "PM36",
        "PM35",
        "PM34",
        "PM33",
    ],
    "taiwan": [
        "PL05",
        "PL04",
        "PL03",
        "PL02",
        "PL01",
        "PL15",
        "PL14",
    ],
    "philippines": [
        "PK08",
        "PK07",
        "PK06",
        "PK05",
        "PK04",
        "PK03",
        "PK02",
        "PK01",
        "PK00",
        "PK18",
        "PK17",
        "PK16",
        "PK15",
        "PK14",
        "PK13",
        "PK12",
        "PK11",
        "PK10",
        "PK09",
        "PK23",
        "PK22",
        "PK21",
        "PK20",
        "PJ29",
        "PJ27",
        "PJ26",
    ],
    "indonesia": [  # grid squares of the main cities, west to east
        "NJ75",  # Banda Aceh
        "NJ93",  # Medan
        "OJ00",  # Pekanbaru
        "OI09",  # Padang
        "OI27",  # Palembang
        "OI24",  # Bandar Lampung
        "OI33",  # Jakarta, Bandung
        "OI49",  # Pontianak
        "OI53",  # Semarang
        "OI52",  # Yogyakarta
        "OI62",  # Surabaya, Malang
        "OI71",  # Denpasar
        "OI76",  # Banjarmasin
        "OI81",  # Mataram
        "OI88",  # Balikpapan
        "OI89",  # Samarinda
        "OI94",  # Makassar
        "OI99",  # Palu
        "PH19",  # Kupang
        "PJ21",  # Manado
        "PJ30",  # Ternate
        "PI46",  # Ambon
        "PI59",  # Sorong
        "QI07",  # Jayapura
    ],
    "belgium": [
        "JO11",
        "JO10",
        "JO21",
        "JO20",
        "JO30",
        "JN29",
    ],
}


@dataclass(frozen=True)
class Spot:
    """Spot holds a PSKReporter reception report and computed
    solar elevation at both ends of the path.

    Attributes
    ----------
    timestamp : datetime.datetime
        Report time (UTC).
    tx_call, rx_call : str
        Transmitting and receiving callsigns.
    tx_grid, rx_grid : str
        Maidenhead locators (at most six characters).
    freq_mhz : float
        Frequency in MHz.
    snr : int
        Reported signal-to-noise ratio in dB.
    mode : str
        Operating mode.
    tx_sun_elev, rx_sun_elev : float
        Sun elevation in degrees at the transmitter and receiver.
    """

    timestamp: datetime.datetime
    tx_call: str
    rx_call: str
    tx_grid: str
    rx_grid: str
    freq_mhz: float
    snr: int
    mode: str
    tx_sun_elev: float
    rx_sun_elev: float


@cache
def maidenhead_to_latlon(grid: str) -> tuple[float, float]:
    """From a 4- or 6-character Maidenhead locator,
     compute the center point in latitude and longitude.

    Parameters
    ----------
    grid : str
        Maidenhead locator, AANN(aa) (4 or 6 characters).

    Returns
    -------
    tuple[float, float]
        Latitude and longitude in degrees (east positive).

    Raises
    ------
    ValueError
        If ``grid`` is not a valid 4- or 6-character locator.
    """
    grid = grid.strip().upper()
    # if len(grid) > 4:
    #     grid = grid[:4]  # only use the larger grid square.
    if not GRID_RE.match(grid):
        raise ValueError(f"Invalid Maidenhead locator format: {grid!r}")
    lon: float = -180.0 + (ord(grid[0]) - 65) * 20 + int(grid[2]) * 2
    lat: float = -90.0 + (ord(grid[1]) - 65) * 10 + int(grid[3])
    if len(grid) == 6:
        lon += (ord(grid[4]) - 65 + 0.5) * (2 / 24)
        lat += (ord(grid[5]) - 65 + 0.5) * (1 / 24)
    else:
        lon += 1.0
        lat += 0.5
    return lat, lon


def great_circle_distance_km(
    latlon_a: tuple[float, float], latlon_b: tuple[float, float]
) -> float:
    """Return the great-circle distance between two points.

    Parameters
    ----------
    latlon_a, latlon_b : tuple[float, float]
        Latitude and longitude in degrees (east positive).

    Returns
    -------
    float
        Distance in kilometers.
    """
    lat_a, lon_a, lat_b, lon_b = map(math.radians, (*latlon_a, *latlon_b))
    haversine: float = (
        np.sin((lat_b - lat_a) / 2) ** 2
        + np.cos(lat_a) * np.cos(lat_b) * np.sin((lon_b - lon_a) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(haversine))


def path_points(
    point_a: tuple[float, float],
    point_b: tuple[float, float],
    long_path: bool = False,
    step_km: float = 100.0,
) -> list[tuple[float, float]]:
    """Sample points along the great circle between two locations.

    Parameters
    ----------
    point_a, point_b : tuple[float, float]
        Latitude and longitude in degrees (east positive).
    long_path : bool
        If True, follow the long path (the rest of the great circle, leaving
        ``point_a`` away from ``point_b``); otherwise the short path.
    step_km : float
        Approximate spacing between points, in kilometers.

    Returns
    -------
    list[tuple[float, float]]
        (latitude, longitude) points from ``point_a`` to ``point_b``,
        including both ends.
    """

    def to_vector(point: tuple[float, float]) -> np.ndarray:
        lat, lon = np.radians(point)
        return np.array(
            [np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]
        )

    vector_a: np.ndarray = to_vector(point_a)
    vector_b: np.ndarray = to_vector(point_b)
    short_angle: float = float(np.arccos(np.clip(vector_a @ vector_b, -1.0, 1.0)))
    if short_angle < 1e-9:  # same point
        return [point_a, point_b]
    # Unit vector at point_a pointing along the short path toward point_b.
    toward_b: np.ndarray = vector_b - (vector_a @ vector_b) * vector_a
    toward_b /= np.linalg.norm(toward_b)
    if long_path:
        toward_b, total_angle = -toward_b, 2.0 * np.pi - short_angle
    else:
        total_angle = short_angle
    n_points: int = max(2, int(np.ceil(total_angle * EARTH_RADIUS_KM / step_km)) + 1)
    points: list[tuple[float, float]] = []
    for angle in np.linspace(0.0, total_angle, n_points):
        x, y, z = vector_a * np.cos(angle) + toward_b * np.sin(angle)
        points.append(
            (
                float(np.degrees(np.arcsin(np.clip(z, -1.0, 1.0)))),
                float(np.degrees(np.arctan2(y, x))),
            )
        )
    return points


def path_darkness(
    point_a: tuple[float, float],
    point_b: tuple[float, float],
    when: datetime.datetime,
    long_path: bool = False,
) -> tuple[str, float]:
    """Classify how dark a path is at one instant.

    A point is dark when the sun is below the sunrise/sunset horizon
    (-0.833 degrees elevation).

    Parameters
    ----------
    point_a, point_b : tuple[float, float]
        Latitude and longitude of the path ends in degrees.
    when : datetime.datetime
        UTC time.
    long_path : bool
        If True, examine the long great-circle path; otherwise the short one.

    Returns
    -------
    tuple[str, float]
        The label and the dark fraction of the path (0 to 1). Labels:
        ``'darkness'`` (both ends dark), ``'partial'`` (one end dark),
        ``'light'`` (both ends lit, more than 80% of the path dark), or
        ``'day'`` (both ends lit, 80% or less of the path dark).
    """
    dark: list[bool] = [
        sun_elevation(lat, lon, when, quiet=True) < SUNRISE_ZENITH_ELEVATION
        for lat, lon in path_points(point_a, point_b, long_path)
    ]
    dark_fraction: float = sum(dark) / len(dark)
    dark_ends: int = dark[0] + dark[-1]
    if dark_ends == 2:
        return "darkness", dark_fraction
    if dark_ends == 1:
        return "partial", dark_fraction
    if dark_fraction > PATH_DARK_FRACTION:
        return "light", dark_fraction
    return "day", dark_fraction


def _solar_parameters(utc_time: datetime.datetime) -> tuple[float, float]:
    # NOAA fractional year (gamma), then the equation of time (minutes) and
    # the solar declination (radians) for a UTC time.
    # See https://gml.noaa.gov/grad/solcalc/solareqns.PDF
    year: int = utc_time.year
    is_leap_year: bool = (year % 4 == 0) and (year % 100 != 0 or year % 400 == 0)
    days_in_year: int = 366 if is_leap_year else 365
    hours: float = utc_time.hour + utc_time.minute / 60.0 + utc_time.second / 3600.0
    gamma: float = (2.0 * np.pi / days_in_year) * (
        (utc_time.timetuple().tm_yday - 1.0) + ((hours - 12.0) / 24.0)
    )
    equation_of_time: float = 229.18 * (
        0.000075
        + 0.001868 * np.cos(gamma)
        - 0.032077 * np.sin(gamma)
        - 0.014615 * np.cos(2.0 * gamma)
        - 0.040849 * np.sin(2.0 * gamma)
    )
    declination: float = (
        0.006918
        - 0.399912 * np.cos(gamma)
        + 0.070257 * np.sin(gamma)
        - 0.006758 * np.cos(2 * gamma)
        + 0.000907 * np.sin(2.0 * gamma)
        - 0.002697 * np.cos(3.0 * gamma)
        + 0.00148 * np.sin(3.0 * gamma)
    )
    return equation_of_time, declination


def subsolar_point(utc_time: datetime.datetime) -> tuple[float, float]:
    """Return the point where the sun is at the zenith (NOAA equations).

    Parameters
    ----------
    utc_time : datetime.datetime
        UTC time.

    Returns
    -------
    tuple[float, float]
        Latitude (the solar declination) and longitude (-180 to 180) in
        degrees, east positive.
    """
    equation_of_time, declination = _solar_parameters(utc_time)
    minutes: float = utc_time.hour * 60.0 + utc_time.minute + utc_time.second / 60.0
    # The hour angle is zero where true solar time (minutes + equation of
    # time + 4 * longitude) is noon (720 minutes); see sun_elevation.
    lon: float = (720.0 - minutes - equation_of_time) / 4.0
    return float(np.degrees(declination)), (lon + 180.0) % 360.0 - 180.0


def sun_elevation(
    lat: float, lon: float, utc_time: datetime.datetime, quiet: bool = False
) -> float:
    """Return the solar elevation (NOAA general solar position equations).

    See https://gml.noaa.gov/grad/solcalc/solareqns.PDF. Atmospheric
    refraction is not included.

    Parameters
    ----------
    lat, lon : float
        Observer latitude and longitude in degrees (east positive).
    utc_time : datetime.datetime
        UTC time.
    quiet : bool
        If False, print the UTC time and day of year (for debugging).

    Returns
    -------
    float
        Sun elevation above the horizon in degrees.
    """
    if not quiet:
        print(
            f"UTC time: {utc_time.isoformat()}"
            f" | Day of year: {utc_time.timetuple().tm_yday}"
        )
    equation_of_time, declination = _solar_parameters(utc_time)
    # NOAA: time_offset = eqtime + 4*longitude - 60*timezone, where timezone is
    # the UTC offset of the clock time used for tst. utc_time is UTC, so the
    # timezone term is 0.
    time_offset: float = equation_of_time + (4 * lon)
    true_solar_time: float = (
        (utc_time.hour * 60.0)
        + utc_time.minute
        + (utc_time.second / 60.0)
        + time_offset
    )
    hour_angle: float = np.radians((true_solar_time / 4.0) - 180.0)
    lat_rad: float = np.radians(lat)
    cos_zenith: float = np.sin(lat_rad) * np.sin(declination) + np.cos(
        lat_rad
    ) * np.cos(declination) * np.cos(hour_angle)
    # Clip guards against rounding just outside [-1, 1] (sun at zenith/nadir).
    zenith_rad: float = np.arccos(np.clip(cos_zenith, -1.0, 1.0))
    return float(np.degrees(np.pi / 2 - zenith_rad))


def sun_times(
    lat: float, lon: float, utc_time: datetime.datetime
) -> dict[str, float | None]:
    """Return sunrise, sunset and solar noon (NOAA equations).

    Sunrise and sunset use a zenith of 90.833 degrees (refraction and the
    size of the solar disk). Where the sun does not cross that horizon on
    this date (polar night or midnight sun), sunrise and sunset are None;
    ``sun_elevation`` at solar noon tells which case applies (below or above
    the horizon).

    Parameters
    ----------
    lat, lon : float
        Observer latitude and longitude in degrees (east positive).
    utc_time : datetime.datetime
        UTC time; its date sets the equation of time and declination.

    Returns
    -------
    dict[str, float or None]
        Keys ``'sunrise'``, ``'sunset'`` and ``'solar_noon'``, in minutes
        after UTC midnight. Values may fall below 0 or above 1440 (the
        previous or next UTC day).
    """
    equation_of_time, declination = _solar_parameters(utc_time)
    lat_rad: float = np.radians(lat)
    solar_noon: float = 720.0 - 4.0 * lon - equation_of_time
    cos_hour_angle: float = np.cos(np.radians(90.833)) / (
        np.cos(lat_rad) * np.cos(declination)
    ) - np.tan(lat_rad) * np.tan(declination)
    if not -1.0 <= cos_hour_angle <= 1.0:
        # > 1: polar night (never rises); < -1: midnight sun (never sets).
        return {"sunrise": None, "sunset": None, "solar_noon": solar_noon}
    hour_angle_deg: float = np.degrees(np.arccos(cos_hour_angle))
    return {
        "sunrise": 720.0 - 4.0 * (lon + hour_angle_deg) - equation_of_time,
        "sunset": 720.0 - 4.0 * (lon - hour_angle_deg) - equation_of_time,
        "solar_noon": solar_noon,
    }


# Sunrise/sunset abbreviations and the window (minutes either side of the
# event) inside which the time is shown relative to it.
SUN_EVENT_ABBREVIATIONS: dict[str, str] = {"sunrise": "SR", "sunset": "SS"}
SUN_EVENT_WINDOW_MINUTES: float = 60.0


def sun_event_offset_text(event: str, offset_minutes: float) -> str:
    """Format a time relative to a sunrise or sunset, e.g. ``'SR+12'``.

    Parameters
    ----------
    event : str
        ``'sunrise'`` or ``'sunset'``.
    offset_minutes : float
        Time minus the event, in minutes (negative: before it).

    Returns
    -------
    str
        ``'SR'`` or ``'SS'`` followed by the signed, rounded offset in
        minutes (``'SS-10'``: 10 minutes before sunset).
    """
    return f"{SUN_EVENT_ABBREVIATIONS[event]}{round(offset_minutes):+d}"


def utc_to_local(
    utc_time: datetime.datetime, zone_name: str | None = None
) -> datetime.datetime:
    """Convert a UTC time to local time in a named timezone.

    Daylight saving time is applied according to the zone's rules on that date.

    Parameters
    ----------
    utc_time : datetime.datetime
        UTC time. A naive datetime (no tzinfo) is taken to be UTC.
    zone_name : str or None
        IANA timezone name, e.g. ``'America/New_York'``. If None, the
        computer's local timezone is used.

    Returns
    -------
    datetime.datetime
        The same instant as a timezone-aware local time.

    Raises
    ------
    zoneinfo.ZoneInfoNotFoundError
        If ``zone_name`` is not a known timezone.
    """
    if utc_time.tzinfo is None:
        utc_time = utc_time.replace(tzinfo=datetime.UTC)
    zone: ZoneInfo | None = ZoneInfo(zone_name) if zone_name else None
    return utc_time.astimezone(zone)


@cache
def _grid_sun_elevation(grid: str, minute: int) -> float:
    # Cached per (grid, minute since epoch) to speed up repeated reports.
    lat, lon = maidenhead_to_latlon(grid)
    utc_time = datetime.datetime.fromtimestamp(minute * 60, tz=datetime.UTC)
    return sun_elevation(lat, lon, utc_time, quiet=True)


def minutes_to_hrmin(minutes: int) -> str:
    """Convert minutes to hours and minutes string."""
    hours: int = minutes // 60
    mins: int = minutes % 60
    return f"{int(hours):02d}:{int(mins):02d}"


def get_reports_xml(force_refresh: bool = False) -> bytes:
    """Return the raw PSKReporter XML for the last 24 hours, using a disk cache.

    If the cache file exists it is read instead of querying PSKReporter, so
    that re-analysis does not repeat the query. Otherwise the data are
    fetched and saved to the cache file.

    Parameters
    ----------
    force_refresh : bool
        If True, query PSKReporter even if a cache file exists.

    Returns
    -------
    bytes
        The raw XML response content.
    """
    if psk_cache_file.is_file() and not force_refresh:
        print(f"Using cached data: {psk_cache_file}")
        with open(psk_cache_file, "rb") as f:
            return f.read()

    response = requests.get(psk_url, params=psk_params, timeout=30)
    response.raise_for_status()
    with open(psk_cache_file, "wb") as f:
        f.write(response.content)
    print(f"Saved {len(response.content)} bytes to {psk_cache_file!s}")
    return response.content


def load_spots(force_refresh: bool = False) -> list[Spot]:
    """Parse the last 24 hours of reception reports into :class:`Spot` objects.

    Reports without valid 4- or 6-character transmitter and receiver grids
    (after truncation to six characters) are skipped.

    Parameters
    ----------
    force_refresh : bool
        If True, query PSKReporter even if a cache file exists.

    Returns
    -------
    list[Spot]
        The parsed reports, with solar elevation at both ends.
    """
    root = ET.fromstring(get_reports_xml(force_refresh))
    spots: list[Spot] = []
    for report in root.findall("receptionReport"):
        timestamp: str | None = report.attrib.get("flowStartSeconds")
        if not timestamp:
            continue
        spot: Spot | None = _make_spot(
            int(timestamp),
            report.attrib.get("senderCallsign", ""),
            report.attrib.get("receiverCallsign", ""),
            report.attrib.get("senderLocator", ""),
            report.attrib.get("receiverLocator", ""),
            int(report.attrib.get("frequency", 0)),
            int(report.attrib.get("sNR", 0)),
            report.attrib.get("mode", ""),
        )
        if spot is not None:
            spots.append(spot)
    return spots


def _make_spot(
    epoch: int,
    tx_call: str,
    rx_call: str,
    tx_grid: str,
    rx_grid: str,
    freq_hz: int,
    snr: int,
    mode: str,
) -> Spot | None:
    # Build a Spot with solar elevations at both ends; None if either grid
    # (truncated to six characters) is not a valid 4- or 6-character locator.
    tx_grid, rx_grid = tx_grid[:6], rx_grid[:6]
    try:
        maidenhead_to_latlon(tx_grid)
        maidenhead_to_latlon(rx_grid)
    except ValueError:
        return None
    minute: int = epoch // 60
    return Spot(
        timestamp=datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC),
        tx_call=tx_call,
        rx_call=rx_call,
        tx_grid=tx_grid,
        rx_grid=rx_grid,
        freq_mhz=freq_hz / 1e6,
        snr=snr,
        mode=mode,
        tx_sun_elev=_grid_sun_elevation(tx_grid, minute),
        rx_sun_elev=_grid_sun_elevation(rx_grid, minute),
    )


def get_wspr_cache_file(band: str) -> Path:
    """Return the disk cache path for a band's WSPR download.

    Parameters
    ----------
    band : str
        Band name, a key of :data:`WSPR_BANDS` (e.g. ``'80m'``).

    Returns
    -------
    Path
        The TSV cache file for that band.
    """
    return Path(__file__).parent / f"propagation_wspr_{band}.tsv"


def get_wspr_tsv(
    band: str,
    station: tuple[float, float],
    station_radius_km: float,
    force_refresh: bool = False,
) -> bytes:
    """Return the last 24 hours of WSPR spots heard near the station.

    Only spots whose receiver is within ``station_radius_km`` of ``station``
    are requested from wspr.live; the transmitter may be anywhere, so the
    target can be changed without a new query. If the band's cache file
    exists it is read instead of querying.

    Parameters
    ----------
    band : str
        Band name, a key of :data:`WSPR_BANDS`.
    station : tuple[float, float]
        Operator latitude and longitude in degrees.
    station_radius_km : float
        Receiver radius around the operator, in kilometers.
    force_refresh : bool
        If True, query wspr.live even if a cache file exists.

    Returns
    -------
    bytes
        Tab-separated rows: epoch, tx call, tx grid, rx call, rx grid,
        frequency (Hz), SNR, mode code.
    """
    cache_file: Path = get_wspr_cache_file(band)
    if cache_file.is_file() and not force_refresh:
        print(f"Using cached data: {cache_file}")
        return cache_file.read_bytes()
    lat, lon = station
    query: str = (
        "SELECT toUnixTimestamp(time), tx_sign, tx_loc, rx_sign, rx_loc,"
        " frequency, snr, code FROM wspr.rx"
        f" WHERE time > now() - INTERVAL 1 DAY AND band = {wspr_params['bands'][band]}"
        f" AND greatCircleDistance(rx_lon, rx_lat, {lon:.4f}, {lat:.4f})"
        f" < {station_radius_km * 1000:.0f} FORMAT TSV"
    )
    response = requests.get(wspr_url, params={"query": query}, timeout=120)
    response.raise_for_status()
    cache_file.write_bytes(response.content)
    print(f"Saved {len(response.content)} bytes to {cache_file}")
    return response.content


def load_wspr_spots(
    band: str,
    station: tuple[float, float],
    station_radius_km: float,
    force_refresh: bool = False,
) -> list[Spot]:
    """Parse the last 24 hours of WSPR spots into :class:`Spot` objects.

    Parameters
    ----------
    band : str
        Band name, a key of :data:`WSPR_BANDS`.
    station : tuple[float, float]
        Operator latitude and longitude in degrees.
    station_radius_km : float
        Receiver radius around the operator, in kilometers (download only).
    force_refresh : bool
        If True, query wspr.live even if a cache file exists.

    Returns
    -------
    list[Spot]
        The parsed spots, with solar elevation at both ends.
    """
    tsv: str = get_wspr_tsv(band, station, station_radius_km, force_refresh).decode()
    spots: list[Spot] = []
    for line in tsv.splitlines():
        epoch, tx_call, tx_grid, rx_call, rx_grid, freq_hz, snr, code = line.split("\t")
        spot: Spot | None = _make_spot(
            int(epoch),
            tx_call,
            rx_call,
            tx_grid,
            rx_grid,
            int(freq_hz),
            int(snr),
            wspr_params["modes"].get(int(code), f"code {code}"),
        )
        if spot is not None:
            spots.append(spot)
    return spots


def select_grayline_spots(
    spots: list[Spot],
    target: tuple[float, float],
    target_radius_km: float,
    station: tuple[float, float],
    station_radius_km: float,
    elev_min: float = GRAYLINE_MIN,
    elev_max: float = GRAYLINE_MAX,
    require_both: bool = True,
    tx_calls: set[str] | None = None,
) -> list[Spot]:
    """Select grayline spots from the target area heard near the station.

    A spot is kept when it passes :func:`select_path_spots` and the sun
    elevation lies between ``elev_min`` and ``elev_max`` at both ends
    (``require_both``) or at either end.

    Parameters
    ----------
    spots : list[Spot]
        Spots to filter.
    target : tuple[float, float]
        Target latitude and longitude in degrees.
    target_radius_km : float
        Radius around the target, in kilometers.
    station : tuple[float, float]
        Operator latitude and longitude in degrees.
    station_radius_km : float
        Radius around the operator, in kilometers.
    elev_min, elev_max : float
        Grayline sun-elevation window in degrees.
    require_both : bool
        If True, both ends must be in the grayline window; otherwise either.
    tx_calls : set[str] or None
        If given, only spots from these transmitting callsigns are kept.

    Returns
    -------
    list[Spot]
        The selected spots, sorted by mode and then by time.
    """
    combine = all if require_both else any
    selected: list[Spot] = [
        spot
        for spot in select_path_spots(
            spots, target, target_radius_km, station, station_radius_km, tx_calls
        )
        if combine(
            elev_min <= elev <= elev_max
            for elev in (spot.tx_sun_elev, spot.rx_sun_elev)
        )
    ]
    return sorted(selected, key=lambda spot: (spot.mode, spot.timestamp))


def select_path_spots(
    spots: list[Spot],
    target: tuple[float, float],
    target_radius_km: float,
    station: tuple[float, float],
    station_radius_km: float,
    tx_calls: set[str] | None = None,
) -> list[Spot]:
    """Select spots from the target area heard near the station.

    A spot is kept when the transmitter is within ``target_radius_km`` of
    ``target`` (and, if ``tx_calls`` is given, its callsign is in that set),
    and the receiver is within ``station_radius_km`` of ``station``.

    Parameters
    ----------
    spots : list[Spot]
        Spots to filter.
    target : tuple[float, float]
        Target latitude and longitude in degrees.
    target_radius_km : float
        Transmitter radius around the target, in kilometers.
    station : tuple[float, float]
        Operator latitude and longitude in degrees.
    station_radius_km : float
        Receiver radius around the operator, in kilometers.
    tx_calls : set[str] or None
        If given, only spots from these transmitting callsigns are kept.

    Returns
    -------
    list[Spot]
        The selected spots, in their original order.
    """
    return [
        spot
        for spot in spots
        if (tx_calls is None or spot.tx_call in tx_calls)
        and great_circle_distance_km(maidenhead_to_latlon(spot.tx_grid), target)
        <= target_radius_km
        and great_circle_distance_km(maidenhead_to_latlon(spot.rx_grid), station)
        <= station_radius_km
    ]


def grayline_intervals(
    location: tuple[float, float],
    start: datetime.datetime,
    end: datetime.datetime,
    elev_min: float = GRAYLINE_MIN,
    elev_max: float = GRAYLINE_MAX,
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    """Return the periods when the sun is in the grayline window at a location.

    The sun elevation is sampled once per minute from ``start`` to ``end``.

    Parameters
    ----------
    location : tuple[float, float]
        Latitude and longitude in degrees.
    start, end : datetime.datetime
        UTC time range to examine.
    elev_min, elev_max : float
        Grayline sun-elevation window in degrees.

    Returns
    -------
    list[tuple[datetime.datetime, datetime.datetime]]
        (begin, end) UTC times of each grayline period, in order.
    """
    step: datetime.timedelta = datetime.timedelta(minutes=1)
    intervals: list[tuple[datetime.datetime, datetime.datetime]] = []
    period_start: datetime.datetime | None = None
    when: datetime.datetime = start
    while when <= end:
        in_window: bool = (
            elev_min <= sun_elevation(*location, when, quiet=True) <= elev_max
        )
        if in_window and period_start is None:
            period_start = when
        elif not in_window and period_start is not None:
            intervals.append((period_start, when))
            period_start = None
        when += step
    if period_start is not None:
        intervals.append((period_start, end))
    return intervals


def test_grayline_calculations(maidenhead: str) -> None:
    """Run a test query and sunrise/sunset for today."""
    lat, lon = maidenhead_to_latlon(maidenhead)
    now = datetime.datetime.now(tz=datetime.UTC)
    print(f"Current UTC time: {now.isoformat()}")
    print(f"Location: {maidenhead} ({lat:.4f}, {lon:.4f})")
    print(f"Sun elevation: {sun_elevation(lat, lon, now, quiet=True):.2f}°")
    times: dict[str, float | None] = sun_times(lat, lon, now)
    utc_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for label, minutes in times.items():
        if minutes is None:
            print(f"    {label:<11} none (polar night or midnight sun)")
            continue
        local_time = utc_to_local(utc_midnight + datetime.timedelta(minutes=minutes))
        print(
            f"    {label:<11} {minutes_to_hrmin(minutes % 1440)} UTC"
            f" ({local_time:%H:%M %Z})"
        )

    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + datetime.timedelta(days=1)
    print("start, end: ", start.isoformat(), end.isoformat())

    intervals = grayline_intervals((lat, lon), start, end)
    print(
        f"Grayline intervals for {maidenhead} ({lat:.4f}, {lon:.4f}) on {start.date()}:"
    )
    for begin, finish in intervals:
        print(
            f"  {begin.time()} - {finish.time()}  ({utc_to_local(begin):%H:%M %Z} - {utc_to_local(finish):%H:%M %Z})"
        )


# ANSI colors for the path table: (short path, long path) for the narrow
# margin and for the 60-minute margin. Orange uses the 256-color palette.
NARROW_PATH_COLORS: tuple[str, str] = ("\033[32m", "\033[33m")  # green, yellow
WIDE_PATH_COLORS: tuple[str, str] = ("\033[35m", "\033[38;5;208m")  # magenta, orange
ANSI_RESET: str = "\033[0m"
WIDE_DELTA_MINUTES: int = 60
SUNRISE_ZENITH_ELEVATION: float = -0.833  # degrees; sun_times() horizon
MAX_LISTED_SPOTS: int = 5  # spots listed per path-table row
# Station terminators, in the order path-table rows are grouped.
STATION_EVENTS: tuple[str, ...] = ("sunrise", "sunset", "night")
# Both ends lit: the path is "light" (not "day") above this dark fraction.
PATH_DARK_FRACTION: float = 0.8


@dataclass(frozen=True)
class PathOpening:
    """A short-path darkness window or a long-path terminator event.

    Attributes
    ----------
    kind : str
        ``'short'`` (both ends dark) or ``'long'`` (west sunrise near east
        sunset).
    delta_minutes : int
        Time margin applied at each end of the path, in minutes.
    start, end : datetime.datetime
        UTC times. Short path: the darkness window, widened by the margin.
        Long path: the earlier and later of west sunrise and east sunset.
    station_event : str
        The station terminator the opening is tied to: ``'sunrise'`` (the
        window ends at, or the long-path event is, the station's sunrise),
        ``'sunset'`` (the window starts at, or the event is, the station's
        sunset), or ``'night'`` (a short-path window touching neither, or
        both, station terminators).
    """

    kind: str
    delta_minutes: int
    start: datetime.datetime
    end: datetime.datetime
    station_event: str


def _utc_midnight(date: datetime.date) -> datetime.datetime:
    # Start of a UTC day as an aware datetime.
    return datetime.datetime(date.year, date.month, date.day, tzinfo=datetime.UTC)


def _sun_events(
    location: tuple[float, float], date: datetime.date
) -> dict[str, list[datetime.datetime]]:
    # UTC sunrise and sunset times for the day before, the date, and the day
    # after, so nights and event pairs that cross midnight are found. Polar
    # days (no sunrise or sunset) contribute no events.
    events: dict[str, list[datetime.datetime]] = {"sunrise": [], "sunset": []}
    for offset in (-1, 0, 1):
        midnight: datetime.datetime = _utc_midnight(
            date + datetime.timedelta(days=offset)
        )
        times: dict[str, float | None] = sun_times(
            *location, midnight + datetime.timedelta(hours=12)
        )
        for key, event_times in events.items():
            minutes: float | None = times[key]
            if minutes is not None:
                event_times.append(midnight + datetime.timedelta(minutes=minutes))
    return events


def _nights(
    location: tuple[float, float],
    events: dict[str, list[datetime.datetime]],
    date: datetime.date,
) -> list[tuple[datetime.datetime, datetime.datetime]]:
    # Dark intervals (sunset to the next sunrise). With no events (polar day),
    # the location is dark for the whole span during polar night, or never
    # during midnight sun.
    if not events["sunrise"] and not events["sunset"]:
        midnight: datetime.datetime = _utc_midnight(date)
        noon_elevation: float = sun_elevation(
            *location, midnight + datetime.timedelta(hours=12), quiet=True
        )
        if noon_elevation < SUNRISE_ZENITH_ELEVATION:
            return [
                (
                    midnight - datetime.timedelta(days=1),
                    midnight + datetime.timedelta(days=2),
                )
            ]
        return []
    nights: list[tuple[datetime.datetime, datetime.datetime]] = []
    for sunset in events["sunset"]:
        later_sunrises: list[datetime.datetime] = [
            sunrise for sunrise in events["sunrise"] if sunrise > sunset
        ]
        if later_sunrises:
            nights.append((sunset, min(later_sunrises)))
    return nights


def _target_is_east(station: tuple[float, float], target: tuple[float, float]) -> bool:
    # True if the target is east of the station, comparing longitudes the
    # short way around (difference wrapped to +/-180 degrees).
    return ((target[1] - station[1] + 180.0) % 360.0) - 180.0 > 0


def _nearest(
    when: datetime.datetime, candidates: list[datetime.datetime]
) -> datetime.datetime | None:
    # Candidate time closest to `when`, or None if there are none.
    return min(candidates, key=lambda t: abs(t - when), default=None)


def find_path_openings(
    station: tuple[float, float],
    target: tuple[float, float],
    date: datetime.date,
    delta_minutes: int,
) -> list[PathOpening]:
    """Find short-path darkness windows and long-path events for a date.

    The east and west ends are chosen by longitude, compared the short way
    around (difference wrapped to +/-180 degrees).

    - Short path: both ends are dark at the same time, i.e. after sunset at
      one end and before sunrise at the other. The window runs from the
      later sunset to the earlier sunrise, widened by ``delta_minutes`` at
      each end.
    - Long path: sunrise at the west end falls within ``delta_minutes`` of
      sunset at the east end (the station's sunrise when it is the west end,
      its sunset when it is the east end), and west sunrise is later than
      east sunrise.

    Parameters
    ----------
    station, target : tuple[float, float]
        Latitude and longitude in degrees (east positive).
    date : datetime.date
        UTC date; openings that overlap this day are returned.
    delta_minutes : int
        Time margin at each end of the path, in minutes.

    Returns
    -------
    list[PathOpening]
        Short-path windows, then long-path events, each in time order.
    """
    delta: datetime.timedelta = datetime.timedelta(minutes=delta_minutes)
    day_start: datetime.datetime = _utc_midnight(date)
    day_end: datetime.datetime = day_start + datetime.timedelta(days=1)
    station_events = _sun_events(station, date)
    target_events = _sun_events(target, date)

    openings: list[PathOpening] = []
    for station_night in _nights(station, station_events, date):
        for target_night in _nights(target, target_events, date):
            start: datetime.datetime = max(station_night[0], target_night[0]) - delta
            end: datetime.datetime = min(station_night[1], target_night[1]) + delta
            if start < end and start < day_end and end > day_start:
                ends_at_station_sunrise: bool = station_night[1] <= target_night[1]
                starts_at_station_sunset: bool = station_night[0] >= target_night[0]
                if ends_at_station_sunrise == starts_at_station_sunset:
                    station_event: str = "night"
                elif ends_at_station_sunrise:
                    station_event = "sunrise"
                else:
                    station_event = "sunset"
                openings.append(
                    PathOpening("short", delta_minutes, start, end, station_event)
                )
    openings.sort(key=lambda opening: opening.start)

    station_is_west: bool = _target_is_east(station, target)
    if station_is_west:
        west_events, east_events = station_events, target_events
    else:
        west_events, east_events = target_events, station_events
    long_openings: list[PathOpening] = []
    for west_sunrise in west_events["sunrise"]:
        if not day_start <= west_sunrise < day_end:
            continue
        east_sunset = _nearest(west_sunrise, east_events["sunset"])
        east_sunrise = _nearest(west_sunrise, east_events["sunrise"])
        if (
            east_sunset is not None
            and east_sunrise is not None
            and abs(west_sunrise - east_sunset) <= delta
            and west_sunrise > east_sunrise
        ):
            long_openings.append(
                PathOpening(
                    "long",
                    delta_minutes,
                    min(west_sunrise, east_sunset),
                    max(west_sunrise, east_sunset),
                    # The station's own terminator in the event.
                    "sunrise" if station_is_west else "sunset",
                )
            )
    return openings + long_openings


def _spot_summary(spots: list[Spot]) -> str:
    # "N spots: HH:MM TX>RX SNR, ... +M more" for a time-ordered spot list.
    listed: str = ", ".join(
        f"{spot.timestamp:%H:%M} {spot.tx_call}>{spot.rx_call} {spot.snr}"
        for spot in spots[:MAX_LISTED_SPOTS]
    )
    more: int = len(spots) - MAX_LISTED_SPOTS
    return f"{len(spots)} spots: {listed}" + (f" +{more} more" if more > 0 else "")


def _sun_datetimes(
    location: tuple[float, float], midnight: datetime.datetime
) -> dict[str, datetime.datetime | None]:
    # UTC sunrise and sunset for the day starting at `midnight` (None if polar).
    times: dict[str, float | None] = sun_times(
        *location, midnight + datetime.timedelta(hours=12)
    )
    sun: dict[str, datetime.datetime | None] = {}
    for key in ("sunrise", "sunset"):
        minutes: float | None = times[key]
        sun[key] = (
            None if minutes is None else midnight + datetime.timedelta(minutes=minutes)
        )
    return sun


def _sun_line(grid: str, role: str, sun: dict[str, datetime.datetime | None]) -> str:
    # One header line: grid, role, and the UTC (and local) sunrise and sunset.
    parts: list[str] = []
    for key, when in sun.items():
        if when is None:
            parts.append(f"{key} none (polar)")
            continue
        parts.append(f"{key} {when:%m-%d %H:%M} UTC ({utc_to_local(when):%H:%M %Z})")
    return f"  {grid:<6} ({role:<12}): " + " | ".join(parts)


def _print_path_summary(
    target_sun: dict[str, dict[str, datetime.datetime | None]],
    rows_by_delta: dict[int, list[tuple[str, PathOpening]]],
    colors_by_delta: dict[int, tuple[str, str]],
) -> None:
    # Earliest and latest target sunrise and sunset over the target grids,
    # then the earliest start and latest end of each group of openings
    # (margin, path type, station terminator), with the grid of each.
    print(f"Summary over {len(target_sun)} target grid(s), UTC:")
    for key in ("sunrise", "sunset"):
        events: list[tuple[datetime.datetime, str]] = [
            (when, grid) for grid, sun in target_sun.items() if (when := sun[key])
        ]
        if not events:
            print(f"  target {key:<8} none (polar)")
            continue
        earliest, latest = min(events), max(events)
        print(
            f"  target {key:<8} earliest {earliest[0]:%m-%d %H:%M} ({earliest[1]}),"
            f" latest {latest[0]:%m-%d %H:%M} ({latest[1]})"
        )
    for delta, rows in rows_by_delta.items():
        for kind, color in zip(("short", "long"), colors_by_delta[delta]):
            for event in STATION_EVENTS:
                group: list[tuple[str, PathOpening]] = [
                    (grid, opening)
                    for grid, opening in rows
                    if opening.kind == kind and opening.station_event == event
                ]
                if not group:
                    continue
                first = min(group, key=lambda row: row[1].start)
                last = max(group, key=lambda row: row[1].end)
                print(
                    f"{color}  Δ{delta:<3} {kind:<5} at station {event:<7}"
                    f" earliest start {first[1].start:%m-%d %H:%M} ({first[0]}),"
                    f" latest end {last[1].end:%m-%d %H:%M} ({last[0]}){ANSI_RESET}"
                )


def print_path_table(
    station_grid: str,
    target_grids: list[str],
    date: datetime.date,
    delta_minutes: int = 10,
    spots: list[Spot] | None = None,
    station_radius_km: float = 2000.0,
    target_radius_km: float = 1000.0,
) -> None:
    """Print sunrise/sunset and the path openings to one or more target grids.

    Openings are computed for each target grid and listed in one table, for
    ``delta_minutes`` and for a 60-minute margin. Rows are colored green
    (short path) and yellow (long path) for ``delta_minutes``, and magenta
    (short path) and orange (long path) for 60 minutes. Local times use the
    computer's timezone. If ``spots`` are given, spots on the path to a row's
    grid (either direction, ends within the radii) whose time falls inside
    the opening are summarized at the right of the row.

    Parameters
    ----------
    station_grid : str
        Maidenhead locator of the station.
    target_grids : list[str]
        Maidenhead locators of the target (one grid, or a region's grids).
    date : datetime.date
        UTC date to examine.
    delta_minutes : int
        Narrow time margin at each end of the path, in minutes.
    spots : list[Spot] or None
        WSPR and/or PSKReporter spots to match against the openings.
    station_radius_km, target_radius_km : float
        Radius around the station and around each target grid for matching
        spots, in kilometers.
    """
    station: tuple[float, float] = maidenhead_to_latlon(station_grid)
    targets: dict[str, tuple[float, float]] = {
        grid: maidenhead_to_latlon(grid) for grid in target_grids
    }

    print(
        f"Path {station_grid} (station) - {', '.join(targets)} (target) on {date} UTC"
    )
    midnight: datetime.datetime = _utc_midnight(date)
    print(_sun_line(station_grid, "station", _sun_datetimes(station, midnight)))
    target_sun: dict[str, dict[str, datetime.datetime | None]] = {
        grid: _sun_datetimes(target, midnight) for grid, target in targets.items()
    }
    for grid, target in targets.items():
        end: str = "east" if _target_is_east(station, target) else "west"
        print(_sun_line(grid, f"target, {end}", target_sun[grid]))

    path_spots_by_grid: dict[str, list[Spot]] = {}
    if spots:
        for grid, target in targets.items():
            path_spots_by_grid[grid] = sorted(
                set(
                    select_path_spots(
                        spots, target, target_radius_km, station, station_radius_km
                    )
                    + select_path_spots(
                        spots, station, station_radius_km, target, target_radius_km
                    )
                ),
                key=lambda spot: spot.timestamp,
            )
        region_spot_count: int = len(set().union(*path_spots_by_grid.values()))
        print(
            f"  Spots: {len(spots):,} loaded"
            f" ({min(s.timestamp for s in spots):%m-%d %H:%M} to"
            f" {max(s.timestamp for s in spots):%m-%d %H:%M} UTC),"
            f" {region_spot_count:,} on these paths (station"
            f" {station_radius_km:.0f} km, target {target_radius_km:.0f} km)"
        )
    else:
        print("  Spots: none loaded; showing computed paths and times only")

    colors_by_delta: dict[int, tuple[str, str]] = {
        delta_minutes: NARROW_PATH_COLORS,
        WIDE_DELTA_MINUTES: WIDE_PATH_COLORS,
    }
    narrow_short, narrow_long = NARROW_PATH_COLORS
    wide_short, wide_long = WIDE_PATH_COLORS
    print(
        f"Legend: {narrow_short}short Δ{delta_minutes}{ANSI_RESET}"
        f"  {narrow_long}long Δ{delta_minutes}{ANSI_RESET}"
        f"  {wide_short}short Δ{WIDE_DELTA_MINUTES}{ANSI_RESET}"
        f"  {wide_long}long Δ{WIDE_DELTA_MINUTES}{ANSI_RESET}"
        "  (Δ = margin in minutes at each end; At = station terminator)"
    )
    print(
        "Dark: path at the window midpoint (Δ = 0) or long-path event;"
        " darkness = both ends dark, partial = one end, light = neither"
        f" but >{PATH_DARK_FRACTION:.0%} of path dark, day = otherwise"
    )
    # Two header rows so "% of path dark" fits a narrow column.
    header_top: str = f"{'':>5}  {'':<6} {'':<7} {'':<6} {'':<8} {'% of path':>9}"
    header: str = (
        f"{'Delta':>5}  {'Path':<6} {'At':<7} {'Grid':<6} {'Dark':<8} {'dark':>9}"
        f"  {'Start (UTC)':<11}  {'End (UTC)':<11}  {'Start (local)':<15}"
        f"  {'End (local)':<15}"
    )
    print(header_top)
    print(header)
    print("-" * len(header))
    rows_by_delta: dict[int, list[tuple[str, PathOpening]]] = {}
    for delta, colors in colors_by_delta.items():
        rows_by_delta[delta] = [
            (grid, opening)
            for grid, target in targets.items()
            for opening in find_path_openings(station, target, date, delta)
        ]
        for kind, color in zip(("short", "long"), colors):
            rows: list[tuple[str, PathOpening]] = sorted(
                (row for row in rows_by_delta[delta] if row[1].kind == kind),
                key=lambda row: (
                    STATION_EVENTS.index(row[1].station_event),
                    row[1].start,
                    row[0],
                ),
            )
            if not rows:
                print(f"{delta:>5}  {kind:<6} none")
                continue
            for grid, opening in rows:
                window_spots: list[Spot] = [
                    spot
                    for spot in path_spots_by_grid.get(grid, [])
                    if opening.start <= spot.timestamp <= opening.end
                ]
                summary: str = (
                    f"  {_spot_summary(window_spots)}" if window_spots else ""
                )
                # Margins widen both ends equally, so the midpoint is that of
                # the delta = 0 window (or of the long-path sunrise/sunset).
                label, dark_fraction = path_darkness(
                    station,
                    targets[grid],
                    opening.start + (opening.end - opening.start) / 2,
                    long_path=kind == "long",
                )
                print(
                    f"{color}{delta:>5}  {kind:<6} {opening.station_event:<7}"
                    f" {grid:<6} {label:<8} {dark_fraction:>9.0%}"
                    f"  {opening.start:%m-%d %H:%M}"
                    f"  {opening.end:%m-%d %H:%M}"
                    f"  {utc_to_local(opening.start):%m-%d %H:%M %Z}"
                    f"  {utc_to_local(opening.end):%m-%d %H:%M %Z}{ANSI_RESET}"
                    f"{summary}"
                )
    print()
    _print_path_summary(target_sun, rows_by_delta, colors_by_delta)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Grayline propagation analysis")
    parser.add_argument(
        "--paths",
        action="store_true",
        help="Show short/long path openings for --station and --target on --date"
        " (from sunrise/sunset only, no spot reports)",
    )
    parser.add_argument(
        "--date",
        type=datetime.date.fromisoformat,
        default=None,
        help="UTC date for --paths, YYYY-MM-DD (default: today)",
    )
    parser.add_argument(
        "--delta",
        type=int,
        default=10,
        help="Time margin in minutes at each end of the path for --paths",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run a test query and sunrise/sunset for today",
    )

    parser.add_argument(
        "--target",
        type=str,
        help="Set target location",
    )
    parser.add_argument(
        "--target-region",
        choices=list(maidenhead_map),
        default=None,
        help="--paths: use this region's grids from maidenhead_map as the target"
        " (instead of --target)",
    )
    parser.add_argument(
        "--station",
        type=str,
        default="FM05kw",
        help="Set station location",
    )
    parser.add_argument(
        "--show-all",
        action="store_true",
        default=False,
        help="Show all grayline spots in the last 24 hours",
    )

    parser.add_argument(
        "--source",
        choices=["psk", "wspr", "both"],
        default="wspr",
        help="Spot source: PSKReporter, wspr.live, or both",
    )
    parser.add_argument(
        "--band",
        choices=list(wspr_params["bands"]),
        default="80m",
        help="WSPR band",
    )
    parser.add_argument(
        "--station-radius",
        type=float,
        default=2000.0,
        help="WSPR download: receivers within this many km of the station"
        " (also the station radius for matching spots with --paths)",
    )
    parser.add_argument(
        "--target-radius",
        type=float,
        default=1000.0,
        help="--paths: match spots with an end within this many km of the target",
    )

    args = parser.parse_args()
    if args.test:
        test_grayline_calculations(args.station)
        exit(0)
    target_grids: list[str] = []
    if args.paths:
        # Check the target before loading spots, which can take a while.
        if (args.target is None) == (args.target_region is None):
            parser.error("--paths requires one of --target or --target-region")
        target_grids = (
            maidenhead_map[args.target_region] if args.target_region else [args.target]
        )

    # Summarize grayline spots in the last 24 hours.
    # first, all spots with grayline data.
    # second print those out.
    # third, print reported grayline spots that also are
    # in the local grayline time window (by time and sun elevation at both ends).
    # WSPR is downloaded only for receivers near the station, so the
    # station location is needed before loading.
    station_location: tuple[float, float] = maidenhead_to_latlon(args.station)

    all_spots: list[Spot] = []
    try:
        if args.source in ("psk", "both"):
            all_spots += load_spots(FORCE_REFRESH)
        if args.source in ("wspr", "both"):
            all_spots += load_wspr_spots(
                args.band, station_location, args.station_radius, FORCE_REFRESH
            )
    except (requests.RequestException, OSError, ValueError, ET.ParseError) as err:
        # The path table is computed from sunrise/sunset alone, so it can be
        # shown without spots; the other reports need them.
        if not args.paths:
            raise
        print(f"Spot data not available ({err}).")

    if args.paths:
        print_path_table(
            args.station,
            target_grids,
            args.date or datetime.datetime.now(tz=datetime.UTC).date(),
            args.delta,
            all_spots,
            args.station_radius,
            args.target_radius,
        )
        exit(0)

    grayline_count: int = sum(
        GRAYLINE_MIN <= s.tx_sun_elev <= GRAYLINE_MAX
        and GRAYLINE_MIN <= s.rx_sun_elev <= GRAYLINE_MAX
        for s in all_spots
    )
    print(f"Total spots: {len(all_spots)} | Grayline spots: {grayline_count}")

    if args.show_all:
        for s in all_spots:
            if (
                GRAYLINE_MIN <= s.tx_sun_elev <= GRAYLINE_MAX
                and GRAYLINE_MIN <= s.rx_sun_elev <= GRAYLINE_MAX
            ):
                print(
                    f"{s.timestamp:%Y-%m-%d %H:%M} | {s.tx_call:<10} "
                    f"({s.tx_grid:6s}) -> {s.rx_call:<10} ({s.rx_grid}) | "
                    f"{s.freq_mhz:8.3f} MHz | SNR: {int(s.snr):4d} dB | Mode: {s.mode:>4s} | "
                    f"Tx sun elev: {s.tx_sun_elev:5.1f}° | Rx sun elev: {s.rx_sun_elev:5.1f}° "
                    f"Dist: {great_circle_distance_km(maidenhead_to_latlon(s.tx_grid), maidenhead_to_latlon(s.rx_grid)):7.1f} km"
                )

    print("=" * 80)
    print("Grayline spots in the local grayline window:")
    # Define a target location and radius (e.g., 50 km around the operator).
    target_location: tuple[float, float] = maidenhead_to_latlon(args.station)
    target_radius_km: float = 150.0  # 150 km radius
    station_location: tuple[float, float] = (
        target_location  # Assuming the operator is at the target location
    )
    station_radius_km: float = 150.0  # 50 km radius

    grayline_spots: list[Spot] = select_grayline_spots(
        all_spots,
        target_location,
        target_radius_km,
        station_location,
        station_radius_km,
        elev_min=GRAYLINE_MIN,
        elev_max=GRAYLINE_MAX,
        require_both=True,
    )

    for s in grayline_spots:
        print(
            f"{s.timestamp:%Y-%m-%d %H:%M} | {s.tx_call:<10} ({s.tx_grid}) -> {s.rx_call:<10} ({s.rx_grid:6s}) | "
            f"{s.freq_mhz:8.3f} MHz | SNR: {s.snr:4.1f} dB | Mode: {s.mode:>4s} | "
            f"Tx sun elev: {s.tx_sun_elev:5.1f}° | Rx sun elev: {s.rx_sun_elev:5.1f}°"
            f"Dist: {great_circle_distance_km(maidenhead_to_latlon(s.tx_grid), maidenhead_to_latlon(s.rx_grid)):7.1f} km"
        )
