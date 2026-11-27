"""
마감 직후 Close 만 비어 있는 날도 개장일이다 (2026-11-25 실측).

야후는 한국 장 마감 뒤 몇 시간 동안 당일 봉의 Open·High·Low·Volume 은 채우고
Close 만 NaN 으로 둔다. Close 만으로 개장일을 세면 그 사이 캘린더 캐시가 다시
만들어질 때 그날이 휴장일로 빠져 last_completed_kr_session 이 하루 물러나고,
그날 종가가 DB 쓰기 가드에서 '비거래일' 로 거부된다.
"""
from datetime import date
from unittest import mock

import numpy as np
import pandas as pd
import pytest

from backend.services import market_calendar as mc

D1, D2, D3 = date(2026, 11, 20), date(2026, 11, 23), date(2026, 11, 24)


class _T:
    def __init__(self, tkr):
        self.tkr = tkr

    def history(self, *a, **kw):
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d in (D1, D2, D3)])
        return pd.DataFrame({
            "Open":   [4900.0, 4800.0, 4750.0],
            "Close":  [4869.9, 4708.5, np.nan],      # 마감 직후 — 당일 Close 만 비었다
            "Volume": [1.0e6, 1.1e6, 9.0e5],
        }, index=idx)


class _Empty(_T):
    def history(self, *a, **kw):
        idx = pd.DatetimeIndex([pd.Timestamp(D3)])
        return pd.DataFrame({"Open": [np.nan], "Close": [np.nan], "Volume": [0.0]}, index=idx)


@pytest.fixture(autouse=True)
def fresh():
    mc.reset_krx_calendar_memo()
    with mock.patch("backend.db.market_cache.get_common", lambda key: None), \
         mock.patch("backend.db.market_cache.save_common", lambda *a, **kw: None):
        yield
    mc.reset_krx_calendar_memo()


def test_a_day_with_trades_but_no_close_yet_is_a_trading_day():
    with mock.patch("yfinance.Ticker", _T):
        days = mc._krx_trading_days_fetch()
    assert D3 in days, "the just-closed session dropped out of the KRX calendar"
    assert {D1, D2} <= days


def test_an_all_empty_row_is_not_evidence():
    with mock.patch("yfinance.Ticker", _Empty):
        days = mc._krx_trading_days_fetch()
    assert D3 not in days


class _NoRow(_T):
    def history(self, *a, **kw):
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d in (D1, D2)])     # 11-24 행 자체가 없다
        return pd.DataFrame({"Open": [1.0, 1.0], "Close": [1.0, 1.0], "Volume": [1.0, 1.0]}, index=idx)


def test_a_session_missing_from_daily_rows_is_added_from_chart_metadata(monkeypatch):
    """야후가 막 끝난 세션의 행을 아예 빼고 줄 때 — 지수 차트 메타가 그날을 알려 준다."""
    import backend.services.live_quotes as lq
    monkeypatch.setattr(lq, "fetch_session_close", lambda t: {"day": D3, "close": 5006.03})
    monkeypatch.setattr(mc, "now_kst", lambda: pd.Timestamp("2026-11-25 02:28", tz="Asia/Seoul").to_pydatetime())
    with mock.patch("yfinance.Ticker", _NoRow):
        days = mc._krx_trading_days_fetch()
    assert D3 in days


def test_metadata_failure_falls_back_to_daily_rows(monkeypatch):
    import backend.services.live_quotes as lq

    def boom(t):
        raise RuntimeError("meta down")
    monkeypatch.setattr(lq, "fetch_session_close", boom)
    with mock.patch("yfinance.Ticker", _NoRow):
        days = mc._krx_trading_days_fetch()
    assert days == {D1, D2}
