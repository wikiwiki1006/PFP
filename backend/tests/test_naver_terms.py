"""네이버 가입은 네이버 화면(네이버 로그인 플러스)에서 약관 동의를 받는다 (운영자 결정 2026-12-04).

- 네이버 콜백(가입)이 약관 동의 내역 조회 API(GET https://openapi.naver.com/v1/nid/agreement)로 우리 약관
  태그(NAVER_TERMS_TAG)·우리 client_id·최근 동의를 확인하면 custom token 에 클레임을 싣는다.
- /social/register 는 네이버 세션의 그 클레임이 유효하면 본문 동의 없이 가입을 끝내고 동의를 기록한다.
- 확인 실패(조회 실패·네트워크 오류·내역 없음·태그 불일치·오래된 동의)는 **네이버 동의로 인정하지 않는다** —
  400 + code=consent_required 로 화면이 체크박스로 받게 한다. 다른 공급자 uid 의 같은 클레임은 무시한다.
- 로그인(가입 아님)은 조회하지 않는다. 응답 본문(액세스 토큰이 되돌아온다)은 로그에 남기지 않는다.
네이버 문서: https://developers.naver.com/docs/login/devguide/devguide.md 5.2.1.6
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.responses import JSONResponse

import backend.routers.auth as auth_mod
from backend.db import users_repo

ROOT = Path(__file__).resolve().parents[2]
CLIENT = "naver-client-id-test"
TOKEN = "AAAA-secret-access-token-xyz"
KST = timezone(timedelta(hours=9))


def _agree_date(dt: datetime) -> str:
    """문서 형식 'HH:MI:SS.sss AM MM/DD/YYYY' (KST)."""
    k = dt.astimezone(KST)
    return f"{k.strftime('%I:%M:%S')}.{k.microsecond // 1000:03d} {'AM' if k.hour < 12 else 'PM'} " \
           f"{k.strftime('%m/%d/%Y')}"


class _Resp:
    def __init__(self, body, status=200):
        self._b, self.status_code = body, status

    def json(self):
        if isinstance(self._b, Exception):
            raise self._b
        return self._b


def _agreement(*infos, result="success"):
    return {"result": result, "accessToken": TOKEN, "agreementInfos": list(infos)}


def _info(term=None, client=CLIENT, when=None):
    return {"termCode": term or auth_mod.NAVER_TERMS_TAG, "clientId": client,
            "agreeDate": _agree_date(when or datetime.now(timezone.utc))}


@pytest.fixture
def naver(monkeypatch):
    monkeypatch.setattr(auth_mod, "NAVER_CLIENT_ID", CLIENT)
    calls: list = []

    def answer(resp):
        def get(url, headers=None, timeout=None):
            calls.append(url)
            if isinstance(resp, Exception):
                raise resp
            return resp
        monkeypatch.setattr(auth_mod.requests, "get", get)
    return answer, calls


# ── 약관 태그 ↔ 약관 버전 (1:1) ───────────────────────────────────────────────────

def test_naver_terms_tag_tracks_terms_version():
    """TERMS_VERSION 을 올리면 네이버에 새 태그로 약관을 다시 등록하고 이 값도 바꾼다."""
    assert auth_mod.NAVER_TERMS_TAG == "terms_" + auth_mod.TERMS_VERSION.replace("-", ""), (
        "약관 버전과 네이버 약관 태그가 어긋났다 — 네이버 동의가 하나도 인정되지 않는다")


def test_consent_required_code_matches_frontend():
    src = (ROOT / "frontend/src/components/auth/signupConsent.ts").read_text(encoding="utf-8")
    m = re.search(r"export const CONSENT_REQUIRED_CODE = '([^']+)'", src)
    assert m and m.group(1) == auth_mod.CONSENT_REQUIRED_CODE


# ── 동의 내역 조회 ─────────────────────────────────────────────────────────────

def test_parse_agree_date_documented_format():
    t = auth_mod._parse_naver_agree_date("09:52:56.123 PM 12/07/2021")
    assert t == datetime(2021, 12, 7, 21, 52, 56, 123000, tzinfo=KST).timestamp()
    assert auth_mod._parse_naver_agree_date("12:00:00.000 AM 01/02/2026") == \
        datetime(2026, 1, 2, 0, 0, tzinfo=KST).timestamp()
    for bad in ("", None, "2026-12-04T10:00:00", "13:00:00.000 PM 12/04/2026", "10:00:00 XM 12/04/2026"):
        assert auth_mod._parse_naver_agree_date(bad) is None


def test_matching_tag_and_client_is_accepted(naver):
    answer, calls = naver
    answer(_Resp(_agreement(_info(term="marketing_v1"), _info())))
    assert auth_mod._naver_terms_agreement(TOKEN) is not None
    assert calls == [auth_mod.NAVER_AGREEMENT_URL]


@pytest.mark.parametrize("resp", [
    _Resp(_agreement()),                                          # 동의 내역 없음
    _Resp(_agreement(_info(term="terms_20250101"))),              # 태그 불일치(옛 약관)
    _Resp(_agreement(_info(client="other-app"))),                 # 다른 앱의 동의
    _Resp(_agreement(_info(when=datetime.now(timezone.utc) - timedelta(days=40)))),  # 오래된 동의
    _Resp(_agreement(_info(when=datetime.now(timezone.utc) + timedelta(hours=2)))),  # 미래 시각
    _Resp(_agreement({"termCode": auth_mod.NAVER_TERMS_TAG, "clientId": CLIENT,
                      "agreeDate": "2026-12-04 10:00"})),         # 읽을 수 없는 시각
    _Resp(_agreement(result="failure")),                          # 처리 실패
    _Resp({"resultcode": "024", "message": "Authentication failed"}, status=401),  # 검수 전·토큰 거부
    # 게이트웨이 거부 — 잘못된 토큰으로 실제 API 가 준 모양 (2026-12-04 실측)
    _Resp({"timestamp": 1, "status": 400, "error": "Bad Request",
           "detail": {"reason": "InvalidLoginStatus"}, "path": "/v1/oauth/agreement"}, status=400),
    _Resp({"result": "success", "agreementInfos": None}),         # 형식이 문서와 다름
    _Resp(ValueError("not json")),                                # 본문이 JSON 아님
    ConnectionError("network down"),                              # 네트워크 오류
])
def test_anything_unconfirmed_is_not_naver_consent(naver, resp):
    answer, _ = naver
    answer(resp)
    assert auth_mod._naver_terms_agreement(TOKEN) is None


def test_agreement_logs_never_carry_the_access_token(naver, caplog):
    answer, _ = naver
    caplog.set_level(logging.DEBUG, logger=auth_mod.logger.name)
    for resp in (_Resp(_agreement(result="failure")), _Resp(_agreement(_info(term="x"))),
                 _Resp({"resultcode": "024"}, status=401), RuntimeError(f"boom {TOKEN}")):
        answer(resp)
        auth_mod._naver_terms_agreement(TOKEN)
    assert caplog.records, "실패 이유가 로그에 남아야 한다"
    assert TOKEN not in caplog.text


# ── 콜백 → custom token 클레임 ─────────────────────────────────────────────────

@pytest.fixture
def issued(monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(auth_mod, "_issue_custom_token", lambda **kw: seen.update(kw) or {"custom_token": "t"})
    return seen


def _profile_then(agreement_resp):
    """첫 GET 은 프로필, 다음 GET 은 동의 내역."""
    profile = _Resp({"resultcode": "00", "response": {"id": "n1", "email": "a@naver.com", "name": "이네이버"}})
    seq = [profile, agreement_resp]

    def get(url, headers=None, timeout=None):
        return seq.pop(0) if seq else pytest.fail(f"더 부르면 안 된다: {url}")
    return get


def test_signup_callback_puts_naver_terms_claims(monkeypatch, issued):
    monkeypatch.setattr(auth_mod, "NAVER_CLIENT_ID", CLIENT)
    monkeypatch.setattr(auth_mod.requests, "get", _profile_then(_Resp(_agreement(_info()))))
    auth_mod._naver_profile_to_token(TOKEN, register=True)
    claims = issued["extra_claims"]
    assert claims["naver_terms"] == auth_mod.NAVER_TERMS_TAG
    assert abs(claims["naver_terms_agreed_at"] - time.time()) < 120


def test_signup_callback_without_consent_puts_no_claims(monkeypatch, issued):
    monkeypatch.setattr(auth_mod, "NAVER_CLIENT_ID", CLIENT)
    monkeypatch.setattr(auth_mod.requests, "get", _profile_then(_Resp(_agreement())))
    auth_mod._naver_profile_to_token(TOKEN, register=True)
    assert issued["extra_claims"] is None


def test_login_does_not_ask_for_agreements(monkeypatch, issued):
    """로그인(가입 아님)·기존 회원에는 외부 호출을 늘리지 않는다."""
    monkeypatch.setattr(auth_mod.requests, "get", _profile_then(None))
    seq_get = auth_mod.requests.get
    calls = []
    monkeypatch.setattr(auth_mod.requests, "get", lambda *a, **k: calls.append(a[0]) or seq_get(*a, **k))
    auth_mod._naver_profile_to_token(TOKEN, register=False)
    assert calls == ["https://openapi.naver.com/v1/nid/me"]
    assert issued["extra_claims"] is None


def test_issue_custom_token_carries_extra_claims(monkeypatch):
    import sys
    import types
    got = {}
    fb = types.ModuleType("firebase_admin.auth")
    fb.get_user = lambda uid: types.SimpleNamespace(display_name="x")
    fb.create_custom_token = lambda uid, claims: got.update(uid=uid, claims=claims) or b"tok"
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", fb)
    monkeypatch.setattr(auth_mod, "init_firebase", lambda: True)
    monkeypatch.setattr(auth_mod, "is_registered", lambda uid: False)
    out = auth_mod._issue_custom_token(uid="naver:n1", email="a@naver.com", name="x", provider="naver",
                                       photo=None, register=True,
                                       extra_claims={"naver_terms": "t", "naver_terms_agreed_at": 1})
    assert out["custom_token"] == "tok"
    assert got["claims"] == {"provider": "naver", "naver_terms": "t", "naver_terms_agreed_at": 1}


# ── /social/register ──────────────────────────────────────────────────────────

@pytest.fixture
def repo(monkeypatch):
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


def _naver_user(**claims):
    return {"uid": "naver:abc", "email": "lee@naver.com", "name": "이네이버", "provider": "custom",
            **claims}


def _valid_claims():
    return {"naver_terms": auth_mod.NAVER_TERMS_TAG, "naver_terms_agreed_at": int(time.time()) - 30}


NO_CONSENT = auth_mod.ConsentIn(age14=False, terms_version=None)   # 새 화면이 체크 없이 보내는 본문


@pytest.mark.parametrize("body", [NO_CONSENT, None])
def test_naver_consent_claim_finishes_signup_without_checkboxes(repo, body):
    out = auth_mod.social_register(_naver_user(**_valid_claims()), body)
    assert out["registered"] is True
    row = repo["naver:abc"]
    assert row["terms_version"] == auth_mod.TERMS_VERSION
    assert row["age14_confirmed"] is True
    assert row["provider"] == "naver"


def _assert_consent_required(out, repo):
    assert isinstance(out, JSONResponse), out
    assert out.status_code == 400
    import json
    body = json.loads(out.body)
    assert body["code"] == auth_mod.CONSENT_REQUIRED_CODE == "consent_required"
    assert isinstance(body["detail"], str) and "체크" in body["detail"]
    assert repo == {}, "네이버 동의 없이 users 행이 생겼다"


@pytest.mark.parametrize("claims", [
    {},                                                                       # 조회 실패·내역 없음 → 클레임 없음
    {"naver_terms": "terms_20250101", "naver_terms_agreed_at": int(time.time())},   # 옛 태그
    {"naver_terms": auth_mod.NAVER_TERMS_TAG,
     "naver_terms_agreed_at": int(time.time()) - auth_mod.NAVER_TERMS_MAX_AGE_SEC - 60},  # 오래된 동의
    {"naver_terms": auth_mod.NAVER_TERMS_TAG, "naver_terms_agreed_at": "1733290000"},     # 형식 이상
    {"naver_terms": auth_mod.NAVER_TERMS_TAG, "naver_terms_agreed_at": None},
])
def test_unconfirmed_naver_consent_asks_for_checkboxes(repo, claims):
    _assert_consent_required(auth_mod.social_register(_naver_user(**claims), NO_CONSENT), repo)


def test_partial_checkbox_consent_still_asks(repo):
    body = auth_mod.ConsentIn(age14=True, terms_version=None)
    _assert_consent_required(auth_mod.social_register(_naver_user(), body), repo)


def test_checkbox_consent_finishes_naver_signup_when_naver_could_not_confirm(repo):
    """consent_required 뒤 화면이 체크박스로 받아 같은 세션으로 다시 부른다."""
    body = auth_mod.ConsentIn(age14=True, terms_version=auth_mod.TERMS_VERSION)
    out = auth_mod.social_register(_naver_user(), body)
    assert out["registered"] is True
    assert repo["naver:abc"]["terms_version"] == auth_mod.TERMS_VERSION
    assert repo["naver:abc"]["age14_confirmed"] is True


def test_stale_terms_version_from_an_old_tab_is_told_to_refresh(repo):
    """옛 탭은 체크박스를 다시 보여 줘도 같은 옛 버전을 보낸다 — consent_required 가 아니라 새로 고침."""
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register(_naver_user(), auth_mod.ConsentIn(age14=True, terms_version="2000-01-01"))
    assert e.value.status_code == 400 and "새로 고친" in e.value.detail
    assert repo == {}


@pytest.mark.parametrize("user", [
    # 다른 공급자 uid 에 붙은 네이버 클레임 — 인정하지 않는다
    {"uid": "g-1", "email": "g@example.com", "name": "g", "provider": "google.com"},
    {"uid": "pw-1", "email": "p@example.com", "name": "p", "provider": "custom"},
    # 네이버 uid 지만 custom token 세션이 아님
    {"uid": "naver:abc", "email": "lee@naver.com", "name": "x", "provider": "google.com"},
])
def test_forged_claims_on_other_sessions_are_rejected(repo, user):
    """클레임이 있어도 네이버 custom token 세션이 아니면 본문 동의가 없을 때 가입되지 않는다."""
    user = {**user, **_valid_claims()}
    try:
        out = auth_mod.social_register(user, NO_CONSENT)
    except auth_mod.HTTPException as e:
        assert e.status_code == 400
    else:
        assert isinstance(out, JSONResponse) and out.status_code == 400   # 체크박스로 받으라는 답
    assert repo == {}


def test_google_signup_still_needs_body_consent(repo):
    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod.social_register({"uid": "g-2", "email": "g2@example.com", "name": "g",
                                  "provider": "google.com"}, NO_CONSENT)
    assert e.value.status_code == 400
    assert repo == {}


def test_consent_required_reaches_the_client_as_json_code():
    """FastAPI 를 거쳐도 {detail, code} 가 그대로 나간다 (화면은 code 로 분기한다)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(auth_mod.router)
    app.dependency_overrides[auth_mod.verified_user] = lambda: _naver_user()
    orig = auth_mod.is_registered
    auth_mod.is_registered = lambda uid: False
    try:
        r = TestClient(app).post("/api/auth/social/register", json={"age14": False, "terms_version": None})
    finally:
        auth_mod.is_registered = orig
    assert r.status_code == 400
    assert r.json()["code"] == "consent_required"
    assert isinstance(r.json()["detail"], str)


def test_verified_user_passes_naver_claims_through(monkeypatch):
    from backend.services import auth as svc
    monkeypatch.setattr(svc, "init_firebase", lambda: True)
    monkeypatch.setattr(svc, "verify_id_token", lambda t: {
        "uid": "naver:abc", "firebase": {"sign_in_provider": "custom"},
        "naver_terms": auth_mod.NAVER_TERMS_TAG, "naver_terms_agreed_at": 123})
    u = svc.verified_user("Bearer abcdefghij")
    assert u["provider"] == "custom"
    assert u["naver_terms"] == auth_mod.NAVER_TERMS_TAG and u["naver_terms_agreed_at"] == 123
