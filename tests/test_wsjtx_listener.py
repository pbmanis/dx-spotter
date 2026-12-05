"""Tests for WSPR spots and WSJT-X source latching in src/wsjtx_listener.py.

Packets are built here with ``struct`` from the WSJT-X network message
definitions, so the listener is checked against the protocol rather than
against any particular sender.  Most tests drive :meth:`WsjtxListener._handle`
directly; the latching test runs the listener thread on a local UDP port.
"""

from __future__ import annotations

import socket
import struct
import time

import pytest

from wsjtx_listener import WsjtxListener, _packet_type

_MAGIC = 0xADBCCBDA


def _utf8(text: str) -> bytes:
    data = text.encode("utf-8")
    return struct.pack(">I", len(data)) + data


def _packet(msg_type: int, client_id: str, payload: bytes = b"") -> bytes:
    return struct.pack(">III", _MAGIC, 3, msg_type) + _utf8(client_id) + payload


def _wspr_packet(
    call: str = "W1AW",
    grid: str = "FN31",
    ms: int = (18 * 60 + 2) * 60 * 1000,
    snr: int = -12,
    dt: float = 0.3,
    freq_hz: int = 14_097_100,
    drift: int = -1,
    dbm: int = 23,
    client_id: str = "elecraftlib",
) -> bytes:
    payload = (
        struct.pack(">?Iid", True, ms, snr, dt)
        + struct.pack(">Qi", freq_hz, drift)
        + _utf8(call)
        + _utf8(grid)
        + struct.pack(">i?", dbm, False)
    )
    return _packet(10, client_id, payload)


def _status_packet(client_id: str = "WSJT-X", dial_hz: int = 14_074_000) -> bytes:
    payload = (
        struct.pack(">Q", dial_hz)
        + _utf8("FT8")  # mode
        + _utf8("")  # dx call
        + _utf8("")  # report
        + _utf8("FT8")  # tx mode
        + struct.pack(">???", False, False, False)  # tx enabled, transmitting, decoding
        + struct.pack(">II", 1500, 1500)  # rx df, tx df
        + _utf8("NC3G")
        + _utf8("FM19")
    )
    return _packet(1, client_id, payload)


@pytest.fixture
def listener() -> tuple[WsjtxListener, list[tuple]]:
    """Return a WsjtxListener (never started) and the list its WSPR callback fills."""
    spots: list[tuple] = []
    wl = WsjtxListener(
        port=0,
        my_call="NC3G",
        on_spot=lambda *a: None,
        on_wspr_spot=lambda *a: spots.append(a),
        reshow_secs=300,
    )
    return wl, spots


def test_wspr_spot_fields(listener):
    wl, spots = listener
    wl._handle(_wspr_packet())
    assert len(spots) == 1
    call, grid, snr, band, unix_time, dt, freq_hz, dbm = spots[0]
    assert (call, grid, snr, band, freq_hz, dbm) == (
        "W1AW",
        "FN31",
        -12,
        "20m",
        14_097_100,
        23,
    )
    assert dt == pytest.approx(0.3)
    assert time.gmtime(unix_time)[3:5] == (18, 2)


def test_wspr_band_comes_from_spot_frequency(listener):
    wl, spots = listener
    assert wl.dial_freq == 0  # no WSJT-X Status needed
    wl._handle(_wspr_packet(freq_hz=7_040_100))
    assert spots[0][3] == "40m"


def test_type3_brackets_are_stripped(listener):
    wl, spots = listener
    wl._handle(_wspr_packet(call="<NC3G>", grid="FM19NA", dbm=37))
    assert spots[0][:2] == ("NC3G", "FM19NA")


def test_unresolved_and_out_of_band_spots_are_skipped(listener):
    wl, spots = listener
    wl._handle(_wspr_packet(call=""))
    wl._handle(_wspr_packet(call="<...>"))
    wl._handle(_wspr_packet(freq_hz=9_500_000))
    assert spots == []


def test_reshow_gate_per_call_and_band(listener):
    wl, spots = listener
    wl._handle(_wspr_packet())
    wl._handle(_wspr_packet())  # same call and band within the reshow interval
    wl._handle(_wspr_packet(freq_hz=7_040_100))  # same call, another band
    wl._handle(_wspr_packet(call="VK2XYZ", grid="QF56"))
    assert [(s[0], s[3]) for s in spots] == [
        ("W1AW", "20m"),
        ("W1AW", "40m"),
        ("VK2XYZ", "20m"),
    ]


def test_slot_before_midnight_is_not_in_the_future(listener):
    wl, spots = listener
    wl._handle(_wspr_packet(ms=(23 * 60 + 58) * 60 * 1000))
    assert spots[0][4] <= time.time() + 60


def test_wspr_packet_does_not_set_client_id(listener):
    wl, _spots = listener
    wl._handle(_status_packet(client_id="WSJT-X"))
    wl._handle(_wspr_packet(client_id="elecraftlib"))
    assert wl._wsjt_client_id == "WSJT-X"


def test_packet_type():
    assert _packet_type(_wspr_packet()) == 10
    assert _packet_type(_status_packet()) == 1
    assert _packet_type(b"not a wsjt-x packet") == -1
    assert _packet_type(b"") == -1


def test_first_wspr_packet_does_not_latch_command_destination():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    heartbeats: list[bool] = []
    wl = WsjtxListener(
        port=port,
        my_call="NC3G",
        on_spot=lambda *a: None,
        on_heartbeat=lambda: heartbeats.append(True),
    )
    wl.start()
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        time.sleep(0.3)
        sender.sendto(_wspr_packet(), ("127.0.0.1", port))
        time.sleep(0.3)
        assert wl._wsjt_host is None
        assert heartbeats == []
        sender.sendto(_status_packet(), ("127.0.0.1", port))
        deadline = time.time() + 2.0
        while wl._wsjt_host is None and time.time() < deadline:
            time.sleep(0.05)
        assert wl._wsjt_host == "127.0.0.1"
        assert wl._wsjt_src_port == sender.getsockname()[1]
        assert heartbeats == [True]
    finally:
        sender.close()
        wl.stop()


def _heard_packet(spot_id: int = 13799558746, rx: str = "VK6KLI", freq_hz: int = 14_097_104) -> bytes:
    # The K2K3 Controller's "WSPR heard" message (type 100).
    payload = (
        struct.pack(">QQiQiI", spot_id, 1796424600, -20, freq_hz, 30, 18649)
        + _utf8(rx)
        + _utf8("OF77xw")
    )
    return _packet(100, "elecraftlib", payload)


def test_wspr_heard_report_fields() -> None:
    reports: list[dict] = []
    wl = WsjtxListener(port=0, my_call="NC3G", on_spot=lambda *a: None,
                       on_wspr_heard=reports.append)
    wl._handle(_heard_packet())
    assert reports == [{
        "id": 13799558746, "unix_time": 1796424600.0, "band": "20m",
        "rx_call": "VK6KLI", "rx_grid": "OF77xw", "distance_km": 18649,
        "freq_hz": 14_097_104, "dbm": 30, "snr": -20,
    }]
    assert wl._wsjt_client_id == ""  # not a WSJT-X packet: no client id latched


def test_wspr_heard_out_of_band_and_without_callback() -> None:
    reports: list[dict] = []
    wl = WsjtxListener(port=0, my_call=None, on_spot=lambda *a: None,
                       on_wspr_heard=reports.append)
    wl._handle(_heard_packet(freq_hz=9_500_000))
    assert reports[0]["band"] == ""
    quiet = WsjtxListener(port=0, my_call=None, on_spot=lambda *a: None)
    quiet._handle(_heard_packet())  # ignored without a callback
