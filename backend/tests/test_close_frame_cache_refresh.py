"""
get_close_df 의 메모리 캐시가 백그라운드 갱신이 쓴 새 세션을 가리지 않는다.

2026-11-25 KRX 장중: 보유 행 삼성전자의 일변동률이 11-24 공식 종가(189,400)가 아니라 11-23
종가 대비 −3.32% 로 나갔다 (같은 화면의 스냅샷 −9.40%). get_close_df 가 11-24 행이 없는
DB 프레임을 호출자의 ttl(보유 상세 1800초) 동안 캐시했고, 그 호출이 시작한 백그라운드
갱신은 몇 초 뒤 11-24 행을 썼다 (03:33:15 UTC). 미국 META 등도 9분 동안 11-20 대비였다.

여기서 재는 것
  · 백그라운드 갱신이 행을 쓰면 그 티커가 든 프레임 캐시가 지워져 다음 요청이 새 세션을 읽는다
  · 갱신이 아무것도 못 써도, 뒤처진 프레임은 짧게(_BEHIND_FRAME_MAX_AGE)만 산다
  · 최신 프레임은 호출자의 ttl 그대로 산다 (DB 를 다시 읽지 않는다)
  · DB 를 읽는 사이 다른 갱신이 쓰면 그 프레임은 캐시하지 않는다
네트워크·DB 없이 잰다 (DB 조회·갱신·스레드는 대역).
"""
from __future__ import annotations

import pandas as pd
import pytest

from backend import db as _db
from backend.db import market_cache as mc
from backend.services import market_data as md
from backend.services import price_source

SYM = "005930.KS"


def _frame(end: str) -> pd.DataFrame:
    idx = pd.bdate_range(end=end, periods=30)
    return pd.DataFrame({SYM: [170_000.0 + i * 100 for i in range(len(idx))]}, index=idx)


class _SyncThread:
    """백그라운드 갱신을 그 자리에서 돌린다 — 순서를 결정적으로."""
    def __init__(self, target=None, daemon=None, **kw):
        self._target = target

    def start(self):
        self._target()


@pytest.fixture
def db(monkeypatch):
    md._cache.clear()
    monkeypatch.setattr(md, "_close_keys", {})
    monkeypatch.setattr(md, "_bg_in_progress", set())
    monkeypatch.setattr(md, "_bg_last_attempt", {})
    # market_data 가 보는 threading 만 바꾼다 (전역 threading.Thread 는 그대로).
    import threading, types
    monkeypatch.setattr(md, "threading", types.SimpleNamespace(Thread=_SyncThread, Lock=threading.Lock))
    monkeypatch.setattr(_db, "is_available", lambda: True)
    state = {"frame": _frame("2026-11-23"), "stale": [SYM], "reads": 0, "refreshes": 0,
             "writes": 0, "on_read": None}

    def get_prices(tickers, period, fill=True):
        state["reads"] += 1
        if state["on_read"]:
            state["on_read"]()
        return state["frame"].copy()

    def refresh(tickers, period="2y", **kw):
        state["refreshes"] += 1
        if state["writes"]:
            state["frame"] = _frame("2026-11-24")      # 갱신이 11-24 행을 썼다
            state["stale"] = []
        return {"written": state["writes"], "fetched": len(tickers), "replaced": [], "failed": {}}

    monkeypatch.setattr(mc, "get_prices_from_db", get_prices)
    monkeypatch.setattr(mc, "get_stale_tickers", lambda tickers, max_age_hours=22: list(state["stale"]))
    monkeypatch.setattr(price_source, "refresh_prices", refresh)
    yield state
    md._cache.clear()


def _get():
    return md.get_close_df([SYM], period="1y", ttl=1800, include_market=False, fill=False)


def test_background_write_clears_the_behind_frame(db):
    db["writes"] = 1
    first = _get()
    assert first.index.max() == pd.Timestamp("2026-11-23")     # 이번 응답은 DB 에 있던 것
    assert db["refreshes"] == 1
    second = _get()
    assert second.index.max() == pd.Timestamp("2026-11-24"), \
        "갱신이 11-24 를 썼는데 1800초 캐시가 11-23 프레임을 계속 줬다"
    assert db["reads"] == 2


def test_behind_frame_lives_only_briefly_when_nothing_was_written(db, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(md.time, "time", lambda: clock[0])
    _get()
    _get()
    assert db["reads"] == 1                                    # 짧은 수명 안에서는 캐시
    clock[0] += md._BEHIND_FRAME_MAX_AGE + 1
    _get()
    assert db["reads"] == 2, "뒤처진 프레임이 호출자의 ttl(1800초) 동안 남았다"


def test_current_frame_keeps_the_callers_ttl(db, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(md.time, "time", lambda: clock[0])
    db["stale"] = []
    db["frame"] = _frame("2026-11-24")
    _get()
    clock[0] += md._BEHIND_FRAME_MAX_AGE + 1
    _get()
    assert db["reads"] == 1 and db["refreshes"] == 0
    clock[0] += 1800
    _get()
    assert db["reads"] == 2


def test_frame_read_while_prices_were_written_is_not_cached(db):
    db["stale"] = []

    def someone_else_writes():
        if db["reads"] == 1:
            md._note_prices_written(["000660.KS"])
    db["on_read"] = someone_else_writes
    _get()
    _get()
    assert db["reads"] == 2, "읽는 사이 갱신된 프레임을 캐시했다"
    _get()
    assert db["reads"] == 2                                     # 그 뒤로는 평소대로 캐시


def test_invalidation_only_touches_frames_with_the_written_tickers(db):
    db["stale"] = []
    md._cache_put("unrelated", 1)
    _get()
    assert md._note_prices_written(["AAPL"]) == 0
    assert md._note_prices_written([SYM]) == 1
    assert md._cache_get("unrelated", 60) == 1
