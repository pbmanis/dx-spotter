"""Space-weather indices and propagation maps for the top-bar readout.

Copied from the Elecraft K2/K3 controller (``elecraftlib/src/spacewx``).

Sources:

* HamQSL (``solarxml.php``) — solar flux, sunspot number, A and K indices,
  proton and electron flux, X-ray class and geomagnetic field;
* NASA DONKI — geomagnetic storm level (needs an API key; NASA's
  ``DEMO_KEY`` works with a low rate limit);
* NOAA SWPC — the last 7 days of GOES X-ray flux and the last day of
  solar-wind Bz, for the plot window;
* KC2G — the current MUF and foF2 map images (SVG), cached for 15 minutes.

All fetches block; run them in a background thread.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from version import __version__

_USER_AGENT: str = f"DXSpotter-{__version__}"
_HAMQSL_URL: str = "https://www.hamqsl.com/solarxml.php"
_DONKI_URL: str = "https://api.nasa.gov/DONKI/GST"
_SWPC_BASE: str = "https://services.swpc.noaa.gov"

_MAP_REFRESH_S: float = 15 * 60  # minimum time between fetches of one map
_MAP_URLS: dict[str, str] = {
    "muf": "https://prop.kc2g.com/renders/current/mufd-normal-now.svg",
    "fof2": "https://prop.kc2g.com/renders/current/fof2-normal-now.svg",
}
_MAP_TITLES: dict[str, str] = {
    "muf": "MUF Map",
    "fof2": "foF2 Map",
}


@dataclass(frozen=True)
class SpaceWeatherData:
    """One set of space-weather values and plot samples.

    Index values are display strings, ``'--'`` when not reported.

    Attributes
    ----------
    fetched_at : datetime
        When the data were fetched (UTC).
    sfi, sunspots, a_index, k_index : str
        Solar flux index, sunspot number, A and K indices.
    geomagnetic : str
        Geomagnetic storm level (e.g. ``'G1 (Kp 5)'``) or field condition.
    proton_flux, electron_flux, xray_class : str
        Proton and electron flux and the current X-ray class.
    xray_series : dict[str, tuple[tuple[float, float], ...]]
        GOES X-ray flux samples ``(unix_time, W/m²)`` by series name
        (e.g. ``'GOES-18 long'``).
    bz_series : tuple[tuple[float, float], ...]
        Solar-wind Bz samples ``(unix_time, nT)``.
    errors : tuple[str, ...]
        One message for each source that failed.
    """

    fetched_at: datetime
    sfi: str = "--"
    sunspots: str = "--"
    a_index: str = "--"
    k_index: str = "--"
    geomagnetic: str = "--"
    proton_flux: str = "--"
    electron_flux: str = "--"
    xray_class: str = "--"
    xray_series: dict[str, tuple[tuple[float, float], ...]] = field(
        default_factory=dict
    )
    bz_series: tuple[tuple[float, float], ...] = ()
    errors: tuple[str, ...] = ()


@dataclass
class _CachedMap:
    svg: bytes
    fetched_at: float


_map_cache: dict[str, _CachedMap] = {}


def _read_url(url: str, timeout: float = 8.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _read_json(url: str) -> object:
    return json.loads(_read_url(url))


def _as_float(value: object) -> float | None:
    # A finite float from a JSON value, or None.
    if not isinstance(value, (int, float, str)):
        return None
    try:
        number: float = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _xml_value(root: ET.Element, *names: str) -> str:
    # Text of the first named element with a value; "--" if none reported.
    for name in names:
        node = root.find(f".//{name}")
        if node is not None and node.text:
            value: str = node.text.strip()
            if value.lower() in {"norpt", "no report", "n/a"}:
                return "--"
            if value:
                return value
    return "--"


def _epoch(value: object) -> float | None:
    # Unix time of an ISO-8601 time string (UTC if no zone), or None.
    if not isinstance(value, str):
        return None
    try:
        parsed: datetime = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _api_key_for_nasa(api_key: str) -> str:
    # NASA's documented spelling is DEMO_KEY; accept DEMO-KEY too.
    key: str = api_key.strip()
    return "DEMO_KEY" if key.upper() in {"DEMO-KEY", "DEMO_KEY"} else key


def _geomagnetic_from_donki(api_key: str, errors: list[str]) -> str:
    # Storm level from the largest Kp of the NASA DONKI geomagnetic storms
    # of the last 3 days: "G1 (Kp 5)" ... "G5 (Kp 9)", "Quiet", or "--".
    query: str = urllib.parse.urlencode(
        {
            "startDate": (date.today() - timedelta(days=3)).isoformat(),
            "endDate": date.today().isoformat(),
            "api_key": _api_key_for_nasa(api_key),
        }
    )
    try:
        events = _read_json(f"{_DONKI_URL}?{query}")
    except urllib.error.HTTPError as exc:
        errors.append(f"NASA DONKI: HTTP {exc.code}")
        return "--"
    except urllib.error.URLError as exc:
        errors.append(f"NASA DONKI network failure ({type(exc.reason).__name__})")
        return "--"
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"NASA DONKI failure ({type(exc).__name__})")
        return "--"
    if not isinstance(events, list):
        errors.append("NASA DONKI returned an unexpected response.")
        return "--"

    largest_kp: float | None = None
    for event in events:
        if not isinstance(event, dict):
            continue
        for observation in event.get("allKpIndex", []):
            if isinstance(observation, dict):
                kp = _as_float(observation.get("kpIndex"))
                if kp is not None and (largest_kp is None or kp > largest_kp):
                    largest_kp = kp
    if largest_kp is None:
        return "Quiet"
    if largest_kp < 5:
        return f"Quiet (Kp {largest_kp:g})"
    level: int = min(int(largest_kp) - 4, 5)  # Kp 5 -> G1 ... Kp 9 -> G5
    return f"G{level} (Kp {largest_kp:g})"


def _fetch_hamqsl(errors: list[str]) -> dict[str, str]:
    try:
        root: ET.Element = ET.fromstring(_read_url(_HAMQSL_URL))
    except (OSError, ET.ParseError) as exc:
        errors.append(f"Solar indices: {exc}")
        return {}
    return {
        "sfi": _xml_value(root, "solarflux"),
        "sunspots": _xml_value(root, "sunspots"),
        "a_index": _xml_value(root, "aindex"),
        "k_index": _xml_value(root, "kindex"),
        "proton_flux": _xml_value(root, "protonflux"),
        "electron_flux": _xml_value(root, "electronflux", "electonflux"),
        "xray_class": _xml_value(root, "xray"),
        "geomagnetic": _xml_value(root, "geomagfield"),
    }


def _fetch_xray_series(
    errors: list[str],
) -> dict[str, tuple[tuple[float, float], ...]]:
    # GOES-18 and GOES-19 long (0.1-0.8 nm) and short (0.05-0.4 nm) X-ray
    # flux samples of the last 7 days.
    series: dict[str, list[tuple[float, float]]] = {
        "GOES-18 long": [],
        "GOES-18 short": [],
        "GOES-19 long": [],
        "GOES-19 short": [],
    }
    for product in ("primary", "secondary"):
        url: str = f"{_SWPC_BASE}/json/goes/{product}/xrays-7-day.json"
        try:
            rows = _read_json(url)
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"GOES {product} X-ray: {exc}")
            continue
        if not isinstance(rows, list):
            errors.append(f"GOES {product} X-ray returned an unexpected response.")
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            satellite_value: str = str(row.get("satellite", ""))
            if "18" in satellite_value:
                satellite = "GOES-18"
            elif "19" in satellite_value:
                satellite = "GOES-19"
            else:
                continue
            energy: str = str(row.get("energy", "")).lower()
            if "0.1-0.8" in energy:
                channel = "long"
            elif "0.05-0.4" in energy:
                channel = "short"
            else:
                continue
            timestamp = _epoch(row.get("time_tag"))
            flux = _as_float(row.get("flux", row.get("observed_flux")))
            if timestamp is not None and flux is not None and flux > 0:
                series[f"{satellite} {channel}"].append((timestamp, flux))
    return {name: tuple(sorted(set(samples))) for name, samples in series.items()}


def _fetch_bz_series(errors: list[str]) -> tuple[tuple[float, float], ...]:
    # Solar-wind Bz (GSM) 1-minute samples from the active spacecraft.
    try:
        rows = _read_json(f"{_SWPC_BASE}/json/rtsw/rtsw_mag_1m.json")
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"Solar-wind Bz: {exc}")
        return ()
    if not isinstance(rows, list) or not rows:
        errors.append("Solar-wind Bz returned an unexpected response.")
        return ()
    result: list[tuple[float, float]] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("active"):
            continue
        timestamp = _epoch(row.get("time_tag"))
        bz = _as_float(row.get("bz_gsm"))
        if timestamp is not None and bz is not None:
            result.append((timestamp, bz))
    return tuple(sorted(set(result)))


def fetch_space_weather(api_key: str = "DEMO-KEY") -> SpaceWeatherData:
    """Fetch the current indices and the recent X-ray and solar-wind series.

    Each source is fetched separately: a failure is recorded in
    :attr:`SpaceWeatherData.errors` without losing the other sources' values.
    Blocking: run in a background thread.

    Parameters
    ----------
    api_key : str, optional
        NASA DONKI API key.  Default ``'DEMO-KEY'`` (NASA's ``DEMO_KEY``).

    Returns
    -------
    SpaceWeatherData
        The values fetched.
    """
    errors: list[str] = []
    summary: dict[str, str] = _fetch_hamqsl(errors)
    geomagnetic: str = _geomagnetic_from_donki(api_key, errors)
    if geomagnetic in {"Quiet", "--"} and summary.get("geomagnetic", "--") != "--":
        geomagnetic = summary["geomagnetic"]
    return SpaceWeatherData(
        fetched_at=datetime.now(UTC),
        sfi=summary.get("sfi", "--"),
        sunspots=summary.get("sunspots", "--"),
        a_index=summary.get("a_index", "--"),
        k_index=summary.get("k_index", "--"),
        geomagnetic=geomagnetic,
        proton_flux=summary.get("proton_flux", "--"),
        electron_flux=summary.get("electron_flux", "--"),
        xray_class=summary.get("xray_class", "--"),
        xray_series=_fetch_xray_series(errors),
        bz_series=_fetch_bz_series(errors),
        errors=tuple(errors),
    )


def map_title(kind: str) -> str:
    """Return the display title of a propagation map.

    Parameters
    ----------
    kind : str
        ``'muf'`` or ``'fof2'``.

    Returns
    -------
    str
        E.g. ``'MUF Map'``.
    """
    return _MAP_TITLES[kind]


def fetch_prop_map(kind: str, force: bool = False) -> bytes:
    """Return the current KC2G propagation map image.

    A map fetched in the last 15 minutes is returned from the cache.
    Blocking: run in a background thread.

    Parameters
    ----------
    kind : str
        ``'muf'`` or ``'fof2'``.
    force : bool, optional
        Fetch even if the cached map is recent.  Default ``False``.

    Returns
    -------
    bytes
        The SVG document.

    Raises
    ------
    OSError
        When the download fails.
    """
    cached: _CachedMap | None = _map_cache.get(kind)
    now: float = time.monotonic()
    if cached is not None and not force and now - cached.fetched_at < _MAP_REFRESH_S:
        return cached.svg
    svg: bytes = _read_url(_MAP_URLS[kind])
    _map_cache[kind] = _CachedMap(svg=svg, fetched_at=now)
    return svg
