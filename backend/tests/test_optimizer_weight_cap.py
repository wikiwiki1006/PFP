"""
종목당 비중 상한 70% (운영자 결정 2026-11-23).

'AI 뷰 반영' 결과가 상관 높은 두 종목에서 한 종목 100% 로 쏠렸다 (삼성전자 100%).
모든 카드(BL·과거 샤프·목표수익·HRP)가 같은 상한을 지킨다.
"""
import numpy as np
import pandas as pd
import pytest

from backend.services import portfolio_optimizer as po


def test_cap_redistributes_in_proportion_and_keeps_the_sum():
    w = po.cap_weights({"A": 0.9, "B": 0.06, "C": 0.04}, 0.7)
    assert w["A"] == pytest.approx(0.7)
    assert w["B"] == pytest.approx(0.06 + 0.2 * 0.6)
    assert w["C"] == pytest.approx(0.04 + 0.2 * 0.4)
    assert sum(w.values()) == pytest.approx(1.0)


def test_cap_repeats_when_a_receiver_goes_over():
    w = po.cap_weights({"A": 0.95, "B": 0.05}, 0.7)
    assert w == pytest.approx({"A": 0.7, "B": 0.3})


def _prices(seed=3, n=300):
    rng = np.random.default_rng(seed)
    base = rng.normal(0.001, 0.02, n)
    a = 100 * np.cumprod(1 + base + rng.normal(0.004, 0.003, n))   # 강하게 오른 종목
    b = 100 * np.cumprod(1 + base + rng.normal(0.0, 0.003, n))     # 상관 매우 높음
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"AAA": a, "BBB": b}, index=idx)


def test_every_card_respects_the_cap_on_two_correlated_stocks():
    views = {"AAA": {"expected_return": 0.40, "confidence": 0.9},
             "BBB": {"expected_return": 0.00, "confidence": 0.9}}
    out = po._run_pypfopt(_prices(), views, market_caps={"AAA": 1e9, "BBB": 1e9})
    assert out["weight_bounds"][1] == pytest.approx(0.7)
    for name, card in out["optimizations"].items():
        if not card:
            continue
        ws = card.get("weights") or {}
        assert max(ws.values()) <= 0.7 + 1e-3, f"{name} exceeded the 70% cap: {ws}"
