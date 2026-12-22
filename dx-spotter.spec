# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building DX Spotter on macOS, Windows and Linux.

Run through the platform's build script (PyInstaller does not cross-compile):

* macOS   — ``./build_app.sh``          → ``dist/DXSpotter.app``
* Windows — ``.\\build_app_windows.ps1`` → ``dist_windows/DXSpotter/DXSpotter.exe``
* Linux   — ``./build_app_linux.sh``    → ``dist_linux/DXSpotter/DXSpotter``
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

spec_file = globals().get("__file__")
project_root = Path(spec_file).resolve().parent if spec_file else Path.cwd()
src_dir = project_root / "src"
icon_icns = src_dir / "icons" / "dxspot.icns"  # made by build_app.sh
icon_png = src_dir / "icons" / "dxspot.png"

# The one version string (src/version.py), for the macOS bundle
sys.path.insert(0, str(src_dir))
from version import __version__  # noqa: E402

# Keep data layout aligned with runtime lookups:
# - cty_cache.ensure_cty() expects data/cty.plist under sys._MEIPASS
# - make_app_icon() loads icons/dxspot.png relative to module location
# - world_map.WorldMapWidget (Grayline pane) loads the Natural Earth GeoJSON
#   files from data/naturalearth relative to module location
# - pyhamtools ships countryfilemapping.json as package data; PyInstaller's
#   default analysis only follows .py modules, so it must be collected
#   explicitly or LookupLib._parse_country_file() gets a None filename.
# - power_events gets the sleep / wake notifications from a different source
#   on each platform, imported only on that platform and inside try/except
#   so the app still runs without it.  List the platform's modules
#   explicitly so the build always includes them, and exclude the other
#   platforms' Qt module (QtDBus is used only on Linux):
#     macOS   — PyObjC: objc, AppKit, Foundation
#     Windows — ctypes (standard library; nothing to add)
#     Linux   — PyQt6.QtDBus (systemd-logind)
if sys.platform == "darwin":
    platform_hiddenimports = ["objc", "AppKit", "Foundation"]
    platform_excludes = ["PyQt6.QtDBus"]
    exe_icon = str(icon_icns)
elif sys.platform == "win32":
    platform_hiddenimports = []
    platform_excludes = ["PyQt6.QtDBus"]
    exe_icon = str(icon_png)  # PyInstaller converts it to .ico with Pillow
else:
    platform_hiddenimports = ["PyQt6.QtDBus"]
    platform_excludes = []
    exe_icon = None  # Linux executables carry no icon

block_cipher = None


a = Analysis(
    [str(src_dir / "dxspotter.py")],
    pathex=[str(src_dir)],
    binaries=[],
    datas=[
        (str(src_dir / "data" / "cty.plist"), "data"),
        (str(src_dir / "data" / "naturalearth" / "ne_50m_*.geojson"), "data/naturalearth"),
        (
            str(
                src_dir
                / "data"
                / "naturalearth"
                / "ne_10m_admin_1_label_points_details.geojson"
            ),
            "data/naturalearth",
        ),
        (str(src_dir / "icons" / "dxspot.png"), "icons"),
        *collect_data_files("pyhamtools"),
    ],
    hiddenimports=platform_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=platform_excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DXSpotter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=exe_icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="DXSpotter",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="DXSpotter.app",
        icon=str(icon_icns),
        bundle_identifier="org.nc3g.dxspotter",
        info_plist={
            "CFBundleName": "DXSpotter",
            "CFBundleDisplayName": "DXSpotter",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "LSMinimumSystemVersion": "11.0",
        },
    )
