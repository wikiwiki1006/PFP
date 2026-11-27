"""
나중 입금이 앞선 매수를 치를 때 — 총자산(원장 재생)과 자산곡선이 **같은 규칙**이다 (ISSUES N1).

실측 재현 (새 계정):
    오늘 $10,000 입금 → AAPL 10@$200 을 2025-06-02 날짜로 매수 → 200 OK
    보유: 현금 $8,000 · 총자산 $11,515.66   곡선 마지막 점: $13,515.66
    $100k 를 06-01 에 입금 + 01-05 날짜 매수 → $125,473.91 vs $161,973.91

원인: 검증(`cash_ledger.replay_ledger`)은 나중 입금을 첫 주식 거래일로 당겼고,
화면 곡선(`build_return_pct_curve`)은 날짜 보정 없이 음수 현금을 '암묵적 입금' 으로
메웠다 — 사용자가 입금한 적 없는 $2,000 이 곡선에 생겼다.

지금 규칙은 하나다 (`replay_ledger` docstring): 첫 주식 거래 이후 현금이 모자라면 그 뒤
입금에서 **모자란 만큼만, 모자란 날로** 당긴다. 두 곡선은 그 재생 일정
(`effective_trade_log`)을 그대로 재생한다. 여기서 고정하는 것:

  · 총자산 == 곡선 마지막 점 (두 곡선 모두)
  · 곡선의 입금 합계 == 실제 입금 합계 (지어낸 입금 없음)
  · 당겨진 조각은 TWRR 에서 **그날의 현금흐름**이다 — 필요한 만큼을 그날 입금한 이력과
    곡선·수익률이 똑같다 (대조군 비교)
  · 검증 결과(위반·최종 현금)는 예전 규칙과 같다

전부 계산기 단위 검사다 (DB 없음).
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import portfolio_calculator as pc

_IDX = pd.bdate_range("2025-06-02", "2026-11-24")
_PX = pd.DataFrame({"AAPL": np.linspace(200.0, 351.566, len(_IDX)),
                    "MSFT": np.linspace(365.0, 480.0, len(_IDX))}, index=_IDX)
_FIRST, _LAST = _IDX[0].strftime("%Y-%m-%d"), _IDX[-1].strftime("%Y-%m-%d")


def _t(i, date, ticker, typ, q, price=1.0):
    return {"id": i, "date": date, "ticker": ticker, "type": typ, "q": q, "price": price}


def _holdings_from_replay(log, market="US"):
    """보유·현금 = 원장 재생 결과 (holdings 테이블이 하는 일, `sync_holdings`)."""
    st = cl.replay_ledger(log, market)
    out = {t: {"q": round(p.qty, 6), "avg": round(p.cost / p.qty, 4), "sector": "Tech"}
           for t, p in st.held().items()}
    out["CASH"] = {"q": float(cl.round_cash(st.cash, market))}
    return out, st


def _views(log, prices=_PX, market="US"):
    hold, st = _holdings_from_replay(log, market)
    rp, _hbd, _init, cash_events, eq = pc.build_return_pct_curve(hold, log, prices, market=market)
    ec = pc.build_equity_curve(hold, log, prices, market=market)
    m = pc.calculate_metrics(hold, prices, eq, trade_log=log, twrr_curve=(rp, eq), market=market)
    return {"st": st, "hold": hold, "rp": rp, "cf": cash_events, "eq": eq, "ec": ec, "m": m}


# ── 실측 재현 두 건 ─────────────────────────────────────────────────────────────

_REPRO_TODAY = [_t(1, _LAST, "CASH", "DEPOSIT", 10_000),
                _t(2, _FIRST, "AAPL", "ADD", 10, 200.0)]
_REPRO_JUNE = [_t(1, "2026-06-01", "CASH", "DEPOSIT", 100_000),
               _t(2, "2026-01-05", "MSFT", "ADD", 100, 365.0)]


@pytest.mark.parametrize("log, deposited", [
    pytest.param(_REPRO_TODAY, 10_000, id="오늘-입금-과거-매수"),
    pytest.param(_REPRO_JUNE, 100_000, id="06-01-입금-01-05-매수"),
])
def test_total_equity_equals_the_curves_last_point(log, deposited):
    v = _views(log)
    assert v["st"].violations == [], "전제: 나중 입금이 매수를 치르는 정상 이력"
    total = v["m"]["total_equity"]
    assert float(v["eq"].iloc[-1]) == pytest.approx(total, abs=0.01), (
        "화면 곡선(build_return_pct_curve) 마지막 점이 총자산과 다르다 (N1)")
    assert float(v["ec"].iloc[-1]) == pytest.approx(total, abs=0.01), (
        "build_equity_curve 마지막 점이 총자산과 다르다")
    # 지어낸 입금이 없다 — 곡선의 입출금 합계가 실제 입금 합계다
    assert sum(v["cf"].values()) == pytest.approx(deposited), (
        f"곡선의 입금 합계 {sum(v['cf'].values())} != 실제 입금 {deposited} — 없던 입금이 생겼다")


def test_the_first_repro_numbers():
    """실측 값 그대로: 현금 $8,000, 총자산 $11,515.66 — 곡선도 $11,515.66 (예전 $13,515.66)."""
    v = _views(_REPRO_TODAY)
    assert v["hold"]["CASH"]["q"] == pytest.approx(8_000.0)
    assert v["m"]["total_equity"] == pytest.approx(11_515.66, abs=0.01)
    assert float(v["eq"].iloc[-1]) == pytest.approx(11_515.66, abs=0.01)
    # 당겨진 몫은 매수금만큼, 매수한 날에 — 나머지는 원래 입금일에
    assert v["cf"] == {_FIRST: pytest.approx(2_000.0), _LAST: pytest.approx(8_000.0)}


def test_the_schedule_moves_only_what_was_short_to_the_day_it_was_short():
    sched = cl.effective_trade_log(_REPRO_JUNE)
    deps = [(r["date"], r["q"], r["moved_from"]) for r in sched if r["type"] == "DEPOSIT"]
    assert deps == [("2026-01-05", pytest.approx(36_500.0), "2026-06-01"),
                    ("2026-06-01", pytest.approx(63_500.0), None)]
    # 같은 날에는 당겨진 입금이 매수보다 먼저다 (재생 순서 그대로)
    assert [r["type"] for r in sched] == ["DEPOSIT", "ADD", "DEPOSIT"]


# ── TWRR: 당겨진 조각은 그날의 현금흐름이지 성과가 아니다 ─────────────────────

def test_a_pulled_deposit_is_the_same_as_depositing_the_shortfall_that_day():
    """대조군: 필요한 $2,000 을 매수일에 입금하고 나머지 $8,000 을 오늘 입금한 이력.
    두 이력은 곡선·수익률·현금흐름이 **같아야** 한다 — 당긴 것은 그날 들어온 돈이다."""
    control = [_t(1, _FIRST, "CASH", "DEPOSIT", 2_000),
               _t(2, _FIRST, "AAPL", "ADD", 10, 200.0),
               _t(3, _LAST, "CASH", "DEPOSIT", 8_000)]
    a, b = _views(_REPRO_TODAY), _views(control)
    pd.testing.assert_series_equal(a["eq"], b["eq"])
    pd.testing.assert_series_equal(a["rp"], b["rp"])
    pd.testing.assert_series_equal(a["ec"], b["ec"])
    assert a["cf"] == b["cf"]
    for k in ("total_equity", "perf_1w", "perf_1m", "today_change_pct"):
        assert a["m"][k] == pytest.approx(b["m"][k], abs=1e-9), k


def test_the_twrr_is_the_stocks_own_return_not_diluted_by_later_cash():
    """전액이 주식이던 기간의 TWRR 은 그 주식의 수익률이다. 예전 build_equity_curve 처럼
    $10,000 을 전부 첫날로 당기면 $8,000 현금이 1년 반 동안 수익률을 희석한다."""
    v = _views(_REPRO_TODAY)
    stock = (float(_PX["AAPL"].iloc[-1]) / 200.0 - 1) * 100
    assert float(v["rp"].iloc[-1]) == pytest.approx(stock, abs=1e-6)
    # build_equity_curve 도 같은 일정 — 첫날 자산은 매수한 주식값뿐이다 (현금 $8,000 이 없다)
    assert float(v["ec"].iloc[0]) == pytest.approx(10 * float(_PX["AAPL"].iloc[0]))


# ── 더 긴 이력: 매수·매도·출금이 나중 입금으로 메워져도 지어낸 돈이 없다 ──────

def test_a_mixed_history_funded_by_later_deposits_invents_nothing():
    d = [x.strftime("%Y-%m-%d") for x in _IDX]
    log = [
        _t(1, d[0], "CASH", "DEPOSIT", 1_000),
        _t(2, d[3], "AAPL", "ADD", 10, 205.0),          # 2,050 — 1,050 모자람
        _t(3, d[40], "AAPL", "SOLD", 4, 230.0),          # +920
        _t(4, d[60], "CASH", "WITHDRAW", 500),           # 모자람 → 나중 입금이 메운다
        _t(5, d[90], "MSFT", "ADD", 5, 400.0),           # 2,000 모자람
        _t(6, d[200], "CASH", "DEPOSIT", 3_000),
        _t(7, d[300], "CASH", "DEPOSIT", 2_500),
    ]
    v = _views(log)
    assert v["st"].violations == []
    assert sum(v["cf"].values()) == pytest.approx(1_000 + 3_000 + 2_500 - 500)
    assert float(v["eq"].iloc[-1]) == pytest.approx(v["m"]["total_equity"], abs=0.01)
    assert float(v["ec"].iloc[-1]) == pytest.approx(v["m"]["total_equity"], abs=0.01)
    # 어느 날에도 현금이 음수가 아니다 — 곡선이 암묵적 입금을 만들 일이 없다
    cash = 0.0
    for r in cl.effective_trade_log(log):
        q, p = r["q"], r["price"] or 0.0
        cash += {"DEPOSIT": q, "WITHDRAW": -q, "ADD": -q * p, "SOLD": q * p}.get(r["type"], 0.0)
        assert cash >= -0.005, (r, cash)


@pytest.mark.parametrize("market", ["US", "KR"])
def test_both_markets_use_the_same_rule(market, monkeypatch):
    if market == "KR":
        # 한국 캘린더·변동성 지수는 네트워크다 — 평일 캘린더와 '값 없음' 으로 대신한다
        from datetime import timedelta
        from backend.services import market_calendar, market_data
        start, end = _IDX[0].date() - timedelta(days=30), _IDX[-1].date() + timedelta(days=30)
        days = frozenset(start + timedelta(days=i) for i in range((end - start).days + 1)
                         if (start + timedelta(days=i)).weekday() < 5)
        monkeypatch.setattr(market_calendar, "_krx_trading_days", lambda: days)
        monkeypatch.setattr(market_data, "volatility_index", lambda market: None)
    px = _PX.rename(columns={"AAPL": "005930.KS"}) * 300 if market == "KR" else _PX
    tk = "005930.KS" if market == "KR" else "AAPL"
    p0 = float(px[tk].iloc[0])
    log = [_t(1, _LAST, "CASH", "DEPOSIT", round(12 * p0)),
           _t(2, _FIRST, tk, "ADD", 10, round(p0))]
    v = _views(log, prices=px, market=market)
    assert v["st"].violations == []
    assert float(v["eq"].iloc[-1]) == pytest.approx(v["m"]["total_equity"], abs=1.0)
    assert sum(v["cf"].values()) == pytest.approx(round(12 * p0))


# ── 검증 결과는 예전 규칙과 같다 ────────────────────────────────────────────────

def test_validation_did_not_change_what_is_allowed():
    """당길 수 있는 최대치(그 뒤 입금 전부)가 예전 규칙이 준 현금과 같다 — 위반 여부·모자란
    양·'그 시점 보유' 가 그대로다."""
    # 나중 입금 합계로도 모자라면 위반 — 모자란 양은 (매수금 − 그 뒤 입금 전부)
    st = cl.replay_ledger([_t(1, "2026-01-05", "AAPL", "ADD", 10, 200.0),
                           _t(2, "2026-02-01", "CASH", "DEPOSIT", 500),
                           _t(3, "2026-03-01", "CASH", "DEPOSIT", 700)])
    v = [x for x in st.violations if x.kind == "cash"]
    assert len(v) == 1 and v[0].shortfall == pytest.approx(800.0)
    assert v[0].held == pytest.approx(1_200.0), "'그 시점 보유' 는 당길 수 있던 돈까지"
    assert float(st.cash) == pytest.approx(-800.0)
    # 첫 주식 거래 전의 출금은 당기지 않는다 (현금만 오가는 구간)
    st2 = cl.replay_ledger([_t(1, "2026-01-02", "CASH", "WITHDRAW", 100),
                            _t(2, "2026-01-03", "CASH", "DEPOSIT", 500),
                            _t(3, "2026-01-05", "AAPL", "ADD", 1, 100.0)])
    assert [x.date for x in st2.violations if x.kind == "cash"] == ["2026-01-02"]


def test_replaying_the_schedule_moves_nothing_more():
    """재생 일정은 고정점이다 — 그 일정을 다시 재생하면 더 당길 것이 없다."""
    log = _REPRO_JUNE + [_t(3, "2026-03-02", "CASH", "WITHDRAW", 10_000)]
    sched = cl.effective_trade_log(log)
    again = cl.effective_trade_log(sched)
    assert all(r["moved_from"] is None for r in again)
    assert str(cl.replay_ledger(sched).cash) == str(cl.replay_ledger(log).cash)


# ── 원장 자체가 위반인 옛 기록 — 곡선은 그리되 흔적을 남긴다 ──────────────────

def test_an_unfundable_legacy_shortfall_still_draws_and_warns(caplog):
    """입금 없이 매수만 있는 옛 이력: 나중 입금이 없으니 당길 것이 없다. 곡선은 예전처럼
    암묵적 입금으로 TWRR 을 지키지만, 총자산과 갈리는 상태이므로 경고를 남긴다 (§2.3)."""
    log = [_t(1, _FIRST, "AAPL", "ADD", 10, 200.0)]
    hold = {"AAPL": {"q": 10, "avg": 200.0}}
    with caplog.at_level(logging.WARNING, logger="backend.services.portfolio_calculator"):
        rp, _h, _i, cf, eq = pc.build_return_pct_curve(hold, log, _PX)
    assert not rp.empty and float(rp.iloc[-1]) == pytest.approx(
        (float(_PX["AAPL"].iloc[-1]) / 200.0 - 1) * 100, abs=1e-6)
    assert any("메울 수 없는 현금 부족" in r.getMessage() for r in caplog.records)


def test_a_valid_history_draws_no_implicit_deposit_and_no_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="backend.services.portfolio_calculator"):
        _views(_REPRO_TODAY)
    assert not any("메울 수 없는 현금 부족" in r.getMessage() for r in caplog.records)
