"""Popup with a callsign's QRZ.com record and LoTW status.

:class:`CallInfoPopup` is shown by a right-click on a DX Call cell of the
spot table.  It appears at once with the call's LoTW status (from
:mod:`lotw_users`) and "Looking up…" for QRZ; the QRZ part is filled in when
the background lookup finishes (:meth:`CallInfoPopup.show_qrz_result`).  An
"Open on QRZ.com" button opens the call's QRZ page in the chosen browser,
reusing a QRZ tab where the platform allows (see :mod:`browser_tabs`), when
QRZ has a record for it.

Like the SNR history popup, it is drawn over its parent window with the
click point just inside its top-left corner, and hides when the mouse
leaves it.
"""

from __future__ import annotations

import html
import threading
import urllib.parse
from datetime import UTC, datetime

from pyhamtools.locator import calculate_distance, calculate_heading
from PyQt6.QtCore import QEvent, QPoint
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

import browser_tabs
import lotw_users
from qrz_lookup import QRZ_PAGE_URL, QrzResult

_MARGIN_PX: int = 10  # the click point lies this far inside the popup
_OK_COLOR: str = "#7fdf7f"  # recent LoTW upload
_WARN_COLOR: str = "#ffb347"  # LoTW upload older than the cutoff
_DIM_COLOR: str = "#aaaaaa"  # notes and missing data


def _yes_no(flag: str) -> str:
    # QRZ QSL flags: "1" yes, "0" no, empty unknown.
    return {"1": "Y", "0": "N"}.get(flag, "?")


def _row(label: str, value: str) -> str:
    # One label/value table row; the value is escaped.
    return (
        f"<tr><td style='color:{_DIM_COLOR}; padding-right:8px'>{label}</td>"
        f"<td>{html.escape(value)}</td></tr>"
    )


class CallInfoPopup(QFrame):
    """Popup showing a callsign's QRZ record, LoTW status and a QRZ page button.

    Parameters
    ----------
    parent : QWidget
        Window the popup is drawn over (the main window).
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._area_widget: QWidget = parent
        self._call: str = ""
        self._record_call: str = ""  # QRZ record opened by the button
        self._browser: str = browser_tabs.platform_default_browser()
        self._lotw_html: str = ""
        self._qrz_html: str = ""
        self.setFrameShape(QFrame.Shape.Box)
        fixed_family: str = QFontDatabase.systemFont(
            QFontDatabase.SystemFont.FixedFont
        ).family()
        self.setStyleSheet(f"""
            CallInfoPopup {{
                background-color: #1a1a2e;
                border: 1px solid #006080;
            }}
            QLabel {{
                color: #ffffff;
                font-family: {fixed_family};
                font-size: 11pt;
            }}
        """)
        self._label: QLabel = QLabel()
        self._button: QPushButton = QPushButton("Open on QRZ.com")
        self._button.clicked.connect(self._open_qrz_page)
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.addWidget(self._label)
        layout.addWidget(self._button)
        self.hide()

    def show_call(
        self, call: str, at: QPoint, lotw_cutoff_days: int, qrz_message: str
    ) -> None:
        """Show the popup for a callsign with its LoTW status and a QRZ message.

        Parameters
        ----------
        call : str
            Callsign to show.
        at : QPoint
            Click point in the parent's coordinates.
        lotw_cutoff_days : int
            LoTW uploads older than this many days are highlighted; ``0``
            for no cutoff.
        qrz_message : str
            Text shown in place of the QRZ record until
            :meth:`show_qrz_result` is called (e.g. ``'Looking up on
            QRZ…'``).
        """
        self._call = call
        self._record_call = ""
        self._lotw_html = self._lotw_text(call, lotw_cutoff_days)
        self._qrz_html = f"<p style='color:{_DIM_COLOR}'>{html.escape(qrz_message)}</p>"
        self._button.hide()
        self._render()
        area = self._area_widget.rect()
        x: int = min(at.x() - _MARGIN_PX, area.width() - self.width() - 2)
        y: int = min(at.y() - _MARGIN_PX, area.height() - self.height() - 2)
        self.move(max(x, 2), max(y, 2))
        self.raise_()
        self.show()

    def show_qrz_result(self, result: QrzResult, my_grid: str) -> None:
        """Fill in the QRZ record of the call being shown.

        A result for any other call (the popup was reopened for another
        call meanwhile) is ignored.

        Parameters
        ----------
        result : QrzResult
            Result of the QRZ lookup.
        my_grid : str
            Operator's Maidenhead grid, for the distance and bearing to the
            station's grid; ignored if empty or invalid.
        """
        if result.call != self._call:
            return
        if result.error:
            self._qrz_html = (
                f"<p style='color:{_WARN_COLOR}'>"
                f"QRZ error: {html.escape(result.error)}</p>"
            )
        elif not result.found:
            self._qrz_html = f"<p style='color:{_WARN_COLOR}'>Not found on QRZ</p>"
        else:
            self._record_call = result.record_call
            self._qrz_html = self._record_text(result, my_grid)
            self._button.show()
        self._render()

    def set_browser(self, browser: str) -> None:
        """Set the browser the "Open on QRZ.com" button uses.

        Parameters
        ----------
        browser : str
            Browser key from :func:`browser_tabs.browser_choices`.
        """
        self._browser = browser

    def leaveEvent(self, event: QEvent | None) -> None:
        super().leaveEvent(event)
        self.hide()

    def _render(self) -> None:
        # Show the call, the QRZ part and the LoTW line, and fit the popup
        # to them, keeping it inside the parent.
        self._label.setText(
            f"<b style='font-size:13pt'>{html.escape(self._call)}</b>"
            f"{self._qrz_html}{self._lotw_html}"
        )
        self.adjustSize()
        area = self._area_widget.rect()
        self.move(
            max(2, min(self.x(), area.width() - self.width() - 2)),
            max(2, min(self.y(), area.height() - self.height() - 2)),
        )

    @staticmethod
    def _lotw_text(call: str, cutoff_days: int) -> str:
        # LoTW line: last upload date, highlighted when older than the cutoff.
        if lotw_users.lotw_user_count() == 0:
            return f"<p style='color:{_DIM_COLOR}'>LoTW: user list not loaded</p>"
        uploaded = lotw_users.last_upload(call)
        if uploaded is None:
            return f"<p style='color:{_DIM_COLOR}'>LoTW: not a user</p>"
        age_days: int = (datetime.now(UTC).date() - uploaded).days
        text = f"LoTW: last upload {uploaded.isoformat()}"
        if 0 < cutoff_days < age_days:
            return (
                f"<p style='color:{_WARN_COLOR}'>{text} "
                f"(over {cutoff_days} days ago)</p>"
            )
        return f"<p style='color:{_OK_COLOR}'>{text}</p>"

    @staticmethod
    def _record_text(result: QrzResult, my_grid: str) -> str:
        # QRZ record as a label/value table: name, QTH, grid with distance
        # and bearing, license class and QSL routes; rows without data are
        # left out.
        f = result.fields
        rows: list[str] = []
        if result.record_call != result.call:
            rows.append(_row("Record:", result.record_call))
        name = " ".join(
            part for part in (f.get("fname", ""), f.get("name", "")) if part
        )
        if name:
            rows.append(_row("Name:", name))
        qth = ", ".join(
            part
            for part in (f.get("addr2", ""), f.get("state", ""), f.get("country", ""))
            if part
        )
        if qth:
            rows.append(_row("QTH:", qth))
        grid = f.get("grid", "")
        if grid:
            try:
                distance_km = calculate_distance(my_grid, grid)
                heading = calculate_heading(my_grid, grid)
                grid += f"   {distance_km:,.0f} km  {heading:03.0f}°"
            except (ValueError, AttributeError):
                pass  # my grid or the station's grid is not a valid locator
            rows.append(_row("Grid:", grid))
        if f.get("class"):
            rows.append(_row("Class:", f["class"]))
        if any(f.get(key) for key in ("lotw", "eqsl", "mqsl", "qslmgr")):
            qsl = (
                f"LoTW {_yes_no(f.get('lotw', ''))}  eQSL {_yes_no(f.get('eqsl', ''))}"
                f"  Mail {_yes_no(f.get('mqsl', ''))}"
            )
            if f.get("qslmgr"):
                qsl += f"  Mgr {f['qslmgr']}"
            rows.append(_row("QSL:", qsl))
        text = f"<table style='margin-top:6px'>{''.join(rows)}</table>"
        if not result.subscriber:
            text += f"<p style='color:{_DIM_COLOR}'>Free QRZ account: limited data</p>"
        return text

    def _open_qrz_page(self) -> None:
        # Open the QRZ record's page in the chosen browser, reusing a QRZ tab
        # where possible; in a thread, since it can wait for the browser (and
        # on macOS for the first-use permission prompt).
        if not self._record_call:
            return
        url = QRZ_PAGE_URL.format(call=urllib.parse.quote(self._record_call, safe="/"))
        threading.Thread(
            target=browser_tabs.open_url,
            args=(url, self._browser, "qrz.com"),
            daemon=True,
            name="open-qrz-page",
        ).start()
