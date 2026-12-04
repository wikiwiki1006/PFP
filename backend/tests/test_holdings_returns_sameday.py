"""
같은 날 매도의 상한 — 그날 r_t 의 분모에 없던 주식을 같은 날 팔면 그 매도 손익은 r_t 에 들지 않는다
(`holdings_returns` docstring '같은 날 매도의 상한', 2026-12-04 점검).

점검이 찾은 결함:
  ① 보유 등록(origin 'registration') · ✎ ADJUST 수량 증가는 기록이라 그날 분모·q_{D−1} 에 없다. 그런데
     같은 날 그 수량을 팔면 장부 `_apply` 의 매도 줄 `sold × (매도단가 − P_D)` 만 분자에 들어가, 분모 없는
     손익이 하루 수익률을 부풀렸다 — MSFT 10주 +1% 인 날 AAPL 10주 등록 후 5주를 $230 에 팔고 종가
     $220 이면 r_t 가 +1% 가 아니라 +6%. 1DAY 카드(`price_series.portfolio_daily_change`)도 같은 식이다.
  ② 시세가 어느 날부터만 있는 종목을 시세가 처음 생긴 날 팔면 P_{D−1} 이 없어 분모에 없는데 매도 줄은
     분자에 들어갔다.
  ③ `to_traded_prices` — 체결가 이력이 장부 기간과 하루도 겹치지 않으면 수정 종가를 그대로 쓰면서
     '체결가' 라고 말했다 (§2.3).

기대값은 전부 주석의 손 계산이다. DB·네트워크 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import zoneinfo

import numpy as np
import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import holdings_returns as hr
from backend.services import market_calendar as mc
from backend.services import portfolio_calculator as pcalc
from backend.services import price_series as ps

ET = zoneinfo.ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _calendars(monkeypatch):
    start = date(2026, 8, 1)
    days = frozenset(start + timedelta(days=i) for i in range(150)
                     if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: days)
    from backend.services import market_data
    monkeypatch.setattr(market_data, "volatility_index", lambda market: {"value": None})


def _t(i, d, ticker, typ, q, price=1.0, origin="user"):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": origin}


def _r(book: hr.Book, day: str):
    return book.daily_return[book.dates.index(day)]


# ── 장부만 (세션 자르기 없이) ─────────────────────────────────────────────────────

_IDX = pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"])
_FRAME = pd.DataFrame({"AAPL": [220.0, 220.0, 220.0], "MSFT": [100.0, 100.0, 101.0],
                       "^GSPC": [1.0, 1.0, 1.0]}, index=_IDX)
_MSFT = [_t(1, "2026-11-02", "MSFT", "ADD", 10, 100.0)]


@pytest.fixture()
def _no_trim(monkeypatch):
    monkeypatch.setattr(pcalc, "_trim_to_session", lambda df, market="US": df)


def _book(log, frame=_FRAME):
    return hr.build_book(log, frame, "US", benchmarks=["^GSPC"])


@pytest.mark.parametrize("record", [
    _t(2, "2026-11-04", "AAPL", "ADD", 10, 150.0, origin="registration"),
    _t(2, "2026-11-04", "AAPL", "ADJUST", 10, 1_500.0),
], ids=["registration", "adjust"])
def test_selling_a_same_day_record_does_not_inflate_r_t(_no_trim, record):
    log = _MSFT + [record, _t(3, "2026-11-04", "AAPL", "SOLD", 5, 230.0)]
    book = _book(log)
    # 11-04: MSFT 10 × (101 − 100) ÷ 1,000 = +1%. 등록 AAPL 은 그날 분모에 없다 — 판 5주도 손익이 없다.
    # (예전: (10 + 5 × (230 − 220)) ÷ 1,000 = +6%)
    assert _r(book, "2026-11-04") == pytest.approx(0.01, abs=1e-12)
    assert book.flow_den[-1] == pytest.approx(1_000.0)
    # 종목 몫 — AAPL 은 그날 r_t 에 몫이 없다. 기간 막대의 종목 기여 합 = 막대
    assert "AAPL" not in book.ticker_flows[-1]
    rows = hr.period_tickers(book, [0, 1, 2])
    port = hr.compound(book.daily_return)
    assert sum(x["contribution_pct"] or 0.0 for x in rows) == pytest.approx(port * 100, abs=1e-9)
    aapl = next(x for x in rows if x["ticker"] == "AAPL")
    assert aapl["pct"] is None and aapl["contribution_pct"] is None
    # 마감 보유·표식·실현 손익은 그대로 (상한은 r_t 만 바꾼다)
    assert book.market_value[-1] == pytest.approx(10 * 101 + 5 * 220)
    sell = [m for m in book.trades if m["side"] == "SELL"][0]
    assert sell["realized_pnl"] == pytest.approx(5 * (230 - 150))


def test_a_record_alone_with_its_same_day_sale_has_no_r_t(_no_trim):
    """다른 보유가 없으면 그날은 분모가 0 이다 — r_t 없음 (분자만 있는 값을 만들지 않는다)."""
    log = [_t(2, "2026-11-04", "AAPL", "ADD", 10, 150.0, origin="registration"),
           _t(3, "2026-11-04", "AAPL", "SOLD", 5, 230.0)]
    book = _book(log)
    assert book.daily_return == [None]
    assert book.ticker_flows == [{}]


def test_selling_more_than_the_day_base_counts_only_the_base(_no_trim):
    """전 세션 10주 + 그날 등록 10주에서 15주를 팔면 매도 손익은 기준 수량 10주 몫만 (비율 10/15)."""
    log = [_t(1, "2026-11-02", "AAPL", "ADD", 10, 200.0),
           _t(2, "2026-11-04", "AAPL", "ADD", 10, 150.0, origin="registration"),
           _t(3, "2026-11-04", "AAPL", "SOLD", 15, 230.0)]
    frame = _FRAME.copy()
    frame.loc[pd.Timestamp("2026-11-04"), "AAPL"] = 225.0
    book = _book(log, frame)
    # 11-04: 10 × (225 − 220) + 15 × (230 − 225) × 10/15 = 50 + 50 = 100 ÷ 10 × 220 — 10주를 $230 에 판 것
    assert _r(book, "2026-11-04") == pytest.approx(100 / 2_200, abs=1e-12)
    assert _r(book, "2026-11-04") == pytest.approx(230 / 220 - 1, abs=1e-12)


def test_same_day_buy_and_sell_is_unchanged(_no_trim):
    """체결 매수는 기준 수량이다 — 같은 날 사고판 것은 예전대로 (매도단가 − 매수단가) ÷ 매수 금액."""
    log = _MSFT + [_t(2, "2026-11-04", "AAPL", "ADD", 10, 210.0),
                   _t(3, "2026-11-04", "AAPL", "SOLD", 5, 230.0)]
    book = _book(log)
    num = 10 * 1 + 10 * (220 - 210) + 5 * (230 - 220)
    assert _r(book, "2026-11-04") == pytest.approx(num / (1_000 + 2_100), abs=1e-12)


def test_selling_on_the_first_price_day_is_not_counted(_no_trim):
    """② 시세가 11-04 부터만 있는 종목 — 11-03 에 사서 11-04 에 판다. 그날 분모에 없으니 매도 손익도 없다."""
    frame = _FRAME.copy()
    frame["NEW"] = [np.nan, np.nan, 50.0]
    log = _MSFT + [_t(2, "2026-11-03", "NEW", "ADD", 10, 40.0),
                   _t(3, "2026-11-04", "NEW", "SOLD", 10, 55.0)]
    book = _book(log, frame)
    # 예전: (10 + 10 × (55 − 50)) ÷ 1,000 = +6%
    assert _r(book, "2026-11-04") == pytest.approx(0.01, abs=1e-12)
    assert "NEW" not in book.ticker_flows[-1]


# ── 1DAY 카드 = 장부 ─────────────────────────────────────────────────────────────

US_NOON = datetime(2026, 11, 30, 12, 0, tzinfo=ET)
US_27 = {"AAPL": 358.54, "MSFT": 492.85}
US_LIVE = {"AAPL": 361.0, "MSFT": 494.0}
US_BASE = [_t(131, "2026-09-02", "MSFT", "ADD", 5, 405.25)]


def _us_frames():
    days = [d for d in pd.bdate_range("2026-09-01", "2026-11-27") if mc.is_us_trading_day(d.date())]
    n = len(days)
    close = pd.DataFrame({t: [US_27[t] * (0.85 + 0.15 * i / n) for i in range(n)] for t in US_27},
                         index=pd.DatetimeIndex(days))
    close.loc[pd.Timestamp("2026-11-27")] = [US_27[t] for t in close.columns]
    return close.iloc[-20:].copy(), close


def _replayed(log):
    st = cl.replay_ledger(log, "US")
    assert not st.violations, st.violations
    return {t: {"q": p.qty, "avg": p.cost / p.qty} for t, p in st.held().items()}


def _us_intraday(log, monkeypatch):
    monkeypatch.setattr(mc, "is_us_market_open", lambda now=None: True)
    monkeypatch.setattr(mc, "last_completed_session", lambda now=None: date(2026, 11, 27))
    h = _replayed(log)
    raw, close = _us_frames()
    close.loc[pd.Timestamp("2026-11-30")] = [US_LIVE[t] for t in close.columns]
    book = hr.build_book(log, close, "US")
    pc = ps.portfolio_daily_change(h, raw, US_LIVE, US_NOON, trade_log=log, market="US")
    return pc, book


_HELD = 5 * (494.0 - 492.85)            # 11-30 장중 MSFT 5주
_BASE = 5 * 492.85


@pytest.mark.parametrize("record", [
    _t(201, "2026-11-30", "AAPL", "ADD", 10, 150.0, origin="registration"),
    _t(201, "2026-11-30", "AAPL", "ADJUST", 10, 1_500.0),
], ids=["registration", "adjust"])
def test_card_matches_book_for_a_same_day_record_sale(monkeypatch, record):
    log = US_BASE + [record, _t(202, "2026-11-30", "AAPL", "SOLD", 4, 370.0)]
    pc, book = _us_intraday(log, monkeypatch)
    want = _HELD / _BASE * 100            # 예전 카드: (_HELD + 4 × (370 − 361)) ÷ _BASE
    assert pc.chg_pct == pytest.approx(want, abs=1e-4)
    assert book.daily_return[-1] * 100 == pytest.approx(want, abs=1e-6)


def test_card_matches_book_when_selling_past_the_base(monkeypatch):
    log = [_t(130, "2026-09-02", "AAPL", "ADD", 10, 200.0)] + US_BASE + [
        _t(201, "2026-11-30", "AAPL", "ADD", 10, 150.0, origin="registration"),
        _t(202, "2026-11-30", "AAPL", "SOLD", 15, 370.0)]
    pc, book = _us_intraday(log, monkeypatch)
    chg = _HELD + 10 * (361.0 - 358.54) + 15 * (370.0 - 361.0) * 10 / 15
    want = chg / (_BASE + 10 * 358.54) * 100
    assert pc.chg_pct == pytest.approx(want, abs=1e-4)
    assert book.daily_return[-1] * 100 == pytest.approx(want, abs=1e-6)


def test_sale_share():
    assert hr.sale_share(10, 5) == 1.0
    assert hr.sale_share(10, 10 + 1e-9) == 1.0
    assert hr.sale_share(10, 15) == pytest.approx(10 / 15)
    assert hr.sale_share(0, 5) == 0.0
    assert hr.sale_share(-3, 5) == 0.0
    assert hr.sale_share(5, 0) == 0.0


# ── ③ 체결가 이력이 장부 기간과 겹치지 않음 ──────────────────────────────────────

_D = pd.DatetimeIndex(["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"])


def test_traded_prices_without_overlap_are_reported():
    adj = pd.DataFrame({"KO": [59.0, 60.0, 61.0, 62.0], "^GSPC": [1.0, 2.0, 3.0, 4.0]}, index=_D)
    # 출처가 장부 기간 앞의 이력만 줬다
    raw = {"KO": pd.Series([70.0, 71.0], index=pd.DatetimeIndex(["2025-01-02", "2025-01-03"]))}
    out, fb = hr.to_traded_prices(adj, raw, ["KO"])
    assert fb == {"KO": "no_overlap"}
    assert "no_overlap" in hr.TRADED_FALLBACK_REASONS
    pd.testing.assert_frame_equal(out, adj)               # 값은 그대로 (수정 종가)


def test_traded_prices_overlap_only_on_the_last_row_is_no_overlap():
    adj = pd.DataFrame({"KO": [59.0, 60.0, 61.0, 62.0]}, index=_D)
    raw = {"KO": pd.Series([62.0], index=_D[-1:])}
    _out, fb = hr.to_traded_prices(adj, raw, ["KO"])
    assert fb == {"KO": "no_overlap"}


def test_traded_prices_with_nothing_to_convert_are_not_a_fallback():
    """마지막 행 앞에 수정 종가가 없으면(오늘 처음 생긴 열 · 한 행 프레임) 바꿀 것이 없다 — 이유 없음."""
    adj = pd.DataFrame({"NEW": [np.nan, np.nan, np.nan, 10.0]}, index=_D)
    raw = {"NEW": pd.Series([9.0], index=pd.DatetimeIndex(["2025-01-02"]))}
    out, fb = hr.to_traded_prices(adj, raw, ["NEW"])
    assert fb == {}
    assert out["NEW"].iloc[-1] == 10.0
    one = adj.iloc[-1:]
    _o, fb1 = hr.to_traded_prices(one, raw, ["NEW"])
    assert fb1 == {}


def test_traded_prices_partial_overlap_is_unchanged():
    adj = pd.DataFrame({"KO": [58.0, 59.0, 60.0, 62.0]}, index=_D)
    raw = {"KO": pd.Series([60.0, 61.0], index=_D[1:3])}     # 03-03·03-04 만
    out, fb = hr.to_traded_prices(adj, raw, ["KO"])
    assert fb == {}
    # 03-02 는 다음 관측(03-03)의 F = 59/60 로 메운다 · 03-05(마지막)는 그대로
    assert list(out["KO"]) == pytest.approx([58.0 / (59.0 / 60.0), 60.0, 61.0, 62.0])
