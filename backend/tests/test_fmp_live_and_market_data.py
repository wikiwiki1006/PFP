"""
미국 시세·시장 데이터의 FMP 경로 — live_quotes · live_prices · market_data · 포트폴리오 라우터.

FMP 키가 있으면 `price_source.route()` 가 미국 주식·ETF·허용 지수를 FMP 로, 국채
금리를 treasury-rates 로, 나머지(한국·WTI 등)를 yfinance 로 보낸다. 여기서 재는 것은
**경로가 맞게 갈리는가**와 **FMP 응답이 기존 출력 모양·단위로 옮겨지는가**다:

    quote      changePercentage 는 이미 퍼센트 · 지수/환율의 volume 0 은 '모름'(None)
    treasury   마지막 두 관측일이 현재가·전일값
    dividends  행의 yield 는 **배당락일 주가 기준** 연율 퍼센트라(NVDA 9/10 행 0.24% 대
               지금 주가 기준 0.80%, 2026-11-22 실측) 현재가로 다시 잰다 — yfinance
               dividendYield 와 같은 뜻 ("0.32%" = 0.32%)
    earnings   epsActual 이 null 인 오늘 이후 첫 날짜
    실패        종목별 로그 + 그 칸만 비운다. 0 으로 메우지 않는다 (§2.3)

FMP 는 `fmp.quote`·`fmp.earnings` 등 얇은 헬퍼를 대역으로 바꾼다 — 바깥 네트워크는
conftest 가 막는다. 키는 테스트마다 `monkeypatch.setenv` 로 넣는다 (conftest 가 지운다).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from unittest import mock

import pandas as pd
import pytest

from backend.services import fmp
from backend.services import live_prices as lp
from backend.services import live_quotes as lq
from backend.services import market_data as md


@pytest.fixture
def fmp_on(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "test")
    # 대역을 빠뜨린 헬퍼가 진짜 HTTP 로 나가지 않게 — 나가려 하면 여기서 터진다.
    monkeypatch.setattr(fmp, "get", mock.Mock(side_effect=AssertionError("unmocked fmp.get")))
    return monkeypatch


_AAPL = {"symbol": "AAPL", "price": 342.56, "changePercentage": -1.9043, "change": -6.65,
         "volume": 80450240, "dayLow": 340.56, "dayHigh": 354.3, "previousClose": 349.21,
         "timestamp": 1795208402}
_VIX = {"symbol": "^VIX", "price": 35.89, "changePercentage": 26.1955, "change": 7.45,
        "volume": 0, "dayLow": 26.94, "dayHigh": 40.03, "previousClose": 28.44,
        "timestamp": 1795209301}


# ── live_quotes.poll_quotes: 경로가 티커마다 갈린다 ─────────────────────────────

def test_poll_quotes_sends_each_ticker_to_its_route(fmp_on):
    """미국 주식·지수는 FMP quote, 국채는 treasury-rates, 한국·WTI 는 yfinance."""
    asked: list[str] = []

    def fake_quote(sym):
        asked.append(sym)
        return {"AAPL": _AAPL, "^VIX": _VIX}.get(sym)

    rates = pd.DataFrame({"year10": [5.04, 4.92]},
                         index=pd.to_datetime(["2026-11-19", "2026-11-20"]))
    yf_asked: list[list[str]] = []

    def fake_yf(tickers, batch_size=200, interval="1m"):
        yf_asked.append(list(tickers))
        return {t: {"price": 1.0} for t in tickers}

    fmp_on.setattr(fmp, "quote", fake_quote)
    fmp_on.setattr(fmp, "treasury_rates", lambda start, end=None: rates)
    fmp_on.setattr(lq, "_poll_yf", fake_yf)

    out = lq.poll_quotes(["AAPL", "^VIX", "^TNX", "005930.KS", "CL=F"])

    assert sorted(asked) == ["AAPL", "^VIX"]
    assert yf_asked == [["005930.KS", "CL=F"]], f"yfinance 로 간 것: {yf_asked}"

    a = out["AAPL"]
    assert a["price"] == pytest.approx(342.56)
    assert a["prev_close"] == pytest.approx(349.21)
    assert a["change_1d"] == pytest.approx(-6.65)
    # changePercentage 는 이미 퍼센트다 — 100 을 곱하면 -190% 가 된다.
    assert a["change_1d_pct"] == pytest.approx(-1.9043)
    assert a["volume"] == pytest.approx(80450240)
    assert (a["day_high"], a["day_low"]) == (pytest.approx(354.3), pytest.approx(340.56))

    # 지수의 volume 0 은 '거래 없음' 이 아니라 '보고 안 함' 이다.
    assert out["^VIX"]["volume"] is None

    t = out["^TNX"]
    assert t["price"] == pytest.approx(4.92) and t["prev_close"] == pytest.approx(5.04)
    assert t["change_1d"] == pytest.approx(-0.12)


def test_without_a_key_everything_goes_to_yfinance(monkeypatch):
    """키가 없으면(테스트 기본) 예전과 똑같이 전부 yfinance 다."""
    monkeypatch.setattr(fmp, "quote", mock.Mock(side_effect=AssertionError("키가 없는데 FMP")))
    seen: list[list[str]] = []
    monkeypatch.setattr(lq, "_poll_yf", lambda t, batch_size=200, interval="1m": seen.append(list(t)) or {})

    lq.poll_quotes(["AAPL", "^TNX", "005930.KS"])

    assert seen == [["AAPL", "^TNX", "005930.KS"]]


def test_bulk_polling_stays_on_yfinance_even_with_a_key(fmp_on):
    """예약 갱신(530종목)은 종목당 1회인 FMP 로 돌지 않는다 — 분당 한도를 혼자 쓴다."""
    fmp_on.setattr(fmp, "quote", mock.Mock(side_effect=AssertionError("bulk 인데 FMP")))
    seen: list[list[str]] = []
    fmp_on.setattr(lq, "_poll_yf", lambda t, batch_size=200, interval="1m": seen.append(list(t)) or {})

    lq.poll_quotes(["AAPL", "MSFT"], bulk=True)

    assert seen == [["AAPL", "MSFT"]]


def test_one_failing_symbol_does_not_lose_the_others(fmp_on, caplog):
    """플랜 밖(402)·없는 심볼은 그 종목만 빠지고, 남는다는 사실이 로그에 있다."""
    def fake_quote(sym):
        if sym == "BAD":
            raise fmp.FMPPlanError("402")
        if sym == "NOPE":
            return None                     # 없는 심볼 — 빈 응답
        return _AAPL

    fmp_on.setattr(fmp, "quote", fake_quote)
    with caplog.at_level(logging.WARNING):
        out = lq.poll_quotes(["BAD", "NOPE", "AAPL"])

    assert set(out) == {"AAPL"}, f"없는 값이 생겼다: {out}"
    assert any("FMP 시세 실패 2/3" in r.getMessage() for r in caplog.records), caplog.text


def test_an_auth_failure_stops_the_loop(fmp_on, caplog):
    """키가 틀리면 남은 종목도 똑같이 실패한다 — 한 번 묻고 멈춘다."""
    q = mock.Mock(side_effect=fmp.FMPAuthError("401"))
    fmp_on.setattr(fmp, "quote", q)
    with caplog.at_level(logging.WARNING):
        out = lq.poll_quotes(["AAPL", "MSFT", "NVDA"])

    assert out == {}
    assert q.call_count == 1
    assert any("FMP 시세 중단" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("raw", [
    {"price": 0, "previousClose": 10},
    {"price": None},
    {"price": float("nan")},
    {},
])
def test_a_quote_without_a_usable_price_is_dropped(raw):
    assert lq._quote_from_fmp(raw, equity=True) is None


def test_a_treasury_failure_is_logged_and_empty(fmp_on, caplog):
    fmp_on.setattr(fmp, "treasury_rates", mock.Mock(side_effect=fmp.FMPError("down")))
    with caplog.at_level(logging.WARNING):
        assert lq.poll_quotes(["^TNX"]) == {}
    assert any("국채 금리 조회 실패" in r.getMessage() for r in caplog.records)


def test_backfill_uses_fmp_daily_bars_for_us_tickers(fmp_on):
    """확정 종가 백필도 미국은 FMP 일봉이다 — yfinance 를 부르지 않는다."""
    frame = pd.DataFrame({"open": [1.0, 1.0], "high": [1.0, 1.0], "low": [1.0, 1.0],
                          "close": [100.0, 102.0], "volume": [5.0, 6.0]},
                         index=pd.to_datetime(["2026-11-19", "2026-11-20"]))
    saved = {}
    with mock.patch("backend.services.price_source.fetch_frames",
                    lambda tickers, start, end=None: ({t: frame for t in tickers}, {})), \
         mock.patch("yfinance.download", side_effect=AssertionError("미국인데 yfinance")), \
         mock.patch("backend.db.market_cache.save_prices_to_db",
                    lambda close, *a, **k: saved.setdefault("close", close) is not None), \
         mock.patch("backend.services.market_calendar.last_completed_session",
                    lambda *a, **k: date(2026, 11, 20)), \
         mock.patch.object(lq, "save_quotes", lambda q, **k: saved.setdefault("quotes", q) and len(q)):
        n = lq.backfill_last_close(["AAPL"])

    assert n == 1
    assert list(saved["close"].columns) == ["AAPL"]
    q = saved["quotes"]["AAPL"]
    assert q["price"] == 102.0 and q["prev_close"] == 100.0


# ── live_prices: 공용 스냅샷에서 읽는다 ─────────────────────────────────────────

@pytest.fixture
def fresh_live_memo(monkeypatch):
    monkeypatch.setattr(lp, "_live_px", {"prices": {}, "next_attempt": 0.0, "day": None})
    monkeypatch.setattr("backend.services.market_calendar.price_can_move", lambda t: True)


def test_live_prices_come_from_the_shared_snapshot(fresh_live_memo, monkeypatch):
    """`get_quotes`(market_snapshot 공용 캐시)에서 읽고, 60초 안에는 다시 묻지 않는다.

    60초가 지난 스냅샷(출처 실패로 묵은 값)은 실시간으로 내보내지 않는다.
    """
    calls: list[list[str]] = []

    def fake_get_quotes(tickers, **kw):
        calls.append(list(tickers))
        assert kw.get("backfill") is False, "현재가만 필요한데 종가 백필을 탄다"
        return {"AAPL": {"price": 231.0, "age_sec": 3.0},
                "MSFT": {"price": 400.0, "age_sec": 600.0}}   # 묵은 값

    monkeypatch.setattr("backend.services.live_quotes.get_quotes", fake_get_quotes)
    monkeypatch.setattr("yfinance.download", mock.Mock(side_effect=AssertionError("yfinance 직접 호출")))

    out = lp._get_live_prices(["AAPL", "MSFT"])
    assert out == {"AAPL": 231.0}, f"묵은 스냅샷이 실시간으로 나갔다: {out}"

    # 재시도 간격 안에서는 다시 묻지 않는다 (AAPL 은 신선, MSFT 는 대기).
    out2 = lp._get_live_prices(["AAPL"])
    assert out2 == {"AAPL": 231.0}
    assert len(calls) == 1, f"60초 안에 다시 물었다: {calls}"


def test_live_prices_back_off_when_nothing_comes_back(fresh_live_memo, monkeypatch, caplog):
    """하나도 못 받으면 로그를 남기고 재시도 간격을 늘린다 — 요청마다 출처를 두드리지 않게."""
    calls = {"n": 0}

    def fake_get_quotes(tickers, **kw):
        calls["n"] += 1
        return {}

    monkeypatch.setattr("backend.services.live_quotes.get_quotes", fake_get_quotes)
    with caplog.at_level(logging.WARNING):
        assert lp._get_live_prices(["AAPL"]) == {}
        assert lp._get_live_prices(["AAPL"]) == {}

    assert calls["n"] == 1, "실패 직후 다시 물었다"
    assert any("실시간 시세 0/1" in r.getMessage() for r in caplog.records), caplog.text


def test_prev_close_backfill_uses_fmp_for_us_and_yfinance_for_korea(fmp_on):
    """얇은 종목의 전일 종가 보완 — 미국은 FMP(download_close), 한국은 yfinance 5d."""
    idx = pd.to_datetime(["2026-11-19", "2026-11-20"])
    df = pd.DataFrame({"AAPL": [float("nan"), 231.0], "005930.KS": [float("nan"), 71900.0]},
                      index=idx)
    asked = {}

    def fake_download_close(tickers, period):
        asked["fmp"] = (list(tickers), period)
        return pd.DataFrame({"AAPL": [229.0, 231.0]}, index=idx)

    def fake_yf_download(tickers, **kw):
        asked["yf"] = list(tickers) if isinstance(tickers, list) else [tickers]
        # 요즘 yfinance 는 한 종목이어도 (Price, Ticker) 두 단 열을 준다.
        cols = pd.MultiIndex.from_tuples([("Close", "005930.KS")])
        return pd.DataFrame([[71000.0], [71900.0]], index=idx, columns=cols)

    with mock.patch("backend.services.price_source.download_close", fake_download_close), \
         mock.patch("yfinance.download", fake_yf_download):
        out = lp._ensure_prev_close(df, ["AAPL", "005930.KS"])

    assert asked["fmp"][0] == ["AAPL"]
    assert asked["yf"] == ["005930.KS"]
    assert out["AAPL"].dropna().tolist() == [229.0, 231.0]
    assert out["005930.KS"].dropna().tolist() == [71000.0, 71900.0]


# ── market_data: 실적·배당 ───────────────────────────────────────────────────────

def _today_et() -> date:
    from backend.services.market_calendar import now_et
    return now_et().date()


def _rows_for(fmp_on, earnings, dividends, price=342.56) -> dict:
    fmp_on.setattr(fmp, "earnings", lambda sym, limit=8: earnings)
    fmp_on.setattr(fmp, "dividends", lambda sym, limit=12: dividends)
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    fmp_on.setattr("backend.services.live_quotes.get_quotes",
                   lambda tickers, **kw: {t: {"price": price} for t in tickers} if price else {})
    with mock.patch("yfinance.Ticker", side_effect=AssertionError("미국인데 yfinance")):
        return md.get_earnings_dividends(["AAPL"])[0]


def test_earnings_and_dividends_from_fmp(fmp_on):
    t = _today_et()
    earnings = [
        {"date": (t + timedelta(days=200)).isoformat(), "epsActual": None},
        {"date": (t + timedelta(days=70)).isoformat(), "epsActual": None},   # 다음 실적
        {"date": (t - timedelta(days=5)).isoformat(), "epsActual": None},    # 지난 날 미보고
        {"date": (t - timedelta(days=20)).isoformat(), "epsActual": 2.05},
    ]
    past = t - timedelta(days=10)
    dividends = [
        {"date": (t + timedelta(days=9)).isoformat(), "adjDividend": 0.27,
         "yield": 0.9, "frequency": "Quarterly"},                                  # 선언만
        {"date": past.isoformat(), "adjDividend": 0.27, "yield": 0.9, "frequency": "Quarterly"},
    ]
    row = _rows_for(fmp_on, earnings, dividends, price=342.56)

    assert row["earn_date"] == (t + timedelta(days=70)).strftime("%b %d")
    # 선언된 다음 배당락일(45일 안)이 있으면 그것을 싣는다 (운영자 2026-12-02: 최근/예정 배당락일).
    assert row["div_date"] == (t + timedelta(days=9)).strftime("%b %d")
    # 0.27 × 4 / 342.56 = 0.315% — 행의 yield(배당락일 주가 기준)를 쓰지 않는다.
    assert row["div_yield"] == "0.32%"


def test_dividend_yield_without_a_frequency_uses_the_trailing_year(fmp_on):
    t = _today_et()
    rows = [{"date": (t - timedelta(days=d)).isoformat(), "adjDividend": 0.5}
            for d in (10, 100, 190, 280, 400)]          # 마지막 것은 1년 밖
    row = _rows_for(fmp_on, [], rows, price=100.0)
    assert row["div_yield"] == "2.00%"


def test_dividend_yield_without_a_price_is_none(fmp_on, caplog):
    t = _today_et()
    rows = [{"date": (t - timedelta(days=10)).isoformat(), "adjDividend": 0.5,
             "frequency": "Quarterly", "yield": 2.0}]
    with caplog.at_level(logging.WARNING):
        row = _rows_for(fmp_on, [], rows, price=None)
    assert row["div_yield"] is None, "현재가 없이 배당락일 수익률로 메웠다"
    assert row["div_date"] != "-"
    assert any("현재가 없음" in r.getMessage() for r in caplog.records)


def test_no_dividend_history_is_none_not_zero(fmp_on):
    row = _rows_for(fmp_on, [], [])
    # 조회는 성공했고 기록이 없다 — 수익률은 0% 가 아니라 None, '배당 없음' 은 따로 표시한다.
    assert row == {"ticker": "AAPL", "earn_date": "N/A", "div_date": "-", "div_yield": None,
                   "no_dividend": True}


def test_a_stopped_dividend_has_no_date_and_no_current_yield(fmp_on):
    """마지막 배당이 400일보다 오래됐으면 그 수익률도, 그 날짜도 '지금의' 값으로 싣지 않는다
    (운영 실측 2026-12-02: 배당을 끊은 종목에 '배당락일 2008.12.29' 가 떴다)."""
    old = _today_et() - timedelta(days=800)
    row = _rows_for(fmp_on, [], [{"date": old.isoformat(), "dividend": 0.5, "yield": 3.1}])
    assert row["div_date"] == "-" and "div_date_iso" not in row
    assert row["div_yield"] is None
    assert row["no_dividend"] is True


def test_an_fmp_failure_keeps_the_row_and_logs(fmp_on, caplog):
    fmp_on.setattr(fmp, "earnings", mock.Mock(side_effect=fmp.FMPError("down")))
    fmp_on.setattr(fmp, "dividends", mock.Mock(side_effect=fmp.FMPRateLimited("429")))
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    with caplog.at_level(logging.WARNING):
        row = md.get_earnings_dividends(["AAPL"])[0]
    assert row == {"ticker": "AAPL", "earn_date": "N/A", "div_date": "-", "div_yield": None}
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "실적 일정 조회 실패" in msgs and "배당 조회 실패" in msgs


def test_korean_tickers_stay_on_yfinance_for_earnings(fmp_on):
    fmp_on.setattr(fmp, "earnings", mock.Mock(side_effect=AssertionError("한국인데 FMP")))
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    # 한국 배당수익률은 야후 dividendYield 가 아니라 최근 12개월 실지급 합 ÷ 현재가다
    # (ISSUES D-1 — 야후가 특별배당을 ×4 로 연환산해 삼성전자 10.05% 가 나왔다).
    # 그래서 info 의 10.05 는 무시되고, 지급 이력 1,000 + 1,000 원 ÷ 100,000 원 = 2.00%.
    tk = mock.Mock()
    tk.calendar = {}
    tk.dividends = pd.Series([1000.0, 1000.0],
                             index=pd.to_datetime(["2026-05-01", "2026-08-01"]))
    tk.info = {"dividendYield": 10.05}
    fmp_on.setattr(md, "_live_price", lambda t: 100_000.0)
    fmp_on.setattr(md, "_kr_today", lambda: pd.Timestamp("2026-11-20").date())
    with mock.patch("yfinance.Ticker", lambda t: tk):
        row = md.get_earnings_dividends(["005930.KS"])[0]
    assert row["div_yield"] == "2.00%"


# ── market_data: VIX ────────────────────────────────────────────────────────────

@pytest.fixture
def vol_state(monkeypatch):
    monkeypatch.setattr(md, "_vol_memo", {})
    monkeypatch.setattr(md, "_vol_last_good", {})
    monkeypatch.setattr(md, "_vol_locks", {})
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda key, *a, **kw: None)
    monkeypatch.setattr("backend.db.market_cache.save_common", lambda *a, **kw: None)


def test_us_vix_comes_from_fmp_quote(fmp_on, vol_state):
    fmp_on.setattr(fmp, "quote", lambda sym: _VIX if sym == "^VIX" else None)
    with mock.patch("yfinance.Ticker", side_effect=AssertionError("VIX 를 yfinance 로")):
        out = md.volatility_index("US")
    assert out["value"] == pytest.approx(35.89)
    assert out["prev_close"] == pytest.approx(28.44)
    assert out["change_pct"] == pytest.approx(26.2)
    assert out["as_of"] and out["as_of"].startswith("2026-11-20")
    assert out["label"] == "VIX"


def test_us_vix_failure_is_none_not_a_number(fmp_on, vol_state, caplog):
    fmp_on.setattr(fmp, "quote", mock.Mock(side_effect=fmp.FMPError("down")))
    with caplog.at_level(logging.WARNING):
        out = md.volatility_index("US")
    assert out["value"] is None and out["change_pct"] is None
    assert caplog.records


# ── market_data: 섹터 ETF ───────────────────────────────────────────────────────

_ETFS = [("Technology", "XLK"), ("Energy", "XLE")]
_DAYS = pd.to_datetime(["2026-11-17", "2026-11-18", "2026-11-19"])
_ET = timezone(timedelta(hours=-5))


def _sector_frame():
    return pd.DataFrame({"XLK": [150.0, 151.0, 160.0], "XLE": [90.0, 91.0, 92.0]}, index=_DAYS)


@pytest.mark.parametrize("status, today, expect_live", [
    ("open", "2026-11-20", True),    # 정규장 — 오늘 칸에 현재가
    ("post", "2026-11-20", True),    # 마감 후, DB 에 오늘 종가가 아직 없다
    ("pre", "2026-11-20", False),    # 프리마켓 — quote 가 전일 종가라 넣으면 0% 가 된다
    ("closed", "2026-11-21", False),
])
def test_us_sector_frame_is_db_plus_todays_live_price(fmp_on, status, today, expect_live):
    called = {"n": 0}

    def fake_quotes(tickers, **kw):
        called["n"] += 1
        return {"XLK": {"price": 149.01}, "XLE": {"price": 93.5}}

    fmp_on.setattr(md, "sector_etfs_for", lambda market="US": _ETFS)
    fmp_on.setattr(md, "get_close_df", lambda *a, **kw: _sector_frame())
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    fmp_on.setattr("backend.services.market_calendar.us_market_status", lambda *a, **k: status)
    fmp_on.setattr("backend.services.market_calendar.now_et",
                   lambda: datetime.fromisoformat(today + "T12:00:00").replace(tzinfo=_ET))
    fmp_on.setattr("backend.services.live_quotes.get_quotes", fake_quotes)

    with mock.patch("yfinance.download", side_effect=AssertionError("미국 섹터를 yfinance 로")):
        df = md._get_sector_etf_df_1mo(market="US")

    if expect_live:
        assert df.index[-1] == pd.Timestamp(today)
        assert df.iloc[-1]["XLK"] == pytest.approx(149.01)
        assert df.iloc[-2]["XLK"] == pytest.approx(160.0)
    else:
        assert called["n"] == 0
        assert df.index[-1] == _DAYS[-1]


def test_us_sector_frame_keeps_the_db_close_after_collection(fmp_on):
    """마감 후 수집기가 오늘 종가를 넣었으면 스냅샷으로 덮지 않는다."""
    frame = pd.DataFrame({"XLK": [151.0, 160.0]}, index=pd.to_datetime(["2026-11-19", "2026-11-20"]))
    fmp_on.setattr(md, "sector_etfs_for", lambda market="US": [("Technology", "XLK")])
    fmp_on.setattr(md, "get_close_df", lambda *a, **kw: frame)
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    fmp_on.setattr("backend.services.market_calendar.us_market_status", lambda *a, **k: "post")
    fmp_on.setattr("backend.services.market_calendar.now_et",
                   lambda: datetime(2026, 11, 20, 18, 0, tzinfo=_ET))
    fmp_on.setattr("backend.services.live_quotes.get_quotes",
                   mock.Mock(side_effect=AssertionError("DB 종가가 있는데 스냅샷을 물었다")))

    df = md._get_sector_etf_df_1mo(market="US")
    assert df.iloc[-1]["XLK"] == pytest.approx(160.0)


def test_korean_sector_frame_stays_on_yfinance(fmp_on):
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    fmp_on.setattr(md, "get_close_df", mock.Mock(side_effect=AssertionError("한국 섹터를 DB 경로로")))
    etfs = [e for _, e in md.sector_etfs_for("KR")]
    data = pd.DataFrame({e: [1.0, 2.0] for e in etfs}, index=_DAYS[:2])
    with mock.patch("yfinance.download", lambda *a, **k: data) as _:
        df = md._get_sector_etf_df_1mo(market="KR")
    assert list(df.columns) == etfs


# ── market_data: 미국 시장 뉴스 ─────────────────────────────────────────────────

def test_us_macro_news_comes_from_fmp_general_news(fmp_on):
    asked = {}

    def fake_general(limit=20):
        asked["limit"] = limit
        return [{"title": " Wall Street Confronts AI Reality Check ", "url": "https://x/1",
                 "publishedDate": "2026-11-21 09:49:34"},
                {"title": "", "url": "https://x/2", "publishedDate": "2026-11-21 09:30:11"}]

    fmp_on.setattr(fmp, "general_news", fake_general)
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    with mock.patch("yfinance.Search", side_effect=AssertionError("미국 시장 뉴스를 야후 검색으로")), \
         mock.patch("backend.services.daily_report._fetch_yf_news", lambda sym, max_items=2: []):
        out = md.get_portfolio_news(["AAPL"], market="US")

    assert asked["limit"] == 12        # 검색어 셋 × 4건과 같은 양
    assert out == [{"ticker": "MACRO", "headline": "Wall Street Confronts AI Reality Check",
                    "url": "https://x/1",
                    # 시간대 표기 없음 → 미 동부(11월은 EST, UTC-5)로 읽는다
                    "datetime": int(datetime(2026, 11, 21, 14, 49, 34, tzinfo=timezone.utc).timestamp())}]


def test_korean_macro_news_does_not_use_fmp(fmp_on):
    fmp_on.setattr(fmp, "general_news", mock.Mock(side_effect=AssertionError("한국 시장 뉴스를 FMP 로")))
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    searched: list[str] = []

    def fake_search(sym, *a, **kw):
        searched.append(sym)
        r = mock.Mock()
        r.news = []
        return r

    with mock.patch("yfinance.Search", fake_search):
        md.get_portfolio_news([], market="KR")
    assert sorted(searched) == sorted(md._MACRO_NEWS_QUERIES["KR"])


@pytest.mark.parametrize("raw", [None, "", "not a date"])
def test_unreadable_news_time_is_none(raw):
    assert md._fmp_published_unix(raw) is None


# ── routers/portfolio ───────────────────────────────────────────────────────────

def _trade_years_ago(years: float) -> list[dict]:
    d = date.today() - timedelta(days=int(years * 365.25))
    return [{"date": d.isoformat(), "ticker": "AAPL", "type": "ADD", "q": 1, "price": 100}]


@pytest.mark.parametrize("trades, expected", [
    ([], "2y"),
    (_trade_years_ago(1), "2y"),
    (_trade_years_ago(3), "5y"),
    (_trade_years_ago(7), "5y"),     # DB 는 5년만 둔다 — 10y/max 를 달라고 하지 않는다
    (_trade_years_ago(30), "5y"),
])
def test_price_period_is_capped_at_the_retention_window(trades, expected):
    from backend.routers.portfolio import _period_covering_first_trade
    assert _period_covering_first_trade(trades) == expected


def test_the_book_replays_trades_older_than_the_window_before_its_first_day():
    """첫 거래가 보관 범위(5년)보다 앞이어도 첫 점의 보유·원가가 맞다.

    가격 프레임은 보관 범위 첫날부터다. 장부(`holdings_returns.build_book`)는 그 앞의 거래를 첫
    날 전에 이미 있던 보유로 재생한다 — 50에 10주 매수 → 첫 날 60이면 평가액 600 · 원가 500 ·
    평가손익률 +20%. 첫 날의 일별 수익률은 없다(전 세션 종가가 프레임 밖) — 7년 전 매수가를
    첫 날 하루 수익으로 세지 않는다.
    """
    from backend.services import holdings_returns as hr
    old = (date.today() - timedelta(days=7 * 365)).isoformat()
    log = [{"id": 2, "date": old, "ticker": "AAPL", "type": "BUY", "q": 10, "price": 50}]
    idx = pd.bdate_range(end=pd.Timestamp(date.today() - timedelta(days=30)), periods=3)
    close = pd.DataFrame({"AAPL": [60.0, 61.0, 62.0]}, index=idx)

    book = hr.build_book(log, close, market="US")

    assert book.market_value[0] == pytest.approx(600.0) and book.cost_basis[0] == pytest.approx(500.0)
    assert book.return_pct[0] == pytest.approx(20.0)
    assert book.daily_return[0] is None
    assert book.market_value[-1] == pytest.approx(620.0)
    assert book.daily_return[1] == pytest.approx(61.0 / 60.0 - 1)


def _universe(monkeypatch, row):
    monkeypatch.setattr("backend.services.markets.universe_lookup", lambda sym, market: row)


def test_ticker_exists_falls_back_to_fmp_quote(fmp_on):
    from backend.routers import portfolio as pr
    _universe(fmp_on, None)
    fmp_on.setattr(md, "_cached", lambda key, ttl, f: f())
    fmp_on.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    fmp_on.setattr(fmp, "quote", lambda sym: {"price": 12.0} if sym == "ZZETF" else None)
    with mock.patch("yfinance.Ticker", side_effect=AssertionError("미국인데 yfinance")):
        assert pr.ticker_exists("zzetf", market="US")["exists"] is True
        assert pr.ticker_exists("ZZNOPE", market="US")["exists"] is False


def test_ticker_exists_does_not_cache_a_failed_check(fmp_on, caplog):
    """조회가 실패하면 '없음' 이 아니라 503 으로 닫고, 1시간 캐시에 '없음' 을 남기지 않는다.

    (2026-11 감사 후속) 예전에는 '없음'(exists False)으로 닫았다 — 매수 확인(`_resolve_ticker`)이
    그 답을 "미국 상장 종목에서 찾을 수 없습니다" 로 읽었다. 같은 심볼은 짧게(_EXISTS_FAIL_TTL) 쉰다."""
    from fastapi import HTTPException
    from backend.routers import portfolio as pr
    _universe(fmp_on, None)
    sym = "ZZFAIL1"
    md._cache.pop(f"ticker_exists::{sym}", None)
    md._cache.pop(f"ticker_exists_fail::{sym}", None)
    q = mock.Mock(side_effect=fmp.FMPError("down"))
    fmp_on.setattr(fmp, "quote", q)
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            with pytest.raises(HTTPException) as ei:
                pr.ticker_exists(sym, market="US")
            assert ei.value.status_code == 503
    assert q.call_count == 1, "짧은 실패 대기 동안 같은 심볼을 다시 물었다"
    assert md._cache_get(f"ticker_exists::{sym}", 3600) is None, "실패한 확인이 1시간 캐시에 남았다"
    md._cache.pop(f"ticker_exists_fail::{sym}", None)
    q.side_effect = None
    q.return_value = {"price": 1.0}
    assert pr.ticker_exists(sym, market="US")["exists"] is True     # 대기가 끝나면 다시 묻는다
    md._cache.pop(f"ticker_exists::{sym}", None)


def test_ticker_price_falls_back_to_fmp_quote(fmp_on):
    from backend.routers import portfolio as pr
    _universe(fmp_on, {"ticker": "AAPL", "name": "Apple Inc."})
    fmp_on.setattr("backend.services.live_quotes.get_quote", lambda *a, **k: None)
    fmp_on.setattr(fmp, "quote", lambda sym: _AAPL)
    with mock.patch("yfinance.Ticker", side_effect=AssertionError("미국인데 yfinance")):
        out = pr.get_ticker_price("aapl", _auth={"uid": "u1"}, market="US")
    assert out == {"ticker": "AAPL", "price": 342.56, "name": "Apple Inc.", "currency": "USD"}


@pytest.mark.parametrize("behaviour", ["none", "error"])
def test_ticker_price_listed_but_no_quote_is_503(fmp_on, behaviour):
    """상장 목록에 **있는** 종목의 시세 실패는 503 — 404 는 '없는 종목' 이다 (화면이 종목을 놓는다)."""
    from fastapi import HTTPException
    from backend.routers import portfolio as pr
    _universe(fmp_on, {"ticker": "AAPL", "name": "Apple Inc."})
    fmp_on.setattr("backend.services.live_quotes.get_quote", lambda *a, **k: None)
    fmp_on.setattr(fmp, "quote", (lambda sym: None) if behaviour == "none"
                   else mock.Mock(side_effect=fmp.FMPError("internal detail xyz")))
    with pytest.raises(HTTPException) as ei:
        pr.get_ticker_price("AAPL", _auth={"uid": "u1"}, market="US")
    assert ei.value.status_code == 503
    assert "시세를 지금 받아오지 못했습니다" in str(ei.value.detail)
    assert "xyz" not in str(ei.value.detail), "내부 예외 문자열이 응답에 실렸다"
