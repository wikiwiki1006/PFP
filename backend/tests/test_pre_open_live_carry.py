"""장전 이월가는 실시간가가 아니다 — 1DAY·일변동률은 마지막 확정 세션을 그 날짜로 보인다.

운영 2026-12-04 미국 장전(07:20 ET = 21:20 KST): 로그인 뒤 /terminal 이 '1DAY (12/04) +0.00%',
보유 표 헤더 '일변동률 (12/04 종가)' 에 전 종목 +0.00% 를 그렸다. 바로 아래 곡선은 '12/03 기준'.
12/03 세션의 실제 등락(테스트 계정 −1.38%)이 사라졌다.

원인: 장전에도 `price_can_move` 가 참이라 시세를 받는데, 폴링 경로(FMP quote · yfinance)는 정규장
값만 준다 — 장전에 받은 값은 **12/03 종가 그대로**다. 그 값이 '실시간가' 로 나가
`price_series.daily_change` 가 오늘(12/04) 세션을 만들었고(12/03 종가 대비 0%), `_inject_live` 도
12/04 행을 만들었다. 한국 장전(08:30–09:00 KST)도 같은 모양이다.

고친 뒤: 장전에 받은 값 중 오늘 체결이 아닌 것(`live_prices._is_pre_open_carry` — 스냅샷 세션 'pre'
이고 스트림 시간외 체결이 아님)은 실시간가로 내보내지 않는다. 정규장·장 마감 뒤(그날 종가)·실제
시간외 체결은 그대로다.

벽시계에 기대지 않는다 — `market_calendar.now_et`/`now_kst` 를 고정하고, 가짜 시세의 세션은
진짜 `market_session` 이 그 시각에 주는 값으로 단다 (`live_quotes.get_quotes` 가 하는 일).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from unittest.mock import patch
import zoneinfo

import pandas as pd
import pytest

from backend.services import live_prices as lp
from backend.services import live_quotes as lq
from backend.services import market_calendar as mc
from backend.services import portfolio_calculator as pc
from backend.services import price_series as ps

ET = zoneinfo.ZoneInfo("America/New_York")
KST = zoneinfo.ZoneInfo("Asia/Seoul")

US, KR = "AAPL", "005930.KS"
_DAYS = pd.to_datetime(["2026-12-01", "2026-12-02", "2026-12-03"])
# 12/03 세션 등락 −1.38% (100 → 98.62) — 장전에 보여야 하는 값
_US_CLOSES = [101.0, 100.0, 98.62]
_KR_CLOSES = [70000.0, 71000.0, 70020.2]          # 12/03 −1.38%
_US_PREV_MOVE = (98.62 / 100.0 - 1) * 100
_KR_PREV_MOVE = (70020.2 / 71000.0 - 1) * 100

US_PRE = datetime(2026, 12, 4, 7, 20, tzinfo=ET)        # 미국 장전 (21:20 KST)
US_OPEN = datetime(2026, 12, 4, 11, 0, tzinfo=ET)       # 미국 정규장
US_POST = datetime(2026, 12, 4, 17, 0, tzinfo=ET)       # 장 마감 뒤 (애프터마켓 시간대)
KR_PRE = datetime(2026, 12, 4, 8, 45, tzinfo=KST)       # 한국 장전 시간외 (08:30–09:00)
KR_OPEN = datetime(2026, 12, 4, 10, 0, tzinfo=KST)      # 한국 정규장


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "retry_at": {}, "day": None})
    monkeypatch.setattr(lp, "_get_settled_closes", lambda tickers: {})
    start = date(2026, 10, 1)
    weekdays = frozenset(start + timedelta(days=i) for i in range(120)
                         if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: weekdays)


def _at(when: datetime):
    return patch.multiple(mc, now_et=lambda *a, **k: when.astimezone(ET),
                          now_kst=lambda *a, **k: when.astimezone(KST))


def _quotes(prices: dict, source: str = "poll", monkeypatch=None):
    """`get_quotes` 대역 — 세션은 진짜 `market_session` 이 지금(고정된 시계) 주는 값."""
    def fake(need, **kw):
        return {t: {"price": prices[t], "age_sec": 0.0, "source": source,
                    "session": mc.market_session(t)} for t in need if t in prices}
    monkeypatch.setattr(lq, "get_quotes", fake)


def _raw(ticker: str) -> pd.DataFrame:
    closes = _US_CLOSES if ticker == US else _KR_CLOSES
    return pd.DataFrame({ticker: closes}, index=_DAYS)


def _one_day(ticker: str, live: dict, when: datetime):
    holdings = {ticker: {"q": 10, "avg": 50.0}}
    pcd = ps.portfolio_daily_change(holdings, _raw(ticker), live, when, trade_log=[],
                                    market="KR" if ticker == KR else "US")
    rows = pc.get_holdings_detail(holdings, _raw(ticker), live=live, now=when)
    return pcd, rows[0]


# ── 장전: 이월가는 내보내지 않는다 → 마지막 확정 세션 ───────────────────────────

@pytest.mark.parametrize("ticker, when, carry, prev_move", [
    (US, US_PRE, 98.62, _US_PREV_MOVE),
    (KR, KR_PRE, 70020.2, _KR_PREV_MOVE),
], ids=["US-premarket", "KR-preopen"])
def test_pre_open_shows_the_last_settled_session_not_a_flat_today(
        monkeypatch, ticker, when, carry, prev_move):
    _quotes({ticker: carry}, monkeypatch=monkeypatch)
    with _at(when):
        assert mc.price_can_move(ticker) is True          # 장전에도 시세는 받는다 (§2.7)
        assert mc.market_session(ticker) == "pre"
        live = lp._get_live_prices([ticker])
        pcd, row = _one_day(ticker, live, when)
        frame = lp._inject_live(_raw(ticker), market="KR" if ticker == KR else "US")

    assert live == {}, f"장전 이월가 {carry} 가 실시간가로 나갔다: {live}"
    assert pcd.chg_pct == pytest.approx(prev_move, abs=1e-3), (
        f"1DAY {pcd.chg_pct} — 12/03 세션 등락 {prev_move:.2f}% 가 아니다 (예전: 오늘 +0.00%)")
    assert pcd.as_of == pd.Timestamp("2026-12-03")
    assert row["chg_pct"] == pytest.approx(prev_move, abs=1e-3)
    assert row["as_of"] == "2026-12-03" and row["is_live"] is False
    assert list(frame.index) == list(_DAYS), "장전에 오늘(12/04) 행이 생겼다"


def test_a_streamed_premarket_trade_is_still_live(monkeypatch):
    """장전이라도 스트림의 시간외 체결은 오늘의 실제 거래다 — 그대로 쓴다 (O-3)."""
    _quotes({US: 97.5}, source="ws", monkeypatch=monkeypatch)
    with _at(US_PRE):
        live = lp._get_live_prices([US])
        pcd, _ = _one_day(US, live, US_PRE)
    assert live == {US: 97.5}
    assert lp._live_extended(live) == {US}
    assert pcd.as_of == pd.Timestamp("2026-12-04")
    assert pcd.chg_pct == pytest.approx((97.5 / 98.62 - 1) * 100, abs=1e-3)


# ── 정규장·장 마감 뒤: 예전과 같다 ───────────────────────────────────────────────

@pytest.mark.parametrize("ticker, when, px, session", [
    (US, US_OPEN, 99.0, "open"),
    (US, US_POST, 99.5, "post"),        # 장 마감 뒤 폴링 = 그날 정규장 종가
    (KR, KR_OPEN, 70500.0, "open"),
], ids=["US-regular", "US-after-close", "KR-regular"])
def test_regular_and_after_close_values_are_todays_session(monkeypatch, ticker, when, px, session):
    _quotes({ticker: px}, monkeypatch=monkeypatch)
    with _at(when):
        assert mc.market_session(ticker) == session
        live = lp._get_live_prices([ticker])
        pcd, row = _one_day(ticker, live, when)
        frame = lp._inject_live(_raw(ticker), market="KR" if ticker == KR else "US")
    prev = (_US_CLOSES if ticker == US else _KR_CLOSES)[-1]
    assert live == {ticker: px}
    assert pcd.as_of == pd.Timestamp("2026-12-04")
    assert pcd.chg_pct == pytest.approx((px / prev - 1) * 100, abs=1e-3)
    assert row["as_of"] == "2026-12-04" and row["is_live"] is True
    assert frame.loc[pd.Timestamp("2026-12-04"), ticker] == px


def test_a_mixed_portfolio_drops_only_the_pre_open_ticker(monkeypatch):
    """게이트는 티커별이다 (§2.7) — 한국 장중(10:00 KST = 미국 전날 20:00 ET 직후)에는 미국 종목의
    가격이 움직이지 않고, 한국 종목은 실시간이다. 미국 장전(21:20 KST)에는 반대로 한국이 닫혀 있다."""
    _quotes({US: 98.62, KR: 70500.0}, monkeypatch=monkeypatch)
    with _at(US_PRE):
        assert lp._get_live_prices([US, KR]) == {}        # 미국 장전 이월가 · 한국은 장 밖
    lp._live_px.update({"prices": {}, "retry_at": {}, "carry": {}, "ext": {}})
    with _at(KR_OPEN):
        assert lp._get_live_prices([US, KR]) == {KR: 70500.0}


def test_the_carry_is_not_a_fetch_failure(monkeypatch, caplog):
    """장전 이월가는 받기 실패가 아니다 — 재시도 대기·'못 받은 종목' 경고를 걸지 않고, 60초 안에는
    다시 묻지 않는다 (캐시에 남긴다)."""
    calls = []

    def fake(need, **kw):
        calls.append(list(need))
        return {t: {"price": 98.62, "age_sec": 0.0, "source": "poll",
                    "session": mc.market_session(t)} for t in need}
    monkeypatch.setattr(lq, "get_quotes", fake)
    with _at(US_PRE), caplog.at_level("WARNING"):
        assert lp._get_live_prices([US]) == {}
        assert lp._get_live_prices([US]) == {}
    assert calls == [[US]], f"60초 안에 다시 물었다: {calls}"
    assert lp._live_px["retry_at"] == {}
    assert not [r for r in caplog.records if "못 받은" in r.getMessage()]


# ── AI 피드백 입력도 같은 값 ────────────────────────────────────────────────────

def test_metrics_today_change_in_pre_market_is_the_settled_session(monkeypatch):
    """화면이 AI 피드백에 넘기는 `today_chg_pct` 는 /metrics 의 `today_change_pct` 다
    (AlphaTerminal → getAnalystFeedback). 장전에 그 값이 12/03 세션 등락이어야 한다."""
    _quotes({US: 98.62}, monkeypatch=monkeypatch)
    holdings = {US: {"q": 10, "avg": 50.0}}
    with _at(US_PRE):
        live = lp._get_live_prices([US])
        m = pc.calculate_metrics(holdings, _raw(US), raw_df=_raw(US), live=live, market="US",
                                 trade_log=[], now=US_PRE)
    assert m["today_change_pct"] == pytest.approx(_US_PREV_MOVE, abs=1e-3)
    assert str(m["as_of"])[:10] == "2026-12-03"
