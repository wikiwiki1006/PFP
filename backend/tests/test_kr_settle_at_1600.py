"""
한국 세션은 16:00 KST 에 확정된다 — 저장 가드·신선도·신호 점수·종목 상세가 같은 시각을 쓴다.

2026-11-27 시세 검토 #1 (운영, 20:55 KST): `market_prices` 의 11-27 종가가 삼성전자 178,800 ·
SK하이닉스 1,107,000 이었다. 공식 종가(야후 일봉·메타)는 179,100 · 1,110,000. 수집이 15:30~15:50
사이에 돌아 동시호가 전 값이 저장됐다 — 저장 가드(`save_prices_to_db`)와 신선도
(`get_stale_tickers`)가 15:30(`last_completed_kr_session`)을 썼고, 기준일 표지·기술 차트는
16:00(`market_data.last_session_for`)을 썼다. 그 행은 날짜가 맞아 22시간 '최신' 이었다.
검토 #3: 15:30~16:00 의 종목 상세는 야후의 같은 날 일봉(동시호가 전)을 '장중' 표지 없이 냈다.

여기서 재는 것
  · 15:45 의 오늘 한국 행은 저장하지 않는다 / 16:05 에는 저장한다 (대조군)
  · 15:45 에 어제까지 있는 한국 종목은 stale 이 아니다 — 받아도 가드가 거부할 오늘을 기대하지 않는다
  · 마지막 행이 그 세션 16:00 KST 전에 기록됐으면 stale (옛 가드가 남긴 행을 한 번 다시 받는다),
    16:00 뒤에 기록됐으면 fresh (대조군)
  · 거래량 신선도도 같은 시각
  · 신호 점수 즉석 계산은 15:45 에 오늘 행을 쓰지 않는다
  · 종목 상세는 15:45 의 오늘 봉을 live(부분 봉)로 표시한다, 16:05 에는 아니다
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.services import market_calendar as mcal
from backend.services import market_data as md

D = date(2026, 11, 27)                     # 금요일 — KRX 개장일
PREV = date(2026, 11, 26)
AT_1545 = datetime(2026, 11, 27, 15, 45, tzinfo=mcal.KST)
AT_1605 = datetime(2026, 11, 27, 16, 5, tzinfo=mcal.KST)
AT_2000 = datetime(2026, 11, 27, 20, 0, tzinfo=mcal.KST)
KRX_DAYS = frozenset(d.date() for d in pd.bdate_range("2024-11-01", "2026-11-27"))

PFX = "__SETTLE1600_"
KR = PFX + "A.KS"


def _freeze(monkeypatch, now: datetime):
    """한국 시각과 market_cache 의 '지금'(행 나이 계산)을 함께 고정한다."""
    monkeypatch.setattr(mcal, "now_kst", lambda: now)
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(mc, "datetime", _Frozen)


# ── 저장 가드 (DB 없이 — 넘긴 행을 잡는다) ──────────────────────────────────────

class _FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return self

    def execute(self, *a, **k):
        pass


@pytest.fixture
def captured(monkeypatch):
    import psycopg2.extras
    rows: list = []
    monkeypatch.setattr(mc, "is_available", lambda: True)
    monkeypatch.setattr(mc, "get_conn", lambda: _FakeConn())
    monkeypatch.setattr(psycopg2.extras, "execute_values",
                        lambda cur, sql, batch, *a, **k: rows.extend(batch))
    return rows


def _frame():
    return pd.DataFrame({KR: [100.0, 101.0]}, index=pd.to_datetime([PREV, D]))


def test_today_korean_close_is_not_written_between_1530_and_1600(monkeypatch, captured):
    _freeze(monkeypatch, AT_1545)
    n = mc.save_prices_to_db(_frame())
    assert [r[1] for r in captured] == [PREV], (
        f"15:45 KST 에 오늘({D}) 한국 행을 저장했다 — 야후 일봉은 아직 동시호가 전 값이다: {captured}")
    assert n == 1


def test_today_korean_close_is_written_after_1600(monkeypatch, captured):
    _freeze(monkeypatch, AT_1605)
    assert mc.save_prices_to_db(_frame()) == 2
    assert [r[1] for r in captured] == [PREV, D]


# ── 신선도 (실DB — SQL 까지 잰다) ──────────────────────────────────────────────

@pytest.fixture
def rows_db(live_db):
    from backend.db import get_conn

    def purge():
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM market_prices WHERE ticker LIKE %s", (PFX + "%",))

    def put(ticker, day, written_at, volume=1000.0):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO market_prices(ticker, price_date, close_price, volume, updated_at)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (ticker, day, 100.0, volume, written_at))

    purge()
    yield put
    purge()


def test_before_1600_yesterday_is_the_expected_korean_session(monkeypatch, rows_db):
    """15:45 에 어제까지 있으면 최신이다 — 오늘 행은 16:00 전에는 저장되지 않는다."""
    rows_db(KR, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST))
    _freeze(monkeypatch, AT_1545)
    assert mc.get_stale_tickers([KR], max_age_hours=22) == [], (
        "15:45 에 오늘 세션을 기대했다 — 받아도 가드가 거부하므로 15:30~16:00 내내 헛 수집한다")
    assert mc.get_volume_stale_tickers([KR], min_rows=1) == []


def test_after_1600_yesterday_is_behind(monkeypatch, rows_db):
    """대조군 — 16:05 에는 오늘이 기대 세션이다."""
    rows_db(KR, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST))
    _freeze(monkeypatch, AT_1605)
    assert mc.get_stale_tickers([KR], max_age_hours=22) == [KR]
    assert mc.get_volume_stale_tickers([KR], min_rows=1) == [KR]


def test_a_row_written_before_its_session_settled_is_refetched(monkeypatch, rows_db):
    """옛 가드(15:30)가 15:45 에 남긴 오늘 행 — 날짜는 맞지만 동시호가 전 값일 수 있다."""
    rows_db(KR, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST))
    rows_db(KR, D, datetime(2026, 11, 27, 15, 45, tzinfo=mcal.KST))
    _freeze(monkeypatch, AT_2000)
    assert mc.get_stale_tickers([KR], max_age_hours=22) == [KR], (
        "16:00 전에 기록된 11-27 행을 최신으로 봤다 — 운영에서 178,800(공식 179,100)이 22시간 남았다")


def test_a_row_written_after_settlement_is_fresh(monkeypatch, rows_db):
    """대조군 — 같은 날짜라도 16:00 뒤에 기록됐으면 다시 받지 않는다."""
    rows_db(KR, PREV, datetime(2026, 11, 26, 20, 0, tzinfo=mcal.KST))
    rows_db(KR, D, datetime(2026, 11, 27, 16, 5, tzinfo=mcal.KST))
    _freeze(monkeypatch, AT_2000)
    assert mc.get_stale_tickers([KR], max_age_hours=22) == []


def test_an_old_session_row_written_late_does_not_trigger_the_repair(monkeypatch, rows_db):
    """다음 날 받은 어제 행은 확정 뒤 기록이다 — 시각 비교는 그 행의 날짜 기준이다."""
    rows_db(KR, D, datetime(2026, 11, 28, 9, 0, tzinfo=mcal.KST))
    _freeze(monkeypatch, datetime(2026, 11, 28, 12, 0, tzinfo=mcal.KST))   # 토요일
    assert mc.get_stale_tickers([KR], max_age_hours=22) == []


# ── 신호 점수 즉석 계산 ───────────────────────────────────────────────────────

def _closes(end: date, n: int = 300) -> pd.Series:
    idx = pd.bdate_range(end=end, periods=n)
    rng = np.random.default_rng(3)
    return pd.Series(50_000 + np.cumsum(rng.normal(0, 300, n)), index=idx)


@pytest.mark.parametrize("now, want", [(AT_1545, PREV), (AT_1605, D)])
def test_signal_score_on_demand_uses_the_1600_cutoff(monkeypatch, now, want):
    from backend.routers import signals as sig
    sym = f"9{now.hour}{now.minute}00.KS"           # 시각마다 다른 티커 — 거래량 메모 캐시를 나눈다
    _freeze(monkeypatch, now)
    md._cache.clear()
    close = _closes(D)
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: {"as_of": str(PREV), "scores": {}})
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    monkeypatch.setattr(sig, "get_close_df", lambda *a, **k: pd.DataFrame({sym: close}))
    monkeypatch.setattr(mc, "get_volume_from_db",
                        lambda t, p: pd.DataFrame({sym: pd.Series(1e6, index=close.index)}))
    out = sig.signal_score(ticker=sym, market="KR", _quota=None)
    assert out["basis"] == "on_demand"
    assert out["as_of"] == want.isoformat(), (
        f"{now:%H:%M} KST 즉석 점수의 기준일이 {out['as_of']} — 16:00 전 오늘 행은 동시호가 전 값이다")


# ── 종목 상세: 15:30~16:00 의 오늘 봉은 부분 봉이다 ────────────────────────────

def _detail_env(monkeypatch, now):
    """test_ticker_detail_behind_session 과 같은 대역 — 본문은 11-26 에서, 야후 일봉은 11-27 까지."""
    from backend.db import ticker_analytics_repo as ta
    from backend.routers import ticker as tr
    from backend.services import live_quotes as lq
    _freeze(monkeypatch, now)
    md._cache.clear()
    monkeypatch.setattr(lq, "_kr_daily", {})
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(lq, "_kr_meta_tried", {})
    monkeypatch.setattr(tr, "_long_closes", lambda sym: None)
    monkeypatch.setattr(tr, "_kr_dividend_yield", lambda sym, price: None)
    monkeypatch.setattr(tr, "_build_optimizer_block", lambda *a, **k: {})

    idx = pd.bdate_range(end=PREV, periods=120)
    c = _closes(PREV, 120).round(-2).to_numpy()
    rows = [{"date": d.strftime("%Y-%m-%d"), "open": float(v), "high": float(v) + 500,
             "low": float(v) - 500, "close": float(v), "adj_close": float(v), "volume": 1_000_000}
            for d, v in zip(idx, c)]
    adj = pd.Series(c, index=idx)
    stats = tr._risk_stats(adj, pd.DataFrame({"Volume": [1e6] * len(rows)}, index=idx))
    body = {"ticker": "005930.KS", "period": "1y", "body_version": tr._BODY_VERSION, "ohlcv": rows,
            "ohlc_adjusted": False, "info": {"name": "삼성전자"}, "performance": {},
            "risk": {"volatility": stats["volatility"], "rsi14": stats["rsi14"],
                     "avg_volume": stats["avg_volume"], "current_price": float(c[-1]),
                     "change_pct": 0.0},
            "var": {"var95": stats["var95"], "return_dist": stats["return_dist"]},
            "quant": {}}
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: body)

    last = float(c[-1])
    daily = pd.DataFrame(
        {"Open": [last, last + 100], "High": [last + 500, last + 900], "Low": [last - 500, last - 200],
         "Close": [last, last + 800], "Volume": [1e6, 9e5]},
        index=pd.DatetimeIndex([pd.Timestamp(PREV), pd.Timestamp(D)]).tz_localize("Asia/Seoul"))
    meta = {"regularMarketPrice": last + 800, "exchangeTimezoneName": "Asia/Seoul",
            "regularMarketTime": int(datetime(2026, 11, 27, 6, 30, tzinfo=timezone.utc).timestamp())}

    class _T:
        history_metadata = meta

        def history(self, period=None, interval="1d", **kw):
            if interval != "1d":
                raise AssertionError(f"예상하지 않은 요청: {period} {interval}")
            return daily.copy()

    monkeypatch.setattr(tr.yf, "Ticker", lambda sym: _T())
    # 공용 캐시(DB common_cache)를 건너뛴다 — 공유 개발 DB 에 다른 창이 남긴 `ticker_recent_bars` 행을 읽으면
    # 이 시험의 가짜 야후 일봉 대신 그 행이 나와 결과가 환경에 따라 갈렸다 (2026-12-04, optticker 보고).
    from backend.services import shared_cache as _sc
    monkeypatch.setattr(_sc, "get_or_fetch", lambda key, fetch, **kw: fetch())
    return tr


@pytest.mark.parametrize("now, live", [(AT_1545, True), (AT_1605, False)])
def test_detail_marks_the_pre_settle_korean_bar_live(monkeypatch, now, live):
    tr = _detail_env(monkeypatch, now)
    out = tr.get_ticker_detail("005930.KS", period="1y", _auth=None, market="KR")
    br = out["bars_refresh"]
    assert br["last_date"] == D.isoformat()
    assert br["live"] is live, (
        f"{now:%H:%M} KST 의 오늘 봉 live={br['live']} — 16:00 전 야후 일봉은 동시호가 전 값이라 "
        "확정 봉처럼 내면 그날 종가로 읽힌다")
