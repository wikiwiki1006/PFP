"""
DB 장애에서 돌아오기 (ISSUES Q-40 · Q-41).

2026-11-22 23:20–23:49 이 PC 에서 Neon 이 안 닿았다. DB 가 돌아온 뒤에도
로컬 백엔드는 재시작할 때까지 "DB 미연결" 이었고(풀이 None 으로 굳음),
장애 중 로그인한 사용자는 403 "가입되지 않은 계정" 을 받아 화면에서
로그아웃됐다.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend import db


@pytest.fixture
def no_pool(monkeypatch):
    monkeypatch.setattr(db, "_pool", None)
    monkeypatch.setattr(db, "_last_reconnect_try", 0.0)
    calls = {"init": 0, "hook": 0, "ok": False}

    def fake_init(*a, **kw):
        calls["init"] += 1
        if calls["ok"]:
            db._pool = object()
            return True
        return False

    monkeypatch.setattr(db, "init_pool", fake_init)
    return calls


def test_a_lost_pool_comes_back_once_the_db_is_reachable(no_pool, monkeypatch):
    def hook():
        no_pool["hook"] += 1
    db.enable_auto_reconnect(on_reconnect=hook)      # conftest 가 테스트마다 되돌린다

    assert db.is_available() is False                 # 아직 DB 가 안 닿는다
    assert no_pool["init"] == 1

    no_pool["ok"] = True
    monkeypatch.setattr(db, "_last_reconnect_try", 0.0)   # 간격이 지났다
    assert db.is_available() is True, "the pool stayed None after the DB came back"
    assert no_pool["hook"] == 1, "late connection skipped the schema step"


def test_reconnect_attempts_are_spaced_out(no_pool):
    db.enable_auto_reconnect()
    for _ in range(20):
        db.is_available()
    assert no_pool["init"] == 1, "every request hammered a dead DB"


def test_without_app_startup_nothing_reconnects(no_pool):
    """pytest 대부분은 DB 없이 돈다 — 몰래 붙으면 안 된다."""
    assert db.is_available() is False
    assert no_pool["init"] == 0


def test_get_conn_without_a_pool_is_a_503_kind_of_error(no_pool):
    with pytest.raises(db.DBBusy):
        with db.get_conn():
            pass


def _db_down(uid):
    raise db.DBUnavailable("down")


def test_unknown_registration_is_503_not_403(monkeypatch):
    import backend.services.auth as A
    import backend.db.users_repo as ur

    monkeypatch.setattr(ur, "user_exists", _db_down)
    A._registered.clear()
    # DBBusy 계열은 main 의 핸들러가 503 으로 바꾼다. HTTPException(403) 이면 실패다.
    with pytest.raises(db.DBBusy):
        A.current_user({"uid": "u1"})


def test_a_recent_confirmation_survives_a_short_outage_but_not_forever(monkeypatch):
    import time
    import backend.services.auth as A
    import backend.db.users_repo as ur

    monkeypatch.setattr(ur, "user_exists", _db_down)
    monkeypatch.setattr(A, "_REGISTRATION_TTL_SECONDS", 0.0)
    A._registered.clear()
    A._registered["u1"] = time.time()               # 방금 확인됨 → 순단은 넘긴다
    assert A.current_user({"uid": "u1"}) == {"uid": "u1"}
    A._registered["u1"] = time.time() - A._REGISTRATION_GRACE_SECONDS - 1   # 오래전
    with pytest.raises(db.DBBusy):
        A.current_user({"uid": "u1"})


def test_optional_user_degrades_to_anonymous_when_the_db_is_down(monkeypatch):
    import backend.services.auth as A
    import backend.db.users_repo as ur

    monkeypatch.setattr(ur, "user_exists", _db_down)
    monkeypatch.setattr(A, "verified_user", lambda authorization: {"uid": "u1"})
    A._registered.clear()
    assert A.optional_user("Bearer x") is None


def test_a_missing_user_row_is_still_403(monkeypatch):
    import backend.services.auth as A
    import backend.db.users_repo as ur

    monkeypatch.setattr(ur, "user_exists", lambda uid: False)
    A._registered.clear()
    with pytest.raises(HTTPException) as e:
        A.current_user({"uid": "u1"})
    assert e.value.status_code == 403


def test_a_reconnect_in_progress_does_not_make_other_requests_wait(no_pool):
    """연결 시도 중인 스레드가 있으면 다른 요청은 줄을 서지 않고 바로 '없음' 을 받는다."""
    db.enable_auto_reconnect()
    assert db._reinit_lock.acquire(blocking=False)      # 누군가 연결을 시도 중
    try:
        assert db.is_available() is False
        assert no_pool["init"] == 0
    finally:
        db._reinit_lock.release()


def test_close_pool_turns_reconnect_off(no_pool, monkeypatch):
    """종료 뒤 남은 잡 스레드가 새 풀을 열고 스키마를 돌리면 안 된다."""
    db.enable_auto_reconnect()
    db.close_pool()
    no_pool["ok"] = True
    assert db.is_available() is False
    assert no_pool["init"] == 0
