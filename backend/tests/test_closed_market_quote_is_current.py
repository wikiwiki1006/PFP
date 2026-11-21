"""
장이 닫힌 시간에도 캐시 시세가 **마지막 종가 이후 값**이어야 한다.

2026-11-22(토) 운영: 상단 S&P 500 이 목요일 값 7,306 으로 보였다 (금요일 종가
6,910, -3.7%). 종목 추가 폼의 자동 현재가도 같은 캐시를 써서 틀렸다. 캐시는
"가격이 움직일 수 있는 시간" 에만 갱신했는데, 그 시간에 아무도 화면을 열지
않으면 옛 값이 주말 내내 나갔다.

규칙: 움직일 수 없는 시간이라도, 캐시 값이 그 시장의 마지막 종가 확정 시각보다
먼저 기록됐으면 한 번 다시 받는다. 확정 이후 값이면 받지 않는다 (호출 낭비).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal

FRIDAY = date(2026, 11, 20)
# 토요일 오전 9시(KST) = 금요일 19:00 ET
NOW_UTC = datetime(2026, 11, 21, 0, 0, tzinfo=timezone.utc)


def _age_since(dt_utc: datetime) -> float:
    return (datetime.now(timezone.utc) - dt_utc).total_seconds()


@pytest.fixture
def world(monkeypatch):
    """지금은 토요일, 미국 마지막 확정 세션은 금요일. 가격은 움직일 수 없다."""
    state = {"polled": None, "snap": {}}
    monkeypatch.setattr(mcal, "last_completed_session", lambda now=None: FRIDAY)
    monkeypatch.setattr(lq, "_can_move", lambda t: False)
    monkeypatch.setattr(lq, "_read_snapshot", lambda ts: {t: dict(state["snap"][t]) for t in ts if t in state["snap"]})

    def poll(tickers, interval="1m"):
        state["polled"] = list(tickers)
        return {t: {"price": 6910.39, "prev_close": 7175.83} for t in tickers}
    monkeypatch.setattr(lq, "poll_quotes", poll)
    monkeypatch.setattr(lq, "save_quotes", lambda q, source, session: len(q))
    return state


def _friday_et(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, 20, hour, minute, tzinfo=mcal.ET).astimezone(timezone.utc)


def test_a_quote_from_before_the_last_close_is_refreshed_on_a_closed_day(world):
    thursday_close = datetime(2026, 11, 19, 16, 30, tzinfo=mcal.ET).astimezone(timezone.utc)
    world["snap"]["^GSPC"] = {"price": 7306.28, "age_sec": _age_since(thursday_close)}

    out = lq.get_quotes(["^GSPC"], max_age=60, backfill=False)

    assert world["polled"] == ["^GSPC"], "a pre-close quote was served as current on a closed day"
    assert out["^GSPC"]["price"] == 6910.39


def test_a_quote_from_mid_session_friday_is_still_refreshed(world):
    """금요일 장중 값도 확정 종가가 아니다."""
    world["snap"]["^GSPC"] = {"price": 7000.0, "age_sec": _age_since(_friday_et(14, 0))}

    lq.get_quotes(["^GSPC"], max_age=60, backfill=False)

    assert world["polled"] == ["^GSPC"]


def test_a_quote_recorded_after_the_close_is_not_refetched(world):
    """대조군 — 확정 이후 값이면 주말 내내 다시 부르지 않는다."""
    world["snap"]["^GSPC"] = {"price": 6910.39, "age_sec": _age_since(_friday_et(17, 0))}

    lq.get_quotes(["^GSPC"], max_age=60, backfill=False)

    assert world["polled"] is None, "a settled close was refetched — wasted calls every page view"


def test_a_quote_without_an_age_is_refreshed(world):
    world["snap"]["AAPL"] = {"price": 300.0, "age_sec": None}

    lq.get_quotes(["AAPL"], max_age=60, backfill=False)

    assert world["polled"] == ["AAPL"]
