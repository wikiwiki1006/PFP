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
    out = po._run_pypfopt(_prices(), views)
    assert out["weight_bounds"][1] == pytest.approx(0.7)
    for name, card in out["optimizations"].items():
        if not card:
            continue
        ws = card.get("weights") or {}
        assert max(ws.values()) <= 0.7 + 1e-3, f"{name} exceeded the 70% cap: {ws}"



# ── 네 방식이 모두 상한에 걸렸을 때의 안내 (운영자 요청 2026-12-02) ─────────────

def test_cap_check_reports_when_every_card_is_the_same_capped_mix():
    same = {"weights": {"A": 0.7, "B": 0.3}}
    check = po._cap_check({"bl": same, "hist": dict(same), "hrp": {"weights": {"A": 0.701, "B": 0.299}},
                           "tgt": None}, 0.7)
    assert check == {"dominant": "A", "cap": 0.7, "cards": 3}


def test_cap_check_is_silent_when_cards_differ_or_nothing_hits_the_cap():
    assert po._cap_check({"a": {"weights": {"A": 0.7, "B": 0.3}},
                          "b": {"weights": {"A": 0.6, "B": 0.4}}}, 0.7) is None
    assert po._cap_check({"a": {"weights": {"A": 0.5, "B": 0.5}},
                          "b": {"weights": {"A": 0.5, "B": 0.5}}}, 0.7) is None
    assert po._cap_check({"a": {"weights": {"A": 0.7, "B": 0.3}}}, 0.7) is None


def test_cap_notice_names_the_stock_with_the_right_particle(monkeypatch):
    monkeypatch.setattr(po, "_display_names", lambda ts, m: ["삼성전자" if t == "005930.KS" else t for t in ts])
    msg = po._cap_notice({"dominant": "005930.KS", "cap": 0.7, "cards": 4}, 2, "KR")
    assert msg == ("두 종목 중 삼성전자가 모든 기준에서 우세해 네 방식이 모두 종목당 상한(70%)에 걸렸습니다 — "
                   "종목을 3개 이상 넣으면 방식별 차이를 볼 수 있어요.")
    msg3 = po._cap_notice({"dominant": "AAPL", "cap": 0.7, "cards": 4}, 3, "US")
    assert msg3.startswith("AAPL이(가) 모든 기준에서 우세해") and "성격이 다른 종목" in msg3
    assert po._cap_notice(None, 2, "KR") is None


def test_two_correlated_stocks_end_up_with_a_cap_notice_in_the_run():
    views = {"AAA": {"expected_return": 0.40, "confidence": 0.9},
             "BBB": {"expected_return": 0.00, "confidence": 0.9}}
    out = po._run_pypfopt(_prices(), views)
    cards = [c for c in out["optimizations"].values() if c]
    if all(po._same_weights(cards[0]["weights"], c["weights"]) for c in cards[1:]):
        assert out["cap_check"] and out["cap_check"]["dominant"] == "AAA"
    else:
        assert out["cap_check"] is None
