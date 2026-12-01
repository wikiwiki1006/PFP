"""
최적화 '리스크 지표 비교' 표의 잣대를 하나로 — `portfolio_optimizer._compute_extended_metrics`.

예전 표의 샤프 줄은 카드의 `sharpe_ratio`(BL 사후 또는 과거 평균 **기대수익** ÷ Ledoit-Wolf
변동성, 사전 추정)였고, 바로 아래 소르티노·칼마는 그 비중을 분석 기간 동안 들고 있었을 때의
**실현** 연환산 수익이었다. 한 표 안에서 분자가 서로 다른 수익률이었다.

이제 실현 샤프(`realized_sharpe_ratio`)가 소르티노·칼마와 같은 일별 수익·같은 연환산 수익
(`realized_return`)으로 계산되고, 기대 샤프는 카드의 `sharpe_ratio` 로 따로 남는다. 실현 지표의
구간은 응답 최상위 `realized_window` 가 말한다 (`data_period` 는 요청한 기간일 뿐이다).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.services import portfolio_optimizer as po


# 무위험이자율(미 국채 3년 · 국고채 3년)은 바깥 출처다 — 이 파일의 테스트에서는 닫는다
# (출처를 못 받으면 대체값 + `risk_free.source="fallback"`, portfolio_optimizer._risk_free_for).
_REAL_US_TREASURY_3Y = po._us_treasury_3y


@pytest.fixture(autouse=True)
def _offline_risk_free(monkeypatch):
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: None)
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", lambda *a, **kw: {})


def _returns(seed: int = 11, n: int = 400) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-01-01", periods=n)
    return pd.DataFrame({
        "AAA": rng.normal(0.0008, 0.018, n),
        "BBB": rng.normal(0.0002, 0.025, n),
    }, index=idx)


def test_realized_sharpe_uses_the_same_return_as_sortino_and_calmar():
    rets = _returns()
    w = {"AAA": 0.6, "BBB": 0.4}
    rf = 0.04
    out = po._compute_extended_metrics(w, rets, rf_rate=rf)

    port = rets["AAA"] * 0.6 + rets["BBB"] * 0.4
    n = len(port)
    ann_ret = float((1 + port).prod() ** (252 / n) - 1)
    vol = float(port.std(ddof=1) * np.sqrt(252))

    assert out["realized_return"] == round(ann_ret, 4)
    assert out["realized_volatility"] == round(vol, 4)
    assert out["realized_sharpe_ratio"] == round((ann_ret - rf) / vol, 3)
    assert out["realized_sharpe_reason"] is None

    # 소르티노·칼마와 같은 분자(실현 연환산 수익)인지 — 칼마는 ann_ret / |MDD| 다.
    cum = (1 + port).cumprod()
    mdd = float((cum / cum.cummax() - 1).min())
    assert out["calmar_ratio"] == round(ann_ret / abs(mdd), 3)
    daily_rf = (1 + rf) ** (1 / 252) - 1
    downside = float(np.sqrt(((port - daily_rf).clip(upper=0.0) ** 2).mean()) * np.sqrt(252))
    assert out["sortino_ratio"] == round((ann_ret - rf) / downside, 3)


def test_zero_volatility_realized_sharpe_is_undefined_not_zero():
    """매일 같은 수익 — 변동성 0. 비율은 정의되지 않는다. 0.0 은 '최악' 으로 읽힌다."""
    idx = pd.bdate_range("2024-01-01", periods=120)
    rets = pd.DataFrame({"AAA": [0.0005] * 120, "BBB": [0.0005] * 120}, index=idx)
    out = po._compute_extended_metrics({"AAA": 0.5, "BBB": 0.5}, rets, rf_rate=0.04)
    assert out["realized_sharpe_ratio"] is None
    assert out["realized_sharpe_reason"] == "no_volatility"
    assert out["realized_return"] > 0


def test_too_short_history_gives_no_realized_metrics_at_all():
    """30일 미만이면 확장 지표 전체가 없다 — 화면은 '—'. 0 으로 채우지 않는다."""
    rets = _returns(n=20)
    assert po._compute_extended_metrics({"AAA": 0.5, "BBB": 0.5}, rets, rf_rate=0.04) == {}


def _prices(seed: int = 5, n: int = 300) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-02", periods=n)
    return pd.DataFrame({
        t: 100 * np.exp(np.cumsum(rng.normal(mu, sd, n)))
        for t, mu, sd in (("AAA", 0.0007, 0.015), ("BBB", 0.0003, 0.02), ("CCC", 0.0005, 0.012))
    }, index=idx)


def test_every_card_carries_realized_metrics_on_one_window():
    prices = _prices()
    views = {t: {"expected_return": 0.10, "confidence": 0.5} for t in prices.columns}
    out = po._run_pypfopt(prices, views, risk_free_rate=0.04)

    win = out["realized_window"]
    assert win == {"start": "2025-01-03", "end": prices.index[-1].date().isoformat(),
                   "days": len(prices) - 1}

    cards = {k: v for k, v in out["optimizations"].items() if v}
    assert cards, "fixture produced no optimisation cards"
    for name, card in cards.items():
        for k in ("realized_return", "realized_volatility", "realized_sharpe_ratio",
                  "sortino_ratio", "calmar_ratio", "max_drawdown", "cvar_95"):
            assert k in card, f"{name} is missing {k}"
        # 실현 샤프는 그 카드의 실현 수익·실현 변동성으로 재현된다 (표시 반올림 범위 안에서).
        if card["realized_sharpe_ratio"] is not None:
            assert card["realized_sharpe_ratio"] == pytest.approx(
                (card["realized_return"] - 0.04) / card["realized_volatility"], abs=2e-3)
        # 기대 샤프(카드의 sharpe_ratio)는 그대로 — 사전 추정으로 따로 남는다.
        assert "sharpe_ratio" in card


def test_pipeline_response_carries_the_realized_window(monkeypatch):
    """라우터는 `run_ai_optimization` 만 부른다. 거기서 빠뜨리면 화면에 도달하지 않는다.
    저장된 뷰만 쓰도록 닫아 AI 호출은 없다."""
    prices = _prices(seed=9, n=260)
    tickers = list(prices.columns)
    stored = {t: {"expected_return": 0.08, "confidence": 0.5,
                  "sentiment": "Neutral", "key_driver": "저장된 뷰"} for t in tickers}

    monkeypatch.setattr("backend.db.ai_view_cache.get_ai_views", lambda m, h, t: dict(stored))
    monkeypatch.setattr("backend.db.ai_view_cache.save_ai_views", lambda m, h, v: None)
    monkeypatch.setattr(po, "_fetch_prices", lambda t, period="1y": prices[t])
    monkeypatch.setattr(po, "_fetch_benchmark", lambda t, p: prices["AAA"])
    monkeypatch.setattr(po, "_gather_fundamentals", lambda t: {x: {} for x in t})

    def no_ai(*a, **kw):
        raise AssertionError("this test must not reach a paid AI call")
    monkeypatch.setattr("backend.services.perplexity.search", no_ai)

    result = po.run_ai_optimization(tickers, holding_period_years=1.0)
    win = result["realized_window"]
    assert win["days"] == len(prices) - 1
    assert win["start"] and win["end"]
