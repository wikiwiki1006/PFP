"""
최적화 카드의 CVaR 95% 는 **1일** 기준이다 — `portfolio_optimizer._compute_extended_metrics`
(QA 2026-11-25).

예전에는 일 수익률 하위 5% 의 평균에 √252 를 곱했다. √T 는 독립 수익의 표준편차가
기간에 따라 늘어나는 규칙이지 꼬리 평균의 규칙이 아니라서, 롱 온리 포트폴리오에
−141.9% · −150.0% 같은 **불가능한** 값이 나왔다 (롱 온리는 원금 이상을 잃을 수 없다).

여기서는 정의를 직접 계산해 대조하고(하위 5% 날들의 평균), 롱 온리 값이 −100% 아래로
내려가지 않는다는 성질을 확인한다. 화면 라벨은 '일간 CVaR 95%' (Optimizer.tsx).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backend.services.portfolio_optimizer import _compute_extended_metrics


def _returns(seed: int, n: int = 500, vol: float = 0.03) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-01-01", periods=n)
    return pd.DataFrame({
        "AAA": rng.normal(0.0005, vol, n),
        "BBB": rng.normal(0.0003, vol * 1.5, n),
    }, index=idx)


def test_cvar_is_the_mean_of_the_worst_5pct_days_not_annualised():
    rets = _returns(7)
    w = {"AAA": 0.6, "BBB": 0.4}

    out = _compute_extended_metrics(w, rets, rf_rate=0.04)

    port = rets["AAA"] * 0.6 + rets["BBB"] * 0.4
    q5 = port.quantile(0.05)
    expected = float(port[port <= q5].mean())
    assert out["cvar_95"] == round(expected, 4)
    # 예전 값(× √252)과 다르다 — 그 값이 회귀하면 여기서 걸린다
    assert out["cvar_95"] != round(expected * np.sqrt(252), 4)


def test_a_long_only_daily_cvar_cannot_be_below_minus_100pct():
    """변동성이 큰 롱 온리 — 예전 정의로는 −100% 를 한참 넘었다 (일간 꼬리 ≈ −9%·√252 ≈ −150%)."""
    rng = np.random.default_rng(3)
    n = 400
    idx = pd.bdate_range("2024-01-01", periods=n)
    # 일 수익률은 −100% 아래가 없다 (가격 ≥ 0)
    rets = pd.DataFrame({
        "HOT": np.clip(rng.normal(0.001, 0.06, n), -0.99, None),
        "WILD": np.clip(rng.normal(0.0, 0.08, n), -0.99, None),
    }, index=idx)

    out = _compute_extended_metrics({"HOT": 0.5, "WILD": 0.5}, rets, rf_rate=0.04)

    assert -1.0 <= out["cvar_95"] < 0, out["cvar_95"]
    port = rets.mean(axis=1)
    assert port.quantile(0.05) * np.sqrt(252) < -1.0, \
        "fixture no longer reproduces the impossible annualised value"
