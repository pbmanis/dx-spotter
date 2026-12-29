Source Layout
=============

.. code-block:: text

   src/
     adif_log.py              — ADIF / RumLogNG log parser; award status queries
     appconfig.py             — TOML config load/save; AppConfig dataclass
     band_map.py              — Band map widget; spot plotting; double-click to tune
     browser_tabs.py          — Open QRZ pages in the chosen browser, reusing a tab
     call_info_popup.py       — DX Call right-click popup: QRZ record, LoTW status
     callsign_corrections.py  — Corrections to pyhamtools DXCC lookups; home call
     commander_client.py      — DX Lab Commander TCP/IP rig control client
     connection_log.py        — Traffic tap for the Logging Connections window
     connection_log_window.py — Logging Connections window (File menu)
     cty_cache.py             — Cached CTY country file (cty.plist)
     dxspotter.py             — Main controller; spot sources and wiring; entry point
     fcc_db.py                — FCC amateur callsign database (locations, licensees)
     find_grayline_qsos.py    — Logged low-band QSOs made in a grayline opening
     get_propagation.py       — Grayline propagation analysis (PSK Reporter, wspr.live)
     grayline_view.py         — World Map pane (log QSOs, spots, WSPR paths)
     lotw_users.py            — Cached ARRL LoTW user list; last upload dates
     main_window.py           — Qt main window (docks, parameter tree, menus, signals)
     mqtt_listener.py         — PSK Reporter MQTT listener and spot parser
     power_events.py          — Sleep / wake notifications (macOS, Windows, Linux)
     propagation_gui.py       — Stand-alone grayline propagation GUI
     qrz_lookup.py            — QRZ.com XML lookups; QRZ password in the keychain
     rigctld_client.py        — Hamlib rigctld network rig control client
     settings_dialog.py       — Settings dialog (all tabs)
     snr_history.py           — Recent SNR reports per station; SNR plot popup
     spot_store.py            — Save and restore spots, SNR history, report tallies
     spot_window.py           — Spot table widget; row coloring; age expiry
     telnet_cluster.py        — Telnet DX cluster client and spot parser
     version.py               — Version string
     world_map.py             — Azimuthal-equidistant world map widget
     wsjtx_listener.py        — WSJT-X UDP listener and command sender
     wspr_live.py             — wspr.live "who heard me" poller and map query
     test_rigctld.py          — Manual rigctld test script
     test_rumlog_cat.py       — Manual RumLogNG network/CAT probe
     tools/
       adif_dedup.py          — ADIF duplicate remover (``uv run dedup``)
       fetch_naturalearth.py  — Natural Earth map download (``uv run fetch-naturalearth``)

Space weather is the separate ``spacewx`` package, in the ``spacewx`` folder
beside ``dx-spotter`` (a path dependency in ``pyproject.toml``):

.. code-block:: text

   spacewx/src/spacewx/
     client.py                — Indices, X-ray / Bz series, KC2G maps; fetch intervals
     cache.py                 — Fetch cache shared by the programs on the computer
     panel.py                 — Space-weather line, X-ray / Bz plot, map windows
     app.py                   — Stand-alone window (``uv run spacewx``)
