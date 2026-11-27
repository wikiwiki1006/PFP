"""
계정이 두 곳(Firebase 인증 / 우리 DB)에 나뉘어 있어 생기는 꼬임을 막는다.

탈퇴는 두 곳을 모두 지워야 한다. 한쪽만 지워지면 사용자는 이도 저도 못 한다:
  · DB 행만 남음   → 가입하면 "이미 가입된 이메일", 로그인하면 인증 실패
  · 인증 계정만 남음 → 가입하면 "이미 존재", 로그인하면 "가입되지 않은 계정"

실제로 그 상태에 빠진 계정이 운영에 여럿 있었다. _reconcile_account 는 한쪽에만
남은 잔해를 치워 그 이메일로 다시 가입할 수 있게 한다.
"""
import pytest

import backend.routers.auth as auth_mod


class _FakeFbUser:
    def __init__(self, uid): self.uid = uid


@pytest.fixture
def env(monkeypatch):
    """DB 행과 인증 계정을 각각 흉내낸다."""
    state = {"db": {}, "fb": {}, "deleted_db": [], "deleted_fb": []}

    monkeypatch.setattr(auth_mod.users_repo, "find_by_email",
                        lambda e: state["db"].get(e))
    def _del(uid):
        state["deleted_db"].append(uid)
        for k, v in list(state["db"].items()):
            if v["uid"] == uid:
                del state["db"][k]
        return {"deleted": True}
    monkeypatch.setattr(auth_mod.users_repo, "delete_user", _del)
    monkeypatch.setattr(auth_mod, "forget_registration", lambda uid: None)
    monkeypatch.setattr(auth_mod, "_fb_user_by_email",
                        lambda e: (_FakeFbUser(state["fb"][e]) if e in state["fb"] else None))

    class _FbAuth:
        @staticmethod
        def delete_user(uid):
            state["deleted_fb"].append(uid)
            for k, v in list(state["fb"].items()):
                if v == uid:
                    del state["fb"][k]
    import sys, types
    mod = types.ModuleType("firebase_admin.auth")
    mod.delete_user = _FbAuth.delete_user
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", mod)
    monkeypatch.setattr(auth_mod, "init_firebase", lambda: True)
    # 정리 동작은 운영에서만 일어난다 (로컬은 운영 계정을 지키느라 막는다).
    # 기본을 운영으로 두고, 로컬 동작을 보는 테스트가 따로 뒤집는다.
    monkeypatch.setattr(auth_mod, "_IS_MANAGED_RUNTIME", True)
    return state


EMAIL = "someone@example.com"


def test_healthy_account_is_left_alone(env):
    """양쪽 다 있으면 정상 계정이다 — 건드리지 않고 그대로 알린다."""
    env["db"][EMAIL] = {"uid": "u1", "provider": "password"}
    env["fb"][EMAIL] = "u1"

    got = auth_mod._reconcile_account(EMAIL)

    assert got is not None and got["uid"] == "u1"
    assert env["deleted_db"] == [] and env["deleted_fb"] == []


def test_db_row_without_auth_account_is_cleared(env):
    """탈퇴가 반만 처리돼 DB 행만 남은 경우 — 치워서 재가입을 열어 준다."""
    env["db"][EMAIL] = {"uid": "u2", "provider": "password"}

    assert auth_mod._reconcile_account(EMAIL) is None
    assert env["deleted_db"] == ["u2"]


def test_auth_account_without_db_row_is_cleared(env):
    """반대 방향 — 인증 계정만 남은 경우도 치운다."""
    env["fb"][EMAIL] = "u3"

    assert auth_mod._reconcile_account(EMAIL) is None
    assert env["deleted_fb"] == ["u3"]


def test_unknown_email_is_free(env):
    """양쪽 다 없으면 그냥 새 이메일이다."""
    assert auth_mod._reconcile_account(EMAIL) is None
    assert env["deleted_db"] == [] and env["deleted_fb"] == []


def test_orphan_cleanup_failure_is_not_swallowed(env, monkeypatch):
    """고아 인증 계정을 못 지우면 가입도 못 한다 — 조용히 넘어가면 원인 모를 실패가 된다."""
    env["fb"][EMAIL] = "u4"
    import sys
    def _boom(uid):
        raise RuntimeError("삭제 실패")
    sys.modules["firebase_admin.auth"].delete_user = _boom

    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod._reconcile_account(EMAIL)
    assert e.value.status_code == 503


# ── 탈퇴가 실제로 완결되는지 ────────────────────────────────────────────────

def test_shared_reports_are_anonymized_to_an_existing_row():
    """공용 리포트를 옮길 대상 행이 스키마에 실제로 만들어져야 한다.

    reports.user_id 는 NOT NULL 이고 users 를 참조한다. 옮길 행이 없으면
    익명화가 FK 위반으로 실패하고, 같은 트랜잭션의 DELETE 까지 통째로 롤백된다.
    그러면 탈퇴는 '실패'인데 호출부는 그걸 확인하지 않아 인증 계정만 지워졌고,
    로그인도 가입도 못 하는 계정이 운영에 쌓였다. 실제로 겪은 사고다.
    """
    from backend.db import schema
    from backend.db.users_repo import ANONYMIZED_UID

    ddl = schema._DDL
    assert f"'{ANONYMIZED_UID}'" in ddl, "익명 사용자 행을 만드는 DDL 이 없다"
    assert "INSERT INTO users" in ddl and "ON CONFLICT (id) DO NOTHING" in ddl


def test_anonymized_row_cannot_be_deleted(monkeypatch):
    """익명 행을 지우면 거기 매달린 공용 리포트가 CASCADE 로 함께 사라진다."""
    from backend.db import users_repo

    monkeypatch.setattr(users_repo, "is_available", lambda: True)
    res = users_repo.delete_user(users_repo.ANONYMIZED_UID)
    assert res["deleted"] is False


# ── 가입 확인 캐시 ──────────────────────────────────────────────────────────

def test_registration_cache_expires(monkeypatch):
    """캐시는 만료돼야 한다.

    예전에는 한 번 True 면 영원히 True 였다. users 행이 사라져도(다른
    인스턴스에서 탈퇴, 로컬 DB 초기화) 그 인스턴스는 계속 가입된 것으로 봤고,
    재시작하면 같은 계정이 갑자기 미가입이 됐다. 그래서 "가입하면 이미 가입된
    계정, 로그인하면 가입되지 않은 계정" 이 번갈아 나왔다.
    """
    import time
    import backend.services.auth as A
    import backend.db.users_repo as ur

    monkeypatch.setattr(ur, "user_exists", lambda uid: False)   # 행 없음
    monkeypatch.setattr(A, "_REGISTRATION_TTL_SECONDS", 0.05)
    A._registered.clear()

    A._registered["u"] = time.time()
    assert A.is_registered("u") is True          # 아직 유효
    time.sleep(0.08)
    assert A.is_registered("u") is False         # 만료 후 DB 로 재확인
    assert "u" not in A._registered              # 어긋난 항목은 치운다


def test_valid_cache_survives_db_outage(monkeypatch):
    """DB 를 못 읽었을 뿐이라면 진행 중인 요청을 끊지 않는다."""
    import time
    import backend.services.auth as A
    import backend.db.users_repo as ur

    def _boom(uid): raise RuntimeError("DB 끊김")
    monkeypatch.setattr(ur, "user_exists", _boom)
    monkeypatch.setattr(A, "_REGISTRATION_TTL_SECONDS", 0.0)   # 항상 재확인
    A._registered.clear()

    A._registered["u"] = time.time()
    assert A.is_registered("u") is True           # 캐시가 있으면 통과
    A._registered.clear()
    # 근거가 없으면 막는다 — '미가입(False → 403)' 이 아니라 '확인 불가(503)' 로 (ISSUES Q-41)
    from backend.db import DBBusy
    with pytest.raises(DBBusy):
        A.is_registered("u")


def test_local_run_never_deletes_an_auth_account(env, monkeypatch):
    """로컬에서는 인증 계정을 지우지 않는다.

    Firebase 프로젝트는 로컬과 운영이 같은데 DB 는 다르다. 운영에 가입한
    이메일이 로컬 DB 에는 없어 '고아'로 보이는데, 그걸 지우면 실제 사용자의
    계정이 로컬 작업 때문에 사라진다.
    """
    monkeypatch.setattr(auth_mod, "_IS_MANAGED_RUNTIME", False)
    env["fb"][EMAIL] = "prod-uid"

    with pytest.raises(auth_mod.HTTPException) as e:
        auth_mod._reconcile_account(EMAIL)

    assert e.value.status_code == 409
    assert env["deleted_fb"] == []               # 지우지 않았다


# ── 로컬 고정 테스트 계정 ────────────────────────────────────────────────────

def test_local_test_account_is_reserved():
    """로컬 테스트 계정은 회원가입으로 만들 수도, 가로챌 수도 없어야 한다.

    로컬 개발이 항상 이 계정으로 들어가므로, 운영에서 누가 같은 주소로
    가입을 시도해 정리 로직이 인증 계정을 지워버리면 로컬 로그인이 조용히
    망가진다. 예약어로 막아 그 경로 자체를 없앤다.

    주소는 메일이 오갈 수 없는 .local 도메인이어야 한다. 예전 주소
    (test@gmail.com)는 실제 메일함이 있을 수 있는 주소였고, 비밀번호가 리포에
    평문으로 있어 운영 Firebase 에 그 계정이 생기면 누구나 들어갈 수 있었다
    (ISSUES S-1).
    """
    assert auth_mod.LOCAL_TEST_EMAIL.endswith("@pfp.local")
    assert auth_mod._is_reserved(auth_mod.LOCAL_TEST_EMAIL)
    assert auth_mod._is_reserved("  DEV@PFP.local  ")        # 공백·대소문자 무관
    assert not auth_mod._is_reserved("someone-else@gmail.com")


# ── 시드 스크립트의 거부 경로 ────────────────────────────────────────────────
#
# 전부 DB·에뮬레이터에 **닿기 전에** 거부해야 한다. 그래서 거부 조건 하나만
# 남기고 나머지는 통과하는 환경을 만든 뒤, DB 접속 함수는 "불리면 실패" 로 둔다.

@pytest.fixture
def seed(monkeypatch):
    import backend.scripts.seed_test_user as mod
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("GAE_ENV", raising=False)
    monkeypatch.setenv("FIREBASE_AUTH_EMULATOR_HOST", "127.0.0.1:9099")
    monkeypatch.setenv("TEST_USER_PASSWORD", "not-a-real-password-1")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_HOST", "localhost")
    monkeypatch.delenv("PFP_PROD_DB_HOST", raising=False)
    monkeypatch.setattr(mod, "is_available", lambda: False)
    monkeypatch.setattr(mod, "init_pool",
                        lambda *a, **k: pytest.fail("거부 전에 DB 에 접속하려 했다"))
    monkeypatch.setattr(mod, "init_firebase",
                        lambda: pytest.fail("거부 전에 Firebase 를 초기화하려 했다"))
    return mod


def test_seed_script_refuses_to_run_in_production(seed, monkeypatch):
    """이 계정은 로컬 전용이다 — 운영 DB 에 만들어지면 안 된다."""
    monkeypatch.setenv("K_SERVICE", "pfp-backend")
    assert seed.main() == 1


def test_seed_script_refuses_without_auth_emulator(seed, monkeypatch, capsys):
    """에뮬레이터가 없으면 공유 Firebase 프로젝트에 계정이 생긴다 — 그게 곧 운영 계정이다."""
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    assert seed.main() == 1
    assert "FIREBASE_AUTH_EMULATOR_HOST" in capsys.readouterr().err


def test_seed_script_refuses_without_password(seed, monkeypatch, capsys):
    """비밀번호 기본값이 코드에 없다. 어디서 받는지는 알려 준다."""
    monkeypatch.delenv("TEST_USER_PASSWORD", raising=False)
    assert seed.main() == 1
    assert "seed-test-user.sh" in capsys.readouterr().err


def test_seed_script_refuses_production_db_host_before_connecting(seed, monkeypatch, capsys):
    """설정상의 호스트가 운영이면 **연결조차** 하지 않는다 (fixture 의 init_pool 이 보증)."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@ep-prod-1.ap.aws.neon.tech/neondb")
    monkeypatch.setenv("PFP_PROD_DB_HOST", "ep-prod-1.ap.aws.neon.tech")
    assert seed.main() == 1
    assert "운영 DB" in capsys.readouterr().err


def test_seed_script_reads_production_host_from_env_file_without_connecting(seed, tmp_path):
    """backend/.env 의 CONNECTION_STRING 은 호스트를 **파싱만** 한다."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CONNECTION_STRING=postgresql://user:p%40ss@ep-x.region.aws.neon.tech:5432/neondb"
        "?sslmode=require&channel_binding=require\n", encoding="utf-8")
    hosts = seed._production_db_hosts({}, env_file=env_file)
    assert hosts == {"ep-x.region.aws.neon.tech"}


@pytest.mark.parametrize("dsn, host", [
    ("postgresql://u:p@db.example.com:5432/x?sslmode=require", "db.example.com"),
    ("postgresql://u:p@ss@word@DB.Example.com/x", "db.example.com"),      # 비밀번호에 '@'
    ("postgres://u@[::1]:5433/x", "::1"),                                  # IPv6
    ("host=127.0.0.1 port=5433 dbname=pfp_test user=u", "127.0.0.1"),      # 키=값 형
    ("", None),
])
def test_seed_script_host_parsing(seed, dsn, host):
    assert seed._host_of(dsn) == host


@pytest.mark.parametrize("value, ok", [
    ("dev", True), ('"dev"', True), ("prod", False), ('"prod"', False),
    (None, False), (True, False), ("", False),
])
def test_seed_script_dev_marker(seed, value, ok):
    """표식은 정확히 "dev" 일 때만 통과한다 — 모르는 값은 '표식 없음' 이다."""
    assert seed._db_role_is_dev(value) is ok
