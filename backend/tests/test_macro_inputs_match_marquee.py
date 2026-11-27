"""매크로 시나리오의 시장 입력값이 같은 시각 상단 시세 띠와 같다 (ISSUES Q-4).

예전 시나리오 입력(`ai_analysis.gather_yfinance_market_data`)은 일봉 DB 의 마지막 두
관측치였고, 띠(`/api/market/snapshot`)는 실시간 시세(`live_quotes.get_quotes`)였다.
같은 시각에 BTC 가 $58,883 −4.88% 대 약 $60.7k +1.1%, WTI 가 +0.24% 대 +2.13% 로 달랐다.

지금: 둘 다 `get_quotes` 를 같은 인자로 부른다. 실시간을 못 받은 티커만 일봉 종가로
메우고, 섞이면 그 줄에 적는다 (§2.3 — 조용히 섞지 않는다).
"""
from __future__ import annotations

import logging
from unittest import mock

import pandas as pd
import pytest

from backend.services import ai_analysis


# 일봉 DB — 띠와 다른 값 (옛 시나리오가 실던 것).
def _daily_frame() -> pd.DataFrame:
    idx = pd.DatetimeIndex(["2026-11-19", "2026-11-20"])
    return pd.DataFrame({
        "BTC-USD": [61912.0, 58883.0],        # −4.89%
        "CL=F":    [70.00, 70.17],             # +0.24%
        "^GSPC":   [6000.0, 6050.0],
        "^IXIC":   [20000.0, 20100.0],
        "^KS11":   [4853.85, 4900.0],
        "^KQ11":   [644.51, 650.0],
        "USDKRW=X": [1346.13, 1350.0],
        "^TNX":    [4.920, 4.803],
    }, index=idx)


def _q(price, pct, prev=None, age=5.0):
    return {"price": price, "change_1d_pct": pct, "prev_close": prev,
            "age_sec": age, "session": "open", "source": "poll"}


# 실시간 — 띠가 보여 주는 값.
_LIVE = {
    "BTC-USD":  _q(60700.0, 1.1, 60039.56),
    "CL=F":     _q(71.66, 2.13, 70.17),
    "^GSPC":    _q(6100.0, 0.83, 6050.0),
    "^IXIC":    _q(20300.0, 1.0, 20100.0),
    "^KS11":    _q(4950.0, 1.02, 4900.0),
    "USDKRW=X": _q(1352.0, 0.15, 1350.0),
    "^TNX":     _q(4.850, 0.98, 4.803),
}


def _fake_get_quotes(live: dict, calls: list):
    def _gq(tickers, max_age=60, force=False, backfill=True, interval="1m"):
        calls.append({"tickers": list(tickers), "max_age": max_age,
                      "backfill": backfill, "interval": interval})
        return {t: dict(live[t]) for t in tickers if t in live}
    return _gq


def _block(market: str, live: dict, calls: list | None = None, get_quotes=None) -> str:
    calls = [] if calls is None else calls
    gq = get_quotes or _fake_get_quotes(live, calls)
    with mock.patch("backend.services.live_quotes.get_quotes", side_effect=gq), \
         mock.patch("backend.db.is_available", return_value=True), \
         mock.patch("backend.db.market_cache.get_prices_from_db", return_value=_daily_frame()), \
         mock.patch("backend.services.price_source.download_close",
                    side_effect=AssertionError("핵심 지수가 있는데 직접 조회로 갔다")), \
         mock.patch("backend.services.market_data.volatility_index",
                    return_value={"value": 20.0, "change_pct": 1.0, "as_of": "2026-11-20"}), \
         mock.patch.object(ai_analysis, "build_macro_block", return_value=""):
        return ai_analysis.gather_yfinance_market_data(market)


def _row(text: str, name: str) -> str:
    return next(ln.strip() for ln in text.splitlines() if ln.strip().startswith(name + ":"))


def test_scenario_inputs_are_the_marquee_quotes():
    text = _block("US", _LIVE)
    assert _row(text, "Bitcoin") == "Bitcoin: 60,700$ (+1.10% d/d)", text
    assert _row(text, "WTI Crude") == "WTI Crude: 71.66$/bbl (+2.13% d/d)", text
    assert "58,883" not in text and "-4.8" not in text
    # 금리는 실시간 전일 종가 대비 bp
    assert _row(text, "미국 10년물 금리") == "미국 10년물 금리: 4.850% (전일 대비 +4.7bp)"
    # 출처·기준 시각을 적는다
    src = next(ln for ln in text.splitlines() if "(source:" in ln)
    assert "실시간 시세" in src and "상단 시세 띠와 같은 출처" in src and " ET 기준" in src, src


def test_scenario_and_marquee_call_live_quotes_the_same_way():
    """같은 행을 읽으려면 같은 인자로 불러야 한다 — 띠 라우터를 실제로 불러 대조한다."""
    from backend.routers import market as market_router
    calls: list = []
    gq = _fake_get_quotes(_LIVE, calls)
    with mock.patch("backend.services.live_quotes.get_quotes", side_effect=gq):
        snap = market_router.market_snapshot()
    assert len(calls) == 1
    marquee_call = calls[0]
    for market in ("US", "KR"):
        del calls[1:]
        _block(market, _LIVE, calls=calls)
        scenario_calls = calls[1:]
        for c in scenario_calls:
            for k in ("max_age", "backfill", "interval"):
                assert c[k] == marquee_call[k], (k, c, marquee_call)
        # 띠에 있는 티커는 띠와 **같은 묶음**으로 묻는다 — yfinance 는 묶음의 시간대로
        # 전일 경계를 정해서, 다른 묶음이면 같은 CL=F 의 등락 기준이 달라진다.
        same = [c for c in scenario_calls if sorted(c["tickers"]) == sorted(marquee_call["tickers"])]
        assert same, (market, scenario_calls)
        others = [c for c in scenario_calls if c is not same[0]]
        for c in others:
            assert not set(c["tickers"]) & set(marquee_call["tickers"]), (market, c)

    text = _block("US", _LIVE)
    btc = snap["prices"]["BTC-USD"]
    assert f"{btc['price']:,.0f}$ ({btc['change_1d_pct']:+.2f}% d/d)" in _row(text, "Bitcoin")


def test_missing_live_quote_falls_back_to_daily_and_says_so():
    live = {k: v for k, v in _LIVE.items() if k != "^IXIC"}
    text = _block("US", live)
    assert _row(text, "Nasdaq") == "Nasdaq: 20,100 (+0.50% d/d) [일봉 종가 2026-11-20 — 실시간 없음]"
    # 실시간 줄에는 표시가 없다
    assert "[일봉 종가" not in _row(text, "Bitcoin")
    src = next(ln for ln in text.splitlines() if "(source:" in ln)
    assert "일봉 종가" in src and "실시간 시세" in src, src


def test_stale_live_quote_is_not_presented_as_live(caplog):
    """출처 재조회가 실패하면 get_quotes 는 묵은 캐시를 준다. 24시간 자산의 1시간 묵은 값은
    '지금 값' 이 아니다 — 일봉 종가로 내려가고 그렇게 적는다."""
    live = dict(_LIVE)
    live["BTC-USD"] = _q(60700.0, 1.1, 60039.56, age=3600.0)
    with caplog.at_level(logging.WARNING):
        text = _block("US", live)
    assert _row(text, "Bitcoin") == "Bitcoin: 58,883$ (-4.89% d/d) [일봉 종가 2026-11-20 — 실시간 없음]"
    assert any("묵어" in r.getMessage() for r in caplog.records)


def test_live_failure_labels_whole_block_as_daily_closes(caplog):
    def boom(*a, **kw):
        raise RuntimeError("quote source down")
    with caplog.at_level(logging.WARNING):
        text = _block("US", {}, get_quotes=boom)
    src = next(ln for ln in text.splitlines() if "(source:" in ln)
    assert "일봉 종가" in src and "실시간 시세를 받지 못해" in src and "2026-11-20" in src, src
    assert _row(text, "Bitcoin") == "Bitcoin: 58,883$ (-4.89% d/d)"
    assert any("실시간 시세 조회 실패" in r.getMessage() for r in caplog.records)


def test_kr_block_uses_live_quotes_with_kst_as_of():
    text = _block("KR", _LIVE)
    assert _row(text, "KOSPI") == "KOSPI: 4,950 (+1.02% d/d)", text
    assert _row(text, "원/달러 환율") == "원/달러 환율: 1,352원 (+0.15% d/d)"
    assert _row(text, "WTI Crude") == "WTI Crude: 71.66$/bbl (+2.13% d/d)"
    # 실시간이 없는 KOSDAQ 은 일봉이고 그렇게 적힌다
    assert _row(text, "KOSDAQ").endswith("[일봉 종가 2026-11-20 — 실시간 없음]")
    src = next(ln for ln in text.splitlines() if "(source:" in ln)
    assert " KST 기준" in src, src


def test_missing_change_is_unknown_not_flat():
    live = dict(_LIVE)
    live["BTC-USD"] = _q(60700.0, None, None)
    text = _block("US", live)
    assert _row(text, "Bitcoin") == "Bitcoin: 60,700$ (d/d 불명 — 전일 종가 없음)"
