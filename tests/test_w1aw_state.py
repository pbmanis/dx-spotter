"""Tests for W1AW calls that carry a US state (``W1AW/4GA``, ``W1AW/4 GA``).

The rule is in src/callsign_corrections.py; these tests also cover where it
is used: the WSJT-X message parser, the WAS state and the map position of a
station without a grid.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import fcc_db
from adif_log import ADIFLog
from callsign_corrections import home_call, split_state, w1aw_station
from find_grayline_qsos import worked_location
from wsjtx_listener import WsjtxListener


class TestStationName:
    """The state is split from the call for W1AW only."""

    @pytest.mark.parametrize(
        "call", ["W1AW/4GA", "W1AW/4-GA", "W1AW/4/GA", "W1AW/4 GA", "w1aw/4ga"]
    )
    def test_written_forms(self, call: str) -> None:
        assert w1aw_station(call) == "W1AW/4 GA"

    def test_state_after_a_space(self) -> None:
        # A cluster spot: the call 'W1AW/4' and the comment 'GA ...'
        assert w1aw_station("W1AW/4", "GA tnx QSO") == "W1AW/4 GA"

    @pytest.mark.parametrize("following", ["", "ga", "Hi", "FT8"])
    def test_no_state_after_a_space(self, following: str) -> None:
        assert w1aw_station("W1AW/4", following) == "W1AW/4"

    @pytest.mark.parametrize("call", ["W1AW/4XY", "W1AW/4PR", "W1AW/3DC", "K1ABC/4GA"])
    def test_not_a_state_or_not_w1aw_unchanged(self, call: str) -> None:
        assert w1aw_station(call) == call

    def test_split(self) -> None:
        assert split_state("W1AW/7 WA") == ("W1AW/7", "WA")
        assert split_state("W1AW/7") == ("W1AW/7", "")
        assert split_state("W1AW/4XY") == ("W1AW/4XY", "")

    def test_home_call(self) -> None:
        # LoTW and QRZ lookups fall back to the home call
        assert home_call("W1AW/4 GA") == "W1AW"


@pytest.fixture
def listener() -> WsjtxListener:
    """Return a WsjtxListener that is never started."""
    return WsjtxListener(port=0, my_call="NC3G", on_spot=lambda *a: None)


class TestWsjtxMessages:
    """The WSJT-X parser names the station with its state."""

    def test_cq_compound_call(self, listener: WsjtxListener) -> None:
        assert listener._extract_call_grid("CQ W1AW/4GA") == ("W1AW/4 GA", "", "cq")

    def test_cq_free_text_with_space(self, listener: WsjtxListener) -> None:
        assert listener._extract_call_grid("CQ W1AW/4 GA") == ("W1AW/4 GA", "", "cq")

    def test_reply(self, listener: WsjtxListener) -> None:
        assert listener._extract_call_grid("NC3G W1AW/7WA -05") == (
            "W1AW/7 WA",
            "",
            "me",
        )


def test_was_state_from_station_name(tmp_path: Path) -> None:
    path: Path = tmp_path / "empty.adif"
    path.write_text("ADIF\n<EOH>\n", encoding="utf-8")
    adif = ADIFLog(str(path))
    assert adif.resolve_was_state("W1AW/4 GA", 291) == "GA"
    assert adif.resolve_was_state("W1AW/4", 291) == ""  # portable, no state


class _UnitedStates:
    # Stand-in for pyhamtools Callinfo: every call is in the mainland US.
    def get_all(self, call: str) -> dict:
        assert " " not in call  # looked up without the state
        return {"adif": 291, "latitude": 42.38, "longitude": -71.65}


class TestLocation:
    """A station without a grid is placed at the center of its state."""

    def test_no_grid_state_center(self) -> None:
        located = worked_location("W1AW/4 GA", "", _UnitedStates())
        assert located == (fcc_db.us_state_center("GA"), "state")

    def test_grid_wins(self) -> None:
        located = worked_location("W1AW/4 GA", "EM73", _UnitedStates())
        assert located is not None and located[1] == "grid"
