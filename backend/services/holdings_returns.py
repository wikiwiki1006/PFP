"""
services/holdings_returns.py
────────────────────────────
**보유 종목 기준** 수익 계산 (운영자 결정 2026-12-03 — 현금 개념 삭제).

현금이 없어지면서 '총자산 수익률' 도 없어졌다. 남는 것은 두 가지다.

1. **평가손익률 곡선** — 첫 거래일부터 오늘까지 일별로
       그날 보유 종목 평가액 − 그 종목들의 매입원가(이동평균) ÷ 매입원가 × 100
   매수·매도한 날 선이 점프하는 것이 정상이다 (많이 오른 종목을 팔면 내려간다). 보유가 0 인 날은
   None — 선이 끊긴다. 기준 지수 비교선은 없다 (평가손익률과 지수 누적수익은 같은 잣대가 아니다).

2. **일별 시간가중 수익률 r_t** — 기간 막대(`period_returns`) · 1WEEK·1MONTH(`trailing_return`) ·
   베타·변동성(`risk_stats`)이 같이 쓴다. 1DAY 카드는 같은 정의를 실제 관측치로 다시 잰다
   (`price_series.portfolio_daily_change`).

## 가격 단위 — 체결가 (운영자 결정 2026-12-04)

P 는 전부 **체결가 단위**다 — 배당을 반영하지 않고 분할만 반영한 종가 (거래소에 찍힌 값). 거래 단가
(사용자가 넣은 체결가 · 그날 종가 자동 입력 `close_on`)·지금 평가액(실시간가)·비교 지수(가격 지수)가
모두 이 단위라 서로 바로 빼고 나눌 수 있다. 그래서 곡선과 r_t 는 **가격 수익률**이다 — 배당은 들어가지
않고, 배당락일에는 배당만큼 가격이 내려간 날로 잡힌다.

예전에는 market_prices 의 배당 반영 수정 종가로 평가했다. 그러면 체결가와 단위가 달라 배당주를 산 날
가짜 손실(수정 계수 − 1)이, 판 날 가짜 이익이 생겼고, 곡선의 과거 점은 그 뒤 배당만큼 낮게 나왔다
(검증 2026-12-04: KO 매수일 −1.77% · 삼성전자 매수일 −1.81%).

프레임을 체결가로 바꾸는 것은 `to_traded_prices` — 출처는 `market_data.unadjusted_closes`
(market_prices 는 수정 종가 저장소 그대로다, §2.6). 체결가 이력을 못 받은 종목은 수정 종가로 남고
호출자가 응답에 `price_basis`·`adjusted_tickers` 로 밝힌다 (§2.3 — 조용히 섞지 않는다).
1DAY 와 보유 표의 하루 등락은 예전처럼 수정 종가(배당락일엔 배당 포함)다 — 운영자 결정으로 두었다.

## 분할 — 거래는 지금 단위로 환산해 넣는다 (운영자 결정 2026-12-04)

프레임의 가격은 전부 분할 반영(지금 단위)이고, 거래는 사용자가 넣은 그날 단위다. `build_book` 에
넘기는 거래는 호출자가 `services/splits.SplitInfo.adjust` 로 바꾼 것이다 — 분할 전 거래 'NVDA 10주 @
$830.41' 은 100주 @ $83.041 로 재생된다 (원가는 그대로). 표식의 `qty`·`price` 는 입력 그대로 싣고 환산값은
`qty_adjusted`·`price_adjusted` 로 따로 싣는다. 환산이 빠지면 평가액이 1/10, 곡선이 매수일에 −90% 가 된다.

## 스핀오프 — 원가 배분 (운영자 결정 2026-12-04, `services/splits` docstring '스핀오프')

가격 출처는 스핀오프일 전의 가격을 남는 비율 f 로 조정해 둔다 (GE 2024-04-01 실제 $175.36 → $139.86).
재생 일정의 SPINOFF 사건(종목, 날짜, f)마다 `build_book` 은
  · 그 종목 열의 **스핀오프일 전 행을 ÷ f** 해 실제 체결가로 되돌린다 — 그날 전 거래(실제 체결가)와 같은
    단위다. 곡선의 과거 평가액·매도 실현 손익이 실제 달러다.
  · 그날 원가 합계 × f (수량 그대로) — 평가액이 넘어간 가치만큼 줄어든 날 원가도 같이 줄어 평가손익률에
    가짜 점프가 없다.
  · 그날 r_t: 넘어간 가치 (1 − f)·q·P_{D−1} 은 흐름(매도)이 아니라 자본 반환이다 — 분모에서 빼고 분자에
    더한다. 그 종목 몫은 q·(P_D − f·P_{D−1}) ÷ q·f·P_{D−1} = 출처의 조정 가격 수익률이다 (1DAY·차트와 같은 값).
    같은 행에 붙은 그 전 날짜의 매수(주말·휴장일에 적은 거래)도 같은 비율로 옮기고, 매도는 체결가 × f 기준으로 잰다.
r_t 가 출처 조정 가격과 같아서 기간 막대·종목 몫·기여·베타·변동성은 스핀오프가 없는 종목과 같은 방식으로 이어진다.

## r_t 의 정의 (그날 매수·매도로 생긴 점프를 빼고 가격 움직임만)

세션 D 에 대해, P_{D−1}·P_D 를 전 세션·그 세션 종가(장중이면 실시간가)라 하면

    분자  Σ_종목 q_{D−1} × (P_D − P_{D−1})          전 세션 마감 보유분의 가격 변화
        + Σ_D매수 q × (P_D − 매수단가)              당일 매수분은 체결가부터
        + Σ_D매도 q × (매도단가 − P_D)              당일 매도분은 체결가까지
    분모  Σ_종목 q_{D−1} × P_{D−1}  +  Σ_D매수 q × 매수단가

(전 세션 보유분을 판 경우 둘째 줄과 첫째 줄이 합쳐져 그 주식은 q × (매도단가 − P_{D−1}) 이 된다 —
계약서의 '당일 매도분의 (매도단가 − 전일종가)'.) 분모가 0 이하(보유도 매수도 없는 날)면 r_t 는 None.
기간 수익률 = Π(1 + r_t) − 1 (None 인 날은 건너뛴다).

**기록**은 체결이 아니다 — 그날 손익도 분모도 없다: ✎ 보유 정정(ADJUST) · 옛 수량 정정(UPDATE) ·
보유 등록 매수(origin 'registration' — '이미 갖고 있다' 는 신고라 평단은 그날 체결가가 아니다).
그날 종가로 들어온 것으로 보고, 다음 세션부터 q_{D−1} 에 있다.

**같은 날 매도의 상한** (2026-12-04). 셋째 줄(당일 매도분)은 그 주식이 그날 분모에 있었을 때만 뜻이
있다 — 전 세션 보유분은 첫째 줄이 P_{D−1} 부터 P_D 까지 잰 것을 매도단가까지 이어 주고, 당일 매수분은
둘째 줄이 매수단가부터 잰 것을 이어 준다. 그날 분모에 없는 주식을 같은 날 팔면 — 그날 기록으로 생긴
수량(보유 등록·✎ 수량 증가)이나 전 세션 시세가 없어 r_t 에서 빠진 보유 — 셋째 줄만 남아 분모 없는
손익이 된다 (등록 AAPL 10주 중 5주를 $230 에 팔고 종가 $220 이면 다른 보유 $1,000 위에 +$50 이 얹혀
하루 +1% 가 +6% 로 보였다). 그래서 종목마다

    그날 기준 수량  = q_{D−1}(P_{D−1}·P_D 시세가 있을 때) + Σ_D체결매수 q
    셋째 줄에 넣는 비율 = min(1, 기준 수량 ÷ 그날 매도 수량)          (`sale_share`)

로 매도 손익을 줄인다. 넘는 몫은 기록과 같이 그날 손익도 분모도 없다 — 같은 날 기록으로 생긴 수량은
'그날 종가로 들어온 것' 이라 그 매도는 기록을 되돌린 것과 같다. 매도를 기준 수량부터 뺀다고 보는 것이고,
여러 번 팔았으면 비율로 줄여 순서와 무관하다 (1DAY 카드는 그날 사건 순서를 모른다 — 같은 계산이어야
카드 = 장부다). 기록이 없는 날은 매도 수량 ≤ 보유 ≤ 기준 수량이라 값이 바뀌지 않는다.

**시세가 없는 종목**(그날 또는 전 세션 값이 없음)은 r_t 의 분자·분모에서 빠진다 — 원가로 평가하면
0% 라는 단정이 섞인다 (§2.3). 그 종목을 시세가 처음 생긴 날 팔아도 매도 손익은 빠진다 (위 상한).
곡선의 평가액에는 원가로 들어가고(총액이 줄지 않게) 평가손익률에서는 빠진다 — `/metrics` 의 보유 평가액·보유 종목 수익과 같은 규칙이다 (ISSUES P-7).

## 날짜

가격 프레임의 평일 행이 세션이다 (`portfolio_calculator._trim_to_session` 으로 그 시장의 확정 세션까지
— 장중이면 오늘 실시간 행까지, §2.5). 거래는 그 날짜 **이후 첫 세션**에 붙는다 (주말·휴장일 거래는
다음 세션). 프레임 첫 행보다 이른 거래는 그 행 전에 이미 있던 보유로 본다 (기록과 같다 — 보관 범위
5년 밖의 매수가 첫 행에서 수백 % 로 잡히지 않게). 마지막 행보다 늦은 거래(장 전에 적은 오늘 매매·
주말 거래)는 **다음 세션 몫**이다 — r_t 에는 없고, 곡선의 마지막 점(지금 보유)에는 마지막 가격으로
들어간다 (그래야 마지막 점이 지금 보유 종목 수익과 같다).
"""
from __future__ import annotations

import hashlib
import io
import logging
import math
import os
import pickle
import random
import threading
import time
from dataclasses import dataclass, field, fields as _dc_fields
from datetime import date as _date, timedelta as _td

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

_DUST = 1e-6                       # cash_ledger.QTY_DUST 와 같은 값
TRADING_DAYS = 252                 # 연율화 · 베타·변동성 창
VOL_MIN_DAYS = 20                  # 변동성을 낼 최소 일수 (한 달)
INTERVALS = ("1w", "1m", "3m", "6m")


def _finite_pos(x) -> bool:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return False
    return math.isfinite(f) and f > 0


def _is_record(row: dict) -> bool:
    """체결이 아니라 기록인가 — ✎ 정정 · 옛 UPDATE · 보유 등록 매수."""
    from backend.db.portfolio_repo import ORIGIN_REGISTRATION
    typ = row.get("type")
    if typ in ("ADJUST", "UPDATE"):
        return True
    return typ == "ADD" and row.get("origin") == ORIGIN_REGISTRATION


def sale_share(base_qty: float, sold_qty: float) -> float:
    """그날 매도 손익 중 r_t 에 넣을 비율 — 매도 수량이 그날 기준 수량(분모에 든 주식)을 넘으면
    넘는 몫은 뺀다 (모듈 docstring '같은 날 매도의 상한'). 1DAY 카드(`price_series.portfolio_daily_change`)
    도 이 함수를 쓴다 — 두 계산이 같은 규칙이어야 카드 = 장부다."""
    if sold_qty <= _DUST:
        return 0.0
    if base_qty >= sold_qty - _DUST:
        return 1.0
    return max(0.0, base_qty) / sold_qty


@dataclass
class _Pos:
    qty: float = 0.0
    cost: float = 0.0              # 원가 합계

    @property
    def avg(self) -> float:
        return self.cost / self.qty if self.qty > _DUST else 0.0


@dataclass
class Book:
    """일별 장부 — `build_book` 의 결과. 배열은 전부 `dates` 와 같은 길이다."""
    dates: list = field(default_factory=list)                 # 'YYYY-MM-DD' (첫 거래 세션부터)
    market_value: list = field(default_factory=list)          # 그날 마감 보유 평가액 (시세 없음 = 원가)
    cost_basis: list = field(default_factory=list)            # 그날 마감 보유 원가 합계
    return_pct: list = field(default_factory=list)            # 평가손익률 % — 시세 있는 종목만, 보유 0 이면 None
    daily_return: list = field(default_factory=list)          # r_t (비율) — 없으면 None
    trades: list = field(default_factory=list)                # 거래 표식 (`trade_markers` 모양, 이름 없음)
    first_trade_date: "str | None" = None
    bench_close: dict = field(default_factory=dict)           # {지수: [그날 종가, …]} — dates 와 같은 길이
    bench_prev: dict = field(default_factory=dict)            # {지수: 첫 날 전 세션 종가 or None}
    start_row: int = 0                                        # dates[0] 의 프레임 행 (표식 위치 환산)
    # 종목별 — 툴팁 (`curve_points(holdings=True)` · `period_tickers`). dates 와 같은 길이.
    holdings: list = field(default_factory=list)              # [[(종목, 평가액, 원가, 시세 있음), …] 그날 마감]
    ticker_flows: list = field(default_factory=list)          # [{종목: (분자, 분모)}] 그날 r_t 의 종목 몫
    active: list = field(default_factory=list)                # [{종목}] 그날 r_t 에 참여 (전 세션 보유 · 당일 체결 매수)
    flow_den: list = field(default_factory=list)              # 그날 r_t 의 분모 (포트폴리오 전체)
    spinoffs: list = field(default_factory=list)              # [{ticker, date, factor}] 원가 배분한 스핀오프

    @property
    def as_of(self) -> "str | None":
        return self.dates[-1] if self.dates else None

    @property
    def is_empty(self) -> bool:
        return not self.trades and not self.dates


# ── 체결가 단위로 바꾸기 ─────────────────────────────────────────────────────────

# 분할 반영 어긋남 판정 — routers/ticker.py `_split_mismatch` 와 같은 기준. 수정 ÷ 체결가(F)는 배당만
# 담으면 1 이하이고 배당락일에 그 배당률만큼만 바뀐다. 분할(가장 작은 흔한 비율 5:4 = 1.25)은 그보다 크게 뛴다.
_SPLIT_LEVEL_TOL = 0.01    # F 가 1 을 이만큼 넘으면 (역분할이 한쪽에만 반영)
_SPLIT_JUMP = 1.2          # 이웃한 두 관측의 F 가 이보다 크게 갈리면 (분할이 한쪽에만 반영)

TRADED_FALLBACK_REASONS = {
    "unavailable": "체결가 이력을 받지 못했다",
    "empty": "출처에 체결가 이력이 없다",
    "split_mismatch": "수정 종가와 체결가 이력의 분할 반영이 어긋난다",
    "no_overlap": "체결가 이력이 장부 기간의 수정 종가와 겹치는 날이 없다",
}


def to_traded_prices(frame: "pd.DataFrame | None", raw: "dict | None",
                     tickers) -> "tuple[pd.DataFrame, dict[str, str]]":
    """장부 프레임의 종목 열을 **체결가 단위**(배당 미반영 · 분할 반영)로 바꾼 사본과 {종목: 못 바꾼 이유}.

    frame    ffill 된 수정 종가 프레임 (`routers/portfolio._ledger_frame`). 원본은 건드리지 않는다
             (메모리 캐시가 같은 객체를 다른 요청에 준다).
    raw      {종목: 체결가 종가 Series | None} (`market_data.unadjusted_closes`). 키가 없는 종목은 바꿀
             대상이 아니다 (지수·환율 — 이미 체결가).
    tickers  바꿀 종목.

    종목마다:
      · 체결가 관측이 있는 행 → 그 값.
      · 없는 행 (출처 구멍 — 야후의 NaN 종가, 마감 직후 지연) → 수정 종가 ÷ F. F = 수정 ÷ 체결가 는
        배당락일에만 바뀌므로 **다음** 관측의 F 를 쓴다 (그 사이에 배당락이 없으면 정확하다).
      · 마지막 행은 그대로다 (F = 1) — 오늘 실시간가 또는 마지막 확정 종가이고 그 뒤로 배당락이 없다.
        오늘 점·보유 평가액이 바뀌지 않는다. 그 앞의 구멍도 이 1 을 이어받는다 — 마지막 확정 세션은
        수정 종가 = 체결가다.
      · 수정 종가가 없는 행(첫 관측 전)은 그대로 비어 있다 — 곡선이 시작하는 날을 바꾸지 않는다.
    못 바꾸는 경우 그 종목은 수정 종가 그대로 두고 이유를 돌려준다 (`TRADED_FALLBACK_REASONS`):
      unavailable 출처 실패 · empty 이력 없음 · split_mismatch 두 출처의 분할 반영이 다르다 (섞으면
      보유 하나가 −90% 로 보인다 — 같은 날 값이 분할 비율만큼 갈린다) · no_overlap 체결가 이력이
      있지만 마지막 행 앞의 수정 종가와 같은 날이 하루도 없다 (출처가 다른 기간만 줬다). 이때 F 를 잴
      관측이 없어 예전에는 F = 1 로 메워 **수정 종가를 그대로 쓰면서 '체결가' 라고 말했다** (§2.3) —
      값은 그대로(수정 종가)이고 이유만 알린다. 마지막 행 앞에 수정 종가가 없는 종목(오늘 처음 생긴
      열)은 바꿀 것이 없어 이유도 없다.
    """
    if frame is None or frame.empty:
        return (frame if frame is not None else pd.DataFrame()), {}
    out = frame.copy()
    n = len(out)
    days = pd.DatetimeIndex(out.index).normalize()
    fallback: dict[str, str] = {}
    for t in dict.fromkeys(tickers or []):
        if t not in out.columns or t not in (raw or {}):
            continue
        s = raw.get(t)
        if s is None:
            fallback[t] = "unavailable"
            continue
        if len(s) == 0:
            fallback[t] = "empty"
            continue
        a = pd.to_numeric(out[t], errors="coerce").to_numpy(dtype=float)
        s = s[~s.index.duplicated(keep="last")]
        rv = pd.to_numeric(s, errors="coerce").reindex(days).to_numpy(dtype=float)
        ok = np.isfinite(a) & (a > 0) & np.isfinite(rv) & (rv > 0)
        ok[-1] = False                                    # 마지막 행은 그대로 (F = 1)
        if not ok.any() and (np.isfinite(a[:-1]) & (a[:-1] > 0)).any():
            fallback[t] = "no_overlap"
            # 경고는 호출자(`routers/portfolio._traded_basis`)가 이유와 함께 10분에 한 번 남긴다 —
            # 여기는 진단용 날짜 범위만.
            logger.info("체결가 이력이 장부 기간과 겹치지 않는다 — %s 는 수정 종가로 남긴다 "
                        "(체결가 %d개 %s~%s · 장부 %s~%s)", t, len(s),
                        s.index.min(), s.index.max(), days[0].date(), days[-1].date())
            continue
        f = np.full(n, np.nan)
        f[ok] = a[ok] / rv[ok]
        # 분할 판정은 수정 종가의 **실제 관측**에서만 — ffill 로 복제된 칸은 묵은 값이라 F 가 틀어진다.
        real = np.ones(n, dtype=bool)
        real[1:] = a[1:] != a[:-1]
        seq = list(f[ok & real]) + [1.0]                 # 맨 끝은 F = 1 (오늘·최근은 수정 = 체결가)
        if seq[:-1] and (max(seq) > 1.0 + _SPLIT_LEVEL_TOL
                         or any(max(x / y, y / x) > _SPLIT_JUMP for x, y in zip(seq, seq[1:]))):
            fallback[t] = "split_mismatch"
            continue
        f[-1] = 1.0
        fb = pd.Series(f).bfill().to_numpy(dtype=float)
        conv = np.where(ok, rv, a / fb)
        conv[-1] = a[-1]
        out[t] = conv
    return out, fallback


def _session_frame(close_df: "pd.DataFrame | None", market: str) -> pd.DataFrame:
    """세션 행만 남긴 ffill 프레임 — 그 시장의 확정 세션까지(장중이면 오늘), 평일만."""
    from backend.services.portfolio_calculator import _trim_to_session
    if close_df is None or close_df.empty or not isinstance(close_df.index, pd.DatetimeIndex):
        return pd.DataFrame()
    df = _trim_to_session(close_df, market)
    if df.empty:
        return df
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df.loc[:, ~df.columns.duplicated()]
    df = df.ffill()
    return df[df.index.dayofweek < 5]


def build_book(trade_log: "list | None", close_df: "pd.DataFrame | None", market: str = "US",
               benchmarks: "list[str] | None" = None) -> Book:
    """원장 재생 + 일별 평가 (모듈 docstring 의 정의).

    `trade_log` 는 `portfolio_repo.get_trade_log` 의 행 (CASH 행이 섞여 있어도 건너뛴다).
    `close_df` 는 보유·매도 종목과 `benchmarks` 열을 담은 종가 프레임
    (`routers/portfolio._ledger_frame` — 실시간가 주입 포함). 종목 열은 **체결가 단위**여야 한다
    (`to_traded_prices`, 모듈 docstring '가격 단위') — 거래 단가와 그대로 빼고 나눈다. 거래는
    **분할 환산을 거친 것**이어야 같은 단위다 (모듈 docstring '분할').
    `benchmarks` 의 종가는 `bench_close`·`bench_prev` 로 같이 싣는다 — 기간 막대의 지수 쪽이
    **같은 프레임·같은 세션 행**에서 잰다 (확정 전 봉·캘린더 규칙이 같다, §2.5/§2.6).

    처음부터 재생하는 기준 경로다 — 증분 재생(`resume_book`)은 이 결과와 같아야 한다.
    """
    prep = _prepare(trade_log, close_df, market)
    if prep is None:
        return Book()
    book, _ = _replay(prep, benchmarks)
    return book


# ── 증분 재생 (2026-12-08) ──────────────────────────────────────────────────────────
#
# 장중에는 실시간가가 1분마다 바뀌어 5년 재생을 통째로 다시 했다. 그런데 재생은 행 순서대로만 상태를
# 넘긴다 — 행 k 를 '마지막 행이 아닌 행' 규칙으로 처리한 뒤의 작은 상태(보유 · 단가 없는 매수 종목 · 표식)와
# 장부 배열 앞부분만 있으면 k+1 행부터 **같은 루프 본문**으로 이어 가 비트 단위로 같은 결과를 낸다.
#
# 체크포인트(`BookPrefix`)는 마지막 행 바로 앞 행(n−2)까지다. 마지막 행만 미확정(장중 실시간가 · 애프터마켓)
# 일 수 있고, 그 행에만 '마지막 행 뒤 사건(tail)' 이 붙는다.
#
# **맞는지는 시계·쓰기 이벤트가 아니라 내용 지문으로 정한다.** 과거 행의 입력이 미래 정보로 바뀌는 길이
# 많다 — 과거 거래 추가·수정·삭제 · 새 분할(과거 거래 전부의 q·price 가 바뀐다) · 스핀오프(그 전 행 전부 ÷f) ·
# 배당·분할로 수정 종가 통째 교체 · 체결가 이력의 구멍·지연·분할 어긋남(`to_traded_prices` 의 bfill·마지막
# 행 규칙) · 늦게 온 과거 관측 · 프레임 창이 밀리는 것. 그래서 루프가 실제로 읽는 입력 앞부분을 통째로 잰다:
#   · `sched_digest` — 위치 ≤ k 인 재생 일정 행 전부(분할 환산 뒤 · SPINOFF 사건 포함, 모든 필드, 그 위치)
#   · `input_digest` — 세션 인덱스[:k+1] 와 가격 행렬 px[:k+1] (체결가 변환 · 스핀오프 ÷f 뒤)
#   · 종목 집합 · s0 · 시장
# 하나라도 다르면(또는 확인이 불확실하면) 처음부터 재생한다 — 틀린 숫자보다 느린 게 낫다 (§2.3).

_PREFIX_VERSION = 1


@dataclass(frozen=True)
class BookPrefix:
    """프레임 행 0 … rows−1 (= n−2) 까지 재생한 상태 — `resume_book` 이 이어 간다. **읽기 전용.**

    배열은 그 행들의 장부 값(행 s0 … rows−1)이고, 안의 객체(종목별 튜플 목록·dict·set·표식 dict)는 이
    체크포인트를 만든 Book 과 이어 간 Book 이 함께 쓴다 — 누구도 바꾸지 않는다 (Book 도 읽기 전용이다).
    메모리도 그래서 튜플 칸만 더 든다."""
    version: int
    market: str
    rows: int                    # 덮은 세션 행 수 (절대 프레임 행 기준)
    as_of: str                   # 덮은 마지막 행(rows−1)의 날짜
    s0: int
    tickers: tuple
    sched_digest: str
    input_digest: str
    positions: tuple             # ((종목, 수량, 원가 합계), …) — 행 rows−1 처리 뒤, `tickers` 순서
    no_buy_px: frozenset
    markers: tuple               # 표식 dict (Book.trades 와 같은 객체 — 만든 뒤 아무도 바꾸지 않는다)
    dates: tuple
    market_value: tuple
    cost_basis: tuple
    return_pct: tuple
    daily_return: tuple
    holdings: tuple
    ticker_flows: tuple
    active: tuple
    flow_den: tuple


@dataclass
class ResumedBook:
    book: Book
    prefix: "BookPrefix | None"  # 이 입력의 새 체크포인트 (다음 요청이 이어 간다)
    resumed: bool                # 넘겨받은 체크포인트 끝부터 이어 계산했다
    replayed_rows: int           # 이번에 재생한 세션 행 수
    reason: "str | None" = None  # 체크포인트가 있었는데 처음부터 다시 한 이유


@dataclass
class _Prep:
    """재생 앞부분 — 일정 · 세션 프레임 · 가격 행렬(스핀오프 ÷f 뒤) · 사건 위치. 두 경로가 같이 쓴다."""
    market: str
    sched: list
    tickers: list
    frame: pd.DataFrame
    n: int
    px: np.ndarray
    col: dict
    where: list
    by_pos: dict
    s0: int
    spinoffs: list


def _prepare(trade_log, close_df, market: str) -> "_Prep | None":
    from backend.services.cash_ledger import effective_trade_log
    from backend.services.portfolio_calculator import _price_matrix

    sched = effective_trade_log(trade_log or [], market)
    if not sched:
        return None
    tickers = sorted({r["ticker"] for r in sched})

    frame = _session_frame(close_df, market)
    n = len(frame)
    px = _price_matrix(frame, tickers) if n else np.zeros((0, len(tickers)))
    col = {t: j for j, t in enumerate(tickers)}
    spins = [r for r in sched if r["type"] == "SPINOFF"]
    spinoffs = [{"ticker": r["ticker"], "date": r["date"], "factor": round(_spin_factor(r), 6)}
                for r in spins]
    if n and spins:
        # 스핀오프일 전 행을 실제 체결가로 (모듈 docstring '스핀오프')
        px = np.array(px, dtype=float, copy=True)
        for r in spins:
            f = _spin_factor(r)
            if f < 1.0:
                before = np.asarray(frame.index < pd.Timestamp(r["date"]))
                px[before, col[r["ticker"]]] /= f

    # 사건 → 세션 위치. 첫 행보다 이른 것은 -1 (이미 있던 보유), 마지막 행보다 늦은 것은 n (다음 세션).
    if n:
        # 읽을 수 없는 날짜(NaT)는 마지막 행 뒤(다음 세션 몫)로 간다 — 재생의 문자열 정렬에서도 맨 뒤다.
        dates_ts = pd.to_datetime([r["date"] for r in sched], format="%Y-%m-%d", errors="coerce")
        pos = frame.index.searchsorted(dates_ts, side="left")
        first_ts = frame.index[0]
        where = [(-1 if (d is not pd.NaT and d < first_ts) else int(p)) for d, p in zip(dates_ts, pos)]
    else:
        where = [n] * len(sched)

    by_pos: dict[int, list[dict]] = {}
    for w, r in zip(where, sched):
        by_pos.setdefault(w, []).append(r)
    starts = [w for w in where if w < n]
    s0 = (max(0, min(starts)) if starts else n - 1) if n else 0
    return _Prep(market=market, sched=sched, tickers=tickers, frame=frame, n=n, px=px, col=col,
                 where=where, by_pos=by_pos, s0=s0, spinoffs=spinoffs)


def _sched_digest(prep: _Prep, k: int) -> str:
    """위치 ≤ k 인 재생 일정 행 전부(일정 순서, 모든 필드, 그 위치)의 지문.

    pickle 로 직렬화한다 — 값과 **형**(1 · 1.0 · True 가 다르다)을 그대로 담고 되읽으면 같은 값이 나오므로
    바이트가 같으면 내용이 같다(놓치는 변화가 없다). 행마다 repr 하던 것보다 약 7배 빠르다 (3000건 27ms → 4ms).
    메모(같은 객체를 두 번 만나면 참조로 쓰기)를 끄는 fast 모드라 객체 동일성에 따라 바이트가 갈리지 않는다.
    fast 모드가 없는 파이썬이면 동일성에 따라 갈릴 수 있지만 그건 '다르다' 쪽(처음부터 재생)이라 값은 맞다.
    dict 는 넣은 순서로 쓰인다 — 일정 행은 `cash_ledger.replay_ledger` 가 같은 순서로 만든다."""
    rows = [(w, r) for w, r in zip(prep.where, prep.sched) if w <= k]
    buf = io.BytesIO()
    pk = pickle.Pickler(buf, protocol=pickle.HIGHEST_PROTOCOL)
    try:
        pk.fast = True
    except AttributeError:                       # pragma: no cover — 없어지면 느려질 뿐 값은 맞다
        pass
    pk.dump(rows)
    return hashlib.sha256(buf.getvalue()).hexdigest()


def _input_digest(prep: _Prep, k: int) -> str:
    """세션 인덱스[:k+1] 와 가격 행렬 px[:k+1] (체결가 변환 · 스핀오프 ÷f 뒤) 의 지문. NaN 은 한 모양으로."""
    h = hashlib.sha256()
    idx = prep.frame.index[:k + 1]
    h.update(repr((prep.market, tuple(prep.tickers), prep.s0, str(idx.dtype), k)).encode("utf-8"))
    h.update(np.ascontiguousarray(idx.asi8).tobytes())
    block = np.array(prep.px[:k + 1], dtype=np.float64, copy=True)
    block[np.isnan(block)] = np.nan
    h.update(np.ascontiguousarray(block).tobytes())
    return h.hexdigest()


def _replay(prep: _Prep, benchmarks: "list[str] | None", start: "BookPrefix | None" = None,
            capture: bool = False) -> "tuple[Book, BookPrefix | None]":
    """재생 루프 — 처음부터(`start` 없음) 또는 체크포인트 `start` 의 끝부터. 두 경로가 **같은 루프 본문**을
    쓴다 (따로 두면 언젠가 갈린다). `capture` 면 행 n−2 를 처리한 뒤(마지막 행 규칙 전)의 체크포인트를 같이 낸다.
    `start` 는 호출자가 이 입력과 맞는지 확인한 것이어야 한다 (`_resume_mismatch`)."""
    market = prep.market
    sched, tickers, frame, n, px, col = prep.sched, prep.tickers, prep.frame, prep.n, prep.px, prep.col
    by_pos, s0 = prep.by_pos, prep.s0

    book = Book()
    book.first_trade_date = sched[0]["date"]
    book.spinoffs = [dict(s) for s in prep.spinoffs]

    positions: dict[str, _Pos] = {t: _Pos() for t in tickers}
    no_buy_px: set[str] = set()               # 매수 단가가 비어 평단을 모르는 종목 (실현손익 None)
    markers: list[dict] = []

    def _apply(r: dict, point: "int | None", p_now: "float | None", flows: "list | None",
               tf: "dict | None" = None, act: "set | None" = None,
               base: "dict | None" = None, sales: "dict | None" = None) -> None:
        """사건 하나를 상태에 반영하고 (체결이면) 그날 r_t 의 조각을 `flows` 에 더한다.
        flows = [분자, 분모]. `tf` 는 같은 조각의 종목 몫 {종목: [분자, 분모]}, `act` 는 그날 r_t 에
        참여한 종목 (체결 매수). 표식은 체결·보유 등록만 (✎ 정정·UPDATE 는 표식이 없다).
        `base` 는 그날 r_t 의 기준 수량 {종목: 수량} (체결 매수가 늘린다), `sales` 는 그날 매도
        {종목: [수량, Σ 수량 × (매도단가 − P_D)]} — 매도 몫은 하루 사건이 끝난 뒤 기준 수량까지만
        `flows` 에 넣는다 (모듈 docstring '같은 날 매도의 상한')."""
        t, typ, q = r["ticker"], r["type"], float(r["q"] or 0)
        price = r["price"]
        p = float(price) if price is not None else 0.0
        pos = positions[t]
        record = _is_record(r)
        if typ == "ADD":
            if price is None:
                no_buy_px.add(t)
            if not record and flows is not None and act is not None and q > 0:
                act.add(t)
            if not record and flows is not None and p_now is not None and q > 0 and p > 0:
                flows[0] += q * (p_now - p)
                flows[1] += q * p
                if tf is not None:
                    f = tf.setdefault(t, [0.0, 0.0])
                    f[0] += q * (p_now - p)
                    f[1] += q * p
                if base is not None:
                    base[t] = base.get(t, 0.0) + q
            pos.cost += q * p
            pos.qty += q
            if pos.qty <= _DUST:
                pos.qty, pos.cost = 0.0, 0.0
            markers.append(_marker(r, point, "BUY", q, price, None, None, record))
        elif typ == "SOLD":
            held = pos.qty
            sold = min(q, held) if held > _DUST else 0.0
            avg = pos.avg
            realized = realized_pct = None
            if sold > 0 and price is not None and t not in no_buy_px:
                realized = (p - avg) * sold
                realized_pct = (p / avg - 1) * 100 if avg > 0 else None
            if flows is not None and p_now is not None and sold > 0 and price is not None:
                if sales is not None:
                    sl = sales.setdefault(t, [0.0, 0.0])
                    sl[0] += sold
                    sl[1] += sold * (p - p_now)
                else:
                    flows[0] += sold * (p - p_now)
                    if tf is not None:
                        tf.setdefault(t, [0.0, 0.0])[0] += sold * (p - p_now)
            if q >= held - _DUST:
                pos.qty, pos.cost = 0.0, 0.0
            else:
                pos.cost *= (1.0 - q / held)
                pos.qty -= q
            markers.append(_marker(r, point, "SELL", q, price, realized, realized_pct, False))
        elif typ == "UPDATE":
            if pos.qty > _DUST:
                pos.cost = pos.cost / pos.qty * max(0.0, q)
            pos.qty = max(0.0, q)
        elif typ == "ADJUST":
            pos.qty += q
            pos.cost += p
            if pos.qty <= _DUST:
                pos.qty, pos.cost = 0.0, 0.0
        elif typ == "SPINOFF":
            f = _spin_factor(r)
            if flows is not None and f < 1.0:
                # 넘어간 가치는 자본 반환 — 그날 이 종목의 분모(전 세션 보유분 · 그 전 날짜의 매수)에서
                # (1 − f) 몫을 빼 분자로 옮긴다. 결과 = 출처 조정 가격 수익률 (모듈 docstring '스핀오프').
                cur = tf.get(t) if tf is not None else None
                if cur is not None and cur[1] > 0:
                    moved = (1.0 - f) * cur[1]
                    cur[0] += moved
                    cur[1] -= moved
                    flows[0] += moved
                    flows[1] -= moved
                if sales is not None and t in sales and p_now is not None:
                    # 그 전 날짜의 매도(같은 행) — 체결가 × f 와 그날 종가의 차이로
                    sl = sales[t]
                    sl[1] -= (1.0 - f) * (sl[1] + sl[0] * p_now)
            pos.cost *= f

    def _value(i: int) -> tuple[float, float, float, float, bool, list]:
        """(평가액, 원가, 시세 있는 평가액, 시세 있는 원가, 보유 있음, 종목별) — 행 i 가격으로.
        종목별 = [(종목, 평가액, 원가, 시세 있음)] — 합이 앞의 평가액·원가다 (같은 값을 더했다)."""
        mv = cost = pmv = pcost = 0.0
        held = False
        per: list = []
        for t, pos_ in positions.items():
            if pos_.qty <= _DUST:
                continue
            held = True
            pr = px[i, col[t]] if i >= 0 else float("nan")
            cost += pos_.cost
            if _finite_pos(pr):
                v = pos_.qty * float(pr)
                mv += v
                pmv += v
                pcost += pos_.cost
                per.append((t, v, pos_.cost, True))
            else:
                mv += pos_.cost
                per.append((t, pos_.cost, pos_.cost, False))
        return mv, cost, pmv, pcost, held, per

    k = n - 2 if capture and n >= 2 else None
    cap: "BookPrefix | None" = None

    def _capture(rows: int) -> BookPrefix:
        """지금 상태(행 rows−1 처리 뒤)를 체크포인트로 — 컨테이너(배열·보유·표식 목록)는 사본이고 그 안의
        객체(일별 종목 튜플·종목 몫 dict·참여 frozenset·표식 dict)는 장부와 같이 쓴다 (`BookPrefix`). 이어 간
        체크포인트와 같은 행이면 그 지문을 그대로 쓴다 (`_resume_mismatch` 가 이 입력으로 다시 잰 값과 같음을 확인했다)."""
        if start is not None and start.rows == rows:
            sd, idg = start.sched_digest, start.input_digest
        else:
            sd, idg = _sched_digest(prep, rows - 1), _input_digest(prep, rows - 1)
        return BookPrefix(
            version=_PREFIX_VERSION, market=market, rows=rows,
            as_of=frame.index[rows - 1].strftime("%Y-%m-%d"), s0=s0, tickers=tuple(tickers),
            sched_digest=sd, input_digest=idg,
            positions=tuple((t, p_.qty, p_.cost) for t, p_ in positions.items()),
            no_buy_px=frozenset(no_buy_px), markers=tuple(markers),
            dates=tuple(book.dates), market_value=tuple(book.market_value),
            cost_basis=tuple(book.cost_basis), return_pct=tuple(book.return_pct),
            daily_return=tuple(book.daily_return), holdings=tuple(book.holdings),
            ticker_flows=tuple(book.ticker_flows), active=tuple(book.active),
            flow_den=tuple(book.flow_den),
        )

    if start is None:
        # 첫 행 전의 사건 — 이미 있던 보유 (그날 손익·분모 없음)
        for r in by_pos.get(-1, []):
            _apply(r, 0 if n else None, None, None)
        i0 = s0
    else:
        # 체크포인트에서 상태를 되살린다 — 새 객체로 (체크포인트를 바꾸지 않는다). 종목 순서는 `tickers`
        # (`_resume_mismatch` 가 같은 집합임을 확인했다) — 합산 순서가 처음부터 재생한 것과 같다.
        for t, qty, cost in start.positions:
            positions[t].qty, positions[t].cost = qty, cost
        no_buy_px.update(start.no_buy_px)
        markers.extend(start.markers)
        book.dates = list(start.dates)
        book.market_value = list(start.market_value)
        book.cost_basis = list(start.cost_basis)
        book.return_pct = list(start.return_pct)
        book.daily_return = list(start.daily_return)
        book.holdings = list(start.holdings)
        book.ticker_flows = list(start.ticker_flows)
        book.active = list(start.active)
        book.flow_den = list(start.flow_den)
        i0 = max(s0, start.rows)

    if n:
        book.start_row = s0
        if k is not None and i0 > k:
            cap = _capture(k + 1)
        for i in range(i0, n):
            flows = [0.0, 0.0]
            tf: dict = {}
            act: set = set()
            base: dict = {}             # 그날 r_t 의 기준 수량 — 분모에 든 주식 (같은 날 매도의 상한)
            sales: dict = {}
            # 전 세션 마감 보유분의 가격 변화 (그날 사건 전 수량, 시세가 양쪽에 있는 종목만)
            for t, pos_ in positions.items():
                if pos_.qty <= _DUST:
                    continue
                act.add(t)              # 전 세션 마감에 들고 있었다 — 시세가 없어도 '보유한 날'
                if i > 0:
                    p0, p1 = px[i - 1, col[t]], px[i, col[t]]
                    if _finite_pos(p0) and _finite_pos(p1):
                        flows[0] += pos_.qty * (float(p1) - float(p0))
                        flows[1] += pos_.qty * float(p0)
                        tf[t] = [pos_.qty * (float(p1) - float(p0)), pos_.qty * float(p0)]
                        base[t] = pos_.qty
            for r in by_pos.get(i, []):
                p1 = px[i, col[r["ticker"]]]
                _apply(r, i, float(p1) if _finite_pos(p1) else None, flows, tf, act, base, sales)
            for t, (sold_q, sold_pnl) in sales.items():
                kk = sale_share(base.get(t, 0.0), sold_q)
                if kk <= 0:
                    continue
                flows[0] += sold_pnl * kk
                tf.setdefault(t, [0.0, 0.0])[0] += sold_pnl * kk
            if i == n - 1:
                # 마지막 행보다 늦은 사건 — 다음 세션 몫. r_t 에는 넣지 않고 지금 보유(마지막 점)에만.
                for r in by_pos.get(n, []):
                    _apply(r, i, None, None)
            mv, cost, pmv, pcost, held, per = _value(i)
            # 바꿀 수 없는 모양으로 — 체크포인트와 이어 간 장부가 같은 객체를 쓴다 (`BookPrefix`)
            book.holdings.append(tuple(per))
            book.ticker_flows.append({t: (f[0], f[1]) for t, f in tf.items()})
            book.active.append(frozenset(act))
            book.flow_den.append(flows[1])
            book.dates.append(frame.index[i].strftime("%Y-%m-%d"))
            book.market_value.append(mv if held else 0.0)
            book.cost_basis.append(cost if held else 0.0)
            book.return_pct.append((pmv / pcost - 1) * 100 if held and pcost > 0 else None)
            book.daily_return.append(flows[0] / flows[1] if flows[1] > 0 else None)
            if i == k:
                cap = _capture(k + 1)
        for b in benchmarks or []:
            if b in frame.columns:
                s = pd.to_numeric(frame[b], errors="coerce").to_numpy(dtype=float)
                book.bench_close[b] = [float(v) if _finite_pos(v) else None for v in s[s0:]]
                book.bench_prev[b] = float(s[s0 - 1]) if s0 > 0 and _finite_pos(s[s0 - 1]) else None
            else:
                book.bench_close[b] = [None] * (n - s0)
                book.bench_prev[b] = None
    else:
        for r in by_pos.get(n, []):
            _apply(r, None, None, None)

    book.trades = markers
    return book, cap


def book_prefix(trade_log: "list | None", close_df: "pd.DataFrame | None", market: str = "US",
                benchmarks: "list[str] | None" = None) -> "BookPrefix | None":
    """`build_book` 과 같은 입력의 체크포인트 — 마지막 세션 행 바로 앞(n−2)까지 재생한 상태.
    재생 일정이 비었거나 세션 행이 2개 미만이면 None."""
    prep = _prepare(trade_log, close_df, market)
    if prep is None or prep.n < 2:
        return None
    _, cap = _replay(prep, benchmarks, capture=True)
    return cap


_PREFIX_ARRAYS = ("dates", "market_value", "cost_basis", "return_pct", "daily_return", "holdings",
                  "ticker_flows", "active", "flow_den")


def _prefix_broken(p: BookPrefix) -> "str | None":
    """체크포인트 자체의 모양이 맞지 않으면 그 이유 (입력과의 비교 전)."""
    if p.version != _PREFIX_VERSION:
        return f"체크포인트 판 {p.version!r} ≠ {_PREFIX_VERSION}"
    if not isinstance(p.rows, int) or p.rows < 1 or not isinstance(p.s0, int) or p.s0 < 0:
        return "체크포인트 행 수·시작 행이 잘못됐다"
    want = max(0, p.rows - p.s0)
    for name in _PREFIX_ARRAYS:
        if len(getattr(p, name)) != want:
            return f"체크포인트 배열 {name} 길이 {len(getattr(p, name))} ≠ {want}"
    if tuple(t for t, _, _ in p.positions) != tuple(p.tickers):
        return "체크포인트 보유 종목이 종목 목록과 다르다"
    return None


def _resume_mismatch(p: BookPrefix, prep: _Prep) -> "tuple[str, str] | None":
    """체크포인트가 이 입력의 앞부분과 같은가 — 다르면 (이유 코드, 이유) (처음부터 재생). 싼 비교부터.
    코드는 `resume_stats` 의 이유별 횟수 키다."""
    if p.market != prep.market:
        return "market", f"시장이 다르다 ({p.market} → {prep.market})"
    if prep.n < 2 or p.rows > prep.n - 1:
        return "rows", f"세션 행이 체크포인트보다 적다 (체크포인트 {p.rows}행 · 지금 {prep.n}행)"
    if p.tickers != tuple(prep.tickers):
        return "tickers", "종목 집합이 바뀌었다"
    if p.s0 != prep.s0:
        return "s0", f"첫 거래 세션 행이 바뀌었다 ({p.s0} → {prep.s0})"
    k = p.rows - 1
    if p.as_of != prep.frame.index[k].strftime("%Y-%m-%d"):
        return "as_of", "체크포인트 마지막 행의 날짜가 다르다"
    if p.sched_digest != _sched_digest(prep, k):
        return "sched", "체크포인트가 덮는 거래(분할 환산 · 스핀오프 포함)가 바뀌었다"
    if p.input_digest != _input_digest(prep, k):
        return "input", "체크포인트가 덮는 가격(체결가 · 스핀오프 조정)·세션이 바뀌었다"
    return None


# ── 이어 계산이 실제로 되고 있는지 (운영에서 보이게) ──────────────────────────────────
#
# 정상적인 무효화는 debug 로만 남는다. 생각하지 못한 출처가 장중에 과거 행(px[:k+1])을 틱마다 조금씩 흔들면
# 값은 맞지만 기능이 조용히 꺼진다(매 틱 처음부터). 그래서 결과를 이유별로 세고 `_STATS_LOG_EVERY` 마다
# info 한 줄을 남긴다 — 프로세스(워커)마다 따로 센다.
#   resumed 이어 계산 · first 체크포인트 없음(첫 조회·버린 항목) · empty 재생할 거래 없음 ·
#   market/rows/tickers/s0/as_of/sched/input 입력이 다름(`_resume_mismatch`) · not_prefix/broken 체크포인트가 아님·깨짐 ·
#   check_error/resume_error 확인·이어 계산 중 예외 · shadow_ok/shadow_mismatch 그림자 검증 결과

_STATS_LOG_EVERY = 600.0
_stats_lock = threading.Lock()
_stats: dict = {}
_stats_since = time.monotonic()


def _note(code: str) -> None:
    global _stats_since
    now = time.monotonic()
    with _stats_lock:
        _stats[code] = _stats.get(code, 0) + 1
        if now - _stats_since < _STATS_LOG_EVERY:
            return
        snap, span = dict(_stats), now - _stats_since
        _stats.clear()
        _stats_since = now
    resumed = snap.get("resumed", 0)
    full = sum(v for c, v in snap.items() if c not in ("resumed", "shadow_ok", "shadow_mismatch"))
    detail = " · ".join(f"{c} {v}" for c, v in sorted(snap.items()) if c != "resumed")
    logger.info("장부 증분 재생 (지난 %d초): 이어 %d · 처음부터 %d (%s)", int(span), resumed, full, detail or "-")


def resume_stats(reset: bool = False) -> dict:
    """지난 주기 로그 뒤 이유별 횟수 (위 '이어 계산이 실제로 되고 있는지'). `reset` 이면 비운다."""
    global _stats_since
    with _stats_lock:
        out = dict(_stats)
        if reset:
            _stats.clear()
            _stats_since = time.monotonic()
    return out


# ── 그림자 검증 (기본 꺼짐) ─────────────────────────────────────────────────────────
#
# `PFP_BOOK_SHADOW_RATE` (0~1, 기본 0) 의 비율로 이어 계산 결과를 처음부터 재생한 것과 **정확히**(NaN 은 NaN)
# 비교한다. 다르면 error 를 남기고 처음부터 재생한 값과 체크포인트를 쓴다 — 지문이 놓친 무효화가 있어도 그
# 요청은 맞는 값을 내고 운영자가 안다. 비용은 회당 처음부터 재생 한 번(5년·30종목 약 150ms).

def _shadow_rate_from(raw) -> float:
    if raw is None or str(raw).strip() == "":
        return 0.0
    try:
        v = float(raw)
    except (TypeError, ValueError):
        logger.warning("PFP_BOOK_SHADOW_RATE=%r 를 읽을 수 없다 — 그림자 검증을 끈다", raw)
        return 0.0
    if not math.isfinite(v):
        logger.warning("PFP_BOOK_SHADOW_RATE=%r 를 읽을 수 없다 — 그림자 검증을 끈다", raw)
        return 0.0
    return min(1.0, max(0.0, v))


_SHADOW_RATE = _shadow_rate_from(os.environ.get("PFP_BOOK_SHADOW_RATE"))


def _first_diff(a, b, path: str = "") -> "str | None":
    """두 장부 값의 첫 차이 (같으면 None) — 정확히 같아야 한다. 수는 형을 가리지 않고 값으로, NaN 은 NaN 과 같다."""
    if a is b:
        return None
    if isinstance(a, Book) and isinstance(b, Book):
        for f in _dc_fields(Book):
            d = _first_diff(getattr(a, f.name), getattr(b, f.name), f.name)
            if d:
                return d
        return None
    num = (int, float, np.integer, np.floating)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        fa, fb = float(a), float(b)
        return None if fa == fb or (fa != fa and fb != fb) else f"{path}: {a!r} ≠ {b!r}"
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return f"{path}: 키가 다르다"
        for k in a:
            d = _first_diff(a[k], b[k], f"{path}[{k!r}]")
            if d:
                return d
        return None
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            return f"{path}: 길이 {len(a)} ≠ {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = _first_diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    return None if (type(a) is type(b) and a == b) else f"{path}: {a!r} ≠ {b!r}"


def resume_book(prefix: "BookPrefix | None", trade_log: "list | None",
                close_df: "pd.DataFrame | None", market: str = "US",
                benchmarks: "list[str] | None" = None) -> ResumedBook:
    """`build_book(trade_log, close_df, market, benchmarks)` 와 같은 Book 과 이 입력의 새 체크포인트.

    `prefix` 가 이 입력의 앞부분과 같으면(위 '증분 재생' — 내용 지문) 그 뒤 행만 재생하고, 아니면 처음부터
    재생한다. 체크포인트가 아닌 값·모양이 깨진 체크포인트·이어 계산 중 예외는 경고를 남기고 처음부터 (§2.3).
    입력이 달라서(정상적인 무효화) 처음부터 하는 것은 debug 로그와 `reason` 으로만 알린다 — 횟수는
    `resume_stats` 와 주기 info 로그로 보인다. 그림자 검증이 켜져 있으면 이어 계산 결과를 대조한다."""
    prep = _prepare(trade_log, close_df, market)
    if prep is None:
        _note("empty")
        return ResumedBook(book=Book(), prefix=None, resumed=False, replayed_rows=0,
                           reason=None if prefix is None else "재생할 거래가 없다")
    reason, code = None, "first"
    if prefix is not None:
        if not isinstance(prefix, BookPrefix):
            reason, code = f"체크포인트가 아니다 ({type(prefix).__name__})", "not_prefix"
            logger.warning("장부 증분 재생: %s — 처음부터 재생한다", reason)
        else:
            try:
                reason = _prefix_broken(prefix)
                if reason is not None:
                    code = "broken"
                    logger.warning("장부 증분 재생: 깨진 체크포인트 — %s. 처음부터 재생한다", reason)
                else:
                    mm = _resume_mismatch(prefix, prep)
                    if mm is not None:
                        code, reason = mm
                        logger.debug("장부 증분 재생: %s — 처음부터 재생한다 (%s)", reason, market)
            except Exception:
                reason, code = "체크포인트 확인 중 예외", "check_error"
                logger.warning("장부 증분 재생: %s — 처음부터 재생한다", reason, exc_info=True)
            if reason is None:
                try:
                    book, cap = _replay(prep, benchmarks, start=prefix, capture=True)
                    if _SHADOW_RATE > 0 and random.random() < _SHADOW_RATE:
                        full, full_cap = _replay(prep, benchmarks, capture=True)
                        diff = _first_diff(book, full)
                        if diff is not None:
                            _note("shadow_mismatch")
                            logger.error("장부 증분 재생: 그림자 검증 불일치 — %s (%s, 체크포인트 %s까지 %d행). "
                                         "처음부터 재생한 값을 쓴다", diff, market, prefix.as_of, prefix.rows)
                            return ResumedBook(book=full, prefix=full_cap, resumed=False,
                                               replayed_rows=prep.n - prep.s0, reason="그림자 검증 불일치")
                        _note("shadow_ok")
                    _note("resumed")
                    return ResumedBook(book=book, prefix=cap, resumed=True,
                                       replayed_rows=prep.n - prefix.rows, reason=None)
                except Exception:
                    reason, code = "이어 계산 중 예외", "resume_error"
                    logger.warning("장부 증분 재생: %s — 처음부터 재생한다", reason, exc_info=True)
    _note(code)
    book, cap = _replay(prep, benchmarks, capture=True)
    return ResumedBook(book=book, prefix=cap, resumed=False,
                       replayed_rows=(prep.n - prep.s0) if prep.n else 0, reason=reason)


def _spin_factor(r: dict) -> float:
    """SPINOFF 사건의 남는 비율 f (0 < f ≤ 1). 읽을 수 없으면 1 — 원가를 바꾸지 않는다."""
    try:
        f = float(r.get("factor"))
    except (TypeError, ValueError):
        return 1.0
    return f if math.isfinite(f) and 0.0 < f <= 1.0 else 1.0


def _marker(r: dict, point: "int | None", side: str, q: float, price, realized, realized_pct,
            registration: bool) -> dict:
    """거래 표식. `qty`·`price`·`amount` 는 **사용자가 넣은 그대로**(그날 단위), `qty_adjusted`·
    `price_adjusted` 는 지금 단위(분할 환산 — 계산에 쓴 값), `split_ratio` 는 적용한 R (모듈 docstring
    '분할'). 환산을 거치지 않은 행(`split_ratio` 없음)은 둘이 같다."""
    ratio = r.get("split_ratio")
    q_raw = r.get("q_raw") if ratio is not None else q
    p_raw = r.get("price_raw") if ratio is not None else price
    q_raw = q if q_raw is None else float(q_raw)
    amount = q_raw * float(p_raw) if p_raw is not None else None
    return {
        "date": r["date"], "point": point, "ticker": r["ticker"], "side": side,
        "qty": q_raw, "price": None if p_raw is None else float(p_raw),
        "amount": None if amount is None else round(amount, 2),
        "realized_pnl": None if realized is None else round(realized, 2),
        "realized_pct": None if realized_pct is None else round(realized_pct, 4),
        "registration": registration, "id": r.get("id") or None,
        "split_ratio": 1.0 if ratio is None else float(ratio),
        "qty_adjusted": q, "price_adjusted": None if price is None else float(price),
    }


def curve_points(book: Book, holdings: bool = False) -> list[dict]:
    """곡선 점 — `[{date, return_pct, market_value, cost_basis}]`.

    `holdings=True` 면 점마다 그날 마감 보유 종목을 **압축 모양**으로 붙인다 (툴팁, 2026-12-04):
        holdings  [[k, 평가액, 원가, 평가손익률 %], …]  — k 는 `curve_tickers(book)` 의 순번,
                  평가액 큰 순. 평가손익률 = (그날 종가 × 보유수량 − 그 종목 원가) ÷ 원가 × 100.
    종목 이름을 점마다 되풀이하면 응답이 종목 수 × 일수만큼 커진다 — 종목 목록은 응답에 한 번만 싣는다
    (`routers/portfolio.get_equity_curve` 의 `holding_tickers`). 점의 `market_value`·`cost_basis` 는 그날
    종목들의 합이다 (같은 값을 더했다 — 반올림 차이만).
    **시세가 없는 종목**은 원가로 평가하고(평가액 = 원가) 평가손익률은 null — 점의 `return_pct` 에서
    빠지는 것과 같은 규칙이다 (모듈 docstring, §2.3). 보유가 0 인 날은 빈 배열.
    """
    index = {t: k for k, t in enumerate(curve_tickers(book))} if holdings else {}
    out = []
    for i, (d, rp, mv, cb) in enumerate(zip(book.dates, book.return_pct, book.market_value,
                                            book.cost_basis)):
        pt = {
            "date": d,
            "return_pct": None if rp is None else round(rp, 4),
            "market_value": round(mv, 2),
            "cost_basis": round(cb, 2),
        }
        if holdings:
            rows = book.holdings[i] if i < len(book.holdings) else []
            pt["holdings"] = [
                [index[t], round(v, 2), round(c, 2),
                 round((v / c - 1) * 100, 4) if priced and c > 0 else None]
                for t, v, c, priced in sorted(rows, key=lambda x: (-x[1], x[0]))
            ]
        out.append(pt)
    return out


def curve_tickers(book: Book) -> list[str]:
    """곡선 점의 `holdings` 가 가리키는 종목 목록 — 한 번이라도 보유한 종목, 티커 순."""
    return sorted({row[0] for day in book.holdings for row in day})


def trade_markers(book: Book, names: "dict | None" = None) -> list[dict]:
    """거래 표식 — 계약서 모양 + `point_date`(곡선에서 그 거래가 붙는 점의 날짜. 주말·휴장일·
    장 전에 적은 거래는 다음 세션, 곡선 끝보다 늦으면 마지막 점, 곡선이 없으면 None) ·
    `registration`(보유 등록 — 체결이 아니라 '이미 갖고 있다' 는 신고) · `id`(거래 내역의 행) ·
    분할 환산 `split_ratio`·`qty_adjusted`·`price_adjusted` (`qty`·`price`·`amount` 는 입력 그대로 —
    `_marker`). 실현 손익·수익률은 단위와 무관하다 (원가 q × p 가 환산에도 그대로라서)."""
    names = names or {}
    out = []
    for m in book.trades:
        pt = m["point"]
        pdate = None
        if pt is not None and book.dates:
            pdate = book.dates[max(0, min(pt - book.start_row, len(book.dates) - 1))]
        out.append({
            "date": m["date"], "point_date": pdate, "ticker": m["ticker"],
            "name": names.get(m["ticker"], m["ticker"]), "side": m["side"],
            "qty": m["qty"], "price": m["price"], "amount": m["amount"],
            "realized_pnl": m["realized_pnl"], "realized_pct": m["realized_pct"],
            "registration": m["registration"], "id": m["id"],
            "split_ratio": m["split_ratio"], "qty_adjusted": m["qty_adjusted"],
            "price_adjusted": m["price_adjusted"],
        })
    return out


# ── 기간 수익 ──────────────────────────────────────────────────────────────────

def compound(rs) -> "float | None":
    """Π(1 + r) − 1. 값이 하나도 없으면 None (0% 로 위장하지 않는다)."""
    vals = [r for r in rs if r is not None]
    if not vals:
        return None
    f = 1.0
    for r in vals:
        f *= (1.0 + r)
    return f - 1.0


def trailing_return(book: Book, sessions: int) -> "float | None":
    """최근 `sessions` 세션의 시간가중 수익률 (비율). 그 창이 첫 거래 세션 전으로 넘어가면 None —
    그때는 보유가 없었다 (1WEEK 가 사흘치 값을 '한 주' 라고 부르지 않게)."""
    if len(book.daily_return) < sessions + 1:
        return None
    return compound(book.daily_return[-sessions:])


def period_bounds(d: _date, interval: str) -> tuple[_date, _date]:
    """날짜 d 가 든 기간의 [시작, 끝] — 1w 월~금 · 1m 달력 월 · 3m 분기 · 6m 반기."""
    if interval == "1w":
        mon = d - _td(days=d.weekday())
        return mon, mon + _td(days=4)
    months = {"1m": 1, "3m": 3, "6m": 6}[interval]
    m0 = (d.month - 1) // months * months + 1
    start = _date(d.year, m0, 1)
    m1 = m0 + months
    end = (_date(d.year + 1, 1, 1) if m1 > 12 else _date(d.year, m1, 1)) - _td(days=1)
    return start, end


def period_label(start: _date, interval: str) -> str:
    """막대 이름 — 1w '11/03 주' · 1m '2026.10' · 3m '2026 Q4' · 6m '2026 H2'."""
    if interval == "1w":
        return f"{start.month:02d}/{start.day:02d} 주"
    if interval == "1m":
        return f"{start.year}.{start.month:02d}"
    if interval == "3m":
        return f"{start.year} Q{(start.month - 1) // 3 + 1}"
    return f"{start.year} H{(start.month - 1) // 6 + 1}"


def period_returns(book: Book, interval: str, today: _date,
                   benchmarks: "list[str] | None" = None,
                   names: "dict | None" = None) -> list[dict]:
    """기간별 막대 — 첫 거래 세션이 든 기간부터 `today` 가 든 기간까지.

    · `portfolio_pct` — 그 기간 세션들의 Π(1 + r_t) − 1 (%). 보유가 없던 기간은 None.
    · `tickers` — 그 기간 종목별 몫 (`period_tickers`, 툴팁 2026-12-04). `names` 는 {티커: 이름}.
    · `benchmarks` — {지수: %}. 같은 프레임의 종가로, 기간 직전 세션 종가 → 기간 마지막 세션 종가
      (진행 중이면 오늘 실시간가). 첫 기간은 첫 거래 세션 직전 종가부터 (포트폴리오와 같은 출발).
      기준 종가가 없으면 None.
    · `start` — 그 기간의 첫 날, 첫 기간은 첫 거래 세션. `end` — 그 기간의 끝, 진행 중이면 오늘.
    · `partial` — 기간이 아직 안 끝났다 (끝 ≥ 오늘 — 끝나는 날 당일도 진행 중으로 본다).
    """
    if interval not in INTERVALS:
        raise ValueError(f"모르는 간격: {interval!r}")
    if not book.dates:
        return []
    days = [_date.fromisoformat(d) for d in book.dates]
    first = days[0]
    out: list[dict] = []
    start, end = period_bounds(first, interval)
    while start <= today:
        idx = [i for i, d in enumerate(days) if start <= d <= end]
        port = compound([book.daily_return[i] for i in idx])
        bench: dict = {}
        for b in benchmarks or []:
            closes = book.bench_close.get(b) or []
            val = None
            if idx and closes:
                last = closes[idx[-1]]
                base = closes[idx[0] - 1] if idx[0] > 0 else book.bench_prev.get(b)
                if last is not None and base:
                    val = round((last / base - 1) * 100, 4)
            bench[b] = val
        # 끝나는 날이 오늘이면 아직 진행 중이다 — 오늘 세션이 끝났는지(장 마감·종가 확정)를 여기서
        # 가르지 않는다. 다음 날부터 확정 막대다.
        partial = end >= today
        out.append({
            "start": max(start, first).isoformat(),
            "end": (today if partial else end).isoformat(),
            "label": period_label(start, interval),
            "partial": partial,
            "portfolio_pct": None if port is None else round(port * 100, 4),
            "benchmarks": bench,
            "tickers": period_tickers(book, idx, names),
        })
        start, end = period_bounds(end + _td(days=1 if interval != "1w" else 3), interval)
    return out


def period_tickers(book: Book, idx: list, names: "dict | None" = None) -> list[dict]:
    """기간(장부 행 `idx`) 하나의 종목별 몫 — `[{ticker, name, pct, contribution_pct, partial_hold}]`.

    · `pct` — 그 종목만 떼어 잰 **시간가중 수익률** (%): 그 종목이 r_t 에 들어간 날들의 종목 몫
      r_t,종목 = 분자_종목 ÷ 분모_종목 을 Π(1 + r) − 1 로 잇는다. 분자·분모는 포트폴리오 r_t 와 같은 식
      (모듈 docstring)을 그 종목에만 적용한 것 — 전 세션 보유분은 q × (P_D − P_{D−1}) ÷ q × P_{D−1},
      매수일은 (종가 − 체결가) ÷ 체결가, 매도일은 (체결가 − 전일 종가). 기간 내내 매매 없이 들고만
      있었다면 가격 수익률(기간 끝 종가 ÷ 기간 직전 종가 − 1)과 같다. 시세가 없는 날은 건너뛰고, 그런
      날밖에 없으면 None (§2.3).
    · `contribution_pct` — 그 기간 포트폴리오 수익률 중 이 종목 몫 (%p). 날마다 분자_종목 ÷ 분모_전체 에
      그 기간 그 날 전까지의 포트폴리오 누적 성장 Π(1 + r_s) 를 곱해 더한다:
          기여_종목 = Σ_D (분자_종목,D ÷ 분모_D) × Π_{s<D}(1 + r_s)
      r_D = Σ_종목 분자_종목,D ÷ 분모_D 이므로 종목 기여의 합이 정확히 막대의 `portfolio_pct` 다
      (Π(1 + r) − 1 = Σ_D r_D × Π_{s<D}(1 + r_s)). 포트폴리오 r_t 가 없는 날은 막대처럼 건너뛴다.
    · `partial_hold` — 기간의 일부만 보유했다: 포트폴리오 r_t 가 있는 날 중 이 종목이 r_t 에 참여하지
      않은 날(전 세션 마감에 없었고 그날 체결 매수도 없음)이 있다. 기간 중에 사거나 다 판 종목이다.
      첫 기간은 첫 거래 세션부터라 그날 산 종목은 '일부' 가 아니다.
    대상은 기간 중 하루라도 r_t 에 참여했거나 마감에 들고 있던 종목. 정렬은 `pct` 큰 순(None 은 뒤).
    """
    if not idx or not book.ticker_flows:
        return []
    names = names or {}
    seen: set = set()
    for i in idx:
        seen |= book.active[i]
        seen |= {row[0] for row in book.holdings[i]}
    counted = [i for i in idx if book.daily_return[i] is not None]
    out = []
    for t in sorted(seen):
        growth = 1.0           # 그 종목
        port_growth = 1.0      # 포트폴리오 (그 날 전까지)
        has_r = False
        contrib = 0.0
        has_c = False
        for i in idx:
            f = book.ticker_flows[i].get(t)
            if f is not None and f[1] > 0:
                growth *= 1.0 + f[0] / f[1]
                has_r = True
            r = book.daily_return[i]
            if r is None:
                continue
            den = book.flow_den[i]
            if f is not None and den > 0:
                contrib += f[0] / den * port_growth
                has_c = True
            port_growth *= 1.0 + r
        partial = any(t not in book.active[i] for i in counted)
        pct = (growth - 1.0) * 100 if has_r else None
        out.append({
            "ticker": t, "name": names.get(t, t),
            "pct": None if pct is None or not math.isfinite(pct) else round(pct, 4),
            "contribution_pct": round(contrib * 100, 4) if has_c and math.isfinite(contrib) else None,
            "partial_hold": partial,
        })
    out.sort(key=lambda x: (x["pct"] is None, -(x["pct"] or 0.0), x["ticker"]))
    return out


# ── 베타 · 변동성 · 알파 ─────────────────────────────────────────────────────────

def risk_stats(book: Book, benchmark: str) -> dict:
    """보유 종목 일별 수익률(r_t)로 잰 베타·변동성, 그리고 첫 거래 이후 알파.

    · 변동성 — 최근 `TRADING_DAYS` 개 r_t 의 표준편차(표본) × √252, % (최소 `VOL_MIN_DAYS` 일)
    · 베타 — 같은 날의 기준 지수 일수익률에 대한 회귀 기울기 cov(r, b)/var(b), 최근 252 쌍
      (최소 `portfolio_calculator.BETA_MIN_OVERLAP` 쌍, 지수 분산 하한 `BETA_MIN_VARIANCE`)
    · 알파 — 첫 거래 세션부터의 Π(1 + r_t) − 1 에서 같은 구간 지수 수익률을 뺀 %p
    값을 못 내면 None — 일수가 모자란 것은 '모름' 이지 0 이 아니다 (§2.3).
    """
    from backend.services.portfolio_calculator import BETA_MIN_OVERLAP, BETA_MIN_VARIANCE
    r = book.daily_return
    out = {"volatility_pct": None, "volatility_days": 0, "portfolio_beta": None,
           "beta_days": 0, "alpha_vs_benchmark": None}
    vals = [x for x in r if x is not None][-TRADING_DAYS:]
    out["volatility_days"] = len(vals)
    if len(vals) >= VOL_MIN_DAYS:
        sd = float(np.std(np.asarray(vals, dtype=float), ddof=1))
        if math.isfinite(sd):
            out["volatility_pct"] = round(sd * math.sqrt(TRADING_DAYS) * 100, 4)

    closes = book.bench_close.get(benchmark) or []
    if closes:
        prevs = [book.bench_prev.get(benchmark)] + closes[:-1]
        pairs = []
        for ri, c, p in zip(r, closes, prevs):
            if ri is None or c is None or not p:
                continue
            pairs.append((ri, c / p - 1))
        pairs = pairs[-TRADING_DAYS:]
        out["beta_days"] = len(pairs)
        if len(pairs) >= BETA_MIN_OVERLAP:
            a = np.asarray(pairs, dtype=float)
            var_b = float(np.var(a[:, 1], ddof=1))
            if math.isfinite(var_b) and var_b > BETA_MIN_VARIANCE:
                beta = float(np.cov(a[:, 0], a[:, 1], ddof=1)[0, 1]) / var_b
                if math.isfinite(beta):
                    out["portfolio_beta"] = round(beta, 4)
        port = compound(r)
        base = book.bench_prev.get(benchmark) or closes[0]
        last = next((c for c in reversed(closes) if c is not None), None)
        if port is not None and base and last is not None and len(book.dates) >= 2:
            a_val = (port - (last / base - 1)) * 100
            if math.isfinite(a_val):
                out["alpha_vs_benchmark"] = round(a_val, 4)
    return out
