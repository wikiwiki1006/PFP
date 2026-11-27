"""
비로그인 시세 경로의 IP 레이트 리밋과 '없는 티커' 기억 — ISSUES D-3 (운영자 결정: IP 레이트리밋).

`/api/signals/regime` `/technical-chart` `/pairs-auto` `/signal-score` `/api/ticker/{t}/detail`
`/api/portfolio/ticker-exists` 는 로그인 없이 임의 티커를 받아 공급원(미국 FMP 키 하나의
분당 300회)을 부른다. 재는 것:

- 여섯 경로 모두 `anon_quote_limit` 를 지난다 (라우트 의존성으로 확인 — 빠뜨린 경로가 없게)
- 비로그인은 저장소가 거절하면 429 + Retry-After + 한국어 안내, 로그인 사용자는 저장소를
  부르지도 않는다
- 저장소가 확인을 못 하면(DB) **연다** — 단, 프로세스 안 한도가 같은 IP 한도로 걸리고
  그 사실이 로그에 남는다 (AI 경로는 닫는다 — test_anon_rate_limit.py)
- 공급원이 '데이터 없음' 을 준 티커는 10분 동안 다시 부르지 않는다. 상장 목록에 있는
  티커와 지수는 기억하지 않는다
- 저장소의 다중 창 COUNT/INSERT 는 실DB 로 잰다 (live_db)
"""
from __future__ import annotations

import logging
import uuid

import pandas as pd
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from backend.db import rate_limit_repo
from backend.services import anon_quota, market_data as md
from backend.services.auth import optional_user


@pytest.fixture(autouse=True)
def _fresh():
    anon_quota._local.reset()
    anon_quota._last_open_log = float("-inf")
    md.forget_missing_tickers()
    md._cache.clear()
    yield
    anon_quota._local.reset()
    md.forget_missing_tickers()
    md._cache.clear()


# ── 경로마다 걸려 있는가 ───────────────────────────────────────────────────────

_GUARDED = {
    ("GET", "/api/signals/regime"), ("GET", "/api/signals/technical-chart"),
    ("GET", "/api/signals/pairs-auto"), ("GET", "/api/signals/signal-score"),
    ("GET", "/api/ticker/{ticker}/detail"), ("GET", "/api/portfolio/ticker-exists"),
}


def _calls(dependant) -> set:
    out = set()
    for d in dependant.dependencies:
        out.add(d.call)
        out |= _calls(d)
    return out


def test_every_quote_route_has_the_anon_limit():
    # app.routes 는 라우터를 `_IncludedRouter` 로 감싼다 — 각 라우터의 APIRoute 를 본다.
    from backend.routers import portfolio, signals, ticker
    found = {}
    for r in [*signals.router.routes, *ticker.router.routes, *portfolio.router.routes]:
        for m in getattr(r, "methods", ()) or ():
            if (m, getattr(r, "path", "")) in _GUARDED:
                found[(m, r.path)] = anon_quota.anon_quote_limit in _calls(r.dependant)
    assert set(found) == _GUARDED, f"route missing from the app: {_GUARDED - set(found)}"
    missing = sorted(k for k, ok in found.items() if not ok)
    assert not missing, f"anonymous quote routes without the IP limit: {missing}"


# ── 판정과 응답 ───────────────────────────────────────────────────────────────

def _app(user=None):
    app = FastAPI()

    @app.get("/q")
    def q(_quota=Depends(anon_quota.anon_quote_limit)):
        return {"ok": True, "user": bool(_quota)}

    app.dependency_overrides[optional_user] = lambda: user
    return TestClient(app)


def test_denied_anonymous_gets_429_with_korean_detail(monkeypatch):
    seen = []

    def fake(bucket, ip, limits):
        seen.append((bucket, ip, limits))
        return False, 42
    monkeypatch.setattr(rate_limit_repo, "check_and_record_windows", fake)
    r = _app().get("/q", headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "42"
    assert "로그인하면" in r.json()["detail"] and "42초" in r.json()["detail"]
    assert seen == [("quote", "203.0.113.9", anon_quota.LIMITS)]
    assert anon_quota.LIMITS == [(60, 30, 300), (3600, 300, 3000)]


def test_allowed_anonymous_passes(monkeypatch):
    monkeypatch.setattr(rate_limit_repo, "check_and_record_windows", lambda *a: (True, 0))
    r = _app().get("/q")
    assert r.status_code == 200 and r.json() == {"ok": True, "user": False}


def test_signed_in_user_is_not_counted(monkeypatch):
    monkeypatch.setattr(rate_limit_repo, "check_and_record_windows",
                        lambda *a: (_ for _ in ()).throw(AssertionError("counted a signed-in user")))
    r = _app(user={"uid": "u1"}).get("/q")
    assert r.status_code == 200 and r.json()["user"] is True


def test_db_failure_opens_but_the_local_limit_still_bounds_one_ip(monkeypatch, caplog):
    monkeypatch.setattr(rate_limit_repo, "check_and_record_windows",
                        lambda *a: (_ for _ in ()).throw(RuntimeError("DB 미연결")))
    client = _app()
    with caplog.at_level(logging.WARNING, logger="backend.services.anon_quota"):
        codes = [client.get("/q", headers={"X-Forwarded-For": "198.51.100.1"}).status_code
                 for _ in range(anon_quota.PER_IP_PER_MIN + 1)]
    assert codes[:-1] == [200] * anon_quota.PER_IP_PER_MIN
    assert codes[-1] == 429, "with the DB down one IP had no limit at all"
    # 다른 IP 는 영향이 없다
    assert client.get("/q", headers={"X-Forwarded-For": "198.51.100.2"}).status_code == 200
    opened = [r for r in caplog.records if "프로세스 안 한도" in r.getMessage()]
    assert len(opened) == 1, "fail-open must be logged, once per minute (not per request)"


def test_local_limiter_hour_window():
    lim = anon_quota._LocalLimiter([(60, 2, 0), (3600, 3, 0)])
    t = 1000.0
    assert lim.check("a", t)[0] and lim.check("a", t + 1)[0]
    ok, wait = lim.check("a", t + 2)
    assert not ok and 1 <= wait <= 61
    assert lim.check("a", t + 70)[0]                 # 분 창이 지났다
    ok, wait = lim.check("a", t + 71)
    assert not ok and wait > 60                      # 시간 창(3회)에 걸린다


# ── 없는 티커 기억 ────────────────────────────────────────────────────────────

def test_missing_ticker_is_not_fetched_again(monkeypatch):
    from backend.routers import ticker as tr
    from backend.db import ticker_analytics_repo as ta
    from backend.services import markets
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: None)
    monkeypatch.setattr(markets, "universe_lookup", lambda t, m=None: None)
    calls = []

    def empty(sym, period):
        calls.append(sym)
        e = pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        return e, e, False
    monkeypatch.setattr(tr, "_chart_history", empty)
    for _ in range(3):
        with pytest.raises(Exception) as ei:
            tr.get_ticker_detail("ZZQQX", period="1y", _auth=None, market="US")
        assert getattr(ei.value, "status_code", None) == 404
    assert calls == ["ZZQQX"], f"the source was asked {len(calls)} times for a ticker it had no data for"


def test_listed_tickers_and_indices_are_not_remembered(monkeypatch):
    from backend.services import markets
    monkeypatch.setattr(markets, "universe_lookup",
                        lambda t, m=None: {"ticker": t} if t == "AAPL" else None)
    assert md.remember_missing_ticker("AAPL") is False       # 상장 종목 — 일시 장애일 수 있다
    assert md.remember_missing_ticker("^GSPC") is False      # 지수 — 판정할 목록이 없다
    assert md.remember_missing_ticker("USDKRW=X") is False
    assert md.remember_missing_ticker("ZZQQX") is True
    assert md.is_known_missing("zzqqx") and not md.is_known_missing("AAPL")


def test_remembered_ticker_expires(monkeypatch):
    from backend.services import markets
    monkeypatch.setattr(markets, "universe_lookup", lambda t, m=None: None)
    md.remember_missing_ticker("ZZQQX")
    md._missing["ZZQQX"] -= md._MISSING_TTL + 1
    assert md.is_known_missing("ZZQQX") is False


def test_regime_remembers_and_short_circuits(monkeypatch):
    from backend.routers import signals as sig
    from backend.services import markets
    monkeypatch.setattr(markets, "universe_lookup", lambda t, m=None: None)
    calls = []
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: calls.append(t) or pd.DataFrame())
    for _ in range(2):
        with pytest.raises(Exception) as ei:
            sig.market_regime(ticker="ZZQQX", years=1, window=20, threshold=0.3, market="US")
        assert ei.value.status_code == 400
    assert len(calls) == 1


# ── 저장소 (실DB) ─────────────────────────────────────────────────────────────

def test_windows_count_and_record_in_one_place(live_db):
    from backend.db import get_conn
    bucket = f"test_quote_{uuid.uuid4().hex[:10]}"
    limits = [(60, 2, 100), (3600, 3, 100)]
    try:
        assert rate_limit_repo.check_and_record_windows(bucket, "192.0.2.1", limits) == (True, 0)
        assert rate_limit_repo.check_and_record_windows(bucket, "192.0.2.1", limits) == (True, 0)
        ok, wait = rate_limit_repo.check_and_record_windows(bucket, "192.0.2.1", limits)
        assert ok is False and 1 <= wait <= 61
        # 다른 IP 는 따로 센다
        assert rate_limit_repo.check_and_record_windows(bucket, "192.0.2.2", limits)[0] is True
        # 전체 한도
        tight = [(60, 10, 3)]
        ok, _ = rate_limit_repo.check_and_record_windows(bucket, "192.0.2.3", tight)
        assert ok is False, "global limit (3 hits already in the bucket) did not apply"
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM anon_rate_limit WHERE bucket = %s", (bucket,))
            assert cur.fetchone()[0] == 3, "denied attempts must not be recorded"
    finally:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM anon_rate_limit WHERE bucket = %s", (bucket,))
