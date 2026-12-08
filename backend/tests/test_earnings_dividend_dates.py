"""실적/배당 탭의 배당락일·배당수익률 (운영 실측 2026-12-02).

한국 종목에 배당을 끊은 지 오래된 종목의 마지막 배당락일이 그대로 실렸다:
  대한전선 '2008.12.29 · 0.00%' · 기가레인 '2014.12.29 · 0.00%' (야후 `dividends` 마지막 행).
규칙 (market_data.get_earnings_dividends):
  - 1년 + 120일보다 오래된 배당락일은 싣지 않는다 (모르면 '—').
  - 배당을 주지 않는 것이 확인되면 `no_dividend: True` (화면 '배당 없음'), 수익률은 0.00% 가 아니라 None.
  - 확인이 안 되면(네이버 실패) 수익률 None — '모름'.
  - 선언된 다음 배당락일(45일 안)이 있으면 그것을 싣는다.
"""
from datetime import date, timedelta
from unittest import mock

import pandas as pd
import pytest

from backend.services import market_data as md

TODAY = date(2026, 12, 2)


@pytest.fixture
def env(monkeypatch):
    keys = []

    def _many(fetches, **kw):
        keys.extend(fetches)
        return {k: f() for k, f in fetches.items()}

    monkeypatch.setattr("backend.services.shared_cache.get_or_fetch_many", _many)
    monkeypatch.setattr(md, "_kr_today", lambda: TODAY)
    monkeypatch.setattr(md, "_us_today", lambda: TODAY)
    monkeypatch.setattr(md, "_live_price", lambda t: 100_000.0)
    monkeypatch.delenv("FMP_API_KEY", raising=False)
    return keys


def _naver(monkeypatch, value):
    """한국 공시 밸류에이션 응답 (kr_valuation.fetch_kr_valuation — 2026-12-08 네이버에서 옮김). None 은 조회 실패."""
    monkeypatch.setattr("backend.services.kr_valuation.fetch_kr_valuation", lambda sym, live_price=None: value)


_NAVER_STOCK_NO_DIV = {"trailingEps": -115.0, "trailingPE": None, "bookValue": 3000.0,
                       "dividendYieldPct": None, "isStock": True}


def _row(ticker, dividends, calendar=None, info=None):
    tk = mock.Mock()
    tk.calendar = calendar or {}
    tk.dividends = dividends
    tk.info = info or {}
    with mock.patch("yfinance.Ticker", lambda t: tk):
        return md.get_earnings_dividends([ticker])[0]


def _series(dates, amounts):
    return pd.Series(amounts, index=pd.to_datetime(dates).tz_localize("Asia/Seoul"))


# ── 한국 ──────────────────────────────────────────────────────────────────────

def test_kr_old_ex_date_is_not_shown_and_yield_is_not_zero(env, monkeypatch):
    """대한전선 모양 — 2008년이 마지막 배당. 날짜도 0.00% 도 싣지 않고 '배당 없음'."""
    _naver(monkeypatch, _NAVER_STOCK_NO_DIV)
    row = _row("001440.KS", _series(["2006-12-27", "2007-12-27", "2008-12-29"], [50.0] * 3),
               calendar={"Ex-Dividend Date": date(2008, 12, 29), "Earnings Date": []},
               info={"dividendYield": 0.0})
    assert row["div_date"] == "-" and "div_date_iso" not in row
    assert row["div_yield"] is None, "배당을 끊은 종목에 0.00% 가 실렸다"
    assert row["no_dividend"] is True


def test_kr_recent_ex_date_and_yield_are_kept(env, monkeypatch):
    """삼성전자 모양 — 분기 배당, 마지막 배당락 2026-09-29. 날짜·수익률 그대로."""
    _naver(monkeypatch, mock.Mock(side_effect=AssertionError("배당이 있는데 네이버를 물었다")))
    row = _row("005930.KS", _series(["2025-12-29", "2026-03-30", "2026-06-29", "2026-09-29"],
                                    [566.0, 372.0, 374.0, 4601.0]),
               calendar={"Ex-Dividend Date": date(2026, 9, 29), "Earnings Date": [date(2027, 1, 27)]})
    assert row["div_date_iso"] == "2026-09-29"
    assert row["earn_date_iso"] == "2027-01-27"
    assert row["div_yield"] == f"{(566 + 372 + 374 + 4601) / 100_000 * 100:.2f}%"
    assert "no_dividend" not in row


def test_kr_annual_payer_with_a_late_record_date_keeps_its_last_ex_date(env, monkeypatch):
    """배당기준일 개편으로 연 1회 배당 간격이 1년을 넘는다 (LG화학 457일) — 아직 '최근' 이다."""
    _naver(monkeypatch, None)
    last = TODAY - timedelta(days=440)          # 2025-09-18 (목)
    row = _row("051910.KS", _series([(last - timedelta(days=365)).isoformat(), last.isoformat()],
                                    [3500.0, 1000.0]))
    assert row["div_date_iso"] == last.isoformat()
    assert row["div_yield"] == "1.00%"
    assert "no_dividend" not in row


def test_kr_no_history_confirmed_by_naver_is_no_dividend(env, monkeypatch):
    """휴니드 모양 — 야후 이력이 비었고 네이버도 주식인데 배당수익률이 없다."""
    _naver(monkeypatch, _NAVER_STOCK_NO_DIV)
    row = _row("005870.KS", pd.Series(dtype=float))
    assert row["div_yield"] is None and row["no_dividend"] is True
    assert row["div_date"] == "-"


def test_kr_no_history_and_naver_failed_is_unknown(env, monkeypatch):
    """네이버도 못 받았으면 '배당 없음' 이라고 하지 않는다 — 모름(—)."""
    _naver(monkeypatch, None)
    row = _row("005870.KS", pd.Series(dtype=float))
    assert row["div_yield"] is None
    assert "no_dividend" not in row


def test_kr_stale_history_but_naver_has_a_yield_uses_naver(env, monkeypatch):
    """야후 이력이 끊겼어도 네이버가 배당수익률을 주면 그 값을 쓴다 — '배당 없음' 이 아니다."""
    _naver(monkeypatch, {**_NAVER_STOCK_NO_DIV, "dividendYieldPct": 2.4})
    row = _row("000001.KS", _series(["2019-12-27"], [500.0]))
    assert row["div_yield"] == "2.40%"
    assert "no_dividend" not in row
    assert row["div_date"] == "-", "옛 배당락일을 실었다"


def test_cache_key_has_market_and_new_version(env, monkeypatch):
    _naver(monkeypatch, None)
    _row("005870.KS", pd.Series(dtype=float))
    assert env == ["earn_div:v2:KR:005870.KS"]


# ── 미국 (yfinance 경로) ────────────────────────────────────────────────────────

def test_us_yfinance_stopped_dividend_is_no_dividend(env):
    row = _row("ZZZ", pd.Series([0.2], index=pd.to_datetime(["2015-03-02"])),
               info={"dividendYield": 0.0})
    assert row["div_date"] == "-" and row["div_yield"] is None and row["no_dividend"] is True


def test_us_yfinance_recent_dividend_unchanged(env):
    row = _row("AAPL", pd.Series([0.27], index=pd.to_datetime(["2026-11-12"])),
               calendar={"Ex-Dividend Date": date(2026, 11, 12)}, info={"dividendYield": 0.31})
    assert row["div_date_iso"] == "2026-11-12" and row["div_yield"] == "0.31%"
    assert "no_dividend" not in row


def test_us_yfinance_declared_upcoming_ex_date_is_shown(env):
    row = _row("AAPL", pd.Series([0.27], index=pd.to_datetime(["2026-11-12"])),
               calendar={"Ex-Dividend Date": date(2026, 12, 15)}, info={"dividendYield": 0.31})
    assert row["div_date_iso"] == "2026-12-15"


# ── _pick_div_date ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("past, upcoming, want", [
    ([date(2026, 9, 29)], [], date(2026, 9, 29)),                       # 최근
    ([date(2008, 12, 29)], [], None),                                   # 오래됨
    ([TODAY - timedelta(days=md._DIV_DATE_MAX_AGE_DAYS)], [],
     TODAY - timedelta(days=md._DIV_DATE_MAX_AGE_DAYS)),                # 경계 안
    ([TODAY - timedelta(days=md._DIV_DATE_MAX_AGE_DAYS + 1)], [], None),  # 경계 밖
    ([date(2026, 9, 29)], [date(2026, 12, 30)], date(2026, 12, 30)),    # 선언된 다음 배당락
    ([date(2026, 9, 29)], [date(2027, 3, 30)], date(2026, 9, 29)),      # 너무 먼 미래는 추정
    ([], [], None),
])
def test_pick_div_date(past, upcoming, want):
    assert md._pick_div_date(past, upcoming, TODAY) == want
