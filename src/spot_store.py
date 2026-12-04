"""Save the spots, SNR history and report tallies on quit, and load them at startup.

The data of :meth:`main_window.MainWindow.spot_data` (the spots of every
band and the SNR reports), plus the per-band report tallies of the Reports
panel, is written as JSON to :data:`SPOTS_PATH`, next to ``config.toml``,
when the app quits, and read back at the next start; the usual maximum spot
age and SNR history period then drop what has expired.
"""

from __future__ import annotations

import json
from pathlib import Path

from appconfig import config_path

SPOTS_PATH: Path = config_path().parent / "spots.json"


def _json_value(value: object) -> object:
    # json.dump fallback: sets (WSJT-X message kinds) as sorted lists.
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


def save_spot_data(data: dict, path: Path = SPOTS_PATH) -> None:
    """Write the spot data to a JSON file.

    The file is written under a temporary name and then renamed, so an
    interrupted write leaves the previous file intact.

    Parameters
    ----------
    data : dict
        ``{"spots": [...], "snr_reports": [...], "report_counts": {...}}``:
        the data of :meth:`~main_window.MainWindow.spot_data` and the report
        tallies by band and source.
    path : Path, optional
        Destination file.
    """
    partial: Path = path.with_suffix(".json.part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with partial.open("w", encoding="utf-8") as file:
            json.dump(data, file, default=_json_value)
        partial.replace(path)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Spots not saved to {path}: {exc}")
        partial.unlink(missing_ok=True)


def load_spot_data(path: Path = SPOTS_PATH) -> dict:
    """Read the spot data saved by :func:`save_spot_data`.

    Parameters
    ----------
    path : Path, optional
        File to read.

    Returns
    -------
    dict
        ``{"spots": [...], "snr_reports": [...], "report_counts": {...}}``
        as saved, with each spot's ``kinds`` as a set; empty if the file is
        missing or unreadable.
    """
    try:
        with path.open(encoding="utf-8") as file:
            data: dict = json.load(file)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"Saved spots not loaded from {path}: {exc}")
        return {}
    for spot in data.get("spots", []):
        spot["kinds"] = set(spot.get("kinds", ()))
    return data
