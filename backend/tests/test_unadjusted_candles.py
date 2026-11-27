"""
차트 캔들의 출처는 **배당 미반영** 일봉이다 — `market_data.unadjusted_ohlcv` (ISSUES D-2).

DB(`market_prices`)·`price_source.ohlcv` 는 배당 반영 수정주가라 수익률에는 맞지만 캔들로
그리면 체결된 적 없는 값이 된다 (삼성전자 ₩286,041). 트레이딩 › 매매신호 창(TechLwcChart)은
미국 종목도 우리 캔들로 그린다.

  미국 주식·ETF  FMP `/historical-price-eod/full` (`fmp.eod(adjusted=False)`) — yfinance 를 부르지 않는다
  한국          yfinance `auto_adjust=False`
  국채 금리      price_source 그대로

그리고 `/api/signals/technical-chart` 가 `ohlc_adjusted` 로 그 성격을 말한다.
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from backend.routers import signals as sig
from backend.services import fmp, market_data as md, price_source


def _frame(start, n=30, lower=True):
    idx = pd.bdate_range(start, periods=n)
    cols = ["open", "high", "low", "close", "volume"] if lower else ["Open", "High", "Low", "Close", "Volume"]
    return pd.DataFrame({c: [100.0 + i for i in range(n)] for c in cols}, index=idx)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    md._cache.clear()
    from backend.db import market_cache as mc
    monkeypatch.setattr(mc, "get_common", lambda key: None)
    monkeypatch.setattr(mc, "save_common", lambda *a, **kw: None)
    # 기준일 표지(뒤처짐)는 여기서 재지 않는다 — KRX 캘린더(네트워크)에 닿지 않게.
    monkeypatch.setattr(md, "last_session_for", lambda t: None)
    yield
    md._cache.clear()


def test_us_equity_candles_come_from_fmp_full_not_dividend_adjusted(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test-key")
    seen = []

    def fake_eod(sym, start, end=None, *, adjusted):
        seen.append((sym, adjusted))
        return _frame(start)
    monkeypatch.setattr(fmp, "eod", fake_eod)
    import yfinance
    monkeypatch.setattr(yfinance, "Ticker", lambda *a: (_ for _ in ()).throw(AssertionError("yfinance")))
    df = md.unadjusted_ohlcv("AAPL", date(2026, 1, 1))
    assert seen == [("AAPL", False)]
    assert list(df.columns) == ["Open", "High", "Low", "Close", "Volume"]


def test_korean_candles_are_yfinance_unadjusted(monkeypatch):
    asked = {}

    class _T:
        def history(self, start=None, end=None, auto_adjust=True, **kw):
            asked["auto_adjust"] = auto_adjust
            f = _frame(start, lower=False)
            f.index = f.index.tz_localize("Asia/Seoul")
            f["Adj Close"] = f["Close"] * 0.97
            return f
    import yfinance
    monkeypatch.setattr(yfinance, "Ticker", lambda sym: _T())
    df = md.unadjusted_ohlcv("005930.KS", date(2026, 1, 1))
    assert asked["auto_adjust"] is False
    assert df.index.tz is None
    assert "Adj Close" not in df.columns
    assert df["Close"].iloc[0] == 100.0


def test_technical_chart_says_its_candles_are_traded_prices(monkeypatch):
    today = date.today()
    monkeypatch.setattr(md, "unadjusted_ohlcv",
                        lambda t, start, end=None: _frame(today - timedelta(days=200), n=120, lower=False))
    out = sig.technical_chart(ticker="005930.KS", period="3y", bb_period=20, bb_std=2.0,
                              resistance_lookback=55)
    assert out["ohlc_adjusted"] is False
    assert out["series"][-1]["open"] is not None


def test_technical_chart_without_candles_says_adjusted(monkeypatch):
    today = date.today()
    monkeypatch.setattr(md, "unadjusted_ohlcv",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    closes = _frame(today - timedelta(days=200), n=120, lower=False)["Close"].rename("005930.KS")
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: closes.to_frame())
    out = sig.technical_chart(ticker="005930.KS", period="3y", bb_period=20, bb_std=2.0,
                              resistance_lookback=55)
    assert out["ohlc_adjusted"] is True
    assert out["series"][-1]["open"] is None          # 모르는 시가를 종가로 채우지 않는다
