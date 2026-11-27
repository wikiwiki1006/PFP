"""
실시간가의 신선도는 **한 요청에 한 번** 판정한다 (ISSUES R-3, N2 잔여).

예전 `_get_live_prices` 는 다시 물을 목록(`need`)을 시작 시각으로, 돌려줄 값을 느린
`get_quotes` 가 끝난 뒤의 시각으로 걸렀다. 시작할 때 나이가 [60 − 조회 시간, 60)초인
종목은 다시 묻지도 돌려주지도 않아, 그 응답 한 번만 보유 행이 전 세션 종가·등락
(`price_source:'close'`)으로 나갔다 — 미국 장중 AAPL 353.4 → 349.08 → 353.5, NVDA 등락
−7.07% → +31.48% (48회 중 2회, 부하로 요청이 느릴수록 잦다).

시계는 고정하고(`live_prices._time`), 출처는 시계를 앞으로 미는 느린 대역이다.
"""
from __future__ import annotations

import types

import pytest

from backend.services import live_prices as lp


@pytest.fixture
def clock(monkeypatch):
    now = [2_000_000.0]
    monkeypatch.setattr(lp, "_time", types.SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "retry_at": {}, "day": None})
    monkeypatch.setattr("backend.services.market_calendar.price_can_move", lambda t: True)
    return now


def _slow_source(monkeypatch, clock, table: dict):
    """`delay[0]` 초가 걸리는 출처. 물은 묶음을 `calls` 에 남긴다."""
    calls: list[list[str]] = []
    delay = [0.0]

    def fake_get_quotes(tickers, **kw):
        calls.append(list(tickers))
        clock[0] += delay[0]
        return {t: {"price": table[t], "age_sec": 1.0} for t in tickers if table.get(t)}
    monkeypatch.setattr("backend.services.live_quotes.get_quotes", fake_get_quotes)
    return calls, delay


_FIRST = ["AAPL", "MSFT", "NVDA"]
_ALL = _FIRST + ["GOOGL", "XOM"]
_PX = {"AAPL": 353.4, "MSFT": 480.1, "NVDA": 153.5, "GOOGL": 301.2, "XOM": 158.7}


@pytest.mark.parametrize("fetch_sec", [1.0, 2.5, 5.0, 45.0])
def test_entries_fresh_at_the_start_survive_a_slow_fetch_of_others(clock, monkeypatch, fetch_sec):
    calls, delay = _slow_source(monkeypatch, clock, _PX)
    assert lp._get_live_prices(_FIRST) == {t: _PX[t] for t in _FIRST}

    clock[0] += 58                                   # 나이 58초 — 아직 신선하다
    delay[0] = fetch_sec                             # 다른 종목 조회가 느리다
    out = lp._get_live_prices(_ALL)
    assert calls[-1] == ["GOOGL", "XOM"], f"신선한 종목을 다시 물었다: {calls}"
    assert out == {t: _PX[t] for t in _ALL}, (
        f"조회에 {fetch_sec}초 걸린 사이 신선하던 종목이 빠졌다 (다시 묻지도 않았다): {out}")


def test_an_entry_stale_at_the_start_is_refetched_not_reused(clock, monkeypatch):
    calls, delay = _slow_source(monkeypatch, clock, dict(_PX))
    lp._get_live_prices(["AAPL"])
    clock[0] += 60                                   # 정확히 만료
    lp._get_live_prices(["AAPL", "MSFT"])
    assert calls[-1] == ["AAPL", "MSFT"]


def test_a_stale_entry_that_cannot_be_refetched_is_not_returned(clock, monkeypatch):
    """한 번 판정이 '묵은 값을 실시간으로 내보내기' 가 되면 안 된다 (2026-11-25 사고의 반대편)."""
    table = dict(_PX)
    calls, delay = _slow_source(monkeypatch, clock, table)
    lp._get_live_prices(["AAPL"])
    clock[0] += 61
    table["AAPL"] = None                             # 출처가 이번엔 값을 못 준다
    assert lp._get_live_prices(["AAPL"]) == {}
