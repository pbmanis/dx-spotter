Configuration Reference
=======================

DX Spotter stores its configuration in a TOML file.  Most settings are made
in the **Settings** dialog; the Data Filters, award criterion and display
filter in the main window are saved too.

The file is written when you quit DX Spotter (it is created at the first
quit), not while it runs.  Edit it by hand only while DX Spotter is not
running, or your changes are overwritten at the next quit.

.. image:: _images/dx_spotter_settings.png
   :width: 60%
   :alt: DX Spotter settings dialog

Settings dialog
---------------

Open it with **Preferences…** (⌘, on macOS; in the application menu, or in
the File menu on other platforms).  It opens by itself on the first run.  The
settings are grouped in six tabs.

Log & Station tab
~~~~~~~~~~~~~~~~~

**Log Source (read-only)**

* **ADIF file** — browse to an ADIF export (``*.adif`` or ``*.adi``).  The
  file is read at startup, when the path changes, and with File → **Reload
  Log**.
* **RumLogNG (CloudKit database)** — macOS only, available once RumLogNG has
  been run.  The database is opened read-only; DX Spotter never writes to it.

**Station**

* **My Callsign** — your callsign, used for your own PSK Reporter reports,
  the WSJT-X ``me`` filter, the WSPR map and wspr.live "heard me" polling.
  The ``-c`` command-line option overrides it.
* **My Grid Square** — your Maidenhead locator, up to six characters (e.g.
  ``FN31pr``).  Used for distances, the Range column, sunrise and sunset, and
  the World Map.

**Display**

* **SNR Plot Background** — background color of the SNR history plot.
* **Hide the Time column** — hides the spot table's **Time** column (the UTC
  time a spot was received).  The **Spot Age** column stays, so you still see
  how long ago each station was heard.  Applies in Laptop Mode as well; since
  Laptop Mode does not show Spot Age, the table then has no time column at
  all.

WSJT-X / WSPR tab
~~~~~~~~~~~~~~~~~

**UDP Network (WSJT-X and WSPR)**

* **UDP Server Address** — multicast or unicast address.  Recommended:
  ``224.0.0.1`` (multicast).  Must match WSJT-X Settings → Reporting.
* **UDP Port** — port number (default ``2237``).  Must match WSJT-X.

WSPR spots and "who heard me" reports from the K2K3 Controller arrive on the
same address and port; set them in the controller's Settings → WSPR →
"Send spots to".

**WSJT-X**

* **Reporter Grid Prefixes** — space-separated two-character Maidenhead
  fields (e.g. ``FM FN FL EL EN EM``).  Despite its place in this group, it
  filters **PSK Reporter** spots: only reports from receivers in these
  fields are shown.  Leave blank to accept reporters worldwide.
* **Call Re-show Interval** — seconds before a station decoded again by
  WSJT-X moves back to the top of the table (default ``300``; ``0`` for no
  limit).  Repeat decodes still update the station's SNR.
* **No-decode warning after** — minutes without WSJT-X decodes before the
  WSJT-X status indicator turns yellow (default ``2``).
* **Show WSJT-X decodes** — adds WSJT-X decodes to the table and terminal.
  When off, the listener keeps running (for the status indicator and
  double-click) but decodes are not shown.

**WSPR (K2K3 Controller)**

* **Show WSPR decodes** — adds the controller's WSPR decodes to the table
  and map (Src ``R``).
* **Show who heard me** — adds stations that heard your WSPR transmissions
  (Src ``H``), from reports the controller forwards and from DX Spotter's own
  wspr.live polling every 5 minutes, which needs your callsign.

PSK Reporter tab
~~~~~~~~~~~~~~~~

* **Enable** — connect to the PSK Reporter MQTT feed.
* **MQTT Host** / **MQTT Port** — the broker (default
  ``mqtt.pskreporter.info``, port ``1883``).
* **Service Name** — a label for your reference; not used for the
  connection.
* **Call Re-show Interval** — seconds before a station reported again by PSK
  Reporter moves back to the top of the table (default ``300``; ``0`` for no
  limit).
* **No-spot warning after** — minutes without messages from the broker
  before the PSKR status indicator turns yellow (default ``3``), which
  signals a stalled feed rather than a quiet band.

Communication tab (rig control)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* **Enable rig control for CW / SSB spots** — double-clicking a CW or SSB
  spot sets the radio's frequency and mode; double-clicking a digital spot
  also sets the radio to the standard dial frequency before handing the
  spot to WSJT-X.
* **Track Band filter from VFO** — the Band filter follows the radio's
  frequency.  Turn it off if the backend reports a stale or wrong frequency;
  double-click still works.
* **Backend** — **DX Lab Commander** or **rigctld (Hamlib /
  K2K3Controller)**.  Only one backend talks to the radio; pick the one
  connected to it.
* **TCP Port**, **Query timeout**, **Verify delay** — for each backend.  The
  verify delay (seconds to wait before reading back the radio's state) must
  cover at least one backend poll cycle, about 0.7 s.

The backend's host (normally ``127.0.0.1``) is set only in the configuration
file (``commander_host``, ``rigctld_host``).

.. _dx-cluster-tab:

DX Cluster tab
~~~~~~~~~~~~~~

**DX Cluster Filtering**

* **Only show spots from US/Canada spotters** — shows a cluster spot only
  when the *spotter* (not the DX station) is in the United States or Canada.

**Cluster 1 … Cluster 4** — up to four DX cluster connections, shown as
**T1** … **T4** in the status bar.  For each:

* **Enable** — connect now and at startup.
* **Host** / **Port** — the cluster node (common ports: ``7300``, ``23``).
* **Callsign** — your login callsign.  DXSpider nodes allow one session per
  callsign across the whole cluster network, so two clusters logged in with
  the same callsign disconnect each other.  If you enter a callsign without
  an SSID, DX Spotter appends the cluster number (``NC3G`` on Cluster 3 logs
  in as ``NC3G-3``); a callsign you enter with an SSID is used as is.
* **Login cmd** — optional command sent after login, e.g. ``sh/dx/50`` to
  fill the table with recent spots.

Changing a cluster's **Enable**, **Host**, **Port** or **Callsign** closes
that session and opens a new one.  Changing only **Login cmd** does not
reconnect; the new command is sent at the next login.

**Connections and reconnection.**  Cluster operators object to clients that
reconnect often, so DX Spotter opens one session per cluster at startup and
keeps it:

* If the connection is lost through a network error (no route, reset by the
  network, keepalive failure), DX Spotter tries again every 5 minutes.
* If the *node* closes the session, DX Spotter does not reconnect.  The
  label shows ``T3: 🚫 dropped`` and a popup explains what happened, with
  the last lines the node sent.  A node usually does this when the same login
  is already in use — most often DX Spotter running on a second computer —
  or when it rejects the login or is restarting.  Close the other session or
  change the callsign (e.g. a different ``-SSID``), then choose
  **Reconnect** (or right-click the label later to bring the popup back).
* On quit, DX Spotter logs out of each node with ``bye``.  It also logs out
  before the computer sleeps and reconnects about 15 seconds after it wakes
  (macOS, Windows, and Linux with systemd).

PSK Reporter follows the same rules: one connection, a retry every 5 minutes
after a lost connection, and no retry if the broker refuses the connection.

Databases tab
~~~~~~~~~~~~~

**Country Lookup File (CTY)** — the country file used to resolve each
callsign's DXCC entity.  **Refresh CTY…** downloads the current file.

**FCC Amateur Call Database** — the FCC license database, used for reporter
locations and the Reporter column's right-click details.  **Update FCC
Database…** downloads and indexes it in the background.

**LoTW User Activity (ARRL)**

ARRL publishes a list of every callsign that has uploaded to Logbook of The
World, with the date of its most recent upload.  The list is public (no LoTW
login is needed), about 6 MB, and updated daily.  DX Spotter downloads it at
startup when its copy is more than a day old, in the background; until the
download finishes, no station shows as a LoTW user.

* **Last upload within** — a station counts as an active LoTW user only if
  its last upload is no older than this many days (default ``365``).  Set to
  ``0`` (shown as "no cutoff") to count any station that has ever uploaded.
  This controls the spot table's **L** column; the DX Call right-click popup
  shows the actual date, in orange when it is older than the cutoff.
* **Update LoTW User List…** — downloads the list now, in the background.

A station that uploads rarely may still confirm eventually, so treat the
cutoff as a hint, not a rule.

Online Services tab
~~~~~~~~~~~~~~~~~~~

**QRZ.com Lookup**

Used by the right-click popup on a **DX Call** cell (see
:doc:`display`).

* **Username** / **Password** — your QRZ.com login.  Leave the username
  blank to turn QRZ lookups off; the popup then shows only the LoTW status.

  - A **free** QRZ.com account is enough for basic data: name, city, state
    and country.
  - An **XML Logbook Data subscription** returns the full record: address,
    grid, license class and QSL preferences.
  - DX Spotter detects which kind of account you have when it logs in; there
    is nothing to set.  The popup notes "Free QRZ account: limited data" when
    the record is limited.

  The password is stored in the system keychain (on macOS, the login
  Keychain, as an entry named ``DXSpotter QRZ``), never in ``config.toml``.
  It is visible in the Keychain Access application, not in the Passwords
  application.  The first time DX Spotter reads it, macOS may ask whether
  to allow access; choose **Always Allow**.  A rebuilt (unsigned) app may ask
  again.

* **Test Login** — logs in with the username and password as entered and
  shows the account type ("Subscriber (expires …)" or "Free account (limited
  data)") or the error QRZ reports.

* **Open QRZ pages in** — the browser used by the popup's **Open on
  QRZ.com** button.  See the next section.

.. _opening-qrz-pages:

Opening QRZ pages in the browser
""""""""""""""""""""""""""""""""

Normally, every time a program opens a web page, the browser puts it in a
new tab, so looking up a dozen stations leaves a dozen QRZ tabs.  Where the
operating system allows it, DX Spotter instead reuses a tab that is already
showing qrz.com: that tab is pointed at the new station's page and brought to
the front.  If no browser tab is showing qrz.com, a new tab is opened, and
that tab is reused next time.

Whether a tab can be reused depends on the operating system and the browser:

.. list-table::
   :header-rows: 1
   :widths: 14 30 56

   * - Platform
     - Choices (default first)
     - Behavior
   * - macOS
     - Safari, Google Chrome, Microsoft Edge, Brave, System default browser
     - Safari, Chrome, Edge and Brave **reuse** a tab showing qrz.com, using
       AppleScript.  "System default browser" always opens a new tab.
       Firefox cannot be controlled this way; choose "System default
       browser" if Firefox is your default.
   * - Windows
     - Microsoft Edge, Google Chrome, System default browser
     - Always opens a **new tab** in the chosen browser.  Windows browsers
       give other programs no way to choose one of their tabs.
   * - Linux
     - System default browser
     - Opens a **new tab** in your default browser (the one already
       running, if any).

The first time DX Spotter opens a QRZ page in Safari, Chrome, Edge or Brave
on macOS, macOS asks for permission, for example "DX Spotter wants access to
control Safari".  Choose **OK**.  If you choose **Don't Allow**, DX Spotter
opens QRZ pages in a new tab of the system default browser instead.  You can
change the answer later in System Settings → Privacy & Security →
Automation, under DX Spotter (or under Terminal or your editor, when DX
Spotter is run from source).  A rebuilt (unsigned) app may ask again.

If the chosen browser is not installed, DX Spotter uses the system default
browser (new tab).  The chosen browser is started if it is not running.

.. tip::

   On macOS, pin a qrz.com tab (in Safari, right-click the tab and choose
   **Pin Tab**) to keep a permanent lookup tab.  DX Spotter reuses the
   pinned tab like any other qrz.com tab, and it stays put when you close
   other tabs or restart the browser.

**Space Weather (NASA DONKI)**

* **API key** — the NASA key used for the geomagnetic storm level in the
  space-weather line at the top of the window.  ``DEMO-KEY`` (the default) is
  NASA's shared demo key, limited to 50 requests a day, so the storm level is
  fetched hourly.  With a free personal key from https://api.nasa.gov it is
  fetched every 15 minutes.  The other space-weather values are fetched
  hourly either way; see the space-weather line in :doc:`usage`.

.. note::

   The UDP address and port, and the WSJT-X **Call Re-show Interval**, take
   effect at the next launch.  All other changes — including enabling or
   changing a DX cluster or PSK Reporter — take effect when you click
   **OK**.  The configuration file itself is written when you quit.

File location
-------------

==========  ================================================================
Platform    Path
==========  ================================================================
macOS       ``~/Library/Application Support/DXSpotter/config.toml``
Windows     ``%APPDATA%\\DXSpotter\\config.toml``
Linux       ``$XDG_CONFIG_HOME/dxspotter/config.toml``
            (falls back to ``~/.config/dxspotter/config.toml``)
==========  ================================================================

The file is plain text.  Unknown keys are ignored; missing keys take the
defaults listed below.  On macOS the same folder holds the cached country
file (``cty.plist``), the FCC database (``fcc_calls.db``), the LoTW user list
(``lotw-user-activity.csv``) and the spots saved at the last quit
(``spots.json``).

TOML key reference
------------------

[network]
~~~~~~~~~

.. option:: udp_address = "224.0.0.1"

   UDP address that WSJT-X sends to.  The default ``224.0.0.1`` is the
   WSJT-X standard multicast group, which lets DX Spotter, RUMlogNG,
   GridTracker and JTAlert each receive their own copy of every packet.
   Set the same value in WSJT-X Settings → Reporting → UDP Server.

   (An older ``udp_port`` key here is read once and moved to ``wsjt_port``.)

[adif]
~~~~~~

.. option:: log_source = "adif"

   Which log to use: ``"adif"`` (an ADIF file, ``path``) or ``"rumlogng"``
   (the RumLogNG CloudKit database, macOS only, opened read-only).

.. option:: path = ""

   Path to the ADIF log file.  Ignored for RumLogNG.

[filters]
~~~~~~~~~

.. option:: my_call = ""

   Your callsign; the ``-c`` option overrides it.  Empty for none.

.. option:: my_grid = "FM05kw"

   Your Maidenhead grid square.  Change this to your own.

.. option:: band = "10m"

   Band filter at startup.

.. option:: mode = "FC"

   Mode filter.  See :option:`-m` for the values.

.. option:: decode_filter = "CQ"

   WSJT-X decode filter: ``"CQ"``, ``"all"`` or ``"me"``.

.. option:: max_range = 0

   Maximum distance in km from your grid to the reporting station (the Range
   column).  ``0`` for no limit.

.. option:: max_spot_age = 30

   Remove spots older than this many minutes.  ``0`` keeps them.

.. option:: enable_skimmer_spots = false

   Show spots from skimmers (spotter callsign ending in ``-#``).

.. option:: wsjt_enabled = true

   Start the WSJT-X UDP listener at launch.

.. option:: wsjt_port = 2237

   UDP port for WSJT-X packets.  Must match WSJT-X.

.. option:: wsjt_show_decodes = true

   Show WSJT-X decodes in the table and terminal.

.. option:: wspr_show_decodes = true

   Show WSPR decodes from the K2K3 Controller.

.. option:: wspr_show_heard = true

   Show stations that heard your WSPR transmissions.

.. option:: rx_grid_prefixes = ["FM", "FN", "FL", "EL", "EN", "EM"]

   Show PSK Reporter spots only from receivers in these grid fields.  ``[]``
   accepts reporters worldwide.

.. option:: wsjt_reshow_secs = 300

   Seconds before a station decoded again by WSJT-X moves back to the top of
   the table.  ``0`` for no limit.

.. option:: wsjt_no_spot_mins = 2

   Minutes without WSJT-X decodes before the WSJT-X indicator turns yellow.

[ui]
~~~~

.. option:: criterion = "mixed"

   Award criterion used to color the table:

   =========== ============================================
   Value       Award
   =========== ============================================
   ``5bd``     5 Band DXCC (80 / 40 / 20 / 15 / 10 m)
   ``warc``    DXCC WARC (30 / 17 / 12 m)
   ``cw``      DXCC CW
   ``mixed``   DXCC Mixed (default)
   ``digital`` DXCC Digital
   ``ssb``     DXCC SSB
   ``6m``      DXCC 6M
   ``was``     Worked All States, per band
   =========== ============================================

.. option:: display_filter = "all"

   Row visibility filter:

   =============== =================================================
   Value           Effect
   =============== =================================================
   ``all``         Show all spots (default).
   ``us_canada``   Show only the US, Alaska, Hawaii and Canada.
   ``dxcc_only``   Hide the mainland United States (DXCC 291).
   ``unconfirmed`` Hide entities already confirmed under the active
                   criterion.
   =============== =================================================

.. option:: grayline_mode = "Log"

   What the World Map showed at the last quit: ``"Log"``, ``"Spots"`` or
   ``"WSPR"``.

.. option:: snr_plot_background = "black"

   Background color of the SNR history plot: a color name or ``"#rrggbb"``.

.. option:: hide_time_column = false

   Set to ``true`` to hide the spot table's Time column; the Spot Age column
   stays.

[lookup]
~~~~~~~~

QRZ.com and space-weather settings (Settings → Online Services) and the LoTW
settings (Settings → Databases).  The QRZ password is not stored here; it is
kept in the system keychain.

.. option:: qrz_username = ""

   QRZ.com username for the DX Call right-click popup.  Empty turns QRZ
   lookups off.

.. option:: lotw_cutoff_days = 365

   A station counts as a LoTW user (the **L** column) only if its last LoTW
   upload is no older than this many days.  ``0`` counts any upload.

.. option:: qrz_browser = "safari"

   Browser for the **Open on QRZ.com** button: ``"safari"``, ``"chrome"``,
   ``"edge"``, ``"brave"`` or ``"default"`` (the system default browser,
   always a new tab).  The default is ``"safari"`` on macOS, ``"edge"`` on
   Windows and ``"default"`` on Linux.  A value not offered on the platform
   (e.g. ``"safari"`` in a config copied from a Mac to a Windows computer) is
   treated as the platform default.  See `Opening QRZ pages in the
   browser`_.

.. option:: space_weather_api_key = "DEMO-KEY"

   NASA DONKI API key for the space-weather line's geomagnetic storm level:
   fetched hourly with ``"DEMO-KEY"`` (NASA's demo key), every 15 minutes
   with a personal key.

[rig]
~~~~~

.. option:: rig_control_enabled = false

   Set the radio when a spot is double-clicked.

.. option:: rig_track_band = true

   Let the radio's frequency set the Band filter.

.. option:: rig_backend = "commander"

   ``"commander"`` (DX Lab Commander) or ``"rigctld"`` (Hamlib network rig
   control).

.. option:: commander_host = "127.0.0.1"

   Host of the Commander process (normally the same computer).

.. option:: commander_port = 52002

   TCP port Commander listens on (Commander's documented default).

.. option:: commander_timeout = 0.2

   Seconds to wait for each Commander reply.

.. option:: commander_verify_delay = 0.75

   Seconds to wait after a command before reading back the radio's state.

.. option:: rigctld_host = "127.0.0.1"

   Host of the rigctld process.

.. option:: rigctld_port = 4532

   TCP port rigctld listens on (the Hamlib and K2K3 Controller default).

.. option:: rigctld_timeout = 0.2

   Seconds to wait for each rigctld reply.

.. option:: rigctld_verify_delay = 0.75

   Seconds to wait after a command before reading back the radio's state.

[telnet]
~~~~~~~~

.. option:: us_ca_spotters_only = false

   Show cluster spots only from spotters in the United States or Canada.

[telnet.cluster1] … [telnet.cluster4]
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each of the four DX cluster connections has the same keys:

.. option:: enabled = false

   Connect to this cluster at startup.

.. option:: host = ""

   Hostname or IP address of the cluster node (e.g. ``"dxc.w3lpl.net"``).

.. option:: port = 7300

   TCP port of the node.

.. option:: callsign = ""

   Login callsign.  Without an SSID, the cluster number is appended (see
   `DX Cluster tab`_).

.. option:: command = ""

   Command sent after login (e.g. ``"sh/dx/50"``); empty to send none.

[pskr]
~~~~~~

.. option:: enabled = true

   Connect to PSK Reporter at startup.

.. option:: host = "mqtt.pskreporter.info"

   MQTT broker host.

.. option:: port = 1883

   MQTT broker port.

.. option:: service_name = "PSK Reporter"

   A label for your reference only.

.. option:: reshow_secs = 300

   Seconds before a station reported again moves back to the top of the
   table.  ``0`` for no limit.

.. option:: no_spot_mins = 3

   Minutes without broker messages before the PSKR indicator turns yellow.

Example config.toml
-------------------

.. code-block:: toml

   # DXSpotter configuration — safe to edit by hand.

   [network]
   udp_address = "224.0.0.1"

   [adif]
   log_source = "adif"
   path       = "/Users/alice/Documents/log.adif"

   [filters]
   my_call       = "W1XYZ"
   my_grid       = "FN31pr"
   band          = "20m"
   mode          = "FC"
   decode_filter = "CQ"
   max_range     = 3000
   max_spot_age  = 30
   enable_skimmer_spots = false
   wsjt_enabled       = true
   wsjt_port          = 2237
   wsjt_show_decodes = true
   wspr_show_decodes = true
   wspr_show_heard = true
   rx_grid_prefixes   = ["FM", "FN", "FL", "EL", "EN", "EM"]
   wsjt_reshow_secs   = 300
   wsjt_no_spot_mins  = 2

   [ui]
   criterion      = "mixed"
   display_filter = "all"
   grayline_mode  = "Log"
   snr_plot_background = "black"
   hide_time_column = false

   [lookup]
   # The QRZ password is kept in the system keychain, not here.
   qrz_username     = "W1XYZ"
   lotw_cutoff_days = 365
   qrz_browser      = "safari"
   space_weather_api_key = "DEMO-KEY"

   [rig]
   rig_control_enabled    = true
   rig_track_band         = true
   rig_backend            = "commander"
   commander_host         = "127.0.0.1"
   commander_port         = 52002
   commander_timeout      = 0.2
   commander_verify_delay = 0.75
   rigctld_host           = "127.0.0.1"
   rigctld_port           = 4532
   rigctld_timeout        = 0.2
   rigctld_verify_delay   = 0.75

   [telnet]
   us_ca_spotters_only = false

   [telnet.cluster1]
   enabled  = true
   host     = "dxc.w3lpl.net"
   port     = 7300
   callsign = "W1XYZ"
   command  = ""

   # [telnet.cluster2] … [telnet.cluster4] have the same keys.

   [pskr]
   enabled      = true
   host         = "mqtt.pskreporter.info"
   port         = 1883
   service_name = "PSK Reporter"
   reshow_secs  = 300
   no_spot_mins = 3
