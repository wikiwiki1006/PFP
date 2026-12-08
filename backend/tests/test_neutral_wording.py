"""
투자자문으로 읽히는 문구를 지표·계산의 사실 서술로 바꿨다 (운영자 결정 2026-12-08).

재는 것:
  1. 종목 상세의 퀀트·공포 라벨에 매수·매도·주의·위험·BUY·SELL·STRONG 같은 판단 문구가 없다.
     경계(퀀트 75·60·45·30 · 공포 20·40·60·80)와 '부분 측정이면 극단 구간 없음' 규칙은 그대로다.
  2. 모멘텀 스캔(옛 매매신호) 목록은 조건을 충족한 종목만 싣는다 — 조건 밖 종목으로 채우지 않는다.
  3. 기술 차트 응답에 BUY/SELL · LONG/SHORT 판단 필드가 없다.
  4. 최적화의 AI 뷰에서 sentiment 를 뺐어도 Black-Litterman 입력·결과 비중은 그대로다
     (고정한 AI 응답 → 고정한 비중. 기준값은 바꾸기 전 코드로 잰 것이다).
  5. 가상 리서치 회사 이름('LENS CAPITAL')이 제품 코드에 남지 않았다.
  6. 화면 문자열에 옛 판단 문구가 남지 않았다.

전부 합성 데이터다 — 바깥(시세 DB·FMP·yfinance·Perplexity)을 부르지 않는다.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.services import portfolio_optimizer as po
from backend.services import trading_signals as ts
from backend.services.quant_metrics import compute_panic_score, panic_status, quant_label

ROOT = Path(__file__).resolve().parents[2]

# 판단·권유로 읽히는 낱말. 라벨은 구간 이름만 말해야 한다.
_JUDGEMENT = ("매수", "매도", "주의", "위험", "BUY", "SELL", "STRONG", "WEAK",
              "BULLISH", "BEARISH", "역발상", "조정")


def _scores():
    return [x / 4 for x in range(0, 401)]          # 0, 0.25, … 100


# ── 1. 퀀트·공포 라벨 ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("full", [True, False], ids=["4팩터", "부분측정"])
def test_quant_labels_name_a_band_not_a_trade(full):
    for sc in _scores():
        label = quant_label(sc, full)
        assert label.startswith("팩터 점수 "), (sc, label)
        for w in _JUDGEMENT:
            assert w not in label.upper(), f"{sc}: {label!r} 에 {w!r}"


def test_quant_band_edges_are_unchanged():
    assert quant_label(75, True).startswith("팩터 점수 상위 /")
    assert quant_label(74.99, True).startswith("팩터 점수 중상위 /")
    assert quant_label(60, True).startswith("팩터 점수 중상위 /")
    assert quant_label(59.99, True).startswith("팩터 점수 중간 /")
    assert quant_label(45, True).startswith("팩터 점수 중간 /")
    assert quant_label(44.99, True).startswith("팩터 점수 중하위 /")
    assert quant_label(30, True).startswith("팩터 점수 중하위 /")
    assert quant_label(29.99, True).startswith("팩터 점수 하위 /")
    # 부분 측정은 극단 구간도 이유 문구(' / ' 뒤)도 없다 — 예전 규칙 그대로.
    assert quant_label(99, False) == "팩터 점수 중상위"
    assert quant_label(1, False) == "팩터 점수 중하위"
    assert all(" / " not in quant_label(sc, False) for sc in _scores())


def test_panic_status_is_only_the_sentiment_band():
    names = {panic_status(sc) for sc in _scores()}
    assert names == {"극단적 공포 (Extreme Fear)", "공포 (Fear)", "중립 (Neutral)",
                     "탐욕 (Greed)", "극단적 탐욕 (Extreme Greed)"}
    for n in names:
        for w in _JUDGEMENT + ("과매도", "구간", "—"):
            assert w not in n.upper(), f"{n!r} 에 {w!r}"
    # 경계 그대로 (≤20 · ≤40 · ≤60 · ≤80)
    assert panic_status(20) == "극단적 공포 (Extreme Fear)" and panic_status(20.01) == "공포 (Fear)"
    assert panic_status(40) == "공포 (Fear)" and panic_status(40.01) == "중립 (Neutral)"
    assert panic_status(60) == "중립 (Neutral)" and panic_status(60.01) == "탐욕 (Greed)"
    assert panic_status(80) == "탐욕 (Greed)" and panic_status(80.01) == "극단적 탐욕 (Extreme Greed)"


def test_compute_panic_score_uses_the_neutral_status():
    idx = pd.bdate_range("2025-01-01", periods=300)
    rng = np.random.default_rng(5)
    close = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0, 0.02, 300))), index=idx)
    out = compute_panic_score(close, pd.Series(1e6, index=idx))
    assert out["status"] == panic_status(out["score"])


# ── 2. 모멘텀 스캔은 채우지 않는다 ────────────────────────────────────────────

N = 260
IDX = pd.bdate_range("2024-01-01", periods=N)


def _universe(n_up: int, n_down: int):
    i = np.arange(N, dtype=float)
    close, vol = {}, {}
    for k in range(n_up):
        close[f"U{k}"] = 100.0 * (1.0004 + 0.00002 * k) ** i + 2.0 * np.sin(i / 5.0)
        vol[f"U{k}"] = np.full(N, 1e6 + k * 1e4)
    for k in range(n_down):
        close[f"D{k}"] = 160.0 * (0.9985 - 0.00002 * k) ** i + 2.0 * np.sin(i / 5.0)
        vol[f"D{k}"] = np.full(N, 1e6 + k * 1e4)
    return pd.DataFrame(close, index=IDX), pd.DataFrame(vol, index=IDX)


def test_relax_ladder_never_drops_the_moving_average_conditions():
    assert all(lv["require_trend"] and lv["require_price"] for lv in ts._RELAX_LEVELS)
    assert not any("최후" in lv["label"] or "전 종목" in lv["label"] for lv in ts._RELAX_LEVELS)


def test_scan_lists_only_tickers_that_meet_the_conditions():
    """상승 15 · 하락 2 종목, top_n=10. 예전에는 하락 쪽을 상승 종목 8개로 채워 10개를 만들었다."""
    close, vol = _universe(15, 2)
    res = ts.sma_macd_rsi_scan(close, vol, top_n=10)

    assert {p["ticker"] for p in res["short_picks"]} <= {"D0", "D1"}, res["short_picks"]
    assert len(res["long_picks"]) == 10
    for side, picks in (("long", res["long_picks"]), ("short", res["short_picks"])):
        for p in picks:
            c = close[p["ticker"]]
            price, s20, s50 = c.iloc[-1], c.iloc[-20:].mean(), c.iloc[-50:].mean()
            if side == "long":
                assert price > c.iloc[-100:].mean() and s20 > s50, p["ticker"]
            else:
                assert price < c.iloc[-200:].mean() and s20 < s50, p["ticker"]


def test_scan_returns_empty_when_nothing_qualifies():
    close, vol = _universe(12, 0)
    res = ts.sma_macd_rsi_scan(close, vol, top_n=10)
    assert res["short_picks"] == []          # 빈 값은 실패가 아니다 — 화면이 '없다' 고 적는다
    assert res["long_picks"]                 # 대조군 — 충족하는 쪽은 그대로 나온다


# ── 3. 기술 차트에 매매 판단 필드가 없다 ───────────────────────────────────────

def test_technical_chart_has_no_buy_sell_fields():
    close, _ = _universe(1, 0)
    out = ts.technical_chart_detail(close["U0"])
    assert "current_signal" not in out and "bias" not in out
    assert set(out) == {"series", "key_points", "current_z"}
    text = json.dumps({k: v for k, v in out.items() if k != "series"})
    for w in ("BUY", "SELL", "LONG", "SHORT"):
        assert w not in text


# ── 4. 최적화 비중은 그대로 ────────────────────────────────────────────────────

# 바꾸기 전 코드(dev @2d3bc58)로 같은 입력을 돌려 잰 값 (응답이 소수 4자리로 반올림한다).
_GOLDEN_WEIGHTS = {
    "black_litterman": {"AAA": 0.7, "BBB": 0.3},
    "max_sharpe_hist": {"AAA": 0.7, "BBB": 0.023, "CCC": 0.277},
    "hrp":             {"AAA": 0.1133, "BBB": 0.3076, "CCC": 0.3769, "DDD": 0.2022},
    "target_return":   {"AAA": 0.4197, "BBB": 0.4611, "DDD": 0.1192},
}
_GOLDEN_POSTERIOR = {"AAA": 0.14, "BBB": 0.0722, "CCC": 0.0228, "DDD": 0.0669}

# 고정한 AI 응답 — 옛 모양 그대로 sentiment 를 싣고 온다 (모델이 버릇대로 보내도 결과가 같아야 한다).
_AI_ANSWER = {
    "AAA": {"expected_return": 0.18, "confidence": 0.7, "sentiment": "Bullish", "key_driver": "a"},
    "BBB": {"expected_return": 0.06, "confidence": 0.5, "sentiment": "Neutral", "key_driver": "b"},
    "CCC": {"expected_return": -0.08, "confidence": 0.4, "sentiment": "Bearish", "key_driver": "c"},
    "DDD": {"expected_return": 0.02, "confidence": 0.3, "sentiment": "Neutral", "key_driver": "d"},
}


def _opt_frame():
    T = ["AAA", "BBB", "CCC", "DDD"]
    beta = {"AAA": 1.4, "BBB": 1.0, "CCC": 0.8, "DDD": 1.2}
    rng = np.random.default_rng(11)
    n = 500
    idx = pd.bdate_range("2024-06-03", periods=n)
    mkt = rng.normal(0.0004, 0.011, n)
    drift = {"AAA": 0.0012, "BBB": 0.0004, "CCC": 0.0002, "DDD": 0.0}
    idio = {"AAA": 0.02, "BBB": 0.011, "CCC": 0.012, "DDD": 0.015}
    prices = pd.DataFrame({t: 100 * np.exp(np.cumsum(drift[t] + beta[t] * (mkt - 0.0004)
                                                     + rng.normal(0, idio[t], n))) for t in T}, index=idx)
    bench = pd.Series(1000 * np.exp(np.cumsum(mkt)), index=idx)
    return prices, bench


def test_optimizer_weights_are_unchanged_for_a_fixed_ai_answer(monkeypatch):
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: None)
    views = {}
    for t, raw in _AI_ANSWER.items():
        v, why = po._parse_ai_view(raw)
        assert v is not None, why
        assert "sentiment" not in v
        assert (v["expected_return"], v["confidence"]) == (raw["expected_return"], raw["confidence"])
        views[t] = v

    prices, bench = _opt_frame()
    out = po._run_pypfopt(prices, views, 0.10, 0.04, (0.0, 0.7), benchmark=bench, market="US")

    got = {k: (v or {}).get("weights") for k, v in out["optimizations"].items()}
    assert set(got) == set(_GOLDEN_WEIGHTS)
    for k, w in _GOLDEN_WEIGHTS.items():
        assert set(got[k]) == set(w), (k, got[k])
        for t, x in w.items():
            assert got[k][t] == pytest.approx(x, abs=1e-4), (k, t, got[k])
    for t, x in _GOLDEN_POSTERIOR.items():
        assert out["posterior_returns"][t] == pytest.approx(x, abs=1e-4)

    # 뷰에 옛 sentiment 가 붙어 있어도 계산은 그 키를 읽지 않는다.
    with_sent = {t: {**v, "sentiment": _AI_ANSWER[t]["sentiment"]} for t, v in views.items()}
    again = po._run_pypfopt(prices, with_sent, 0.10, 0.04, (0.0, 0.7), benchmark=bench, market="US")
    assert again["optimizations"] == out["optimizations"]


def test_ai_view_prompt_no_longer_asks_for_sentiment(monkeypatch):
    asked = []

    def fake_search(prompt, **kw):
        asked.append(prompt)
        return json.dumps({"AAA": _AI_ANSWER["AAA"]})

    monkeypatch.setattr("backend.services.perplexity.search", fake_search)
    views = po._generate_ai_views(["AAA"], {}, {}, "", 1.0, "US")
    assert views == {"AAA": {"expected_return": 0.18, "confidence": 0.7, "key_driver": "a"}}
    assert asked and "sentiment" not in asked[0] and "Bullish" not in asked[0]


# ── 5·6. 남은 옛 문구 ─────────────────────────────────────────────────────────

def _product_files():
    roots = [ROOT / "backend", ROOT / "frontend" / "src", ROOT / "frontend" / "public",
             ROOT / "frontend" / "scripts"]
    singles = [ROOT / "frontend" / "landing.html", ROOT / "frontend" / "index.html"]
    exts = {".py", ".ts", ".tsx", ".html", ".mjs", ".js", ".json", ".xml", ".txt", ".css"}
    for r in roots:
        for p in r.rglob("*"):
            if (p.is_file() and p.suffix in exts and "tests" not in p.parts
                    and "node_modules" not in p.parts and "__pycache__" not in p.parts):
                yield p
    yield from (p for p in singles if p.exists())


def test_no_fictional_research_brand_in_product_code():
    hits = [str(p.relative_to(ROOT)) for p in _product_files()
            if "lens capital" in p.read_text(encoding="utf-8", errors="ignore").lower()]
    assert hits == [], hits


_SCREEN_FILES = {
    "frontend/src/components/timing/TradeSignalsPanel.tsx": ("매수", "매도", "신뢰도"),
    "frontend/src/components/timing/TimingEngine.tsx": ("매수 신호", "매도 신호", "sub: '매매신호'"),
    "frontend/src/components/timing/colors.ts": ("롱 우세", "숏 우세", "biasLabel", "biasColor"),
    "frontend/src/pages/TimingEngine.tsx": ("매수", "매도", "매매신호 ·"),
    "frontend/src/components/TickerDetailModal.tsx": ("패닉 헌팅", "시그널 상태", "역발상"),
    "frontend/src/pages/Optimizer.tsx": ("AI 심리", "Bullish", "Bearish", "신뢰도", "SentimentBadge"),
    "frontend/src/components/Disclaimer.tsx": ("신뢰도",),
    "frontend/src/lib/seoContent.ts": ("매수·매도 후보", "term: '매매신호'"),
    "frontend/landing.html": ("매수·매도 후보", "신뢰도 낮음", "매매신호 점수"),
    "frontend/src/types/index.ts": ("current_signal", "'LONG' | 'SHORT'", "'Bullish'"),
}


@pytest.mark.parametrize("rel", sorted(_SCREEN_FILES))
def test_screen_strings_carry_no_trade_call(rel):
    text = (ROOT / rel).read_text(encoding="utf-8")
    left = [w for w in _SCREEN_FILES[rel] if w in text]
    assert left == [], f"{rel}: {left}"
