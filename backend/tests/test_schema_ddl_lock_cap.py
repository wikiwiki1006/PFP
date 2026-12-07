"""기동 DDL 이 **서비스 전체를 줄 세우지 않는가** (2026-12-08).

`_DDL` 의 ALTER TABLE 은 `IF NOT EXISTS` 여도 표의 ACCESS EXCLUSIVE 를 먼저 요청한다. 긴 트랜잭션이
그 표를 쥐고 있으면 ALTER 가 기다리고, 그 뒤에 온 **모든 조회가 ALTER 뒤에 줄을 선다** — 스케일아웃·
배포 때 인스턴스 하나가 기동하는 것만으로 전체가 멈출 수 있었다. 고친 뒤의 약속 셋을 잰다:

  ① 같은 DDL 이 이미 적용돼 있으면(해시가 같으면) DDL 을 돌리지 않는다 — 표 잠금을 하나도 안 잡는다.
  ② DDL 이 바뀌었거나 해시가 없으면 한 번 돌리고, 해시를 **같은 트랜잭션**에서 남긴다.
  ③ 돌릴 때 잠금을 못 얻으면 lock_timeout 안에 포기하고, 몇 번 다시 해 본 뒤 False + logger.error.

위쪽은 모킹(트랜잭션 순서·재시도), 아래쪽은 실DB(`live_db`) — 다른 연결이 표를 쥔 채로 잰다.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from contextlib import contextmanager

import pytest

from backend.db import schema


# ── 모킹: 트랜잭션 하나하나를 기록하는 가짜 DB ───────────────────────────────────

class _PgErr(Exception):
    def __init__(self, code: str):
        super().__init__(f"pg error {code}")
        self.pgcode = code


class _FakeDB:
    """get_conn 대역. 트랜잭션마다 실행한 문장을 남기고, 커밋될 때만 해시 기록을 반영한다."""

    def __init__(self, stored=None, ddl_failures=0, code="55P03", on_hash_read=None):
        self.stored = stored
        self.ddl_failures = ddl_failures
        self.code = code
        self.on_hash_read = on_hash_read
        self.txns: list[list[str]] = []

    @contextmanager
    def get_conn(self):
        txn: list[str] = []
        pending: dict = {}
        self.txns.append(txn)
        db = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                txn.append(sql)
                self._row = None
                if "to_regclass" in sql:
                    self._row = (True,)
                elif "#>>" in sql:
                    if db.on_hash_read:
                        db.on_hash_read(db)
                    self._row = (db.stored,) if db.stored is not None else None
                elif sql == schema._DDL:
                    if db.ddl_failures:
                        db.ddl_failures -= 1
                        raise _PgErr(db.code)
                elif sql.lstrip().startswith("INSERT INTO site_settings"):
                    pending["hash"] = json.loads(params[1])

            def fetchone(self):
                return self._row

        class _Conn:
            def cursor(self):
                return _Cur()

        try:
            yield _Conn()
        except Exception:
            txn.append("ROLLBACK")
            raise
        if "hash" in pending:
            db.stored = pending["hash"]
        txn.append("COMMIT")

    def ddl_txns(self):
        return [t for t in self.txns if schema._DDL in t]


@pytest.fixture
def fake(monkeypatch):
    def make(**kw):
        db = _FakeDB(**kw)
        monkeypatch.setattr(schema, "get_conn", db.get_conn)
        return db
    sleeps: list[float] = []
    monkeypatch.setattr(schema.time, "sleep", lambda s: sleeps.append(s))
    make.sleeps = sleeps
    return make


def test_same_hash_skips_the_ddl_and_takes_no_lock(fake):
    """① 해시가 같으면 DDL 도, 기동 직렬화 락도 없다 — 잠금 없는 조회 한 번뿐."""
    db = fake(stored=schema.ddl_hash())
    assert schema.apply_ddl() is True
    assert db.ddl_txns() == []
    flat = " ".join(s for t in db.txns for s in t)
    assert "pg_advisory" not in flat
    assert len(db.txns) == 1


def test_missing_hash_runs_the_ddl_once_with_a_lock_cap_and_records_it_in_the_same_txn(fake):
    """② 해시가 없는 DB(이 코드가 처음 배포되는 운영 포함)는 한 번 돌리고 해시를 남긴다."""
    db = fake(stored=None)
    assert schema.apply_ddl() is True
    [txn] = db.ddl_txns()
    i_timeout = next(i for i, s in enumerate(txn) if "lock_timeout" in s)
    i_lock = next(i for i, s in enumerate(txn) if "pg_advisory_xact_lock" in s)
    i_ddl = txn.index(schema._DDL)
    i_hash = next(i for i, s in enumerate(txn) if s.lstrip().startswith("INSERT INTO site_settings"))
    assert i_timeout < i_lock < i_ddl < i_hash
    assert txn[-1] == "COMMIT"
    assert db.stored == schema.ddl_hash()
    assert schema._DDL_LOCK_TIMEOUT in txn[i_timeout]


def test_a_changed_ddl_runs_again(fake, monkeypatch):
    """② DDL 을 고치면 해시가 달라져 다시 돈다."""
    old = schema.ddl_hash()
    monkeypatch.setattr(schema, "_DDL", schema._DDL + "\n-- 바뀐 DDL\n")
    assert schema.ddl_hash() != old
    db = fake(stored=old)
    assert schema.apply_ddl() is True
    assert len(db.ddl_txns()) == 1
    assert db.stored == schema.ddl_hash()


def test_lock_timeouts_are_retried_then_reported_as_not_applied(fake, caplog):
    """③ 계속 잠금을 못 얻으면 정해진 횟수만 해 보고 False — 해시는 남지 않는다(롤백)."""
    db = fake(stored="old", ddl_failures=99)
    with caplog.at_level(logging.WARNING, logger="backend.db.schema"):
        assert schema.apply_ddl() is False
    assert len(db.ddl_txns()) == len(schema._DDL_RETRY_WAITS) + 1
    assert all(t[-1] == "ROLLBACK" for t in db.ddl_txns())
    assert fake.sleeps == list(schema._DDL_RETRY_WAITS)
    assert db.stored == "old"
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors and "잠금 대기 초과" in errors[-1].getMessage()


def test_a_single_lock_timeout_is_recovered(fake):
    db = fake(stored=None, ddl_failures=1)
    assert schema.apply_ddl() is True
    assert len(db.ddl_txns()) == 2
    assert db.stored == schema.ddl_hash()


def test_a_deadlock_is_retried_like_a_lock_timeout(fake):
    db = fake(stored=None, ddl_failures=1, code="40P01")
    assert schema.apply_ddl() is True
    assert len(db.ddl_txns()) == 2


def test_other_errors_are_not_retried(fake, caplog):
    """문법 오류 같은 실패는 다시 해 봐야 같다 — 한 번에 False."""
    db = fake(stored=None, ddl_failures=99, code="42601")
    with caplog.at_level(logging.ERROR, logger="backend.db.schema"):
        assert schema.apply_ddl() is False
    assert len(db.ddl_txns()) == 1
    assert fake.sleeps == []
    assert any("스키마 초기화 오류" in r.getMessage() for r in caplog.records)


def test_an_instance_that_applied_meanwhile_spares_the_table_locks(fake):
    """동시 기동: 첫 확인에선 해시가 없었는데, 직렬화 락을 얻고 보니 앞 인스턴스가 적용했다 → DDL 없음."""
    target = schema.ddl_hash()
    reads = {"n": 0}

    def flip(db):
        reads["n"] += 1
        if reads["n"] == 2:              # 락 뒤의 재확인
            db.stored = target

    db = fake(stored=None, on_hash_read=flip)
    assert schema.apply_ddl() is True
    assert db.ddl_txns() == []
    assert any("pg_advisory_xact_lock" in s for t in db.txns for s in t)


def test_init_schema_reports_a_lock_failure_and_skips_the_rest(fake, monkeypatch):
    """init_schema 의 True/False 계약 — DDL 이 잠금 때문에 실패하면 False (기동은 main 이 이어 간다)."""
    fake(stored=None, ddl_failures=99)
    monkeypatch.setattr(schema, "is_available", lambda: True)
    ran = []
    monkeypatch.setattr(schema, "purge_kakao_accounts", lambda: ran.append("kakao") or {"users": 0})
    assert schema.init_schema() is False
    assert ran == []


# ── 실DB: 다른 연결이 표를 쥔 채로 ───────────────────────────────────────────────

@contextmanager
def _holding(table: str):
    """다른 연결이 `table` 을 읽는 중인 트랜잭션을 연다 (ACCESS SHARE) — 긴 수집·조회의 대역."""
    from backend import db
    pool = db._pool
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"LOCK TABLE {table} IN ACCESS SHARE MODE")
        yield
    finally:
        conn.rollback()
        pool.putconn(conn)


def _stored_hash_live():
    from backend.db import get_conn
    with get_conn() as conn:
        with conn.cursor() as cur:
            return schema._stored_ddl_hash(cur)


@pytest.fixture
def live_schema(live_db, monkeypatch):
    """짧은 상한으로 잰다. 끝나면 진짜 DDL 해시로 되돌린다 (공유 개발 DB)."""
    monkeypatch.setattr(schema, "_DDL_LOCK_TIMEOUT", "1s")
    monkeypatch.setattr(schema, "_DDL_RETRY_WAITS", (0.2,))
    yield
    monkeypatch.undo()                       # 테스트가 바꾼 _DDL·ddl_hash 도 여기서 원래대로
    assert schema.apply_ddl() is True


def _bump_ddl(monkeypatch) -> None:
    """이 테스트만의 DDL (주석 한 줄) — 해시가 달라진다. 되돌림은 monkeypatch 가 한다."""
    monkeypatch.setattr(schema, "_DDL", schema._DDL + f"\n-- live test {uuid.uuid4().hex}\n")


def test_live_a_held_table_does_not_stall_startup_or_readers(live_schema, monkeypatch):
    """③ 실DB: 다른 연결이 users 를 쥐고 있으면 DDL 은 lock_timeout 안에 포기하고 False 를 준다.

    그동안 뒤에 온 조회도 줄을 서긴 하지만 **lock_timeout 까지만** 선다 — 예전엔 쥔 쪽이 끝날 때까지.
    """
    from backend import db
    monkeypatch.setattr(schema, "ddl_hash", lambda: f"test-mismatch-{uuid.uuid4().hex}")
    out: dict = {}

    def run():
        t0 = time.monotonic()
        out["ok"] = schema.apply_ddl()
        out["elapsed"] = time.monotonic() - t0

    with _holding("users"):
        th = threading.Thread(target=run)
        th.start()
        time.sleep(0.4)                       # DDL 이 users 의 배타 잠금을 기다리는 중
        reader = db._pool.getconn()
        try:
            t0 = time.monotonic()
            with reader.cursor() as cur:
                cur.execute("SELECT 1 FROM users LIMIT 1")
            reader_wait = time.monotonic() - t0
        finally:
            reader.rollback()
            db._pool.putconn(reader)
        th.join(timeout=30)

    assert not th.is_alive(), "잠금을 쥔 연결 뒤에서 DDL 이 돌아오지 않는다"
    assert out["ok"] is False
    # 2번 시도 × 1s + 0.2s 대기 + 왕복 여유
    assert out["elapsed"] < 8, out
    assert reader_wait < 1 + 2.5, f"조회가 DDL 뒤에서 {reader_wait:.1f}s 줄을 섰다"
    assert not (_stored_hash_live() or "").startswith("test-mismatch-")


def test_live_same_hash_skips_even_while_a_table_is_held(live_schema, monkeypatch):
    """① 실DB: 해시가 같으면 표를 쥔 연결이 있어도 곧바로 True — ALTER 를 시도조차 안 한다."""
    _bump_ddl(monkeypatch)
    assert schema.apply_ddl() is True
    assert _stored_hash_live() == schema.ddl_hash()
    with _holding("users"):
        t0 = time.monotonic()
        assert schema.apply_ddl() is True
        assert time.monotonic() - t0 < 1.0


def test_live_a_changed_ddl_runs_again_and_records_its_hash(live_schema, monkeypatch):
    """② 실DB: DDL 이 바뀌면 다시 돌고, 새 해시가 남는다 (해시는 DDL 뒤 같은 트랜잭션이라 커밋된 증거)."""
    before = _stored_hash_live()
    _bump_ddl(monkeypatch)
    assert schema.ddl_hash() != before
    assert schema.apply_ddl() is True
    assert _stored_hash_live() == schema.ddl_hash()


def test_live_concurrent_startups_both_succeed(live_schema, monkeypatch):
    """동시 기동 둘 — 직렬화 락으로 한 줄로 서고, 둘 다 True 다.

    뒤 인스턴스는 앞이 DDL 을 끝낼 때까지 advisory lock 을 기다린다(조회를 줄 세우지 않는 대기).
    원격 개발 DB 의 DDL 왕복이 1s 를 넘을 수 있어 이 테스트만 상한을 넉넉히 둔다.
    """
    monkeypatch.setattr(schema, "_DDL_LOCK_TIMEOUT", "5s")
    monkeypatch.setattr(schema, "_DDL_RETRY_WAITS", (0.5, 1.0))
    _bump_ddl(monkeypatch)
    results: list = []
    threads = [threading.Thread(target=lambda: results.append(schema.apply_ddl())) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert results == [True, True]
    assert _stored_hash_live() == schema.ddl_hash()
