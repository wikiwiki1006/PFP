"""
공용 데이터는 외부 API 에서 키마다 한 번만 받고, 그 뒤로는 DB 를 읽는다 (services/shared_cache).

운영 요청(2026-11-27, 항목 6): 사용자가 늘어도 FMP·yfinance 에 같은 정보를 중복으로 요청하지
않게 — 공통 데이터는 처음 한 번만 API 로 받아 DB 에 두고, 다음 요청은 DB 를 쓴다.

여기서 재는 것
  (a) 같은 공용 데이터의 두 번째 요청은 출처를 부르지 않는다 — 프로세스 메모리를 비워도
      (= 다른 Cloud Run 인스턴스·재시작) DB 에 있으면 DB 를 읽는다.          [실DB]
  (b) 동시에 같은 키를 여는 요청은 한 번만 받는다 — 같은 프로세스(락) / 다른 인스턴스
      (common_cache 의 'lease:' 표식).                                          [모킹 + 실DB]
  (c) 실패는 값으로 저장되지 않고 짧게만 기억된다 (§2.3).                       [모킹 + 실DB]
  (d) 실제 호출부의 캐시 키에 시장이 들어간다 (§2.1).                           [모킹]
  그리고 호출부별로: 최근 일봉·장기 종가·실적/배당·뉴스·DB 에 없는 티커 즉시 수집·시세 폴링.
"""
from __future__ import annotations

import json
import threading
import time
import uuid

import pandas as pd
import pytest

from backend import db
from backend.db import market_cache as mc
from backend.services import market_data as md
from backend.services import shared_cache as sc


@pytest.fixture(autouse=True)
def _clean_memory():
    md._cache.clear()
    yield
    md._cache.clear()


class _Counter:
    def __init__(self, value=None, delay=0.0, exc=None):
        self.calls = 0
        self.value = value
        self.delay = delay
        self.exc = exc
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.exc is not None:
            raise self.exc
        return self.value


# ── (b)(c) 프로세스 안 — DB 없이 ───────────────────────────────────────────────

def test_concurrent_requests_in_one_process_fetch_once():
    fetch = _Counter(value={"v": 1}, delay=0.3)
    barrier = threading.Barrier(8)
    out = []

    def worker():
        barrier.wait()
        out.append(sc.get_or_fetch("t:conc", fetch, ttl=60))

    ths = [threading.Thread(target=worker) for _ in range(8)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert fetch.calls == 1
    assert out == [{"v": 1}] * 8


@pytest.mark.parametrize("fetch", [_Counter(exc=RuntimeError("429")), _Counter(value=None)])
def test_failure_is_remembered_only_for_neg_ttl(fetch, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(md.time, "time", lambda: now[0])
    assert sc.get_or_fetch("t:fail", fetch, ttl=3600, neg_ttl=30) is None
    assert sc.get_or_fetch("t:fail", fetch, ttl=3600, neg_ttl=30) is None
    assert fetch.calls == 1                  # 실패 직후의 폭주는 출처에 가지 않는다
    now[0] += 31
    sc.get_or_fetch("t:fail", fetch, ttl=3600, neg_ttl=30)
    assert fetch.calls == 2                  # ttl(1시간)이 아니라 neg_ttl 뒤에 다시 받는다


def test_partial_value_gets_short_ttl(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(md.time, "time", lambda: now[0])
    fetch = _Counter(value={"x": None, "partial": True})
    ttl_of = lambda v: 60 if v.get("partial") else 3600
    sc.get_or_fetch("t:partial", fetch, ttl=3600, ttl_of=ttl_of)
    now[0] += 61
    sc.get_or_fetch("t:partial", fetch, ttl=3600, ttl_of=ttl_of)
    assert fetch.calls == 2


def test_json_safe_drops_nan_for_jsonb():
    import numpy as np
    out = sc.json_safe({"a": float("nan"), "b": np.float64(1.5), "c": [np.int64(2), float("inf")],
                        "d": pd.Timestamp("2026-11-27")})
    assert out == {"a": None, "b": 1.5, "c": [2, None], "d": "2026-11-27T00:00:00"}


# ── (d) 실제 호출부의 키에 시장이 들어간다 ────────────────────────────────────

def test_call_site_keys_include_market(monkeypatch):
    from backend.routers import ticker as tr
    from backend.services import korea_macro

    keys: list[str] = []

    def spy(key, fetch, **kw):
        keys.append(key)
        return None

    monkeypatch.setattr(sc, "get_or_fetch", spy)
    tr._recent_bars("005930.KS")
    tr._recent_bars("AAPL")
    tr._long_history("000660.KS")
    md.get_earnings_dividends(["AAPL", "005930.KS"])
    md.get_portfolio_news(["005930.KS"], market="KR")
    md.get_portfolio_news(["AAPL"], market="US")
    md.get_fred_macro()
    korea_macro.get_korea_macro()
    md._get_sector_etf_df_1mo(market="KR")
    with pytest.raises(RuntimeError):
        tr._yf_info("035420.KS")

    def has(*parts):
        return any(all(p in k for p in parts) for k in keys)

    assert has("ticker_recent_bars", ":KR:", "005930.KS")
    assert has("ticker_recent_bars", ":US:", "AAPL")
    assert has("ticker_long_hist", ":KR:", "000660.KS")
    assert has("earn_div", ":US:", "AAPL") and has("earn_div", ":KR:", "005930.KS")
    assert has("news", ":KR:", "005930.KS") and has("news", ":US:", "AAPL")
    assert has("news", ":KR:MACRO:") and has("news", ":US:MACRO:")
    assert has("fred_macro", ":US") and has("korea_macro", ":KR")
    assert has("sector_etf_1mo", ":KR")
    assert has("yf_info", ":KR:", "035420.KS")


# ── 호출부: 사용자(조합)가 달라도 같은 종목은 한 번 ───────────────────────────

def test_earnings_shared_across_portfolio_combinations(monkeypatch):
    seen: list[str] = []

    def fake_fmp(t, sym):
        seen.append(t)
        return {"ticker": t, "earn_date": "Jan 01", "div_date": "-", "div_yield": None, "_failed": False}

    from backend.services import fmp
    monkeypatch.setattr(fmp, "enabled", lambda: True)
    monkeypatch.setattr(md, "_earnings_dividends_fmp", fake_fmp)
    a = md.get_earnings_dividends(["AAPL", "MSFT"])     # 사용자 A 의 보유
    b = md.get_earnings_dividends(["MSFT", "NVDA"])     # 사용자 B 의 보유
    assert sorted(seen) == ["AAPL", "MSFT", "NVDA"]      # MSFT 는 한 번
    assert all("_failed" not in r for r in a + b)


def test_earnings_failed_row_is_short_lived(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(md.time, "time", lambda: now[0])
    calls = []

    def fake_fmp(t, sym):
        calls.append(t)
        return {"ticker": t, "earn_date": "N/A", "div_date": "-", "div_yield": None, "_failed": True}

    from backend.services import fmp
    monkeypatch.setattr(fmp, "enabled", lambda: True)
    monkeypatch.setattr(md, "_earnings_dividends_fmp", fake_fmp)
    md.get_earnings_dividends(["AAPL"])
    now[0] += md._EARN_FAIL_TTL + 1
    md.get_earnings_dividends(["AAPL"])
    assert calls == ["AAPL", "AAPL"]        # 한 시간이 아니라 2분 뒤에 다시 받는다


def test_news_shared_per_ticker_and_failure_not_cached(monkeypatch):
    from backend.services import daily_report
    calls: list[str] = []
    broken = {"BAD"}

    def fake_news(sym, max_items=2):
        calls.append(sym)
        if sym in broken:
            raise RuntimeError("yahoo down")
        return [{"title": f"{sym} news", "link": f"https://x/{sym}", "_ts": 1}]

    monkeypatch.setattr(daily_report, "_fetch_yf_news", fake_news)
    monkeypatch.setattr(md.yf, "Search", lambda *a, **k: type("S", (), {"news": []})())
    md.get_portfolio_news(["AAPL", "BAD"], market="US")
    md.get_portfolio_news(["AAPL", "MSFT"], market="US")
    assert calls.count("AAPL") == 1 and calls.count("MSFT") == 1
    # 실패한 BAD 는 빈 목록으로 박히지 않는다 — neg_ttl 동안만 기억하고 그 뒤 다시 받는다
    broken.clear()
    for k in list(md._cache):
        if "BAD" in k:
            md._cache.pop(k)
    out = md.get_portfolio_news(["BAD"], market="US")
    assert calls.count("BAD") == 2
    assert any(n["headline"] == "BAD news" for n in out)


# ── 호출부: DB 에 없는 티커의 즉시 수집 ──────────────────────────────────────

def test_sync_refresh_dedupes_and_remembers_empty_ticker(monkeypatch):
    from backend.services import price_source
    calls: list[list[str]] = []

    def fake_refresh(tickers, **kw):
        calls.append(list(tickers))
        time.sleep(0.3)
        return {"written": 0}

    monkeypatch.setattr(price_source, "refresh_prices", fake_refresh)
    monkeypatch.setattr(md, "_sync_inflight", {})
    barrier = threading.Barrier(4)
    fetched: list[list[str]] = []

    def worker():
        barrier.wait()
        fetched.append(md._sync_refresh(["ZZDEAD"], "1y"))

    ths = [threading.Thread(target=worker) for _ in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert calls == [["ZZDEAD"]]             # 동시 요청 넷 → 한 번
    assert sorted(fetched) == [[], [], [], ["ZZDEAD"]]
    md._mark_unfetchable(["ZZDEAD"], present=[])      # 다시 읽은 DB 프레임에도 없었다
    md._sync_refresh(["ZZDEAD", "ZZNEW"], "1y")
    assert calls[-1] == ["ZZNEW"]            # 방금 없던 티커는 쿨다운 동안 다시 받지 않는다


def test_get_close_df_does_not_refetch_a_ticker_the_source_has_no_data_for(monkeypatch):
    """DB 에 없는 티커는 요청 안에서 받는다 — 받아도 없으면 다음 요청(다른 조합)이 또 받지 않는다."""
    from backend import db as _db
    from backend.db import market_cache as _mc
    from backend.services import price_source
    idx = pd.bdate_range(end="2026-11-24", periods=30)
    have = pd.DataFrame({"AAPL": range(30)}, index=idx, dtype=float)
    calls: list[list[str]] = []
    monkeypatch.setattr(md, "_sync_inflight", {})
    monkeypatch.setattr(_db, "is_available", lambda: True)
    monkeypatch.setattr(_mc, "get_stale_tickers", lambda tickers, max_age_hours=22: [])
    monkeypatch.setattr(_mc, "get_prices_from_db",
                        lambda tickers, period, fill=True: have[[t for t in tickers if t in have]]
                        if any(t in have for t in tickers) else None)
    monkeypatch.setattr(_mc, "get_common_entries", lambda keys: {})
    monkeypatch.setattr(_mc, "save_common", lambda *a, **k: None)
    monkeypatch.setattr(price_source, "refresh_prices",
                        lambda tickers, **kw: calls.append(list(tickers)) or {"written": 0})
    md.get_close_df(["AAPL", "ZZGONE"], period="1y", include_market=False)
    md.get_close_df(["AAPL", "ZZGONE", "MSFT"], period="1y", include_market=False)
    assert calls == [["ZZGONE"], ["MSFT"]]


# ── 호출부: 시세 폴링 ────────────────────────────────────────────────────────

def test_get_quotes_concurrent_poll_once(monkeypatch):
    from backend.services import live_quotes as lq
    polled: list[list[str]] = []

    def fake_poll(tickers, interval="1m"):
        polled.append(list(tickers))
        time.sleep(0.3)
        return {t: {"price": 1.0} for t in tickers}

    monkeypatch.setattr(lq, "poll_quotes", fake_poll)
    monkeypatch.setattr(lq, "save_quotes", lambda *a, **k: None)
    monkeypatch.setattr(lq, "_read_snapshot", lambda ts: {})
    barrier = threading.Barrier(5)

    def worker():
        barrier.wait()
        lq.get_quotes(["AAPL"], backfill=False)

    ths = [threading.Thread(target=worker) for _ in range(5)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert sum(1 for p in polled if "AAPL" in p) == 1


# ── (a)(b)(c) 실DB — 인스턴스를 넘는 공유 ─────────────────────────────────────

@pytest.fixture
def tag(live_db):
    t = "zzsc" + uuid.uuid4().hex[:10]
    yield t
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM common_cache WHERE cache_type ILIKE %s",
                        (f"%{t}%",))


def test_db_copy_serves_a_fresh_process(tag):
    key = f"test:{tag}:US:AAPL"
    fetch = _Counter(value={"price": 1.5, "rows": [1, 2]})
    assert sc.get_or_fetch(key, fetch, ttl=300) == {"price": 1.5, "rows": [1, 2]}
    md._cache.clear()                     # 다른 인스턴스 / 재시작
    assert sc.get_or_fetch(key, fetch, ttl=300) == {"price": 1.5, "rows": [1, 2]}
    assert fetch.calls == 1


def test_failure_is_not_stored_as_value_and_neg_expires(tag):
    """실패는 값 자리가 아니라 '<키>::neg' 에만, neg_ttl 동안만 남는다 — 그리고 만료되면 다시 받는다.

    결정적으로 만든 이유 (2026-11-30): 원래 neg_ttl=1 + sleep(1.2) 였고, 누군가 이유를 적지 않고
    neg_ttl=5 + sleep(5.5) 로 바꿨다. 원격 개발 DB 는 get_conn 한 번(ping·문장·커밋)이 ~0.3초라
    첫 호출(읽기·표식·쓰기·해제)과 get_common 두 번만으로 1초가 지나, '다른 인스턴스도 표식을 본다'
    단계에서 표식이 이미 만료돼 출처를 또 부르는 깜빡임이 났을 것이다 — 5초는 그 여유이고, 대가는
    매번 5.5초 잠이었다. 표식의 만료는 DB 시계(`expires_at > NOW()`)라 파이썬 쪽 시계를 멈춰도
    소용없다. 그래서 수명은 넉넉히(600초) 두고, '만료' 는 그 행의 expires_at 을 DB 시계로 과거로
    옮겨 만든다 (+ 이 프로세스의 메모리 사본도 같은 순간에 지운다). 자지 않고, 왕복 지연과 무관하다."""
    key = f"test:{tag}:KR:005930.KS"
    fetch = _Counter(exc=RuntimeError("rate limited"))
    assert sc.get_or_fetch(key, fetch, ttl=3600, neg_ttl=600) is None
    assert mc.get_common(key) is None                    # 값 자리는 비어 있다
    assert mc.get_common(key + sc.NEG_SUFFIX) is True    # 실패 표식만
    left = mc.get_common_entries([key + sc.NEG_SUFFIX])[key + sc.NEG_SUFFIX][1]
    assert 0 < left <= 600                               # 수명은 ttl(3600)이 아니라 neg_ttl
    md._cache.clear()
    assert sc.get_or_fetch(key, fetch, ttl=3600, neg_ttl=600) is None
    assert fetch.calls == 1                              # 다른 인스턴스도 표식을 본다
    with db.get_conn() as conn:                          # 표식 만료 — DB 시계로
        with conn.cursor() as cur:
            cur.execute("UPDATE common_cache SET expires_at = NOW() - interval '1 second' "
                        "WHERE cache_type = %s", (key + sc.NEG_SUFFIX,))
            assert cur.rowcount == 1
    md._cache.clear()                                    # 메모리 사본도 같은 순간에 만료
    fetch.exc, fetch.value = None, {"ok": True}
    assert sc.get_or_fetch(key, fetch, ttl=3600, neg_ttl=600) == {"ok": True}
    assert fetch.calls == 2
    assert mc.get_common(key) == {"ok": True}


def test_other_instance_holding_lease_is_waited_for(tag):
    key = f"test:{tag}:US:MSFT"
    assert mc.try_lease(key, 10, "other-instance") is True
    assert mc.try_lease(key, 10, "me") is False          # 문장 하나로 한쪽만 잡는다

    def other_instance_finishes():
        time.sleep(0.8)
        mc.save_common(key, {"from": "other"}, ttl_seconds=300)
        mc.release_lease(key, "other-instance")

    th = threading.Thread(target=other_instance_finishes)
    th.start()
    fetch = _Counter(value={"from": "me"})
    got = sc.get_or_fetch(key, fetch, ttl=300, lease_seconds=5)
    th.join()
    assert got == {"from": "other"}
    assert fetch.calls == 0
    # 내가 받은 경우엔 표식을 지우고 나간다
    key2 = f"test:{tag}:US:NVDA"
    sc.get_or_fetch(key2, _Counter(value=1), ttl=300)
    assert mc.get_common(mc._LEASE_PREFIX + key2) is None


def test_expired_lease_can_be_taken(tag):
    key = f"test:{tag}:lease"
    assert mc.try_lease(key, 0.5, "a") is True
    time.sleep(0.7)
    assert mc.try_lease(key, 5, "b") is True


def test_recent_bars_second_instance_reads_db(tag, monkeypatch):
    from backend.routers import ticker as tr
    sym = f"{tag.upper()}.KS"
    fetch_calls = []

    def fake_yf(s):
        fetch_calls.append(s)
        return {"2026-11-26": {"date": "2026-11-26", "open": 1.0, "high": 2.0, "low": 0.5,
                               "close": 1.5, "volume": 10}}

    monkeypatch.setattr(tr, "_via_price_source", lambda s: False)
    monkeypatch.setattr(tr, "_recent_bars_yf", fake_yf)
    a = tr._recent_bars(sym)
    md._cache.clear()
    b = tr._recent_bars(sym)
    assert a == b and len(a) == 1
    assert fetch_calls == [sym]


def test_long_history_round_trips_through_db(tag, monkeypatch):
    from backend.routers import ticker as tr
    sym = f"{tag.upper()}.KS"
    idx = pd.date_range("2022-01-03", periods=300, freq="B", tz="Asia/Seoul")
    hist = pd.DataFrame({"Close": range(1, 301), "Dividends": [0.0] * 299 + [361.0]}, index=idx)
    calls = []

    class FakeTicker:
        def __init__(self, s):
            calls.append(s)

        def history(self, **kw):
            return hist

    monkeypatch.setattr(tr, "_via_price_source", lambda s: False)
    monkeypatch.setattr(tr.yf, "Ticker", FakeTicker)
    first = tr._long_history(sym)
    md._cache.clear()
    second = tr._long_history(sym)
    assert calls == [sym]
    assert list(second["closes"].values) == list(first["closes"].values)
    assert second["dividends"].sum() == 361.0


def test_purge_removes_only_long_expired_shared_rows(tag):
    old_shared = f"ticker_long_hist:{tag}:US:OLD"
    fresh_shared = f"ticker_long_hist:{tag}:US:NEW"
    other = f"zzother{tag}:keep"
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            for k, age in ((old_shared, "2 days"), (fresh_shared, "1 hour"), (other, "2 days")):
                cur.execute("INSERT INTO common_cache(cache_type, data, expires_at) "
                            "VALUES (%s, '1'::jsonb, NOW() - %s::interval)", (k, age))
    assert (mc.purge_expired_common(sc.SHARED_PREFIXES, grace_hours=24) or 0) >= 1
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT cache_type FROM common_cache WHERE cache_type = ANY(%s)",
                        ([old_shared, fresh_shared, other],))
            left = {r[0] for r in cur.fetchall()}
    assert left == {fresh_shared, other}


# ── 리뷰 2026-11-27: 펼쳐지는 경로의 DB 왕복 · 표식 수명 · 짧은 실패 · 정리 시점 ─────────────

class _FakeCommonCache:
    """common_cache 를 흉내 낸다 (JSON 왕복 포함). 문장 수를 함수별로 센다."""

    def __init__(self):
        self.rows: dict[str, tuple[str, float]] = {}      # 키 → (JSON, 만료 monotonic)
        self.ttl: dict[str, float] = {}
        self.calls: dict[str, int] = {}
        self._lock = threading.Lock()

    def _n(self, name):
        with self._lock:
            self.calls[name] = self.calls.get(name, 0) + 1

    def _live(self, k):
        r = self.rows.get(k)
        return r is not None and r[1] > time.monotonic()

    def get_common_entries(self, keys):
        self._n("get_common_entries")
        now = time.monotonic()
        return {k: (json.loads(self.rows[k][0]), self.rows[k][1] - now) for k in keys if self._live(k)}

    def save_common(self, key, data, ttl_seconds=3600):
        self._n("save_common")
        self.rows[key] = (json.dumps(data), time.monotonic() + ttl_seconds)
        self.ttl[key] = ttl_seconds

    def save_common_many(self, rows):
        self._n("save_common_many")
        for key, data, t in rows:
            self.rows[key] = (json.dumps(data), time.monotonic() + t)
            self.ttl[key] = t
        return True

    def _take(self, name, ttl, token):
        k = "lease:" + name
        with self._lock:
            if self._live(k):
                return False
            self.rows[k] = (json.dumps(token), time.monotonic() + ttl)
            return True

    def try_lease(self, name, ttl, token):
        self._n("try_lease")
        return self._take(name, ttl, token)

    def try_lease_many(self, names, ttl, token):
        self._n("try_lease_many")
        return {n for n in names if self._take(n, ttl, token)}

    def _drop(self, name, token):
        k = "lease:" + name
        with self._lock:
            if k in self.rows and json.loads(self.rows[k][0]) == token:
                del self.rows[k]

    def release_lease(self, name, token):
        self._n("release_lease")
        self._drop(name, token)

    def release_leases(self, names, token):
        self._n("release_leases")
        for n in names:
            self._drop(n, token)

    def renew_leases(self, pairs, ttl):
        self._n("renew_leases")
        return 0

    def save_and_release(self, rows, names, token):
        self._n("save_and_release")
        for key, data, t in rows:
            self.rows[key] = (json.dumps(data), time.monotonic() + t)
            self.ttl[key] = t
        for n in names:
            self._drop(n, token)
        return True


@pytest.fixture
def fake_cc(monkeypatch):
    f = _FakeCommonCache()
    for name in ("get_common_entries", "save_common", "save_common_many", "try_lease",
                 "try_lease_many", "release_lease", "release_leases", "renew_leases",
                 "save_and_release"):
        monkeypatch.setattr(mc, name, getattr(f, name), raising=False)
    return f


def test_news_fan_out_uses_one_statement_per_step(fake_cc, monkeypatch):
    """종목 20개 뉴스 한 번이 자리마다 DB 왕복 넷(읽기·표식·쓰기·해제)을 12폭으로 열었다 —
    풀이 minconn 넘게 돌려받은 커넥션을 닫아 실측 새 TLS 연결 65개, 23.7초. 이제 묶음당 한 문장씩."""
    from backend.services import daily_report
    monkeypatch.setattr(daily_report, "_fetch_yf_news",
                        lambda sym, max_items=2: [{"title": f"{sym} n", "link": f"https://x/{sym}", "_ts": 1}])
    monkeypatch.setattr(md.yf, "Search", lambda *a, **k: type("S", (), {"news": []})())
    tickers = [f"ZZT{i}" for i in range(20)]
    out = md.get_portfolio_news(tickers, max_per=2, market="US")
    assert out and {n["ticker"] for n in out} <= set(tickers) | {"MACRO"}
    per_key = sum(fake_cc.calls.get(n, 0) for n in ("save_common", "try_lease", "release_lease"))
    assert fake_cc.calls.get("get_common_entries") == 1, fake_cc.calls
    assert per_key == 0, fake_cc.calls
    assert fake_cc.calls.get("try_lease_many") == 1
    # 쓰기+해제는 키가 끝나는 대로 — 끝난 키끼리 한 문장에 묶이므로 키 수 이하 (키마다 쓰기·해제 둘이던 것)
    written = [k for k in fake_cc.rows if not k.startswith("lease:")]
    assert 1 <= fake_cc.calls.get("save_and_release", 0) <= len(written), fake_cc.calls
    assert not [k for k in fake_cc.rows if k.startswith("lease:") and fake_cc._live(k)]   # 다 풀었다

    md._cache.clear()                                            # 다른 인스턴스 — 전부 DB 적중
    fake_cc.calls.clear()
    again = md.get_portfolio_news(tickers, max_per=2, market="US")
    assert again == out
    assert fake_cc.calls == {"get_common_entries": 1}


def test_earnings_fan_out_uses_one_statement_per_step(fake_cc, monkeypatch):
    from backend.services import fmp
    monkeypatch.setattr(fmp, "enabled", lambda: True)
    monkeypatch.setattr(md, "_earnings_dividends_fmp", lambda t, sym: {
        "ticker": t, "earn_date": "Jan 01", "div_date": "-", "div_yield": None, "_failed": False})
    tickers = [f"ZZE{i}" for i in range(12)]
    rows = md.get_earnings_dividends(tickers)
    assert [r["ticker"] for r in rows] == tickers
    assert fake_cc.calls.get("get_common_entries") == 1, fake_cc.calls
    assert sum(fake_cc.calls.get(n, 0) for n in ("save_common", "try_lease", "release_lease")) == 0


def test_dividend_yield_price_failure_is_short_lived_fmp(fake_cc, monkeypatch):
    """배당 이력은 있는데 현재가만 일시적으로 못 받았다 — 배당수익률 '모름' 행이 공용 캐시에
    한 시간(모든 인스턴스·모든 사용자) 박혔다. 실패한 행으로 표시해 짧게만 둔다 (§2.3)."""
    from datetime import timedelta
    from backend.services import fmp
    from backend.services.market_calendar import now_et
    monkeypatch.setenv("FMP_API_KEY", "test")
    t = now_et().date()
    monkeypatch.setattr(fmp, "earnings", lambda sym, limit=8: [])
    monkeypatch.setattr(fmp, "dividends", lambda sym, limit=12: [
        {"date": (t - timedelta(days=10)).isoformat(), "adjDividend": 0.26, "frequency": "Quarterly"}])

    def boom(*a, **k):
        raise RuntimeError("FMP quote 429")
    monkeypatch.setattr("backend.services.live_quotes.get_quotes", boom)
    row = md.get_earnings_dividends(["AAPL"])[0]
    assert row["div_yield"] is None and row["div_date"] != "-"
    assert fake_cc.ttl["earn_div:v1:US:AAPL"] <= md._EARN_FAIL_TTL, fake_cc.ttl


def test_dividend_yield_price_failure_is_short_lived_kr(fake_cc, monkeypatch):
    class FakeTk:
        def __init__(self, s):
            self.calendar = {}
            self.dividends = pd.Series([361.0, 361.0], index=pd.to_datetime(["2026-04-15", "2026-08-15"]))
            self.info = {}
    monkeypatch.setattr(md.yf, "Ticker", FakeTk)
    monkeypatch.setattr(md, "_live_price", lambda t: None)          # 현재가 조회 실패(로그는 남겼다)
    row = md.get_earnings_dividends(["005930.KS"])[0]
    assert row["div_yield"] is None
    assert fake_cc.ttl["earn_div:v1:KR:005930.KS"] <= md._EARN_FAIL_TTL, fake_cc.ttl
    # 현재가가 있으면 그대로 한 시간 (짧은 수명은 실패한 행에만)
    md._cache.clear()
    fake_cc.rows.clear()
    monkeypatch.setattr(md, "_live_price", lambda t: 183_100.0)
    md.get_earnings_dividends(["005930.KS"])
    assert fake_cc.ttl["earn_div:v1:KR:005930.KS"] == 3600


def test_lease_held_by_another_batch_in_this_process_does_not_block(fake_cc):
    """이 프로세스의 묶음이 표식을 쥐고 그 일꾼이 키 락을 기다리는 동안, 키 락을 먼저 쥔 단건
    요청이 DB 에 값이 생기기를 기다리면 서로 기다린다 (최대 30초). 단건은 바로 받는다."""
    key = "t:batch-held"
    assert fake_cc.try_lease_many([key], 10, "batch-token") == {key}
    sc._hold([key], "batch-token", 10)
    try:
        fetch = _Counter(value={"v": 1})
        t0 = time.monotonic()
        assert sc.get_or_fetch(key, fetch, ttl=60) == {"v": 1}
        assert time.monotonic() - t0 < 2
        assert fetch.calls == 1
    finally:
        sc._unhold([key], "batch-token")


def test_first_purge_runs_in_a_freshly_started_process():
    """_last_purge 가 0.0 이라 monotonic 이 6시간을 넘어야 첫 정리를 했다 — 부팅 기준 시계인
    새 인스턴스(Cloud Run 마이크로 VM)는 6시간을 살아야 했고, 0 까지 줄었다 뜨면 영영 안 했다.
    새 프로세스(새 import)에서 시계를 '기동 2분' 으로 두고 본다."""
    import os
    import subprocess
    import sys
    code = (
        "import time\n"
        "time.monotonic = lambda: 120.0\n"
        "from backend.db import market_cache as mc\n"
        "from backend.services import shared_cache as sc\n"
        "calls = []\n"
        "mc.purge_expired_common = lambda prefixes, grace_hours=24: calls.append(1) or 0\n"
        "sc._maybe_purge()\n"
        "print('PURGES', len(calls))\n"
    )
    env = {**os.environ, "PYTHONPATH": os.getcwd()}
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", code], capture_output=True, text=True,
                       timeout=120, env=env, cwd=os.getcwd())
    assert "PURGES 1" in r.stdout, (r.stdout, r.stderr[-2000:])


# ── 실DB: 표식이 값 없이 사라지면 / 받던 쪽이 죽으면 / 살아서 느리면 ─────────────────────

def test_waiter_takes_over_when_holder_releases_without_value(tag):
    """받던 쪽이 성공했지만 값이 DB 에 안 들어갔다 (쓰기 실패·encode 실패·ttl_of<=0). 기다리던
    쪽은 값만 보다가 표식 수명(30초)을 다 채우고서야 직접 받았다."""
    key = f"test:{tag}:US:REL"
    assert mc.try_lease(key, 30, "other") is True

    def other_instance():
        time.sleep(0.5)
        mc.release_lease(key, "other")

    th = threading.Thread(target=other_instance)
    th.start()
    fetch = _Counter(value={"v": 1})
    t0 = time.monotonic()
    got = sc.get_or_fetch(key, fetch, ttl=300)
    dt = time.monotonic() - t0
    th.join()
    assert got == {"v": 1} and fetch.calls == 1
    assert dt < 5, f"표식이 풀린 뒤에도 {dt:.1f}초를 기다렸다"


def test_dead_holder_lease_is_taken_over_when_it_expires(tag):
    """받던 인스턴스가 죽었다 (OOM·축소) — 표식은 남았는데 아무도 밀지 않는다. 표식이 만료되면
    기다리던 쪽이 바로 잡는다 (예전에는 만료와 무관하게 30초를 채웠다)."""
    key = f"test:{tag}:KR:DEAD.KS"
    assert mc.try_lease(key, 2, "dead-instance") is True
    fetch = _Counter(value={"v": 2})
    t0 = time.monotonic()
    got = sc.get_or_fetch(key, fetch, ttl=300)
    dt = time.monotonic() - t0
    assert got == {"v": 2} and fetch.calls == 1
    assert dt < 8, f"죽은 쪽의 표식에 {dt:.1f}초를 기다렸다"
    assert sc.LEASE_SECONDS <= 15        # 죽은 쪽이 남기는 표식의 수명 자체도 짧다


def test_heartbeat_keeps_a_held_lease_alive(tag):
    """살아서 느리게 받는 쪽은 심장박동이 표식을 민다 — 수명의 두 배가 지나도 남이 못 잡는다."""
    key = f"test:{tag}:US:HB"
    assert mc.try_lease(key, 3, "slow") is True
    sc._hold([key], "slow", 3)
    try:
        time.sleep(7)
        assert mc.try_lease(key, 3, "intruder") is False
    finally:
        sc._unhold([key], "slow")
        mc.release_lease(key, "slow")
    time.sleep(3.5)                                   # 놓은 뒤에는 더 밀지 않는다
    assert mc.try_lease(key, 3, "next") is True


def test_waiter_keeps_waiting_while_holder_renews(tag):
    """다른 인스턴스가 표식을 계속 밀며 느리게 받는 중이면 기다렸다가 그 값을 쓴다 (중복 수집 없음)."""
    key = f"test:{tag}:US:SLOW"
    assert mc.try_lease(key, 3, "slow") is True

    def other_instance():                              # 그 인스턴스의 심장박동 (이 프로세스 밖)
        end = time.monotonic() + 7                     # 표식 수명의 두 배 넘게 받는다
        while time.monotonic() < end:
            time.sleep(1)
            mc.renew_leases([(key, "slow")], 3)
        mc.save_common(key, {"from": "slow"}, ttl_seconds=300)
        mc.release_lease(key, "slow")

    th = threading.Thread(target=other_instance)
    th.start()
    fetch = _Counter(value={"from": "me"})
    got = sc.get_or_fetch(key, fetch, ttl=300)
    th.join()
    assert got == {"from": "slow"} and fetch.calls == 0


def test_batch_statements_on_real_db(tag):
    a, b = f"test:{tag}:A", f"test:{tag}:B"
    assert mc.try_lease(b, 30, "other") is True
    assert mc.try_lease_many([a, b, a], 30, "me") == {a}            # 남의 것은 못 잡는다
    assert mc.renew_leases([(a, "me"), (b, "me")], 60) == 1          # 자기 것만 민다
    mc.release_leases([a, b], "me")
    rows = mc.get_common_entries([mc._LEASE_PREFIX + a, mc._LEASE_PREFIX + b])
    assert set(rows) == {mc._LEASE_PREFIX + b}                      # 남의 표식은 그대로
    assert mc.save_common_many([(a, {"x": 1}, 300), (b + "::neg", True, 5), (a, {"x": 2}, 300)])
    rows = mc.get_common_entries([a, b + "::neg"])
    assert rows[a][0] == {"x": 2} and 290 < rows[a][1] <= 300
    assert rows[b + "::neg"][0] is True and rows[b + "::neg"][1] <= 5


# ── 2C (2026-11-30): 키가 끝나는 대로 공개 · 잠금 순서 · 묶음 대기 · 표식 넘겨받기 · 정리 대상 ──────

def test_batch_publishes_each_key_as_soon_as_it_finishes(fake_cc):
    """묶음이 가장 느린 키가 끝날 때까지 모든 키의 값·표식을 쥐고 있었다 — 다른 인스턴스는 이미
    받은 키도 못 보고 기다렸다 (리뷰 실측: 0.56초에 받은 키가 DB 에는 7.01초에 보였다)."""
    fast_key, slow_key = "t:pub:fast", "t:pub:slow"
    fast, slow = _Counter(value={"v": "fast"}), _Counter(value={"v": "slow"}, delay=1.5)
    seen: dict[str, float] = {}
    stop = threading.Event()
    t0 = time.monotonic()

    def watch():                          # 다른 인스턴스가 DB 를 보는 눈
        while not stop.is_set():
            if "value" not in seen and fake_cc._live(fast_key):
                seen["value"] = time.monotonic() - t0
            if "value" in seen and "lease_free" not in seen and not fake_cc._live("lease:" + fast_key):
                seen["lease_free"] = time.monotonic() - t0
            time.sleep(0.01)

    th = threading.Thread(target=watch)
    th.start()
    try:
        out = sc.get_or_fetch_many({fast_key: fast, slow_key: slow}, ttl=60, max_workers=2)
    finally:
        stop.set()
        th.join()
    assert out == {fast_key: {"v": "fast"}, slow_key: {"v": "slow"}}
    assert seen.get("value", 99) < 1.0, seen                 # 느린 키(1.5초)를 기다리지 않았다
    assert seen.get("lease_free", 99) < 1.0, seen
    assert not [k for k in fake_cc.rows if k.startswith("lease:") and fake_cc._live(k)]


def test_batch_failure_marker_is_published_per_key_too(fake_cc):
    bad, slow = "t:pubneg:bad", "t:pubneg:slow"
    seen = {}
    t0 = time.monotonic()

    def slow_fetch():
        time.sleep(1.2)
        seen["neg_at_slow_end"] = fake_cc._live(bad + sc.NEG_SUFFIX)
        return {"v": 1}

    out = sc.get_or_fetch_many({bad: _Counter(exc=RuntimeError("429")), slow: slow_fetch},
                               ttl=60, neg_ttl=30, max_workers=2)
    assert out == {bad: None, slow: {"v": 1}}
    assert seen["neg_at_slow_end"] is True, "실패 표식이 묶음 끝까지 미뤄졌다"
    assert time.monotonic() - t0 < 5


def test_multi_row_statements_lock_in_key_order(monkeypatch):
    """여러 행을 잠그는 문장이 호출자 순서(보유 종목 순서)로 잠갔다 — 겹치는 키를 반대 순서로 가진
    두 인스턴스가 교착했다 (리뷰 실측: 20키 묶음 정·역순 40회 → deadlock 2건, 묶음 값 통째 유실).
    모든 다중 행 문장의 첫 배열 인자(행 키)가 정렬돼 있고, SQL 이 ORDER BY 로 잠금 순서를 못박는지 본다."""
    calls: list[tuple[str, tuple]] = []

    class Cur:
        rowcount = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            calls.append((sql, params))

        def fetchall(self):
            return []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return Cur()

    monkeypatch.setattr(mc, "is_available", lambda: True)
    monkeypatch.setattr(mc, "get_conn", lambda: Conn())
    mc.try_lease_many(["c", "a", "b", "a"], 10, "tok")
    mc.renew_leases([("c", "tok"), ("a", "tok")], 10)
    mc.release_leases(["c", "a", "b"], "tok")
    mc.save_common_many([("c", 1, 5), ("a", 2, 5), ("b", 3, 5)])
    mc.save_and_release([("c", 1, 5), ("a", 2, 5)], ["c", "a"], "tok")
    mc.purge_expired_common(["zeta", "alpha", "mid"])
    assert len(calls) == 7, [c[0][:40] for c in calls]
    for sql, params in calls:
        assert "ORDER BY" in sql, sql
        arrays = [p for p in params if isinstance(p, list)]
        assert arrays, sql
        assert arrays[0] == sorted(arrays[0]), (sql[:60], arrays[0])


def test_batch_waits_for_foreign_keys_with_one_statement_per_tick(fake_cc):
    """다른 인스턴스가 쥔 키 12개를 일꾼마다 따로 0.5초씩 읽었다 (리뷰 실측: 값은 5초에 왔는데
    문장 25개, 동시 커넥션 12개, 10.2초). 이제 묶음이 틱마다 한 문장으로 전부 본다."""
    keys = [f"t:wait:{i}" for i in range(12)]
    assert fake_cc.try_lease_many(keys, 30, "foreign") == set(keys)

    def other_instance():
        time.sleep(1.2)
        fake_cc.save_common_many([(k, {"from": "other", "k": k}, 300) for k in keys])
        fake_cc.release_leases(keys, "foreign")

    th = threading.Thread(target=other_instance)
    th.start()
    fetchers = {k: _Counter(value={"from": "me"}) for k in keys}
    t0 = time.monotonic()
    out = sc.get_or_fetch_many(fetchers, ttl=300, wait_seconds=10, max_workers=12)
    dt = time.monotonic() - t0
    th.join()
    assert out == {k: {"from": "other", "k": k} for k in keys}
    assert sum(f.calls for f in fetchers.values()) == 0           # 중복 수집 없음
    assert dt < 3.5, dt
    # 첫 읽기 1 + 틱(0.5초)마다 1 — 키 수와 무관하다
    assert fake_cc.calls["get_common_entries"] <= 1 + int(dt / sc._POLL_INTERVAL) + 1, fake_cc.calls


def test_batch_takes_over_foreign_keys_released_without_value(fake_cc):
    keys = [f"t:free:{i}" for i in range(4)]
    assert fake_cc.try_lease_many(keys, 30, "foreign") == set(keys)
    timer = threading.Timer(0.6, lambda: fake_cc.release_leases(keys, "foreign"))
    timer.start()
    fetchers = {k: _Counter(value={"me": k}) for k in keys}
    t0 = time.monotonic()
    out = sc.get_or_fetch_many(fetchers, ttl=300, wait_seconds=10, max_workers=4)
    timer.join()
    assert out == {k: {"me": k} for k in keys}
    assert all(f.calls == 1 for f in fetchers.values())
    assert time.monotonic() - t0 < 3
    assert fake_cc.calls.get("try_lease_many", 0) == 3        # 준비 1 + 묶음 처음 1 + 풀린 뒤 한꺼번에 1
    assert fake_cc.calls.get("try_lease", 0) == 0             # 키마다 따로 잡지 않는다
    assert not [k for k in fake_cc.rows if k.startswith("lease:") and fake_cc._live(k)]


def test_waiter_rechecks_in_process_lease_hand_off(fake_cc, monkeypatch):
    """단건 요청 A 가 키 락을 쥐고 남의 표식을 기다리는 사이, 그 표식이 풀리고 **이 프로세스의 묶음**
    C 가 다시 잡았다. C 의 일꾼은 A 가 쥔 키 락을 기다리고 A 는 DB 를 보며 C 를 기다린다 — 둘 다
    wait 를 채웠다 (리뷰 실측 A 6.3초·C 5.3초). 들어올 때 한 번 보던 _held_here 를 매 틱 본다."""
    key = "t:handoff"
    assert fake_cc.try_lease(key, 30, "foreign") is True
    refused = threading.Event()
    real_try = fake_cc.try_lease

    def try_lease(name, ttl, token):
        got = real_try(name, ttl, token)
        if name == key and got is False:
            refused.set()
        return got

    monkeypatch.setattr(mc, "try_lease", try_lease)

    def hand_off():
        assert refused.wait(5)
        fake_cc._drop(key, "foreign")                     # 남의 표식이 풀리고
        assert fake_cc._take(key, 10, "batch-C")          # 이 프로세스의 묶음 C 가 잡았다
        sc._hold([key], "batch-C", 10)

    th = threading.Thread(target=hand_off)
    th.start()
    fetch = _Counter(value={"v": "A"})
    t0 = time.monotonic()
    try:
        got = sc.get_or_fetch(key, fetch, ttl=60, wait_seconds=4)
        dt = time.monotonic() - t0
    finally:
        th.join()
        sc._unhold([key], "batch-C")
    assert got == {"v": "A"} and fetch.calls == 1
    assert dt < 2, f"이 프로세스가 넘겨받은 표식을 {dt:.1f}초 기다렸다"


def test_purge_covers_other_per_ticker_caches_but_nothing_else(tag, monkeypatch):
    """pairs_precomputed·ai_view 처럼 이 모듈을 거치지 않는 종목별 캐시도 만료된 채 쌓였다 (개발 DB 에
    두 달 전 만료된 pairs_precomputed 47행). 정리 대상에 넣되 — 만료 24시간 넘은 행 · 알려진 첫 마디 ·
    만료 있는 행만. 모르는 접두사 · 만료 없는 행 · 갓 만료된 행은 그대로."""
    gone = [f"pairs_precomputed::v9::{tag}::5.0::5", f"ai_view::v1::US::12m::{tag}",
            f"ohlc_df:raw:v2:{tag}", f"sector_info::{tag}", f"news:v1:US:{tag}"]
    kept_recent = f"pairs_precomputed::v9::{tag}recent::5.0::5"
    kept_unknown = f"zzunknown{tag}:x"
    kept_forever = f"ticker_sector:{tag}"
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            for k in gone + [kept_unknown]:
                cur.execute("INSERT INTO common_cache(cache_type, data, expires_at) "
                            "VALUES (%s, '1'::jsonb, NOW() - interval '2 days')", (k,))
            cur.execute("INSERT INTO common_cache(cache_type, data, expires_at) "
                        "VALUES (%s, '1'::jsonb, NOW() - interval '1 hour')", (kept_recent,))
            cur.execute("INSERT INTO common_cache(cache_type, data, expires_at) "
                        "VALUES (%s, '1'::jsonb, NULL)", (kept_forever,))
    used = []
    real = mc.purge_expired_common
    monkeypatch.setattr(mc, "purge_expired_common", lambda p, **k: used.append(list(p)) or real(p, **k))
    monkeypatch.setattr(sc, "_last_purge", [-float("inf")])
    sc._maybe_purge()                                  # 실제로 쓰는 접두사 목록으로
    assert used and set(sc.OTHER_CACHE_PREFIXES) <= set(used[0])
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT cache_type FROM common_cache WHERE cache_type = ANY(%s)",
                        (gone + [kept_recent, kept_unknown, kept_forever],))
            left = {r[0] for r in cur.fetchall()}
    assert left == {kept_recent, kept_unknown, kept_forever}


def test_save_and_release_on_real_db(tag):
    a, b = f"test:{tag}:SR:A", f"test:{tag}:SR:B"
    assert mc.try_lease_many([b, a], 30, "me") == {a, b}
    assert mc.save_and_release([(b, {"x": 1}, 300), (a + "::neg", True, 5)], [b, a], "me") is True
    rows = mc.get_common_entries([a + "::neg", b, mc._LEASE_PREFIX + a, mc._LEASE_PREFIX + b])
    assert set(rows) == {a + "::neg", b}                             # 값은 쓰고 표식은 풀었다
    assert rows[b][0] == {"x": 1}
