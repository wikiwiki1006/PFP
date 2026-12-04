"""
services/portfolio_calculator.py
──────────────────────────────────
포트폴리오 계산 로직. alpha_terminal.py에서 추출.
Streamlit / yfinance 의존 없음 — 순수 NumPy/Pandas.
"""
from __future__ import annotations

import logging
import math

from typing import NamedTuple

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


def _safe_or(v, default: float) -> float:
    """NaN/Inf/None → default. JSON-safe 숫자 보장.

    **`default` 에 기본값을 두지 않는다.** 이름이 `_safe` 이고 `default=0.0` 이던
    동안, 호출 33곳 중 30곳이 그 기본값에 의존했다. 그러면 "0 이 참값이라고
    판단한 자리" 와 "그냥 굴러온 자리" 가 구별되지 않는다 — §1.3 위반이 숨는 곳이
    정확히 그 구별의 부재다. 각 호출부가 무엇을 원하는지 적게 한다.

    같은 이름이 `routers/ticker.py` 에는 `default=None` 으로 있었고
    `portfolio_optimizer` 에는 둘째 인자가 **자릿수**인 동명 함수가 있었다
    (지금은 `_round_or_none`). 이름을 `_safe_or` 로 바꾼 것은 그 셋을 구별하기
    위한 것이기도 하다.

    값이 없을 때 **아무 값도 만들고 싶지 않으면** `_num_or_none` 을 쓴다.
    """
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _num_or_none(v) -> "float | None":
    """숫자면 float, 아니면 None. **지어낸 값을 넣지 않는다.**

    퍼센트 자리에 쓴다. `_safe_or(x, 0.0)` 은 거기서 "계산 불가" 를 "보합" 으로
    바꾸는데, 그 둘은 사용자에게 전혀 다른 말이다 (CLAUDE.md §1.3). 응답은
    `SafeJSONResponse` 를 지나 `null` 이 되고 화면은 `—` 를 그린다.

    금액·수량처럼 0 이 참값일 수 있는 자리는 `_safe_or` 를 쓴다 — 어느 쪽이
    맞는지는 자리마다 다르고, 그 판단을 호출부가 하도록 두 함수를 나눠 뒀다.
    """
    f = _safe_or(v, float("nan"))
    return None if math.isnan(f) else f


def _round_keep_none(v, digits: int) -> "float | None":
    """반올림하되 `None` 은 그대로 둔다 — `round(None)` 은 TypeError 다.

    이름을 `_round_or_none` 으로 하지 않은 이유가 있다. `portfolio_optimizer` 에
    같은 이름의 함수가 있고 그쪽은 숫자가 아닌 값도 None 으로 바꾼다. 같은
    이름에 다른 동작을 두는 것이 이 리포에서 반복해 사고를 낸 형태다.
    """
    return None if v is None else round(v, digits)


def _trim_to_session(close_df: pd.DataFrame, market: str = "US") -> pd.DataFrame:
    """가격 프레임을 **그 시장의 거래일 기준**으로 정리한다.

    예전에는 서버 로컬(KST) 의 오늘 날짜로 인덱스를 연장했다.
    KST 오전은 미국 기준 전날 밤이라, 한국 시각 8/5 오전에 8/5 행이 생기고
    거기에 8/4 종가가 ffill 로 복사된다 → 그래프 마지막 점이 하루 앞당겨진
    가짜 보합 구간으로 보인다 (사용자가 본 '하루씩 밀린' 증상).

    규칙
      · 장중 → 오늘까지 인정. 실시간 가격이 주입돼 있다.
      · 그 외 → 마지막으로 종가가 확정된 거래일까지만.
      · 목표 날짜를 넘는 행은 잘라낸다. 목표 날짜가 비어 있어도 새로 만들지 않는다
        (없는 거래일을 ffill 로 채우면 가짜 보합이 다시 생긴다).

    **시장마다 기준이 다르다.** 예전에는 미국 캘린더로만 잘라서, 한국 포트폴리오의
    가장 최근 거래일이 통째로 사라졌다 — KST 오전은 미국 기준 전날 밤이고,
    미국 공휴일(노동절 등)에 한국이 열린 날도 잘려 나갔다.
    """
    if close_df.empty:
        return close_df
    try:
        if market == "KR":
            from backend.services.market_calendar import kr_price_cutoff
            target = pd.Timestamp(kr_price_cutoff())
        else:
            from backend.services.market_calendar import (
                is_us_market_open, last_completed_session, now_et,
            )
            target = pd.Timestamp(
                now_et().date() if is_us_market_open() else last_completed_session()
            )
    except Exception:
        return close_df

    if not isinstance(close_df.index, pd.DatetimeIndex):
        return close_df
    return close_df[close_df.index.normalize() <= target]


def _price_matrix(prices: pd.DataFrame, tickers: list[str]) -> np.ndarray:
    """가격 프레임을 (날짜 × 티커) float 행렬로 한 번에 변환한다.

    일별 장부(`holdings_returns.build_book`)는 날짜마다 그 날의 가격 행이 필요한데,
    `prices.iloc[i]` 는 호출마다 Series 객체(인덱스 포함)를 새로 만들고 이어지는
    `.get(ticker)` 는 라벨 조회다. 날짜 2,500 × 티커 60 이면 그 부대비용이 실제 계산보다
    커진다. 값과 열 순서는 그대로 두고 조회를 위치 기반으로만 바꾼다.

    숫자로 읽을 수 없는 값은 NaN 으로 남긴다 — 장부는 NaN 과 0 을 같은 경로(시세 없음 →
    평가액은 원가, 수익률에서는 제외)로 처리한다.

    프레임에 **열이 없는** 티커도 받는다 — 전 구간 NaN 열이 되어 원가로 평가된다.
    시세가 한 번도 안 잡힌 보유(ISSUES P-7 `ZZZZNOTREAL`·접미사 없는 `035420`)를 곡선이
    빼면, 보유 평가액(원가로 평가)과 곡선 마지막 점이 그 원가만큼 갈린다.
    """
    if all(t in prices.columns for t in tickers):
        sub = prices[tickers]
    else:
        # 같은 이름 열이 둘이면 reindex 가 실패한다 — 첫 열만 남기고 맞춘다.
        sub = prices.loc[:, ~prices.columns.duplicated()].reindex(columns=tickers)
    if all(pd.api.types.is_float_dtype(d) for d in sub.dtypes):
        return sub.to_numpy(dtype=float, copy=False)
    # object 열이 섞여 있으면 to_numpy(dtype=float) 가 예외를 낸다 — 숫자로 바꿔 읽는다.
    return sub.apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)


# ── 베타의 판정 기준 — **단일 출처** ──────────────────────────────────────────
#
# 세 곳이 같은 베타를 계산하면서 기준이 달랐다. 실측으로 드러난 결과:
# 관측치 45일 종목 하나를 포트폴리오 베타는 2.036 으로, 종목 상세는 '—' 로 줬다.
# **같은 데이터에 두 화면이 다르게 답하는 것 자체가 결함**이다 (응답이 자기
# 자신과 모순될 이유가 없다). 그래서 값을 여기 한 곳에 둔다 —
# `markets.benchmark_for` 가 지수 선택 규칙을 한 곳에 둔 것과 같은 이유다.
#
#   holdings_returns.risk_stats                       (포트폴리오 베타 — 보유 종목 일별 수익률 회귀)
#   quant_metrics.compute_optimizer_context           (종목 상세 베타)
#   portfolio_optimizer._compute_extended_metrics     (최적화 카드 베타)
#
# 60일: 30일은 **오차가 큰 추정치를 확정된 측정값으로** 화면에 내보낸다.
# 45일 관측으로 만든 베타는 틀린 값이 아니라 신뢰구간이 넓은 값인데, 화면은
# 그걸 숫자 하나로 그린다 — §1.3 이 막으려는 방향과 반대다. 엄격해지는 비용
# (지금 값이 보이던 일부가 '—' 가 된다)은 응답이 쓴 날 수(`beta_days`)를 함께 실어 보인다.
#
# 1e-12: 실데이터에서 두 하한(1e-8·1e-12)은 **출력이 같다** — 200종목 × 창
# 3개 = 600개 표본 전부 분산이 1e-8 을 넘었고 최솟값이 2.902e-05(USDKRW=X)로
# 하한의 약 3,000배다. 차이가 나는 것은 "60일 중 한 번만 1틱 움직인 계열"
# (분산 1.7e-10) 같은 입력인데 실데이터에 없다. 그래서 값의 우열이 아니라
# 일관성으로 정했다 (셋 중 둘이 이미 1e-12).
BETA_MIN_OVERLAP = 60      # 벤치마크와 겹치는 최소 관측일
BETA_MIN_VARIANCE = 1e-12  # 벤치마크 수익률 분산의 하한 (이하면 베타 정의 안 됨)

# 위험조정비율(샤프·소르티노·칼마)의 분모 하한. **표준편차**용이다 —
# `BETA_MIN_VARIANCE` 는 분산용이라 단위가 다르다 (분산 1e-12 ↔ 표준편차 1e-6).
# 그대로 돌려쓰면 1,000,000배 느슨해진다.
#
# 값보다 **한 곳에 두는 것**이 요점이다. 같은 식이 네 자리에 있었고 하한이
# 셋으로 갈려 있었다 (`> 0` · `> 1e-12` · 프론트에도 `> 0`). 실측으로는 셋이
# 같은 답을 낸다: 가격이 완전히 상수면 Ledoit-Wolf 공분산에서 vol 이 **정확히
# 0.0** 이고, 300일 중 한 번 1틱만 움직인 계열은 vol 4.583e-05 로 세 하한을
# 모두 통과한다. 갈리는 입력이 없으므로 값의 우열이 아니라 일관성으로 정한다.
MIN_VOL_FOR_RATIO = 1e-12


# ── 실현손익 (매도로 확정된 손익) ──────────────────────────────────────────────

class RealizedPnL(NamedTuple):
    """매도로 확정된 손익. `pnl is None` 은 **계산 불가**이고 `0.0` 은 '실현한 게 없다'."""
    pnl:    float | None
    cost:   float | None    # 매도된 주식의 취득원가 합 (pnl 의 분모)
    pct:    float | None
    reason: str | None      # pnl 이 None 인 이유 코드. 값이 있으면 None
    sales:  int             # 실제로 계산에 들어간 매도 건수


# 실현손익을 계산할 수 없는 이유. 문장이 아니라 코드로 싣는다 — 문구는 표시
# 계층의 결정이다.
_RPNL_NO_LOG      = "no_trade_log"       # 호출자가 이력을 주지 않았다 (없는 것과 다르다)
_RPNL_NO_BASIS    = "no_cost_basis"      # 매수 기록 없이 매도가 있다 (원가를 모른다)
_RPNL_NO_SELL_PX  = "missing_sale_price" # 매도 단가가 비어 있다
_RPNL_NO_BUY_PX   = "missing_buy_price"  # 매수 단가가 비어 있어 평단을 못 만든다


def realized_pnl_from_log(trade_log: list | None) -> RealizedPnL:
    """매매 이력을 재생해 **확정된** 손익을 낸다.

    `total_return_pct` 는 취득원가 대비 현재 평가액이라 **매도로 실현한 손익이
    들어오지 않는다** (판 주식은 보유에 없다). 그 답이 이 필드다 — 옆의 두 숫자와
    기준이 다른 필드를 만드는 것이 아니라, 빠진 조각을 따로 싣는다.

    평단은 매도 시점마다 달라지므로 이력을 순서대로 재생해야 한다. 관례는
    `cash_ledger.replay_ledger` 와 같은 **이동평균**이다 (곡선의 거래 표식
    `holdings_returns.build_book` 도 같은 규칙으로 매도마다 실현 손익을 낸다):
      · 매수 — 수량·원가 누적
      · 매도 — 그 시점 평단으로 손익 확정, 원가를 매도 비율만큼 차감
      · UPDATE — 수량 정정. **주당 평단을 보존한다**.
      · ADJUST — 보유 정정. 수량·원가 합계를 그만큼 옮긴다. 손익이 아니다.
      · SPINOFF — 스핀오프 원가 배분 (원가 × f, 수량 그대로). 손익이 아니다. 환산된 거래의 `spinoffs`
        표식에서 재생이 만든다 (`cash_ledger.with_spinoffs`, `services/splits` docstring '스핀오프').

    세 상태를 구별한다 (`calculate_metrics` 의 `trade_log` 와 같은 규약):
        None    호출자가 안 알려줬다 → pnl None + reason `no_trade_log`
        []      이력이 실제로 없다   → pnl 0.0 (실현한 게 없다는 뜻이다)
        [...]   재생한다
    """
    if trade_log is None:
        return RealizedPnL(None, None, None, _RPNL_NO_LOG, 0)

    # 날짜·id 순. 순서가 틀리면 평단이 틀린다 (`cash_ledger` 와 같은 정렬).
    from backend.services.cash_ledger import SPINOFF, with_spinoffs
    trades = sorted(with_spinoffs(trade_log), key=lambda t: (str(t.get("date", "")), t.get("id", 0)))

    qty: dict[str, float] = {}
    cost: dict[str, float] = {}
    no_px: set[str] = set()      # 매수 단가가 비어 평단을 못 만든 종목
    realized = 0.0
    realized_cost = 0.0
    sales = 0
    reason: str | None = None

    for tr in trades:
        ticker = str(tr.get("ticker", "")).upper()
        if not ticker or ticker == "CASH":
            continue                      # 예전 현금 기록 — 실현손익이 아니다
        ttype = str(tr.get("type", "")).upper()
        try:
            q = float(tr.get("q") or 0)
        except (TypeError, ValueError):
            continue
        raw_px = tr.get("price")
        # `or 0` 을 쓰지 않는다 — 단가 없음과 0원이 같아지면 100% 손실을 지어낸다.
        try:
            px = float(raw_px) if raw_px is not None else None
        except (TypeError, ValueError):
            px = None

        if ttype in ("ADD", "BUY"):
            if px is None:
                no_px.add(ticker)
            qty[ticker]  = qty.get(ticker, 0.0) + q
            cost[ticker] = cost.get(ticker, 0.0) + (px or 0.0) * q

        elif ttype in ("SOLD", "SELL"):
            held = qty.get(ticker, 0.0)
            if held <= 0:
                reason = reason or _RPNL_NO_BASIS
                continue
            if ticker in no_px:
                reason = reason or _RPNL_NO_BUY_PX
                continue
            if px is None:
                reason = reason or _RPNL_NO_SELL_PX
                continue
            avg  = cost.get(ticker, 0.0) / held
            sold = min(q, held)
            realized      += (px - avg) * sold
            realized_cost += avg * sold
            cost[ticker] = cost.get(ticker, 0.0) - avg * sold
            qty[ticker]  = held - sold
            if qty[ticker] <= 1e-6:
                # 전량 매도 — 1e-6 안쪽의 찌꺼기는 남기지 않는다 (cash_ledger.QTY_DUST, P-11)
                qty[ticker], cost[ticker] = 0.0, 0.0
            sales += 1

        elif ttype == "UPDATE":
            held = qty.get(ticker, 0.0)
            avg  = (cost.get(ticker, 0.0) / held) if held > 0 else None
            qty[ticker]  = max(0.0, q)
            # 평단을 알 때만 원가를 다시 만든다. 모르면 0 으로 두고 종목을
            # 표시해 둔다 — 이후 매도에서 `no_cost_basis` 가 아니라 정확히
            # '평단 없음' 으로 갈린다.
            if avg is None:
                no_px.add(ticker)
                cost[ticker] = 0.0
            else:
                cost[ticker] = avg * qty[ticker]

        elif ttype == "ADJUST":
            # 보유 정정 (서버 전용, ✎ 수정·옛 데이터 정합화): 수량 += q, 원가 합계
            # += price. **실현손익이 아니다** — 판 것이 아니라 기록을 고친 것이다.
            # 원가 기준만 바뀌고, 이후 매도의 손익이 바뀐 평단으로 계산된다.
            # cash_ledger.replay_ledger 와 같은 규칙.
            new_q = qty.get(ticker, 0.0) + q
            if new_q <= 1e-6:
                qty[ticker], cost[ticker] = 0.0, 0.0
            else:
                qty[ticker] = new_q
                cost[ticker] = cost.get(ticker, 0.0) + (px or 0.0)

        elif ttype == SPINOFF:
            # 원가 배분 — 넘어간 몫의 원가가 손실 없이 떠난다 (cash_ledger.replay_ledger 와 같은 규칙)
            try:
                f = float(tr.get("factor"))
            except (TypeError, ValueError):
                f = 1.0
            if ticker in cost and math.isfinite(f) and f > 0:
                cost[ticker] *= f

    if reason is not None:
        # 한 건이라도 계산 못 한 매도가 있으면 합계를 내보내지 않는다. 부분
        # 합계는 유한하고 그럴듯해서 어떤 가드에도 걸리지 않는다.
        return RealizedPnL(None, None, None, reason, sales)

    pnl = round(realized, 2)
    rcost = round(realized_cost, 2)
    # 원가가 0 이면 비율의 기준점이 없다 (전량 무상 취득 등). 0% 는 '본전'
    # 이라는 단정이라 쓰지 않는다.
    pct = _num_or_none(realized / realized_cost * 100) if realized_cost > 0 else None
    return RealizedPnL(pnl, rcost, pct, None, sales)


# ── 현재가 (보유 평가액과 보유 목록이 같은 값을 쓰게 하는 단일 출처) ──────────────

# (현재가, 직전종가, 일변동률, 기준일, 실시간여부)
PricedRow = tuple[float, float, "float | None", object, bool]


def _priced_holdings(
    holdings: dict,
    sparse_df: pd.DataFrame | None,
    live: dict | None = None,
    now=None,
    fallback_df: pd.DataFrame | None = None,
) -> tuple[dict[str, PricedRow], set[str]]:
    """보유 종목의 현재가와, 그중 **종가로 채운** 티커 집합.

    어디서도 값을 못 내는 티커는 결과에서 빼고 돌려준다.

    `/metrics` 의 총자산과 `/holdings-detail` 의 행이 같은 가격을 쓰게 하려고
    한 곳에 둔다. 예전에는 총자산만 종가 프레임(`close_df.ffill().iloc[-1]`)에서
    나왔다. 장중에는 실시간이 붙은 행 합계와 종가로 만든 총자산이 갈라져,
    화면 상단 "총 자산" 과 바로 아래 보유 목록의 합이 달랐다 — KRX 장중 실측
    ₩75,960,000 vs ₩74,175,000, **₩1,785,000(2.4%) 차이**. 사용자가 표를
    더해서 검산하는 자리라 어긋나면 바로 보인다.

    실시간 게이트가 티커별로 갈리기 전에는 양쪽이 다 종가라 **우연히** 맞았다.
    한쪽만 실시간이 되면서 벌어진 것이므로, 값을 한 곳에서 만들어 다시 갈라질
    수 없게 한다. 두 함수가 같은 프레임·같은 `live`·같은 `now` 를 받으면
    티커별 가격이 정의상 동일하다.

    `fallback_df` — 희소 프레임에 관측치가 없는 티커를 채울 **ffill 된 종가
    프레임**. 없으면 그 티커는 결과에서 빠지고, 호출자가 가격 0 으로 떨어뜨린다
    (거래정지·상장폐지·수집 실패 종목이 ₩0 행으로 표시되는 형태). 넘기면
    마지막 확정 종가로 채워져 그 행도 실제 금액을 갖는다.
    """
    from backend.services.price_series import daily_change, last_price

    out: dict[str, PricedRow] = {}
    filled: set[str] = set()
    live = live or {}
    have_sparse = sparse_df is not None and not sparse_df.empty
    have_fallback = fallback_df is not None and not fallback_df.empty
    if not have_sparse and not have_fallback:
        return out, filled

    for t in holdings:
        if t == "CASH":
            continue
        dc = daily_change(sparse_df, t, live.get(t), now) if have_sparse else None
        if dc is not None:
            out[t] = (dc.price, dc.prev_close, dc.chg_pct, dc.as_of, dc.is_live)
            continue
        # 관측치가 1개뿐이라 변동률을 못 구해도 가격은 확보한다 — 여기서
        # 빠뜨리면 시가총액·비중·손익이 전부 왜곡된다.
        p = last_price(sparse_df, t, live.get(t), now) if have_sparse else None
        if p:
            out[t] = (p, p, None, None, bool(live.get(t)))
            continue
        if have_fallback and t in fallback_df.columns:
            # 종가 프레임으로 채운 가격 = **마지막 DB 종가**. 일변동률·기준일은
            # **모른다** — 0.0 을 넣으면 '보합'이 되므로 None 으로 남긴다 (§1.3).
            # 마지막 행이 아니라 마지막 **관측치**다 — ffill 이 안 된 프레임이 와도
            # 끝이 NaN 이라는 이유로 가격을 버리지 않는다 (ISSUES P-7).
            col = fallback_df[t]
            if isinstance(col, pd.DataFrame):          # 같은 이름 열이 둘
                col = col.iloc[:, 0]
            col = pd.to_numeric(col, errors="coerce").dropna()
            fv = _safe_or(col.iloc[-1], 0.0) if len(col) else 0.0
            if fv > 0:
                out[t] = (fv, fv, None, None, False)
                filled.add(t)
    return out, filled


# ── 핵심 지표 계산 ─────────────────────────────────────────────────────────────

def _market_open_flag(market: str = "US") -> bool:
    """이 시장이 지금 장중인지. 화면의 'LIVE' 배지가 이 값을 쓴다.

    미국 기준으로 고정돼 있어, 한국 포트폴리오에서 한국장이 열려 있을 때는
    배지가 꺼지고 한국이 닫힌 미국장 시간에 켜졌다.
    """
    try:
        if market == "KR":
            from backend.services.market_calendar import is_kr_market_open
            return is_kr_market_open()
        from backend.services.market_calendar import is_us_market_open
        return is_us_market_open()
    except Exception:
        return False


def last_point_session(last_date: str, market: str = "US", now=None,
                       extended: bool = False) -> str:
    """곡선 마지막 점의 가격이 어느 세션의 값인가 — 'pre' · 'regular' · 'post' · 'closed'.

    운영자 결정 O-3: 마지막 점이 시간외 **체결가**면 화면이 '시간외 가격' 으로 표시한다.
    판정은 **포트폴리오 시장**의 시계로 한다 (US=ET · KR=KST):

      · 마지막 날짜가 그 시장의 오늘이 아니면 'closed' — 확정 종가다.
      · 오늘 칸이고 정규장이면 'regular'.
      · 장전·장후이고 가격이 움직일 수 있는 시간대(US 04:00–20:00 ET · KR 08:30–18:00 KST)이며
        그 칸에 **시간외 체결이 실제로 들어갔을 때만**(`extended` — 호출자가
        `live_prices._inject_live(extended_out=)` 로 안다) 'pre'/'post'.
      · 그 밖은 'closed' — 정규장 종가(또는 확정 종가)가 든 칸이다.

    예전에는 시계만 봤다 (2026-11 검토). 시세 경로는 정규장 값만 주므로(`live_prices.
    _is_extended_trade`) 한국 16:00–18:00 KST · 미국 16:00–20:00 ET 의 마지막 점은 대개 그날
    정규장 종가인데 '시간외 · 확정 종가 아님' 이 붙었다.

    `now` 는 시험용 — 그 시장의 현지 시각(tz 있는 datetime)이다.
    """
    from backend.services import market_calendar as mc
    if market == "KR":
        n = now or mc.now_kst()
        status, moving = mc.kr_market_status(n), mc.is_kr_extended_hours(n)
    else:
        n = now or mc.now_et()
        status, moving = mc.us_market_status(n), mc.is_us_extended_hours(n)
    if str(last_date)[:10] != n.date().isoformat():
        return "closed"
    if status == "open":
        return "regular"
    if status in ("pre", "post") and moving and extended:
        return status
    return "closed"


def _is_session_day(d, market: str) -> bool:
    """그 시장의 거래일인가 (§2.1 — 미국 NYSE 규칙 · 한국 관측 캘린더). 판정이 실패하면 거래일로
    본다 — 곡선이 잘렸다는 안내가 한 번 더 뜰 뿐, 잘린 곡선을 말없이 두지는 않는다."""
    from backend.services import market_calendar as mc
    try:
        return mc.is_kr_trading_day(d) if market == "KR" else mc.is_us_trading_day(d)
    except Exception:
        logger.warning("거래일 판정 실패 (%s, %s) — 거래일로 본다", d, market, exc_info=True)
        return True


def history_window(trade_log: "list | None", close_df: "pd.DataFrame | None",
                   today=None, market: str = "US", curve_frame: bool = False) -> dict:
    """누적 수익률 곡선이 어디서 시작하는가 — 첫 거래가 일봉 보관 범위(최근 5년)보다 이를 때.

    운영자 결정 O-1: 일봉은 최근 `RETENTION_YEARS` 년만 둔다 (price_source). 그보다 먼저 시작한
    계좌의 곡선은 보관 범위 첫날에서 0% 로 시작한다 (`_period_covering_first_trade` 주석) — 그
    사실을 응답에 싣는다. 화면은 '누적 수익률은 최근 5년(YYYY-MM-DD~) 기준입니다' 를 붙인다.

      history_truncated  곡선이 첫 거래보다 **늦게** 시작한다 — 첫 거래일(포함)과 곡선 첫 날
                         (프레임의 첫 평일) 사이에 그 시장의 거래일이 있다
      history_start      잘렸을 때 곡선의 첫 날. 아니면 None
      history_reason     잘린 이유 — 'retention'(첫 거래가 보관 범위 첫날보다 이르다) ·
                         'no_prices'(보관 범위 안인데 그 앞 일봉이 없다). 안 잘렸으면 None
      history_years      보관 연수
      first_trade_date   원장의 첫 거래일 (입출금 포함). 거래가 없으면 None

    판정은 **곡선이 실제로 어디서 시작하는가**로 한다 (2026-11 검토). 예전에는 첫 거래일을
    보관 범위 첫날과만 비교하고 시작일은 프레임에서 따로 읽어, 프레임이 그 첫날보다 앞에서
    시작하면 '잘림' 인데 시작일이 첫 거래보다 앞이었고, 프레임이 늦게 시작하면(그 앞 일봉 없음)
    잘렸는데 말하지 않았다. 토요일 입금 → 월요일 시작, 휴장일 입금 → 다음 거래일 시작처럼 사이에 거래일이 없으면
    잘린 것이 아니다 (거래일은 `market` 의 캘린더 — §2.1).
    프레임이 없으면 곡선 시작을 모르므로 보관 범위 첫날과 비교한다.
    """
    from datetime import date as _d, timedelta as _td
    from backend.services.price_source import RETENTION_YEARS, retention_cutoff
    first = None
    for tr in (trade_log or []):
        try:
            d = _d.fromisoformat(str(tr.get("date", ""))[:10])
        except ValueError:
            continue
        if first is None or d < first:
            first = d
    cutoff = retention_cutoff(today)
    curve_start = None
    # 프레임의 첫 날이 곡선의 첫 날인 것은 **곡선용 프레임**(첫 거래까지 덮도록 기간을 고른 것,
    # `/metrics`)일 때뿐이다. 다른 호출자(AI 피드백의 5일 프레임 등)의 프레임으로 재면 '5일 전부터
    # 계산합니다' 라는 거짓 잘림이 나온다 (2026-11-30 검토) — 그때는 보관 범위 첫날과만 비교한다.
    if (curve_frame and close_df is not None and len(close_df)
            and isinstance(close_df.index, pd.DatetimeIndex)):
        idx = close_df.index[close_df.index.dayofweek < 5]
        if len(idx):
            curve_start = idx[0].date()
    if first is None:
        truncated = False
    elif curve_start is None:
        truncated = first < cutoff
    else:
        # 첫 거래일부터 곡선 첫 날 전날까지 **그 시장의 거래일**이 하나라도 있으면 그날들의 성과가
        # 빠졌다. 평일만 보면 휴장일(미국 추수감사절 · 한국 추석)에 한 첫 거래가 '잘림' 이 됐다.
        truncated = curve_start > first and any(
            _is_session_day(d.date(), market)
            for d in pd.bdate_range(first, curve_start - _td(days=1)))
    start = reason = None
    if truncated:
        start = (curve_start or cutoff).isoformat()
        reason = "retention" if first < cutoff else "no_prices"
    return {
        "history_truncated": bool(truncated),
        "history_start": start,
        "history_reason": reason,
        "history_years": RETENTION_YEARS,
        "first_trade_date": first.isoformat() if first is not None else None,
    }


def calculate_metrics(
    holdings: dict,
    close_df: pd.DataFrame,
    raw_df: pd.DataFrame | None = None,
    live: dict | None = None,
    now=None,
    market: str = "US",
    trade_log: list | None = None,
    book=None,
    curve_frame: bool = False,     # close_df 가 장부 프레임인가 (`history_window`) — /metrics 만 True
) -> dict:
    """포트폴리오 지표 — **보유 종목 기준** (운영자 결정 2026-12-03: 현금 개념 삭제).

    close_df — ffill 된 종가 프레임 (보유·매도 종목 + 기준 지수, `routers/portfolio._ledger_frame`)
    raw_df   — fill=False 희소 프레임 (1일 변동 전용). 없으면 장부의 마지막 걸음으로 폴백.
    live     — 장중 실시간 가격 {ticker: price}
    book     — `holdings_returns.build_book(trade_log, close_df)` 를 이미 만들었으면 넘긴다
               (같은 재생을 두 번 하지 않는다). 안 주면 trade_log 로 여기서 만든다.

    trade_log — 매매 이력. **세 상태를 구별한다:**
        None    호출자가 알려주지 않았다 → 장부 기반 값(1W·1M·베타·변동성·알파)과 실현손익은 None
        []      이력이 실제로 없다 → 실현손익 0, 장부 값은 None (잴 날이 없다)
        [...]   재생한다
    `trade_log or []` 로 넘기면 앞의 두 상태가 합쳐진다 — 그대로 넘겨야 한다.

    ## 키

      holdings_value      보유 평가액 (시세 없는 종목은 원가로 — 총액이 줄지 않게, ISSUES P-7)
      total_cost          보유 원가 합계
      priced_value/_cost  시세로 평가한 종목만의 평가액·원가 — total_return_pct 의 검산용
      at_cost_value       시세가 없어 원가로 평가한 몫
      total_return_pct    **보유 종목 수익** = priced_value / priced_cost − 1 (%). 지금 평가손익률이고
                          곡선 마지막 점과 같은 정의다 (`holdings_returns`)
      realized_*          실현 손익 (평균단가 기준) — `realized_pnl_from_log`
      today_change_pct    1DAY — 세션 하루의 보유 종목 시간가중 수익률 (`price_series.portfolio_daily_change`)
      perf_1w · perf_1m   최근 5·21 세션의 Π(1 + r_t) − 1 (%) — 창이 첫 거래 전으로 넘어가면 None
      portfolio_beta      보유 종목 일별 수익률 r_t 의 기준 지수 회귀 기울기 (최근 252 세션, 최소 60)
      beta_days           베타에 쓴 날 수
      volatility_pct      r_t 의 연율 표준편차 (%) (최근 252 세션, 최소 20) · volatility_days
      alpha_vs_benchmark  첫 거래 이후 Π(1 + r_t) − 1 에서 같은 구간 기준 지수 수익률을 뺀 %p
      vix                 그 시장의 내재 변동성 지수 (미국 VIX · 한국 VKOSPI) — AI 입력이 쓴다
    없어진 키 (2026-12-03): total_equity · stock_value(→ holdings_value) · cash_value ·
    beta_counted · beta_holdings · beta_value_share (종목별 베타 가중평균 → r_t 회귀로 바뀜).

    `{}` 를 돌려주지 않는다 — 프레임이 비어도 아래 조립 한 곳으로 흘러 None 들로 나간다.
    """
    from backend.services import holdings_returns as hr

    # **인덱스 종류를 먼저 본다.** 빈 프레임의 모양이 출처마다 갈린다 (get_close_df 실패 →
    # RangeIndex). `RangeIndex.dayofweek` 는 AttributeError 라 `/metrics` 가 500 이 됐다.
    if isinstance(close_df.index, pd.DatetimeIndex):
        close_df = close_df[close_df.index.dayofweek < 5]
    # 비거래일(주말·공휴일)에 NaN이 생기지 않도록 ffill 적용
    price_df = close_df.ffill()
    curr = price_df.iloc[-1] if len(price_df) else pd.Series(dtype=float)

    def _price(t):
        return _safe_or(curr.get(t, 0), 0.0)

    stock_tickers = [t for t in holdings if t != "CASH"]

    # 가격은 `_priced_holdings` 에서 온다 — `/holdings-detail` 의 행과 **같은 출처**다. 종가
    # 프레임으로 내면 장중에 보유 평가액만 어제 종가에 머물러 아래 보유 표 합계와 어긋난다
    # (실측 2.4%). 종가 프레임을 `fallback_df` 로 넘긴다 — 희소 프레임에 관측치가 없는
    # 종목까지 들어간다.
    priced, filled = _priced_holdings(holdings, raw_df, live, now, fallback_df=price_df)
    if filled and raw_df is not None and not raw_df.empty:
        logger.warning(
            "실시간 프레임에 관측치가 없어 마지막 종가로 채운 보유 종목 %s — 보유 표도 같은 "
            "종가 프레임으로 채운다 (`/holdings-detail` 의 fallback_df)", sorted(filled))

    def _value_price(t):
        row = priced.get(t)
        return row[0] if row is not None else _price(t)

    # 평가액과 원가는 **같은 종목 집합**을 덮어야 한다. 가격을 못 구한 종목을 분모(원가)에만
    # 넣으면 수익률이 그만큼 손실로 나온다 — `total_return_pct: -100.0` 이 나간 적이 있다.
    # 가격 0 은 이 계산에서 "데이터 없음" 이다. 0 인 종목은 양쪽에서 빼고, 빠진 수를 싣는다.
    value_tickers = [t for t in stock_tickers if _value_price(t)]
    held_n = len(stock_tickers)
    priced_n = len(value_tickers)

    stock_equity = _safe_or(sum(_value_price(t) * holdings[t]["q"]
                                for t in value_tickers), 0.0)
    stock_cost   = _safe_or(sum(_safe_or(holdings[t]["avg"], 0.0) * _safe_or(holdings[t]["q"], 0.0)
                                for t in value_tickers), 0.0)
    # 시세를 어디서도 못 구한 보유는 **취득원가로 평가해 보유 평가액에 넣는다** (운영자 결정
    # 2026-11-23: 마지막 DB 종가 → 없으면 원가, ISSUES P-7). 수익률에는 넣지 않는다 — 원가
    # 평가는 0% 이고, 0% 는 '모름' 이 아니라 '보합' 이라는 단정이다 (§2.3).
    at_cost_tickers = [t for t in stock_tickers if t not in value_tickers]
    at_cost_value = _safe_or(sum(_safe_or(holdings[t].get("avg", 0), 0.0)
                                 * _safe_or(holdings[t].get("q", 0), 0.0)
                                 for t in at_cost_tickers), 0.0)
    holdings_value = _safe_or(stock_equity + at_cost_value, 0.0)
    total_cost = stock_cost + at_cost_value

    # 보유 종목 수익: 취득원가 대비 지금 평가액 (창과 무관). 원가가 0 이면 기준점이 없다 —
    # 0% 는 "본전" 이라는 단정이다.
    total_rtn = (_num_or_none((stock_equity / stock_cost - 1) * 100)
                 if stock_cost else None)

    # 장부 — 일별 r_t (1W·1M·베타·변동성·알파·1D 폴백)
    if book is None and trade_log:
        try:
            from backend.services.markets import benchmark_for as _bf
            book = hr.build_book(trade_log, close_df, market, benchmarks=[_bf(market)])
        except Exception:
            logger.warning("보유 종목 장부 계산 실패 — 1W·1M·베타·변동성을 비운다", exc_info=True)
            book = None

    # 실현손익. `trade_log` 의 세 상태를 그대로 넘긴다 — `or []` 로 뭉개면 이력을 안 받는
    # 호출자(리포트·analyst-feedback)에게 `realized_pnl: 0` 이라는 **단정**이 나간다.
    rpnl = realized_pnl_from_log(trade_log)

    # 1D — 종목별 '마지막 두 실제 관측치' 합산이 1순위 (장부의 마지막 행은 ffill 로 복제된 유령
    # 행일 수 있다). 정의는 r_t 와 같다 (그날 체결은 체결가로).
    today_chg_pct = None
    as_of_ts = None
    for _row in priced.values():
        if _row[3] is not None and (as_of_ts is None or _row[3] > as_of_ts):
            as_of_ts = _row[3]
    if as_of_ts is None and len(close_df.index):
        as_of_ts = close_df.index[-1]
    as_of_str = as_of_ts.strftime("%Y-%m-%d") if as_of_ts is not None else None
    chg_counted = chg_holdings = 0
    chg_stale: list[str] = []
    primitive_ok = False
    if raw_df is not None and not raw_df.empty:
        try:
            from backend.services.price_series import portfolio_daily_change
            pc = portfolio_daily_change(holdings, raw_df, live, now, trade_log=trade_log,
                                        market=market)
            chg_counted, chg_holdings = pc.counted, pc.holdings_n
            chg_stale = list(pc.stale)
            today_chg_pct = _num_or_none(pc.chg_pct)
            primitive_ok = today_chg_pct is not None
        except Exception:
            # 실패하면 아래 폴백이 장부의 마지막 걸음으로 잰다 — 그 경로는 ffill 로 복제된
            # 유령 행을 구분하지 못해 0% 를 낼 수 있다. 어느 쪽 값인지는 이 로그로만 구별된다.
            logger.warning("일변동 primitive 실패 — 장부 마지막 걸음으로 폴백", exc_info=True)
    if not primitive_ok and book is not None and book.daily_return:
        # 폴백: 희소 프레임이 없다(raw_df 를 안 주는 호출자) 또는 primitive 실패. 장부의
        # 마지막 r_t — 세션 하루의 시간가중 수익률이다. 없으면 None (0 으로 위장하지 않는다).
        last_r = book.daily_return[-1]
        today_chg_pct = None if last_r is None else _num_or_none(last_r * 100)

    from backend.services.markets import benchmark_for, get_market
    bench = benchmark_for(market)
    risk = (hr.risk_stats(book, bench) if book is not None
            else {"volatility_pct": None, "volatility_days": 0, "portfolio_beta": None,
                  "beta_days": 0, "alpha_vs_benchmark": None})

    def _perf(sessions: int):
        if book is None:
            return None
        r = hr.trailing_return(book, sessions)
        return None if r is None else _num_or_none(r * 100)

    # 변동성 지수는 **그 시장의 것**이다 (`markets.MarketSpec.volatility_index`).
    # 미국 — 프레임의 `^VIX` 를 그대로 읽는다 (`/metrics` 는 그 열에 실시간 값을 주입해 넘긴다).
    # 한국 — VKOSPI 는 야후에 없어 `market_data.volatility_index("KR")` 에서 따로 받는다. 못 읽으면
    # **None** 이다 — 다른 시장의 측정(미국 VIX)으로 메우지 않는다 (§2.3, 2026-09-17 사고).
    if market == "KR":
        try:
            from backend.services import market_data as _md
            vix = _num_or_none(_md.volatility_index("KR").get("value"))
        except Exception:
            logger.warning("한국 변동성 지수(VKOSPI)를 읽다 예외 — vix 를 비운다 "
                           "(미국 VIX 로 메우지 않는다)", exc_info=True)
            vix = None
    else:
        vix = _num_or_none(curr.get("^VIX"))

    return {
        # 세 값이 서로 맞아떨어지게 싣는다:
        #     holdings_value == priced_value + at_cost_value
        #     total_return_pct == priced_value / priced_cost − 1
        "holdings_value":    round(holdings_value, 2),
        "total_cost":        round(total_cost, 2),
        "priced_value":      round(stock_equity, 2),
        "priced_cost":       round(stock_cost, 2),
        "at_cost_value":     round(at_cost_value, 2),
        # 계산 불가는 null 로 내려간다 — 0 으로 바꾸면 '보합'·'본전' 이라는 단정이 된다 (§2.3).
        "total_return_pct":  _round_keep_none(total_rtn, 4),
        # 실현손익 — 매도로 확정한 손익 (평균단가 기준). `total_return_pct` 에 **없는** 조각이다.
        #     realized_pnl == 0.0   실현한 게 없다 (매도 이력이 없다)
        #     realized_pnl == null  계산 불가 — 이유는 realized_pnl_reason
        # 비율의 분모는 **매도된 주식의 취득원가**(`realized_cost`)다.
        "realized_pnl":        rpnl.pnl,
        "realized_cost":      rpnl.cost,
        "realized_pnl_pct":   _round_keep_none(rpnl.pct, 4),
        "realized_pnl_reason": rpnl.reason,
        "realized_sales":     rpnl.sales,
        "today_change_pct":  _round_keep_none(today_chg_pct, 4),
        # `as_of` 는 **보유 평가액의 기준일**이다 (가장 늦은 가격 기준일).
        "as_of":             as_of_str,
        # 일변동의 근거 — 집계는 부분 정보로도 그럴듯한 숫자를 낸다. 사실을 함께 싣는다.
        # `change_stale` 은 **자기 시장의** 마지막 확정 세션보다 뒤처진 종목이다.
        "change_counted":    chg_counted,
        "change_holdings":   chg_holdings,
        "change_stale":      chg_stale,
        "market_open":       _market_open_flag(market),
        # 베타·알파가 무엇에 대비한 값인지 — 화면이 라벨을 붙일 수 있어야 한다.
        "benchmark":         bench,
        "benchmark_label":   get_market(market).indices.get(bench, bench),
        "portfolio_beta":    risk["portfolio_beta"],
        "beta_days":         risk["beta_days"],
        "volatility_pct":    risk["volatility_pct"],
        "volatility_days":   risk["volatility_days"],
        # 시세로 평가한 종목 수. 나머지(`priced_holdings - priced_counted`)는 원가로 평가돼
        # `at_cost_value` 에 있다 — 보유 평가액에는 들어가고 수익률에서는 빠진다 (P-7).
        "priced_counted":    priced_n,
        "priced_holdings":   held_n,
        "vix":               _round_keep_none(vix, 2),
        "perf_1w":           _round_keep_none(_perf(5), 4),
        "perf_1m":           _round_keep_none(_perf(21), 4),
        "alpha_vs_benchmark": risk["alpha_vs_benchmark"],
        # 곡선이 보관 범위(최근 5년)에서 잘렸는가 — history_truncated · history_start ·
        # history_years · first_trade_date (`history_window`, 운영자 결정 O-1).
        **history_window(trade_log, close_df, market=market, curve_frame=curve_frame),
    }


# ── 보유 종목 상세 ─────────────────────────────────────────────────────────────

def get_holdings_detail(
    holdings: dict,
    close_df: pd.DataFrame,
    live: dict | None = None,
    now=None,
    fallback_df: pd.DataFrame | None = None,
) -> list[dict]:
    """보유 종목 상세. close_df 는 fill=False 로 받은 **희소(실제 관측치) 프레임**이어야 한다.

    일변동률은 services/price_series.daily_change 가 계산한다:
      · 장중  — 실시간 가격 vs 직전 거래일 종가
      · 장 외 — 마지막 확정 거래일 종가 vs 그 전 거래일 종가
    주말 행은 여기서 제거하지 않는다 — 암호화폐·환율의 실제 주말 거래를 보존해야 하고,
    미국 주식의 비거래일 필터링은 primitive 가 캘린더 기준으로 수행한다.

    `fallback_df` — 선택. `_portfolio_close_df` 로 만든 **ffill 된 종가 프레임**을 넘기면,
    희소 프레임에 최근 관측치가 없는 종목(거래정지·수집 실패)도 마지막 확정 종가로 값을
    갖는다. 그래도 시세가 없는 종목은 **취득원가로 평가**하고 현재가·수익률·손익을 None 으로
    둔다 (`price_source` "cost", ISSUES P-7). `calculate_metrics` 의 보유 평가액과 같은 규칙이다.

    비중(`weight`)은 **종목만으로** 100% 다 — 현금 칸이 없다 (운영자 결정 2026-12-03).
    """
    if close_df.empty and (fallback_df is None or fallback_df.empty):
        return []

    # 가격은 `calculate_metrics` 와 **같은 출처**에서 온다. 한쪽만 실시간이
    # 되면서 "총 자산" 과 이 표의 합계가 갈라진 적이 있다 (실측 2.4%).
    ticker_px, filled = _priced_holdings(holdings, close_df, live, now,
                                         fallback_df=fallback_df)

    def _value(t, info) -> float:
        """평가액 — 시세가 없으면 **취득원가** (calculate_metrics 와 같은 규칙, P-7)."""
        qty = _safe_or(info.get("q", 0), 0.0)
        if t in ticker_px:
            return _safe_or(ticker_px[t][0] * qty, 0.0)
        return _safe_or(_safe_or(info.get("avg", 0), 0.0) * qty, 0.0)

    stocks = {t: info for t, info in holdings.items() if t != "CASH"}
    total_value = _safe_or(sum(_value(t, info) for t, info in stocks.items()), 0.0)

    rows = []
    for t, info in stocks.items():
        avg_cost = _safe_or(info.get("avg", 0), 0.0)
        qty      = _safe_or(info.get("q", 0), 0.0)
        if t in ticker_px:
            price, _prev, chg_pct, as_of, is_live = ticker_px[t]
            # 취득원가가 없으면 수익률이 정의되지 않는다 — 0% 로 내려보내면
            # '손익 없음(보합)' 으로 읽힌다.
            pnl_pct = _safe_or((price / avg_cost - 1) * 100, 0.0) if avg_cost > 0 else None
            pnl = _safe_or((price - avg_cost) * qty, 0.0)
            source = "live" if is_live else ("last_close" if t in filled else "close")
        else:
            # 어디서도 시세를 못 구했다 (없는 종목·수집 실패). 예전에는 가격 0 으로
            # 쳐서 **−100%** · 비중 0% 가 떴다 — 전액 손실이라는 단정이다 (ISSUES
            # P-7, §2.3). 평가액은 취득원가, 현재가·수익률·손익은 모른다(None).
            # 화면은 `price_source == "cost"` 를 보고 '시세 없음' 을 그린다.
            price, chg_pct, pnl_pct, pnl = None, None, None, None
            as_of, is_live, source = None, False, "cost"

        value = _value(t, info)

        rows.append({
            "ticker":        t,
            "sector":        info.get("sector", "Other"),
            "qty":           round(qty, 4),
            "avg_cost":      round(avg_cost, 2),
            "current_price": round(price, 2) if price is not None else None,
            # 변동률을 못 구한 경우 0.0 이 아니라 null — 프론트에서 '—' 로 표시된다.
            "chg_pct":       round(chg_pct, 4) if chg_pct is not None else None,
            "pnl_pct":       round(pnl_pct, 4) if pnl_pct is not None else None,
            "pnl":           round(pnl, 2) if pnl is not None else None,
            "market_value":  round(value, 2),
            # 평가액 합이 0 이면 비중이 정의되지 않는다. 이 조건은 전 종목에
            # 동시에 걸리므로 '일부만 null' 인 상태는 생기지 않는다.
            # 반올림하지 않는다 — 화면이 소수 한 자리로 한 번만 반올림한다. 여기서 4자리로 끊으면
            # 0.066452 가 0.0665 → 화면 6.7% 가 됐다 (이중 반올림, 검증 2026-12-04 KR F7).
            "weight":        _safe_or(value / total_value, 0.0) if total_value else None,
            "as_of":         as_of.strftime("%Y-%m-%d") if as_of is not None else None,
            "is_live":       bool(is_live),
            # 현재가가 어디서 왔는가: "live"(장중 실시간) · "close"(최근 확정 종가)
            # · "last_close"(최근 관측이 없어 마지막 DB 종가로 채움) · "cost"(시세
            # 없음 — 취득원가로 평가).
            "price_source":  source,
        })
    return rows
