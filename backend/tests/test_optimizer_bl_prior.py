"""
Black-Litterman 사전분포는 **기준 지수 대비 CAPM 균형수익률**이다 (운영자 요청 2026-12-02).

    π_i = rf + (0.67·β_i + 0.33) × ERP(시장별 장기 위험프리미엄)

이력:
  · ~2026-11-23  사전분포 = 과거 기하평균. SK하이닉스 과거 연 145% 가 출발점이 되어
                 AI 뷰가 중립이어도 하이닉스 100%, 기대수익 75.7% (ISSUES Q-24).
  · ~2026-12-02  사용자가 넣은 2~4종목을 '시장' 으로 본 시총 가중 균형수익률. 바구니가
                 곧 시장이라 NVDA 출발점이 44~66%, 같은 종목도 함께 담은 종목에 따라 바뀌었다.

재는 것:
  · π 가 위 식 그대로다 — 베타는 윈저화한 일별 수익으로 지수 대비, ERP 는 시장별.
  · 출발점이 현실적인 범위다 (과거 수익이 압도적인 종목도 rf + 몇 % 안).
  · 같은 종목의 π 는 함께 담은 종목에 따라 바뀌지 않는다.
  · 뷰가 실제로 결과를 움직인다 (강한 양/음의 뷰).
  · 네 카드의 기대수익이 같은 잣대(BL 사후)다 — 비중이 같으면 숫자도 같다.
  · 최대수익은 비중 상한 아래에서 구한다 — 프론티어가 끊기지 않고 목표 카드가 실패하지 않는다.
  · 지수 대비로 못 재면 응답이 그렇다고 말한다 (§2.3).

전부 합성 데이터다 — 바깥(시세 DB·FMP·yfinance·Perplexity)을 부르지 않는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from pypfopt import EfficientFrontier, expected_returns
from pypfopt.risk_models import CovarianceShrinkage

from backend.services import portfolio_optimizer as po

_T = ["HOT", "BIG", "MID", "SML"]
_BETA = {"HOT": 1.6, "BIG": 1.0, "MID": 0.9, "SML": 1.1}

# 무위험이자율(미 국채 3년 · 국고채 3년)은 바깥 출처다 — 이 파일의 테스트에서는 닫는다
# (출처를 못 받으면 대체값 + `risk_free.source="fallback"`, portfolio_optimizer._risk_free_for).
_REAL_US_TREASURY_3Y = po._us_treasury_3y


@pytest.fixture(autouse=True)
def _offline_risk_free(monkeypatch):
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: None)
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", lambda *a, **kw: {})



def _frame(seed: int = 3, n: int = 500) -> tuple[pd.DataFrame, pd.Series]:
    """HOT 은 과거 수익이 압도적이다 (연 100% 를 훌쩍 넘는 드리프트). 나머지는 평범하다.
    네 종목 모두 공통 시장 요인을 탄다 — 그래야 공분산이 현실처럼 양의 상관을 갖는다."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-06-03", periods=n)
    mkt = rng.normal(0.0005, 0.011, n)
    drift = {"HOT": 0.0038, "BIG": 0.0004, "MID": 0.0002, "SML": -0.0001}
    idio = {"HOT": 0.022, "BIG": 0.010, "MID": 0.013, "SML": 0.016}
    prices = pd.DataFrame({
        t: 100 * np.exp(np.cumsum(drift[t] + _BETA[t] * (mkt - 0.0005) + rng.normal(0, idio[t], n)))
        for t in _T}, index=idx)
    bench = pd.Series(1000 * np.exp(np.cumsum(mkt)), index=idx, name="BENCH")
    return prices, bench


def _views(er: dict, conf: float = 0.46) -> dict:
    return {t: {"expected_return": float(v), "confidence": conf, "sentiment": "Neutral",
                "key_driver": "합성"} for t, v in er.items()}


def _run(prices, bench, views, rf=0.04, market="US", target=0.10):
    return po._run_pypfopt(prices, views, target, rf, (0.0, 1.0), benchmark=bench, market=market)


def _clean(rets: pd.DataFrame | pd.Series):
    return rets.clip(lower=rets.quantile(0.01), upper=rets.quantile(0.99), axis=(1 if isinstance(rets, pd.DataFrame) else None))


# ── 사전분포가 무엇인가 ───────────────────────────────────────────────────────

def test_prior_is_rf_plus_blume_beta_times_the_market_premium():
    prices, bench = _frame()
    out = _run(prices, bench, {})
    prior = out["prior"]

    assert prior["method"] == "capm"
    assert prior["beta_source"] == "benchmark" and prior["beta_reason"] is None
    assert prior["equity_risk_premium"] == pytest.approx(po._EQUITY_RISK_PREMIUM["US"])

    # 같은 식을 직접 — 윈저화한 일별 수익, 지수와 겹치는 날, 표본 공분산 / 지수 분산.
    rets = _clean(prices.pct_change().dropna())
    m = _clean(bench.pct_change().dropna())
    j = rets.join(m.rename("m"), how="inner").dropna()
    for t in _T:
        beta = j[t].cov(j["m"]) / j["m"].var()
        assert prior["betas"][t] == pytest.approx(beta, abs=1e-3)
        pi = 0.04 + (0.67 * beta + 0.33) * po._EQUITY_RISK_PREMIUM["US"]
        assert prior["returns"][t] == pytest.approx(pi, abs=1e-4)
    # 합성 데이터의 진짜 베타를 대략 되찾는다.
    assert prior["betas"]["HOT"] > prior["betas"]["BIG"] > prior["betas"]["MID"] - 0.2


def test_the_starting_point_is_realistic_even_for_a_runaway_stock():
    """과거 연 100%+ 종목도 출발점은 rf + 베타×프리미엄 — 한 자릿수~10%대다."""
    prices, bench = _frame()
    out = _run(prices, bench, {})
    hist, pi = out["historical_returns"], out["prior"]["returns"]
    assert hist["HOT"] > 0.8, hist
    for t in _T:
        assert 0.04 < pi[t] < 0.04 + 2.5 * po._EQUITY_RISK_PREMIUM["US"], pi


def test_a_tickers_prior_does_not_depend_on_its_basket_mates():
    """예전(바구니 = 시장)에는 같은 종목의 π 가 함께 담은 종목에 따라 바뀌었다."""
    prices, bench = _frame()
    a = _run(prices[["HOT", "BIG"]], bench, {})["prior"]["returns"]
    b = _run(prices, bench, {})["prior"]["returns"]
    assert a["HOT"] == pytest.approx(b["HOT"], abs=1e-4)
    assert a["BIG"] == pytest.approx(b["BIG"], abs=1e-4)


def test_the_premium_is_per_market():
    prices, bench = _frame()
    us = _run(prices, bench, {}, market="US")["prior"]
    kr = _run(prices, bench, {}, market="KR")["prior"]
    assert kr["equity_risk_premium"] == pytest.approx(po._EQUITY_RISK_PREMIUM["KR"])
    assert kr["betas"] == us["betas"]
    for t in _T:
        assert kr["returns"][t] - 0.04 == pytest.approx(
            kr["adjusted_betas"][t] * po._EQUITY_RISK_PREMIUM["KR"], abs=1e-4)


# ── 뷰가 결과를 움직인다 ──────────────────────────────────────────────────────

def test_neutral_view_keeps_the_posterior_near_equilibrium_not_history():
    """Q-24 의 재현 모양 — 과거 수익이 압도적인 종목에 '중립 +3%, 신뢰도 0.46' 뷰."""
    prices, bench = _frame()
    base = _run(prices, bench, {})
    eq, hist = base["prior"]["returns"], base["historical_returns"]

    views = _views({**{t: eq[t] for t in _T}, "HOT": 0.03}, conf=0.46)
    out = _run(prices, bench, views)
    post = out["posterior_returns"]
    assert out["posterior_source"] == "black_litterman"

    lo, hi = sorted((0.03, eq["HOT"]))
    assert lo - 1e-3 <= post["HOT"] <= hi + 1e-3, (post["HOT"], eq["HOT"])
    assert abs(post["HOT"] - eq["HOT"]) < abs(post["HOT"] - hist["HOT"]) / 3, (post, eq, hist)
    for t in ("BIG", "MID", "SML"):
        assert abs(post[t] - eq[t]) < 0.05, (t, post[t], eq[t])
    w = out["optimizations"]["black_litterman"]["weights"]
    assert w.get("HOT", 0.0) < 0.5, w


def test_views_equal_to_the_prior_leave_the_weights_where_the_prior_puts_them():
    """뷰가 사전분포와 같으면 BL 은 아무것도 움직이지 않는다 — 비중은 π 의 최대 샤프다."""
    prices, bench = _frame()
    eq = _run(prices, bench, {})["prior"]["returns"]
    out = _run(prices, bench, _views(eq, conf=0.6))
    w = out["optimizations"]["black_litterman"]["weights"]

    rets = prices.pct_change().dropna()
    S = CovarianceShrinkage(_clean(rets), returns_data=True, frequency=252).ledoit_wolf()
    ef = EfficientFrontier(pd.Series(eq), S, weight_bounds=(0.0, po.MAX_SINGLE_WEIGHT))
    ef.max_sharpe(risk_free_rate=0.04)
    ref = ef.clean_weights()
    for t in _T:
        assert w.get(t, 0.0) == pytest.approx(ref[t], abs=0.02), (w, ref)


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


# ── 카드는 같은 잣대로 잰다 ───────────────────────────────────────────────────

def test_every_card_is_measured_on_the_posterior_with_the_shown_weights():
    """네 카드 모두 기대수익 = Σ 표시 비중 × BL 사후, 변동성 = √(wᵀΣw). 같은 비중이면 같은 숫자."""
    prices, bench = _frame()
    out = _run(prices, bench, _views({t: 0.08 for t in _T}))
    post = out["posterior_returns"]
    rets = prices.pct_change().dropna()
    S = CovarianceShrinkage(_clean(rets), returns_data=True, frequency=252).ledoit_wolf()
    for name, card in out["optimizations"].items():
        assert card is not None, name
        w = card["weights"]
        er = sum(w.get(t, 0.0) * post[t] for t in _T)
        wv = np.array([w.get(t, 0.0) for t in _T])
        vol = float(np.sqrt(wv @ S.loc[_T, _T].values @ wv))
        assert card["expected_return"] == pytest.approx(er, abs=2e-4), name
        assert card["volatility"] == pytest.approx(vol, abs=2e-4), name
        assert card["sharpe_ratio"] == pytest.approx((er - 0.04) / vol, abs=2e-3), name


def test_the_historical_card_picks_weights_by_history_and_reports_both_yardsticks():
    prices, bench = _frame()
    views = _views({t: 0.05 for t in _T})
    a = _run(prices, bench, views)
    b = _run(prices, None, views)              # 사전분포가 달라도 이 카드의 비중은 같다
    assert a["optimizations"]["max_sharpe_hist"]["weights"] == b["optimizations"]["max_sharpe_hist"]["weights"]

    rets = prices.pct_change().dropna()
    S = CovarianceShrinkage(_clean(rets), returns_data=True, frequency=252).ledoit_wolf()
    mu = expected_returns.mean_historical_return(prices, frequency=252, compounding=True)
    ef = EfficientFrontier(mu, S, weight_bounds=(0.0, po.MAX_SINGLE_WEIGHT))
    ef.max_sharpe(risk_free_rate=0.04)
    r_hist, _, _ = ef.portfolio_performance(risk_free_rate=0.04)

    card = a["optimizations"]["max_sharpe_hist"]
    assert card["expected_return_hist"] == pytest.approx(r_hist, abs=5e-4)
    # 카드의 기대수익은 BL 사후 기준 — 과거 평균 기준보다 훨씬 낮다 (HOT 이 과거 연 100%+).
    assert card["expected_return"] < card["expected_return_hist"] - 0.1, card
    # 다른 카드에는 과거 기준 값이 없다.
    assert "expected_return_hist" not in a["optimizations"]["black_litterman"]


# ── 최대수익은 상한 아래에서 ─────────────────────────────────────────────────

def test_max_return_under_bounds_fills_the_best_assets_up_to_the_cap():
    mu = pd.Series({"A": 0.30, "B": 0.10, "C": 0.05})
    assert po._max_return_under_bounds(mu, 0.0, 0.7) == pytest.approx(0.7 * 0.30 + 0.3 * 0.10)
    assert po._max_return_under_bounds(mu, 0.0, 1.0) == pytest.approx(0.30)
    assert po._max_return_under_bounds(mu, 0.1, 0.7) == pytest.approx(0.7 * 0.30 + 0.2 * 0.10 + 0.1 * 0.05)
    assert po._max_return_under_bounds(mu, 0.0, 0.3) is None          # 0.3 × 3 < 1 — 불가능


def test_an_unreachable_target_is_clipped_to_what_the_cap_allows_and_the_frontier_is_whole():
    """두 종목·상한 70% — 예전에는 한 종목 100% 의 수익을 최대로 보고 그 위 목표를 요청해
    프론티어 점이 비고(solver_gaps) 목표 카드가 '실패' 했다."""
    prices, bench = _frame()
    pair = prices[["HOT", "MID"]]
    out = _run(pair, bench, _views({"HOT": 0.40, "MID": 0.02}, conf=0.9), target=0.60)
    post = out["posterior_returns"]
    cap_max = 0.7 * max(post.values()) + 0.3 * min(post.values())

    assert out["frontier_complete"] is True, out["frontier_reason"]
    assert out["optimizations"]["target_return"] is not None
    assert out["effective_target_return"] <= cap_max + 1e-6
    assert out["effective_target_return"] > cap_max - 0.01
    for p in out["frontier"]:
        assert p["return"] <= cap_max + 1e-4


# ── 지수 대비로 못 재면 응답이 말한다 ─────────────────────────────────────────

def test_no_benchmark_measures_beta_against_the_basket_and_says_so():
    prices, _ = _frame()
    prior = _run(prices, None, {})["prior"]
    assert prior["method"] == "capm"
    assert prior["beta_source"] == "basket" and prior["beta_reason"] == "no_benchmark"
    notes = po._prior_notes(prior, "코스피", "KR")
    assert len(notes) == 1 and "코스피" in notes[0] and "묶음" in notes[0], notes


def test_too_little_overlap_with_the_benchmark_measures_against_the_basket():
    prices, bench = _frame()
    prior = _run(prices, bench.iloc[:40], {})["prior"]
    assert prior["beta_source"] == "basket" and prior["beta_reason"] == "short_overlap"
    assert "겹치는 거래일" in po._prior_notes(prior, "S&P 500", "US")[0]


def test_a_broken_beta_falls_back_to_one_premium_for_all_and_says_so(monkeypatch):
    prices, bench = _frame()

    def boom(*a, **kw):
        raise ValueError("synthetic")
    monkeypatch.setattr(po, "_equilibrium_prior", boom)
    out = _run(prices, bench, {})
    prior = out["prior"]
    assert prior["method"] == "flat_premium"
    for v in prior["returns"].values():
        assert v == pytest.approx(0.04 + po._EQUITY_RISK_PREMIUM["US"])
    assert "베타를 계산하지 못해" in po._prior_notes(prior, "S&P 500", "US")[0]
    assert out["optimizations"]["hrp"] is not None


def test_standard_prior_has_no_notes():
    prices, bench = _frame()
    assert po._prior_notes(_run(prices, bench, {})["prior"], "S&P 500", "US") == []


# ── 파이프라인 ────────────────────────────────────────────────────────────────

def _pipeline(monkeypatch, stored: dict, frame: pd.DataFrame, bench: pd.Series):
    seen: dict = {"market": None}
    monkeypatch.setattr("backend.db.ai_view_cache.get_ai_views", lambda m, h, t: dict(stored))
    monkeypatch.setattr("backend.db.ai_view_cache.save_ai_views", lambda m, h, v: None)
    monkeypatch.setattr(po, "_fetch_prices", lambda t, period="1y": frame[[x for x in t if x in frame]])
    monkeypatch.setattr(po, "_fetch_benchmark", lambda t, p: bench)
    monkeypatch.setattr(po, "_gather_fundamentals", lambda t: {x: {} for x in t})
    monkeypatch.setattr("backend.services.perplexity.search", lambda prompt, **kw: "{}")

    real = po._run_pypfopt

    def watched(prices, ai_views, *a, **kw):
        seen["market"] = kw.get("market")
        return real(prices, ai_views, *a, **kw)
    monkeypatch.setattr(po, "_run_pypfopt", watched)
    return seen


def test_pipeline_passes_the_market_and_names_the_benchmark(monkeypatch):
    frame, bench = _frame()
    stored = {"HOT": {"expected_return": 0.03, "confidence": 0.46, "sentiment": "Neutral",
                      "key_driver": "저장된 뷰"}}
    seen = _pipeline(monkeypatch, stored, frame, bench)

    result = po.run_ai_optimization(list(_T), holding_period_years=0.5, market="US")
    assert seen["market"] == "US"
    assert result["prior"]["method"] == "capm"
    assert result["prior"]["benchmark"] == "^GSPC"
    assert result["prior"]["notes"] == []
    assert result["posterior_source"] == "black_litterman"


def test_duplicate_tickers_are_one_ticker(monkeypatch):
    frame, bench = _frame()
    _pipeline(monkeypatch, {}, frame, bench)
    result = po.run_ai_optimization(["HOT", "hot", "BIG", "MID"], holding_period_years=0.5)
    assert result["tickers"] == ["HOT", "BIG", "MID"]


# ── 최대 샤프 솔버가 실패해도 카드는 남는다 ───────────────────────────────────

def test_a_failing_max_sharpe_solver_is_replaced_by_a_frontier_scan(monkeypatch):
    """실측(2026-12-02): rf 를 겨우 넘는 종목이 하나뿐이면 솔버가 `user_limit` 으로 멈춰
    'AI 뷰 반영' 카드가 통째로 실패했다. 효율적 투자선을 훑은 답은 진짜 최대 샤프에 가깝다."""
    prices, bench = _frame()
    views = _views({"HOT": 0.12, "BIG": 0.09, "MID": 0.07, "SML": 0.05}, conf=0.6)
    ref = _run(prices, bench, views)["optimizations"]["black_litterman"]

    def boom(self, *a, **kw):
        raise RuntimeError("synthetic user_limit")
    monkeypatch.setattr(EfficientFrontier, "max_sharpe", boom)
    out = _run(prices, bench, views)
    card = out["optimizations"]["black_litterman"]
    assert card is not None
    assert card["solver_note"] == "frontier_scan"
    assert card["sharpe_ratio"] == pytest.approx(ref["sharpe_ratio"], abs=0.01)
    assert out["optimizations"]["max_sharpe_hist"] is not None


def test_no_portfolio_beats_the_risk_free_rate_falls_back_to_min_risk_and_says_so():
    """모든 종목의 기대수익이 rf 아래면 샤프 최대화는 정의되지 않는다 — 최소 위험 비중."""
    prices, bench = _frame()
    out = _run(prices, bench, _views({t: -0.10 for t in _T}, conf=0.9), rf=0.04)
    card = out["optimizations"]["black_litterman"]
    assert card is not None and card["solver_note"] == "no_excess_return"
    assert card["expected_return"] < 0.04
    rets = prices.pct_change().dropna()
    S = CovarianceShrinkage(_clean(rets), returns_data=True, frequency=252).ledoit_wolf()
    ef = EfficientFrontier(pd.Series(out["posterior_returns"]), S, weight_bounds=(0.0, po.MAX_SINGLE_WEIGHT))
    ef.min_volatility()
    for t, w in ef.clean_weights().items():
        assert card["weights"].get(t, 0.0) == pytest.approx(w, abs=0.01)


# ── 무위험이자율은 시장 금리 (운영자 요청 2026-12-02) ─────────────────────────

def _macro(monkeypatch, **vals):
    out = {"base_rate": None, "y3": None, "as_of": {"y3": "2026-12-01", "base_rate": "2026-10"}}
    out.update(vals)
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", lambda *a, **kw: out)


def test_korea_uses_the_3y_treasury_yield(monkeypatch):
    _macro(monkeypatch, y3=3.693, base_rate=3.0)
    rf, info = po._risk_free_for("KR", 0.04)
    assert rf == pytest.approx(0.03693)
    assert info == {"rate": 0.0369, "source": "y3", "label": "국고채 3년", "as_of": "2026-12-01"}


def test_korea_falls_back_to_the_base_rate_then_a_flagged_constant(monkeypatch):
    _macro(monkeypatch, base_rate=3.0)
    rf, info = po._risk_free_for("KR", 0.04)
    assert rf == pytest.approx(0.03) and info["source"] == "base_rate"

    _macro(monkeypatch)
    rf, info = po._risk_free_for("KR", 0.04)
    assert rf == po._KR_RF_FALLBACK and info["source"] == "fallback"

    def boom(*a, **kw):
        raise RuntimeError("ecos down")
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", boom)
    rf, info = po._risk_free_for("KR", 0.04)
    assert info["source"] == "fallback"


def test_us_uses_the_3y_treasury_and_never_asks_ecos(monkeypatch):
    def never(*a, **kw):
        raise AssertionError("US must not ask ECOS")
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", never)
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: {"y3": 3.52, "as_of": "2026-12-01", "src": "FMP"})
    rf, info = po._risk_free_for("US", 0.04)
    assert rf == pytest.approx(0.0352)
    assert info == {"rate": 0.0352, "source": "y3", "label": "미 국채 3년", "as_of": "2026-12-01"}


def test_us_falls_back_to_a_flagged_constant(monkeypatch):
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: None)
    rf, info = po._risk_free_for("US", 0.04)
    assert rf == po._US_RF_FALLBACK and info["source"] == "fallback"

    def boom():
        raise RuntimeError("fmp down")
    monkeypatch.setattr(po, "_us_treasury_3y", boom)
    assert po._risk_free_for("US", 0.04)[1]["source"] == "fallback"


def test_us_treasury_prefers_fmp_year3(monkeypatch):
    import pandas as pd
    from backend.services import fmp, shared_cache
    monkeypatch.setattr(shared_cache, "get_or_fetch", lambda key, fetch, **kw: fetch())
    monkeypatch.setattr(fmp, "enabled", lambda: True)
    df = pd.DataFrame({"year3": [3.6, 3.55, None], "year10": [4.1, 4.0, 4.0]},
                      index=pd.to_datetime(["2026-11-27", "2026-11-28", "2026-12-01"]))
    monkeypatch.setattr(fmp, "treasury_rates", lambda start, end=None: df)
    assert _REAL_US_TREASURY_3Y() == {"y3": 3.55, "as_of": "2026-11-28", "src": "FMP"}


def test_korean_pipeline_runs_on_the_korean_rate(monkeypatch):
    frame, bench = _frame()
    _pipeline(monkeypatch, {}, frame, bench)
    _macro(monkeypatch, y3=3.0)
    result = po.run_ai_optimization(list(_T), holding_period_years=0.5, market="KR")
    assert result["risk_free"]["source"] == "y3"
    assert result["prior"]["risk_free_rate"] == pytest.approx(0.03)
    for t, pi in result["prior"]["returns"].items():
        assert pi == pytest.approx(0.03 + result["prior"]["adjusted_betas"][t] * po._EQUITY_RISK_PREMIUM["KR"], abs=2e-4)
    card = result["optimizations"]["black_litterman"]
    assert card["sharpe_ratio"] == pytest.approx((card["expected_return"] - 0.03) / card["volatility"], abs=2e-3)


def test_a_silent_sub_risk_free_answer_is_not_called_max_sharpe():
    """한 종목만 rf 를 넘고 상한 70% 때문에 어떤 조합도 rf 를 못 넘으면, 솔버가 오류 없이
    최소분산 근처 비중을 돌려줬다 (실측 2026-12-02, 삼성전자·현대차 · 국고채 3년). 그 답은
    최대 샤프가 아니다 — 최소 위험 비중 + 'no_excess_return' 으로 말한다."""
    prices, bench = _frame()
    pair = prices[["HOT", "MID"]]
    out = _run(pair, bench, _views({"HOT": 0.08, "MID": -0.15}, conf=0.9))
    post = out["posterior_returns"]
    assert post["HOT"] > 0.04, post                                   # 한 종목은 rf 위
    assert 0.7 * post["HOT"] + 0.3 * post["MID"] < 0.04, post         # 상한 아래 어떤 조합도 rf 아래
    card = out["optimizations"]["black_litterman"]
    assert card is not None and card["solver_note"] == "no_excess_return", card
