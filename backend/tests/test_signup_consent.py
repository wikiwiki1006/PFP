"""가입 동의 · 나이 수집 중단 · 탈퇴 때 남던 데이터 · 로그의 이메일 (2026-12-02).

- 가입을 끝내는 두 경로(/signup · /social/register)는 '만 14세 이상' 과 '이용약관 동의(현재 버전)'
  가 없으면 400 이다. 화면의 체크박스만으로는 우회할 수 있다. 막힐 때는 아무것도 만들거나 지우지
  않는다(_reconcile_account 는 잔해 계정을 **지우는** 함수라, 그보다 먼저 막혀야 한다).
- 약관 버전은 프론트(signupConsent.ts)와 백엔드(auth.TERMS_VERSION)가 같은 값이어야 한다.
- 나이는 받지 않는다 — /auth/me 응답·PATCH 본문·스키마에서 빠졌고 남은 값은 기동 때 비운다.
- 탈퇴(users_repo.delete_user)는 FK 가 없는 analysis_cache(사용자별 AI 피드백)와
  deep_analysis_usage(AI 이용 기록 — 할당량 창 밖의 행)를 같은 트랜잭션에서 지운다 — 실DB 로 잰다.
  창 안의 이용 기록을 남기는 이유와 jobs 삭제는 test_withdrawal_and_purges.py 가 잰다.
- analysis_cache 의 만료 행은 수집기가 지운다(reports_repo.purge_expired_analysis).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import backend.routers.auth as auth_mod
from backend.db import users_repo

ROOT = Path(__file__).resolve().parents[2]
PW = "Abcd1234!"


def _consent(**kw):
    base = {"age14": True, "terms_version": auth_mod.TERMS_VERSION}
    base.update(kw)
    return base


# ── 이메일 가입 ────────────────────────────────────────────────────────────────

@pytest.fixture
def no_side_effects(monkeypatch):
    """동의 검사에서 막히면 계정 정리·생성까지 가면 안 된다."""
    def _boom(*a, **k):
        raise AssertionError("동의 없이 계정 정리/생성 단계까지 갔다")
    monkeypatch.setattr(auth_mod, "_reconcile_account", _boom)
    monkeypatch.setattr(auth_mod, "init_firebase", _boom)


@pytest.mark.parametrize("consent, needle", [
    ({"age14": False}, "만 14세"),
    ({"terms_version": None}, "이용약관"),
    ({"terms_version": ""}, "이용약관"),
    ({"terms_version": "2000-01-01"}, "새로 고친"),
])
def test_signup_without_consent_is_rejected_before_anything_happens(no_side_effects, consent, needle):
    body = auth_mod.SignupRequest(email="someone@example.com", password=PW, **_consent(**consent))
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.signup(body)
    assert e.value.status_code == 400
    assert needle in e.value.detail


def test_old_signup_body_without_consent_fields_is_rejected(no_side_effects):
    """옛 화면(동의 필드 없음)이 보낸 본문 — 기본값이 '동의 안 함' 이어야 한다."""
    body = auth_mod.SignupRequest(email="someone@example.com", password=PW)
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.signup(body)
    assert e.value.status_code == 400


def test_signup_with_consent_records_it(monkeypatch):
    """동의하고 가입하면 users 행에 약관 버전과 14세 확인이 함께 기록된다."""
    import sys
    import types

    seen: dict = {}

    class _U:
        uid = "pw-new-1"

    fb = types.ModuleType("firebase_admin.auth")
    fb.create_user = lambda **kw: _U()
    fb.delete_user = lambda uid: None
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", fb)
    monkeypatch.setattr(auth_mod, "_reconcile_account", lambda e: None)
    monkeypatch.setattr(auth_mod, "init_firebase", lambda: True)
    monkeypatch.setattr(auth_mod, "_custom_token_for", lambda uid, p: "tok")
    monkeypatch.setattr(users_repo, "username_taken", lambda u: False)

    def upsert_user(**kw):
        seen.update(kw)
        return True
    monkeypatch.setattr(users_repo, "upsert_user", upsert_user)
    monkeypatch.setattr(users_repo, "get_user", lambda uid: {"uid": uid})

    out = auth_mod.signup(auth_mod.SignupRequest(
        email="someone@example.com", password=PW, **_consent()))
    assert out["custom_token"] == "tok"
    assert seen["terms_version"] == auth_mod.TERMS_VERSION
    assert seen["age14_confirmed"] is True


# ── 소셜 가입 ──────────────────────────────────────────────────────────────────

@pytest.fixture
def social_repo(monkeypatch):
    rows: dict = {}
    monkeypatch.setattr(auth_mod, "is_registered", lambda uid: uid in rows)
    monkeypatch.setattr(users_repo, "find_by_email", lambda email: None)
    monkeypatch.setattr(users_repo, "username_taken", lambda u: False)

    def upsert_user(uid, **kw):
        rows[uid] = {"id": uid, **kw}
        return True
    monkeypatch.setattr(users_repo, "upsert_user", upsert_user)
    monkeypatch.setattr(users_repo, "get_user", lambda uid: rows.get(uid))
    return rows


# 구글 가입 — 동의 본문이 반드시 있어야 하는 경로 (네이버 예외는 test_naver_terms.py).
USER = {"uid": "g-77", "email": "g77@example.com", "name": "별명", "provider": "google.com"}


@pytest.mark.parametrize("body", [
    None,                                                     # 옛 화면: 본문 없음
    auth_mod.ConsentIn(),                                     # 둘 다 빠짐
    auth_mod.ConsentIn(age14=True),                           # 약관 빠짐
    auth_mod.ConsentIn(terms_version=auth_mod.TERMS_VERSION), # 14세 빠짐
])
def test_social_register_without_consent_creates_no_row(social_repo, body):
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register(dict(USER), body)
    assert e.value.status_code == 400
    assert social_repo == {}, "동의 없이 users 행이 생겼다 — 가입이 끝난 것으로 보인다"


def test_social_register_with_consent_records_it(social_repo):
    auth_mod.social_register(dict(USER), auth_mod.ConsentIn(**_consent()))
    row = social_repo["g-77"]
    assert row["terms_version"] == auth_mod.TERMS_VERSION
    assert row["age14_confirmed"] is True


def test_already_registered_still_gets_409_not_400(social_repo):
    """이미 가입한 계정이 가입 버튼을 누르면 '로그인하라' 가 먼저다 (동의 문구가 아니라)."""
    social_repo["g-77"] = {"id": "g-77"}
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register(dict(USER), None)
    assert e.value.status_code == 409


def test_social_register_takes_an_optional_json_body():
    """FastAPI 가 본문을 **선택**으로 읽어야 옛 화면도 422(영문) 대신 400(한국어)을 받는다."""
    from fastapi.testclient import TestClient
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(auth_mod.router)
    app.dependency_overrides[auth_mod.verified_user] = lambda: dict(USER)
    import backend.routers.auth as m
    orig = m.is_registered
    m.is_registered = lambda uid: False
    try:
        r = TestClient(app).post("/api/auth/social/register")
    finally:
        m.is_registered = orig
    assert r.status_code == 400
    # 본문이 없는 것은 옛 화면이다 — 없는 체크박스 대신 새로 고침을 안내한다.
    assert r.json()["detail"] == auth_mod._OLD_SCREEN


# ── 약관 버전: 프론트와 같은 값 ─────────────────────────────────────────────────

def test_terms_version_matches_frontend():
    src = (ROOT / "frontend/src/components/auth/signupConsent.ts").read_text(encoding="utf-8")
    m = re.search(r"export const TERMS_VERSION = '([^']+)'", src)
    assert m, "signupConsent.ts 에서 TERMS_VERSION 을 찾지 못했다"
    assert m.group(1) == auth_mod.TERMS_VERSION, (
        "약관 버전이 프론트와 백엔드에서 다르다 — 가입이 전부 400 이 된다")


# ── 나이 수집 중단 ──────────────────────────────────────────────────────────────

def test_age_is_no_longer_accepted_or_returned(monkeypatch):
    assert "age" not in auth_mod.ProfileUpdate.model_fields
    assert "clear_age" not in auth_mod.ProfileUpdate.model_fields

    monkeypatch.setattr(users_repo, "touch_login", lambda uid: True)
    monkeypatch.setattr(users_repo, "get_user",
                        lambda uid: {"uid": uid, "name": "n", "username": "n", "age": 33})
    me = auth_mod.get_me({"uid": "pw1", "provider": "password"})
    assert "age" not in me


def test_patch_me_with_only_age_changes_nothing(monkeypatch):
    """옛 화면이 나이만 보내면 저장하지 않는다 — '변경할 내용이 없습니다'."""
    called = []
    monkeypatch.setattr(users_repo, "update_profile", lambda *a, **k: called.append(1) or True)
    body = auth_mod.ProfileUpdate(**{"age": 30})
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.patch_me(body, {"uid": "pw1"})
    assert e.value.status_code == 400
    assert called == []


def test_schema_clears_stored_ages():
    from backend.db import schema
    assert "UPDATE users SET age = NULL WHERE age IS NOT NULL" in schema._DDL


# ── 로그의 이메일 ──────────────────────────────────────────────────────────────

def test_mask_email():
    assert auth_mod._mask_email("kimzz@example.com") == "k***@e***.com"
    assert auth_mod._mask_email("a.b+c@mail.co.kr") == "a***@m***.kr"
    assert auth_mod._mask_email("") == "(없음)"
    assert auth_mod._mask_email(None) == "(없음)"
    assert "kimzz" not in auth_mod._mask_email("kimzz@example.com")


def test_auth_router_never_logs_a_raw_email():
    """logger 호출 인자에 `email` 변수를 그대로 넘기는 줄이 없다 (가림 헬퍼를 거치면 된다)."""
    src = (ROOT / "backend/routers/auth.py").read_text(encoding="utf-8")
    for m in re.finditer(r"logger\.\w+\(", src):
        # 호출 하나를 괄호 짝으로 잘라 본다
        depth, i = 0, m.end() - 1
        while True:
            ch = src[i]
            depth += ch == "("
            depth -= ch == ")"
            i += 1
            if depth == 0:
                break
        call = src[m.start():i]
        assert "{email}" not in call, f"f-string 로그에 이메일 원문이 있다: {call}"
        assert not re.search(r"(?:,|(?<!_mask_email)\()\s*email\s*[,)]", call), (
            f"이메일 원문을 로그 인자로 넘긴다: {call}")


# ── 탈퇴: FK 없는 두 테이블도 지운다 (실DB) ────────────────────────────────────

_PREFIX = "__TEST_CONSENT_"


@pytest.fixture
def consent_rows(live_db):
    from backend.db import get_conn

    def purge():
        with get_conn() as conn, conn.cursor() as cur:
            for t, col in (("analysis_cache", "user_id"), ("deep_analysis_usage", "user_id"),
                           ("users", "id")):
                cur.execute(f"DELETE FROM {t} WHERE LEFT({col}, %s) = %s", (len(_PREFIX), _PREFIX))

    def count(table, uid):
        col = "id" if table == "users" else "user_id"
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}=%s", (uid,))
            return cur.fetchone()[0]

    purge()
    yield count
    purge()


def test_withdrawal_removes_ai_feedback_and_usage_rows(consent_rows):
    from backend.db import get_conn
    from backend.db.reports_repo import save_analysis

    uid = f"{_PREFIX}bye"
    other = f"{_PREFIX}stay"
    for u in (uid, other):
        assert users_repo.upsert_user(u, email=f"{u}@example.com") is True
        save_analysis("analyst_feedback", "US_2026-12-02", {"feedback": "x"}, user_id=u)
        with get_conn() as conn, conn.cursor() as cur:
            # 할당량 창(24시간) 밖의 기록 — 탈퇴 때 지워지는 쪽. 창 안의 기록은 남긴다(재가입 우회 방지).
            cur.execute("INSERT INTO deep_analysis_usage (user_id, kind, used_at) "
                        "VALUES (%s, 'equity_research', NOW() - INTERVAL '30 hours')", (u,))
    assert consent_rows("analysis_cache", uid) == 1, "전제: 피드백 캐시 행이 있다"
    assert consent_rows("deep_analysis_usage", uid) == 1, "전제: 이용 기록 행이 있다"

    out = users_repo.delete_user(uid)

    assert out["deleted"] is True
    assert consent_rows("users", uid) == 0
    assert consent_rows("analysis_cache", uid) == 0, "탈퇴했는데 AI 피드백 캐시가 남았다"
    assert consent_rows("deep_analysis_usage", uid) == 0, "탈퇴했는데 AI 이용 기록이 남았다"
    # 다른 사용자 것은 건드리지 않는다
    assert consent_rows("analysis_cache", other) == 1
    assert consent_rows("deep_analysis_usage", other) == 1


def test_upsert_records_consent_with_db_clock(consent_rows):
    from backend.db import get_conn

    uid = f"{_PREFIX}agree"
    users_repo.upsert_user(uid, email=f"{uid}@example.com",
                           terms_version=auth_mod.TERMS_VERSION, age14_confirmed=True)
    row = users_repo.get_user(uid)
    assert row["terms_version"] == auth_mod.TERMS_VERSION
    assert row["terms_agreed_at"] and row["age14_confirmed_at"]
    assert "age" not in row

    # 동의 값을 넘기지 않는 갱신(시드 등)은 기록을 지우지 않는다
    users_repo.upsert_user(uid, email=f"{uid}@example.com")
    again = users_repo.get_user(uid)
    assert again["terms_version"] == auth_mod.TERMS_VERSION
    assert again["terms_agreed_at"] == row["terms_agreed_at"]

    # 동의 없이 만든 행(옛 가입자)은 셋 다 비어 있다
    old = f"{_PREFIX}old"
    users_repo.upsert_user(old, email=f"{old}@example.com")
    o = users_repo.get_user(old)
    assert o["terms_version"] is None and o["terms_agreed_at"] is None
    assert o["age14_confirmed_at"] is None
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT age FROM users WHERE id=%s", (old,))
        assert cur.fetchone()[0] is None


def test_expired_analysis_rows_are_purged(consent_rows):
    from backend.db import get_conn
    from backend.db.reports_repo import purge_expired_analysis, save_analysis

    uid = f"{_PREFIX}ttl"
    users_repo.upsert_user(uid, email=f"{uid}@example.com")
    save_analysis("analyst_feedback", "US_old", {"f": 1}, user_id=uid)
    save_analysis("analyst_feedback", "US_new", {"f": 2}, user_id=uid)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE analysis_cache SET expires_at = NOW() - INTERVAL '1 minute' "
                    "WHERE user_id=%s AND cache_key='US_old'", (uid,))

    n = purge_expired_analysis()

    assert n is not None and n >= 1
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT cache_key FROM analysis_cache WHERE user_id=%s", (uid,))
        assert [r[0] for r in cur.fetchall()] == ["US_new"], "만료 안 된 행까지 지웠거나 만료 행이 남았다"


def test_collector_runs_the_analysis_purge():
    src = (ROOT / "backend/db/scheduler.py").read_text(encoding="utf-8")
    body = src.split("def _update_daily_prices", 1)[1].split("\ndef ", 1)[0]
    assert "purge_expired_analysis" in body
