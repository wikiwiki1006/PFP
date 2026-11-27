"""
실시간 현재가의 신선도와 재시도 대기는 **티커마다** 따로다 (2026-11-25 검증 N2).

예전에는 재시도 대기가 프로세스 전체에 하나였다. 시세가 없는 종목(NE-A) 하나가 0건을
돌려주자 300초 대기가 걸려 그 뒤 모든 사용자의 모든 종목이 장중에 '종가' 로 나갔다.
성공해도 5초 동안 전체를 막았고, 캐시 시각을 스냅샷이 쓰인 시각으로 적어 55초 된 값은
5초 만에 만료됐다 — NVDA 가 25초 안에 실시간 → 종가 → 실시간으로 오갔다.

시계는 고정한다 (`live_prices._time`).
"""
from __future__ import annotations

import logging
import types

import pytest

from backend.services import live_prices as lp


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(lp, "_time", types.SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "retry_at": {}, "day": None})
    monkeypatch.setattr("backend.services.market_calendar.price_can_move", lambda t: True)
    return now


def _source(monkeypatch, table: dict):
    calls: list[list[str]] = []

    def fake_get_quotes(tickers, **kw):
        calls.append(list(tickers))
        out = {}
        for t in tickers:
            v = table.get(t)
            if isinstance(v, Exception):
                raise v
            if v is not None:
                out[t] = dict(v)
        return out
    monkeypatch.setattr("backend.services.live_quotes.get_quotes", fake_get_quotes)
    return calls


def test_one_dead_ticker_does_not_stop_live_prices_for_others(clock, monkeypatch, caplog):
    table = {"NVDA": {"price": 151.33, "age_sec": 2.0}, "NE-A": None}
    calls = _source(monkeypatch, table)
    with caplog.at_level(logging.WARNING, logger="backend.services.live_prices"):
        assert lp._get_live_prices(["NVDA", "NE-A"]) == {"NVDA": 151.33}
    assert any("NE-A" in r.getMessage() for r in caplog.records)

    # 다른 사용자가 다른 종목을 묻는다 — 죽은 종목의 대기에 묶이지 않는다
    table["AAPL"] = {"price": 231.0, "age_sec": 1.0}
    clock[0] += 5
    assert lp._get_live_prices(["AAPL", "NE-A"]) == {"AAPL": 231.0}
    assert calls[-1] == ["AAPL"], f"대기 중인 NE-A 를 다시 물었거나 AAPL 을 못 물었다: {calls}"

    # 60초가 지나 NVDA 가 만료되면 바로 다시 묻는다 (전역 대기 없음)
    clock[0] += 61
    table["NVDA"] = {"price": 151.78, "age_sec": 0.0}
    assert lp._get_live_prices(["NVDA", "NE-A"]) == {"NVDA": 151.78}
    assert calls[-1] == ["NVDA"]

    # 300초 뒤에는 죽은 종목도 다시 묻는다
    clock[0] += 300
    lp._get_live_prices(["NE-A"])
    assert calls[-1] == ["NE-A"]


def test_consecutive_calls_within_the_cache_window_return_the_same_live_value(clock, monkeypatch):
    calls = _source(monkeypatch, {"NVDA": {"price": 151.33, "age_sec": 55.0}})   # 55초 된 스냅샷
    first = lp._get_live_prices(["NVDA"])
    out = [first]
    for _ in range(5):
        clock[0] += 10                                        # 받은 뒤 50초까지
        out.append(lp._get_live_prices(["NVDA"]))
    assert all(o == {"NVDA": 151.33} for o in out), f"캐시 창 안에서 값이 사라졌다: {out}"
    assert len(calls) == 1


def test_a_successful_fetch_does_not_block_other_tickers(clock, monkeypatch):
    calls = _source(monkeypatch, {"AAPL": {"price": 231.0, "age_sec": 1.0},
                                  "MSFT": {"price": 400.0, "age_sec": 1.0}})
    assert lp._get_live_prices(["AAPL"]) == {"AAPL": 231.0}
    clock[0] += 1                                             # 예전에는 5초 동안 전부 막혔다
    assert lp._get_live_prices(["AAPL", "MSFT"]) == {"AAPL": 231.0, "MSFT": 400.0}
    assert calls == [["AAPL"], ["MSFT"]]


def test_a_failed_batch_backs_off_only_that_batch_and_briefly(clock, monkeypatch):
    table = {"AAPL": RuntimeError("db blip")}
    calls = _source(monkeypatch, table)
    assert lp._get_live_prices(["AAPL"]) == {}
    table["MSFT"] = {"price": 400.0, "age_sec": 1.0}
    assert lp._get_live_prices(["MSFT"]) == {"MSFT": 400.0}   # 다른 종목은 막히지 않는다
    assert lp._get_live_prices(["AAPL"]) == {}                # AAPL 은 잠깐 쉰다
    assert calls == [["AAPL"], ["MSFT"]]
    clock[0] += lp._LIVE_RETRY_ERR + 1
    table["AAPL"] = {"price": 231.0, "age_sec": 1.0}
    assert lp._get_live_prices(["AAPL"]) == {"AAPL": 231.0}


def test_a_stale_snapshot_is_not_served_as_live(clock, monkeypatch):
    _source(monkeypatch, {"AAPL": {"price": 231.0, "age_sec": 600.0}})
    assert lp._get_live_prices(["AAPL"]) == {}
