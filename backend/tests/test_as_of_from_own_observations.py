"""
기준일은 그 종목의 **확정된 실제 관측치**로 정한다 — 2026-11-25 quotes 수정의 적대적 재검토가 재현한 결함.

  1. 기술 차트 캔들 캐시(12시간)에 확정 전 행(장중 부분 봉·15:30~16:00 동시호가 전 일봉)이 들어가
     '11/25 종가 기준 · 최신' 으로 나갔다 → 마지막 확정 세션(한국 16:00 KST · 미국 16:00 ET) 뒤의
     행은 저장하지도, 비교하지도, 차트에 싣지도 않는다
  2. 종목 상세가 '마지막 봉 날짜 ≥ 확정 세션' 만 봤다 — 야후가 11-24 를 빼고 11-25 장중 행만 주면
     ok:true 와 두 세션 변동(+1.97%)을 하루 등락으로 냈다 (공식 11-24 종가 대비 −4.4%).
     새로 계산하는 경로는 behind:false 를 박아 넣었다
  3. 페어·스캔 점수의 기준일이 유니버스를 ffill 한 프레임의 마지막 날이었다 — 자기 데이터는 전
     세션에서 끝난 종목이 '최신' 표지를 받았다
  4. 캘린더가 없는 거래소(.T · .HK · ^N225)를 '최신'(behind=false)으로, 모르는 접미사(.TW · .NS)를
     NYSE 세션으로 쟀다
  5. /regime 이 뒤처진 프레임으로 만든 결과를 장외 3600초 캐시했다
  6. get_close_df 가 프레임을 읽은 **뒤에** 신선도를 재, 그 사이 수집기가 쓰면 뒤처진 프레임을
     호출자의 ttl 동안 캐시했다

네트워크·DB 없이 잰다 (시계·캘린더·야후·공용 캐시는 대역).
"""
from __future__ import annotations

import threading
import types
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from backend import db as _db
from backend.db import market_cache as mc
from backend.db import ticker_analytics_repo as ta
from backend.routers import signals as sig
from backend.routers import ticker as tr
from backend.services import korea_universe as ku
from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal
from backend.services import market_data as md
from backend.services import price_source
from backend.services.trading_signals import pairs_auto_detail, sma_macd_rsi_scan

SYM = "005930.KS"
MON, TUE, WED = date(2026, 11, 23), date(2026, 11, 24), date(2026, 11, 25)
# 오늘(11-25)도 캘린더에 있다 — 관측 캘린더는 야후에 오늘 행이 생기면 오늘을 넣는다 (§2.5).
KRX_DAYS = frozenset(d.date() for d in pd.bdate_range("2024-11-01", "2026-11-25"))


def _kst(h, m=0, day=25):
    return datetime(2026, 11, day, h, m, tzinfo=mcal.KST)


@pytest.fixture
def clock(monkeypatch):
    md._cache.clear()
    now = {"t": _kst(2, 50)}
    monkeypatch.setattr(mcal, "now_kst", lambda: now["t"])
    monkeypatch.setattr(mcal, "now_et", lambda: now["t"].astimezone(mcal.ET))
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    monkeypatch.setattr(lq, "_kr_daily", {})
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(lq, "_kr_meta_tried", {})
    yield now
    md._cache.clear()


# ══════════════════════════════════════════════════════════════════════════════
# 1. 기술 차트 캔들 — 확정된 세션의 봉만
# ══════════════════════════════════════════════════════════════════════════════

def _ohlc(end: str, n: int = 200, last_close: "float | None" = None, extra: "dict | None" = None):
    """end 까지의 확정 일봉 n개 (+ extra = {날짜: 종가} 행)."""
    idx = pd.bdate_range(end=end, periods=n)
    rng = np.random.default_rng(3)
    c = 180_000 + np.cumsum(rng.normal(0, 800, n)).round(-2)
    if last_close is not None:
        c[-1] = last_close
    df = pd.DataFrame({"Open": c, "High": c + 500, "Low": c - 500, "Close": c, "Volume": 1e6}, index=idx)
    for d, close in (extra or {}).items():
        df.loc[pd.Timestamp(d)] = [close, close + 500, close - 500, close, 5e5]
    return df.sort_index()


@pytest.fixture
def common(monkeypatch):
    store: dict = {}
    saves: list = []
    monkeypatch.setattr(mc, "get_common", lambda key: store.get(key))

    def save(key, val, ttl_seconds=0):
        store[key] = val
        saves.append((key, val, ttl_seconds))
    monkeypatch.setattr(mc, "save_common", save)
    return {"store": store, "saves": saves}


def _source(monkeypatch, frame_fn):
    calls = []

    def fake(t, start, end=None):
        calls.append(t)
        f = frame_fn()
        if isinstance(f, Exception):
            raise f
        return f
    monkeypatch.setattr(md, "unadjusted_ohlcv", fake)
    return calls


def _chart(ticker=SYM):
    return sig.technical_chart(ticker=ticker, period="3y", bb_period=20, bb_std=2.0,
                               resistance_lookback=55, _quota=None)


def test_intraday_partial_candle_is_never_stored_and_is_fetched_after_settlement(clock, common, monkeypatch):
    """10:00 KST 에 받은 프레임의 11-25 행은 그 순간의 현재가다 — 저장하지 않는다.
    예전에는 그 행이 12시간 캐시에 들어가 16:30 부터 '11/25 종가' 로 나갔다."""
    clock["t"] = _kst(10, 0)
    src = {"f": _ohlc("2026-11-24", extra={"2026-11-25": 190_000.0})}
    calls = _source(monkeypatch, lambda: src["f"])

    df = sig._fetch_ohlc(SYM)
    assert df.index.max() == pd.Timestamp("2026-11-24"), "장중 부분 봉을 차트에 실었다"
    saved = common["store"][sig._ohlc_db_key(SYM)]
    assert saved[-1]["date"] == "2026-11-24", "장중 부분 봉을 12시간 캐시에 넣었다"
    out = _chart()
    assert out["series"][-1]["date"] == "2026-11-24"
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-24", "2026-11-24", False)

    # 16:30 — 11-25 가 확정됐다. 캐시(11-24 까지)는 그 세션이 없으니 다시 받는다.
    clock["t"] = _kst(16, 30)
    md._cache.clear()
    src["f"] = _ohlc("2026-11-25", last_close=191_000.0)
    df = sig._fetch_ohlc(SYM)
    assert len(calls) == 2, "확정된 11-25 를 다시 받지 않았다"
    assert df.index.max() == pd.Timestamp("2026-11-25") and df["Close"].iloc[-1] == 191_000.0
    assert common["store"][sig._ohlc_db_key(SYM)][-1]["Close"] == 191_000.0
    out = _chart()
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-25", "2026-11-25", False)


def test_pre_auction_close_between_1530_and_1600_is_not_stored(clock, common, monkeypatch):
    """15:35 — 정규장은 끝났지만 야후 한국 일봉은 동시호가 전 값(275,500)일 수 있다 (공식 276,000).
    그 시각의 재수집이 그 값을 다음 날 새벽까지 굳혔다. 16:00 전에는 11-24 가 마지막 확정 세션이다."""
    common["store"][sig._ohlc_db_key(SYM)] = [
        {"date": d.strftime("%Y-%m-%d"), "Open": r.Open, "High": r.High, "Low": r.Low, "Close": r.Close}
        for d, r in _ohlc("2026-11-24").iterrows()]
    clock["t"] = _kst(15, 35)
    src = {"f": _ohlc("2026-11-24", extra={"2026-11-25": 275_500.0})}
    calls = _source(monkeypatch, lambda: src["f"])

    out = _chart()
    assert calls == [], "16:00 전에 '뒤처졌다' 며 동시호가 전 일봉을 받았다"
    assert not common["saves"], "확정 전 일봉으로 캐시를 덮었다"
    assert out["series"][-1]["date"] == "2026-11-24"
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-24", "2026-11-24", False)

    # 16:05 — 확정. 이제 받는다.
    clock["t"] = _kst(16, 5)
    md._cache.clear()
    src["f"] = _ohlc("2026-11-25", last_close=276_000.0)
    df = sig._fetch_ohlc(SYM)
    assert df["Close"].iloc[-1] == 276_000.0
    last_saved = common["store"][sig._ohlc_db_key(SYM)][-1]
    assert (last_saved["date"], last_saved["Close"]) == ("2026-11-25", 276_000.0)


def test_old_cache_with_a_partial_row_is_not_read(clock, common, monkeypatch):
    """예전 코드가 10:00 에 옛 키로 넣은 캐시(11-25 부분 봉 190,000 포함)를 16:30 에 읽지 않는다.
    그 행은 날짜로 가려낼 수 없다 — 16:30 에는 11-25 가 마지막 확정 세션이라 '그 뒤 행' 이 아니다.
    예전에는 그 캐시가 '최신' 으로 통과해 부분 봉이 11-25 종가로 나갔다."""
    rows = [{"date": d.strftime("%Y-%m-%d"), "Open": r.Open, "High": r.High, "Low": r.Low, "Close": r.Close}
            for d, r in _ohlc("2026-11-24", extra={"2026-11-25": 190_000.0}).iterrows()]
    common["store"][f"ohlc_df:raw:{SYM}"] = rows                     # 옛 키
    assert sig._ohlc_db_key(SYM) != f"ohlc_df:raw:{SYM}"
    clock["t"] = _kst(16, 30)
    calls = _source(monkeypatch, lambda: _ohlc("2026-11-25", last_close=191_000.0))
    df = sig._fetch_ohlc(SYM)
    assert calls == [SYM], "부분 봉이 든 옛 캐시를 확정 세션이 있는 것으로 읽었다"
    assert df["Close"].iloc[-1] == 191_000.0


def test_cache_read_drops_rows_after_the_last_settled_session(clock, common, monkeypatch):
    """새 키의 캐시라도 마지막 확정 세션 뒤의 행은 읽을 때 뺀다 (방어)."""
    common["store"][sig._ohlc_db_key(SYM)] = [
        {"date": d.strftime("%Y-%m-%d"), "Open": r.Open, "High": r.High, "Low": r.Low, "Close": r.Close}
        for d, r in _ohlc("2026-11-24", extra={"2026-11-25": 190_000.0}).iterrows()]
    clock["t"] = _kst(15, 0)                                         # 11-25 는 아직 장중
    calls = _source(monkeypatch, lambda: AssertionError("다시 받았다"))
    df = sig._fetch_ohlc(SYM)
    assert calls == [] and df.index.max() == pd.Timestamp("2026-11-24")


def test_us_current_day_row_from_the_source_is_not_stored(clock, common, monkeypatch):
    """미국(FMP /full · 야후)도 같다 — 11:00 ET 의 오늘 행은 확정 종가가 아니다."""
    clock["t"] = datetime(2026, 11, 25, 11, 0, tzinfo=mcal.ET).astimezone(mcal.KST)
    _source(monkeypatch, lambda: _ohlc("2026-11-24", extra={"2026-11-25": 231.45}))
    df = sig._fetch_ohlc("AAPL")
    assert df.index.max() == pd.Timestamp("2026-11-24")
    assert common["store"][sig._ohlc_db_key("AAPL")][-1]["date"] == "2026-11-24"


def test_behind_candles_are_kept_in_memory_only_briefly(clock, common, monkeypatch):
    """마지막 확정 세션이 없는 프레임은 1시간이 아니라 짧게 — 야후가 채우는 대로 반영한다."""
    t = [1_000_000.0]
    monkeypatch.setattr(md.time, "time", lambda: t[0])
    calls = _source(monkeypatch, lambda: _ohlc("2026-11-23"))      # 02:50 — 11-24 가 아직 없다
    sig._fetch_ohlc(SYM)
    t[0] += sig._OHLC_BEHIND_MEM_AGE + 1
    sig._fetch_ohlc(SYM)
    assert len(calls) == 2


# ══════════════════════════════════════════════════════════════════════════════
# 2. 종목 상세 — 확정 세션이 봉 안에 실제로 있어야 한다
# ══════════════════════════════════════════════════════════════════════════════

# 10:00 KST 11-25 의 야후 5일 일봉 — 11-24 가 빠지고 11-25 장중 행이 있다.
DAILY_HOLE = [("2026-11-19", 195_000.0, 198_000.0, 194_000.0, 196_900.0, 15_000_000),
              ("2026-11-20", 188_100.0, 189_300.0, 181_400.0, 183_100.0, 17_713_847),
              ("2026-11-23", 177_600.0, 179_600.0, 171_500.0, 177_500.0, 19_587_800),
              ("2026-11-25", 188_000.0, 190_000.0, 180_000.0, 181_000.0, 9_000_000)]


def _daily(rows) -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows]).tz_localize("Asia/Seoul")
    return pd.DataFrame({"Open": [r[1] for r in rows], "High": [r[2] for r in rows],
                         "Low": [r[3] for r in rows], "Close": [r[4] for r in rows],
                         "Volume": [r[5] for r in rows]}, index=idx)


class _FakeTicker:
    def __init__(self):
        self.history_metadata = None

    def history(self, period=None, interval="1d", auto_adjust=True, **kw):
        # 장중 메타 — 오늘(11-25) 10:00 의 현재가. 그 날은 일봉에 있으므로 메타 봉을 만들지 않는다.
        self.history_metadata = {
            "regularMarketPrice": 181_000.0, "exchangeTimezoneName": "Asia/Seoul",
            "regularMarketTime": int(_kst(10, 0).timestamp())}
        if interval == "1d":
            return _daily(DAILY_HOLE)
        raise AssertionError(f"예상하지 않은 요청: {period} {interval}")


def _body() -> dict:
    idx = pd.bdate_range(end="2026-11-23", periods=120)
    rng = np.random.default_rng(7)
    close = np.round(180_000 + np.cumsum(rng.normal(0, 1_800, len(idx))), -2)
    for d, _o, _h, _l, c, _v in DAILY_HOLE[:3]:
        close[list(idx.strftime("%Y-%m-%d")).index(d)] = c
    rows = [{"date": d.strftime("%Y-%m-%d"), "open": float(c), "high": float(c) + 500,
             "low": float(c) - 500, "close": float(c), "adj_close": float(c), "volume": 1_000_000}
            for d, c in zip(idx, close)]
    return {"ticker": SYM, "period": "1y", "body_version": tr._BODY_VERSION, "ohlcv": rows,
            "ohlc_adjusted": False, "info": {"name": "삼성전자", "div_yield": 1.0},
            "performance": {"1w": 0.0},
            "risk": {"beta": 1.1, "volatility": 30.0, "rsi14": 40.0, "avg_volume": 1_000_000,
                     "current_price": 177_500.0, "change_pct": -3.06},
            "var": {"var95": -2.0, "return_dist": []},
            "quant": {"score": 12, "panic_score": 34, "regime": "횡보"},
            "quant_inputs": {"returnOnEquity": 0.1, "profitMargins": 0.12,
                             "pegRatio": None, "forwardPE": 11.0}}


@pytest.fixture
def detail(clock, monkeypatch):
    clock["t"] = _kst(10, 0)
    monkeypatch.setattr(tr, "_long_closes", lambda sym: None)
    monkeypatch.setattr(tr, "_kr_dividend_yield", lambda sym, price: None)
    monkeypatch.setattr(tr, "_build_optimizer_block", lambda *a, **k: {})
    monkeypatch.setattr(tr.yf, "Ticker", lambda sym: _FakeTicker())
    body = _body()
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: body)
    return body


def test_hole_before_a_live_bar_is_not_ok_and_the_change_is_against_the_official_close(detail):
    lq._kr_meta_close[(SYM, TUE)] = {"day": TUE, "close": 189_400.0, "high": None,
                                     "low": None, "volume": None}
    out = tr.get_ticker_detail(SYM, period="1y", _auth=None, market="KR")
    dates = [r["date"] for r in out["ohlcv"]]
    assert dates[-1] == "2026-11-25" and "2026-11-24" not in dates
    br = out["bars_refresh"]
    assert br["ok"] is False, "마지막 확정 세션(11-24)이 봉에 없는데 ok:true 로 나갔다"
    assert br["behind"] is True and br["missing_date"] == "2026-11-24"
    assert br["expected_date"] == "2026-11-24" and br["live"] is True
    # 등락률은 바로 앞 세션(11-24) 공식 종가 대비 — 11-23 대비(+1.97%) 가 아니다
    assert out["risk"]["change_pct"] == round((181_000 / 189_400 - 1) * 100, 2)
    assert out["risk"]["current_price"] == 181_000.0


def test_hole_without_an_official_close_has_no_change(detail):
    out = tr.get_ticker_detail(SYM, period="1y", _auth=None, market="KR")
    assert out["risk"]["change_pct"] is None, "두 세션 변동을 하루 등락으로 냈다"
    assert out["bars_refresh"]["ok"] is False and out["bars_refresh"]["missing_date"] == "2026-11-24"


def test_fresh_detail_with_a_hole_is_not_hardcoded_ok(clock, monkeypatch):
    """새로 계산하는 경로 — 마지막 봉이 오늘이라 '덧씌울 필요 없음' 이어도 확정 세션을 확인한다."""
    clock["t"] = _kst(10, 0)
    idx = [d for d in pd.bdate_range(end="2026-11-25", periods=121) if d.date() != TUE]
    c = np.linspace(150_000, 177_500, len(idx))
    c[-1] = 181_000.0
    hist = pd.DataFrame({"Open": c, "High": c + 500, "Low": c - 500, "Close": c,
                         "Volume": np.full(len(idx), 1e6)}, index=pd.DatetimeIndex(idx))
    monkeypatch.setattr(tr, "_chart_history", lambda sym, period: (hist, hist.copy(), False))
    monkeypatch.setattr(tr, "_fundamentals", lambda sym: ({"longName": "삼성전자", "currency": "KRW"}, True))
    monkeypatch.setattr(tr, "_long_closes", lambda sym: None)
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: None)    # 52주 미조정 일봉 — 바깥으로 나가지 않게
    monkeypatch.setattr(tr, "_kr_dividend_yield", lambda sym, price: None)
    monkeypatch.setattr(tr, "_build_optimizer_block", lambda *a, **k: {})
    monkeypatch.setattr(ta, "get_cached", lambda *a, **k: None)
    monkeypatch.setattr(ta, "save", lambda *a, **k: True)
    out = tr.get_ticker_detail(SYM, period="1y", _auth=None, market="KR")
    br = out["bars_refresh"]
    assert br["behind"] is True and br["ok"] is False, "새로 계산한 본문에 behind:false 를 박아 넣었다"
    assert br["missing_date"] == "2026-11-24"
    assert out["risk"]["change_pct"] is None


def test_day_change_uses_the_previous_session_not_the_previous_row(clock):
    clock["t"] = _kst(10, 0)
    # 바로 앞 행이 바로 앞 세션이면 그 행 대비
    assert tr._day_change(SYM, [("2026-11-24", 189_400.0), ("2026-11-25", 181_000.0)], 181_000.0) == \
        round((181_000 / 189_400 - 1) * 100, 2)
    # 행이 하나뿐이면 모른다 (0% 가 아니다)
    assert tr._day_change(SYM, [("2026-11-25", 181_000.0)], 181_000.0) is None


# ══════════════════════════════════════════════════════════════════════════════
# 3. 페어·스캔 점수 — 기준일은 그 종목의 실제 관측치로
# ══════════════════════════════════════════════════════════════════════════════

UNIVERSE = [SYM, "000660.KS", "035420.KS"]


def _sparse() -> pd.DataFrame:
    """01:00 KST 의 market_prices — SK하이닉스·NAVER 는 11-24 가 있고 삼성전자는 11-23 에서 끝난다."""
    idx = pd.bdate_range(end="2026-11-24", periods=200)
    rng = np.random.default_rng(5)
    base = np.cumsum(rng.normal(0, 1, 200))
    df = pd.DataFrame({
        SYM:         180_000 + 900 * base + rng.normal(0, 300, 200),
        "000660.KS": 1_100_000 + 5_000 * base + rng.normal(0, 2_000, 200),
        "035420.KS": 200_000 + 600 * base + rng.normal(0, 900, 200),
    }, index=idx).round(0)
    df.loc[pd.Timestamp("2026-11-24"), SYM] = np.nan
    return df


@pytest.fixture
def frames(clock, monkeypatch):
    clock["t"] = _kst(1, 0)
    sparse = _sparse()
    seen = []

    def get_close_df(tickers, period="2y", ttl=300, include_market=True, fill=True):
        seen.append(fill)
        cols = [t for t in tickers if t in sparse.columns]
        f = sparse[cols]
        return f if not fill else f.ffill()          # fill=True = get_prices_from_db 의 ffill
    monkeypatch.setattr(sig, "get_close_df", get_close_df)
    monkeypatch.setattr(sig, "_universe_for", lambda m: list(UNIVERSE))
    monkeypatch.setattr(ku, "_fund_lookup", lambda: (set(), {}))
    sector = lambda key: "Technology" if key.startswith("sector_info::") else None  # noqa: E731
    monkeypatch.setattr(sig, "get_common", sector)
    return {"sparse": sparse, "seen": seen}


def test_precomputed_pair_with_a_forward_filled_tail_is_recomputed(frames, monkeypatch):
    """사전 계산(유니버스 ffill 프레임)의 차트 끝 11-24 는 삼성전자 11-23 종가의 복사본이다."""
    ffilled = frames["sparse"].ffill()
    pre = pairs_auto_detail(SYM, ffilled, UNIVERSE[1:], threshold_pct=5.0, top_n=5)
    assert pre["chart"][-1]["date"] == "2026-11-24"                 # 시나리오 확인: 지어낸 끝
    assert pre["chart"][-1]["a"] == pre["chart"][-2]["a"]
    monkeypatch.setattr(sig, "get_common", lambda key: pre if key.startswith("pairs_precomputed")
                        else ("Technology" if key.startswith("sector_info::") else None))
    out = sig.pairs_auto(ticker=SYM, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert out["chart"][-1]["date"] == "2026-11-23", "ffill 로 지어낸 11-24 점을 그렸다"
    assert all(pts[-1]["date"] == "2026-11-23" for pts in out["charts"].values())
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-23", "2026-11-24", True)


def test_precomputed_pair_whose_tail_is_observed_is_served(frames, monkeypatch):
    """두 종목 모두 실제로 거래된 날에서 끝나면 사전 계산을 그대로 쓴다 (다시 계산하지 않는다)."""
    obs = frames["sparse"].copy()
    obs.loc[pd.Timestamp("2026-11-24"), SYM] = 181_000.0              # 삼성전자도 11-24 가 있다
    pre = pairs_auto_detail(SYM, obs, UNIVERSE[1:], threshold_pct=5.0, top_n=5)
    monkeypatch.setattr(sig, "get_close_df", lambda tickers, **k: obs[[t for t in tickers if t in obs]])
    monkeypatch.setattr(sig, "get_common", lambda key: pre if key.startswith("pairs_precomputed")
                        else ("Technology" if key.startswith("sector_info::") else None))
    monkeypatch.setattr(sig, "pairs_auto_detail",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("다시 계산했다")))
    out = sig.pairs_auto(ticker=SYM, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert (out["as_of"], out["behind"]) == ("2026-11-24", False)


def test_computed_pairs_use_observations_not_a_forward_filled_frame(frames):
    out = sig.pairs_auto(ticker=SYM, threshold_pct=3.0, top_n=2, market="KR", _quota=None)
    assert False in frames["seen"], "페어 계산이 ffill 프레임을 읽었다"
    assert out["chart"][-1]["date"] == "2026-11-23"
    assert (out["as_of"], out["behind"]) == ("2026-11-23", True)


def _scan_from_forward_filled_frame(sparse: pd.DataFrame) -> dict:
    """scheduler._update_signal_scan 과 같이 — ffill 한 유니버스 프레임으로 스캔한다."""
    vol = pd.DataFrame(1e6, index=sparse.index, columns=sparse.columns).where(sparse.notna())
    return sma_macd_rsi_scan(sparse.ffill(), vol, top_n=3, min_history=150, score_all=True)


def test_scan_score_as_of_is_the_tickers_own_last_observation(frames, monkeypatch):
    scan = _scan_from_forward_filled_frame(frames["sparse"])
    assert scan["as_of"] == "2026-11-24"                              # 유니버스 프레임의 날짜
    assert scan["scores"][SYM]["price"] == frames["sparse"][SYM].dropna().iloc[-1]   # 11-23 복사본
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: scan)
    out = sig.signal_score(ticker=SYM, market="KR", _quota=None)
    assert out["basis"] == "scan"
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-23", "2026-11-24", True), \
        "11-23 종가로 낸 점수를 '11/24 종가 기준 · 최신' 으로 표시했다"
    # 자기 데이터가 11-24 까지 있는 종목은 그대로 11-24
    other = sig.signal_score(ticker="000660.KS", market="KR", _quota=None)
    assert (other["as_of"], other["behind"]) == ("2026-11-24", False)


def test_scan_score_stays_on_the_copied_day_after_the_db_gains_that_session(frames, monkeypatch):
    """스캔 뒤에 삼성전자 11-24 행(189,400)이 DB 에 들어왔다 — 날짜는 맞지만 점수는 11-23 값이다."""
    scan = _scan_from_forward_filled_frame(frames["sparse"])
    later = frames["sparse"].copy()
    later.loc[pd.Timestamp("2026-11-24"), SYM] = 189_400.0
    monkeypatch.setattr(sig, "get_close_df", lambda tickers, **k: later[[t for t in tickers if t in later]])
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: scan)
    out = sig.signal_score(ticker=SYM, market="KR", _quota=None)
    assert (out["as_of"], out["behind"]) == ("2026-11-23", True)


def test_scan_score_without_observations_is_not_called_current(frames, monkeypatch):
    scan = {"as_of": "2026-11-24", "scores": {SYM: {"ticker": SYM, "price": 177_500.0}}}
    monkeypatch.setattr(sig, "get_close_df", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: scan)
    out = sig.signal_score(ticker=SYM, market="KR", _quota=None)
    assert out["as_of"] == "2026-11-24" and out["behind"] is None, "확인하지 못한 기준일을 '최신' 이라 했다"


# ══════════════════════════════════════════════════════════════════════════════
# 4. 캘린더가 없는 거래소는 '모름', 모르는 접미사는 NYSE 로 재지 않는다
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("ticker", ["7203.T", "^N225", "0700.HK", "SAP.DE", "2330.TW", "RELIANCE.NS",
                                    "D05.SI", "^TWII", "^BSESN"])
def test_exchanges_without_a_calendar_are_unknown(clock, ticker):
    f = md.data_freshness(ticker, "2026-11-01")
    assert f == {"as_of": "2026-11-01", "expected_as_of": None, "behind": None}, \
        f"{ticker}: 캘린더 없이 '최신'(False) 이라 했거나 NYSE 세션으로 쟀다"


@pytest.mark.parametrize("ticker,expected", [
    # 확정 세션은 없지만 일봉은 날마다 생긴다 — 그 마지막 날(UTC)까지 와야 최신이다 (QA 2026-11-30:
    # 주말 봉이 빠진 BTC-USD 국면이 금요일에서 끝나고도 '최신'). 11-25 02:50 KST = 11-24 17:50 UTC.
    ("BTC-USD", "2026-11-23"), ("USDKRW=X", "2026-11-23"),
    ("GC=F", None),                       # 선물 — 휴장일 캘린더가 없어 잴 수 없다 (예전처럼 False)
])
def test_24h_assets_have_no_settled_session(clock, ticker, expected):
    assert md.data_freshness(ticker, "2026-11-01") == {
        "as_of": "2026-11-01", "expected_as_of": expected, "behind": expected is not None}


@pytest.mark.parametrize("ticker", ["AAPL", "BRK-B", "BRK.B", "^GSPC", "^VIX", "SPY"])
def test_us_forms_use_the_nyse_session(clock, ticker):
    clock["t"] = datetime(2026, 11, 25, 10, 0, tzinfo=mcal.ET).astimezone(mcal.KST)
    assert md.data_freshness(ticker, "2026-11-21")["expected_as_of"] == "2026-11-24"


def test_kr_session_settles_at_1600_not_1530(clock):
    clock["t"] = _kst(15, 45)
    assert md.last_session_for(SYM) == TUE
    clock["t"] = _kst(16, 0)
    assert md.last_session_for(SYM) == WED


# ══════════════════════════════════════════════════════════════════════════════
# 5. /regime — 뒤처진 프레임으로 만든 국면은 짧게만 캐시
# ══════════════════════════════════════════════════════════════════════════════

def test_regime_built_from_a_behind_frame_is_cached_briefly(clock, monkeypatch):
    t = [1_000_000.0]
    monkeypatch.setattr(md.time, "time", lambda: t[0])
    frame = {"end": "2026-11-23"}

    def series():
        idx = pd.bdate_range(end=frame["end"], periods=300)
        return pd.Series(4_500 + np.cumsum(np.random.default_rng(1).normal(0, 25, 300)), index=idx)
    monkeypatch.setattr(sig, "get_close_df", lambda t_, **kw: pd.DataFrame({"^KS11": series()}))
    first = sig.market_regime(ticker="^KS11", years=1, window=20, threshold=0.3, market="KR", _quota=None)
    assert (first["as_of"], first["behind"]) == ("2026-11-23", True)

    frame["end"] = "2026-11-24"                       # 백그라운드 갱신이 11-24 를 썼다
    t[0] += md._BEHIND_FRAME_MAX_AGE + 1
    again = sig.market_regime(ticker="^KS11", years=1, window=20, threshold=0.3, market="KR", _quota=None)
    assert (again["as_of"], again["behind"]) == ("2026-11-24", False), \
        "뒤처진 국면이 장외 3600초 캐시에 남았다"

    # 최신 프레임으로 만든 것은 평소대로 (3600초)
    t[0] += md._BEHIND_FRAME_MAX_AGE + 1
    monkeypatch.setattr(sig, "get_close_df",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("최신 국면을 다시 계산했다")))
    assert sig.market_regime(ticker="^KS11", years=1, window=20, threshold=0.3, market="KR",
                             _quota=None)["as_of"] == "2026-11-24"


# ══════════════════════════════════════════════════════════════════════════════
# 6. get_close_df — 신선도는 프레임을 읽기 **전에**
# ══════════════════════════════════════════════════════════════════════════════

class _SyncThread:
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
    monkeypatch.setattr(md, "threading", types.SimpleNamespace(Thread=_SyncThread, Lock=threading.Lock))
    monkeypatch.setattr(_db, "is_available", lambda: True)
    t = [1_000_000.0]
    monkeypatch.setattr(md.time, "time", lambda: t[0])
    idx = pd.bdate_range(end="2026-11-24", periods=30)
    full = pd.DataFrame({SYM: np.arange(30) + 170_000.0, "000660.KS": np.arange(30) + 1e6}, index=idx)
    state = {"rows": {SYM: full[SYM].iloc[:-1]}, "stale": {SYM}, "reads": 0, "refreshes": [],
             "on_read": None, "full": full, "clock": t}

    def get_prices(tickers, period, fill=True):
        state["reads"] += 1
        cols = {k: v for k, v in state["rows"].items() if k in tickers}
        out = pd.DataFrame(cols) if cols else None
        if state["on_read"]:
            state["on_read"]()
        return out

    def refresh(tickers, period="2y", **kw):
        state["refreshes"].append(list(tickers))
        for tk in tickers:
            if tk not in state["rows"]:                       # 처음 받는 종목 — 끝까지 받는다
                state["rows"][tk] = full[tk]
                state["stale"].discard(tk)
        return {"written": 0, "fetched": len(tickers), "replaced": [], "failed": {}}

    monkeypatch.setattr(mc, "get_prices_from_db", get_prices)
    monkeypatch.setattr(mc, "get_stale_tickers",
                        lambda tickers, max_age_hours=22: [x for x in tickers if x in state["stale"]])
    monkeypatch.setattr(price_source, "refresh_prices", refresh)
    yield state
    md._cache.clear()


def test_a_write_landing_between_the_read_and_the_staleness_check_does_not_pin_the_old_frame(db):
    """수집기(다른 인스턴스·Cloud Scheduler)가 프레임을 읽은 직후 11-24 를 커밋한다 — 세대 번호는
    그대로다. 예전에는 읽은 뒤에 신선도를 재 '신선' 이 나왔고, 11-24 없는 프레임이 1800초 남았다."""
    def collector_commits():
        if db["reads"] == 1:
            db["rows"][SYM] = db["full"][SYM]
            db["stale"].discard(SYM)
    db["on_read"] = collector_commits
    first = md.get_close_df([SYM], period="1y", ttl=1800, include_market=False, fill=False)
    assert first.index.max() == pd.Timestamp("2026-11-23")
    db["clock"][0] += md._BEHIND_FRAME_MAX_AGE + 1
    second = md.get_close_df([SYM], period="1y", ttl=1800, include_market=False, fill=False)
    assert db["reads"] == 2 and second.index.max() == pd.Timestamp("2026-11-24"), \
        "읽는 사이 커밋된 세션이 없는 프레임을 호출자의 ttl 동안 캐시했다"


def test_ticker_fetched_synchronously_is_not_refreshed_again_in_the_background(db):
    """DB 에 없던 종목은 즉시 받는다. 먼저 잰 stale 에 '행 없음' 으로 들어 있지만, 받은 뒤 다시 재
    신선하면 백그라운드에서 또 받지 않고 프레임도 평소대로 캐시한다."""
    db["rows"][SYM] = db["full"][SYM]
    db["stale"] = {"000660.KS"}
    df = md.get_close_df([SYM, "000660.KS"], period="1y", ttl=1800, include_market=False, fill=False)
    assert set(df.columns) == {SYM, "000660.KS"}
    assert db["refreshes"] == [["000660.KS"]], "방금 받은 종목을 백그라운드에서 또 받았다"
    db["clock"][0] += md._BEHIND_FRAME_MAX_AGE + 1
    md.get_close_df([SYM, "000660.KS"], period="1y", ttl=1800, include_market=False, fill=False)
    assert db["reads"] == 2                                  # 처음 읽기 + 신규 종목 읽기 — 그 뒤는 캐시
