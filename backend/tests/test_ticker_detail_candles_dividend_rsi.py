"""
종목 상세(`/api/ticker/{t}/detail`)의 세 가지 — ISSUES D-1 · D-2 · Q-11.

D-2  차트 캔들은 **실제 체결가**(배당 미반영)다. 수익률·변동성·VaR·RSI·성과는 배당 반영
     수정주가로 잰다. 한국(yfinance) 경로는 `auto_adjust=False` 한 번으로 둘 다 얻는다.
     예전에는 캔들까지 수정주가라 과거 봉이 호가 단위가 아닌 값(삼성전자 ₩286,041)이었다.
D-1  한국 배당수익률은 최근 12개월 실지급 ÷ 현재가다. 야후 `dividendYield` 는 일회성
     특별배당을 ×4 로 연환산한다 (삼성전자 10.05%).
Q-11 공포 패널의 RSI 는 `risk.rsi14` 와 같은 Wilder RSI(14) 다. 예전 식은 상승일끼리·
     하락일끼리만 평균했다 (AAPL 패널 68 vs RSI(14) 53.4). 하위 항목은 0–100 점수이고
     높을수록 덜 공포 — 그 뜻과 원 지표가 응답에 같이 실린다.

yfinance·DB 캐시는 대역이다. 네트워크·DB 없이 잰다.
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from backend.routers import ticker as tr
from backend.services import market_data as md
from backend.services.market_calendar import now_kst
from backend.services.trading_signals import latest_wilder_rsi, wilder_rsi

SYM = "005930.KS"


def _raw_frame(start: date, end: date, *, ex_date: "date | None", dividend: float) -> pd.DataFrame:
    """yfinance `auto_adjust=False` 모양 — 호가 단위(100원) 체결가 + Adj Close + Dividends."""
    idx = pd.bdate_range(start, end, tz="Asia/Seoul")
    rng = np.random.default_rng(7)
    close = np.round((180_000 + np.cumsum(rng.normal(0, 300, len(idx)))) / 100) * 100
    divs = np.zeros(len(idx))
    adj = close.astype(float).copy()
    if ex_date is not None:
        pos = int(np.searchsorted(idx.tz_localize(None).normalize(), pd.Timestamp(ex_date)))
        if 0 < pos < len(idx):
            divs[pos] = dividend
            factor = 1 - dividend / close[pos - 1]
            adj[:pos] = close[:pos] * factor          # 배당락 앞의 값만 조정된다
    return pd.DataFrame({"Open": close, "High": close + 500, "Low": close - 500, "Close": close,
                         "Adj Close": adj, "Volume": np.full(len(idx), 1_000_000.0),
                         "Dividends": divs, "Stock Splits": np.zeros(len(idx))}, index=idx)


class _FakeTicker:
    """history(auto_adjust=False) = 원 프레임, history(auto_adjust=True) = 조정 프레임."""

    def __init__(self, raw: pd.DataFrame, info: dict):
        self.raw, self.info = raw, info
        self.calls: list[dict] = []

    def history(self, period=None, start=None, auto_adjust=True, interval="1d", **kw):
        self.calls.append({"period": period, "start": start, "auto_adjust": auto_adjust})
        df = self.raw
        if start is not None:
            df = df[df.index.tz_localize(None) >= pd.Timestamp(start)]
        elif period in ("1y",):
            df = df[df.index >= df.index[-1] - pd.DateOffset(years=1)]
        if auto_adjust:
            ratio = df["Adj Close"] / df["Close"]
            out = df.drop(columns=["Adj Close"]).copy()
            for c in ("Open", "High", "Low"):
                out[c] = df[c] * ratio
            out["Close"] = df["Adj Close"]
            return out
        return df.copy()


@pytest.fixture
def env(monkeypatch):
    md._cache.clear()
    from backend.db import market_cache as mc, ticker_analytics_repo as ta
    monkeypatch.setattr(mc, "get_common", lambda key: None)
    monkeypatch.setattr(mc, "save_common", lambda *a, **kw: None)
    monkeypatch.setattr(ta, "get_cached", lambda *a, **kw: None)
    monkeypatch.setattr(ta, "save", lambda *a, **kw: True)
    monkeypatch.setattr(tr, "_session_open_now", lambda sym: False)
    monkeypatch.setattr(tr, "_exchange_today", lambda sym: "2099-01-01")
    # 기준일 표지(뒤처짐)는 여기서 재지 않는다 — KRX 캘린더가 대역 yf.Ticker 로 만들어지지 않게.
    monkeypatch.setattr(md, "last_session_for", lambda t: None)
    # 한국 P/E 는 네이버에서 받는다 (services/kr_valuation) — 바깥으로 나가지 않게.
    monkeypatch.setattr("backend.services.kr_valuation.fetch_kr_valuation", lambda sym, live_price=None: None)

    today = now_kst().date()
    ex = today - timedelta(days=60)
    raw = _raw_frame(today - timedelta(days=5 * 366 + 30), today, ex_date=ex, dividend=4_601.0)
    # 야후가 특별배당을 ×4 로 연환산한 값 (D-1 의 실측 모양)
    fake = _FakeTicker(raw, {"longName": "Samsung Electronics", "currency": "KRW",
                             "marketCap": 1.07e15, "dividendYield": 10.05,
                             "dividendRate": 18_404})
    monkeypatch.setattr(tr.yf, "Ticker", lambda sym: fake)
    yield {"fake": fake, "raw": raw, "ex": ex}
    md._cache.clear()


def _detail():
    return tr.get_ticker_detail(SYM, period="1y", _auth=None, market="KR")


# ── D-2 ──────────────────────────────────────────────────────────────────────

def test_candles_are_traded_prices_and_returns_use_adjusted_closes(env):
    out = _detail()
    raw = env["raw"]
    assert out["ohlc_adjusted"] is False
    rows = out["ohlcv"]
    first = rows[0]
    raw_first = raw[raw.index.strftime("%Y-%m-%d") == first["date"]].iloc[0]
    # 캔들은 체결가 그대로 — 호가 단위(100원)
    assert first["close"] == pytest.approx(float(raw_first["Close"]))
    assert first["close"] % 100 == 0, f"candle {first['close']} is not a traded price"
    # 배당락 앞의 수정 종가는 체결가보다 작다 (계산은 이 값으로)
    assert first["adj_close"] == pytest.approx(float(raw_first["Adj Close"]), rel=1e-6)
    assert first["adj_close"] < first["close"]
    # 1Y 수익률은 수정 종가로 — 배당락의 하락을 손실로 세지 않는다
    adj = raw["Adj Close"]
    assert out["performance"]["1m"] is not None
    # 이평선은 캔들 위에 겹쳐 그리므로 캔들 가격으로
    last = rows[-1]
    expect_ma20 = round(float(pd.Series([r["close"] for r in rows]).tail(20).mean()), 4)
    assert last["ma20"] == pytest.approx(expect_ma20)
    assert out["risk"]["current_price"] == pytest.approx(float(adj.iloc[-1]), abs=0.01)


def test_the_yfinance_path_is_one_unadjusted_request(env):
    _detail()
    chart_calls = [c for c in env["fake"].calls if c["period"] is not None]
    assert chart_calls and all(c["auto_adjust"] is False for c in chart_calls), chart_calls


def test_split_adjusted_matches_yfinance_auto_adjust():
    today = date(2026, 11, 20)
    raw = _raw_frame(today - timedelta(days=400), today, ex_date=today - timedelta(days=100),
                     dividend=1_000.0)
    adj, candles, flag = tr._split_adjusted(raw)
    auto = _FakeTicker(raw, {}).history(period="max", auto_adjust=True)
    assert flag is False
    pd.testing.assert_series_equal(adj["Close"], auto["Close"], check_names=False)
    pd.testing.assert_series_equal(adj["Open"], auto["Open"], check_names=False)
    assert (candles["Close"] == raw["Close"]).all()
    assert "Adj Close" not in candles.columns


def test_overlay_keeps_adjusted_returns_with_traded_candles(env, monkeypatch):
    body = _detail()
    rows = body["ohlcv"]
    last = rows[-1]
    new_close = last["close"] + 1000
    monkeypatch.setattr(tr, "_recent_bars", lambda sym: [
        {**{k: last[k] for k in ("date", "open", "high", "low", "volume")},
         "close": new_close}])
    out = tr._overlay_recent_bars(body, SYM)
    assert out["ohlcv"][-1]["close"] == new_close                  # 캔들은 체결가
    f = last["adj_close"] / last["close"]
    assert out["ohlcv"][-1]["adj_close"] == pytest.approx(new_close * f, rel=1e-6)
    prev_adj = rows[-2]["adj_close"]
    assert out["risk"]["change_pct"] == pytest.approx(
        round((new_close * f / prev_adj - 1) * 100, 2))
    assert out["risk"]["current_price"] == pytest.approx(new_close)


def test_us_equity_candles_say_they_are_adjusted(monkeypatch):
    """미국 주식·ETF 는 TradingView 위젯이 그린다 — 미조정본을 따로 받지 않고 그렇다고 적는다."""
    from backend.services import fmp, price_source
    monkeypatch.setenv("FMP_API_KEY", "test-key")
    monkeypatch.setattr(price_source, "ohlcv", lambda t, s, e=None: pd.DataFrame(
        {"Open": [1.0] * 10, "High": [1.0] * 10, "Low": [1.0] * 10, "Close": [1.0] * 10,
         "Volume": [1.0] * 10}, index=pd.bdate_range("2026-01-01", periods=10)))
    monkeypatch.setattr(fmp, "eod", lambda *a, **k: (_ for _ in ()).throw(AssertionError("extra FMP call")))
    _, _, flag = tr._chart_history("AAPL", "1y")
    assert flag is True
    _, _, flag_idx = tr._chart_history("^GSPC", "1y")
    assert flag_idx is False                                       # 지수는 원래 미조정


def test_old_cached_bodies_are_not_served(env, monkeypatch):
    from backend.db import ticker_analytics_repo as ta
    old = {"ticker": SYM, "period": "1y", "ohlcv": [{"date": "2026-01-02", "close": 1.0}]}
    monkeypatch.setattr(ta, "get_cached", lambda *a, **kw: old)
    out = _detail()
    assert out.get("body_version") == tr._BODY_VERSION
    assert len(out["ohlcv"]) > 1


# ── D-1 ──────────────────────────────────────────────────────────────────────

def test_korean_dividend_yield_is_trailing_twelve_months_not_yahoo(env):
    out = _detail()
    price = out["ohlcv"][-1]["close"]
    expect = round(4_601.0 / price * 100, 4)
    assert out["info"]["div_yield"] == pytest.approx(expect, abs=1e-3)
    assert out["info"]["div_yield"] != pytest.approx(10.05), "Yahoo's ×4 annualised special dividend leaked through"


@pytest.mark.parametrize("divs, price, want", [
    (None, 100.0, None),                                            # 이력 없음 → 모름
    (pd.Series(dtype=float), 100.0, None),                          # 배당 기록이 한 번도 없음 → 모름
    (pd.Series([0.0, 0.0], index=pd.to_datetime(["2026-03-02", "2026-06-02"])), 100.0, None),
    (pd.Series([5.0], index=pd.to_datetime(["2024-03-29"])), 100.0, 0.0),   # 있었지만 12개월 안엔 없음
    (pd.Series([1.0, 1.0, 1.0, 1.0, 9.0],
               index=pd.to_datetime(["2025-11-20", "2026-03-30", "2026-06-29", "2026-09-28",
                                     "2026-11-01"])), 100.0, 12.0),   # 2025-11-20 은 창 밖
    (pd.Series([2.0], index=pd.to_datetime(["2026-09-28"]).tz_localize("Asia/Seoul")), 200.0, 1.0),
    (pd.Series([2.0], index=pd.to_datetime(["2026-09-28"])), None, None),     # 현재가 없음
    (pd.Series([2.0], index=pd.to_datetime(["2026-09-28"])), 0.0, None),
])
def test_ttm_dividend_yield(divs, price, want):
    got = md.ttm_dividend_yield(divs, price, today=date(2026, 11, 23))
    assert got == (pytest.approx(want) if want is not None else None)


def test_earnings_tab_korean_yield_uses_ttm(monkeypatch):
    from unittest import mock
    monkeypatch.setattr(md, "_cached", lambda key, ttl, f: f())
    monkeypatch.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    monkeypatch.setattr(md, "_live_price", lambda t: 183_100.0)
    monkeypatch.setattr(md, "_kr_today", lambda: date(2026, 11, 23))
    tk = mock.Mock()
    tk.calendar = {}
    tk.dividends = pd.Series([361.0, 370.0, 370.0, 4_601.0, 370.0],
                             index=pd.to_datetime(["2025-12-29", "2026-03-30", "2026-06-29",
                                                   "2026-08-14", "2026-09-28"]))
    tk.info = {"dividendYield": 10.05}
    with mock.patch("yfinance.Ticker", lambda t: tk):
        row = md.get_earnings_dividends(["005930.KS"])[0]
    assert row["div_yield"] == f"{(361 + 370 + 370 + 4601 + 370) / 183_100 * 100:.2f}%"
    assert row["div_date"] == "Sep 28"


# ── Q-11 ─────────────────────────────────────────────────────────────────────

def test_panic_rsi_is_the_same_wilder_rsi_as_the_modal(env):
    out = _detail()
    rsi14 = out["risk"]["rsi14"]
    q = out["quant"]
    assert rsi14 is not None
    assert q["panic_raw"]["rsi14"] == rsi14
    assert q["panic_components"]["rsi"] == round(rsi14)
    assert q["panic_component_scale"] == {"min": 0, "max": 100, "higher_means": "less_fear"}
    assert set(q["panic_component_labels"]) == set(q["panic_components"])
    assert all("점수" in v for v in q["panic_component_labels"].values())
    assert q["panic_raw"]["vs_52w_high_pct"] <= 0


def test_wilder_rsi_differs_from_the_old_panel_formula():
    """상승 3일(+3)·하락 11일(-1): 예전 식은 평균 폭만 봐서 75, Wilder(일수 비중)는 낮다."""
    base = [100.0 + (i % 2) * 0.2 for i in range(40)]     # 보합 근처에서 시작
    tail = [3.0, -1, -1, -1, 3.0, -1, -1, -1, -1, 3.0, -1, -1, -1, -1]
    px = base[:]
    for d in tail:
        px.append(px[-1] + d)
    s = pd.Series(px)
    ret = s.pct_change().dropna().tail(14)
    old = 100 - 100 / (1 + float(ret[ret > 0].mean()) / float(-ret[ret < 0].mean()))
    new = latest_wilder_rsi(s)
    assert old > 70 and new < 45, (old, new)
    assert new == round(float(wilder_rsi(s).iloc[-1]), 1)


def test_rsi_is_none_when_history_is_short():
    assert latest_wilder_rsi(pd.Series([1.0, 2.0, 3.0])) is None
    assert tr._calc_rsi(pd.Series([1.0] * 5)) is None
