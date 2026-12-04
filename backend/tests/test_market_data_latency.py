"""
시장 데이터·DB 경로의 지연 줄이기 (2026-12-04) — **값은 그대로, 기다림만 줄었는가.**

  · live_quotes._poll_fmp  종목당 FMP quote 를 차례로 기다리던 것을 함께 묻는다. 첫 종목은 혼자
                           묻는다(키가 틀리면 한 번만 묻고 멈춘다). 429 소진 뒤 아직 시작 안 한 종목은 묻지 않는다.
  · live_quotes.poll_quotes  출처가 다른 묶음(FMP · 야후)을 함께 돌린다.
  · live_quotes.last_stored_dates  종목마다 키의 끝 한 칸만 읽는다 — 예전 GROUP BY 와 결과가 같다 (실DB).
  · db.checkout  몇 초 전에 정상 반납된 커넥션은 ping 을 건너뛴다. 오래 쉰 것·예외로 끝난 것은 ping 한다.
  · schema  market_prices 의 중복 인덱스는 `_DDL` 에서 빠지고 기동 때 지운다.
  · routers/auth 로그인 수단  공용 캐시를 거친다 — 실패는 값으로 남기지 않는다.
"""
from __future__ import annotations

import inspect
import threading
import time
from types import SimpleNamespace
from unittest import mock

import psycopg2
import psycopg2.extensions as ext
import pytest
from psycopg2.pool import ThreadedConnectionPool

from backend import db
from backend.services import fmp
from backend.services import live_quotes as lq

_Q = {"price": 10.0, "previousClose": 9.0, "change": 1.0, "changePercentage": 11.1,
      "volume": 100, "dayLow": 9.5, "dayHigh": 10.5}


@pytest.fixture
def fmp_on(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test")
    monkeypatch.setattr(fmp, "get", mock.Mock(side_effect=AssertionError("unmocked fmp.get")))
    return monkeypatch


# ── FMP 시세: 함께 묻는다 ─────────────────────────────────────────────────────

def test_fmp_quotes_overlap_their_waits(fmp_on):
    """5종목 × 0.3초 — 차례로면 1.5초, 함께면 첫 종목 + 나머지 한 번 ≈ 0.6초."""
    def slow(sym):
        time.sleep(0.3)
        return dict(_Q, price=float(len(sym)))

    fmp_on.setattr(fmp, "quote", slow)
    tickers = ["AAPL", "MSFT", "NVDA", "AMZN", "META"]
    t = time.perf_counter()
    out = lq._poll_fmp(tickers)
    took = time.perf_counter() - t
    assert list(out) == tickers                       # 순서·내용은 그대로
    assert all(out[s]["price"] == float(len(s)) for s in tickers)
    assert took < 1.1, f"아직 차례로 기다린다: {took:.2f}s"


def test_rate_limit_exhaustion_stops_unstarted_tickers(fmp_on, caplog):
    """429 가 소진되면 남은 종목은 묻지 않는다 — 이미 받은 것은 남는다."""
    fmp_on.setattr(fmp, "_PER_SECOND", 1)             # 일꾼 하나 — 순서가 정해진다
    fmp_on.setattr(lq, "_fmp_pool", None)
    asked: list[str] = []

    def q(sym):
        asked.append(sym)
        if sym == "B":
            raise fmp.FMPRateLimited("429")
        return dict(_Q)

    fmp_on.setattr(fmp, "quote", q)
    try:
        out = lq._poll_fmp(["A", "B", "C", "D"])
    finally:
        pool = lq._fmp_pool
        lq._fmp_pool = None
        if pool is not None:
            pool.shutdown(wait=True)
    assert set(out) == {"A"}
    assert asked == ["A", "B"], f"429 뒤에도 물었다: {asked}"
    assert any("FMP 시세 중단" in r.getMessage() and "3종목" in r.getMessage() for r in caplog.records), caplog.text


def test_sources_are_polled_together(fmp_on):
    """FMP 묶음과 야후 묶음은 서로 기다리지 않는다. 결과는 둘 다 담긴다."""
    def f(tickers):
        time.sleep(0.4)
        return {t: {"price": 1.0} for t in tickers}

    def y(tickers, batch_size=200, interval="1m"):
        time.sleep(0.4)
        return {t: {"price": 2.0} for t in tickers}

    fmp_on.setattr(lq, "_poll_fmp", f)
    fmp_on.setattr(lq, "_poll_yf", y)
    t = time.perf_counter()
    out = lq.poll_quotes(["AAPL", "005930.KS"])
    took = time.perf_counter() - t
    assert out == {"AAPL": {"price": 1.0}, "005930.KS": {"price": 2.0}}
    assert took < 0.75, f"묶음을 차례로 돌았다: {took:.2f}s"


# ── 마지막 저장일: 예전 질의와 같은 답 (실DB) ──────────────────────────────────

def test_last_stored_dates_matches_group_by(live_db):
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT ticker FROM market_prices "
                        "WHERE price_date >= current_date - 20 ORDER BY ticker LIMIT 40")
            tickers = [r[0] for r in cur.fetchall()]
            assert tickers, "개발 DB 에 최근 일봉이 없다"
            probe = tickers + [tickers[0], "NO-SUCH-TICKER.X"]       # 중복·없는 종목
            cur.execute("SELECT ticker, MAX(price_date) FROM market_prices "
                        "WHERE ticker = ANY(%s) GROUP BY ticker", (probe,))
            want = {r[0]: r[1] for r in cur.fetchall()}
    assert lq.last_stored_dates(probe) == want


# ── 커넥션 꺼내기: 방금 쓴 것은 ping 을 건너뛴다 ───────────────────────────────

class _Cur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.sql.append(sql)
        if self.conn.dead:
            raise psycopg2.OperationalError("server closed the connection unexpectedly")


class _Conn:
    def __init__(self):
        self.closed = 0
        self.dead = False
        self.autocommit = False
        self.sql: list[str] = []
        self.info = SimpleNamespace(transaction_status=ext.TRANSACTION_STATUS_IDLE)

    def cursor(self, *a, **k):
        return _Cur(self)

    def close(self):
        self.closed = 1

    def commit(self):
        pass

    def rollback(self):
        if self.dead:
            raise psycopg2.InterfaceError("connection already closed")


class _Pool(ThreadedConnectionPool):
    def _connect(self, key=None):
        conn = _Conn()
        if key is not None:
            self._used[key] = conn
            self._rused[id(conn)] = key
        else:
            self._pool.append(conn)
        return conn


@pytest.fixture
def fake_pool(monkeypatch):
    monkeypatch.setattr(db, "ThreadedConnectionPool", _Pool)
    monkeypatch.setattr(db, "_pool", db._pool)
    monkeypatch.delenv("DB_PING_SKIP_SEC", raising=False)
    assert db.init_pool(minconn=1, maxconn=4) is True
    return db._pool


def _pings(conn) -> int:
    return sum(1 for s in conn.sql if s == "SELECT 1")


def test_recently_returned_connection_skips_the_ping(fake_pool):
    with db.get_conn() as c1:
        c1.cursor().execute("SELECT x")
    assert _pings(c1) == 1                           # 처음 꺼낼 때는 ping
    with db.get_conn() as c2:
        c2.cursor().execute("SELECT y")
    assert c2 is c1 and _pings(c1) == 1, "방금 돌려받은 커넥션에 또 ping 했다"


def test_long_idle_connection_is_pinged(fake_pool, monkeypatch):
    with db.get_conn() as c1:
        pass
    monkeypatch.setenv("DB_PING_SKIP_SEC", "0.05")
    time.sleep(0.1)
    with db.get_conn() as c2:
        pass
    assert c2 is c1 and _pings(c1) == 2


def test_skip_can_be_turned_off(fake_pool, monkeypatch):
    monkeypatch.setenv("DB_PING_SKIP_SEC", "0")
    with db.get_conn() as c1:
        pass
    with db.get_conn() as c2:
        pass
    assert c2 is c1 and _pings(c1) == 2


def test_a_failed_block_leaves_no_skip_mark_and_keeps_the_error(fake_pool):
    """예외로 끝난 커넥션은 다음에 ping 한다. 끊긴 커넥션의 rollback 실패가 원래 예외를 덮지 않는다."""
    with pytest.raises(ValueError):
        with db.get_conn() as c1:
            c1.dead = True
            raise ValueError("원래 예외")
    c1.dead = False
    with db.get_conn() as c2:
        pass
    assert c2 is c1 and _pings(c1) == 2


def test_dead_idle_found_by_ping_is_still_replaced(fake_pool):
    """표시 없는 유휴(오래 쉰 것)가 죽어 있으면 예전처럼 ping 이 잡아 새 커넥션을 준다."""
    with db.get_conn() as c1:
        pass
    db._returned_ok.clear()
    c1.dead = True
    with db.get_conn() as c2:
        assert c2 is not c1 and not c2.dead


# ── 스키마 ───────────────────────────────────────────────────────────────────

def test_redundant_price_index_is_not_recreated_and_is_dropped_at_startup():
    from backend.db import schema
    assert "idx_market_prices_ticker\n" not in schema._DDL
    assert "CREATE INDEX IF NOT EXISTS idx_market_prices_ticker" not in schema._DDL
    assert "drop_redundant_indexes" in inspect.getsource(schema.init_schema)
    assert "idx_market_prices_ticker" in schema._REDUNDANT_INDEXES


# ── 로그인 수단: 공용 캐시 ────────────────────────────────────────────────────

def test_signin_config_goes_through_shared_cache_and_failure_is_not_stored(monkeypatch):
    from backend.routers import auth as auth_mod
    from backend.services import shared_cache as sc
    seen = {}

    def fake_get_or_fetch(key, fetch, **kw):
        seen["key"], seen["kw"] = key, kw
        return fetch()

    monkeypatch.setattr(sc, "get_or_fetch", fake_get_or_fetch)
    monkeypatch.setattr(auth_mod, "init_firebase", lambda: False)     # 조회 불가
    assert auth_mod._firebase_signin_config() == {}                   # 호출부가 기본값을 쓴다
    assert seen["key"].startswith("auth_providers:")
    assert "auth_providers" in sc.SHARED_PREFIXES
    assert auth_mod._fetch_signin_config() is None                    # 실패는 값이 아니다
    ttl_of = seen["kw"]["ttl_of"]
    assert ttl_of({"value": {"google": True}, "ok": False}) < seen["kw"]["ttl"]   # 일부만 받음 → 짧게


# ── 한국 이름 사전: 빈 값을 매번 DB 에 묻지 않는다 ────────────────────────────────

def test_empty_name_dictionary_is_not_reread_on_every_fund_check(monkeypatch):
    from backend.db import market_cache
    from backend.services import korea_universe as ku
    asked: list[str] = []

    def fake_get_common(key):
        asked.append(key)
        return None

    monkeypatch.setattr(market_cache, "get_common", fake_get_common)
    monkeypatch.setattr(ku, "etf_listing", lambda fetch=True: [])
    ku.clear_memory_cache()
    try:
        ku._fund_lookup()
        ku._fund_lookup()
        assert asked.count(ku._NAME_KEY) == 1, asked          # 비었다는 것을 잠깐 기억한다
        assert ku._common_or_recent_empty(ku._NAME_KEY) is None
        ku._remember(ku._NAME_KEY, {"005930.KS": "삼성전자"})   # 값이 들어오면 바로 보인다
        assert ku._fund_lookup()[1] == {"005930.KS": "삼성전자"}
        # 원천을 부를지 정하는 쪽(`_common`)은 기억과 상관없이 DB 를 새로 읽는다
        ku.clear_memory_cache()
        ku._common_or_recent_empty(ku._NAME_KEY)
        n = asked.count(ku._NAME_KEY)
        ku._common(ku._NAME_KEY)
        assert asked.count(ku._NAME_KEY) == n + 1
    finally:
        ku.clear_memory_cache()
