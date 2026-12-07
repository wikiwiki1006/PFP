"""전날 브리핑을 같은 조건으로 두 번 만들지 않는다 (운영자 요청 2026-12-07).

예전에는 `/daily-brief/start` 를 누를 때마다 모델을 다시 불러, 같은 날 같은 브리핑이 이력에 두 개씩
쌓였다. 이제는
  · 같은 사용자·시장의 브리핑이 만들어지는 중이면 그 잡에 붙는다 (새 잡 없음)
  · 같은 기준 세션 · 같은 보유 지문의 완전한 브리핑이 있으면 그 본문을 '완료' 잡으로 돌려준다
  · 세션이 넘어갔거나 세션까지의 거래가 바뀌었거나, 등락을 못 구한 종목이 있던 브리핑이면 새로 만든다
"""
from __future__ import annotations

from datetime import date

import pytest

import backend.routers.reports as rep
from backend.services import daily_report as dr
from backend.services.job_store import JobStore

SESSION = date(2026, 12, 4)
HOLD = {"AAPL": {"q": 10.0, "avg": 150.0}}
TRADES = [{"id": 1, "date": "2026-11-20", "ticker": "AAPL", "type": "BUY", "q": 10, "price": 150.0}]


# ── 지문 ──────────────────────────────────────────────────────────────────────

def test_fingerprint_ignores_trades_after_the_session():
    base = dr.brief_fingerprint(TRADES, "US", SESSION)
    later = TRADES + [{"id": 2, "date": "2026-12-07", "ticker": "MSFT", "type": "BUY", "q": 1, "price": 400.0}]
    assert dr.brief_fingerprint(later, "US", SESSION) == base


def test_fingerprint_changes_with_trades_up_to_the_session():
    base = dr.brief_fingerprint(TRADES, "US", SESSION)
    on_day = TRADES + [{"id": 2, "date": "2026-12-04", "ticker": "MSFT", "type": "BUY", "q": 1, "price": 400.0}]
    assert dr.brief_fingerprint(on_day, "US", SESSION) != base
    more = [{**TRADES[0], "q": 11}]
    assert dr.brief_fingerprint(more, "US", SESSION) != base
    # 다음 세션이면 같은 거래라도 다른 브리핑이다.
    assert dr.brief_fingerprint(TRADES, "US", date(2026, 12, 5)) != base


def test_fingerprint_does_not_depend_on_row_order():
    two = TRADES + [{"id": 2, "date": "2026-11-21", "ticker": "MSFT", "type": "BUY", "q": 1, "price": 400.0}]
    assert dr.brief_fingerprint(two, "US", SESSION) == dr.brief_fingerprint(list(reversed(two)), "US", SESSION)


# ── 시작 엔드포인트 ─────────────────────────────────────────────────────────────

class _NoThread:
    """잡 스레드를 띄우지 않는다 — 시작 경로의 결정만 본다."""
    started: list = []

    def __init__(self, target=None, **kw):
        self.target = target

    def start(self):
        _NoThread.started.append(self.target)


@pytest.fixture
def env(monkeypatch):
    import backend.db as db
    monkeypatch.setattr(db, "is_available", lambda: False)        # 메모리 잡 · 락 없이
    store = JobStore(kind="reports")
    monkeypatch.setattr(rep, "_store", store)
    monkeypatch.setattr(rep, "get_holdings", lambda uid, market="US": HOLD)
    monkeypatch.setattr(rep, "get_trade_log", lambda uid, market="US": TRADES)
    monkeypatch.setattr(rep, "brief_session_date", lambda market, now=None: SESSION)
    monkeypatch.setattr(rep.threading, "Thread", _NoThread)
    _NoThread.started = []
    found: dict = {"row": None, "calls": []}

    def fake_find(uid, market, session_date, holdings_sig):
        found["calls"].append((uid, market, session_date, holdings_sig))
        return found["row"]
    monkeypatch.setattr(rep, "find_daily_brief", fake_find)
    return store, found


def test_existing_brief_is_returned_without_a_new_generation(env):
    store, found = env
    found["row"] = {"filename": "daily_brief_US_20261205_0900.md", "content": "# 전날 브리핑\n본문",
                    "metadata": {"session": "2026년 12월 04일 (금)"}, "created_at": "2026-12-05T00:00:00+00:00"}
    out = rep.daily_brief_start({"uid": "u1"}, market="US")
    assert out["reused"] is True and out["job_id"]
    assert _NoThread.started == [], "모델을 다시 부르는 잡 스레드가 떴다"
    job = store.get(out["job_id"], owner="u1")
    assert job["status"] == "done"
    r = job["result"]
    assert r["reused"] is True and r["report"] == "# 전날 브리핑\n본문"
    assert r["file_path"] == "daily_brief_US_20261205_0900.md"
    # 열쇠는 기준 세션과 지문이다.
    assert found["calls"] == [("u1", "US", "2026-12-04", dr.brief_fingerprint(TRADES, "US", SESSION))]


def test_no_existing_brief_starts_a_generation(env):
    store, found = env
    out = rep.daily_brief_start({"uid": "u1"}, market="US")
    assert not out.get("reused") and len(_NoThread.started) == 1
    assert store.get(out["job_id"], owner="u1")["status"] == "pending"


def test_second_click_while_running_joins_the_same_job(env):
    store, found = env
    first = rep.daily_brief_start({"uid": "u1"}, market="US")
    second = rep.daily_brief_start({"uid": "u1"}, market="US")
    assert second["job_id"] == first["job_id"] and second["joined"] is True
    assert len(_NoThread.started) == 1
    # 다른 시장·다른 사용자는 붙지 않는다.
    kr = rep.daily_brief_start({"uid": "u1"}, market="KR")
    other = rep.daily_brief_start({"uid": "u2"}, market="US")
    assert len({first["job_id"], kr["job_id"], other["job_id"]}) == 3
    assert len(_NoThread.started) == 3


def test_progress_updates_keep_the_join_tag(env):
    store, _ = env
    first = rep.daily_brief_start({"uid": "u1"}, market="US")
    # 잡 스레드의 진행 갱신을 흉내 — 갱신은 데이터를 통째로 바꾼다.
    assert store.update_if(first["job_id"], "pending",
                           {"status": "pending", "pct": 40, "stage": "뉴스", "brief_market": "US"})
    assert store.find_pending("u1", {"brief_market": "US"}, 600) == first["job_id"]


def test_cancelled_or_stale_pending_job_is_not_joined(env):
    store, _ = env
    first = rep.daily_brief_start({"uid": "u1"}, market="US")
    store.cancel(first["job_id"], owner="u1")
    again = rep.daily_brief_start({"uid": "u1"}, market="US")
    assert again["job_id"] != first["job_id"]
    import time
    store._jobs[again["job_id"]]["_ts"] = time.time() - 3600
    assert store.find_pending("u1", {"brief_market": "US"}, 600) is None


def test_calendar_failure_skips_reuse_but_still_generates(env, monkeypatch):
    store, found = env

    def boom(market, now=None):
        raise RuntimeError("캘린더 실패")
    monkeypatch.setattr(rep, "brief_session_date", boom)
    out = rep.daily_brief_start({"uid": "u1"}, market="US")
    assert found["calls"] == [] and len(_NoThread.started) == 1 and out["job_id"]


# ── 생성 잡이 남기는 재사용 열쇠 ────────────────────────────────────────────────

@pytest.mark.parametrize("missing,complete", [({}, True), ({"AAPL": "시세 없음"}, False)])
def test_generation_records_reuse_key(env, monkeypatch, missing, complete):
    store, _ = env
    from types import SimpleNamespace
    import backend.services.splits as splits
    monkeypatch.setattr(splits, "view", lambda h, m, trade_log=None: SimpleNamespace(holdings=h, trades=trade_log))
    monkeypatch.setattr(rep, "generate_daily_report", lambda *a, **kw: (
        "# 브리핑", {"__date": "2026년 12월 04일 (금)", "__session": "2026-12-04", "__missing": missing}))
    saved: dict = {}

    def fake_save(filename, content, report_type=None, metadata=None, user_id=None, market=None):
        saved.update(metadata or {})
        return 1
    monkeypatch.setattr(rep, "save_report", fake_save)
    out = rep.daily_brief_start({"uid": "u1"}, market="US")
    _NoThread.started[0]()                        # 잡 스레드 본문을 지금 돌린다
    assert saved["session_date"] == "2026-12-04"
    assert saved["holdings_sig"] == dr.brief_fingerprint(TRADES, "US", SESSION)
    assert saved["complete"] is complete
    assert store.get(out["job_id"], owner="u1")["status"] == "done"


# ── 저장소 (실DB) ─────────────────────────────────────────────────────────────

_PREFIX = "__TEST_BRIEFREUSE_"
UID = f"{_PREFIX}u"


@pytest.fixture
def reuse_user(live_db):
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


def test_find_daily_brief_matches_session_sig_market_and_completeness(reuse_user):
    from backend.db import reports_repo as rr
    meta = {"user_id": reuse_user, "session": "s", "session_date": "2026-12-04", "holdings_sig": "abc",
            "complete": True}
    assert rr.save_report(f"daily_brief_US_{_PREFIX}1.md", "완전", report_type="daily_brief",
                          metadata=meta, user_id=reuse_user, market="US") is not None
    assert rr.save_report(f"daily_brief_US_{_PREFIX}2.md", "불완전", report_type="daily_brief",
                          metadata={**meta, "holdings_sig": "def", "complete": False},
                          user_id=reuse_user, market="US") is not None

    hit = rr.find_daily_brief(reuse_user, "US", "2026-12-04", "abc")
    assert hit and hit["content"] == "완전" and hit["filename"] == f"daily_brief_US_{_PREFIX}1.md"
    assert rr.find_daily_brief(reuse_user, "KR", "2026-12-04", "abc") is None      # 시장 격리
    assert rr.find_daily_brief(reuse_user, "US", "2026-12-05", "abc") is None      # 다른 세션
    assert rr.find_daily_brief(reuse_user, "US", "2026-12-04", "def") is None      # 불완전은 재사용 안 함
    assert rr.find_daily_brief(f"{_PREFIX}other", "US", "2026-12-04", "abc") is None  # 남의 것


def test_start_on_real_db_joins_the_running_job(reuse_user, monkeypatch):
    """실DB 경로 — 트랜잭션 락 안에서 잡을 쓰고, 두 번째 시작은 첫 잡에 붙는다 (find_pending 의 SQL)."""
    from backend.db import get_conn
    store = JobStore(kind="reports")
    monkeypatch.setattr(rep, "_store", store)
    monkeypatch.setattr(rep, "get_holdings", lambda uid, market="US": HOLD)
    monkeypatch.setattr(rep, "get_trade_log", lambda uid, market="US": TRADES)
    monkeypatch.setattr(rep, "brief_session_date", lambda market, now=None: SESSION)
    monkeypatch.setattr(rep.threading, "Thread", _NoThread)
    _NoThread.started = []
    try:
        first = rep.daily_brief_start({"uid": reuse_user}, market="US")
        second = rep.daily_brief_start({"uid": reuse_user}, market="US")
        assert second["job_id"] == first["job_id"] and second["joined"] is True
        assert len(_NoThread.started) == 1
        assert store.update_if(first["job_id"], "pending",
                               {"status": "pending", "pct": 50, "stage": "x", "brief_market": "US"})
        assert store.find_pending(reuse_user, {"brief_market": "US"}, 600) == first["job_id"]
        assert store.find_pending(reuse_user, {"brief_market": "KR"}, 600) is None
        assert store.update_if(first["job_id"], "pending", {"status": "done", "result": {"report": "r"}})
        assert store.find_pending(reuse_user, {"brief_market": "US"}, 600) is None
    finally:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM jobs WHERE LEFT(user_id, %s) = %s", (len(_PREFIX), _PREFIX))
