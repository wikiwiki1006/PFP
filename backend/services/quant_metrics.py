"""
services/quant_metrics.py
─────────────────────────
종목 상세 화면의 퀀트 지표 — 퀀트 스코어 / 패닉 점수 / 포트폴리오 최적화 맥락.

설계 원칙
  · 추가 데이터 소스 없이 이미 받아온 OHLCV + 펀더멘털 info 로만 계산한다
    (종목 상세는 이미 두 값을 받으므로 네트워크 호출이 늘지 않는다).
    info 는 **yfinance `info` 의 키와 단위**다 — returnOnEquity·profitMargins 는
    분수, pegRatio·forwardPE 는 배수. 미국 종목은 FMP 에서 오지만 변환은
    `routers/ticker.py` 의 `_fmp_info()` 가 경계에서 끝낸다. 이 모듈은 출처를 모른다.
  · 모든 점수는 **구성 요소를 함께 반환**한다. 합성 점수만 보여주면 실제보다
    정밀해 보이므로, 화면에서 근거를 펼쳐볼 수 있어야 한다.
  · 가중치는 학술적으로 확립된 팩터(모멘텀·퀄리티·밸류·추세)를 쓰되,
    배분 자체는 백테스트로 검증된 값이 아니다 — 상수로 분리해 조정 가능하게 둔다.
"""
from __future__ import annotations

import logging
import math
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _f(v, default: float = 0.0) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _clip100(x: float) -> float:
    return float(np.clip(x, 0.0, 100.0))


# ── 퀀트 스코어 가중치 ────────────────────────────────────────────────────────
# 합이 1.0 이어야 한다. 조정 시 각 팩터의 의미를 함께 확인할 것.
QUANT_WEIGHTS = {
    "momentum": 0.35,   # 가격 모멘텀 — 가장 강건한 단일 팩터
    "trend":    0.25,   # 추세 효율(ER) — 방향성 있는 움직임인지
    "quality":  0.20,   # ROE·마진 — 사업의 질
    "value":    0.20,   # PEG·PBR — 성장 대비 가격
}


def quant_label(score: float, full: bool) -> str:
    """퀀트 점수 → 구간 라벨. **점수가 어느 구간인지만** 말한다 (운영자 결정 2026-12-08).

    예전 라벨은 "STRONG BUY / 다중 팩터 우위" · "WEAK / 전 팩터 열위" 처럼 매수·매도
    판단으로 읽혔다 — 투자자문·유사투자자문으로 오해될 문구라 구간 이름으로 바꿨다.
    경계(75·60·45·30)와 '부분 측정이면 극단 구간·이유 문구 없음' 규칙은 그대로다
    (아래 compute_quant_score 의 주석). ' / ' 뒤는 팩터 집합에 대한 설명이라 화면이
    부분 측정일 때 버린다 (`TickerDetailModal.quantBasis`).
    """
    if   score >= 75: return "팩터 점수 상위 / 다중 팩터 우위" if full else "팩터 점수 중상위"
    elif score >= 60: return "팩터 점수 중상위 / 모멘텀 우위" if full else "팩터 점수 중상위"
    elif score >= 45: return "팩터 점수 중간 / 혼조" if full else "팩터 점수 중간"
    elif score >= 30: return "팩터 점수 중하위 / 팩터 약세" if full else "팩터 점수 중하위"
    else:             return "팩터 점수 하위 / 전 팩터 열위" if full else "팩터 점수 중하위"


def compute_quant_score(close: pd.Series, info: dict, er: Optional[float] = None) -> dict:
    """4개 팩터 합성 퀀트 스코어 (0~100).

    각 팩터를 0~100 으로 정규화한 뒤 가중 평균한다. 팩터별 원점수를 함께
    돌려줘 화면에서 근거를 보여줄 수 있게 한다.

    **없는 데이터는 0점이 아니다.** 예전에는 없는 값을 기본값으로 메워 점수에
    넣었고, 그래서 같은 가격 이력을 가진 종목의 점수가 **데이터 가용성만으로**
    움직였다 (실측 63 → 51, 12점 차이 · 중상위/중간 경계를 넘는다):

        펀더멘털이 없는 종목(ETF·신규상장)  quality 0  ← `_f(None)*100`
                                          value  38  ← `forwardPE` 기본값 25.0
        이력이 짧은 종목(40일)              3M·6M 수익률을 '보합 0%' 로 써서
                                          모멘텀 가중치 절반을 0 으로 채웠다

    '사업의 질 0점' 은 측정 결과로 읽힌다 — ETF 는 그 항목이 **없는** 것이지
    나쁜 것이 아니다. 이제 못 구한 팩터는 `None` 으로 두고 **있는 팩터만으로
    가중 평균**한다 (가중치를 재정규화). 프론트는 `v == null` 인 팩터를 그리지
    않는다 (`TickerDetailModal.tsx:997`).

    `weights_used` 로 재정규화된 가중치를 함께 싣는다 — 응답만으로 점수를
    재현할 수 있어야 "왜 이 점수인가" 에 답할 수 있다.
    """
    c = close.dropna().astype(float)
    if len(c) < 30:
        return {"score": None, "label": "데이터 부족", "factors": {}}

    # ① 모멘텀 — 1M/3M/6M 수익률 가중 (최근일수록 크게).
    #    이력이 창보다 짧으면 그 창은 **빼고** 남은 창의 가중치를 재정규화한다.
    #    0.0 으로 채우면 오르는 종목이 '보합' 을 절반 섞어 낮게 나온다.
    mom_windows = [(21, 0.5), (63, 0.3), (126, 0.2)]
    avail = [(d, w) for d, w in mom_windows if len(c) > d]
    if avail:
        w_sum = sum(w for _, w in avail)
        raw_mom = sum((float(c.iloc[-1]) / float(c.iloc[-d]) - 1) * 100 * (w / w_sum)
                      for d, w in avail)
        # ±33% 를 0~100 양끝으로 매핑 (연 33% 는 매우 강한 모멘텀)
        momentum = _clip100(50 + raw_mom * 1.5)
    else:
        momentum = None
    mom_used = [f"{d}d" for d, _ in avail]

    # ② 추세 효율 — ER 이 없으면 여기서 계산
    if er is None:
        from backend.services.trading_signals import efficiency_ratio
        er = float(efficiency_ratio(c).iloc[-1])
    # ER 0.625 이상이면 만점 (한 방향 직진에 가까움)
    trend = _clip100(er * 160) if er is not None and math.isfinite(er) else None

    # ③ 퀄리티 — ROE + 순이익률. 둘 다 있어야 낸다.
    #    `roe * 0.6 + pm * 1.2` 는 두 입력에 맞춰 보정된 식이라, 한쪽이 없으면
    #    체계적으로 낮은 점수가 된다. 한쪽만으로 재정규화할 수 있는 가중치가
    #    아니다 (0.6·1.2 는 0~100 스케일로 옮기는 계수다).
    roe_raw = info.get("returnOnEquity")
    pm_raw  = info.get("profitMargins")
    if roe_raw is not None and pm_raw is not None:
        quality = _clip100(_f(roe_raw) * 100 * 0.6 + _f(pm_raw) * 100 * 1.2)
    else:
        quality = None

    # ④ 밸류 — PEG 우선, 없으면 Forward P/E. 둘 다 없으면 **없다.**
    #    예전에는 `forwardPE` 기본값 25.0 을 써서 "밸류 37점" 이라는 측정처럼
    #    보이는 값을 만들었다.
    peg = info.get("pegRatio")
    fpe_raw = info.get("forwardPE")
    if peg is not None and _f(peg) > 0:
        value = _clip100(100 - _f(peg) * 40)          # PEG 1.0 → 60점, 2.5 → 0점
    elif fpe_raw is not None and _f(fpe_raw) > 0:
        value = _clip100(100 - _f(fpe_raw) * 2.5)     # Fwd P/E 20 → 50점
    else:
        value = None

    factors: dict[str, float | None] = {
        "momentum": round(momentum) if momentum is not None else None,
        "trend":    round(trend)    if trend    is not None else None,
        "quality":  round(quality)  if quality  is not None else None,
        "value":    round(value)    if value    is not None else None,
    }

    # 있는 팩터만으로 가중 평균 — 가중치를 재정규화한다.
    present = {k: w for k, w in QUANT_WEIGHTS.items() if factors[k] is not None}
    if not present:
        return {"score": None, "label": "데이터 부족", "factors": factors,
                "weights": QUANT_WEIGHTS, "weights_used": {},
                "momentum_windows": mom_used}
    wsum = sum(present.values())
    weights_used = {k: round(w / wsum, 4) for k, w in present.items()}
    score = sum(factors[k] * (w / wsum) for k, w in present.items())

    # 라벨. 팩터가 전부 있을 때만 극단 밴드(상위·하위)와 **이유 문구**를
    # 붙인다. 문구는 점수가 놓인 구간을 말할 뿐 매매 판단을 담지 않는다 (`quant_label`).
    #
    # 극단 밴드를 뺀 근거는 실측이다. 2팩터 점수 S2 는 가중치 .60(모멘텀 .35 +
    # 추세 .25)으로 재정규화한 값이라, 같은 종목의 quality·value 가 평균(50)
    # 이었다면 4팩터 점수는 `S4 = .60*S2 + 20` 이 된다. 실데이터 250종목에서:
    #
    #     2팩터 상위(≥75)  5종목 → 4팩터 척도에서 최상위인 것 **0종목** (전부 중상위)
    #     2팩터 하위(<30)  9종목 → 4팩터 척도에서 최하위인 것 **0종목** (전부 중하위)
    #     가운데 셋은 양방향으로 움직인다 (중하위→중간 25 · 중상위→중간 13)
    #
    # 즉 극단 둘만 **한 방향으로** 과도하게 배정된다. 경계 숫자를 팩터 수마다
    # 새로 정하면 그 값이 또 임의값이 되므로, 경계는 그대로 두고 극단 밴드만
    # 주지 않는다 — 새 상수가 없는 규칙이다.
    #
    # 이유 문구를 빼는 근거는 문구 자체다. 팩터가 둘인데 "다중 팩터 우위" 는
    # 거짓이고, 그 둘 중 하나가 모멘텀이라 "모멘텀 우위" 는 동어반복이다.
    # (프론트도 부분 측정이면 `split(' / ')[0]` 로 뒷부분을 버린다 —
    # `TickerDetailModal.tsx:202`. 원천에서 거짓 문구를 만들지 않는다.)
    full = len(present) == len(QUANT_WEIGHTS)
    label = quant_label(score, full)

    return {
        "score":   round(_clip100(score)),
        "label":   label,
        "factors": factors,
        "weights": QUANT_WEIGHTS,
        # 실제로 점수를 만든 가중치. `factors` 의 null 과 합쳐 보면 왜 이
        # 점수인지 응답만으로 재현된다.
        "weights_used":     weights_used,
        # 모멘텀이 실제로 본 창. 이력이 짧으면 줄어든다.
        "momentum_windows": mom_used,
    }


# 공포 패널 하위 항목의 뜻. **원 지표가 아니라 0–100 점수이고, 높을수록 덜 공포**다
# (ISSUES Q-11). 화면이 '낙폭 87' '고점대비 0' 처럼 원 지표 이름만 붙여 그려서,
# 52주 고점 대비 −49% 인 삼성전자가 '고점대비 0' 으로 읽혔다 (−25% 이하면 점수 0).
# 원래 값은 `raw` 에 따로 싣는다. 키(`components` 의 rsi·drawdown…)는 그대로 둔다 —
# 화면·캐시된 본문이 그 키를 읽는다.
PANIC_COMPONENT_SCALE = {"min": 0, "max": 100, "higher_means": "less_fear"}
PANIC_COMPONENT_LABELS = {
    "rsi":         "RSI(14) 점수",
    "drawdown":    "낙폭 점수",
    "vs_52w_high": "52주 고점 근접 점수",
    "volume":      "거래량 안정 점수",
    "volatility":  "변동성 안정 점수",
}


def panic_status(score: float) -> str:
    """공포·과열 점수 → 상태 이름. **심리 구간 이름만** 쓴다 (운영자 결정 2026-12-08).

    예전에는 "Extreme Fear — 역발상 매수 구간" · "Greed — 과열 주의" ·
    "Extreme Greed — 조정 위험" 처럼 매매 판단을 붙였다 — 투자 권유로 읽힌다.
    경계(20·40·60·80)는 그대로다.
    """
    if   score <= 20: return "극단적 공포 (Extreme Fear)"
    elif score <= 40: return "공포 (Fear)"
    elif score <= 60: return "중립 (Neutral)"
    elif score <= 80: return "탐욕 (Greed)"
    else:             return "극단적 탐욕 (Extreme Greed)"


def compute_panic_score(close: pd.Series, volume: Optional[pd.Series] = None) -> dict:
    """패닉/탐욕 점수 (0=극단적 공포, 100=탐욕).

    CNN Fear & Greed 의 구성을 종목 단위로 옮긴 것. 가격·거래량만 쓰므로
    어떤 종목에서도 계산 가능하다.
    낮을수록 가격·거래량 지표가 공포(급락·과매도) 쪽, 높을수록 과열(탐욕) 쪽이다.
    상태 이름은 구간만 말하고 매매 판단을 붙이지 않는다 (`panic_status`).

    하위 항목(`components`)은 전부 0–100 점수이고 **높을수록 덜 공포**다
    (`component_scale`·`component_labels`). 원 지표는 `raw` 에 있다.
    """
    from backend.services.trading_signals import latest_wilder_rsi

    c = close.dropna().astype(float)
    if len(c) < 30:
        return {"score": None, "status": "데이터 부족", "components": {}}

    ret = c.pct_change().dropna()

    # ① RSI(14) — 과매수/과매도. 종목 상세의 RSI(14) 와 **같은 함수**다 (ISSUES Q-11).
    # 예전 식은 최근 14일 중 상승일끼리·하락일끼리만 평균해 일수 비중을 무시했다 —
    # 상승 3일·하락 11일이어도 평균 폭만 같으면 50 이 나왔다 (AAPL 패널 68 vs RSI 53.4).
    # RSI 값이 곧 점수다 (높을수록 과열 = 덜 공포).
    rsi = latest_wilder_rsi(c, 14)
    if rsi is None:
        return {"score": None, "status": "데이터 부족", "components": {}}

    # ② 현재 낙폭 — 고점 대비 -30% 를 공포 바닥으로
    dd = float((c / c.cummax() - 1).iloc[-1])
    dd_score = _clip100((1 + dd / 0.30) * 100)

    # ③ 52주 고점과의 거리 — -25% 를 바닥으로
    hi = float(c.iloc[-1] / c.tail(252).max() - 1)
    hi_score = _clip100((1 + hi / 0.25) * 100)

    # ④ 거래량 급증 — 패닉 매도 때 거래량이 튄다
    vol_measured = volume is not None and len(volume.dropna()) >= 60
    if vol_measured:
        v = volume.dropna().astype(float)
        vr = float(v.tail(5).mean() / max(float(v.tail(60).mean()), 1e-9))
    else:
        vr = 1.0
    vol_score = _clip100(100 - (vr - 1) * 100)

    # ⑤ 변동성 확대 — 단기 변동성이 장기 대비 커지면 공포
    lt = float(ret.tail(252).std()) or 1e-9
    vz = float(ret.tail(20).std()) / lt
    vola_score = _clip100(100 - (vz - 1) * 100)

    comps = {
        "rsi":         round(rsi),
        "drawdown":    round(dd_score),
        "vs_52w_high": round(hi_score),
        "volume":      round(vol_score),
        "volatility":  round(vola_score),
    }
    score = (0.35 * comps["rsi"] + 0.25 * comps["drawdown"] + 0.20 * comps["vs_52w_high"]
             + 0.10 * comps["volume"] + 0.10 * comps["volatility"])

    status = panic_status(score)

    return {
        "score":      round(_clip100(score)),
        "status":     status,
        "components": comps,
        "component_scale":  PANIC_COMPONENT_SCALE,
        "component_labels": PANIC_COMPONENT_LABELS,
        # 원 지표. 거래량 자료가 없으면 거래량 점수는 중립(배율 1.0 가정)이라 원값은 None.
        "raw": {"rsi14": rsi,
                "drawdown_pct": round(dd * 100, 2), "vs_52w_high_pct": round(hi * 100, 2),
                "volume_ratio": round(vr, 2) if vol_measured else None,
                "volatility_ratio": round(vz, 2)},
    }


NOT_HELD_NOTE = "미보유 종목 — 비중·리스크 기여도는 0, 상관관계는 지금 보유 종목과의 관계입니다"


def compute_optimizer_context(
    ticker: str,
    holdings: dict,
    close_df: pd.DataFrame,
    ticker_close: pd.Series,
    market: str = "US",
) -> dict:
    """포트폴리오 맥락에서의 현재 비중·리스크 기여도·상관관계·베타.

    종목 하나만으로는 구할 수 없는 값들이다 — 보유 종목 전체와 함께 계산한다.
    **전부 관측된 사실이다.** 어떤 비중이어야 하는지는 계산하지 않는다.

    예전에는 HRP 로 '목표 최적 비중' 을 함께 내고, 화면이 현재 비중과 비교해
    '과다 편중' 이라고 적었다. 그것은 특정인의 보유 구성에 대한 권고이고
    (자본시장법 제6조 제7항의 '투자판단에 관한 자문'), 개별성이 뚜렷해
    유사투자자문업의 범위를 벗어난다. 산출 자체를 없앴다 — 화면에서만 숨기면
    응답에는 남아서 다음 사람이 다시 그린다.

    보유 종목이 없으면 맥락이 성립하지 않으므로 None 필드로 반환한다.

    `market` — 베타의 비교 대상을 그 시장의 기준 지수로 고른다
    (`markets.benchmark_for`). 호출부(`routers/ticker.py`
    `_build_optimizer_block`)가 같은 지수를 `close_df` 에 넣고 market 을
    넘긴다. 기준 지수가 `close_df` 에 없으면 베타는 None 이다.
    """
    empty = {
        "current_weight": None, "risk_contribution": None,
        "correlation": None, "correlation_label": None, "beta_exposure": None,
        # 정상 응답과 키를 맞춘다 — 소비자가 경로마다 다른 모양을 받지 않게.
        "beta_benchmark": None,
        "in_portfolio": False, "note": "보유 종목이 없어 포트폴리오 맥락을 계산할 수 없습니다",
    }
    stock = [t for t in (holdings or {}) if t != "CASH"]
    if not stock or close_df is None or close_df.empty:
        return empty

    # 대상 종목을 포함한 유니버스 구성 (미보유 종목이면 '편입 시' 시나리오)
    universe = sorted(set(stock) | {ticker})
    cols = [t for t in universe if t in close_df.columns]
    px = close_df[cols].dropna(how="all")
    if ticker not in px.columns:
        px = px.join(ticker_close.rename(ticker), how="inner")
    px = px.dropna()
    if px.shape[1] < 2 or len(px) < 60:
        return {**empty, "note": "공통 가격 이력이 부족해 계산할 수 없습니다"}

    rets = px.pct_change().dropna()
    if rets.empty:
        return {**empty, "note": "수익률 계산 불가"}

    cov = rets.cov() * 252

    # 목표 비중(HRP) 산출은 없앴다 — 이 함수 docstring 참고.
    # '이 종목의 목표 비중' 은 특정인의 보유 구성에 대한 권고라,
    # 화면에서 숨기는 것으로는 부족하고 산출 자체를 두지 않는다.

    # ── 현재 비중 (평가금액 기준) ─────────────────────────────────────────
    last = px.iloc[-1]
    values = {t: _f(holdings.get(t, {}).get("q")) * _f(last.get(t)) for t in cols if t in holdings}
    # 분모는 보유 종목 평가액뿐이다 — 현금 개념이 없다 (운영자 결정 2026-12-03).
    total = sum(values.values())
    # 평가액 합이 0 이면 비중이 정의되지 않는다 — 0% 로 돌려주면 "보유하지 않음"과
    # 구별되지 않는다. 미보유 종목의 0.0 은 진짜 0% 라서 그대로 둔다.
    current = round(values.get(ticker, 0.0) / total * 100, 2) if total > 0 else None

    # ── 리스크 기여도 ─────────────────────────────────────────────────────
    # RC_i = w_i * (Σw)_i / (wᵀΣw) — 포트폴리오 총위험 중 이 종목이 차지하는 몫.
    # 비중이 작아도 변동성·상관이 높으면 기여도는 클 수 있다.
    risk_contrib = None
    if total > 0 and values:
        wv = np.array([values.get(t, 0.0) / total for t in cols])
        if wv.sum() > 0:
            S = cov.loc[cols, cols].values
            port_var = float(wv @ S @ wv)
            if port_var > 1e-12:
                mrc = S @ wv
                idx = cols.index(ticker)
                risk_contrib = round(float(wv[idx] * mrc[idx] / port_var) * 100, 2)

    # ── 나머지 보유분과의 상관관계 (해당 종목 제외 가중 포트폴리오 대비) ──
    correlation = None
    others = [t for t in cols if t != ticker and values.get(t, 0.0) > 0]
    if others:
        ow = np.array([values[t] for t in others]); ow = ow / ow.sum()
        port_ret = (rets[others] * ow).sum(axis=1)
        correlation = round(float(rets[ticker].corr(port_ret)), 3)
    if correlation is None:
        label = None
    elif correlation >= 0.7:  label = "높음 (0.7 이상)"
    elif correlation >= 0.4:  label = "보통 (0.4~0.7)"
    else:                     label = "낮음 (0.4 미만)"

    # ── 베타 (그 시장의 기준 지수 대비) ────────────────────────────────────
    # 주석이 "SPY 대비" 라고 적혀 있었는데 코드는 `^GSPC` 를 봤고, 시장과
    # 무관하게 그 하나만 봤다. 한국 종목의 베타가 S&P 대비로 나갔다 —
    # 계산은 맞고 질문이 틀렸는데 맞는 답처럼 보인다.
    from backend.services.markets import benchmark_for
    # 판정 기준은 `portfolio_calculator` 에 한 곳으로 모았다 — 예전에는 이
    # 자리가 60일, 포트폴리오 베타가 30일이라 같은 종목을 두 화면이 다르게
    # 판정했다 (관측치 45일 종목: 2.036 vs '—').
    from backend.services.portfolio_calculator import (
        BETA_MIN_OVERLAP, BETA_MIN_VARIANCE,
    )
    bench = benchmark_for(market)
    beta = None
    try:
        if bench in close_df.columns:
            mkt = close_df[bench].pct_change().dropna()
            common = rets.index.intersection(mkt.index)
            if len(common) >= BETA_MIN_OVERLAP:
                mv = float(mkt.loc[common].var())
                if mv > BETA_MIN_VARIANCE:
                    beta = round(float(np.cov(rets[ticker].loc[common], mkt.loc[common])[0, 1] / mv), 3)
    except Exception:
        # 이 블록은 예외 없이도 None 이 된다 (기준 지수 없음 · 공통 구간 60일
        # 미만 · 시장 분산 0). 그 셋은 정상 경로이므로 로그를 남기지 않는다 — 여기는
        # **예외만** 잡으므로 실제로 계산이 깨진 경우다.
        logger.warning("베타 계산 실패 (%s) — 베타만 빠진다", ticker, exc_info=True)

    return {
        "current_weight":    current,
        "risk_contribution": risk_contrib,
        "correlation":       correlation,
        "correlation_label": label,
        "beta_exposure":     beta,
        # 무엇 대비인지 응답이 말한다 — 키 이름에 지수를 박으면 계산을 고쳐도
        # 이름이 거짓말을 계속한다 (`alpha_vs_sp500` 이 그랬다). 화면이 "베타"
        # 라고만 쓰면 사용자는 기준을 모른다.
        "beta_benchmark":    bench,
        "in_portfolio":      ticker in stock,
        # 미보유 종목에 보이는 것: 현재 비중·리스크 기여도 0, 지금 보유 종목과의 상관관계,
        # 이 종목의 베타. 예전 문구 '편입 시 기준 목표 비중' 은 없앤 목표 비중(HRP)을
        # 가리켰다 — 화면에 없는 것을 말하고 있었다 (QA 2026-11-30).
        "note":              None if ticker in stock else NOT_HELD_NOTE,
    }
