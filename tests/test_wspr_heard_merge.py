"""Tests for merging "who heard me" reports in DXSpotter._on_wspr_heard.

Reports arrive from two sources on two threads: DX Spotter's own wspr.live
poller and the K2K3 Controller's forwarded "WSPR heard" messages.  Each
report (by wsprnet spot id) must reach the spot table once.  The handler is
called on a stand-in object, so no window or network is needed.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import Mock

from dxspotter import DXSpotter


def _spotter(show: bool = True, call: str | None = "NC3G") -> SimpleNamespace:
    return SimpleNamespace(
        args=SimpleNamespace(call=call, terminal=False),
        _config=SimpleNamespace(wspr_show_heard=show),
        _wspr_heard_ids=set(),
        _wspr_heard_lock=threading.Lock(),
        window=SimpleNamespace(new_spot=Mock()),
        _count_report=Mock(return_value=7),
        get_country_text=Mock(return_value="Australia"),
        get_dxcc=Mock(return_value=150),
    )


def _report(spot_id: int, rx: str = "VK6KLI") -> dict:
    return {
        "id": spot_id,
        "unix_time": 1796424600.0,
        "band": "20m",
        "rx_call": rx,
        "rx_grid": "OF77xw",
        "distance_km": 18649,
        "freq_hz": 14_097_104,
        "dbm": 30,
        "snr": -20,
    }


def test_each_report_is_shown_once_across_sources() -> None:
    spotter = _spotter()
    DXSpotter._on_wspr_heard(spotter, _report(1))  # from the poller
    DXSpotter._on_wspr_heard(spotter, _report(1))  # the same report, forwarded
    DXSpotter._on_wspr_heard(spotter, _report(2, "K9DZT"))
    calls = [c.args[0]["call"] for c in spotter.window.new_spot.emit.call_args_list]
    assert calls == ["VK6KLI", "K9DZT"]


def test_row_shows_the_receiver_as_a_tx_report() -> None:
    spotter = _spotter()
    DXSpotter._on_wspr_heard(spotter, _report(1))
    row = spotter.window.new_spot.emit.call_args.args[0]
    assert (row["direction"], row["source"], row["md"]) == ("TX", "wsprlive", "WSPR")
    assert (row["call"], row["loc"], row["rc"], row["rl"]) == ("VK6KLI", "OF77xw") * 2
    assert (row["range"], row["distance"], row["rp"]) == (0, 18649, "-20")
    assert row["msg"] == "heard NC3G at 30 dBm"


def test_forwarded_reports_work_without_a_callsign() -> None:
    spotter = _spotter(call=None)
    DXSpotter._on_wspr_heard(spotter, _report(1))
    assert spotter.window.new_spot.emit.call_args.args[0]["msg"] == "heard me at 30 dBm"


def test_setting_off_shows_nothing() -> None:
    spotter = _spotter(show=False)
    DXSpotter._on_wspr_heard(spotter, _report(1))
    spotter.window.new_spot.emit.assert_not_called()
    assert spotter._wspr_heard_ids == set()


def test_concurrent_sources_still_show_once() -> None:
    spotter = _spotter()
    threads = [
        threading.Thread(target=DXSpotter._on_wspr_heard, args=(spotter, _report(9)))
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert spotter.window.new_spot.emit.call_count == 1
