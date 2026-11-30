"""종목 상세(routers/ticker.py)와 신호 라우터(routers/signals.py)의 FMP 경로.

재는 것:
  - FMP 재무를 yfinance `info` 의 **키와 단위**로 바꾼다 (배당수익률 분수 → 퍼센트,
    ROE·순이익률은 분수 그대로, 시가총액은 profile 의 거래 통화)
  - 베타가 없으면 None 이다 (1.0 으로 채우지 않는다)
  - 시가총액 통화는 거래 통화다 (ADR 의 financialCurrency 가 아니다)
  - 5년 창 가장자리: 첫 시세가 5년 전 목표일 며칠 뒤면 그 시세로 5Y 를 낸다.
    멀면 None (0 이 아니다)
  - FMP 경로에서는 yfinance 를 부르지 않는다. 키가 없으면 yfinance 그대로다
  - quote 로 만드는 오늘 봉은 시가·고저가 없으면 만들지 않는다
  - 페어 섹터는 야후 표기 그대로, ETF 는 'Unknown', 실패는 캐시하지 않는다
  - 포트폴리오 맥락의 베타 기준 지수는 그 시장의 지수다

fmp·price_source 를 대역으로 바꿔 네트워크·DB 없이 잰다.
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from backend.routers import signals as sig
from backend.routers import ticker as tr
from backend.services import fmp, price_source
from backend.services import market_data as md


# ── 공용 대역 ─────────────────────────────────────────────────────────────────

AAPL_PROFILE = {
    "symbol": "AAPL", "companyName": "Apple Inc.", "sector": "Technology",
    "industry": "Consumer Electronics", "marketCap": 4978150432000, "beta": 1.089,
    "currency": "USD", "price": 342.56, "lastDividend": 1.07, "country": "US",
    "isEtf": False, "isFund": False, "isAdr": False,
}
AAPL_RATIOS = {"priceToEarningsRatioTTM": 38.02, "dividendYieldTTM": 0.00312354,
               "netProfitMarginTTM": 0.27603511864236874,
               "priceToEarningsGrowthRatioTTM": 1.8587544703415932}
AAPL_KM = {"returnOnEquityTTM": 1.2761468908552864, "marketCap": 4978150432000}


def _ohlcv(start: date, end: date, base: float = 100.0) -> pd.DataFrame:
    idx = pd.bdate_range(start, end)
    close = [base + i * 0.1 for i in range(len(idx))]
    return pd.DataFrame({"Open": close, "High": [c + 1 for c in close],
                         "Low": [c - 1 for c in close], "Close": close,
                         "Volume": [1_000_000.0] * len(idx)}, index=idx)


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    md._cache.clear()
    from backend.db import market_cache as mc
    monkeypatch.setattr(mc, "get_common", lambda key: None)
    monkeypatch.setattr(mc, "save_common", lambda *a, **kw: None)
    yield
    md._cache.clear()


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test-key")


@pytest.fixture
def no_yfinance(monkeypatch):
    """FMP 경로에서 yfinance 가 불리면 바로 실패시킨다."""
    def _boom(*a, **kw):
        raise AssertionError("FMP 경로인데 yfinance 를 불렀다")
    monkeypatch.setattr(tr.yf, "Ticker", _boom)
    import yfinance
    monkeypatch.setattr(yfinance, "Ticker", _boom)
    monkeypatch.setattr(yfinance, "download", _boom)


@pytest.fixture
def fmp_stubs(monkeypatch, key):
    calls: list[str] = []
    profiles = {"AAPL": AAPL_PROFILE}
    ratios = {"AAPL": AAPL_RATIOS}
    kms = {"AAPL": AAPL_KM}

    def _rec(name, table):
        def f(sym, *a, **kw):
            calls.append(f"{name}:{sym}")
            return table.get(sym)
        return f

    monkeypatch.setattr(fmp, "profile", _rec("profile", profiles))
    monkeypatch.setattr(fmp, "ratios_ttm", _rec("ratios", ratios))
    monkeypatch.setattr(fmp, "key_metrics_ttm", _rec("km", kms))
    monkeypatch.setattr(fmp, "analyst_estimates", lambda *a, **kw: calls.append("estimates") or [])
    monkeypatch.setattr(fmp, "quote", lambda sym: None)
    return {"calls": calls, "profiles": profiles, "ratios": ratios, "kms": kms}


# ── 단위 변환 ─────────────────────────────────────────────────────────────────

def test_fmp_units_are_converted_to_the_yfinance_contract():
    info = tr._fmp_info(AAPL_PROFILE, AAPL_RATIOS, AAPL_KM)
    # 배당: FMP 분수 0.00312 → 퍼센트 0.3124 (yfinance 같은 날 0.32)
    assert info["dividendYield"] == pytest.approx(0.3124, abs=1e-4)
    # ROE·순이익률은 둘 다 분수 그대로
    assert info["returnOnEquity"] == pytest.approx(1.2761, abs=1e-4)
    assert info["profitMargins"] == pytest.approx(0.27604, abs=1e-5)
    assert info["trailingPE"] == pytest.approx(38.02)
    assert info["marketCap"] == 4978150432000
    assert info["currency"] == "USD"
    assert info["sector"] == "Technology"


def test_adr_market_cap_comes_from_profile_not_key_metrics():
    """TSM: key-metrics 의 marketCap 은 TWD(5.19e13), profile 은 USD(1.65e12)."""
    prof = {**AAPL_PROFILE, "symbol": "TSM", "marketCap": 1652983040800, "isAdr": True,
            "country": "TW"}
    info = tr._fmp_info(prof, {}, {"marketCap": 51864800000000})
    assert info["marketCap"] == 1652983040800
    assert info["currency"] == "USD"


def test_etf_has_no_company_sector_and_yield_from_last_dividend():
    prof = {**AAPL_PROFILE, "symbol": "SPY", "sector": "Financial Services",
            "industry": "Asset Management", "isEtf": True, "price": 690.0,
            "lastDividend": 7.59}
    info = tr._fmp_info(prof, {}, {})
    assert info["sector"] is None and info["industry"] is None
    assert info["dividendYield"] == pytest.approx(7.59 / 690.0 * 100, abs=1e-3)
    # ETF 는 재무가 없다 — 0 이 아니라 None
    assert info["returnOnEquity"] is None and info["profitMargins"] is None
    assert info["trailingPE"] is None


def test_loss_making_company_has_no_pe_and_no_peg():
    """음수 P/E ÷ 음수 성장 = 작은 양수 PEG (실측 INTC 0.0041) → 밸류 만점이 되면 안 된다."""
    info = tr._fmp_info(AAPL_PROFILE, {"priceToEarningsRatioTTM": -12.0,
                                       "priceToEarningsGrowthRatioTTM": 0.0041}, {})
    assert info["trailingPE"] is None
    assert info["pegRatio"] is None


def test_missing_beta_stays_none():
    info = tr._fmp_info({**AAPL_PROFILE, "beta": None}, AAPL_RATIOS, AAPL_KM)
    assert info["beta"] is None


def test_forward_pe_uses_next_fiscal_year(monkeypatch):
    today = date.today()
    rows = [{"date": (today + timedelta(days=d)).isoformat(), "epsAvg": e}
            for d, e in ((-300, 7.0), (60, 9.44), (425, 10.513), (790, 11.49))]
    monkeypatch.setattr(fmp, "analyst_estimates", lambda *a, **kw: rows)
    fpe, ok = tr._fmp_forward_pe("AAPL", AAPL_PROFILE)
    assert ok and fpe == pytest.approx(342.56 / 10.513, abs=1e-3)
    # ADR 은 추정 EPS 통화가 달라 내지 않는다 (호출도 안 한다)
    monkeypatch.setattr(fmp, "analyst_estimates",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("불렸다")))
    assert tr._fmp_forward_pe("TSM", {**AAPL_PROFILE, "isAdr": True}) == (None, True)


def test_fundamentals_failure_is_not_cached(monkeypatch, fmp_stubs):
    def boom(sym):
        raise fmp.FMPError("HTTP 500")
    monkeypatch.setattr(fmp, "ratios_ttm", boom)
    info, ok = tr._fundamentals("AAPL")
    assert ok is False
    assert info["sector"] == "Technology"      # 프로필로 낸 값은 그대로
    assert info["trailingPE"] is None
    assert md._cache_get("fmp_fundamentals:v1:AAPL", 3600) is None


def test_fundamentals_profile_failure_returns_empty_and_not_ok(monkeypatch, fmp_stubs):
    monkeypatch.setattr(fmp, "profile", lambda sym: (_ for _ in ()).throw(fmp.FMPPlanError("402")))
    assert tr._fundamentals("AAPL") == ({}, False)


# ── 상세 엔드포인트 전체 ──────────────────────────────────────────────────────

@pytest.fixture
def detail_env(monkeypatch, fmp_stubs, no_yfinance):
    from backend.db import ticker_analytics_repo as ta
    saved = []
    monkeypatch.setattr(ta, "get_cached", lambda *a, **kw: None)
    monkeypatch.setattr(ta, "save", lambda sym, period, body: saved.append((sym, period)) or True)
    today = date.today()
    ohlcv_calls = []

    def fake_ohlcv(ticker, start, end=None):
        ohlcv_calls.append((ticker, start))
        return _ohlcv(start, today)
    monkeypatch.setattr(price_source, "ohlcv", fake_ohlcv)
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: None)    # 52주 미조정 일봉 — 바깥으로 나가지 않게
    return {"saved": saved, "ohlcv_calls": ohlcv_calls}


def test_detail_uses_fmp_and_keeps_response_units(detail_env, fmp_stubs):
    out = tr.get_ticker_detail("aapl", period="1y", _auth=None, market="US")
    assert out["info"]["name"] == "Apple Inc."
    assert out["info"]["div_yield"] == pytest.approx(0.3124, abs=1e-4)   # 퍼센트
    assert out["info"]["market_cap"].startswith("$")
    assert out["risk"]["beta"] == pytest.approx(1.089)
    assert out["performance"]["1y"] is not None
    assert out["performance"]["5y"] is not None
    # 성과표용 장기 종가와 차트 기간 둘 다 price_source 로 받았다
    assert {t for t, _ in detail_env["ohlcv_calls"]} == {"AAPL"}
    assert detail_env["saved"] == [("AAPL", "1y")]                       # 정상 본문만 DB 캐시


def test_detail_missing_beta_is_none_not_one(detail_env, fmp_stubs):
    fmp_stubs["profiles"]["AAPL"] = {**AAPL_PROFILE, "beta": None}
    out = tr.get_ticker_detail("AAPL", period="1y", _auth=None, market="US")
    assert out["risk"]["beta"] is None


def test_detail_with_failed_fundamentals_is_not_db_cached(detail_env, monkeypatch):
    monkeypatch.setattr(fmp, "profile", lambda sym: (_ for _ in ()).throw(fmp.FMPError("timeout")))
    out = tr.get_ticker_detail("AAPL", period="1y", _auth=None, market="US")
    assert out["info"]["sector"] == "N/A"
    assert detail_env["saved"] == []


# ── 키가 없으면 yfinance 그대로 ──────────────────────────────────────────────

class _FakeYfTicker:
    def __init__(self, sym, info):
        self.sym, self.info = sym, info

    def history(self, period=None, start=None, auto_adjust=True, **kw):
        today = date.today()
        return _ohlcv(today - timedelta(days=400 if period else 5 * 366 + 20), today)


def test_without_key_detail_stays_on_yfinance(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    from backend.db import ticker_analytics_repo as ta
    monkeypatch.setattr(ta, "get_cached", lambda *a, **kw: None)
    monkeypatch.setattr(ta, "save", lambda *a, **kw: True)
    monkeypatch.setattr(price_source, "ohlcv",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("FMP 경로를 탔다")))
    # TSM 모양: 거래 통화 USD · 재무 통화 TWD · 베타 없음
    info = {"longName": "Taiwan Semiconductor", "currency": "USD", "financialCurrency": "TWD",
            "marketCap": 1.65e12}
    monkeypatch.setattr(tr.yf, "Ticker", lambda sym: _FakeYfTicker(sym, info))
    out = tr.get_ticker_detail("TSM", period="1y", _auth=None, market="US")
    assert out["info"]["market_cap"].startswith("$"), out["info"]["market_cap"]
    assert out["risk"]["beta"] is None


# ── 5년 창 가장자리 ───────────────────────────────────────────────────────────

def _series(start: str, end: str) -> pd.Series:
    idx = pd.bdate_range(start, end)
    return pd.Series([100.0 + i for i in range(len(idx))], index=idx)


def test_5y_uses_first_close_when_window_starts_just_after_target():
    last = pd.Timestamp("2026-11-20")
    target = last - pd.DateOffset(years=5)                 # 2021-11-20 (토요일)
    long = _series((target + pd.Timedelta(days=3)).strftime("%Y-%m-%d"), "2026-11-20")
    perf = tr._performance(long.tail(250), long)
    expected = round((float(long.iloc[-1]) / float(long.iloc[0]) - 1) * 100, 2)
    assert perf["5y"] == expected


def test_5y_is_none_when_history_is_clearly_shorter():
    long = _series("2022-01-15", "2026-11-20")
    perf = tr._performance(long.tail(250), long)
    assert perf["5y"] is None
    assert perf["1y"] is not None


# ── quote 로 만드는 오늘 봉 ───────────────────────────────────────────────────

def test_bar_from_quote_requires_open_high_low(monkeypatch, key):
    from backend.services import market_calendar as cal
    import datetime as _dt
    monkeypatch.setattr(cal, "now_et",
                        lambda: _dt.datetime(2026, 11, 20, 18, 0, tzinfo=cal.ET))
    ts = int(_dt.datetime(2026, 11, 20, 16, 0, tzinfo=cal.ET).timestamp())
    q = {"price": 342.56, "open": 352.63, "dayHigh": 354.3, "dayLow": 340.56,
         "volume": 80450240, "timestamp": ts}
    monkeypatch.setattr(fmp, "quote", lambda sym: q)
    b = tr._bar_from_quote("AAPL", "AAPL")
    assert b == {"date": "2026-11-20", "open": 352.63, "high": 354.3, "low": 340.56,
                 "close": 342.56, "volume": 80450240}
    monkeypatch.setattr(fmp, "quote", lambda sym: {**q, "open": 0})
    assert tr._bar_from_quote("AAPL", "AAPL") is None
    monkeypatch.setattr(fmp, "quote", lambda sym: {**q, "dayHigh": None})
    assert tr._bar_from_quote("AAPL", "AAPL") is None


def test_bar_from_quote_skips_premarket(monkeypatch, key):
    from backend.services import market_calendar as cal
    import datetime as _dt
    monkeypatch.setattr(cal, "now_et",
                        lambda: _dt.datetime(2026, 11, 20, 8, 0, tzinfo=cal.ET))
    ts = int(_dt.datetime(2026, 11, 20, 7, 55, tzinfo=cal.ET).timestamp())
    monkeypatch.setattr(fmp, "quote", lambda sym: {"price": 1.0, "open": 1.0, "dayHigh": 1.0,
                                                   "dayLow": 1.0, "volume": 1, "timestamp": ts})
    assert tr._bar_from_quote("AAPL", "AAPL") is None


def test_recent_bars_fmp_failure_is_none_not_empty(monkeypatch, key, no_yfinance):
    monkeypatch.setattr(price_source, "ohlcv",
                        lambda *a, **kw: (_ for _ in ()).throw(fmp.FMPError("timeout")))
    assert tr._recent_bars("AAPL") is None


# ── 포트폴리오 맥락의 기준 지수 ───────────────────────────────────────────────

@pytest.mark.parametrize("market, bench", [("US", "^GSPC"), ("KR", "^KS11")])
def test_optimizer_block_uses_market_benchmark(monkeypatch, market, bench):
    import backend.db.portfolio_repo as repo
    import backend.services.quant_metrics as qm
    seen = {}
    monkeypatch.setattr(repo, "get_holdings", lambda uid, market="US": {"X": {"q": 1}})

    def fake_close_df(tickers, **kw):
        seen["tickers"] = list(tickers)
        return pd.DataFrame({t: [1.0, 2.0] for t in tickers})
    monkeypatch.setattr(md, "get_close_df", fake_close_df)

    def fake_ctx(sym, holdings, close_df, closes, market="US"):
        seen["market"] = market
        return {}
    monkeypatch.setattr(qm, "compute_optimizer_context", fake_ctx)
    tr._build_optimizer_block("X", "uid-1", None, market)
    assert bench in seen["tickers"]
    assert seen["market"] == market


# ── signals ───────────────────────────────────────────────────────────────────

def test_technical_chart_ohlc_comes_from_price_source(monkeypatch, key, no_yfinance):
    today = date.today()
    calls = []

    def fake_ohlcv(t, start, end=None):
        calls.append((t, start))
        return _ohlcv(start, today)
    # 캔들은 이제 미조정 일봉(market_data.unadjusted_ohlcv — ISSUES D-2)에서 온다. 그 함수의
    # FMP 경로는 test_unadjusted_candles.py 가 잰다.
    monkeypatch.setattr(md, "unadjusted_ohlcv", fake_ohlcv)
    df = sig._fetch_ohlc("AAPL")
    assert list(df.columns) == ["Open", "High", "Low", "Close"]
    assert calls and calls[0][0] == "AAPL"
    assert calls[0][1] <= today - timedelta(days=3 * 365)


def test_signal_score_volume_fallback_uses_price_source(monkeypatch, key, no_yfinance):
    from backend.db import market_cache as mc
    today = date.today()
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: {"scores": {}, "as_of": None})
    monkeypatch.setattr(sig, "get_close_df", lambda *a, **kw: pd.DataFrame(
        {"ZZZZ": _ohlcv(today - timedelta(days=366), today)["Close"]}))
    monkeypatch.setattr(mc, "get_volume_from_db", lambda *a, **kw: None)
    calls = []

    def fake_ohlcv(t, start, end=None):
        calls.append(t)
        return _ohlcv(start, today)
    monkeypatch.setattr(price_source, "ohlcv", fake_ohlcv)
    out = sig.signal_score(ticker="ZZZZ", market="US")
    assert calls == ["ZZZZ"]
    assert out["basis"] == "on_demand"


def _pairs_env(monkeypatch, profiles):
    saved = {}
    monkeypatch.setattr(sig, "get_common", lambda key: None)
    monkeypatch.setattr(sig, "save_common", lambda key, val, ttl_seconds=0: saved.__setitem__(key, val))
    monkeypatch.setattr(sig, "_cached", lambda key, ttl, fn: {
        "best": {"ticker": "MSFT"}, "matches": [{"ticker": "MSFT"}, {"ticker": "SPY"}]})

    def fake_profile(sym):
        p = profiles[sym]
        if isinstance(p, Exception):
            raise p
        return p
    monkeypatch.setattr(fmp, "profile", fake_profile)
    return saved


def test_pairs_sector_from_fmp_keeps_yahoo_labels_and_etf_unknown(monkeypatch, key, no_yfinance):
    saved = _pairs_env(monkeypatch, {
        "AMZN": {"sector": "Consumer Cyclical"},
        "MSFT": {"sector": "Technology"},
        "SPY": {"sector": "Financial Services", "isEtf": True},
    })
    out = sig.pairs_auto(ticker="AMZN", threshold_pct=5.0, top_n=4, market="US")
    assert out["base_sector"] == "Consumer Cyclical"          # GICS 로 접지 않는다
    assert {m["ticker"]: m["sector"] for m in out["matches"]} == {"MSFT": "Technology",
                                                                    "SPY": "Unknown"}
    assert saved["sector_info::AMZN"] == "Consumer Cyclical"


def test_pairs_sector_failure_is_logged_and_not_cached(monkeypatch, key, no_yfinance, caplog):
    saved = _pairs_env(monkeypatch, {
        "AMZN": fmp.FMPRateLimited("429"),
        "MSFT": {"sector": "Technology"},
        "SPY": {"sector": "Financial Services", "isEtf": True},
    })
    with caplog.at_level("WARNING"):
        out = sig.pairs_auto(ticker="AMZN", threshold_pct=5.0, top_n=4, market="US")
    assert out["base_sector"] == "Unknown"
    assert "sector_info::AMZN" not in saved
    assert any("섹터 조회 실패" in r.getMessage() for r in caplog.records)
