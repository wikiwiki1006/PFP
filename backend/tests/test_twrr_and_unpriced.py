"""
기간 수익률·1D 는 **시간가중(TWRR)** 이고, 시세 없는 보유는 **원가로 평가**한다.

    P-4  $500 출금이 1WEEK 를 −4.46% → −6.66% 로 만들었다. 같은 날 큰 입·출금이 −100%.
    P-10 전량 매도 뒤(전부 현금) 1DAY 가 −100%.
    P-7  시세 없는 보유가 현재가 0 · −100% 로 보였고, 총자산(제외)과 곡선(원가)이 갈렸다.
    +    보유 정정(ADJUST)은 기록을 고친 것이지 성과가 아니다.
    +    전부 출금해 비었던 구간 뒤 TWRR 지수가 1.0 으로 꺾이면 안 된다 (통합 검토 2).

전부 계산기 단위 검사다 (DB 없음). 기대값을 상수로 박지 않는 곳은 **같은 이력에서
현금흐름만 뺀 대조군**과 비교한다 — 현금흐름이 성과로 새면 둘이 갈린다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.services import portfolio_calculator as pc

_IDX = pd.bdate_range("2026-08-03", periods=60)
# 30일 횡보 뒤 상승 — 기간 수익률이 0 이 아니게.
_PX = pd.DataFrame({"AAPL": np.r_[np.full(30, 100.0), np.linspace(100.0, 130.0, 30)]}, index=_IDX)
_D = [d.strftime("%Y-%m-%d") for d in _IDX]


def _metrics(holdings, log, prices=_PX, **kw):
    rp, _h, _i, _cf, eq = pc.build_return_pct_curve(holdings, log, prices)
    return pc.calculate_metrics(holdings, prices, eq, trade_log=log,
                                twrr_curve=(rp, eq), **kw)


_BASE = [
    {"id": 1, "date": _D[0], "ticker": "CASH", "type": "DEPOSIT", "q": 20_000, "price": 1},
    {"id": 2, "date": _D[0], "ticker": "AAPL", "type": "ADD", "q": 100, "price": 100.0},
]
_HOLD = {"AAPL": {"q": 100, "avg": 100.0}, "CASH": {"q": 10_000}}


# ── P-4 ─────────────────────────────────────────────────────────────────────────

# 마지막 10일이 평평한 가격 — 그 구간의 운용 성과는 정확히 0 이다. 그 구간에 입·출금이
# 있어도 0 이어야 한다 (자산 원값 비율이면 출금만큼 음수가 된다).
_FLAT_END = pd.DataFrame({"AAPL": np.r_[np.linspace(90.0, 120.0, 50), np.full(10, 120.0)]},
                         index=_IDX)


def test_a_withdrawal_is_not_a_loss_in_perf_1w():
    log = _BASE + [{"id": 3, "date": _D[-3], "ticker": "CASH", "type": "WITHDRAW",
                    "q": 500, "price": 1}]
    hold = {"AAPL": {"q": 100, "avg": 100.0}, "CASH": {"q": 9_500}}
    out = _metrics(hold, log, prices=_FLAT_END)
    assert out["perf_1w"] == pytest.approx(0.0, abs=1e-9), (
        "a $500 withdrawal in a flat week was reported as performance (P-4)")


def test_a_withdrawal_on_the_last_day_leaves_the_period_return_alone():
    """흐름은 장 마감 시점이다 — 마지막 날 출금은 그날까지의 성과를 바꾸지 않는다."""
    log = _BASE + [{"id": 3, "date": _D[-1], "ticker": "CASH", "type": "WITHDRAW",
                    "q": 500, "price": 1}]
    hold = {"AAPL": {"q": 100, "avg": 100.0}, "CASH": {"q": 9_500}}
    base, out = _metrics(_HOLD, _BASE), _metrics(hold, log)
    assert base["perf_1w"] is not None and base["perf_1m"] is not None
    assert out["perf_1w"] == pytest.approx(base["perf_1w"], abs=1e-6)
    assert out["perf_1m"] == pytest.approx(base["perf_1m"], abs=1e-6)


def test_a_huge_deposit_and_withdrawal_on_one_day_is_not_minus_100():
    big = 10_000_000_000_000
    log = _BASE + [
        {"id": 3, "date": _D[-4], "ticker": "CASH", "type": "DEPOSIT", "q": big, "price": 1},
        {"id": 4, "date": _D[-4], "ticker": "CASH", "type": "WITHDRAW", "q": big, "price": 1},
    ]
    base, out = _metrics(_HOLD, _BASE), _metrics(_HOLD, log)
    assert out["perf_1w"] != pytest.approx(-100.0)
    assert out["perf_1w"] == pytest.approx(base["perf_1w"], abs=1e-6)


def test_a_deposit_and_a_withdrawal_on_different_days_is_not_performance():
    log = _BASE + [
        {"id": 3, "date": _D[-5], "ticker": "CASH", "type": "DEPOSIT", "q": 1_000_000, "price": 1},
        {"id": 4, "date": _D[-2], "ticker": "CASH", "type": "WITHDRAW", "q": 1_000_000, "price": 1},
    ]
    out = _metrics(_HOLD, log, prices=_FLAT_END)
    assert out["perf_1w"] == pytest.approx(0.0, abs=1e-9)


# ── P-10 · 1D 폴백 ─────────────────────────────────────────────────────────────

def test_all_cash_after_a_full_sale_is_not_minus_100():
    """마지막 날 전량 매도 → 전부 현금. 그날 성과는 '매도가 vs 어제 종가' 이고 −100% 가 아니다."""
    sale_px = float(_PX["AAPL"].iloc[-1])
    log = _BASE + [{"id": 3, "date": _D[-1], "ticker": "AAPL", "type": "SOLD",
                    "q": 100, "price": sale_px}]
    hold = {"CASH": {"q": 10_000 + 100 * sale_px}}
    out = _metrics(hold, log)
    prev = float(_PX["AAPL"].iloc[-2])
    # 그날 성과 = 주식 100주의 (매도가 − 어제 종가) ÷ 어제 총자산(주식 + 현금 10,000)
    expected = 100 * (sale_px - prev) / (100 * prev + 10_000) * 100
    assert out["today_change_pct"] != pytest.approx(-100.0)
    assert out["today_change_pct"] == pytest.approx(expected, abs=1e-4)


def test_all_cash_for_days_has_a_flat_day():
    log = _BASE + [{"id": 3, "date": _D[-10], "ticker": "AAPL", "type": "SOLD",
                    "q": 100, "price": float(_PX["AAPL"].iloc[-10])}]
    out = _metrics({"CASH": {"q": 1.0}}, log)
    assert out["today_change_pct"] == pytest.approx(0.0, abs=1e-9)


def test_todays_deposit_is_not_todays_performance_on_the_fallback_path():
    """raw_df 가 없으면 1D 는 곡선 폴백이다. 예전에는 자산 원값 비율이라 오늘 입금이
    그대로 '상승' 이었다."""
    log = _BASE + [{"id": 3, "date": _D[-1], "ticker": "CASH", "type": "DEPOSIT",
                    "q": 50_000, "price": 1}]
    hold = {"AAPL": {"q": 100, "avg": 100.0}, "CASH": {"q": 60_000}}
    base, out = _metrics(_HOLD, _BASE), _metrics(hold, log)
    assert out["today_change_pct"] == pytest.approx(base["today_change_pct"], abs=1e-6)


# ── 비웠다 다시 채운 계좌 (통합 검토 2) ────────────────────────────────────────

def test_the_twrr_index_carries_through_an_empty_stretch():
    """전부 팔고 전부 출금한 뒤 다시 입금하면, 빈 구간에서 누적 수익률이 0 으로 꺾이면
    안 된다. 꺾이면 그 점을 기준으로 잰 기간 수익률이 1/누적 − 1 이 된다."""
    sell_px = float(_PX["AAPL"].iloc[40])
    log = _BASE + [
        {"id": 3, "date": _D[40], "ticker": "AAPL", "type": "SOLD", "q": 100, "price": sell_px},
        {"id": 4, "date": _D[41], "ticker": "CASH", "type": "WITHDRAW",
         "q": 10_000 + 100 * sell_px, "price": 1},
        {"id": 5, "date": _D[50], "ticker": "CASH", "type": "DEPOSIT", "q": 5_000, "price": 1},
    ]
    rp, *_rest = pc.build_return_pct_curve({"CASH": {"q": 5_000}}, log, _PX)
    cum_at_exit = float(rp.iloc[41])
    assert cum_at_exit > 0, "전제: 나갈 때 이익이었다"
    for i in range(42, len(_IDX)):
        assert float(rp.iloc[i]) == pytest.approx(cum_at_exit, abs=1e-9), (
            f"day {i}: cumulative TWRR moved while the account held only cash/nothing")
    out = _metrics({"CASH": {"q": 5_000}}, log)
    assert out["perf_1w"] == pytest.approx(0.0, abs=1e-9)


# ── ADJUST 는 성과가 아니다 ─────────────────────────────────────────────────────

def test_a_holding_correction_is_not_performance():
    """✎ 로 100주를 40주로 고치면 평가액이 줄지만 그건 손실이 아니다."""
    log = _BASE + [{"id": 3, "date": _D[-3], "ticker": "AAPL", "type": "ADJUST",
                    "q": -60, "price": -6_000.0, "memo": "보유 정정"}]
    hold = {"AAPL": {"q": 40, "avg": 100.0}, "CASH": {"q": 10_000}}
    base, out = _metrics(_HOLD, _BASE), _metrics(hold, log)
    # 같은 가격 경로에서 주식 비중만 달라졌다 — 정정 전후의 하루 수익률이 일관되면 된다.
    # 핵심: 정정한 날에 −(60주 평가액) 만큼의 손실이 찍히지 않는다.
    rp, *_r = pc.build_return_pct_curve(hold, log, _PX)
    day = _IDX.get_loc(pd.Timestamp(_D[-3]))
    f_adj = (1 + rp.iloc[day] / 100) / (1 + rp.iloc[day - 1] / 100) - 1
    assert f_adj > -0.01, f"the correction day shows a loss of {f_adj:.2%}"
    assert out["perf_1w"] is not None and out["perf_1w"] > 0


def test_adjust_changes_the_cost_basis_not_the_realized_pnl():
    log = [
        {"id": 1, "date": "2026-01-02", "ticker": "AAPL", "type": "ADD", "q": 10, "price": 100.0},
        {"id": 2, "date": "2026-01-03", "ticker": "AAPL", "type": "ADJUST", "q": -2, "price": -200.0},
        {"id": 3, "date": "2026-01-04", "ticker": "AAPL", "type": "SOLD", "q": 8, "price": 150.0},
    ]
    r = pc.realized_pnl_from_log(log)
    assert r.reason is None and r.sales == 1
    assert r.pnl == pytest.approx(8 * 50.0)


def test_the_equity_curve_applies_an_adjustment_without_touching_cash():
    log = _BASE + [{"id": 3, "date": _D[-3], "ticker": "AAPL", "type": "ADJUST",
                    "q": -60, "price": -6_000.0}]
    curve = pc.build_equity_curve({"AAPL": {"q": 40, "avg": 100.0}}, log, _PX)
    last = float(_PX["AAPL"].iloc[-1])
    assert float(curve.iloc[-1]) == pytest.approx(10_000 + 40 * last)


# ── P-7 시세 없는 보유 ──────────────────────────────────────────────────────────

_UNPRICED_HOLD = {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"},
                  "ZZZZNOTREAL": {"q": 5, "avg": 20.0, "sector": "Other"},
                  "CASH": {"q": 1_000}}


def test_an_unpriced_holding_is_valued_at_cost_not_zero():
    rows = pc.get_holdings_detail(_UNPRICED_HOLD, _PX[["AAPL"]].tail(5), fallback_df=_PX)
    z = next(r for r in rows if r["ticker"] == "ZZZZNOTREAL")
    assert z["price_source"] == "cost"
    assert z["current_price"] is None and z["pnl_pct"] is None and z["pnl"] is None
    assert z["market_value"] == pytest.approx(100.0)
    assert z["weight"] and z["weight"] > 0
    a = next(r for r in rows if r["ticker"] == "AAPL")
    assert a["price_source"] == "close" and a["current_price"] == pytest.approx(130.0)


def test_last_db_close_fills_a_holding_without_recent_observations():
    sparse = _PX[["AAPL"]].tail(5)
    fb = _PX.copy()
    fb["OLD"] = np.r_[np.full(20, 50.0), np.full(40, np.nan)]
    hold = {"AAPL": {"q": 1, "avg": 100.0}, "OLD": {"q": 2, "avg": 40.0}}
    rows = pc.get_holdings_detail(hold, sparse, fallback_df=fb)
    old = next(r for r in rows if r["ticker"] == "OLD")
    assert old["price_source"] == "last_close" and old["current_price"] == pytest.approx(50.0)


def test_total_equity_and_the_curve_agree_on_an_unpriced_holding():
    """총자산(이제 원가 포함)과 곡선 마지막 점이 같은 규칙이다. 예전 한국 실측:
    곡선 ₩7,101,000 vs 총자산 ₩6,170,000 (차이 = 시세 없는 두 종목 원가)."""
    log = [
        {"id": 1, "date": _D[0], "ticker": "CASH", "type": "DEPOSIT", "q": 2_100, "price": 1},
        {"id": 2, "date": _D[0], "ticker": "AAPL", "type": "ADD", "q": 10, "price": 100.0},
        {"id": 3, "date": _D[1], "ticker": "ZZZZNOTREAL", "type": "ADD", "q": 5, "price": 20.0},
    ]
    out = _metrics(_UNPRICED_HOLD, log, raw_df=_PX[["AAPL"]].tail(5))
    curve = pc.build_equity_curve(_UNPRICED_HOLD, log, _PX)
    assert out["total_equity"] == pytest.approx(float(curve.iloc[-1]), abs=0.01)
    assert out["total_equity"] == pytest.approx(1_000 + 10 * 130.0 + 5 * 20.0, abs=0.01)
    # 수익률은 시세가 있는 종목만 — 원가 평가(0%)로 희석하지 않는다
    assert out["total_return_pct"] == pytest.approx(30.0, abs=1e-6)
    assert out["priced_counted"] == 1 and out["priced_holdings"] == 2
    assert out["at_cost_value"] == pytest.approx(100.0)
    assert out["stock_value"] == pytest.approx(out["total_equity"] - out["cash_value"], abs=0.01)


def test_an_event_after_the_last_price_row_reaches_the_curve():
    """주말에 기록한 정정·입금은 다음 거래일 행이 생기기 전에도 곡선 마지막 점에 있다.
    예전에는 마지막 가격 행보다 늦은 사건을 버려, 총자산과 곡선이 그 금액만큼 갈렸다."""
    sunday = (_IDX[-1] + pd.Timedelta(days=2)).strftime("%Y-%m-%d")
    log = _BASE + [
        {"id": 3, "date": sunday, "ticker": "CASH", "type": "DEPOSIT", "q": 1_000, "price": 1},
        {"id": 4, "date": sunday, "ticker": "ZZZZNOTREAL", "type": "ADJUST", "q": 5, "price": 100.0},
    ]
    hold = {"AAPL": {"q": 100, "avg": 100.0}, "CASH": {"q": 11_000},
            "ZZZZNOTREAL": {"q": 5, "avg": 20.0}}
    want = 11_000 + 100 * float(_PX["AAPL"].iloc[-1]) + 100.0
    assert float(pc.build_equity_curve(hold, log, _PX).iloc[-1]) == pytest.approx(want)
    *_r, eq = pc.build_return_pct_curve(hold, log, _PX)
    assert float(eq.iloc[-1]) == pytest.approx(want)
