"""
종목 상세가 막 끝난 한국 세션을 놓쳤을 때 — 그 세션 봉을 만들거나, 못 만들면 뒤처졌다고 말한다.

2026-11-25 02:30~03:00 KST (KRX 11-24 세션 마감 약 11시간 뒤, ISSUES R-1): 야후 일봉에 11-24
행이 **아예 없고** 메타의 regularMarketDayHigh/Low/Volume 이 0 이었다 (종가 189,400 과 체결
시각은 있었다). 덧씌우기가 그 세션 봉을 못 만들었는데 `bars_refresh {ok:true, last_date:
'2026-11-23'}` 로 나가, 모달이 11-23 종가 ₩177,500 −3.06% 와 11-23 기준 RSI 32.8 을 현재 값처럼
보였다. 같은 화면의 보유 행·상단 띠는 11-24 공식 종가 ₩189,400 +6.70% 였다.

여기서 재는 것
  · 일봉이 11-23 에서 끝나도, 이 프로세스가 그 세션의 공식 기록(고저·거래량)을 들고 있으면
    그것과 5분봉 시가로 11-24 봉을 만든다 → 현재가·등락·RSI 가 11-24 기준, ok
  · 공식 기록이 없어도 5분봉으로 시가·고저를 잰다 (거래량은 모름 → None, 0 이 아니다)
  · 봉을 못 만들면 ok=false · behind=true · expected_date — 헤더는 공식 종가(아는 경우)로,
    위험 지표는 봉이 있는 날(stats_as_of)까지로
  · 공식 종가도 모르면 헤더는 마지막 봉 그대로지만 price_as_of 가 그 날을 말한다
  · 메타 거래량 0 은 '모름' 이다 — 시세 정산이 스냅샷 거래량을 0.0 으로 덮지 않는다
네트워크·DB 없이 잰다 (yfinance·캘린더·캐시는 대역).
"""
from __future__ import annotations

import sys
import types
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backend.db import ticker_analytics_repo as ta
from backend.routers import ticker as tr
from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal
from backend.services import market_data as md

SYM = "005930.KS"
MON, TUE = date(2026, 11, 23), date(2026, 11, 24)
NOW = datetime(2026, 11, 25, 2, 50, tzinfo=mcal.KST)          # 11-24 세션 마감 11시간 뒤
META_TS = int(datetime(2026, 11, 24, 6, 30, 9, tzinfo=timezone.utc).timestamp())  # 15:30:09 KST
KRX_DAYS = frozenset(d.date() for d in pd.bdate_range("2024-11-01", "2026-11-24"))

# 야후 일봉 (11-24 행이 없다 — 02:30 KST 이후의 모양)
DAILY = [("2026-11-19", 195_000.0, 198_000.0, 194_000.0, 196_900.0, 15_000_000),
         ("2026-11-20", 188_100.0, 189_300.0, 181_400.0, 183_100.0, 17_713_847),
         ("2026-11-23", 177_600.0, 179_600.0, 171_500.0, 177_500.0, 19_587_800)]


def _daily_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(d) for d, *_ in DAILY]).tz_localize("Asia/Seoul")
    return pd.DataFrame({"Open": [r[1] for r in DAILY], "High": [r[2] for r in DAILY],
                         "Low": [r[3] for r in DAILY], "Close": [r[4] for r in DAILY],
                         "Volume": [r[5] for r in DAILY]}, index=idx)


def _intraday_frame() -> pd.DataFrame:
    """11-24 5분봉 09:00~14:55 (72개). 시가 193,200 · 최고 193,500 · 최저 187,800 —
    공식 고저(193,700 / 187,500)보다 좁다 (14:55 에서 끝나 마지막 30분이 빠진다)."""
    idx = pd.date_range("2026-11-24 09:00", periods=72, freq="5min", tz="Asia/Seoul")
    o = np.full(72, 190_000.0)
    o[0] = 193_200.0
    h, lo = o + 200, o - 200
    h[3], lo[40] = 193_500.0, 187_800.0
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": o, "Volume": np.full(72, 1e5)},
                        index=idx)


def _meta(with_time=True) -> dict:
    m = {"regularMarketPrice": 189_400.0, "regularMarketDayHigh": 0.0, "regularMarketDayLow": 0.0,
         "regularMarketVolume": 0, "exchangeTimezoneName": "Asia/Seoul"}
    if with_time:
        m["regularMarketTime"] = META_TS
    return m


class _FakeTicker:
    def __init__(self, meta, intraday):
        self._meta, self._intraday = meta, intraday
        self.history_metadata = None
        self.calls: list = []

    def history(self, period=None, interval="1d", auto_adjust=True, **kw):
        self.calls.append((period, interval))
        self.history_metadata = self._meta
        if interval == "1d":
            return _daily_frame()
        if interval == "5m":
            if isinstance(self._intraday, Exception):
                raise self._intraday
            return self._intraday.copy()
        raise AssertionError(f"예상하지 않은 요청: {period} {interval}")


def _body() -> dict:
    """캐시된 상세 본문 (ticker_analytics) — 11-23 에서 끝난다."""
    idx = pd.bdate_range(end="2026-11-23", periods=120)
    rng = np.random.default_rng(7)
    close = np.round(180_000 + np.cumsum(rng.normal(0, 1_800, len(idx))), -2)
    for d, _o, _h, _l, c, _v in DAILY:
        close[list(idx.strftime("%Y-%m-%d")).index(d)] = c
    rows = [{"date": d.strftime("%Y-%m-%d"), "open": float(c), "high": float(c) + 500,
             "low": float(c) - 500, "close": float(c), "adj_close": float(c), "volume": 1_000_000}
            for d, c in zip(idx, close)]
    adj = pd.Series([r["adj_close"] for r in rows], index=pd.to_datetime([r["date"] for r in rows]))
    stats = tr._risk_stats(adj, pd.DataFrame({"Volume": [1e6] * len(rows)}, index=adj.index))
    return {"ticker": SYM, "period": "1y", "body_version": tr._BODY_VERSION, "ohlcv": rows,
            "ohlc_adjusted": False,
            "info": {"name": "삼성전자", "div_yield": 1.0},
            "performance": {"1w": 0.0},
            "risk": {"beta": 1.1, "volatility": stats["volatility"], "rsi14": stats["rsi14"],
                     "avg_volume": stats["avg_volume"], "current_price": 177_500.0,
                     "change_pct": -3.06},
            "var": {"var95": stats["var95"], "return_dist": stats["return_dist"]},
            "quant": {"score": 12, "panic_score": 34, "regime": "횡보"},
            "quant_inputs": {"returnOnEquity": 0.1, "profitMargins": 0.12,
                             "pegRatio": None, "forwardPE": 11.0}}


@pytest.fixture
def env(monkeypatch):
    md._cache.clear()
    monkeypatch.setattr(mcal, "now_kst", lambda: NOW)
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    monkeypatch.setattr(lq, "_kr_daily", {})
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(lq, "_kr_meta_tried", {})
    monkeypatch.setattr(tr, "_long_closes", lambda sym: None)
    monkeypatch.setattr(tr, "_kr_dividend_yield", lambda sym, price: None)
    monkeypatch.setattr(tr, "_build_optimizer_block", lambda *a, **k: {})
    body = _body()
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: body)
    state = {"body": body}

    def install(meta, intraday):
        fake = _FakeTicker(meta, intraday)
        monkeypatch.setattr(tr.yf, "Ticker", lambda sym: fake)
        state["fake"] = fake
        return fake
    state["install"] = install
    yield state
    md._cache.clear()


def _detail():
    return tr.get_ticker_detail(SYM, period="1y", _auth=None, market="KR")


def _stats_of(rows):
    adj = pd.Series([r["adj_close"] for r in rows], index=pd.to_datetime([r["date"] for r in rows]))
    vol = pd.DataFrame({"Volume": pd.Series([r.get("volume") for r in rows], index=adj.index,
                                            dtype=float)})
    return tr._risk_stats(adj, vol)


# ── 봉을 만든다 ───────────────────────────────────────────────────────────────

def test_bar_is_built_from_the_official_record_this_process_holds(env):
    """시세 정산이 01:47 에 받은 일봉 행(Close 만 빈 행)의 고저·거래량을 들고 있다."""
    lq._kr_daily[SYM] = {"at": NOW.timestamp() - 3600, "rows": {
        MON: (177_500.0, 179_600.0, 171_500.0, 19_587_800.0),
        TUE: (None, 193_700.0, 187_500.0, 18_443_412.0)}}
    env["install"](_meta(), _intraday_frame())
    out = _detail()

    last = out["ohlcv"][-1]
    assert last["date"] == "2026-11-24", "11-24 세션 봉이 없다 (11-23 이 마지막)"
    assert (last["open"], last["high"], last["low"], last["close"], last["volume"]) == \
        (193_200.0, 193_700.0, 187_500.0, 189_400.0, 18_443_412), "공식 고저·거래량이 먼저다"
    assert out["risk"]["current_price"] == 189_400.0
    assert out["risk"]["change_pct"] == round((189_400 / 177_500 - 1) * 100, 2) == 6.70
    want = _stats_of(out["ohlcv"])
    assert out["risk"]["rsi14"] == want["rsi14"] != env["body"]["risk"]["rsi14"]
    assert out["risk"]["volatility"] == want["volatility"]
    br = out["bars_refresh"]
    assert br["ok"] is True and br["behind"] is False
    assert (br["last_date"], br["stats_as_of"], br["price_as_of"], br["expected_date"]) == \
        ("2026-11-24",) * 4


def test_bar_falls_back_to_intraday_range_and_unknown_volume_is_none(env):
    """새 프로세스 — 공식 기록이 없다. 5분봉으로 시가·고저를 잰다 (거래량은 모름)."""
    env["install"](_meta(), _intraday_frame())
    out = _detail()

    last = out["ohlcv"][-1]
    assert last["date"] == "2026-11-24"
    assert (last["open"], last["high"], last["low"], last["close"]) == \
        (193_200.0, 193_500.0, 187_800.0, 189_400.0)
    assert last["volume"] is None, "모르는 거래량을 0 으로 채웠다"
    assert out["risk"]["current_price"] == 189_400.0
    assert out["risk"]["change_pct"] == 6.70
    assert out["bars_refresh"]["ok"] is True and out["bars_refresh"]["stats_as_of"] == "2026-11-24"
    # 평균 거래량은 모르는 날을 건너뛴다 (0 으로 끌어내리지 않는다)
    known = [r["volume"] for r in out["ohlcv"][-20:] if r["volume"] is not None]
    assert len(known) == 19
    assert out["risk"]["avg_volume"] == int(sum(known) / len(known))


# ── 못 만들면 뒤처졌다고 말한다 ───────────────────────────────────────────────

def test_without_a_bar_the_detail_says_it_is_behind_and_heads_with_the_official_close(env):
    env["install"](_meta(), pd.DataFrame())          # 5분봉도 비었다
    out = _detail()

    assert out["ohlcv"][-1]["date"] == "2026-11-23"
    assert all(r["date"] != "2026-11-24" for r in out["ohlcv"]), "11-24 봉을 지어냈다"
    br = out["bars_refresh"]
    assert br["ok"] is False, "마지막 확정 세션의 봉이 없는데 ok:true 로 나갔다"
    assert br["behind"] is True
    assert br["last_date"] == "2026-11-23" and br["expected_date"] == "2026-11-24"
    assert br["stats_as_of"] == "2026-11-23"
    # 헤더는 공식 종가 — 상단 띠·보유 행과 같은 숫자
    assert out["risk"]["current_price"] == 189_400.0
    assert out["risk"]["change_pct"] == 6.70
    assert br["price_as_of"] == "2026-11-24"
    # 위험 지표는 봉이 있는 날까지로 잰 그대로 (11-24 를 지어내 다시 재지 않는다)
    assert out["risk"]["rsi14"] == _stats_of(out["ohlcv"])["rsi14"]


def test_intraday_failure_is_the_same_as_no_bar(env):
    env["install"](_meta(), RuntimeError("yahoo down"))
    out = _detail()
    assert out["bars_refresh"]["ok"] is False and out["bars_refresh"]["behind"] is True
    assert out["ohlcv"][-1]["date"] == "2026-11-23"


def test_without_any_official_close_the_header_is_labelled_with_its_own_day(env):
    """메타에도 그 세션이 없다 — 캘린더만 11-24 가 끝났다고 안다."""
    env["install"](_meta(with_time=False), pd.DataFrame())
    out = _detail()
    br = out["bars_refresh"]
    assert br["ok"] is False and br["behind"] is True and br["expected_date"] == "2026-11-24"
    assert out["risk"]["current_price"] == 177_500.0
    assert br["price_as_of"] == "2026-11-23", "11-23 종가를 기준일 없이 현재가로 보였다"
    assert all(r["date"] != "2026-11-24" for r in out["ohlcv"])


def test_a_gap_of_more_than_one_session_has_no_change(env):
    """본문이 바로 앞 세션에서 끝나지 않으면 전일 종가를 모른다 → 등락률 None."""
    lq._kr_meta_close[(SYM, TUE)] = {"day": TUE, "close": 189_400.0, "high": None,
                                     "low": None, "volume": None}
    rows = [r for r in env["body"]["ohlcv"] if r["date"] <= "2026-11-20"]
    assert tr._official_header(SYM, "2026-11-24", rows) == {"price": 189_400.0, "change_pct": None}
    assert tr._official_header(SYM, "2026-11-24", env["body"]["ohlcv"])["change_pct"] == 6.70
    assert tr._official_header("AAPL", "2026-11-24", rows) is None


# ── 메타 거래량 0 은 '모름' ───────────────────────────────────────────────────

def test_meta_volume_zero_is_unknown():
    rec = lq.session_close_from_meta(_meta())
    assert rec["close"] == 189_400.0 and rec["day"] == TUE
    assert (rec["high"], rec["low"], rec["volume"]) == (None, None, None)


def test_settled_quote_keeps_its_volume_when_the_meta_says_zero(monkeypatch):
    """일봉에 그 세션 행이 없고 메타 거래량이 0 — 스냅샷 거래량을 0.0 으로 덮지 않는다."""
    import time

    class _T:
        history_metadata = None

        def history(self, **kw):
            self.history_metadata = _meta()
            return pd.DataFrame()

    def download(tickers, **kw):
        tickers = list(tickers)
        idx = pd.to_datetime(["2026-11-20", "2026-11-23"])
        cols = pd.MultiIndex.from_product([["Close", "High", "Low", "Volume"], tickers])
        rows = [[183_100.0] * len(tickers) + [189_300.0] * len(tickers)
                + [181_400.0] * len(tickers) + [17_713_847.0] * len(tickers),
                [177_500.0] * len(tickers) + [179_600.0] * len(tickers)
                + [171_500.0] * len(tickers) + [19_587_800.0] * len(tickers)]
        return pd.DataFrame(rows, index=idx, columns=cols)

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        download=download, Ticker=lambda sym: _T()))
    monkeypatch.setattr(lq, "_kr_daily", {})
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(lq, "_kr_meta_tried", {})
    monkeypatch.setattr(mcal, "now_kst", lambda: NOW)
    monkeypatch.setattr(time, "time", lambda: NOW.timestamp())
    monkeypatch.setattr(mcal, "last_completed_kr_session", lambda now=None: TUE)

    out = {SYM: {"price": 191_400.0, "prev_close": 177_000.0, "day_high": 193_500.0,
                 "day_low": 187_800.0, "volume": 15_000_000.0}}
    lq._settle_kr_with_daily(out, {SYM: TUE})
    q = out[SYM]
    assert q["price"] == 189_400.0                       # 메타 공식 종가
    assert q["prev_close"] == 177_500.0
    assert q["volume"] == 15_000_000.0, "메타의 거래량 0 으로 스냅샷 거래량을 덮었다"
    assert (q["day_high"], q["day_low"]) == (193_500.0, 187_800.0)


def test_minute_volume_sum_of_zero_is_not_a_volume(monkeypatch):
    """분봉이 거래량을 0 으로만 주면(지수·환율) 거래량은 '모름' 이다."""
    idx = pd.date_range("2026-11-24 09:00", periods=5, freq="1min")
    cols = pd.MultiIndex.from_product([["Close", "Volume"], ["USDKRW=X", "^N225"]])
    data = pd.DataFrame([[1470.0 + i, 50_000.0 + i, 0.0, 10.0] for i in range(5)],
                        index=idx, columns=cols)
    import yfinance

    # _poll_yf 는 티커마다 차트 요청 하나다 (yf.Ticker.history + history_metadata).
    class _T:
        history_metadata = None

        def __init__(self, sym):
            self.sym = sym

        def history(self, **kw):
            return data.xs(self.sym, axis=1, level=1)
    monkeypatch.setattr(yfinance, "Ticker", _T)
    q = lq._poll_yf(["USDKRW=X", "^N225"])
    assert "volume" not in q["USDKRW=X"], "거래량 0 을 값으로 저장했다"
    assert q["^N225"]["volume"] == 50.0
