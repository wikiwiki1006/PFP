"""장중 브리핑 (운영자 요청 2026-12-07) — 모델·시세·뉴스는 전부 모킹한다.

약속:
  · 정규장만 (미국 09:30~16:00 ET · 조기 폐장 13:00, 한국 09:00~15:30 KST). 밖이면 400 + 정규장 시각(한국 시각).
  · 한국 평일 공휴일은 `kr_market_status` 가 'open' 으로 오판한다 → 벤치마크 시세의 거래일이 오늘이 아니면 400.
  · 보유 없음 200 is_empty · 만드는 중이면 합류 · 30분 안 같은 보유면 재사용 · 시장 격리.
  · 종목별 등락·합계는 화면 1DAY 카드와 같은 함수 (`portfolio_daily_change`). 실시간가가 없으면 0% 가
    아니라 '데이터 없음'.
  · 기록(`/daily-brief/history`)에 전날·장중이 섞여 최신순, `kind`. 파일 엔드포인트가 `intraday_brief_` 를 받는다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
import zoneinfo

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.routers.reports as rep
from backend.services import daily_report as dr
from backend.services import intraday_report as ir
from backend.services import market_calendar as mc
from backend.services.auth import current_user
from backend.services.job_store import JobStore

ET = zoneinfo.ZoneInfo("America/New_York")
KST = zoneinfo.ZoneInfo("Asia/Seoul")

US_OPEN = datetime(2026, 12, 7, 10, 32, tzinfo=ET)          # 월요일 정규장
KR_OPEN = datetime(2026, 12, 7, 10, 32, tzinfo=KST)
HOLD = {"AAPL": {"q": 10.0, "avg": 150.0, "sector": "Tech"}}
TRADES = [{"id": 1, "date": "2026-11-20", "ticker": "AAPL", "type": "BUY", "q": 10, "price": 150.0}]


def _at(monkeypatch, when: datetime):
    """market_calendar 의 '지금' 을 고정한다 (now_kst 는 now_et 에서 나온다)."""
    monkeypatch.setattr(mc, "now_et", lambda: when.astimezone(ET))


@pytest.fixture(autouse=True)
def _reset_memo():
    ir._BENCH_DAY_MEMO.clear()
    yield
    ir._BENCH_DAY_MEMO.clear()


# ── 상태 엔드포인트 ─────────────────────────────────────────────────────────────

def _client():
    app = FastAPI()
    app.include_router(rep.router)
    app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    return TestClient(app)


def test_status_open_us_carries_close_time(monkeypatch):
    _at(monkeypatch, US_OPEN)
    r = _client().get("/api/reports/intraday-brief/status?market=US")
    assert r.status_code == 200
    assert r.json() == {"market": "US", "open": True, "status": "open",
                        "closes_at": "2026-12-07T16:00:00-05:00"}


@pytest.mark.parametrize("when,market,status", [
    (datetime(2026, 12, 7, 8, 0, tzinfo=ET), "US", "pre"),
    (datetime(2026, 12, 7, 16, 0, tzinfo=ET), "US", "post"),
    (datetime(2026, 12, 6, 11, 0, tzinfo=ET), "US", "closed"),           # 일요일
    (datetime(2026, 11, 27, 13, 0, tzinfo=ET), "US", "post"),            # 추수감사절 다음 날 조기 폐장
    (datetime(2026, 12, 7, 15, 30, tzinfo=KST), "KR", "post"),
    (datetime(2026, 12, 7, 8, 59, tzinfo=KST), "KR", "pre"),
])
def test_status_outside_regular_hours(monkeypatch, when, market, status):
    _at(monkeypatch, when)
    out = _client().get(f"/api/reports/intraday-brief/status?market={market}").json()
    assert out == {"market": market, "open": False, "status": status, "closes_at": None}


def test_status_open_kr_and_early_close_us(monkeypatch):
    _at(monkeypatch, KR_OPEN)
    assert _client().get("/api/reports/intraday-brief/status?market=KR").json()["closes_at"] == \
        "2026-12-07T15:30:00+09:00"
    _at(monkeypatch, datetime(2026, 11, 27, 12, 59, tzinfo=ET))
    out = _client().get("/api/reports/intraday-brief/status?market=US").json()
    assert out["open"] is True and out["closes_at"] == "2026-11-27T13:00:00-05:00"


def test_status_failure_is_5xx_not_closed(monkeypatch):
    def boom(market, now=None):
        raise RuntimeError("캘린더 실패")
    monkeypatch.setattr(ir, "intraday_status", boom)
    r = _client().get("/api/reports/intraday-brief/status?market=US")
    assert r.status_code == 503 and "캘린더" not in r.text


# ── 시작 엔드포인트 ─────────────────────────────────────────────────────────────

class _NoThread:
    started: list = []

    def __init__(self, target=None, **kw):
        self.target = target

    def start(self):
        _NoThread.started.append(self.target)


@pytest.fixture
def env(monkeypatch):
    import backend.db as db
    monkeypatch.setattr(db, "is_available", lambda: False)
    store = JobStore(kind="reports")
    monkeypatch.setattr(rep, "_store", store)
    holds = {"US": dict(HOLD), "KR": {"005930.KS": {"q": 5.0, "avg": 70000.0}}}
    monkeypatch.setattr(rep, "get_holdings", lambda uid, market="US": holds[market])
    monkeypatch.setattr(rep, "get_trade_log", lambda uid, market="US": TRADES if market == "US" else [])
    monkeypatch.setattr(rep.threading, "Thread", _NoThread)
    _NoThread.started = []
    bench = {"US": date(2026, 12, 7), "KR": date(2026, 12, 7)}
    monkeypatch.setattr(ir, "benchmark_session_day", lambda market: bench[market])
    found: dict = {"row": None, "calls": []}

    def fake_find(uid, market, session_date, holdings_sig, max_age_min):
        found["calls"].append((uid, market, session_date, holdings_sig, max_age_min))
        return found["row"]
    monkeypatch.setattr(rep, "find_intraday_brief", fake_find)
    _at(monkeypatch, US_OPEN)
    return SimpleNamespace(store=store, found=found, holds=holds, bench=bench)


def _start(uid="u1", market="US"):
    return rep.intraday_brief_start({"uid": uid}, market=market)


@pytest.mark.parametrize("when,market,expect", [
    (datetime(2026, 12, 7, 8, 0, tzinfo=ET), "US", "정규장(한국 시각 23:30~06:00)"),
    (datetime(2026, 12, 7, 16, 1, tzinfo=ET), "US", "정규장(한국 시각 23:30~06:00)"),
    (datetime(2026, 7, 7, 8, 0, tzinfo=ET), "US", "정규장(한국 시각 22:30~05:00)"),       # 서머타임
    (datetime(2026, 11, 27, 8, 0, tzinfo=ET), "US", "정규장(한국 시각 23:30~03:00 — 그날은 조기 폐장)"),
    (datetime(2026, 11, 27, 13, 5, tzinfo=ET), "US", "정규장(한국 시각 23:30~06:00)"),   # 조기 폐장 뒤 → 월요일
    (datetime(2026, 12, 7, 15, 31, tzinfo=KST), "KR", "정규장(09:00~15:30)"),
    (datetime(2026, 12, 5, 10, 0, tzinfo=KST), "KR", "정규장(09:00~15:30)"),            # 토요일
])
def test_outside_regular_hours_is_400_with_hours(env, monkeypatch, when, market, expect):
    from fastapi import HTTPException
    _at(monkeypatch, when)
    with pytest.raises(HTTPException) as ei:
        _start(market=market)
    assert ei.value.status_code == 400
    name = "미국" if market == "US" else "한국"
    assert ei.value.detail.startswith(f"지금은 {name} 정규장 시간이 아니라 장중 브리핑을 만들 수 없습니다.")
    assert expect in ei.value.detail
    assert _NoThread.started == []


def test_kr_holiday_weekday_is_refused(env, monkeypatch):
    """평일 공휴일 — kr_market_status 는 'open' 이지만 코스피 마지막 체결이 전 거래일이다."""
    from fastapi import HTTPException
    _at(monkeypatch, KR_OPEN)
    env.bench["KR"] = date(2026, 12, 4)
    with pytest.raises(HTTPException) as ei:
        _start(market="KR")
    assert ei.value.status_code == 400 and "휴장일" in ei.value.detail
    assert _NoThread.started == []


def test_kr_just_opened_is_not_called_a_holiday(env, monkeypatch):
    from fastapi import HTTPException
    _at(monkeypatch, datetime(2026, 12, 7, 9, 10, tzinfo=KST))
    env.bench["KR"] = date(2026, 12, 4)
    with pytest.raises(HTTPException) as ei:
        _start(market="KR")
    assert ei.value.status_code == 400 and "막 열려" in ei.value.detail and "휴장" not in ei.value.detail


def test_holiday_check_failure_closes_kr_but_not_us(env, monkeypatch):
    from fastapi import HTTPException

    def boom(market):
        raise RuntimeError("야후 막힘")
    monkeypatch.setattr(ir, "benchmark_session_day", boom)
    _at(monkeypatch, KR_OPEN)
    with pytest.raises(HTTPException) as ei:
        _start(market="KR")
    assert ei.value.status_code == 503 and "야후" not in ei.value.detail
    _at(monkeypatch, US_OPEN)
    out = _start(market="US")                       # 미국은 규칙 캘린더로 열어 둔다 (경고만)
    assert out["job_id"] and len(_NoThread.started) == 1


def test_empty_portfolio_is_200_is_empty(env):
    env.holds["US"] = {}
    out = _start()
    assert out["job_id"] is None and out["is_empty"] is True and out["detail"]
    assert _NoThread.started == []


def test_second_click_while_running_joins(env):
    first = _start()
    second = _start()
    assert second["job_id"] == first["job_id"] and second["joined"] is True
    assert len(_NoThread.started) == 1
    # 진행 갱신이 표식을 지킨다 — 갱신은 데이터를 통째로 바꾼다.
    assert env.store.update_if(first["job_id"], "pending",
                               {"status": "pending", "pct": 40, "stage": "x", "intraday_market": "US"})
    assert env.store.find_pending("u1", {"intraday_market": "US"}, 600) == first["job_id"]
    # 다른 사용자는 붙지 않는다. 전날 브리핑 진행 표식과도 섞이지 않는다 (시장 격리는 아래 시험).
    assert env.store.find_pending("u1", {"brief_market": "US"}, 600) is None
    other = _start(uid="u2")
    assert other["job_id"] != first["job_id"]


def test_markets_are_isolated(env, monkeypatch):
    us = _start(market="US")
    _at(monkeypatch, KR_OPEN)
    kr = _start(market="KR")
    assert us["job_id"] != kr["job_id"] and len(_NoThread.started) == 2
    assert [c[1] for c in env.found["calls"]] == ["US", "KR"]


def test_recent_brief_is_reused_within_30_minutes(env):
    env.found["row"] = {"filename": "intraday_brief_US_20261207_1015.md",
                        "content": "# ⏱ ALPHA TERMINAL INTRADAY BRIEF (2026년 12월 07일 (월) 10:15 ET 기준)\n본문",
                        "metadata": {"session": "2026년 12월 07일 (월) 10:15 ET"},
                        "created_at": "2026-12-07T15:15:00+00:00"}
    out = _start()
    assert out["reused"] is True and _NoThread.started == []
    r = env.store.get(out["job_id"], owner="u1")["result"]
    assert r["reused"] is True and r["kind"] == "intraday"
    assert r["created_at"] == "2026-12-07T15:15:00+00:00"
    assert "10:15 ET" in r["reused_note"] and "30분" in r["reused_note"]
    assert r["title"] == "장중 브리핑 (미국) — 2026년 12월 07일 (월) 10:15 ET"
    assert r["file_path"] == "intraday_brief_US_20261207_1015.md" and r["saved"] is True
    # 열쇠: 오늘(그 시장) · 오늘까지의 거래 지문 · 30분
    assert env.found["calls"] == [("u1", "US", "2026-12-07",
                                   dr.brief_fingerprint(TRADES, "US", date(2026, 12, 7)),
                                   ir.INTRADAY_REUSE_MIN)]
    assert ir.INTRADAY_REUSE_MIN == 30


def test_fingerprint_counts_todays_trades():
    base = ir.intraday_fingerprint(TRADES, "US", date(2026, 12, 7))
    today = TRADES + [{"id": 2, "date": "2026-12-07", "ticker": "MSFT", "type": "BUY", "q": 1, "price": 400.0}]
    assert ir.intraday_fingerprint(today, "US", date(2026, 12, 7)) != base


@pytest.mark.parametrize("missing,complete", [({}, True), ({"MSFT": "실시간 시세를 받지 못함"}, False)])
def test_generation_job_saves_intraday_record(env, monkeypatch, missing, complete):
    import backend.services.splits as splits
    monkeypatch.setattr(splits, "view", lambda h, m, trade_log=None: SimpleNamespace(holdings=h, trades=trade_log))
    seen = {}

    def fake_gen(holdings, log, market, on_progress=None, trade_log=None, now=None):
        seen["now"] = now
        return ("# 본문", {"__date": "2026년 12월 07일 (월) 10:32 ET", "__session": "2026-12-07",
                         "__as_of": "2026-12-07T10:32-05:00", "__missing": missing})
    monkeypatch.setattr(rep, "generate_intraday_report", fake_gen)
    saved: dict = {}

    def fake_save(filename, content, report_type=None, metadata=None, user_id=None, market=None):
        saved.update(filename=filename, report_type=report_type, meta=metadata, market=market)
        return 1
    monkeypatch.setattr(rep, "save_report", fake_save)
    out = _start()
    _NoThread.started[0]()
    assert saved["report_type"] == "intraday_brief" and saved["market"] == "US"
    assert saved["filename"] == "intraday_brief_US_20261207_1032.md"
    m = saved["meta"]
    assert m["session_date"] == "2026-12-07" and m["complete"] is complete
    assert m["holdings_sig"] == dr.brief_fingerprint(TRADES, "US", date(2026, 12, 7))
    assert m["session"] == "2026년 12월 07일 (월) 10:32 ET"
    job = env.store.get(out["job_id"], owner="u1")
    assert job["status"] == "done"
    res = job["result"]
    assert res["kind"] == "intraday" and res["saved"] is True and res["session"] == m["session"]
    assert res["title"] == "장중 브리핑 (미국) — 2026년 12월 07일 (월) 10:32 ET"
    assert seen["now"].tzinfo is not None


def test_generation_user_reason_is_passed_through(env, monkeypatch):
    import backend.services.splits as splits
    monkeypatch.setattr(splits, "view", lambda h, m, trade_log=None: SimpleNamespace(holdings=h, trades=trade_log))

    def fake_gen(*a, **kw):
        raise RuntimeError("2026년 12월 07일 (월) 10:32 ET 기준 보유 종목 등락을 하나도 구하지 못했습니다 — "
                           "AAPL: 실시간 시세를 받지 못함. 잠시 후 다시 시도해 주세요.")
    monkeypatch.setattr(rep, "generate_intraday_report", fake_gen)
    out = _start()
    _NoThread.started[0]()
    job = env.store.get(out["job_id"], owner="u1")
    assert job["status"] == "error" and "AAPL: 실시간 시세를 받지 못함" in job["message"]


# ── 기록 · 파일 ────────────────────────────────────────────────────────────────

def test_history_mixes_both_kinds_with_kind_field(monkeypatch):
    rows = [{"name": "intraday_brief_US_20261207_1032.md", "type": "intraday_brief",
             "metadata": {"session": "2026년 12월 07일 (월) 10:32 ET"},
             "created_at": "2026-12-07T15:32:00+00:00", "size": 2048},
            {"name": "daily_brief_US_20261207_0900.md", "type": "daily_brief",
             "metadata": {"session": "2026년 12월 04일 (금)"},
             "created_at": "2026-12-07T00:00:00+00:00", "size": 1024}]
    seen = {}

    def fake_list(uid, report_type=None, limit=30, market="US"):
        seen.update(report_type=report_type, limit=limit, market=market)
        return rows
    monkeypatch.setattr(rep, "list_reports", fake_list)
    out = _client().get("/api/reports/daily-brief/history?market=US").json()
    assert set(seen["report_type"]) == {"daily_brief", "intraday_brief"} and seen["market"] == "US"
    assert [(h["kind"], h["title"]) for h in out] == [
        ("intraday", "장중 브리핑 (미국) — 2026년 12월 07일 (월) 10:32 ET"),
        ("daily", "전날 브리핑 (미국) — 2026년 12월 04일 (금)"),
    ]


def test_intraday_title_falls_back_to_head_then_created_at():
    head = "# ⏱ ALPHA TERMINAL INTRADAY BRIEF (2026년 12월 07일 (월) 10:32 KST 기준)\n"
    assert rep.report_title({"type": "intraday_brief", "head": head}, "KR") == \
        "장중 브리핑 (한국) — 2026년 12월 07일 (월) 10:32 KST"
    assert rep.report_title({"type": "intraday_brief", "created_at": "2026-12-07T15:32:00+00:00"}, "US") == \
        "장중 브리핑 (미국) — 2026년 12월 07일 (월) 10:32 ET 작성"
    assert rep.report_title({"type": "intraday_brief"}, "US") == "장중 브리핑 (미국)"


def test_file_endpoint_accepts_intraday_and_hides_others(monkeypatch):
    head = "# ⏱ ALPHA TERMINAL INTRADAY BRIEF (2026년 12월 07일 (월) 10:32 ET 기준)\n\n본문"
    store = {("intraday_brief_US_20261207_1032.md", "u1"): head}
    monkeypatch.setattr(rep, "get_report_content", lambda fn, uid: store.get((fn, uid)))
    c = _client()
    r = c.get("/api/reports/daily-brief/file/intraday_brief_US_20261207_1032.md?market=US")
    assert r.status_code == 200
    assert r.json()["title"] == "장중 브리핑 (미국) — 2026년 12월 07일 (월) 10:32 ET"
    assert r.json()["kind"] == "intraday"
    # 남의 것(소유자 검사에서 None) → 404, 다른 앞머리 → 400
    assert c.get("/api/reports/daily-brief/file/intraday_brief_US_20261207_1033.md?market=US").status_code == 404
    assert c.get("/api/reports/daily-brief/file/lens_AAPL_20261207_1032.md?market=US").status_code == 400


# ── 시세: 1DAY 카드와 같은 숫자 · 실시간가 없으면 데이터 없음 ────────────────────

def _price_env(monkeypatch, live: dict):
    df = pd.DataFrame({"AAPL": [200.0, 210.0], "MSFT": [400.0, 410.0],
                       "SPY": [600.0, 606.0], "^VIX": [15.0, 16.0], "^TNX": [4.1, 4.2]},
                      index=pd.DatetimeIndex(["2026-12-03", "2026-12-04"]))
    monkeypatch.setattr("backend.services.market_data.get_close_df", lambda *a, **kw: df)
    monkeypatch.setattr("backend.services.live_prices._ensure_prev_close", lambda d, t: d)
    monkeypatch.setattr("backend.services.live_prices._get_live_prices",
                        lambda tickers: {t: live[t] for t in tickers if t in live})
    monkeypatch.setattr("backend.db.is_available", lambda: False)
    return df


HOLD2 = {"AAPL": {"q": 10.0, "avg": 150.0, "sector": "Tech"}, "MSFT": {"q": 2.0, "avg": 300.0}}
TRADES2 = TRADES + [{"id": 2, "date": "2026-11-21", "ticker": "MSFT", "type": "BUY", "q": 2, "price": 300.0},
                    {"id": 3, "date": "2026-12-07", "ticker": "AAPL", "type": "BUY", "q": 0.0001, "price": 1.0}]


def test_price_data_matches_the_1day_card(monkeypatch):
    from backend.services.price_series import portfolio_daily_change
    live = {"AAPL": 220.5, "MSFT": 405.0, "SPY": 612.0, "^VIX": 17.0}
    df = _price_env(monkeypatch, live)
    trades = TRADES2[:2]
    pd_ = ir._fetch_intraday_price_data(HOLD2, trades, "US", US_OPEN)
    card = portfolio_daily_change(HOLD2, df, {"AAPL": 220.5, "MSFT": 405.0}, US_OPEN,
                                  trade_log=trades, market="US")
    assert pd_["__pnl"] == {"val": card.chg_val, "pct": card.chg_pct}
    assert pd_["AAPL"]["chg_pct"] == 5.0 and pd_["AAPL"]["prev"] == 210.0 and pd_["AAPL"]["close"] == 220.5
    assert pd_["AAPL"]["day_pnl"] == round(card.by_ticker["AAPL"]["pnl"], 2)
    assert pd_["AAPL"]["as_of"] == "2026-12-07" and pd_["AAPL"]["prev_as_of"] == "2026-12-04"
    assert pd_["__missing"] == {}
    assert pd_["__SPY"]["live"] is True and "as_of" not in pd_["__SPY"]
    # 국채 금리는 일별 계열 — 실시간가를 오늘 값으로 쓰지 않고 기준일을 붙인다.
    assert pd_["__TNX"]["live"] is False and pd_["__TNX"]["as_of"] == "2026-12-04"
    assert pd_["__date"] == "2026년 12월 07일 (월) 10:32 ET" and pd_["__session"] == "2026-12-07"


def test_missing_live_price_is_no_data_not_zero(monkeypatch):
    _price_env(monkeypatch, {"AAPL": 220.5, "SPY": 612.0})
    pd_ = ir._fetch_intraday_price_data(HOLD2, TRADES2[:2], "US", US_OPEN)
    assert "MSFT" not in pd_ and pd_["__missing"] == {"MSFT": "실시간 시세를 받지 못함"}
    assert "__pnl" not in pd_                      # 합계를 싣지 않는다
    # 섹션 1 은 코드가 지표로 쓴다 (2026-12-08)
    s1 = dr.snapshot_section(pd_, "US", intraday=True)
    # 섹션 1 은 핵심 수치만 (2026-12-09) — 모르는 합계는 '확인하지 못함' 한 줄 + 시세 없는 종목 이름
    assert "* **오늘 손익(장중):** 확인하지 못함 (시세 없음: MSFT)" in s1
    assert "MSFT +" not in s1 and "MSFT -" not in s1
    assert "VIX" not in s1                         # 시장 지표 줄은 뺐다


def test_bench_without_live_is_not_compared(monkeypatch):
    _price_env(monkeypatch, {"AAPL": 220.5, "MSFT": 405.0})
    pd_ = ir._fetch_intraday_price_data(HOLD2, TRADES2[:2], "US", US_OPEN)
    s1 = dr.snapshot_section(pd_, "US", intraday=True)
    assert "* **기준 지수 대비:** — (S&P 500(SPY) 실시간 시세 없음)" in s1
    assert "%p (포트폴리오" not in s1              # 전 세션 지수 값과 비교하지 않는다


# ── 뉴스 창 ─────────────────────────────────────────────────────────────────────

def test_news_window_is_previous_close_to_now():
    prev_close = int(datetime(2026, 12, 4, 16, 0, tzinfo=ET).timestamp())
    now = int(US_OPEN.timestamp())
    items = [{"title": "before", "_ts": prev_close - 60},
             {"title": "after close", "_ts": prev_close + 60},
             {"title": "this morning", "_ts": now - 600},
             {"title": "untimed", "_ts": None},
             {"title": "future", "_ts": now + 3600}]
    kept = ir._screen_news_intraday("AAPL", items, prev_close, now, max_items=5)
    assert [k["title"] for k in kept] == ["after close", "this morning"]
    assert all(k["_after_close"] is False for k in kept)


# ── 생성 (모델 모킹) ────────────────────────────────────────────────────────────

def _clear_brief_memory() -> None:
    from backend.services import market_data as md
    with md._cache_lock:
        for k in [k for k in md._cache if str(k).startswith("shared:brief_")]:
            md._cache.pop(k, None)


def test_generate_wraps_header_and_disclaimer(monkeypatch):
    """섹션 1 코드 · 섹션 2 공용 뉴스 요약 · 섹션 3 공용 화제 — 체크포인트 같은 행동 항목은 없다."""
    from backend.services import brief_digest
    _clear_brief_memory()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    pdata = {"AAPL": {"chg_pct": 5.0, "prev_as_of": "2026-12-04", "close": 220.5, "prev": 210.0,
                      "pos_val": 2205.0, "day_pnl": 105.0, "qty": 10.0},
             "__missing": {}, "__date": "2026년 12월 07일 (월) 10:32 ET", "__session": "2026-12-07",
             "__as_of": "2026-12-07T10:32-05:00"}
    monkeypatch.setattr(ir, "_fetch_intraday_price_data", lambda h, t, m, now=None: dict(pdata))
    monkeypatch.setattr(ir, "_collect_intraday_news", lambda p, m, now=None: {"AAPL": [
        {"title": "Apple rallies", "publisher": "CNBC", "time": "12/07 09:45 ET",
         "link": "https://www.cnbc.com/aapl", "_after_close": False}]})
    notes = []
    monkeypatch.setattr(dr, "_collect_us_news",
                        lambda t, s=None, session_note=None: notes.append(session_note) or "")
    hot_calls = []
    monkeypatch.setattr(brief_digest, "hot_topics", lambda market, **kw: hot_calls.append(kw) or {
        "status": "ok", "md": "* **공용 화제:** 발표가 있었다.", "created_at": "2026-12-07T15:00:00+00:00"})
    prompts = []

    def model(api_key, prompt, **kw):
        prompts.append(prompt)
        return "=== 블록: AAPL ===\n애플 관련 보도가 나왔다 [N1]."

    monkeypatch.setattr(dr, "_call_brief_model", model)
    report, out = ir.generate_intraday_report(HOLD, lambda m: None, "US", trade_log=TRADES, now=US_OPEN)
    _clear_brief_memory()
    assert report.startswith("# ⏱ ALPHA TERMINAL INTRADAY BRIEF (2026년 12월 07일 (월) 10:32 ET 기준)")
    # 머리말은 기준 시각 한 줄뿐 — 섹션 구성을 설명하던 안내 문단은 지웠다 (2026-12-09)
    assert "> 장중 값 · 기준 2026년 12월 07일 (월) 10:32 ET (한국 시각 12월 08일 00:32)\n" in report
    assert "공용 정리" not in report and "모든 이용자에게" not in report and "권유하거나" not in report
    assert "## 1. 포트폴리오 장중 현황 (Intraday Snapshot)" in report
    assert "* **오늘 손익(장중):** " in report.split("## 2.", 1)[0]
    s2 = report.split("## 2.", 1)[1].split("## 3.", 1)[0]
    assert "* **뉴스 요약:** 애플 관련 보도가 나왔다 ([CNBC](https://www.cnbc.com/aapl))." in s2
    assert "## 3. 지금 시장에서 화제인 사건" in report and "공용 화제" in report
    assert "체크포인트" not in report and "검토해 볼" not in report
    from backend.services.disclaimer import AI_LABEL_BRIEF
    assert report.rstrip().endswith(AI_LABEL_BRIEF)
    assert len(prompts) == 1
    assert "정규장 진행 중" in prompts[0] and "장 마감 뒤 보도" not in prompts[0]
    # 공용 프롬프트에는 개인 수치가 없다 (수량·평가액·손익). 장중 등락은 방향만 (숫자는 30분 공용 글에서 낡는다)
    assert not [x for x in ("2205", "105.0", "10.0", "+5.00", "220.5") if x in prompts[0]]
    assert "  AAPL — 작성 시각 장중 상승" in prompts[0]
    assert notes and "IN PROGRESS" in notes[0]
    assert hot_calls and "__shared_failed" not in out and "__why_failed" not in out


def test_generate_refuses_when_no_live_prices(monkeypatch):
    from backend.services import brief_digest
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(ir, "_fetch_intraday_price_data", lambda h, t, m, now=None: {
        "__missing": {"AAPL": "실시간 시세를 받지 못함"}, "__date": "2026년 12월 07일 (월) 10:32 ET",
        "__session": "2026-12-07"})
    called = []
    monkeypatch.setattr(dr, "_call_brief_model", lambda *a, **kw: called.append(1) or "x")
    monkeypatch.setattr(brief_digest, "hot_topics", lambda *a, **kw: called.append(2) or {})
    with pytest.raises(RuntimeError) as ei:
        ir.generate_intraday_report(HOLD, None, "US", trade_log=TRADES, now=US_OPEN)
    assert rep.user_sentence(ei.value, rep._BRIEF_USER_REASONS) is not None   # 사용자 문장으로 통과
    assert called == []


def test_model_call_uses_intraday_prompt_and_mover_query(monkeypatch):
    """공용 장중 요약의 모델 호출 — 가짜 Anthropic 으로 질의·프롬프트만 본다. 실제 호출 없음, 도구 없음."""
    import anthropic
    calls = []

    class _Msgs:
        def create(self, **kw):
            calls.append(kw)
            return SimpleNamespace(content=[SimpleNamespace(text="=== 블록: AAPL ===\n애플 보도가 나왔다.")],
                                   stop_reason="end_turn")

    class _Client:
        def __init__(self, api_key=None):
            self.messages = _Msgs()
    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    queries = []
    monkeypatch.setattr(dr, "_perplexity_search", lambda q, market="US": queries.append(q) or "웹 수집 요약")
    monkeypatch.setattr(ir, "_collect_intraday_news", lambda p, m, now=None: {"AAPL": []})
    rows = {"AAPL": {"close": 220.5, "prev": 210.0, "chg_pct": 5.0, "prev_as_of": "2026-12-04"}}
    out = ir._make_intra_blocks("US", "2026-12-07T10:30", rows, "k", lambda m: None, US_OPEN)
    assert out["AAPL"]["summary"] == "애플 보도가 나왔다." and len(calls) == 1
    assert "IN PROGRESS" in queries[0] and "2026년 12월 07일 (월) 10:32 ET" in queries[0]
    prompt = calls[0]["messages"][0]["content"]
    assert "정규장 진행 중" in prompt and "웹 수집 요약" in prompt and "+5.00" not in prompt
    # 등락 배경은 보도에 기대어 설명하고 (2026-12-09), 평가·권유·전망은 쓰지 않는다
    assert "등락의 배경을 그 보도에 기대어" in calls[0]["system"]
    assert "평가·권유·전망은 쓰지 않습니다" in calls[0]["system"]
    assert "tools" not in calls[0]


# ── 저장소 (실DB) ─────────────────────────────────────────────────────────────

_PREFIX = "__TEST_INTRADAY_"
UID = f"{_PREFIX}u"


@pytest.fixture
def intraday_user(live_db):
    from backend.db import get_conn
    from backend.db import users_repo as ur

    def purge():
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM reports WHERE LEFT(user_id, %s) = %s", (len(_PREFIX), _PREFIX))
            cur.execute("DELETE FROM users WHERE LEFT(id, %s) = %s", (len(_PREFIX), _PREFIX))

    purge()
    assert ur.upsert_user(UID, email=f"{UID}@example.com") is True
    yield UID
    purge()


def test_find_intraday_brief_window_market_and_completeness(intraday_user):
    from backend.db import get_conn
    from backend.db import reports_repo as rr
    meta = {"user_id": intraday_user, "session": "s", "session_date": "2026-12-07", "holdings_sig": "abc",
            "complete": True, "kind": "intraday"}
    f1, f2 = f"intraday_brief_US_{_PREFIX}1.md", f"intraday_brief_US_{_PREFIX}2.md"
    assert rr.save_report(f1, "완전", report_type="intraday_brief", metadata=meta,
                          user_id=intraday_user, market="US") is not None
    assert rr.save_report(f2, "불완전", report_type="intraday_brief",
                          metadata={**meta, "holdings_sig": "def", "complete": False},
                          user_id=intraday_user, market="US") is not None
    hit = rr.find_intraday_brief(intraday_user, "US", "2026-12-07", "abc", 30)
    assert hit and hit["content"] == "완전" and hit["filename"] == f1
    assert rr.find_intraday_brief(intraday_user, "KR", "2026-12-07", "abc", 30) is None      # 시장 격리
    assert rr.find_intraday_brief(intraday_user, "US", "2026-12-08", "abc", 30) is None      # 다른 날
    assert rr.find_intraday_brief(intraday_user, "US", "2026-12-07", "def", 30) is None      # 불완전
    assert rr.find_intraday_brief(f"{_PREFIX}other", "US", "2026-12-07", "abc", 30) is None  # 남의 것
    # 전날 브리핑 조회와 섞이지 않는다.
    assert rr.find_daily_brief(intraday_user, "US", "2026-12-07", "abc") is None
    # 30분이 지나면 새로 만든다.
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE reports SET created_at = NOW() - INTERVAL '31 minutes' "
                    "WHERE user_id=%s AND filename=%s", (intraday_user, f1))
    assert rr.find_intraday_brief(intraday_user, "US", "2026-12-07", "abc", 30) is None
    assert rr.find_intraday_brief(intraday_user, "US", "2026-12-07", "abc", 45) is not None


def test_list_reports_mixes_brief_kinds_newest_first(intraday_user):
    from backend.db import get_conn
    from backend.db import reports_repo as rr
    base = {"user_id": intraday_user}
    names = {"d": f"daily_brief_US_{_PREFIX}d.md", "i": f"intraday_brief_US_{_PREFIX}i.md",
             "l": f"lens_{_PREFIX}l.md", "k": f"intraday_brief_KR_{_PREFIX}k.md"}
    rr.save_report(names["d"], "# 전날", report_type="daily_brief", metadata=base, user_id=intraday_user, market="US")
    rr.save_report(names["i"], "# 장중 (2026년 12월 07일 (월) 10:32 ET 기준)", report_type="intraday_brief",
                   metadata=base, user_id=intraday_user, market="US")
    rr.save_report(names["l"], "lens", report_type="equity_research", metadata=base, user_id=intraday_user, market="US")
    rr.save_report(names["k"], "# 장중", report_type="intraday_brief", metadata=base, user_id=intraday_user, market="KR")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE reports SET created_at = NOW() - INTERVAL '2 hours' WHERE user_id=%s AND filename=%s",
                    (intraday_user, names["d"]))
    rows = rr.list_reports(intraday_user, report_type=("daily_brief", "intraday_brief"), market="US")
    assert [r["name"] for r in rows] == [names["i"], names["d"]]          # 최신순 · 다른 종류·시장 없음
    assert rows[0]["head"].startswith("# 장중") and rows[0]["type"] == "intraday_brief"
    assert [r["name"] for r in rr.list_reports(intraday_user, report_type="daily_brief", market="US")] == [names["d"]]
    assert rr.list_reports(intraday_user, report_type=(), market="US") == []


def test_start_on_real_db_joins_and_reuses(intraday_user, monkeypatch):
    """실DB 경로 — 트랜잭션 락 안에서 잡을 쓰고 두 번째 시작은 합류, 저장된 완전한 장중 브리핑은 재사용."""
    from backend.db import get_conn
    from backend.db import reports_repo as rr
    store = JobStore(kind="reports")
    monkeypatch.setattr(rep, "_store", store)
    monkeypatch.setattr(rep, "get_holdings", lambda uid, market="US": HOLD)
    monkeypatch.setattr(rep, "get_trade_log", lambda uid, market="US": TRADES)
    monkeypatch.setattr(rep.threading, "Thread", _NoThread)
    monkeypatch.setattr(ir, "benchmark_session_day", lambda market: date(2026, 12, 7))
    _at(monkeypatch, US_OPEN)
    _NoThread.started = []
    try:
        first = rep.intraday_brief_start({"uid": intraday_user}, market="US")
        second = rep.intraday_brief_start({"uid": intraday_user}, market="US")
        assert second["job_id"] == first["job_id"] and second["joined"] is True
        assert store.update_if(first["job_id"], "pending", {"status": "error", "message": "x"})
        sig = ir.intraday_fingerprint(TRADES, "US", date(2026, 12, 7))
        assert rr.save_report(f"intraday_brief_US_{_PREFIX}r.md", "# 장중 본문", report_type="intraday_brief",
                              metadata={"user_id": intraday_user, "session": "2026년 12월 07일 (월) 10:20 ET",
                                        "session_date": "2026-12-07", "holdings_sig": sig, "complete": True},
                              user_id=intraday_user, market="US") is not None
        third = rep.intraday_brief_start({"uid": intraday_user}, market="US")
        assert third["reused"] is True and len(_NoThread.started) == 1
        assert store.get(third["job_id"], owner=intraday_user)["result"]["report"] == "# 장중 본문"
    finally:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM jobs WHERE LEFT(user_id, %s) = %s", (len(_PREFIX), _PREFIX))
