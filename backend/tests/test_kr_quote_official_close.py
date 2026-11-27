"""
한국 시세는 공식 종가(동시호가 포함)여야 한다 (ISSUES Q-1).

Yahoo 의 한국 1분봉은 14:59 KST 에서 끝난다. 1분봉만으로 가격·전일종가를 만들어
운영 상단 띠에 코스피가 4,853.85 −4.55% 로 나갔다 (공식 4,869.96 −5.21%).
"""
from __future__ import annotations

import sys
import types
from datetime import date, datetime

import pandas as pd
import pytest

from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal

FRI = date(2026, 11, 20)


def _daily_frame():
    idx = pd.to_datetime(["2026-11-18", "2026-11-19", "2026-11-20"])
    cols = pd.MultiIndex.from_product([["Close", "High", "Low", "Volume"], ["^KS11"]])
    data = [
        [5100.0, 5150.0, 5050.0, 1.0],
        [5137.89, 5160.0, 5100.0, 2.0],
        [4869.96, 4971.31, 4831.69, 173383.0],
    ]
    return pd.DataFrame(data, index=idx, columns=cols)


@pytest.fixture
def yf_calls(monkeypatch):
    calls = []

    def download(tickers, **kw):
        calls.append(list(tickers))
        return _daily_frame()
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=download))
    monkeypatch.setattr(lq, "_kr_daily", {})
    return calls


def _at(monkeypatch, y, m, d, hh, mm):
    fixed = datetime(y, m, d, hh, mm, tzinfo=mcal.KST)
    monkeypatch.setattr(mcal, "now_kst", lambda: fixed)


def _minute_quote():
    # 1분봉에서 만든 값: 14:59 의 4,853.85, 전날 14:59 의 5,084.99
    return ({"^KS11": {"price": 4853.85, "prev_close": 5084.99,
                       "day_high": 4971.0, "day_low": 4831.0}},
            {"^KS11": FRI})


def test_after_the_close_the_official_close_and_prev_close_are_used(yf_calls, monkeypatch):
    _at(monkeypatch, 2026, 11, 21, 9, 0)          # 토요일 아침
    out, days = _minute_quote()
    lq._settle_kr_with_daily(out, days)
    q = out["^KS11"]
    assert q["price"] == 4869.96, "the 14:59 minute bar was served as the close"
    assert q["prev_close"] == 5137.89
    assert round(q["change_1d_pct"], 2) == -5.21
    assert q["volume"] == 173383.0


def test_during_the_session_the_live_price_stays_but_prev_close_is_official(yf_calls, monkeypatch):
    _at(monkeypatch, 2026, 11, 20, 11, 0)         # 금요일 장중
    out, days = _minute_quote()
    lq._settle_kr_with_daily(out, days)
    q = out["^KS11"]
    assert q["price"] == 4853.85                  # 장중 값은 그대로
    assert q["prev_close"] == 5137.89             # 전일종가는 일봉
    assert round(q["change_1d_pct"], 2) == round((4853.85 / 5137.89 - 1) * 100, 2)


def test_before_16_00_the_same_day_close_is_not_trusted_yet(yf_calls, monkeypatch):
    """15:30 직후의 일봉은 지연된 동시호가 전 값일 수 있다."""
    _at(monkeypatch, 2026, 11, 20, 15, 40)
    out, days = _minute_quote()
    lq._settle_kr_with_daily(out, days)
    assert out["^KS11"]["price"] == 4853.85


def test_daily_bars_are_cached_not_downloaded_on_every_poll(yf_calls, monkeypatch):
    _at(monkeypatch, 2026, 11, 20, 11, 0)
    for _ in range(5):
        out, days = _minute_quote()
        lq._settle_kr_with_daily(out, days)
    assert len(yf_calls) == 1, "every poll downloaded the daily bars again"


def test_a_missing_official_close_keeps_the_snapshot_refetchable(monkeypatch):
    _at(monkeypatch, 2026, 11, 20, 17, 0)
    monkeypatch.setattr(mcal, "last_completed_kr_session", lambda: FRI)
    monkeypatch.setattr(lq, "_kr_daily", {"^KS11": {"at": 0.0, "rows": {date(2026, 11, 19): (1, 1, 1, 1)}}})
    assert lq.kr_official_close_pending("^KS11") is True
    lq._kr_daily["^KS11"]["rows"][FRI] = (4869.96, None, None, None)
    assert lq.kr_official_close_pending("^KS11") is False


def test_non_kr_quotes_are_left_alone(yf_calls):
    out = {"AAPL": {"price": 1.0, "prev_close": 1.0}}
    lq._settle_kr_with_daily(out, {"AAPL": FRI})
    assert out == {"AAPL": {"price": 1.0, "prev_close": 1.0}}
    assert yf_calls == []
