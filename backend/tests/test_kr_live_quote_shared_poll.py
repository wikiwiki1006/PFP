"""
한국 실시간가 호출 줄이기 (2026-12-08, 하루 1,000명 대비 — 운영자 승인).

예전: 장중(08:30–18:00 KST) 한국 종목은 스냅샷이 60초 묵을 때마다 **인스턴스마다** yfinance
차트 요청을 보냈다. yfinance 는 IP 단위로 막혀(CLAUDE §3) 장중 동시 접속 20~30명이면 차단 위험이
1순위였다.

지금:
  · 한국 종목 실시간가 수명 120초 (`KR_LIVE_MAX_AGE`), 미국은 60초 그대로 (§2.7 티커별).
  · 출처를 부르기 전에 표식('lease:live_quote:KR:<티커>')을 잡은 인스턴스만 받는다. 못 잡은 쪽은
    DB(market_snapshot)에 새 값이 생기기를 기다렸다가 그 값을 쓴다.
  · 실패는 '<키>::neg' 로 60초만 기억하고, 그 동안은 **묵은 스냅샷을 실제 나이 그대로** 준다 (§2.3).

DB 는 대역이다 — market_snapshot 과 common_cache 를 사전 두 개로 흉내 낸다. '다른 인스턴스' 는
다른 토큰으로 표식을 쥔 대역이다 (같은 프로세스의 스레드는 `_poll_dedup` 이 먼저 막으므로).
"""
from __future__ import annotations

import threading
import time
import types

import pytest

from backend.db import market_cache as mc
from backend.services import live_quotes as lq

KR = "005930.KS"
US = "AAPL"


class FakeDB:
    """market_snapshot + common_cache 대역. 시계는 time.monotonic."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.snap: dict[str, tuple[dict, float]] = {}      # 티커 → (시세, 쓴 시각)
        self.cache: dict[str, tuple[object, float]] = {}   # 키 → (값, 만료 시각)
        self.lease_calls: list[list[str]] = []

    # ── market_snapshot
    def put_snap(self, t: str, price: float, age: float = 0.0) -> None:
        with self.lock:
            self.snap[t] = ({"price": price, "prev_close": price}, time.monotonic() - age)

    def read_snapshot(self, tickers):
        now = time.monotonic()
        with self.lock:
            return {t: dict(self.snap[t][0], age_sec=now - self.snap[t][1])
                    for t in tickers if t in self.snap}

    def save_quotes(self, quotes, source, session):
        for t, q in quotes.items():
            self.put_snap(t, q["price"])
        return len(quotes)

    # ── common_cache
    def _live(self, k):
        v = self.cache.get(k)
        return v is not None and v[1] > time.monotonic()

    def get_common_entries(self, keys):
        now = time.monotonic()
        with self.lock:
            return {k: (self.cache[k][0], self.cache[k][1] - now) for k in keys if self._live(k)}

    def try_lease_many(self, names, ttl, token):
        self.lease_calls.append(sorted(names))
        got = set()
        with self.lock:
            for n in sorted(set(names)):
                k = mc._LEASE_PREFIX + n
                if not self._live(k):
                    self.cache[k] = (token, time.monotonic() + ttl)
                    got.add(n)
        return got

    def renew_leases(self, pairs, ttl):
        return 0

    def save_and_release(self, rows, names, token):
        with self.lock:
            for k, data, ttl in rows:
                self.cache[k] = (data, time.monotonic() + ttl)
            for n in names:
                k = mc._LEASE_PREFIX + n
                if k in self.cache and self.cache[k][0] == token:
                    del self.cache[k]
        return True

    def hold_lease(self, ticker: str, token: str = "other-instance", ttl: float = 30.0) -> None:
        with self.lock:
            self.cache[mc._LEASE_PREFIX + lq._kr_live_key(ticker)] = (token, time.monotonic() + ttl)

    def release_lease(self, ticker: str, token: str = "other-instance") -> None:
        self.save_and_release([], [lq._kr_live_key(ticker)], token)

    def has_lease(self, ticker: str) -> bool:
        with self.lock:
            return self._live(mc._LEASE_PREFIX + lq._kr_live_key(ticker))

    def put_neg(self, ticker: str, ttl: float = 60.0) -> None:
        with self.lock:
            self.cache[lq._kr_live_key(ticker) + "::neg"] = (True, time.monotonic() + ttl)

    def has_neg(self, ticker: str) -> bool:
        with self.lock:
            return self._live(lq._kr_live_key(ticker) + "::neg")


@pytest.fixture
def db(monkeypatch):
    d = FakeDB()
    monkeypatch.setattr(lq, "_read_snapshot", d.read_snapshot)
    monkeypatch.setattr(lq, "save_quotes", d.save_quotes)
    monkeypatch.setattr(lq, "_can_move", lambda t: True)          # 한국·미국 모두 장중
    monkeypatch.setattr(mc, "get_common_entries", d.get_common_entries)
    monkeypatch.setattr(mc, "try_lease_many", d.try_lease_many)
    monkeypatch.setattr(mc, "renew_leases", d.renew_leases)
    monkeypatch.setattr(mc, "save_and_release", d.save_and_release)
    monkeypatch.setattr(lq, "_KR_LEASE_TICK", 0.05)
    monkeypatch.setattr(lq, "_KR_LEASE_WAIT_SEC", 3.0)
    return d


@pytest.fixture
def source(monkeypatch, db):
    """출처(poll_quotes) 대역 — 부른 티커를 적는다. fail 에 넣은 티커는 못 받는다."""
    st = types.SimpleNamespace(calls=[], fail=set(), price=200.0)

    def poll(tickers, interval="1m"):
        st.calls.append(list(tickers))
        return {t: {"price": st.price, "prev_close": 190.0} for t in tickers if t not in st.fail}
    monkeypatch.setattr(lq, "poll_quotes", poll)
    return st


def _polled(st) -> list[str]:
    return [t for c in st.calls for t in c]


# ── 수명: 한국 120초 · 미국 60초 그대로 ──────────────────────────────────────────

def test_live_max_age_is_per_ticker():
    assert lq.live_max_age(KR) == lq.KR_LIVE_MAX_AGE == 120
    assert lq.live_max_age("^KS11") == 120 and lq.live_max_age("247540.KQ") == 120
    assert lq.live_max_age(US) == 60, "미국 수명이 바뀌었다"
    assert lq.live_max_age("^GSPC", 60) == 60 and lq.live_max_age("BTC-USD") == 60
    # 호출자가 기본보다 엄격한 값을 주면 그 값을 따른다
    assert lq.live_max_age(KR, 30) == 30
    # 기본보다 느슨한 값은 그대로 (한국은 그보다 짧아지지 않는다)
    assert lq.live_max_age(KR, 600) == 600


def test_kr_snapshot_90s_old_is_served_without_calling_the_source(db, source):
    db.put_snap(KR, 100.0, age=90)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == [], "120초 안의 한국 스냅샷인데 yfinance 를 불렀다"
    assert out[KR]["price"] == 100.0
    assert 89 < out[KR]["age_sec"] < 120


def test_kr_snapshot_older_than_kr_ttl_is_refetched(db, source):
    db.put_snap(KR, 100.0, age=125)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert _polled(source) == [KR]
    assert out[KR]["price"] == 200.0 and out[KR]["age_sec"] == 0.0
    assert not db.has_lease(KR), "받은 뒤 표식을 풀지 않았다"


def test_us_behaviour_is_unchanged_60s_ttl_and_no_lease(db, source):
    db.put_snap(US, 100.0, age=61)
    out = lq.get_quotes([US], max_age=60, backfill=False)
    assert _polled(source) == [US], "미국 60초 규칙이 바뀌었다"
    assert out[US]["price"] == 200.0
    assert db.lease_calls == [], "미국 시세가 인스턴스 표식을 거쳤다 (경로가 느려진다)"

    source.calls.clear()
    db.put_snap(US, 100.0, age=30)
    lq.get_quotes([US], max_age=60, backfill=False)
    assert source.calls == []


def test_mixed_batch_us_and_kr_each_follow_their_own_rule(db, source):
    db.put_snap(US, 100.0, age=90)
    db.put_snap(KR, 100.0, age=90)
    lq.get_quotes([US, KR], max_age=60, backfill=False)
    assert _polled(source) == [US], "같은 나이(90초)에서 미국만 다시 받아야 한다"


# ── 인스턴스 사이 단일 수집 ──────────────────────────────────────────────────────

def test_value_just_written_by_another_instance_is_used_without_calling_the_source(db, source):
    """다른 인스턴스가 방금 받아 DB 에 쓴 값 — 출처도, 표식도 건드리지 않는다."""
    db.put_snap(KR, 210.0, age=2)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == [] and db.lease_calls == []
    assert out[KR]["price"] == 210.0


def test_waits_for_the_instance_holding_the_lease_then_uses_its_db_value(db, source):
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR)

    def other_instance():
        time.sleep(0.3)
        db.put_snap(KR, 215.0)              # 다른 인스턴스가 받아 스냅샷에 쓰고
        db.release_lease(KR)                # 표식을 푼다
    th = threading.Thread(target=other_instance)
    th.start()
    t0 = time.monotonic()
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    th.join()
    assert source.calls == [], "다른 인스턴스가 받는 중인데 이 인스턴스도 yfinance 를 불렀다"
    assert out[KR]["price"] == 215.0
    assert out[KR]["age_sec"] < 5
    assert time.monotonic() - t0 < 2.0


def test_holder_failure_is_not_retried_by_every_instance_and_stale_value_keeps_its_age(db, source):
    """받던 인스턴스가 실패(실패 표식 + 표식 해제) — 이쪽은 다시 부르지 않고 묵은 값을 **실제 나이**로."""
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR)

    def other_instance_fails():
        time.sleep(0.2)
        db.save_and_release([(lq._kr_live_key(KR) + "::neg", True, 60)], [lq._kr_live_key(KR)],
                            "other-instance")
    th = threading.Thread(target=other_instance_fails)
    th.start()
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    th.join()
    assert source.calls == []
    assert out[KR]["price"] == 100.0
    assert out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE, "실패했는데 묵은 값이 새 값처럼 나갔다 (§2.3)"


def test_recent_failure_marker_skips_the_source_and_the_lease(db, source):
    db.put_snap(KR, 100.0, age=300)
    db.put_neg(KR)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == [] and db.lease_calls == []
    assert out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE


def test_own_failure_leaves_a_short_negative_marker_and_releases_the_lease(db, source, caplog):
    import logging
    db.put_snap(KR, 100.0, age=300)
    source.fail.add(KR)
    with caplog.at_level(logging.WARNING, logger="backend.services.live_quotes"):
        out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert _polled(source) == [KR]
    assert db.has_neg(KR), "실패를 기억하지 않으면 모든 인스턴스가 막힌 출처를 두드린다"
    assert not db.has_lease(KR)
    assert out[KR]["price"] == 100.0 and out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE
    assert any(KR in r.getMessage() for r in caplog.records), "실패가 로그에 없다"

    # 실패 표식이 살아 있는 동안 다음 요청은 출처를 부르지 않는다
    source.calls.clear()
    lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == []


def test_source_exception_still_releases_the_lease_with_a_failure_marker(db, monkeypatch):
    db.put_snap(KR, 100.0, age=300)

    def boom(tickers, interval="1m"):
        raise RuntimeError("yfinance down")
    monkeypatch.setattr(lq, "poll_quotes", boom)
    with pytest.raises(RuntimeError):
        lq.get_quotes([KR], max_age=60, backfill=False)
    assert not db.has_lease(KR), "예외로 끝나도 표식을 풀어야 한다"
    assert db.has_neg(KR)


def test_dead_holder_lease_expires_and_this_instance_takes_over_once(db, source):
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR, ttl=0.3)              # 받던 인스턴스가 죽었다 — 값 없이 표식만 만료된다
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert _polled(source) == [KR]
    assert out[KR]["price"] == 200.0
    assert not db.has_lease(KR)


def test_wait_is_bounded_when_the_holder_never_finishes(db, source, monkeypatch):
    monkeypatch.setattr(lq, "_KR_LEASE_WAIT_SEC", 0.4)
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR, ttl=30)
    t0 = time.monotonic()
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert time.monotonic() - t0 < 2.0
    assert source.calls == []
    assert out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE, "기다림이 끝났을 때 묵은 값을 새 값처럼 냈다"


def test_value_written_between_snapshot_read_and_lease_is_not_fetched_again(db, source, monkeypatch):
    """스냅샷을 읽은 뒤·표식을 잡기 전에 다른 인스턴스가 쓰고 풀었다 — 다시 읽고 받지 않는다."""
    db.put_snap(KR, 100.0, age=300)
    real = db.try_lease_many

    def lease_after_other_wrote(names, ttl, token):
        db.put_snap(KR, 220.0)               # 그 사이 다른 인스턴스가 받아 썼다
        return real(names, ttl, token)
    monkeypatch.setattr(mc, "try_lease_many", lease_after_other_wrote)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == []
    assert out[KR]["price"] == 220.0
    assert not db.has_lease(KR) and not db.has_neg(KR)


def test_db_unavailable_falls_back_to_polling_here(db, source, monkeypatch):
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: None)
    db.put_snap(KR, 100.0, age=300)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert _polled(source) == [KR]
    assert out[KR]["price"] == 200.0


def test_force_bypasses_the_lease(db, source):
    db.put_snap(KR, 100.0, age=1)
    db.hold_lease(KR)
    lq.get_quotes([KR], force=True, backfill=False)
    assert _polled(source) == [KR]
    assert db.lease_calls == []


def test_closed_market_kr_refetch_is_local_not_shared(db, source, monkeypatch):
    """장 밖의 '마지막 종가 이후 값' 재수집은 이 프로세스의 공식 종가 기록을 채우는 일이라 각자 받는다."""
    monkeypatch.setattr(lq, "_can_move", lambda t: False)
    monkeypatch.setattr(lq, "_predates_last_close", lambda t, s: True)
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR)
    lq.get_quotes([KR], max_age=60, backfill=False)
    assert _polled(source) == [KR]
    assert db.lease_calls == []


# ── 소비자: live_prices 가 같은 수명으로 거른다 ─────────────────────────────────

def test_live_prices_accepts_kr_up_to_kr_ttl_but_us_only_60s(monkeypatch):
    from backend.services import live_prices as lp
    now = [1_000_000.0]
    monkeypatch.setattr(lp, "_time", types.SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "retry_at": {}, "day": None})
    monkeypatch.setattr("backend.services.market_calendar.price_can_move", lambda t: True)
    table = {KR: {"price": 71900.0, "age_sec": 90.0}, US: {"price": 231.0, "age_sec": 90.0}}
    monkeypatch.setattr("backend.services.live_quotes.get_quotes",
                        lambda tickers, **kw: {t: dict(table[t]) for t in tickers if t in table})
    got = lp._get_live_prices([KR, US])
    assert got == {KR: 71900.0}, "90초 된 한국 값은 실시간(120초 안), 미국 값은 묵음(60초 넘음)이어야 한다"

    table[KR]["age_sec"] = 130.0
    lp._live_px.update({"prices": {}, "retry_at": {}})
    assert lp._get_live_prices([KR]) == {}, "120초 넘은 한국 값이 실시간으로 나갔다"
