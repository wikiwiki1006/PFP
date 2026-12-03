"""
1DAY 카드 = 일별 장부의 그 세션 r_t (보유 종목 시간가중 수익률) — 운영 QA 2026-11-30 의 두 장면을
현금 없는 정의(운영자 결정 2026-12-03)로 다시 잰다.

정의 (`holdings_returns` docstring): 세션 D 의
    r_D = [Σ q_{D−1}(P_D − P_{D−1}) + Σ_D매수 q(P_D − 체결가) + Σ_D매도 q(체결가 − P_D)]
          ÷ [Σ q_{D−1} P_{D−1} + Σ_D매수 q × 체결가]
  · D 안에 체결한 매매는 **체결가로** 들어간다 (시장가와 다른 값에 산 손실 · 오늘 판 종목의 장중 등락).
  · D 마감 **뒤** 날짜의 매매·기록은 다음 세션 몫이다 — D 의 카드·장부를 바꾸지 않는다.
  · 기록(보유 등록·✎ ADJUST·UPDATE)은 그날 손익도 분모도 없다.
예전에는 분모에 현금(전 세션 마감 현금 + 그날 매수를 치른 입금)이 있었다 — 현금이 없어지면서 빠졌고,
그날 매수 금액이 통째로 분모에 든다 (입금으로 치렀는지 묻지 않는다).

장면 A (한국 장중 11-30): 카카오 2주를 ₩40,000(시장 ₩31,200)에, NAVER 1주를 ₩250,000(시장 ₩163,200)에
  사고 삼성전자 5주를 ₩190,000 에 팔았다.
장면 B (미국 11-30 00:52 ET, 장 전): 11-30 날짜로 AAPL 2주 매도 · NVDA 4주 매수 — 11-27 세션 몫이 아니다.

보유는 원장 재생 결과(화면과 같은 값)로 만든다. DB·네트워크 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import zoneinfo

import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import holdings_returns as hr
from backend.services import market_calendar as mc
from backend.services import portfolio_calculator as pcalc
from backend.services import price_series as ps

ET = zoneinfo.ZoneInfo("America/New_York")
KST = zoneinfo.ZoneInfo("Asia/Seoul")


@pytest.fixture(autouse=True)
def _calendars(monkeypatch):
    # 한국 캘린더는 관측 기반이라 네트워크를 탄다 — 평일 전부로 바꾼다.
    start = date(2026, 8, 1)
    days = frozenset(start + timedelta(days=i) for i in range(150)
                     if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: days)
    from backend.services import market_data
    monkeypatch.setattr(market_data, "volatility_index", lambda market: {"value": None})


def _t(i, d, ticker, typ, q, price=1.0, origin="user"):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": origin}


def _replayed(log, market):
    st = cl.replay_ledger(log, market)
    assert not st.violations, st.violations
    return {t: {"q": p.qty, "avg": p.cost / p.qty} for t, p in st.held().items()}


def _step(book: hr.Book, day: str) -> float:
    """장부의 그 날 r_t (%)."""
    r = book.daily_return[book.dates.index(day)]
    assert r is not None, f"{day} 의 r_t 가 없다"
    return r * 100


# ── 장면 A: 한국 장중, 시장가와 다른 체결가 ─────────────────────────────────────

HY, SS, KK, NV = "000660.KS", "005930.KS", "035720.KS", "035420.KS"
KR_NOW = datetime(2026, 11, 30, 12, 0, tzinfo=KST)
KR_LIVE = {HY: 1_212_000.0, SS: 187_500.0, KK: 31_200.0, NV: 163_200.0}
KR_PREV = {HY: 1_110_000.0, SS: 179_100.0, KK: 31_050.0, NV: 163_400.0}       # 11-27 종가
KR_BASE_LOG = [
    _t(134, "2026-09-01", SS, "ADD", 20, 55_000),
    _t(135, "2026-09-10", HY, "ADD", 3, 180_000),
]
KR_TODAY = [
    _t(136, "2026-11-30", KK, "ADD", 2, 40_000),
    _t(137, "2026-11-30", SS, "SOLD", 5, 190_000),
    _t(138, "2026-11-30", NV, "ADD", 1, 250_000),
]
_KR_V27 = 3 * 1_110_000 + 20 * 179_100                                  # 6,912,000


def _kr_frames():
    days = pd.bdate_range("2026-09-01", "2026-11-27")
    close = pd.DataFrame({t: [KR_PREV[t] * (0.9 + 0.1 * i / len(days)) for i in range(len(days))]
                          for t in KR_PREV}, index=days)
    close.loc[pd.Timestamp("2026-11-27")] = [KR_PREV[t] for t in close.columns]
    raw = close.iloc[-20:].copy()                                # 희소 프레임 (실시간 없음)
    curve = close.copy()
    curve.loc[pd.Timestamp("2026-11-30")] = [KR_LIVE[t] for t in curve.columns]   # _inject_live
    return raw, curve


@pytest.fixture()
def _kr_clock(monkeypatch):
    monkeypatch.setattr(mc, "kr_price_cutoff", lambda now=None: date(2026, 11, 30))
    monkeypatch.setattr(mc, "last_settled_kr_session", lambda now=None: date(2026, 11, 27))
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: date(2026, 11, 27))


def test_a_kr_intraday_trades_count_at_their_execution_prices(_kr_clock):
    log = KR_BASE_LOG + KR_TODAY
    h = _replayed(log, "KR")
    raw, curve = _kr_frames()
    pc = ps.portfolio_daily_change(h, raw, KR_LIVE, KR_NOW, trade_log=log, market="KR")
    # 손익: 하이닉스 3주 +306,000 · 삼성 15주 +126,000 · 판 5주 5×(190,000−179,100) · 카카오 2×(31,200−40,000)
    #       · NAVER (163,200 − 250,000) = 382,100.
    # 분모: 11-27 마감 보유 평가액 6,912,000 + 그날 매수 금액 330,000 = 7,242,000 (현금 없음).
    assert pc.chg_val == pytest.approx(382_100, abs=1)
    assert pc.chg_pct == pytest.approx(382_100 / (_KR_V27 + 330_000) * 100, abs=1e-4)
    assert pc.counted == pc.holdings_n == 4

    book = hr.build_book(log, curve, "KR")
    assert book.market_value[book.dates.index("2026-11-27")] == pytest.approx(_KR_V27)
    assert book.market_value[-1] == pytest.approx(3 * 1_212_000 + 15 * 187_500 + 2 * 31_200 + 163_200)
    assert _step(book, "2026-11-30") == pytest.approx(pc.chg_pct, abs=1e-3), "카드와 장부가 다르다"

    m = pcalc.calculate_metrics(h, curve, raw_df=raw, live=KR_LIVE, now=KR_NOW, market="KR",
                                trade_log=log, book=book)
    assert m["today_change_pct"] == pytest.approx(_step(book, "2026-11-30"), abs=1e-3)


def test_a_selling_everything_today_still_has_a_session_return(_kr_clock):
    """오늘 다 팔아 보유가 없어도 1DAY 는 그 세션의 손익이다 — 판 종목을 원장에서 찾는다."""
    log = KR_BASE_LOG + [_t(140, "2026-11-30", SS, "SOLD", 20, 190_000),
                         _t(141, "2026-11-30", HY, "SOLD", 3, 1_200_000)]
    h = _replayed(log, "KR")
    assert h == {}
    raw, curve = _kr_frames()
    # /metrics 는 최근에 판 종목의 실시간가도 받는다 (routers/portfolio.get_metrics)
    pc = ps.portfolio_daily_change(h, raw, KR_LIVE, KR_NOW, trade_log=log, market="KR")
    want = 20 * (190_000 - 179_100) + 3 * (1_200_000 - 1_110_000)
    assert pc.chg_val == pytest.approx(want, abs=1)
    assert pc.chg_pct == pytest.approx(want / _KR_V27 * 100, abs=1e-4)
    book = hr.build_book(log, curve, "KR")
    assert _step(book, "2026-11-30") == pytest.approx(pc.chg_pct, abs=1e-3)
    assert book.return_pct[-1] is None and book.market_value[-1] == 0, "보유 0 인 날은 선이 끊긴다"


# ── 장면 B: 미국 장 전에 적은 오늘 날짜 매매 ────────────────────────────────────

US_NOW = datetime(2026, 11, 30, 0, 52, tzinfo=ET)            # 월요일 장 전 (실시간 없음)
US_27 = {"AAPL": 358.54, "MSFT": 492.85, "NVDA": 150.49}
US_25 = {"AAPL": 355.58, "MSFT": 489.93, "NVDA": 149.29}      # 11-26 은 추수감사절 휴장
US_BASE_LOG = [
    _t(131, "2026-09-02", "AAPL", "ADD", 10, 210.5),
    _t(132, "2026-09-15", "MSFT", "ADD", 5, 405.25),
]
US_LATE = [_t(150, "2026-11-30", "AAPL", "SOLD", 2, 360.0),
           _t(151, "2026-11-30", "NVDA", "ADD", 4, 180.25)]
US_SELL_ALL = [_t(160, "2026-11-30", "AAPL", "SOLD", 10, 360.0),
               _t(161, "2026-11-30", "MSFT", "SOLD", 5, 495.0)]


def _us_frames():
    days = [d for d in pd.bdate_range("2026-09-01", "2026-11-27") if mc.is_us_trading_day(d.date())]
    n = len(days)
    close = pd.DataFrame({t: [US_25[t] * (0.85 + 0.15 * i / n) for i in range(n)] for t in US_27},
                         index=pd.DatetimeIndex(days))
    close.loc[pd.Timestamp("2026-11-25")] = [US_25[t] for t in close.columns]
    close.loc[pd.Timestamp("2026-11-27")] = [US_27[t] for t in close.columns]
    return close.iloc[-20:].copy(), close


@pytest.fixture()
def _us_clock(monkeypatch):
    monkeypatch.setattr(mc, "is_us_market_open", lambda now=None: False)
    monkeypatch.setattr(mc, "last_completed_session", lambda now=None: date(2026, 11, 27))


def _us_metrics(log):
    h = _replayed(log, "US")
    raw, close = _us_frames()
    book = hr.build_book(log, close, "US")
    pc = ps.portfolio_daily_change(h, raw, {}, US_NOW, trade_log=log, market="US")
    m = pcalc.calculate_metrics(h, close, raw_df=raw, live={}, now=US_NOW, market="US",
                                trade_log=log, book=book)
    return h, book, pc, m


# 11-27 보유(AAPL 10 · MSFT 5)로 잰 11-27 세션 (11-26 휴장 → 전 세션은 11-25)
_US_CHG = 10 * (358.54 - 355.58) + 5 * (492.85 - 489.93)
_US_PCT = _US_CHG / (10 * 355.58 + 5 * 489.93) * 100


def test_b_trades_after_the_close_do_not_move_the_sessions_return(_us_clock):
    _h0, book0, pc0, m0 = _us_metrics(US_BASE_LOG)
    h1, book1, pc1, m1 = _us_metrics(US_BASE_LOG + US_LATE)
    assert pc0.chg_pct == pytest.approx(_US_PCT, abs=1e-4)
    # 카드: 지금 보유(AAPL 8 · NVDA 4)가 아니라 11-27 보유로 잰다
    assert pc1.chg_pct == pytest.approx(_US_PCT, abs=1e-4)
    assert pc1.holdings_n == 2                     # 11-30 에 산 NVDA 는 11-27 세션에 없다
    # 장부: 11-27 의 r_t 가 그대로다
    assert _step(book1, "2026-11-27") == pytest.approx(_US_PCT, abs=1e-3)
    assert book1.daily_return == book0.daily_return
    # 1WEEK 도 그대로다 (예전 +0.74% → −0.56%)
    assert m1["perf_1w"] == pytest.approx(m0["perf_1w"], abs=1e-9)
    assert m1["today_change_pct"] == pytest.approx(m0["today_change_pct"], abs=1e-9)
    assert m1["today_change_pct"] == pytest.approx(_step(book1, "2026-11-27"), abs=1e-3)
    # 마지막 점의 평가액은 **지금 보유** (11-27 종가로) — 보유 평가액과 갈리지 않는다
    want_mv = 8 * 358.54 + 5 * 492.85 + 4 * 150.49
    assert book1.market_value[-1] == pytest.approx(want_mv, abs=0.01)
    assert m1["holdings_value"] == pytest.approx(want_mv, abs=0.01)


def test_b_selling_everything_before_the_open_keeps_the_same_1day(_us_clock):
    _h0, _b0, _pc0, m0 = _us_metrics(US_BASE_LOG)
    h, book, pc, m = _us_metrics(US_BASE_LOG + US_SELL_ALL)
    assert h == {}
    assert pc.chg_pct == pytest.approx(_US_PCT, abs=1e-4)
    assert m["today_change_pct"] == pytest.approx(m0["today_change_pct"], abs=1e-9)
    assert _step(book, "2026-11-27") == pytest.approx(_US_PCT, abs=1e-3)
    assert m["perf_1w"] == pytest.approx(m0["perf_1w"], abs=1e-9)


def test_b_the_late_trade_belongs_to_the_next_session_once_it_exists(_us_clock, monkeypatch):
    """11-30 행이 생기면 그 매매는 11-30 의 걸음이 된다 — 체결가 대비 손익이 그날의 성과다."""
    log = US_BASE_LOG + US_LATE
    h = _replayed(log, "US")
    raw, close = _us_frames()
    live = {"AAPL": 361.0, "MSFT": 494.0, "NVDA": 151.0}
    close.loc[pd.Timestamp("2026-11-30")] = [live[t] for t in close.columns]
    monkeypatch.setattr(mc, "is_us_market_open", lambda now=None: True)
    book = hr.build_book(log, close, "US")
    noon = datetime(2026, 11, 30, 12, 0, tzinfo=ET)
    pc = ps.portfolio_daily_change(h, raw, live, noon, trade_log=log, market="US")
    chg = (8 * (361.0 - 358.54) + 2 * (360.0 - 358.54) + 5 * (494.0 - 492.85)
           + 4 * (151.0 - 180.25))
    base = 10 * 358.54 + 5 * 492.85 + 4 * 180.25
    assert pc.chg_pct == pytest.approx(chg / base * 100, abs=1e-4)
    assert _step(book, "2026-11-30") == pytest.approx(pc.chg_pct, abs=1e-3)
    assert _step(book, "2026-11-27") == pytest.approx(_US_PCT, abs=1e-3)


# ── 같은 날 매수 · 기록 · 장 전 기록 — 카드 = 장부 ─────────────────────────────

US_LIVE = {"AAPL": 361.0, "MSFT": 494.0, "NVDA": 151.0}
US_NOON = datetime(2026, 11, 30, 12, 0, tzinfo=ET)
_V27 = 10 * 358.54 + 5 * 492.85
_HELD_MOVE = 10 * (361.0 - 358.54) + 5 * (494.0 - 492.85)     # 11-30 장중, 11-27 보유분


def _us_intraday(log, monkeypatch):
    monkeypatch.setattr(mc, "is_us_market_open", lambda now=None: True)
    h = _replayed(log, "US")
    raw, close = _us_frames()
    close.loc[pd.Timestamp("2026-11-30")] = [US_LIVE[t] for t in close.columns]
    book = hr.build_book(log, close, "US")
    pc = ps.portfolio_daily_change(h, raw, US_LIVE, US_NOON, trade_log=log, market="US")
    return pc, book


def _us_premarket(log):
    h = _replayed(log, "US")
    raw, close = _us_frames()
    book = hr.build_book(log, close, "US")
    pc = ps.portfolio_daily_change(h, raw, {}, US_NOW, trade_log=log, market="US")
    return pc, book


def test_c_a_same_day_buy_counts_from_its_fill_price(_us_clock, monkeypatch):
    """오늘 NVDA 100주를 $150 에 산다 — 그 매수분은 체결가부터의 등락이고, 매수 금액이 분모에 든다.
    (예전에는 그 돈을 치른 입금이 있었는지·원래 현금으로 샀는지에 따라 분모가 갈렸다.)"""
    log = US_BASE_LOG + [_t(201, "2026-11-30", "NVDA", "ADD", 100, 150.0)]
    pc, book = _us_intraday(log, monkeypatch)
    want = (_HELD_MOVE + 100 * (151.0 - 150.0)) / (_V27 + 15_000) * 100
    assert pc.chg_pct == pytest.approx(want, abs=1e-4)
    assert _step(book, "2026-11-30") == pytest.approx(want, abs=1e-4)


def test_c_a_buy_dated_on_the_last_session_belongs_to_it(_us_clock):
    """11-27 날짜로 장 전에 적은 매수는 11-27 세션 몫이다 (체결가 → 11-27 종가)."""
    log = US_BASE_LOG + [_t(201, "2026-11-27", "NVDA", "ADD", 100, 150.0)]
    pc, book = _us_premarket(log)
    chg = 10 * (358.54 - 355.58) + 5 * (492.85 - 489.93) + 100 * (150.49 - 150.0)
    want = chg / (10 * 355.58 + 5 * 489.93 + 15_000) * 100
    assert pc.chg_pct == pytest.approx(want, abs=1e-4)
    assert _step(book, "2026-11-27") == pytest.approx(want, abs=1e-4)


@pytest.mark.parametrize("record", [
    # 장중 보유 등록 — 평단 $100 · 현재가 $151 (체결가로 세면 하루 +51% 가 섞인다)
    [_t(201, "2026-11-30", "NVDA", "ADD", 20, 100.0, origin="registration")],
    # ✎ 수정 — AAPL +5주 (원가 +$1,000)
    [_t(200, "2026-11-30", "AAPL", "ADJUST", 5, 1_000.0)],
], ids=["registration", "adjust"])
def test_c_records_on_the_day_are_not_performance(_us_clock, monkeypatch, record):
    base, book0 = _us_intraday(US_BASE_LOG, monkeypatch)
    pc, book = _us_intraday(US_BASE_LOG + record, monkeypatch)
    assert base.chg_pct == pytest.approx(_HELD_MOVE / _V27 * 100, abs=1e-4)
    assert pc.chg_pct == pytest.approx(base.chg_pct, abs=1e-4)
    assert _step(book, "2026-11-30") == pytest.approx(base.chg_pct, abs=1e-4)
    # 누적 시간가중 수익률(1W·1M·기간 막대의 근거)도 그대로다. 평가손익률 곡선은 기록으로 바뀐다
    # (보유가 늘었다) — 그건 '점프' 이고 성과가 아니다.
    assert hr.compound(book.daily_return) == pytest.approx(hr.compound(book0.daily_return), abs=1e-12)


@pytest.mark.parametrize("record", [
    [_t(200, "2026-11-30", "AAPL", "ADJUST", 10, 2_000.0)],
    [_t(201, "2026-11-30", "NVDA", "ADD", 20, 150.0, origin="registration")],
    [_t(200, "2026-11-30", "AAPL", "UPDATE", 3, 0.0)],
], ids=["adjust", "registration", "update"])
def test_c_records_written_before_the_open_belong_to_the_next_session(_us_clock, record):
    pc, book = _us_premarket(US_BASE_LOG + record)
    assert pc.chg_pct == pytest.approx(_US_PCT, abs=1e-4)
    assert _step(book, "2026-11-27") == pytest.approx(_US_PCT, abs=1e-4)
    assert pc.holdings_n == 2
