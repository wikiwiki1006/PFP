"""
종목 상세 — 하루 등락과 52주 고저는 **체결가**(배당 미반영)로 잰다.

1) 배당락일 하루 등락: 헤더는 수정 종가, 차트 범례(LightweightDailyChart)는 체결 종가로 재서 같은
   봉에 숫자가 둘이었다 — 2026-11-27 SK하이닉스(배당 20,000원) 헤더 +7.45% · 범례 +5.41%.
   KRX 는 현금배당으로 기준가를 고치지 않으므로 시세판의 등락은 +5.41% 다.
2) 52주 고저: 수정 종가의 최고·최저라 캔들과 달랐다 — 삼성전자 355,930 vs 캔들 고가 362,500.
   체결가 일봉의 고가·저가로 잰다. 캔들이 체결가이고 1년을 덮으면 그 봉으로(요청 없음), 아니면
   지난 1년 미조정 일봉을 한 번 받는다. 못 받으면 수정 종가 값을 두고 `s52w_basis` 로 밝힌다.
3) nit: `_day_change` 가 마지막 값이 NaN 이면 NaN 을 돌려줬다 → None.

yfinance·DB 캐시는 대역이다. 네트워크·DB 없이 잰다.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from backend.routers import ticker as tr
from backend.services import market_data as md
from backend.services import shared_cache as sc
from backend.services.market_calendar import now_kst

SYM = "000660.KS"


def _raw_frame(start: date, end: date, *, ex_last: bool, dividend: float) -> pd.DataFrame:
    """yfinance `auto_adjust=False` 모양. ex_last 면 마지막 봉이 배당락일이다.

    고가 = 종가 + 500 + (그 날 순번에 따라 0~9,000) — 수정 종가의 최고와 고가의 최고가 확실히
    다르게. 체결가는 호가 단위(100원).
    """
    idx = pd.bdate_range(start, end, tz="Asia/Seoul")
    rng = np.random.default_rng(11)
    close = np.round((1_000_000 + np.cumsum(rng.normal(0, 4_000, len(idx)))) / 100) * 100
    adj = close.astype(float).copy()
    divs = np.zeros(len(idx))
    if ex_last:
        divs[-1] = dividend
        adj[:-1] = close[:-1] * (1 - dividend / close[-2])
    high = close + 500 + (np.arange(len(idx)) % 10) * 1_000
    low = close - 500 - (np.arange(len(idx)) % 7) * 1_000
    return pd.DataFrame({"Open": close, "High": high, "Low": low, "Close": close,
                         "Adj Close": adj, "Volume": np.full(len(idx), 1_000_000.0),
                         "Dividends": divs, "Stock Splits": np.zeros(len(idx))}, index=idx)


class _FakeTicker:
    def __init__(self, raw: pd.DataFrame, *, raw_fails: bool = False):
        self.raw = raw
        self.raw_fails = raw_fails
        self.calls: list[dict] = []
        self.info = {"longName": "SK hynix", "currency": "KRW", "marketCap": 8e14}
        self.history_metadata = {}

    def history(self, period=None, start=None, end=None, auto_adjust=True, interval="1d", **kw):
        self.calls.append({"period": period, "start": start, "auto_adjust": auto_adjust})
        if self.raw_fails and not auto_adjust and start is not None:
            raise RuntimeError("blocked")
        df = self.raw
        if start is not None:
            df = df[df.index.tz_localize(None) >= pd.Timestamp(start)]
        elif period in _PERIOD_DAYS:
            df = df[df.index >= df.index[-1] - pd.DateOffset(days=_PERIOD_DAYS[period])]
        if auto_adjust:
            ratio = df["Adj Close"] / df["Close"]
            out = df.drop(columns=["Adj Close"]).copy()
            for c in ("Open", "High", "Low"):
                out[c] = df[c] * ratio
            out["Close"] = df["Adj Close"]
            return out
        return df.copy()


_PERIOD_DAYS = {"1mo": 31, "3mo": 92, "1y": 366}


@pytest.fixture
def env(monkeypatch):
    md._cache.clear()
    from backend.db import market_cache as mc, ticker_analytics_repo as ta
    monkeypatch.setattr(mc, "get_common", lambda key: None)
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: {})
    monkeypatch.setattr(mc, "save_common", lambda *a, **kw: None)
    monkeypatch.setattr(ta, "get_cached", lambda *a, **kw: None)
    monkeypatch.setattr(ta, "save", lambda *a, **kw: True)
    monkeypatch.setattr(tr, "_session_open_now", lambda sym: False)
    # 거래소 '오늘' 은 내일로 — 마지막 봉까지 지난 날(확정)로 다룬다.
    tomorrow = (now_kst().date() + timedelta(days=1)).isoformat()
    monkeypatch.setattr(tr, "_exchange_today", lambda sym: tomorrow)
    monkeypatch.setattr(md, "last_session_for", lambda t: None)
    monkeypatch.setattr("backend.services.kr_valuation.fetch_kr_valuation", lambda sym, live_price=None: None)

    today = now_kst().date()
    raw = _raw_frame(today - timedelta(days=5 * 366 + 30), today, ex_last=True, dividend=20_000.0)
    state = {"fake": _FakeTicker(raw)}
    monkeypatch.setattr(tr.yf, "Ticker", lambda sym: state["fake"])
    monkeypatch.setattr(md.yf, "Ticker", lambda sym: state["fake"])
    yield {"raw": raw, "state": state}
    md._cache.clear()


def _detail(period="1y"):
    return tr.get_ticker_detail(SYM, period=period, _auth=None, market="KR")


def _raw_change(raw) -> float:
    c = raw["Close"]
    return round((float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100, 2)


def _adj_change(raw) -> float:
    a = raw["Adj Close"]
    return round((float(a.iloc[-1]) / float(a.iloc[-2]) - 1) * 100, 2)


def _year_high_low(raw) -> tuple[float, float]:
    d = raw.copy()
    d.index = d.index.tz_localize(None).normalize()
    last = d.index[-1]
    win = d[d.index > last - pd.DateOffset(years=1)]
    return float(win["High"].max()), float(win["Low"].min())


# ── 1) 배당락일 하루 등락 ─────────────────────────────────────────────────────

def test_ex_dividend_day_change_is_the_traded_close_change(env):
    raw = env["raw"]
    assert _raw_change(raw) != _adj_change(raw)          # 이 봉은 배당락일이다
    out = _detail()
    rows = out["ohlcv"]
    legend = round((rows[-1]["close"] / rows[-2]["close"] - 1) * 100, 2)   # 차트 범례의 식
    assert out["risk"]["change_pct"] == _raw_change(raw) == legend


def test_overlay_day_change_is_the_traded_close_change_too(env, monkeypatch):
    _detail()
    # 두 번째 요청은 메모리에 남은 공용 본문을 읽고 최근 봉을 덧씌운다 (_overlay_recent_bars).
    body = md._cache_get(f"ticker_detail:v{tr._BODY_VERSION}:{SYM}_1y", 900)
    assert body is not None
    last = body["ohlcv"][-1]
    # 최근 봉: 마지막 봉을 그대로 다시 받는다 (덧씌우기 경로를 탄다)
    monkeypatch.setattr(tr, "_recent_bars", lambda sym: [
        {k: last[k] for k in ("date", "open", "high", "low", "close", "volume")}])
    out = _detail()
    assert out["risk"]["change_pct"] == _raw_change(env["raw"])
    assert out["performance"]["s52w_basis"] == "traded_high_low"


# ── 2) 52주 고저 ──────────────────────────────────────────────────────────────

def test_52w_high_low_are_traded_highs_and_lows_from_the_candles(env):
    out = _detail("1y")
    hi, lo = _year_high_low(env["raw"])
    perf = out["performance"]
    assert perf["s52w_high"] == pytest.approx(hi)
    assert perf["s52w_low"] == pytest.approx(lo)
    assert perf["s52w_basis"] == "traded_high_low"
    # 캔들 최고가와 같다 — 수정 종가의 최고가 아니다
    candle_hi = max(r["high"] for r in out["ohlcv"]
                    if pd.Timestamp(r["date"]) > pd.Timestamp(out["ohlcv"][-1]["date"]) - pd.DateOffset(years=1))
    assert perf["s52w_high"] == pytest.approx(candle_hi)
    # 1y 캔들이 1년을 덮으므로 따로 받지 않는다 (start= 로 부르는 미조정 요청은 장기 종가용 자동조정뿐)
    raw_calls = [c for c in env["state"]["fake"].calls if c["start"] is not None and not c["auto_adjust"]]
    assert raw_calls == []


def test_short_period_fetches_one_year_of_unadjusted_bars(env):
    out = _detail("1m")
    hi, lo = _year_high_low(env["raw"])
    perf = out["performance"]
    assert (perf["s52w_high"], perf["s52w_low"], perf["s52w_basis"]) == (
        pytest.approx(hi), pytest.approx(lo), "traded_high_low")
    raw_calls = [c for c in env["state"]["fake"].calls if c["start"] is not None and not c["auto_adjust"]]
    assert len(raw_calls) == 1
    # 1년만 받는다 (5년이 아니다)
    assert (now_kst().date() - raw_calls[0]["start"]).days < 400


def test_unadjusted_fetch_failure_keeps_close_values_and_says_so(env):
    env["state"]["fake"].raw_fails = True
    out = _detail("1m")
    perf = out["performance"]
    raw = env["raw"].copy()
    raw.index = raw.index.tz_localize(None).normalize()
    win = raw[raw.index > raw.index[-1] - pd.DateOffset(years=1)]["Adj Close"]
    assert perf["s52w_high"] == pytest.approx(round(float(win.max()), 2))
    assert perf["s52w_basis"] == "adjusted_close"


def test_body_version_was_bumped_for_the_new_values():
    assert tr._BODY_VERSION >= 4


# ── 단위: 미국 주식(수정주가 캔들) — 미조정 1년 + 최근 봉 ──────────────────────

def test_adjusted_candles_use_the_unadjusted_year_and_recent_tail(monkeypatch):
    idx = pd.bdate_range("2025-11-20", "2026-11-25")
    frame = pd.DataFrame({"High": 101.0, "Low": 99.0, "Close": 100.0}, index=idx)
    frame.loc[idx[100], "High"] = 150.0                 # 체결가 신고가
    frame.loc[idx[-1], "Close"] = 102.0                 # 11-25 체결 종가 (배당락 전날)
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: frame)
    # 캔들(수정주가): 11-25 는 배당만큼 낮게 고쳐져 있다, 11-26 은 오늘 봉(quote, 체결가)
    rows = [{"date": "2026-11-25", "high": 100.0, "low": 98.0, "close": 100.5},
            {"date": "2026-11-26", "high": 104.0, "low": 101.0, "close": 103.0}]
    bars = tr._traded_bars("AAPL", rows, True)
    assert bars[-2]["date"] == "2026-11-25" and bars[-2]["close"] == 102.0
    assert bars[-1] == rows[-1]
    assert tr._traded_tail(bars, []) == [("2026-11-25", 102.0), ("2026-11-26", 103.0)]
    hl = tr._s52w_traded(bars)
    assert hl == {"s52w_high": 150.0, "s52w_low": 99.0}


def test_adjusted_candles_without_unadjusted_year_fall_back(monkeypatch):
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: None)
    rows = [{"date": "2026-11-25", "high": 100.0, "low": 98.0, "close": 100.5}]
    assert tr._traded_bars("AAPL", rows, True) is None
    perf = tr._with_traded_s52w({"s52w_high": 1.0, "s52w_low": 0.5}, None)
    assert perf["s52w_basis"] == "adjusted_close" and perf["s52w_high"] == 1.0
    assert tr._with_traded_s52w({"s52w_high": None, "s52w_low": None}, None)["s52w_basis"] is None


def test_raw_year_bars_drops_today_and_timezones(monkeypatch):
    sc_mem = {}
    idx = pd.date_range("2025-11-20", "2026-11-27", freq="B", tz="Asia/Seoul")
    df = pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5, "Volume": 1.0}, index=idx)
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda sym, start, end=None: df)
    monkeypatch.setattr(tr, "_exchange_today", lambda sym: "2026-11-27")
    monkeypatch.setattr(sc, "get_or_fetch", lambda key, fetch, **kw: sc_mem.setdefault(key, fetch()))
    out = tr._raw_year_bars("005930.KS")
    assert out.index.tz is None
    assert out.index.max() == pd.Timestamp("2026-11-26")        # 오늘(부분 봉일 수 있다)은 뺀다
    assert list(sc_mem)[0].startswith("ticker_raw_year:v1:KR:005930.KS:2026-11-27")
    assert "ticker_raw_year" in sc.SHARED_PREFIXES


# ── 3) nit: NaN 종가 ──────────────────────────────────────────────────────────

def test_day_change_is_none_not_nan_when_last_value_is_nan(monkeypatch):
    monkeypatch.setattr(tr, "_prev_session", lambda sym, day: None)
    assert tr._day_change("AAPL", [("2026-11-26", 10.0), ("2026-11-27", float("nan"))]) is None
    assert tr._day_change("AAPL", [("2026-11-26", float("nan")), ("2026-11-27", 10.0)]) is None
    v = tr._day_change("AAPL", [("2026-11-26", 10.0), ("2026-11-27", 11.0)])
    assert v == 10.0 and not math.isnan(v)


def test_traded_candles_win_over_the_cached_year(monkeypatch):
    """체결가 캔들(한국 1m 등)은 1년치를 **첫 봉 앞**에만 잇는다 — 화면의 봉이 이긴다.

    2026-11-27 로컬 실측: 공용 캐시에 어긋난 1년치(11-26 한 행, 종가 48,800)가 들어 있었고, 예전 잇기는
    그 행을 캔들의 11-26(171,300) 대신 써서 헤더 등락이 +267.01% 로 나갔다 (범례 +4.55%).
    """
    bad = pd.DataFrame({"High": [49_300.0], "Low": [48_300.0], "Close": [48_800.0]},
                       index=pd.DatetimeIndex(["2026-11-26"]))
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: bad)
    rows = [{"date": "2026-11-25", "high": 179_900.0, "low": 170_000.0, "close": 170_700.0},
            {"date": "2026-11-26", "high": 176_700.0, "low": 170_700.0, "close": 171_300.0},
            {"date": "2026-11-27", "high": 179_900.0, "low": 169_000.0, "close": 179_100.0}]
    bars = tr._traded_bars("005930.KS", rows, False)
    assert bars == rows
    assert tr._traded_tail(bars, []) == [("2026-11-26", 171_300.0), ("2026-11-27", 179_100.0)]

    year = pd.DataFrame({"High": 120_000.0, "Low": 90_000.0, "Close": 100_000.0},
                        index=pd.bdate_range("2025-11-20", "2026-11-26"))
    # 같은 출처의 체결가라 겹치는 날 값은 캔들과 같다 (어긋나면 `_split_mismatch` 가 잇지 않는다)
    year.loc[pd.Timestamp("2026-11-25"), "Close"] = 170_700.0
    year.loc[pd.Timestamp("2026-11-26"), "Close"] = 171_300.0
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: year)
    bars = tr._traded_bars("005930.KS", rows, False)
    assert bars[-3:] == rows and bars[0]["date"] == "2025-11-20"
    assert all(b["date"] < "2026-11-25" for b in bars[:-3])
    assert tr._s52w_traded(bars) == {"s52w_high": 179_900.0, "s52w_low": 90_000.0}
