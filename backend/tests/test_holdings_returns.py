"""
보유 종목 기준 수익 (운영자 결정 2026-12-03 — 현금 개념 삭제) — 손으로 계산할 수 있는 작은 시나리오로.

  · 평가손익률 곡선 — 그날 보유 평가액 − 매입원가(이동평균) ÷ 매입원가. 보유 0 이면 None
  · 일별 시간가중 수익률 r_t — 매수·매도의 점프는 빼고 가격 움직임만 (`holdings_returns` docstring)
  · 거래 표식 — 매도는 평균단가 기준 실현 손익·수익률
  · 기간 막대 — 1w(월~금) · 1m · 3m · 6m 경계·라벨, 같은 프레임의 비교 지수
  · 베타·변동성 — r_t 로
  · 엔드포인트 모양 — /equity-curve · /period-returns · /metrics (빈 포트폴리오 포함)

DB·네트워크 없이 잰다. 기대값은 전부 주석의 손 계산이다.
"""
from __future__ import annotations

import math
from datetime import date
from unittest import mock

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

from backend.services import holdings_returns as hr
from backend.services import portfolio_calculator as pc


@pytest.fixture(autouse=True)
def _no_session_trim():
    """프레임 날짜를 그대로 세션으로 — 확정 세션 자르기(시계)는 다른 파일이 잰다."""
    with mock.patch.object(pc, "_trim_to_session", lambda df, market="US": df):
        yield


def _t(i, d, ticker, typ, q, price, origin="user"):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": origin}


# ── 미국: 매수 → 가격 변동 → 추가 매수 → 일부 매도 → 전량 매도 → 재매수 ─────────────
#
#            10-30  11-02  11-03  11-04  11-05  11-06  11-09  11-10
#   AAPL       98    100    110    105    120    100     90     95
#   ^GSPC     990   1000   1010   1000   1020   1030   1000   1010
#   ^IXIC     495    500    505    500    510    515    500    505
#   거래            매수10   —    매수10   매도5  매도15    —    매수2
#                   @100        @104   @118   @101         @96

_US_DAYS = ["2026-10-30", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06",
            "2026-11-09", "2026-11-10"]
_US = pd.DataFrame({"AAPL": [98, 100, 110, 105, 120, 100, 90, 95],
                    "^GSPC": [990, 1000, 1010, 1000, 1020, 1030, 1000, 1010],
                    "^IXIC": [495, 500, 505, 500, 510, 515, 500, 505]},
                   index=pd.DatetimeIndex(_US_DAYS), dtype=float)
_US_LOG = [_t(1, "2026-11-02", "AAPL", "ADD", 10, 100.0),
           _t(2, "2026-11-04", "AAPL", "ADD", 10, 104.0),
           _t(3, "2026-11-05", "AAPL", "SOLD", 5, 118.0),
           _t(4, "2026-11-06", "AAPL", "SOLD", 15, 101.0),
           _t(5, "2026-11-10", "AAPL", "ADD", 2, 96.0)]
_R = [0.0,                                       # 11-02 종가에 샀다 — 체결가 = 종가
      0.10,                                      # 11-03 10 × (110 − 100) ÷ 1,000
      -40 / 2140,                                # 11-04 [10 × (105 − 110) + 10 × (105 − 104)] ÷ (1,100 + 1,040)
      290 / 2100,                                # 11-05 [20 × (120 − 105) + 5 × (118 − 120)] ÷ 2,100
      -285 / 1800,                               # 11-06 [15 × (100 − 120) + 15 × (101 − 100)] ÷ 1,800
      None,                                      # 11-09 보유 없음
      -2 / 192]                                  # 11-10 2 × (95 − 96) ÷ 192


def _us_book():
    return hr.build_book(_US_LOG, _US, "US", benchmarks=["^GSPC", "^IXIC"])


def test_the_curve_starts_at_the_first_trade_session_and_follows_cost_basis():
    book = _us_book()
    assert book.dates == _US_DAYS[1:], "곡선은 첫 거래 세션(11-02)부터다"
    pts = hr.curve_points(book)
    want = [  # (평가손익률 %, 평가액, 원가)
        (0.0, 1000.0, 1000.0),
        (10.0, 1100.0, 1000.0),
        ((2100 / 2040 - 1) * 100, 2100.0, 2040.0),     # 평단 102
        ((1800 / 1530 - 1) * 100, 1800.0, 1530.0),     # 5주 팔아 15주 · 원가 1,530
        (None, 0.0, 0.0),                              # 전량 매도 — 선이 끊긴다
        (None, 0.0, 0.0),
        ((190 / 192 - 1) * 100, 190.0, 192.0),
    ]
    for p, (rp, mv, cb) in zip(pts, want):
        assert p["market_value"] == pytest.approx(mv) and p["cost_basis"] == pytest.approx(cb)
        assert (p["return_pct"] is None) == (rp is None)
        if rp is not None:
            assert p["return_pct"] == pytest.approx(rp, abs=1e-4)


def test_the_daily_return_drops_the_trade_jumps():
    book = _us_book()
    for got, want in zip(book.daily_return, _R):
        assert (got is None) == (want is None)
        if want is not None:
            assert got == pytest.approx(want)


def test_sells_carry_realized_pnl_at_the_average_cost():
    marks = hr.trade_markers(_us_book(), {"AAPL": "Apple"})
    assert [(m["date"], m["side"], m["qty"], m["price"], m["amount"]) for m in marks] == [
        ("2026-11-02", "BUY", 10, 100.0, 1000.0), ("2026-11-04", "BUY", 10, 104.0, 1040.0),
        ("2026-11-05", "SELL", 5, 118.0, 590.0), ("2026-11-06", "SELL", 15, 101.0, 1515.0),
        ("2026-11-10", "BUY", 2, 96.0, 192.0)]
    s1, s2 = marks[2], marks[3]
    assert s1["realized_pnl"] == pytest.approx(80.0)                  # (118 − 102) × 5
    assert s1["realized_pct"] == pytest.approx((118 / 102 - 1) * 100, abs=1e-4)
    assert s2["realized_pnl"] == pytest.approx(-15.0)                 # (101 − 102) × 15
    assert s2["realized_pct"] == pytest.approx((101 / 102 - 1) * 100, abs=1e-4)
    assert all(m["realized_pnl"] is None and m["realized_pct"] is None
               for m in marks if m["side"] == "BUY")
    assert all(m["name"] == "Apple" and m["point_date"] == m["date"] for m in marks)
    # 실현 손익 합은 지표의 실현 손익과 같은 규칙이다
    assert s1["realized_pnl"] + s2["realized_pnl"] == pytest.approx(
        pc.realized_pnl_from_log(_US_LOG).pnl)


def test_weekly_bars_compound_the_daily_returns_and_compare_the_indices():
    book = _us_book()
    bars = hr.period_returns(book, "1w", date(2026, 11, 10), ["^GSPC", "^IXIC"])
    assert [(b["label"], b["start"], b["end"], b["partial"]) for b in bars] == [
        ("11/02 주", "2026-11-02", "2026-11-06", False),
        ("11/09 주", "2026-11-09", "2026-11-10", True)]          # 진행 중 — 끝은 오늘
    w1 = (1.1 * (1 - 40 / 2140) * (1 + 290 / 2100) * (1 - 285 / 1800) - 1) * 100
    assert bars[0]["portfolio_pct"] == pytest.approx(w1, abs=1e-4)
    # 지수는 기간 직전 세션 종가(10-30) → 기간 마지막 세션 종가(11-06)
    assert bars[0]["benchmarks"]["^GSPC"] == pytest.approx((1030 / 990 - 1) * 100, abs=1e-4)
    assert bars[0]["benchmarks"]["^IXIC"] == pytest.approx((515 / 495 - 1) * 100, abs=1e-4)
    assert bars[1]["portfolio_pct"] == pytest.approx(-2 / 192 * 100, abs=1e-4)     # 11-09 은 보유 없음
    assert bars[1]["benchmarks"]["^GSPC"] == pytest.approx((1010 / 1030 - 1) * 100, abs=1e-4)
    # 기간이 끝나는 날(금요일) 당일은 아직 진행 중이다 — 다음 날부터 확정 막대
    friday = hr.period_returns(book, "1w", date(2026, 11, 6), [])
    assert [(b["label"], b["partial"], b["end"]) for b in friday] == [("11/02 주", True, "2026-11-06")]
    saturday = hr.period_returns(book, "1w", date(2026, 11, 7), [])
    assert [(b["label"], b["partial"]) for b in saturday] == [("11/02 주", False)]


def test_monthly_quarterly_and_half_bars_cover_the_same_days():
    book = _us_book()
    total = hr.compound(book.daily_return) * 100
    for iv, label in (("1m", "2026.11"), ("3m", "2026 Q4"), ("6m", "2026 H2")):
        bars = hr.period_returns(book, iv, date(2026, 11, 10), ["^GSPC"])
        assert len(bars) == 1 and bars[0]["label"] == label and bars[0]["partial"] is True
        assert bars[0]["start"] == "2026-11-02", "첫 기간은 첫 거래 세션에서 시작한다"
        assert bars[0]["end"] == "2026-11-10"
        assert bars[0]["portfolio_pct"] == pytest.approx(total, abs=1e-4)
        assert bars[0]["benchmarks"]["^GSPC"] == pytest.approx((1010 / 990 - 1) * 100, abs=1e-4)


def test_trailing_returns_need_a_base_before_the_window():
    book = _us_book()
    # 최근 3 세션 = 11-06 · 11-09(보유 없음 — 건너뛴다) · 11-10
    assert hr.trailing_return(book, 3) == pytest.approx((1 - 285 / 1800) * (1 - 2 / 192) - 1)
    assert hr.trailing_return(book, 6) == pytest.approx(hr.compound(book.daily_return[1:]))
    assert hr.trailing_return(book, 7) is None, "첫 거래 세션 전으로 넘어가는 창 — 그때는 보유가 없었다"


# ── 같은 날 여러 거래 · 휴장일 · 장 전에 적은 거래 ──────────────────────────────

def test_a_same_day_buy_and_sell_counts_from_fill_to_fill():
    """첫 날 10주 @100 매수 · 4주 @103 매도, 종가 102.
    r = [10 × (102 − 100) + 4 × (103 − 102)] ÷ 1,000 = 2.4% · 실현 (103 − 100) × 4 = 12 (+3%)."""
    frame = pd.DataFrame({"AAPL": [99.0, 102.0]}, index=pd.to_datetime(["2026-11-02", "2026-11-03"]))
    log = [_t(1, "2026-11-03", "AAPL", "ADD", 10, 100.0), _t(2, "2026-11-03", "AAPL", "SOLD", 4, 103.0)]
    book = hr.build_book(log, frame, "US")
    assert book.daily_return == [pytest.approx(0.024)]
    assert book.market_value == [pytest.approx(612.0)] and book.cost_basis == [pytest.approx(600.0)]
    sell = hr.trade_markers(book)[1]
    assert sell["realized_pnl"] == pytest.approx(12.0) and sell["realized_pct"] == pytest.approx(3.0)


def test_a_trade_on_a_us_holiday_belongs_to_the_next_session():
    """추수감사절(11-26) 날짜의 매수는 11-27 세션 몫 — 그 점에 붙고 체결가부터 센다.
    토요일(11-28)에 적은 매수는 곡선 끝보다 늦다 — 마지막 점(지금 보유)에만 있고 r 에는 없다."""
    frame = pd.DataFrame({"AAPL": [100.0, 102.0]}, index=pd.to_datetime(["2026-11-25", "2026-11-27"]))
    log = [_t(1, "2026-11-25", "AAPL", "ADD", 10, 100.0),
           _t(2, "2026-11-26", "AAPL", "ADD", 10, 101.0),
           _t(3, "2026-11-28", "AAPL", "ADD", 5, 50.0)]
    book = hr.build_book(log, frame, "US")
    assert book.dates == ["2026-11-25", "2026-11-27"]
    # 11-27: [10 × (102 − 100) + 10 × (102 − 101)] ÷ (1,000 + 1,010)
    assert book.daily_return[1] == pytest.approx(30 / 2010)
    assert book.market_value[1] == pytest.approx(25 * 102.0), "토요일 매수가 마지막 점(지금 보유)에 없다"
    marks = hr.trade_markers(book)
    assert [m["point_date"] for m in marks] == ["2026-11-25", "2026-11-27", "2026-11-27"]


def test_a_registration_is_a_record_not_a_trade():
    """보유 등록(평단 $100, 그날 종가 $151)은 그날 +51% 가 아니다 — 그날 종가로 들어온 기록이다.
    곡선의 평가손익률에는 그 미실현 이익이 그대로 보인다 (평가액 − 원가)."""
    frame = pd.DataFrame({"NVDA": [150.0, 151.0, 160.0]},
                         index=pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"]))
    log = [_t(1, "2026-11-03", "NVDA", "ADD", 10, 100.0, origin="registration")]
    book = hr.build_book(log, frame, "US")
    assert book.daily_return[0] is None, "등록한 날의 수익률이 생겼다"
    assert book.daily_return[1] == pytest.approx(160 / 151 - 1)
    assert book.return_pct[0] == pytest.approx(51.0)
    assert hr.trade_markers(book)[0]["registration"] is True


# ── 한국 ─────────────────────────────────────────────────────────────────────────

def test_a_korean_book_in_won_against_kospi_and_kosdaq():
    """삼성전자 10주 @70,000 · 다음 날 2주 @72,000 매도 · 종가 70,000 → 71,000 → 73,000.
    r(10-02) = [10 × (71,000 − 70,000) + 2 × (72,000 − 71,000)] ÷ 700,000 = 12,000 ÷ 700,000
    r(10-05) = 8 × (73,000 − 71,000) ÷ 568,000. 지수는 같은 프레임 — 코스피·코스닥."""
    ss = "005930.KS"
    frame = pd.DataFrame({ss: [69_000.0, 70_000.0, 71_000.0, 73_000.0],
                          "^KS11": [2_500.0, 2_510.0, 2_520.0, 2_550.0],
                          "^KQ11": [800.0, 801.0, 805.0, 810.0]},
                         index=pd.to_datetime(["2026-09-30", "2026-10-01", "2026-10-02", "2026-10-05"]))
    log = [_t(1, "2026-10-01", ss, "ADD", 10, 70_000.0), _t(2, "2026-10-02", ss, "SOLD", 2, 72_000.0)]
    book = hr.build_book(log, frame, "KR", benchmarks=["^KS11", "^KQ11"])
    assert book.daily_return == [pytest.approx(0.0), pytest.approx(12_000 / 700_000),
                                 pytest.approx(16_000 / 568_000)]
    assert hr.trade_markers(book)[1]["realized_pnl"] == pytest.approx(4_000.0)   # (72,000 − 70,000) × 2
    bars = hr.period_returns(book, "1m", date(2026, 10, 20), ["^KS11", "^KQ11"])
    assert [b["label"] for b in bars] == ["2026.10"]
    assert bars[0]["benchmarks"] == {"^KS11": pytest.approx((2550 / 2500 - 1) * 100, abs=1e-4),
                                     "^KQ11": pytest.approx((810 / 800 - 1) * 100, abs=1e-4)}


# ── 기간 경계 · 라벨 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("d, iv, bounds, label", [
    (date(2026, 12, 31), "1w", (date(2026, 12, 28), date(2027, 1, 1)), "12/28 주"),
    (date(2026, 11, 7), "1w", (date(2026, 11, 2), date(2026, 11, 6)), "11/02 주"),     # 토요일
    (date(2026, 2, 15), "1m", (date(2026, 2, 1), date(2026, 2, 28)), "2026.02"),
    (date(2026, 12, 3), "1m", (date(2026, 12, 1), date(2026, 12, 31)), "2026.12"),
    (date(2026, 5, 20), "3m", (date(2026, 4, 1), date(2026, 6, 30)), "2026 Q2"),
    (date(2026, 10, 1), "3m", (date(2026, 10, 1), date(2026, 12, 31)), "2026 Q4"),
    (date(2026, 6, 30), "6m", (date(2026, 1, 1), date(2026, 6, 30)), "2026 H1"),
    (date(2026, 7, 1), "6m", (date(2026, 7, 1), date(2026, 12, 31)), "2026 H2"),
])
def test_period_bounds_and_labels(d, iv, bounds, label):
    assert hr.period_bounds(d, iv) == bounds
    assert hr.period_label(bounds[0], iv) == label


def test_bars_run_from_the_first_trade_to_today_across_a_year_end():
    frame = pd.DataFrame({"AAPL": [100.0, 101.0, 102.0]},
                         index=pd.to_datetime(["2026-12-30", "2026-12-31", "2027-01-04"]))
    book = hr.build_book([_t(1, "2026-12-30", "AAPL", "ADD", 1, 100.0)], frame, "US")
    weeks = hr.period_returns(book, "1w", date(2027, 1, 13), [])
    assert [w["label"] for w in weeks] == ["12/28 주", "01/04 주", "01/11 주"]
    assert weeks[-1]["portfolio_pct"] is None and weeks[-1]["partial"] is True, \
        "보유 기간이 아닌 막대(이번 주 행이 아직 없다)는 값이 없다 — 0 이 아니다"
    assert [m["label"] for m in hr.period_returns(book, "1m", date(2027, 1, 13), [])] == \
        ["2026.12", "2027.01"]
    with pytest.raises(ValueError):
        hr.period_returns(book, "2w", date(2027, 1, 13), [])


# ── 빈 것 · 모르는 것 ────────────────────────────────────────────────────────────

def test_an_empty_ledger_has_no_points_no_bars_and_no_risk():
    book = hr.build_book([], _US, "US", benchmarks=["^GSPC"])
    assert book.is_empty and hr.curve_points(book) == [] and hr.trade_markers(book) == []
    assert hr.period_returns(book, "1m", date(2026, 11, 10), ["^GSPC"]) == []
    assert hr.risk_stats(book, "^GSPC") == {"volatility_pct": None, "volatility_days": 0,
                                            "portfolio_beta": None, "beta_days": 0,
                                            "alpha_vs_benchmark": None}


def test_an_unpriced_holding_is_at_cost_in_value_but_not_in_the_return():
    """AAPL 10주(시세 있음, 원가 1,000 → 1,100) + ZZZZ 5주(시세 없음, 원가 100).
    평가액 1,200 · 원가 1,100 · 평가손익률은 시세 있는 것만 10% (원가 평가 0% 로 희석하지 않는다)."""
    frame = pd.DataFrame({"AAPL": [100.0, 110.0]}, index=pd.to_datetime(["2026-11-02", "2026-11-03"]))
    log = [_t(1, "2026-11-02", "AAPL", "ADD", 10, 100.0), _t(2, "2026-11-02", "ZZZZ", "ADD", 5, 20.0)]
    book = hr.build_book(log, frame, "US")
    assert book.market_value[-1] == pytest.approx(1_200.0) and book.cost_basis[-1] == pytest.approx(1_100.0)
    assert book.return_pct[-1] == pytest.approx(10.0)
    assert book.daily_return[-1] == pytest.approx(0.10), "시세 없는 종목이 r_t 분모에 섞였다"
    only_unpriced = hr.build_book([_t(2, "2026-11-02", "ZZZZ", "ADD", 5, 20.0)], frame, "US")
    assert only_unpriced.return_pct == [None, None] and only_unpriced.daily_return == [None, None]
    assert only_unpriced.market_value == [pytest.approx(100.0), pytest.approx(100.0)]


# ── 베타 · 변동성 ────────────────────────────────────────────────────────────────

def _risk_frame(days: int):
    idx = pd.bdate_range("2026-01-05", periods=days)
    b = 0.01 * np.sin(np.arange(days))                    # 지수 일수익률
    bench = 1000 * np.cumprod(1 + b)
    stock = 100 * np.cumprod(1 + 2 * b)                   # 지수의 정확히 2배로 움직인다
    return pd.DataFrame({"AAPL": stock, "^GSPC": bench}, index=idx), idx


def test_beta_and_volatility_from_the_daily_returns():
    frame, idx = _risk_frame(120)
    log = [_t(1, idx[0].strftime("%Y-%m-%d"), "AAPL", "ADD", 10, float(frame["AAPL"].iloc[0]))]
    book = hr.build_book(log, frame, "US", benchmarks=["^GSPC"])
    stats = hr.risk_stats(book, "^GSPC")
    assert stats["portfolio_beta"] == pytest.approx(2.0, abs=1e-6)
    assert stats["beta_days"] == 119                       # 첫 날은 전 세션 지수 종가가 프레임 밖
    r = np.array([x for x in book.daily_return if x is not None])
    assert stats["volatility_pct"] == pytest.approx(np.std(r, ddof=1) * math.sqrt(252) * 100, abs=1e-3)
    assert stats["volatility_days"] == 120


def test_too_few_days_is_unknown_not_zero():
    frame, idx = _risk_frame(30)
    log = [_t(1, idx[0].strftime("%Y-%m-%d"), "AAPL", "ADD", 10, float(frame["AAPL"].iloc[0]))]
    stats = hr.risk_stats(hr.build_book(log, frame, "US", benchmarks=["^GSPC"]), "^GSPC")
    assert stats["portfolio_beta"] is None and stats["beta_days"] == 29        # 60 미만
    assert stats["volatility_pct"] is not None                                 # 20 이상
    short = hr.build_book(log, frame.iloc[:10], "US", benchmarks=["^GSPC"])
    assert hr.risk_stats(short, "^GSPC")["volatility_pct"] is None             # 20 미만


# ── 엔드포인트 모양 ──────────────────────────────────────────────────────────────

@pytest.fixture
def api(monkeypatch):
    """라우터를 실물로 — 저장소·가격 프레임·실시간·이름만 바꾼다."""
    from backend.routers import portfolio as prt
    from backend.services import market_data

    state = {"holdings": {"AAPL": {"q": 2, "avg": 96.0, "sector": "Tech"}}, "log": list(_US_LOG)}
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market="US": dict(state["holdings"]))
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market="US": list(state["log"]))
    # 분석 엔드포인트는 보유·거래 기록을 한 커넥션으로 읽는다 (`get_ledger`, 2026-12-04)
    monkeypatch.setattr(prt, "get_ledger",
                        lambda uid, market="US": (prt.get_holdings(uid, market), prt.get_trade_log(uid, market)))
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: _US.copy())
    # 체결가 종가 이력 — 이 시나리오는 배당이 없어 수정 종가와 같다 (배당 시나리오는 아래 따로)
    monkeypatch.setattr(prt, "unadjusted_closes",
                        lambda tickers: {t: _US[t].copy() for t in tickers if t in _US.columns})
    monkeypatch.setattr(prt, "_inject_live", lambda df, market=None, extended_out=None: df)
    monkeypatch.setattr(prt, "_get_live_prices", lambda tickers: {})
    monkeypatch.setattr(prt, "_ensure_prev_close", lambda df, tickers: df)
    monkeypatch.setattr(prt, "_market_today", lambda market: date(2026, 11, 10))
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, market=None: {t: f"{t} Inc." for t in tickers})
    monkeypatch.setattr(market_data, "volatility_index", lambda market: {"value": None})
    return prt, state


def test_equity_curve_response_shape(api):
    prt, _ = api
    out = prt.get_equity_curve(_auth={"uid": "u"}, market="US")
    assert set(out) == {"points", "trades", "holding_tickers", "is_empty", "as_of", "session",
                        "price_basis", "adjusted_tickers", "split_unavailable"}
    assert out["price_basis"] == "traded" and out["adjusted_tickers"] == []
    assert out["split_unavailable"] == []           # 분할 이력을 다 알았다 (conftest — 분할 없음)
    assert out["is_empty"] is False and out["as_of"] == "2026-11-10"
    assert out["points"] == hr.curve_points(_us_book(), holdings=True)
    assert set(out["points"][0]) == {"date", "return_pct", "market_value", "cost_basis", "holdings"}
    assert out["holding_tickers"] == [{"ticker": "AAPL", "name": "AAPL Inc."}]
    assert out["points"][0]["holdings"] == [[0, 1000.0, 1000.0, 0.0]]
    assert out["points"][5]["holdings"] == [], "11-09 는 보유가 없다"
    t = out["trades"][2]
    assert {k: t[k] for k in ("date", "ticker", "name", "side", "qty", "price", "amount",
                              "realized_pnl")} == {
        "date": "2026-11-05", "ticker": "AAPL", "name": "AAPL Inc.", "side": "SELL", "qty": 5,
        "price": 118.0, "amount": 590.0, "realized_pnl": 80.0}
    assert "benchmark_pct" not in out["points"][0], "곡선에는 지수 비교선이 없다 (기간 막대에서 비교)"


def test_period_returns_response_shape_and_validation(api):
    prt, _ = api
    out = prt.get_period_returns(interval="1w", _auth={"uid": "u"}, market="US")
    assert out["interval"] == "1w" and out["is_empty"] is False
    assert out["benchmarks"] == [{"symbol": "^GSPC", "label": "S&P 500"},
                                 {"symbol": "^IXIC", "label": "NASDAQ"}]
    assert [p["label"] for p in out["periods"]] == ["11/02 주", "11/09 주"]
    assert set(out["periods"][0]["benchmarks"]) == {"^GSPC", "^IXIC"}
    t = out["periods"][0]["tickers"]
    assert [(x["ticker"], x["name"]) for x in t] == [("AAPL", "AAPL Inc.")]
    assert set(t[0]) == {"ticker", "name", "pct", "contribution_pct", "partial_hold"}
    with pytest.raises(HTTPException) as e:
        prt.get_period_returns(interval="2w", _auth={"uid": "u"}, market="US")
    assert e.value.status_code == 400


def test_metrics_are_holdings_only(api):
    prt, _ = api
    m = prt.get_metrics(_auth={"uid": "u"}, market="US")
    for gone in ("total_equity", "stock_value", "cash_value", "beta_counted", "beta_value_share"):
        assert gone not in m
    assert m["holdings_value"] == pytest.approx(2 * 95.0)
    assert m["total_return_pct"] == pytest.approx((95 / 96 - 1) * 100, abs=1e-4)
    assert m["realized_pnl"] == pytest.approx(65.0)                 # 80 − 15
    assert m["today_change_pct"] == pytest.approx(-2 / 192 * 100, abs=1e-3)
    assert m["perf_1w"] == pytest.approx(hr.trailing_return(_us_book(), 5) * 100, abs=1e-4)
    for k in ("volatility_pct", "volatility_days", "portfolio_beta", "beta_days"):
        assert k in m


@pytest.mark.parametrize("market", ["US", "KR"])
def test_an_empty_portfolio_is_200_with_is_empty(api, market):
    prt, state = api
    state["holdings"], state["log"] = {}, []
    curve = prt.get_equity_curve(_auth={"uid": "u"}, market=market)
    assert curve == {"points": [], "trades": [], "holding_tickers": [], "is_empty": True,
                     "as_of": None, "session": None}
    bars = prt.get_period_returns(interval="1m", _auth={"uid": "u"}, market=market)
    assert bars["is_empty"] is True and bars["periods"] == []
    from backend.services.markets import period_benchmarks_for
    assert bars["benchmarks"] == period_benchmarks_for(market)


def test_the_period_benchmarks_come_from_markets():
    from backend.services.markets import period_benchmarks_for
    assert period_benchmarks_for("KR") == [{"symbol": "^KS11", "label": "코스피"},
                                           {"symbol": "^KQ11", "label": "코스닥"}]
    assert [b["symbol"] for b in period_benchmarks_for("US")] == ["^GSPC", "^IXIC"]
