"""Local, human-readable tables of callsign grid squares.

Two tables are kept as CSV files next to ``config.toml``:

* :data:`SPOTTER_GRIDS` (``spotter_grids.csv``) — grids of DX cluster
  spotters, from the Reverse Beacon Network skimmer list (source ``rbn``)
  and from QRZ lookups (source ``qrz``); used for the spotter's distance
  (range) from the operator.  See :mod:`spotter_locations`.
* :data:`DX_GRIDS` (``dx_grids.csv``) — grids of DX calls found by a manual
  QRZ lookup (right-click on a DX call) when no spot of the call carried a
  grid; used for later spots of the call that carry no grid.

Each row is ``call,grid,source,updated`` (``updated`` is a UTC date).  The
files may be read or edited by hand while the app is not running.
"""

from __future__ import annotations

import csv
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

from appconfig import config_path
from callsign_corrections import home_call

# A 4- or 6-character Maidenhead locator
_GRID_RE: re.Pattern[str] = re.compile(r"^[A-R]{2}[0-9]{2}([A-X]{2})?$", re.IGNORECASE)
_FIELDS: tuple[str, ...] = ("call", "grid", "source", "updated")


def is_grid(text: str) -> bool:
    """Return whether a string is a 4- or 6-character Maidenhead locator.

    Parameters
    ----------
    text : str
        Candidate locator.

    Returns
    -------
    bool
        ``True`` for e.g. ``'FN42'`` or ``'FN42ab'``.
    """
    return bool(_GRID_RE.match(text.strip()))


class GridTable:
    """A callsign → grid table stored as a CSV file.

    The file is read on first use and rewritten (via a temporary file) on
    every change.  Methods are thread-safe.

    Parameters
    ----------
    path : Path
        The CSV file.
    """

    def __init__(self, path: Path) -> None:
        self.path: Path = path
        self._rows: dict[str, dict[str, str]] | None = None  # call -> row
        self._lock: threading.Lock = threading.Lock()

    def grid(self, call: str, exact: bool = False) -> str | None:
        """Return the grid of a callsign.

        The call is looked up as given, then (unless *exact*) without a
        skimmer SSID (``'HB9EMP-1'`` → ``'HB9EMP'``), then as its home call
        (``'DL/W1AW/P'`` → ``'W1AW'``).

        Parameters
        ----------
        call : str
            Callsign (case-insensitive).
        exact : bool, optional
            Match the call as given only (a portable call is not at its home
            call's grid).  Default ``False``.

        Returns
        -------
        str or None
            The stored grid, or ``None`` if the call is not in the table.
        """
        call = call.strip().upper()
        keys: tuple[str, ...] = (
            (call,) if exact else (call, call.split("-", 1)[0], home_call(call))
        )
        with self._lock:
            rows = self._loaded()
            for key in keys:
                row = rows.get(key)
                if row is not None:
                    return row["grid"]
        return None

    def set(self, call: str, grid: str, source: str) -> None:
        """Store (or replace) the grid of a callsign and save the file.

        Parameters
        ----------
        call : str
            Callsign (stored upper case).
        grid : str
            Maidenhead locator.
        source : str
            Where the grid came from (``'rbn'``, ``'qrz'``).
        """
        with self._lock:
            self._loaded()[call.strip().upper()] = self._row(call, grid, source)
            self._save()

    def replace_source(self, source: str, grids: dict[str, str]) -> None:
        """Replace every entry of one source with new entries and save the file.

        Entries of other sources are kept; a new entry replaces any entry of
        the same call.

        Parameters
        ----------
        source : str
            Source whose entries are replaced (e.g. ``'rbn'``).
        grids : dict[str, str]
            New entries, call -> grid; empty removes the source's entries.
        """
        with self._lock:
            rows = {
                call: row
                for call, row in self._loaded().items()
                if row["source"] != source
            }
            for call, grid in grids.items():
                rows[call.strip().upper()] = self._row(call, grid, source)
            self._rows = rows
            self._save()

    def count(self, source: str) -> int:
        """Return the number of entries from one source.

        Parameters
        ----------
        source : str
            Source name (e.g. ``'rbn'``).

        Returns
        -------
        int
            Number of entries with that source.
        """
        with self._lock:
            return sum(1 for row in self._loaded().values() if row["source"] == source)

    @staticmethod
    def _row(call: str, grid: str, source: str) -> dict[str, str]:
        return {
            "call": call.strip().upper(),
            "grid": grid.strip(),
            "source": source,
            "updated": datetime.now(UTC).date().isoformat(),
        }

    def _loaded(self) -> dict[str, dict[str, str]]:
        # The rows, read from the file on first use (lock held); rows with an
        # invalid grid (e.g. a hand edit) are skipped.
        if self._rows is None:
            self._rows = {}
            try:
                with self.path.open(newline="", encoding="utf-8") as file:
                    for row in csv.DictReader(file):
                        call: str = (row.get("call") or "").strip().upper()
                        if call and is_grid(row.get("grid") or ""):
                            self._rows[call] = {k: row.get(k) or "" for k in _FIELDS}
            except FileNotFoundError:
                pass
            except (OSError, csv.Error) as exc:
                print(f"Could not read {self.path}: {exc}")
        return self._rows

    def _save(self) -> None:
        # Write all rows, sorted by call, via a temporary file (lock held).
        assert self._rows is not None
        partial: Path = self.path.with_suffix(".csv.part")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with partial.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=_FIELDS)
                writer.writeheader()
                writer.writerows(self._rows[call] for call in sorted(self._rows))
            partial.replace(self.path)
        except OSError as exc:
            print(f"Could not save {self.path}: {exc}")


SPOTTER_GRIDS: GridTable = GridTable(config_path().parent / "spotter_grids.csv")
DX_GRIDS: GridTable = GridTable(config_path().parent / "dx_grids.csv")
