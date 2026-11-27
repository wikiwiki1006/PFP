"""
Black-Litterman 사전분포는 **시총 가중 균형수익률**이다 — ISSUES Q-24 (운영자 결정 2026-11-23).

예전에는 사전분포 `pi` 가 과거 기하평균(`mu_hist`)이었다. 과거 수익이 압도적인 종목은
사전분포부터 앞서 있어 AI 뷰가 끌어내리지 못했다 — 한국 6M 에서 SK하이닉스 과거 연 145%
가 사전분포가 되어, AI 뷰가 '중립 +3% (신뢰도 0.46)' 인데도 결과가 SK하이닉스 100%,
기대수익 75.7% 였다.

재는 것:
  · 뷰가 중립이면 사후수익이 **균형수익률 근처**에 머문다 (과거 평균 근처가 아니다).
  · 강한 양의 뷰는 그 종목의 비중을 올린다 — 뷰가 실제로 결과를 움직인다.
  · 뷰가 사전분포와 같으면 BL 비중이 시총 비중으로 돌아온다 (표준 BL 의 정의).
  · 시총을 못 구하면 동일 비중으로 바꾸고 **응답이 그렇다고 말한다** (§2.3).
  · 과거 실적 카드(`max_sharpe_hist`)는 사전분포와 무관하게 그대로다.

전부 합성 데이터다 — 바깥(시세 DB·FMP·yfinance·Perplexity)을 부르지 않는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from pypfopt import EfficientFrontier, black_litterman as pbl, expected_returns
from pypfopt.risk_models import CovarianceShrinkage

from backend.services import portfolio_optimizer as po

_T = ["HOT", "BIG", "MID", "SML"]
# 원화 크기의 시가총액 — 단위는 상관없고 비율만 쓰인다.
_CAPS = {"HOT": 4.0e14, "BIG": 6.0e14, "MID": 1.5e14, "SML": 0.5e14}


def _frame(seed: int = 3, n: int = 500) -> tuple[pd.DataFrame, pd.Series]:
    """HOT 은 과거 수익이 압도적이다 (연 100% 를 훌쩍 넘는 드리프트). 나머지는 평범하다.
    네 종목 모두 공통 시장 요인을 탄다 — 그래야 공분산이 현실처럼 양의 상관을 갖는다."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-06-03", periods=n)
    mkt = rng.normal(0.0005, 0.011, n)
    drift = {"HOT": 0.0038, "BIG": 0.0004, "MID": 0.0002, "SML": -0.0001}
    beta = {"HOT": 1.6, "BIG": 1.0, "MID": 0.9, "SML": 1.1}
    idio = {"HOT": 0.022, "BIG": 0.010, "MID": 0.013, "SML": 0.016}
    prices = pd.DataFrame({
        t: 100 * np.exp(np.cumsum(drift[t] + beta[t] * (mkt - 0.0005) + rng.normal(0, idio[t], n)))
        for t in _T}, index=idx)
    bench = pd.Series(1000 * np.exp(np.cumsum(mkt)), index=idx, name="BENCH")
    return prices, bench


def _caps(**over) -> dict:
    caps = {t: {"cap": c, "currency": "KRW"} for t, c in _CAPS.items()}
    caps.update(over)
    return {t: v for t, v in caps.items() if v is not None}


def _views(er: dict, conf: float = 0.46) -> dict:
    return {t: {"expected_return": float(v), "confidence": conf, "sentiment": "Neutral",
                "key_driver": "합성"} for t, v in er.items()}


def _run(prices, bench, views, caps=None, rf=0.04):
    return po._run_pypfopt(prices, views, 0.10, rf, (0.0, 1.0), benchmark=bench,
                           market_caps=_caps() if caps is None else caps)


# ── 사전분포가 무엇인가 ───────────────────────────────────────────────────────

def test_prior_is_the_market_implied_equilibrium_not_the_trailing_mean():
    prices, bench = _frame()
    out = _run(prices, bench, {})
    prior = out["prior"]

    assert prior["method"] == "market_implied"
    assert prior["weights_source"] == "market_cap" and prior["missing_market_cap"] == []
    assert prior["risk_aversion_source"] == "benchmark"
    expected_delta = float(pbl.market_implied_risk_aversion(bench, frequency=252, risk_free_rate=0.04))
    assert prior["risk_aversion"] == pytest.approx(expected_delta, abs=1e-4)
    total = sum(_CAPS.values())
    for t in _T:
        assert prior["market_weights"][t] == pytest.approx(_CAPS[t] / total, abs=1e-4)

    # 같은 식을 pypfopt 로 직접 — π = rf + δ Σ w
    rets = prices.pct_change().dropna()
    S = CovarianceShrinkage(rets.clip(lower=rets.quantile(0.01), upper=rets.quantile(0.99), axis=1),
                            returns_data=True, frequency=252).ledoit_wolf()
    pi = pbl.market_implied_prior_returns(pd.Series(_CAPS), expected_delta, S, risk_free_rate=0.04)
    for t in _T:
        assert prior["returns"][t] == pytest.approx(float(pi[t]), abs=1e-4)

    # 그리고 과거 평균과는 다르다 — 이 데이터에서 HOT 의 과거 평균은 균형수익률의 몇 배다.
    hist = out["historical_returns"]
    assert hist["HOT"] > 2 * prior["returns"]["HOT"], (hist["HOT"], prior["returns"]["HOT"])


def test_neutral_view_keeps_the_posterior_near_equilibrium_not_history():
    """Q-24 의 재현 모양 — 과거 수익이 압도적인 종목에 '중립 +3%, 신뢰도 0.46' 뷰."""
    prices, bench = _frame()
    eq = _run(prices, bench, {})["prior"]["returns"]
    hist = _run(prices, bench, {})["historical_returns"]

    # 나머지 종목은 균형수익률 그대로를 뷰로 둔다 — 중립.
    views = _views({**{t: eq[t] for t in _T}, "HOT": 0.03}, conf=0.46)
    out = _run(prices, bench, views)
    post = out["posterior_returns"]
    assert out["posterior_source"] == "black_litterman"

    # HOT 의 사후수익은 균형수익률과 뷰(+3%) 사이 — 과거 평균 쪽으로 가지 않는다.
    lo, hi = sorted((0.03, eq["HOT"]))
    assert lo - 1e-3 <= post["HOT"] <= hi + 1e-3, (post["HOT"], eq["HOT"])
    assert abs(post["HOT"] - eq["HOT"]) < abs(post["HOT"] - hist["HOT"]) / 3, (post, eq, hist)
    # 중립 뷰 종목은 균형수익률 근처에 남는다 (HOT 의 뷰가 공분산을 타고 조금 끌어내린다).
    for t in ("BIG", "MID", "SML"):
        assert abs(post[t] - eq[t]) < 0.05, (t, post[t], eq[t])

    # 결과가 한 종목 100% 로 쏠리지 않는다 (예전: SK하이닉스 100%).
    w = out["optimizations"]["black_litterman"]["weights"]
    assert w.get("HOT", 0.0) < 0.5, w


def test_views_equal_to_the_prior_give_back_the_market_cap_weights():
    """표준 BL 의 정의 — 뷰가 사전분포와 같으면 최대 샤프 비중이 시장(시총) 비중이다."""
    prices, bench = _frame()
    eq = _run(prices, bench, {})["prior"]
    out = _run(prices, bench, _views(eq["returns"], conf=0.6))
    w = out["optimizations"]["black_litterman"]["weights"]
    for t in _T:
        assert w.get(t, 0.0) == pytest.approx(eq["market_weights"][t], abs=0.02), (w, eq["market_weights"])


def test_a_strong_positive_view_raises_that_assets_weight():
    prices, bench = _frame()
    eq = _run(prices, bench, {})["prior"]["returns"]
    base = _run(prices, bench, _views(eq, conf=0.6))["optimizations"]["black_litterman"]["weights"]

    bullish = _views({**eq, "MID": eq["MID"] + 0.30}, conf=0.6)
    bullish["MID"]["confidence"] = 0.9
    out = _run(prices, bench, bullish)
    w = out["optimizations"]["black_litterman"]["weights"]

    assert out["posterior_returns"]["MID"] > eq["MID"] + 0.15, (out["posterior_returns"]["MID"], eq["MID"])
    assert w.get("MID", 0.0) > base.get("MID", 0.0) + 0.10, (base, w)


def test_a_strong_negative_view_lowers_that_assets_weight():
    prices, bench = _frame()
    eq = _run(prices, bench, {})["prior"]["returns"]
    base = _run(prices, bench, _views(eq, conf=0.6))["optimizations"]["black_litterman"]["weights"]
    bearish = _views({**eq, "BIG": eq["BIG"] - 0.30}, conf=0.9)
    w = _run(prices, bench, bearish)["optimizations"]["black_litterman"]["weights"]
    assert w.get("BIG", 0.0) < base.get("BIG", 0.0) - 0.10, (base, w)


# ── 다른 카드는 그대로 ────────────────────────────────────────────────────────

def test_the_historical_card_does_not_depend_on_the_prior():
    """'위험대비 수익 최대(과거 실적)' 는 과거 평균으로만 최적화한다 — 사전분포를 바꿔도 같다."""
    prices, bench = _frame()
    views = _views({t: 0.05 for t in _T})
    a = _run(prices, bench, views)
    b = _run(prices, bench, views, caps=_caps(HOT=None))            # 동일 비중 사전분포
    assert a["prior"]["weights_source"] == "market_cap"
    assert b["prior"]["weights_source"] == "equal_weight"
    assert a["optimizations"]["max_sharpe_hist"] == b["optimizations"]["max_sharpe_hist"]
    assert a["historical_returns"] == b["historical_returns"]

    # 그리고 그 카드는 과거 평균 + 같은 공분산의 최대 샤프와 같다 (예전 계산 그대로).
    rets = prices.pct_change().dropna()
    S = CovarianceShrinkage(rets.clip(lower=rets.quantile(0.01), upper=rets.quantile(0.99), axis=1),
                            returns_data=True, frequency=252).ledoit_wolf()
    mu = expected_returns.mean_historical_return(prices, frequency=252, compounding=True)
    # 종목당 상한 70% 는 모든 카드에 적용된다 (운영자 결정 2026-11-23, test_optimizer_weight_cap).
    ef = EfficientFrontier(mu, S, weight_bounds=(0.0, po.MAX_SINGLE_WEIGHT))
    ef.max_sharpe(risk_free_rate=0.04)
    r, _, _ = ef.portfolio_performance(risk_free_rate=0.04)
    assert a["optimizations"]["max_sharpe_hist"]["expected_return"] == pytest.approx(r, abs=1e-4)


# ── 시총·δ 를 못 구하면 응답이 말한다 ─────────────────────────────────────────

def test_missing_market_cap_falls_back_to_equal_weight_and_says_so():
    prices, bench = _frame()
    out = _run(prices, bench, {}, caps=_caps(SML=None))
    prior = out["prior"]
    assert prior["weights_source"] == "equal_weight"
    assert prior["weights_reason"] == "missing_market_cap"
    assert prior["missing_market_cap"] == ["SML"]
    assert all(v == pytest.approx(0.25, abs=1e-4) for v in prior["market_weights"].values())

    notes = po._prior_notes(prior, "코스피", "US")
    assert len(notes) == 1 and "SML" in notes[0] and "동일 비중" in notes[0], notes


def test_mixed_currencies_are_not_weighed_on_one_scale():
    prices, bench = _frame()
    out = _run(prices, bench, {}, caps=_caps(BIG={"cap": 3.0e12, "currency": "USD"}))
    prior = out["prior"]
    assert prior["weights_source"] == "equal_weight" and prior["weights_reason"] == "mixed_currency"
    assert prior["missing_market_cap"] == []
    assert "통화" in po._prior_notes(prior, "코스피", "KR")[0]


def test_no_benchmark_uses_the_conventional_risk_aversion_and_says_so():
    prices, _ = _frame()
    out = _run(prices, None, {})
    prior = out["prior"]
    assert prior["risk_aversion"] == po._DEFAULT_RISK_AVERSION
    assert prior["risk_aversion_source"] == "default"
    assert prior["risk_aversion_reason"] == "no_benchmark"
    notes = po._prior_notes(prior, "코스피", "KR")
    assert any("코스피" in n and "관례값" in n for n in notes), notes


def test_a_falling_benchmark_does_not_flip_every_equilibrium_return():
    """하락장에서 δ 는 음수가 된다 — 그대로 쓰면 모든 균형수익률이 뒤집힌다."""
    prices, bench = _frame()
    falling = pd.Series(1000 * np.exp(np.cumsum(np.full(len(bench), -0.002)
                                                + np.random.default_rng(1).normal(0, 0.01, len(bench)))),
                        index=bench.index)
    assert pbl.market_implied_risk_aversion(falling, frequency=252, risk_free_rate=0.04) < 0
    prior = _run(prices, falling, {})["prior"]
    assert prior["risk_aversion_source"] == "default" and prior["risk_aversion_reason"] == "non_positive"
    assert all(r > 0.04 for r in prior["returns"].values()), prior["returns"]


def test_standard_prior_has_no_notes():
    prices, bench = _frame()
    assert po._prior_notes(_run(prices, bench, {})["prior"], "S&P 500", "US") == []


# ── 시총 수집 ─────────────────────────────────────────────────────────────────

@pytest.fixture
def common_store(monkeypatch):
    store: dict = {}
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: store.get(k))
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda k, v, ttl_seconds=3600: store.__setitem__(k, v))
    return store


def test_market_caps_come_from_fundamentals_first_and_are_cached_per_market(common_store, monkeypatch):
    def no_network(*a, **kw):
        raise AssertionError("fundamentals already had the market cap")
    monkeypatch.setattr("yfinance.Ticker", no_network)

    funds = {"005930.KS": {"market_cap": 6.1e14, "market_cap_currency": "KRW"},
             # 12시간 캐시에 남은 옛 모양 — 원값 없이 프롬프트용 10억 단위만 있다
             "000660.KS": {"market_cap_b": 410000.0}}
    got = po._fetch_market_caps(["005930.KS", "000660.KS"], funds, "KR")
    assert got == {"005930.KS": {"cap": 6.1e14, "currency": "KRW"},
                   "000660.KS": {"cap": pytest.approx(4.1e14), "currency": "KRW"}}
    assert set(common_store) == {"opt_market_cap:KR:005930.KS", "opt_market_cap:KR:000660.KS"}


def test_market_cap_zero_or_missing_is_not_a_weight(common_store, monkeypatch):
    class _T:
        def __init__(self, t):
            self.info = {"marketCap": 0, "currency": "KRW"} if t == "ZERO.KS" else {"currency": "KRW"}
    monkeypatch.setattr("yfinance.Ticker", _T)
    assert po._fetch_market_caps(["ZERO.KS", "NONE.KS"], {}, "KR") == {}
    assert common_store == {}, "a missing cap must not be cached as if it were a value"


def test_us_market_cap_uses_one_fmp_quote_and_the_cache_after(common_store, monkeypatch):
    from backend.services import fmp
    monkeypatch.setenv("FMP_API_KEY", "test-key")
    calls: list[str] = []
    monkeypatch.setattr(fmp, "quote", lambda sym: (calls.append(sym), {"marketCap": 3.4e12})[1])

    assert po._fetch_market_caps(["AAPL"], {}, "US") == {"AAPL": {"cap": 3.4e12, "currency": "USD"}}
    assert po._fetch_market_caps(["AAPL"], {}, "US") == {"AAPL": {"cap": 3.4e12, "currency": "USD"}}
    assert calls == ["AAPL"], calls
    assert list(common_store) == ["opt_market_cap:US:AAPL"]


# ── 파이프라인 — 시총이 BL 에 닿는다 ──────────────────────────────────────────

def _pipeline(monkeypatch, stored: dict, frame: pd.DataFrame, bench: pd.Series):
    seen: dict = {"cap_calls": [], "run_caps": None}
    monkeypatch.setattr("backend.db.ai_view_cache.get_ai_views", lambda m, h, t: dict(stored))
    monkeypatch.setattr("backend.db.ai_view_cache.save_ai_views", lambda m, h, v: None)
    monkeypatch.setattr(po, "_fetch_prices", lambda t, period="1y": frame[[x for x in t if x in frame]])
    monkeypatch.setattr(po, "_fetch_benchmark", lambda t, p: bench)
    monkeypatch.setattr(po, "_gather_fundamentals",
                        lambda t: {x: {"market_cap": _CAPS[x], "market_cap_currency": "KRW"}
                                   for x in t})
    monkeypatch.setattr("backend.services.perplexity.search", lambda prompt, **kw: "{}")

    def fake_caps(tickers, fundamentals, market):
        seen["cap_calls"].append((list(tickers), dict(fundamentals)))
        return {t: {"cap": _CAPS[t], "currency": "KRW"} for t in tickers}
    monkeypatch.setattr(po, "_fetch_market_caps", fake_caps)

    real = po._run_pypfopt

    def watched(prices, ai_views, *a, **kw):
        seen["run_caps"] = kw.get("market_caps")
        return real(prices, ai_views, *a, **kw)
    monkeypatch.setattr(po, "_run_pypfopt", watched)
    return seen


def test_pipeline_feeds_market_caps_into_the_prior(monkeypatch):
    frame, bench = _frame()
    stored = {"HOT": {"expected_return": 0.03, "confidence": 0.46, "sentiment": "Neutral",
                      "key_driver": "저장된 뷰"}}
    seen = _pipeline(monkeypatch, stored, frame, bench)

    result = po.run_ai_optimization(list(_T), holding_period_years=0.5, market="US")

    # 저장된 뷰 종목(HOT)만 미리 따로 구하고, 나머지는 펀더멘털에서 꺼낸다.
    assert seen["cap_calls"][0] == (["HOT"], {})
    assert set(seen["run_caps"]) == set(_T)
    assert result["prior"]["weights_source"] == "market_cap"
    assert result["prior"]["benchmark"] == "^GSPC"
    assert result["prior"]["notes"] == []
    assert result["posterior_source"] == "black_litterman"


def test_duplicate_tickers_are_one_ticker(monkeypatch):
    frame, bench = _frame()
    seen = _pipeline(monkeypatch, {}, frame, bench)
    result = po.run_ai_optimization(["HOT", "hot", "BIG", "MID"], holding_period_years=0.5)
    assert result["tickers"] == ["HOT", "BIG", "MID"]
    assert set(seen["run_caps"]) == {"HOT", "BIG", "MID"}


def test_market_cap_collection_blowing_up_degrades_the_prior_not_the_job(monkeypatch):
    """시총 수집이 통째로 터져도 최적화는 끝난다 — 사전분포가 동일 비중으로 바뀌고 응답이 말한다."""
    frame, bench = _frame()
    _pipeline(monkeypatch, {}, frame, bench)

    def boom(*a, **kw):
        raise RuntimeError("market cap source down")
    monkeypatch.setattr(po, "_fetch_market_caps", boom)

    result = po.run_ai_optimization(list(_T), holding_period_years=0.5, market="US")
    prior = result["prior"]
    assert prior["weights_source"] == "equal_weight"
    assert sorted(prior["missing_market_cap"]) == sorted(_T)
    assert prior["notes"] and "동일 비중" in prior["notes"][0], prior["notes"]
    assert result["optimizations"]["black_litterman"] is not None
