"""
미국 종목 재무·뉴스·섹터의 FMP 전환 — 리포트·최적화·브리프·섹터 조회.

FMP 는 yfinance 와 **필드마다 단위가 다르다** (2026-11-22 실측, 같은 날 같은 종목):

    dividendYieldTTM      0.02165 (KO)   yfinance dividendYield 2.19   → ×100
    debtToEquityRatioTTM  1.1136  (KO)   yfinance debtToEquity 107.4   → ×100
    마진·ROE·성장률        분수            분수                           → 그대로

변환은 `report_writer.fmp_fundamentals` 한 곳에서 한다. 여기서는 그 경계를 잰다 —
배당이 퍼센트로 두 번 곱해지면(217%) 또는 안 곱해지면(0.02%) 리포트 논조가 뒤집힌다.

FMP 함수는 전부 대역이다 (네트워크 가드 아래). `FMP_API_KEY` 를 세워야
`price_source.route()` 가 미국 티커를 FMP 로 보낸다 — conftest 가 지운 것을 되살린다.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from backend.services import fmp
from backend.services import portfolio_optimizer as po
from backend.services import report_writer as rw

# 무위험이자율(미 국채 3년 · 국고채 3년)은 바깥 출처다 — 이 파일의 테스트에서는 닫는다
# (출처를 못 받으면 대체값 + `risk_free.source="fallback"`, portfolio_optimizer._risk_free_for).
_REAL_US_TREASURY_3Y = po._us_treasury_3y


@pytest.fixture(autouse=True)
def _offline_risk_free(monkeypatch):
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: None)
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", lambda *a, **kw: {})



# ── 대역 데이터 (KO 실측값을 줄였다) ─────────────────────────────────────────────

def _future(days: int) -> str:
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")


def _past(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")


KO_PROFILE = {"symbol": "KO", "companyName": "The Coca-Cola Company", "price": 96.99,
              "marketCap": 417_241_507_472, "beta": 0.318, "range": "67.27-100.56",
              "currency": "USD", "exchange": "NYSE", "industry": "Beverages - Non-Alcoholic",
              "sector": "Consumer Defensive", "country": "US", "fullTimeEmployees": "65900",
              "isEtf": False, "isFund": False}
KO_RATIOS = {"grossProfitMarginTTM": 0.6232, "operatingProfitMarginTTM": 0.3004,
             "netProfitMarginTTM": 0.2865, "ebitdaMarginTTM": 0.4001,
             "priceToEarningsRatioTTM": 28.53, "priceToBookRatioTTM": 11.17,
             "priceToEarningsGrowthRatioTTM": 2.34, "priceToSalesRatioTTM": 8.17,
             "priceToFreeCashFlowRatioTTM": 29.21, "debtToEquityRatioTTM": 1.1136,
             "currentRatioTTM": 1.377, "quickRatioTTM": 1.194,
             "dividendYieldTTM": 0.02165172, "revenuePerShareTTM": 11.86,
             "netIncomePerShareTTM": 3.40}
KO_KM = {"returnOnEquityTTM": 0.42, "returnOnAssetsTTM": 0.1355, "evToEBITDATTM": 21.8}
KO_QUARTERS = [
    {"date": _past(50),  "fiscalYear": "2026", "period": "Q3", "reportedCurrency": "USD",
     "revenue": 13_380_000_000, "netIncome": 3_700_000_000},
    {"date": _past(141), "fiscalYear": "2026", "period": "Q2", "reportedCurrency": "USD",
     "revenue": 13_380_000_000, "netIncome": 3_800_000_000},
    {"date": _past(232), "fiscalYear": "2026", "period": "Q1", "reportedCurrency": "USD",
     "revenue": 12_472_000_000, "netIncome": 3_300_000_000},
    {"date": _past(325), "fiscalYear": "2025", "period": "Q4", "reportedCurrency": "USD",
     "revenue": 11_822_000_000, "netIncome": 2_300_000_000},
    {"date": _past(415), "fiscalYear": "2025", "period": "Q3", "reportedCurrency": "USD",
     "revenue": 12_455_000_000, "netIncome": 3_400_000_000},
]
KO_ANNUAL = [
    {"date": "2025-12-31", "fiscalYear": "2025", "reportedCurrency": "USD",
     "revenue": 47_941_000_000, "grossProfit": 29_544_000_000,
     "operatingIncome": 13_762_000_000, "netIncome": 13_107_000_000},
]
KO_PTC = {"targetHigh": 112, "targetLow": 86, "targetConsensus": 98.31, "targetMedian": 99}
KO_GRADES = {"strongBuy": 0, "buy": 29, "hold": 16, "sell": 3, "strongSell": 0, "consensus": "Buy"}
KO_ESTIMATES = [   # FMP 는 최신 연도부터 준다
    {"date": _future(770), "epsAvg": 3.78, "numAnalystsEps": 8},
    {"date": _future(405), "epsAvg": 3.53, "numAnalystsEps": 15},   # ← forward (6개월 넘게 남은 첫 해)
    {"date": _future(40),  "epsAvg": 3.35, "numAnalystsEps": 14},   # 곧 끝나는 해 — trailing 에 가깝다
    {"date": _past(325),   "epsAvg": 3.00, "numAnalystsEps": 12},
]


@pytest.fixture
def fmp_on(monkeypatch):
    """FMP 경로를 켜고 FMP 함수를 KO 대역으로 바꾼다. 호출을 기록한다."""
    monkeypatch.setenv("FMP_API_KEY", "test")
    calls: list[str] = []

    def rec(name, value):
        def f(*a, **kw):
            calls.append(name)
            v = value(*a, **kw) if callable(value) else value
            if isinstance(v, Exception):
                raise v
            return json.loads(json.dumps(v))       # 호출자가 고쳐 써도 원본은 그대로
        return f

    monkeypatch.setattr(fmp, "profile", rec("profile", KO_PROFILE))
    monkeypatch.setattr(fmp, "ratios_ttm", rec("ratios", KO_RATIOS))
    monkeypatch.setattr(fmp, "key_metrics_ttm", rec("key_metrics", KO_KM))
    monkeypatch.setattr(fmp, "income_statement",
                        rec("income", lambda sym, period="annual", limit=3:
                            KO_QUARTERS if period == "quarter" else KO_ANNUAL))
    monkeypatch.setattr(fmp, "price_target_consensus", rec("ptc", KO_PTC))
    monkeypatch.setattr(fmp, "grades_consensus", rec("grades", KO_GRADES))
    monkeypatch.setattr(fmp, "analyst_estimates", rec("estimates", KO_ESTIMATES))

    def no_yf(*a, **kw):
        raise AssertionError("FMP 경로인데 yfinance 를 불렀다")
    monkeypatch.setattr("yfinance.Ticker", no_yf)
    return calls


# ── 단위 변환 ─────────────────────────────────────────────────────────────────

def test_units_are_converted_to_the_yfinance_convention(fmp_on):
    info = rw.fmp_fundamentals("KO", annual=True)

    assert info["dividendYield"] == pytest.approx(2.165172), (
        "FMP dividendYieldTTM is a fraction (0.02165); the yfinance convention every "
        "consumer formats is percent (2.19). (배당수익률 단위)")
    assert info["debtToEquity"] == pytest.approx(111.36), "D/E 는 yfinance 처럼 퍼센트여야 한다"
    # 분수인 필드는 그대로 — 크기로 단위를 추측하지 않는다
    assert info["grossMargins"] == pytest.approx(0.6232)
    assert info["profitMargins"] == pytest.approx(0.2865)
    assert info["returnOnEquity"] == pytest.approx(0.42)
    # 분기 YoY: 최근 분기(FY2026 Q3) ÷ 1년 전 같은 분기(FY2025 Q3)
    assert info["revenueGrowth"] == pytest.approx(13_380 / 12_455 - 1)
    assert info["earningsGrowth"] == pytest.approx(3_700 / 3_400 - 1)
    assert info["growthQuarter"] == "FY2026 Q3"
    # TTM 매출 = 최근 4분기 합
    assert info["totalRevenue"] == pytest.approx(13_380e6 + 13_380e6 + 12_472e6 + 11_822e6)
    # forward = 회계연도 말이 6개월 넘게 남은 첫 해
    assert info["forwardEps"] == pytest.approx(3.53)
    assert info["forwardPE"] == pytest.approx(96.99 / 3.53)
    assert info["fiftyTwoWeekLow"] == pytest.approx(67.27)
    assert info["fiftyTwoWeekHigh"] == pytest.approx(100.56)
    assert info["targetMeanPrice"] == pytest.approx(98.31)
    assert info["numberOfAnalystOpinions"] == 48
    assert info["recommendationKey"] == "buy"
    assert info["fullTimeEmployees"] == 65900
    assert info["annual_data"]["2025"]["total_revenue"] == pytest.approx(47_941e6)
    assert info["_missing"] == []


def test_strong_buy_label_takes_the_yfinance_key_shape(fmp_on, monkeypatch):
    monkeypatch.setattr(fmp, "grades_consensus",
                        lambda s: {**KO_GRADES, "consensus": "Strong Buy"})
    assert rw.fmp_fundamentals("KO")["recommendationKey"] == "strong_buy"


def test_forward_estimate_skips_a_fiscal_year_about_to_end():
    today = datetime(2026, 11, 22)
    est = [{"date": "2027-12-31", "epsAvg": 3.53}, {"date": "2026-12-31", "epsAvg": 3.35}]
    assert rw._forward_estimate(est, today)["eps"] == 3.53
    # 9월 결산 — FY2027(2027-09)이 10개월 남았다
    est = [{"date": "2027-09-26", "epsAvg": 9.44}, {"date": "2026-09-26", "epsAvg": 8.84}]
    assert rw._forward_estimate(est, today)["eps"] == 9.44
    assert rw._forward_estimate([], today) is None


def test_adr_forward_pe_is_left_empty_when_currencies_differ(fmp_on, monkeypatch):
    """TSM: 주가는 USD, 추정 EPS 는 TWD(보통주 1주). 나누면 숫자는 나오지만 뜻이 없다."""
    monkeypatch.setattr(fmp, "income_statement",
                        lambda sym, period="annual", limit=3:
                        [{**q, "reportedCurrency": "TWD"} for q in KO_QUARTERS])
    info = rw.fmp_fundamentals("KO")
    assert info["currency"] == "USD" and info["financialCurrency"] == "TWD"
    assert info["forwardPE"] is None


def test_a_failing_endpoint_is_named_not_zeroed(fmp_on, monkeypatch):
    def boom(*a, **kw):
        raise fmp.FMPRateLimited("429")
    monkeypatch.setattr(fmp, "price_target_consensus", boom)
    info = rw.fmp_fundamentals("KO")
    assert info["targetMeanPrice"] is None, "모르는 목표가를 0 으로 채우면 '상승여력 -100%' 가 된다"
    assert info["_missing"] == ["price-target-consensus"]


def test_an_etf_gets_no_sector(fmp_on, monkeypatch):
    """FMP 는 SPY 에 'Financial Services' 를 붙인다 (실측) — 운용사의 업종이다."""
    monkeypatch.setattr(fmp, "profile", lambda s: {**KO_PROFILE, "isEtf": True,
                                                   "sector": "Financial Services"})
    info = rw.fmp_fundamentals("SPY", analysts=False, metrics=False)
    assert info["sector"] is None and info["industry"] is None


# ── 종목 리포트 텍스트 ────────────────────────────────────────────────────────

def test_equity_report_block_reads_fmp_with_the_same_lines(fmp_on, monkeypatch):
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")
    name, text, raw = rw.gather_equity_yfinance("KO", "US")

    assert name == "The Coca-Cola Company"
    assert "FMP 실제 데이터" in text and raw["source"] == "FMP"
    assert "배당수익률: 2.17%" in text, text          # 2.165 → 퍼센트 그대로
    assert "현재주가: $96.99 [A]" in text
    assert "매출성장률 (최근 분기 YoY, FY2026 Q3): 7.4% [A]" in text
    assert "Forward P/E (FY" in text and "[E]" in text
    assert "애널리스트 평균목표주가: $98.31 [E]" in text
    # 투자의견 건수를 애널리스트 수로 적지 않는다
    assert "투자의견 분포 (FMP 집계 48건)" in text
    assert "커버리지 애널리스트" not in text
    assert "컨센서스 의견: BUY" in text
    assert "【연간 실적 (최근 3개년, FMP) · 표기 통화 USD】" in text
    assert "수집 실패 항목" not in text


def test_equity_report_names_what_it_could_not_fetch(fmp_on, monkeypatch):
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")

    def boom(*a, **kw):
        raise fmp.FMPError("down")
    monkeypatch.setattr(fmp, "grades_consensus", boom)
    _, text, _ = rw.gather_equity_yfinance("KO", "US")
    assert "수집 실패 항목: grades-consensus" in text


def test_adr_eps_is_written_in_the_statement_currency(fmp_on, monkeypatch):
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")
    monkeypatch.setattr(fmp, "income_statement",
                        lambda sym, period="annual", limit=3:
                        [{**q, "reportedCurrency": "TWD"} for q in
                         (KO_QUARTERS if period == "quarter" else KO_ANNUAL)])
    _, text, _ = rw.gather_equity_yfinance("KO", "US")
    assert "EPS (TTM, 보통주 1주 · 재무제표 통화): TWD 3.40 [A]" in text
    assert "연매출 (TTM): TWD " in text
    assert "Forward P/E" not in text


def test_without_a_key_the_report_stays_on_yfinance(monkeypatch):
    """키가 없으면(테스트 기본) 예전 경로 그대로 — FMP 를 한 번도 부르지 않는다."""
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")

    def no_fmp(*a, **kw):
        raise AssertionError("키가 없는데 FMP 를 불렀다")
    monkeypatch.setattr(fmp, "profile", no_fmp)

    class _T:
        info = {"longName": "Apple Inc.", "currency": "USD", "currentPrice": 231.45,
                "dividendYield": 0.34}
        financials = None
    monkeypatch.setattr(rw.yf, "Ticker", lambda t: _T())
    _, text, raw = rw.gather_equity_yfinance("AAPL", "US")
    assert raw["source"] == "yfinance" and "yfinance 실제 데이터" in text
    assert "배당수익률: 0.34%" in text


# ── 최적화 ────────────────────────────────────────────────────────────────────

def test_optimizer_period_never_exceeds_the_five_years_the_db_keeps():
    from backend.services.price_source import RETENTION_YEARS

    assert po._select_data_period(0.25) == "2y"
    assert po._select_data_period(1.0) == "3y"
    for years in (2.0, 3.0, 5.0, 10.0, 30.0):
        got = po._select_data_period(years)
        assert got == f"{RETENTION_YEARS}y", f"{years}년 → {got}: DB 는 {RETENTION_YEARS}년만 둔다"


def test_optimizer_prompt_has_no_short_interest(monkeypatch):
    f = {"short_pct_float": 22.0, "short_ratio": 4.1, "beta": 1.2, "debt_to_equity": 80.0}
    section = po._build_ticker_section("AAPL", {}, f, "US")
    assert "공매도" not in section, section

    sent: list[str] = []
    monkeypatch.setattr("backend.services.perplexity.search",
                        lambda prompt, **kw: (sent.append(prompt), "{}")[1])
    po._generate_ai_views(["AAPL"], {}, {"AAPL": f}, "", 1.0, "US")
    assert sent and "공매도" not in sent[0], "옛 지침 '공매도 비율 > 15% → Bearish' 가 남았다"
    # 지침 번호가 비지 않는다 (1..9)
    import re
    nums = [int(n) for n in re.findall(r"^(\d+)\. ", sent[0].split("━━━ 분석 지침 ━━━")[1]
                                       .split("━━━ 편향 방지 ━━━")[0], flags=re.M)]
    assert nums == list(range(1, len(nums) + 1)), nums


def test_optimizer_fundamentals_from_fmp_keep_prompt_units(fmp_on, monkeypatch):
    store: dict = {}      # 키 → (값, ttl)
    monkeypatch.setattr("backend.db.market_cache.get_common",
                        lambda k: store[k][0] if k in store else None)
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda k, v, ttl_seconds=3600: store.__setitem__(k, (v, ttl_seconds)))

    got = po._gather_fundamentals(["KO"])["KO"]
    assert got["div_yield_pct"] == pytest.approx(2.17)
    assert got["debt_to_equity"] == pytest.approx(111.36)
    assert got["rev_growth_yoy"] == pytest.approx(7.4)
    assert got["roe"] == pytest.approx(42.0)
    assert "short_pct_float" not in got and "short_ratio" not in got
    assert got["analyst_count_kind"] == "grades"

    section = po._build_ticker_section("KO", {}, got, "US")
    assert "D/E 111.4%" in section
    assert "투자의견 48건" in section and "명 커버" not in section

    # 12시간 캐시 — 두 번째는 FMP 를 부르지 않는다
    n = len(fmp_on)
    po._gather_fundamentals(["KO"])
    assert len(fmp_on) == n, f"cached fundamentals re-called FMP: {fmp_on[n:]}"
    (_, ttl), = store.values()
    assert ttl == po._FUND_CACHE_TTL


def test_partial_fmp_fundamentals_are_cached_briefly(fmp_on, monkeypatch):
    store: dict = {}
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: None)
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda k, v, ttl_seconds=3600: store.__setitem__(k, ttl_seconds))

    def boom(*a, **kw):
        raise fmp.FMPRateLimited("429")
    monkeypatch.setattr(fmp, "analyst_estimates", boom)
    po._gather_fundamentals(["KO"])
    assert list(store.values()) == [po._FUND_CACHE_TTL_PARTIAL]


def test_missing_market_cap_is_none_not_zero():
    got = po._fundamentals_from_info({})
    assert got["market_cap_b"] is None and got["free_cashflow_b"] is None


def test_optimizer_does_not_fetch_fundamentals_for_tickers_with_stored_views(monkeypatch):
    """펀더멘털은 AI 뷰 프롬프트에만 쓰인다. 저장된 뷰가 있는 종목은 받지 않는다."""
    import numpy as np
    tickers = ["AAA", "BBB", "CCC"]
    idx = pd.bdate_range("2025-06-02", periods=200)
    rng = np.random.default_rng(1)
    frame = pd.DataFrame({t: 100 * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx))))
                          for t in tickers}, index=idx)
    stored = {"AAA": {"expected_return": 0.05, "confidence": 0.5,
                      "sentiment": "Neutral", "key_driver": "저장된 뷰"}}
    asked: list[list[str]] = []

    monkeypatch.setattr("backend.db.ai_view_cache.get_ai_views", lambda m, h, t: dict(stored))
    monkeypatch.setattr("backend.db.ai_view_cache.save_ai_views", lambda m, h, v: None)
    monkeypatch.setattr(po, "_fetch_prices", lambda t, period="1y": frame[t])
    monkeypatch.setattr(po, "_fetch_benchmark", lambda t, p: frame["AAA"])
    monkeypatch.setattr(po, "_gather_fundamentals",
                        lambda t: (asked.append(list(t)), {x: {} for x in t})[1])
    monkeypatch.setattr("backend.services.perplexity.search", lambda prompt, **kw: "{}")
    monkeypatch.setattr(po, "_run_pypfopt", lambda *a, **kw: {
        k: None for k in ("optimizations", "effective_target_return", "posterior_returns",
                          "posterior_source", "historical_returns", "frontier",
                          "frontier_complete", "frontier_points", "frontier_requested",
                          "frontier_reason", "correlation")})

    result = po.run_ai_optimization(tickers, holding_period_years=1.0)
    assert asked == [["BBB", "CCC"]], asked
    assert set(result["fundamentals"]) == {"BBB", "CCC"}
    assert result["data_period"] == "3y"


# ── 섹터 ──────────────────────────────────────────────────────────────────────

def test_sector_lookup_uses_fmp_and_caches_hits_only(fmp_on, monkeypatch):
    from backend.services import sector_lookup as sl
    store: dict = {}
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: store.get(k))
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda k, v, ttl_seconds=3600: store.__setitem__(k, v))

    assert sl._fetch_one("KO") == "Consumer Staples"         # GICS 로 접힌다
    n = fmp_on.count("profile")
    assert sl._fetch_one("KO") == "Consumer Staples"
    assert fmp_on.count("profile") == n, "섹터 캐시가 안 걸렸다"

    monkeypatch.setattr(fmp, "profile", lambda s: {**KO_PROFILE, "isEtf": True})
    assert sl._fetch_one("SPY") is None
    assert "ticker_sector:SPY" not in store, "못 찾은 섹터를 캐시하면 7일 동안 미분류로 굳는다"


# ── 뉴스 ──────────────────────────────────────────────────────────────────────

def test_brief_news_reads_fmp_with_the_same_shape(monkeypatch):
    from zoneinfo import ZoneInfo
    from backend.services import daily_report as dr
    monkeypatch.setenv("FMP_API_KEY", "test")
    et = ZoneInfo("America/New_York")
    now_et = datetime.now(timezone.utc).astimezone(et)
    fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")
    rows = [
        {"symbol": "AAPL", "publishedDate": fmt(now_et - timedelta(hours=1)),
         "publisher": "Reuters", "title": "Apple unveils new chip", "url": "https://x/1"},
        {"symbol": "AAPL", "publishedDate": fmt(now_et - timedelta(hours=2)),
         "publisher": "Defense World", "title": "Apple Inc. $AAPL Holdings Trimmed by Some LLC",
         "url": "https://x/2"},
        {"symbol": "AAPL", "publishedDate": fmt(now_et - timedelta(hours=100)),
         "publisher": "CNBC", "title": "Old Apple story", "url": "https://x/3"},
    ]
    seen: list = []
    monkeypatch.setattr(fmp, "stock_news", lambda syms, limit=20: (seen.append(syms), rows)[1])
    monkeypatch.setattr(dr.yf, "Search", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("FMP 경로인데 야후 검색을 불렀다")))

    out = dr._fetch_yf_news("AAPL", max_items=5)
    assert seen == [["AAPL"]]
    assert [n["title"] for n in out] == ["Apple unveils new chip"], out
    n = out[0]
    assert set(n) == {"title", "publisher", "time", "link", "_ts"}
    assert n["publisher"] == "Reuters" and n["link"] == "https://x/1"
    assert abs(n["_ts"] - (datetime.now(timezone.utc).timestamp() - 3600)) < 120


def test_brief_news_failure_is_empty_and_logged(monkeypatch, caplog):
    import logging
    from backend.services import daily_report as dr
    monkeypatch.setenv("FMP_API_KEY", "test")

    def boom(*a, **kw):
        raise fmp.FMPError("down")
    monkeypatch.setattr(fmp, "stock_news", boom)
    with caplog.at_level(logging.WARNING):
        assert dr._fetch_yf_news("AAPL") == []
    assert any("FMP 뉴스 조회 실패" in r.getMessage() for r in caplog.records)


# ── 시장 지표 폴백 ─────────────────────────────────────────────────────────────

def test_market_block_fallback_goes_through_price_source(monkeypatch):
    from unittest import mock
    from backend.services import ai_analysis
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=3)
    frame = pd.DataFrame({"^GSPC": [6000.0, 6050.0, 6100.0], "^IXIC": [20000.0, 20100.0, 20200.0],
                          "^KS11": [2500.0, 2510.0, 2520.0]}, index=idx)
    asked: list = []
    with mock.patch("backend.db.is_available", return_value=False), \
         mock.patch("backend.services.price_source.download_close",
                    side_effect=lambda t, p: (asked.append((list(t), p)), frame)[1]), \
         mock.patch("yfinance.download", side_effect=AssertionError("yf.download 직접 호출")), \
         mock.patch("backend.services.live_quotes.get_quotes", return_value={}), \
         mock.patch("backend.services.market_data.volatility_index",
                    return_value={"value": None, "change_pct": None, "as_of": None}), \
         mock.patch.object(ai_analysis, "build_macro_block", return_value=""):
        text = ai_analysis.gather_yfinance_market_data("US")
    assert asked and asked[0][1] == "5d" and "^GSPC" in asked[0][0]
    assert "6,100" in text, text
