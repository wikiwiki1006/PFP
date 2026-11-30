"""
포트폴리오 화면 후속 (2026-11 검토) — '시간외 가격' 은 값의 출처로 · 종목 확인 실패는 '없음' 이 아니다
· 개발 DB 시드 표식 정정 스크립트.

1) O-3 '시간외' 표시가 시계만 봤다. 시세 경로(FMP quote · yfinance 폴링)는 정규장 값만 주므로
   한국 16:00–18:00 KST · 미국 16:00–20:00 ET 의 실시간가는 대개 그날 정규장 종가인데 '시간외 ·
   확정 종가 아님' 이 붙었다. 이제 시간외 **체결**(스트림 source='ws' + 세션 pre/post)일 때만이다 —
   `live_prices._is_extended_trade` → `_inject_live(extended_out=)` → `return_pct_to_records(extended=)`,
   보유 행은 `extended_hours`.
2) /ticker-exists: yfinance 예외가 False('없음')로 1시간 캐시됐다 → 503, 짧은 실패 대기, 1시간 캐시 없음.
3) scripts/mark_seed_origin — origin='seed' 가 생기기 전 'user' 로 남은 시드 행 (실DB, 이 사용자 행만).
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
    log = [{"date": "2026-11-20", "ticker": "CASH", "type": "DEPOSIT", "q": 1000.0, "price": 1.0},
           {"date": "2026-11-20", "ticker": "AAPL", "type": "ADD", "q": 5, "price": 100.0}]
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market="US": {"AAPL": {"q": 5, "avg": 100.0}})
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market="US": log)
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: frame.copy())
    monkeypatch.setattr(pc, "_trim_to_session", lambda df, market="US": df)
    real_records = pc.return_pct_to_records
    now = datetime(2026, 11, 24, 17, 30, tzinfo=ET)
    monkeypatch.setattr(prt, "return_pct_to_records",
                        lambda *a, **kw: real_records(*a, **{**kw, "now": now}))

    def run(ext_cells):
        def fake_inject(df, market=None, extended_out=None):
            if extended_out is not None:
                extended_out.update(ext_cells)
            return df
        monkeypatch.setattr(prt, "_inject_live", fake_inject)
        return prt.get_equity_curve(_auth={"uid": "u1"}, market="US")[-1]["session"]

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


# ── 3) 시드 표식 정정 스크립트 (실DB) ─────────────────────────────────────────

def _insert(uid, rows):
    import backend.db as db
    ids = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            for r in rows:
                cur.execute(
                    """INSERT INTO trade_log(user_id, market, trade_date, ticker, trade_type, qty, price,
                                             memo, origin, created_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (uid, r.get("market", "US"), r["date"], r["ticker"], r["type"], r["q"],
                     r.get("price", 1.0), r["memo"], r["origin"], r["at"]))
                ids.append(cur.fetchone()[0])
    return ids


def _origins(uid):
    import backend.db as db
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, origin FROM trade_log WHERE user_id=%s ORDER BY id", (uid,))
            return dict(cur.fetchall())


def test_seed_origin_script_marks_only_the_pre_marker_seed_rows(db_uid):
    from backend.scripts import mark_seed_origin as mso
    t0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    cutoff = t0 + timedelta(hours=1)
    dep, early, setup_buy, user_dep, late_tag, kr_dep = _insert(db_uid, [
        {"date": "2026-11-02", "ticker": "CASH", "type": "DEPOSIT", "q": 1750, "memo": "포트폴리오 등록",
         "origin": "user", "at": t0},
        {"date": "2026-10-05", "ticker": "AMZN", "type": "ADD", "q": 1, "price": 200,
         "memo": "최초 입금에 포함", "origin": "user", "at": t0 + timedelta(minutes=5)},
        {"date": "2026-11-02", "ticker": "MSFT", "type": "ADD", "q": 1, "price": 250,
         "memo": "포트폴리오 등록", "origin": "user", "at": t0},                    # /setup 의 매수 — 'user' 가 맞다
        {"date": "2026-11-10", "ticker": "CASH", "type": "DEPOSIT", "q": 100, "memo": "포트폴리오 등록 추가",
         "origin": "user", "at": t0 + timedelta(minutes=10)},                      # 두 번째 = 사용자 입금
        {"date": "2026-10-07", "ticker": "AAPL", "type": "ADD", "q": 1, "price": 100,
         "memo": "최초 입금에 포함", "origin": "user", "at": cutoff + timedelta(minutes=1)},  # 상한 뒤
        {"date": "2026-11-02", "ticker": "CASH", "type": "DEPOSIT", "q": 9, "memo": "포트폴리오 등록",
         "origin": "user", "at": cutoff + timedelta(minutes=2), "market": "KR"},  # 상한 뒤 — 사용자 입금
    ])
    import backend.db as db
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            got = {r[0] for r in mso.find_targets(cur, cutoff, db_uid)}
    assert got == {dep, early}

    assert mso.main(["--before", cutoff.isoformat(), "--user", db_uid]) == 0      # 보기만
    assert _origins(db_uid)[dep] == "user"
    assert mso.main(["--before", cutoff.isoformat(), "--user", db_uid, "--apply"]) == 0
    o = _origins(db_uid)
    assert (o[dep], o[early]) == ("seed", "seed")
    assert (o[setup_buy], o[user_dep], o[late_tag], o[kr_dep]) == ("user",) * 4
    # 멱등 — 다시 돌려도 고칠 것이 없다
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            assert mso.find_targets(cur, cutoff, db_uid) == []


def test_seed_origin_script_refuses_a_db_without_the_dev_marker(monkeypatch, capsys):
    from backend.scripts import mark_seed_origin as mso
    import backend.db as db
    monkeypatch.setattr(db, "is_available", lambda: True)

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(db, "get_conn", lambda: _Conn())
    monkeypatch.setattr(db, "db_role", lambda conn: None)
    assert mso.main(["--apply"]) == 1
    assert "개발 DB 가 아닙니다" in capsys.readouterr().err
