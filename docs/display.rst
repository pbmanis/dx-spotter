Spot Table: Columns, Colors, and Filters
==========================================

Spot table columns
------------------

The table has one row per callsign and band.  A station heard by several
sources (WSJT-X, PSK Reporter, the DX clusters) shares one row, which shows
the newest spot that passes the current filters.  When a station is heard
again, its row moves to the top.

The columns, left to right:

.. list-table::
   :header-rows: 1
   :widths: 14 86

   * - Column
     - Description
   * - **DX Call**
     - Callsign of the spotted station.  For a PSK Reporter report of *your*
       signal (your callsign was heard), and for a WSPR "heard me" report,
       this is the station that heard you.  Right-click for the station's
       QRZ.com record and LoTW status.  W1AW signing from a state
       (``W1AW/4GA``, ``W1AW/7WA``, ``W1AW/4 GA``) shows as ``W1AW/4 GA``,
       one row per state; the entity and lookups use ``W1AW/4``, and the
       row is placed at the center of the state when it has no grid.
   * - **SNR**
     - Signal-to-noise ratio in dB as reported, e.g. ``-10 dB``.  When the
       station's WSJT-X decode passes the filters along with other sources,
       this is the latest WSJT-X SNR.  Blank for cluster spots without a
       report.  Sorts numerically.  Right-click for a plot of the station's
       recent SNR reports.
   * - **Entity**
     - DXCC entity resolved from the callsign (cty.plist via pyhamtools,
       with corrections for known errors such as KG4).  With the **WAS**
       award criterion, US stations show ``US <state>`` (``US ?`` for a
       portable call whose state is unknown).
   * - **DX Grid**
     - Maidenhead grid square of the station (up to 6 characters).  A WSJT-X
       or PSK Reporter spot without a grid (e.g. a ``RR73`` message) takes
       the grid the station sent earlier on the band.  Blank when unknown;
       always blank for cluster spots.
   * - **Time**
     - UTC time the spot was received, ``YYYY-MM-DD HH:MM:SS`` (``HH:MM:SS``
       in Laptop Mode).  Can be hidden: Settings → Log & Station → Display →
       **Hide the Time column**.
   * - **L**
     - ``L`` when the station is a LoTW user whose last upload is within the
       cutoff set in Settings → Databases (default 365 days); blank
       otherwise, or while the LoTW user list is still loading.  Hover over
       the header for a reminder.
   * - **Spot Age**
     - Time since the spot was received: ``Xs``, ``Xm YYs`` or ``Xh YYm``,
       updated every 15 seconds.  See `Spot expiry`_.  Right-click for the
       SNR plot, as for the SNR column.
   * - **dHz**
     - For FT8, FT4 and FT2: the audio offset in Hz from the band's standard
       dial frequency (the signal's position in the WSJT-X waterfall).  For
       CW, SSB and other modes: the spot's frequency in Hz.  ``0`` for WSPR.
   * - **Dist**
     - Distance in km.  PSK Reporter: from the station to the reporter that
       heard it.  WSJT-X and WSPR decodes: from your grid to the station
       (``0`` when it sent no grid).  WSPR "heard me": as reported by
       wspr.live.  ``0`` for cluster spots.
   * - **Mode**
     - ``FT8``, ``FT4``, ``FT2``, ``CW``, ``SSB``, ``WSPR``, etc.
   * - **Band**
     - Amateur band, e.g. ``20m``.
   * - **Src**
     - Spot source: ``P`` PSK Reporter; ``W`` WSJT-X decode (row in italic);
       ``R`` WSPR decode from the K2K3 Controller; ``H`` a station that heard
       your WSPR signal ("heard me"); ``T1`` … ``T4`` DX cluster 1 to 4.  When
       the station's WSJT-X decode passes the filters along with other
       sources, all of them are listed, WSJT-X first (e.g. ``W+P+T1``).
   * - **Reporter**
     - Who reported the spot.  PSK Reporter: the receiving station.  DX
       cluster: the spotter (a ``-#`` suffix marks a skimmer).  WSJT-X and
       WSPR decodes: your callsign (``WSJT-X`` or ``WSPR`` if none is set).
       Right-click for the reporter's FCC license details.
   * - **Rptr Grid**
     - Grid square of the reporter (up to 6 characters).  Your own grid for
       WSJT-X and WSPR decodes; usually blank for cluster spots.
   * - **Range**
     - Distance in km from *your* grid to the reporter, used by the **Max
       Range** filter.  PSK Reporter: from the reporter's grid.  DX cluster:
       from the spotter's FCC license location (``0``, never filtered, when
       the spotter is not in the FCC database).  ``0`` for WSJT-X and WSPR,
       which your own station received.
   * - **QSL**
     - Award status text for the active criterion; see `Award color
       scheme`_.  Right-click for the matching QSOs in your log.

Award color scheme
-------------------

Every row is colored according to the active **Award Criterion** (selected in
the left panel) and the DXCC award status of the spotted entity.

.. list-table::
   :header-rows: 1
   :widths: 15 20 65

   * - Color
     - Status
     - Meaning
   * - Dark red background, white text
     - **New**
     - Entity never worked under this criterion.  Worth pursuing.
   * - Teal background, white text
     - **Worked**
     - Entity worked (QSO in log) but not yet confirmed (LoTW or paper QSL).
   * - Dark gray background, light gray text
     - **Confirmed**
     - Entity already confirmed for this criterion.  No action needed.
   * - Dark gray background, dim gray text
     - **n/a**
     - The spot cannot count toward the criterion: wrong mode (e.g. FT8
       against DXCC CW), wrong band (e.g. 40 m against 5 Band DXCC), or, for
       WAS, the station's state is unknown.
   * - Terracotta background, cyan text
     - **Over 100** (5 Band DXCC only)
     - New entity on a band that already has 100 or more confirmed entities,
       so that band's 5 Band DXCC requirement is met.
   * - Orange background, yellow text
     - **New** (WAS only)
     - State not yet worked on this band.

Rows of a station that is in a QSO (detected from WSJT-X decodes) are
dimmed to 75 % brightness; see `Row font styles`_.

The **QSL column** also displays a brief text label:

* ``New [Mix]`` — never worked, Mixed criterion.
* ``Wkd [CW]: W1AW 20m/CW 2023-04-01`` — worked but unconfirmed; shows the
  most recent matching QSO.  ``(n)`` appears when there are multiple QSOs.
* ``Conf [Mix]: W1AW 20m/FT8 2023-01-15`` — confirmed; shows the most recent
  confirmed QSO.
* ``New &  band>100 [5BD/20m]`` — 5BD over-100 status.
* ``— [6M]`` — n/a (e.g. a non-6M spot against the 6M criterion).

Right-click actions
~~~~~~~~~~~~~~~~~~~

What a right-click shows depends on the column:

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Column
     - Right-click shows
   * - **DX Call**
     - The station's QRZ.com record and LoTW status (see below).
   * - **SNR**, **Spot Age**
     - A plot of the station's recent SNR reports on the row's band, from
       WSJT-X, PSK Reporter and the DX clusters.
   * - **Reporter**
     - The reporting station's FCC license details (name, class, city),
       when the FCC database has been downloaded.
   * - **QSL**
     - All confirmed and worked QSOs for that DXCC entity under the active
       criterion, sorted by band (low to high) then by mode.

**QRZ and LoTW popup (DX Call column)**

The popup opens at the mouse pointer and closes when the pointer leaves it.
It shows at once:

* **LoTW** — the date of the station's last LoTW upload (green), in orange
  when older than the LoTW cutoff, or "not a user".

and, after a moment, the station's QRZ.com record:

* **Name**, **QTH** (city, state, country), **Grid** with the distance and
  bearing from your grid, license **Class**, and **QSL** routes (LoTW, eQSL,
  Mail: Y, N or ? when the station has not said; and the QSL manager).
  Rows QRZ has no data for are left out.  With a free QRZ account only the
  name and QTH are available, and the popup says "Free QRZ account: limited
  data".
* **Record** — shown when QRZ had no record for a portable call such as
  ``DL/W1AW/P`` and the home call (``W1AW``) was looked up instead.
* "Not found on QRZ" — QRZ has no record of the call.  This is a strong
  hint of a bad decode or a non-callsign (e.g. a short-wave listener's
  name), although some genuine DX stations are not on QRZ.

When QRZ has a record, an **Open on QRZ.com** button opens the station's QRZ
page in your browser.  On macOS with Safari, Chrome, Edge or Brave, the page
replaces the one in a tab already showing qrz.com instead of opening a new
tab; see :ref:`Opening QRZ pages in the browser <opening-qrz-pages>`.

QRZ lookups need a QRZ.com login (Settings → Online Services); without one the
popup shows only the LoTW status.  Each call is looked up once per session.

Award criteria
--------------

The award criterion is selected with the **Award Criteria** radio buttons in
the left panel.

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Criterion
     - Description
   * - **5 Band DXCC**
     - Entities confirmed on each of 80, 40, 20, 15 and 10 m, judged per
       band: a 20 m spot is compared only with 20 m QSOs.  Spots on other
       bands are **n/a**.  A new entity on a band that already has 100 or
       more confirmed entities is shown as **Over 100**.
   * - **DXCC WARC**
     - As 5 Band DXCC, for 30, 17 and 12 m.  Spots on other bands are
       **n/a**.
   * - **DXCC CW**
     - Only CW QSOs count.  Spots in other modes are **n/a**.
   * - **DXCC Mixed**
     - QSOs in any mode on any band count (default criterion).
   * - **DXCC Digital**
     - Only digital-mode QSOs count: FT8, FT4, FT2, JS8, JT65, JT9, PSK31,
       PSK63, RTTY, WSPR, MSK144, OLIVIA, CONTESTIA, MFSK.  Spots in other
       modes are **n/a**.
   * - **DXCC SSB**
     - Only SSB QSOs count.  Spots in other modes are **n/a**.
   * - **DXCC 6M**
     - Only 6 m QSOs count.  Spots on other bands are **n/a**.
   * - **WAS**
     - Worked All States, judged per band (the label shows the selected
       band).  A US station's state comes from your log, or else from the
       FCC database (not for portable calls such as ``W1AW/4``); a W1AW
       station in a state (``W1AW/4 GA``) is in that state.  The Entity
       column shows ``US <state>``.  Non-US stations and US stations whose
       state is unknown are **n/a**.

Display filters
---------------

The **Display Filter** radio group controls which rows are visible.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Filter
     - Effect
   * - **All**
     - No rows are hidden (default).
   * - **US, AK, HI, VE**
     - Shows only the mainland United States (DXCC 291), Alaska (6), Hawaii
       (110) and Canada (1).
   * - **DXCC only (no mainland US)**
     - Hides the mainland United States (DXCC 291); everything else,
       including Canada, Alaska and Hawaii, is shown.
   * - **Unconfirmed or New**
     - Hides entities (or, for WAS, states) already **confirmed** under the
       active award criterion, leaving the spots that still have award value.

The display filter works together with the **Data Filters** in the left
panel (band, mode, decode filter, maximum range, skimmer spots).  Hidden
spots are kept, and reappear when a filter is changed back.

Row font styles
---------------

* **Normal (upright)** — the row shows a PSK Reporter, DX cluster or WSPR
  spot.
* **Italic** — the row shows a WSJT-X decode (heard by your own station).
* **Bold** — the selected callsign (single-click a row to select; all rows
  of that callsign are bold).
* **Bold italic** — the selected callsign, on a WSJT-X row.
* **Dimmed colors** (75 % brightness) — the station is in a QSO with someone
  else (it stopped calling CQ), detected from WSJT-X decodes.  Full colors
  return when it calls CQ again.

Band map display
----------------

The band map, below the table, shows the spots of the current band as
vertical lines on a frequency-versus-SNR plot.  Line color is the mode (blue
FT8, medium blue FT4, pale blue FT2, green CW, magenta SSB, orange RTTY,
yellow other modes); line width is the award value (thin for **n/a**, thick
otherwise).  It uses the same filters, award criterion and spot expiry as the
table, and double-clicking near a line does the same as double-clicking the
station's row.  Mode buttons above the plot zoom to the band's CW, FT8, FT4,
FT2, SSB or RTTY segment.  See :ref:`band-map` for details.

Spot updates
------------

Incoming spots are collected and added to the table once a second.  For
each station and band, the latest spot from each source (WSJT-X, PSK
Reporter, each DX cluster, WSPR) is kept, and the row shows the newest one
that passes the filters.

When a station is heard again, its row is moved to the **top** of the table
with the new information, so the most recently active stations are at the
top.  If you have sorted the table by clicking a column header, that sort
order is applied instead.

The **Call Re-show Interval** settings (WSJT-X and PSK Reporter, default
300 s) limit how often a station can jump back to the top: a station heard
again within the interval is not moved, although a WSJT-X decode still
updates its SNR.

Spot expiry
-----------

Spots older than **Max Spot Age** (Data Filters panel, default 30 minutes)
are removed in the age update every 15 seconds.  Each source's spot expires
on its own: a row whose spots have all expired is removed, and a row that
still has a newer spot from another source shows that one.  Setting Max Spot
Age to ``0`` disables expiry.
