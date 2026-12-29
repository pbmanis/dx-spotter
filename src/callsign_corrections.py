"""Post-processing corrections for pyhamtools DXCC entity lookups.

pyhamtools resolves callsign prefixes against the CTY country file but
cannot handle all ambiguous prefix blocks.  This module provides
:func:`correct_entity` to fix known misidentifications after
``Callinfo.get_all()`` has been called.

Corrections applied
-------------------
KG4
    Two-letter suffixes (e.g. ``KG4AB``) are Guantanamo Bay (ADIF 105) —
    already correct in pyhamtools.  Three-or-more-letter suffixes
    (e.g. ``KG4ZZZ``) are US stations; pyhamtools returns Guantanamo, but
    the correct entity is United States (ADIF 291).

JD1
    The JD1 prefix covers two entities.  Suffixes beginning with ``M``
    (e.g. ``JD1MBA``) indicate Minami Torishima (ADIF 168); all other
    suffixes indicate Ogasawara (ADIF 177).

3Y
    District digit ``0`` → Bouvet Island (ADIF 24);
    district digit ``9`` → Peter I Island (ADIF 199).

W1AW portable in a state
    ARRL operates W1AW from each state with the state added to the call
    (``W1AW/4GA``, ``W1AW/7WA``, also written ``W1AW/4 GA``), which
    pyhamtools reads as a foreign prefix (4G Philippines, 7W Algeria).
    :func:`w1aw_station` names such a station ``'W1AW/4 GA'`` (one table row
    per state), and :func:`split_state` splits that name into the callsign
    used for lookups (``'W1AW/4'``, United States) and the state.
"""

from __future__ import annotations

import re

import fcc_db

# -- compiled patterns -------------------------------------------------------

_KG4 = re.compile(r"^KG4([A-Z]{2,})$", re.IGNORECASE)
_JD1 = re.compile(r"^JD1([A-Z])", re.IGNORECASE)
_3Y = re.compile(r"^3Y(\d)", re.IGNORECASE)
# W1AW/<district><state>, the state optionally after a space, "/" or "-"
_W1AW_STATE = re.compile(r"^(W1AW/\d)[ /-]?([A-Z]{2})$")
_W1AW_DISTRICT = re.compile(r"^W1AW/\d$")
# Abbreviations in the FCC state table that are not states
_NOT_STATES: frozenset[str] = frozenset({"DC", "GU", "MP", "PR", "VI"})


def _is_state(letters: str) -> bool:
    # Whether two letters are the postal abbreviation of one of the 50 states.
    return letters not in _NOT_STATES and fcc_db.us_state_center(letters) is not None


def w1aw_station(call: str, following: str = "") -> str:
    """Return the station name of a W1AW call that carries a US state.

    ``'W1AW/4GA'``, ``'W1AW/4-GA'`` and ``'W1AW/4/GA'`` become
    ``'W1AW/4 GA'``; so does ``'W1AW/4'`` when *following* starts with the
    state (``'W1AW/4 GA'`` split into a call and the rest of a message).
    Every other call, including a W1AW call whose letters are not a state,
    is returned unchanged.

    Parameters
    ----------
    call : str
        Callsign as received.
    following : str, optional
        The text after the call (a cluster spot comment, or the rest of a
        WSJT-X message); its first word is taken as the state only when it
        is two upper-case letters naming a state.

    Returns
    -------
    str
        ``'W1AW/<district> <state>'``, or *call* unchanged.
    """
    upper: str = call.strip().upper()
    words: list[str] = following.split()
    if words and _W1AW_DISTRICT.match(upper):
        upper = f"{upper} {words[0]}"
    m = _W1AW_STATE.match(upper)
    if m is None or not _is_state(m.group(2)):
        return call
    return f"{m.group(1)} {m.group(2)}"


def split_state(call: str) -> tuple[str, str]:
    """Split a W1AW station name into its callsign and US state.

    Parameters
    ----------
    call : str
        Callsign or station name from :func:`w1aw_station`
        (e.g. ``'W1AW/4 GA'``).

    Returns
    -------
    tuple[str, str]
        ``('W1AW/4', 'GA')`` for a W1AW station in a state; ``(call, '')``
        for every other call.
    """
    m = _W1AW_STATE.match(call)
    if m is None or not _is_state(m.group(2)):
        return call, ""
    return m.group(1), m.group(2)


def home_call(call: str) -> str:
    """Return the bare home callsign, without portable prefixes or suffixes.

    Strips /P, /MM, /QRP and similar suffixes, and country prefixes such as
    ``DL/``: the home call is the first ``/``-separated part containing a
    digit (the first part if none does).

    Parameters
    ----------
    call : str
        Callsign as spotted (e.g. ``'DL/W1AW/P'``).

    Returns
    -------
    str
        The home callsign in upper case (e.g. ``'W1AW'``).
    """
    # Remove leading country prefix (DL/W1AW → W1AW)
    if "/" in call:
        parts = call.split("/")
        # Determine which part is the home call: the one containing a digit
        for part in parts:
            if any(c.isdigit() for c in part):
                call = part
                break
        else:
            call = parts[0]
    return call.upper()


def correct_entity(call: str, info: dict) -> dict:
    """Post-process a pyhamtools ``get_all()`` result to fix known mis-IDs.

    Parameters
    ----------
    call : str
        The original callsign passed to ``Callinfo.get_all()``.
    info : dict
        The dict returned by ``Callinfo.get_all(call)``.

    Returns
    -------
    dict
        A shallow copy of *info* with ``'adif'`` and ``'country'`` corrected
        where necessary.  The original dict is not mutated.
    """
    home = home_call(call)

    # KG4: 3+ letter suffix → US, not Guantanamo Bay
    m = _KG4.match(home)
    if m and len(m.group(1)) >= 3:
        return {**info, "adif": 291, "country": "United States"}

    # JD1 split: M-suffix → Minami Torishima, others → Ogasawara
    m = _JD1.match(home)
    if m:
        if m.group(1).upper() == "M":
            return {**info, "adif": 168, "country": "Minami Torishima"}
        return {**info, "adif": 177, "country": "Ogasawara"}

    # 3Y split: 0-district → Bouvet Island, 9-district → Peter I Island
    m = _3Y.match(home)
    if m:
        if m.group(1) == "0":
            return {**info, "adif": 24, "country": "Bouvet Island"}
        if m.group(1) == "9":
            return {**info, "adif": 199, "country": "Peter I Island"}

    return info
