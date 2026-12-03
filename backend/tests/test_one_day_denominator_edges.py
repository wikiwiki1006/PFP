"""
1DAY 세션 창의 경계 — 전 세션(P)은 **포트폴리오 시장의 세션**이다 (24시간 자산의 어제가 아니다).

2026-11-25 적대적 검토의 D 항목을 현금 없는 정의(운영자 결정 2026-12-03)로 다시 잰다. 예전 이 파일의
나머지 항목(A '원장 정정' 현금 · B 미래 날짜 입금 · E 보유 등록 입금 짝 · F 입금 조달 규칙)은 전부
분모의 **현금**을 고르는 규칙이었다 — 현금이 없어지면서 그 규칙과 함께 지웠다. 보유 등록·✎ 정정이
성과가 아닌 것은 test_one_day_session_twrr.py 의 C 장면이 잰다.

D. 전 세션 = 전 종목 `prev_as_of` 의 최댓값이면, 미국 포트폴리오에 BTC-USD 가 있을 때 월요일의 전
   세션이 일요일이 된다. 그러면 토요일에 적은 AAPL 매수가 '전 세션 전' 으로 분류돼 금요일 종가부터의
   보유로 세진다 — 체결가가 아니라. 세션 창은 포트폴리오 시장의 세션(금요일)에서 시작해야 한다.

DB·네트워크 없이 잰다.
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


@pytest.fixture(autouse=True)
def _kr_calendar(monkeypatch):
    # 한국 캘린더는 관측 기반이라 네트워크를 탄다 — 평일 전부로 바꾼다 (여기선 안 쓰지만 안전하게).
    start = date(2026, 10, 1)
    days = frozenset(start + timedelta(days=i) for i in range(120)
                     if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: days)


def _t(i, d, ticker, typ, q, price=1.0):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": "user"}


def _replayed(log, market="US"):
    """화면이 보는 보유 — 원장 재생 결과."""
    st = cl.replay_ledger(log, market)
    return {t: {"q": p.qty, "avg": p.cost / p.qty} for t, p in st.held().items()}


_MON = datetime(2026, 11, 23, 12, 0, tzinfo=ET)
_D = pd.date_range("2026-11-02", "2026-11-22", freq="D")
_RAW_BTC = pd.DataFrame({
    "AAPL": pd.Series({d: 340.0 + i for i, d in enumerate(_D) if d.dayofweek < 5}),   # 11-20(금) 358
    "BTC-USD": pd.Series({d: 90_000.0 + 10 * i for i, d in enumerate(_D)}),         # 11-22(일) 90,200
}).sort_index()
_LIVE_BTC = {"AAPL": 360.0, "BTC-USD": 90_300.0}
_BOOK = [_t(2, "2026-11-03", "AAPL", "ADD", 10, 340.0),
         _t(3, "2026-11-03", "BTC-USD", "ADD", 0.01, 90_000.0)]


def _pc(log, raw=_RAW_BTC, live=_LIVE_BTC, now=_MON):
    return ps.portfolio_daily_change(_replayed(log), raw, live, now, trade_log=log, market="US")


def test_d_the_base_book_on_monday():
    pc = _pc(_BOOK)
    # AAPL 10 × (360 − 358) + BTC 0.01 × (90,300 − 90,200) ÷ (3,580 + 902)
    assert pc.chg_pct == pytest.approx(21 / 4_482 * 100, abs=1e-4)


@pytest.mark.parametrize("trade_date", ["2026-11-21", "2026-11-22", "2026-11-23"])   # 토 · 일 · 월
def test_d_a_weekend_buy_counts_from_its_fill_price_with_a_crypto_holding(trade_date):
    """토·일·월에 적은 AAPL 매수는 모두 월요일 세션 몫이다 — 체결가 $355 부터 센다.
    전 세션을 BTC 의 전일(일요일)로 잡으면 토요일 매수가 금요일 종가부터의 보유로 세진다."""
    log = _BOOK + [_t(4, trade_date, "AAPL", "ADD", 5, 355.0)]
    pc = _pc(log)
    chg = 10 * (360 - 358) + 5 * (360 - 355) + 0.01 * (90_300 - 90_200)
    base = 10 * 358 + 5 * 355 + 0.01 * 90_200
    assert pc.chg_pct == pytest.approx(chg / base * 100, abs=1e-4)


def test_d_a_crypto_only_book_still_uses_its_own_previous_day():
    """세션 종목이 없으면 24시간 자산의 전일이 기준이다 — 분모가 그 값이라서. 일요일 매수는 그
    전일(일요일) 마감에 이미 있다."""
    log = [_t(2, "2026-11-03", "BTC-USD", "ADD", 0.01, 90_000.0),
           _t(3, "2026-11-22", "BTC-USD", "ADD", 0.001, 90_250.0)]
    raw = _RAW_BTC[["BTC-USD"]]
    live = {"BTC-USD": 90_300.0}
    pc = _pc(log, raw=raw, live=live)
    assert pc.chg_pct == pytest.approx(0.011 * 100 / (0.011 * 90_200) * 100, abs=1e-4)
    assert pc.chg_pct == pytest.approx(
        ps.portfolio_daily_change(_replayed(log), raw, live, _MON).chg_pct, abs=1e-6)
