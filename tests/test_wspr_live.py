"""Tests for the wspr.live "who heard me" poller in src/wspr_live.py.

Network-free: a local HTTP server stands in for wspr.live and answers each GET
query with rows in the shape wspr.live returns for build_query()'s columns.
"""

from __future__ import annotations

import calendar
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from wspr_live import WsprLivePoller, build_query, parse_reports


def _row(spot_id: int, rx: str = "K9DZT", band: int = 14, minute: int = 50) -> dict:
    return {
        "id": spot_id,
        "time": f"2026-12-04 22:{minute:02d}:00",
        "band": band,
        "rx_sign": rx,
        "rx_loc": "EN52wx",
        "distance": 1312,
        "frequency": 14097104,
        "power": 30,
        "snr": -4,
    }


def _body(rows: list[dict]) -> bytes:
    return json.dumps({"meta": [], "data": rows, "rows": len(rows)}).encode()


class _Stub:
    """Local HTTP server answering GET queries with a settable JSON body."""

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.body = _body([])
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                stub.queries.append(parse_qs(urlparse(self.path).query)["query"][0])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(stub.body)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub():
    server = _Stub()
    yield server
    server.close()


def test_query_filters_by_call_and_time() -> None:
    query = build_query("nc3g")
    assert "FROM wspr.rx WHERE tx_sign = 'NC3G'" in query
    assert "AND time > now() - INTERVAL 60 MINUTE" in query
    assert query.endswith("FORMAT JSON")


@pytest.mark.parametrize(
    "call", ["", "NC3G'; DROP TABLE wspr.rx; --", "N C3G", "NC3G'"]
)
def test_query_rejects_unsafe_callsigns(call: str) -> None:
    with pytest.raises(ValueError):
        build_query(call)


def test_parse_fields_and_bad_rows() -> None:
    bad = _row(2)
    del bad["snr"]
    reports = parse_reports(_body([_row(1), bad, _row(3, band=144)]))
    assert [r["id"] for r in reports] == [1, 3]
    first = reports[0]
    assert first["unix_time"] == calendar.timegm((2026, 12, 4, 22, 50, 0))
    assert (first["band"], first["rx_call"], first["rx_grid"]) == (
        "20m",
        "K9DZT",
        "EN52wx",
    )
    assert (first["distance_km"], first["freq_hz"], first["dbm"], first["snr"]) == (
        1312,
        14097104,
        30,
        -4,
    )
    assert reports[1]["band"] == ""  # unknown band code


def test_new_reports_once_and_oldest_first(stub: _Stub) -> None:
    got: list[dict] = []
    poller = WsprLivePoller("NC3G", got.append, url=stub.url)
    stub.body = _body([_row(2, "AB1KW", minute=52), _row(1, minute=50)])  # newest first
    assert [r["id"] for r in poller.poll_once()] == [1, 2]
    stub.body = _body(
        [_row(3, "KM0R", minute=54), _row(2, "AB1KW", minute=52), _row(1)]
    )
    assert [r["id"] for r in poller.poll_once()] == [3]
    assert poller.poll_once() == []
    assert [r["id"] for r in got] == [1, 2, 3]
    assert poller.last_error == ""
    assert poller.last_poll_time > 0
    assert "tx_sign = 'NC3G'" in stub.queries[0]


def test_network_error_is_recorded() -> None:
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{closed.getsockname()[1]}/"
    closed.close()
    got: list[dict] = []
    poller = WsprLivePoller("NC3G", got.append, url=url)
    assert poller.poll_once() == []
    assert poller.last_error
    assert got == []


def test_thread_polls_and_stops(stub: _Stub) -> None:
    got: list[dict] = []
    stub.body = _body([_row(1)])
    poller = WsprLivePoller("NC3G", got.append, interval_s=0.1, url=stub.url)
    poller.start()
    deadline = time.time() + 5.0
    while len(stub.queries) < 2 and time.time() < deadline:
        time.sleep(0.05)
    poller.stop()
    assert len(stub.queries) >= 2  # repeated on the interval
    assert [r["id"] for r in got] == [1]  # delivered once
