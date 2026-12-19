"""Locations of DX cluster spotters, for the range (distance) filter.

A cluster spot carries no reporter grid, so the spotter's location is found
from, in order:

1. the spotter grid table (:data:`call_grids.SPOTTER_GRIDS`): Reverse Beacon
   Network skimmer grids and grids from earlier QRZ lookups;
2. the FCC database (US calls) and Canadian province centers
   (:func:`fcc_db.lookup_location`);
3. the center of the spotter's DXCC entity, while a QRZ lookup of the
   spotter runs in the background; a grid it finds is added to the table
   for later spots.

The RBN skimmer list is downloaded at startup when the table has no RBN
entries, and again on request (Settings → Databases), which also drops the
QRZ entries so they are looked up again as their spotters appear.  QRZ
lookups are queued and made one at a time, :data:`QRZ_INTERVAL_S` apart.
"""

from __future__ import annotations

import queue
import re
import threading
import time
import urllib.request
from collections.abc import Callable

import error_log
import fcc_db
from call_grids import SPOTTER_GRIDS, is_grid
from qrz_lookup import QrzClient
from version import __version__

RBN_SKIMMERS_URL: str = "https://www.reversebeacon.net/cont_includes/status.php?t=skt"
QRZ_INTERVAL_S: float = 3.0  # minimum time between background QRZ lookups

# Returns (lat, lon) of a call's DXCC entity center, or None.
CountryCenter = Callable[[str], tuple[float, float] | None]

_ROW_RE: re.Pattern[str] = re.compile(r"<tr class=\"[^\"]*\">(.*?)</tr>", re.DOTALL)
_CELL_RE: re.Pattern[str] = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
_TAG_RE: re.Pattern[str] = re.compile(r"<[^>]+>")


def download_rbn_skimmers() -> dict[str, str]:
    """Download the Reverse Beacon Network skimmer list.

    Returns
    -------
    dict[str, str]
        Skimmer call (with any SSID, e.g. ``'HB9EMP-1'``) -> grid, for the
        skimmers listed with a valid grid.

    Raises
    ------
    OSError
        When the download fails.
    """
    request = urllib.request.Request(
        RBN_SKIMMERS_URL, headers={"User-Agent": f"DXSpotter-{__version__}"}
    )
    with urllib.request.urlopen(request, timeout=30.0) as resp:
        page: str = resp.read().decode("utf-8", errors="replace")
    # Each skimmer row: call, bands, grid, DXCC, continent, zones, ...
    grids: dict[str, str] = {}
    for row in _ROW_RE.findall(page):
        cells: list[str] = [_TAG_RE.sub("", cell).strip() for cell in _CELL_RE.findall(row)]
        if len(cells) >= 3 and cells[0] and is_grid(cells[2]):
            grids[cells[0].upper()] = cells[2]
    return grids


class SpotterLocator:
    """Finds DX cluster spotter locations; see the module description.

    Parameters
    ----------
    country_center : CountryCenter
        Returns the center of a call's DXCC entity; the last resort.
    """

    def __init__(self, country_center: CountryCenter) -> None:
        self._country_center: CountryCenter = country_center
        self._qrz_client: QrzClient | None = None
        self._qrz_queue: queue.Queue[str] = queue.Queue()
        # Calls queued or looked up on QRZ this session (not queued again)
        self._requested: set[str] = set()
        self._lock: threading.Lock = threading.Lock()
        self._worker: threading.Thread | None = None

    def set_qrz_login(self, username: str, password: str) -> None:
        """Set the QRZ.com login for background spotter lookups.

        Parameters
        ----------
        username : str
            QRZ.com username; with *password* empty, QRZ lookups are off.
        password : str
            QRZ.com password.
        """
        self._qrz_client = (
            QrzClient(username, password) if username and password else None
        )
        with self._lock:
            self._requested.clear()  # retry calls the old login could not find

    def location(self, spotter: str) -> tuple[float, float] | None:
        """Return the location of a spotter.

        Safe to call from any thread.

        Parameters
        ----------
        spotter : str
            Spotter callsign without the skimmer ``-#`` suffix.

        Returns
        -------
        tuple[float, float] or None
            ``(latitude, longitude)`` in decimal degrees, or ``None`` if the
            call cannot be located at all.
        """
        grid: str | None = SPOTTER_GRIDS.grid(spotter)
        if grid is not None:
            return fcc_db.grid_to_latlon(grid)
        position = fcc_db.lookup_location(spotter)
        if position is not None:
            return position
        self._queue_qrz_lookup(spotter)
        return self._country_center(spotter)

    def load_rbn_skimmers(self) -> int:
        """Download the RBN skimmer list into the spotter grid table.

        Blocking: run in a background thread.

        Returns
        -------
        int
            Number of skimmers with a grid.

        Raises
        ------
        OSError
            When the download fails; the table is unchanged.
        """
        grids: dict[str, str] = download_rbn_skimmers()
        SPOTTER_GRIDS.replace_source("rbn", grids)
        return len(grids)

    def refresh(self) -> int:
        """Reload the RBN skimmer list and drop the QRZ-derived entries.

        The dropped spotters are looked up on QRZ again as they are spotted.
        Blocking: run in a background thread.

        Returns
        -------
        int
            Number of RBN skimmers with a grid.

        Raises
        ------
        OSError
            When the RBN download fails; the QRZ entries are then kept.
        """
        count: int = self.load_rbn_skimmers()
        SPOTTER_GRIDS.replace_source("qrz", {})
        with self._lock:
            self._requested.clear()
        return count

    def _queue_qrz_lookup(self, spotter: str) -> None:
        # Queue a QRZ lookup of a spotter's base call (no skimmer SSID) once
        # per session, starting the worker thread on first use.
        if self._qrz_client is None:
            return
        call: str = spotter.split("-", 1)[0]
        with self._lock:
            if call in self._requested:
                return
            self._requested.add(call)
            if self._worker is None:
                self._worker = threading.Thread(
                    target=self._qrz_worker, daemon=True, name="spotter-qrz"
                )
                self._worker.start()
        self._qrz_queue.put(call)

    def _qrz_worker(self) -> None:
        # Look up queued spotters one at a time, QRZ_INTERVAL_S apart; a
        # grid found is added to the table.  A free QRZ account returns no
        # grids, so lookups stop for the session when one is detected.
        while True:
            call: str = self._qrz_queue.get()
            client: QrzClient | None = self._qrz_client
            if client is None:
                continue
            result = client.lookup(call)
            if result.error:
                error_log.log_event(f"QRZ spotter lookup of {call} failed: {result.error}")
                with self._lock:
                    self._requested.discard(call)  # may be retried when spotted again
            elif not result.subscriber:
                error_log.log_event(
                    "QRZ account has no XML subscription (no grids); "
                    "spotter lookups stopped for this session"
                )
                self._qrz_client = None
                continue
            else:
                grid: str = result.fields.get("grid", "")
                if result.found and is_grid(grid):
                    SPOTTER_GRIDS.set(call, grid, "qrz")
            time.sleep(QRZ_INTERVAL_S)
