"""
거래 입력의 '그날 종가' — GET /api/portfolio/close-on (services/close_on.py, 2026-12-02).

운영자 요청: 등록 마법사·추가 매수/매도에서 종목과 거래일이 정해지면 단가를 **그날 종가**로
채운다 (사용자가 고칠 수 있다). 지키는 것:

  ① 지난 거래일 → 그날의 **미조정** 종가 (배당 반영 수정주가가 아니다 — 실제 체결가에 가깝게).
     통화는 티커가 정한다 (미국 USD 센트 · 한국 KRW 1원 단위, 사사오입).
  ② 휴장일 → 그 앞 마지막 종가, date_used 가 그 날짜다 (화면이 '11/28 종가').
  ③ 오늘 확정 전 (미국 16:00 ET · 조기 폐장 13:00 / 한국 16:00 KST) → 실시간가, settled=False.
     한국 15:30~16:00 은 정규장이 끝났어도 확정 전이다 (동시호가 결과가 늦게 온다, §2.5).
  ④ 확정 뒤인데 출처에 오늘 봉이 아직 없다 → 어제 종가를 오늘 값으로 내지 않고 실시간가.
  ⑤ 못 받으면 예외(503/404) — 0 이나 지어낸 값을 돌려주지 않는다 (§2.3). 출처 예외 문구는 응답에 없다.
  ⑥ 미래 날짜·형식 오류는 400.
  ⑦ 공용 캐시 키에 시장이 들어가고(§2.1), 정리 접두사에 등록돼 있다.

네트워크 없이 잰다 — 출처(FMP eod · yfinance history · live_quotes)는 전부 가짜다.
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException

from backend.routers import portfolio as prt
from backend.services import close_on as co
from backend.services import fmp
from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal
from backend.services import market_data as md
from backend.services import shared_cache as sc


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    md._cache.clear()
    # 한국 캘린더는 관측 기반(네트워크) — 비워 두면 '평일 = 개장' 으로 내려간다.
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: frozenset())
    yield
    md._cache.clear()


def _et(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=mcal.ET)


def _kst(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=mcal.KST)


@pytest.fixture
def us_fmp(monkeypatch):
    """미국 종목은 FMP 경로. eod 호출을 기록하고 표를 돌려준다."""
    state = {"calls": [], "rows": {}, "exc": None}
    monkeypatch.setattr(fmp, "enabled", lambda: True)

    def eod(symbol, start, end=None, *, adjusted):
        state["calls"].append((symbol, start, end, adjusted))
        if state["exc"]:
            raise state["exc"]
        rows = {pd.Timestamp(k): v for k, v in state["rows"].items() if start <= k <= (end or k)}
        return pd.DataFrame({"close": list(rows.values())}, index=list(rows.keys()))
    monkeypatch.setattr(fmp, "eod", eod)
    return state


@pytest.fixture
def live(monkeypatch):
    state = {"price": None, "calls": 0}

    def get_quote(sym, **kw):
        state["calls"] += 1
        return {"price": state["price"]} if state["price"] is not None else None
    monkeypatch.setattr(lq, "get_quote", get_quote)
    return state


# ── ① 지난 거래일 ─────────────────────────────────────────────────────────────

def test_a_past_us_trading_day_gives_the_unadjusted_close(us_fmp, live):
    us_fmp["rows"] = {date(2026, 11, 24): 230.115, date(2026, 11, 25): 231.445}
    out = co.close_on("AAPL", date(2026, 11, 25), now=_et(2026, 12, 2, 11))
    assert out == {"ticker": "AAPL", "date_requested": "2026-11-25", "date_used": "2026-11-25",
                   "close": 231.45, "currency": "USD", "settled": True, "source": "close"}
    assert all(c[3] is False for c in us_fmp["calls"]), "배당 반영 수정주가를 받았다 — 실제 체결가가 아니다"
    assert live["calls"] == 0


def test_a_kr_past_day_is_whole_won_from_unadjusted_yfinance(monkeypatch, live):
    import yfinance as yf
    seen = {}

    def history(start, end, auto_adjust):
        seen["auto_adjust"] = auto_adjust
        idx = pd.DatetimeIndex(["2026-11-26", "2026-11-27"]).tz_localize("Asia/Seoul")
        return pd.DataFrame({"Close": [71_850.0, 72_349.5]}, index=idx)
    monkeypatch.setattr(yf, "Ticker", lambda sym: SimpleNamespace(history=history))
    out = co.close_on("005930.KS", date(2026, 11, 27), now=_kst(2026, 12, 2, 10))
    assert seen["auto_adjust"] is False
    assert out["close"] == 72_350 and out["currency"] == "KRW"
    assert out["date_used"] == "2026-11-27" and out["source"] == "close" and out["settled"] is True


# ── ② 휴장일 ─────────────────────────────────────────────────────────────────

def test_a_weekend_uses_the_last_close_before_it(us_fmp, live):
    us_fmp["rows"] = {date(2026, 11, 26 - 1): 230.0, date(2026, 11, 27): 232.0}   # 11-26 추수감사절 휴장
    out = co.close_on("AAPL", date(2026, 11, 29), now=_et(2026, 12, 2, 11))      # 일요일
    assert out["date_used"] == "2026-11-27" and out["close"] == 232.0
    assert out["date_requested"] == "2026-11-29"


# ── ③ 오늘 확정 전 → 실시간가 ────────────────────────────────────────────────

def test_us_today_before_the_close_is_live(us_fmp, live):
    live["price"] = 233.337
    out = co.close_on("AAPL", date(2026, 12, 2), now=_et(2026, 12, 2, 11))
    assert out["source"] == "live" and out["settled"] is False and out["session"] == "open"
    assert out["close"] == 233.34 and out["date_used"] == "2026-12-02"
    assert us_fmp["calls"] == [], "확정 전 오늘에 일봉을 받으러 갔다"


def test_us_early_close_day_settles_at_13(us_fmp, live):
    """추수감사절 다음 날(2026-11-27)은 13:00 ET 에 확정 — 14:00 이면 일봉 종가다."""
    us_fmp["rows"] = {date(2026, 11, 27): 232.0}
    out = co.close_on("AAPL", date(2026, 11, 27), now=_et(2026, 11, 27, 14))
    assert out["source"] == "close" and out["settled"] is True


def test_kr_after_1530_but_before_1600_is_still_live(monkeypatch, live):
    import yfinance as yf
    monkeypatch.setattr(yf, "Ticker", lambda sym: pytest.fail("확정 전인데 일봉을 받았다"))
    live["price"] = 72_000.0
    out = co.close_on("005930.KS", date(2026, 12, 2), now=_kst(2026, 12, 2, 15, 45))
    assert out["source"] == "live" and out["settled"] is False and out["close"] == 72_000
    assert out["session"] == "post", "정규장은 끝났지만 확정 전 — 화면이 '마감 직후' 로 말한다"


def test_kr_before_the_open_is_live_with_a_pre_session(monkeypatch, live):
    live["price"] = 71_500.0
    out = co.close_on("005930.KS", date(2026, 12, 2), now=_kst(2026, 12, 2, 4, 16))
    assert out["source"] == "live" and out["session"] == "pre"


# ── ④ 확정 뒤인데 오늘 봉이 아직 없다 ────────────────────────────────────────

def test_settled_today_without_todays_bar_is_live_not_yesterday(us_fmp, live):
    us_fmp["rows"] = {date(2026, 12, 1): 230.0}
    live["price"] = 234.0
    out = co.close_on("AAPL", date(2026, 12, 2), now=_et(2026, 12, 2, 16, 30))
    assert out["source"] == "live" and out["close"] == 234.0 and out["settled"] is True
    assert out["date_used"] == "2026-12-02"


# ── ⑤ 실패는 값이 아니다 ─────────────────────────────────────────────────────

def test_a_source_error_raises_503_without_a_value(us_fmp, live):
    us_fmp["exc"] = fmp.FMPError("internal xyz")
    with pytest.raises(co.CloseOnError) as e:
        co.close_on("AAPL", date(2026, 11, 25), now=_et(2026, 12, 2, 11), label="AAPL")
    assert e.value.status == 503 and "xyz" not in e.value.message


def test_no_close_in_the_window_is_404(us_fmp, live):
    us_fmp["rows"] = {}
    with pytest.raises(co.CloseOnError) as e:
        co.close_on("AAPL", date(2026, 11, 25), now=_et(2026, 12, 2, 11))
    assert e.value.status == 404


def test_a_date_before_listing_is_404_not_a_crash(monkeypatch, live):
    """상장 전 날짜 — yfinance 는 'possibly delisted' 와 빈 표를 준다. 빈 계열(RangeIndex)을 날짜와
    비교하다 터져 503('못 받음')이 됐다 (브라우저 실측 NAVER 1990-01-02). '종가 없음' 404 다."""
    import yfinance as yf
    monkeypatch.setattr(yf, "Ticker", lambda sym: SimpleNamespace(
        history=lambda start, end, auto_adjust: pd.DataFrame()))
    with pytest.raises(co.CloseOnError) as e:
        co.close_on("035420.KS", date(1990, 1, 2), now=_kst(2026, 12, 2, 10))
    assert e.value.status == 404


def test_live_unavailable_is_503_not_zero(us_fmp, live):
    live["price"] = None
    with pytest.raises(co.CloseOnError) as e:
        co.close_on("AAPL", date(2026, 12, 2), now=_et(2026, 12, 2, 11))
    assert e.value.status == 503


def test_zero_and_nan_closes_are_not_prices(us_fmp, live):
    us_fmp["rows"] = {date(2026, 11, 24): 229.0, date(2026, 11, 25): float("nan")}
    out = co.close_on("AAPL", date(2026, 11, 25), now=_et(2026, 12, 2, 11))
    assert out["date_used"] == "2026-11-24" and out["close"] == 229.0


# ── ⑥ 라우터: 형식·미래·심볼 정리·예외 숨김 ─────────────────────────────────

@pytest.fixture
def router_env(monkeypatch):
    monkeypatch.setattr("backend.services.markets.universe_lookup",
                        lambda sym, market: {"ticker": "005930.KS", "name": "삼성전자"}
                        if sym.split(".")[0] == "005930" else None)
    monkeypatch.setattr(prt, "_ticker_label", lambda t: t)
    return monkeypatch


def test_router_rejects_a_bad_date(router_env):
    with pytest.raises(HTTPException) as e:
        prt.get_close_on("AAPL", "2026/11/25", _auth={"uid": "u"}, market="US")
    assert e.value.status_code == 400


def test_router_rejects_the_future(router_env):
    with pytest.raises(HTTPException) as e:
        prt.get_close_on("AAPL", "2999-01-01", _auth={"uid": "u"}, market="US")
    assert e.value.status_code == 400


def test_router_canonicalises_a_bare_kr_code_and_names_it(router_env):
    seen = {}

    def fake(sym, day, *, label="", now=None):
        seen.update(sym=sym, label=label)
        raise co.CloseOnError(503, f"{label} 종가를 지금 받아오지 못했습니다")
    router_env.setattr(co, "close_on", fake)
    with pytest.raises(HTTPException) as e:
        prt.get_close_on("005930", "2026-11-27", _auth={"uid": "u"}, market="KR")
    assert seen == {"sym": "005930.KS", "label": "삼성전자"}
    assert e.value.status_code == 503 and "삼성전자" in e.value.detail


def test_router_hides_unexpected_exceptions(router_env):
    def boom(sym, day, *, label="", now=None):
        raise RuntimeError("secret internals")
    router_env.setattr(co, "close_on", boom)
    with pytest.raises(HTTPException) as e:
        prt.get_close_on("AAPL", "2026-11-25", _auth={"uid": "u"}, market="US")
    assert e.value.status_code == 503 and "secret" not in e.value.detail


# ── ⑦ 캐시 ───────────────────────────────────────────────────────────────────

def test_the_cache_key_carries_the_market_and_the_prefix_is_purged(monkeypatch):
    keys = []
    monkeypatch.setattr(sc, "get_or_fetch", lambda key, fetch, **kw: keys.append(key) or None)
    co._cached_close("005930.KS", date(2026, 11, 27), date(2026, 12, 2))
    co._cached_close("AAPL", date(2026, 11, 27), date(2026, 12, 2))
    assert keys == ["close_on:KR:005930.KS:2026-11-27", "close_on:US:AAPL:2026-11-27"]
    assert "close_on" in sc.SHARED_PREFIXES


def test_a_settled_answer_is_reused(us_fmp, live):
    us_fmp["rows"] = {date(2026, 11, 25): 231.0}
    co.close_on("AAPL", date(2026, 11, 25), now=_et(2026, 12, 2, 11))
    co.close_on("AAPL", date(2026, 11, 25), now=_et(2026, 12, 2, 11))
    assert len(us_fmp["calls"]) == 1, "확정된 날 종가를 매번 출처에 물었다"
