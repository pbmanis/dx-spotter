Installation and Usage
======================

Requirements
------------

* Python 3.12 or later
* PyQt6, pyqtgraph, paho-mqtt (2.0 or later), pyhamtools, colorama, keyring
* For the World Map: the Natural Earth map files (see below)

The dependencies are listed in ``pyproject.toml`` and managed with
`uv <https://docs.astral.sh/uv/>`_.

Installing
----------

Clone the repository and install the dependencies:

.. code-block:: bash

   git clone https://github.com/yourname/dx-spotter.git
   cd dx-spotter
   uv sync

The World Map uses Natural Earth map files (public domain, about 21 MB),
which are not kept in the repository.  Download them once with:

.. code-block:: bash

   uv run fetch-naturalearth

The command lists the missing files and asks before downloading.  If the
files are missing at startup, the World Map pane offers to download them.

Running the application
-----------------------

.. code-block:: bash

   uv run python src/dxspotter.py [options]

or, from the ``src`` directory with the environment active:

.. code-block:: bash

   python dxspotter.py [options]

On the first run (no configuration file yet) the Settings dialog opens so
you can set your log, callsign and grid.  The window then starts receiving
spots; the status bar shows the state of each connection.

Command-line arguments
----------------------

All arguments are optional.  A value given on the command line overrides the
saved configuration for this session (see :doc:`configuration`).

.. option:: -c CALL, --call CALL

   Your callsign (e.g. ``W1XYZ``), overriding **My Callsign** in Settings.
   PSK Reporter reports of *your* signal are shown with the receiving station
   in the DX Call column; the WSJT-X ``me`` decode filter, the WSPR map and
   wspr.live "heard me" polling use it.  Use ``.`` for ``/`` (e.g.
   ``W1XYZ.P``).  An invalid callsign stops the program.

.. option:: -b BAND, --band BAND

   Band to show.  Choices: ``2m``, ``6m``, ``10m``, ``15m``, ``17m``,
   ``20m``, ``30m``, ``40m``, ``80m``, ``160m``.  The **Band** control in the
   left panel offers more bands, and **All**.

.. option:: -m MODE, --mode MODE

   Mode filter.  Choices:

   ===== ======================================
   Value Meaning
   ===== ======================================
   FT8   FT8 only
   FT4   FT4 only
   FT2   FT2 only
   FT    FT8 + FT4 + FT2
   CW    CW only
   SSB   SSB only
   RTTY  RTTY only
   FC    FT8 + FT4 + FT2 + CW (default)
   FCS   FT8 + FT4 + FT2 + CW + SSB
   CS    CW + SSB
   ===== ======================================

.. option:: -r KM, --range KM

   Maximum distance in km from *your* grid to the **reporting** station (the
   Range column).  ``0`` means no limit.  Spots beyond it are hidden, not
   discarded, so they reappear when the limit is raised.

.. option:: -t, --terminal

   Also print each spot to the terminal.  Useful for debugging or logging.

.. option:: -W, --wsjt

   Start the WSJT-X UDP listener (overrides ``wsjt_enabled`` in the
   configuration file).  WSJT-X must send UDP packets to the same address and
   port (see :doc:`configuration`).

.. option:: -wf {CQ,all,me}, --wsjt-filter {CQ,all,me}

   Decode filter for WSJT-X spots:

   * ``CQ`` — only stations calling CQ (default).
   * ``all`` — every decoded callsign.
   * ``me`` — only decodes addressed to your callsign.

.. option:: --wsjt-port PORT

   UDP port to listen on for WSJT-X packets (default ``2237``).

.. option:: --cty-plist FILE

   Use this CTY plist file for callsign-to-country lookup instead of the
   cached copy (see `Country lookup file (CTY)`_).

Standalone application builds
-----------------------------

A standalone application can be built with PyInstaller on each platform
(PyInstaller does not cross-compile, so build on the target system).  All
three scripts use the same spec file, ``dx-spotter.spec``:

.. list-table::
   :header-rows: 1
   :widths: 12 38 50

   * - Platform
     - Command (from the project root)
     - Result
   * - macOS
     - ``./build_app.sh``
     - ``dist/DXSpotter.app``
   * - Windows
     - ``.\build_app_windows.ps1`` (PowerShell)
     - ``dist_windows\DXSpotter\DXSpotter.exe``
   * - Linux
     - ``./build_app_linux.sh``
     - ``dist_linux/DXSpotter/DXSpotter``

When launched as an app bundle, macOS passes a ``-psn_XXXXXXXX`` argument,
which DX Spotter ignores.

The sleep / wake handling (see :ref:`dx-cluster-tab`) needs PyObjC on macOS
(installed by ``uv sync``), nothing extra on Windows, and ``PyQt6.QtDBus``
with systemd-logind on Linux; ``build_app_linux.sh`` warns if QtDBus is
missing.  Without it the application still runs, but does not log out of the
clusters before the computer sleeps.

User interface walkthrough
--------------------------

Window layout
~~~~~~~~~~~~~

**Toolbar (top)**
   Left: the log summary (log name, number of QSOs, DXCC entities confirmed,
   via LoTW and paper only).  Right: your callsign and grid, today's sunrise
   and sunset at your grid (UTC and local time), and the UTC clock.

**Space-weather line (second toolbar row)**
   The current space weather, for monitoring propagation without other
   tools: the time the indices were fetched (UTC), solar flux (**SFI**),
   sunspot number (**SN**), **A** and **K** indices, geomagnetic storm level
   or field condition (**GeoM**), proton (**P**) and electron (**E**) flux
   and the current **X-Ray** class.  Hover over the line to see when the
   indices were fetched and any source that failed.  The buttons:

   * **Update** — refresh now (each source at most once every 5 minutes).
   * **Plot X/Bz** — a window plotting the GOES X-ray flux of the last 72
     hours and the solar-wind Bz of the last 24 hours.
   * **MUF Map** / **foF2 Map** — the current KC2G maps of the maximum
     usable frequency and the F2-layer critical frequency.

   Each source is fetched only as often as its data change, to keep the
   load on the free services low:

   ======================  ==========================================  ===============================
   Source                  Data                                        Fetched
   ======================  ==========================================  ===============================
   HamQSL                  SFI, SN, A, K, P, E, X-ray class, field     hourly
   NASA DONKI              geomagnetic storm level                     every 15 min with a personal
                                                                       API key, hourly with DEMO-KEY
   NOAA SWPC               X-ray and Bz history                        every 15 min, only while the
                                                                       plot window is open
   KC2G                    MUF and foF2 maps                           when shown, at most every 15 min
   ======================  ==========================================  ===============================

   A source that fails keeps its last values and is tried again after its
   interval.  The checks pause while the computer sleeps.  The NASA API key
   is set in Settings (see :doc:`configuration`).

   The line comes from the separate ``spacewx`` package (the ``spacewx``
   folder beside ``dx-spotter``), which the K2/K3 controller also uses.  Its
   fetches are kept in a cache folder shared by every program on the
   computer that uses the package (macOS ``~/Library/Caches/SpaceWx``,
   Windows ``%LOCALAPPDATA%\SpaceWx``, Linux ``~/.cache/spacewx``), so each
   source is fetched once per interval however many of them are running.
   The line checks the cache every minute, so values fetched by the other
   program appear within a minute.  The package also runs on its own as a
   one-row window (``uv run spacewx`` in the ``spacewx`` folder).

**Menus**
   * **File** — **Reload Log** (re-read the log and recolor the spots),
     **Restart** (clear all spots, SNR history and report counts, and
     resubscribe to PSK Reporter), **Logging Connections…** (see
     `Logging connections`_), **Quit** (saves the configuration and the
     current spots).
   * **Preferences…** (⌘, on macOS) — the Settings dialog; see
     :doc:`configuration`.
   * **Mode** — **Laptop Mode** shows only the essential columns (DX Call,
     SNR, Entity, DX Grid, Time, L, Mode, Src, Reporter, QSL) with short
     times.  Not saved between sessions.

**Left dock — Settings panel** (top to bottom)
   * **Data Filters** — Band, Mode, Decode Filter (WSJT-X), Max Range (km),
     Max Spot Age (min), Enable Skimmer Spots.  Changes take effect
     immediately; hidden spots are kept and reappear when a filter is
     changed back.  Each band keeps its own spots, so switching bands and
     back restores them.  The curved yellow arrow resets a control to its
     default.
   * **Award Criteria** — which award colors the table; see :doc:`display`.
   * **Display Filter** — hides rows by entity or award status; see
     :doc:`display`.
   * **Reports** — number of reports received on the selected band from PSK
     Reporter, WSJT-X and each DX cluster, including reports hidden by the
     filters.  The counts are kept when spots expire and saved on quit.

**Right side** (docks that can be moved, resized, tabbed or torn off)
   * **Spots** — the spot table; see :doc:`display`.
   * **World Map** — a grayline map with your log's QSOs, the current spots,
     or your WSPR paths (tabbed with Spots).
   * **Paper QSL Only** — QSOs confirming DXCC entities that are confirmed
     by paper QSL only, not LoTW (tabbed with Spots).
   * **Band Map** — the spots on a frequency scale, below the table; see
     `Band map`_.

Spots, SNR reports and report counts are saved on quit and restored at the
next start; spots older than **Max Spot Age** are dropped as usual.

Status bar
~~~~~~~~~~

Left: **Rig** — rig control state:

* ``Rig: off`` (gray) — rig control is disabled in Settings.
* ``Rig: Commander 14.074 MHz`` (green) — the backend answered; the radio's
  frequency is shown when known.
* ``Rig: rigctld unreachable (127.0.0.1:4532)`` (red) — no answer from the
  backend.

Right: **T1 … T4** (DX clusters), **PSKR** (PSK Reporter) and **WSJT-X**.
Each shows 🌐 when connected, 📡 while connecting and 🚫 when disconnected
or disabled:

* **T1 … T4** — green when connected, orange while connecting or waiting
  to retry (every 5 minutes after a lost connection), orange ``🚫 dropped``
  when the node closed the session (not retried; see
  :ref:`dx-cluster-tab`), gray when disabled.  Right-click a
  label for the cluster's address, login, state, login command and the latest
  lines received, or, for a dropped session, the popup that offers to
  reconnect.
* **PSKR** — green when connected and messages are arriving; yellow
  ("no data") when connected but nothing has arrived for **No-spot warning
  after** minutes (a stalled feed); orange ``🚫 refused`` when the broker
  refused the connection; gray when disconnected or disabled.
* **WSJT-X :port** — green when heartbeats and decodes are arriving; yellow
  when heartbeats arrive but no decodes for **No-decode warning after**
  minutes (WSJT-X is running but hears nothing); red ("no signal") when no
  heartbeat for 45 s; gray (📡) until the first heartbeat.

Logging connections
~~~~~~~~~~~~~~~~~~~

**File → Logging Connections…** opens a window that shows the live traffic of
one connection, for debugging connection problems.  Choose the connection
from the drop-down:

* **PSKR** — the MQTT protocol exchange (CONNECT, SUBSCRIBE, PINGREQ, …) and
  each spot message with its topic and JSON payload.
* **T1 … T4** — the telnet session with the cluster node: the login, the
  login command, keepalives and ``bye`` that DX Spotter sends, and every line
  the node sends.  Control characters appear as ``\xNN`` (e.g. ``\x07`` for
  the bell some nodes send).  Telnet control sequences from the node (e.g.
  ``DO TERMINAL-TYPE``, ``AYT``) appear as gray ``telnet IAC`` events.  When
  the node ends the session, the event says whether it closed normally or
  reset the connection and how long after our last line, and any text it
  sent without a final newline (e.g. a parting message) is shown as
  "unfinished text from the node".
* **WSPR** — each wspr.live query and its reply.
* **WSJT-X** — one line per UDP datagram: message type, size, address and
  the readable text fields of the payload.
* **Rig** — the commands sent to rigctld or DXLab Commander and their
  replies.
* **SpaceWx** — each space-weather request (HamQSL, NASA DONKI, NOAA, KC2G)
  with the reply's HTTP status and size, and any error.  The NASA API key is
  shown as ``***``.

Each line is stamped with the UTC time and marked ``>>`` (sent, red),
``<<`` (received, white) or ``--`` (connection events such as connecting,
errors and retries, gray).

Text received is logged only while the window is open, but the last 200
sent lines and events of each connection are always kept.  When the window
starts logging a connection it first shows those it has not shown yet, under
an "earlier sent lines and events" heading, so the login and the login
command of a session opened at startup are visible.

The window is not modal, so DX Spotter keeps running normally while it is
open.  **Copy** puts all of the text (with the ``>>`` / ``<<`` / ``--``
markers) on the clipboard; **Clear** empties the window.  **Exit**, the close
box or Escape closes the window and stops logging; choosing the menu item
again reopens it with the text kept and resumes logging the same connection.
The window keeps the latest 20,000 lines.

Interacting with spots
~~~~~~~~~~~~~~~~~~~~~~

* **Single click** on a row — bolds the rows of that callsign.  Clicking
  another callsign moves the selection.
* **Double click** on a digital (FT8/FT4/FT2) row — if the WSJT-X listener
  is running:

  1. Points WSJT-X at the station (Configure + Reply), which also sets
     **Tx even/1st** so you transmit in the slot opposite the DX station;
     the status bar shows the expected slot.
  2. If rig control is enabled, sets the radio to the standard dial
     frequency for the band and mode, in ``DATA-U`` (Commander) or
     ``PKTUSB`` (rigctld) mode.

  If WSJT-X has not decoded the station itself (e.g. a PSK Reporter spot),
  a dialog asks whether to send the spot anyway.

* **Double click** on a CW or SSB row — if rig control is enabled, sets the
  radio to the spot's frequency in ``CW``, or ``LSB`` below 10 MHz and
  ``USB`` above.
* **Right click** — depends on the column (DX Call: QRZ and LoTW; SNR or
  Spot Age: SNR plot; Reporter: FCC details; QSL: QSOs in your log); see
  :doc:`display`.

The same double-click actions apply to a spot in the **Band Map**.

WSJT-X integration
-------------------

When the WSJT-X listener is running (``wsjt_enabled = true`` or
``--wsjt``), DX Spotter:

1. Joins the UDP multicast group (default ``224.0.0.1``), so it gets its own
   copy of every packet even when RUMlogNG, GridTracker or JTAlert listen on
   the same port.
2. Sends a Heartbeat to WSJT-X every 15 seconds to stay registered.
3. Adds decodes to the spot table, subject to the decode filter and the
   **Call Re-show Interval** (default 300 s; a station decoded again within
   it updates its SNR but does not move to the top of the table).
4. Keeps the latest decode of each station for double-click, regardless of
   the re-show interval.
5. Dims the rows of a station that starts a QSO with someone else, and
   restores them when it calls CQ again.
6. Receives WSPR decodes and "heard me" reports forwarded by the K2K3
   Controller on the same address and port.

WSJT-X must have **Accept UDP requests** enabled in Settings → Reporting for
double-click to work.

Rig control
-----------

When rig control is enabled (Settings → Communication), double-clicking a
spot also sets the radio, through one of two backends:

* **DX Lab Commander** (TCP port 52002 by default).
* **rigctld** (Hamlib network rig control, TCP port 4532 by default), for
  example the K2K3 Controller's CAT/PTT bridge.

**Track Band filter from VFO** makes the Band filter follow the radio's
frequency.  Turn it off if the backend reports a stale or wrong frequency.

The backend must be running and reachable.  If it is not, a digital spot is
still sent to WSJT-X, but the radio is not moved.  See :doc:`configuration`
for the backend settings.

.. _band-map:

Band map
--------

The band map shows the spots of the current band as vertical lines on a
frequency-versus-SNR plot.  The band is the Band filter; with **All**, it is
the radio's band (rig control) or WSJT-X's band.

* **X-axis** — frequency in kHz.  The CW, FT8, FT4, FT2, SSB and RTTY
  segments of the band are shaded in their mode colors.
* **Y-axis** — SNR in dB.
* **Line color** — the mode: blue FT8, medium blue FT4, pale blue FT2, green
  CW, magenta SSB, orange RTTY, yellow other modes.  A shaded band around
  each line shows the signal's bandwidth.
* **Line width** — thin (1 px) for an ``n/a`` award status; thick (3 px)
  when the spot can count toward the award (new, worked or confirmed).
* **Label** — the callsign, angled above the line.  Hover over a line for
  the callsign, frequency, mode, SNR and entity.

The band map uses the same filters, award criterion and spot expiry as the
table.

Mode zoom buttons
~~~~~~~~~~~~~~~~~

Buttons above the plot set the frequency range:

* **All** — the whole band (auto-range).
* **CW**, **FT8**, **FT4**, **FT2**, **SSB**, **RTTY** — zoom to that mode's
  segment of the current band.  A button is disabled when the band has no
  such segment (e.g. SSB on 30 m).

The mouse wheel zooms and the right button pans, as in other pyqtgraph
plots.

Double-clicking in the band map
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Double-clicking near a spot line does the same as double-clicking the
station's row in the table: digital spots go to WSJT-X (and the radio is
set, if rig control is enabled); CW and SSB spots set the radio.

Country lookup file (CTY)
--------------------------

DX Spotter uses pyhamtools to map callsigns to DXCC entities.  pyhamtools
reads the `CTY country file <https://www.country-files.com/>`_
(``cty.plist``), which maps prefixes to countries, CQ zones, ADIF numbers
and coordinates.  Known errors are corrected afterwards (KG4 with a
three-letter suffix is the United States, not Guantanamo Bay; the JD1 and 3Y
splits).  W1AW signing from a state adds the state to the call
(``W1AW/4GA``, ``W1AW/7WA``), which pyhamtools reads as a foreign prefix (4G
Philippines, 7W Algeria).  For W1AW only, two letters after the district
digit that name one of the 50 states (also after a space, ``/`` or ``-``, or
as the first word of a cluster comment) are taken as the state: the station
shows as ``W1AW/4 GA``, its entity is looked up as ``W1AW/4`` (United
States), and the state is used for WAS and, without a grid, the map
position.  Other letters leave the call unchanged.

Cache location
~~~~~~~~~~~~~~

The file is cached at::

    ~/Library/Application Support/DXSpotter/cty.plist

DX Spotter downloads a fresh copy on first launch and again whenever the
cached copy is more than 30 days old.

Refreshing manually
~~~~~~~~~~~~~~~~~~~

Open Settings → **Databases** and click **Refresh CTY…** to download a
current copy.  The label shows the file's age.  The callsign lookup reloads
when the dialog is accepted.

App bundle (offline use)
~~~~~~~~~~~~~~~~~~~~~~~~

The macOS app bundle includes a copy of ``cty.plist`` from build time.  On
the first launch without internet access this copy is used.  Later updates
need a network connection or a manual **Refresh CTY…**.

Command-line override
~~~~~~~~~~~~~~~~~~~~~

Pass ``--cty-plist /path/to/cty.plist`` to use a specific file instead of
the cache.  See :option:`--cty-plist`.
