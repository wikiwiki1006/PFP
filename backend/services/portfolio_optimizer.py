"""
services/portfolio_optimizer.py
────────────────────────────────
AI-powered Black-Litterman portfolio optimization.

Pipeline (모든 IO 병렬 실행):
  ⓪ 저장된 종목별 AI 뷰 조회 (backend.db.ai_view_cache — 시장·투자기간·종목,
     다음 '장 마감 + 30분' 까지 모든 사용자가 공유)
  ① 시세 DB prices  ‖  Perplexity news  ‖  fundamentals (미국 FMP · 그 밖 yfinance)
     (뉴스·펀더멘털은 저장된 뷰가 없는 종목만 — 전부 있으면 부르지 않는다)
  ② AI views (Perplexity sonar-pro) — 밸류에이션·성장·애널리스트·모멘텀 종합
     → forward-looking 예상수익. 저장된 뷰가 없는 종목만 묻고, 받은 뷰만 저장한다
  ③ Ledoit-Wolf cov  →  Black-Litterman (Idzorek confidence)
  ④ EfficientFrontier × 4 modes  +  frontier curve
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger(__name__)

# AI 뷰 생성 모델. 추론 + 실시간 웹 검색이 필요해 sonar-pro 사용
# (뉴스 요약용 _fetch_news 는 더 가벼운 sonar 로 충분).
# API 키는 여기서 읽지 않는다 — services/perplexity 가 호출 시점에 읽으므로
# 키를 교체하거나 테스트에서 바꿔도 재로딩이 필요 없다.
_PPLX_MODEL         = os.getenv("PERPLEXITY_MODEL", "sonar-pro")


# ── helpers ───────────────────────────────────────────────────────────────────

def _round_or_none(v, digits: int = 2) -> Optional[float]:
    """숫자면 반올림해서, 아니면 None. **반올림 함수다 — 기본값 함수가 아니다.**

    이름이 `_safe` 였다. 그런데 같은 이름이 `portfolio_calculator` 에는
    `(v, default=0.0)`, `routers/ticker.py` 에는 `(v, default=None)` 으로 있고
    거기서는 둘째 인자가 **기본값**이다. 그래서 `_safe(x, 1)` 이 이 파일에서는
    "소수 1자리" 이고 저기서는 "없으면 1" 이었다 — 두 파일을 오가며 작업하면
    밟는다. 하는 일을 이름에 적어 그 혼동을 없앤다.
    """
    try:
        return round(float(v), digits) if v is not None else None
    except (TypeError, ValueError):
        return None


def _pct(v, digits: int = 1) -> Optional[float]:
    """소수 → 퍼센트 변환 + 반올림."""
    try:
        return round(float(v) * 100, digits) if v is not None else None
    except (TypeError, ValueError):
        return None


# ─────────────────────────────────────────────────────────────────────────────
# 1. 가격 데이터
# ─────────────────────────────────────────────────────────────────────────────

def _select_data_period(holding_period_years: float) -> str:
    """투자기간 기반 역사 데이터 기간 자동 선택.

    규칙: 투자기간 × ~3배, **최소 2년 · 최대 5년**. Ledoit-Wolf 안정성을 위해
    최소 120거래일이 필요하다.

    상한이 5년인 이유: 시세 DB(market_prices)는 최근 5년만 보관한다
    (`price_source.RETENTION_YEARS`). 예전에는 투자기간 5년 이하에 7y, 그 위에 10y
    를 골랐는데, 이제 그 기간을 요청해도 DB 에는 5년치뿐이라 **결과는 5년 데이터
    인데 응답의 `data_period` 는 7y·10y 라고 말하게 된다.** 받을 수 없는 기간을
    고르지 않는다.
    """
    y = float(holding_period_years)
    if y <= 0.5:
        return "2y"    # 단기: 최근성 중시, 계절성 포착
    elif y <= 1.0:
        return "3y"    # 1년: 완전한 연간 사이클
    else:
        return "5y"    # 2년 이상: 비즈니스 사이클 포함 (DB 보관 한도)


def _compute_extended_metrics(
    weights: dict,
    daily_returns: pd.DataFrame,
    rf_rate: float,
    benchmark_returns: "pd.Series | None" = None,
) -> dict:
    """역사 데이터 기반 확장 리스크 지표.

    Sortino  — 하방 편차(음수 초과수익) 기준 위험조정수익
    MDD      — 최고점 대비 최대 낙폭
    Calmar   — 연환산 수익 / |MDD|
    Beta     — **그 시장 기준 지수** 대비 시장 민감도 (벤치마크 있을 때만).
               무엇 대비인지는 응답의 `beta_benchmark` 가 말한다 — 여기에
               지수 이름을 적으면 계산을 고쳐도 문서가 거짓말을 계속한다
               (`alpha_vs_sp500` 이 그랬다).
               못 구하면 `beta_reason` 에 이유 코드를 싣는다.
    CVaR 95% — 일 수익률 하위 5% 날들의 평균 손실 (**1일** 기준, 연환산 아님)
    """
    w = pd.Series(weights).reindex(daily_returns.columns).fillna(0.0)
    if w.sum() < 1e-8:
        return {}
    w /= w.sum()

    port_ret = (daily_returns @ w).dropna()
    n = len(port_ret)
    if n < 30:
        return {}

    ann_ret = float((1 + port_ret).prod() ** (252 / n) - 1)

    # 실현 샤프 — Sortino·Calmar 와 **같은 잣대**(이 기간의 실제 일별 수익, 같은 연환산
    # 수익 ann_ret)로 계산한다. 예전 리스크 표의 샤프는 카드의 `sharpe_ratio`(BL 사후
    # 기대수익 ÷ Ledoit-Wolf 변동성, 사전 추정)였고, 바로 아래 줄의 소르티노·칼마는
    # 실현 수익이었다 — 한 표 안에서 분자가 서로 다른 수익률이었다. 기대 샤프는
    # 카드의 `sharpe_ratio` 로 그대로 두고, 화면이 '기대' 로 따로 표시한다.
    from backend.services.portfolio_calculator import MIN_VOL_FOR_RATIO
    realized_vol = float(port_ret.std(ddof=1) * np.sqrt(252)) if n > 1 else 0.0
    realized_sharpe: float | None = None
    realized_sharpe_reason: str | None = None
    if np.isfinite(realized_vol) and realized_vol > MIN_VOL_FOR_RATIO:
        realized_sharpe = (ann_ret - rf_rate) / realized_vol
    else:
        # 변동성 0 → 비율이 정의되지 않는다 (sortino 의 no_downside 와 같은 규약).
        realized_sharpe_reason = "no_volatility"

    # Sortino: 하방 편차 = 음수 초과수익의 RMSE (semi-deviation)
    #
    # 분모가 0 이면 비율이 **정의되지 않는다** (무한). 예전에는 `0.0` 을 줬는데,
    # 0.0 은 화면에서 "위험조정수익이 없다" 즉 **최악**으로 읽힌다 — 실제로는
    # 하방 변동이 전혀 없었다는 뜻이므로 최선이다. 부호가 뒤집힌 위장이다.
    # 실측: 매일 +0.05% 로만 오른 포트폴리오(연 +13.42%, 낙폭 0) → sortino 0.0.
    # 이제 None 으로 둔다 (프론트는 `typeof raw === 'number'` 로 걸러 '—' 를
    # 그린다 — `Optimizer.tsx:318-321`).
    daily_rf   = (1 + rf_rate) ** (1 / 252) - 1
    excess_neg = (port_ret - daily_rf).clip(upper=0.0)
    downside_std = float(np.sqrt((excess_neg ** 2).mean()) * np.sqrt(252))
    sortino: float | None = None
    sortino_reason: str | None = None
    if downside_std > 1e-8:
        sortino = (ann_ret - rf_rate) / downside_std
    else:
        # 위험이 없어서 비율이 없는 것과, 계산이 깨져서 없는 것을 가른다.
        sortino_reason = "no_downside"

    # Max Drawdown
    cum = (1 + port_ret).cumprod()
    mdd = float((cum / cum.cummax() - 1).min())

    # Calmar — 낙폭이 0 이면 같은 이유로 정의되지 않는다.
    calmar: float | None = None
    calmar_reason: str | None = None
    if abs(mdd) > 1e-8:
        calmar = ann_ret / abs(mdd)
    else:
        calmar_reason = "no_drawdown"

    # Beta — 비교 대상은 호출자가 넘긴 벤치마크다 (그 시장의 기준 지수).
    #
    # 못 구한 이유를 코드로 남긴다. 셋 다 `beta: null` 로 끝나서 화면에는
    # 똑같이 "—" 가 뜨는데, 원인이 "지수를 못 받았다" 인지 "구간이 짧다" 인지
    # 응답으로 구별되지 않았다. 문장이 아니라 코드로 싣는다 — 문구는 표시
    # 계층의 결정이다.
    beta: float | None = None
    beta_reason: str | None = None
    if benchmark_returns is None:
        # 이 파이프라인은 벤치마크를 **항상** 요청하므로, 없다는 것은 수집 실패다.
        beta_reason = "no_benchmark"
    else:
        # 판정 기준은 `portfolio_calculator` 에 한 곳으로 모았다. 예전에는 이
        # 자리가 30일·1e-8, 종목 상세가 60일·1e-12 로 갈려 있었다.
        from backend.services.portfolio_calculator import (
            BETA_MIN_OVERLAP, BETA_MIN_VARIANCE,
        )
        aligned = pd.concat([port_ret, benchmark_returns.rename("bench")], axis=1).dropna()
        if len(aligned) < BETA_MIN_OVERLAP:
            beta_reason = "insufficient_overlap"
        else:
            cov_mat = aligned.cov().values
            if cov_mat[1, 1] > BETA_MIN_VARIANCE:
                beta = float(cov_mat[0, 1] / cov_mat[1, 1])
            else:
                # 지수 수익률의 분산이 0 — 같은 값이 반복되는 프레임이다.
                beta_reason = "zero_variance"

    # CVaR 95% — **1일** 기준. 일 수익률 하위 5% 날들의 평균 (역사적 기대 손실, ES).
    #
    # 연환산하지 않는다. 예전에는 이 꼬리 평균에 √252 를 곱했다. √T 는 독립 수익의
    # **표준편차**가 기간에 따라 늘어나는 규칙이지, 손실 꼬리의 평균에 쓰는 규칙이 아니다
    # — 곱하면 어느 기간의 손실도 아닌 숫자가 된다. 실측 (QA 2026-11-25): 롱 온리
    # 포트폴리오의 CVaR 95% 가 −141.9% · −150.0% 로 떴다. 롱 온리는 원금 이상을 잃을 수
    # 없다. 1일 값은 일 수익률이 −100% 아래로 못 내려가므로 정의상 −100% 이상이다.
    # 키 이름(`cvar_95`)은 그대로 두고 단위를 고쳤다 — 화면 라벨은 '일간 CVaR 95%'
    # (Optimizer.tsx). 다른 기간이 필요하면 키를 따로 만든다(이 값을 다시 환산하지 않는다).
    q5 = port_ret.quantile(0.05)
    tail = port_ret[port_ret <= q5]
    cvar_95 = float(tail.mean()) if not tail.empty else float(q5)

    return {
        # 실현(표본 내) 지표 — 아래 sortino·calmar·mdd·beta·cvar 와 같은 일별 수익 구간.
        # 구간(시작·끝·거래일 수)은 응답 최상위 `realized_window` 가 말한다.
        "realized_return":        round(ann_ret, 4),
        "realized_volatility":    round(realized_vol, 4),
        "realized_sharpe_ratio":  round(realized_sharpe, 3) if realized_sharpe is not None else None,
        "realized_sharpe_reason": realized_sharpe_reason,
        "sortino_ratio": round(sortino, 3) if sortino is not None else None,
        "sortino_reason": sortino_reason,
        "max_drawdown":  round(mdd, 4),
        "calmar_ratio":  round(calmar, 3) if calmar is not None else None,
        "calmar_reason": calmar_reason,
        "beta":          round(beta, 3) if beta is not None else None,
        # 베타가 있으면 None. 값이 있을 때 이유까지 실으면 소비자가 둘 중
        # 무엇을 믿을지 정해야 한다.
        "beta_reason":   beta_reason,
        "cvar_95":       round(cvar_95, 4),
    }


def _realized_window(daily_returns: pd.DataFrame) -> dict:
    """리스크 표의 실현 지표가 어느 구간의 일별 수익으로 계산됐는가.

    `data_period`(예: '5y')는 **요청한** 기간이다. 실제 구간은 종목들의 공통 거래일이라
    더 짧을 수 있고(상장이 늦은 종목), 화면이 '5년 실현' 이라고 말하면 거짓이 된다.
    모르면 None — 날짜를 지어내지 않는다.
    """
    days = int(len(daily_returns))
    start = end = None
    if days:
        try:
            start = pd.Timestamp(daily_returns.index[0]).date().isoformat()
            end = pd.Timestamp(daily_returns.index[-1]).date().isoformat()
        except (TypeError, ValueError):
            logger.warning("실현 지표 구간의 날짜를 읽지 못했다 — 거래일 수만 싣는다",
                           exc_info=True)
            start = end = None
    return {"start": start, "end": end, "days": days}


# 종목당 최대 비중 (운영자 결정 2026-11-23). 모든 최적화 카드에 같은 값을 쓴다.
MAX_SINGLE_WEIGHT = 0.70


def cap_weights(weights: dict, cap: float) -> dict:
    """비중 상한을 넘는 몫을 나머지 종목에 **원래 비율대로** 나눠 준다. 합은 그대로 1.

    한 번 나눠 준 뒤 다른 종목이 상한을 넘을 수 있어 넘는 것이 없을 때까지 반복한다.
    모든 종목이 상한에 걸려 더 줄 곳이 없으면(종목 수 × 상한 < 1) 그대로 둔다 —
    호출자(effective_bounds)가 그 경우 상한을 이미 넓혔다.
    """
    w = {t: max(0.0, float(x)) for t, x in weights.items()}
    for _ in range(len(w) + 1):
        over = {t: x - cap for t, x in w.items() if x > cap + 1e-12}
        if not over:
            break
        free = {t: x for t, x in w.items() if x < cap - 1e-12}
        room = sum(free.values())
        if not free:
            break
        excess = sum(over.values())
        for t in over:
            w[t] = cap
        for t, x in free.items():
            w[t] = x + excess * (x / room if room > 0 else 1 / len(free))
    return w


def hrp_weights(cov: pd.DataFrame, corr: pd.DataFrame) -> pd.Series:
    """Hierarchical Risk Parity (López de Prado 2016) 비중 산출.

    PyPortfolioOpt 의 HRPOpt 를 쓰지 않고 직접 구현한다 — 해당 구현이 scipy 내부
    비공개 API(`_LINKAGE_METHODS`)에 의존해 scipy 1.18 에서 동작하지 않는다.
    알고리즘 자체는 논문에 명확히 정의돼 있어 직접 구현이 더 안정적이다.

    3단계:
      ① 트리 클러스터링 — 상관계수를 거리 d=√(0.5(1−ρ)) 로 바꿔 계층 군집화
      ② 준대각화       — 덴드로그램 잎 순서로 자산을 재배열해
                         상관 높은 자산이 인접하도록 만든다
      ③ 재귀적 이분할   — 좌우 클러스터의 분산에 **반비례**하도록 비중을 나누고
                         각 클러스터 내부에서 같은 과정을 재귀 반복

    공분산 역행렬을 쓰지 않으므로 마코위츠 계열의 추정오차 증폭 문제가 없다.
    """
    from scipy.cluster.hierarchy import linkage, to_tree
    from scipy.spatial.distance import squareform

    tickers = list(cov.columns)
    if len(tickers) == 1:
        return pd.Series([1.0], index=tickers)

    # ① 상관 거리 → 계층 군집화
    d = np.sqrt(np.clip(0.5 * (1.0 - corr.values), 0.0, None))
    np.fill_diagonal(d, 0.0)
    d = (d + d.T) / 2.0                      # 수치오차로 인한 비대칭 제거
    link = linkage(squareform(d, checks=False), method="single")

    # ② 준대각화 — 덴드로그램 잎 순서
    order = [int(i) for i in to_tree(link, rd=False).pre_order()]

    # 이하는 티커 라벨이 아니라 **열 위치**로 다룬다. 재귀 이분할은 클러스터마다
    # 부분행렬을 꺼내므로, 라벨로 하면 `cov.loc[items, items]` 가 단계마다 인덱스를
    # 다시 만든다 (n=30 에서 전체 시간의 3/4 이 그 조회였다). 값과 연산 순서는
    # 그대로 두고 조회 방식만 바꾼다.
    cov_v = cov.to_numpy(dtype=float)
    diag = np.diag(cov_v)

    def _ivp(items: np.ndarray) -> np.ndarray:
        """역분산 비중 — 클러스터 내부 배분 및 클러스터 분산 계산에 사용."""
        var = diag[items]
        var = np.where(var > 1e-16, var, 1e-16)
        inv = 1.0 / var
        return inv / inv.sum()

    def _cluster_var(items: np.ndarray) -> float:
        w = _ivp(items)
        sub = cov_v[np.ix_(items, items)]
        return float(w @ sub @ w)

    # ③ 재귀적 이분할
    w_arr = np.ones(len(tickers), dtype=float)
    clusters = [np.array(order, dtype=np.intp)]
    while clusters:
        nxt: list[np.ndarray] = []
        for c in clusters:
            if len(c) <= 1:
                continue
            mid = len(c) // 2
            left, right = c[:mid], c[mid:]
            v_l, v_r = _cluster_var(left), _cluster_var(right)
            # 분산이 큰 쪽에 더 적게 — 리스크 패리티
            alpha = 1.0 - v_l / (v_l + v_r) if (v_l + v_r) > 0 else 0.5
            w_arr[left]  *= alpha
            w_arr[right] *= (1.0 - alpha)
            nxt += [left, right]
        clusters = nxt

    return pd.Series(w_arr, index=tickers)


def _fetch_prices(tickers: list[str], period: str = "1y") -> pd.DataFrame:
    from backend.services.market_data import get_close_df
    df = get_close_df(tickers, period=period, ttl=300, include_market=False)
    if df is None or df.empty:
        return pd.DataFrame()
    df = df[df.index.dayofweek < 5].ffill().dropna()
    valid = [t for t in tickers if t in df.columns]
    return df[valid]


def _fetch_benchmark(bench_ticker: str, period: str) -> Optional[pd.Series]:
    """기준 지수 종가 (베타·알파용). 시세 DB 를 거친다 — 예전에는 캐시 없이
    `yf.download` 를 매번 불렀다. 없으면 None."""
    from backend.services.market_data import get_close_df
    df = get_close_df([bench_ticker], period=period, ttl=300, include_market=False)
    if df is None or df.empty or bench_ticker not in df.columns:
        logger.warning("벤치마크 %s 종가가 비어 있다 (period=%s)", bench_ticker, period)
        return None
    s = df[bench_ticker].dropna()
    return s if not s.empty else None


def _compute_price_stats(prices: pd.DataFrame) -> dict:
    """다기간 수익률 + 52주 고/저 + 변동성 산출."""
    stats = {}
    for t in prices.columns:
        s = prices[t].dropna()
        if len(s) < 10:
            continue
        daily_ret = s.pct_change().dropna()

        def pret(days: int) -> Optional[float]:
            if len(s) >= days:
                return round((float(s.iloc[-1]) / float(s.iloc[-days]) - 1) * 100, 2)
            return None

        n252 = min(252, len(s))
        hi52 = float(s.iloc[-n252:].max())
        lo52 = float(s.iloc[-n252:].min())

        stats[t] = {
            "current_price":    round(float(s.iloc[-1]), 2),
            "ret_1m":           pret(21),
            "ret_3m":           pret(63),
            "ret_6m":           pret(126),
            "ret_1y":           pret(252),
            "annual_vol_1y":    round(float(daily_ret.std() * np.sqrt(252)) * 100, 2),
            "vs_52w_high_pct":  round((float(s.iloc[-1]) / hi52 - 1) * 100, 2) if hi52 else None,
            "vs_52w_low_pct":   round((float(s.iloc[-1]) / lo52 - 1) * 100, 2) if lo52 else None,
        }
    return stats


# ─────────────────────────────────────────────────────────────────────────────
# 2. 펀더멘털 (미국 FMP · 그 밖 yfinance Ticker.info) — 병렬 수집
# ─────────────────────────────────────────────────────────────────────────────

# FMP 펀더멘털은 종목당 7회 호출이고 분당 한도를 나눠 쓴다. TTM 지표·컨센서스는
# 하루 안에 크게 바뀌지 않으므로 종목별로 12시간 공용 캐시에 둔다 (사용자별이
# 아니다 — 공개 정보다). 키에 출처를 넣는다: 같은 티커라도 yfinance 경로와
# 단위 변환 규칙이 다르다.
_FUND_CACHE_KEY = "opt_fundamentals:fmp:{ticker}"
_FUND_CACHE_TTL = 12 * 3600
# 엔드포인트 일부가 실패한 결과는 짧게만 둔다 — 12시간 동안 빈칸으로 굳히지 않는다.
_FUND_CACHE_TTL_PARTIAL = 30 * 60


def _fundamentals_from_info(info: dict) -> dict:
    """yfinance `info` 모양의 사전(FMP 는 `report_writer.fmp_fundamentals` 가 같은
    키·같은 단위로 만든다) → 최적화 프롬프트용 지표."""
    cur  = info.get("currentPrice") or info.get("regularMarketPrice") or 0
    tgt  = info.get("targetMeanPrice") or info.get("targetMedianPrice")
    analyst_upside = round((tgt / cur - 1) * 100, 2) if (tgt and cur) else None
    return {
        # ── 밸류에이션 ──────────────────────────────────
        "pe_forward":       _round_or_none(info.get("forwardPE")),
        "pe_trailing":      _round_or_none(info.get("trailingPE")),
        "pb_ratio":         _round_or_none(info.get("priceToBook")),
        "peg_ratio":        _round_or_none(info.get("pegRatio")),
        "ev_ebitda":        _round_or_none(info.get("enterpriseToEbitda")),
        "price_to_sales":   _round_or_none(info.get("priceToSalesTrailing12Months")),
        # yfinance 의 dividendYield 는 **이미 퍼센트**다. 실측:
        #   AAPL 0.34 · 005930.KS 0.56
        # `_pct` 로 또 100 을 곱하면 34%·56% 가 됐다. 크기로 단위를
        # 추측하지 않는다 — 같은 info dict 안에서 필드마다 단위가 다르고
        # (payoutRatio 0.1204·profitMargins 0.276 은 분수), 크기 휴리스틱은
        # 저수익률 종목에서 틀린다. FMP 의 분수(0.0217)는 fmp_fundamentals 가
        # 경계에서 퍼센트로 바꿔 넘긴다.
        "div_yield_pct":    _round_or_none(info.get("dividendYield"), 2),
        # 0 으로 채우지 않는다 — 시가총액·FCF 를 모르는 것과 0 인 것은 다르다 (§2.3).
        "market_cap_b":     _round_or_none(info["marketCap"] / 1e9, 1)
                            if info.get("marketCap") is not None else None,
        # 원값과 그 통화 (프롬프트의 `market_cap_b` 는 0.1B 에서 반올림된다). BL 사전분포는
        # 2026-12-02 부터 시총이 아니라 지수 베타로 만든다 — 지금은 표시·프롬프트용.
        "market_cap":          _round_or_none(info.get("marketCap"), 0),
        "market_cap_currency": (info.get("currency") or None),
        # ── 성장 & 수익성 ────────────────────────────────
        "rev_growth_yoy":   _pct(info.get("revenueGrowth")),
        "earnings_growth":  _pct(info.get("earningsGrowth")),
        "roe":              _pct(info.get("returnOnEquity")),
        "roa":              _pct(info.get("returnOnAssets")),
        "profit_margin":    _pct(info.get("profitMargins")),
        "gross_margin":     _pct(info.get("grossMargins")),
        "ebitda_margin":    _pct(info.get("ebitdaMargins")),
        "revenue_per_share":_round_or_none(info.get("revenuePerShare")),
        "eps_trailing":     _round_or_none(info.get("trailingEps")),
        "eps_forward":      _round_or_none(info.get("forwardEps")),
        # ── 재무 건전성 ──────────────────────────────────
        # debtToEquity 도 퍼센트다 (실측: AAPL 78.445 = 0.78배,
        # 005930.KS 3.868 = 0.039배). 값은 그대로 두고 프롬프트에서
        # 단위를 붙인다 — `_build_ticker_section` 참고. FMP 의 배수(1.11)는
        # fmp_fundamentals 가 퍼센트(111)로 바꿔 넘긴다.
        "debt_to_equity":   _round_or_none(info.get("debtToEquity")),
        "current_ratio":    _round_or_none(info.get("currentRatio")),
        "quick_ratio":      _round_or_none(info.get("quickRatio")),
        "free_cashflow_b":  _round_or_none(info["freeCashflow"] / 1e9, 1)
                            if info.get("freeCashflow") is not None else None,
        # ── 시장 리스크 ──────────────────────────────────
        # 공매도 지표(shortRatio·shortPercentOfFloat)는 받지 않는다. FMP 에는 공매도
        # 데이터가 아예 없고, 한쪽 시장에만 있는 지표로 판정 규칙을 두지 않기로 했다.
        "beta":             _round_or_none(info.get("beta")),
        # ── 애널리스트 컨센서스 ──────────────────────────
        "analyst_target":       _round_or_none(tgt),
        "analyst_upside_pct":   analyst_upside,
        "analyst_rating_mean":  _round_or_none(info.get("recommendationMean")),  # 1=strong buy, 5=sell
        "analyst_rating_key":   info.get("recommendationKey") or "",
        "analyst_count":        info.get("numberOfAnalystOpinions"),
        # FMP 는 애널리스트 수가 아니라 투자의견 **건수**를 준다 (AAPL 112건) —
        # 프롬프트가 "N명 커버" 로 적지 않게 무엇을 센 값인지 같이 싣는다.
        "analyst_count_kind":   "grades" if info.get("gradeCounts") else "analysts",
        # ── 메타 ─────────────────────────────────────────
        "sector":   info.get("sector") or "",
        "industry": info.get("industry") or "",
        "country":  info.get("country") or "",
    }


def _fmp_fundamentals_cached(t: str) -> dict:
    """FMP 펀더멘털 (공용 캐시 12시간). 실패는 예외로 올린다."""
    from backend.db.market_cache import get_common, save_common
    from backend.services.report_writer import fmp_fundamentals

    key = _FUND_CACHE_KEY.format(ticker=t.strip().upper())
    hit = get_common(key)
    if isinstance(hit, dict) and hit:
        return hit
    info = fmp_fundamentals(t, annual=False)
    data = _fundamentals_from_info(info)
    missing = info.get("_missing") or []
    ttl = _FUND_CACHE_TTL_PARTIAL if missing else _FUND_CACHE_TTL
    if missing:
        logger.warning("펀더멘털 일부 미수집 (%s: %s) — %d분만 캐시한다",
                       t, missing, ttl // 60)
    save_common(key, data, ttl_seconds=ttl)
    return data


def _gather_fundamentals(tickers: list[str]) -> dict:
    """각 티커에 대해 밸류에이션·성장·수익성·애널리스트·리스크 지표 병렬 수집.

    미국 종목(`price_source.route` 가 'fmp')은 FMP(12시간 공용 캐시), 그 밖(한국·
    FMP 키 없음)은 예전처럼 yfinance `info`.
    """
    import yfinance as yf
    from backend.services.price_source import route

    def _fetch_one(t: str) -> tuple[str, dict]:
        if route(t)[0] == "fmp":
            try:
                return t, _fmp_fundamentals_cached(t)
            except Exception:
                logger.warning("FMP 펀더멘털 수집 실패 (%s) — 그 종목은 값 없이 진행", t,
                               exc_info=True)
                return t, {}
        try:
            info = yf.Ticker(t).info or {}
            # 한국 종목: P/E·추정PER·PBR 은 네이버, 야후 forwardPE·pegRatio 는 버린다.
            from backend.services.kr_valuation import apply_kr_valuation
            return t, _fundamentals_from_info(apply_kr_valuation(t, info))
        except Exception as e:
            logger.warning("펀더멘털 수집 실패 (%s) — 그 종목은 값 없이 진행", t,
                           exc_info=True)
            return t, {}

    if not tickers:
        return {}
    with ThreadPoolExecutor(max_workers=min(len(tickers), 8)) as ex:
        futures = {ex.submit(_fetch_one, t): t for t in tickers}
        result = {}
        for f in as_completed(futures):
            t, data = f.result()
            result[t] = data
    return result


# ─────────────────────────────────────────────────────────────────────────────
# 3. 뉴스 (Perplexity)
# ─────────────────────────────────────────────────────────────────────────────

def _fetch_news(tickers: list[str], market: str = "US") -> str:
    """종목별 전망 요약. 한국이면 국내 경제지에서 회사명으로 찾는다 —
    '005930.KS' 로 물으면 국내 기사가 거의 걸리지 않는다."""
    from backend.services.news_sources import focus_block
    if market == "KR":
        from backend.services.markets import name_map_for
        _nm = name_map_for(tickers[:12], "KR")
        ticker_str = ", ".join(f"{_nm.get(t, t)}({t})" for t in tickers[:12])
    else:
        ticker_str = ", ".join(tickers[:12])
    prompt = (
        f"Provide a concise forward-looking investment summary for: {ticker_str}. "
        "Cover per ticker: recent earnings surprises, next quarter guidance, "
        "analyst upgrades/downgrades with target price changes, major catalysts (product launch, "
        "regulatory, M&A), and key risks. Include specific numbers and dates where available. "
        "Focus on information that would change forward return expectations vs historical trends."
        + focus_block(market)
    )
    from backend.services.perplexity import search
    # max_tokens 만 올린다 — 종목 12개의 전망을 담아야 한다. 모델·temperature·
    # timeout·출처 범위는 공유 클라이언트의 뉴스 수집 기본값이 그대로 맞다.
    return search(prompt, market=market, max_tokens=2000, label="Optimizer news")


# ─────────────────────────────────────────────────────────────────────────────
# 4. AI View 생성 (Perplexity) — 전향적 분석
# ─────────────────────────────────────────────────────────────────────────────

def _build_ticker_section(t: str, ps: dict, f: dict, market: str) -> str:
    """종목 한 개의 데이터를 LLM 프롬프트용 텍스트로 변환.

    `market` 에 기본값을 두지 않는다. 예전 시그니처가 시장을 아예 받지 않아
    한국 종목이 `$500000.0B` 로 프롬프트에 실렸다 — CLAUDE.md §1.4 가 인용하는
    그 사고(삼성전자 매출 333조원이 `$333605.94B` 로 실려 규모가 1,300배로
    서술됨)가 이 빌더에서는 고쳐지지 않은 채 남아 있었다. 기본값을 두면
    빠뜨린 호출부가 다시 조용히 달러가 되므로, 빠뜨리면 TypeError 가 나게 둔다.

    통화 포맷은 `report_writer._fmt_amount`/`_fmt_price` 에 위임한다. 같은 규칙을
    파일마다 다시 구현했다가 한 곳만 고쳐지는 것이 이 결함의 원인이었다.

    값이 없으면 그 줄·그 항목을 **적지 않는다.** `'?'` 를 값 자리에 넣으면
    모델이 그걸 수치처럼 인용한다.
    """
    from backend.services.markets import get_market
    from backend.services.report_writer import _fmt_amount, _fmt_price

    cur = get_market(market).currency

    def _amt_b(value) -> Optional[str]:
        """10억 단위로 들어온 값을 원래 크기로 되돌려 통화 포맷에 넘긴다."""
        try:
            return _fmt_amount(float(value) * 1e9, cur)
        except (TypeError, ValueError):
            return None

    head = [t]
    cap = _amt_b(f.get("market_cap_b")) if f.get("market_cap_b") is not None else None
    if cap:
        head.append(f"시가총액 {cap}")
    industry = " — ".join(x for x in (f.get("sector"), f.get("industry")) if x)
    if industry:
        head.append(industry)
    lines = [f"■ {t}  ({' | '.join(head[1:])})" if len(head) > 1 else f"■ {t}"]

    # 가격 모멘텀
    rets = []
    for label, key in [("1M", "ret_1m"), ("3M", "ret_3m"), ("6M", "ret_6m"), ("1Y", "ret_1y")]:
        v = ps.get(key)
        if v is not None:
            rets.append(f"{label}: {v:+.1f}%")
    if rets:
        vol = ps.get("annual_vol_1y", 0)
        hi  = ps.get("vs_52w_high_pct", 0)
        lines.append(f"  가격모멘텀: {', '.join(rets)} | 연변동성: {vol:.1f}% | 52주고점대비: {hi:+.1f}%")

    # 밸류에이션
    val = []
    pe = f.get("pe_forward") or f.get("pe_trailing")
    if pe:       val.append(f"{'Fwd' if f.get('pe_forward') else 'Ttm'} P/E {pe:.1f}x")
    if f.get("peg_ratio"):       val.append(f"PEG {f['peg_ratio']:.2f}x")
    if f.get("pb_ratio"):        val.append(f"P/B {f['pb_ratio']:.1f}x")
    if f.get("ev_ebitda"):       val.append(f"EV/EBITDA {f['ev_ebitda']:.1f}x")
    if f.get("price_to_sales"):  val.append(f"P/S {f['price_to_sales']:.1f}x")
    if val:
        lines.append(f"  밸류에이션: {' | '.join(val)}")

    # 성장·수익성
    growth = []
    if f.get("rev_growth_yoy") is not None:  growth.append(f"매출성장 {f['rev_growth_yoy']:+.1f}%")
    if f.get("earnings_growth") is not None: growth.append(f"이익성장 {f['earnings_growth']:+.1f}%")
    if f.get("roe") is not None:             growth.append(f"ROE {f['roe']:.1f}%")
    if f.get("profit_margin") is not None:   growth.append(f"순이익률 {f['profit_margin']:.1f}%")
    if f.get("ebitda_margin") is not None:   growth.append(f"EBITDA마진 {f['ebitda_margin']:.1f}%")
    if f.get("free_cashflow_b") is not None:
        fcf = _amt_b(f["free_cashflow_b"])
        if fcf:
            growth.append(f"FCF {fcf}")
    if growth:
        lines.append(f"  성장·수익성: {' | '.join(growth)}")

    # 재무 건전성
    fin = []
    if f.get("debt_to_equity") is not None:
        # 단위를 붙이지 않으면 모델이 배수로 읽는다 — AAPL 78.4 는 78.4배가 아니라
        # 78.4%(0.78배)이고 삼성전자 3.9 는 0.039배다. 라벨이 없으면 "극단적
        # 레버리지" 로 서술된다.
        fin.append(f"D/E {f['debt_to_equity']:.1f}%")
    if f.get("current_ratio") is not None:  fin.append(f"유동비율 {f['current_ratio']:.1f}x")
    # 공매도 비율 줄은 없앴다 — FMP 에 공매도 데이터가 없어 미국 종목에서 늘 비고,
    # 한쪽 시장에서만 나오는 지표를 판정 규칙(옛 지침 6번)에 걸지 않기로 했다.
    if f.get("beta") is not None:            fin.append(f"베타 {f['beta']:.2f}")
    if fin:
        lines.append(f"  리스크지표: {' | '.join(fin)}")

    # 애널리스트 컨센서스
    if f.get("analyst_upside_pct") is not None:
        # 예전에는 없는 값을 '?' 로 적었다 — `목표가 $? | 평점 ?/5 | ?명 커버`.
        # 게다가 `f"{'?':.1f}"` 는 ValueError 라, 컨센서스는 있는데 평점만 없는
        # 종목에서 이 줄이 예외를 냈다. 있는 항목만 적는다.
        parts = [f"현재대비 {f['analyst_upside_pct']:+.1f}%"]
        if f.get("analyst_target") is not None:
            parts[0] = f"목표가 {_fmt_price(f['analyst_target'], cur)} ({parts[0]})"
        rating = f.get("analyst_rating_key") or (
            f"평점 {f['analyst_rating_mean']:.1f}/5"
            if f.get("analyst_rating_mean") is not None else None
        )
        if rating:
            parts.append(rating)
        if f.get("analyst_count") is not None:
            # FMP 는 투자의견 건수(AAPL 112건)라 '명' 으로 적으면 커버리지가 부풀려진다.
            if f.get("analyst_count_kind") == "grades":
                parts.append(f"투자의견 {f['analyst_count']}건")
            else:
                parts.append(f"{f['analyst_count']}명 커버")
        lines.append(f"  애널리스트: {' | '.join(parts)}")

    return "\n".join(lines)


def _generate_ai_views(
    tickers: list[str],
    price_stats: dict,
    fundamentals: dict,
    news_ctx: str,
    holding_period_years: float = 1.0,
    market: str = "US",
) -> dict:
    """밸류에이션·성장·애널리스트·모멘텀 종합 → Perplexity → forward-looking AI views.

    Perplexity 를 쓰는 이유: 실시간 웹 검색이 붙어 있어 학습 시점 이후의 실적·가이던스·
    투자의견 변경을 직접 조회할 수 있다. 정량 데이터(가격·펀더멘털)는 우리가 넣어주고,
    최신 정성 정보는 모델이 스스로 찾게 하는 구조.

    반환: `{ticker: view}` — **AI 가 쓸 수 있는 뷰를 준 종목만** 들어 있다
    (`_parse_ai_view`). 빠진 종목을 기본값으로 채우지 않는다. 호출 자체가 실패하면
    `{}`. 여기서 나온 뷰는 공용 캐시에 저장돼 다른 사용자에게도 나간다.
    """
    horizon = (
        f"{int(holding_period_years * 12)}개월"
        if holding_period_years < 1
        else f"{holding_period_years:.0f}년"
    )

    sections = [_build_ticker_section(t, price_stats.get(t, {}),
                                      fundamentals.get(t, {}), market)
                for t in tickers]

    ticker_list = ", ".join(f'"{t}"' for t in tickers)

    prompt = f"""당신은 CFA를 보유한 글로벌 포트폴리오 매니저입니다.
아래 정밀 데이터를 종합해 향후 {horizon} 각 종목의 예상 연간 수익률과 신뢰도를 냉정하게 산출하세요.

━━━ 종목별 정밀 데이터 ━━━
{chr(10).join(sections)}

━━━ 최신 시장 뉴스·애널리스트 전망 ━━━
{news_ctx[:3000] if news_ctx else "뉴스 데이터 없음"}

━━━ 분석 지침 ━━━
1. 역사적 수익률 단순 외삽 절대 금지 — 평균회귀(mean reversion)와 현재 밸류에이션 수준 반드시 반영
2. PEG < 1.0 → 성장 대비 저평가 / PEG > 2.5 → 고평가 리스크 → expected_return 대폭 하향
3. 애널리스트 목표가는 구조적으로 30% 과낙관이므로 그대로 사용 금지. 실제 괴리율의 절반 이하로 할인해 반영
4. 52주 고점 −5% 이내 → 추가 상승 여력 제한, expected_return 하향
5. 베타 > 1.5 → 고위험, macro 불확실성에 취약 → confidence 하향 + expected_return 보수적 조정
6. D/E 높고 금리 상승 환경 → 이자 부담 증가, 하락 위험 반영
7. 이익성장·매출성장 < 0 또는 가이던스 하향 → 반드시 음수 expected_return 부여
8. 뉴스에 실적 서프라이즈·가이던스 변화가 있으면 상향/하향 방향 모두 그대로 반영
9. 고평가(Fwd P/E > 40, P/S > 15) + 성장 둔화 → 음수 expected_return 필수 검토

━━━ 편향 방지 ━━━
- 주식시장 장기 평균 수익률은 연 8~10%. 개별 종목은 이보다 훨씬 낮거나 높을 수 있다.
- 모든 종목이 Bullish/양수라면 근거가 압도적으로 강해야 한다. 그렇지 않으면 하향 조정.
- 데이터가 하락을 시사하는데 양수를 부여하는 것은 분석 오류다.

다음 종목들을 분석해 순수 JSON만 출력하라 (코드블록·설명 없이):
{ticker_list}

출력 스키마 (각 종목에 대해):
{{
  "<ticker>": {{
    "expected_return": <float, -0.50~+0.60, 음수 적극 사용>,
    "confidence": <float, 0.20~0.90>,
    "sentiment": <"Bullish" | "Neutral" | "Bearish">,
    "key_driver": <한국어 1~2문장, 역사적 수익률 단순 반복 금지>
  }}
}}"""

    from backend.services.perplexity import search

    raw = search(
        prompt,
        market=market,
        max_tokens=3000,
        label="Optimizer AI views",
        # 예측용이라 모델·system·temperature·timeout 을 올린다:
        #   sonar-pro  — 뉴스 요약보다 추론이 필요하다
        #   system     — JSON 만 내라는 지시. 이게 없으면 마크다운·각주가 섞인다
        #   0.2        — API 기본값보다 낮춰 예측 편차를 줄인다 (뉴스 수집용
        #                기본값 0.0 을 쓰면 이 경로의 출력이 달라진다)
        #   120s       — 웹 검색이 붙어 뉴스 요약보다 느리다
        model=_PPLX_MODEL,
        system=(
            "You are a CFA-certified portfolio manager with a mandate to provide unbiased, "
            "cold-blooded return forecasts. You do NOT have a bullish bias. "
            "If data signals downside, you assign negative expected returns without hesitation. "
            "Use your web search to verify the latest earnings, guidance and analyst actions. "
            "Output ONLY valid JSON. No markdown, no code blocks, no citations, no explanation."
        ),
        temperature=0.2,
        timeout=120,
    )
    if not raw:
        # 실패 이유는 공유 클라이언트가 이미 로그에 남겼다.
        return {}

    try:
        # Perplexity 는 각주([1] 등)를 붙이는 경우가 있어 JSON 추출 전에 제거
        raw = re.sub(r"\[\d+\]", "", raw.strip())

        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            raw = m.group(0)
        parsed = json.loads(raw)
    except Exception:
        logger.warning("AI 뷰 JSON 파싱 실패 — AI 뷰 없이 진행 (raw 앞부분: %s)",
                       raw[:200], exc_info=True)
        return {}
    if not isinstance(parsed, dict):
        logger.warning("AI 뷰 응답이 JSON 객체가 아니다 (%s) — AI 뷰 없이 진행",
                       type(parsed).__name__)
        return {}

    # 종목마다 따로 판정한다. 예전에는 한 종목의 값 하나(`"expected_return": "N/A"`)
    # 가 `np.clip` 에서 예외를 내 **나머지 종목의 멀쩡한 뷰까지** 전부 버리고
    # 전 종목 대체 뷰로 갔다 (실측: 3종목 중 BBB 의 값 하나 → 3종목 모두 "AI 분석 불가").
    result: dict = {}
    dropped: list[str] = []
    for t in tickers:
        view, why = _parse_ai_view(parsed.get(t))
        if view is None:
            dropped.append(f"{t}: {why}")
            continue
        result[t] = view
    if dropped:
        logger.warning(
            "AI 뷰 %d/%d종목을 쓸 수 없다 — 결과에서 뺀다 (그 종목은 과거수익 대체 "
            "뷰로 최적화하고 공용 캐시에는 넣지 않는다): %s",
            len(dropped), len(tickers), "; ".join(dropped))
    return result


# AI 뷰 값의 허용 구간 — 프롬프트 출력 스키마(-0.50~+0.60 · 0.20~0.90)와 같다.
_VIEW_RETURN_RANGE = (-0.5, 0.6)
_VIEW_CONF_RANGE = (0.20, 0.90)
_VIEW_SENTIMENTS = {"bullish": "Bullish", "neutral": "Neutral", "bearish": "Bearish"}


def _parse_ai_view(v) -> tuple[Optional[dict], Optional[str]]:
    """AI 응답에서 종목 하나의 객체 → `(뷰, None)` 또는 `(None, 이유)`.

    **네 필드가 전부 제대로 와야 뷰다.** 예전에는 빠진 것을 기본값으로 채웠다 —
    종목이 통째로 없으면 `0.0 · 0.5 · "Neutral" · ""`, 필드 하나가 없으면 그
    필드만. AI 가 답하지 않은 자리를 "보합 전망, 신뢰도 50%" 로 위장한 것이다
    (§1.3 (a)). 실측(전, 합성 3종목):

        BBB 를 뺀 응답          → BBB 뷰 0.0 / 0.5 / Neutral / ""
        BBB expected_return 없음 → BBB 뷰 0.0 / 0.4 / Bearish / "B 근거"

    둘째는 key_driver 가 멀쩡해 공용 캐시(`backend.db.ai_view_cache`)의 검사도
    통과한다. 뷰를 그 캐시로 공유하면 다음 초기화까지 **모든 사용자에게** 나가므로,
    위장이 한 사람의 화면에서 끝나지 않게 된다. 뷰가 아니면 호출자가 그 종목에만
    과거수익 대체 뷰를 쓴다 — 그 뷰는 key_driver 로 "AI 분석 불가" 라고 말한다.

    - expected_return · confidence: 숫자(불리언 제외)이고 유한해야 한다. 범위
      밖이면 스키마 구간으로 자른다 (예전과 같다).
    - sentiment: 대소문자만 다른 것은 받는다 ("bullish" → "Bullish"). 그 밖의
      값은 예전처럼 "Neutral" 로 바꾸지 않고 뷰가 아닌 것으로 본다.
    - key_driver: 비지 않은 문자열. 200자로 자른다 (예전과 같다).
    """
    # 이 함수는 예외를 내지 않아야 한다 — 호출자의 종목 루프는 try 밖이라, 한
    # 종목의 이상한 값이 최적화 전체를 죽이면 예전(전 종목 대체 뷰)보다 나빠진다.
    if not isinstance(v, dict):
        return None, "응답에 없음" if v is None else f"객체가 아님 ({type(v).__name__})"
    nums: dict[str, float] = {}
    for k in ("expected_return", "confidence"):
        x = v.get(k)
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            return None, f"{k} 없음 또는 숫자 아님 ({x!r:.40})"
        try:
            f = float(x)                 # JSON 의 거대한 정수는 여기서 OverflowError
        except OverflowError:
            return None, f"{k} 를 float 로 바꿀 수 없다"
        if not math.isfinite(f):
            return None, f"{k} 가 유한하지 않다 ({f!r})"
        nums[k] = f
    sentiment = (_VIEW_SENTIMENTS.get(v["sentiment"].strip().lower())
                 if isinstance(v.get("sentiment"), str) else None)
    if sentiment is None:
        return None, f"sentiment 허용값 아님 ({v.get('sentiment')!r:.40})"
    driver = v.get("key_driver")
    if not isinstance(driver, str) or not driver.strip():
        return None, "key_driver 없음"
    return {
        "expected_return": float(np.clip(nums["expected_return"], *_VIEW_RETURN_RANGE)),
        "confidence":      float(np.clip(nums["confidence"], *_VIEW_CONF_RANGE)),
        "sentiment":       sentiment,
        "key_driver":      driver[:200],
    }, None


# ─────────────────────────────────────────────────────────────────────────────
# 5. PyPortfolioOpt 최적화
# ─────────────────────────────────────────────────────────────────────────────

# 장기 주식 위험프리미엄(연) — Black-Litterman 균형수익률 π = rf + β·ERP 의 ERP.
# 분석 기간의 지수 수익률로 정하지 않는다: 강세장 3년(S&P 연 20%대)을 그대로 쓰면
# 모든 종목의 출발점이 부풀어 NVDA 가 33%, 바구니를 시장으로 보던 예전 방식에선
# 44~66% 였다 (운영자 요청 2026-12-02). 값은 장기 실증·내재 ERP 의 통상 범위다
# (미국 4.5~5.5% · 한국은 국가위험 프리미엄만큼 높게). 바꾸면 화면의 '균형수익률'
# 설명과 함께 고친다.
_EQUITY_RISK_PREMIUM = {"US": 0.050, "KR": 0.055}
_DEFAULT_ERP = 0.050

# Blume 조정 베타 — 0.67·β + 0.33. 표본 베타는 1 쪽으로 회귀한다 (Blume 1975,
# 블룸버그 '조정 베타' 와 같은 식). 짧은 표본의 극단 베타가 그대로 π 로 가지 않게 한다.
_BLUME_WEIGHT = 0.67

# 베타를 지수 대비로 재려면 겹치는 거래일이 이만큼은 있어야 한다.
_MIN_BETA_OVERLAP = 60


def _equilibrium_prior(
    daily_rets: pd.DataFrame,
    tickers: list[str],
    benchmark: "pd.Series | None",
    risk_free_rate: float,
    market: str = "US",
) -> tuple[pd.Series, dict]:
    """Black-Litterman 사전분포 — **기준 지수에 대한 CAPM 균형수익률**
    π_i = rf + β_i(Blume 조정) × ERP(시장별 장기 위험프리미엄).

    BL 의 균형수익률 π = δ·Σ·w_mkt 에서 w_mkt 가 **시장 전체**면 Σ·w_mkt 는 각 종목과
    시장의 공분산이고 δ = ERP/σ²_m 이므로 π − rf = β·ERP 다 — 같은 식을 지수로 바로 잰다.

    예전(2026-11-23 ~ 12-02)에는 사용자가 넣은 2~4종목을 '시장' 으로 보고 그 시총 비중으로
    역산했다. 바구니가 곧 시장이라 큰 종목일수록 자기 자신과의 공분산으로 π 가 커졌고
    (NVDA 44~66%), 같은 종목의 출발점이 함께 담은 종목에 따라 바뀌었다. δ 도 분석 기간의
    지수 수익률로 정해 강세장에서 부풀었다.

    - 베타: 1%/99% 윈저화한 일별 수익으로 지수와 겹치는 날만 (`_MIN_BETA_OVERLAP` 이상).
      지수가 없거나 겹치는 날이 모자라면 **입력 종목의 동일 비중 바구니** 대비로 재고
      `beta_source="basket"` 으로 알린다.
    - 그것도 못 하면(예외) 모든 종목 β=1 — `method="flat_premium"` 으로 알린다.
    """
    erp = float(_EQUITY_RISK_PREMIUM.get(market, _DEFAULT_ERP))
    rets = daily_rets.reindex(columns=tickers)

    beta_source = "benchmark"
    beta_reason: Optional[str] = None
    joined = None
    if benchmark is not None:
        b = benchmark.dropna().pct_change().dropna()
        b = b.clip(lower=b.quantile(0.01), upper=b.quantile(0.99))
        joined = rets.join(b.rename("__mkt__"), how="inner").dropna()
        if len(joined) < _MIN_BETA_OVERLAP:
            beta_reason = "short_overlap"
            joined = None
    else:
        beta_reason = "no_benchmark"
    if joined is None:
        beta_source = "basket"
        joined = rets.dropna().copy()
        joined["__mkt__"] = joined[tickers].mean(axis=1)
        logger.warning("BL 베타를 기준 지수 대신 입력 종목 바구니 대비로 잰다 (%s)", beta_reason)

    m = joined["__mkt__"]
    var_m = float(m.var())
    if not math.isfinite(var_m) or var_m <= 0:
        raise ValueError(f"기준 수익의 분산이 양수가 아니다 ({var_m!r})")
    raw_beta = pd.Series({t: float(joined[t].cov(m)) / var_m for t in tickers}, dtype=float)
    if not np.isfinite(raw_beta.values).all():
        raise ValueError(f"베타에 유한하지 않은 값: {raw_beta.to_dict()}")
    adj_beta = _BLUME_WEIGHT * raw_beta + (1.0 - _BLUME_WEIGHT)
    pi = (risk_free_rate + adj_beta * erp).astype(float)

    info = {
        "method":              "capm",
        "beta_source":         beta_source,
        "beta_reason":         beta_reason,
        "beta_days":           int(len(joined)),
        "betas":               {t: round(float(raw_beta[t]), 3) for t in tickers},
        "adjusted_betas":      {t: round(float(adj_beta[t]), 3) for t in tickers},
        "equity_risk_premium": round(erp, 4),
        "risk_free_rate":      round(float(risk_free_rate), 4),
        "returns":             {t: round(float(pi[t]), 4) for t in tickers},
    }
    return pi, info


def _flat_prior(tickers: list[str], risk_free_rate: float, market: str) -> tuple[pd.Series, dict]:
    """베타를 못 잴 때 — 모든 종목 β=1. 과거 평균으로 내려가지 않는다 (과거 수익을
    쫓는 출발점은 Q-24 의 그 문제다). 무엇을 했는지는 `method` 가 말한다."""
    erp = float(_EQUITY_RISK_PREMIUM.get(market, _DEFAULT_ERP))
    pi = pd.Series(risk_free_rate + erp, index=tickers, dtype=float)
    return pi, {
        "method": "flat_premium", "beta_source": None, "beta_reason": "exception",
        "beta_days": 0, "betas": {}, "adjusted_betas": {},
        "equity_risk_premium": round(erp, 4),
        "risk_free_rate": round(float(risk_free_rate), 4),
        "returns": {t: round(float(pi[t]), 4) for t in tickers},
    }


def _max_return_under_bounds(mu: pd.Series, lb: float, ub: float) -> Optional[float]:
    """비중 범위 [lb, ub]·합 1·공매도 없음에서 낼 수 있는 최대 기대수익.

    선형계획이지만 제약이 상자 + 합 하나라 탐욕법이 정확하다: 모두 lb 에서 시작해
    남은 비중을 기대수익 높은 순으로 ub 까지 채운다. 예전에는 `mu.max()`(한 종목 100%)
    를 상한으로 써서, 상한 70% 아래에선 닿을 수 없는 목표수익을 프론티어 점·목표 카드에
    요청했다 — 그 점은 해가 없어 곡선이 빈칸이 되고 목표 카드가 '실패' 로 떴다.
    """
    n = len(mu)
    if n == 0 or n * lb > 1.0 + 1e-9 or n * ub < 1.0 - 1e-9:
        return None
    w = pd.Series(lb, index=mu.index, dtype=float)
    left = 1.0 - n * lb
    for t in mu.sort_values(ascending=False).index:
        add = min(ub - lb, left)
        w[t] += add
        left -= add
        if left <= 1e-12:
            break
    return float((w * mu).sum())


def _run_pypfopt(
    prices: pd.DataFrame,
    ai_views: dict,
    target_return: float = 0.10,
    risk_free_rate: float = 0.04,
    weight_bounds: tuple[float, float] = (0.0, 1.0),
    benchmark: "pd.Series | None" = None,
    market: str = "US",
) -> dict:
    from pypfopt import EfficientFrontier, expected_returns
    from pypfopt.risk_models import CovarianceShrinkage
    from pypfopt.black_litterman import BlackLittermanModel

    tickers = list(prices.columns)
    n = len(tickers)

    # 종목 수에 따라 weight_bounds 자동 조정 (단일해 문제 방지)
    lb, ub = weight_bounds
    # 종목당 비중 상한 (운영자 결정 2026-11-23). 상관이 높은 두 종목에서 최대 샤프가
    # 한쪽 100% 로 쏠렸다 — 'AI 뷰 반영' 결과가 SK하이닉스 100% / 삼성전자 100%.
    # 요청이 더 느슨해도(기본 [0, 1]) 이 값을 넘지 않는다.
    ub = min(ub, MAX_SINGLE_WEIGHT)
    if n > 0 and n * ub < 1.0 - 1e-6:
        ub = 1.0 / n + 0.05
    if n > 0 and n * lb > 1.0 + 1e-6:
        lb = (1.0 / n) * 0.5
    effective_bounds = (lb, ub)

    # 일별 수익률 (raw — 확장 지표에 사용: MDD 등 실제 극단값 보존)
    daily_rets_raw = prices.pct_change().dropna()

    # 공분산 추정: 1%~99% 윈저화 → Ledoit-Wolf
    # (플래시 크래시·데이터 오류 등 극단 1일 수익이 공분산을 과장하는 문제 제거)
    q_lo = daily_rets_raw.quantile(0.01)
    q_hi = daily_rets_raw.quantile(0.99)
    daily_rets_clean = daily_rets_raw.clip(lower=q_lo, upper=q_hi, axis=1)
    cs = CovarianceShrinkage(daily_rets_clean, returns_data=True, frequency=252)
    S  = cs.ledoit_wolf()

    # 과거 기대수익: 기하평균 — 복리 수익의 과대추정 방지.
    # '위험대비 수익 최대(과거 실적)' 카드(`max_sharpe_hist`)만 이 벡터로 최적화한다.
    # BL 의 사전분포는 더 이상 이것이 아니다 (아래 `_equilibrium_prior`, ISSUES Q-24).
    mu_hist = expected_returns.mean_historical_return(
        prices, frequency=252, compounding=True
    )

    # 벤치마크 일별 수익
    bench_ret: pd.Series | None = None
    if benchmark is not None:
        bench_ret = benchmark.pct_change().dropna()

    # BL 사전분포 — 기준 지수에 대한 CAPM 균형수익률. 베타를 못 재면 모든 종목 β=1
    # (`method="flat_premium"`) — 과거 평균으로 내려가지 않는다.
    try:
        pi, prior_info = _equilibrium_prior(daily_rets_clean, tickers, benchmark,
                                            risk_free_rate, market)
    except Exception:
        logger.warning("균형수익률(베타) 계산 실패 — 모든 종목 β=1 로 둔다", exc_info=True)
        pi, prior_info = _flat_prior(tickers, risk_free_rate, market)

    # AI views → BL posterior
    views_dict = {t: ai_views[t]["expected_return"] for t in tickers if t in ai_views}
    conf_list  = [ai_views.get(t, {}).get("confidence", 0.5) for t in views_dict]

    try:
        bl = BlackLittermanModel(
            S,
            pi=pi,
            absolute_views=views_dict,
            omega="idzorek",
            view_confidences=conf_list,
        )
        ret_bl = bl.bl_returns()
        if not np.isfinite(ret_bl.reindex(tickers).values).all():
            raise ValueError(f"BL 사후수익에 유한하지 않은 값: {ret_bl.to_dict()}")
        posterior_returns = {t: round(float(ret_bl[t]), 4) for t in tickers}
        posterior_source = "black_litterman"
    except Exception as e:
        # 뷰를 못 붙이면 사후분포는 사전분포 그대로다 — BL 에서 뷰가 없을 때의 정의와
        # 같다. 예전에는 여기서 과거 평균으로 갔는데, 그건 AI 뷰가 반영된 값도 균형
        # 수익률도 아니다. 어느 쪽인지는 `posterior_source` 가 말한다.
        ret_bl = pd.Series(pi, index=tickers, dtype=float)
        posterior_returns = {t: round(float(ret_bl[t]), 4) for t in tickers}
        posterior_source = "equilibrium_prior"
        logger.warning("Black-Litterman 실패 — 사후 수익률을 사전분포(%s)로 대체",
                       posterior_source, exc_info=True)

    from backend.services.portfolio_calculator import MIN_VOL_FOR_RATIO

    S_t = S.reindex(index=tickers, columns=tickers)

    def _perf(weights: dict, mu: pd.Series) -> tuple[float, float, Optional[float]]:
        """**표시되는(반올림된) 비중**으로 기대수익·변동성·기대 샤프를 잰다.

        모든 카드가 같은 μ(BL 사후)·같은 Σ 로 잰다 (운영자 요청 2026-12-02). 예전에는
        '위험대비 수익 최대' 카드만 과거 평균으로 쟀고, 카드마다 솔버의 반올림 전
        비중으로 쟀다 — 비중이 똑같이 70/30 인 두 카드의 기대수익이 26.5% / 19.4% 로
        달랐다. 같은 비중이면 같은 숫자여야 비교가 된다.
        """
        wv = np.array([float(weights.get(t, 0.0)) for t in tickers])
        mv = np.array([float(mu.get(t, 0.0)) for t in tickers])
        r = float(wv @ mv)
        v = float(np.sqrt(max(float(wv @ S_t.values @ wv), 0.0)))
        sh = (r - risk_free_rate) / v if v > MIN_VOL_FOR_RATIO else None
        return r, v, sh

    def _clean(w: dict) -> dict[str, float]:
        """미미한 비중을 버리고 재정규화. 각 값을 4자리로 반올림하면 합이 1에서
        미세하게 벗어나므로(예: 1.0001), 잔차를 최대 비중 종목에 흡수시켜
        표시되는 비중의 합이 정확히 1이 되도록 한다."""
        raw = {t: float(wt) for t, wt in w.items() if wt > 1e-4}
        total = sum(raw.values())
        weights: dict[str, float] = {}
        if total > 0:
            weights = {t: round(wt / total, 4) for t, wt in raw.items()}
            residual = round(1.0 - sum(weights.values()), 4)
            if abs(residual) >= 1e-4:
                top = max(weights, key=weights.get)
                weights[top] = round(weights[top] + residual, 4)
        return weights

    def _solve(mu: pd.Series, cov: pd.DataFrame, method: str,
               target: float | None = None) -> dict:
        ef = EfficientFrontier(mu, cov, weight_bounds=effective_bounds)
        if method == "max_sharpe":
            ef.max_sharpe(risk_free_rate=risk_free_rate)
        elif method == "min_volatility":
            ef.min_volatility()
        elif method == "efficient_return":
            ef.efficient_return(target)
        else:
            raise ValueError(method)
        return dict(ef.clean_weights())

    def _max_sharpe_by_scan(mu: pd.Series, cov: pd.DataFrame) -> tuple[Optional[dict], str]:
        """`max_sharpe` 가 수치적으로 실패할 때 — 효율적 투자선을 직접 훑어 샤프 최대점을 고른다.

        pypfopt 의 최대 샤프는 변수 치환(Cornuejols–Tütüncü)으로 푸는데, 무위험이자율을
        넘는 조합의 초과수익이 아주 작으면(예: 한 종목만 rf + 0.5%p) 솔버가 `user_limit`
        으로 멈춘다 (실측 2026-12-02, 한국 5종목 · AI 뷰 약세). 그러면 그 카드가 통째로
        '최적화 실패' 였다. 최소분산 ~ 상한 아래 최대수익 구간의 효율적 포트폴리오 중
        샤프가 가장 큰 것을 쓴다 — 같은 문제의 답을 격자로 구한 것이다.

        rf 를 넘는 조합이 **하나도 없으면** 샤프 최대화는 정의되지 않는다(음수 샤프를
        키우려면 위험을 늘려야 한다 — 거꾸로 된 답). 그때는 최소 위험 비중을 쓰고
        `"no_excess_return"` 으로 알린다.
        """
        mv = _solve(mu, cov, "min_volatility")
        r_lo_ = float(sum(mv.get(t, 0.0) * float(mu[t]) for t in tickers))
        r_hi_ = _max_return_under_bounds(mu.reindex(tickers), *effective_bounds)
        best: tuple[float, Optional[dict]] = (-math.inf, None)
        if r_hi_ is not None and r_hi_ > r_lo_ + 1e-4:
            for tr in np.linspace(r_lo_, r_hi_ - 1e-4, 41):
                if tr <= risk_free_rate:
                    continue
                try:
                    w = _solve(mu, cov, "efficient_return", float(tr))
                except Exception:
                    continue
                r, v, sh = _perf(w, mu)
                if sh is not None and r > risk_free_rate and sh > best[0]:
                    best = (sh, w)
        if best[1] is not None:
            return best[1], "frontier_scan"
        return mv, "no_excess_return"

    def _opt(mu: pd.Series, cov: pd.DataFrame, method: str, target: float | None = None) -> dict | None:
        if method == "efficient_return" and target is None:
            return None
        note: Optional[str] = None
        try:
            try:
                w = _solve(mu, cov, method, target)
            except Exception:
                if method != "max_sharpe":
                    raise
                logger.warning("최대 샤프 솔버 실패 — 효율적 투자선을 훑어 대신 구한다",
                               exc_info=True)
                w, note = _max_sharpe_by_scan(mu, cov)
            if method == "max_sharpe" and note is None:
                # 솔버가 **오류 없이** 무위험이자율 이하의 답을 줄 때가 있다 — 한 종목만 rf 를
                # 넘는데 상한(70%) 때문에 어떤 조합도 rf 를 못 넘으면 변수 치환 문제가 사실상
                # 풀리지 않는데, 최소분산 근처의 비중을 돌려줬다 (실측 2026-12-02, 삼성전자·
                # 현대차 · 국고채 3년 3.69%). 그 답은 최대 샤프가 아니다 — 훑기로 다시 판정한다.
                r_chk = float(sum(float(w.get(t, 0.0)) * float(mu[t]) for t in tickers))
                if r_chk <= risk_free_rate + 1e-6:
                    logger.warning("최대 샤프 솔버의 답이 무위험이자율 이하다 (%.4f ≤ %.4f) — "
                                   "효율적 투자선을 훑어 다시 판정한다", r_chk, risk_free_rate)
                    w, note = _max_sharpe_by_scan(mu, cov)
            if note == "no_excess_return":
                logger.warning("무위험이자율(%.2f%%)을 넘는 기대수익 조합이 없다 — "
                               "최소 위험 비중으로 대신한다", risk_free_rate * 100)

            weights = _clean(w)
            if not weights:
                return None
            r, v, sh = _perf(weights, ret_bl)
            out = {
                "weights":         weights,
                "expected_return": round(r, 4),
                "volatility":      round(v, 4),
                "sharpe_ratio":    round(sh, 4) if sh is not None else None,
            }
            if sh is None:
                out["sharpe_reason"] = "no_volatility"
            if note is not None:
                # 화면이 '최소 위험으로 대신했다' 를 말할 근거. frontier_scan 은 같은 답을
                # 다른 방법으로 구한 것이라 화면에 따로 말하지 않는다.
                out["solver_note"] = note
            return out
        except Exception:
            logger.warning("최적화 실패 (%s) — 그 조합은 결과에서 빠진다", method,
                           exc_info=True)
            return None

    def _attach_ext(result: dict | None) -> dict | None:
        """최적화 결과에 확장 리스크 지표를 인플레이스로 추가."""
        if result is None:
            return None
        ext = _compute_extended_metrics(
            result["weights"], daily_rets_raw, risk_free_rate, bench_ret
        )
        result.update(ext)
        return result

    def _opt_hrp(mu: pd.Series) -> dict | None:
        """HRP (Hierarchical Risk Parity) — 헤지 방어 배분.

        López de Prado 의 계층적 리스크 패리티. 마코위츠 계열이 공분산 **역행렬**을
        요구해 추정오차에 극도로 민감한 반면(종목 수가 늘수록 불안정), HRP 는 역행렬을
        쓰지 않는다.

        ① 상관계수를 거리로 변환해 계층적 클러스터링 → 성격이 비슷한 자산을 묶고
        ② 재귀적 이분할로 클러스터 **간** 리스크 패리티 배분 → 클러스터 **내** 재배분

        효과: 상관관계 높은 자산군(예: 기술주 다수)에 비중이 쏠리지 않고, 성격이
        다른 자산군(헤지 역할)에 자동으로 배분이 돌아간다. min_volatility 가 소수
        저변동 종목에 극단적으로 몰리던 문제를 구조적으로 해소한다.
        """
        try:
            # 공분산은 다른 카드와 동일한 Ledoit-Wolf 축소 추정치(S)를 쓰고,
            # 상관은 윈저화된 수익률에서 계산한다.
            corr = daily_rets_clean.corr().reindex(index=tickers, columns=tickers)
            w = hrp_weights(S.reindex(index=tickers, columns=tickers), corr)

            raw = {t: float(x) for t, x in w.items() if x > 1e-4}
            total = sum(raw.values())
            if total <= 0:
                return None
            # HRP 도 같은 상한을 지킨다 — 다른 카드와 기준이 다르면 비교가 안 된다.
            capped = cap_weights({t: x / total for t, x in raw.items()}, effective_bounds[1])
            weights = {t: round(x, 4) for t, x in capped.items() if x > 1e-4}
            residual = round(1.0 - sum(weights.values()), 4)
            if abs(residual) >= 1e-4:
                top = max(weights, key=weights.get)
                weights[top] = round(weights[top] + residual, 4)

            # 성과 지표는 다른 카드와 동일 기준(BL 사후 mu + 동일 공분산)으로 계산해
            # 카드 간 비교가 성립하도록 한다. HRPOpt.portfolio_performance 는
            # 자체 수익률 평균을 쓰므로 잣대가 달라진다.
            # 변동성이 0 이면 샤프가 **정의되지 않는다**(무한) — None. `0.0` 은 화면에서
            # "위험조정수익 없음" = 최악으로 읽힌다 (sortino·calmar 와 같은 규약).
            exp_ret, vol, sharpe = _perf(weights, mu)

            return {
                "weights":         weights,
                "expected_return": round(exp_ret, 4),
                "volatility":      round(vol, 4),
                "sharpe_ratio":    round(sharpe, 4) if sharpe is not None else None,
                "sharpe_reason":   None if sharpe is not None else "no_volatility",
            }
        except Exception as ex:
            logger.warning("HRP 최적화 실패 — 그 조합은 결과에서 빠진다",
                           exc_info=True)
            return None

    # ── Step 1: max_sharpe 두 가지 ───────────────────────────────────────────
    bl_max_sharpe = _attach_ext(_opt(ret_bl,   S, "max_sharpe"))
    # 비중은 과거 평균으로 정하고, 카드의 기대수익은 다른 카드와 같은 잣대(BL 사후)로 잰다.
    # 과거 평균으로 잰 값은 `*_hist` 로 따로 싣는다 — 화면이 '과거 기준' 으로 덧붙인다.
    hist_sharpe   = _attach_ext(_opt(mu_hist,  S, "max_sharpe"))
    if hist_sharpe is not None:
        r_h, _v, sh_h = _perf(hist_sharpe["weights"], mu_hist)
        hist_sharpe["expected_return_hist"] = round(r_h, 4)
        hist_sharpe["sharpe_ratio_hist"] = round(sh_h, 4) if sh_h is not None else None

    # ── Step 2: HRP (헤지 방어) ───────────────────────────────────────────────
    # 기존 min_volatility 를 대체. 상관 클러스터 기반 배분이라 특정 종목 쏠림이 없고
    # 성격이 다른 자산군에 자동으로 비중이 돌아간다(자연 헤지).
    hrp = _attach_ext(_opt_hrp(ret_bl))

    # 프론티어 기준점은 여전히 최소분산 지점이어야 한다 (곡선의 좌측 꼭짓점).
    # HRP 는 프론티어 위의 점이 아니므로 별도로 계산한다.
    _mv = _opt(ret_bl, S, "min_volatility")
    r_mv = float(_mv["expected_return"]) if _mv else float(ret_bl.min())

    # ── Step 3: efficient_return (목표 수익률) ─────────────────────────────────
    # 닿을 수 있는 최대수익은 **비중 상한 아래에서** 구한다 (`_max_return_under_bounds`).
    r_max_cap = _max_return_under_bounds(ret_bl.reindex(tickers), *effective_bounds)
    r_max = r_max_cap if r_max_cap is not None else float(ret_bl.max())
    r_hi  = r_max - 1e-3
    r_lo  = r_mv  + 5e-3
    if r_lo >= r_hi:
        r_lo = r_hi = (r_mv + r_max) / 2

    effective_target = float(np.clip(target_return, r_lo, r_hi))
    tgt_ret = _attach_ext(_opt(ret_bl, S, "efficient_return", effective_target))

    # ── Step 4: 효율적 프론티어 (30개 점 + 최소분산 꼭짓점) ──────────────────
    #
    # 곡선이 짧아지는 길이 **셋**이고 예전에는 하나만 로그에 남았다:
    #   ① 루프가 예외로 죽는다              → except 가 로그를 남겼다
    #   ② 어떤 목표수익에서 해가 없다        → `if pt:` 가 조용히 건너뛴다
    #   ③ 최소분산~최대수익 구간이 없다      → 루프가 아예 안 돈다 (꼭짓점 1점)
    #
    # 셋 다 **절반짜리 곡선이 화면에서 전체 효율적 프론티어로 그려지는** 결과가
    # 되고, 응답만 보면 짧아진 것이 데이터 한계인지 계산 실패인지 구별되지
    # 않는다. 위장하는 값이 0 이 아니라 **그럴듯한 곡선**이라 의심을 안 받는다.
    # 로그는 사후 추적용이고, 화면이 "일부 구간만 계산됨" 을 말하려면 응답이
    # 그 사실을 들고 있어야 한다 — `posterior_source` 와 같은 방식으로 싣는다.
    FRONTIER_POINTS = 30
    frontier: list[dict] = []
    frontier_requested = (1 if _mv else 0)
    frontier_reason: str | None = None
    try:
        if _mv:
            frontier.append({"return": _mv["expected_return"], "volatility": _mv["volatility"]})
        if r_hi > r_mv + 1e-3:
            frontier_requested += FRONTIER_POINTS
            gaps = 0
            for tr in np.linspace(r_mv + 1e-3, r_hi, FRONTIER_POINTS):
                pt = _opt(ret_bl, S, "efficient_return", tr)
                if pt:
                    frontier.append({"return": pt["expected_return"], "volatility": pt["volatility"]})
                else:
                    gaps += 1
            if gaps:
                # `_opt` 가 점마다 로그를 남기지만, **곡선이 짧아졌다는 사실**은
                # 아무도 세지 않았다. 여기서 세서 응답에 싣는다.
                frontier_reason = "solver_gaps"
                logger.warning("효율적 프론티어 %d/%d 점에서 해를 찾지 못했다 — "
                               "곡선이 그만큼 짧아진다", gaps, FRONTIER_POINTS)
        elif _mv:
            # 최소분산 지점과 최대수익 지점이 사실상 같다 — 그릴 곡선이 없다.
            # 실패가 아니라 입력의 성질이므로 이유를 구별해 싣는다.
            frontier_reason = "no_return_span"
    except Exception:
        # 루프 중간에 죽으면 그때까지 쌓인 점이 남는다. 지우지 않는다 — 점
        # 몇 개라도 있는 것이 없는 것보다 낫다. 대신 절단 사실을 응답에 싣는다.
        frontier_reason = "exception"
        logger.warning("효율적 프론티어 생성 실패 — %d/%d개 점까지만 만들어졌다 "
                       "(곡선이 잘린 채 그려진다)", len(frontier),
                       frontier_requested, exc_info=True)

    # 상관관계
    corr = daily_rets_raw.corr()

    return {
        "optimizations": {
            "black_litterman": bl_max_sharpe,
            "max_sharpe_hist": hist_sharpe,
            "hrp":             hrp,
            "target_return":   tgt_ret,
        },
        "effective_target_return": round(effective_target, 4),
        # 네 방식이 같은 비중으로 모였고 그 비중이 종목당 상한에 걸렸는가 — 화면이 '왜 같은지'
        # 를 말할 근거 (`_cap_notice`). 같은 비중 자체는 오류가 아니다: 한 종목이 모든 기준에서
        # 우세하면 방식마다 그 종목을 최대한 담으려다 같은 상한에서 멈춘다.
        "cap_check": _cap_check(
            {"black_litterman": bl_max_sharpe, "max_sharpe_hist": hist_sharpe,
             "hrp": hrp, "target_return": tgt_ret},
            effective_bounds[1]),
        # 실제로 적용한 종목당 비중 범위 — 화면이 "종목당 최대 70%" 를 말할 근거.
        "weight_bounds": [round(effective_bounds[0], 4), round(effective_bounds[1], 4)],
        "posterior_returns": posterior_returns,
        # 어느 수익률 벡터로 만든 값인지 응답이 말한다. BL 이 실패하면
        # `posterior_returns` 가 과거 평균으로 바뀌는데 이름은 그대로였다.
        "posterior_source": posterior_source,
        # BL 의 출발점 — CAPM 균형수익률(지수 대비 베타 · 장기 위험프리미엄)인지, 베타를
        # 무엇 대비로 쟀는지. 화면이 '사후수익' 옆에 사전분포를 같이 보여 줘야 AI 뷰가
        # 얼마나 움직였는지 읽힌다 (ISSUES Q-24).
        "prior": prior_info,
        # `max_sharpe_hist` 는 사후 수익률이 아니라 **과거 평균**으로 최적화한다.
        # 그 벡터가 응답에 없어서 그 모드의 `expected_return` 을 응답 안의
        # 어떤 값으로도 재현할 수 없었다 (실측 차이 15.1pp). 함께 싣는다.
        "historical_returns": {t: round(float(mu_hist.get(t, 0.0)), 4) for t in tickers},
        # 카드별 `realized_*`·sortino·calmar·mdd·beta·cvar 를 계산한 일별 수익 구간.
        "realized_window": _realized_window(daily_rets_raw),
        "frontier":   frontier,
        # 곡선이 요청한 만큼 만들어졌는가. `frontier` 만 보면 짧은 곡선과
        # 온전한 곡선이 구별되지 않는다 — 화면은 둘 다 '효율적 프론티어' 로
        # 그린다. 이유 코드는 `no_return_span`(구간이 없다) ·
        # `solver_gaps`(일부 점에 해가 없다) · `exception`(중간에 죽었다).
        "frontier_complete":  frontier_reason is None,
        "frontier_points":    len(frontier),
        "frontier_requested": frontier_requested,
        "frontier_reason":    frontier_reason,
        "correlation": {
            "tickers": list(corr.index),
            "matrix":  [[round(float(v), 3) for v in row] for row in corr.values],
        },
    }


# ─────────────────────────────────────────────────────────────────────────────
# 사용자에게 보내는 문장 — 종목은 사람이 읽는 이름으로 (ISSUES Q-25)
# ─────────────────────────────────────────────────────────────────────────────

# Ledoit-Wolf 공분산·연환산이 의미를 가지는 최소 관측 수 (거래일).
_MIN_PRICE_ROWS = 60


def _display_names(tickers: list[str], market: str) -> list[str]:
    """화면 문장용 종목 표기. 한국은 '삼성전자' 처럼 이름 — 코드(005930.KS)만 보면
    무슨 회사인지 알 수 없다. 이름을 못 구하면 코드를 그대로 쓴다 (빈칸보다 낫다)."""
    if not tickers:
        return []
    names: dict = {}
    if market == "KR":
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(tickers, "KR") or {}
        except Exception:
            logger.warning("종목명 조회 실패 — 문장에 코드를 그대로 쓴다 (%s)", tickers,
                           exc_info=True)
    return [str(names.get(t) or t) for t in tickers]


def _insufficient_data_sentence(valid: list[str], short: list[str], market: str) -> str:
    """시세가 모자라 최적화할 수 없을 때의 사용자 문장.

    예전에는 `충분한 데이터를 가진 종목이 2개 미만입니다 (유효: ['AAPL'])` — 파이썬
    리스트 표기가 화면에 그대로 나갔고, 무엇이 모자란지(어느 종목이 빠졌는지)는
    말하지 않았다. 라우터(`routers/optimizer._OPTIMIZE_USER_REASONS`)가 이 문장의
    앞부분으로 사용자 문장임을 판정한다 — 앞부분을 바꾸면 거기도 같이 고친다.
    """
    head = (f"최적화하려면 시세가 {_MIN_PRICE_ROWS}거래일 이상 있는 종목이 "
            f"2개 이상 필요합니다.")
    parts = [head]
    if short:
        parts.append(f"시세가 부족한 종목: {', '.join(_display_names(short, market))}.")
    if valid:
        parts.append(f"사용할 수 있는 종목: {', '.join(_display_names(valid, market))}.")
    else:
        parts.append("사용할 수 있는 종목이 없습니다.")
    parts.append("상장한 지 오래된 종목을 추가해 다시 시도해 주세요.")
    return " ".join(parts)


def _same_weights(a: dict, b: dict, tol: float = 0.005) -> bool:
    """두 비중이 같은가 — 종목마다 차이가 `tol`(0.5%p) 이하. 화면의 lib/optimizerWeights.sameWeights 와 같은 기준."""
    keys = set(a) | set(b)
    return all(abs(float(a.get(k, 0.0)) - float(b.get(k, 0.0))) <= tol for k in keys)


def _cap_check(cards: dict, cap: float) -> Optional[dict]:
    """결과가 나온 모든 카드의 비중이 같고, 그 비중의 최대 종목이 상한에 닿았으면 그 사실.

    아니면 None. 카드가 둘 미만이면 판정하지 않는다 (비교할 것이 없다).
    """
    ws = [c["weights"] for c in cards.values() if c and c.get("weights")]
    if len(ws) < 2 or cap >= 1.0:
        return None
    first = ws[0]
    if not all(_same_weights(first, w) for w in ws[1:]):
        return None
    top = max(first, key=lambda t: float(first[t]))
    if float(first[top]) < cap - 1e-3:
        return None
    return {"dominant": top, "cap": round(float(cap), 4), "cards": len(ws)}


def _cap_notice(check: Optional[dict], n_tickers: int, market: str) -> Optional[str]:
    """`_cap_check` 결과를 화면에 그대로 그릴 문장으로. 해당 없으면 None."""
    if not check:
        return None
    from backend.services.korean_text import josa
    name = _display_names([check["dominant"]], market)[0]
    cap_pct = round(check["cap"] * 100)
    head = (f"두 종목 중 {josa(name, '이가')}" if n_tickers == 2 else josa(name, '이가'))
    tail = ("종목을 3개 이상 넣으면 방식별 차이를 볼 수 있어요." if n_tickers == 2
            else "성격이 다른 종목을 더 넣으면 방식별 차이를 볼 수 있어요.")
    return (f"{head} 모든 기준에서 우세해 네 방식이 모두 종목당 상한({cap_pct}%)에 걸렸습니다 — "
            f"{tail}")


def _prior_notes(prior: dict, bench_label: str, market: str) -> list[str]:
    """사전분포가 표준(기준 지수 대비 베타)에서 벗어난 이유 — 화면에 그대로 그린다.

    표준대로 계산됐으면 빈 목록이다. 문장으로 싣는 이유: 사용자가 결과를 읽는 데
    필요한 것은 '무엇이 달랐고 결과에 무슨 뜻인가' 이고, 이유 코드는 표시 계층이
    해석해야 하는데 그 해석이 화면마다 갈렸던 적이 있다 (`beta_reason`).

    문장은 결과를 읽는 데 필요한 뜻만 담는다 — 계산식(무위험이자율 + 위험프리미엄,
    동일 비중 바구니 대비 베타 등)은 적지 않는다 (운영자 요청 2026-12-02).
    """
    notes: list[str] = []
    if prior.get("method") == "flat_premium":
        notes.append("베타를 계산하지 못해 모든 종목의 균형수익률을 같은 값으로 두었습니다.")
        return notes
    if prior.get("beta_source") == "basket":
        why = (f"{bench_label} 시세가 없어" if prior.get("beta_reason") == "no_benchmark"
               else f"{bench_label} 시세와 겹치는 거래일이 모자라")
        notes.append(f"{why} 균형수익률을 지수 대신 입력한 종목 묶음과 비교해 잡았습니다 — "
                     "함께 넣은 종목에 따라 값이 달라질 수 있습니다.")
    return notes


# 무위험이자율을 출처에서 못 받았을 때의 대체값 (연). 쓰면 응답의
# `risk_free.source` 가 "fallback" 이라고 말하고 화면이 그 사실을 보여 준다.
_KR_RF_FALLBACK = 0.030
_US_RF_FALLBACK = 0.040


def _us_treasury_3y() -> Optional[dict]:
    """미 국채 3년 금리 `{"y3": %, "as_of": "YYYY-MM-DD", "src": "FMP"|"FRED"}` — 못 받으면 None.

    FMP `treasury-rates`(시세의 ^TNX 류와 같은 출처) → FRED DGS3 순. 공용 캐시 1시간
    (인스턴스마다 따로 받지 않는다, §3). 실패는 2분만 기억한다.
    """
    from datetime import date, datetime, timedelta
    from backend.services import shared_cache

    def _fetch() -> Optional[dict]:
        from backend.services import fmp
        if fmp.enabled():
            try:
                df = fmp.treasury_rates(date.today() - timedelta(days=14))
                s = df["year3"].dropna() if "year3" in df else pd.Series(dtype=float)
                if len(s):
                    return {"y3": float(s.iloc[-1]), "as_of": s.index[-1].date().isoformat(),
                            "src": "FMP"}
                logger.warning("FMP 미 국채 금리에 3년물이 없다 — FRED 로 받는다")
            except Exception:
                logger.warning("FMP 미 국채 금리 조회 실패 — FRED 로 받는다", exc_info=True)
        try:
            import pandas_datareader.data as web
            df = web.DataReader(["DGS3"], "fred", datetime.now() - timedelta(days=30))
            s = df["DGS3"].dropna()
            if len(s):
                return {"y3": float(s.iloc[-1]), "as_of": s.index[-1].date().isoformat(),
                        "src": "FRED"}
        except Exception:
            logger.warning("FRED 미 국채 3년(DGS3) 조회 실패", exc_info=True)
        return None

    return shared_cache.get_or_fetch("us_treasury:v1:US", _fetch, ttl=3600, neg_ttl=120,
                                     label="미 국채 3년")


def _risk_free_for(market: str, requested: float) -> tuple[float, dict]:
    """시장의 무위험이자율 (연, 비율) 과 그 출처.

    두 시장 모두 **국채 3년** 금리다 (운영자 요청 2026-12-02 — 예전에는 화면이 4% 를
    고정으로 보냈다). 같은 만기라 두 시장의 샤프가 같은 잣대다.
      · 미국: 미 국채 3년 (FMP → FRED DGS3). 못 받으면 `_US_RF_FALLBACK`.
      · 한국: 국고채 3년 (ECOS, 매크로 화면과 같은 값). 못 받으면 기준금리 →
        `_KR_RF_FALLBACK`.
    어느 쪽인지 `source` 가 말한다 (§2.3). `requested` 는 정해진 시장이 아닐 때만 쓴다.
    """
    if market == "US":
        hit = None
        try:
            hit = _us_treasury_3y()
        except Exception:
            logger.warning("미 국채 3년 조회 실패 — 무위험이자율 대체값을 쓴다", exc_info=True)
        try:
            f = float(hit["y3"]) / 100.0 if isinstance(hit, dict) else None
        except (TypeError, ValueError, KeyError):
            f = None
        if f is not None and math.isfinite(f) and 0.0 <= f < 0.2:
            return f, {"rate": round(f, 4), "source": "y3", "label": "미 국채 3년",
                       "as_of": hit.get("as_of")}
        logger.warning("미 국채 3년을 못 받았다 — 무위험이자율 %.2f%% 대체값",
                       _US_RF_FALLBACK * 100)
        return _US_RF_FALLBACK, {"rate": _US_RF_FALLBACK, "source": "fallback",
                                 "label": "대체값", "as_of": None}
    if market != "KR":
        return float(requested), {"rate": round(float(requested), 4), "source": "request",
                                  "label": "무위험이자율", "as_of": None}
    macro: dict = {}
    try:
        from backend.services.korea_macro import get_korea_macro
        macro = get_korea_macro() or {}
    except Exception:
        logger.warning("한국 금리 조회 실패 — 무위험이자율 대체값을 쓴다", exc_info=True)
    as_of = macro.get("as_of") or {}
    for key, label in (("y3", "국고채 3년"), ("base_rate", "한국은행 기준금리")):
        v = macro.get(key)
        try:
            f = float(v) / 100.0 if v is not None else None
        except (TypeError, ValueError):
            f = None
        if f is not None and math.isfinite(f) and 0.0 <= f < 0.2:
            return f, {"rate": round(f, 4), "source": key, "label": label,
                       "as_of": as_of.get(key)}
    logger.warning("한국 국고채 3년·기준금리를 모두 못 받았다 — 무위험이자율 %.2f%% 대체값",
                   _KR_RF_FALLBACK * 100)
    return _KR_RF_FALLBACK, {"rate": _KR_RF_FALLBACK, "source": "fallback",
                             "label": "대체값", "as_of": None}


# ─────────────────────────────────────────────────────────────────────────────
# Public entry point
# ─────────────────────────────────────────────────────────────────────────────

def run_ai_optimization(
    tickers:              list[str],
    period:               str   = "1y",
    target_return:        float = 0.10,
    risk_free_rate:       float = 0.04,
    holding_period_years: float = 1.0,
    weight_bounds:        tuple[float, float] = (0.0, 1.0),
    on_stage=None,  # Optional[Callable[[int, str], None]]
    market:               str   = "US",
) -> dict:
    """
    Full pipeline — 모든 IO 병렬:
      저장된 AI 뷰 조회(ai_view_cache)
      → prices(시세 DB) ‖ news(perplexity, 저장된 뷰가 없는 종목만)
        ‖ fundamentals(미국 FMP · 그 밖 yfinance, 저장된 뷰가 없는 종목만) ‖ benchmark(시세 DB)
      → AI views(perplexity, 저장된 뷰가 없는 종목만) → BL + EfficientFrontier → result

    AI 뷰는 (시장, 투자기간, 종목) 단위로 공유된다 — 이번 주기(다음 '장 마감 +
    30분' 까지)에 누군가 분석한 종목은 AI 에게 다시 묻지 않는다. Black-Litterman
    사후수익은 공유하지 않는다: AI 호출이 아니라 **바구니 전체의** 공분산으로
    계산하는 값이라, 같은 종목이라도 함께 담긴 종목에 따라 달라진다.
    """
    def _notify(n: int, text: str) -> None:
        try:
            if on_stage:
                on_stage(n, text)
        except Exception:
            # 진행 알림 실패가 최적화를 막을 이유는 없다. 다만 콜백이 깨져
            # 있으면 단계마다 터지므로 warning 은 소음이 된다 — debug 로 둔다.
            logger.debug("진행 알림 실패 (단계 %d) — 최적화는 계속한다", n,
                         exc_info=True)

    # 같은 종목이 두 번 오면 공분산이 특이행렬이 되고 비중이 두 칸으로 갈린다. 라우터가
    # 이미 걸러 400 을 내지만(ISSUES Q-25), 이 함수만 부르는 경로도 같은 규칙을 지난다.
    tickers = list(dict.fromkeys(t.strip().upper() for t in tickers if t and t.strip()))

    # 무위험이자율 — 두 시장 모두 국채 3년 (요청 값은 화면이 보내는 고정 4% 다).
    # 최적화(⑤)에서야 쓰므로 **뒤 단계와 겹쳐** 받는다. 예전에는 맨 앞에서 기다려, 차가운
    # 인스턴스에서는 금리 조회(공용 캐시 DB, 없으면 FMP·FRED / ECOS)가 통째로 AI 뷰 조회·가격 수집
    # 앞에 붙었다 (로컬 실측 미국 첫 호출 3.3초, 캐시 DB 적중 0.3초). 값은 같다 — 같은 함수이고,
    # 그 안에서 실패는 대체값 + `source` 로 끝나 예외가 올라오지 않는다.
    _rf_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="opt-rf")
    f_risk_free = _rf_pool.submit(_risk_free_for, market, risk_free_rate)
    _rf_pool.shutdown(wait=False)       # 이 한 건만 돌고 끝난다 — 결과는 ⑤ 앞에서 받는다

    # ① 투자기간 기반 데이터 기간 자동 선택 (user 입력 period 무시)
    auto_period = _select_data_period(holding_period_years)

    # ② 저장된 AI 뷰 — **뉴스 수집보다 먼저** 본다.
    #
    # 뉴스(Perplexity)는 AI 뷰 프롬프트에만 들어간다. 요청한 종목이 전부 이번
    # 주기에 누군가 분석해 둔 종목이면 뉴스도 AI 도 부를 이유가 없는데, 뉴스는
    # 가격과 병렬로 먼저 떠나므로 캐시를 그 **앞에서** 봐야 건너뛸 수 있다.
    # 요청 종목 기준으로 본다 — 가격이 모자라 `valid` 에서 빠지는 종목의 뷰는
    # 아래에서 안 쓰면 된다. 조회가 실패하면 `{}` + 경고라 예전 경로를 그대로 탄다.
    from backend.db.ai_view_cache import get_ai_views, save_ai_views
    stored = get_ai_views(market, holding_period_years, tickers)

    def _stored_view(t: str) -> Optional[dict]:
        return stored.get(t.strip().upper())    # 캐시의 키는 대문자 티커다

    news_tickers = [t for t in tickers if _stored_view(t) is None]
    n_stored = len(tickers) - len(news_tickers)

    # ③ 병렬 IO (가격·뉴스·펀더멘털·벤치마크 동시 수집)
    if not news_tickers:
        _notify(1, f"가격·펀더멘털 병렬 수집 중... (데이터기간: {auto_period} · "
                   f"저장된 AI 뷰 {n_stored}종목 — 뉴스 수집 생략)")
    elif n_stored:
        _notify(1, f"가격·뉴스·펀더멘털 병렬 수집 중... (데이터기간: {auto_period} · "
                   f"저장된 AI 뷰 {n_stored}종목)")
    else:
        _notify(1, f"가격·뉴스·펀더멘털 병렬 수집 중... (데이터기간: {auto_period})")

    def _get_prices():
        return _fetch_prices(tickers, period=auto_period)

    def _get_news():
        # 저장된 뷰가 없는 종목만 — 뉴스는 그 종목들의 뷰 프롬프트에만 실린다.
        # 요청 전체로 받으면 이미 분석된 종목이 12종목 한도와 프롬프트의 뉴스
        # 3000자를 나눠 먹는다.
        return _fetch_news(news_tickers, market)

    def _get_fundamentals():
        # 펀더멘털은 AI 뷰 프롬프트에만 들어간다 (`_generate_ai_views`). 저장된 뷰가
        # 있는 종목은 AI 에게 다시 묻지 않으므로 그 종목의 펀더멘털은 쓰이지 않는다 —
        # 예전에는 요청 전체를 받아 버렸다 (FMP 는 종목당 7회 호출). 뉴스와 같은
        # 목록이다: AI 에게 물을 종목(to_analyze)은 언제나 이 목록의 부분집합이다.
        return _gather_fundamentals(news_tickers)

    # 베타의 비교 대상은 **그 시장의 기준 지수**다. `SPY` 로 고정돼 있어서,
    # `/terminal` 이 "베타 (코스피 대비) 1.22" 를 보여주는 동안 `/optimizer` 의
    # 같은 이름 값은 S&P 대비였다. 어느 쪽도 계산이 틀리지 않았는데 나란히
    # 놓으면 둘 다 못 믿게 된다. 지수 선택 규칙을 아는 코드는
    # `markets.benchmark_for` 하나여야 한다.
    from backend.services.markets import benchmark_for, get_market
    bench_ticker = benchmark_for(market)
    bench_label  = get_market(market).indices.get(bench_ticker, bench_ticker)

    def _get_benchmark():
        try:
            return _fetch_benchmark(bench_ticker, auto_period)
        except Exception:
            # 벤치마크가 없으면 `_compute_extended_metrics` 가 베타를 비운다.
            # 그쪽이 `beta_reason="no_benchmark"` 를 함께 실으므로, 화면의
            # "베타 —" 가 왜 비었는지 응답만 보고 알 수 있다.
            logger.warning("벤치마크 %s 수집 실패 — 확장 지표의 베타가 빠진다",
                           bench_ticker, exc_info=True)
            return None

    with ThreadPoolExecutor(max_workers=5) as ex:
        f_prices    = ex.submit(_get_prices)
        # 전 종목이 저장된 뷰면 뉴스를 부르지 않는다 — 쓸 곳이 없는 Perplexity 호출이다.
        f_news      = ex.submit(_get_news) if news_tickers else None
        f_fund      = ex.submit(_get_fundamentals) if news_tickers else None
        f_benchmark = ex.submit(_get_benchmark)
        prices       = f_prices.result()
        news_ctx     = f_news.result() if f_news is not None else ""
        fundamentals = f_fund.result() if f_fund is not None else {}
        benchmark    = f_benchmark.result()

    if prices.empty:
        raise ValueError("가격 데이터 조회 실패 — 종목 티커를 확인해주세요.")

    valid = [t for t in tickers
             if t in prices.columns and prices[t].notna().sum() >= _MIN_PRICE_ROWS]
    if len(valid) < 2:
        # 예전 문장은 `(유효: ['AAPL'])` — 파이썬 리스트가 화면에 그대로 나갔다 (Q-25).
        raise ValueError(_insufficient_data_sentence(
            valid, [t for t in tickers if t not in valid], market))

    prices = prices[valid].dropna()

    # ② 가격 통계
    price_stats = _compute_price_stats(prices)

    # ④ AI views — 저장된 뷰는 꺼내 쓰고, 없는 종목만 AI 에게 묻는다 (펀더멘털 + 뉴스 기반).
    reused: dict = {}
    for t in valid:
        sv = _stored_view(t)
        if sv is not None:
            reused[t] = sv
    to_analyze = [t for t in valid if t not in reused]

    fresh: dict = {}
    if to_analyze:
        _notify(2, f"AI 분석 — {len(reused)}종목 재사용 · {len(to_analyze)}종목 새로 분석 중..."
                   if reused else "AI 밸류에이션·모멘텀 분석 중...")
        fresh = _generate_ai_views(to_analyze, price_stats, fundamentals, news_ctx,
                                   holding_period_years, market)
        # **AI 가 실제로 돌려준 뷰만** 공유한다 — 아래 대체 뷰는 이 줄 뒤에 만든다.
        # 대체 뷰는 저장소 검사를 전부 통과하고, 같은 주기의 뷰는 덮이지 않으므로
        # (한 주기 한 번 쓰기) 저장하면 AI 가 한 번 실패한 종목이 다음 초기화까지
        # 모든 사용자에게 "AI 분석 불가" 로 나간다. 실패는 저장소가 경고로 남긴다.
        save_ai_views(market, holding_period_years, fresh)
    else:
        _notify(2, f"AI 분석 — {len(reused)}종목 모두 재사용 (저장된 뷰)")

    # Fallback: AI 뷰가 없는 종목만 과거수익(신뢰도 30%) 기반 대체 뷰.
    #
    # 예전에는 AI 가 **전부** 실패했을 때만 여기로 왔고, 일부 종목만 빠지면
    # `_generate_ai_views` 가 그 종목을 0% · 신뢰도 50% · Neutral 로 채웠다
    # (§1.3 (a) — `_parse_ai_view` 참고). 이제 빠진 종목은 결과에 없으므로 전부
    # 실패든 일부 실패든 **같은 규칙**으로 이 뷰를 받고, key_driver 가 "AI 분석
    # 불가" 라고 말한다.
    ai_views: dict = {}
    ai_view_source: dict[str, str] = {}
    fallback: list[str] = []
    for t in valid:
        if t in fresh:
            ai_views[t], ai_view_source[t] = fresh[t], "fresh"
        elif t in reused:
            ai_views[t], ai_view_source[t] = reused[t], "reused"
        else:
            ai_views[t] = {
                "expected_return": float(np.clip((price_stats.get(t, {}).get("ret_1y") or 0.0) / 100.0, -0.4, 0.5)),
                "confidence":  0.30,
                "sentiment":   "Neutral",
                "key_driver":  "AI 분석 불가 — 과거 수익률 기반 추정 (신뢰도 낮음)",
            }
            ai_view_source[t] = "fallback"
            fallback.append(t)
    if fallback:
        logger.warning("AI 뷰를 받지 못한 %d/%d종목 %s — 과거 수익률 기반 대체 뷰"
                       "(신뢰도 30%%)로 최적화한다. 공용 캐시에는 넣지 않는다.",
                       len(fallback), len(valid), fallback)

    # ⑤ 최적화
    risk_free_rate, risk_free_info = f_risk_free.result()
    _notify(3, "Black-Litterman + 효율적 프론티어 계산 중...")
    opt = _run_pypfopt(
        prices, ai_views, target_return, risk_free_rate, weight_bounds,
        benchmark=benchmark,
        market=market,
    )
    prior = opt.get("prior")
    if isinstance(prior, dict):
        prior = {**prior, "benchmark": bench_ticker, "benchmark_label": bench_label,
                 "notes": _prior_notes(prior, bench_label, market)}

    return {
        "tickers":                valid,
        # 재사용된 뷰에는 저장소가 붙인 `cached_at`(그 뷰를 저장한 UTC 시각)이
        # 함께 있다. 최적화는 그 키를 읽지 않는다.
        "ai_views":               ai_views,
        # 종목별 뷰의 출처 — 필드 하나로 싣는다:
        #   "fresh"     이번 요청에서 AI 가 분석했다 (공용 캐시에 저장을 시도했다)
        #   "reused"    이번 주기에 앞선 요청(다른 사용자일 수 있다)이 분석해 둔 뷰를 꺼냈다
        #   "fallback"  AI 뷰를 받지 못해 과거 수익률로 만든 대체 뷰다
        # 대체 뷰는 예전에는 key_driver 문구로만 구별됐다.
        "ai_view_source":         ai_view_source,
        "price_stats":            price_stats,
        # 이번 요청에서 받은 종목만 싣는다. 저장된 뷰를 재사용한 종목은 펀더멘털을
        # 받지 않았다 — `{}` 를 채워 넣으면 '값 없음' 과 '안 받음' 이 같은 모양이 된다.
        "fundamentals":           {t: fundamentals[t] for t in valid if t in fundamentals},
        "optimizations":          opt["optimizations"],
        "effective_target_return": opt["effective_target_return"],
        # 실제로 적용한 종목당 비중 범위 (상한 70%, 운영자 결정 2026-11-23).
        "weight_bounds":          opt.get("weight_bounds"),
        "posterior_returns":      opt["posterior_returns"],
        # `_run_pypfopt` 이 만드는데 이 응답이 안 실어서 **클라이언트에 한 번도
        # 도달하지 않았다.** 라우터는 이 함수만 부른다. BL 이 실패하면
        # `posterior_returns` 가 과거 평균으로 바뀌는데 그 사실을 말하는 필드가
        # 여기서 잘려 나갔고, `max_sharpe_hist` 의 기대수익을 재현할 벡터도 없었다.
        "posterior_source":       opt["posterior_source"],
        # BL 사전분포 — CAPM 균형수익률과 베타의 기준. `notes` 는 화면에 그대로 그리는
        # 문장이다 (ISSUES Q-24).
        "prior":                  prior,
        "historical_returns":     opt["historical_returns"],
        # 리스크 표 실현 지표의 실제 구간 — `data_period` 는 요청한 기간일 뿐이다.
        # 라우터는 이 함수만 부르므로 여기서 빠뜨리면 클라이언트에 도달하지 않는다.
        "realized_window":        opt.get("realized_window"),
        "frontier":               opt["frontier"],
        # 절단 사실을 파이프라인 응답에도 싣는다 — 라우터는 이 함수만 부르므로
        # 여기서 빠뜨리면 `posterior_source` 처럼 클라이언트에 도달하지 않는다.
        "frontier_complete":      opt["frontier_complete"],
        "frontier_points":        opt["frontier_points"],
        "frontier_requested":     opt["frontier_requested"],
        "frontier_reason":        opt["frontier_reason"],
        "correlation":            opt["correlation"],
        "data_period":            auto_period,
        # 베타가 무엇 대비인지 응답이 말한다. 화면이 "베타" 라고만 쓰면
        # 사용자는 기준을 모르고, 한국 포트폴리오에 S&P 대비 값이 나가도
        # 알아챌 수 없다. 키 이름에 지수를 박지 않는 것도 같은 이유다.
        "beta_benchmark":         bench_ticker,
        # 이 결과의 샤프·균형수익률에 쓴 무위험이자율과 출처 — 화면이 그대로 보여 주고
        # 프론티어 색·안내 문구도 이 값으로 계산한다.
        "risk_free":              risk_free_info,
        "beta_benchmark_label":   bench_label,
        # 네 방식이 모두 같은 비중으로 상한에 걸렸을 때 결과 위에 그릴 문장. 해당 없으면 None.
        "cap_notice":             _cap_notice(opt.get("cap_check"), len(valid), market),
    }
