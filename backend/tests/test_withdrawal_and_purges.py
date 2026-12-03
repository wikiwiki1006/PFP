"""탈퇴 실패를 숨기지 않는다 · 탈퇴 뒤 남는 것 · 보관 기간을 지키는 주기 정리 (2026-12-02 검토 후속).

- 탈퇴(delete_me)는 인증 계정을 먼저 지운다. 그 뒤 DB 삭제가 실패하면 예전에는 200 이었다 —
  이제 짧게 다시 시도하고, 그래도 실패면 503 + account_deleted 로 알린다. 인증 계정을 지우기
  전에 DB 를 먼저 읽어 보고, 못 읽으면 아무것도 지우지 않는다.
- 남은 행(인증 계정 없음)은 수집기 경로의 purge_orphan_user_rows 가 지운다 — 운영에서만, 상한 안에서만.
- 탈퇴는 할당량 창(24시간) 안의 AI 이용 기록을 남긴다 — 고정 uid(카카오·네이버)가 탈퇴→재가입으로
  하루 1회 한도를 우회하지 못하게. 창이 지난 탈퇴자 행은 purge_orphan_usage 가 지운다.
- 탈퇴는 그 사용자의 jobs 행을 같은 트랜잭션에서 지운다.
- 옛 가입 화면(동의 필드 없음)에는 '새로 고침' 을 안내한다.
- 이메일 중복 확인은 POST 본문으로 받는다 (쿼리는 요청 로그에 남는다).
- 보관 기간이 있는 표(jobs · anon_rate_limit · 탈퇴자의 deep_analysis_usage)는 수집기 주기로 정리된다.
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

import backend.routers.auth as auth_mod
from backend.db import users_repo

ROOT = Path(__file__).resolve().parents[2]


# ── delete_me ─────────────────────────────────────────────────────────────────

class _UserNotFound(Exception):
    pass


@pytest.fixture
def withdraw_env(monkeypatch):
    """인증 저장소와 DB 삭제를 흉내낸다. results 에 delete_user 가 차례로 돌려줄 값을 넣는다."""
    state = {"fb_deleted": [], "db_calls": 0, "results": [], "forgot": [], "exists_error": None}

    fb = types.ModuleType("firebase_admin.auth")
    fb.UserNotFoundError = _UserNotFound
    fb.delete_user = lambda uid: state["fb_deleted"].append(uid)
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", fb)
    monkeypatch.setattr(auth_mod, "init_firebase", lambda: True)
    monkeypatch.setattr(auth_mod, "forget_registration", lambda uid: state["forgot"].append(uid))
    monkeypatch.setattr(auth_mod, "_WITHDRAW_DB_RETRY_DELAYS", (0, 0))

    def user_exists(uid):
        if state["exists_error"]:
            raise state["exists_error"]
        return True
    monkeypatch.setattr(users_repo, "user_exists", user_exists)

    def delete_user(uid):
        state["db_calls"] += 1
        return state["results"].pop(0) if len(state["results"]) > 1 else state["results"][0]
    monkeypatch.setattr(users_repo, "delete_user", delete_user)
    return state


def test_db_failure_after_auth_deletion_is_reported_not_hidden(withdraw_env):
    withdraw_env["results"] = [{"deleted": False, "error": "boom"}]

    out = auth_mod.delete_me({"uid": "kakao:9"})

    assert getattr(out, "status_code", 200) == 503, "DB 를 못 지웠는데 성공으로 응답했다"
    body = json.loads(out.body)
    assert body["account_deleted"] is True
    assert body["detail"] == auth_mod._WITHDRAW_DATA_PENDING
    assert "boom" not in out.body.decode(), "내부 예외 문자열이 응답에 실렸다"
    assert withdraw_env["db_calls"] == 1 + len(auth_mod._WITHDRAW_DB_RETRY_DELAYS), "다시 시도하지 않았다"
    assert withdraw_env["fb_deleted"] == ["kakao:9"]
    assert withdraw_env["forgot"] == ["kakao:9"]


def test_a_retry_that_succeeds_is_a_success(withdraw_env):
    withdraw_env["results"] = [{"deleted": False, "error": "blip"}, {"deleted": True}]

    out = auth_mod.delete_me({"uid": "u-retry"})

    assert isinstance(out, dict) and out["deleted"] is True and out["firebase_deleted"] is True
    assert withdraw_env["db_calls"] == 2


def test_row_already_gone_is_not_a_failure(withdraw_env):
    """error 없는 deleted=False 는 '원래 없던 행' — 정리 작업이 먼저 지운 경우 등."""
    withdraw_env["results"] = [{"deleted": False}]

    out = auth_mod.delete_me({"uid": "u-gone"})

    assert isinstance(out, dict) and out["firebase_deleted"] is True
    assert withdraw_env["db_calls"] == 1


def test_unreadable_db_stops_before_the_auth_account_is_deleted(withdraw_env):
    from backend.db import DBUnavailable
    withdraw_env["exists_error"] = DBUnavailable("down")
    withdraw_env["results"] = [{"deleted": True}]

    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.delete_me({"uid": "u-down"})

    assert e.value.status_code == 503
    assert e.value.detail == auth_mod._WITHDRAW_FAILED
    assert withdraw_env["fb_deleted"] == [], "DB 를 못 읽는데 인증 계정부터 지웠다"
    assert withdraw_env["db_calls"] == 0


def test_delete_user_distinguishes_failure_from_absence(monkeypatch):
    """호출자가 error 키로 '못 지움' 과 '원래 없음' 을 가른다 — DB 미연결은 실패다."""
    monkeypatch.setattr(users_repo, "is_available", lambda: False)
    out = users_repo.delete_user("anyone")
    assert out["deleted"] is False and "error" in out


# ── 고아 users 행 정리 ────────────────────────────────────────────────────────

class _Ident:
    def __init__(self, uid): self.uid = uid


@pytest.fixture
def sweep_env(monkeypatch):
    state = {"rows": [], "fb": set(), "deleted": [], "get_users_error": None}
    monkeypatch.setattr(auth_mod, "_IS_MANAGED_RUNTIME", True)
    monkeypatch.setattr(auth_mod, "init_firebase", lambda: True)
    monkeypatch.setattr(auth_mod, "forget_registration", lambda uid: None)
    monkeypatch.setattr(users_repo, "list_account_refs", lambda: list(state["rows"]))

    def delete_user(uid):
        state["deleted"].append(uid)
        return {"deleted": True}
    monkeypatch.setattr(users_repo, "delete_user", delete_user)

    fb = types.ModuleType("firebase_admin.auth")
    fb.UidIdentifier = _Ident

    def get_users(idents):
        if state["get_users_error"]:
            raise state["get_users_error"]
        return types.SimpleNamespace(not_found=[i for i in idents if i.uid not in state["fb"]])
    fb.get_users = get_users
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", fb)
    return state


def test_sweep_deletes_rows_whose_auth_account_is_gone(sweep_env):
    sweep_env["rows"] = [("kakao:1", None), ("u-live", "a@example.com"), ("u-left", "b@example.com")]
    sweep_env["fb"] = {"u-live"}

    n = auth_mod.purge_orphan_user_rows(force=True)

    assert n == 2
    assert sorted(sweep_env["deleted"]) == ["kakao:1", "u-left"]


def test_sweep_never_touches_reserved_accounts(sweep_env):
    sweep_env["rows"] = [("admin-uid", auth_mod.ADMIN_EMAIL), ("dev-uid", auth_mod.LOCAL_TEST_EMAIL)]

    assert auth_mod.purge_orphan_user_rows(force=True) == 0
    assert sweep_env["deleted"] == []


def test_sweep_is_closed_when_the_lookup_fails(sweep_env):
    sweep_env["rows"] = [("u1", "a@example.com")]
    sweep_env["get_users_error"] = RuntimeError("auth down")

    assert auth_mod.purge_orphan_user_rows(force=True) is None
    assert sweep_env["deleted"] == [], "조회 실패를 '없음' 으로 읽고 지웠다"


def test_sweep_refuses_a_suspiciously_large_batch(sweep_env, caplog):
    sweep_env["rows"] = [(f"u{i}", None) for i in range(auth_mod._ORPHAN_SWEEP_MAX_DELETE + 1)]

    assert auth_mod.purge_orphan_user_rows(force=True) is None
    assert sweep_env["deleted"] == []
    assert any("정리 중단" in r.getMessage() for r in caplog.records)


def test_sweep_does_nothing_locally(sweep_env, monkeypatch):
    monkeypatch.setattr(auth_mod, "_IS_MANAGED_RUNTIME", False)
    sweep_env["rows"] = [("u1", None)]

    assert auth_mod.purge_orphan_user_rows(force=True) is None
    assert sweep_env["deleted"] == []


def test_collector_runs_the_orphan_sweep():
    src = (ROOT / "backend/routers/internal.py").read_text(encoding="utf-8")
    body = src.split("def collect_prices", 1)[1].split("\ndef ", 1)[0]
    assert "purge_orphan_user_rows()" in body


# ── 옛 가입 화면 ──────────────────────────────────────────────────────────────

@pytest.fixture
def no_side_effects(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("동의 없이 계정 정리/생성 단계까지 갔다")
    monkeypatch.setattr(auth_mod, "_reconcile_account", _boom)
    monkeypatch.setattr(auth_mod, "init_firebase", _boom)


def test_old_email_signup_screen_is_told_to_refresh(no_side_effects):
    body = auth_mod.SignupRequest(email="someone@example.com", password="Abcd1234!")
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.signup(body)
    assert e.value.status_code == 400
    assert e.value.detail == auth_mod._OLD_SCREEN


def test_new_screen_without_a_tick_still_gets_the_checkbox_message(no_side_effects):
    body = auth_mod.SignupRequest(email="someone@example.com", password="Abcd1234!",
                                  age14=False, terms_version=None)
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.signup(body)
    assert "만 14세" in e.value.detail


def test_old_social_screen_is_told_to_refresh(monkeypatch):
    monkeypatch.setattr(auth_mod, "is_registered", lambda uid: False)
    user = {"uid": "g-5", "email": None, "name": "x", "provider": "google.com"}   # 카카오 가입은 없앴다(2026-12-04)
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register(dict(user), None)
    assert e.value.detail == auth_mod._OLD_SCREEN

    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register(dict(user), auth_mod.ConsentIn(age14=False, terms_version=None))
    assert "만 14세" in e.value.detail


# ── 이메일 중복 확인: POST 본문 ───────────────────────────────────────────────

def test_email_check_takes_the_address_in_the_body(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    seen = []
    monkeypatch.setattr(users_repo, "find_by_email", lambda e: seen.append(e) or None)
    app = FastAPI()
    app.include_router(auth_mod.router)
    c = TestClient(app)

    r = c.post("/api/auth/email-available", json={"email": "New.Person@Example.com"})
    assert r.status_code == 200 and r.json()["available"] is True
    assert seen == ["new.person@example.com"]

    r = c.get("/api/auth/email-available", params={"email": "x@example.com"})
    assert r.status_code == 405, "쿼리로 이메일을 받는 GET 이 아직 살아 있다"


# ── 주기 정리: 수집기에 걸려 있다 ─────────────────────────────────────────────

def test_collector_runs_the_retention_purges():
    src = (ROOT / "backend/db/scheduler.py").read_text(encoding="utf-8")
    body = src.split("def _update_daily_prices", 1)[1].split("\ndef ", 1)[0]
    for name in ("purge_stale_jobs", "purge_anon_rate_limit", "purge_orphan_usage"):
        assert f'_run_safe("{name}"' in body, f"수집기가 {name} 를 부르지 않는다"


def test_purges_report_failure_instead_of_zero(monkeypatch):
    """정리 실패는 0(= 지울 것 없음)이 아니라 None 이다 (§2.3)."""
    from backend.db import rate_limit_repo, usage_repo
    from backend.services import job_store

    monkeypatch.setattr(job_store, "_db", lambda: None)
    assert job_store.purge_stale_jobs() is None
    monkeypatch.setattr(rate_limit_repo, "is_available", lambda: False)
    assert rate_limit_repo.purge_expired() is None
    monkeypatch.setattr(usage_repo, "is_available", lambda: False)
    assert usage_repo.purge_orphan_usage() is None

    class _Boom:
        def __enter__(self): raise RuntimeError("db gone")
        def __exit__(self, *a): return False
    monkeypatch.setattr(rate_limit_repo, "is_available", lambda: True)
    monkeypatch.setattr(rate_limit_repo, "get_conn", lambda: _Boom())
    assert rate_limit_repo.purge_expired() is None


# ── 실DB ──────────────────────────────────────────────────────────────────────

_PREFIX = "__TEST_WDPURGE_"


@pytest.fixture
def db(live_db):
    from backend.db import get_conn

    def purge():
        with get_conn() as conn, conn.cursor() as cur:
            for t, col in (("deep_analysis_usage", "user_id"), ("jobs", "id"),
                           ("anon_rate_limit", "ip"), ("users", "id")):
                cur.execute(f"DELETE FROM {t} WHERE LEFT({col}, %s) = %s", (len(_PREFIX), _PREFIX))

    def q(sql, args=()):
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall() if cur.description else None

    purge()
    yield q
    purge()


def _usage(q, uid, hours_ago):
    q("INSERT INTO deep_analysis_usage (user_id, kind, used_at) "
      "VALUES (%s, 'equity_research', NOW() - (%s * INTERVAL '1 hour'))", (uid, hours_ago))


def test_withdrawal_keeps_usage_inside_the_quota_window(db):
    """카카오 uid 는 재가입해도 같다 — 창 안의 기록을 지우면 하루 1회 한도가 풀린다."""
    from backend.db import usage_repo
    uid = f"{_PREFIX}kakao"
    assert users_repo.upsert_user(uid, email=None) is True
    _usage(db, uid, 1)       # 창 안
    _usage(db, uid, 30)      # 창 밖

    out = users_repo.delete_user(uid)

    assert out["deleted"] is True and "error" not in out
    hrs = [r[0] for r in db("SELECT EXTRACT(EPOCH FROM NOW() - used_at)/3600 FROM deep_analysis_usage "
                            "WHERE user_id=%s", (uid,))]
    assert len(hrs) == 1 and hrs[0] < usage_repo.WINDOW_HOURS, f"창 안 기록만 남아야 한다: {hrs}"
    # 같은 uid 로 재가입해도 한도는 그대로다
    assert users_repo.upsert_user(uid, email=None) is True
    assert usage_repo.consume(uid, "equity_research") is False, "탈퇴→재가입으로 한도가 풀렸다"


def test_withdrawal_deletes_that_users_jobs_only(db):
    uid, other = f"{_PREFIX}bye", f"{_PREFIX}stay"
    for u in (uid, other):
        users_repo.upsert_user(u, email=f"{u}@example.com")
        db("INSERT INTO jobs (id, kind, user_id, status, result) VALUES (%s, 'reports', %s, 'done', %s::jsonb)",
           (f"{u}-job", u, json.dumps({"brief": "보유 분석"})))

    out = users_repo.delete_user(uid)

    assert out["jobs_deleted"] == 1
    assert db("SELECT COUNT(*) FROM jobs WHERE id=%s", (f"{uid}-job",))[0][0] == 0
    assert db("SELECT COUNT(*) FROM jobs WHERE id=%s", (f"{other}-job",))[0][0] == 1


def test_orphan_usage_purge_only_removes_expired_rows_of_departed_users(db):
    from backend.db import usage_repo
    gone, live = f"{_PREFIX}gone", f"{_PREFIX}live"
    users_repo.upsert_user(live, email=f"{live}@example.com")
    _usage(db, gone, 30)     # 탈퇴자 · 창 밖 → 지운다
    _usage(db, gone, 1)      # 탈퇴자 · 창 안 → 남긴다 (한도 판정에 쓰인다)
    _usage(db, live, 30)     # 가입자 · 창 밖 → 그 사람의 기록, 남긴다

    n = usage_repo.purge_orphan_usage()

    assert n is not None and n >= 1
    left = db("SELECT user_id, used_at < NOW() - INTERVAL '24 hours' FROM deep_analysis_usage "
              "WHERE LEFT(user_id, %s) = %s ORDER BY user_id", (len(_PREFIX), _PREFIX))
    assert sorted(left) == sorted([(gone, False), (live, True)]), left


def test_stale_jobs_and_old_ip_rows_are_purged(db):
    from backend.db import rate_limit_repo
    from backend.services.job_store import purge_stale_jobs

    db("INSERT INTO jobs (id, kind, user_id, status, created_at) VALUES "
       "(%s, 'macro', NULL, 'done', NOW() - INTERVAL '25 hours'), (%s, 'macro', NULL, 'done', NOW())",
       (f"{_PREFIX}old", f"{_PREFIX}new"))
    db("INSERT INTO anon_rate_limit (bucket, ip, hit_at) VALUES "
       "('quote', %s, NOW() - INTERVAL '25 hours'), ('quote', %s, NOW())",
       (f"{_PREFIX}1.2.3.4", f"{_PREFIX}5.6.7.8"))

    assert (purge_stale_jobs() or 0) >= 1
    assert (rate_limit_repo.purge_expired() or 0) >= 1

    assert [r[0] for r in db("SELECT id FROM jobs WHERE LEFT(id, %s) = %s",
                             (len(_PREFIX), _PREFIX))] == [f"{_PREFIX}new"]
    assert [r[0] for r in db("SELECT ip FROM anon_rate_limit WHERE LEFT(ip, %s) = %s",
                             (len(_PREFIX), _PREFIX))] == [f"{_PREFIX}5.6.7.8"]
