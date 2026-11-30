"""실시간 시세의 '전일' 은 그 티커 자기 거래소의 거래일로 가른다 — 같이 받은 티커와 무관하다.

예전 `live_quotes._poll_yf` 는 yf.download 한 번으로 여러 티커를 받았고, yfinance 는 그 응답을
**가장 흔한 거래소 시간대 하나로 바꿔** 합친다 (`yfinance.multi.reindex_dfs`). 그 프레임에서
`ts.date()` 로 날짜를 가르니 같은 CL=F 가 혼자 받으면 ET 자정, 한국 지수와 받으면 KST 자정
기준이 됐다 — 2026-11-27 같은 시각에 +4.57% 대 +1.17% (상단 띠가 묶음에 따라 흔들렸다).
그날 CL=F 분봉은 11-25 23:55 ET 에서 끝나 있었고 야후 메타는 11-27 체결 84.93, 직전 정산 83.68.

지금: 티커마다 차트 요청 하나(`yf.Ticker.history` + `history_metadata`). 가격·전일은 야후 메타
(`regularMarketPrice`·`previousClose` — 야후 화면의 등락 기준), 메타가 없으면 분봉을 그 티커의
거래일로 가른다 (선물 18:00 ET, 암호화폐 UTC, 그 밖은 거래소 시간대).

국채 금리(FMP treasury-rates)는 일별 관측값이다 — 받은 시각(age 0)이 아니라 관측일을 단다.
"""
from __future__ import annotations

import sys
import types
from contextlib import contextmanager
from datetime import datetime
from unittest import mock

import pandas as pd
import pytest

from backend.services import ai_analysis
from backend.services import live_quotes as lq

NY, SEOUL, UTC = "America/New_York", "Asia/Seoul", "UTC"


def _bars(tz: str, rows: list[tuple[str, float]], vol: float = 0.0) -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(ts, tz=tz) for ts, _ in rows])
    return pd.DataFrame({"Open": [v for _, v in rows], "High": [v for _, v in rows],
                         "Low": [v for _, v in rows], "Close": [v for _, v in rows],
                         "Volume": [vol] * len(rows)}, index=idx)


# CL=F 분봉 (ET). CME 거래일은 18:00 ET 에 시작한다:
#   11-25 17:00 의 80.73 이 11-25 거래일의 마지막 값, 19:00 부터는 11-26 거래일.
#   ET 자정으로 가르면 전일 = 83.44 (23:55), KST 로 바꿔 가르면 전부 11-26 이라 전일이 없다.
_CL_ROWS = [("2026-11-25 14:00", 80.00), ("2026-11-25 17:00", 80.73),
            ("2026-11-25 19:00", 82.00), ("2026-11-25 23:55", 83.44),
            ("2026-11-26 03:00", 84.00), ("2026-11-26 08:00", 84.42)]
_CL_META = {"exchangeTimezoneName": NY, "instrumentType": "FUTURE",
            "regularMarketPrice": 84.93,
            "regularMarketTime": int(pd.Timestamp("2026-11-26 08:02", tz=NY).timestamp()),
            "previousClose": 83.68,
            "regularMarketDayHigh": 85.10, "regularMarketDayLow": 83.16}

_FRAMES = {
    "CL=F":   (_bars(NY, _CL_ROWS), _CL_META),
    "^GSPC":  (_bars(NY, [("2026-11-25 15:55", 7182.78)]),
               {"exchangeTimezoneName": NY, "regularMarketPrice": 7182.78,
                "regularMarketTime": int(pd.Timestamp("2026-11-25 16:00", tz=NY).timestamp()),
                "previousClose": 7201.09}),
    "^KS11":  (_bars(SEOUL, [("2026-11-26 14:55", 4915.68)]), None),
    "^KQ11":  (_bars(SEOUL, [("2026-11-26 14:55", 708.99)]), None),
    "^KS200": (_bars(SEOUL, [("2026-11-26 14:55", 700.0)]), None),
    # BTC (UTC). UTC 자정으로 가르면 전일 = 60,495.95 (23:55 UTC). KST 로 바꾸면 11-26 09:00 KST
    # 가 경계라 전일이 11-25 23:00 UTC 의 60,100 이 된다.
    "BTC-USD": (_bars(UTC, [("2026-11-25 23:00", 60100.0), ("2026-11-25 23:55", 60495.95),
                            ("2026-11-26 01:00", 60800.0), ("2026-11-26 13:10", 61449.69)]), None),
}


@pytest.fixture
def fake_yf(monkeypatch):
    """티커별 차트(`Ticker.history`·`history_metadata`)와, 같은 응답을 yfinance 와 똑같이
    합치는 `download`(실제 `reindex_dfs` — 가장 흔한 시간대로 바꾼다)."""
    from yfinance.multi import reindex_dfs

    class _T:
        def __init__(self, sym):
            self.sym = sym.upper()
            self.history_metadata = None

        def history(self, **kw):
            frame, meta = _FRAMES[self.sym]
            self.history_metadata = dict(meta) if meta else None
            return frame.copy()

    def download(tickers, **kw):
        dfs = {t.upper(): _FRAMES[t.upper()][0].copy() for t in tickers}
        dfs = reindex_dfs(dfs, ignore_tz=False)
        data = pd.concat(dfs.values(), axis=1, sort=True, keys=dfs.keys(), names=["Ticker", "Price"])
        data.columns = data.columns.swaplevel(0, 1)
        return data.sort_index(level=0, axis=1)

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=_T, download=download))
    # 한국 일봉 정산은 이 검사의 대상이 아니다 (test_kr_quote_official_close).
    monkeypatch.setattr(lq, "_settle_kr_with_daily", lambda out, days: None)


def _no_meta(monkeypatch, *syms):
    for s in syms:
        monkeypatch.setitem(_FRAMES, s, (_FRAMES[s][0], None))


def test_cl_f_change_does_not_depend_on_what_it_was_polled_with(fake_yf):
    alone = lq._poll_yf(["CL=F"])["CL=F"]
    with_us = lq._poll_yf(["CL=F", "^GSPC"])["CL=F"]
    # 한국 지수가 다수인 묶음 — yfinance 가 묶음을 KST 로 바꾼다.
    with_kr = lq._poll_yf(["CL=F", "^GSPC", "^KS11", "^KQ11", "^KS200"])["CL=F"]
    assert alone == with_us == with_kr, (alone, with_us, with_kr)


def test_futures_quote_is_yahoos_own_price_and_previous_settlement(fake_yf):
    """야후 메타가 화면의 등락을 정한다 — 분봉이 이틀 묵어 있어도 메타의 체결가가 현재가다."""
    q = lq._poll_yf(["CL=F", "^KS11", "^KQ11", "^KS200"])["CL=F"]
    assert q["price"] == 84.93
    assert q["prev_close"] == 83.68
    assert round(q["change_1d_pct"], 2) == round((84.93 / 83.68 - 1) * 100, 2) == 1.49


def test_without_meta_futures_split_at_the_cme_trading_day(fake_yf, monkeypatch):
    _no_meta(monkeypatch, "CL=F")
    for batch in (["CL=F"], ["CL=F", "^KS11", "^KQ11", "^KS200"]):
        q = lq._poll_yf(batch)["CL=F"]
        assert q["price"] == 84.42
        # 11-25 18:00 ET 이후는 11-26 거래일 — 전일은 17:00 의 80.73 (ET 자정이면 83.44)
        assert q["prev_close"] == 80.73, (batch, q)
        assert (q["day_high"], q["day_low"]) == (84.42, 82.00), (batch, q)


def test_without_meta_crypto_splits_at_the_utc_day(fake_yf, monkeypatch):
    _no_meta(monkeypatch, "BTC-USD")
    for batch in (["BTC-USD"], ["BTC-USD", "^KS11", "^KQ11"]):
        q = lq._poll_yf(batch)["BTC-USD"]
        assert q["price"] == 61449.69
        assert q["prev_close"] == 60495.95, (batch, q)


# ── 일별 관측값(국채 금리) ────────────────────────────────────────────────────

def test_treasury_quote_carries_its_observation_date(monkeypatch):
    from backend.services import fmp
    rates = pd.DataFrame({"year10": [4.904, 4.848]},
                         index=pd.to_datetime(["2026-11-24", "2026-11-25"]))
    monkeypatch.setattr(fmp, "treasury_rates", lambda start, end=None: rates)
    q = lq._poll_treasury(["^TNX"])["^TNX"]
    assert q["as_of"] == "2026-11-25"
    assert q["price"] == 4.848 and q["prev_close"] == 4.904


def test_a_freshly_polled_daily_value_is_returned_with_its_date(monkeypatch):
    """방금 받은 값(age 0)이어도 일별 관측값이면 관측일이 따라 나온다."""
    monkeypatch.setattr(lq, "_read_snapshot", lambda t: {})
    monkeypatch.setattr(lq, "poll_quotes", lambda t, interval="1m": {
        "^TNX": {"price": 4.848, "prev_close": 4.904, "as_of": "2026-11-25"},
        "CL=F": {"price": 84.93, "prev_close": 83.68}})
    saved = {}
    monkeypatch.setattr(lq, "save_quotes", lambda q, source, session: saved.update(q) or len(q))
    out = lq.get_quotes(["^TNX", "CL=F"], backfill=False)
    assert out["^TNX"]["as_of"] == "2026-11-25" and out["^TNX"]["daily"] is True
    assert "as_of" not in out["CL=F"] and not out["CL=F"].get("daily")


class _Cur:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def executemany(self, sql, rows):
        self.sql.append((sql, rows))

    def fetchall(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_observation_date_survives_the_snapshot_table(monkeypatch):
    """market_snapshot 에 쓰고 다시 읽어도(다른 요청·다른 인스턴스) 관측일이 남는다."""
    import backend.db as db
    written: list = []
    cur = _Cur([])

    class _Conn:
        def cursor(self):
            return cur

        def commit(self):
            pass

    @contextmanager
    def conn():
        yield _Conn()

    def execute_values(c, sql, rows, template=None):
        written.extend(rows)

    monkeypatch.setattr(db, "is_available", lambda: True)
    monkeypatch.setattr(db, "get_conn", conn)
    monkeypatch.setitem(sys.modules, "psycopg2.extras",
                        types.SimpleNamespace(execute_values=execute_values))
    lq.save_quotes({"^TNX": {"price": 4.848, "prev_close": 4.904, "as_of": "2026-11-25"},
                    "CL=F": {"price": 84.93, "prev_close": 83.68}}, source="poll", session="open")
    by_t = {r[0]: r for r in written}
    src_tnx, src_cl = by_t["^TNX"][9], by_t["CL=F"][9]
    assert src_cl == "poll"
    assert "2026-11-25" in src_tnx

    # 그 행을 다시 읽는다 (SELECT 열 순서: ticker, price, …, session, source, age)
    cur.rows = [("^TNX", 4.848, -0.056, -1.14, None, None, None, 4.904, "open", src_tnx, 12.0),
                ("CL=F", 84.93, 1.25, 1.49, None, None, None, 83.68, "open", src_cl, 12.0)]
    snap = lq._read_snapshot(["^TNX", "CL=F"])
    assert snap["^TNX"]["as_of"] == "2026-11-25" and snap["^TNX"]["daily"] is True
    assert "as_of" not in snap["CL=F"]


# ── 매크로 시나리오 입력: 일별 관측값은 날짜로 적는다 ────────────────────────────

def _q(price, pct, prev, age=5.0, **extra):
    return {"price": price, "change_1d_pct": pct, "prev_close": prev,
            "age_sec": age, "session": "open", "source": "poll", **extra}


def _scenario(market: str, live: dict) -> str:
    def gq(tickers, max_age=60, force=False, backfill=True, interval="1m"):
        return {t: dict(live[t]) for t in tickers if t in live}
    daily = pd.DataFrame({"^GSPC": [6000.0, 6050.0], "^IXIC": [20000.0, 20100.0],
                          "^KS11": [4853.85, 4900.0]},
                         index=pd.DatetimeIndex(["2026-11-19", "2026-11-20"]))
    with mock.patch("backend.services.live_quotes.get_quotes", side_effect=gq), \
         mock.patch("backend.db.is_available", return_value=True), \
         mock.patch("backend.db.market_cache.get_prices_from_db", return_value=daily), \
         mock.patch("backend.services.price_source.download_close",
                    side_effect=AssertionError("직접 조회로 갔다")), \
         mock.patch("backend.services.market_data.volatility_index",
                    return_value={"value": 20.0, "change_pct": 1.0, "as_of": "2026-11-20"}), \
         mock.patch.object(ai_analysis, "build_macro_block", return_value=""):
        return ai_analysis.gather_yfinance_market_data(market)


def _row(text: str, name: str) -> str:
    return next(ln.strip() for ln in text.splitlines() if ln.strip().startswith(name + ":"))


_TICKS = {
    "^GSPC": _q(6100.0, 0.83, 6050.0), "^IXIC": _q(20300.0, 1.0, 20100.0),
    "^KS11": _q(4950.0, 1.02, 4900.0), "CL=F": _q(84.93, 1.49, 83.68),
    "BTC-USD": _q(61449.69, 1.58, 60495.95),
}


@pytest.mark.parametrize("market", ["US", "KR"])
def test_treasury_rows_are_dated_observations_not_live_ticks(market):
    live = dict(_TICKS)
    # 방금 받은 값(age 0)이지만 일별 관측 — 관측일은 전 거래일
    live["^TNX"] = _q(4.848, -1.14, 4.904, age=0.0, as_of="2026-11-25", daily=True)
    live["^IRX"] = _q(3.700, 0.0, 3.700, age=0.0, as_of="2026-11-25", daily=True)
    text = _scenario(market, live)
    tnx = _row(text, "미국 10년물 금리")
    assert "[일별 관측 2026-11-25 — 실시간 아님]" in tnx, tnx
    assert "-5.6bp" in tnx, tnx
    if market == "US":
        assert "[일별 관측 2026-11-25" in _row(text, "미국 3개월물 금리")
    src = next(ln for ln in text.splitlines() if "(source:" in ln)
    assert "일별 관측" in src, src
    # 실시간 틱 줄에는 관측일 표시가 없다
    assert "일별 관측" not in _row(text, "WTI Crude")


def test_a_daily_observation_alone_is_not_called_a_live_quote():
    """틱을 하나도 못 받고 국채 금리(일별 관측, age 0)만 있으면 — 블록을 '실시간 시세
    HH:MM 기준' 이라고 적지 않는다. 예전에는 그 금리의 받은 시각이 기준 시각이 됐다."""
    live = {"^TNX": _q(4.848, -1.14, 4.904, age=0.0, as_of="2026-11-25", daily=True)}
    seen: list = []
    with mock.patch.object(ai_analysis, "_fmt_live_as_of",
                           side_effect=lambda at, m: seen.append(at) or "12:34 ET"):
        text = _scenario("US", live)
    src = next(ln for ln in text.splitlines() if "(source:" in ln)
    assert seen == [] and "실시간 시세 —" not in src and "12:34" not in src, src
    assert "일봉 종가" in src, src
    assert "[일별 관측 2026-11-25 — 실시간 아님]" in _row(text, "미국 10년물 금리")


# ── 일봉 폴백의 주말 행: 주말에 거래하는 티커는 남긴다 ─────────────────────────

def test_daily_fallback_keeps_weekend_rows_for_crypto_only():
    """실시간을 못 받은 일요일 — BTC 의 d/d 는 토→일이다. 예전에는 모든 티커의 주말 행을
    지워 목→금 등락이 실렸다. 평일 세션 티커(^GSPC)와 주말 휴장인 환율의 주말 행은 뺀다."""
    idx = pd.DatetimeIndex(["2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22"])  # 목 금 토 일
    daily = pd.DataFrame({
        "BTC-USD":  [62000.0, 61000.0, 60000.0, 60600.0],
        "^GSPC":    [6000.0, 6050.0, float("nan"), float("nan")],
        "^IXIC":    [20000.0, 20100.0, float("nan"), float("nan")],
        "^KS11":    [4853.85, 4900.0, float("nan"), float("nan")],
        "USDKRW=X": [1340.0, 1350.0, 1350.0, 1351.0],      # 주말 행은 ffill·잔여 — 쓰면 안 된다
    }, index=idx)
    with mock.patch("backend.services.live_quotes.get_quotes", return_value={}), \
         mock.patch("backend.db.is_available", return_value=True), \
         mock.patch("backend.db.market_cache.get_prices_from_db", return_value=daily), \
         mock.patch("backend.services.price_source.download_close",
                    side_effect=AssertionError("직접 조회로 갔다")), \
         mock.patch("backend.services.market_data.volatility_index",
                    return_value={"value": 20.0, "change_pct": 1.0, "as_of": "2026-11-20"}), \
         mock.patch.object(ai_analysis, "build_macro_block", return_value=""):
        text = ai_analysis.gather_yfinance_market_data("US")
    assert _row(text, "Bitcoin") == "Bitcoin: 60,600$ (+1.00% d/d)", text
    assert _row(text, "S&P 500") == "S&P 500: 6,050 (+0.83% d/d)", text
    assert _row(text, "USD/KRW") == "USD/KRW: 1,350원 (+0.75% d/d)", text
