"""카카오 로그인 삭제 (운영자 결정 2026-12-04).

- 백엔드에 카카오 엔드포인트·설정이 없고, /providers 응답에 kakao 키가 없다.
- 남은 카카오 세션(Firebase 갱신 토큰)으로 가입을 다시 만들 수 없다.
- 카카오로 가입한 계정의 개인 데이터는 기동 때 탈퇴와 같은 범위로 지운다(`schema.purge_kakao_accounts`) —
  `_DDL` 과 따로다(conftest 가 `_DDL` 을 공유 개발 브랜치에 적용하므로). 실DB 로 잰다.
"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

import backend.routers.auth as auth_mod
from backend.db import schema, users_repo

ROOT = Path(__file__).resolve().parents[2]


def test_no_kakao_routes_or_settings():
    paths = [getattr(r, "path", "") for r in auth_mod.router.routes]
    assert not [p for p in paths if "kakao" in p], paths
    src = (ROOT / "backend/routers/auth.py").read_text(encoding="utf-8")
    assert "KAKAO_" not in src and "kapi.kakao.com" not in src and "kauth.kakao.com" not in src


def test_providers_has_no_kakao(monkeypatch):
    monkeypatch.setattr(auth_mod, "_firebase_signin_config", lambda: {"google": True, "password": True})
    out = auth_mod.list_providers()
    assert not [k for k in out if "kakao" in k], out


def test_leftover_kakao_session_cannot_register_again(monkeypatch):
    rows: dict = {}
    monkeypatch.setattr(auth_mod, "is_registered", lambda uid: False)
    monkeypatch.setattr(users_repo, "upsert_user", lambda uid, **kw: rows.setdefault(uid, kw) or True)
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register({"uid": "kakao:77", "email": None, "name": "x", "provider": "custom"},
                                 auth_mod.ConsentIn(age14=True, terms_version=auth_mod.TERMS_VERSION))
    assert e.value.status_code == 400 and "카카오" in e.value.detail
    assert rows == {}


def test_frontend_has_no_kakao_login():
    app = (ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    assert "kakao" not in app.lower()
    assert not (ROOT / "frontend/src/pages/KakaoCallback.tsx").exists()
    modal = (ROOT / "frontend/src/components/auth/AuthModal.tsx").read_text(encoding="utf-8")
    assert "kakao" not in modal.lower()
    for policy in ("Privacy.tsx", "Terms.tsx"):
        assert "카카오" not in (ROOT / "frontend/src/pages/policies" / policy).read_text(encoding="utf-8")


def test_purge_runs_at_startup_but_not_in_shared_test_ddl():
    assert not re.search(r"(DELETE|UPDATE)[^;]*kakao", schema._DDL, re.I | re.S)
    assert "purge_kakao_accounts" in inspect.getsource(schema.init_schema)


# ── 실DB: 카카오 계정만 탈퇴와 같은 범위로 지운다 ─────────────────────────────────────

_K = "kakao:__TEST_PURGE_"
_KEEP = "__TEST_PURGE_keep"


@pytest.fixture
def kakao_rows(live_db):
    from backend.db import get_conn

    def purge():
        with get_conn() as conn, conn.cursor() as cur:
            for t, col in (("analysis_cache", "user_id"), ("jobs", "user_id"), ("users", "id")):
                cur.execute(f"DELETE FROM {t} WHERE {col} IN (%s, %s)", (_K + "1", _KEEP))

    def count(table, uid):
        col = "id" if table == "users" else "user_id"
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}=%s", (uid,))
            return cur.fetchone()[0]

    purge()
    yield count
    purge()


def test_purge_kakao_accounts_deletes_like_withdrawal(kakao_rows):
    from backend.db import get_conn
    from backend.db.reports_repo import save_analysis

    gone, keep = _K + "1", _KEEP
    for u in (gone, keep):
        assert users_repo.upsert_user(u, email=None) is True
        save_analysis("analyst_feedback", "US_2026-12-04", {"f": 1}, user_id=u)
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO holdings (user_id, market, ticker, qty, avg_cost) "
                        "VALUES (%s, 'US', 'AAPL', 1, 100)", (u,))
    assert kakao_rows("holdings", gone) == 1, "전제: 보유 행이 있다"

    out = schema.purge_kakao_accounts()

    assert out["users"] >= 1 and out.get("failed", 0) == 0
    assert kakao_rows("users", gone) == 0
    assert kakao_rows("holdings", gone) == 0, "CASCADE 로 보유가 함께 지워져야 한다"
    assert kakao_rows("analysis_cache", gone) == 0
    # 카카오가 아닌 사용자는 건드리지 않는다
    assert kakao_rows("users", keep) == 1
    assert kakao_rows("holdings", keep) == 1
    assert kakao_rows("analysis_cache", keep) == 1
    # 멱등 — 두 번째는 0명
    assert schema.purge_kakao_accounts()["users"] == 0
