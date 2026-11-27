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
    key = f"test:{tag}:KR:005930.KS"
    fetch = _Counter(exc=RuntimeError("rate limited"))
    assert sc.get_or_fetch(key, fetch, ttl=3600, neg_ttl=1) is None
    assert mc.get_common(key) is None                    # 값 자리는 비어 있다
    assert mc.get_common(key + sc.NEG_SUFFIX) is True    # 실패 표식만 짧게
    md._cache.clear()
    assert sc.get_or_fetch(key, fetch, ttl=3600, neg_ttl=1) is None
    assert fetch.calls == 1                              # 다른 인스턴스도 표식을 본다
    time.sleep(1.2)
    md._cache.clear()
    fetch.exc, fetch.value = None, {"ok": True}
    assert sc.get_or_fetch(key, fetch, ttl=3600, neg_ttl=1) == {"ok": True}
    assert fetch.calls == 2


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
