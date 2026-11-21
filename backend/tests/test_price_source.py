"""
일봉 출처 라우팅과 DB 증분 수집 (services/price_source.py).

재는 것:
  - 어떤 티커가 FMP / 국채 / yfinance 로 가는가 (Starter 실측 매핑)
  - DB 에 없거나 얕게 쌓인 종목은 보관 기간(5년) 전체를 받아 **교체**한다
  - 이미 있는 종목은 마지막 날짜 며칠 전부터만 받는다 (증분)
  - 겹친 날짜 값이 달라지면(배당·분할로 수정주가 재계산) 5년치를 다시 받아 교체한다
  - 보관 기간보다 앞선 행은 저장하지 않는다
네트워크·DB 없이 fmp 와 market_cache 를 대역으로 바꿔 잰다.
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.services import fmp, price_source as ps

TODAY = date.today()
CUTOFF = ps.retention_cutoff(TODAY)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test-key")


def _frame(days: list[date], closes: list[float]) -> pd.DataFrame:
    idx = pd.to_datetime([d.isoformat() for d in days])
    return pd.DataFrame({"open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": [1000.0] * len(closes)}, index=idx)


class _Recorder:
    def __init__(self):
        self.eod_calls: list[tuple[str, date, bool]] = []
        self.saved: list[tuple[pd.DataFrame, list]] = []
        self.responses: dict[str, pd.DataFrame] = {}

    def eod(self, symbol, start, end=None, *, adjusted):
        self.eod_calls.append((symbol, start, adjusted))
        df = self.responses.get(symbol, pd.DataFrame(columns=["open", "high", "low", "close", "volume"]))
        return df[df.index.date >= start] if len(df) else df

    def save(self, df, vol=None, replace_tickers=None):
        self.saved.append((df.copy(), list(replace_tickers or [])))
        return int(df.notna().sum().sum())


@pytest.fixture
def rec(monkeypatch, key):
    r = _Recorder()
    monkeypatch.setattr(fmp, "eod", r.eod)
    monkeypatch.setattr(mc, "save_prices_to_db", r.save)
    return r


# ── 라우팅 ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ticker, expected", [
    ("AAPL", ("fmp", "AAPL", True)),
    ("BRK-B", ("fmp", "BRK-B", True)),
    ("XLK", ("fmp", "XLK", True)),
    ("^GSPC", ("fmp", "^GSPC", False)),
    ("^VIX", ("fmp", "^VIX", False)),
    ("BTC-USD", ("fmp", "BTCUSD", False)),
    ("USDKRW=X", ("fmp", "USDKRW", False)),
    ("GC=F", ("fmp", "GCUSD", False)),
    ("^TNX", ("treasury", "year10")),
    ("^IRX", ("treasury", "month3")),
    ("CL=F", ("yf",)),            # WTI — Starter 402
    ("NG=F", ("yf",)),
    ("DX-Y.NYB", ("yf",)),
    ("005930.KS", ("yf",)),
    ("^KS11", ("yf",)),
])
def test_each_ticker_goes_to_the_source_starter_allows(key, ticker, expected):
    assert ps.route(ticker) == expected


def test_without_a_key_everything_stays_on_yfinance():
    """키가 없으면(테스트 기본·키 미설정 로컬) 예전 경로 그대로다."""
    assert ps.route("AAPL") == ("yf",)
    assert ps.fmp_symbol("AAPL") is None


# ── 증분 수집 ─────────────────────────────────────────────────────────────────

def test_a_new_ticker_is_loaded_for_the_whole_retention_window(rec, monkeypatch):
    days = [CUTOFF - timedelta(days=3), CUTOFF + timedelta(days=1), TODAY - timedelta(days=2)]
    rec.responses["AAPL"] = _frame(days, [10.0, 11.0, 12.0])
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {})

    out = ps.refresh_prices(["AAPL"])

    assert rec.eod_calls == [("AAPL", CUTOFF, True)]
    saved, replaced = rec.saved[-1]
    assert replaced == ["AAPL"], "a first load must replace whatever the old source left"
    assert saved.index.min().date() >= CUTOFF, "rows older than the retention window were stored"
    assert out["replaced"] == ["AAPL"]


def test_an_existing_ticker_fetches_only_the_tail(rec, monkeypatch):
    last = TODAY - timedelta(days=3)
    recent = {last - timedelta(days=1): 50.0, last: 51.0}
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {
        "AAPL": {"first": CUTOFF, "last": last, "recent": recent}})
    rec.responses["AAPL"] = _frame([last - timedelta(days=1), last, TODAY - timedelta(days=1)],
                                   [50.0, 51.0, 52.0])

    out = ps.refresh_prices(["AAPL"])

    assert [c[1] for c in rec.eod_calls] == [last - timedelta(days=ps._OVERLAP_DAYS)]
    assert rec.saved[-1][1] == [], "an unchanged series must not be replaced"
    assert out["replaced"] == []


def test_a_readjusted_series_is_replaced_in_full(rec, monkeypatch):
    """배당락 뒤 FMP 는 과거 값을 다시 계산한다 — 겹친 날짜가 달라지면 5년치 교체."""
    last = TODAY - timedelta(days=3)
    recent = {last: 100.0}
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {
        "AAPL": {"first": CUTOFF, "last": last, "recent": recent}})
    rec.responses["AAPL"] = _frame([CUTOFF + timedelta(days=2), last, TODAY - timedelta(days=1)],
                                   [40.0, 99.2, 99.5])          # last 가 100 → 99.2 로 조정됨

    out = ps.refresh_prices(["AAPL"])

    starts = [c[1] for c in rec.eod_calls]
    assert starts[-1] == CUTOFF, "the readjusted series was not re-fetched from the cutoff"
    assert rec.saved[-1][1] == ["AAPL"]
    assert out["replaced"] == ["AAPL"]


def test_a_cent_of_rounding_is_not_a_readjustment(rec, monkeypatch):
    last = TODAY - timedelta(days=3)
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {
        "AAPL": {"first": CUTOFF, "last": last, "recent": {last: 12.345}}})
    rec.responses["AAPL"] = _frame([last], [12.35])

    out = ps.refresh_prices(["AAPL"])

    assert out["replaced"] == []


def test_a_shallow_history_is_deepened(rec, monkeypatch):
    """yfinance 시절 2년만 쌓인 종목은 보관 기간 전체를 다시 받는다."""
    last = TODAY - timedelta(days=2)
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {
        "AAPL": {"first": TODAY - timedelta(days=730), "last": last, "recent": {last: 5.0}}})
    rec.responses["AAPL"] = _frame([CUTOFF + timedelta(days=1), last], [4.0, 5.0])

    ps.refresh_prices(["AAPL"])

    assert rec.eod_calls == [("AAPL", CUTOFF, True)]
    assert rec.saved[-1][1] == ["AAPL"]


def test_a_plan_refusal_is_reported_not_retried(rec, monkeypatch):
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {})

    def refuse(symbol, start, end=None, *, adjusted):
        raise fmp.FMPPlanError("402")
    monkeypatch.setattr(fmp, "eod", refuse)

    out = ps.refresh_prices(["AAPL"])

    assert "AAPL" in out["failed"]
    assert out["written"] == 0 and rec.saved == []


def test_yfinance_tickers_keep_the_old_path(rec, monkeypatch):
    """한국 종목은 FMP 로 가지 않는다 — 예전처럼 yfinance 로 받아 upsert."""
    called = {}

    def fake_ohlcv(tickers, period, batch_size=50, inter_batch_sleep=0.0, **kw):
        called["tickers"] = tickers
        idx = pd.to_datetime([(TODAY - timedelta(days=2)).isoformat()])
        return pd.DataFrame({t: [1.0] for t in tickers}, index=idx), pd.DataFrame()
    monkeypatch.setattr(mc, "_yf_download_ohlcv_batched", fake_ohlcv)
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {})

    ps.refresh_prices(["005930.KS"])

    assert called["tickers"] == ["005930.KS"]
    assert rec.eod_calls == []


# ── 보관 기간 정리 ────────────────────────────────────────────────────────────

def test_purge_runs_once_a_day(monkeypatch):
    stamps: dict = {}
    purged = []
    monkeypatch.setattr(mc, "get_common", lambda k: stamps.get(k))
    monkeypatch.setattr(mc, "save_common", lambda k, v, ttl_seconds=0: stamps.__setitem__(k, v))
    monkeypatch.setattr(mc, "purge_old_prices", lambda cutoff: purged.append(cutoff) or 7)

    assert ps.purge_expired_once_a_day() == 7
    assert ps.purge_expired_once_a_day() == 0
    assert purged == [CUTOFF]


def test_a_failed_purge_is_retried_later(monkeypatch):
    stamps: dict = {}
    monkeypatch.setattr(mc, "get_common", lambda k: stamps.get(k))
    monkeypatch.setattr(mc, "save_common", lambda k, v, ttl_seconds=0: stamps.__setitem__(k, v))
    monkeypatch.setattr(mc, "purge_old_prices", lambda cutoff: None)

    assert ps.purge_expired_once_a_day() is None
    assert stamps == {}, "a failed purge must not be stamped as done"


def test_a_series_with_sparse_volume_is_reloaded(rec, monkeypatch):
    """yfinance 시절 행은 거래량이 비어 있다 — 증분으론 안 메워지니 전체를 다시 받는다."""
    last = TODAY - timedelta(days=2)
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {
        "SPY": {"first": CUTOFF, "last": last, "rows": 150, "vol_rows": 8, "recent": {last: 5.0}}})
    rec.responses["SPY"] = _frame([CUTOFF + timedelta(days=1), last], [4.0, 5.0])

    ps.refresh_prices(["SPY"])

    assert rec.eod_calls == [("SPY", CUTOFF, True)]
    assert rec.saved[-1][1] == ["SPY"]


def test_treasury_yields_are_not_reloaded_for_missing_volume(key, monkeypatch):
    """국채 금리는 원래 거래량이 없다 — 그 때문에 매번 5년치를 받으면 안 된다."""
    b = {"first": CUTOFF, "last": TODAY, "rows": 1250, "vol_rows": 0, "recent": {}}
    assert ps._needs_full(b, CUTOFF, has_volume=False) is False


def test_treasury_rates_are_fetched_in_windows(key, monkeypatch):
    """FMP treasury-rates 는 한 요청에 약 90일만 준다 — 5년을 한 번에 달라면 조용히 잘린다."""
    calls = []

    def fake_get(path, **params):
        calls.append((params["from"], params["to"]))
        return [{"date": params["from"], "year10": 4.0, "month3": 4.1}]
    monkeypatch.setattr(fmp, "get", fake_get)

    df = fmp.treasury_rates(TODAY - timedelta(days=400), TODAY)

    assert len(calls) >= 5, f"one call cannot cover 400 days: {calls}"
    spans = [(date.fromisoformat(b) - date.fromisoformat(a)).days for a, b in calls]
    assert max(spans) <= 90
    assert date.fromisoformat(calls[0][0]) == TODAY - timedelta(days=400)
    assert date.fromisoformat(calls[-1][1]) == TODAY
    assert len(df) == len(calls)


def test_a_series_with_a_hole_in_the_middle_is_reloaded(key):
    """첫·마지막 날짜가 멀쩡해도 사이가 비면(5년에 62행) 전체를 다시 받는다."""
    holey = {"first": CUTOFF, "last": TODAY, "rows": 62, "vol_rows": 0, "recent": {}}
    full = {"first": CUTOFF, "last": TODAY, "rows": 1250, "vol_rows": 0, "recent": {}}
    crypto = {"first": CUTOFF, "last": TODAY, "rows": 1826, "vol_rows": 1826, "recent": {}}
    assert ps._needs_full(holey, CUTOFF, has_volume=False) is True
    assert ps._needs_full(full, CUTOFF, has_volume=False) is False
    assert ps._needs_full(crypto, CUTOFF, has_volume=True) is False
