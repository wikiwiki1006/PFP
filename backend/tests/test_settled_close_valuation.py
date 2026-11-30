"""
장이 닫혔는데 DB 에 아직 그 세션 종가가 없을 때 — 보유 평가·1DAY 도 그 세션 종가를 쓴다.

2026-11-25 01:05 KST: 상단 띠·현재가는 11-24 종가(공식)였는데 보유 표·1DAY·국면은 11-23
종가였다. 로컬 수집이 꺼져 있고 11-24 일봉 Close 가 NaN 이라 DB 에 11-24 행이 없었고,
실시간 주입은 `price_can_move`(한국 18:00 까지)로 막혀 있었다.

그리고 같은 요청 두 번에 한국 1W 가 −9.57% ↔ −4.22% 로 갈렸다 — 한국 프레임에 들어간
^VIX 의 실시간가가 있을 때만 미국 날짜 행(11-24)이 생겼다.

여기서 재는 것
  · 희소 프레임(1DAY·보유 표): 그 세션 관측치가 없을 때만 넣는다 → 일변동 = 그 세션 대 전 세션
  · ffill 프레임(곡선): DB 에 그 세션이 없으면 넣고, 있으면 건드리지 않는다
  · `settled_closes` — 한국은 공식 종가 기록의 날짜, 미국은 확정 뒤 기록된 스냅샷만
  · 결과는 60초 동안 나눠 쓴다
  · 한국 포트폴리오 프레임에는 ^VIX 가 없고, 다른 시장 종목은 새 날짜 행을 만들지 못한다
  · 1DAY 분모는 전 세션 뒤의 입출금을 되돌린다 (입금·출금 둘 다)
DB·네트워크 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import patch
import zoneinfo

import pandas as pd
import pytest

from backend.services import live_prices as lp
from backend.services import live_quotes as lq
from backend.services import market_calendar as mc
from backend.services import price_series as ps

KST = zoneinfo.ZoneInfo("Asia/Seoul")
ET = zoneinfo.ZoneInfo("America/New_York")
KR, US = "005930.KS", "AAPL"
MON, TUE = pd.Timestamp("2026-11-23"), pd.Timestamp("2026-11-24")
NIGHT_KST = datetime(2026, 11, 25, 1, 30, tzinfo=KST)        # 한국 마감 10시간 뒤


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch):
    monkeypatch.setattr(lp, "_settled_memo", {})


def _at(when: datetime):
    return patch.multiple(mc, now_et=lambda *a, **k: when.astimezone(ET),
                          now_kst=lambda *a, **k: when.astimezone(KST))


# ── 희소 프레임 (1DAY · 보유 표) ──────────────────────────────────────────────

def test_sparse_frame_gets_the_settled_close_and_daily_change_uses_it(monkeypatch):
    raw = pd.DataFrame({KR: [183_100.0, 177_500.0]}, index=pd.to_datetime(["2026-11-20", "2026-11-23"]))
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {KR: (TUE, 189_400.0, False)})
    with _at(NIGHT_KST):
        out = lp._ensure_prev_close(raw, [KR])
        dc = ps.daily_change(out, KR, None)
    assert out.loc[TUE, KR] == 189_400.0
    assert list(raw.index) == list(pd.to_datetime(["2026-11-20", "2026-11-23"])), "입력 프레임을 고쳤다"
    assert dc.price == 189_400.0 and dc.prev_close == 177_500.0
    assert dc.as_of == TUE and dc.is_live is False
    assert round(dc.chg_pct, 2) == 6.70


def test_sparse_frame_keeps_a_close_that_is_already_there(monkeypatch):
    raw = pd.DataFrame({KR: [177_500.0, 189_400.0]}, index=[MON, TUE])
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {KR: (TUE, 1.0, True)})
    out = lp._ensure_prev_close(raw, [KR])
    assert out.loc[TUE, KR] == 189_400.0


# ── ffill 프레임 (곡선) ───────────────────────────────────────────────────────

def _filled():
    return pd.DataFrame({KR: [183_100.0, 177_500.0], "^KS11": [4_869.96, 4_708.54]},
                        index=pd.to_datetime(["2026-11-20", "2026-11-23"]))


def test_filled_frame_gets_the_session_row_when_the_db_lacks_it(monkeypatch):
    monkeypatch.setattr(lp, "_get_live_prices", lambda t: {})
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {
        KR: (TUE, 189_400.0, False), "^KS11": (TUE, 5_006.03, False)})
    monkeypatch.setattr(mc, "price_can_move", lambda t: False)
    with _at(NIGHT_KST):
        out = lp._inject_live(_filled(), market="KR")
    assert out.index[-1] == TUE
    assert out.loc[TUE, KR] == 189_400.0 and out.loc[TUE, "^KS11"] == 5_006.03


def test_filled_frame_is_not_touched_when_the_db_has_the_session(monkeypatch):
    frame = _filled()
    frame.loc[TUE] = [189_400.0, 5_006.03]
    monkeypatch.setattr(lp, "_get_live_prices", lambda t: {})
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {KR: (TUE, 1.0, True)})
    monkeypatch.setattr(mc, "price_can_move", lambda t: False)
    out = lp._inject_live(frame, market="KR")
    assert out.loc[TUE, KR] == 189_400.0


def test_settled_closes_are_not_injected_for_a_ticker_that_can_move(monkeypatch):
    monkeypatch.setattr(lp, "_get_live_prices", lambda t: {})
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {KR: (TUE, 189_400.0, False)})
    monkeypatch.setattr(mc, "price_can_move", lambda t: True)
    out = lp._inject_live(_filled(), market="KR")
    assert TUE not in out.index


# ── 한 시장 프레임 · 새 날짜 행 ───────────────────────────────────────────────

def test_kr_portfolio_frame_has_no_us_vol_index(monkeypatch):
    from backend.routers import portfolio as prt
    asked = {}

    def fake_close_df(tickers, **kw):
        asked["tickers"] = list(tickers)
        return _filled()
    monkeypatch.setattr(prt, "get_close_df", fake_close_df)
    monkeypatch.setattr(prt, "_inject_live", lambda df, market=None: df)
    prt._portfolio_close_df({KR: {"q": 1}, "CASH": {"q": 1}}, market="KR")
    assert "^VIX" not in asked["tickers"] and "^KS11" in asked["tickers"], asked
    prt._portfolio_close_df({US: {"q": 1}}, market="US")
    assert {"^GSPC", "^VIX"} <= set(asked["tickers"]), asked


def test_a_live_quote_from_another_market_does_not_add_a_row(monkeypatch):
    """한국 프레임에 미국 종목(옛 데이터·^VIX)이 있어도, 그 실시간가는 미국 날짜 행을 만들지 못한다."""
    frame = _filled()
    frame["^VIX"] = [17.0, 18.0]
    us_open = datetime(2026, 11, 24, 11, 0, tzinfo=ET)          # KST 11-25 01:00
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {})
    monkeypatch.setattr(mc, "price_can_move", lambda t: t == "^VIX")
    outs = []
    for live in ({"^VIX": 21.0}, {}):                           # 실시간가가 있다가 없다가
        monkeypatch.setattr(lp, "_get_live_prices", lambda t, live=live: dict(live))
        with _at(us_open):
            outs.append(lp._inject_live(frame, market="KR"))
    assert list(outs[0].index) == list(frame.index), "미국 실시간가가 한국 프레임에 행을 만들었다"
    pd.testing.assert_frame_equal(outs[0], outs[1])             # 같은 요청 → 같은 프레임
    # 시장을 모르는 호출자는 예전처럼 (행을 만든다)
    monkeypatch.setattr(lp, "_get_live_prices", lambda t: {"^VIX": 21.0})
    with _at(us_open):
        legacy = lp._inject_live(frame)
    assert TUE in legacy.index


def test_repeated_kr_portfolio_frames_are_identical_when_the_vix_quote_flickers(monkeypatch):
    from backend.routers import portfolio as prt
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: _filled()[[t for t in tickers if t in (KR, "^KS11")]])
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {})
    monkeypatch.setattr(mc, "price_can_move", lambda t: t == "^VIX")
    frames = []
    for live in ({"^VIX": 21.0}, {}, {"^VIX": 22.0}):
        monkeypatch.setattr(lp, "_get_live_prices", lambda t, live=live: {k: v for k, v in live.items() if k in t})
        with _at(datetime(2026, 11, 24, 11, 0, tzinfo=ET)):
            frames.append(prt._portfolio_close_df({KR: {"q": 1}}, market="KR"))
    for f in frames[1:]:
        pd.testing.assert_frame_equal(frames[0], f)


# ── settled_closes / _get_settled_closes ─────────────────────────────────────

def test_settled_closes_uses_the_korean_official_record_and_us_snapshot_after_settle(monkeypatch):
    monkeypatch.setattr(mc, "price_can_move", lambda t: False)
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: TUE.date())
    monkeypatch.setattr(mc, "last_completed_session", lambda now=None: date(2026, 11, 24))
    monkeypatch.setattr(lq, "_settled_seen", {})
    monkeypatch.setattr(lq, "kr_latest_official_close", lambda t: (TUE.date(), 189_400.0) if t == KR else None)
    snaps = {US: {"price": 231.0, "age_sec": 10.0}, "MSFT": {"price": 400.0, "age_sec": 99_999.0}}
    monkeypatch.setattr(lq, "get_quotes", lambda tickers, **kw: {t: snaps[t] for t in tickers if t in snaps})
    monkeypatch.setattr(lq, "_predates_last_close", lambda t, q: q["age_sec"] > 1000)
    with _at(NIGHT_KST):
        got = lq.settled_closes([KR, US, "MSFT", "BTC-USD"])
    assert got == {KR: (TUE.date(), 189_400.0), US: (date(2026, 11, 24), 231.0)}


def test_settled_closes_skips_a_korean_record_older_than_the_last_session(monkeypatch):
    monkeypatch.setattr(mc, "price_can_move", lambda t: False)
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: TUE.date())
    monkeypatch.setattr(mc, "last_completed_session", lambda now=None: date(2026, 11, 24))
    monkeypatch.setattr(lq, "kr_latest_official_close", lambda t: (MON.date(), 177_500.0))
    monkeypatch.setattr(lq, "get_quotes", lambda tickers, **kw: {})
    assert lq.settled_closes([KR]) == {}


def test_get_settled_closes_marks_db_presence_and_is_memoised(monkeypatch):
    import backend.db as db
    calls = []
    monkeypatch.setattr(db, "is_available", lambda: True)
    monkeypatch.setattr(mc, "price_can_move", lambda t: False)
    monkeypatch.setattr(lq, "settled_closes", lambda t: calls.append(list(t)) or {
        KR: (TUE.date(), 189_400.0), US: (date(2026, 11, 24), 231.0)})
    monkeypatch.setattr(lq, "last_stored_dates", lambda t: {KR: MON.date(), US: date(2026, 11, 24)})
    a = lp._get_settled_closes([KR, US])
    b = lp._get_settled_closes([US, KR])
    assert a == b == {KR: (TUE, 189_400.0, False), US: (TUE, 231.0, True)}
    assert len(calls) == 1, "60초 안에 다시 물었다"


def test_get_settled_closes_without_db_is_empty(monkeypatch):
    import backend.db as db
    monkeypatch.setattr(db, "is_available", lambda: False)
    monkeypatch.setattr(mc, "price_can_move", lambda t: False)
    monkeypatch.setattr(lq, "settled_closes", lambda t: pytest.fail("DB 없이 물었다"))
    assert lp._get_settled_closes([KR]) == {}


# ── 1DAY 분모: 입출금은 성과가 아니다 ─────────────────────────────────────────

def _one_day():
    raw = pd.DataFrame({KR: [100_000.0, 99_000.0]}, index=[MON, TUE])
    holdings = {KR: {"q": 100}, "CASH": {"q": 1_000_000.0}}
    return raw, holdings


@pytest.mark.parametrize("flow", [
    {"date": "2026-11-24", "ticker": "CASH", "type": "WITHDRAW", "q": 500_000.0},
    {"date": "2026-11-25", "ticker": "CASH", "type": "DEPOSIT", "q": 10_000_000_000_000.0},
])
def test_today_flows_do_not_move_the_one_day_percentage(flow, monkeypatch):
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: TUE.date())
    raw, holdings = _one_day()
    with _at(NIGHT_KST):
        before = ps.portfolio_daily_change(holdings, raw, trade_log=[])
        delta = flow["q"] if flow["type"] == "DEPOSIT" else -flow["q"]
        after_holdings = {**holdings, "CASH": {"q": holdings["CASH"]["q"] + delta}}
        after = ps.portfolio_daily_change(after_holdings, raw, trade_log=[flow])
    assert before.chg_val == after.chg_val == -100_000.0
    assert after.chg_pct == before.chg_pct, (before.chg_pct, after.chg_pct)
    # 원장을 안 주면 예전처럼 지금 현금 — 그래서 움직였다
    old = ps.portfolio_daily_change(after_holdings, raw)
    assert old.chg_pct != before.chg_pct


def test_flows_on_or_before_the_previous_close_stay_in_the_denominator(monkeypatch):
    monkeypatch.setattr(mc, "last_completed_kr_session", lambda now=None: TUE.date())
    raw, holdings = _one_day()
    log = [{"date": "2026-11-23", "ticker": "CASH", "type": "DEPOSIT", "q": 1_000_000.0},
           {"date": "2026-01-02", "ticker": "CASH", "type": "DEPOSIT", "q": 5_000.0},
           # 전 세션(11-23) 날짜의 매매 — 그 마감에 이미 들어 있다. (2026-11-30 정의 변경: 세션
           # 당일(11-24) 매매는 체결가로 1DAY 에 들어가므로 이 시험의 '아무것도 안 바뀐다' 와 맞지 않는다)
           {"date": "2026-11-23", "ticker": KR, "type": "ADD", "q": 1, "price": 99_000.0}]
    with _at(NIGHT_KST):
        a = ps.portfolio_daily_change(holdings, raw, trade_log=log)
        b = ps.portfolio_daily_change(holdings, raw, trade_log=[])
    assert a.chg_pct == b.chg_pct
