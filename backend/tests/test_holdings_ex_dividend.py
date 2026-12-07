"""
보유 표의 '배당락' 표시 — `/api/portfolio/holdings-detail` 의 `ex_dividend` (운영자 결정 2026-11-30).

보유 행의 일변동과 1DAY 는 수정 종가(배당 포함 총수익)다. 종목 상세 헤더는 체결가다.
배당락일에는 둘이 배당만큼 다르다 — 값은 그대로 두고, 그 행 `as_of` 세션이 배당락일이면
행에 표시를 단다. 여기서 재는 것:
  · 판정표 — 있음 True(+금액) / 측정한 없음 False / 모름 None (§2.3: 모르면 지어내지 않는다)
  · 날짜는 그 종목 거래소의 날짜·시계다 (미국 ET · 한국 KST) — 같은 순간이라도 시장마다 다르다
  · 캐시 키에 시장이 들어간다 (§2.1)
  · 엔드포인트가 행마다 필드를 붙이고, 조회가 실패하면 표는 그대로 두고 표시만 비운다
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
import pytest

from backend.services import ex_dividend as xd
from backend.services import market_data as md


@pytest.fixture(autouse=True)
def _clean_memory():
    md._cache.clear()
    yield
    md._cache.clear()


def _utc(s: str) -> str:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).isoformat()


# ── 판정표 ──────────────────────────────────────────────────────────────────

def test_known_ex_date_is_true_with_amount():
    e = {"src": "fmp", "days": {"2026-11-10": 0.26}, "from": None, "fetched_at": _utc("2026-11-01T00:00:00")}
    assert xd.ex_dividend_on(e, "AAPL", "2026-11-10") == (True, 0.26)


def test_fmp_list_without_the_day_is_measured_false():
    # FMP 목록은 선언된 다음 배당락까지 담는다 — 그 날이 없으면 '아님' 이 측정값이다.
    e = {"src": "fmp", "days": {"2026-08-11": 0.26}, "from": None, "fetched_at": _utc("2026-11-01T00:00:00")}
    assert xd.ex_dividend_on(e, "AAPL", "2026-11-10") == (False, None)


@pytest.mark.parametrize("entry", [
    pytest.param(None, id="조회-실패"),
    # limit 개만 받았는데 그 날이 가장 오래된 행보다 앞 — 목록이 그 날을 덮지 못한다.
    pytest.param({"src": "fmp", "days": {}, "from": "2026-11-20", "fetched_at": _utc("2026-11-25T00:00:00")},
                 id="이력이-그날을-못-덮음"),
    pytest.param({"src": "??", "days": {}, "from": None, "fetched_at": _utc("2026-11-25T00:00:00")},
                 id="모르는-출처"),
    pytest.param({"src": "yf", "days": {}, "from": "2026-09-01", "fetched_at": "2026-11-25T00:00:00"},
                 id="시간대-없는-수집시각"),
])
def test_unknown_is_none_not_false(entry):
    assert xd.ex_dividend_on(entry, "AAPL", "2026-11-10") == (None, None)


def test_no_day_is_none():
    e = {"src": "fmp", "days": {}, "from": None, "fetched_at": _utc("2026-11-01T00:00:00")}
    assert xd.ex_dividend_on(e, "AAPL", None) == (None, None)


def test_yfinance_absence_counts_only_after_that_session_settled_per_market():
    """yfinance 는 지난 배당만 준다. 같은 순간(07:30 UTC = 16:30 KST = 02:30 ET)에 받은 이력이
    한국 11-27 세션에는 '확정 뒤' (16:00 KST 지남) 라 False, 미국 11-27 세션에는 '마감 전'
    (16:00 ET = 21:00 UTC 전) 이라 None 이다. 시장 하나의 시계로 판정하면 둘 중 하나가 틀린다."""
    e = {"src": "yf", "days": {}, "from": "2026-09-01", "fetched_at": _utc("2026-11-27T07:30:00")}
    assert xd.ex_dividend_on(e, "005930.KS", "2026-11-27") == (False, None)
    assert xd.ex_dividend_on(e, "AAPL", "2026-11-27") == (None, None)
    # 미국의 전날 세션은 이미 확정됐다
    assert xd.ex_dividend_on(e, "AAPL", "2026-11-26") == (False, None)
    # 한국 16:00 KST 전에 받았으면 그날 배당이 아직 안 실렸을 수 있다 — 모름
    early = {**e, "fetched_at": _utc("2026-11-27T06:30:00")}      # 15:30 KST
    assert xd.ex_dividend_on(early, "005930.KS", "2026-11-27") == (None, None)


def test_yfinance_listed_day_is_true_even_before_close():
    e = {"src": "yf", "days": {"2026-12-29": 361.0}, "from": "2026-10-01",
         "fetched_at": _utc("2026-12-29T01:00:00")}                # 10:00 KST, 장중
    assert xd.ex_dividend_on(e, "005930.KS", "2026-12-29") == (True, 361.0)


def test_non_equities_are_not_eligible():
    for t in ("^GSPC", "^KS11", "BTC-USD", "USDKRW=X", "GC=F", "CASH"):
        assert not xd.eligible(t), t
    for t in ("AAPL", "SPY", "005930.KS", "035720.KQ"):
        assert xd.eligible(t), t


def test_cache_key_carries_market():
    assert xd._key("005930.KS").startswith("ex_div:v1:KR:")
    assert xd._key("AAPL").startswith("ex_div:v1:US:")


# ── 출처 파싱 ────────────────────────────────────────────────────────────────

def test_yfinance_dividends_use_exchange_local_date(monkeypatch):
    """인덱스는 거래소 현지 시각이다 — KST 자정 봉을 UTC 로 바꾸면 전날이 된다."""
    idx = pd.DatetimeIndex(["2026-12-26", "2026-12-29", "2026-12-30"]).tz_localize("Asia/Seoul")
    frame = pd.DataFrame({"Close": [1.0, 2.0, 3.0], "Dividends": [0.0, 361.0, 0.0]}, index=idx)

    class _T:
        def __init__(self, t): pass
        def history(self, **kw):
            assert kw.get("auto_adjust") is False and kw.get("actions") is True
            return frame

    import yfinance as yf
    monkeypatch.setattr(yf, "Ticker", _T)
    e = xd._fetch_yf("005930.KS")
    assert e["src"] == "yf" and e["days"] == {"2026-12-29": 361.0} and e["from"] == "2026-12-26"


def test_fetch_failure_is_none(monkeypatch):
    import yfinance as yf

    class _Boom:
        def __init__(self, t): pass
        def history(self, **kw): raise RuntimeError("rate limited")

    monkeypatch.setattr(yf, "Ticker", _Boom)
    assert xd._fetch_yf("005930.KS") is None


def test_fmp_short_list_covers_all_history(monkeypatch):
    from backend.services import fmp
    monkeypatch.setattr(fmp, "dividends", lambda sym, limit=12: [
        {"date": "2026-11-10", "dividend": 0.26, "adjDividend": 0.26},
        {"date": "2026-08-11", "dividend": 0.26, "adjDividend": 0.26},
    ])
    e = xd._fetch_fmp("AAPL", "AAPL")
    assert e["days"] == {"2026-11-10": 0.26, "2026-08-11": 0.26} and e["from"] is None
    assert xd.ex_dividend_on(e, "AAPL", "2026-01-05") == (False, None)


# ── 엔드포인트 ───────────────────────────────────────────────────────────────

def _endpoint_rows(monkeypatch, market: str, holdings: dict, closes: dict, as_of_days: list[str],
                   entries=None, entries_exc=None):
    from backend.routers import portfolio as pr
    idx = pd.DatetimeIndex(as_of_days)
    raw = pd.DataFrame(closes, index=idx)
    monkeypatch.setattr(pr, "get_holdings", lambda uid, market="US": holdings)
    monkeypatch.setattr(pr, "get_close_df", lambda *a, **k: raw)
    monkeypatch.setattr(pr, "_ensure_prev_close", lambda df, t: df)
    monkeypatch.setattr(pr, "_get_live_prices", lambda t: {})
    monkeypatch.setattr(pr, "_live_extended", lambda live: set())
    monkeypatch.setattr(pr, "get_trade_log", lambda uid, market="US": [])
    # 분석 엔드포인트는 보유·거래 기록을 한 커넥션으로 읽는다 (`get_ledger`, 2026-12-04)
    monkeypatch.setattr(pr, "get_ledger",
                        lambda uid, market="US": (pr.get_holdings(uid, market), pr.get_trade_log(uid, market)))
    monkeypatch.setattr(pr, "_portfolio_close_df", lambda *a, **k: raw)
    # 보유 표는 /metrics 와 같은 장부를 쓴다 (`_shared_book`, 2026-12-08) — 장부의 체결가 이력도 대역으로
    monkeypatch.setattr(pr, "unadjusted_closes", lambda tickers: {t: raw[t].copy() for t in tickers if t in raw.columns})
    import backend.services.markets as mkts
    import backend.services.market_calendar as cal
    monkeypatch.setattr(mkts, "name_map_for", lambda ts, m: {t: t for t in ts})
    monkeypatch.setattr(cal, "market_session", lambda t: "closed")
    # 행의 as_of 가 미래로 잘리지 않게 (장전 유령행 컷오프)
    monkeypatch.setattr("backend.services.price_series.us_price_cutoff", lambda now=None: pd.Timestamp("2100-01-01").date())
    monkeypatch.setattr("backend.services.price_series.kr_price_cutoff", lambda now=None: pd.Timestamp("2100-01-01").date())

    seen = []

    def _entries(tickers):
        seen.append(list(tickers))
        if entries_exc is not None:
            raise entries_exc
        return {t: entries.get(t) for t in tickers}

    monkeypatch.setattr(xd, "ex_dividend_entries", _entries)
    rows = pr.get_holdings_detail_endpoint(_auth={"uid": "u-exdiv"}, market=market)
    return {r["ticker"]: r for r in rows}, seen


def test_endpoint_marks_us_row_on_its_ex_date(monkeypatch):
    fetched = _utc("2026-11-12T00:00:00")
    rows, seen = _endpoint_rows(
        monkeypatch, "US",
        # 현금 행은 없다 (현금 개념 삭제 2026-12-03 — `portfolio_repo.get_holdings` 가 거른다)
        {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"},
         "MSFT": {"q": 5, "avg": 300.0, "sector": "Tech"}},
        {"AAPL": [270.0, 268.5], "MSFT": [500.0, 505.0]},
        ["2026-11-09", "2026-11-10"],
        entries={"AAPL": {"src": "fmp", "days": {"2026-11-10": 0.26}, "from": None, "fetched_at": fetched},
                 "MSFT": {"src": "fmp", "days": {"2026-11-20": 0.91}, "from": None, "fetched_at": fetched}})
    assert rows["AAPL"]["as_of"] == "2026-11-10"
    assert rows["AAPL"]["ex_dividend"] is True and rows["AAPL"]["ex_dividend_amount"] == 0.26
    assert rows["MSFT"]["ex_dividend"] is False and rows["MSFT"]["ex_dividend_amount"] is None
    assert set(rows) == {"AAPL", "MSFT"}
    assert seen == [["AAPL", "MSFT"]]


def test_endpoint_kr_row_unknown_is_null(monkeypatch):
    """한국 종목 — 이력을 못 받으면 None (표시 없음). 받은 종목은 KST 날짜로 판정한다."""
    rows, _ = _endpoint_rows(
        monkeypatch, "KR",
        {"005930.KS": {"q": 10, "avg": 50000.0, "sector": "Tech"},
         "000660.KS": {"q": 2, "avg": 100000.0, "sector": "Tech"}},
        {"005930.KS": [55000.0, 54500.0], "000660.KS": [500000.0, 510000.0]},
        ["2026-12-26", "2026-12-29"],
        entries={"005930.KS": {"src": "yf", "days": {"2026-12-29": 361.0}, "from": "2026-10-01",
                               "fetched_at": _utc("2026-12-29T08:00:00")},
                 "000660.KS": None})
    assert rows["005930.KS"]["ex_dividend"] is True and rows["005930.KS"]["ex_dividend_amount"] == 361.0
    assert rows["000660.KS"]["ex_dividend"] is None and rows["000660.KS"]["ex_dividend_amount"] is None


def test_endpoint_lookup_failure_keeps_table_and_drops_marker(monkeypatch, caplog):
    rows, _ = _endpoint_rows(
        monkeypatch, "US",
        {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"}},
        {"AAPL": [270.0, 268.5]}, ["2026-11-09", "2026-11-10"],
        entries_exc=RuntimeError("db down"))
    assert rows["AAPL"]["chg_pct"] is not None          # 표는 그대로
    assert rows["AAPL"]["ex_dividend"] is None
    assert any("배당락" in r.getMessage() for r in caplog.records)
