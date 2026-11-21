"""
붙은 DB 가 테스트해도 되는 곳인지의 판단 — `conftest.decide_db_target`.

실제로 붙어야만 검사되는 가드는 **운영에 붙는 바로 그 순간에만** 검사된다.
그래서 판단을 순수 함수로 떼어 두고 여기서 가짜 입력으로 전부 재본다. 이 파일은
DB 없이 돈다.

허용되는 곳은 둘뿐이다:

  로컬 도커 postgres   호스트가 근거. 이름이 `pfp_*` 여야 하고 `postgres`(모든
                       창이 복제해 온 원본 템플릿)는 거절.
  Neon 개발 브랜치     표식이 근거. `site_settings.db_role = "dev"` 가 있을 때만.
                       운영에는 그 행이 없다 — 없으면 '모름' 이고 모름은 거절이다.

같은 이유로 표식 값을 읽는 `backend.db.db_role` 도 가짜 커넥션으로 잰다.
psycopg2 가 jsonb 를 풀어 준 값과 풀지 않은 JSON 원문이 같은 답을 내야 한다 —
둘이 갈리면 한쪽 드라이버 설정에서는 브랜치가 운영으로 읽혀 게이트가 전부
빨갛거나, 반대로 엉뚱한 값이 'dev' 로 읽힌다.
"""
from __future__ import annotations

import pytest

import backend.db as db
from backend.tests import conftest
from backend.tests.conftest import decide_db_target

REMOTE = "ep-quiet-branch-abc123.ap-southeast-1.aws.neon.tech"


# ── 로컬: 호스트가 근거 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "", None, "LOCALHOST"])
def test_local_project_database_is_allowed(host):
    ok, reason = decide_db_target(host, "pfp_develop", None)
    assert ok, reason


def test_local_postgres_template_is_refused():
    """다섯 창이 복제해 온 원본이다 — 여기 쓰면 이후 모든 창이 물려받는다."""
    ok, reason = decide_db_target("localhost", "postgres", None)
    assert not ok
    assert "template" in reason and "원본 템플릿" in reason


def test_local_database_outside_the_project_is_refused():
    ok, reason = decide_db_target("127.0.0.1", "someone_elses_db", None)
    assert not ok
    assert "pfp_*" in reason


def test_local_decision_does_not_need_the_marker():
    """로컬은 호스트로 이미 안전하다. 표식이 있어도 없어도 같은 답이어야 한다 —
    conftest 가 로컬에는 표식을 **나중에** 써 주므로 처음 붙을 때는 없다."""
    assert decide_db_target("localhost", "pfp_test", None)[0]
    assert decide_db_target("localhost", "pfp_test", "dev")[0]


# ── 원격: 표식이 근거 ──────────────────────────────────────────────────────────

def test_remote_with_dev_marker_is_allowed():
    ok, reason = decide_db_target(REMOTE, "neondb", "dev")
    assert ok, reason
    assert "dev" in reason


def test_remote_name_rule_does_not_apply():
    """`pfp_*` 는 로컬 창 DB 의 이름 규칙이다. 브랜치는 운영과 이름이 같다."""
    assert decide_db_target(REMOTE, "postgres", "dev")[0]


def test_remote_without_marker_is_refused_as_production():
    """운영은 표식이 없다. 없으면 '모름' 이고, 모름은 거절이다 (§1.3(c))."""
    ok, reason = decide_db_target(REMOTE, "neondb", None)
    assert not ok
    assert "production" in reason
    assert "mark_dev_db" in reason, "메시지가 조치 방법(표식 스크립트)을 알려 줘야 한다"
    assert "운영" in reason, "한국어 안내도 있어야 한다"


@pytest.mark.parametrize("marker", ["prod", "production", "", "DEV", '{"role": "dev"}'])
def test_remote_with_a_marker_other_than_dev_is_refused(marker):
    ok, reason = decide_db_target(REMOTE, "neondb", marker)
    assert not ok
    assert repr(marker) in reason, "거절 메시지에 실제 표식 값이 보여야 한다"


# ── 소켓 가드가 설정된 DB 호스트를 연다 ───────────────────────────────────────

def test_configured_db_host_prefers_database_url():
    env = {"DATABASE_URL": f"postgresql://u:p@{REMOTE.upper()}/neondb?sslmode=require",
           "DB_HOST": "localhost"}
    assert conftest._configured_db_host(env) == REMOTE


def test_configured_db_host_falls_back_to_db_host():
    assert conftest._configured_db_host({"DB_HOST": "Localhost"}) == "localhost"
    assert conftest._configured_db_host({}) == ""
    assert conftest._configured_db_host({"DATABASE_URL": "   "}) == ""


def test_socket_guard_allows_the_configured_db_host_and_localhost():
    assert conftest._LOCAL_HOSTS <= conftest._SOCKET_ALLOWED
    if conftest._DB_HOST:
        assert conftest._DB_HOST in conftest._SOCKET_ALLOWED
    # 여는 것은 설정된 호스트 하나뿐이다. 그 외 원격은 그대로 막힌다.
    assert "finance.naver.com" not in conftest._SOCKET_ALLOWED


# ── 표식 읽기: 드라이버가 jsonb 를 풀어 줬든 아니든 같은 답 ─────────────────────

class _FakeCursor:
    def __init__(self, has_table: bool, row):
        self._has_table = has_table
        self._row = row
        self._last = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._last = "regclass" if "to_regclass" in sql else "select"

    def fetchone(self):
        if self._last == "regclass":
            return (self._has_table,)
        return self._row


class _FakeConn:
    def __init__(self, has_table=True, row=None):
        self._cur = _FakeCursor(has_table, row)

    def cursor(self):
        return self._cur


@pytest.mark.parametrize("stored", ["dev", '"dev"', b'"dev"'], ids=["decoded", "json-text", "bytes"])
def test_db_role_reads_dev_however_the_driver_hands_it_over(stored):
    assert db.db_role(_FakeConn(row=(stored,))) == "dev"


def test_db_role_is_none_when_absent_but_not_when_wrong():
    assert db.db_role(_FakeConn(has_table=False)) is None
    assert db.db_role(_FakeConn(row=None)) is None
    # 문자열이 아닌 값은 '없음' 이 아니다 — 무엇이 들어 있는지 보이게 돌려준다.
    assert db.db_role(_FakeConn(row=({"role": "dev"},))) == '{"role": "dev"}'
    assert db.db_role(_FakeConn(row=("prod",))) == "prod"
