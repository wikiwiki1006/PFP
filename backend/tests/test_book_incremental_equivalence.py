"""
장부 증분 재생 — 동등성 테스트 (구현 **전에** 먼저, 2026-12-08)

포트폴리오 화면의 장부(`holdings_returns.build_book`)는 거래 기록 전체(최대 5년)를 매번 처음부터 재생한다.
장중에는 실시간가가 1분마다 바뀌어 5년 재생을 통째로 다시 한다. 목표(운영자 승인): **마지막 행 앞까지의
재생 결과(접두 상태)를 기억하고 마지막 행만 다시 계산한다.** 결과는 전체 재계산과 **완전히 같아야** 한다.

이 파일의 기준(oracle)은 언제나 지금의 `build_book` — 처음부터 다시 재생한 결과다. 증분 API 는 아직 없다.
그래서 증분 API 를 부르는 테스트는 지금 "증분 API 없음" 으로 **실패**하고(의도), 검출력 테스트(`test_power_*`)와
라우터 응답 동등성(`test_router_oracle_*`)은 지금도 통과한다 — 바뀐 입력이 실제로 결과를 바꾸는지(테스트에 이빨이
있는지), 캐시를 거친 응답이 새로 만든 응답과 같은지를 지금 코드로 고정한다.

## 계약 (구현자가 만든다)

### (a)·(b) `backend/services/holdings_returns.py`

    BookPrefix
        마지막 세션 행 **바로 앞 행까지**(프레임 행 0 … n−2) 재생한 상태. 행 n−2 는 '마지막 행이 아닌 행' 규칙으로
        계산돼 있어야 한다 — 마지막 행 뒤 사건(tail)은 섞이지 않는다 (`build_book` 의 `i == n - 1` 분기).
        읽기 전용 — `resume_book` 은 이 객체와 그 안의 어떤 리스트·dict·Book 도 바꾸지 않는다.
        dataclass(또는 `__dict__` 를 가진 일반 객체)이고 `copy.deepcopy` 가 된다 (락·파일 등을 담지 않는다).
        공개 속성:
          market  'US' | 'KR' — 만든 시장
          rows    덮은 세션 행 수 = n − 1 (절대 프레임 행 기준. 행 0 … rows−1 을 재생했다)
          as_of   덮은 마지막 행(n−2)의 날짜 'YYYY-MM-DD'
        무엇을 지문으로 들고 있을지는 구현자 몫이지만, **루프가 읽는 입력 전부**를 덮어야 한다 — 위치 ≤ n−2 의 재생
        일정(분할 환산 뒤 q·price·split_ratio·유형·origin·id·SPINOFF factor …), 세션 프레임 인덱스와 가격 px[:n−1]
        (체결가 변환·스핀오프 ÷f 뒤), 종목 집합·s0·시장. 설계 지도 '추천안 A'.

    book_prefix(trade_log, close_df, market="US", benchmarks=None) -> BookPrefix | None
        `build_book` 과 같은 인자. 재생 일정이 비었거나 세션 행이 2개 미만이면 None.

    resume_book(prefix, trade_log, close_df, market="US", benchmarks=None) -> ResumedBook
        `build_book(trade_log, close_df, market, benchmarks)` 와 **같은 Book** 을 낸다 — 응답에 나가는 모든 파생값
        (곡선·표식·기간 막대·trailing·위험 지표·종목별 몫 …)이 정확히 같다(부동소수 1e-12 상대오차까지, None 은 None).
        prefix 가 이 입력의 앞부분과 같으면 prefix 뒤 행만 재생하고, 아니면 처음부터 재생한다.
        prefix=None 이면 처음부터 (resumed False, reason None).
        BookPrefix 가 아닌 값·깨진 체크포인트(모양이 맞지 않거나 이어 계산 중 예외)는 `logger.warning` 을 남기고
        처음부터 재생한다 — 조용히 넘어가지 않는다 (§2.3).
        resumed=True 경로는 `build_book`·`book_prefix` 를 부르지 않는다 (접두 상태를 다시 만들지 않는다 — 테스트가
        모듈 속성을 가로채 센다).

    ResumedBook (dataclass 또는 NamedTuple)
        book           Book — 위 동등성
        prefix         BookPrefix | None — **이 입력**의 새 체크포인트 (`book_prefix(같은 입력)` 과 같은 rows·as_of·market).
                       다음 요청이 이것으로 이어 간다.
        resumed        bool — True = 넘겨받은 prefix 의 끝(prefix.rows)부터 이어 계산했다 (v1: 체크포인트 하나)
        replayed_rows  int — 이번에 실제로 재생한 세션 행 수. resumed 면 n − prefix.rows
        reason         str | None — 처음부터 다시 한 이유 (prefix 가 있었는데 resumed=False 일 때 필수, 로그용)

### (c) `backend/routers/portfolio.py` — 공유 장부 캐시

    · `_BookEntry.prefix: BookPrefix | None` (기본 None). 키는 지금처럼 (uid, market) 이고 프로세스 메모리에만 둔다
      (§2.1·§2.2 — 공용 캐시 금지). 다른 사용자·다른 시장 항목의 prefix 를 넘기지 않는다.
    · `_shared_book` 이 같은 원장 지문·다른 가격 지문을 만나면(장중 틱·세션 경계 이동) 프레임을 다시 만들고
      `holdings_returns.resume_book(그 항목의 prefix, 환산 뒤 거래, 장부 프레임, market, benchmarks)` 로 장부를 만든다
      (모듈 속성으로 부른다 — 테스트가 가로챈다). 결과의 `.prefix` 를 새 항목에 둔다. 처음 만드는 장부도 prefix 를 남긴다.
    · 원장이 바뀌면(다른 인스턴스의 쓰기 포함) 옛 prefix 를 버리거나, 넘기더라도 resume_book 이 재생 일정 지문으로
      거절해야 한다 — 과거(≤ n−2) 일정이 바뀌었는데 resumed=True 가 나오면 안 된다. `_book_forget` 은 prefix 도 버린다.
    · 응답(/metrics·/equity-curve·/period-returns 네 간격·/holdings-detail)은 `_book_clear()` 뒤 새로 만든 응답과 같다
      (split_unavailable·price_basis·adjusted_tickers·spinoffs·session·as_of 포함).

## 시나리오

  01 장중 틱 — 실시간가만 바뀜 → 이어 계산 = 전체, 이어 계산 경로(build_book·book_prefix 호출 0), 연쇄 틱,
     같은 체크포인트로 두 번 이어 계산해도 체크포인트·앞 결과 불변. 값 그대로(무변화)도 이어 계산.
  02 과거 매수 추가(한 달 전)          → 다시 재생, 같음
  03 과거 매매 수정(수량·가격·날짜·오늘로/오늘에서 날짜 이동) → 다시 재생, 같음
  04 과거 매매 삭제 · ADJUST 삭제 · 과거 ADJUST/보유 등록 추가 → 다시 재생, 같음
  05 오늘 매매 추가(매수·매도·장 전 매매=마지막 행 뒤) → 같음 (이어 가도 되고 다시 해도 된다 — 값만 같으면)
  06 과거 가격 교체 — 과거 종가 정정 · 배당 재조정 + 체결가 구멍 · 체결가 이력 출처 실패→회복 · 분할 반영 어긋남→해소
     → 다시 재생, 같음. 체결가가 전부 있는 배당 재조정 · 체결가 지연 해소 → 같음 (루프 입력이 안 바뀌면 이어 가도 된다)
  07 분할 — 과거 분할을 새로 앎(출처 실패→회복, 이력 없음→생김) · 오늘 분할 → 다시 재생, 같음
  08 스핀오프 — 과거 스핀오프를 새로 앎 → 다시 재생. 오늘 스핀오프 · 오늘 스핀오프 + 오늘 매도 → 같음
  09 확정 경계 — 미국 09:29→09:31(행 +1) · 15:59→16:01 · 조기 폐장 12:59→13:01 · 한국 08:59→09:01(행 +1) ·
     15:59→16:01 KST · 주말(금 20:30→토) · 휴장일(추수감사절→다음 날, 행 +2) → 이어 계산, 접두 상태가 행 수만큼 늘어남
  10 시장 분리 — 미국 체크포인트로 한국 입력을 이어 가지 않는다 (함수 수준 + 라우터 수준)
  11 사용자 분리 — 라우터: 같은 원장·같은 가격이라도 다른 사용자의 체크포인트를 쓰지 않는다
  12 빈 포트폴리오 · 전량 매도 · 시세 없는 종목(원가 평가) · 실시간가 실패 칸 · 단가 없는 매수가 경계를 넘김 ·
     오늘 거래만 있는 장부(s0 = n−1) · 오늘 같은 날 등록 + 매도(sale_share) · 깨진 체크포인트(경고)
  13 두 시장 종목이 한 프레임에 — 다른 시장 종목의 마지막 칸만 바뀜 → 이어 계산 · 마지막 행 앞 칸에 늦은 확정 종가 → 다시 재생
  14 프레임 창 이동(첫 행이 빠짐) · 새 종목 → 같음

검출력(`test_power_*`, 지금 통과): 같은 입력이면 전체 재계산끼리 같다 · 무효화 시나리오마다 A 와 B 의 전체 결과가 다르다 ·
**낡은 체크포인트를 그대로 쓴 결과**(A 의 마지막 행 앞까지 + B 의 그 뒤 — 근사)가 B 의 전체 결과와 다르다 —
캐시가 무효화를 놓치면 동등성 비교가 잡는다는 뜻이다 · 시계 경계에서 세션 행 수가 정말 바뀐다(또는 안 바뀐다).

외부 네트워크·실DB 없이 돈다. 시계는 `market_calendar.now_et` 를 고정한다 (now_kst 는 그것에서 나온다).
"""
from __future__ import annotations

import copy
import dataclasses
import logging
import math
import numbers
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import holdings_returns as hr
from backend.services import splits as sp

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
REL = 1e-12
MARKETS = ("US", "KR")
TODAY = date(2026, 12, 8)                      # 화요일
_IDX = pd.bdate_range("2026-03-02", "2026-12-08")

SPEC = {
    "US": {"tickers": ["AAPL", "MSFT", "NVDA"], "starts": [180.0, 410.0, 120.0], "dp": 2,
           "benches": ["^GSPC", "^IXIC"], "bench_starts": [5000.0, 16000.0],
           "extra": {"^VIX": 15.0}, "foreign": ("005930.KS", 70000.0, 0), "seed": 7},
    "KR": {"tickers": ["005930.KS", "000660.KS", "035420.KS"], "starts": [70000.0, 180000.0, 200000.0],
           "dp": 0, "benches": ["^KS11", "^KQ11"], "bench_starts": [2600.0, 850.0],
           "extra": {}, "foreign": ("AAPL", 180.0, 2), "seed": 11},
}
NAMES = {t: f"{t} 이름" for m in SPEC.values() for t in m["tickers"] + [m["foreign"][0]]}
NAMES["ZZZZ"] = "ZZZZ 이름"


# ── 시계 ────────────────────────────────────────────────────────────────────────

def _et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


def _kst(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=KST).astimezone(ET)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """시계 고정 — 기본은 2026-12-08 11:00 ET (미국 장중 → 오늘 행 포함, 한국 12-09 01:00 KST → 12-08 까지).
    KRX 캘린더는 평일로 (DB·출처에 나가지 않게)."""
    from backend.services import market_calendar as mc
    holder = {"now": _et(2026, 12, 8, 11, 0)}
    monkeypatch.setattr(mc, "now_et", lambda: holder["now"])
    weekdays = frozenset(d.date() for d in pd.bdate_range("2024-01-01", "2027-12-31"))
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: weekdays)
    return holder


# ── 합성 세계 — 실제 체결가 · 배당 · 체결가 이력 · 분할·스핀오프 이력 · 원장 ───────────────

@dataclasses.dataclass
class World:
    market: str
    prices: pd.DataFrame                    # 실제 체결가 (지수 포함). 마지막 행 = 오늘(실시간가)
    log: list                               # 원본 거래 기록 (환산 전)
    divs: dict = dataclasses.field(default_factory=dict)         # {종목: [(배당락일, F)]} 그 전 수정 종가 = 체결가 × F
    raw_holes: dict = dataclasses.field(default_factory=dict)    # {종목: [날짜]} 체결가 이력 구멍
    raw_bump: dict = dataclasses.field(default_factory=dict)     # {(종목, 날짜): 배수} 체결가 이력만 고친다
    raw_mode: dict = dataclasses.field(default_factory=dict)     # {종목: 'none' (출처 실패) | 'mismatch' (분할 반영 어긋남)}
    split_events: dict = dataclasses.field(default_factory=dict)  # {종목: [(날짜, 비율)]} 장부가 아는 분할
    split_status: dict = dataclasses.field(default_factory=dict)  # {종목: 상태} 기본 ok
    spinoffs: dict = dataclasses.field(default_factory=dict)      # {종목: [(날짜, f)]} 장부가 아는 스핀오프
    source_spins: dict = dataclasses.field(default_factory=dict)  # {종목: [(날짜, f)]} 출처가 가격에 반영한 스핀오프


@dataclasses.dataclass
class Inp:
    """장부 입력 한 벌 — `build_book` 에 그대로 들어간다."""
    market: str
    trades: list                 # 분할 환산 뒤 (`SplitInfo.adjust`)
    frame: pd.DataFrame          # 체결가로 바꾼 장부 프레임 (`to_traded_prices` 뒤, 자르기 전)
    benches: list
    today: date


@dataclasses.dataclass
class Case:
    a: Inp
    b: Inp
    expect: "bool | None"        # True 이어 계산해야 · False 다시 재생해야 · None 값만 같으면
    at_a: "datetime | None" = None
    at_b: "datetime | None" = None


def _walk(rng, n, start, dp):
    v = start * np.exp(np.cumsum(rng.normal(0.0004, 0.012, n)))
    return np.round(v, dp)


def _t(i, d, ticker, typ, q, price, origin="user", memo=None):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "origin": origin, "memo": memo}


def _p(w, t, d, k=1.0):
    dp = 0 if t.endswith((".KS", ".KQ")) else 2
    return round(float(w.prices[t].asof(pd.Timestamp(d))) * k, dp)


def _base_world(market: str) -> World:
    s = SPEC[market]
    rng = np.random.default_rng(s["seed"])
    n = len(_IDX)
    data = {}
    for t, v0 in zip(s["tickers"], s["starts"]):
        data[t] = _walk(rng, n, v0, s["dp"])
    for b, v0 in zip(s["benches"], s["bench_starts"]):
        data[b] = _walk(rng, n, v0, 2)
    for b, v0 in s["extra"].items():
        data[b] = _walk(rng, n, v0, 2)
    ft, fv, fdp = s["foreign"]
    data[ft] = _walk(rng, n, fv, fdp)
    w = World(market=market, prices=pd.DataFrame(data, index=_IDX), log=[])
    T0, T1, T2 = s["tickers"]
    w.log = [
        _t(1, "2026-02-16", T0, "ADD", 10, _p(w, T0, "2026-03-02", 0.95)),    # 프레임 첫 행 전 (이미 있던 보유)
        _t(2, "2026-03-04", T1, "ADD", 6, _p(w, T1, "2026-03-04")),
        _t(3, "2026-03-04", T0, "SOLD", 2, _p(w, T0, "2026-03-04", 1.01)),
        _t(4, "2026-04-04", T2, "ADD", 8, _p(w, T2, "2026-04-03")),           # 토요일 → 다음 세션
        _t(5, "2026-05-12", T0, "ADD", 5, _p(w, T0, "2026-05-12", 0.9), origin="registration"),
        _t(6, "2026-05-12", T0, "SOLD", 3, _p(w, T0, "2026-05-12", 1.005)),   # 같은 날 등록 + 매도 (sale_share)
        _t(7, "2026-06-15", T1, "ADJUST", 1, _p(w, T1, "2026-06-15"), memo="보유 정정"),
        _t(8, "2026-07-01", T2, "SOLD", 8, _p(w, T2, "2026-07-01")),          # 전량 매도
        _t(9, "2026-07-20", T2, "ADD", 4, None),                             # 단가 없음 (no_buy_px)
        _t(10, "2026-08-03", T2, "SOLD", 2, _p(w, T2, "2026-08-03")),        # 실현 손익 None
        _t(11, "2026-09-10", T0, "ADD", 2, _p(w, T0, "2026-09-10")),
        _t(12, "2026-10-14", T1, "ADD", 3, _p(w, T1, "2026-10-14")),
        _t(13, "2026-11-20", T1, "SOLD", 2, _p(w, T1, "2026-11-20")),
        _t(14, "2026-12-07", T0, "SOLD", 1, _p(w, T0, "2026-12-07")),        # 행 n−2 — 체크포인트 경계 행
    ]
    w.divs = {T1: [("2026-08-14", 0.985)], T0: [("2026-05-08", 0.995)]}
    return w


_WORLD_CACHE: dict = {}


def _world(market: str) -> World:
    if market not in _WORLD_CACHE:
        _WORLD_CACHE[market] = _base_world(market)
    return copy.deepcopy(_WORLD_CACHE[market])


def _tk(market):
    return SPEC[market]["tickers"]


def _eligible(w: World) -> list:
    from backend.services.market_data import traded_close_eligible
    return sorted(t for t in {r["ticker"] for r in w.log}
                  if t in w.prices.columns and traded_close_eligible(t))


def _source(w: World) -> "tuple[pd.DataFrame, dict]":
    """출처가 주는 것 — 수정 종가 프레임(배당·스핀오프 조정, 마지막 행 = 실시간가)과 체결가 이력(확정 봉만)."""
    adj = w.prices.astype(float).copy()
    spin_adj = adj.copy()
    for t, evs in w.divs.items():
        for d, f in evs:
            m = adj.index < pd.Timestamp(d)
            adj.loc[m, t] = adj.loc[m, t] * f
    for t, evs in w.source_spins.items():
        for d, f in evs:
            m = adj.index < pd.Timestamp(d)
            adj.loc[m, t] = adj.loc[m, t] * f
            spin_adj.loc[m, t] = spin_adj.loc[m, t] * f
    raw: dict = {}
    for t in _eligible(w):
        mode = w.raw_mode.get(t)
        if mode == "none":
            raw[t] = None
            continue
        s = spin_adj[t].iloc[:-1].copy()            # 확정 봉만 — 오늘(실시간) 행은 체결가 이력에 없다
        for (tk, d), k in w.raw_bump.items():
            if tk == t:
                s.loc[pd.Timestamp(d)] = s.loc[pd.Timestamp(d)] * k
        s = s.drop([pd.Timestamp(d) for d in w.raw_holes.get(t, [])], errors="ignore")
        if mode == "mismatch":
            s.iloc[:40] = s.iloc[:40] * 4.0          # 앞부분에 분할이 반영 안 된 체결가 이력
        raw[t] = s
    return adj, raw


def _split_info(w: World) -> "sp.SplitInfo":
    tickers = sorted({r["ticker"] for r in w.log})
    return sp.SplitInfo(events={t: list(v) for t, v in w.split_events.items()},
                        status={t: w.split_status.get(t, sp.STATUS_OK) for t in tickers},
                        spinoffs={t: list(v) for t, v in w.spinoffs.items()})


def _inp(w: World, today: "date | None" = None) -> Inp:
    adj, raw = _source(w)
    frame, _ = hr.to_traded_prices(adj, raw, _eligible(w))
    trades = _split_info(w).adjust(copy.deepcopy(w.log))
    return Inp(w.market, trades, frame, list(SPEC[w.market]["benches"]), today or TODAY)


def _tick(w: World, k: float = 1.01, bench_k: float = 1.002) -> World:
    """실시간가 한 번 — 오늘(마지막) 행의 보유 종목·지수 값이 바뀐다."""
    s = SPEC[w.market]
    dp = s["dp"]
    for t in s["tickers"]:
        w.prices.iloc[-1, w.prices.columns.get_loc(t)] = round(float(w.prices[t].iloc[-1]) * k, dp)
        k = 1.0 + (k - 1.0) * 0.5
    for b in s["benches"]:
        w.prices.iloc[-1, w.prices.columns.get_loc(b)] = round(float(w.prices[b].iloc[-1]) * bench_k, 2)
    return w


def _upto(w: World, day: str) -> World:
    w.prices = w.prices[w.prices.index <= pd.Timestamp(day)].copy()
    w.log = [r for r in w.log if r["date"] <= day]
    return w


def _next_id(w: World) -> int:
    return max([r["id"] for r in w.log] + [0]) + 1


# ── 비교 ────────────────────────────────────────────────────────────────────────

def _diff(a, b, path="$"):
    """첫 차이를 문장으로 (같으면 None). 부동소수는 정확히 같거나 상대오차 1e-12, NaN 은 NaN 과 같다.
    list·tuple 은 서로 바꿔 써도 된다 (응답 JSON 이 같다). set 은 set 으로."""
    if a is b:
        return None
    if a is None or b is None:
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, bool) or isinstance(b, bool):
        return None if isinstance(a, bool) and isinstance(b, bool) and a == b else f"{path}: {a!r} != {b!r}"
    if isinstance(a, numbers.Real) and isinstance(b, numbers.Real):
        fa, fb = float(a), float(b)
        if fa == fb or (math.isnan(fa) and math.isnan(fb)) or math.isclose(fa, fb, rel_tol=REL, abs_tol=0.0):
            return None
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, (pd.DataFrame, pd.Series)) or isinstance(b, (pd.DataFrame, pd.Series)):
        return None if type(a) is type(b) and a.equals(b) else f"{path}: pandas 값이 다르다"
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        a2, b2 = np.asarray(a), np.asarray(b)
        if a2.shape != b2.shape:
            return f"{path}: 모양 {a2.shape} != {b2.shape}"
        return _diff(a2.tolist(), b2.tolist(), path)
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            return f"{path}: 키가 다르다 {sorted(map(str, set(a) ^ set(b)))}"
        for k in a:
            d = _diff(a[k], b[k], f"{path}[{k!r}]")
            if d:
                return d
        return None
    if isinstance(a, (set, frozenset)) and isinstance(b, (set, frozenset)):
        return None if a == b else f"{path}: {sorted(map(str, a ^ b))}"
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            return f"{path}: 길이 {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = _diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if dataclasses.is_dataclass(a) and not isinstance(a, type):
        if type(a) is not type(b):
            return f"{path}: 형이 다르다 {type(a).__name__} != {type(b).__name__}"
        return _diff({f.name: getattr(a, f.name) for f in dataclasses.fields(a)},
                     {f.name: getattr(b, f.name) for f in dataclasses.fields(b)}, path)
    if hasattr(a, "__dict__") and hasattr(b, "__dict__") and type(a) is type(b) \
            and not isinstance(a, (str, bytes, date, pd.Timestamp)):
        return _diff(vars(a), vars(b), path)
    return None if a == b else f"{path}: {a!r} != {b!r}"


def _assert_same(a, b, what):
    d = _diff(a, b)
    assert d is None, f"{what} — {d}"


def _rows(book) -> int:
    """세션 행 수 n (장부가 본 프레임 기준)."""
    return book.start_row + len(book.dates) if book.dates else 0


def _snapshot(book, x: Inp) -> dict:
    """응답에 나가는 것 전부 — Book 의 모든 필드 + 소비 함수의 결과."""
    every = list(range(len(book.dates)))
    return {
        "book": {f.name: getattr(book, f.name) for f in dataclasses.fields(hr.Book)},
        "as_of": book.as_of,
        "is_empty": book.is_empty,
        "curve": hr.curve_points(book, holdings=True),
        "curve_plain": hr.curve_points(book),
        "curve_tickers": hr.curve_tickers(book),
        "markers": hr.trade_markers(book, NAMES),
        "periods": {iv: hr.period_returns(book, iv, x.today, x.benches, names=NAMES) for iv in hr.INTERVALS},
        "trailing": {s: hr.trailing_return(book, s) for s in (1, 5, 21, 63)},
        "risk": {b: hr.risk_stats(book, b) for b in x.benches},
        "tickers_all": hr.period_tickers(book, every, NAMES),
    }


def _full(x: Inp):
    return hr.build_book(copy.deepcopy(x.trades), x.frame.copy(), x.market, benchmarks=list(x.benches))


# ── 증분 API (아직 없음 — 없으면 분명하게 실패) ───────────────────────────────────────

def _api():
    missing = [n for n in ("book_prefix", "resume_book") if not hasattr(hr, n)]
    if missing:
        pytest.fail("증분 API 없음 — holdings_returns." + ", holdings_returns.".join(missing)
                    + " 가 아직 없다 (계약: 이 파일 docstring)", pytrace=False)
    return hr.book_prefix, hr.resume_book


def _prefix(x: Inp):
    book_prefix, _ = _api()
    return book_prefix(copy.deepcopy(x.trades), x.frame.copy(), x.market, benchmarks=list(x.benches))


def _resume(p, x: Inp):
    _, resume_book = _api()
    return resume_book(p, copy.deepcopy(x.trades), x.frame.copy(), x.market, benchmarks=list(x.benches))


def _check(case: Case, clock) -> "tuple":
    """A 로 체크포인트를 만들고 B 로 이어 계산 → B 를 처음부터 계산한 것과 같은가, 어느 경로였나."""
    _api()
    if case.at_a is not None:
        clock["now"] = case.at_a
    pa = _prefix(case.a)
    assert pa is not None, "거래가 있고 세션 행이 2개 이상인 입력은 체크포인트가 있어야 한다"
    full_a = _full(case.a)
    assert pa.rows == _rows(full_a) - 1 and pa.market == case.a.market
    keep = copy.deepcopy(pa)
    if case.at_b is not None:
        clock["now"] = case.at_b
    full_b = _full(case.b)
    res = _resume(pa, case.b)
    _assert_same(_snapshot(res.book, case.b), _snapshot(full_b, case.b), "이어 계산 결과 ≠ 전체 재계산")
    _assert_same(pa, keep, "resume_book 이 넘겨받은 체크포인트를 바꿨다")
    n_b = _rows(full_b)
    if case.expect is True:
        assert res.resumed, f"이어 계산해야 하는 입력인데 처음부터 다시 했다 (reason={res.reason!r})"
        assert res.replayed_rows == n_b - pa.rows, "이어 계산은 체크포인트 뒤 행만 재생한다"
    elif case.expect is False:
        assert not res.resumed, "체크포인트가 덮는 과거 입력이 바뀌었는데 이어 계산했다"
        assert res.reason, "다시 재생한 이유(reason)가 비었다"
    pb = _prefix(case.b)
    if pb is None:
        assert res.prefix is None
    else:
        assert res.prefix is not None, "새 체크포인트가 없다"
        assert (res.prefix.rows, res.prefix.as_of, res.prefix.market) == (pb.rows, pb.as_of, pb.market)
    return pa, res


def _session_index(x: Inp) -> pd.DatetimeIndex:
    return hr._session_frame(x.frame, x.market).index


def _hybrid(a: Inp, b: Inp) -> Inp:
    """낡은 체크포인트를 그대로 쓴 결과의 근사 — A 의 마지막 행 앞(행 n−2)까지의 거래·가격 + B 의 그 뒤."""
    idx = _session_index(a)
    kd = idx[len(idx) - 2].strftime("%Y-%m-%d")
    trades = ([r for r in a.trades if str(r["date"]) <= kd]
              + [r for r in b.trades if str(r["date"]) > kd])
    frame = pd.concat([a.frame[a.frame.index <= pd.Timestamp(kd)],
                       b.frame[b.frame.index > pd.Timestamp(kd)]])
    return Inp(b.market, copy.deepcopy(trades), frame, b.benches, b.today)


# ── 시나리오 ────────────────────────────────────────────────────────────────────

def sc_tick(m):
    w = _world(m)
    a = _inp(w)
    return Case(a, _inp(_tick(w)), True)


def sc_no_change(m):
    w = _world(m)
    return Case(_inp(w), _inp(copy.deepcopy(w)), True)


def sc_past_buy(m):
    w = _world(m)
    a = _inp(w)
    T1 = _tk(m)[1]
    w.log.append(_t(_next_id(w), "2026-11-09", T1, "ADD", 3, _p(w, T1, "2026-11-09")))
    return Case(a, _inp(_tick(w)), False)


def _edit(m, fn):
    w = _world(m)
    a = _inp(w)
    fn(w)
    return Case(a, _inp(_tick(w)), False)


def sc_edit_qty(m):
    return _edit(m, lambda w: w.log[11].update(q=4))


def sc_edit_price(m):
    return _edit(m, lambda w: w.log[11].update(price=round(w.log[11]["price"] * 1.03, SPEC[m]["dp"])))


def sc_edit_date(m):
    return _edit(m, lambda w: w.log[11].update(date="2026-10-21"))


def sc_edit_date_to_today(m):
    return _edit(m, lambda w: w.log[10].update(date="2026-12-08"))


def sc_edit_date_from_today(m):
    """오늘 거래를 과거 날짜로 옮긴다 — A 는 오늘 거래가 있는 원장."""
    w = _world(m)
    T0 = _tk(m)[0]
    w.log.append(_t(_next_id(w), "2026-12-08", T0, "ADD", 1, _p(w, T0, "2026-12-08")))
    a = _inp(w)
    w.log[-1]["date"] = "2026-11-02"
    return Case(a, _inp(_tick(w)), False)


def sc_delete(m):
    return _edit(m, lambda w: w.log.pop(10))


def sc_delete_adjust(m):
    return _edit(m, lambda w: w.log.pop(6))


def sc_add_past_adjust(m):
    T2 = _tk(m)[2]
    return _edit(m, lambda w: w.log.append(_t(_next_id(w), "2026-09-21", T2, "ADJUST", 1,
                                              _p(w, T2, "2026-09-21"), memo="보유 정정")))


def sc_add_past_registration(m):
    T1 = _tk(m)[1]
    return _edit(m, lambda w: w.log.append(_t(_next_id(w), "2026-10-05", T1, "ADD", 2,
                                              _p(w, T1, "2026-10-05", 0.8), origin="registration")))


def _today_trade(m, typ, q, k=1.0, day="2026-12-08", at=None):
    w = _world(m)
    a = _inp(w)
    T0 = _tk(m)[0]
    _tick(w)
    w.log.append(_t(_next_id(w), day, T0, typ, q, _p(w, T0, "2026-12-08", k)))
    return Case(a, _inp(w), None, at_a=at, at_b=at)


def sc_today_buy(m):
    return _today_trade(m, "ADD", 2)


def sc_today_sell(m):
    return _today_trade(m, "SOLD", 3, 1.004)


def sc_premarket_trade(m):
    """장 전에 적은 오늘 매매 — 프레임이 어제까지라 마지막 행 뒤(tail) 사건이다."""
    at = _et(2026, 12, 8, 8, 0) if m == "US" else _kst(2026, 12, 8, 8, 40)
    return _today_trade(m, "ADD", 2, at=at)


def sc_past_close_corrected(m):
    """과거 종가 정정 — market_prices 교체 + 체결가 이력도 같은 날 값이 바뀜."""
    w = _world(m)
    a = _inp(w)
    T0 = _tk(m)[0]
    w.prices.loc[pd.Timestamp("2026-11-03"), T0] = round(float(w.prices.loc[pd.Timestamp("2026-11-03"), T0]) * 1.02,
                                                         SPEC[m]["dp"])
    return Case(a, _inp(_tick(w)), False)


def sc_readjust_with_hole(m):
    """배당 재조정으로 수정 종가가 통째로 바뀌고, 체결가 이력 구멍이 배당락 직전에 있다 → 그 칸의 체결가가 바뀐다."""
    w = _world(m)
    T1 = _tk(m)[1]
    w.raw_holes = {T1: ["2026-10-30"]}
    a = _inp(w)
    w.divs.setdefault(T1, []).append(("2026-11-02", 0.97))
    return Case(a, _inp(_tick(w)), False)


def sc_raw_recovered(m):
    """체결가 이력 출처 실패(수정 종가로 잼) → 회복."""
    w = _world(m)
    T1 = _tk(m)[1]
    w.raw_mode = {T1: "none"}
    a = _inp(w)
    w.raw_mode = {}
    return Case(a, _inp(_tick(w)), False)


def sc_split_mismatch_resolved(m):
    w = _world(m)
    T1 = _tk(m)[1]
    w.raw_mode = {T1: "mismatch"}
    a = _inp(w)
    w.raw_mode = {}
    return Case(a, _inp(_tick(w)), False)


def sc_readjust_full_raw(m):
    """배당 재조정이지만 체결가 이력이 전부 있다 — 체결가로 바꾼 값은 그대로라 이어 가도 된다."""
    w = _world(m)
    a = _inp(w)
    w.divs.setdefault(_tk(m)[1], []).append(("2026-11-02", 0.97))
    return Case(a, _inp(_tick(w)), None)


def sc_raw_lag_resolved(m):
    """체결가 이력이 마지막 확정 세션(어제)을 늦게 줬다 → 다음 요청에 들어옴."""
    w = _world(m)
    T0 = _tk(m)[0]
    w.raw_holes = {T0: ["2026-12-07"]}
    a = _inp(w)
    w.raw_holes = {}
    return Case(a, _inp(_tick(w)), None)


def sc_split_recovered(m):
    """과거 분할 — 분할 이력 출처 실패(환산 없음) → 회복. 원본 원장·프레임은 같다."""
    w = _world(m)
    T2 = _tk(m)[2]
    w.split_status = {T2: sp.STATUS_UNAVAILABLE}
    a = _inp(w)
    w.split_status = {}
    w.split_events = {T2: [("2026-06-01", 2.0)]}
    return Case(a, _inp(_tick(w)), False)


def sc_split_new_event(m):
    """분할 이력이 '없음' 이었다가 새 분할이 생김 (12시간 캐시가 갱신됨)."""
    w = _world(m)
    a = _inp(w)
    w.split_events = {_tk(m)[2]: [("2026-06-01", 2.0)]}
    return Case(a, _inp(_tick(w)), False)


def sc_split_today(m):
    """오늘 분할 — 출처가 과거 가격을 ÷2 로 교체, 오늘 앞 거래는 전부 q×2·p÷2."""
    w = _world(m)
    T0 = _tk(m)[0]
    pre = w.prices.index < pd.Timestamp("2026-12-08")
    w.prices.loc[pre, T0] = w.prices.loc[pre, T0] * 2.0       # 어제까지는 분할 전 단위
    a = _inp(w)
    w.prices.loc[pre, T0] = w.prices.loc[pre, T0] / 2.0
    w.split_events = {T0: [("2026-12-08", 2.0)]}
    return Case(a, _inp(_tick(w)), False)


def sc_spinoff_past(m):
    """과거 스핀오프를 새로 앎 — 출처는 이미 조정해 뒀고, 장부가 원가 배분 사건을 새로 넣는다."""
    w = _world(m)
    T1 = _tk(m)[1]
    w.source_spins = {T1: [("2026-10-01", 0.8)]}
    a = _inp(w)
    w.spinoffs = {T1: [("2026-10-01", 0.8)]}
    return Case(a, _inp(_tick(w)), False)


def sc_spinoff_today(m):
    w = _world(m)
    T1 = _tk(m)[1]
    a = _inp(w)
    w.source_spins = {T1: [("2026-12-08", 0.9)]}
    w.spinoffs = {T1: [("2026-12-08", 0.9)]}
    return Case(a, _inp(_tick(w)), None)


def sc_spinoff_today_with_sale(m):
    """k+1 행(오늘)에 SPINOFF 사건 + 같은 날 매도."""
    w = _world(m)
    a = _inp(w)
    T1 = _tk(m)[1]
    _tick(w)
    w.source_spins = {T1: [("2026-12-08", 0.9)]}
    w.spinoffs = {T1: [("2026-12-08", 0.9)]}
    w.log.append(_t(_next_id(w), "2026-12-08", T1, "SOLD", 2, _p(w, T1, "2026-12-08", 1.003)))
    return Case(a, _inp(w), None)


def _boundary(m, at_a, at_b, end=None, k=1.004, holiday_flat=None, today_a=None, today_b=None):
    w = _world(m)
    if end:
        w = _upto(w, end)
    if holiday_flat:
        # DB 채움은 평일 휴장일 행을 앞 값으로 채운다 (추수감사절)
        i = w.prices.index.get_loc(pd.Timestamp(holiday_flat))
        w.prices.iloc[i] = w.prices.iloc[i - 1]
    a = _inp(w, today_a)
    return Case(a, _inp(_tick(w, k), today_b), True, at_a=at_a, at_b=at_b)


BOUNDARIES = {
    # 이름: (시장, at_a, at_b, 끝 날짜, 휴장일 평탄화, today_a, today_b, 행 수 변화)
    "us_open_0929_0931": ("US", _et(2026, 12, 8, 9, 29), _et(2026, 12, 8, 9, 31), None, None,
                          date(2026, 12, 8), date(2026, 12, 8), 1),
    "us_close_1559_1601": ("US", _et(2026, 12, 8, 15, 59), _et(2026, 12, 8, 16, 1), None, None,
                           date(2026, 12, 8), date(2026, 12, 8), 0),
    "us_early_close_1259_1301": ("US", _et(2026, 11, 27, 12, 59), _et(2026, 11, 27, 13, 1), "2026-11-27",
                                 "2026-11-26", date(2026, 11, 27), date(2026, 11, 27), 0),
    "kr_open_0859_0901": ("KR", _kst(2026, 12, 8, 8, 59), _kst(2026, 12, 8, 9, 1), None, None,
                          date(2026, 12, 8), date(2026, 12, 8), 1),
    "kr_settle_1559_1601": ("KR", _kst(2026, 12, 8, 15, 59), _kst(2026, 12, 8, 16, 1), None, None,
                            date(2026, 12, 8), date(2026, 12, 8), 0),
    "us_weekend_fri_sat": ("US", _et(2026, 12, 4, 20, 30), _et(2026, 12, 5, 10, 0), "2026-12-04", None,
                           date(2026, 12, 4), date(2026, 12, 5), 0),
    "kr_weekend_fri_sat": ("KR", _kst(2026, 12, 4, 18, 30), _kst(2026, 12, 5, 10, 0), "2026-12-04", None,
                           date(2026, 12, 4), date(2026, 12, 5), 0),
    "us_thanksgiving_next_day": ("US", _et(2026, 11, 26, 10, 0), _et(2026, 11, 27, 9, 31), "2026-11-27",
                                 "2026-11-26", date(2026, 11, 26), date(2026, 11, 27), 2),
}


def sc_boundary(name):
    m, at_a, at_b, end, flat, ta, tb, _ = BOUNDARIES[name]
    return _boundary(m, at_a, at_b, end=end, holiday_flat=flat, today_a=ta, today_b=tb)


def sc_market_swap(m):
    other = "KR" if m == "US" else "US"
    return Case(_inp(_world(m)), _inp(_tick(_world(other))), False)


def sc_all_sold(m):
    w = _world(m)
    w.log = [r for r in w.log if r["date"] <= "2026-11-20"]
    st = cl.replay_ledger(copy.deepcopy(w.log))
    for t, pos in sorted(st.positions.items()):
        if pos.qty > 1e-6:
            w.log.append(_t(_next_id(w), "2026-11-24", t, "SOLD", pos.qty, _p(w, t, "2026-11-24")))
    a = _inp(w)
    return Case(a, _inp(_tick(w)), True)


def sc_unpriced(m):
    """시세가 한 번도 없는 종목(프레임에 열이 없음) — 원가로 평가, 평가손익률에서 빠짐."""
    w = _world(m)
    w.log.append(_t(_next_id(w), "2026-06-01", "ZZZZ", "ADD", 5, 10.0))
    a = _inp(w)
    return Case(a, _inp(_tick(w)), True)


def sc_live_failure(m):
    """한 종목의 실시간가를 못 받음 — 오늘 칸이 비어 앞 값(ffill)으로."""
    w = _world(m)
    a = _inp(w)
    _tick(w)
    w.prices.iloc[-1, w.prices.columns.get_loc(_tk(m)[1])] = np.nan
    return Case(a, _inp(w), True)


def sc_no_buy_px_crosses(m):
    """단가 없는 매수(앞부분) → 오늘 매도(뒤) — 실현 손익 None 이 경계를 넘어 이어져야 한다."""
    w = _world(m)
    a = _inp(w)
    T2 = _tk(m)[2]
    _tick(w)
    w.log.append(_t(_next_id(w), "2026-12-08", T2, "SOLD", 1, _p(w, T2, "2026-12-08")))
    return Case(a, _inp(w), None)


def sc_only_today(m):
    """오늘 거래만 있는 장부 — s0 = n−1 (체크포인트 앞부분이 비었다)."""
    w = _world(m)
    T0 = _tk(m)[0]
    w.log = [_t(1, "2026-12-08", T0, "ADD", 3, _p(w, T0, "2026-12-08"))]
    a = _inp(w)
    return Case(a, _inp(_tick(w)), None)


def sc_same_day_sale_share(m):
    """오늘 등록 + 매도 (같은 날 매도의 상한 sale_share 가 오늘 행에서)."""
    w = _world(m)
    a = _inp(w)
    T1 = _tk(m)[1]
    _tick(w)
    w.log.append(_t(_next_id(w), "2026-12-08", T1, "ADD", 4, _p(w, T1, "2026-12-08", 0.9), origin="registration"))
    w.log.append(_t(_next_id(w), "2026-12-08", T1, "SOLD", 10, _p(w, T1, "2026-12-08", 1.01)))
    return Case(a, _inp(w), None)


def _mixed_world(m):
    w = _world(m)
    ft = SPEC[m]["foreign"][0]
    w.log.append(_t(_next_id(w), "2026-09-01", ft, "ADD", 2, _p(w, ft, "2026-09-01")))
    return w


def sc_mixed_foreign_last_cell(m):
    """다른 시장 종목의 마지막(오늘) 칸만 바뀜 (티커별 날짜 칸, §2.7)."""
    w = _mixed_world(m)
    a = _inp(w)
    ft = SPEC[m]["foreign"][0]
    w.prices.iloc[-1, w.prices.columns.get_loc(ft)] = float(w.prices[ft].iloc[-1]) * 1.01
    return Case(a, _inp(w), True)


def sc_mixed_foreign_late_close(m):
    """다른 시장 종목의 확정 종가가 마지막 행 앞 칸(어제)에 늦게 들어옴 → 체크포인트가 덮는 칸이 바뀜."""
    w = _mixed_world(m)
    a = _inp(w)
    ft = SPEC[m]["foreign"][0]
    d = pd.Timestamp("2026-12-07")
    w.prices.loc[d, ft] = float(w.prices.loc[d, ft]) * 1.01
    return Case(a, _inp(_tick(w)), False)


def sc_window_shift(m):
    """프레임 창이 밀림 — 첫 행이 빠진다 (DB 창 since 가 하루 늦어짐)."""
    w = _world(m)
    a = _inp(w)
    w.prices = w.prices.iloc[1:].copy()
    return Case(a, _inp(_tick(w)), None)


def sc_new_ticker_today(m):
    w = _world(m)
    a = _inp(w)
    ft = SPEC[m]["foreign"][0]
    _tick(w)
    w.log.append(_t(_next_id(w), "2026-12-08", ft, "ADD", 1, _p(w, ft, "2026-12-08")))
    return Case(a, _inp(w), None)


# 무효화(다시 재생해야 하는) 시나리오 — 검출력 테스트가 같은 목록을 쓴다
INVALIDATING = {
    "02_past_buy": sc_past_buy,
    "03_edit_qty": sc_edit_qty,
    "03_edit_price": sc_edit_price,
    "03_edit_date": sc_edit_date,
    "03_edit_date_to_today": sc_edit_date_to_today,
    "03_edit_date_from_today": sc_edit_date_from_today,
    "04_delete": sc_delete,
    "04_delete_adjust": sc_delete_adjust,
    "04_add_past_adjust": sc_add_past_adjust,
    "04_add_past_registration": sc_add_past_registration,
    "06_past_close_corrected": sc_past_close_corrected,
    "06_readjust_with_hole": sc_readjust_with_hole,
    "06_raw_recovered": sc_raw_recovered,
    "06_split_mismatch_resolved": sc_split_mismatch_resolved,
    "07_split_recovered": sc_split_recovered,
    "07_split_new_event": sc_split_new_event,
    "07_split_today": sc_split_today,
    "08_spinoff_past": sc_spinoff_past,
    "10_market_swap": sc_market_swap,
    "13_mixed_foreign_late_close": sc_mixed_foreign_late_close,
}
_US_ONLY = {"08_spinoff_past"}


def _inv_params():
    return [pytest.param(name, m, id=f"{name}-{m}") for name in INVALIDATING for m in MARKETS
            if not (name in _US_ONLY and m != "US")]


# ════════════════════════════════════════════════════════════════════════════════
# 검출력 — 지금 통과해야 한다 (증분 API 불필요)
# ════════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("market", MARKETS)
def test_power_full_rebuild_is_deterministic(market):
    """같은 입력이면 전체 재계산끼리 같다 — 동등성 비교의 기준이 흔들리지 않는다."""
    x = _inp(_world(market))
    y = _inp(_world(market))
    _assert_same(_snapshot(_full(x), x), _snapshot(_full(y), y), "같은 입력의 전체 재계산이 다르다")
    book = _full(x)
    assert len(book.dates) > 150 and book.trades and book.start_row == 0
    assert any(m["realized_pnl"] is None for m in book.trades if m["side"] == "SELL")   # 단가 없는 매수 뒤 매도
    assert book.dates[-1] == "2026-12-08"


@pytest.mark.parametrize("name,market", _inv_params())
def test_power_invalidation_changes_the_full_result(name, market):
    """무효화 시나리오마다 (1) 전체 결과가 실제로 바뀌고 (2) 낡은 체크포인트를 그대로 쓴 근사 결과가 새 전체 결과와
    다르다 — 캐시가 이 변화를 놓치면 동등성 테스트가 잡는다."""
    c = INVALIDATING[name](market)
    fa, fb = _full(c.a), _full(c.b)
    assert _diff(_snapshot(fa, c.b), _snapshot(fb, c.b)) is not None, "A 와 B 의 전체 결과가 같다 — 시나리오에 이빨이 없다"
    h = _hybrid(c.a, c.b)
    stale = _diff(_snapshot(_full(h), c.b), _snapshot(fb, c.b))
    assert stale is not None, "낡은 체크포인트를 써도 결과가 같다 — 이 시나리오는 무효화를 검출하지 못한다"


@pytest.mark.parametrize("market", MARKETS)
def test_power_a_tick_changes_the_last_point(market):
    c = sc_tick(market)
    fa, fb = _full(c.a), _full(c.b)
    assert fa.dates == fb.dates
    assert fa.market_value[-1] != fb.market_value[-1]
    assert fa.market_value[:-1] == fb.market_value[:-1]          # 틱은 마지막 행만 바꾼다


@pytest.mark.parametrize("name", sorted(BOUNDARIES))
def test_power_clock_boundaries_move_the_session_rows(name, clock):
    """시계 경계에서 세션 행 수가 정말 바뀐다(또는 안 바뀐다) — 경계 테스트가 주장하는 것을 실제로 거친다."""
    from backend.services import market_calendar as mc
    if name.startswith("us_early_close"):
        assert mc.is_us_early_close(date(2026, 11, 27))
    *_, delta = BOUNDARIES[name]
    c = sc_boundary(name)
    clock["now"] = c.at_a
    na = _rows(_full(c.a))
    clock["now"] = c.at_b
    nb = _rows(_full(c.b))
    assert nb - na == delta, f"{name}: 행 수 {na} → {nb}"
    assert na >= 3


# ════════════════════════════════════════════════════════════════════════════════
# 증분 = 전체 — 지금은 "증분 API 없음" 으로 실패한다
# ════════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("market", MARKETS)
def test_00_prefix_shape(market):
    x = _inp(_world(market))
    p = _prefix(x)
    full = _full(x)
    n = _rows(full)
    idx = _session_index(x)
    assert p is not None and p.market == market
    assert p.rows == n - 1
    assert p.as_of == idx[n - 2].strftime("%Y-%m-%d") == "2026-12-07"
    _, resume_book = _api()
    res = resume_book(None, copy.deepcopy(x.trades), x.frame.copy(), market, benchmarks=list(x.benches))
    assert res.resumed is False and res.reason is None
    _assert_same(_snapshot(res.book, x), _snapshot(full, x), "prefix=None 은 전체 재계산")
    assert (res.prefix.rows, res.prefix.as_of) == (p.rows, p.as_of)


@pytest.mark.parametrize("market", MARKETS)
def test_01_tick_resumes_and_equals_full(market, clock, monkeypatch):
    """장중 틱 — 이어 계산 = 전체, 이어 계산은 build_book·book_prefix 를 부르지 않는다, 연쇄 틱, 체크포인트·앞 결과 불변."""
    c = sc_tick(market)
    pa, res = _check(c, clock)
    # 같은 체크포인트로 한 번 더 — 결과가 같고, 앞 결과(Book)가 뒤 호출에 바뀌지 않는다
    snap1 = copy.deepcopy(_snapshot(res.book, c.b))
    keep = copy.deepcopy(pa)
    calls = {"build_book": 0, "book_prefix": 0}
    real_build, real_prefix = hr.build_book, hr.book_prefix

    def counted_build(*a, **k):
        calls["build_book"] += 1
        return real_build(*a, **k)

    def counted_prefix(*a, **k):
        calls["book_prefix"] += 1
        return real_prefix(*a, **k)
    monkeypatch.setattr(hr, "build_book", counted_build)
    monkeypatch.setattr(hr, "book_prefix", counted_prefix)
    res2 = _resume(pa, c.b)
    assert calls == {"build_book": 0, "book_prefix": 0}, "이어 계산 경로가 접두 상태를 다시 만들었다"
    assert res2.resumed and res2.replayed_rows == 1
    _assert_same(_snapshot(res2.book, c.b), snap1, "같은 체크포인트로 두 번 이어 계산한 결과가 다르다")
    _assert_same(_snapshot(res.book, c.b), snap1, "뒤 이어 계산이 앞 결과(Book)를 바꿨다")
    _assert_same(pa, keep, "두 번째 이어 계산이 체크포인트를 바꿨다")
    monkeypatch.setattr(hr, "build_book", real_build)
    monkeypatch.setattr(hr, "book_prefix", real_prefix)
    # 연쇄 — 새 체크포인트로 다음 틱
    w = _tick(_tick(_world(market)), 0.995)
    x3 = _inp(w)
    res3 = _resume(res.prefix, x3)
    assert res3.resumed and res3.replayed_rows == 1
    _assert_same(_snapshot(res3.book, x3), _snapshot(_full(x3), x3), "연쇄 틱의 이어 계산 ≠ 전체")


@pytest.mark.parametrize("market", MARKETS)
def test_01_no_change_resumes(market, clock):
    _check(sc_no_change(market), clock)


@pytest.mark.parametrize("market", MARKETS)
def test_02_past_buy_added(market, clock):
    _check(sc_past_buy(market), clock)


@pytest.mark.parametrize("variant", ["qty", "price", "date", "date_to_today", "date_from_today"])
@pytest.mark.parametrize("market", MARKETS)
def test_03_past_trade_edited(market, variant, clock):
    _check(INVALIDATING[f"03_edit_{variant}"](market), clock)


@pytest.mark.parametrize("variant", ["delete", "delete_adjust", "add_past_adjust", "add_past_registration"])
@pytest.mark.parametrize("market", MARKETS)
def test_04_past_trade_deleted_or_records(market, variant, clock):
    _check(INVALIDATING[f"04_{variant}"](market), clock)


@pytest.mark.parametrize("variant", ["today_buy", "today_sell", "premarket_trade"])
@pytest.mark.parametrize("market", MARKETS)
def test_05_today_trade_added(market, variant, clock):
    _check({"today_buy": sc_today_buy, "today_sell": sc_today_sell,
            "premarket_trade": sc_premarket_trade}[variant](market), clock)


@pytest.mark.parametrize("variant", ["past_close_corrected", "readjust_with_hole", "raw_recovered",
                                     "split_mismatch_resolved"])
@pytest.mark.parametrize("market", MARKETS)
def test_06_past_prices_replaced(market, variant, clock):
    _check(INVALIDATING[f"06_{variant}"](market), clock)


@pytest.mark.parametrize("variant", ["readjust_full_raw", "raw_lag_resolved"])
@pytest.mark.parametrize("market", MARKETS)
def test_06_price_source_changes_that_keep_loop_inputs(market, variant, clock):
    _check({"readjust_full_raw": sc_readjust_full_raw, "raw_lag_resolved": sc_raw_lag_resolved}[variant](market),
           clock)


@pytest.mark.parametrize("variant", ["split_recovered", "split_new_event", "split_today"])
@pytest.mark.parametrize("market", MARKETS)
def test_07_splits(market, variant, clock):
    _check(INVALIDATING[f"07_{variant}"](market), clock)


@pytest.mark.parametrize("variant", ["past", "today", "today_with_sale"])
def test_08_spinoffs(variant, clock):
    _check({"past": sc_spinoff_past, "today": sc_spinoff_today,
            "today_with_sale": sc_spinoff_today_with_sale}[variant]("US"), clock)


@pytest.mark.parametrize("name", sorted(BOUNDARIES))
def test_09_settle_boundaries(name, clock):
    """확정 경계 이동 — 마지막 행만 미확정일 수 있으므로 행 n−2 까지의 체크포인트는 경계를 넘어도 유효하다.
    행이 늘면 새 체크포인트가 그만큼 늘어난다."""
    *_, delta = BOUNDARIES[name]
    c = sc_boundary(name)
    pa, res = _check(c, clock)
    assert res.prefix.rows == pa.rows + delta
    clock["now"] = c.at_b
    idx = _session_index(c.b)
    assert res.prefix.as_of == idx[len(idx) - 2].strftime("%Y-%m-%d")


@pytest.mark.parametrize("market", MARKETS)
def test_10_market_isolation(market, clock):
    _check(sc_market_swap(market), clock)


def test_12_empty_portfolio(clock):
    book_prefix, resume_book = _api()
    x = _inp(_world("US"))
    assert book_prefix([], x.frame.copy(), "US", benchmarks=list(x.benches)) is None
    res = resume_book(None, [], x.frame.copy(), "US", benchmarks=list(x.benches))
    empty = Inp("US", [], x.frame, x.benches, TODAY)
    _assert_same(_snapshot(res.book, empty), _snapshot(_full(empty), empty), "빈 장부")
    assert res.book.is_empty and res.prefix is None and not res.resumed
    # 체크포인트가 있던 사용자가 전부 지웠다
    pa = book_prefix(copy.deepcopy(x.trades), x.frame.copy(), "US", benchmarks=list(x.benches))
    res2 = resume_book(pa, [], x.frame.copy(), "US", benchmarks=list(x.benches))
    assert not res2.resumed and res2.book.is_empty and res2.prefix is None


@pytest.mark.parametrize("variant", ["all_sold", "unpriced", "live_failure"])
@pytest.mark.parametrize("market", MARKETS)
def test_12_edge_ledgers_resume(market, variant, clock):
    _check({"all_sold": sc_all_sold, "unpriced": sc_unpriced, "live_failure": sc_live_failure}[variant](market),
           clock)


@pytest.mark.parametrize("variant", ["no_buy_px_crosses", "only_today", "same_day_sale_share"])
@pytest.mark.parametrize("market", MARKETS)
def test_12_state_carries_across_the_checkpoint(market, variant, clock):
    _check({"no_buy_px_crosses": sc_no_buy_px_crosses, "only_today": sc_only_today,
            "same_day_sale_share": sc_same_day_sale_share}[variant](market), clock)


@pytest.mark.parametrize("market", MARKETS)
def test_12_broken_checkpoint_warns_and_rebuilds(market, caplog):
    """체크포인트가 아닌 값 — 경고를 남기고 전체 재계산 (§2.3: 조용히 넘어가지 않는다)."""
    _, resume_book = _api()
    x = _inp(_tick(_world(market)))
    with caplog.at_level(logging.WARNING):
        res = resume_book(object(), copy.deepcopy(x.trades), x.frame.copy(), market, benchmarks=list(x.benches))
    assert not res.resumed and res.reason
    assert any(r.levelno >= logging.WARNING and r.name.startswith("backend.") for r in caplog.records), \
        "깨진 체크포인트를 조용히 넘겼다"
    _assert_same(_snapshot(res.book, x), _snapshot(_full(x), x), "깨진 체크포인트 뒤 전체 재계산")


@pytest.mark.parametrize("variant", ["foreign_last_cell", "foreign_late_close"])
@pytest.mark.parametrize("market", MARKETS)
def test_13_two_markets_in_one_frame(market, variant, clock):
    _check({"foreign_last_cell": sc_mixed_foreign_last_cell,
            "foreign_late_close": sc_mixed_foreign_late_close}[variant](market), clock)


@pytest.mark.parametrize("variant", ["window_shift", "new_ticker_today"])
@pytest.mark.parametrize("market", MARKETS)
def test_14_frame_shape_changes(market, variant, clock):
    _check({"window_shift": sc_window_shift, "new_ticker_today": sc_new_ticker_today}[variant](market), clock)


# ════════════════════════════════════════════════════════════════════════════════
# 라우터 — /metrics · /equity-curve · /period-returns(4 간격) · /holdings-detail
# ════════════════════════════════════════════════════════════════════════════════

def _home(t: str) -> str:
    return "KR" if t.endswith((".KS", ".KQ")) or t in ("^KS11", "^KQ11") else "US"


def _holdings_of(log: list) -> dict:
    st = cl.replay_ledger(copy.deepcopy(log))
    return {t: {"q": round(p.qty, 6), "avg": p.cost / p.qty, "sector": "Tech"}
            for t, p in st.positions.items() if p.qty > 1e-6}


@pytest.fixture
def router(monkeypatch, clock):
    """라우터를 실물로 — 원장·일봉 DB·실시간 주입·체결가 이력·분할 이력·이름만 대역. 가격은 시장별 세계에서 온다
    (`_source` — 함수 수준 시나리오와 같은 모형). 세션 자르기는 진짜(시계 고정)."""
    from backend.routers import portfolio as prt
    from backend.services import market_data

    st = SimpleNamespace(
        prices={m: _world(m) for m in MARKETS},     # 시장별 가격 세계 (사용자 공용)
        ledgers={},                                 # (uid, market) → World (원장)
        split_table={}, split_unavailable=set(),
        who=None, owner={}, keep=[], violations=[], resumes=[],
        counts={"build_book": 0, "book_prefix": 0},
    )
    st.ledgers[("u1", "US")] = st.prices["US"]
    st.ledgers[("u1", "KR")] = st.prices["KR"]

    def get_ledger(uid, market="US"):
        w = st.ledgers.get((uid, market))
        if w is None:
            return {}, []
        return _holdings_of(w.log), copy.deepcopy(w.log)

    def _adj_union():
        # 열마다 그 종목의 본 시장 세계에서 (한국 종목·한국 지수는 KR, 나머지는 US)
        frames = []
        for m in MARKETS:
            adj, _ = _source(st.prices[m])
            frames.append(adj[[c for c in adj.columns if _home(c) == m]])
        return pd.concat(frames, axis=1)

    def get_close_df(tickers, **kw):
        u = _adj_union()
        live_day = u.index[-1]
        cols = [t for t in tickers if t in u.columns]
        return u.loc[u.index < live_day, cols].copy()        # 일봉 DB 는 확정 봉만

    def inject(df, market=None, extended_out=None):
        u = _adj_union()
        live_day = u.index[-1]
        df = df.copy()
        if live_day not in df.index:
            df.loc[live_day] = np.nan
        for t in df.columns:
            if t in u.columns and pd.notna(u.loc[live_day, t]):
                df.loc[live_day, t] = u.loc[live_day, t]
        return df.sort_index().ffill()

    def unadjusted(tickers):
        out = {}
        for t in tickers:
            _, raw = _source(st.prices[_home(t)])
            out[t] = raw.get(t)
        return out

    def histories(tickers):
        out = {}
        for t in dict.fromkeys(tickers or []):
            t = str(t).upper().strip()
            if t:
                out[t] = ((None, sp.STATUS_UNAVAILABLE) if t in st.split_unavailable
                          else (list(st.split_table.get(t, [])), sp.STATUS_OK))
        return out

    monkeypatch.setattr(prt, "get_ledger", get_ledger)
    monkeypatch.setattr(prt, "get_close_df", get_close_df)
    monkeypatch.setattr(prt, "_inject_live", inject)
    monkeypatch.setattr(prt, "unadjusted_closes", unadjusted)
    monkeypatch.setattr(prt, "_get_live_prices", lambda tickers: {})
    monkeypatch.setattr(prt, "_ensure_prev_close", lambda df, tickers: df)
    monkeypatch.setattr(prt, "_attach_ex_dividend", lambda rows: None)
    monkeypatch.setattr(prt, "_market_today", lambda market: TODAY)
    monkeypatch.setattr(sp, "histories", histories)
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, market=None: {t: NAMES.get(t, t) for t in tickers})
    monkeypatch.setattr(market_data, "volatility_index", lambda market: {"value": None})

    def own(p):
        if p is None:
            return
        st.keep.append(p)                            # id 재사용을 막는다
        prev = st.owner.setdefault(id(p), st.who)
        if prev != st.who:
            st.violations.append(f"{st.who} 요청에 {prev} 의 체크포인트가 섞였다")

    real_build = hr.build_book

    def counted_build(*a, **k):
        st.counts["build_book"] += 1
        return real_build(*a, **k)
    monkeypatch.setattr(hr, "build_book", counted_build)
    if hasattr(hr, "resume_book"):
        real_resume = hr.resume_book

        def tracked_resume(prefix, *a, **k):
            if prefix is not None and st.owner.get(id(prefix), st.who) != st.who:
                st.violations.append(f"{st.who} 요청이 {st.owner[id(prefix)]} 의 체크포인트로 이어 계산했다")
            res = real_resume(prefix, *a, **k)
            st.resumes.append((st.who, bool(res.resumed)))
            own(res.prefix)
            return res
        monkeypatch.setattr(hr, "resume_book", tracked_resume)
    if hasattr(hr, "book_prefix"):
        real_prefix = hr.book_prefix

        def tracked_prefix(*a, **k):
            st.counts["book_prefix"] += 1
            p = real_prefix(*a, **k)
            own(p)
            return p
        monkeypatch.setattr(hr, "book_prefix", tracked_prefix)
    st.own = own
    return prt, st


def _responses(prt, st, uid="u1", market="US") -> dict:
    st.who = (uid, market)
    auth = {"uid": uid}
    out = {"metrics": prt.get_metrics(auth, market),
           "curve": prt.get_equity_curve(auth, market),
           "periods": {iv: prt.get_period_returns(iv, auth, market) for iv in hr.INTERVALS},
           "detail": prt.get_holdings_detail_endpoint(auth, market)}
    e = prt._book_cache.get((uid, market))
    if e is not None and hasattr(e, "prefix"):
        st.own(e.prefix)
    return out


def _fresh(prt, st, uid="u1", market="US") -> dict:
    prt._book_clear()
    return _responses(prt, st, uid, market)


def _router_api(prt):
    _api()
    names = {f.name for f in dataclasses.fields(prt._BookEntry)}
    if "prefix" not in names:
        pytest.fail("증분 API 없음 — routers.portfolio._BookEntry.prefix 가 아직 없다 (계약: 이 파일 docstring)",
                    pytrace=False)


def _rchange(name, prt, st, market, clock):
    """라우터 시나리오의 변화 하나를 건다."""
    w = st.ledgers[("u1", market)]
    pw = st.prices[market]
    T0, T1, T2 = _tk(market)
    if name == "tick":
        _tick(pw)
    elif name == "past_add":
        w.log.append(_t(_next_id(w), "2026-11-09", T1, "ADD", 3, _p(pw, T1, "2026-11-09")))
    elif name == "past_edit_qty":
        w.log[11]["q"] = 4
    elif name == "past_edit_date":
        w.log[11]["date"] = "2026-10-21"
    elif name == "past_delete":
        w.log.pop(10)
    elif name == "today_add_forget":
        w.log.append(_t(_next_id(w), "2026-12-08", T0, "ADD", 1, _p(pw, T0, "2026-12-08")))
        prt._book_forget("u1", market)                  # 이 인스턴스의 쓰기 (`_ledger_write`)
    elif name == "raw_change_tick":
        pw.raw_bump[(T0, "2026-11-03")] = 1.02           # 체결가 이력만 정정 (가격 지문 밖) + 틱
        _tick(pw)
    elif name == "split_known_tick":
        st.split_table[T2] = [{"date": "2026-06-01", "ratio": 2.0}]
        _tick(pw)
    elif name == "split_unavailable_tick":
        st.split_unavailable.add(T1)
        _tick(pw)
    elif name == "spinoff_known_tick":
        pw.source_spins = {T1: [("2026-10-01", 0.8)]}
        st.split_table[T1] = [{"date": "2026-10-01", "ratio": 1.25, "spinoff": True}]
        _tick(pw)
    elif name == "boundary_open":
        clock["now"] = _et(2026, 12, 8, 9, 31) if market == "US" else _kst(2026, 12, 8, 9, 1)
        _tick(pw)
    elif name == "boundary_settle":
        clock["now"] = _et(2026, 12, 8, 16, 1) if market == "US" else _kst(2026, 12, 8, 16, 1)
        _tick(pw, 1.002)                                 # 확정 종가 ≠ 마지막 실시간가
    else:
        raise AssertionError(name)


_RSTART = {"boundary_open": {"US": _et(2026, 12, 8, 9, 29), "KR": _kst(2026, 12, 8, 8, 59)},
           "boundary_settle": {"US": _et(2026, 12, 8, 15, 59), "KR": _kst(2026, 12, 8, 15, 59)}}
ROUTER_SCENARIOS = ["tick", "past_add", "past_edit_qty", "past_edit_date", "past_delete", "today_add_forget",
                    "raw_change_tick", "split_known_tick", "split_unavailable_tick", "spinoff_known_tick",
                    "boundary_open", "boundary_settle"]
ROUTER_INVALIDATING = ["past_add", "past_edit_qty", "past_edit_date", "past_delete", "raw_change_tick",
                       "split_known_tick", "spinoff_known_tick"]


def _rparams(names):
    return [pytest.param(n, m, id=f"{n}-{m}") for n in names for m in MARKETS
            if not (n == "spinoff_known_tick" and m != "US")]


@pytest.mark.parametrize("name,market", _rparams(ROUTER_SCENARIOS))
def test_router_oracle_cached_responses_equal_fresh(router, name, market, clock):
    """지금도 통과 — 어떤 캐시 경로를 거치든 응답 = 캐시를 비우고 새로 만든 응답. 그리고 변화가 응답에 보인다."""
    prt, st = router
    if name in _RSTART:
        clock["now"] = _RSTART[name][market]
    r1 = _responses(prt, st, market=market)
    _rchange(name, prt, st, market, clock)
    r2 = _responses(prt, st, market=market)
    r3 = _fresh(prt, st, market=market)
    _assert_same(r2, r3, f"{name}: 캐시를 거친 응답 ≠ 새로 만든 응답")
    assert _diff(r1, r3) is not None, f"{name}: 변화가 응답에 보이지 않는다 — 시나리오에 이빨이 없다"
    if name == "split_unavailable_tick":
        assert r2["metrics"]["split_unavailable"] == [_tk(market)[1]]
    if name == "spinoff_known_tick":
        assert r2["curve"].get("spinoffs")


@pytest.mark.parametrize("name,market", _rparams(["tick", "boundary_open", "boundary_settle"]))
def test_router_tick_resumes_without_full_replay(router, name, market, clock):
    """장중 틱·경계 이동 — 네 엔드포인트가 한 번 이어 계산하고, 처음부터 재생(build_book)·접두 상태 재구성이 없다."""
    prt, st = router
    _router_api(prt)
    if name in _RSTART:
        clock["now"] = _RSTART[name][market]
    _responses(prt, st, market=market)
    assert prt._book_cache[("u1", market)].prefix is not None, "처음 만든 장부도 체크포인트를 남긴다"
    st.counts.update(build_book=0, book_prefix=0)
    st.resumes.clear()
    _rchange(name, prt, st, market, clock)
    r2 = _responses(prt, st, market=market)
    assert st.counts == {"build_book": 0, "book_prefix": 0}, f"틱에 전체 재생: {st.counts}"
    assert st.resumes == [(("u1", market), True)], f"이어 계산 한 번이어야 한다: {st.resumes}"
    _assert_same(r2, _fresh(prt, st, market=market), "이어 계산 응답 ≠ 새로 만든 응답")
    assert not st.violations, st.violations


@pytest.mark.parametrize("name,market", _rparams(ROUTER_INVALIDATING))
def test_router_never_resumes_across_an_invalidation(router, name, market, clock):
    """과거 거래·과거 가격(체결가)·분할·스핀오프가 바뀌면 이어 계산하지 않는다 — 원장 지문이 같아도(가격·분할 쪽)."""
    prt, st = router
    _router_api(prt)
    _responses(prt, st, market=market)
    st.resumes.clear()
    _rchange(name, prt, st, market, clock)
    r2 = _responses(prt, st, market=market)
    assert not any(ok for _, ok in st.resumes), f"{name}: 무효화를 건너 이어 계산했다 {st.resumes}"
    _assert_same(r2, _fresh(prt, st, market=market), f"{name}: 응답 ≠ 새로 만든 응답")
    assert not st.violations, st.violations


def test_router_checkpoints_never_cross_users_or_markets(router, clock):
    """같은 원장·같은 가격이라도 다른 사용자, 같은 사용자라도 다른 시장의 체크포인트를 쓰지 않는다 (§2.1·§2.2)."""
    prt, st = router
    _router_api(prt)
    st.ledgers[("u2", "US")] = st.ledgers[("u1", "US")]           # 같은 원장 내용, 다른 사용자
    _responses(prt, st, "u1", "US")
    _responses(prt, st, "u2", "US")
    e1, e2 = prt._book_cache[("u1", "US")], prt._book_cache[("u2", "US")]
    assert e1.prefix is not None and e2.prefix is not None and e1.prefix is not e2.prefix
    _tick(st.prices["US"])
    st.resumes.clear()
    r_u2 = _responses(prt, st, "u2", "US")
    r_u1 = _responses(prt, st, "u1", "US")
    assert st.resumes == [(("u2", "US"), True), (("u1", "US"), True)], st.resumes   # 각자 자기 체크포인트로
    _responses(prt, st, "u1", "KR")
    assert prt._book_cache[("u1", "KR")].prefix.market == "KR"
    assert prt._book_cache[("u1", "KR")].prefix is not prt._book_cache[("u1", "US")].prefix
    _tick(st.prices["KR"])
    st.resumes.clear()
    r_kr = _responses(prt, st, "u1", "KR")
    assert st.resumes == [(("u1", "KR"), True)], st.resumes
    assert not st.violations, st.violations
    _assert_same(r_u1, _fresh(prt, st, "u1", "US"), "u1 US")
    _assert_same(r_u2, _fresh(prt, st, "u2", "US"), "u2 US")
    _assert_same(r_kr, _fresh(prt, st, "u1", "KR"), "u1 KR")
    assert not st.violations, st.violations


def test_router_broken_checkpoint_warns_and_rebuilds(router, clock, caplog):
    prt, st = router
    _router_api(prt)
    _responses(prt, st, market="US")
    prt._book_cache[("u1", "US")].prefix = object()
    _tick(st.prices["US"])
    with caplog.at_level(logging.WARNING):
        r2 = _responses(prt, st, market="US")
    assert any(r.levelno >= logging.WARNING and r.name.startswith("backend.") for r in caplog.records), \
        "깨진 체크포인트를 조용히 넘겼다"
    _assert_same(r2, _fresh(prt, st, market="US"), "깨진 체크포인트 뒤 응답")


# ════════════════════════════════════════════════════════════════════════════════
# 리뷰 반영 (2026-12-08) — 시나리오 추가. 위의 단언은 그대로 둔다.
#   15 짧은 수명(60초) 장부도 체크포인트는 남는다 — 폴링 간격과 같아 매 틱 처음부터 재생하던 것 (재현)
#   16 응답을 만드는 소비자가 체크포인트(장부와 같이 쓰는 객체)를 바꾸지 않는다
#   17 여러 단계 연쇄 — 체크포인트를 이어 가며 거래·가격·분할·시계를 무작위로 바꿔도 매 단계 = 전체 재계산
#   18 이어 계산/처음부터 횟수를 이유별로 세고 주기적으로 info 로그 (운영에서 기능이 조용히 꺼지는 것을 보이게)
#   19 그림자 검증 — 켜면(PFP_BOOK_SHADOW_RATE) 이어 계산을 처음부터 재생한 것과 대조, 다르면 error + 처음부터 값
# ════════════════════════════════════════════════════════════════════════════════

def _router_clock(monkeypatch, prt) -> dict:
    """라우터의 장부 캐시 시계(`_time_mod.time`)만 민다 — 세션 시계(`clock`)와 따로."""
    import time as _time
    holder = {"off": 0.0}
    monkeypatch.setattr(prt, "_time_mod", SimpleNamespace(time=lambda: _time.time() + holder["off"]))
    return holder


@pytest.mark.parametrize("change,resumes", [("tick", True), ("past_add", False)])
@pytest.mark.parametrize("market", MARKETS)
def test_15_short_lived_book_keeps_its_checkpoint(router, market, change, resumes, clock, monkeypatch):
    """일시 실패 장부(분할 이력 모름 등)는 60초만 다시 쓴다 — 화면 폴링도 60초라 거의 매 틱 만료됐고, 항목째
    사라져 체크포인트도 잃었다(매 틱 5년 재생). 체크포인트는 내용 지문으로 다시 재므로 장부 재사용 수명과 떼어
    둔다: 61초 뒤 틱은 이어 계산. 원장이 바뀌었으면(과거 매수 추가) 여전히 처음부터."""
    prt, st = router
    _router_api(prt)
    tm = _router_clock(monkeypatch, prt)
    T2 = _tk(market)[2]
    st.split_unavailable.add(T2)
    _responses(prt, st, market=market)
    e = prt._book_cache[("u1", market)]
    assert e.max_age == prt._BOOK_DEGRADED_MAX_AGE and e.prefix is not None
    tm["off"] += prt._BOOK_DEGRADED_MAX_AGE + 1
    _rchange(change, prt, st, market, clock)
    if change != "tick":
        _tick(st.prices[market])
    st.resumes.clear()
    st.counts.update(build_book=0, book_prefix=0)
    r2 = _responses(prt, st, market=market)
    assert st.resumes == [(("u1", market), resumes)], f"{change}: {st.resumes}"
    assert st.counts == {"build_book": 0, "book_prefix": 0}, st.counts
    assert r2["metrics"]["split_unavailable"] == [T2]
    _assert_same(r2, _fresh(prt, st, market=market), f"{change}: 응답 ≠ 새로 만든 응답")
    assert not st.violations, st.violations


@pytest.mark.parametrize("degraded", [False, True])
def test_15_checkpoint_does_not_outlive_the_book_horizon(router, degraded, clock, monkeypatch):
    """체크포인트를 남겨도 항목이 남는 기한은 보통 장부 수명(`_BOOK_MAX_AGE`)을 넘지 않는다 — 조용한 인스턴스에
    탈퇴자 장부가 오래 남지 않게(읽기 경로의 정리). 그 뒤 조회는 처음부터."""
    prt, st = router
    _router_api(prt)
    tm = _router_clock(monkeypatch, prt)
    if degraded:
        st.split_unavailable.add(_tk("US")[2])
    _responses(prt, st, market="US")
    tm["off"] += max(prt._BOOK_MAX_AGE, prt._BOOK_SWEEP_EVERY) + 1
    assert prt._book_peek("someone", "US", "fp", prt._time_mod.time()) is None
    assert not prt._book_cache and prt._book_bytes == 0
    _tick(st.prices["US"])
    st.resumes.clear()
    r2 = _responses(prt, st, market="US")
    assert st.resumes == [(("u1", "US"), False)], st.resumes
    _assert_same(r2, _fresh(prt, st, market="US"), "응답 ≠ 새로 만든 응답")


@pytest.mark.parametrize("market", MARKETS)
def test_16_responses_never_mutate_the_checkpoint(router, market, clock):
    """체크포인트는 일별 값·표식을 장부와 **같은 객체**로 가리킨다 — 응답을 만드는 소비자(라우터 ·
    portfolio_calculator · holdings_returns)가 하나라도 제자리에서 바꾸면 다음 틱 결과에 영구히 남는다.
    캐시 적중 · 이어 계산 · 다시 적중을 거친 뒤에도 체크포인트가 만든 때와 같다. 종목별 일별 목록과 참여 종목은
    바꿀 수 없는 모양이다."""
    prt, st = router
    _router_api(prt)
    _responses(prt, st, market=market)
    p1 = prt._book_cache[("u1", market)].prefix
    keep1 = copy.deepcopy(p1)
    _responses(prt, st, market=market)               # 캐시 적중 — 같은 Book 을 소비자가 다시 읽는다
    _tick(st.prices[market])
    st.resumes.clear()
    _responses(prt, st, market=market)               # 이어 계산 — 새 Book·체크포인트가 p1 의 객체를 같이 쓴다
    assert st.resumes == [(("u1", market), True)], st.resumes
    p2 = prt._book_cache[("u1", market)].prefix
    keep2 = copy.deepcopy(p2)
    _responses(prt, st, market=market)
    _assert_same(p1, keep1, "응답을 만들면서 첫 체크포인트가 바뀌었다")
    _assert_same(p2, keep2, "응답을 만들면서 이어 간 체크포인트가 바뀌었다")
    for p in (p1, p2):
        assert all(isinstance(d, tuple) for d in p.holdings), "종목별 일별 목록이 바꿀 수 있는 모양이다"
        assert all(isinstance(a, frozenset) for a in p.active), "참여 종목이 바꿀 수 있는 모양이다"
    book = prt._book_cache[("u1", market)].sb.book
    assert all(isinstance(d, tuple) for d in book.holdings) and all(isinstance(a, frozenset) for a in book.active)


_CHAIN_CLOCKS = [_et(2026, 12, 8, 8, 0), _et(2026, 12, 8, 9, 31), _et(2026, 12, 8, 11, 0),
                 _et(2026, 12, 8, 16, 1), _et(2026, 12, 8, 19, 30), _et(2026, 12, 8, 21, 0),
                 _kst(2026, 12, 8, 8, 59), _kst(2026, 12, 8, 9, 1), _kst(2026, 12, 8, 15, 59),
                 _kst(2026, 12, 8, 16, 1), _kst(2026, 12, 9, 0, 30)]
_CHAIN_KINDS = ["tick", "tick", "tick", "clock", "past_trade", "edit_q", "edit_px", "move_date", "delete",
                "price_cell", "today_trade", "last_row_trade", "k_row_trade", "burst_same_day", "split",
                "spin", "raw_hole", "nan_last", "nan_k", "window_shift", "div", "raw_bump"]


def _chain_trade(rng, w, m, days, d=None):
    tks = _tk(m) + ([SPEC[m]["foreign"][0]] if rng.random() < 0.1 else [])
    t = rng.choice(tks)
    d = d or rng.choice(days + ["2026-02-10", "2026-12-09", "2026-12-05", "2026-12-06"])
    typ = rng.choice(["ADD", "ADD", "SOLD", "SOLD", "ADJUST", "ADD_REG", "UPDATE"])
    q = rng.choice([1, 2, 3, 0.5, 10])
    origin = "user"
    if typ == "ADD_REG":
        typ, origin = "ADD", "registration"
    if typ == "ADJUST" and rng.random() < 0.5:
        q = -q
    price = _p(w, t, min(d, "2026-12-08"), rng.uniform(0.95, 1.05)) if rng.random() > 0.05 else None
    return _t(_next_id(w), d, t, typ, q, price, origin=origin)


def _chain_mutate(rng, w, m, days, clock) -> str:
    kind = rng.choice(_CHAIN_KINDS)
    tks = _tk(m)
    if kind == "tick":
        _tick(w, rng.uniform(0.98, 1.02))
    elif kind == "clock":
        clock["now"] = rng.choice(_CHAIN_CLOCKS)
    elif kind == "past_trade":
        w.log.append(_chain_trade(rng, w, m, days))
    elif kind == "edit_q" and w.log:
        r = rng.choice(w.log)
        r["q"] = (r["q"] or 0) + 1
    elif kind == "edit_px" and w.log:
        r = rng.choice(w.log)
        r["price"] = None if r["price"] is None else r["price"] * 1.01
    elif kind == "move_date" and w.log:
        rng.choice(w.log)["date"] = rng.choice(days)
    elif kind == "delete" and w.log:
        w.log.pop(rng.randrange(len(w.log)))
    elif kind == "price_cell":
        t, i = rng.choice(tks), rng.randrange(len(w.prices))
        w.prices.iloc[i, w.prices.columns.get_loc(t)] *= 1.01
    elif kind == "today_trade":
        w.log.append(_chain_trade(rng, w, m, days, "2026-12-08"))
    elif kind == "last_row_trade":
        w.log.append(_chain_trade(rng, w, m, days, days[-1]))
    elif kind == "k_row_trade":
        w.log.append(_chain_trade(rng, w, m, days, days[-2]))
    elif kind == "burst_same_day":
        d = rng.choice(days[-3:])
        for _ in range(4):
            w.log.append(_chain_trade(rng, w, m, days, d))
    elif kind == "split":
        w.split_events = {rng.choice(tks): [(rng.choice(days[100:]), rng.choice([2.0, 0.5, 3.0]))]}
    elif kind == "spin" and m == "US":
        t, d = rng.choice(tks), rng.choice(days[150:])
        w.source_spins = {t: [(d, 0.9)]}
        w.spinoffs = {t: [(d, 0.9)]}
    elif kind == "raw_hole":
        w.raw_holes = {rng.choice(tks): [rng.choice(days[-5:-1])]}
    elif kind == "nan_last":
        w.prices.iloc[-1, w.prices.columns.get_loc(rng.choice(tks))] = np.nan
    elif kind == "nan_k":
        w.prices.iloc[-2, w.prices.columns.get_loc(rng.choice(tks))] = np.nan
    elif kind == "window_shift":
        w.prices = w.prices.iloc[1:].copy()
    elif kind == "div":
        w.divs = {rng.choice(tks): [(rng.choice(days[50:]), 0.98)]}
    elif kind == "raw_bump":
        w.raw_bump = {(rng.choice(tks), rng.choice(days[-10:-1])): 1.001}
    return kind


@pytest.mark.parametrize("seed", [20261208, 1306])
def test_17_chained_checkpoints_random_walk(seed, clock):
    """체크포인트를 여러 번 이어 가며(한 사례 최대 8단계) 거래(과거·행 n−2·마지막 행·tail·같은 날 몰림·ADJUST
    음수·UPDATE·등록)·가격(과거 칸·행 n−2 칸 NaN·체결가 구멍·배당 재조정·창 이동)·분할·스핀오프·시계(장 전·
    개장·확정·자정 넘김)를 무작위로 바꾼다. 매 단계: 이어 계산 결과 = 처음부터 재계산 · 넘겨받은 체크포인트 불변 ·
    새 체크포인트(지문 포함 모든 필드) = 같은 입력으로 새로 만든 체크포인트. 시드 고정 — 실패는 재현된다."""
    import random
    rng = random.Random(seed)
    days = [d.strftime("%Y-%m-%d") for d in _IDX]
    stats = {"resumed": 0, "full": 0}
    for case in range(6):
        clock["now"] = rng.choice(_CHAIN_CLOCKS)
        m = rng.choice(MARKETS)
        w = _world(m)
        for _ in range(rng.randrange(0, 6)):
            w.log.append(_chain_trade(rng, w, m, days))
        a = _inp(w)
        p = _prefix(a)
        chain = []
        for _ in range(rng.randrange(1, 9)):
            chain.append(_chain_mutate(rng, w, m, days, clock))
            b = _inp(w)
            keep = copy.deepcopy(p)
            res = _resume(p, b)
            where = f"seed={seed} case={case} {m} {chain} now={clock['now']} resumed={res.resumed} ({res.reason})"
            _assert_same(_snapshot(res.book, b), _snapshot(_full(b), b), f"이어 계산 ≠ 전체 — {where}")
            _assert_same(p, keep, f"체크포인트가 바뀌었다 — {where}")
            pb = _prefix(b)
            assert (pb is None) == (res.prefix is None), where
            if pb is not None:
                _assert_same(res.prefix, pb, f"새 체크포인트 ≠ 새로 만든 체크포인트 — {where}")
            stats["resumed" if res.resumed else "full"] += 1
            p = res.prefix
    assert stats["resumed"] and stats["full"], f"두 경로를 다 거치지 않았다 {stats} — 시드를 바꾼다"


def test_18_resume_outcomes_are_counted_and_logged(clock, monkeypatch, caplog):
    """이어 계산/처음부터를 이유별로 센다 — 정상 무효화는 debug 라 운영에서 '매 틱 처음부터' 로 조용히 돌아가도
    아무도 모른다. 주기(`_STATS_LOG_EVERY`)마다 info 한 줄을 남기고 센 값을 비운다."""
    monkeypatch.setattr(hr, "_STATS_LOG_EVERY", 3600.0)
    hr.resume_stats(reset=True)
    w = _world("US")
    a = _inp(w)
    p = _prefix(a)
    x = _inp(_tick(w))
    assert _resume(p, x).resumed
    _resume(None, x)
    c = sc_past_buy("US")
    assert not _resume(_prefix(c.a), c.b).resumed
    assert not _resume(object(), x).resumed
    assert hr.resume_stats() == {"resumed": 1, "first": 1, "sched": 1, "not_prefix": 1}
    monkeypatch.setattr(hr, "_STATS_LOG_EVERY", 0.0)
    with caplog.at_level(logging.INFO, logger=hr.logger.name):
        _resume(p, x)
    lines = [r.getMessage() for r in caplog.records
             if r.name == hr.logger.name and r.levelno == logging.INFO and "증분 재생" in r.getMessage()]
    assert lines, "주기 로그가 없다"
    assert "이어 2" in lines[-1] and "처음부터 3" in lines[-1] and "sched 1" in lines[-1], lines[-1]
    assert hr.resume_stats() == {}, "로그를 남긴 뒤 센 값을 비운다"


@pytest.mark.parametrize("market", MARKETS)
def test_19_shadow_check_catches_a_checkpoint_the_digests_missed(market, clock, monkeypatch, caplog):
    """지문은 맞는데 상태가 틀린 체크포인트(지문이 놓친 무효화의 흉내) — 그림자 검증이 꺼져 있으면 틀린 값이
    나가고(검출력), 켜면 error 를 남기고 처음부터 재생한 값·체크포인트를 쓴다. 맞는 체크포인트는 그대로 이어 간다."""
    w = _world(market)
    p = _prefix(_inp(w))
    x = _inp(_tick(w))
    want = _snapshot(_full(x), x)
    bad = dataclasses.replace(p, market_value=tuple(v * 1.5 for v in p.market_value))
    monkeypatch.setattr(hr, "_SHADOW_RATE", 0.0)
    off = _resume(bad, x)
    assert off.resumed and _diff(_snapshot(off.book, x), want) is not None, "흉내가 결과를 바꾸지 않는다"
    monkeypatch.setattr(hr, "_SHADOW_RATE", 1.0)
    with caplog.at_level(logging.WARNING, logger=hr.logger.name):
        res = _resume(bad, x)
    assert not res.resumed and res.reason
    assert any(r.levelno >= logging.ERROR for r in caplog.records if r.name == hr.logger.name), "불일치를 조용히 넘겼다"
    _assert_same(_snapshot(res.book, x), want, "그림자 검증 뒤 값 ≠ 전체 재계산")
    _assert_same(res.prefix, _prefix(x), "그림자 검증 뒤 체크포인트 ≠ 새로 만든 체크포인트")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=hr.logger.name):
        ok = _resume(p, x)
    assert ok.resumed and not [r for r in caplog.records if r.name == hr.logger.name]
    _assert_same(_snapshot(ok.book, x), want, "그림자 검증을 통과한 이어 계산 ≠ 전체 재계산")


@pytest.mark.parametrize("raw,want", [(None, 0.0), ("", 0.0), ("0", 0.0), ("0.05", 0.05), ("1", 1.0),
                                      ("7", 1.0), ("-1", 0.0), ("abc", 0.0), ("nan", 0.0)])
def test_19_shadow_rate_parsing(raw, want):
    """`PFP_BOOK_SHADOW_RATE` — 기본 0(꺼짐). 읽을 수 없는 값은 0 (경고), 범위 밖은 [0, 1] 로."""
    assert hr._shadow_rate_from(raw) == want
