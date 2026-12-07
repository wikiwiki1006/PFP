"""
한국 실시간가 인스턴스 사이 단일 수집 — **실DB** 로 (리뷰 2026-12-08).

test_kr_live_quote_shared_poll.py 는 DB 대역이라 실제 SQL(try_lease_many 의 ON CONFLICT 조건,
renew_leases 의 토큰 대조, save_and_release 의 쓰기+해제 한 트랜잭션)과 이 경로의 키 모양
('lease:live_quote:KR:<티커>', '<키>::neg')이 맞물리는지는 재지 못했다. 여기서 잰다.

시세 스냅샷(market_snapshot)만 대역이다 — 가짜 티커로 운영 표에 행을 남기지 않으려고.
common_cache 행은 이 시험만의 표지(tag)를 넣은 티커라 끝나면 지운다.
"""
from __future__ import annotations

import threading
import time
import uuid

import pytest

from backend import db
from backend.db import market_cache as mc
from backend.services import live_quotes as lq
from backend.services import shared_cache as sc


@pytest.fixture
def tkr(live_db):
    t = "ZZ" + uuid.uuid4().hex[:8].upper() + ".KS"
    yield t
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM common_cache WHERE cache_type ILIKE %s", (f"%{t}%",))


def test_only_one_token_holds_the_kr_key_and_release_writes_the_failure_marker(tkr):
    key = lq._kr_live_key(tkr)
    assert mc.try_lease_many([key], 10, "instance-a") == {key}
    assert mc.try_lease_many([key], 10, "instance-b") == set(), "두 인스턴스가 같은 한국 키를 잡았다"

    lease = lq._KrLease()
    lease.token = "instance-a"
    lease.held = [tkr]
    lease.finish([tkr], {})                           # 못 받았다 → 실패 표식 + 해제 한 문장
    rows = mc.get_common_entries([mc._LEASE_PREFIX + key, key + lq._NEG_SUFFIX])
    assert mc._LEASE_PREFIX + key not in rows, "표식이 풀리지 않았다"
    assert key + lq._NEG_SUFFIX in rows
    assert 0 < rows[key + lq._NEG_SUFFIX][1] <= lq._KR_LIVE_NEG_TTL
    assert mc.try_lease_many([key], 10, "instance-b") == {key}


def test_heartbeat_renews_the_kr_lease_while_fetching(tkr, monkeypatch):
    """심장박동(shared_cache)이 'live_quote:KR:<티커>' 표식을 자기 토큰으로 민다 — 실제 renew_leases SQL."""
    monkeypatch.setattr(sc, "LEASE_SECONDS", 2.0)
    key = lq._kr_live_key(tkr)
    lease = lq._KrLease()
    assert mc.try_lease_many([key], sc.LEASE_SECONDS, lease.token) == {key}
    lease.hold([tkr])
    try:
        time.sleep(3.5)                               # 표식 수명(2초)보다 길게
        rows = mc.get_common_entries([mc._LEASE_PREFIX + key])
        assert mc._LEASE_PREFIX + key in rows, "받는 도중 표식이 만료됐다 — 심장박동이 이 키를 밀지 않는다"
        assert mc.try_lease_many([key], 10, "other-instance") == set()
    finally:
        lease.finish([tkr], {tkr: {"price": 1.0}})    # 받았다 — 실패 표식 없이 해제
    rows = mc.get_common_entries([mc._LEASE_PREFIX + key, key + lq._NEG_SUFFIX])
    assert rows == {}


def test_waiting_instance_uses_the_value_the_holder_wrote(tkr, monkeypatch):
    """다른 인스턴스(다른 토큰)가 실제 표식을 쥐고 받는 중 — 이쪽은 출처를 부르지 않고 그 값을 쓴다."""
    snap: dict[str, tuple[dict, float]] = {tkr: ({"price": 100.0}, time.monotonic() - 300)}
    lock = threading.Lock()

    def read_snapshot(tickers):
        now = time.monotonic()
        with lock:
            return {t: dict(snap[t][0], age_sec=now - snap[t][1]) for t in tickers if t in snap}
    calls = []
    monkeypatch.setattr(lq, "_read_snapshot", read_snapshot)
    monkeypatch.setattr(lq, "_can_move", lambda t: True)
    monkeypatch.setattr(lq, "poll_quotes", lambda tickers, interval="1m": calls.append(tickers) or {})
    key = lq._kr_live_key(tkr)
    assert mc.try_lease_many([key], 10, "other-instance") == {key}

    def other_instance():
        time.sleep(0.8)
        with lock:
            snap[tkr] = ({"price": 215.0}, time.monotonic())
        mc.save_and_release([], [key], "other-instance")
    th = threading.Thread(target=other_instance)
    th.start()
    out = lq.get_quotes([tkr], max_age=60, backfill=False)
    th.join()
    assert calls == [], "다른 인스턴스가 받는 중인데 이 인스턴스도 출처를 불렀다"
    assert out[tkr]["price"] == 215.0
    assert mc.get_common_entries([mc._LEASE_PREFIX + key, key + lq._NEG_SUFFIX]) == {}
