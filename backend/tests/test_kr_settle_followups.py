"""
한국 16:00 KST 확정 규칙의 후속 — 한 곳의 공개 함수, 기대 세션, 재수집 거래량·상한, 확정 전 본문,
미국 조기 폐장의 확정 시각, 야후 차트 요청 수·동시성, 일별 계열의 관측일 보존.

2026-11-27 시세 검토(2B kr-close-16 · live-quotes-macro, 2A brief-calendar)에서 남은 것들:
  · 확정 판정이 `market_data._kr_last_settled_session`(비공개 이름)을 db/·routers 가 끌어다 썼다
    → `market_calendar.last_settled_kr_session` 하나
  · `price_series._is_behind_own_market` 만 15:30 을 기대해 15:30~16:00 의 한국 보유가 '뒤처짐'
  · 확정 전 기록 행을 다시 받을 때 종가만 고치고 동시호가 전 거래량은 그대로 남았다
  · 그 재수집이 가드가 날짜를 받지 못하면(캘린더 구멍·NaN Close) 끝없이 돌았다
  · 15:30~16:00(과 장중)에 만든 종목 상세 본문이 24시간 DB 에 남았다
  · `live_quotes._US_CLOSE_SETTLED` 가 16:20 ET 고정 — 조기 폐장일(13:00)을 몰랐다
  · 데이터 없는 심볼에 차트 요청이 두 번 나갔다 / 묶음당 동시 요청 8 (운영 cpu=2 에서 옛 경로 4)
  · 확정 종가 백필이 국채 금리의 `eod:날짜` 표지를 날짜 없는 'close' 로 덮을 수 있었다
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal
from backend.services import market_data as md

D = date(2026, 11, 27)                     # 금요일 — KRX 개장일, NYSE 조기 폐장일
PREV = date(2026, 11, 26)
AT_1545 = datetime(2026, 11, 27, 15, 45, tzinfo=mcal.KST)
AT_1605 = datetime(2026, 11, 27, 16, 5, tzinfo=mcal.KST)
AT_2000 = datetime(2026, 11, 27, 20, 0, tzinfo=mcal.KST)
KRX_DAYS = frozenset(d.date() for d in pd.bdate_range("2024-11-01", "2026-11-27"))

# 프로세스마다 다른 접두어 — 같은 개발 DB 에 다른 창이 이 파일을 동시에 돌려도 행이 섞이지 않는다
import os as _os
PFX = f"__SETTLEFU{_os.getpid()}_"
KR = PFX + "A.KS"
KR_OK = PFX + "B.KS"


def _freeze(monkeypatch, now: datetime):
    monkeypatch.setattr(mcal, "now_kst", lambda: now)
    monkeypatch.setattr(mcal, "now_et", lambda: now.astimezone(mcal.ET))
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(mc, "datetime", _Frozen)


# ── 1. 공개 함수 하나 ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("now, want", [
    (datetime(2026, 11, 27, 15, 29, tzinfo=mcal.KST), PREV),
    (AT_1545, PREV),
    (AT_1605, D),
    (datetime(2026, 11, 28, 10, 0, tzinfo=mcal.KST), D),      # 토요일
    (datetime(2026, 11, 27, 6, 45, tzinfo=timezone.utc), PREV),  # 15:45 KST 를 UTC 로 물어도
])
def test_last_settled_kr_session_is_public_and_settles_at_1600(monkeypatch, now, want):
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    assert mcal.last_settled_kr_session(now) == want
    assert mcal.is_kr_day_settled(D, now) is (want == D)


def test_db_and_router_layers_do_not_go_through_market_data(monkeypatch):
    """db/market_cache 의 판정은 market_calendar 를 부른다 — market_data 의 옛 이름이 없어도 돈다."""
    _freeze(monkeypatch, AT_1545)

    def boom():
        raise AssertionError("market_data._kr_last_settled_session 을 거쳤다")
    monkeypatch.setattr(md, "_kr_last_settled_session", boom)
    assert mc._kr_settled_session() == PREV
    # 옛 이름은 얇은 별칭으로 남는다 (다른 호출자를 위해)
    monkeypatch.undo()
    _freeze(monkeypatch, AT_1545)
    assert md._kr_last_settled_session() == PREV
    import inspect
    from backend.routers import signals
    assert "_kr_last_settled_session" not in inspect.getsource(signals)
    assert "_kr_last_settled_session" not in inspect.getsource(mc)


# ── 4. 포트폴리오 하루 등락 '뒤처짐' 의 기대 세션 ─────────────────────────────

@pytest.mark.parametrize("now, behind", [(AT_1545, False), (AT_1605, True)])
def test_day_change_behind_check_expects_the_1600_session(monkeypatch, now, behind):
    from backend.services import price_series as ps
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    got = ps._is_behind_own_market("005930.KS", pd.Timestamp(PREV), now)
    assert got is behind, (
        f"{now:%H:%M} KST 에 어제까지 있는 한국 보유를 behind={got} 로 봤다 — 16:00 전 오늘 행은 "
        "저장 가드가 받지 않으므로 기대하면 안 된다")


# ── 2·3. 확정 전 기록 행의 재수집 (실DB) ──────────────────────────────────────

@pytest.fixture
def rows_db(live_db, monkeypatch):
    from backend.db import get_conn
    monkeypatch.setattr(mc, "_kr_repair_tries", {})

    def purge():
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM market_prices WHERE ticker LIKE %s", (PFX + "%",))

    def put(ticker, day, written_at, close=100.0, volume=1000.0):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO market_prices(ticker, price_date, close_price, volume, updated_at)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (ticker, day, close, volume, written_at))

    def read(ticker, day):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT close_price, volume FROM market_prices "
                            "WHERE ticker = %s AND price_date = %s", (ticker, day))
                r = cur.fetchone()
        return None if r is None else (float(r[0]), None if r[1] is None else float(r[1]))

    purge()
    yield put, read
    purge()


def test_repair_without_volume_clears_the_pre_auction_volume(monkeypatch, rows_db):
    """종가만 다시 받는 경로(`with_volume=False`)가 옛 부분 거래량을 남기지 않는다 → 거래량 재수집."""
    put, read = rows_db
    put(KR, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST), volume=1e7)
    put(KR, D, datetime(2026, 11, 27, 15, 45, tzinfo=mcal.KST), close=178_800, volume=9e6)
    # 대조군: 16:00 뒤에 기록된 행은 거래량을 그대로 둔다
    put(KR_OK, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST), volume=1e7)
    put(KR_OK, D, datetime(2026, 11, 27, 16, 10, tzinfo=mcal.KST), close=50_000, volume=7e6)
    _freeze(monkeypatch, AT_2000)
    assert mc.get_stale_tickers([KR, KR_OK], max_age_hours=22) == [KR]

    frame = pd.DataFrame({KR: [179_100.0], KR_OK: [50_000.0]}, index=pd.to_datetime([D]))
    assert mc.save_prices_to_db(frame) == 2
    assert read(KR, D) == (179_100.0, None), (
        "종가는 고쳤는데 15:45 의 동시호가 전 거래량(9e6)이 남았다 — 그 뒤로는 아무 검사도 그 행을 "
        "다시 잡지 않는다")
    assert read(KR_OK, D) == (50_000.0, 7e6)
    assert read(KR, PREV) == (100.0, 1e7)             # 이번 프레임에 없는 날짜는 그대로
    assert mc.get_stale_tickers([KR], max_age_hours=22) == []
    assert mc.get_volume_stale_tickers([KR, KR_OK], min_rows=1) == [KR], (
        "비운 거래량을 거래량 신선도가 잡아 다시 받아야 한다")

    # 거래량을 같이 넘기면 그 값이 든다
    vol = pd.DataFrame({KR: [1.2e7]}, index=pd.to_datetime([D]))
    assert mc.save_prices_to_db(frame[[KR]], volume_df=vol) == 1
    assert read(KR, D) == (179_100.0, 1.2e7)
    assert mc.get_volume_stale_tickers([KR], min_rows=1) == []


def test_repair_is_bounded_with_backoff(monkeypatch, rows_db, caplog):
    """가드가 그 날짜를 받지 못해 행이 그대로면 — 간격을 늘리며 몇 번만 다시 받고 멈춘다."""
    put, _read = rows_db
    put(KR, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST))
    put(KR, D, datetime(2026, 11, 27, 15, 45, tzinfo=mcal.KST))
    _freeze(monkeypatch, AT_2000)
    clock = {"t": 1000.0}
    monkeypatch.setattr(mc, "_repair_clock", lambda: clock["t"])

    def stale():
        return mc.get_stale_tickers([KR], max_age_hours=22) == [KR]

    assert stale()                                    # 1번째
    assert not stale(), "곧바로 다시 물었는데 또 받는다 — 매 페이지 로드·수집마다 같은 종목을 받는다"
    attempts = 1
    with caplog.at_level(logging.WARNING, logger=mc.logger.name):
        for _ in range(20):
            clock["t"] += 6 * 3600                    # 넉넉히 지나도
            if stale():
                attempts += 1
    assert attempts == mc._KR_REPAIR_MAX, f"{attempts}번 다시 받았다 — 상한 {mc._KR_REPAIR_MAX}"
    assert any("마지막" in r.getMessage() for r in caplog.records), "포기한다는 경고가 없다"


# ── 5. 확정 전 종목 상세 본문 ────────────────────────────────────────────────

def _closes(end: date, n: int = 120) -> pd.Series:
    idx = pd.bdate_range(end=end, periods=n)
    rng = np.random.default_rng(5)
    return pd.Series(50_000 + np.cumsum(rng.normal(0, 300, n)).round(-2), index=idx)


def _detail_base(monkeypatch, now):
    from backend.db import ticker_analytics_repo as ta
    from backend.routers import ticker as tr
    _freeze(monkeypatch, now)
    md._cache.clear()
    monkeypatch.setattr(lq, "_kr_daily", {})
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(lq, "_kr_meta_tried", {})
    monkeypatch.setattr(tr, "_long_closes", lambda sym: None)
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: None)
    monkeypatch.setattr(tr, "_kr_dividend_yield", lambda sym, price: None)
    monkeypatch.setattr(tr, "_build_optimizer_block", lambda *a, **k: {})
    return tr, ta


def _cached_body(tr, end: date, provisional_day):
    c = _closes(end)
    rows = [{"date": d.strftime("%Y-%m-%d"), "open": float(v), "high": float(v) + 500,
             "low": float(v) - 500, "close": float(v), "adj_close": float(v), "volume": 1_000_000}
            for d, v in c.items()]
    stats = tr._risk_stats(c, pd.DataFrame({"Volume": [1e6] * len(rows)}, index=c.index))
    return {"ticker": "005930.KS", "period": "1y", "body_version": tr._BODY_VERSION, "ohlcv": rows,
            "ohlc_adjusted": False, "info": {"name": "삼성전자"}, "performance": {"1Y": 1.0},
            "risk": {"volatility": stats["volatility"], "rsi14": stats["rsi14"],
                     "avg_volume": stats["avg_volume"], "current_price": float(c.iloc[-1]),
                     "change_pct": 0.0},
            "var": {"var95": stats["var95"], "return_dist": stats["return_dist"]},
            "quant": {}, "provisional_day": provisional_day}


@pytest.mark.parametrize("now, rebuilt", [(AT_1545, False), (AT_1605, True)])
def test_a_body_built_before_settlement_is_rebuilt_once_the_day_settles(monkeypatch, now, rebuilt):
    tr, ta = _detail_base(monkeypatch, now)
    body = _cached_body(tr, D, D.isoformat())
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: dict(body))
    calls = []

    def chart(sym, period, refresh=False):
        calls.append((sym, refresh))
        raise RuntimeError("야후 막힘")
    monkeypatch.setattr(tr, "_chart_history", chart)
    # 덧씌우기의 최근 봉 — 본문 그대로 (바깥으로 나가지 않는다)
    monkeypatch.setattr(tr, "_overlay_recent_bars", lambda b, sym: {**b, "bars_refresh": {"ok": True}})
    out = tr.get_ticker_detail("005930.KS", period="1y", _auth=None, market="KR")
    assert bool(calls) is rebuilt, (
        f"{now:%H:%M} KST — 15:45 에 만든 본문(마지막 봉 {D})을 "
        + ("확정 뒤에도 그대로 썼다" if rebuilt else "장중인데 다시 만들었다"))
    # 다시 만들지 못하면 그 본문을 덧씌워 낸다 (503 이 아니다)
    assert out["ohlcv"][-1]["date"] == D.isoformat()


def test_a_body_without_the_mark_is_used_as_before(monkeypatch):
    tr, ta = _detail_base(monkeypatch, AT_1605)
    body = _cached_body(tr, PREV, None)
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: dict(body))
    monkeypatch.setattr(tr, "_chart_history", lambda *a: (_ for _ in ()).throw(AssertionError("재계산")))
    monkeypatch.setattr(tr, "_overlay_recent_bars", lambda b, sym: {**b, "bars_refresh": {"ok": True}})
    tr.get_ticker_detail("005930.KS", period="1y", _auth=None, market="KR")


@pytest.mark.parametrize("now, mark", [(AT_1545, D.isoformat()), (AT_1605, None)])
def test_a_fresh_body_records_whether_its_last_bar_was_provisional(monkeypatch, now, mark):
    tr, ta = _detail_base(monkeypatch, now)
    c = _closes(D)
    hist = pd.DataFrame({"Open": c, "High": c + 500, "Low": c - 500, "Close": c,
                         "Volume": np.full(len(c), 1e6)}, index=c.index)
    monkeypatch.setattr(tr, "_chart_history", lambda sym, period: (hist, hist.copy(), False))
    monkeypatch.setattr(tr, "_fundamentals", lambda sym: ({"longName": "삼성전자", "currency": "KRW"}, True))
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: None)
    saved = {}
    monkeypatch.setattr(ta, "save", lambda sym, period, payload: saved.update(payload) or True)
    monkeypatch.setattr(tr, "_overlay_recent_bars", lambda b, sym: {**b, "bars_refresh": {"ok": True}})
    tr.get_ticker_detail("005930.KS", period="1y", _auth=None, market="KR")
    assert saved, "본문을 저장하지 않았다"
    assert saved.get("provisional_day") == mark


# ── 6. 미국 확정 시각 — 조기 폐장 ────────────────────────────────────────────

@pytest.mark.parametrize("written_et, predates", [
    (datetime(2026, 11, 27, 13, 10), True),    # 마감(13:00) 직후 — 아직 수정될 수 있다
    (datetime(2026, 11, 27, 13, 25), False),   # 13:20 뒤 — 확정 (예전 16:20 기준이면 True)
])
def test_us_settle_time_follows_the_early_close(monkeypatch, written_et, predates):
    now = datetime(2026, 11, 27, 18, 0, tzinfo=mcal.ET)
    monkeypatch.setattr(mcal, "now_et", lambda: now)
    written = written_et.replace(tzinfo=mcal.ET)
    real_dt = datetime

    class _Now(real_dt):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)
    import datetime as _dtmod
    monkeypatch.setattr(_dtmod, "datetime", _Now)
    age = (now - written).total_seconds()
    assert lq._predates_last_close("AAPL", {"age_sec": age}) is predates


# ── 7·8. 야후 차트 요청 ──────────────────────────────────────────────────────

def test_a_symbol_with_no_data_costs_one_chart_request(monkeypatch, caplog):
    """yfinance 의 `history_metadata` 속성은 tradingPeriods 가 없으면 5d·1h 를 한 번 더 받는다."""
    import yfinance as yf
    from yfinance.scrapers import history as yh
    requests = []

    def fake_cache(self, period=None, interval="1d", **kw):
        requests.append((self.ticker, period, interval))
        self._history_metadata = {}
        return {"prices": pd.DataFrame(), "meta": {}}

    def fake_history(self, period="1mo", interval="1d", **kw):
        requests.append((self.ticker, period, interval))
        # 빈 응답의 메타 — tradingPeriods 가 없다 (yfinance 가 붙이는 'YF repair?' 만)
        self._history_metadata = {"YF repair?": False}
        return pd.DataFrame()
    import yfinance.base as yb
    monkeypatch.setattr(yb.TickerBase, "_get_ticker_tz", lambda self, *a, **k: "America/New_York")
    monkeypatch.setattr(yh.PriceHistory, "history", fake_history)
    monkeypatch.setattr(yh.PriceHistory, "_get_history_cache", fake_cache, raising=False)
    monkeypatch.setattr(lq, "_settle_kr_with_daily", lambda out, days: None)
    with caplog.at_level(logging.WARNING, logger=lq.logger.name):
        out = lq._poll_yf(["ZZZZNOTREAL"], interval="5m")
    assert out == {}
    assert requests == [("ZZZZNOTREAL", "2d", "5m")], f"요청 {requests} — 하나여야 한다"
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "데이터 없음" in msgs and "KeyError" not in msgs, msgs
    assert yf.Ticker  # (모듈을 실제로 썼다)


def test_poll_threads_follow_the_cpu_count_like_yf_download(monkeypatch):
    import os
    monkeypatch.setattr(lq, "_settle_kr_with_daily", lambda out, days: None)
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    live = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def chart(t, interval):
        with lock:
            live["now"] += 1
            live["peak"] = max(live["peak"], live["now"])
        time.sleep(0.05)
        with lock:
            live["now"] -= 1
        return pd.DataFrame(), {}
    monkeypatch.setattr(lq, "_yf_chart_one", chart)
    lq._poll_yf([f"T{i}" for i in range(24)], interval="5m")
    assert live["peak"] <= 4, f"묶음당 동시 요청 {live['peak']} — cpu=2 에서 yf.download 는 4"
    assert lq._yf_poll_threads(1) == 1
    monkeypatch.setattr(os, "cpu_count", lambda: 32)
    assert lq._yf_poll_threads(100) == 4


# ── 9. 확정 종가 백필이 일별 계열의 관측일을 지운다 ───────────────────────────

def test_backfill_keeps_the_observation_date_of_a_daily_series(monkeypatch):
    from backend.services import price_source
    import backend.db.market_cache as mcm
    saved = {}
    idx = pd.to_datetime([date(2026, 11, 24), date(2026, 11, 25)])
    frames = {"^TNX": pd.DataFrame({"close": [4.91, 4.85]}, index=idx),
              "AAPL": pd.DataFrame({"close": [230.0, 231.0]}, index=idx)}
    monkeypatch.setattr(price_source, "fetch_frames", lambda ts, start: (
        {t: frames[t] for t in ts}, {}))
    monkeypatch.setattr(price_source, "route", lambda t: ("treasury", None) if t == "^TNX" else ("fmp", None))
    monkeypatch.setattr(mcm, "save_prices_to_db", lambda df, *a, **k: len(df))
    monkeypatch.setattr(mcal, "last_completed_session", lambda now=None: date(2026, 11, 25))
    monkeypatch.setattr(lq, "save_quotes", lambda q, source, session: saved.update(
        {t: lq._source_for(v, source) for t, v in q.items()}) or len(q))
    assert lq.backfill_last_close(["^TNX", "AAPL"]) == 2
    assert saved == {"^TNX": "eod:2026-11-25", "AAPL": "close"}, (
        f"{saved} — 국채 금리를 날짜 없는 'close' 로 덮으면 다음 읽기에서 일별 값이 실시간 값처럼 나간다")


# ══════════════════════════════════════════════════════════════════════════════
# 2C 검증 후속 (2026-11-30)
# ══════════════════════════════════════════════════════════════════════════════

# ── R1. 한국 전날 브리프의 세션은 16:00 확정 세션 ────────────────────────────

@pytest.mark.parametrize("now, want", [(AT_1545, PREV), (AT_1605, D)])
def test_kr_brief_session_is_the_settled_session(monkeypatch, now, want):
    """15:45 에 만들면 머리는 오늘인데 숫자(저장 가드가 16:00 전 오늘 행을 받지 않는다)는 전날이었다."""
    from backend.services import daily_report as dr
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    assert dr._brief_session("KR", now) == want


def test_kr_brief_at_1545_does_not_mix_days(monkeypatch):
    from backend.services import daily_report as dr
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    idx = pd.bdate_range(end=PREV, periods=4)
    frame = pd.DataFrame({"005930.KS": [70000, 71000, 72000, 73000], "^KS11": [7000, 7010, 7020, 7034],
                          "^KQ11": [780, 781, 782, 783], "USDKRW=X": [1380, 1381, 1382, 1383]},
                         index=idx, dtype=float)
    monkeypatch.setattr(md, "get_close_df", lambda *a, **k: frame.copy())
    monkeypatch.setattr(dr, "_volatility_entry", lambda market: None)
    out = dr._fetch_price_data({"005930.KS": {"q": 10, "avg": 70000, "sector": "Tech"},
                                "CASH": {"q": 1_000_000}}, "KR", now=AT_1545)
    assert out["__session"] == PREV.isoformat(), (
        f"15:45 브리프의 세션 {out['__session']} — 숫자는 {out['005930.KS']['as_of']} 기준이다")
    assert out["005930.KS"]["as_of"] == out["__session"]


# ── R2. 확정 직후 재계산은 확정 전에 받은 공용 일봉 사본을 쓰지 않는다 ─────────

def test_settlement_rebuild_does_not_reuse_the_pre_settle_chart_frame(monkeypatch):
    from backend.services import shared_cache
    tr, ta = _detail_base(monkeypatch, datetime(2026, 11, 27, 15, 58, tzinfo=mcal.KST))
    cur = {"close": 178_800.0}
    calls = []

    def frame():
        c = _closes(D).copy()
        c.iloc[-1] = cur["close"]
        return pd.DataFrame({"Open": c, "High": c + 500, "Low": c - 500, "Close": c,
                             "Adj Close": c, "Volume": np.full(len(c), 1e6)}, index=c.index)

    class _T:
        def __init__(self, s):
            pass

        def history(self, **k):
            calls.append(cur["close"])
            return frame()
    monkeypatch.setattr(tr.yf, "Ticker", _T)
    monkeypatch.setattr(tr, "_fundamentals", lambda sym: ({"longName": "삼성전자", "currency": "KRW"}, True))
    store = {}
    monkeypatch.setattr(ta, "get_cached", lambda sym, period: dict(store["b"]) if "b" in store else None)
    monkeypatch.setattr(ta, "save", lambda sym, period, payload: store.__setitem__("b", dict(payload)) or True)
    monkeypatch.setattr(tr, "_overlay_recent_bars", lambda b, sym: {**b, "bars_refresh": {"ok": True}})
    key = f"chart_hist:v1:{shared_cache.ticker_market('005930.KS')}:005930.KS:1y"
    shared_cache.forget(key)
    # 공용 캐시의 DB 쪽은 다른 실행이 남긴 사본을 읽지 않게 비운다 — 이 프로세스 메모리 사본만 잰다
    monkeypatch.setattr(mc, "get_common_entries", lambda keys, *a, **k: {})
    try:
        tr.get_ticker_detail("005930.KS", period="1y", _auth=None, market="KR")
        assert store["b"]["provisional_day"] == D.isoformat()

        cur["close"] = 179_100.0                      # 16:01 — 야후에 공식 종가
        _freeze(monkeypatch, datetime(2026, 11, 27, 16, 1, tzinfo=mcal.KST))
        for k in [k for k in md._cache if k.startswith("ticker_detail:")]:
            md._cache.pop(k)
        tr.get_ticker_detail("005930.KS", period="1y", _auth=None, market="KR")
        b = store["b"]
        assert len(calls) == 2, "확정 뒤 재계산이 15:58 에 받은 일봉 사본을 그대로 썼다"
        assert b["ohlcv"][-1]["close"] == 179_100.0 and b.get("provisional_day") is None
    finally:
        shared_cache.forget(key)


@pytest.mark.parametrize("sym, now, want", [
    ("005930.KS", datetime(2026, 11, 27, 15, 58, tzinfo=mcal.KST), 120.0),   # 16:00 까지
    ("005930.KS", datetime(2026, 11, 27, 16, 1, tzinfo=mcal.KST), 300.0),    # 확정 뒤 — 그대로
    ("AAPL", datetime(2026, 11, 27, 12, 58, tzinfo=mcal.ET), 120.0),         # 조기 폐장 13:00
    ("BTC-USD", datetime(2026, 11, 27, 12, 58, tzinfo=mcal.ET), 300.0),
])
def test_chart_cache_life_stops_at_settlement(monkeypatch, sym, now, want):
    from backend.routers import ticker as tr
    monkeypatch.setattr(mcal, "now_kst", lambda: now.astimezone(mcal.KST))
    monkeypatch.setattr(mcal, "now_et", lambda: now.astimezone(mcal.ET))
    assert tr._until_settle(sym, 300) == pytest.approx(want)


# ── R3. NYSE 임시 휴장 ───────────────────────────────────────────────────────

def test_adhoc_nyse_closures_are_not_trading_days():
    assert not mcal.is_us_trading_day(date(2025, 1, 9)), "카터 애도일(2025-01-09)을 거래일로 봤다"
    assert mcal.is_us_trading_day(date(2025, 1, 8)) and mcal.is_us_trading_day(date(2025, 1, 10))
    at = datetime(2025, 1, 9, 18, 0, tzinfo=mcal.ET)
    assert mcal.last_completed_session(at) == date(2025, 1, 8)
    assert mcal.us_market_status(at) == "closed"
    assert not mcal.is_us_trading_day(date(2018, 12, 5))


# ── R4. 시간대가 붙은 시각은 ET 로 읽는다 ─────────────────────────────────────

def test_tz_aware_now_is_read_in_et():
    at = datetime(2026, 11, 25, 20, 30, tzinfo=timezone.utc)      # 15:30 ET — 장중
    assert mcal.us_market_status(at) == "open"
    assert mcal.last_completed_session(at) == date(2026, 11, 24)
    assert mcal.last_completed_session(at.astimezone(mcal.KST)) == date(2026, 11, 24)
    assert mcal.is_us_extended_hours(datetime(2026, 11, 26, 0, 30, tzinfo=timezone.utc))  # 19:30 ET
    # 시간대 없는 시각은 예전처럼 ET 현지 시각
    assert mcal.us_market_status(datetime(2026, 11, 25, 20, 30)) == "post"


# ── R5. 확정 종가 반영은 그 종목의 장이 열려 있으면 건너뛴다 ───────────────────

def test_seed_closing_prices_leaves_open_markets_alone(monkeypatch):
    import backend.db as db
    now = datetime(2026, 11, 27, 10, 0, tzinfo=mcal.KST)       # 한국 장중 · 미국 11-26 20:00 ET(휴장)
    monkeypatch.setattr(mcal, "now_et", lambda: now.astimezone(mcal.ET))
    monkeypatch.setattr(mcal, "now_kst", lambda: now)
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    rows = [("005930.KS", PREV, 100.0, 99.0), ("AAPL", date(2026, 11, 25), 230.0, 229.0)]

    class _C:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return self

        def execute(self, *a, **k):
            pass

        def fetchall(self):
            return rows
    monkeypatch.setattr(db, "is_available", lambda: True)
    monkeypatch.setattr(db, "get_conn", lambda: _C())
    saved = {}
    monkeypatch.setattr(lq, "save_quotes", lambda q, source, session: saved.update(q) or len(q))
    lq.seed_closing_prices()
    assert set(saved) == {"AAPL"}, f"{sorted(saved)} — 한국 장중 스냅샷을 전날 종가로 덮었다"


# ── R6. 신호 점수의 거래량 사본은 확정 시각을 넘기지 않는다 ────────────────────

def test_signal_score_volume_copy_expires_at_settlement(monkeypatch):
    from backend.routers import signals as sig
    sym = "915550.KS"
    _freeze(monkeypatch, datetime(2026, 11, 27, 15, 55, tzinfo=mcal.KST))
    md._cache.clear()
    close = _closes(D, 300)
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: {"as_of": str(PREV), "scores": {}})
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    monkeypatch.setattr(sig, "get_close_df", lambda *a, **k: pd.DataFrame({sym: close}))
    monkeypatch.setattr(mc, "get_volume_from_db", lambda *a, **k: None)
    monkeypatch.setattr(sig.price_source, "route", lambda t: ("fmp", t))
    monkeypatch.setattr(sig.price_source, "ohlcv", lambda t, start: pd.DataFrame(
        {"Close": close, "Volume": 1e6}, index=close.index))
    sig.signal_score(ticker=sym, market="KR", _quota=None)
    _ts, _val, max_age = md._cache[f"signal_score_volume::{sym}"]
    assert max_age is not None and max_age == pytest.approx(300, abs=1), (
        f"15:55 에 받은 거래량 사본의 수명 상한 {max_age} — 16:00 을 넘기면 부분 거래량이 확정 값으로 읽힌다")
    md._cache.clear()
