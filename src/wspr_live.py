"""wspr.live "who heard me" poller and map query for DX Spotter.

Asks the public wspr.live database (https://wspr.live, a read-only ClickHouse
query interface) every few minutes for WSPR spots in which the operator's
callsign was the transmitter, and passes each report not seen before to a
callback. Spots reach wspr.live a few minutes after their 2-minute slot, so
every query covers a window longer than the poll interval and reports are
de-duplicated by their wsprnet id.

:func:`fetch_map_spots` makes a one-time query for the spots in which the
operator's callsign was either the transmitter or the receiver, for the WSPR
mode of the World Map (:mod:`grayline_view`).

Queries follow the wspr.live usage notes: GET requests only, filtered by time,
and far below the limit of 20 requests per minute. The service is free for
non-commercial use. Times in the database are UTC slot starts.

The poller runs on a daemon thread; the callback is invoked on that thread, so
it must only use thread-safe calls (Qt signals), as with the other listeners.

Example usage::

    poller = WsprLivePoller(callsign="NC3G", on_report=my_callback)
    poller.start()
    # ... later ...
    poller.stop()
"""

from __future__ import annotations

import calendar
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable

import connection_log

WSPR_LIVE_URL: str = "https://db1.wspr.live/"
POLL_INTERVAL_S: float = 300.0
WINDOW_MINUTES: int = 60
MAX_ROWS: int = 500
MAP_MAX_ROWS: int = 2000  # newest spots kept by fetch_map_spots
_MAX_SEEN_IDS: int = 5000

# wspr.live band codes (the leading digits of the frequency in MHz) and band names.
BAND_NAMES: dict[int, str] = {
    1: "160m",
    3: "80m",
    5: "60m",
    7: "40m",
    10: "30m",
    14: "20m",
    18: "17m",
    21: "15m",
    24: "12m",
    28: "10m",
    50: "6m",
}
_CALL_RE = re.compile(r"^[A-Z0-9/]{3,12}$")

# Callable receiving one report dict (see parse_reports for its keys).
ReportCallback = Callable[[dict], None]


def _checked_call(callsign: str) -> str:
    # Upper-case callsign, safe to put in a query; ValueError if it is not.
    call = callsign.strip().upper()
    if not _CALL_RE.match(call):
        raise ValueError(f"unsupported callsign {callsign!r}")
    return call


def _slot_time(text: str) -> float:
    # Unix time of a wspr.live UTC time string.
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S")))


def _query(url: str, query: str) -> bytes:
    # GET a wspr.live query; OSError on a network error.  The request (with
    # the query unencoded, for reading) and the reply go to the Logging
    # Connections window when it shows WSPR.
    connection_log.log("WSPR", connection_log.SENT, f"GET {url}\n{query.strip()}")
    try:
        with urllib.request.urlopen(
            f"{url}?query={urllib.parse.quote_plus(query)}", timeout=30
        ) as reply:
            body = reply.read()
    except OSError as exc:
        connection_log.log("WSPR", connection_log.EVENT, f"error: {exc}")
        raise
    if connection_log.is_logging("WSPR"):
        connection_log.log(
            "WSPR", connection_log.RECEIVED, body.decode("utf-8", errors="replace")
        )
    return body


def build_query(callsign: str, window_minutes: int = WINDOW_MINUTES) -> str:
    """Return the wspr.live SQL query for recent reports of ``callsign``.

    Parameters
    ----------
    callsign : str
        The transmitting station; letters, digits and ``/`` only.
    window_minutes : int
        How far back to look.

    Returns
    -------
    str
        The query, ending in ``FORMAT JSON``.

    Raises
    ------
    ValueError
        If the callsign contains anything but letters, digits and ``/``.
    """
    call = _checked_call(callsign)
    return (
        "SELECT id, time, band, rx_sign, rx_loc, distance, frequency, power, snr "
        f"FROM wspr.rx WHERE tx_sign = '{call}' "
        f"AND time > now() - INTERVAL {int(window_minutes)} MINUTE "
        f"ORDER BY time DESC LIMIT {MAX_ROWS} FORMAT JSON"
    )


def parse_reports(body: bytes) -> list[dict]:
    """Parse a wspr.live ``FORMAT JSON`` response into report dicts.

    Parameters
    ----------
    body : bytes
        The HTTP response body.

    Returns
    -------
    list of dict
        One dict per row, newest first, with keys ``id`` (int), ``unix_time``
        (float, UTC slot start), ``band`` (str, empty for an unknown band
        code), ``rx_call``, ``rx_grid`` (str), ``distance_km``, ``freq_hz``,
        ``dbm`` and ``snr`` (int). Malformed rows are skipped.
    """
    reports = []
    for row in json.loads(body).get("data", []):
        try:
            reports.append(
                {
                    "id": int(row["id"]),
                    "unix_time": _slot_time(row["time"]),
                    "band": BAND_NAMES.get(int(row["band"]), ""),
                    "rx_call": str(row["rx_sign"]),
                    "rx_grid": str(row["rx_loc"]),
                    "distance_km": int(row["distance"]),
                    "freq_hz": int(row["frequency"]),
                    "dbm": int(row["power"]),
                    "snr": int(row["snr"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return reports


def build_map_query(callsign: str, window_minutes: int) -> str:
    """Return the wspr.live SQL query for recent spots to or from ``callsign``.

    Parameters
    ----------
    callsign : str
        The operator's callsign, as transmitter or receiver; letters, digits
        and ``/`` only.
    window_minutes : int
        How far back to look.

    Returns
    -------
    str
        The query, ending in ``FORMAT JSON``.

    Raises
    ------
    ValueError
        If the callsign contains anything but letters, digits and ``/``.
    """
    call = _checked_call(callsign)
    return (
        "SELECT id, time, band, tx_sign, tx_loc, rx_sign, rx_loc, distance, "
        "frequency, power, snr "
        f"FROM wspr.rx WHERE (tx_sign = '{call}' OR rx_sign = '{call}') "
        f"AND time > now() - INTERVAL {int(window_minutes)} MINUTE "
        f"ORDER BY time DESC LIMIT {MAP_MAX_ROWS} FORMAT JSON"
    )


def parse_spots(body: bytes) -> list[dict]:
    """Parse a wspr.live ``FORMAT JSON`` response of :func:`build_map_query`.

    Parameters
    ----------
    body : bytes
        The HTTP response body.

    Returns
    -------
    list of dict
        One dict per row, newest first, with keys ``id`` (int),
        ``unix_time`` (float, UTC slot start), ``band`` (str, empty for an
        unknown band code), ``tx_call``, ``tx_grid``, ``rx_call``,
        ``rx_grid`` (str), ``distance_km``, ``freq_hz``, ``dbm`` and ``snr``
        (int). Malformed rows are skipped.
    """
    spots = []
    for row in json.loads(body).get("data", []):
        try:
            spots.append(
                {
                    "id": int(row["id"]),
                    "unix_time": _slot_time(row["time"]),
                    "band": BAND_NAMES.get(int(row["band"]), ""),
                    "tx_call": str(row["tx_sign"]),
                    "tx_grid": str(row["tx_loc"]),
                    "rx_call": str(row["rx_sign"]),
                    "rx_grid": str(row["rx_loc"]),
                    "distance_km": int(row["distance"]),
                    "freq_hz": int(row["frequency"]),
                    "dbm": int(row["power"]),
                    "snr": int(row["snr"]),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return spots


def fetch_map_spots(
    callsign: str, window_minutes: int, url: str = WSPR_LIVE_URL
) -> list[dict]:
    """Query wspr.live once for recent spots to or from ``callsign``.

    Blocks for the duration of the request, so call it from a background
    thread.

    Parameters
    ----------
    callsign : str
        The operator's callsign, as transmitter or receiver.
    window_minutes : int
        How far back to look.
    url : str, optional
        Query endpoint (replaceable for tests).  Default :data:`WSPR_LIVE_URL`.

    Returns
    -------
    list of dict
        At most :data:`MAP_MAX_ROWS` spots, newest first; see
        :func:`parse_spots`.

    Raises
    ------
    OSError
        On a network error.
    ValueError
        For an unsupported callsign or a malformed response.
    """
    return parse_spots(_query(url, build_map_query(callsign, window_minutes)))


class WsprLivePoller:
    """Poll wspr.live for reports of the operator's WSPR transmissions.

    Parameters
    ----------
    callsign : str
        The operator's callsign (the transmitter to look for).
    on_report : ReportCallback
        Called once for each report not seen before, oldest first, on the
        poller thread.
    interval_s : float, optional
        Seconds between queries.  Default :data:`POLL_INTERVAL_S`.
    url : str, optional
        Query endpoint (replaceable for tests).  Default :data:`WSPR_LIVE_URL`.
    """

    def __init__(
        self,
        callsign: str,
        on_report: ReportCallback,
        interval_s: float = POLL_INTERVAL_S,
        url: str = WSPR_LIVE_URL,
    ) -> None:
        self.callsign = callsign.strip().upper()
        self.on_report = on_report
        self._interval_s = interval_s
        self._url = url
        self._seen: set[int] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error: str = ""  # empty after a successful query
        self.last_poll_time: float = 0.0  # Unix time of the last successful query

    def start(self) -> None:
        """Start the daemon thread: query now, then every ``interval_s``."""
        self._thread = threading.Thread(target=self._run, daemon=True, name="wspr-live")
        self._thread.start()

    def stop(self) -> None:
        """Signal the poller thread to exit."""
        self._stop.set()

    def poll_once(self) -> list[dict]:
        """Run one query and deliver the new reports.

        Returns
        -------
        list of dict
            The reports not seen before, oldest first (also passed to
            ``on_report``).  Empty on a network or parse error, which is
            recorded in :attr:`last_error`.
        """
        try:
            reports = parse_reports(_query(self._url, build_query(self.callsign)))
        except (OSError, ValueError) as exc:
            self.last_error = str(exc)
            return []
        self.last_error = ""
        self.last_poll_time = time.time()
        new = [r for r in reversed(reports) if r["id"] not in self._seen]
        self._seen.update(r["id"] for r in new)
        if len(self._seen) > _MAX_SEEN_IDS:
            self._seen = {r["id"] for r in reports}
        for report in new:
            self.on_report(report)
        return new

    def _run(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            if self.last_error:
                print(f"wspr.live: {self.last_error}")
            self._stop.wait(self._interval_s)
