"""yfinance sqlite 캐시(tz·cookie·isin)의 동시 사용 — `market_cache._SafeYfCache`.

운영 로그(2026-12, 이틀에 두 번): `poll_quotes 시세 실패 1/3종목 (예: CL=F: OperationalError:
database is locked)`. yfinance 1.4.1 캐시는 peewee sqlite(WAL, 스레드마다 연결, busy 대기 5초)라
쓰기 트랜잭션을 쥔 스레드가 5초 넘게 멈추면(CPU 스로틀링) 다른 스레드의 캐시 쓰기가 예외를
내고, yfinance 가 그걸 잡지 않아 **시세 조회가 통째로 실패**했다. 캐시는 속도를 위한 것이라
캐시가 안 되면 출처에 다시 물으면 된다 — 예외가 새면 안 되고, 흡수했다는 흔적은 남아야 한다.

네트워크·실제 sqlite 없이 대역으로 본다. 실제 sqlite 로 잰 재현(16스레드, 6초 멈춘 쓰기)은
수정 보고에 있다: 고치기 전 'database is locked' 16건이 호출자에게 샜고, 고친 뒤 0건.
"""
from __future__ import annotations

import logging
import threading

import peewee
import pytest

from backend.db import market_cache as mc


class _Inner:
    def __init__(self, exc: Exception | None = None):
        self.exc = exc
        self.calls: list[tuple] = []
        self.data: dict = {}
        self.dummy = False

    def lookup(self, key):
        self.calls.append(("lookup", key))
        if self.exc:
            raise self.exc
        return self.data.get(key)

    def store(self, key, value):
        self.calls.append(("store", key, value))
        if self.exc:
            raise self.exc
        self.data[key] = value


def test_the_guard_is_installed_on_all_three_yfinance_caches():
    from yfinance import cache
    assert isinstance(cache.get_tz_cache(), mc._SafeYfCache)
    assert isinstance(cache.get_cookie_cache(), mc._SafeYfCache)
    assert isinstance(cache.get_isin_cache(), mc._SafeYfCache)
    assert mc._install_safe_yf_caches() is True          # 두 번 끼워도 겹치지 않는다
    assert not isinstance(cache.get_tz_cache()._inner, mc._SafeYfCache)


@pytest.mark.parametrize("exc", [
    peewee.OperationalError("database is locked"),
    peewee.IntegrityError("UNIQUE constraint failed: _cookieschema.strategy"),
], ids=["locked", "integrity"])
def test_sqlite_errors_become_a_cache_miss_and_leave_a_trace(exc, caplog):
    cache = mc._SafeYfCache(_Inner(exc), "tz", memo=False)
    caplog.set_level(logging.WARNING, logger=mc.logger.name)

    assert cache.lookup("CL=F") is None          # 예외가 새지 않는다 → yfinance 가 출처에 묻는다
    cache.store("CL=F", "America/New_York")      # 예외가 새지 않는다

    msgs = [r.getMessage() for r in caplog.records]
    assert sum("캐시 없이 진행" in m for m in msgs) == 2, msgs


def test_a_stalled_holder_does_not_make_others_wait_long(monkeypatch, caplog):
    """잠금을 쥔 스레드가 멈춰도 다른 스레드는 `_LOCK_WAIT` 만 기다리고 캐시 없이 간다."""
    monkeypatch.setattr(mc._SafeYfCache, "_LOCK_WAIT", 0.05)
    entered, release = threading.Event(), threading.Event()

    class Stalling(_Inner):
        def store(self, key, value):
            entered.set()
            assert release.wait(10)
            super().store(key, value)

    cache = mc._SafeYfCache(Stalling(), "cookie", memo=False)
    caplog.set_level(logging.WARNING, logger=mc.logger.name)
    holder = threading.Thread(target=cache.store, args=("curlCffi", {"c": 1}))
    holder.start()
    assert entered.wait(10)
    try:
        got = cache.lookup("curlCffi")
    finally:
        release.set()
        holder.join(10)

    assert got is None
    assert any("대기 초과" in r.getMessage() for r in caplog.records)


def test_tz_values_are_kept_in_memory_after_the_first_lookup():
    inner = _Inner()
    inner.data["005930.KS"] = "Asia/Seoul"
    cache = mc._SafeYfCache(inner, "tz", memo=True)

    assert cache.lookup("005930.KS") == "Asia/Seoul"
    assert cache.lookup("005930.KS") == "Asia/Seoul"
    assert [c for c in inner.calls if c[0] == "lookup"] == [("lookup", "005930.KS")]

    cache.store("005930.KS", None)                # yfinance 가 잘못된 값을 지울 때
    assert ("store", "005930.KS", None) in inner.calls
    assert cache.lookup("005930.KS") is None      # 메모리에서도 지워져 원본에 다시 묻는다
    assert inner.calls[-1] == ("lookup", "005930.KS")


def test_other_attributes_pass_through():
    inner = _Inner()
    inner.dummy = True
    assert mc._SafeYfCache(inner, "isin", memo=True).dummy is True
