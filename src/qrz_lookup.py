"""QRZ.com XML callsign lookups, and keychain storage of the QRZ password.

The QRZ XML service needs a QRZ.com login.  A free account is enough for a
few basic fields (name, city, state, country); an XML Logbook Data
subscription returns the full record (address, grid, license class, QSL
preferences, ...).  The account type is reported at login, so
:class:`QrzClient` detects it; no setting is needed.

The password is kept in the system keychain (macOS Keychain) through the
``keyring`` package, never in ``config.toml``; see
:func:`load_qrz_password` and :func:`save_qrz_password`.

Lookups are network calls: run :meth:`QrzClient.lookup` in a background
thread and pass the result to the Qt main thread with a signal.
"""

from __future__ import annotations

import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace

import keyring
import keyring.errors

from callsign_corrections import home_call, split_state
from version import __version__

QRZ_XML_URL: str = "https://xmldata.qrz.com/xml/current/"
QRZ_PAGE_URL: str = "https://www.qrz.com/db/{call}"
KEYCHAIN_SERVICE: str = "DXSpotter QRZ"

_TIMEOUT_S: float = 10.0
# SubExp value QRZ reports for a free (non-subscriber) account
_NON_SUBSCRIBER: str = "non-subscriber"

# Passwords read from or saved to the keychain this session, by username.
# Each keychain read can raise a macOS access prompt (again after every
# rebuild of the app bundle, whose code signature changes), so it is read
# at most once per session.
_password_cache: dict[str, str] = {}


class QrzError(Exception):
    """A QRZ login or lookup error reported by the server (e.g. a bad password)."""


@dataclass
class QrzResult:
    """Result of one QRZ callsign lookup.

    Attributes
    ----------
    call : str
        Callsign that was looked up (as spotted).
    found : bool
        Whether QRZ has a record for the call (or for its home call).
    fields : dict[str, str]
        The record's fields by lower-case QRZ tag name (``'fname'``,
        ``'name'``, ``'addr2'``, ``'state'``, ``'country'``, ``'grid'``,
        ``'class'``, ``'lotw'``, ``'eqsl'``, ``'mqsl'``, ``'qslmgr'``, ...);
        empty if not found.  A free account gets only a few of them.
    subscriber : bool
        Whether the QRZ account has an XML data subscription (full record).
    error : str
        Login or network error; empty when the lookup ran (found or not).
    """

    call: str
    found: bool
    fields: dict[str, str] = field(default_factory=dict)
    subscriber: bool = False
    error: str = ""

    @property
    def record_call(self) -> str:
        """Callsign of the QRZ record (the home call when the spotted call had none)."""
        return self.fields.get("call", self.call)


class QrzClient:
    """QRZ.com XML lookup client with session-key handling and a per-call cache.

    Logs in on the first lookup and again when the session key expires.
    Found and not-found results are cached for the life of the client;
    errors are not, so a lookup is retried after a network failure.  Calls
    are serialized by a lock, so the client may be shared by threads.

    Parameters
    ----------
    username : str
        QRZ.com username (usually a callsign).
    password : str
        QRZ.com password.
    """

    def __init__(self, username: str, password: str) -> None:
        self._username: str = username
        self._password: str = password
        self._agent: str = f"DXSpotter-{__version__}"
        self._key: str | None = None
        self._subscription: str = ""  # SubExp: expiry date or "non-subscriber"
        self._cache: dict[str, QrzResult] = {}
        self._lock: threading.Lock = threading.Lock()

    @property
    def subscriber(self) -> bool:
        """Whether the account has an XML data subscription (known after login)."""
        return bool(self._subscription) and self._subscription != _NON_SUBSCRIBER

    def login(self) -> str:
        """Log in to QRZ and return a description of the account.

        Returns
        -------
        str
            ``'Subscriber (expires <date>)'`` or ``'Free account (limited
            data)'``.

        Raises
        ------
        QrzError
            When QRZ rejects the login (e.g. wrong username or password).
        OSError
            When the server cannot be reached.
        """
        with self._lock:
            self._login()
        if self.subscriber:
            return f"Subscriber (expires {self._subscription})"
        return "Free account (limited data)"

    def lookup(self, call: str) -> QrzResult:
        """Look up a callsign on QRZ.

        If the call has no record and contains a ``/``, its home call is
        looked up instead (``'DL/W1AW/P'`` → ``'W1AW'``).  A W1AW station in
        a state is looked up without the state (``'W1AW/4 GA'`` →
        ``'W1AW/4'``).

        Parameters
        ----------
        call : str
            Callsign as spotted.

        Returns
        -------
        QrzResult
            The lookup result; ``error`` is set (and ``found`` is ``False``)
            on a login or network failure.
        """
        call = split_state(call.strip().upper())[0]
        with self._lock:
            cached = self._cache.get(call)
            if cached is not None:
                return cached
            try:
                result = self._lookup_one(call)
                home = home_call(call)
                if not result.found and home != call:
                    result = replace(self._lookup_one(home), call=call)
            except (QrzError, OSError, ET.ParseError) as exc:
                return QrzResult(call=call, found=False, error=str(exc))
            self._cache[call] = result
            return result

    def _login(self) -> None:
        # Get a session key; raises QrzError if QRZ rejects the login.
        _, session = self._query(
            {
                "username": self._username,
                "password": self._password,
                "agent": self._agent,
            }
        )
        if "key" not in session:
            self._key = None
            raise QrzError(session.get("error", "QRZ login failed"))
        self._key = session["key"]
        self._subscription = session.get("subexp", "")

    def _lookup_one(self, call: str) -> QrzResult:
        # One lookup; logs in again (once) when the session key has expired,
        # which QRZ signals by a session without a key.
        if self._key is None:
            self._login()
        record, session = self._query({"s": self._key or "", "callsign": call})
        if "key" not in session:
            self._login()
            record, session = self._query({"s": self._key or "", "callsign": call})
        if "subexp" in session:
            self._subscription = session["subexp"]
        if record is not None:
            return QrzResult(
                call=call, found=True, fields=record, subscriber=self.subscriber
            )
        error = session.get("error", "")
        if error and not error.lower().startswith("not found"):
            raise QrzError(error)
        return QrzResult(call=call, found=False, subscriber=self.subscriber)

    def _query(
        self, params: dict[str, str]
    ) -> tuple[dict[str, str] | None, dict[str, str]]:
        # GET the XML service; return the <Callsign> fields (None if absent)
        # and the <Session> fields, by lower-case tag name without namespace.
        url = f"{QRZ_XML_URL}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=_TIMEOUT_S) as resp:
            root = ET.fromstring(resp.read())
        record: dict[str, str] | None = None
        session: dict[str, str] = {}
        for element in root:
            tag = _local_name(element.tag)
            values = {
                _local_name(child.tag): (child.text or "").strip() for child in element
            }
            if tag == "callsign":
                record = values
            elif tag == "session":
                session = values
        return record, session


def _local_name(tag: str) -> str:
    # "{http://xmldata.qrz.com}Callsign" -> "callsign"
    return tag.rsplit("}", 1)[-1].lower()


def load_qrz_password(username: str) -> str:
    """Return the QRZ password stored in the keychain for a username.

    Parameters
    ----------
    username : str
        QRZ.com username.

    Returns
    -------
    str
        The stored password, or ``''`` if none is stored, *username* is
        empty, or the keychain cannot be read.  The keychain is read once
        per session; later calls return the remembered value.
    """
    if not username:
        return ""
    cached: str | None = _password_cache.get(username)
    if cached is not None:
        return cached
    try:
        password: str = keyring.get_password(KEYCHAIN_SERVICE, username) or ""
    except keyring.errors.KeyringError as exc:
        print(f"Could not read the QRZ password from the keychain: {exc}")
        return ""  # not remembered: read again next time
    _password_cache[username] = password
    return password


def save_qrz_password(username: str, password: str) -> None:
    """Store (or, if *password* is empty, remove) the QRZ password in the keychain.

    Parameters
    ----------
    username : str
        QRZ.com username; nothing is stored when it is empty.
    password : str
        Password to store; ``''`` removes the stored password.
    """
    if not username:
        return
    try:
        if password:
            keyring.set_password(KEYCHAIN_SERVICE, username, password)
        else:
            keyring.delete_password(KEYCHAIN_SERVICE, username)
    except keyring.errors.PasswordDeleteError:
        pass  # no password was stored
    except keyring.errors.KeyringError as exc:
        print(f"Could not save the QRZ password to the keychain: {exc}")
        return
    _password_cache[username] = password
