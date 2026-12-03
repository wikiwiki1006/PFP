"""
기간 수익률·1D 는 **보유 종목의 시간가중 수익률**이고, 시세 없는 보유는 **원가로 평가**한다.

현금 개념이 없어진 뒤(운영자 결정 2026-12-03)의 모양이다. 예전 이 파일은 입출금이 성과로
새지 않는지(P-4)를 쟀다 — 입출금이 없어졌으므로 같은 질문을 **매수·매도**로 다시 묻는다:
그날 산 돈·판 돈은 성과가 아니다(체결가부터·체결가까지만 센다).

    P-10 전량 매도 뒤 1DAY 가 −100% 였다 → 이제 매도가 대비 전일 종가
    P-7  시세 없는 보유가 현재가 0 · −100% 로 보였고, 평가액(제외)과 곡선(원가)이 갈렸다
    +    보유 정정(ADJUST)은 기록을 고친 것이지 성과가 아니다
    +    다 팔고 비었던 구간은 r_t 가 없다 — 누적이 0 으로 꺾이지 않는다

전부 계산기 단위 검사다 (DB 없음).
"""
from __future__ import annotations

from unittest import mock

import numpy as np
import pandas as pd
import pytest

from backend.services import holdings_returns as hr
from backend.services import portfolio_calculator as pc

_IDX = pd.bdate_range("2026-08-03", periods=60)
# 30일 횡보 뒤 상승 — 기간 수익률이 0 이 아니게.
_PX = pd.DataFrame({"AAPL": np.r_[np.full(30, 100.0), np.linspace(100.0, 130.0, 30)]}, index=_IDX)
_D = [d.strftime("%Y-%m-%d") for d in _IDX]


@pytest.fixture(autouse=True)
def _no_session_trim():
    """프레임 날짜가 과거라 확정 세션 자르기는 아무것도 안 하지만, 시계에 기대지 않게 끈다."""
    with mock.patch.object(pc, "_trim_to_session", lambda df, market="US": df):
        yield


def _metrics(holdings, log, prices=_PX, **kw):
    return pc.calculate_metrics(holdings, prices, trade_log=log, **kw)


_BASE = [{"id": 2, "date": _D[0], "ticker": "AAPL", "type": "ADD", "q": 100, "price": 100.0}]
_HOLD = {"AAPL": {"q": 100, "avg": 100.0}}

# 마지막 10일이 평평한 가격 — 그 구간의 보유 종목 성과는 정확히 0 이다.
_FLAT_END = pd.DataFrame({"AAPL": np.r_[np.linspace(90.0, 120.0, 50), np.full(10, 120.0)]},
                         index=_IDX)


# ── 매매로 생긴 점프는 성과가 아니다 ────────────────────────────────────────────

def test_buying_more_at_the_close_in_a_flat_week_is_not_performance():
    """평평한 주에 종가로 더 사면 평가액은 늘지만 1WEEK 는 0 이다 (예전 P-4 의 매수판)."""
    log = _BASE + [{"id": 3, "date": _D[-3], "ticker": "AAPL", "type": "ADD", "q": 500,
                    "price": 120.0}]
    out = _metrics({"AAPL": {"q": 600, "avg": 116.67}}, log, prices=_FLAT_END)
    assert out["perf_1w"] == pytest.approx(0.0, abs=1e-9)


def test_selling_at_the_close_in_a_flat_week_is_not_performance():
    log = _BASE + [{"id": 3, "date": _D[-3], "ticker": "AAPL", "type": "SOLD", "q": 60,
                    "price": 120.0}]
    out = _metrics({"AAPL": {"q": 40, "avg": 100.0}}, log, prices=_FLAT_END)
    assert out["perf_1w"] == pytest.approx(0.0, abs=1e-9)


def test_a_buy_below_the_close_counts_from_the_fill_price():
    """체결가 115 에 산 날 종가 120 이면 그 매수분은 그날 +4.35% 다 — 분모에 매수 금액이 든다."""
    log = _BASE + [{"id": 3, "date": _D[-1], "ticker": "AAPL", "type": "ADD", "q": 100,
                    "price": 115.0}]
    with mock.patch.object(pc, "_trim_to_session", lambda df, market="US": df):
        book = hr.build_book(log, _FLAT_END, "US")
    # 전 세션 보유 100주(120→120, 0) + 매수 100주(115→120, +500) ÷ (12,000 + 11,500)
    assert book.daily_return[-1] == pytest.approx(500 / 23_500)


# ── P-10 · 1D 폴백 ─────────────────────────────────────────────────────────────

def test_a_full_sale_on_the_last_day_is_not_minus_100():
    """마지막 날 전량 매도. 그날 성과는 '매도가 vs 어제 종가' 이고 −100% 가 아니다 (원장 폴백 경로)."""
    sale_px = float(_PX["AAPL"].iloc[-1]) - 1.0
    log = _BASE + [{"id": 3, "date": _D[-1], "ticker": "AAPL", "type": "SOLD",
                    "q": 100, "price": sale_px}]
    out = _metrics({}, log)
    prev = float(_PX["AAPL"].iloc[-2])
    expected = (sale_px - prev) / prev * 100
    assert out["today_change_pct"] != pytest.approx(-100.0)
    assert out["today_change_pct"] == pytest.approx(expected, abs=1e-4)


def test_days_with_nothing_held_have_no_return():
    """다 판 뒤의 날은 r_t 가 없다 — 0% (보합) 로 위장하지 않는다 (계약: 보유 0 · 매수 없음 → 없음)."""
    log = _BASE + [{"id": 3, "date": _D[-10], "ticker": "AAPL", "type": "SOLD",
                    "q": 100, "price": float(_PX["AAPL"].iloc[-10])}]
    out = _metrics({}, log)
    assert out["today_change_pct"] is None
    assert out["perf_1w"] is None, "한 주 내내 보유가 없었다 — 값이 없다"


# ── 비웠다 다시 채운 계좌 ──────────────────────────────────────────────────────

def test_an_empty_stretch_neither_resets_nor_moves_the_return():
    """전부 팔고 쉬다 다시 사면, 빈 구간의 날은 수익률이 없고(None), 기간 수익률은 보유한
    날들만 이어 붙인다 — 빈 구간이 0 으로 꺾이거나 1/누적 − 1 이 되지 않는다."""
    sell_px = float(_PX["AAPL"].iloc[40])
    rebuy = float(_PX["AAPL"].iloc[50])
    log = _BASE + [
        {"id": 3, "date": _D[40], "ticker": "AAPL", "type": "SOLD", "q": 100, "price": sell_px},
        {"id": 4, "date": _D[50], "ticker": "AAPL", "type": "ADD", "q": 10, "price": rebuy},
    ]
    book = hr.build_book(log, _PX, "US")
    assert all(r is None for r in book.daily_return[41:50])
    assert all(rp is None for rp in book.return_pct[40:50])
    held = hr.compound(book.daily_return[:41])
    assert held == pytest.approx(sell_px / 100.0 - 1)          # 100 → 매도가
    after = hr.compound(book.daily_return[50:])
    assert after == pytest.approx(float(_PX["AAPL"].iloc[-1]) / rebuy - 1)
    assert hr.compound(book.daily_return) == pytest.approx((1 + held) * (1 + after) - 1)


# ── ADJUST 는 성과가 아니다 ─────────────────────────────────────────────────────

def test_a_holding_correction_is_not_performance():
    """✎ 로 100주를 40주로 고치면 평가액이 줄지만 그건 손실이 아니다 — 그날 r_t 는 가격 변화뿐."""
    log = _BASE + [{"id": 3, "date": _D[-3], "ticker": "AAPL", "type": "ADJUST",
                    "q": -60, "price": -6_000.0, "memo": "보유 정정"}]
    book = hr.build_book(log, _PX, "US")
    day = _IDX.get_loc(pd.Timestamp(_D[-3]))
    p0, p1 = float(_PX["AAPL"].iloc[day - 1]), float(_PX["AAPL"].iloc[day])
    assert book.daily_return[day] == pytest.approx(p1 / p0 - 1)
    assert book.market_value[day] == pytest.approx(40 * p1)
    out = _metrics({"AAPL": {"q": 40, "avg": 100.0}}, log)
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


# ── P-7 시세 없는 보유 ──────────────────────────────────────────────────────────

_UNPRICED_HOLD = {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"},
                  "ZZZZNOTREAL": {"q": 5, "avg": 20.0, "sector": "Other"}}


def test_an_unpriced_holding_is_valued_at_cost_not_zero():
    rows = pc.get_holdings_detail(_UNPRICED_HOLD, _PX[["AAPL"]].tail(5), fallback_df=_PX)
    z = next(r for r in rows if r["ticker"] == "ZZZZNOTREAL")
    assert z["price_source"] == "cost"
    assert z["current_price"] is None and z["pnl_pct"] is None and z["pnl"] is None
    assert z["market_value"] == pytest.approx(100.0)
    assert z["weight"] == pytest.approx(100.0 / (1_300.0 + 100.0), abs=1e-4)
    a = next(r for r in rows if r["ticker"] == "AAPL")
    assert a["price_source"] == "close" and a["current_price"] == pytest.approx(130.0)
    assert sum(r["weight"] for r in rows) == pytest.approx(1.0, abs=1e-3), "비중은 종목만으로 100%"


def test_last_db_close_fills_a_holding_without_recent_observations():
    sparse = _PX[["AAPL"]].tail(5)
    fb = _PX.copy()
    fb["OLD"] = np.r_[np.full(20, 50.0), np.full(40, np.nan)]
    hold = {"AAPL": {"q": 1, "avg": 100.0}, "OLD": {"q": 2, "avg": 40.0}}
    rows = pc.get_holdings_detail(hold, sparse, fallback_df=fb)
    old = next(r for r in rows if r["ticker"] == "OLD")
    assert old["price_source"] == "last_close" and old["current_price"] == pytest.approx(50.0)


def test_holdings_value_and_the_curve_agree_on_an_unpriced_holding():
    """보유 평가액(원가 포함)과 곡선 마지막 점이 같은 규칙이다. 예전 한국 실측:
    곡선 ₩7,101,000 vs 총자산 ₩6,170,000 (차이 = 시세 없는 두 종목 원가)."""
    log = [
        {"id": 2, "date": _D[0], "ticker": "AAPL", "type": "ADD", "q": 10, "price": 100.0},
        {"id": 3, "date": _D[1], "ticker": "ZZZZNOTREAL", "type": "ADD", "q": 5, "price": 20.0},
    ]
    out = _metrics(_UNPRICED_HOLD, log, raw_df=_PX[["AAPL"]].tail(5))
    book = hr.build_book(log, _PX, "US")
    assert out["holdings_value"] == pytest.approx(book.market_value[-1], abs=0.01)
    assert out["holdings_value"] == pytest.approx(10 * 130.0 + 5 * 20.0, abs=0.01)
    # 수익률은 시세가 있는 종목만 — 원가 평가(0%)로 희석하지 않는다. 곡선 마지막 점도 같다.
    assert out["total_return_pct"] == pytest.approx(30.0, abs=1e-6)
    assert book.return_pct[-1] == pytest.approx(30.0, abs=1e-6)
    assert out["priced_counted"] == 1 and out["priced_holdings"] == 2
    assert out["at_cost_value"] == pytest.approx(100.0)
    assert out["holdings_value"] == pytest.approx(out["priced_value"] + out["at_cost_value"], abs=0.01)
    for gone in ("total_equity", "stock_value", "cash_value"):
        assert gone not in out


def test_an_event_after_the_last_price_row_reaches_the_curve_but_not_its_return():
    """주말에 기록한 매수·정정은 다음 거래일 행이 생기기 전에도 곡선 마지막 점(지금 보유)에 있다
    — 그날 수익률에는 없다 (다음 세션 몫)."""
    sunday = (_IDX[-1] + pd.Timedelta(days=2)).strftime("%Y-%m-%d")
    log = _BASE + [
        {"id": 3, "date": sunday, "ticker": "AAPL", "type": "ADD", "q": 10, "price": 1.0},
        {"id": 4, "date": sunday, "ticker": "ZZZZNOTREAL", "type": "ADJUST", "q": 5, "price": 100.0},
    ]
    book = hr.build_book(log, _PX, "US")
    last = float(_PX["AAPL"].iloc[-1])
    assert book.market_value[-1] == pytest.approx(110 * last + 100.0)
    p0 = float(_PX["AAPL"].iloc[-2])
    assert book.daily_return[-1] == pytest.approx(last / p0 - 1), "다음 세션 몫의 매수가 그날 수익률에 섞였다"
    sat = next(m for m in hr.trade_markers(book) if m["ticker"] == "AAPL" and m["date"] == sunday)
    assert sat["point_date"] == _D[-1], "곡선 끝보다 늦은 거래는 마지막 점에 붙는다"
