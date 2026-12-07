"""
한국 실시간가 호출 줄이기 (2026-12-08, 하루 1,000명 대비 — 운영자 승인).

예전: 장중(08:30–18:00 KST) 한국 종목은 스냅샷이 60초 묵을 때마다 **인스턴스마다** yfinance
차트 요청을 보냈다. yfinance 는 IP 단위로 막혀(CLAUDE §3) 장중 동시 접속 20~30명이면 차단 위험이
1순위였다.

지금:
  · 장중 한국 종목 실시간가 수명 120초 (`KR_LIVE_MAX_AGE`), 장 밖 한국·미국은 60초 그대로 (§2.7 티커별).
  · 출처를 부르기 전에 표식('lease:live_quote:KR:<티커>')을 잡은 인스턴스만 받는다. 못 잡은 쪽은
    DB(market_snapshot)에 새 값이 생기기를 기다렸다가 그 값을 쓴다. 기다림의 상한은 표식 수명보다 길다.
  · 실패는 '<키>::neg' 로 60초만 기억하고, 그 동안은 **묵은 스냅샷을 실제 나이 그대로** 준다 (§2.3).
    남의 실패·지연으로 묵은 값에는 `retry_after_sec` 가 붙어 live_prices 가 300초가 아니라 그만큼만 쉰다.

DB 는 대역이다 — market_snapshot 과 common_cache 를 사전 두 개로 흉내 낸다. '다른 인스턴스' 는
다른 토큰으로 표식을 쥔 대역이다 (같은 프로세스의 스레드는 `_poll_dedup` 이 먼저 막으므로).
실DB 로 같은 키의 표식·심장박동·해제를 재는 시험은 test_kr_live_quote_lease_live_db.py.
"""
from __future__ import annotations

import logging
import threading
import time
import types

import pytest

from backend.db import market_cache as mc
from backend.services import live_quotes as lq
from backend.services import shared_cache as sc

KR = "005930.KS"
US = "AAPL"


class FakeDB:
    """market_snapshot + common_cache 대역. 시계는 time.monotonic."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.snap: dict[str, tuple[dict, float]] = {}      # 티커 → (시세, 쓴 시각)
        self.cache: dict[str, tuple[object, float]] = {}   # 키 → (값, 만료 시각)
        self.lease_calls: list[list[str]] = []
        self.renewed: list[tuple[str, str]] = []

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
        """자기 토큰의 표식만 지금+ttl 로 민다 (market_cache.renew_leases 와 같은 뜻)."""
        n = 0
        with self.lock:
            self.renewed.extend(pairs)
            for name, token in pairs:
                k = mc._LEASE_PREFIX + name
                if self._live(k) and self.cache[k][0] == token:
                    self.cache[k] = (token, time.monotonic() + ttl)
                    n += 1
        return n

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
    monkeypatch.setattr(lq, "_KR_LEASE_TICK_MAX", 0.1)
    # 표식 수명 2초 → 기다림 상한 3초 (실제 비율 _KR_LEASE_WAIT_FACTOR 그대로)
    monkeypatch.setattr(sc, "LEASE_SECONDS", 2.0)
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

def test_live_max_age_is_per_ticker(monkeypatch):
    monkeypatch.setattr(lq, "_can_move", lambda t: True)          # 한국·미국 모두 장중
    assert lq.live_max_age(KR) == lq.KR_LIVE_MAX_AGE == 120
    assert lq.live_max_age("^KS11") == 120 and lq.live_max_age("247540.KQ") == 120
    assert lq.live_max_age(US) == 60, "미국 수명이 바뀌었다"
    assert lq.live_max_age("^GSPC", 60) == 60 and lq.live_max_age("BTC-USD") == 60
    # 호출자가 기본보다 엄격한 값을 주면 그 값을 따른다
    assert lq.live_max_age(KR, 30) == 30
    # 기본보다 느슨한 값은 그대로 (한국은 그보다 짧아지지 않는다)
    assert lq.live_max_age(KR, 600) == 600


def test_live_max_age_for_kr_outside_hours_stays_60s(monkeypatch):
    """장 밖(18:00 KST 뒤)의 한국 재수집은 공식 종가 기록을 채우는 일 — 늘리지 않는다.

    장중에 표식을 못 잡아 정산 경로를 안 돈 인스턴스는 18:00 직후 `_kr_daily` 가 비어
    `settled_closes` 에서 그 종목이 빠진다. 120초로 두면 그 공백이 두 배가 된다."""
    monkeypatch.setattr(lq, "_can_move", lambda t: False)
    assert lq.live_max_age(KR) == 60
    assert lq.live_max_age("^KS11") == 60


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
    # 남의 실패 — 실패 표식이 풀리는 시각까지만 쉬라고 알린다 (live_prices 의 300초가 아니라)
    assert 0 < out[KR]["retry_after_sec"] <= lq._KR_LIVE_NEG_TTL


def test_recent_failure_marker_skips_the_source_and_the_lease(db, source):
    db.put_snap(KR, 100.0, age=300)
    db.put_neg(KR, ttl=40.0)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == [] and db.lease_calls == []
    assert out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE
    assert 30 < out[KR]["retry_after_sec"] <= 40, "실패 표식의 남은 수명을 알려야 한다"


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
    assert "retry_after_sec" not in out[KR], "이 인스턴스의 실패인데 짧은 재시도를 알렸다"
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


def test_wait_outlasts_the_lease_lifetime_with_real_constants():
    """기다림 상한이 표식 수명보다 길어야 죽은 쪽을 넘겨받는다 — 실제 상수로.

    받던 인스턴스가 심장박동 직후 죽으면 표식은 거의 LEASE_SECONDS 를 더 산다. 그 뒤 다음 틱
    (최대 `_KR_LEASE_TICK_MAX`)에 풀린 것을 보고, 표식을 잡고 받는다 (출처 한 번 ≈ 수 초)."""
    assert lq._kr_lease_wait_sec() == lq._KR_LEASE_WAIT_FACTOR * sc.LEASE_SECONDS
    assert lq._kr_lease_wait_sec() >= sc.LEASE_SECONDS + lq._KR_LEASE_TICK_MAX + 1.0


def test_dead_holder_lease_expires_and_this_instance_takes_over_once(db, source, monkeypatch):
    """받던 인스턴스가 심장박동 직후 죽었다 — 표식은 꼭 LEASE_SECONDS 를 더 살고 값 없이 만료된다.
    기다림 상한(LEASE_SECONDS × 1.5)이 그보다 길어 넘겨받는다 (예전 상한 = 표식 수명이면 못 넘겨받았다)."""
    monkeypatch.setattr(sc, "LEASE_SECONDS", 0.6)
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR, ttl=sc.LEASE_SECONDS)         # 최악: 막 민 표식을 남기고 죽었다
    t0 = time.monotonic()
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert _polled(source) == [KR], "표식이 풀리기 전에 기다림이 끝나 넘겨받지 못했다"
    assert out[KR]["price"] == 200.0 and "retry_after_sec" not in out[KR]
    assert not db.has_lease(KR)
    assert time.monotonic() - t0 < lq._kr_lease_wait_sec()


def test_wait_is_bounded_when_the_holder_never_finishes(db, source, monkeypatch):
    monkeypatch.setattr(sc, "LEASE_SECONDS", 0.3)   # 기다림 상한 0.45초
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR, ttl=30)                       # 살아서 계속 민다 (끝나지 않는다)
    t0 = time.monotonic()
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert time.monotonic() - t0 < 2.0
    assert source.calls == []
    assert out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE, "기다림이 끝났을 때 묵은 값을 새 값처럼 냈다"
    # 받던 쪽이 느렸을 뿐이다 — 짧게 쉬라고 알린다 (300초로 종가에 묶지 않는다)
    assert out[KR]["retry_after_sec"] == lq._KR_WAIT_TIMEOUT_RETRY


def test_holder_writes_and_releases_between_snapshot_read_and_lease_check(db, source, monkeypatch):
    """리뷰 재현 (2026-12-08): 대기 틱이 스냅샷을 읽은 뒤·표식을 보기 전에 받던 쪽이 쓰고 풀었다.
    표식은 비어 있고 실패 표식도 없다 — 표식을 잡은 뒤 스냅샷을 다시 읽어 그 값을 써야 한다."""
    db.put_snap(KR, 100.0, age=300)
    db.hold_lease(KR)
    real = db.get_common_entries
    n = [0]

    def entries(keys):
        n[0] += 1
        if n[0] == 2:                       # 1번째: 시작 때 실패 표식 확인 · 2번째: 대기 틱의 표식 확인
            db.put_snap(KR, 215.0)
            db.release_lease(KR)
        return real(keys)
    monkeypatch.setattr(mc, "get_common_entries", entries)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert source.calls == [], "받던 쪽이 방금 쓴 값을 한 번 더 받았다"
    assert out[KR]["price"] == 215.0
    assert not db.has_lease(KR) and not db.has_neg(KR)


def test_snapshot_read_error_while_waiting_ends_with_last_seen_value(db, source, monkeypatch, caplog):
    """기다리는 중 순간적인 DB 오류 — get_quotes 전체가 예외로 끝나지 않는다 (같이 받은 미국 값도 산다)."""
    db.put_snap(KR, 100.0, age=300)
    db.put_snap(US, 100.0, age=300)
    db.hold_lease(KR)
    real = db.read_snapshot
    n = [0]

    def flaky(tickers):
        n[0] += 1
        if n[0] >= 2:                       # 1번째: 시작 때 읽기 · 그 뒤(대기 틱): 오류
            raise RuntimeError("connection reset")
        return real(tickers)
    monkeypatch.setattr(lq, "_read_snapshot", flaky)
    with caplog.at_level(logging.WARNING, logger="backend.services.live_quotes"):
        out = lq.get_quotes([US, KR], max_age=60, backfill=False)
    assert _polled(source) == [US]
    assert out[US]["price"] == 200.0
    assert out[KR]["price"] == 100.0 and out[KR]["age_sec"] > lq.KR_LIVE_MAX_AGE
    assert "retry_after_sec" in out[KR]
    assert any("스냅샷을 못 읽었다" in r.getMessage() for r in caplog.records), "오류가 로그에 없다"


def test_slow_holder_keeps_its_lease_alive_through_the_shared_heartbeat(db, monkeypatch):
    """표식은 shared_cache 의 심장박동이 민다 — 'live_quote:KR:<티커>' 키·자기 토큰으로.
    받기가 표식 수명보다 오래 걸려도 표식이 살아 있어 남이 중복으로 받지 않는다."""
    monkeypatch.setattr(sc, "LEASE_SECONDS", 1.2)   # 심장박동은 수명의 1/3(≥ 0.5초 틱)마다
    db.put_snap(KR, 100.0, age=300)
    alive_at_end = []

    def slow_poll(tickers, interval="1m"):
        time.sleep(2.0)                     # 표식 수명보다 길다
        alive_at_end.append(db.has_lease(KR))
        return {t: {"price": 230.0, "prev_close": 190.0} for t in tickers}
    monkeypatch.setattr(lq, "poll_quotes", slow_poll)
    out = lq.get_quotes([KR], max_age=60, backfill=False)
    assert out[KR]["price"] == 230.0
    assert alive_at_end == [True], "받는 도중 표식이 만료됐다 — 심장박동이 이 키를 밀지 않는다"
    assert any(name == lq._kr_live_key(KR) for name, _tok in db.renewed)
    assert not db.has_lease(KR)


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


def test_live_prices_waits_only_as_long_as_the_other_instance_says(monkeypatch):
    """남의 실패 표식·기다림 초과로 묵은 값(`retry_after_sec`) — 종가로 그리되 그만큼만 쉰다.
    이 인스턴스의 실패(표지 없음)는 예전처럼 300초. 어느 쪽도 실시간으로 내보내지 않는다 (§2.3)."""
    from backend.services import live_prices as lp
    now = [1_000_000.0]
    monkeypatch.setattr(lp, "_time", types.SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "retry_at": {}, "day": None})
    monkeypatch.setattr("backend.services.market_calendar.price_can_move", lambda t: True)
    other = "000660.KS"
    table = {KR: {"price": 71900.0, "age_sec": 400.0, "retry_after_sec": 42.0},   # 남의 실패
             other: {"price": 180000.0, "age_sec": 400.0},                         # 이 인스턴스의 실패
             "035420.KS": {"price": 200000.0, "age_sec": 400.0, "retry_after_sec": 9999}}
    asked = []

    def fake_get_quotes(tickers, **kw):
        asked.append(sorted(tickers))
        return {t: dict(table[t]) for t in tickers if t in table}
    monkeypatch.setattr("backend.services.live_quotes.get_quotes", fake_get_quotes)
    assert lp._get_live_prices([KR, other, "035420.KS"]) == {}
    retry_at = lp._live_px["retry_at"]
    assert retry_at[KR] == now[0] + 42.0
    assert retry_at[other] == now[0] + lp._LIVE_RETRY_FAIL
    assert retry_at["035420.KS"] == now[0] + lp._LIVE_RETRY_FAIL, "알려 준 대기는 300초를 넘지 않는다"

    # 43초 뒤 — 남의 실패였던 종목만 다시 묻는다
    now[0] += 43
    table[KR] = {"price": 72000.0, "age_sec": 1.0}
    asked.clear()
    assert lp._get_live_prices([KR, other, "035420.KS"]) == {KR: 72000.0}
    assert asked == [[KR]]
