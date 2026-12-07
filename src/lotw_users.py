"""Local cache of the ARRL LoTW user activity list.

ARRL publishes every callsign that has uploaded to Logbook of The World,
with the date and time of its most recent upload, as a public CSV file
(no login needed; about 6 MB, updated daily).  This module keeps a copy
under the DX Spotter application-support directory, refreshes it when it is
more than a day old, and holds the parsed list in memory for lookups.

Cache location: ``~/Library/Application Support/DXSpotter/lotw-user-activity.csv``
Source URL: ``https://lotw.arrl.org/lotw-user-activity.csv``

The list is loaded by :func:`load_lotw_users`, normally in a background
thread; until it finishes, :func:`last_upload` returns ``None`` for every
call.  The loaded list is replaced in one assignment, so lookups from the
main thread are safe while a reload runs.
"""

from __future__ import annotations

import time
import urllib.request
from datetime import UTC, date, datetime
from pathlib import Path

from callsign_corrections import home_call

LOTW_URL: str = "https://lotw.arrl.org/lotw-user-activity.csv"

_MAX_AGE_DAYS: float = 1.0

# Callsign (upper case, as listed, e.g. "2A0APF/P") -> date of last upload
_users: dict[str, date] = {}


def lotw_csv_path() -> Path:
    """Return the path to the cached LoTW user activity file.

    Returns
    -------
    Path
        ``~/Library/Application Support/DXSpotter/lotw-user-activity.csv``
        on macOS.
    """
    return (
        Path.home()
        / "Library"
        / "Application Support"
        / "DXSpotter"
        / "lotw-user-activity.csv"
    )


def lotw_age_days() -> float | None:
    """Return the age of the cached LoTW user activity file in days.

    Returns
    -------
    float or None
        Age in fractional days since the file was last modified, or ``None``
        when the file does not exist.
    """
    path = lotw_csv_path()
    if not path.exists():
        return None
    return (time.time() - path.stat().st_mtime) / 86400.0


def lotw_user_count() -> int:
    """Return the number of callsigns in the loaded LoTW list.

    Returns
    -------
    int
        Number of entries loaded by :func:`load_lotw_users`; ``0`` before
        the first load finishes.
    """
    return len(_users)


def download_lotw_users() -> Path:
    """Download the LoTW user activity file to the cache.

    The file is downloaded to a temporary name and then renamed, so an
    interrupted download does not replace the cached copy.

    Returns
    -------
    Path
        Path to the downloaded file (:func:`lotw_csv_path`).

    Raises
    ------
    urllib.error.URLError
        When the download fails (no internet, server unreachable, etc.).
    """
    target = lotw_csv_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".csv.part")
    print(f"Downloading LoTW user list from {LOTW_URL}")
    urllib.request.urlretrieve(LOTW_URL, partial)
    partial.replace(target)
    print(f"LoTW user list saved: {target}")
    return target


def load_lotw_users(force_download: bool = False) -> int:
    """Load the LoTW user list into memory, downloading it first if needed.

    The file is downloaded when it is missing, more than a day old, or
    *force_download* is set.  If the download fails, an existing (older)
    cached copy is loaded instead.

    Parameters
    ----------
    force_download : bool, optional
        Download the file even if the cached copy is fresh.  Default
        ``False``.

    Returns
    -------
    int
        Number of callsigns loaded.

    Raises
    ------
    urllib.error.URLError
        When the download fails and there is no cached copy to fall back on.
    """
    global _users
    path = lotw_csv_path()
    age = lotw_age_days()
    if force_download or age is None or age > _MAX_AGE_DAYS:
        try:
            download_lotw_users()
        except OSError as exc:
            if not path.exists():
                raise
            print(f"LoTW user list download failed ({exc}); using cached copy")
    users: dict[str, date] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.strip().split(",")
            if len(parts) < 2:
                continue
            try:
                users[parts[0].upper()] = date.fromisoformat(parts[1])
            except ValueError:
                continue  # malformed line
    _users = users  # one assignment: safe for main-thread lookups
    return len(users)


def last_upload(call: str) -> date | None:
    """Return the date a callsign last uploaded to LoTW.

    The callsign is looked up as given (the list includes portable calls
    such as ``'2A0APF/P'``), then as its home call (``'DL/W1AW/P'`` →
    ``'W1AW'``).

    Parameters
    ----------
    call : str
        Callsign as spotted.

    Returns
    -------
    datetime.date or None
        Date of the most recent upload, or ``None`` if the call is not a
        LoTW user (or the list is not loaded yet).
    """
    call = call.strip().upper()
    found = _users.get(call)
    if found is None and "/" in call:
        found = _users.get(home_call(call))
    return found


def uploaded_within(call: str, cutoff_days: int) -> bool:
    """Return whether a callsign uploaded to LoTW within a number of days.

    Parameters
    ----------
    call : str
        Callsign as spotted.
    cutoff_days : int
        Maximum age of the last upload in days; ``0`` accepts any upload.

    Returns
    -------
    bool
        ``True`` if the call is a LoTW user whose last upload is no older
        than *cutoff_days* (UTC date).
    """
    uploaded = last_upload(call)
    if uploaded is None:
        return False
    if cutoff_days <= 0:
        return True
    return (datetime.now(UTC).date() - uploaded).days <= cutoff_days
