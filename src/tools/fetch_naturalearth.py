"""Download the Natural Earth GeoJSON files used by the grayline world map.

The files are too large to keep in the repository, so they are fetched from
the Natural Earth vector repository (public domain) into
``src/data/naturalearth/``, where :mod:`world_map` reads them and the app
build bundles them.  Only missing files are downloaded, and only after the
user agrees (or with ``--yes``).

Usage::

    uv run fetch-naturalearth          # ask before downloading
    uv run fetch-naturalearth --yes    # download without asking
    python src/tools/fetch_naturalearth.py
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

NATURAL_EARTH_URL: str = (
    "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson"
)
NATURAL_EARTH_REPO: str = "https://github.com/nvkelso/natural-earth-vector"
NATURAL_EARTH_DIR: Path = Path(__file__).resolve().parents[1] / "data" / "naturalearth"
# File name (without .geojson) -> size in bytes, for the download estimate
NATURAL_EARTH_FILES: dict[str, int] = {
    "ne_50m_land": 1_636_166,
    "ne_50m_lakes": 876_018,
    "ne_50m_coastline": 1_640_858,
    "ne_50m_admin_0_boundary_lines_land": 760_189,
    "ne_50m_admin_0_countries": 3_083_490,
    "ne_50m_admin_1_states_provinces_lines": 882_513,
    "ne_10m_admin_1_label_points_details": 12_000_359,
}


def missing_files(data_dir: Path = NATURAL_EARTH_DIR) -> list[str]:
    """Return the names of the Natural Earth files not yet in a directory.

    Parameters
    ----------
    data_dir : Path, optional
        Directory holding the ``.geojson`` files.

    Returns
    -------
    list of str
        File names without the ``.geojson`` extension; empty when all are
        present.
    """
    return [
        name
        for name in NATURAL_EARTH_FILES
        if not (data_dir / f"{name}.geojson").is_file()
    ]


def download_files(
    names: list[str],
    data_dir: Path = NATURAL_EARTH_DIR,
    progress: Callable[[int], None] | None = None,
) -> None:
    """Download Natural Earth GeoJSON files into a directory.

    Each file is written under a temporary name and renamed when complete,
    so an interrupted download (including one stopped by an exception raised
    from ``progress``) leaves no partial file behind.

    Parameters
    ----------
    names : list of str
        File names without the ``.geojson`` extension.
    data_dir : Path, optional
        Destination directory, created if needed.
    progress : callable or None, optional
        Called during the download with the bytes received so far over all
        files (compare with the sizes in :data:`NATURAL_EARTH_FILES`).
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    done: int = 0  # bytes of the files already completed
    for name in names:
        url: str = f"{NATURAL_EARTH_URL}/{name}.geojson"
        dest: Path = data_dir / f"{name}.geojson"
        partial: Path = dest.with_suffix(".geojson.part")
        size: int = NATURAL_EARTH_FILES[name]
        print(f"    Downloading {url}")

        # urlretrieve hook; offset and size are bound now, for this file
        def report(
            blocks: int,
            block_size: int,
            _total: int,
            offset: int = done,
            size: int = size,
        ) -> None:
            if progress is not None:
                progress(offset + min(blocks * block_size, size))

        try:
            urllib.request.urlretrieve(url, partial, reporthook=report)
            partial.replace(dest)
        finally:
            partial.unlink(missing_ok=True)
        done += size


def _confirm(prompt: str) -> bool:
    # Ask a yes/no question on the terminal; no terminal (or EOF) means no.
    if not sys.stdin.isatty():
        return False
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main() -> int:
    """Download any missing Natural Earth files, asking the user first.

    Returns
    -------
    int
        Exit status: ``0`` if all files are present afterwards, ``1`` if the
        download was declined or failed.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "-y", "--yes", action="store_true", help="download without asking"
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=NATURAL_EARTH_DIR,
        help=f"destination directory (default: {NATURAL_EARTH_DIR})",
    )
    args = parser.parse_args()

    missing: list[str] = missing_files(args.dest)
    if not missing:
        print(f"    Natural Earth map files present in {args.dest}")
        return 0
    size_mb: float = sum(NATURAL_EARTH_FILES[name] for name in missing) / 1e6
    print(
        "NOTE: the grayline world map needs Natural Earth GeoJSON files that are\n"
        "not included in the repository (they are too large). Missing from\n"
        f"{args.dest}:"
    )
    for name in missing:
        print(f"    {name}.geojson")
    print(
        f"They can be downloaded (about {size_mb:.0f} MB, public domain) from\n"
        f"{NATURAL_EARTH_REPO}"
    )
    if not (args.yes or _confirm("Download them now? [y/N] ")):
        print(
            "Not downloaded. Run 'uv run fetch-naturalearth' (or\n"
            "'python src/tools/fetch_naturalearth.py') when ready."
        )
        return 1
    try:
        download_files(missing, args.dest)
    except OSError as exc:
        print(f"Download failed: {exc}")
        return 1
    print(f"    Saved to {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
