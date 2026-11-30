"""
일봉으로 그리는 화면은 데이터의 기준일과 '마지막 확정 세션보다 뒤처졌는가' 를 응답에 싣는다.

2026-11-25 02:40 KST (ISSUES R-5): dev DB `market_prices` 에 11-24 한국 행이 KODEX ETF 9종뿐이었다
(야후 일봉에 그 세션이 아직 없음). 시장 국면·기술 차트·페어·신호 점수가 아무 표시 없이 11-23
에서 끝났고 (`/api/signals/regime?ticker=^KS11` 의 마지막 점 4,708.54), 같은 앱의 상단 띠는
11-24 공식 종가 5,006.03 (+6.32%) 이었다. 행을 지어내지 않는다 (§2.6) — 기준일을 밝힌다.

여기서 재는 것
  · data_freshness: 시장은 티커로, 판정 실패는 '모름'(None) 이지 '최신'(False) 이 아니다
  · /regime · /technical-chart · /pairs-auto · /signal-score · /signal-scan 이 as_of·behind·
    expected_as_of 를 싣는다 — 캐시된 응답도 '지금' 기준으로 다시 잰다
  · 기술 차트의 OHLC 캐시(12시간)가 뒤처졌으면 한 번 더 받고, 새 것이 아니면 캐시를 덮지 않는다
네트워크·DB 없이 잰다.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.routers import signals as sig
from backend.services import korea_universe as ku
from backend.services import market_calendar as mcal
from backend.services import market_data as md

NOW = datetime(2026, 11, 25, 2, 50, tzinfo=mcal.KST)          # KRX 11-24 마감 11시간 뒤
KRX_DAYS = frozenset(d.date() for d in pd.bdate_range("2024-11-01", "2026-11-24"))


@pytest.fixture(autouse=True)
def env(monkeypatch):
    md._cache.clear()
    monkeypatch.setattr(mcal, "now_kst", lambda: NOW)
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    monkeypatch.setattr(mc, "get_common", lambda key: None)
    monkeypatch.setattr(mc, "save_common", lambda *a, **k: None)
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    # 기본은 '관측 종가를 못 읽는다' (기준일 확인용 fill=False 조회 — 네트워크에 닿지 않게).
    # 관측치로 기준일을 확인하는 경로는 test_as_of_from_own_observations.py 가 잰다.
    monkeypatch.setattr(sig, "get_close_df", lambda *a, **k: pd.DataFrame())
    yield
    md._cache.clear()


def _closes(end: str, n: int = 300, start_price: float = 4_500.0) -> pd.Series:
    idx = pd.bdate_range(end=end, periods=n)
    rng = np.random.default_rng(11)
    return pd.Series(start_price + np.cumsum(rng.normal(0, 25, n)), index=idx)


# ── data_freshness ────────────────────────────────────────────────────────────

def test_freshness_compares_with_the_tickers_own_last_session(monkeypatch):
    f = md.data_freshness("005930.KS", "2026-11-23")
    assert f == {"as_of": "2026-11-23", "expected_as_of": "2026-11-24", "behind": True}
    assert md.data_freshness("^KS11", date(2026, 11, 24))["behind"] is False
    # 미국 종목은 미국 세션 (11-25 10:00 ET → 마지막 확정 11-24)
    monkeypatch.setattr(mcal, "now_et", lambda: datetime(2026, 11, 25, 10, 0, tzinfo=mcal.ET))
    assert md.data_freshness("AAPL", "2026-11-21") == {
        "as_of": "2026-11-21", "expected_as_of": "2026-11-24", "behind": True}
    # 확정 종가가 없는 24시간 자산은 마지막 일봉 날(UTC)과 잰다 — 11-25 10:00 ET = 15:00 UTC →
    # 다 끝난 마지막 일봉은 11-24 (QA 2026-11-30: 주말 봉이 빠진 BTC 국면이 '최신' 이었다).
    # 거래소 휴장일 캘린더가 없는 선물만 예전처럼 판정하지 않는다.
    assert md.data_freshness("BTC-USD", "2026-11-01") == {
        "as_of": "2026-11-01", "expected_as_of": "2026-11-24", "behind": True}
    assert md.data_freshness("GC=F", "2026-11-01") == {
        "as_of": "2026-11-01", "expected_as_of": None, "behind": False}


def test_freshness_unknown_is_none_not_false(monkeypatch):
    assert md.data_freshness("005930.KS", None)["behind"] is None
    monkeypatch.setattr(mcal, "last_completed_kr_session",
                        lambda now=None: (_ for _ in ()).throw(RuntimeError("calendar down")))
    f = md.data_freshness("005930.KS", "2026-11-23")
    assert f["behind"] is None, "캘린더 판정 실패를 '최신' 으로 말했다"
    assert f["as_of"] == "2026-11-23"


# ── 시장 국면 ─────────────────────────────────────────────────────────────────

def test_regime_says_its_data_ends_before_the_last_session(monkeypatch):
    s = _closes("2026-11-23")
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: pd.DataFrame({"^KS11": s}))
    out = sig.market_regime(ticker="^KS11", years=1, window=20, threshold=0.3, market="KR",
                            _quota=None)
    assert out["chart_data"][-1]["date"] == "2026-11-23"
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-23", "2026-11-24", True)

    # 캐시된 응답도 '지금' 기준으로 다시 잰다 — 11-24 장중에는 11-23 이 마지막 확정 세션이다
    monkeypatch.setattr(sig, "get_close_df",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("캐시를 안 읽었다")))
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 11, 24, 10, 0, tzinfo=mcal.KST))
    again = sig.market_regime(ticker="^KS11", years=1, window=20, threshold=0.3, market="KR",
                              _quota=None)
    assert (again["as_of"], again["expected_as_of"], again["behind"]) == \
        ("2026-11-23", "2026-11-23", False)


def test_regime_up_to_date_is_not_behind(monkeypatch):
    s = _closes("2026-11-24")
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: pd.DataFrame({"^KS11": s}))
    out = sig.market_regime(ticker="^KS11", years=1, window=20, threshold=0.3, market="KR",
                            _quota=None)
    assert out["as_of"] == "2026-11-24" and out["behind"] is False


# ── 기술 차트 ─────────────────────────────────────────────────────────────────

def _ohlc(end: str, n: int = 200) -> pd.DataFrame:
    c = _closes(end, n, 180_000.0)
    return pd.DataFrame({"Open": c, "High": c + 500, "Low": c - 500, "Close": c, "Volume": 1e6})


def test_technical_chart_says_its_data_ends_before_the_last_session(monkeypatch):
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: _ohlc("2026-11-23"))
    out = sig.technical_chart(ticker="005930.KS", period="3y", bb_period=20, bb_std=2.0,
                              resistance_lookback=55, _quota=None)
    assert out["series"][-1]["date"] == "2026-11-23"
    assert (out["as_of"], out["behind"], out["expected_as_of"]) == ("2026-11-23", True, "2026-11-24")


def _cached_rows(df: pd.DataFrame) -> list:
    return [{"date": d.strftime("%Y-%m-%d"), "Open": r.Open, "High": r.High, "Low": r.Low,
             "Close": r.Close} for d, r in df.iterrows()]


def test_behind_ohlc_cache_is_fetched_again_and_replaced_by_a_newer_frame(monkeypatch):
    old = _ohlc("2026-11-23")
    saved = []
    monkeypatch.setattr(mc, "get_common", lambda key: _cached_rows(old))
    # 캔들 DB 캐시(`ohlc_df:raw:`) 쓰기만 센다 — 다시 받은 결과를 나누는 공용 캐시(`ohlc_df:refetch:`)는 따로다.
    monkeypatch.setattr(mc, "save_common", lambda key, rows, ttl_seconds=0:
                        saved.append(rows) if key.startswith("ohlc_df:raw:") else None)
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: _ohlc("2026-11-24"))
    df = sig._fetch_ohlc("005930.KS")
    assert df.index.max() == pd.Timestamp("2026-11-24")
    assert saved and saved[0][-1]["date"] == "2026-11-24"


def test_behind_ohlc_cache_is_kept_when_the_source_has_nothing_newer(monkeypatch):
    old = _ohlc("2026-11-23")
    saved = []
    monkeypatch.setattr(mc, "get_common", lambda key: _cached_rows(old))
    # 캔들 DB 캐시(`ohlc_df:raw:`) 쓰기만 센다 — 다시 받은 결과를 나누는 공용 캐시(`ohlc_df:refetch:`)는 따로다.
    monkeypatch.setattr(mc, "save_common", lambda key, rows, ttl_seconds=0:
                        saved.append(rows) if key.startswith("ohlc_df:raw:") else None)
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: _ohlc("2026-11-23"))
    df = sig._fetch_ohlc("005930.KS")
    assert df.index.max() == pd.Timestamp("2026-11-23")
    assert saved == [], "새 세션이 없는 프레임으로 캐시를 덮었다"
    # 다운로드가 실패해도 캐시된 캔들로 그린다 (종가선으로 내려가지 않는다)
    md._cache.clear()
    monkeypatch.setattr(md, "unadjusted_ohlcv",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("yahoo down")))
    assert sig._fetch_ohlc("005930.KS").index.max() == pd.Timestamp("2026-11-23")


def test_current_ohlc_cache_is_not_fetched_again(monkeypatch):
    monkeypatch.setattr(mc, "get_common", lambda key: _cached_rows(_ohlc("2026-11-24")))
    monkeypatch.setattr(md, "unadjusted_ohlcv",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("다시 받았다")))
    assert sig._fetch_ohlc("005930.KS").index.max() == pd.Timestamp("2026-11-24")


# ── 페어 · 신호 점수 · 스캔 ───────────────────────────────────────────────────

def test_precomputed_pairs_say_their_as_of(monkeypatch):
    pre = {"best": {"ticker": "000660.KS", "correlation": 0.8},
           "matches": [{"ticker": "000660.KS", "correlation": 0.8}],
           "chart": [{"date": "2026-11-20", "a": 1, "b": 1, "spread": 0.0},
                     {"date": "2026-11-23", "a": 1, "b": 1, "spread": 0.1}]}
    monkeypatch.setattr(ku, "_fund_lookup", lambda: (set(), {}))
    monkeypatch.setattr(sig, "get_common",
                        lambda key: pre if key.startswith("pairs_precomputed") else None)
    out = sig.pairs_auto(ticker="005930.KS", threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert out["best"]["ticker"] == "000660.KS"
    assert (out["as_of"], out["behind"], out["expected_as_of"]) == ("2026-11-23", True, "2026-11-24")


def test_signal_score_from_the_scan_says_it_is_behind(monkeypatch):
    scored = {"ticker": "005930.KS", "price": 183_100.0, "long": None, "short": None,
              "long_filter_pass": False, "short_filter_pass": False, "insufficient_history": False}
    monkeypatch.setattr(sig, "_load_or_compute_scan",
                        lambda m: {"as_of": "2026-11-20", "scores": {"005930.KS": scored}})
    out = sig.signal_score(ticker="005930.KS", market="KR", _quota=None)
    assert out["basis"] == "scan"
    assert (out["as_of"], out["behind"], out["expected_as_of"]) == ("2026-11-20", True, "2026-11-24")


def test_signal_scan_says_it_is_behind(monkeypatch):
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: {
        "long_picks": [], "short_picks": [], "as_of": "2026-11-20", "scanned": 350, "scores": {}})
    monkeypatch.setattr(ku, "_fund_lookup", lambda: (set(), {}))
    monkeypatch.setattr(ku, "name_map", lambda: {})
    out = sig.signal_scan(top_n=10, market="KR")
    assert (out["as_of"], out["behind"], out["expected_as_of"]) == ("2026-11-20", True, "2026-11-24")
    assert "scores" not in out
