"""
포트폴리오 화면 후속 (2026-11 검토) — '시간외 가격' 은 값의 출처로 · 종목 확인 실패는 '없음' 이 아니다.

1) O-3 '시간외' 표시가 시계만 봤다. 시세 경로(FMP quote · yfinance 폴링)는 정규장 값만 주므로
   한국 16:00–18:00 KST · 미국 16:00–20:00 ET 의 실시간가는 대개 그날 정규장 종가인데 '시간외 ·
   확정 종가 아님' 이 붙었다. 이제 시간외 **체결**(스트림 source='ws' + 세션 pre/post)일 때만이다 —
   `live_prices._is_extended_trade` → `_inject_live(extended_out=)` → `/equity-curve` 의 `session`
   (`routers/portfolio._curve_session`), 보유 행은 `extended_hours`.
2) /ticker-exists: yfinance 예외가 False('없음')로 1시간 캐시됐다 → 503, 짧은 실패 대기, 1시간 캐시 없음.
(예전 3) scripts/mark_seed_origin 시험은 지웠다 — 현금 삭제(2026-12-03)로 시드 입금과 그 스크립트가
없어졌다.)
"""
from __future__ import annotations

import types
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi import HTTPException

from backend.services import live_prices as lp
from backend.services import market_calendar as mc
from backend.services import market_data as md

ET = ZoneInfo("America/New_York")


# ── 1) 시간외 출처 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q, want", [
    ({"source": "ws", "session": "post"}, True),
    ({"source": "ws", "session": "pre"}, True),
    ({"source": "ws", "session": "open"}, False),
    ({"source": "poll", "session": "post"}, False),     # FMP quote / yfinance 폴링 = 정규장 값
    ({"source": "close", "session": "closed"}, False),  # 확정 종가 백필
    ({"source": "eod:2026-11-24", "session": "post"}, False),
    ({}, False),
])
def test_only_a_streamed_pre_or_post_tick_is_an_extended_trade(q, want):
    assert lp._is_extended_trade(q) is want


@pytest.fixture
def live_env(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(lp, "_time", types.SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "retry_at": {}, "day": None})
    monkeypatch.setattr(mc, "price_can_move", lambda t: True)
    return now


def _quotes(rows):
    def fake(need, **kw):
        return {t: dict(rows[t], age_sec=0.0) for t in need if t in rows}
    return fake


def test_live_prices_remember_which_values_are_extended_trades(live_env, monkeypatch):
    from backend.services import live_quotes as lq
    monkeypatch.setattr(lq, "get_quotes", _quotes({
        "AAPL": {"price": 231.0, "source": "poll", "session": "post"},     # 장 마감 뒤 FMP = 정규장 종가
        "NVDA": {"price": 151.0, "source": "ws", "session": "post"},       # 스트림의 애프터마켓 체결
    }))
    out = lp._get_live_prices(["AAPL", "NVDA"])
    assert out == {"AAPL": 231.0, "NVDA": 151.0}                 # 반환 모양은 그대로 (가격만)
    assert lp._live_extended(out) == {"NVDA"}


def test_inject_live_reports_the_extended_cells(monkeypatch):
    day = pd.Timestamp("2026-11-24")
    df = pd.DataFrame({"AAPL": [230.0], "NVDA": [150.0]}, index=pd.DatetimeIndex([pd.Timestamp("2026-11-23")]))
    monkeypatch.setattr(lp, "_get_live_prices", lambda t: {"AAPL": 231.0, "NVDA": 151.0})
    monkeypatch.setattr(lp, "_get_settled_closes", lambda t: {})
    monkeypatch.setattr(lp, "_live_extended", lambda tickers: {"NVDA"} & set(tickers))
    monkeypatch.setattr(lp, "_session_today", lambda t: day)
    monkeypatch.setattr(mc, "price_can_move", lambda t: True)
    ext: dict = {}
    out = lp._inject_live(df, market="US", extended_out=ext)
    assert ext == {"NVDA": "2026-11-24"}
    assert out.loc[day, "AAPL"] == 231.0 and out.loc[day, "NVDA"] == 151.0
    # 묻지 않으면 예전과 같다
    assert lp._inject_live(df, market="US").loc[day, "NVDA"] == 151.0


def test_equity_curve_marks_post_only_for_an_extended_trade(monkeypatch):
    """라우터 → 계산기까지: 17:30 ET 의 같은 곡선이 정규장 종가면 'closed', 시간외 체결이면 'post'."""
    from backend.routers import portfolio as prt
    from backend.services import portfolio_calculator as pc
    idx = pd.DatetimeIndex(pd.to_datetime(["2026-11-20", "2026-11-23", "2026-11-24"]))
    frame = pd.DataFrame({"AAPL": [100.0, 101.0, 102.0], "^GSPC": [4000.0, 4001.0, 4002.0],
                          "^VIX": [15.0, 15.0, 15.0]}, index=idx)
    log = [{"date": "2026-11-20", "ticker": "AAPL", "type": "ADD", "q": 5, "price": 100.0}]
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market="US": {"AAPL": {"q": 5, "avg": 100.0}})
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market="US": log)
    # 분석 엔드포인트는 보유·거래 기록을 한 커넥션으로 읽는다 (`get_ledger`, 2026-12-04)
    monkeypatch.setattr(prt, "get_ledger",
                        lambda uid, market="US": (prt.get_holdings(uid, market), prt.get_trade_log(uid, market)))
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: frame.copy())
    # 장부의 체결가 종가 이력 (2026-12-04) — 배당 없는 시나리오라 프레임과 같다
    monkeypatch.setattr(prt, "unadjusted_closes",
                        lambda tickers: {t: frame[t].copy() for t in tickers if t in frame.columns})
    monkeypatch.setattr(pc, "_trim_to_session", lambda df, market="US": df)
    real_session = pc.last_point_session
    now = datetime(2026, 11, 24, 17, 30, tzinfo=ET)
    monkeypatch.setattr(prt, "last_point_session",
                        lambda d, m="US", _now=None, extended=False: real_session(d, m, now, extended=extended))

    def run(ext_cells):
        def fake_inject(df, market=None, extended_out=None):
            if extended_out is not None:
                extended_out.update(ext_cells)
            return df
        monkeypatch.setattr(prt, "_inject_live", fake_inject)
        prt._book_clear()        # 장부 공유 캐시(입력 지문) — 실시간 대역을 바꿨으니 새로 만든다
        return prt.get_equity_curve(_auth={"uid": "u1"}, market="US")["session"]

    assert run({}) == "closed"
    assert run({"AAPL": "2026-11-24"}) == "post"


# ── 2) /ticker-exists 의 확인 실패 ────────────────────────────────────────────

@pytest.fixture
def us_unlisted(monkeypatch):
    from backend.routers import portfolio as prt
    monkeypatch.setattr("backend.services.markets.universe_lookup", lambda sym, market: None)
    monkeypatch.setattr("backend.services.price_source.fmp_symbol", lambda sym: None)   # yfinance 경로
    yield prt
    for k in list(md._cache):
        if "ZZYF" in str(k):
            md._cache.pop(k, None)


def test_a_yfinance_error_is_503_not_a_cached_not_exists(us_unlisted):
    prt = us_unlisted
    calls = []

    class Boom:
        def __init__(self, sym):
            calls.append(sym)

        def history(self, **kw):
            raise RuntimeError("Too Many Requests")

    with mock.patch("yfinance.Ticker", Boom):
        for _ in range(3):
            with pytest.raises(HTTPException) as ei:
                prt.ticker_exists("ZZYF1", market="US")
            assert ei.value.status_code == 503 and "ZZYF1" in ei.value.detail
    assert len(calls) == 1, "짧은 실패 대기 동안 같은 심볼을 다시 물었다"
    assert md._cache_get("ticker_exists::ZZYF1", 3600) is None, "실패가 '없음' 으로 1시간 캐시됐다"

    # 실패 대기가 끝나면 다시 묻고, 이번엔 답을 그대로 (있으면 True)
    md._cache.pop("ticker_exists_fail::ZZYF1", None)

    class Ok:
        def __init__(self, sym):
            calls.append(sym)

        def history(self, **kw):
            return pd.DataFrame({"Close": [1.0]})

    with mock.patch("yfinance.Ticker", Ok):
        assert prt.ticker_exists("ZZYF1", market="US")["exists"] is True


def _yf_ticker(last_error, rows=False, calls=None):
    """yfinance 1.x 의 Ticker 대역 — 빈 history 뒤 `_price_history._last_error` 에 오류 문구가 남는다."""
    class T:
        def __init__(self, sym):
            if calls is not None:
                calls.append(sym)
            self._price_history = None

        def history(self, **kw):
            self._price_history = types.SimpleNamespace(_last_error=last_error)
            return pd.DataFrame({"Close": [1.0]}) if rows else pd.DataFrame()
    return T


# 실측 (yfinance 1.4.1, 2026-11-30): 없는 심볼 vs 네트워크 차단(프록시 127.0.0.1:9)
_YAHOO_SAID_MISSING = ('possibly delisted; no price data found  (period=5d) '
                       '(Yahoo error = "No data found, symbol may be delisted")')
_NETWORK_DOWN = "possibly delisted; no price data found  (period=5d)"


def test_yahoo_saying_no_such_symbol_is_a_cached_not_exists(us_unlisted):
    """야후가 '그런 심볼 없음' 이라고 답한 빈 응답만 '없음' 이다 — 1시간 캐시 (오탈자 반복 방지).

    (2026-11-30 검토) 예전 이 테스트는 '빈 응답 = 없음' 을 전제했다. yfinance 1.x 는 네트워크가
    끊겨도 빈 프레임을 주므로 그 전제가 틀렸다 — 야후의 답(`Yahoo error`)이 있을 때로 좁혔다."""
    prt = us_unlisted
    calls = []
    with mock.patch("yfinance.Ticker", _yf_ticker(_YAHOO_SAID_MISSING, calls=calls)):
        assert prt.ticker_exists("ZZYF2", market="US")["exists"] is False
        assert prt.ticker_exists("ZZYF2", market="US")["exists"] is False
    assert len(calls) == 1


def test_an_empty_answer_without_yahoos_word_is_unknown_not_missing(us_unlisted):
    """네트워크 장애의 빈 프레임 — 503 + 짧은 대기, '없음' 을 1시간 캐시하지 않는다."""
    prt = us_unlisted
    calls = []
    with mock.patch("yfinance.Ticker", _yf_ticker(_NETWORK_DOWN, calls=calls)):
        for _ in range(2):
            with pytest.raises(HTTPException) as ei:
                prt.ticker_exists("ZZYF3", market="US")
            assert ei.value.status_code == 503
    assert len(calls) == 1
    assert md._cache_get("ticker_exists::ZZYF3", 3600) is None
    # yfinance 내부 모양이 바뀌어 오류 문구를 못 읽어도 '없음' 이 아니다
    md._cache.pop("ticker_exists_fail::ZZYF3", None)
    with mock.patch("yfinance.Ticker", _yf_ticker(None)):
        with pytest.raises(HTTPException):
            prt.ticker_exists("ZZYF3", market="US")
