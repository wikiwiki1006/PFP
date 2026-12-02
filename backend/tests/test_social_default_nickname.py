"""구글·네이버로 가입하면 계정 이름이 기본 닉네임이 된다 (운영자 결정 2026-12-02).

- 아이디(username)는 영문 규칙이라 한글 이름을 못 담는다 → 닉네임(name)과 따로 둔다.
- 카카오는 실명이 아니라 카카오 닉네임을 주므로 예전처럼 아이디가 기본 닉네임이다.
- 예전에 가입해 닉네임이 아이디 그대로인 구글·네이버 회원은 다음 로그인(/auth/me) 때 이름으로 바뀐다.
  직접 바꾼 닉네임은 건드리지 않는다.
"""
from __future__ import annotations

import pytest

import backend.routers.auth as auth_mod
from backend.db import users_repo


@pytest.fixture
def repo(monkeypatch):
    rows: dict = {}
    monkeypatch.setattr(auth_mod, "is_registered", lambda uid: uid in rows)
    monkeypatch.setattr(users_repo, "find_by_email", lambda email: None)
    monkeypatch.setattr(users_repo, "username_taken", lambda u: False)

    def upsert_user(uid, email=None, name=None, provider=None, email_verified=False,
                    photo_url=None, username=None, **_consent):
        rows[uid] = {"id": uid, "email": email, "name": name, "provider": provider,
                     "username": username}
        return True

    def update_profile(uid, name=None, default_market=None):
        rows[uid]["name"] = name
        return True

    monkeypatch.setattr(users_repo, "upsert_user", upsert_user)
    monkeypatch.setattr(users_repo, "update_profile", update_profile)
    monkeypatch.setattr(users_repo, "get_user", lambda uid: rows.get(uid))
    monkeypatch.setattr(users_repo, "touch_login", lambda uid: True)
    return rows


# 가입 동의(2026-12-02) — social_register 는 이게 없으면 400 이다 (test_signup_consent.py).
CONSENT = auth_mod.ConsentIn(age14=True, terms_version=auth_mod.TERMS_VERSION)


def test_google_signup_uses_account_name_as_nickname(repo):
    out = auth_mod.social_register({"uid": "g123456789", "email": "kimzz@example.com",
                                    "name": "김줍줍", "provider": "google.com"}, CONSENT)
    assert out["name"] == "김줍줍"
    # 한글 이름은 아이디 규칙(영문)에 안 맞으므로 아이디는 이메일 앞부분에서 만든다
    assert out["username"] == "kimzz"
    assert repo["g123456789"]["name"] == "김줍줍"


def test_naver_signup_uses_name_and_falls_back_to_username(repo):
    out = auth_mod.social_register({"uid": "naver:abc123", "email": "lee@naver.com",
                                    "name": "이네이버", "provider": "custom"}, CONSENT)
    assert out["name"] == "이네이버"
    assert repo["naver:abc123"]["provider"] == "naver"

    out2 = auth_mod.social_register({"uid": "naver:noname", "email": "park@naver.com",
                                     "provider": "custom"}, CONSENT)
    assert out2["name"] == out2["username"]


def test_kakao_signup_keeps_username_as_nickname(repo):
    out = auth_mod.social_register({"uid": "kakao:42", "email": None,
                                    "name": "카카오별명", "provider": "custom"}, CONSENT)
    assert out["name"] == out["username"]


def test_long_or_spaced_names_are_trimmed():
    assert auth_mod._clean_display_name("  홍   길동  ") == "홍 길동"
    assert len(auth_mod._clean_display_name("가" * 40)) == auth_mod.DISPLAY_NAME_MAX
    assert auth_mod._clean_display_name("   ") is None
    assert auth_mod._clean_display_name(None) is None


def test_existing_member_with_untouched_nickname_gets_name_on_login(repo):
    repo["g1"] = {"id": "g1", "name": "kimzz", "username": "kimzz", "provider": "google.com"}
    me = auth_mod.get_me({"uid": "g1", "name": "김줍줍", "provider": "google.com"})
    assert me["name"] == "김줍줍"
    assert repo["g1"]["name"] == "김줍줍"


def test_custom_nickname_is_never_overwritten(repo):
    repo["naver:7"] = {"id": "naver:7", "name": "투자왕", "username": "leezz", "provider": "naver"}
    me = auth_mod.get_me({"uid": "naver:7", "name": "이네이버", "provider": "custom"})
    assert me["name"] == "투자왕"
    assert repo["naver:7"]["name"] == "투자왕"


def test_kakao_and_password_members_are_left_alone(repo):
    repo["kakao:9"] = {"id": "kakao:9", "name": "user9", "username": "user9", "provider": "kakao"}
    repo["pw1"] = {"id": "pw1", "name": "pwuser", "username": "pwuser", "provider": "password"}
    assert auth_mod.get_me({"uid": "kakao:9", "name": "카카오별명", "provider": "custom"})["name"] == "user9"
    assert auth_mod.get_me({"uid": "pw1", "name": "홍길동", "provider": "password"})["name"] == "pwuser"


def test_naver_profile_passes_name_then_nickname(monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200

        def __init__(self, body):
            self._b = body

        def json(self):
            return self._b

    def fake_issue(**kw):
        seen.update(kw)
        return {"custom_token": "t"}

    monkeypatch.setattr(auth_mod, "_issue_custom_token", fake_issue)
    body = {"resultcode": "00", "response": {"id": "n1", "email": "a@naver.com",
                                              "name": "이네이버", "nickname": "별명"}}
    monkeypatch.setattr(auth_mod.requests, "get", lambda *a, **k: _Resp(body))
    auth_mod._naver_profile_to_token("tok", register=True)
    assert seen["name"] == "이네이버"

    body["response"].pop("name")
    auth_mod._naver_profile_to_token("tok", register=True)
    assert seen["name"] == "별명"
