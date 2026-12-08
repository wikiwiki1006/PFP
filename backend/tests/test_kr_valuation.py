"""
한국 종목 P/E·PBR·배당 — 공시(Open DART 재무·배당 + 공공데이터포털 주식수)로 만들고, 실패하면
시총 ÷ TTM 순이익 (services/kr_valuation). 2026-12-08 에 네이버 integration(비공식)에서 옮겼다.

증상(2026-11-27 운영 보고): 한국 종목을 검색하면 종목 상세의 P/E 가 언제나 N/A.
원인: yfinance 가 한국 종목에는 `trailingPE` 키를 아예 주지 않는다. 대신 주는 `forwardPE`(삼성 2.32)·
`pegRatio`(0.14)는 엉터리라 퀀트 밸류 점수가 거의 만점이 됐다.

바깥 네트워크는 부르지 않는다 — DART 응답은 문서(fnlttSinglAcntAll·alotMatter) 필드 이름 그대로 만든 대역이다.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

import pandas as pd
import pytest

from backend.services import datagokr, opendart
from backend.services import kr_valuation as kv
from backend.services import market_calendar as mcal
from backend.services import shared_cache as sc

# ── 대역: 삼성전자 모양의 공시 (숫자는 계산하기 쉽게 고른 것) ─────────────────────
#
# 손익(IS) 분기 보고서: thstrm_amount = 그 분기 3개월, thstrm_add_amount = 누적, frmtrm_q_amount = 전년 같은 분기,
# frmtrm_add_amount = 전년 같은 기간 누적. 현금흐름(CF)은 누적만 (thstrm_amount / frmtrm_amount).
# 사업보고서: thstrm / frmtrm / bfefrmtrm = 당기 / 전기 / 전전기.
#
#   TTM 매출   = 28,000,000 + 33,000,000 − 24,000,000 = 37,000,000
#   TTM 지배순이익 = 20,000,000 + 24,000,000 − 17,500,000 = 26,500,000
#   시가총액   = 보통 220,000,000 + 우선 45,000,000 = 265,000,000  → P/E 10 · PBR 265/400 = 0.6625

CORP = "00126380"


def _r(sj, aid, nm, **amts):
    row = {"sj_div": sj, "account_id": aid, "account_nm": nm, "currency": "KRW"}
    row.update({k: f"{v:,}" if isinstance(v, int) else v for k, v in amts.items()})
    return row


def _fs_rows_q3_2026():
    return [
        _r("IS", "ifrs-full_Revenue", "매출액", thstrm_amount=10_000_000, thstrm_add_amount=28_000_000,
           frmtrm_q_amount=8_000_000, frmtrm_add_amount=24_000_000),
        _r("IS", "ifrs-full_GrossProfit", "매출총이익", thstrm_amount=4_000_000, thstrm_add_amount=11_200_000,
           frmtrm_q_amount=3_200_000, frmtrm_add_amount=9_600_000),
        _r("IS", "dart_OperatingIncomeLoss", "영업이익", thstrm_amount=2_000_000, thstrm_add_amount=5_600_000,
           frmtrm_q_amount=1_600_000, frmtrm_add_amount=4_800_000),
        _r("IS", "ifrs-full_ProfitLoss", "분기순이익", thstrm_amount=7_500_000, thstrm_add_amount=21_000_000,
           frmtrm_q_amount=6_300_000, frmtrm_add_amount=18_000_000),
        _r("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업의 소유주에게 귀속되는 분기순이익",
           thstrm_amount=7_000_000, thstrm_add_amount=20_000_000, frmtrm_q_amount=6_000_000,
           frmtrm_add_amount=17_500_000),
        _r("IS", "ifrs-full_BasicEarningsLossPerShare", "기본주당이익", thstrm_amount=1_200,
           thstrm_add_amount=4_000, frmtrm_add_amount=3_500),
        _r("BS", "ifrs-full_CurrentAssets", "유동자산", thstrm_amount=300_000_000),
        _r("BS", "ifrs-full_Inventories", "재고자산", thstrm_amount=60_000_000),
        _r("BS", "ifrs-full_Assets", "자산총계", thstrm_amount=800_000_000),
        _r("BS", "ifrs-full_CurrentLiabilities", "유동부채", thstrm_amount=150_000_000),
        _r("BS", "ifrs-full_EquityAttributableToOwnersOfParent", "지배기업 소유주지분", thstrm_amount=400_000_000),
        _r("BS", "ifrs-full_Equity", "자본총계", thstrm_amount=420_000_000),
        _r("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름",
           thstrm_amount=30_000_000, frmtrm_amount=25_000_000),
        _r("CF", "ifrs-full_PurchaseOfPropertyPlantAndEquipment", "유형자산의 취득",
           thstrm_amount="(12,000,000)", frmtrm_amount="(10,000,000)"),
    ]


def _fs_rows_fy_2025():
    return [
        _r("IS", "ifrs-full_Revenue", "매출액", thstrm_amount=33_000_000, frmtrm_amount=30_000_000,
           bfefrmtrm_amount=27_000_000),
        _r("IS", "ifrs-full_GrossProfit", "매출총이익", thstrm_amount=13_200_000, frmtrm_amount=12_000_000),
        _r("IS", "dart_OperatingIncomeLoss", "영업이익", thstrm_amount=6_600_000, frmtrm_amount=6_000_000,
           bfefrmtrm_amount=5_000_000),
        _r("IS", "ifrs-full_ProfitLoss", "당기순이익", thstrm_amount=25_000_000, frmtrm_amount=22_000_000),
        _r("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업 소유주지분",
           thstrm_amount=24_000_000, frmtrm_amount=21_000_000, bfefrmtrm_amount=18_000_000),
        _r("IS", "ifrs-full_BasicEarningsLossPerShare", "기본주당이익", thstrm_amount=5_000),
        _r("BS", "ifrs-full_EquityAttributableToOwnersOfParent", "지배기업 소유주지분", thstrm_amount=380_000_000),
        _r("CF", "ifrs-full_CashFlowsFromUsedInOperatingActivities", "영업활동현금흐름", thstrm_amount=40_000_000),
        _r("CF", "ifrs-full_PurchaseOfPropertyPlantAndEquipment", "유형자산의 취득", thstrm_amount="(15,000,000)"),
    ]


def _fs_rows_q3_2025():
    """2025 3분기보고서 — 2025 사업보고서가 최신일 때 4분기(연간 − 3분기 누적)를 만드는 데 쓴다."""
    return [
        _r("IS", "ifrs-full_Revenue", "매출액", thstrm_amount=8_000_000, thstrm_add_amount=24_000_000,
           frmtrm_q_amount=7_000_000, frmtrm_add_amount=22_000_000),
        _r("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업 소유주지분",
           thstrm_amount=6_000_000, thstrm_add_amount=17_500_000, frmtrm_q_amount=5_000_000,
           frmtrm_add_amount=15_000_000),
    ]


def _div_rows_2025(dps="1,100", total="9,800,000"):
    return [
        {"se": "주당액면가액(원)", "stock_knd": "", "thstrm": "100"},
        {"se": "현금배당금총액(백만원)", "stock_knd": "", "thstrm": total},
        {"se": "주당 현금배당금(원)", "stock_knd": "우선주", "thstrm": "1,101"},
        {"se": "주당 현금배당금(원)", "stock_knd": "보통주", "thstrm": dps},
    ]


# 주식시세 (전 영업일) — 보통주 4,000주 + 우선주 1,000주 → BPS = 400,000,000 / 5,000 = 80,000
_TABLE = {"basDt": "20261207", "rows": {
    "005930.KS": {"name": "삼성전자", "mcap": 220_000_000.0, "close": 55_000.0, "shares": 4_000.0},
    "005935.KS": {"name": "삼성전자우", "mcap": 45_000_000.0, "close": 45_000.0, "shares": 1_000.0},
    "000660.KS": {"name": "SK하이닉스", "mcap": 1.0, "close": 1.0, "shares": 1.0},
}}
_CODES = ("005930", "000660", "247540", "373220", "069500", "123450")


@pytest.fixture
def dart(monkeypatch):
    """Open DART 대역. state['fs'][(year, reprt, fs_div)] · state['div'][year] 를 고쳐 쓴다.
    state['calls'] 에 (endpoint, params) 가 쌓인다. state['fail'] 을 예외로 두면 연결 실패."""
    monkeypatch.setenv("DART_API_KEY", "d" * 40)
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 12, 8, 10, 0, tzinfo=mcal.KST))
    monkeypatch.setattr(opendart, "corp_codes", lambda: {"005930": CORP, "000660": "00164779"})
    monkeypatch.setattr(datagokr, "stock_table", lambda **k: _TABLE)
    state = {"calls": [], "fail": None,
             "fs": {(2026, "11014", "CFS"): _fs_rows_q3_2026(), (2025, "11011", "CFS"): _fs_rows_fy_2025()},
             "div": {2025: _div_rows_2025()}}

    def fake_get(url, params, timeout=None):
        assert params["crtfc_key"] == "d" * 40
        ep = url.rsplit("/", 1)[-1].split(".")[0]
        state["calls"].append((ep, {k: v for k, v in params.items() if k != "crtfc_key"}))
        if state["fail"] is not None:
            raise state["fail"]
        rows = None
        if ep == "fnlttSinglAcntAll":
            rows = state["fs"].get((int(params["bsns_year"]), params["reprt_code"], params["fs_div"]))
        elif ep == "alotMatter":
            rows = state["div"].get(int(params["bsns_year"]))
        if rows is None:
            return json.dumps({"status": "013", "message": "조회된 데이타가 없습니다."}).encode()
        return json.dumps({"status": "000", "message": "정상", "list": rows}).encode()

    monkeypatch.setattr(opendart, "_http_get", fake_get)
    for code in _CODES:
        sc.forget(kv._cache_key(code))
    yield state
    for code in _CODES:
        sc.forget(kv._cache_key(code))


# 야후 info 의 실측 모양 (2026-11-27, 005930.KS) — trailingPE 키가 없다. 실시간가는 빼 둔다(표 가격으로 잰다).
_YAHOO_SAMSUNG = {
    "longName": "Samsung Electronics Co., Ltd.", "currency": "KRW", "financialCurrency": "KRW",
    "marketCap": 1166286155415552,
    "netIncomeToCommon": 212870843334656, "forwardPE": 2.3189611, "pegRatio": 0.14,
    "trailingPegRatio": 0.0836, "returnOnEquity": 0.41577, "profitMargins": 0.35808998,
    "dividendYield": 10.05,
}


# ── 문자열 파싱 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, want", [
    ("5.64배", 5.64), ("31,809원", 31809.0), ("-66.99배", -66.99), ("3.45%", 3.45),
    ("N/A", None), ("-", None), ("", None), (None, None), ("1,049조 4,070억", None),
])
def test_parse_number(text, want):
    assert kv.parse_number(text) == want


@pytest.mark.parametrize("text, want", [
    ("9,000", 9000.0), ("-1,234", -1234.0), ("(1,234)", -1234.0), ("-", None), ("", None), (None, None),
])
def test_dart_amounts(text, want):
    assert opendart.to_amount(text) == want


# ── 보고서 고르기 · TTM ──────────────────────────────────────────────────────

def test_report_candidates_are_newest_ended_periods():
    from datetime import date
    assert kv.report_candidates(date(2026, 12, 8)) == [
        (2026, "11014"), (2026, "11012"), (2026, "11013"), (2025, "11011")]
    # 3월 초 — 작년 사업보고서는 아직 기한 전일 수 있다(013 이면 다음 후보로)
    assert kv.report_candidates(date(2026, 3, 1))[:2] == [(2025, "11011"), (2025, "11014")]


def test_fundamentals_ttm_from_q3_plus_prior_year(dart):
    f = kv.fetch_official_fundamentals("005930")
    assert f["eps_ttm"] == 4000 + 5000 - 3500 and f["eps_basis"] == "TTM"
    assert f["ni_ttm"] == 20_000_000 + 24_000_000 - 17_500_000 and f["ni_basis"] == "TTM"
    assert f["revenue_ttm"] == 37_000_000 and f["ttm_basis"] == "TTM"
    assert f["operating_income_ttm"] == 5_600_000 + 6_600_000 - 4_800_000
    assert f["ni_total_ttm"] == 21_000_000 + 25_000_000 - 18_000_000, "비지배 포함 당기순이익 (ROA 용)"
    # 현금흐름표는 분기 보고서에도 누적만 있다 — thstrm_amount 가 누적
    assert f["ocf_ttm"] == 30_000_000 + 40_000_000 - 25_000_000
    assert f["capex_ttm"] == -12_000_000 - 15_000_000 + 10_000_000
    # 최근 분기(3개월) vs 전년 같은 분기
    assert (f["quarter"], f["revenue_q"], f["revenue_q_prev"]) == ("2026Q3", 10_000_000, 8_000_000)
    assert (f["ni_q"], f["ni_q_prev"]) == (7_000_000, 6_000_000)
    # 3개년 연간 실적은 직전 사업보고서 한 건의 당기·전기·전전기
    assert f["annual"]["2025"] == {"total_revenue": 33_000_000, "gross_profit": 13_200_000,
                                   "operating_income": 6_600_000, "net_income": 24_000_000}
    assert f["annual"]["2023"]["gross_profit"] is None and f["annual"]["2023"]["total_revenue"] == 27_000_000
    assert f["settled"] is True, "가장 최근에 끝난 기간(3분기)의 보고서까지 받았다 → 7일 캐시"
    assert f["equity"] == 400_000_000, "지배기업 소유주지분 (자본총계 아님)"
    assert f["asOf"] == "2026.09." and f["fs_div"] == "CFS"
    assert f["dps"] == 1100.0 and f["dps_year"] == 2025, "보통주 배당금 (우선주 행이 먼저 와도)"


def test_consolidated_missing_uses_separate_statements(dart):
    dart["fs"] = {(2026, "11014", "OFS"): _fs_rows_q3_2026(), (2025, "11011", "OFS"): _fs_rows_fy_2025()}
    f = kv.fetch_official_fundamentals("005930")
    assert f["fs_div"] == "OFS" and f["eps_ttm"] == 5500 and f["revenue_ttm"] == 37_000_000


def test_without_prior_annual_report_the_basis_is_not_called_ttm(dart):
    del dart["fs"][(2025, "11011", "CFS")]
    f = kv.fetch_official_fundamentals("005930")
    assert f["eps_ttm"] is None and f["eps_basis"] is None, "누적 3분기만으로 TTM 이라 하지 않는다"
    assert f["revenue_ttm"] is None and f["annual"] == {}


def test_late_filer_falls_back_to_an_older_report(dart):
    dart["fs"] = {(2026, "11012", "CFS"): _fs_rows_q3_2026(), (2025, "11011", "CFS"): _fs_rows_fy_2025()}
    f = kv.fetch_official_fundamentals("005930")
    assert f["asOf"] == "2026.06." and f["quarter"] == "2026Q2"
    assert f["settled"] is False, "3분기보고서가 아직 올 수 있다 → 24시간 캐시"
    assert kv._fund_ttl(f) == kv._TTL and kv._fund_ttl({**f, "settled": True}) == kv._TTL_SETTLED


def test_no_dividend_is_a_disclosed_zero_but_unreadable_is_unknown(dart):
    dart["div"] = {2025: _div_rows_2025(dps="-", total="-")}
    assert kv.fetch_official_fundamentals("005930")["dps"] == 0.0
    dart["div"] = {2025: _div_rows_2025(dps="-", total="9,800,000")}
    assert kv.fetch_official_fundamentals("005930")["dps"] is None, "총액은 있는데 주당 '-' — 모름"
    dart["div"] = {}
    assert kv.fetch_official_fundamentals("005930")["dps"] is None


def test_preferred_share_eps_row_is_not_used():
    rows = [{"sj_div": "IS", "account_id": "ifrs-full_BasicEarningsLossPerShare", "account_nm": "우선주 기본주당이익",
             "thstrm_amount": "9"},
            {"sj_div": "IS", "account_id": "ifrs-full_BasicEarningsLossPerShare", "account_nm": "보통주 기본주당이익",
             "thstrm_amount": "7"}]
    assert kv._pick_eps(rows)["thstrm_amount"] == "7"


# ── 배수 ─────────────────────────────────────────────────────────────────────

def test_ratios_from_disclosures_and_the_market_cap(dart):
    v = kv.fetch_kr_valuation("005930.KS")
    assert v["marketCap"] == 265_000_000, "보통주 + 우선주 시가총액 (공공데이터포털)"
    assert v["trailingPE"] == pytest.approx(265_000_000 / 26_500_000), "시가총액 ÷ TTM 지배주주 순이익"
    assert v["trailingEps"] == 5500, "EPS 는 공시 값 그대로 (표시용)"
    assert v["bookValue"] == 80_000 and v["priceToBook"] == pytest.approx(265_000_000 / 400_000_000)
    assert v["dividendYieldPct"] == pytest.approx(2.0)
    assert v["forwardPE"] is None and v["forwardEps"] is None, "컨센서스는 공시가 아니다"
    assert v["isStock"] is True and v["priceAsOf"] == "20261207"


def test_loss_maker_has_no_pe_but_keeps_eps():
    fund = {"is_stock": True, "eps_ttm": -300.0, "ni_ttm": -1.0, "equity": -5.0, "dps": None}
    out = kv.ratios(fund, 10_000.0, 100.0)
    assert out["trailingPE"] is None and out["trailingEps"] == -300.0
    assert out["priceToBook"] is None and out["bookValue"] == -0.05, "자본잠식 — 배수 없음"


def test_without_a_price_nothing_is_divided():
    fund = {"is_stock": True, "eps_ttm": 100.0, "ni_ttm": 1.0, "equity": 1.0, "dps": 10.0}
    out = kv.ratios(fund, None, None)
    assert out["trailingPE"] is None and out["dividendYieldPct"] is None and out["bookValue"] is None


def test_etf_is_not_applicable_not_a_failure(dart, monkeypatch):
    monkeypatch.setattr("backend.services.korea_universe.is_fund", lambda t, _lookup=None: t == "069500.KS")
    v = kv.fetch_kr_valuation("069500.KS")
    assert v is not None and v["isStock"] is False and v["trailingPE"] is None


def test_unknown_company_without_corp_code_is_a_failure(dart, monkeypatch):
    monkeypatch.setattr("backend.services.korea_universe.is_fund", lambda t, _lookup=None: False)
    assert kv.fetch_kr_valuation("123450.KQ") is None


# ── 적용 ──────────────────────────────────────────────────────────────────────

def test_kr_info_gets_disclosed_values_and_drops_yahoo_peg_and_forward(dart):
    out = kv.apply_kr_valuation("005930.KS", _YAHOO_SAMSUNG)
    assert out["trailingPE"] == pytest.approx(10.0) and out["forwardPE"] is None
    assert out["priceToBook"] == pytest.approx(0.6625) and out["trailingEps"] == 5500
    assert out["pegRatio"] is None and out["trailingPegRatio"] is None
    assert out["valuationSource"] == "dart" and out["valuationAsOf"] == "2026.09."
    # 야후 배당수익률(특별배당 ×4 연환산, 10.05)은 버리고 공시 값을 싣는다.
    assert out["dividendYield"] == pytest.approx(2.0) and out["krDividendYield"] == pytest.approx(2.0)
    assert _YAHOO_SAMSUNG["forwardPE"] == 2.3189611, "입력 사전을 고치지 않는다"


def test_live_price_reprices_the_multiples(dart):
    out = kv.apply_kr_valuation("005930.KS", {**_YAHOO_SAMSUNG, "currentPrice": 66_000.0})
    # 보통주만 실시간가로: 220,000,000 × 66/55 + 우선주 45,000,000 = 309,000,000
    assert out["marketCap"] == 309_000_000
    assert out["trailingPE"] == pytest.approx(309 / 26.5, rel=1e-6)
    assert out["priceToBook"] == pytest.approx(309 / 400, rel=1e-6)
    assert out["dividendYield"] == pytest.approx(1100 / 66_000 * 100, rel=1e-3)


def test_us_info_is_untouched(dart):
    info = {"trailingPE": 39.6, "forwardPE": 33.6, "pegRatio": 3.94}
    assert kv.apply_kr_valuation("AAPL", info) == info
    assert dart["calls"] == []


def test_dart_failure_falls_back_to_market_cap_over_ttm_net_income(dart, caplog):
    dart["fail"] = opendart.DartError("blocked")
    with caplog.at_level(logging.WARNING, logger=kv.logger.name):
        out = kv.apply_kr_valuation("005930.KS", _YAHOO_SAMSUNG)
    assert out["trailingPE"] == pytest.approx(1166286155415552 / 212870843334656, rel=1e-4)  # ≈5.48
    assert out["valuationSource"] == "yahoo_derived"
    assert out["forwardPE"] is None and out["pegRatio"] is None, "실패해도 야후 엉터리 값은 버린다"
    assert out["dividendYield"] is None, "야후 배당수익률로 메우지 않는다"
    assert "Open DART 를 쓸 수 없다" in caplog.text


def test_missing_key_fails_closed(dart, monkeypatch, caplog):
    monkeypatch.delenv("DART_API_KEY")
    with caplog.at_level(logging.WARNING):
        assert kv.fetch_kr_valuation("005930.KS") is None
    assert dart["calls"] == [] and "DART_API_KEY" in caplog.text


@pytest.mark.parametrize("over", [
    {"netIncomeToCommon": -2411769888768},          # 적자 (LG에너지솔루션)
    {"netIncomeToCommon": None},
    {"financialCurrency": "USD"},                   # 통화가 다르면 나누지 않는다
    {"marketCap": None},
])
def test_fallback_gives_none_when_not_computable(dart, over):
    dart["fail"] = opendart.DartError("blocked")
    out = kv.apply_kr_valuation("373220.KS", {**_YAHOO_SAMSUNG, **over})
    assert out["trailingPE"] is None and out["valuationSource"] is None


def test_failure_is_remembered_briefly_and_success_is_cached_with_market_in_key(dart):
    dart["fail"] = opendart.DartError("blocked")
    assert kv.fetch_kr_valuation("005930.KS") is None
    n = len(dart["calls"])
    assert kv.fetch_kr_valuation("005930.KS") is None and len(dart["calls"]) == n, "실패 표식 — 다시 두드리지 않는다"
    sc.forget(kv._cache_key("005930"))
    dart["fail"] = None
    assert kv.fetch_kr_valuation("005930.KS")["trailingEps"] == 5500
    n = len(dart["calls"])
    kv.fetch_kr_valuation("005930.KS")
    assert len(dart["calls"]) == n, "성공은 캐시된다"
    assert kv._cache_key("005930") == "kr_official:valuation:v3:KR:005930"


# ── 소비자: 종목 상세 · 퀀트 · 최적화 · 리포트 ─────────────────────────────────

class _YT:
    def __init__(self, info):
        self.info = info
        self.financials = pd.DataFrame()


def test_ticker_fundamentals_kr_reads_disclosures(monkeypatch, dart):
    from backend.routers import ticker as tr
    monkeypatch.setattr(tr.yf, "Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    info, ok = tr._fundamentals("005930.KS")
    assert ok and info["trailingPE"] == pytest.approx(10.0) and info["pegRatio"] is None


def test_ticker_fundamentals_fallback_is_not_ok_for_db_cache(monkeypatch, dart):
    """대체 값으로 나간 본문은 ticker_analytics(24h)에 넣지 않는다 — 곧 공시로 다시 받는다."""
    from backend.routers import ticker as tr
    dart["fail"] = opendart.DartError("blocked")
    monkeypatch.setattr(tr.yf, "Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    info, ok = tr._fundamentals("005930.KS")
    assert ok is False and info["trailingPE"] == pytest.approx(5.479, abs=1e-3)


def test_quant_value_score_does_not_use_yahoo_peg_or_forward_for_kr(dart):
    """야후 PEG 0.05 면 밸류 98점이었다. 공시에는 추정치가 없으므로 한국 밸류 팩터는 '없음' 이다."""
    from backend.services.quant_metrics import compute_quant_score
    close = pd.Series([100.0 + i for i in range(60)], index=pd.bdate_range("2026-08-01", periods=60))
    yahoo = {"pegRatio": 0.05, "forwardPE": 2.07}
    before = compute_quant_score(close, yahoo)["factors"]["value"]
    after = compute_quant_score(close, kv.apply_kr_valuation("000660.KS", yahoo))["factors"]["value"]
    assert before == 98 and after is None


def test_optimizer_fundamentals_kr(monkeypatch, dart):
    from backend.services import portfolio_optimizer as po
    monkeypatch.setattr("yfinance.Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    got = po._gather_fundamentals(["005930.KS"])["005930.KS"]
    assert got["pe_trailing"] == pytest.approx(10.0) and got["pe_forward"] is None
    assert got["pb_ratio"] == pytest.approx(0.6625, abs=0.01) and got["peg_ratio"] is None
    assert got["roe"] == pytest.approx(26.5 / 400 * 100, abs=0.05), "ROE 도 공시 (야후 41.6% 아님)"


def test_report_equity_block_kr_trailing_pe(monkeypatch, dart):
    from backend.services import report_writer as rw
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 27일")
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: {"name": "삼성전자"})
    monkeypatch.setattr(rw.yf, "Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["trailingPE"] == pytest.approx(10.0) and raw["forwardPE"] is None
    assert "Trailing P/E (시가총액 ÷ TTM 지배주주 순이익): 10.0x [A]" in text


# ── 재무제표 (2026-12-08 범위 추가: 한국 재무도 공시로) ───────────────────────────

def test_q4_is_annual_minus_q3_cumulative(dart, monkeypatch):
    """사업보고서가 최신이면 4분기는 따로 공시되지 않는다 — 연간 − 같은 해 3분기 누적 (전년도 같은 방식)."""
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 4, 20, 10, 0, tzinfo=mcal.KST))
    dart["fs"] = {(2025, "11011", "CFS"): _fs_rows_fy_2025(), (2025, "11014", "CFS"): _fs_rows_q3_2025()}
    f = kv.fetch_official_fundamentals("005930")
    assert f["quarter"] == "2025Q4" and f["asOf"] == "2025.12."
    assert (f["revenue_q"], f["revenue_q_prev"]) == (33_000_000 - 24_000_000, 30_000_000 - 22_000_000)
    assert (f["ni_q"], f["ni_q_prev"]) == (24_000_000 - 17_500_000, 21_000_000 - 15_000_000)
    assert f["revenue_ttm"] == 33_000_000 and f["ttm_basis"] == "TTM", "사업보고서가 최신이면 그 해가 TTM"
    assert f["settled"] is False, "2026 1분기(3/31 종료)보고서가 아직 올 수 있다"
    assert sorted(f["annual"]) == ["2023", "2024", "2025"]
    v = kv.ratios(f, 55_000.0, 5_000.0, 265_000_000.0)
    assert v["revenueGrowth"] == pytest.approx(9 / 8 - 1) and v["growthQuarter"] == "2025Q4"


def test_q4_without_the_q3_report_has_no_quarter_growth(dart, monkeypatch):
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 4, 20, 10, 0, tzinfo=mcal.KST))
    dart["fs"] = {(2025, "11011", "CFS"): _fs_rows_fy_2025()}
    f = kv.fetch_official_fundamentals("005930")
    assert f["revenue_q"] is None and f["revenue_ttm"] == 33_000_000
    assert kv.ratios(f, 55_000.0, 5_000.0, 265_000_000.0)["revenueGrowth"] is None, "성장률을 0 으로 채우지 않는다"


def test_ttm_falls_back_to_the_last_fiscal_year_and_says_so(dart):
    rows = _fs_rows_q3_2026()
    del rows[0]["frmtrm_add_amount"]                     # 전년 누적이 빠진 매출 행
    dart["fs"][(2026, "11014", "CFS")] = rows
    f = kv.fetch_official_fundamentals("005930")
    assert f["revenue_ttm"] == 33_000_000 and f["ttm_basis"] == "FY" and f["fy_year"] == 2025


def test_missing_account_is_none_not_guessed(dart, caplog):
    dart["fs"] = {k: [r for r in v if r["account_id"] not in ("ifrs-full_GrossProfit", "dart_OperatingIncomeLoss")]
                  for k, v in dart["fs"].items()}
    with caplog.at_level(logging.WARNING, logger=kv.logger.name):
        v = kv.fetch_kr_valuation("005930.KS")
    assert v["grossMargins"] is None and v["operatingMargins"] is None and v["grossProfits"] is None
    assert v["profitMargins"] == pytest.approx(26.5 / 37, rel=1e-6), "다른 값은 그대로"
    assert v["annual_data"]["2025"]["operating_income"] is None
    assert "영업이익" in caplog.text and "못 읽었다" in caplog.text


def test_non_standard_account_is_found_by_its_name(dart):
    """표준계정을 안 쓰는 회사는 account_id 가 '-표준계정코드 미사용-' 이다 — 정해진 계정명(공백 무시)으로 찾는다.
    ('영업수익' 은 매출로 치지 않는다 — 금융업 테스트 참고.)"""
    for k in list(dart["fs"]):
        for r in dart["fs"][k]:
            if r["account_id"] == "ifrs-full_Revenue":
                r["account_id"], r["account_nm"] = "-표준계정코드 미사용-", "수익 (매출액)"
    assert kv.fetch_official_fundamentals("005930")["revenue_ttm"] == 37_000_000


def test_unrelated_named_rows_are_not_taken_as_revenue():
    rows = [_r("IS", "-표준계정코드 미사용-", "매출원가", thstrm_amount=5),
            _r("IS", "-표준계정코드 미사용-", "기타수익", thstrm_amount=7)]
    assert kv._pick(rows, "revenue") is None


def test_kr_financials_come_from_dart_and_yahoo_statement_values_are_dropped(dart):
    yahoo = {**_YAHOO_SAMSUNG, "debtToEquity": 3.868, "totalRevenue": 3.0e14, "revenueGrowth": 0.5,
             "operatingMargins": 0.3, "currentRatio": 2.6, "freeCashflow": 1.0e13, "ebitda": 9.0e13,
             "beta": 1.1, "fiftyTwoWeekHigh": 70_000.0, "targetMeanPrice": 80_000.0,
             "numberOfAnalystOpinions": 30}
    out = kv.apply_kr_valuation("005930.KS", yahoo)
    assert out["financialsSource"] == "DART" and out["fsDiv"] == "CFS" and out["growthQuarter"] == "2026Q3"
    assert out["totalRevenue"] == 37_000_000 and out["netIncomeToCommon"] == 26_500_000
    assert out["grossMargins"] == pytest.approx(0.4) and out["operatingMargins"] == pytest.approx(0.2)
    assert out["profitMargins"] == pytest.approx(26.5 / 37, rel=1e-6)
    assert out["returnOnEquity"] == pytest.approx(26.5 / 400, rel=1e-6), "야후 0.41577 이 아니다"
    assert out["returnOnAssets"] == pytest.approx(28 / 800, rel=1e-6), "당기순이익(전체) ÷ 자산총계"
    assert out["revenueGrowth"] == pytest.approx(0.25) and out["earningsGrowth"] == pytest.approx(1 / 6, rel=1e-5)
    assert out["currentRatio"] == pytest.approx(2.0) and out["quickRatio"] == pytest.approx(1.6)
    assert out["freeCashflow"] == 45_000_000 - 17_000_000
    assert out["priceToSalesTrailing12Months"] == pytest.approx(265 / 37, rel=1e-4)
    # 공시로 못 만드는 재무 값은 None — 야후 값이 남지 않는다
    assert out["debtToEquity"] is None and out["ebitda"] is None
    # 야후에 남는 것: 베타 · 52주 · 애널리스트
    assert out["beta"] == 1.1 and out["fiftyTwoWeekHigh"] == 70_000.0 and out["targetMeanPrice"] == 80_000.0
    assert out["annual_data"]["2025"]["total_revenue"] == 33_000_000
    assert out["marketCapSource"] == "datagokr"


def test_dart_failure_keeps_yahoo_financials_but_labels_them(dart):
    dart["fail"] = opendart.DartError("blocked")
    out = kv.apply_kr_valuation("005930.KS", _YAHOO_SAMSUNG)
    assert out["financialsSource"] == "yfinance" and out["returnOnEquity"] == 0.41577


def test_quant_quality_uses_disclosed_roe_and_margin(dart):
    from backend.services.quant_metrics import compute_quant_score
    close = pd.Series([100.0 + i for i in range(60)], index=pd.bdate_range("2026-08-01", periods=60))
    q_yahoo = compute_quant_score(close, _YAHOO_SAMSUNG)["factors"]["quality"]
    q_dart = compute_quant_score(close, kv.apply_kr_valuation("005930.KS", _YAHOO_SAMSUNG))["factors"]["quality"]
    want = round(min(100, max(0, 26.5 / 400 * 100 * 0.6 + 26.5 / 37 * 100 * 1.2)))
    assert q_dart == want and q_dart != q_yahoo


class _YTNoFinancials:
    """공시 경로에서는 야후 financials 를 읽지 않는다 — 읽으면 실패."""
    def __init__(self, info):
        self.info = info

    @property
    def financials(self):
        raise AssertionError("한국 공시 경로가 야후 financials 를 읽었다")


def test_report_block_says_dart_and_uses_won_units(monkeypatch, dart):
    import re as _re
    from backend.services import report_writer as rw
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 12월 8일")
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: {"name": "삼성전자"})
    monkeypatch.setattr(rw, "_kr_dividend_yield", lambda *a, **k: (None, None))
    yahoo = {**_YAHOO_SAMSUNG, "beta": 1.1, "targetMeanPrice": 80_000.0, "numberOfAnalystOpinions": 30}
    monkeypatch.setattr(rw.yf, "Ticker", lambda s: _YTNoFinancials(dict(yahoo)))
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert "【삼성전자 (005930.KS) DART 실제 데이터】" in text
    assert "출처: 재무 = 금융감독원 전자공시(Open DART) 연결재무제표, 2026.09. 보고서까지" in text
    assert "시가총액 = 금융위원회(공공데이터포털), 전 영업일 기준 (기준일 20261207" in text
    assert raw["source"] == "DART" and raw["fsDiv"] == "CFS"
    assert f"연매출 (TTM): {rw._fmt_amount(37_000_000, 'KRW')} [A]" in text
    assert "매출성장률 (최근 분기 YoY, 2026Q3): 25.0% [A]" in text
    assert "영업이익률 (TTM): 20.0% [A]" in text
    assert "베타 (yfinance): 1.10" in text and "애널리스트 평균목표주가 (yfinance): ₩80,000 [E]" in text
    assert "【연간 실적 (최근 3개년, DART 사업보고서 · 연결 · 순이익은 지배주주 귀속) · 표기 통화 KRW】" in text
    # 원화에 B 를 쓰지 않는다 (LLM 이 달러로 읽어 삼성전자 매출이 1,300배로 서술됐다 — CLAUDE §2.4)
    assert not _re.search(r"₩\s?[\d.,]+\s?B\b", text), text
    assert "조" in rw._fmt_amount(333_605_938_000_000, "KRW") and "B" not in rw._fmt_amount(333_605_938_000_000, "KRW")


def test_report_fy_basis_is_labelled(monkeypatch, dart):
    from backend.services import report_writer as rw
    rows = _fs_rows_q3_2026()
    for r in rows:
        if r["sj_div"] == "IS":
            r.pop("frmtrm_add_amount", None)
    dart["fs"][(2026, "11014", "CFS")] = rows
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 12월 8일")
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: {"name": "삼성전자"})
    monkeypatch.setattr(rw, "_kr_dividend_yield", lambda *a, **k: (None, None))
    monkeypatch.setattr(rw.yf, "Ticker", lambda s: _YTNoFinancials(dict(_YAHOO_SAMSUNG)))
    _, text, _ = rw.gather_equity_yfinance("005930.KS", "KR")
    assert "연매출 (FY2025 사업보고서):" in text and "연매출 (TTM)" not in text


# ── 2026-12-08 라이브 대조 뒤: EPS 계정 모양 · 금융업 ─────────────────────────────

@pytest.mark.parametrize("rows, want", [
    # 기본·희석 한 줄 표준계정
    ([_r("IS", "ifrs-full_BasicAndDilutedEarningsLossPerShare", "기본 및 희석주당이익", thstrm_amount=7)], "7"),
    # 표준계정 미사용 — 계정명으로 (보통주 · 우선주 갈림)
    ([_r("IS", "-표준계정코드 미사용-", "우선주 기본주당이익", thstrm_amount=9),
      _r("IS", "-표준계정코드 미사용-", "보통주 기본주당이익(손실)", thstrm_amount=8)], "8"),
    # 전체 EPS 가 계속영업 EPS 보다 먼저, 중단영업 EPS 는 쓰지 않는다
    ([_r("CIS", "-표준계정코드 미사용-", "중단영업기본주당이익", thstrm_amount=1),
      _r("CIS", "-표준계정코드 미사용-", "계속영업기본주당이익", thstrm_amount=2),
      _r("CIS", "-표준계정코드 미사용-", "기본주당이익", thstrm_amount=3)], "3"),
    # 계속영업 표준계정밖에 없으면 그것
    ([_r("IS", "ifrs-full_BasicEarningsLossPerShareFromContinuingOperations", "계속영업 기본주당이익",
         thstrm_amount=4)], "4"),
    # 희석만 있으면 고르지 않는다
    ([_r("IS", "-표준계정코드 미사용-", "희석주당이익", thstrm_amount=5)], None),
])
def test_eps_row_shapes(rows, want):
    got = kv._pick_eps(rows)
    assert (got["thstrm_amount"] if got else None) == want


def _bank_rows_q3():
    return [
        _r("IS", "ifrs-full_RevenueFromInterest", "이자수익", thstrm_amount=50_000_000, thstrm_add_amount=150_000_000,
           frmtrm_q_amount=45_000_000, frmtrm_add_amount=135_000_000),
        _r("IS", "-표준계정코드 미사용-", "영업수익", thstrm_amount=90_000_000, thstrm_add_amount=270_000_000,
           frmtrm_q_amount=80_000_000, frmtrm_add_amount=240_000_000),
        _r("IS", "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업 소유주지분 순이익",
           thstrm_amount=7_000_000, thstrm_add_amount=20_000_000, frmtrm_q_amount=6_000_000,
           frmtrm_add_amount=17_500_000),
        _r("IS", "ifrs-full_BasicEarningsLossPerShare", "기본주당이익", thstrm_amount=1_200,
           thstrm_add_amount=4_000, frmtrm_add_amount=3_500),
        _r("BS", "ifrs-full_EquityAttributableToOwnersOfParent", "지배기업 소유주지분", thstrm_amount=400_000_000),
    ]


def test_financial_company_has_no_revenue_and_it_is_not_a_warning(dart, caplog):
    """은행·보험·금융지주의 '영업수익'(이자·보험·수수료)은 매출이 아니다 — 매출·마진·P/S 는 None, 경고 대신 info."""
    fy = [r for r in _bank_rows_q3()]
    for r in fy:
        r["thstrm_amount"] = r.get("thstrm_add_amount") or r["thstrm_amount"]
    dart["fs"] = {(2026, "11014", "CFS"): _bank_rows_q3(), (2025, "11011", "CFS"): fy}
    with caplog.at_level(logging.INFO, logger=kv.logger.name):
        v = kv.fetch_kr_valuation("005930.KS")
    assert v["totalRevenue"] is None and v["grossMargins"] is None and v["priceToSalesTrailing12Months"] is None
    assert v["profitMargins"] is None and v["revenueGrowth"] is None
    assert v["trailingPE"] is not None and v["returnOnEquity"] is not None, "순이익·자본 기반 값은 그대로"
    warns = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert not warns, [r.getMessage() for r in warns]
    assert "금융업 손익 구조" in caplog.text


def test_non_financial_company_missing_revenue_still_warns(dart, caplog):
    dart["fs"] = {k: [r for r in v if r["account_id"] != "ifrs-full_Revenue"] for k, v in dart["fs"].items()}
    with caplog.at_level(logging.WARNING, logger=kv.logger.name):
        kv.fetch_official_fundamentals("005930")
    assert "매출" in caplog.text and "못 읽었다" in caplog.text
