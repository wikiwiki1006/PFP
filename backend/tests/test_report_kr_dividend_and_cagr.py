"""
종목 리포트 데이터 블록 — 한국 배당수익률 출처 · 실적 CAGR 태그 · 환율 방향 풀이 (QA 2026-11-30).

1. 같은 날 삼성전자 배당수익률이 리포트 10.28% · 종목 상세 3.14% 였다. 리포트가 야후
   `info.dividendYield`(특별배당 ×4 연환산)를 읽어 '배당수익률 10.28% 제공', '10% 넘는
   배당수익률' 을 핵심 지표로 썼다. 이제 종목 상세와 같은 출처(12개월 실지급 ÷ 현재가 →
   네이버)이고, 둘이 크게 어긋나면 싣지 않는다.
2. 실적 표의 실제 수치로 계산한 CAGR 이 '[E]' 로 나갔다 (MSFT 23.2% [E], 삼성 76.1% [E] —
   2구간을 ^(1/3) 으로 계산해 숫자도 틀렸다). 이제 파이썬이 계산해 [A] 로 싣는다.
3. 매크로 시나리오가 USD/KRW −0.47% 를 '원화 약세' 와 '소폭 강세' 로 함께 적었다.

바깥 네트워크는 부르지 않는다 — 야후·네이버 응답은 대역이다.
"""
from __future__ import annotations

import logging

import pandas as pd
import pytest

from backend.services import kr_valuation as kv
from backend.services import market_data as md
from backend.services import report_writer as rw


def _naver_payload(dy="3.45%"):
    return {"itemCode": "005930", "totalInfos": [
        {"code": "per", "value": "5.92배", "valueDesc": "2026.09."},
        {"code": "eps", "value": "31,809원"},
        {"code": "cnsPer", "value": "4.14배"},
        {"code": "pbr", "value": "1.93배"},
        {"code": "dividendYieldRatio", "value": dy},
    ]}


# 2026-11-30 운영 리포트의 market_data 모양 (005930.KS) — 야후 dividendYield 10.28.
_YAHOO = {"longName": "Samsung Electronics Co., Ltd.", "currency": "KRW",
          "financialCurrency": "KRW", "currentPrice": 188200.0,
          "marketCap": 1225544758722560, "dividendYield": 10.28, "forwardPE": 2.3}

# 최근 12개월 실지급 합 5,913원 → 5,913 / 188,200 = 3.142% (종목 상세 3.14%)
_DIVS = pd.Series([361.0, 1446.0, 1446.0, 1446.0, 1575.0],
                  index=pd.to_datetime(["2025-09-26", "2025-12-26", "2026-03-27",
                                        "2026-06-26", "2026-09-25"]))


class _YT:
    def __init__(self, info, dividends=None, financials=None):
        self.info = dict(info)
        self.dividends = dividends
        self.financials = financials if financials is not None else pd.DataFrame()


@pytest.fixture
def env(monkeypatch):
    state = {"naver": _naver_payload(), "yt": _YT(_YAHOO, _DIVS)}

    def fake_naver(url):
        r = state["naver"]
        if isinstance(r, Exception):
            raise r
        return r
    with md._cache_lock:
        for k in [k for k in md._cache if k.startswith("naver_valuation:")]:
            md._cache.pop(k, None)
    monkeypatch.setattr(kv, "_http_get_json", fake_naver)
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: None)
    monkeypatch.setattr("backend.db.market_cache.save_common", lambda *a, **kw: None)
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: {"name": "삼성전자"})
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 30일")
    monkeypatch.setattr(rw.yf, "Ticker", lambda s: state["yt"])
    import datetime as _dt
    monkeypatch.setattr("backend.services.market_calendar.now_kst",
                        lambda: _dt.datetime(2026, 11, 30, 14, 37))
    yield state
    with md._cache_lock:
        for k in [k for k in md._cache if k.startswith("naver_valuation:")]:
            md._cache.pop(k, None)


def _dy_line(text: str) -> str:
    return next(ln for ln in text.splitlines() if ln.startswith("배당수익률"))


# ── 1. 한국 배당수익률 ─────────────────────────────────────────────────────────

def test_kr_report_uses_trailing_payments_not_yahoo(env):
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] == pytest.approx(5913 / 188200 * 100, abs=1e-3)   # 3.14
    assert _dy_line(text) == "배당수익률 (최근 12개월 실지급 ÷ 현재가): 3.14% [A]"
    assert "10.28" not in text, "야후 dividendYield(특별배당 ×4)가 리포트에 실렸다"


def test_kr_report_falls_back_to_naver_when_no_payment_history(env):
    env["yt"] = _YT(_YAHOO, dividends=None)
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] == 3.45
    assert _dy_line(text) == "배당수익률 (네이버 금융, 직전 결산 배당 기준): 3.45% [A]"


def test_kr_report_drops_yield_when_sources_disagree_wildly(env, caplog):
    env["naver"] = _naver_payload(dy="9.80%")          # 12개월 실지급 3.14% 와 3배 차이
    with caplog.at_level(logging.WARNING, logger=kv.logger.name):
        _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] is None
    assert _dy_line(text).startswith("배당수익률: 확인 불가")
    assert "출처가 크게 어긋난다" in caplog.text
    assert "10.28" not in text and "9.80" not in text


def test_kr_report_never_falls_back_to_yahoo(env):
    env["naver"] = ConnectionError("blocked")
    env["yt"] = _YT(_YAHOO, dividends=None)
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] is None
    assert "10.28" not in text and _dy_line(text).startswith("배당수익률: 확인 불가")


def test_apply_kr_valuation_drops_yahoo_dividend_yield(env):
    out = kv.apply_kr_valuation("005930.KS", _YAHOO)
    assert out["dividendYield"] == 3.45 and out["naverDividendYield"] == 3.45
    env["naver"] = ConnectionError("blocked")
    with md._cache_lock:
        md._cache.pop(kv._cache_key("005930"), None)
    assert kv.apply_kr_valuation("005930.KS", _YAHOO)["dividendYield"] is None


@pytest.mark.parametrize("ttm, nav, want", [
    (3.14, 3.45, 3.14),        # 기준 차이 정도 — 실지급이 먼저
    (None, 3.45, 3.45),
    (3.14, None, 3.14),
    (None, None, None),
    (3.14, 9.80, None),        # 3배 · 6.7%p — 어긋남
    (0.0, 3.45, 3.45),         # 실지급 0 인데 네이버 양수 — 측정된 0 대신 네이버
    (0.0, 1.4, 1.4),           # 차이가 1.5%p 보다 작아도 같다 (예전에는 0.00% [A] 가 나갔다)
    (0.0, None, 0.0),          # 측정된 0 은 0 이다
    (0.5, 1.2, 0.5),           # 비율은 크지만 차이가 작다 — 저배당주의 정상 범위
    (float("nan"), 3.0, 3.0),
])
def test_reconcile(ttm, nav, want):
    assert kv.reconcile_kr_dividend_yield("005930.KS", ttm, nav) == want


@pytest.mark.parametrize("no_hist, naver_ok, nav, want", [
    (True, True, None, 0.0),       # 이력 조회 성공·지급 없음 + 네이버 N/A = 무배당 확인
    (True, True, 0.0, 0.0),
    (True, True, 1.2, 1.2),        # 야후가 배당주의 이력을 비워 주는 일이 있다 — 네이버를 믿는다
    (True, False, None, None),     # 네이버 실패 — 빈 이력 하나만으로는 0 이 아니다
    (False, True, None, None),     # 이력 조회 실패 — 모름
])
def test_reconcile_no_payment_history(no_hist, naver_ok, nav, want):
    assert kv.reconcile_kr_dividend_yield("207940.KS", None, nav, no_payment_history=no_hist,
                                          naver_ok=naver_ok) == want


def test_us_report_dividend_line_is_unchanged(monkeypatch):
    """미국(yfinance 경로) 배당수익률은 그대로 info 값 — 한국 규칙이 새지 않는다."""
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 30일")
    monkeypatch.setattr("backend.services.price_source.route", lambda t: ("yfinance", t))
    monkeypatch.setattr(rw.yf, "Ticker", lambda s: _YT({"currency": "USD", "dividendYield": 0.34,
                                                       "currentPrice": 230.0}))
    _, text, raw = rw.gather_equity_yfinance("AAPL", "US")
    assert raw["dividendYield"] == 0.34 and _dy_line(text) == "배당수익률: 0.34%"


# ── 2. 실적에서 계산한 CAGR 은 [A] ──────────────────────────────────────────────

_SAMSUNG_ANNUAL = {
    "2023": {"total_revenue": 258935494000000, "operating_income": 6566976000000,
             "net_income": 14473401000000},
    "2024": {"total_revenue": 300870903000000, "operating_income": 32725961000000,
             "net_income": 33621363000000},
    "2025": {"total_revenue": 333605938000000, "operating_income": 43601051000000,
             "net_income": 44260956000000},
}


def test_cagr_is_computed_over_the_right_number_of_years_and_tagged_actual():
    (line,) = rw._annual_cagr_lines(_SAMSUNG_ANNUAL)
    # 3개년 = 2구간: (44.26 / 14.47)^(1/2) − 1 = 74.9% (리포트는 ^(1/3) 으로 76.1% [E])
    assert "2023→2025년 2년간" in line and "순이익 +74.9%" in line, line
    assert "매출 +13.5%" in line and line.split(" — ")[0].endswith("[A]"), line
    assert "[E]" not in line


def test_cagr_skips_sign_changes_and_short_history():
    loss = {"2023": {"net_income": -5.0, "total_revenue": 100.0},
            "2025": {"net_income": 8.0, "total_revenue": 121.0}}
    (line,) = rw._annual_cagr_lines(loss)
    assert "순이익" not in line and "매출 +10.0%" in line
    assert rw._annual_cagr_lines({"2025": {"net_income": 1.0}}) == []
    assert rw._annual_cagr_lines({"2023": {"net_income": -1.0}, "2025": {"net_income": 2.0}}) == []


def test_cagr_line_is_in_the_equity_data_block(env):
    fin = pd.DataFrame(
        {pd.Timestamp(f"{y}-12-31"): [d["total_revenue"], None, d["operating_income"], d["net_income"]]
         for y, d in _SAMSUNG_ANNUAL.items()},
        index=["Total Revenue", "Gross Profit", "Operating Income", "Net Income"])
    env["yt"] = _YT(_YAHOO, _DIVS, financials=fin)
    _, text, _raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert "순이익 +74.9%" in text and "[A]" in text.split("연평균 성장률")[1], text


def test_system_prompts_say_figures_derived_from_actuals_are_actual():
    for p in (rw.EQUITY_SYSTEM_PROMPT, rw.INDUSTRY_SYSTEM_PROMPT):
        assert "CAGR between two reported years" in p
        assert "Never put [E] on a past-period figure" in p


# ── 3. 환율 방향 풀이 ─────────────────────────────────────────────────────────

def test_fx_direction_hint_words():
    from backend.services import ai_analysis as aa
    (down,) = aa._fx_direction_hint("USDKRW=X", -0.47)
    assert "원화 강세" in down and "달러 약세" in down and "'원화 약세' 로 쓰지 말 것" in down
    (up,) = aa._fx_direction_hint("USDKRW=X", 0.3)
    assert "원화 약세" in up and "달러 강세" in up
    assert "엔화 강세" in aa._fx_direction_hint("USDJPY=X", -1.0)[0]
    assert aa._fx_direction_hint("USDKRW=X", 0.004) == []    # 화면 자리수에서 보합
    assert aa._fx_direction_hint("USDKRW=X", None) == []
    assert aa._fx_direction_hint("^KS11", -1.0) == []


def test_kr_macro_block_spells_out_krw_direction():
    from backend.tests.test_macro_inputs_match_marquee import _LIVE, _block, _q
    live = {**_LIVE, "USDKRW=X": _q(1345.6, -0.47, 1352.0)}
    lines = _block("KR", live).splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.strip().startswith("원/달러 환율:"))
    assert lines[i].strip() == "원/달러 환율: 1,346원 (-0.47% d/d)"     # 숫자 줄은 그대로
    assert "원화 강세" in lines[i + 1] and "원/달러 하락" in lines[i + 1], lines[i:i + 2]


# ── 4. 배당락일이 밀린 날의 12개월 실지급 (market_data.ttm_dividend_yield) ─────────
#
# 실측 이력 (yfinance, 2026-11-30). 365일 창만 보면 올해 배당락일이 작년보다 늦을 때 그 사이가
# 0% 였다 — LG화학 94일 · NAVER 63일 · 카카오 10일 · 기아 6일 · 셀트리온 3일.

def _s(pairs):
    return pd.Series([v for _, v in pairs], index=pd.to_datetime([d for d, _ in pairs]))


_LGCHEM = _s([("2021-12-29", 12000.0), ("2022-12-28", 10000.0), ("2023-12-27", 3500.0),
              ("2025-03-28", 1000.0), ("2026-03-30", 2000.0)])
_KIA = _s([("2021-12-29", 3000.0), ("2022-12-28", 3500.0), ("2024-03-19", 5600.0),
           ("2025-03-18", 6500.0), ("2026-03-24", 6800.0)])
_SAMSUNG_Q = _s([("2024-12-27", 363.0), ("2025-03-28", 365.0), ("2025-06-27", 367.0),
                 ("2025-09-29", 370.0), ("2025-12-29", 566.0), ("2026-03-30", 372.0)])


@pytest.mark.parametrize("divs, day, want_total", [
    (_LGCHEM, "2025-01-15", 3500.0),     # 2023-12 배당 뒤 2025-03 배당 전 — 예전 0
    (_LGCHEM, "2026-03-29", 1000.0),     # 2025-03-28 이 막 365일을 넘었다 — 예전 0
    (_KIA, "2026-03-20", 6500.0),        # 예전 0
    (_LGCHEM, "2026-04-15", 2000.0),     # 창 안에 한 번 — 그대로
    (_SAMSUNG_Q, "2026-03-15", 365 + 367 + 370 + 566),   # 분기 4회가 창 안 — 그대로
])
def test_ttm_uses_last_payments_when_the_ex_date_moved_later(divs, day, want_total):
    got = md.ttm_dividend_yield(divs, 1000.0, today=pd.Timestamp(day).date())
    assert got == pytest.approx(want_total / 1000.0 * 100, abs=1e-4)


def test_ttm_quarterly_late_payment_is_not_undercounted():
    # 2026-03-28: 창(2025-03-28, 2026-03-28] 안에 06·09·12월 3회 — 다음 분기 배당락(03-30)이 이틀 늦다
    got = md.ttm_dividend_yield(_SAMSUNG_Q, 1000.0, today=pd.Timestamp("2026-03-28").date())
    assert got == pytest.approx((365 + 367 + 370 + 566) / 1000.0 * 100, abs=1e-4)


def test_ttm_is_a_measured_zero_once_the_grace_has_passed():
    # 연 1회 배당주가 마지막 배당 뒤 365 + 120일이 지나도록 안 줬다 — 배당을 멈춘 것이다
    stopped = _s([("2022-12-28", 500.0), ("2023-12-27", 500.0)])
    assert md.ttm_dividend_yield(stopped, 1000.0, today=pd.Timestamp("2025-06-01").date()) == 0.0
    assert md.ttm_dividend_yield(stopped, 1000.0, today=pd.Timestamp("2025-01-15").date()) == 50.0
    assert md.ttm_dividend_yield(stopped, float("inf"), today=pd.Timestamp("2025-01-15").date()) is None


@pytest.mark.parametrize("dates, want", [
    (["2023-12-27", "2024-12-27", "2025-12-29"], 1),
    (["2025-03-28", "2025-06-27", "2025-09-29", "2025-12-29"], 4),
    (["2025-06-30", "2025-12-30", "2026-06-30"], 2),
    (["2025-12-29"], 1),
    # 같은 분기에 붙은 특별배당(20일 미만 간격)은 주기를 바꾸지 않는다
    (["2024-12-27", "2025-01-05", "2025-12-29", "2026-12-28"], 1),
])
def test_dividend_frequency(dates, want):
    assert md._dividend_frequency(pd.Series(1.0, index=pd.to_datetime(dates))) == want


# ── 5. 무배당 종목은 0% (확인 불가가 아니다) ──────────────────────────────────────

def test_never_paid_stock_is_a_known_zero(env):
    """삼성바이오로직스·LG에너지솔루션 실측: 배당 이력 [] · 네이버 N/A · 야후 0.0."""
    env["naver"] = _naver_payload(dy="N/A")
    env["yt"] = _YT({**_YAHOO, "dividendYield": 0.0}, dividends=pd.Series([], dtype=float))
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] == 0.0
    assert _dy_line(text) == "배당수익률 (무배당 — 배당 지급 이력 없음 · 네이버 배당수익률 N/A): 0.00% [A]"


class _BoomDivs(_YT):
    """배당 이력 조회가 실패한다 (레이트리밋 등)."""
    def __init__(self, info):
        self.info = dict(info)
        self.financials = pd.DataFrame()

    @property
    def dividends(self):
        raise ConnectionError("rate limited")


def test_failed_history_fetch_is_still_unknown(env):
    env["naver"] = _naver_payload(dy="N/A")
    env["yt"] = _BoomDivs(_YAHOO)
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] is None and _dy_line(text).startswith("배당수익률: 확인 불가")


def test_empty_history_with_naver_down_is_unknown(env):
    env["naver"] = ConnectionError("blocked")
    env["yt"] = _YT(_YAHOO, dividends=pd.Series([], dtype=float))
    _, _text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["dividendYield"] is None


def test_optimizer_input_is_zero_for_a_confirmed_non_payer(env):
    env["naver"] = {"itemCode": "207940", "totalInfos": [
        {"code": "per", "value": "60.1배"}, {"code": "eps", "value": "20,000원"},
        {"code": "dividendYieldRatio", "value": "N/A"}]}
    assert kv.apply_kr_valuation("207940.KS", {"dividendYield": 0.0})["dividendYield"] == 0.0
    # 야후가 값을 안 줬으면(모름) 네이버 N/A 하나로는 0 이 아니다
    assert kv.apply_kr_valuation("207940.KS", {})["dividendYield"] is None
    # 야후 양수는 여전히 버린다
    assert kv.apply_kr_valuation("207940.KS", {"dividendYield": 10.05})["dividendYield"] is None


def test_etf_is_not_called_a_non_payer(env):
    env["naver"] = {"itemCode": "069500", "stockEndType": "etf", "totalInfos": []}
    assert kv.apply_kr_valuation("069500.KS", {"dividendYield": 0.0})["dividendYield"] is None


# ── 6. NaN·inf 금액 ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("v", [float("nan"), float("inf"), -float("inf")])
@pytest.mark.parametrize("cur", ["KRW", "USD", "TWD"])
def test_non_finite_amounts_are_unknown(v, cur):
    assert rw._fmt_amount(v, cur) == "—"
    assert rw._fmt_price(v, cur) == "—"


def test_in_bounds_rejects_non_finite():
    assert rw._in_bounds("dividendYield", float("nan")) is False
    assert rw._in_bounds("dividendYield", float("inf")) is False
    assert rw._in_bounds("dividendYield", 3.1) is True
    assert rw._in_bounds("dividendYield", None) is True


def test_nan_field_is_dropped_with_its_reason():
    raw = {"dividendYield": float("nan"), "ticker": "X"}
    (d,) = rw._sanitize_fundamentals(raw)
    assert raw["dividendYield"] is None and "NaN" in d["reason"]


def test_cagr_ignores_infinite_values():
    assert rw._annual_cagr_lines({"2023": {"total_revenue": 100.0},
                                  "2025": {"total_revenue": float("inf")}}) == []
    assert rw._annual_cagr_lines({"2023": {"total_revenue": 1e-300},
                                  "2025": {"total_revenue": 1e300}}) == []


# ── 7. 공용 캐시 데이터 버전 ──────────────────────────────────────────────────

def _hit(meta):
    return {"filename": "lens_005930KS_20261130_0542.md", "content": "## HEADER\n투자의견: BUY\n",
            "metadata": {"ticker": "005930.KS", "company": "삼성전자", "model_tier": "basic",
                         "quality_warnings": [], **meta},
            "created_at": "2026-11-30T05:42:45+00:00", "age_hours": 3.0, "author": "x"}


def test_shared_equity_report_from_before_this_deploy_is_not_reused(monkeypatch):
    from backend.routers import reports
    monkeypatch.setattr(reports, "find_fresh_shared_report", lambda *a, **k: _hit({}))
    assert reports._cached_shared_result("equity_research", "005930.KS", "basic", market="KR") is None
    cur = rw.report_data_version("equity_research")
    monkeypatch.setattr(reports, "find_fresh_shared_report",
                        lambda *a, **k: _hit({"data_version": cur}))
    out = reports._cached_shared_result("equity_research", "005930.KS", "basic", market="KR")
    assert out is not None and out["from_cache"] is True


def test_saved_reports_carry_the_data_version():
    import inspect
    from backend.routers import reports
    src = inspect.getsource(reports)
    assert '"data_version": report_data_version("equity_research")' in src
    assert '"data_version": report_data_version("industry_research")' in src


# ── 8. 한국 전날 브리핑의 원/달러 방향 ─────────────────────────────────────────

@pytest.mark.parametrize("chg, close, want", [
    (-0.47, 1345.6, "원/달러(하락 = 원화 강세 · 달러 약세): 1345.6 (-0.47%)"),
    (0.31, 1352.0, "원/달러(상승 = 원화 약세 · 달러 강세): 1352.0 (+0.31%)"),
    (0.0, 1350.0, "원/달러: 1350.0 (+0.00%)"),
])
def test_kr_brief_spells_out_krw_direction(chg, close, want):
    from backend.services import daily_report as dr
    prices = {"005930.KS": {"close": 71900, "chg_pct": -1.0, "day_pnl": -1000, "pos_val": 719_000,
                            "sector": "Technology"},
              "__KOSPI": {"close": 2600, "chg_pct": -1.1},
              "__USDKRW": {"close": close, "chg_pct": chg}}
    p = dr._build_prompt({"005930.KS": {"q": 10, "avg": 70000}, "CASH": {"q": 0}}, prices, {}, "KR")
    macro = next(ln for ln in p.splitlines() if "원/달러" in ln and "KOSDAQ" in ln)
    assert want in macro, macro
