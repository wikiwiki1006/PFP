"""
운영 QA 2026-11-30 — 시장지표 탭·실적 탭·평단·종목 상세 문구의 서버 쪽.

  · 거시지표 응답에 **지표별 기준 시점**(`as_of`)이 붙는다. 화면에 기준일이 없어 한 달 묵은
    CPI 와 어제 금리가 같은 시점처럼 보였다. 값이 없는 지표는 기준일도 없다.
    공용 캐시 키는 모양이 바뀌었으므로 버전을 올렸다 (옛 행에는 as_of 가 없다).
  · 실적·배당 행에 ISO 날짜(`earn_date_iso`·`div_date_iso`)가 붙는다. 'Jan 27' 은 연도가 없고
    한국 화면에 영어 월이었다. 옛 필드는 그대로 둔다 (다른 호출부 호환). 더해진 필드라 캐시
    키는 그때 올리지 않았다(옛 행은 화면이 옛 문자열로 그렸다). 2026-12-02 에 배당락일 규칙 때문에 v2 로 올렸다.
  · 보유 상세의 평단은 화면 반올림 규칙(§2.4, `Decimal(repr(x))`)을 지킨다 — 사용자가 친
    180.255 가 파이썬 `round(…, 2)` 로 180.25 가 됐다 (화면 규칙이면 $180.26).
  · 미보유 종목의 포트폴리오 맥락 안내가 없앤 '목표 비중' 을 가리켰다.

전부 모킹이다 (네트워크·DB 없음).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from unittest import mock

import pandas as pd
import pytest

from backend.services import korea_macro as km
from backend.services import market_data as md


def _no_cache():
    return mock.patch("backend.services.shared_cache.get_or_fetch",
                      lambda key, fetch, **kw: fetch())


# ── 거시지표 as_of — 미국 ────────────────────────────────────────────────────

def _fred_frame():
    """월간·분기·일간 시리즈가 섞인 FRED 응답 대역. 마지막 관측 시점이 시리즈마다 다르다."""
    days = pd.date_range("2026-10-01", "2026-11-27", freq="B")
    df = pd.DataFrame(index=days)
    for c, v in [("DGS10", 4.5), ("DGS2", 4.1), ("BAMLH0A0HYM2", 3.2)]:
        df[c] = v
    df.loc[df.index[-1], "DGS2"] = float("nan")          # 2년물은 하루 덜 왔다
    months = pd.date_range("2025-08-01", "2026-10-01", freq="MS")
    m = pd.DataFrame({"FEDFUNDS": 3.88, "UNRATE": 4.1,
                      "CPIAUCSL": [300 + i for i in range(len(months))]}, index=months)
    q = pd.DataFrame({"A191RL1Q225SBEA": [2.0, 4.3]},
                     index=pd.to_datetime(["2026-04-01", "2026-07-01"]))
    return pd.concat([df, m, q]).sort_index()


def test_fred_macro_has_per_indicator_as_of():
    df = _fred_frame()
    with _no_cache(), mock.patch("pandas_datareader.data.DataReader", lambda *a, **k: df):
        out = md.get_fred_macro()

    a = out["as_of"]
    assert a["fed_rate"] == "2026-10", a          # 월간은 '그 달' — '10월 1일' 이 아니다
    assert a["cpi"] == "2026-10" and a["unemployment"] == "2026-10"
    assert a["gdp"] == "2026-Q3", a               # 분기
    assert a["y10"] == "2026-11-27" and a["bamlh0a0hym2"] == "2026-11-27"
    assert a["y2"] == "2026-11-26"
    # 스프레드는 두 금리가 다 있는 날까지만 말할 수 있다
    assert a["t10y2y"] == "2026-11-26"
    # 값 필드의 '빠짐' 목록에 as_of 가 섞이지 않는다
    assert "as_of" not in out["missing"]


def test_fred_macro_missing_value_has_no_as_of():
    df = _fred_frame().drop(columns=["BAMLH0A0HYM2"])
    with _no_cache(), mock.patch("pandas_datareader.data.DataReader", lambda *a, **k: df):
        out = md.get_fred_macro()
    assert out["bamlh0a0hym2"] is None
    assert out["as_of"]["bamlh0a0hym2"] is None


def test_fred_macro_total_failure_shape_has_as_of():
    with mock.patch("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: None):
        out = md.get_fred_macro()
    assert out["source"] == "fallback"
    assert out["as_of"] and all(v is None for v in out["as_of"].values())


# ── 거시지표 as_of — 한국 ────────────────────────────────────────────────────

def _ecos(stat, cycle, item, months_back=26):
    if (stat, item) == km._BASE_RATE[0::2]:
        return [("202610", 2.75), ("202611", 3.0)]
    if (stat, item) == km._CPI[0::2]:
        return [(f"2025{m:02d}", 117.0) for m in range(9, 13)] + \
               [(f"2026{m:02d}", 118.0 + m * 0.2) for m in range(1, 11)]
    if (stat, item) == km._Y3[0::2]:
        return [("20261126", 3.68), ("20261127", 3.685)]
    if (stat, item) == km._Y10[0::2]:
        return [("20261126", 3.83)]                       # 10년물이 하루 늦다
    return []


def test_korea_macro_has_per_indicator_as_of():
    with _no_cache(), \
         mock.patch.object(km, "_ecos_series", _ecos), \
         mock.patch.object(km, "_fred_unemployment", lambda: (2.6, "2026-10")), \
         mock.patch.object(km, "_usdkrw", lambda: (1327.58, "2026-11-28")):
        out = km.get_korea_macro()

    assert out["base_rate"] == 3.0 and out["y3"] == 3.685 and out["usdkrw"] == 1327.58
    a = out["as_of"]
    assert a["base_rate"] == "2026-11"
    assert a["cpi_yoy"] == "2026-10"
    assert a["y3"] == "2026-11-27" and a["y10"] == "2026-11-26"
    assert a["spread_10y3y"] == "2026-11-26"
    assert a["unemployment"] == "2026-10" and a["usdkrw"] == "2026-11-28"


def test_korea_macro_missing_value_has_no_as_of():
    with _no_cache(), \
         mock.patch.object(km, "_ecos_series", _ecos), \
         mock.patch.object(km, "_fred_unemployment", lambda: (None, None)), \
         mock.patch.object(km, "_usdkrw", lambda: (None, None)):
        out = km.get_korea_macro()
    assert out["unemployment"] is None and out["as_of"]["unemployment"] is None
    assert out["usdkrw"] is None and out["as_of"]["usdkrw"] is None


def test_macro_cache_keys_are_versioned():
    """모양이 바뀌었다 — 옛(v1) 행을 새 모양처럼 읽으면 as_of 없는 응답이 한 시간 나간다."""
    keys: list[str] = []

    def spy(key, fetch, **kw):
        keys.append(key)
        return None

    with mock.patch("backend.services.shared_cache.get_or_fetch", spy):
        md.get_fred_macro()
        km.get_korea_macro()
    assert "fred_macro:v1:US" not in keys and "korea_macro:v1:KR" not in keys
    assert any(k.startswith("fred_macro:") and k.endswith(":US") for k in keys)
    assert any(k.startswith("korea_macro:") and k.endswith(":KR") for k in keys)


def test_kr_macro_route_returns_korean_keys():
    """라우터는 시장대로 나눈다 — 한국은 ECOS 키(base_rate…)와 as_of."""
    from backend.routers import market as mr
    fake = {"base_rate": 3.0, "as_of": {"base_rate": "2026-11"}, "source": "ECOS+FRED"}
    with mock.patch("backend.services.korea_macro.get_korea_macro", return_value=fake):
        out = mr.macro_data(market="KR")
    assert out["base_rate"] == 3.0 and "fed_rate" not in out
    assert out["as_of"]["base_rate"] == "2026-11"
    # 응답이 제 시장을 밝힌다 — 화면이 다른 시장의 응답을 그리지 않게 (검증 2026-11-30)
    assert out["market"] == "KR"
    with mock.patch.object(mr, "get_fred_macro", return_value={"fed_rate": 3.88, "source": "FRED"}):
        assert mr.macro_data(market="US")["market"] == "US"


# ── 실적·배당 ISO 날짜 ────────────────────────────────────────────────────────

def test_fmp_earnings_dividends_carry_iso_dates(monkeypatch):
    from backend.services import fmp
    from backend.services import market_calendar as mc
    today = date(2026, 11, 30)
    monkeypatch.setattr(mc, "now_et", lambda: datetime(2026, 11, 30, 10, 0))
    monkeypatch.setattr(fmp, "earnings", lambda sym, limit=8: [
        {"date": "2027-01-27", "epsActual": None},
        {"date": "2026-10-28", "epsActual": 1.5},
    ])
    monkeypatch.setattr(fmp, "dividends", lambda sym, limit=12: [
        {"date": "2026-11-12", "adjDividend": 0.26, "frequency": "Quarterly"},
        {"date": "2027-02-10", "adjDividend": 0.26, "frequency": "Quarterly"},   # 선언만 된 미래
    ])
    monkeypatch.setattr(md, "_fmp_dividend_yield", lambda t, rows, today: ("0.40%", False))
    row = md._earnings_dividends_fmp("AAPL", "AAPL")
    assert row["earn_date_iso"] == "2027-01-27"
    assert row["div_date_iso"] == "2026-11-12"
    # 옛 필드는 그대로 (다른 호출부 호환)
    assert row["earn_date"] == "Jan 27" and row["div_date"] == "Nov 12"
    assert today  # noqa — 기준일 명시


def test_unknown_dates_have_no_iso_keys(monkeypatch):
    """모르는 날짜에 ISO 키를 만들지 않는다 — 실패 행의 모양은 예전과 같다."""
    from backend.services import fmp
    from backend.services import market_calendar as mc
    monkeypatch.setattr(mc, "now_et", lambda: datetime(2026, 11, 30, 10, 0))
    monkeypatch.setattr(fmp, "earnings", lambda sym, limit=8: [])
    monkeypatch.setattr(fmp, "dividends", lambda sym, limit=12: [])
    row = md._earnings_dividends_fmp("AAPL", "AAPL")
    assert "earn_date_iso" not in row and "div_date_iso" not in row
    assert row["earn_date"] == "N/A" and row["div_date"] == "-"


# ── 평단 표시 반올림 ─────────────────────────────────────────────────────────

def test_avg_cost_keeps_typed_value_for_screen_rounding():
    from backend.routers import portfolio as prt
    # 사용자가 친 180.255 — float 로는 180.25499… 라 round(…, 2) 는 180.25 다
    assert round(180.255, 2) == 180.25
    assert prt._avg_cost_for_display(180.255, 180.25) == 180.255
    # 여러 번 나눠 산 평단의 긴 꼬리는 4자리로 정리한다
    assert prt._avg_cost_for_display(100.12499999999999, 100.12) == 100.125
    # 모르는 값은 계산기 값을 그대로
    assert prt._avg_cost_for_display(None, 1.5) == 1.5
    assert prt._avg_cost_for_display(float("nan"), 1.5) == 1.5


def test_holdings_detail_sends_unrounded_avg_cost(monkeypatch):
    """엔드포인트가 계산기의 2자리 반올림 값 대신 보유의 평단을 보낸다."""
    from backend.routers import portfolio as prt
    holdings = {"NVDA": {"q": 4.0, "avg": 180.255, "sector": "Technology"},
                "CASH": {"q": 100.0, "avg": 1.0, "sector": "Cash"}}
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market: holdings)
    monkeypatch.setattr(prt, "get_close_df", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(prt, "_ensure_prev_close", lambda df, t: df)
    monkeypatch.setattr(prt, "_get_live_prices", lambda t: {})
    monkeypatch.setattr(prt, "_live_extended", lambda live: set())
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market: [])
    # 분석 엔드포인트는 보유·거래 기록을 한 커넥션으로 읽는다 (`get_ledger`, 2026-12-04)
    monkeypatch.setattr(prt, "get_ledger",
                        lambda uid, market="US": (prt.get_holdings(uid, market), prt.get_trade_log(uid, market)))
    monkeypatch.setattr(prt, "_period_covering_first_trade", lambda log: "1y")
    monkeypatch.setattr(prt, "_portfolio_close_df", lambda *a, **k: pd.DataFrame())
    # 보유 표는 /metrics 와 같은 장부를 쓴다 (`_shared_book`, 2026-12-08) — 장부의 체결가 이력도 대역으로
    monkeypatch.setattr(prt, "unadjusted_closes", lambda tickers: {})
    monkeypatch.setattr(prt, "get_holdings_detail", lambda h, df, live=None, fallback_df=None: [
        {"ticker": "NVDA", "avg_cost": round(180.255, 2), "is_live": False},
        {"ticker": "CASH", "avg_cost": 1.0},
    ])
    monkeypatch.setattr(prt, "_attach_ex_dividend", lambda rows: None)
    monkeypatch.setattr("backend.services.markets.name_map_for", lambda t, m: {})
    rows = prt.get_holdings_detail_endpoint(_auth={"uid": "u1"}, market="US")
    nvda = next(r for r in rows if r["ticker"] == "NVDA")
    assert nvda["avg_cost"] == 180.255, nvda


# ── 미보유 종목 안내 ─────────────────────────────────────────────────────────

def test_not_held_note_does_not_mention_removed_target_weight():
    from backend.services import quant_metrics as qm
    idx = pd.bdate_range(end="2026-11-27", periods=120)
    import numpy as np
    rng = np.random.default_rng(0)
    close = pd.DataFrame({t: 100 * np.cumprod(1 + rng.normal(0, 0.01, len(idx)))
                          for t in ["AAPL", "MSFT", "^GSPC"]}, index=idx)
    holdings = {"AAPL": {"q": 10, "avg": 100}, "CASH": {"q": 100}}
    out = qm.compute_optimizer_context("MSFT", holdings, close, close["MSFT"], market="US")
    assert out["in_portfolio"] is False
    assert "목표 비중" not in (out["note"] or ""), out["note"]
    assert out["note"] == qm.NOT_HELD_NOTE


# ── 평단 — 중간 반올림이 없어야 한다 (검증 2026-11-30) ─────────────────────────
#
# 51주@180.12 + 50주@180.13 의 정확한 평단은 180.1249504950… 라 화면은 $180.12 여야 한다.
# 저장이 4자리(180.1250)였고, 그걸 다시 화면이 반올림해 $180.13 이 됐다.

def _screen_2dp(v: float) -> str:
    """화면 formatPrice(toLocaleString) 와 같은 규칙 — 가장 짧은 십진 표현을 사사오입 (§2.4)."""
    from decimal import Decimal, ROUND_HALF_UP
    return str(Decimal(repr(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _replay_avg(trades):
    from backend.services import cash_ledger as cl
    st = cl.replay_ledger(trades, "US")
    return cl.stored_avg(st.positions["NVDA"])


def _buys(*pairs):
    rows = [{"id": 1, "date": "2026-09-01", "ticker": "CASH", "type": "DEPOSIT", "q": 1e6, "price": 1}]
    for i, (q, px) in enumerate(pairs, start=2):
        rows.append({"id": i, "date": "2026-09-02", "ticker": "NVDA", "type": "ADD", "q": q, "price": px})
    return rows


@pytest.mark.parametrize("pairs, want", [
    (((51, 180.12), (50, 180.13)), "180.12"),     # 정확히 180.12495… — 4자리 저장이 180.13 을 만들었다
    (((101, 180.12), (99, 180.13)), "180.12"),    # 180.12495
    (((4, 180.255),), "180.26"),                  # 사용자가 친 값은 친 값대로 (repr '180.255')
    (((1, 100.12), (1, 100.13)), "100.13"),       # 정확히 100.125 — 이진 꼬리에 끌려 내려가지 않는다
])
def test_stored_avg_then_display_has_no_double_rounding(pairs, want):
    from backend.routers import portfolio as prt
    stored = _replay_avg(_buys(*pairs))
    shown = prt._avg_cost_for_display(stored, None)
    assert _screen_2dp(shown) == want, (stored, shown)


def test_sync_holdings_writes_unrounded_avg(monkeypatch):
    """sync_holdings 가 저장하는 평단 자체가 4자리로 깎이지 않는다."""
    from backend.services import cash_ledger as cl
    saved = {}
    monkeypatch.setattr(cl, "save_holding", lambda t, q, avg, sector, uid, market=None: saved.__setitem__(t, avg))
    monkeypatch.setattr(cl, "delete_holding", lambda *a, **k: None)
    st = cl.replay_ledger(_buys((51, 180.12), (50, 180.13)), "US")
    cl.sync_holdings("u1", "US", st, {})
    assert saved["NVDA"] != 180.125, saved
    assert _screen_2dp(saved["NVDA"]) == "180.12", saved
