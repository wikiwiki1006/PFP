"""
1DAY 분모 — 전 세션 뒤 입금이 **매수를 치렀으면** 그 몫은 되돌리지 않는다 (ISSUES R-2).

재현 (2026-11-24 미국 장중, 새 계정):
    '+ 초기 투자금 설정' $10,000 (오늘) → AAPL 10주 @$345 매수 (2026-11-20)
    → 헤더 1DAY +98.73% (API 95.35 / 106.86). 맞는 값 = $43.60 / $3,490.80 = +1.25%.

원장 재생(`cash_ledger.replay_ledger`)은 오늘 입금 중 $3,450 을 11-20 매수의 부족분으로
**11-20 으로 당겨** 쓴다. 그런데 1DAY 분모는 원래 기록의 입금일로 '전 세션 뒤 입금' 을
세어 $10,000 전부를 되돌렸다 — 전 세션 현금이 −$3,450 이 되고 분모가 $40.80 만 남았다.
곡선 둘은 이미 재생 일정(`effective_trade_log`)을 쓰므로 1DAY 만 다른 규칙이었다.

같은 뿌리의 첫날 사례: 오늘 입금 + 오늘 매수. 재생은 당길 필요가 없어(같은 날 입금이 먼저)
일정으로는 가려지지 않는다 — 되돌린 현금이 음수면 그 입금이 같은 기간의 매수를 치른
것이므로 0 에서 멈춘다 (`price_series._cash_before_flows`).

보유·현금은 언제나 **재생 결과**로 만든다 (화면과 같은 값, §2.9). DB·네트워크 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import zoneinfo

import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import market_calendar as mc
from backend.services import price_series as ps

ET = zoneinfo.ZoneInfo("America/New_York")
KST = zoneinfo.ZoneInfo("Asia/Seoul")

US_NOW = datetime(2026, 11, 24, 12, 57, tzinfo=ET)          # 화요일 미국 장중
US_RAW = pd.DataFrame({"AAPL": [340.0, 345.5, 349.08]},
                      index=pd.to_datetime(["2026-11-19", "2026-11-20", "2026-11-23"]))
US_LIVE = {"AAPL": 353.44}
US_CHG = 10 * (353.44 - 349.08)                              # $43.60
US_PREV_STOCK = 10 * 349.08                                  # $3,490.80

KR_TK = "005930.KS"
KR_NOW = datetime(2026, 11, 25, 12, 20, tzinfo=KST)          # 수요일 한국 장중
KR_RAW = pd.DataFrame({KR_TK: [183_100.0, 177_500.0, 189_400.0]},
                      index=pd.to_datetime(["2026-11-20", "2026-11-23", "2026-11-24"]))
KR_LIVE = {KR_TK: 191_000.0}


@pytest.fixture(autouse=True)
def _kr_calendar(monkeypatch):
    # 한국 캘린더는 관측 기반(시세에서 읽는다)이라 네트워크를 탄다 — 평일 전부로 바꾼다.
    start = date(2026, 10, 1)
    days = frozenset(start + timedelta(days=i) for i in range(120)
                     if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: days)


def _t(i, d, ticker, typ, q, price=1.0):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price}


def _holdings(log, market):
    """화면이 보는 보유·현금 — 원장 재생 결과 그대로."""
    st = cl.replay_ledger(log, market)
    assert not st.violations, st.violations
    out = {t: {"q": p.qty, "avg": p.cost / p.qty} for t, p in st.held().items()}
    out["CASH"] = {"q": float(st.cash), "avg": 1.0}
    return out


def _us(log):
    return ps.portfolio_daily_change(_holdings(log, "US"), US_RAW, US_LIVE, US_NOW,
                                     trade_log=log, market="US")


# ── 재현: 오늘 입금이 과거 날짜 매수를 치렀다 ────────────────────────────────

def test_us_repro_deposit_today_paid_for_a_past_dated_buy():
    log = [_t(1, "2026-11-24", "CASH", "DEPOSIT", 10_000),
           _t(2, "2026-11-20", "AAPL", "ADD", 10, 345.0)]
    assert _holdings(log, "US")["CASH"]["q"] == pytest.approx(6_550.0)
    pc = _us(log)
    assert pc.chg_val == pytest.approx(US_CHG, abs=0.01)
    # 예전: 분모 $40.80 → +106.86%. 맞는 분모는 전 세션 마감 자산 $3,490.80.
    assert pc.chg_pct == pytest.approx(US_CHG / US_PREV_STOCK * 100, abs=1e-3), pc
    assert pc.chg_pct == pytest.approx(1.249, abs=0.001)


def test_n1_scenario_an_old_buy_funded_by_todays_deposit():
    """ISSUES N1 의 이력 — 2025-06-02 매수를 오늘 입금이 치렀다. 예전 2.92% (분모 $1,490.80)."""
    log = [_t(1, "2026-11-24", "CASH", "DEPOSIT", 10_000),
           _t(2, "2025-06-02", "AAPL", "ADD", 10, 200.0)]
    pc = _us(log)
    assert pc.chg_pct == pytest.approx(US_CHG / US_PREV_STOCK * 100, abs=1e-3), pc


def test_kr_repro_deposit_today_paid_for_a_past_dated_buy(monkeypatch):
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: date(2026, 11, 24))
    log = [_t(1, "2026-11-25", "CASH", "DEPOSIT", 10_000_000),
           _t(2, "2026-11-20", KR_TK, "ADD", 10, 150_000)]
    h = _holdings(log, "KR")
    assert h["CASH"]["q"] == pytest.approx(8_500_000.0)
    pc = ps.portfolio_daily_change(h, KR_RAW, KR_LIVE, KR_NOW, trade_log=log, market="KR")
    chg, prev = 10 * (191_000 - 189_400), 10 * 189_400
    assert pc.chg_val == pytest.approx(chg)
    # 예전: 분모 ₩394,000 → +4.06%
    assert pc.chg_pct == pytest.approx(chg / prev * 100, abs=1e-3), pc


def test_a_buy_below_cost_still_has_a_one_day_value():
    """매수가 > 전일 종가면 예전 분모가 음수(−$509.20)라 primitive 가 None('—')이었다."""
    log = [_t(1, "2026-11-24", "CASH", "DEPOSIT", 10_000),
           _t(2, "2026-11-20", "AAPL", "ADD", 10, 400.0)]
    pc = _us(log)
    assert pc.chg_pct is not None
    assert pc.chg_pct == pytest.approx(US_CHG / US_PREV_STOCK * 100, abs=1e-3)


def test_the_schedule_not_just_the_floor_decides_the_cash():
    """전 세션 전에 매도 대금이 남아 있는 이력 — 0 에서 멈추는 것만으로는 못 맞힌다.

    11-19 매수 $3,450 은 오늘 입금이 치렀고(재생이 11-19 로 당긴다), 11-20 에 5주를 팔아
    전 세션 현금은 $1,735 다. 원래 입금일로 세면 $8,285 − $10,000 < 0 → 0 이 돼 그
    $1,735 를 잃는다."""
    log = [_t(1, "2026-11-24", "CASH", "DEPOSIT", 10_000),
           _t(2, "2026-11-19", "AAPL", "ADD", 10, 345.0),
           _t(3, "2026-11-20", "AAPL", "SOLD", 5, 347.0)]
    assert _holdings(log, "US")["CASH"]["q"] == pytest.approx(8_285.0)
    pc = _us(log)
    chg = 5 * (353.44 - 349.08)
    assert pc.chg_pct == pytest.approx(chg / (5 * 349.08 + 1_735.0) * 100, abs=1e-3), pc


# ── 첫날: 오늘 입금이 오늘 매수를 치렀다 ──────────────────────────────────────

@pytest.mark.parametrize("buy_px", [353.0, 340.0])
def test_first_day_deposit_and_buy_on_the_same_day(buy_px):
    """새 계정이 오늘 입금하고 오늘 산다 — 가장 흔한 첫 입력.

    예전 분모는 수량 × (전일 종가 − 매수가) 만 남았다: 매수가 353 이면 음수(→ None),
    340 이면 $90.80 → 분자 $43.60 이 +48%.

    2026-11-30 정의 변경: 1DAY 는 세션 하루의 TWRR 이고 그날 체결한 매매는 **체결가로** 센다.
    오늘 입금이 오늘 매수를 치렀으므로 그 돈은 하루 시작부터 운용된 것으로 분모에 들어간다 —
    분자 10 × (현재가 − 체결가), 분모 10 × 체결가. (그 사이 정의는 '어제 종가부터 보유' 로 잰
    1.249% 였다 — $340 에 사서 $353.44 가 된 날의 +3.95% 를 1.25% 로 보였다.)"""
    log = [_t(1, "2026-11-24", "CASH", "DEPOSIT", 10_000),
           _t(2, "2026-11-24", "AAPL", "ADD", 10, buy_px)]
    pc = _us(log)
    assert pc.chg_pct == pytest.approx((353.44 - buy_px) / buy_px * 100, abs=1e-3), pc


# ── 입출금만 있는 날은 1DAY 가 그대로다 ──────────────────────────────────────

_HELD = [_t(1, "2026-11-19", "CASH", "DEPOSIT", 5_000),
         _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0)]


@pytest.mark.parametrize("flow", [
    _t(3, "2026-11-24", "CASH", "DEPOSIT", 2_000),
    _t(3, "2026-11-24", "CASH", "WITHDRAW", 1_000),
    _t(3, "2026-11-24", "CASH", "DEPOSIT", 10_000_000_000),
])
def test_a_same_day_flow_alone_does_not_move_the_percentage(flow):
    base = _us(_HELD)
    after = _us(_HELD + [flow])
    assert base.chg_val == after.chg_val == pytest.approx(US_CHG, abs=0.01)
    assert after.chg_pct == pytest.approx(base.chg_pct, abs=1e-9)
    assert base.chg_pct == pytest.approx(US_CHG / (US_PREV_STOCK + 1_600.0) * 100, abs=1e-3)


def test_flows_before_the_previous_close_stay_in_the_denominator():
    log = _HELD + [_t(3, "2026-11-23", "CASH", "DEPOSIT", 2_000)]
    pc = _us(log)
    assert pc.chg_pct == pytest.approx(US_CHG / (US_PREV_STOCK + 3_600.0) * 100, abs=1e-3)


# ── 지표 경로 전체 (/metrics 의 today_change_pct) ─────────────────────────────

def test_metrics_today_change_uses_the_replay_schedule(monkeypatch):
    from backend.services import market_data
    from backend.services import portfolio_calculator as pcalc
    monkeypatch.setattr(market_data, "volatility_index", lambda market: None)
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: date(2026, 11, 24))
    log = [_t(1, "2026-11-25", "CASH", "DEPOSIT", 10_000_000),
           _t(2, "2026-11-20", KR_TK, "ADD", 10, 150_000)]
    h = _holdings(log, "KR")
    close = KR_RAW.reindex(pd.bdate_range("2026-11-20", "2026-11-25")).ffill()
    close.loc[pd.Timestamp("2026-11-25"), KR_TK] = KR_LIVE[KR_TK]
    rp, _h, _i, _cf, eq = pcalc.build_return_pct_curve(h, log, close, market="KR")
    m = pcalc.calculate_metrics(h, close, eq, raw_df=KR_RAW, live=KR_LIVE, now=KR_NOW,
                                market="KR", trade_log=log, twrr_curve=(rp, eq))
    assert m["today_change_pct"] == pytest.approx(16_000 / 1_894_000 * 100, abs=1e-3), m["today_change_pct"]
