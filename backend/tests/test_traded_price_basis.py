"""
보유 종목 수익은 **체결가 단위**로 잰다 (운영자 결정 2026-12-04, `holdings_returns` docstring '가격 단위').

검증(2026-12-04) 세 곳이 독립으로 찾은 결함: 장부가 market_prices 의 배당 반영 수정 종가로 평가하는데
거래 단가는 실제 체결가(그날 종가 자동 입력 포함)라, 배당주를 산 날 가짜 손실(수정 계수 − 1)이, 판 날
가짜 이익이 생겼고 곡선의 과거 점이 그 뒤 배당만큼 낮게 나왔다 (KO 매수일 −1.77% · 삼성전자 −1.81%).

지키는 것:
  ① 배당락이 낀 시나리오에서 곡선·r_t·실현 손익·기간 막대가 체결가로 손 계산과 같다 (매수일 0%).
  ② 체결가 이력의 구멍 — 다음 관측의 수정 계수로 메운다. 마지막 확정 세션 구멍은 수정 종가 그대로.
  ③ 마지막 행(오늘 점)·지수 열은 그대로. 원본 프레임(메모리 캐시 객체)을 고치지 않는다.
  ④ 출처 실패·분할 반영 어긋남 → 그 종목만 수정 종가로 남고 응답이 price_basis·adjusted_tickers 로
     밝힌다 + 경고 로그 (§2.3 — 조용히 섞지 않는다).
  ⑤ 체결가 이력 캐시: 키에 시장·확정 세션, 정리 접두사 등록, 확정 전 봉 제외, 빈 이력은 실패,
     확정 세션 봉이 빠졌으면 짧은 수명.
  ⑥ 보유 표·섹터 비중은 반올림하지 않는다 (화면이 한 번만 반올림 — KR F7).

DB·네트워크 없이 잰다. 기대값은 전부 주석의 손 계산이다.
"""
from __future__ import annotations

import logging
from datetime import date
from unittest import mock

import numpy as np
import pandas as pd
import pytest

from backend.services import holdings_returns as hr
from backend.services import market_data as md
from backend.services import portfolio_calculator as pc
from backend.services import shared_cache as sc


@pytest.fixture(autouse=True)
def _no_session_trim():
    with mock.patch.object(pc, "_trim_to_session", lambda df, market="US": df):
        yield


@pytest.fixture(autouse=True)
def _clean_memory():
    md._cache.clear()
    yield
    md._cache.clear()


def _t(i, d, ticker, typ, q, price, origin="user"):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": origin}


# ── 배당락이 낀 미국 시나리오 ─────────────────────────────────────────────────────
#
#             03-02  03-03  03-04  03-05 │03-06  03-09  03-10  03-11(오늘 실시간)
#   KO 체결가   60     61     61     62  │60.5    61     62     63      03-06 배당락 $2
#   KO 수정    ×f     ×f     ×f     ×f  │ 그대로                       f = 1 − 2/62 (야후식)
#   거래             매수10        매도4          매수5
#                    @61           @62            @61      (전부 그날 체결가 종가)

_DAYS = ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06",
         "2026-03-09", "2026-03-10", "2026-03-11"]
_IDX = pd.DatetimeIndex(_DAYS)
_F = 1 - 2 / 62
_KO_RAW = pd.Series([60.0, 61.0, 61.0, 62.0, 60.5, 61.0, 62.0, 63.0], index=_IDX)
_KO_ADJ = _KO_RAW * np.where(_IDX < pd.Timestamp("2026-03-06"), _F, 1.0)
_ADJ_FRAME = pd.DataFrame({"KO": _KO_ADJ,
                           "^GSPC": [1000.0, 1001.0, 1002.0, 1003.0, 1004.0, 1005.0, 1006.0, 1007.0],
                           "^IXIC": [500.0, 501.0, 502.0, 503.0, 504.0, 505.0, 506.0, 507.0]},
                          index=_IDX)
_LOG = [_t(1, "2026-03-03", "KO", "ADD", 10, 61.0),
        _t(2, "2026-03-05", "KO", "SOLD", 4, 62.0),
        _t(3, "2026-03-09", "KO", "ADD", 5, 61.0)]
# 이 날 수정 종가 프레임에는 없지만 체결가 이력은 마지막 확정 세션(03-10)까지만 준다 (오늘 봉 제외)
_RAW = {"KO": _KO_RAW.iloc[:-1].copy()}

_WANT_R = [0.0,                 # 03-03 10 × (61 − 61) ÷ 610 — 체결가 = 종가
           0.0,                 # 03-04
           10 / 610,            # 03-05 10 × (62 − 61) + 4 × (62 − 62), 분모 610
           -9 / 372,            # 03-06 배당락 — 6 × (60.5 − 62) ÷ 372 (가격 수익률: 배당 제외)
           3 / 668,             # 03-09 6 × (61 − 60.5) + 5 × (61 − 61), 분모 363 + 305
           11 / 671,            # 03-10 11 × (62 − 61) ÷ 671
           11 / 682]            # 03-11 11 × (63 − 62) ÷ 682
_WANT_CURVE = [(0.0, 610.0, 610.0), (0.0, 610.0, 610.0), ((372 / 366 - 1) * 100, 372.0, 366.0),
               ((363 / 366 - 1) * 100, 363.0, 366.0), (0.0, 671.0, 671.0),
               ((682 / 671 - 1) * 100, 682.0, 671.0), ((693 / 671 - 1) * 100, 693.0, 671.0)]


def _traded_book(raw=None):
    frame, fb = hr.to_traded_prices(_ADJ_FRAME, _RAW if raw is None else raw, ["KO"])
    return hr.build_book(_LOG, frame, "US", benchmarks=["^GSPC", "^IXIC"]), frame, fb


def test_the_curve_and_daily_returns_are_on_the_traded_price():
    book, frame, fb = _traded_book()
    assert fb == {}
    assert list(frame["KO"]) == pytest.approx(list(_KO_RAW)), "종목 열이 체결가가 아니다"
    for got, want in zip(book.daily_return, _WANT_R):
        assert got == pytest.approx(want, abs=1e-12)
    for p, (rp, mv, cb) in zip(hr.curve_points(book), _WANT_CURVE):
        assert p["return_pct"] == pytest.approx(rp, abs=1e-4)
        assert p["market_value"] == pytest.approx(mv) and p["cost_basis"] == pytest.approx(cb)


def test_the_old_adjusted_frame_made_a_fake_buy_day_loss():
    """회귀 기준 — 바꾸기 전(수정 종가 프레임)은 매수일 r = f − 1 (−3.23%), 곡선 첫 점도 −3.23% 였다."""
    old = hr.build_book(_LOG, _ADJ_FRAME, "US")
    assert old.daily_return[0] == pytest.approx(_F - 1)
    assert old.return_pct[0] == pytest.approx((_F - 1) * 100)
    new, _, _ = _traded_book()
    assert new.daily_return[0] == pytest.approx(0.0) and new.return_pct[0] == pytest.approx(0.0)


def test_realized_pnl_and_trade_markers_are_in_traded_prices():
    book, _, _ = _traded_book()
    sell = [m for m in hr.trade_markers(book) if m["side"] == "SELL"][0]
    assert sell["realized_pnl"] == pytest.approx(4.0)                    # (62 − 61) × 4
    assert sell["realized_pct"] == pytest.approx((62 / 61 - 1) * 100, abs=1e-4)
    assert sell["price"] == 62.0 and sell["amount"] == pytest.approx(248.0)


def test_period_bars_are_price_returns_against_price_indices():
    book, _, _ = _traded_book()
    bars = hr.period_returns(book, "1w", date(2026, 3, 11), ["^GSPC"])
    w1 = ((1 + 10 / 610) * (1 - 9 / 372) - 1) * 100
    w2 = ((1 + 3 / 668) * (1 + 11 / 671) * (1 + 11 / 682) - 1) * 100
    assert [b["label"] for b in bars] == ["03/02 주", "03/09 주"]
    assert bars[0]["portfolio_pct"] == pytest.approx(w1, abs=1e-4)
    assert bars[1]["portfolio_pct"] == pytest.approx(w2, abs=1e-4)
    # 지수 열은 그대로 — 기간 직전 세션(03-02) → 03-06
    assert bars[0]["benchmarks"]["^GSPC"] == pytest.approx((1004 / 1000 - 1) * 100, abs=1e-4)


# ── 구멍 · 마지막 행 · 원본 · 지수 ─────────────────────────────────────────────────

def test_an_interior_hole_takes_the_next_observations_factor():
    """03-04 체결가가 없다 → 다음 관측(03-05)의 F = f 로 수정 종가를 되돌린다 = 61."""
    raw = {"KO": _RAW["KO"].drop(pd.Timestamp("2026-03-04"))}
    frame, fb = hr.to_traded_prices(_ADJ_FRAME, raw, ["KO"])
    assert fb == {} and frame.loc["2026-03-04", "KO"] == pytest.approx(61.0)


def test_a_hole_at_the_last_settled_session_keeps_the_adjusted_close():
    """출처가 마지막 확정 세션(03-10) 봉을 아직 안 줬다 (야후 NaN 종가 — 검증 KR F3 와 같은 구멍).
    그 세션은 수정 종가 = 체결가다 (그 뒤 배당락이 없다) — 앞 종가(03-09)로 메우지 않는다."""
    raw = {"KO": _RAW["KO"].iloc[:-1]}
    frame, fb = hr.to_traded_prices(_ADJ_FRAME, raw, ["KO"])
    assert fb == {} and frame.loc["2026-03-10", "KO"] == pytest.approx(62.0)


def test_the_last_row_index_columns_and_the_original_frame_are_untouched():
    raw = {"KO": _KO_RAW.copy()}
    raw["KO"].iloc[-1] = 62.9                                  # 출처의 오늘 값이 실시간가와 달라도
    before = _ADJ_FRAME.copy()
    frame, _ = hr.to_traded_prices(_ADJ_FRAME, raw, ["KO"])
    assert frame["KO"].iloc[-1] == 63.0, "마지막 행(오늘 점)을 바꿨다"
    pd.testing.assert_frame_equal(_ADJ_FRAME, before)           # 메모리 캐시 객체를 고치지 않는다
    pd.testing.assert_series_equal(frame["^GSPC"], before["^GSPC"])
    # raw 에 키가 없는 열(대상 아님)은 건드리지 않는다
    same, fb = hr.to_traded_prices(_ADJ_FRAME, {}, ["KO"])
    assert fb == {} and list(same["KO"]) == list(_ADJ_FRAME["KO"])


# ── 못 바꾸는 경우 ────────────────────────────────────────────────────────────────

def test_an_unavailable_history_leaves_the_ticker_adjusted_and_says_so():
    frame, fb = hr.to_traded_prices(_ADJ_FRAME, {"KO": None}, ["KO"])
    assert fb == {"KO": "unavailable"}
    assert list(frame["KO"]) == list(_ADJ_FRAME["KO"])
    _, fb2 = hr.to_traded_prices(_ADJ_FRAME, {"KO": pd.Series(dtype=float)}, ["KO"])
    assert fb2 == {"KO": "empty"}
    assert set(hr.TRADED_FALLBACK_REASONS) >= {"unavailable", "empty", "split_mismatch"}


@pytest.mark.parametrize("scale_before, why", [
    (10.0, "체결가 이력이 분할 전 단위 (10:1 분할이 한쪽에만)"),
    (0.5, "수정 종가가 체결가보다 높다 (역분할이 한쪽에만)"),
])
def test_a_split_mismatch_is_not_mixed_in(scale_before, why):
    raw = _RAW["KO"].copy()
    raw[raw.index < pd.Timestamp("2026-03-05")] *= scale_before
    frame, fb = hr.to_traded_prices(_ADJ_FRAME, {"KO": raw}, ["KO"])
    assert fb == {"KO": "split_mismatch"}, why
    assert list(frame["KO"]) == list(_ADJ_FRAME["KO"])


# ── 엔드포인트: price_basis · adjusted_tickers ──────────────────────────────────

@pytest.fixture
def api(monkeypatch):
    from backend.routers import portfolio as prt
    state = {"holdings": {"KO": {"q": 11, "avg": 61.0, "sector": "Staples"}}, "log": list(_LOG),
             "raw": dict(_RAW), "frame": _ADJ_FRAME}
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market="US": dict(state["holdings"]))
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market="US": list(state["log"]))
    # 분석 엔드포인트는 보유·거래 기록을 한 커넥션으로 읽는다 (`get_ledger`, 2026-12-04)
    monkeypatch.setattr(prt, "get_ledger",
                        lambda uid, market="US": (prt.get_holdings(uid, market), prt.get_trade_log(uid, market)))
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: state["frame"].copy())

    def raw_closes(tickers):
        if isinstance(state["raw"], Exception):
            raise state["raw"]
        return {t: state["raw"].get(t) for t in tickers}
    monkeypatch.setattr(prt, "unadjusted_closes", raw_closes)
    monkeypatch.setattr(prt, "_inject_live", lambda df, market=None, extended_out=None: df)
    monkeypatch.setattr(prt, "_get_live_prices", lambda tickers: {})
    monkeypatch.setattr(prt, "_ensure_prev_close", lambda df, tickers: df)
    monkeypatch.setattr(prt, "_market_today", lambda market: date(2026, 3, 11))
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, market=None: {t: t for t in tickers})
    monkeypatch.setattr(md, "volatility_index", lambda market: {"value": None})
    prt._basis_warned.clear()
    return prt, state


def test_endpoints_use_traded_prices_and_say_so(api):
    prt, _ = api
    curve = prt.get_equity_curve(_auth={"uid": "u"}, market="US")
    assert curve["price_basis"] == "traded" and curve["adjusted_tickers"] == []
    assert [p["return_pct"] for p in curve["points"]] == [
        pytest.approx(rp, abs=1e-4) for rp, _, _ in _WANT_CURVE]
    bars = prt.get_period_returns(interval="1w", _auth={"uid": "u"}, market="US")
    assert bars["price_basis"] == "traded"
    assert bars["periods"][0]["portfolio_pct"] == pytest.approx(
        ((1 + 10 / 610) * (1 - 9 / 372) - 1) * 100, abs=1e-4)
    m = prt.get_metrics(_auth={"uid": "u"}, market="US")
    assert m["price_basis"] == "traded" and m["adjusted_tickers"] == []
    # 보유 평가액·보유 종목 수익(오늘 점)은 마지막 행 그대로 — 11 × 63
    assert m["holdings_value"] == pytest.approx(693.0)


@pytest.mark.parametrize("raw", [{"KO": None}, RuntimeError("source down")])
def test_a_failed_history_is_flagged_and_logged_not_hidden(api, caplog, raw):
    prt, state = api
    state["raw"] = raw
    with caplog.at_level(logging.WARNING, logger="backend.routers.portfolio"):
        curve = prt.get_equity_curve(_auth={"uid": "u"}, market="US")
    assert curve["price_basis"] == "adjusted" and curve["adjusted_tickers"] == ["KO"]
    # 값은 예전(수정 종가)과 같다 — 위조하지 않고 단위만 밝힌다
    old = hr.curve_points(hr.build_book(_LOG, _ADJ_FRAME, "US"), holdings=True)
    assert curve["points"] == old
    assert any("수정 종가" in r.getMessage() for r in caplog.records), "실패가 로그에 없다"


def test_one_failed_ticker_of_two_is_mixed(api):
    prt, state = api
    state["frame"] = _ADJ_FRAME.assign(PEP=_ADJ_FRAME["KO"] * 2)
    state["log"] = list(_LOG) + [_t(9, "2026-03-03", "PEP", "ADD", 1, 122.0)]
    state["holdings"] = {**state["holdings"], "PEP": {"q": 1, "avg": 122.0, "sector": "Staples"}}
    state["raw"] = {"KO": _RAW["KO"], "PEP": None}
    out = prt.get_period_returns(interval="1m", _auth={"uid": "u"}, market="US")
    assert out["price_basis"] == "mixed" and out["adjusted_tickers"] == ["PEP"]


def test_a_korean_book_converts_the_stock_not_the_indices(monkeypatch):
    """한국도 같은 규칙 — 삼성전자 수정 종가 → 체결가, ^KS11·^KQ11 은 그대로 (§2.1)."""
    ss = "005930.KS"
    idx = pd.bdate_range("2026-09-24", periods=4)                 # 09-24(목) 09-25 09-28 09-29
    raw = pd.Series([196_500.0, 200_000.0, 195_399.0, 201_000.0], index=idx)   # idx[2] 배당락 4,601원
    f = 1 - 4_601 / 200_000
    adj = raw * np.where(idx < idx[2], f, 1.0)
    frame = pd.DataFrame({ss: adj, "^KS11": [2500.0, 2510.0, 2490.0, 2520.0],
                          "^KQ11": [800.0, 801.0, 799.0, 805.0]}, index=idx)
    out, fb = hr.to_traded_prices(frame, {ss: raw.iloc[:-1]}, [ss])
    assert fb == {} and list(out[ss]) == pytest.approx(list(raw))
    pd.testing.assert_frame_equal(out[["^KS11", "^KQ11"]], frame[["^KS11", "^KQ11"]])
    book = hr.build_book([_t(1, idx[0].strftime("%Y-%m-%d"), ss, "ADD", 20, 196_500.0)], out, "KR")
    assert book.return_pct[0] == pytest.approx(0.0), "매수일 가짜 손실 (검증 KR F1: −1.88%)"
    assert book.daily_return[2] == pytest.approx(195_399 / 200_000 - 1)    # 배당락일 = 가격 하락


# ── 체결가 이력 캐시 (market_data.unadjusted_closes) ───────────────────────────────

def test_the_cache_key_carries_market_and_session_and_the_prefix_is_purged(monkeypatch):
    seen = {}

    def fake_many(fetches, **kw):
        seen.update(keys=sorted(fetches), kw=kw)
        return {k: None for k in fetches}
    monkeypatch.setattr(sc, "get_or_fetch_many", fake_many)
    monkeypatch.setattr(md, "last_session_for",
                        lambda t: date(2026, 12, 3) if t.endswith(".KS") else date(2026, 12, 2))
    got = md.unadjusted_closes(["005930.KS", "KO", "^GSPC", "^KS11", "BTC-USD", "CASH", "KO"])
    assert seen["keys"] == ["raw_close:v1:KR:005930.KS:2026-12-03", "raw_close:v1:US:KO:2026-12-02"]
    assert set(got) == {"005930.KS", "KO"}, "지수·암호화폐·CASH 는 대상이 아니다"
    assert "raw_close" in sc.SHARED_PREFIXES


def test_the_fetch_drops_unsettled_bars_and_marks_a_lagging_source(monkeypatch):
    rows = pd.DataFrame({"Close": [100.0, float("nan"), 102.0, 103.0]},
                        index=pd.to_datetime(["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]))
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: rows.copy())
    s = md._fetch_raw_closes("KO", date(2026, 12, 3))
    assert list(s.index.strftime("%Y-%m-%d")) == ["2026-12-01", "2026-12-03"], "확정 전 봉·NaN 이 들어갔다"
    assert s.attrs["lag"] is False
    lag = md._fetch_raw_closes("KO", date(2026, 12, 2))           # 그 세션 종가가 NaN — 출처 구멍
    assert list(lag.index.strftime("%Y-%m-%d")) == ["2026-12-01"] and lag.attrs["lag"] is True
    # 수명: 확정 세션 봉이 빠졌으면 짧게
    ttl = {}

    def fake_many(fetches, *, ttl_of, **kw):
        out = {k: f() for k, f in fetches.items()}
        ttl.update({k: ttl_of(v) for k, v in out.items()})
        return out
    monkeypatch.setattr(sc, "get_or_fetch_many", fake_many)
    monkeypatch.setattr(md, "last_session_for", lambda t: date(2026, 12, 2))
    md.unadjusted_closes(["KO"])
    assert list(ttl.values()) == [md._RAW_CLOSE_LAG_TTL]


@pytest.mark.parametrize("rows", [
    pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"]),   # yfinance 'possibly delisted'
    pd.DataFrame({"Close": [float("nan")]}, index=pd.to_datetime(["2026-12-01"])),
])
def test_an_empty_history_is_a_failure_not_a_value(monkeypatch, rows):
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: rows)
    assert md._fetch_raw_closes("KO", date(2026, 12, 3)) is None


def test_a_source_exception_is_a_failure(monkeypatch):
    def boom(t, start, end=None):
        raise RuntimeError("fmp 500")
    monkeypatch.setattr(md, "unadjusted_ohlcv", boom)
    assert md._fetch_raw_closes("KO", date(2026, 12, 3)) is None


# ── 비중은 반올림하지 않는다 (KR F7) ─────────────────────────────────────────────

def test_holding_weights_are_not_rounded():
    hold = {"A": {"q": 1, "avg": 1.0, "sector": "X"}, "B": {"q": 2, "avg": 1.0, "sector": "Y"}}
    px = pd.DataFrame({"A": [1.0, 1.0], "B": [1.0, 1.0]}, index=pd.to_datetime(["2026-12-01", "2026-12-02"]))
    rows = {r["ticker"]: r for r in pc.get_holdings_detail(hold, pd.DataFrame(), fallback_df=px)}
    assert rows["A"]["weight"] == 1 / 3 and rows["B"]["weight"] == 2 / 3
    assert sum(r["weight"] for r in rows.values()) == pytest.approx(1.0, abs=1e-12)


def test_sector_weights_are_not_rounded(monkeypatch):
    from backend.routers import portfolio as prt
    hold = {"A": {"q": 1, "avg": 1.0, "sector": "X"}, "B": {"q": 2, "avg": 1.0, "sector": "Y"}}
    px = pd.DataFrame({"A": [1.0, 1.0], "B": [1.0, 1.0]}, index=pd.to_datetime(["2026-12-01", "2026-12-02"]))
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market="US": dict(hold))
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: px.copy())
    monkeypatch.setattr(prt, "_inject_live", lambda df, market=None: df)
    out = prt.get_sector_weights(_auth={"uid": "u"}, market="US")
    assert out == {"Y": 2 / 3, "X": 1 / 3}
