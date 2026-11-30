"""
자산곡선의 끝과 처음 — 운영자 결정 O-3 · O-1 (2026-11-27).

  O-3  마지막 점이 시간외 **체결가**면 응답이 그렇게 말한다 — 레코드 마지막 점의 `session`
       ('pre'·'regular'·'post'·'closed'). 판정은 **포트폴리오 시장**의 시계 + 그 칸에 시간외 체결이
       실제로 들어갔는가(`extended`)다 (2026-11 검토: 시계만 보면 정규장 종가에 '시간외' 가 붙었다).
       화면은 'pre'/'post' 에 '시간외 가격' 을 붙인다.
  O-1  첫 거래가 일봉 보관 범위(최근 5년, price_source.RETENTION_YEARS)보다 이르면 `/metrics`
       가 `history_truncated` · `history_start` 를 싣는다. 화면은 '누적 수익률은 최근 5년
       (YYYY-MM-DD~) 기준입니다' 를 붙인다.

네트워크·DB 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.services import portfolio_calculator as pc
from backend.services.price_source import RETENTION_YEARS, retention_cutoff

ET, KST = ZoneInfo("America/New_York"), ZoneInfo("Asia/Seoul")

# 2026-11-24 화요일 (미국·한국 모두 평일)
_TUE = "2026-11-24"


@pytest.mark.parametrize("market, now, last, want", [
    # 미국 — ET. 시간외 체결이 들어간 칸(extended=True)일 때
    ("US", datetime(2026, 11, 24, 7, 0, tzinfo=ET), _TUE, "pre"),
    ("US", datetime(2026, 11, 24, 11, 0, tzinfo=ET), _TUE, "regular"),
    ("US", datetime(2026, 11, 24, 17, 30, tzinfo=ET), _TUE, "post"),
    ("US", datetime(2026, 11, 24, 21, 0, tzinfo=ET), _TUE, "closed"),     # 시간외 끝 — 확정 종가 칸
    ("US", datetime(2026, 11, 24, 3, 0, tzinfo=ET), _TUE, "closed"),      # 프리마켓 전
    ("US", datetime(2026, 11, 24, 17, 30, tzinfo=ET), "2026-11-23", "closed"),   # 어제 칸 = 종가
    # 한국 — KST. 같은 순간이라도 시장마다 답이 다르다
    ("KR", datetime(2026, 11, 24, 8, 45, tzinfo=KST), _TUE, "pre"),
    ("KR", datetime(2026, 11, 24, 10, 0, tzinfo=KST), _TUE, "regular"),
    ("KR", datetime(2026, 11, 24, 16, 30, tzinfo=KST), _TUE, "post"),
    ("KR", datetime(2026, 11, 24, 19, 0, tzinfo=KST), _TUE, "closed"),
])
def test_the_last_point_session_follows_the_portfolio_market(market, now, last, want):
    assert pc.last_point_session(last, market, now, extended=True) == want


@pytest.mark.parametrize("market, now", [
    ("US", datetime(2026, 11, 24, 7, 0, tzinfo=ET)),
    ("US", datetime(2026, 11, 24, 17, 30, tzinfo=ET)),
    ("KR", datetime(2026, 11, 24, 8, 45, tzinfo=KST)),
    ("KR", datetime(2026, 11, 24, 16, 30, tzinfo=KST)),
])
def test_after_hours_clock_alone_is_not_an_after_hours_price(market, now):
    """장 마감 뒤라도 그 칸이 정규장 종가면(시간외 체결이 안 들어갔으면) 'closed' — 표시가 없다."""
    assert pc.last_point_session(_TUE, market, now) == "closed"
    assert pc.last_point_session(_TUE, market, now, extended=False) == "closed"


def _curve(dates, market="US", now=None, extended=None):
    idx = pd.DatetimeIndex(pd.to_datetime(dates))
    close = pd.DataFrame({"AAPL": [100.0 + i for i in range(len(idx))],
                          "^GSPC": [4000.0 + i for i in range(len(idx))],
                          "^KS11": [2500.0 + i for i in range(len(idx))]}, index=idx)
    hold = {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"}}
    log = [{"date": dates[0], "ticker": "CASH", "type": "DEPOSIT", "q": 1000.0, "price": 1.0},
           {"date": dates[0], "ticker": "AAPL", "type": "ADD", "q": 10, "price": 100.0}]
    rp, hbd, init, cf, eq = pc.build_return_pct_curve(hold, log, close, market=market)
    return pc.return_pct_to_records(rp, hbd, close, [], init, cf, eq, market=market, now=now,
                                    extended=extended)


def test_only_the_last_record_carries_the_session():
    recs = _curve(["2026-11-20", "2026-11-23", "2026-11-24"],
                  now=datetime(2026, 11, 24, 17, 30, tzinfo=ET), extended={"AAPL": _TUE})
    assert recs[-1]["date"] == _TUE and recs[-1]["session"] == "post"
    assert all("session" not in r for r in recs[:-1])


def test_the_marker_needs_an_extended_trade_in_a_held_ticker_on_the_last_day():
    """17:30 ET 의 마지막 점 — 시간외 체결이 없거나, 다른 날 칸이거나, 보유하지 않은 종목이면 'closed'."""
    now = datetime(2026, 11, 24, 17, 30, tzinfo=ET)
    days = ["2026-11-20", "2026-11-23", "2026-11-24"]
    assert _curve(days, now=now)[-1]["session"] == "closed"                              # 출처 모름
    assert _curve(days, now=now, extended={})[-1]["session"] == "closed"                 # 정규장 종가
    assert _curve(days, now=now, extended={"AAPL": "2026-11-23"})[-1]["session"] == "closed"
    assert _curve(days, now=now, extended={"MSFT": _TUE})[-1]["session"] == "closed"     # 보유 아님
    assert _curve(days, now=now, extended={"AAPL": _TUE})[-1]["session"] == "post"


def test_a_korean_curve_is_judged_on_the_korean_clock():
    # 17:30 ET 11-24 = 07:30 KST 11-25 — 한국 오늘은 11-25 라 11-24 칸은 확정 종가다
    now_kst = datetime(2026, 11, 24, 17, 30, tzinfo=ET).astimezone(KST)
    recs = _curve(["2026-11-20", "2026-11-23", "2026-11-24"], market="KR", now=now_kst)
    assert recs[-1]["session"] == "closed"


# ── O-1 보관 범위 ─────────────────────────────────────────────────────────────

def _frame(start: str, n=5):
    return pd.DataFrame({"AAPL": [1.0] * n}, index=pd.bdate_range(start, periods=n))


def test_a_first_trade_older_than_retention_is_flagged_with_the_curve_start():
    today = date(2026, 11, 27)
    cut = retention_cutoff(today)
    old = [{"date": "2019-03-04", "ticker": "CASH", "type": "DEPOSIT", "q": 1.0}]
    w = pc.history_window(old, _frame("2021-11-29"), today=today, curve_frame=True)
    assert w == {"history_truncated": True, "history_start": "2021-11-29", "history_reason": "retention",
                 "history_years": RETENTION_YEARS, "first_trade_date": "2019-03-04"}
    assert cut.isoformat() <= "2021-11-29"


def test_a_young_account_is_not_flagged():
    today = date(2026, 11, 27)
    w = pc.history_window([{"date": "2024-01-02", "ticker": "AAPL", "type": "ADD"}],
                          _frame("2021-11-29"), today=today, curve_frame=True)
    assert w["history_truncated"] is False and w["history_start"] is None
    assert w["first_trade_date"] == "2024-01-02"
    assert pc.history_window([], pd.DataFrame(), today=today)["first_trade_date"] is None


def test_without_a_frame_the_start_is_the_retention_cutoff():
    today = date(2026, 11, 27)
    w = pc.history_window([{"date": "2010-01-04"}], pd.DataFrame(), today=today)
    assert w["history_truncated"] is True and w["history_start"] == retention_cutoff(today).isoformat()


def test_truncation_is_decided_by_where_the_curve_starts_not_by_the_cutoff_alone():
    """(2026-11 검토) 예전에는 첫 거래일을 보관 범위 첫날과만 비교했다."""
    today = date(2026, 11, 27)
    cut = retention_cutoff(today)
    # ① 첫 거래가 보관 범위 첫날보다 이르지만 프레임이 그보다 앞에서 시작한다 — 곡선은 첫 거래부터다
    before_cut = (pd.Timestamp(cut) - pd.Timedelta(days=10)).date()
    frame = _frame((pd.Timestamp(before_cut) - pd.Timedelta(days=7)).date().isoformat(), n=30)
    w = pc.history_window([{"date": before_cut.isoformat()}], frame, today=today, curve_frame=True)
    assert w["history_truncated"] is False and w["history_start"] is None and w["history_reason"] is None
    # ② 보관 범위 안인데 프레임이 첫 거래보다 늦게 시작한다 (그 앞 일봉 없음) — 잘렸다고 말한다
    w = pc.history_window([{"date": "2024-01-02"}], _frame("2024-03-04"), today=today, curve_frame=True)
    assert w["history_truncated"] is True and w["history_start"] == "2024-03-04"
    assert w["history_reason"] == "no_prices"
    # ③ 토요일 입금 → 월요일 시작: 사이에 평일이 없다 — 잘린 것이 아니다
    w = pc.history_window([{"date": "2024-03-02"}], _frame("2024-03-04"), today=today, curve_frame=True)
    assert w["history_truncated"] is False
    # ④ 금요일 첫 거래 → 월요일 시작: 금요일 하루가 빠졌다
    w = pc.history_window([{"date": "2024-03-01"}], _frame("2024-03-04"), today=today, curve_frame=True)
    assert w["history_truncated"] is True and w["history_reason"] == "no_prices"


def test_a_frame_that_is_not_the_curve_frame_is_judged_by_the_cutoff_only():
    """(2026-11-30 검토) AI 피드백은 5일 프레임으로 지표를 낸다 — 그 프레임의 첫 날은 곡선의 시작이
    아니다. 곡선용 프레임이라고 말하지 않으면 보관 범위 첫날과만 비교한다."""
    today = date(2026, 11, 30)
    five = _frame("2026-11-23")
    w = pc.history_window([{"date": "2025-03-03"}], five, today=today)
    assert w["history_truncated"] is False and w["history_start"] is None
    w = pc.history_window([{"date": "2019-03-04"}], five, today=today)
    assert w["history_truncated"] is True and w["history_start"] == retention_cutoff(today).isoformat()


def test_metrics_carry_the_window_fields():
    idx = pd.bdate_range("2026-01-05", periods=30)
    close = pd.DataFrame({"AAPL": [100.0 + i for i in range(30)], "^GSPC": [4000.0] * 30}, index=idx)
    hold = {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"}}
    log = [{"date": "2015-06-01", "ticker": "AAPL", "type": "ADD", "q": 10, "price": 100.0}]
    curve = pc.build_equity_curve(hold, log, close)
    m = pc.calculate_metrics(hold, close, curve, trade_log=log, curve_frame=True)
    assert m["history_truncated"] is True and m["history_start"] == "2026-01-05"
    assert m["first_trade_date"] == "2015-06-01" and m["history_years"] == RETENTION_YEARS
