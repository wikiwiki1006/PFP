"""
폐기(revocation) 확인 캐시 — services/auth.verify_id_token (운영자 결정 2026-12-04).

check_revoked=True 는 로그인한 사용자의 모든 요청마다 Firebase 에 get_user 를 보냈다(운영 ~0.25초).
이제 같은 토큰의 폐기 확인 성공을 최대 60초 기억한다. 서명·만료 검증(check_revoked=False, 로컬)은
매번 한다. 아래는 그 계약이다:
  · 캐시가 맞으면 폐기 확인 왕복을 건너뛴다 (로컬 검증은 한다)
  · 만료된 토큰은 캐시로 통과하지 못한다
  · 실패(폐기·위조·네트워크)는 기억하지 않는다
  · 탈퇴(forget_registration / forget_verified_tokens)는 즉시 지운다
  · 항목 수명은 min(60초, exp − 지금)
  · 동시에 써도 깨지지 않는다, 크기 상한이 있다
  · 캐시가 고장 나면 전체 확인으로 간다 (실패 시 닫는다)
"""
from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from backend.services import auth as A


class RevokedIdTokenError(Exception):
    pass


class ExpiredIdTokenError(Exception):
    pass


class FakeFirebase:
    """firebase_admin.auth.verify_id_token 대역. 토큰 문자열 → 클레임."""

    def __init__(self):
        self.tokens: dict[str, dict] = {}
        self.revoked: set[str] = set()
        self.network_down = False
        self.local_calls = 0
        self.revocation_calls = 0
        self._lock = threading.Lock()

    def add(self, token, uid, exp_in=3600.0):
        self.tokens[token] = {"uid": uid, "exp": time.time() + exp_in, "iat": time.time() - 5}

    def verify_id_token(self, token, check_revoked=False, clock_skew_seconds=0):
        with self._lock:
            if check_revoked:
                self.revocation_calls += 1
            else:
                self.local_calls += 1
        claims = self.tokens.get(token)
        if claims is None:
            raise ValueError("invalid token")
        if time.time() >= claims["exp"]:
            raise ExpiredIdTokenError("expired")
        if check_revoked:
            if self.network_down:
                raise ConnectionError("firebase unreachable")
            if token in self.revoked:
                raise RevokedIdTokenError("revoked")
        return dict(claims)


@pytest.fixture
def fb(monkeypatch):
    # 진짜 firebase_admin.auth 를 import 하지 않고 대역 모듈을 끼운다. 진짜를 한 번 import 하면
    # 패키지 속성으로 남아, sys.modules 에 대역을 끼우는 다른 테스트(test_account_lifecycle 등)가
    # 같은 프로세스에서 뒤에 돌 때 대역 대신 진짜를 받는다.
    import firebase_admin

    fake = FakeFirebase()
    mod = types.ModuleType("firebase_admin.auth")
    mod.verify_id_token = fake.verify_id_token
    mod.delete_user = lambda uid: None
    mod.UserNotFoundError = type("UserNotFoundError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", mod)
    monkeypatch.setattr(firebase_admin, "auth", mod, raising=False)
    fake.module = mod
    with A._revocation_lock:
        A._revocation_ok.clear()
        A._revocation_evicted_at.clear()
    yield fake
    with A._revocation_lock:
        A._revocation_ok.clear()
        A._revocation_evicted_at.clear()


def test_cache_hit_skips_revocation_round_trip(fb):
    fb.add("tok-a", "u1")
    assert A.verify_id_token("tok-a")["uid"] == "u1"
    assert fb.revocation_calls == 1
    for _ in range(5):
        assert A.verify_id_token("tok-a")["uid"] == "u1"
    assert fb.revocation_calls == 1, "60초 안의 같은 토큰은 Firebase 에 다시 묻지 않는다"
    assert fb.local_calls == 5, "서명·만료 검증은 캐시가 맞아도 매번 한다"


def test_raw_token_is_not_a_cache_key(fb):
    fb.add("tok-secret-value", "u1")
    A.verify_id_token("tok-secret-value")
    with A._revocation_lock:
        keys = list(A._revocation_ok)
        vals = list(A._revocation_ok.values())
    assert keys and all("tok-secret-value" not in k for k in keys)
    assert all("tok-secret-value" not in str(v) for v in vals)


def test_expired_token_is_not_served_from_cache(fb, monkeypatch):
    fb.add("tok-b", "u1", exp_in=3600)
    A.verify_id_token("tok-b")
    # 캐시 항목은 남아 있는데 토큰이 만료됐다 (exp 를 과거로 당긴다) → 로컬 검증이 거부한다
    fb.tokens["tok-b"]["exp"] = time.time() - 1
    with pytest.raises(ExpiredIdTokenError):
        A.verify_id_token("tok-b")
    with A._revocation_lock:
        assert A._token_key("tok-b") not in A._revocation_ok, "만료로 실패한 항목은 지운다"


def test_ttl_is_bounded_by_exp(fb, monkeypatch):
    fb.add("tok-c", "u1", exp_in=10)          # 10초 뒤 만료 → 기억도 10초까지만
    A.verify_id_token("tok-c")
    with A._revocation_lock:
        valid_until, _ = A._revocation_ok[A._token_key("tok-c")]
    assert valid_until <= fb.tokens["tok-c"]["exp"] + 1e-6
    assert valid_until - time.time() <= 10.0 + 1e-6

    fb.add("tok-d", "u1", exp_in=3600)        # 만료가 멀면 60초
    A.verify_id_token("tok-d")
    with A._revocation_lock:
        valid_until, _ = A._revocation_ok[A._token_key("tok-d")]
    assert 59.0 <= valid_until - time.time() <= A._REVOCATION_CACHE_TTL_SECONDS + 1e-6


def test_entry_expires_after_60s_and_rechecks(fb, monkeypatch):
    fb.add("tok-e", "u1")
    A.verify_id_token("tok-e")
    assert fb.revocation_calls == 1
    real = time.time
    monkeypatch.setattr(A.time, "time", lambda: real() + 61)
    fb.tokens["tok-e"]["exp"] = real() + 3600 + 61   # 대역의 만료 판정도 같은 시계에서 통과
    fb.revoked.add("tok-e")                          # 그사이 다른 곳에서 로그아웃
    with pytest.raises(RevokedIdTokenError):
        A.verify_id_token("tok-e")
    assert fb.revocation_calls == 2


def test_failures_are_not_cached(fb):
    fb.add("tok-f", "u1")
    fb.revoked.add("tok-f")
    for _ in range(3):
        with pytest.raises(RevokedIdTokenError):
            A.verify_id_token("tok-f")
    assert fb.revocation_calls == 3, "폐기 판정은 기억하지 않는다 — 매번 다시 묻는다"

    fb.add("tok-g", "u2")
    fb.network_down = True
    for _ in range(2):
        with pytest.raises(ConnectionError):
            A.verify_id_token("tok-g")
    fb.network_down = False
    A.verify_id_token("tok-g")
    assert fb.revocation_calls == 6

    with pytest.raises(ValueError):
        A.verify_id_token("not-a-token")
    with A._revocation_lock:
        assert set(A._revocation_ok) == {A._token_key("tok-g")}


def test_withdrawal_evicts_immediately(fb):
    fb.add("tok-h1", "u-gone")
    fb.add("tok-h2", "u-gone")
    fb.add("tok-i", "u-stays")
    for t in ("tok-h1", "tok-h2", "tok-i"):
        A.verify_id_token(t)
    assert fb.revocation_calls == 3
    # 탈퇴 경로(routers/auth.delete_me)가 부르는 두 함수 모두 지운다
    A.forget_registration("u-gone")
    with A._revocation_lock:
        uids = {u for _, u in A._revocation_ok.values()}
    assert uids == {"u-stays"}
    fb.revoked.update({"tok-h1", "tok-h2"})          # Firebase 쪽에서는 계정이 사라졌다
    with pytest.raises(RevokedIdTokenError):
        A.verify_id_token("tok-h1")
    A.verify_id_token("tok-i")
    assert fb.revocation_calls == 4, "남은 사용자는 계속 캐시로 통과"


def test_check_started_before_eviction_is_not_stored(fb, monkeypatch):
    """탈퇴 처리 전에 시작한 폐기 확인이 탈퇴 뒤에 끝나도 결과를 다시 넣지 않는다."""
    fb.add("tok-j", "u-race")
    orig = fb.verify_id_token

    def slow(token, check_revoked=False, clock_skew_seconds=0):
        out = orig(token, check_revoked, clock_skew_seconds)
        if check_revoked:
            A.forget_verified_tokens("u-race")       # 확인하는 사이에 탈퇴가 끝났다
        return out

    monkeypatch.setattr(fb.module, "verify_id_token", slow)
    A.verify_id_token("tok-j")
    with A._revocation_lock:
        assert A._token_key("tok-j") not in A._revocation_ok


def test_delete_me_evicts_token_cache(fb, monkeypatch):
    """routers/auth.delete_me 가 Firebase 계정을 지운 직후 이 uid 의 기억을 지운다."""
    from backend.routers import auth as R

    fb.add("tok-k", "u-del")
    A.verify_id_token("tok-k")
    monkeypatch.setattr(R.users_repo, "user_exists", lambda uid: True)
    monkeypatch.setattr(R.users_repo, "delete_user", lambda uid: {"deleted": True})
    monkeypatch.setattr(R, "init_firebase", lambda: True)
    monkeypatch.setattr(R, "forget_registration", lambda uid: None)   # 직접 호출만으로 지워지는지 본다
    R.delete_me({"uid": "u-del"})
    with A._revocation_lock:
        assert A._token_key("tok-k") not in A._revocation_ok


def test_cache_failure_falls_back_to_full_check(fb, monkeypatch):
    fb.add("tok-l", "u1")

    def boom(key):
        raise RuntimeError("cache broken")

    monkeypatch.setattr(A, "_revocation_cached", boom)
    for _ in range(3):
        assert A.verify_id_token("tok-l")["uid"] == "u1"
    assert fb.revocation_calls == 3, "캐시를 못 읽으면 매번 전체 확인"


def test_lru_bound(fb, monkeypatch):
    monkeypatch.setattr(A, "_REVOCATION_CACHE_MAX", 5)
    for i in range(8):
        fb.add(f"tok-m{i}", f"u{i}")
        A.verify_id_token(f"tok-m{i}")
    with A._revocation_lock:
        assert len(A._revocation_ok) == 5
        assert A._token_key("tok-m0") not in A._revocation_ok
        assert A._token_key("tok-m7") in A._revocation_ok


def test_concurrent_use(fb):
    for i in range(20):
        fb.add(f"tok-n{i}", f"u{i % 5}")
    errors: list[BaseException] = []

    def worker(n):
        try:
            for j in range(200):
                i = (n * 7 + j) % 20
                assert A.verify_id_token(f"tok-n{i}")["uid"] == f"u{i % 5}"
                if j % 50 == 0:
                    A.forget_verified_tokens(f"u{(n + j) % 5}")
        except BaseException as e:      # noqa: BLE001 — 스레드 안 실패를 밖으로 옮긴다
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    # 1600 번 불렀지만 폐기 확인 왕복은 토큰 수 + 지운 뒤 다시 묻는 정도에 그친다
    assert fb.revocation_calls < 400
    with A._revocation_lock:
        assert len(A._revocation_ok) <= 20
