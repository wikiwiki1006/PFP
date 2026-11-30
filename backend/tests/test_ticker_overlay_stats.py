"""
종목 상세 — 최근 봉을 덧씌우면 위험 지표·퀀트·패닉도 그 종가로 다시 잰다.

2026-11-25 01:30 KST: 모달의 마지막 봉은 11-24 (메타 종가로 만든 봉)인데 RSI(14)·변동성·
VaR·퀀트·패닉·배당수익률은 캐시된 본문(11-23 기준) 그대로였다. 덧씌우기가 현재가와
등락만 바꿨다.

여기서 재는 것
  · 덧씌운 뒤 RSI·변동성·VaR·평균 거래량 = 새로 계산하는 본문과 같은 함수(_risk_stats)의 값
  · 본문에 퀀트 입력이 있으면 퀀트·패닉·국면도 다시 — 없으면(옛 본문) 그대로 두고 며칠
    기준인지 `bars_refresh.quant_as_of` 로 적는다
  · 메타 봉은 같은 날 일봉 행(Close 만 빈 행)의 시가를 쓴다 — 5분봉을 따로 받지 않는다
  · 한국 확정 세션의 메타 종가는 시세 정산과 나눠 쓴다
  · 새로 계산한 본문이 마지막 세션보다 뒤처지면 덧씌운다
네트워크·DB 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backend.routers import ticker as tr
from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal

SYM = "005930.KS"


def _body(n=80, with_inputs=True):
    idx = pd.bdate_range(end="2026-11-23", periods=n)
    rng = np.random.default_rng(3)
    close = np.round(170_000 + np.cumsum(rng.normal(0, 1_500, n)), -2)
    rows = [{"date": d.strftime("%Y-%m-%d"), "open": c, "high": c + 500, "low": c - 500,
             "close": float(c), "adj_close": float(c), "volume": 1_000_000}
            for d, c in zip(idx, close)]
    adj = pd.Series([r["adj_close"] for r in rows], index=pd.to_datetime([r["date"] for r in rows]))
    stats = tr._risk_stats(adj, pd.DataFrame({"Volume": [1_000_000.0] * n}, index=adj.index))
    body = {"ticker": SYM, "period": "1y", "body_version": tr._BODY_VERSION, "ohlcv": rows,
            "info": {"name": "삼성전자", "div_yield": 1.0},
            "performance": {"1w": 0.0},
            "risk": {"beta": 1.1, "volatility": stats["volatility"], "rsi14": stats["rsi14"],
                     "avg_volume": stats["avg_volume"], "current_price": float(close[-1]),
                     "change_pct": 0.0},
            "var": {"var95": stats["var95"], "return_dist": stats["return_dist"]},
            "quant": {"score": 12, "panic_score": 34, "regime": "횡보"}}
    if with_inputs:
        body["quant_inputs"] = {"returnOnEquity": 0.1, "profitMargins": 0.12,
                                "pegRatio": None, "forwardPE": 11.0}
    return body


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(tr, "_long_closes", lambda sym: None)
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: None)    # 52주 미조정 일봉 — 바깥으로 나가지 않게
    monkeypatch.setattr(tr, "_kr_dividend_yield", lambda sym, price: round(3_000 / price * 100, 4))
    monkeypatch.setattr(tr, "_session_open_now", lambda sym: False)
    monkeypatch.setattr(tr, "_exchange_today", lambda sym: "2026-11-25")
    # 기준일 표지(뒤처짐)는 여기서 재지 않는다 — KRX 캘린더(네트워크)에 닿지 않게.
    # 뒤처짐은 test_ticker_detail_behind_session.py 가 잰다.
    from backend.services import market_data as md
    monkeypatch.setattr(md, "last_session_for", lambda t: None)


def _jump_bar(body, close):
    return [{"date": "2026-11-24", "open": close, "high": close, "low": close,
             "close": close, "volume": 18_443_412}]


def test_overlay_recomputes_rsi_volatility_var_on_the_new_close(env, monkeypatch):
    body = _body()
    new_close = body["ohlcv"][-1]["close"] * 1.067
    monkeypatch.setattr(tr, "_recent_bars", lambda sym: _jump_bar(body, new_close))
    out = tr._overlay_recent_bars(body, SYM)

    adj = pd.Series([r["adj_close"] for r in out["ohlcv"]],
                    index=pd.to_datetime([r["date"] for r in out["ohlcv"]]))
    vol = pd.DataFrame({"Volume": [float(r["volume"]) for r in out["ohlcv"]]}, index=adj.index)
    want = tr._risk_stats(adj, vol)
    assert out["ohlcv"][-1]["date"] == "2026-11-24"
    assert out["risk"]["rsi14"] == want["rsi14"] != body["risk"]["rsi14"]
    assert out["risk"]["volatility"] == want["volatility"]
    assert out["var"]["var95"] == want["var95"]
    assert out["var"]["return_dist"] == want["return_dist"]
    assert out["risk"]["avg_volume"] == want["avg_volume"]
    assert out["risk"]["beta"] == 1.1                          # 펀더멘털 값은 그대로
    assert out["bars_refresh"]["stats_as_of"] == "2026-11-24"
    # 캐시가 들고 있는 원본은 그대로 (다음 요청이 원본을 읽는다)
    assert body["ohlcv"][-1]["date"] == "2026-11-23"


def test_overlay_recomputes_quant_and_panic_when_inputs_are_cached(env, monkeypatch):
    body = _body()
    monkeypatch.setattr(tr, "_recent_bars", lambda sym: _jump_bar(body, body["ohlcv"][-1]["close"] * 1.067))
    out = tr._overlay_recent_bars(body, SYM)
    adj = pd.Series([r["adj_close"] for r in out["ohlcv"]],
                    index=pd.to_datetime([r["date"] for r in out["ohlcv"]]))
    vol = pd.DataFrame({"Volume": [float(r["volume"]) for r in out["ohlcv"]]}, index=adj.index)
    want = tr._build_quant_block(SYM, None, adj, vol, body["quant_inputs"])
    for k in ("score", "panic_score", "regime", "panic_raw"):
        assert out["quant"][k] == want[k], k
    assert out["quant"]["panic_raw"]["rsi14"] == out["risk"]["rsi14"]
    assert out["bars_refresh"]["quant_as_of"] == "2026-11-24"
    # 한국 배당수익률은 새 현재가로
    assert out["info"]["div_yield"] == round(3_000 / out["risk"]["current_price"] * 100, 4)


def test_old_bodies_keep_cached_quant_and_say_which_day_it_is(env, monkeypatch):
    body = _body(with_inputs=False)
    monkeypatch.setattr(tr, "_recent_bars", lambda sym: _jump_bar(body, body["ohlcv"][-1]["close"] * 1.05))
    out = tr._overlay_recent_bars(body, SYM)
    assert out["quant"] == body["quant"]
    assert out["bars_refresh"]["quant_as_of"] == "2026-11-23"
    assert out["bars_refresh"]["stats_as_of"] == "2026-11-24"


# ── 메타 봉 ───────────────────────────────────────────────────────────────────

class _NoIntraday:
    def history(self, **kw):
        raise AssertionError("일봉 행에 시가가 있는데 5분봉을 받았다")


def _meta():
    ts = int(datetime(2026, 11, 24, 6, 30, 9, tzinfo=timezone.utc).timestamp())   # 15:30:09 KST
    return {"regularMarketPrice": 189_400.0, "regularMarketTime": ts,
            "regularMarketDayHigh": 193_700.0, "regularMarketDayLow": 187_500.0,
            "regularMarketVolume": 17_079_045, "exchangeTimezoneName": "Asia/Seoul"}


def test_meta_bar_uses_the_partial_daily_row_and_shares_the_close(monkeypatch):
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 11, 25, 1, 30, tzinfo=mcal.KST))
    partial = {"open": 193_200.0, "high": 193_700.0, "low": 187_500.0, "volume": 18_443_412.0}
    b = tr._bar_from_meta(SYM, _NoIntraday(), _meta(), partial=partial)
    assert b == {"date": "2026-11-24", "open": 193_200.0, "high": 193_700.0, "low": 187_500.0,
                 "close": 189_400.0, "volume": 18_443_412}
    assert lq._kr_meta_close[(SYM, date(2026, 11, 24))]["close"] == 189_400.0


def test_partial_rows_reads_close_less_daily_rows():
    df = pd.DataFrame({"Open": [1.0, 193_200.0], "High": [1.0, 193_700.0], "Low": [1.0, 187_500.0],
                       "Close": [1.0, float("nan")], "Volume": [1.0, 18_443_412.0]},
                      index=pd.to_datetime(["2026-11-23", "2026-11-24"]).tz_localize("Asia/Seoul"))
    assert tr._partial_rows(df) == {"2026-11-24": {"open": 193_200.0, "high": 193_700.0,
                                                   "low": 187_500.0, "volume": 18_443_412.0}}
    assert tr._bars_from_frame(df).keys() == {"2026-11-23"}


def test_behind_price_cutoff(monkeypatch):
    monkeypatch.setattr(mcal, "kr_price_cutoff", lambda now=None: date(2026, 11, 24))
    monkeypatch.setattr(mcal, "us_price_cutoff", lambda now=None: date(2026, 11, 24))
    assert tr._behind_price_cutoff(SYM, "2026-11-23") is True
    assert tr._behind_price_cutoff(SYM, "2026-11-24") is False
    assert tr._behind_price_cutoff("AAPL", "2026-11-21") is True
    assert tr._behind_price_cutoff("BTC-USD", "2020-01-01") is False


def test_fresh_detail_overlays_when_the_last_session_is_missing(env, monkeypatch):
    """새로 계산한 본문도 마지막 세션(Close 가 NaN 이라 지운 행)이 빠졌으면 덧씌운다."""
    from backend.db import ticker_analytics_repo as ta
    from backend.services import market_data as md
    md._cache.clear()
    idx = pd.bdate_range(end="2026-11-24", periods=60, tz="Asia/Seoul")
    close = np.linspace(150_000, 177_500, 60)
    close[-1] = np.nan                                        # 11-24 — 야후가 Close 를 비웠다
    hist = pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close,
                         "Volume": np.full(60, 1e6)}, index=idx)
    hist.iloc[-1, :3] = [193_200.0, 193_700.0, 187_500.0]
    monkeypatch.setattr(tr, "_chart_history", lambda sym, period: (hist, hist, False))
    monkeypatch.setattr(tr, "_fundamentals", lambda sym: ({"longName": "삼성전자", "currency": "KRW"}, True))
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: None)
    monkeypatch.setattr(ta, "save", lambda *a, **k: True)
    monkeypatch.setattr(tr, "_build_optimizer_block", lambda *a, **k: {})
    monkeypatch.setattr(mcal, "kr_price_cutoff", lambda now=None: date(2026, 11, 24))
    monkeypatch.setattr(tr, "_recent_bars", lambda sym: [
        {"date": "2026-11-24", "open": 193_200.0, "high": 193_700.0, "low": 187_500.0,
         "close": 189_400.0, "volume": 18_443_412}])
    try:
        out = tr.get_ticker_detail(SYM, period="1y", _auth=None, market="KR")
    finally:
        md._cache.clear()
    assert out["ohlcv"][-1]["date"] == "2026-11-24" and out["ohlcv"][-1]["close"] == 189_400.0
    assert out["risk"]["current_price"] == 189_400.0
    assert out["bars_refresh"]["stats_as_of"] == "2026-11-24"
    assert out["bars_refresh"]["quant_as_of"] == "2026-11-24"   # 새 본문에는 퀀트 입력이 있다
    assert "quant_inputs" in out
