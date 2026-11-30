"""
커넥션 풀은 반납된 커넥션을 몇 개까지 열어 두는가 (backend/db/__init__.py, 2026-11-30).

psycopg2 의 풀은 minconn 을 '반납 때 남겨 두는 상한' 으로도 쓴다 — minconn=2 라 동시에 셋 이상을
쓰면 넘는 만큼을 닫고, 다음 요청이 Neon pooler 에 TLS 연결을 새로 맺었다 (리뷰 실측: 뉴스 한 번에
새 연결 65개, DB 적중만으로 5.1초 → minconn 16 에서 8개·0.9초). 이제 기동 때는 2개만 열고, 반납된
것은 DB_POOL_KEEP_IDLE(기본 8)개까지 남긴다. 남긴 것이 오래 쉬다 죽어 있어도 get_conn 이 그것만
버리고 다음 것을 쓴다 (유휴가 많아진 만큼, 죽은 유휴 셋이 풀 재초기화 + 요청 실패가 되지 않게).

DB 없이 — 풀 클래스는 진짜 psycopg2 것을 쓰고 연결만 가짜로 바꾼다.
"""
from __future__ import annotations

from types import SimpleNamespace

import psycopg2
import psycopg2.extensions as ext
import pytest
from psycopg2.pool import ThreadedConnectionPool

from backend import db


class _Cur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if self.conn.dead:
            raise psycopg2.OperationalError("server closed the connection unexpectedly")


class _Conn:
    def __init__(self, dead=False):
        self.closed = 0
        self.dead = dead
        self.autocommit = False
        self.info = SimpleNamespace(transaction_status=ext.TRANSACTION_STATUS_IDLE)

    def cursor(self, *a, **k):
        return _Cur(self)

    def close(self):
        self.closed = 1

    def commit(self):
        pass

    def rollback(self):
        pass


class _FakePool(ThreadedConnectionPool):
    opened = 0

    def _connect(self, key=None):
        type(self).opened += 1
        conn = _Conn()
        if key is not None:
            self._used[key] = conn
            self._rused[id(conn)] = key
        else:
            self._pool.append(conn)
        return conn


@pytest.fixture
def fake_pool_class(monkeypatch):
    _FakePool.opened = 0
    monkeypatch.setattr(db, "ThreadedConnectionPool", _FakePool)
    monkeypatch.setattr(db, "_pool", db._pool)          # 끝나면 원래 풀로 되돌린다
    monkeypatch.delenv("DB_POOL_KEEP_IDLE", raising=False)
    return _FakePool


def test_returned_connections_are_kept_up_to_keep_idle(fake_pool_class):
    assert db.init_pool() is True
    pool = db._pool
    assert fake_pool_class.opened == 2                     # 기동 때는 여전히 둘만 연다
    conns = [pool.getconn() for _ in range(10)]
    for c in conns:
        pool.putconn(c)
    assert len(pool._pool) == 8, "반납된 커넥션을 minconn(2) 넘게 닫았다"
    assert sum(1 for c in conns if c.closed) == 2
    # 다음 8개 동시 사용은 새 연결 없이 끝난다
    before = fake_pool_class.opened
    again = [pool.getconn() for _ in range(8)]
    for c in again:
        pool.putconn(c)
    assert fake_pool_class.opened == before


@pytest.mark.parametrize("env,maxconn,want", [("3", None, 3), ("50", 10, 10), ("1", None, 2), ("x", None, 8)])
def test_keep_idle_is_env_configurable_and_clamped(fake_pool_class, monkeypatch, env, maxconn, want):
    monkeypatch.setenv("DB_POOL_KEEP_IDLE", env)
    assert db.init_pool(maxconn=maxconn) is True
    assert db._pool.minconn == want


def test_scripts_small_pools_stay_small(fake_pool_class):
    assert db.init_pool(minconn=1, maxconn=2) is True       # mark_dev_db 의 풀
    assert db._pool.minconn == 2 and db._pool.maxconn == 2


def test_dead_idle_connections_are_skipped_not_a_pool_reset(fake_pool_class, monkeypatch):
    """유휴 8개 중 넷이 쉬는 동안 끊겼다. 예전 루프는 시도 3번을 그 넷에 써 버리고 풀 재초기화 +
    그 요청 실패였다 (유휴가 2개이던 때는 세 번째에 새 커넥션에 닿아 드러나지 않았다)."""
    assert db.init_pool() is True
    pool = db._pool
    pool._pool[:] = [_Conn(dead=True) for _ in range(4)]
    resets = []
    monkeypatch.setattr(db, "_try_reinit_pool", lambda: resets.append(1) or True)
    with db.get_conn() as conn:
        assert not conn.dead
    assert resets == []
    assert len(pool._pool) == 1                            # 죽은 넷은 버렸고 산 하나가 돌아왔다


def test_a_really_dead_db_still_resets_the_pool(fake_pool_class, monkeypatch):
    """죽은 유휴를 건너뛰는 것은 남겨 둔 수만큼이다 — 새 커넥션도 안 되면 예전처럼 재초기화한다."""
    assert db.init_pool() is True
    pool = db._pool
    pool._pool[:] = [_Conn(dead=True) for _ in range(3)]

    def no_connect(self, key=None):
        raise psycopg2.OperationalError("could not connect")

    monkeypatch.setattr(_FakePool, "_connect", no_connect)
    resets = []
    monkeypatch.setattr(db, "_try_reinit_pool", lambda: resets.append(1) or False)
    with pytest.raises(psycopg2.OperationalError):
        with db.get_conn():
            pass
    assert resets == [1]


# ── 검증 2026-11-30: 유휴 8개의 부작용 둘 ─────────────────────────────────────────

def test_write_lock_skips_dead_idle_connections(fake_pool_class):
    """user_write_lock 은 pool.getconn() 을 바로 썼다 — 쉬는 동안 끊긴 유휴 커넥션을 받으면 락 문장이
    실패해 503 이었고, 유휴가 8개라 연속 8번이었다 (실측 keep=2 → 2번, keep=8 → 8번). 이제 get_conn 과
    같은 검증된 꺼내기를 지나 첫 요청이 성공한다."""
    from backend.db.portfolio_repo import user_write_lock
    assert db.init_pool() is True
    pool = db._pool
    pool._pool[:] = [_Conn(dead=True) for _ in range(8)]
    with user_write_lock("uid-deadidle"):
        assert db.ambient_connection() is not None
        assert not db.ambient_connection().dead
    assert db.ambient_connection() is None
    assert all(c.closed for c in pool._pool if c.dead) and not any(c.dead for c in pool._pool)


def test_fresh_connections_failing_ping_are_not_counted_as_dead_idle(fake_pool_class, monkeypatch):
    """'연결은 되는데 문장이 다 실패하는' 장애. 건너뛸 예산을 minconn(8)으로 셌더니 새로 연 커넥션의
    ping 실패까지 '죽은 유휴' 로 버려 요청 하나가 새 연결을 9개 열었다 (예전 3개). 건너뛰는 것은 유휴에서
    꺼낸 것뿐이다 — 유휴 둘을 버리고 나면 새 연결은 시도 횟수(3)만큼만."""

    def dead_connect(self, key=None):
        type(self).opened += 1
        conn = _Conn(dead=True)
        if key is not None:
            self._used[key] = conn
            self._rused[id(conn)] = key
        else:
            self._pool.append(conn)
        return conn

    assert db.init_pool() is True
    pool = db._pool
    pool._pool[:] = [_Conn(dead=True) for _ in range(2)]
    monkeypatch.setattr(_FakePool, "_connect", dead_connect)
    monkeypatch.setattr(db, "_try_reinit_pool", lambda: False)
    _FakePool.opened = 0
    with pytest.raises(psycopg2.OperationalError):
        with db.get_conn():
            pass
    assert _FakePool.opened == 3, _FakePool.opened
