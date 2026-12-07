"""기동 DDL 이 **서비스 전체를 줄 세우지 않는가** (2026-12-08).

`_DDL` 의 ALTER TABLE 은 `IF NOT EXISTS` 여도 표의 ACCESS EXCLUSIVE 를 먼저 요청한다. 긴 트랜잭션이
그 표를 쥐고 있으면 ALTER 가 기다리고, 그 뒤에 온 **모든 조회가 ALTER 뒤에 줄을 선다** — 스케일아웃·
배포 때 인스턴스 하나가 기동하는 것만으로 전체가 멈출 수 있었다. 고친 뒤의 약속:

  ① 같은 DDL 이 이미 적용돼 있으면(해시가 같으면) DDL 을 돌리지 않는다 — 표 잠금을 하나도 안 잡는다.
  ② DDL 이 바뀌었거나 해시가 없으면 한 번 돌리고, 해시를 **같은 트랜잭션**에서 남긴다.
  ③ 돌릴 때는 표를 DDL 앞에서 짧은 상한으로 미리 잡는다 — 오래 쥐이기 쉬운 표부터, 모든 조회를 막는
     users 류는 마지막에. 못 얻으면 몇 번 다시 해 본 뒤 False + logger.error.
  ④ 기동 직렬화(advisory) 대기는 표 잠금 상한과 따로다 — 원인 로그도 따로.
  ⑤ 잠금 경합으로 끝내 못 했으면 백그라운드에서 계속 다시 해 본다.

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
    """get_conn 대역. 트랜잭션마다 실행한 문장을 남기고, 커밋될 때만 해시 기록을 반영한다.

    `fail` 은 {문장 표식: [실패 코드, ...]} — 표식이 든 문장을 실행할 때마다 목록 앞에서 하나씩 꺼내 던진다.
    표식은 'DDL', 'advisory', 'LOCK:<표>'.
    """

    def __init__(self, stored=None, fail=None, on_hash_read=None):
        self.stored = stored
        self.fail = {k: list(v) for k, v in (fail or {}).items()}
        self.on_hash_read = on_hash_read
        self.txns: list[list[str]] = []
        self.ddl_runs = 0

    def _maybe_fail(self, key):
        codes = self.fail.get(key)
        if codes:
            raise _PgErr(codes.pop(0))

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
                self._rows = []
                if sql == schema._DDL:
                    db._maybe_fail("DDL")
                    db.ddl_runs += 1
                elif "pg_advisory_xact_lock" in sql:
                    db._maybe_fail("advisory")
                elif sql.startswith("LOCK TABLE"):
                    db._maybe_fail("LOCK:" + sql.split()[2].removeprefix("public."))
                elif "FROM pg_index" in sql or "JOIN pg_index" in sql:
                    self._rows = [("reports",)]          # 지울 인덱스가 아직 있다
                elif "WITH ORDINALITY" in sql:
                    self._rows = [(t,) for t in params[0]]  # 모든 표가 있다
                elif "to_regclass('public.site_settings')" in sql:
                    self._row = (True,)
                elif "#>>" in sql:
                    if db.on_hash_read:
                        db.on_hash_read(db)
                    self._row = (db.stored,) if db.stored is not None else None
                elif sql.lstrip().startswith("INSERT INTO site_settings"):
                    pending["hash"] = json.loads(params[1])

            def fetchone(self):
                return self._row

            def fetchall(self):
                return self._rows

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
    started: list[int] = []
    monkeypatch.setattr(schema, "_start_background_retry", lambda: started.append(1) or True)
    make.started = started
    return make


def _locks(txn):
    return [s for s in txn if s.startswith("LOCK TABLE")]


def test_same_hash_skips_the_ddl_and_takes_no_lock(fake):
    """① 해시가 같으면 DDL 도, 기동 직렬화 락도, 표 잠금도 없다 — 잠금 없는 조회 한 번뿐."""
    db = fake(stored=schema.ddl_hash())
    assert schema.apply_ddl() is True
    assert db.ddl_txns() == []
    flat = " ".join(s for t in db.txns for s in t)
    assert "pg_advisory" not in flat and "LOCK TABLE" not in flat
    assert len(db.txns) == 1


def test_missing_hash_runs_the_ddl_once_and_records_it_in_the_same_txn(fake):
    """② 해시가 없는 DB(이 코드가 처음 배포되는 운영 포함)는 한 번 돌리고 해시를 남긴다.

    순서: 긴 상한 → advisory → 짧은 상한 → 해시 재확인 → 표 미리 잠금 → DDL → 해시 기록 → 커밋.
    """
    db = fake(stored=None)
    assert schema.apply_ddl() is True
    [txn] = db.ddl_txns()
    i_adv_timeout = txn.index(f"SET LOCAL lock_timeout = '{schema._ADVISORY_WAIT}'")
    i_lock = next(i for i, s in enumerate(txn) if "pg_advisory_xact_lock" in s)
    i_tbl_timeout = txn.index(f"SET LOCAL lock_timeout = '{schema._TABLE_LOCK_TIMEOUT}'")
    i_recheck = next(i for i, s in enumerate(txn) if "#>>" in s)
    i_first_lock = next(i for i, s in enumerate(txn) if s.startswith("LOCK TABLE"))
    i_last_lock = max(i for i, s in enumerate(txn) if s.startswith("LOCK TABLE"))
    i_ddl = txn.index(schema._DDL)
    i_hash = next(i for i, s in enumerate(txn) if s.lstrip().startswith("INSERT INTO site_settings"))
    assert i_adv_timeout < i_lock < i_tbl_timeout < i_recheck < i_first_lock <= i_last_lock < i_ddl < i_hash
    assert txn[-1] == "COMMIT"
    assert db.stored == schema.ddl_hash()
    assert db.ddl_runs == 1


def test_tables_are_locked_hot_first_and_reader_blocking_tables_last(fake):
    """③ 수집기·실시간가가 오래 쥐는 표를 먼저, 모든 조회를 막는 표는 마지막에 — 같은 표를 두 번 잡지 않는다."""
    db = fake(stored=None)
    assert schema.apply_ddl() is True
    [txn] = db.ddl_txns()
    locks = [(s.split()[2].removeprefix("public."), s.split(" IN ")[1].removesuffix(" MODE"))
             for s in _locks(txn)]
    names = [t for t, _ in locks]
    assert names[:2] == ["market_prices", "market_snapshot"]
    assert names[-4:] == ["users", "holdings", "trade_log", "reports"]
    assert len(names) == len(set(names))
    modes = dict(locks)
    for t in ("market_prices", "market_snapshot", "users", "holdings", "trade_log", "reports"):
        assert modes[t] == "ACCESS EXCLUSIVE", t
    for t in ("jobs", "analysis_cache", "anon_rate_limit"):
        assert modes[t] == "SHARE", t       # 인덱스만 만드는 표 — 조회는 막지 않는다


def test_the_lock_plan_reads_every_table_the_ddl_alters():
    """`_DDL` 의 ALTER TABLE 대상은 전부 배타로 미리 잡는다 — 하나라도 빠지면 그 표를 쥔 채 기다린다."""
    exclusive, share, drop_indexes = schema._ddl_lock_plan(schema._DDL)
    for t in ("users", "holdings", "trade_log", "reports", "market_prices", "market_snapshot"):
        assert t in exclusive, t
    assert not set(exclusive) & set(share)
    assert "idx_reports_shared_filename" in drop_indexes
    # 주석 속 문장으로 표를 더 잡지 않는다
    ex2, _, _ = schema._ddl_lock_plan("-- ALTER TABLE ghost ADD COLUMN x INT;\nALTER TABLE users ADD COLUMN y INT;")
    assert ex2 == ["users"]


def test_a_changed_ddl_runs_again(fake, monkeypatch):
    """② DDL 을 고치면 해시가 달라져 다시 돈다."""
    old = schema.ddl_hash()
    monkeypatch.setattr(schema, "_DDL", schema._DDL + "\n-- 바뀐 DDL\n")
    assert schema.ddl_hash() != old
    db = fake(stored=old)
    assert schema.apply_ddl() is True
    assert db.ddl_runs == 1
    assert db.stored == schema.ddl_hash()


def test_a_held_hot_table_gives_up_before_locking_anything_else(fake, caplog):
    """③ 수집기가 market_prices 를 쥐고 있으면 그 표에서 바로 포기한다 — 다른 표는 하나도 쥐지 않은 채.

    정해진 횟수만 해 보고 False, 해시는 그대로, error 로그는 막힌 표 이름을 말한다.
    """
    db = fake(stored="old", fail={"LOCK:market_prices": ["55P03"] * 99})
    with caplog.at_level(logging.WARNING, logger="backend.db.schema"):
        assert schema.apply_ddl() is False
    attempts = [t for t in db.txns if any("pg_advisory_xact_lock" in s for s in t)]
    assert len(attempts) == len(schema._DDL_RETRY_WAITS) + 1
    for t in attempts:
        assert _locks(t) == ["LOCK TABLE public.market_prices IN ACCESS EXCLUSIVE MODE"]
        assert t[-1] == "ROLLBACK"
    assert db.ddl_runs == 0
    assert fake.sleeps == list(schema._DDL_RETRY_WAITS)
    assert db.stored == "old"
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors and "표 잠금 대기 초과 (market_prices" in errors[-1].getMessage()


def test_a_single_lock_timeout_is_recovered(fake):
    db = fake(stored=None, fail={"LOCK:users": ["55P03"]})
    assert schema.apply_ddl() is True
    assert db.ddl_runs == 1
    assert db.stored == schema.ddl_hash()
    assert fake.sleeps == [schema._DDL_RETRY_WAITS[0]]


def test_a_deadlock_is_retried_like_a_lock_timeout(fake):
    db = fake(stored=None, fail={"DDL": ["40P01"]})
    assert schema.apply_ddl() is True
    assert len(db.ddl_txns()) == 2
    assert db.ddl_runs == 1


def test_a_lock_wait_inside_the_ddl_says_a_table_was_missed(fake, caplog):
    """표를 다 잡은 뒤의 DDL 이 잠금을 기다렸다면 미리 잡는 목록이 빠뜨린 표가 있다 — 그렇게 말한다."""
    fake(stored=None, fail={"DDL": ["55P03"] * 99})
    with caplog.at_level(logging.ERROR, logger="backend.db.schema"):
        assert schema.apply_ddl() is False
    assert any("DDL 실행 중 잠금 대기 초과" in r.getMessage() for r in caplog.records)


def test_waiting_for_another_instance_is_not_reported_as_a_table_lock(fake, caplog):
    """④ advisory 대기 초과는 표 잠금과 원인이 다르다 — 운영자가 엉뚱한 표를 쫓지 않게 로그를 가른다.

    기동 안에서 또 기다리지 않는다(기동이 상한 × 시도 수만큼 늘어난다) — 백그라운드 재시도로 넘긴다.
    """
    db = fake(stored=None, fail={"advisory": ["55P03"] * 99})
    with caplog.at_level(logging.WARNING, logger="backend.db.schema"):
        assert schema._apply_ddl_outcome() == schema._BUSY
    assert db.ddl_runs == 0
    assert not any(_locks(t) for t in db.txns)
    assert fake.sleeps == []
    assert sum("pg_advisory_xact_lock" in s for t in db.txns for s in t) == 1
    msgs = [r.getMessage() for r in caplog.records]
    assert any("기동 직렬화 락 대기 초과" in m for m in msgs)
    assert not any("표 잠금 대기 초과" in m for m in msgs)


def test_the_advisory_wait_has_its_own_longer_cap():
    """④ advisory 대기는 표를 쥐지 않은 대기라 표 잠금 상한보다 길다."""
    def ms(v: str) -> float:
        return float(v[:-2]) if v.endswith("ms") else float(v[:-1]) * 1000
    assert ms(schema._ADVISORY_WAIT) > 10 * ms(schema._TABLE_LOCK_TIMEOUT)
    assert ms(schema._TABLE_LOCK_TIMEOUT) <= 500


def test_other_errors_are_not_retried(fake, caplog):
    """문법 오류 같은 실패는 다시 해 봐야 같다 — 한 번에 False."""
    db = fake(stored=None, fail={"DDL": ["42601"] * 99})
    with caplog.at_level(logging.ERROR, logger="backend.db.schema"):
        assert schema.apply_ddl() is False
    assert len(db.ddl_txns()) == 1
    assert fake.sleeps == []
    assert any("스키마 초기화 오류" in r.getMessage() for r in caplog.records)


def test_an_instance_that_applied_meanwhile_spares_the_table_locks(fake):
    """동시 기동: 첫 확인에선 해시가 없었는데, 직렬화 락을 얻고 보니 앞 인스턴스가 적용했다 → 표 잠금·DDL 없음."""
    target = schema.ddl_hash()
    reads = {"n": 0}

    def flip(db):
        reads["n"] += 1
        if reads["n"] == 2:              # 락 뒤의 재확인
            db.stored = target

    db = fake(stored=None, on_hash_read=flip)
    assert schema.apply_ddl() is True
    assert db.ddl_runs == 0
    assert not any(_locks(t) for t in db.txns)
    assert any("pg_advisory_xact_lock" in s for t in db.txns for s in t)


def test_init_schema_reports_a_lock_failure_skips_the_rest_and_keeps_trying(fake, monkeypatch):
    """init_schema 의 True/False 계약 — 잠금 때문에 실패하면 False, 정리는 건너뛰고 ⑤ 백그라운드 재시도."""
    fake(stored=None, fail={"LOCK:users": ["55P03"] * 99})
    monkeypatch.setattr(schema, "is_available", lambda: True)
    ran = []
    monkeypatch.setattr(schema, "purge_kakao_accounts", lambda: ran.append("kakao") or {"users": 0})
    assert schema.init_schema() is False
    assert ran == []
    assert fake.started == [1]


def test_init_schema_does_not_keep_retrying_a_non_lock_failure(fake, monkeypatch):
    """문법 오류는 다시 해 봐야 같다 — 백그라운드 재시도도 띄우지 않는다."""
    fake(stored=None, fail={"DDL": ["42601"] * 99})
    monkeypatch.setattr(schema, "is_available", lambda: True)
    assert schema.init_schema() is False
    assert fake.started == []


def test_background_retry_applies_later_and_runs_the_remaining_steps(fake, monkeypatch, caplog):
    """⑤ 기동 때 못 했어도 백그라운드가 간격을 늘려 다시 해 보고, 맞추면 나머지 정리까지 돈다."""
    db = fake(stored=None, fail={"LOCK:market_prices": ["55P03"] * (len(schema._DDL_RETRY_WAITS) + 1)})
    avail = iter([False, True, True])
    monkeypatch.setattr(schema, "is_available", lambda: next(avail))
    after = []
    monkeypatch.setattr(schema, "init_schema", lambda: after.append(1) or True)
    with caplog.at_level(logging.WARNING, logger="backend.db.schema"):
        assert schema._background_retry_loop() is True
    # 1번째: DB 끊김 → 건너뜀, 2번째: 잠금 경합으로 포기, 3번째: 성공
    bg = schema._BACKGROUND_RETRY_WAITS
    assert [s for s in fake.sleeps if s in bg][:3] == [bg[0], bg[1], bg[2]]
    assert db.ddl_runs == 1 and db.stored == schema.ddl_hash()
    assert after == [1]
    assert any("백그라운드 재시도 3번째" in r.getMessage() for r in caplog.records)


def test_background_retry_stops_on_a_non_lock_failure(fake, monkeypatch):
    fake(stored=None, fail={"DDL": ["42601"]})
    monkeypatch.setattr(schema, "is_available", lambda: True)
    monkeypatch.setattr(schema, "init_schema", lambda: pytest.fail("적용 안 됐는데 정리를 돌렸다"))
    assert schema._background_retry_loop() is False


def test_background_retry_stops_when_another_instance_applied(fake, monkeypatch):
    """해시가 같아지면(다른 인스턴스가 적용) 표 잠금 없이 끝난다."""
    db = fake(stored=schema.ddl_hash())
    monkeypatch.setattr(schema, "is_available", lambda: True)
    monkeypatch.setattr(schema, "init_schema", lambda: True)
    assert schema._background_retry_loop() is True
    assert db.ddl_runs == 0 and not any(_locks(t) for t in db.txns)


def test_only_one_background_retry_thread_runs(monkeypatch):
    release = threading.Event()
    calls = []
    monkeypatch.setattr(schema, "_background_retry_loop", lambda: calls.append(1) or release.wait(5))
    monkeypatch.setattr(schema, "_retry_thread", None)
    try:
        assert schema._start_background_retry() is True
        assert schema._start_background_retry() is False
    finally:
        release.set()
        schema._retry_thread.join(5)
    assert calls == [1]


# ── 실DB: 다른 연결이 표를 쥔 채로 ───────────────────────────────────────────────

_TEST_SIDE_LOCK_TIMEOUT = "15s"


@contextmanager
def _holding(table: str, mode: str = "ACCESS SHARE"):
    """다른 연결이 `table` 을 쥔 트랜잭션을 연다 — 긴 수집(ROW EXCLUSIVE)·조회(ACCESS SHARE)의 대역."""
    from backend import db
    pool = db._pool
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            # 공유 개발 DB 에서 다른 창의 DDL 뒤에 무한히 서지 않게 (테스트 쪽 대기에도 상한).
            cur.execute(f"SET LOCAL lock_timeout = '{_TEST_SIDE_LOCK_TIMEOUT}'")
            cur.execute(f"LOCK TABLE {table} IN {mode} MODE")
        yield
    finally:
        conn.rollback()
        pool.putconn(conn)


def _stored_hash_live():
    from backend.db import get_conn
    with get_conn() as conn:
        with conn.cursor() as cur:
            return schema._stored_ddl_hash(cur)


def _restore_hash_live(value) -> None:
    from backend.db import get_conn
    with get_conn() as conn:
        with conn.cursor() as cur:
            if value is None:
                cur.execute("DELETE FROM site_settings WHERE key = %s", (schema.SCHEMA_HASH_KEY,))
            else:
                cur.execute(
                    "INSERT INTO site_settings (key, value, updated_by, updated_at) "
                    "VALUES (%s, %s::jsonb, 'test', NOW()) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()",
                    (schema.SCHEMA_HASH_KEY, json.dumps(value)),
                )


@pytest.fixture
def live_schema(live_db, monkeypatch):
    """끝나면 시작 때의 해시 값을 그대로 되써 둔다 — 공유 개발 DB 에 진짜 DDL 을 다시 돌리지 않는다(다른
    창이 표를 쥐고 있으면 teardown 이 흔들린다). 테스트가 돌리는 DDL 은 주석 한 줄만 다른 같은 DDL 이라
    스키마는 그대로다.

    기본 상한은 **넉넉하게** 둔다 — 공유 개발 DB 에서는 다른 창 테스트의 쓰기 트랜잭션이 holdings·
    trade_log 를 수시로 쥔다(실측). 해시·직렬화를 재는 검사가 그 경합에 흔들리면 안 된다. 상한 자체를
    재는 검사는 따로 짧게 건다."""
    before = _stored_hash_live()
    monkeypatch.setattr(schema, "_TABLE_LOCK_TIMEOUT", "2s")
    monkeypatch.setattr(schema, "_DDL_RETRY_WAITS", (0.5, 1.0, 2.0, 4.0))
    yield
    _restore_hash_live(before)


def _bump_ddl(monkeypatch) -> None:
    """이 테스트만의 DDL (주석 한 줄) — 해시가 달라진다. 되돌림은 monkeypatch 가 한다."""
    monkeypatch.setattr(schema, "_DDL", schema._DDL + f"\n-- live test {uuid.uuid4().hex}\n")


def _run_and_watch_locks(held: str, held_mode: str, monkeypatch) -> tuple[dict, list]:
    """`held` 를 다른 연결이 쥔 채로 apply_ddl 을 돌리며, DDL 연결이 **무엇을 쥔 채 무엇을 기다리는지**
    pg_locks 로 50ms 마다 찍는다. 표본: (시각, 기다리는 표, {쥔 표: 모드}).

    '그동안 users 조회가 얼마나 기다렸나' 를 직접 재지 않는 이유: 공유 개발 DB 에서는 다른 창의 conftest
    가 lock_timeout 없는 raw `_DDL` 을 돌리며 users 를 쥔 채 우리가 쥔 표를 기다리는 일이 생긴다 — 그러면
    조회 대기는 우리 코드와 무관하게 늘고, 우리 쪽 조회가 그걸 기다리면 클라이언트 쪽 순환이 생겨 멈춘다
    (실측 2026-12-08, 5분 뒤 연결이 끊겼다). DDL 연결이 users 를 쥐었는지는 그 소음과 무관하게 정확하다 —
    쥐지 않았으면 우리 때문에 users 조회가 기다릴 수 없다.
    """
    from backend import db
    monkeypatch.setattr(schema, "ddl_hash", lambda: f"test-mismatch-{uuid.uuid4().hex}")
    out: dict = {}

    def run():
        t0 = time.monotonic()
        out["ok"] = schema.apply_ddl()
        out["elapsed"] = time.monotonic() - t0

    samples: list = []
    with _holding(held, held_mode):
        th = threading.Thread(target=run)
        th.start()
        watcher = db._pool.getconn()
        try:
            while th.is_alive():
                with watcher.cursor() as cur:
                    # 이 코드만 `LOCK TABLE public.…` 을 쓴다 — 다른 창의 raw _DDL 과 섞이지 않는다.
                    cur.execute(
                        "SELECT a.pid, a.query FROM pg_stat_activity a "
                        "WHERE a.datname = current_database() AND a.wait_event_type = 'Lock' "
                        "AND a.query LIKE 'LOCK TABLE public.%%'"
                    )
                    for pid, query in cur.fetchall():
                        waiting_on = query.split()[2].removeprefix("public.")
                        cur.execute(
                            "SELECT c.relname, l.mode FROM pg_locks l JOIN pg_class c ON c.oid = l.relation "
                            "WHERE l.pid = %s AND l.granted",
                            (pid,),
                        )
                        samples.append((time.monotonic(), waiting_on, {r: m for r, m in cur.fetchall()}))
                watcher.rollback()
                time.sleep(0.05)
        finally:
            watcher.rollback()
            db._pool.putconn(watcher)
        th.join(timeout=30)
    assert not th.is_alive(), "잠금을 쥔 연결 뒤에서 DDL 이 돌아오지 않는다"
    return out, samples


def _planned_tables() -> set[str]:
    exclusive, share, _ = schema._ddl_lock_plan(schema._DDL)
    return set(exclusive) | set(share)


def test_live_a_held_hot_table_is_waited_on_while_holding_nothing(live_schema, monkeypatch):
    """③ 실DB: 수집기가 market_prices 에 쓰는 중이면(ROW EXCLUSIVE) DDL 은 **다른 표를 하나도 쥐지 않은 채**
    그 표를 기다리다 상한에서 포기한다 — 그동안 로그인(users)·포트폴리오 조회는 우리 때문에 기다리지 않는다.

    예전 구현은 users·holdings·trade_log·reports 를 배타로 쥔 채 market_prices 를 기다렸다(리뷰 2026-12-08).
    """
    monkeypatch.setattr(schema, "_TABLE_LOCK_TIMEOUT", "1500ms")
    monkeypatch.setattr(schema, "_DDL_RETRY_WAITS", (0.2,))
    out, samples = _run_and_watch_locks("market_prices", "ROW EXCLUSIVE", monkeypatch)
    assert out["ok"] is False
    assert out["elapsed"] < 10, out
    waits = [held for _, on, held in samples if on == "market_prices"]
    assert waits, f"DDL 이 market_prices 를 기다리는 순간을 못 잡았다: {samples}"
    for held in waits:
        assert not set(held) & _planned_tables(), f"market_prices 를 기다리며 다른 표를 쥐었다: {held}"
    assert not any(on != "market_prices" for _, on, _ in samples), samples
    assert not (_stored_hash_live() or "").startswith("test-mismatch-")


def test_live_a_held_late_table_is_waited_on_for_one_cap_only(live_schema, monkeypatch):
    """③ 실DB: 맨 뒤에 잡는 reports 를 누가 쥐고 있으면 DDL 은 users 를 쥔 채 기다리지만 — 그 대기는
    표 하나의 상한까지만이고, 시도 사이에는 전부 놓는다(롤백). 조회가 줄 서는 시간은 시도마다 상한 하나다."""
    monkeypatch.setattr(schema, "_TABLE_LOCK_TIMEOUT", "1000ms")
    monkeypatch.setattr(schema, "_DDL_RETRY_WAITS", (1.5,))   # 시도 사이 쉼 > 묶음 기준 1s — 두 시도의 대기가 한 묶음으로 붙지 않게
    out, samples = _run_and_watch_locks("reports", "ACCESS SHARE", monkeypatch)
    assert out["ok"] is False
    waits = [(t, held) for t, on, held in samples if on == "reports"]
    assert waits, f"DDL 이 reports 를 기다리는 순간을 못 잡았다: {samples}"
    assert any(held.get("users") == "AccessExclusiveLock" for _, held in waits), waits
    # 한 번의 연속 대기(표본 간격이 1s 미만인 묶음 — 원격 DB 라 표본 간격이 수백 ms)는 상한 1s 를 넘지 않는다. 시도 사이
    # (1.5s 휴식 + 다음 시도의 앞 표 잠금 왕복)에는 전부 놓으므로 묶음이 끊긴다. 예전 구현은 쥔 쪽이 놓을 때까지 한 묶음으로 기다렸다.
    runs: list[list[float]] = []
    for t, _ in waits:
        if runs and t - runs[-1][-1] < 1.0:
            runs[-1].append(t)
        else:
            runs.append([t])
    longest = max(r[-1] - r[0] for r in runs)
    assert longest <= 1.0 + 0.2, f"reports 를 한 번에 {longest:.2f}s 기다렸다 (상한 1s)"
    assert len(runs) == 2, f"시도마다 한 번씩 기다려야 한다: {len(runs)}"
    # 전체도 유한하다 (원격 DB 왕복이 시도마다 스무 번 남짓 — 여유를 둔다).
    assert out["elapsed"] < 15, out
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


def test_live_concurrent_startups_run_the_ddl_exactly_once(live_schema, monkeypatch):
    """동시 기동 둘 — 직렬화 락으로 한 줄로 서고, 둘 다 True, **DDL 은 한 번만** 돈다.

    뒤 인스턴스는 advisory lock 을 기다리다(표를 쥐지 않은 대기) 해시를 다시 보고 건너뛴다.
    이 검사는 상한이 아니라 직렬화를 잰다 — 공유 개발 DB 에서 다른 창 테스트가 holdings 등을 쥐는 것에
    흔들리지 않게 표 잠금 상한과 재시도를 넉넉히 둔다.
    """
    monkeypatch.setattr(schema, "_TABLE_LOCK_TIMEOUT", "2s")
    monkeypatch.setattr(schema, "_DDL_RETRY_WAITS", (0.5, 1.0, 2.0, 4.0))
    _bump_ddl(monkeypatch)
    runs: list[int] = []
    real_run = schema._run_ddl

    def counting(cur):
        runs.append(1)
        real_run(cur)

    monkeypatch.setattr(schema, "_run_ddl", counting)
    results: list = []
    threads = [threading.Thread(target=lambda: results.append(schema.apply_ddl())) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert results == [True, True]
    assert runs == [1]
    assert _stored_hash_live() == schema.ddl_hash()
