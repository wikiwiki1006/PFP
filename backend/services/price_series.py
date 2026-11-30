"""
services/price_series.py
────────────────────────
"일변동률" 계산의 단일 primitive.

이 모듈이 생기기 전에는 일변동률이 5곳에서 제각각 계산됐고
(portfolio_calculator 2곳, scheduler 2곳, routers 1곳), 모두
`iloc[-1]` / `iloc[-2]` 위치 기반이라 **ffill 로 복제된 유령 행**을
전혀 구분하지 못해 0% 를 반환했다.

핵심 규칙 — "마지막 두 개의 **실제 관측치**"
  · 값이 아니라 **날짜** 기준으로 판단한다.
    (마지막 두 '서로 다른 값'을 쓰면, 실제로 보합 마감한 날을 건너뛰고
     그 전날 변동률을 잘못 보고하게 된다. ^TNX·환율에서 흔하다.)
  · 미국 주식은 NYSE 거래일이 아닌 날짜의 행을 **캘린더 기준으로 제거**한다.
    값 비교 휴리스틱이 아니므로 DB에 유령 행이 남아 있어도 올바르게 동작한다.
  · 암호화폐·환율·선물·해외 상장 종목은 자기 캘린더로 실제 거래되므로
    필터를 적용하지 않는다.
"""
from __future__ import annotations

import logging
import time as _time
from datetime import datetime
from functools import lru_cache
from typing import NamedTuple, Optional

import numpy as np
import pandas as pd

from backend.services.market_calendar import (
    ET,
    KST,
    _holidays_for_year,
    kr_price_cutoff,
    now_et,
    now_kst,
    us_price_cutoff,
    uses_kr_session_calendar,
    uses_us_session_calendar,
)


class PortfolioChange(NamedTuple):
    """포트폴리오 일변동과 **그 값이 무엇으로 만들어졌는지**.

    앞의 세 필드가 값이고 뒤의 셋은 그 값의 근거다. 근거를 함께 내보내는
    이유는 집계가 부분 정보로도 그럴듯한 숫자를 내기 때문이다 — 10종목이
    전부 +10% 오른 날 1종목만 계산 가능하면 **+0.92%** 가 나온다. 유한하고
    범위도 그럴듯해서 어떤 가드에도 걸리지 않는다.

    `stale` 은 "자기 시장의 마지막 확정 세션보다 뒤처진 종목" 이다. 서로의
    `as_of` 를 비교하지 않는 이유가 있다 — 미국·한국을 함께 보유하면 두 시장의
    마지막 확정 세션이 원래 다르다(KST 오전에 미국은 전날, 한국은 오늘). 서로
    비교하면 혼합 포트폴리오가 항상 "날짜 섞임" 으로 뜬다. 기준은 각 종목이
    속한 시장이어야 한다.

    24시간 자산(암호화폐·환율·선물)은 세션 개념이 없어 이 판정에서 뺀다.
    """
    chg_val:    Optional[float]
    chg_pct:    Optional[float]
    as_of:      Optional[pd.Timestamp]   # 집계에 쓰인 가장 늦은 기준일
    counted:    int                      # 변동률을 구한 종목 수
    holdings_n: int                      # 구해야 했던 종목 수 (CASH 제외, 수량>0)
    stale:      tuple[str, ...]          # 자기 시장 기준 뒤처진 종목


_logger = logging.getLogger(__name__)

def _market_now(ticker: str, now: Optional[datetime]) -> datetime:
    """티커가 상장된 거래소 기준 현재 시각.

    이 모듈은 '오늘'을 `now_et()` 로만 정의하고 있었다. 한국 종목에는 틀린다.
    KRX 정규장 09:00~15:30 KST 는 ET 로 20:00~02:30 이라, **한국장이 열려
    있는 동안 ET 날짜는 하루 뒤처져 있다.**

    그래서 장중 실시간 가격이 들어오면 `daily_change` 가 '오늘 이전의 마지막
    종가'를 ET 날짜로 잘랐고, 어제(KST) 종가가 '오늘'로 분류돼 전일 종가에서
    빠졌다. 실측 (2026-09-11 10:35 KST, 005930.KS):

        프레임   09-08 269,500 · 09-09 269,500 · 09-10 269,000
        실시간   258,500
        결과     prev_close=269,500 (09-09)  chg=-4.08%   as_of=09-10
        정답     prev_close=269,000 (09-10)  chg=-3.90%   as_of=09-11

    이틀치 변동을 오늘 등락으로 부르고, 실시간 가격에 어제 날짜를 붙였다.
    차이가 작아 보이는 건 이틀이 비슷했기 때문이고, 구조는 매일 틀린다.
    """
    tz = KST if uses_kr_session_calendar(ticker) else ET
    if now is None:
        return now_kst() if tz is KST else now_et()
    if now.tzinfo is None:
        # naive 는 어느 시간대인지 알 수 없다. 임의로 붙이면 조용히 하루를
        # 밀 수 있으므로 그대로 돌려주고 호출자의 의도를 존중한다.
        return now
    return now.astimezone(tz) if tz is not None else now


class DailyChange(NamedTuple):
    price:      float              # 현재가 (장중이면 실시간, 아니면 마지막 확정 종가)
    prev_close: float              # 직전 거래일 종가
    chg_val:    float
    chg_pct:    float
    as_of:      pd.Timestamp       # price 의 기준 날짜
    prev_as_of: Optional[pd.Timestamp]
    is_live:    bool               # 장중 실시간 가격 사용 여부


def _us_trading_day_mask(idx: pd.DatetimeIndex) -> np.ndarray:
    """각 날짜가 NYSE 정규 거래일인지 (주말·공휴일 제외) — 인덱스 단위로 한 번에.

    `is_us_trading_day` 를 날짜마다 부르면 DatetimeIndex 를 파이썬으로 순회하며
    Timestamp 를 하나씩 만든다. 보유 종목 상세는 이걸 종목마다 반복하므로
    60종목 × 2500일 = 호출 15만 번이 되고, 그것이 그 화면 시간의 대부분이었다.

    판정 규칙은 `is_us_trading_day` 와 같다 — 주말이거나 그 해 NYSE 휴장일
    집합에 있으면 거래일이 아니다. 휴장일 집합은 이미 연도별로 캐시돼 있어,
    날짜당 한 번이던 조회가 인덱스에 등장하는 연도당 한 번이 된다.
    """
    if len(idx) == 0:
        return np.zeros(0, dtype=bool)
    # tz-aware 인덱스에서 `Timestamp.date()` 는 그 타임존의 날짜를 준다.
    # tz_localize(None) 이 같은 벽시계 날짜를 주므로 판정이 일치한다.
    days = (idx.tz_localize(None) if idx.tz is not None else idx).normalize()
    years = tuple(sorted(int(y) for y in days.year.unique()))
    return np.asarray((days.dayofweek < 5) & ~days.isin(_holiday_index(years)))


@lru_cache(maxsize=64)
def _holiday_index(years: tuple[int, ...]) -> pd.DatetimeIndex:
    """여러 연도의 NYSE 휴장일을 하나의 DatetimeIndex 로 — 연도 조합 단위 캐시.

    `_holidays_for_year` 자체는 이미 캐시돼 있지만, 그것을 합쳐 DatetimeIndex 를
    만드는 비용은 호출마다 다시 든다. 이 함수는 보유 종목마다 불리고 종목들의
    날짜 범위는 대개 같으므로, 연도 조합으로 캐시하면 그 고정비가 한 번으로 준다.
    DatetimeIndex 는 불변이라 캐시된 객체를 공유해도 안전하다.
    """
    holidays: set = set()
    for year in years:
        holidays |= set(_holidays_for_year(year))
    return pd.DatetimeIndex(sorted(holidays))


def _clean_series(raw_df: pd.DataFrame, ticker: str, now: Optional[datetime]) -> pd.Series:
    """티커의 실제 관측치만 남긴 시계열 반환.

    NaN 제거 → 중복 인덱스 제거 → (미국 주식이면) 비거래일 제거 + 미래 날짜 절단.
    """
    if ticker not in raw_df.columns:
        return pd.Series(dtype=float)

    s = raw_df[ticker].dropna()
    if s.empty:
        return s

    s = s[~s.index.duplicated(keep="last")].sort_index()

    if uses_us_session_calendar(ticker):
        # ① NYSE 비거래일(주말·공휴일) 행 제거 — DB에 유령 행이 남아 있어도 안전
        s = s[_us_trading_day_mask(s.index)]
        # ② 아직 거래가 시작되지 않은 날짜(장전의 오늘) 행 절단
        cutoff = pd.Timestamp(us_price_cutoff(now))
        s = s[s.index.normalize() <= cutoff]
    elif uses_kr_session_calendar(ticker):
        # 한국 종목에는 아무 필터도 없었다 — 미국 캘린더를 못 쓴다는 이유로
        # 분기 전체를 건너뛰었고, 그래서 장전 유령행이 그대로 남았다.
        # KRX 에도 컷오프가 있으니(kr_price_cutoff) 같은 처리를 한다.
        #
        # 휴장일 마스크는 걸지 않는다. KRX 캘린더는 관측 기반이라 소스에
        # 구멍이 나면 멀쩡한 거래일이 빠지는데(2026-09-10 이 실제로 그랬다),
        # 그걸 마스크로 쓰면 있는 종가를 지운다. 쓰기 쪽은 save_prices_to_db
        # 가 이미 막고 있으므로 읽기에서 한 번 더 지울 이유가 없다.
        cutoff = pd.Timestamp(kr_price_cutoff(_market_now(ticker, now)))
        s = s[s.index.normalize() <= cutoff]

    return s


def daily_change(
    raw_df: pd.DataFrame,
    ticker: str,
    live_price: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Optional[DailyChange]:
    """티커 하나의 일변동. 관측치가 2개 미만이면 None.

    live_price 가 주어지면(장중) 그것을 현재가로 쓰고, 직전 종가는
    **오늘 이전의 마지막 실제 종가**를 사용한다.
    """
    s = _clean_series(raw_df, ticker, now)
    if s.empty:
        return None

    n = _market_now(ticker, now)

    if live_price is not None and live_price > 0:
        today = pd.Timestamp(n.date())
        prior = s[s.index.normalize() < today]
        if prior.empty:
            return None
        prev_close = float(prior.iloc[-1])
        if prev_close <= 0:
            return None
        chg_val = float(live_price) - prev_close
        return DailyChange(
            price=float(live_price),
            prev_close=prev_close,
            chg_val=round(chg_val, 4),
            chg_pct=round(chg_val / prev_close * 100, 4),
            as_of=today,
            prev_as_of=prior.index[-1],
            is_live=True,
        )

    if len(s) < 2:
        return None

    price      = float(s.iloc[-1])
    prev_close = float(s.iloc[-2])
    if prev_close <= 0:
        return None

    chg_val = price - prev_close
    return DailyChange(
        price=price,
        prev_close=prev_close,
        chg_val=round(chg_val, 4),
        chg_pct=round(chg_val / prev_close * 100, 4),
        as_of=s.index[-1],
        prev_as_of=s.index[-2],
        is_live=False,
    )


def last_price(
    raw_df: pd.DataFrame,
    ticker: str,
    live_price: Optional[float] = None,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """관측치가 1개뿐이어서 변동률을 못 구하는 경우에도 쓸 수 있는 현재가.

    daily_change() 가 None 을 반환할 때 current_price 를 0 으로 떨어뜨리면
    시가총액·비중·손익이 전부 왜곡되므로, 가격만은 항상 별도로 확보한다.
    """
    if live_price is not None and live_price > 0:
        return float(live_price)
    s = _clean_series(raw_df, ticker, now)
    if s.empty:
        # 캘린더 필터로 전부 잘려나간 경우 원본의 마지막 값이라도 반환
        if ticker in raw_df.columns:
            col = raw_df[ticker].dropna()
            if not col.empty:
                return float(col.iloc[-1])
        return None
    return float(s.iloc[-1])


_BEHIND_CHECK_ERR_AT = 0.0


def _is_behind_own_market(
    ticker: str, as_of: pd.Timestamp, now: Optional[datetime],
) -> bool:
    """이 종목의 기준일이 **자기 시장의** 마지막 확정 세션보다 뒤처졌는지.

    서로의 `as_of` 를 비교하지 않는다. 미국·한국을 함께 보유하면 두 시장의
    마지막 확정 세션이 원래 다르다 — KST 오전이면 미국 종목은 전날, 한국
    종목은 오늘이 정상이다. 서로 비교하면 혼합 포트폴리오가 항상 "섞였다" 로
    뜬다.

    `<` 로 본다. 장중에는 실시간 가격이 주입돼 `as_of` 가 마지막 확정 세션보다
    **앞설** 수 있고 그건 정상이다.

    24시간 자산(암호화폐·환율·선물)은 세션 개념이 없어 판정하지 않는다.

    한국의 기대 세션은 15:30 캘린더가 아니라 16:00 KST 확정 세션이다
    (`market_calendar.last_settled_kr_session`) — 저장 가드가 16:00 전 같은 날 행을 받지
    않으므로, 15:30 으로 기대하면 15:30~16:00(과 그 뒤 첫 수집 전까지) 실시간가가 빠진 한국
    보유가 전부 '뒤처짐' 으로 걸렸다.
    """
    from backend.services.market_calendar import (
        last_completed_session, last_settled_kr_session,
        uses_kr_session_calendar, uses_us_session_calendar,
    )
    try:
        if uses_kr_session_calendar(ticker):
            expected = last_settled_kr_session(_market_now(ticker, now))
        elif uses_us_session_calendar(ticker):
            expected = last_completed_session(_market_now(ticker, now))
        else:
            return False
        return as_of.date() < expected
    except Exception:
        # 캘린더를 못 읽으면 "뒤처졌다" 고 단정하지 않는다 — 없는 결손을
        # 만드는 것이 빠뜨리는 것보다 나쁘다.
        #
        # 다만 **열었다는 사실은 남긴다** (§1.3c). 예전에는 로그가 없어서 이
        # 판정이 꺼진 채로 돌아도 아무도 몰랐다. 종목마다 불리므로 10분에 한 번.
        global _BEHIND_CHECK_ERR_AT
        now_ts = _time.time()
        if now_ts - _BEHIND_CHECK_ERR_AT >= 600:
            _BEHIND_CHECK_ERR_AT = now_ts
            _logger.warning("기준일 뒤처짐 판정 불가 — 캘린더 오류, 뒤처지지 않은 것으로 둔다 "
                            "(%s, 10분에 한 번만 기록)", ticker, exc_info=True)
        return False


def _reconcile_cash_ids(trade_log: list) -> frozenset:
    """'원장 정정' 현금 행의 id — 출처 표식 `origin='reconcile'`, 표식 없는 옛 행은 메모
    (`cash_ledger.RECONCILE_CASH_MEMO`)로 고른다.

    옛 계정의 첫 쓰기 때 `reconciliation_records` 가 화면 현금과 재생 현금의 차이를
    오늘 날짜 입금/출금으로 적는다. **새로 들어온 돈이 아니다** — 사용자가 전 세션
    마감에 이미 보고 있던 현금을 장부에 옮겨 적은 것이고, 오늘 날짜인 것은 재생 순서의
    맨 끝에 와야 해서다. 그걸 '전 세션 뒤 입금' 으로 되돌리면 $50,000 현금이 분모에서
    빠져 $1,000 입금 하나에 1DAY 가 +0.08% → +1.25% 로 15배 뛰었다 (2026-11-25 검증).

    재생 일정(`effective_trade_log`)은 메모를 버리지만 `id` 는 지킨다 — 당겨진 조각도
    원래 입금의 id 를 단다. 그래서 원래 거래 내역에서 id 를 모아 일정에서 거른다.
    id 가 없는 행(0)은 고르지 않는다 — 다른 id 없는 행까지 같이 걸러진다.

    표식(2026-11-27)이 있는 행은 메모를 보지 않는다. 예전에는 메모만 봐서, 사용자가 자기
    입금 메모에 '원장 정정' 이라고 쓰면 그 입금이 입출금에서 빠졌다 (ISSUES 2026-11-25
    나머지). 메모 판정은 표식이 생기기 전의 행(`origin` 없음)에만 남는다 — 그때는 서버가
    만든 행과 사용자가 쓴 행을 가를 다른 근거가 없다.
    """
    from backend.db.portfolio_repo import ORIGIN_RECONCILE
    from backend.services.cash_ledger import RECONCILE_CASH_MEMO
    ids = set()
    for tr in trade_log or []:
        if str(tr.get("ticker", "")).upper() != "CASH":
            continue
        origin = tr.get("origin")
        if origin is not None:
            if origin != ORIGIN_RECONCILE:
                continue
        elif str(tr.get("memo") or "").strip() != RECONCILE_CASH_MEMO:
            continue
        try:
            tid = int(tr.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if tid > 0:
            ids.add(tid)
    return frozenset(ids)


_REGISTRATION_SUFFIX = " 보유 등록"     # 표식 전의 옛 행: add_holding 의 입금 메모 '{티커} 보유 등록'


def _registration_deposit_ids(trade_log: list, market: str) -> frozenset:
    """'보유 등록' 입금의 id — 같은 날 같은 금액의 등록 매수와 짝인 것만.

    `POST /holdings/{ticker}` 는 "이미 갖고 있다" 를 입금 q×평단 + 매수(같은 날, 같은
    수량·단가)로 남긴다 — **현금 중립**이다 (routers/portfolio.add_holding).
    그 입금은 그 매수만 치렀고 원래 있던 현금은 건드리지 않았다. 일반 입금처럼 세면 '원래
    현금 먼저' 규칙(`_cash_before_flows` ③)이 이미 있던 현금으로 그 매수를 치른 것으로 읽어,
    오늘 등록하면 현금 $1,600 이 분모에서 사라졌다 (0.81% → 0.98%, 2026-11-25 검증).

    짝은 출처 표식으로 찾는다 (2026-11-27): `origin='registration'` 입금 ↔ 같은 날
    `origin='registration'` 매수, 금액이 같은 것. 메모는 보지 않는다 — 사용자가 메모를
    고쳐도 등록은 등록이고, 사용자가 일반 입금에 '○○ 보유 등록' 이라고 써도 등록이 아니다.
    표식 없는 옛 행은 예전 규칙 그대로다: 메모 '{티커} 보유 등록' + 같은 날 그 종목·같은
    금액의 매수. 어느 쪽이든 짝이 깨졌으면(날짜·금액을 고쳤거나 매수를 지웠으면) 일반 입금이다.
    """
    from backend.db.portfolio_repo import ORIGIN_REGISTRATION
    from backend.services.cash_ledger import cash_tolerance, dec
    tol = cash_tolerance(market)
    buys: dict = {}          # 표식 없는·사용자 매수: (종목, 날짜) → 금액들
    reg_buys: dict = {}      # 등록 매수: 날짜 → 금액들
    for tr in trade_log or []:
        if str(tr.get("type", "")).upper() in ("ADD", "BUY"):
            day = str(tr.get("date", ""))[:10]
            amount = dec(tr.get("q")) * dec(tr.get("price"))
            if tr.get("origin") == ORIGIN_REGISTRATION:
                reg_buys.setdefault(day, []).append(amount)
            else:
                key = (str(tr.get("ticker", "")).upper().strip(), day)
                buys.setdefault(key, []).append(amount)
    ids = set()
    for tr in trade_log or []:
        if (str(tr.get("ticker", "")).upper() != "CASH"
                or str(tr.get("type", "")).upper() != "DEPOSIT"):
            continue
        day = str(tr.get("date", ""))[:10]
        origin = tr.get("origin")
        if origin is not None:
            if origin != ORIGIN_REGISTRATION:
                continue
            amounts = reg_buys.get(day)
        else:
            memo = str(tr.get("memo") or "").strip()
            if not memo.endswith(_REGISTRATION_SUFFIX):
                continue
            ticker = memo[: -len(_REGISTRATION_SUFFIX)].strip().upper()
            amounts = buys.get((ticker, day)) if ticker else None
        if not amounts:
            continue
        want = dec(tr.get("q"))
        hit = next((i for i, a in enumerate(amounts) if abs(a - want) <= tol), None)
        if hit is None:
            continue
        amounts.pop(hit)                   # 매수 하나는 입금 하나와만 짝이다
        try:
            tid = int(tr.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if tid > 0:
            ids.add(tid)
    return frozenset(ids)


def _flows_after(schedule: list, since, until, skip_ids=frozenset()) -> tuple[float, float]:
    """재생 일정에서 `since` **뒤** · `until` **이하** 날짜의 (외부 입금 합, 외부 출금 합).

    · 전 세션 날짜의 사건은 그 날 마감 자산에 이미 들어 있다고 본다 — 원장은 날짜만 있고
      시각이 없어서, 같은 날을 빼면 전날 입금을 오늘 것으로 센다.
    · `until`(시장 기준 오늘) 뒤의 사건도 세지 않는다. 옛 검증은 2099-01-01 같은 미래
      날짜를 받았다(ISSUES P-8). 그 입금은 재생의 최종 현금 = 지금 현금에 이미 들어 있는데
      매일 '전 세션 뒤에 들어온 돈' 으로 되돌려져, 1DAY 가 날마다 7배쯤 컸다
      (0.08% → 0.58%, 2026-11-25 검증). 아직 오지 않은 날의 돈은 '전 마감과 지금 사이' 에
      들어온 돈일 수 없다.
    · `skip_ids` — 새 돈이 아닌 입출금 (`_reconcile_cash_ids` · `_registration_deposit_ids`).
      당겨진 조각도 원래 입금의 id 를 단다.
    날짜·금액을 못 읽는 행은 세지 않고 남긴다 (경고).
    """
    from datetime import date as _date
    dep = wd = 0.0
    bad = 0
    for tr in schedule or []:
        if str(tr.get("ticker", "")).upper() != "CASH":
            continue
        typ = str(tr.get("type", "")).upper()
        if typ not in ("DEPOSIT", "WITHDRAW"):
            continue
        try:
            d = _date.fromisoformat(str(tr.get("date", ""))[:10])
            q = abs(float(tr.get("q") or 0))
        except (TypeError, ValueError):
            bad += 1
            continue
        if not (since < d <= until):
            continue
        try:
            if int(tr.get("id") or 0) in skip_ids:
                continue
        except (TypeError, ValueError):
            pass
        if typ == "DEPOSIT":
            dep += q
        else:
            wd += q
    if bad:
        _logger.warning("1DAY 분모: 날짜·금액을 못 읽은 입출금 %d건은 되돌리지 않았다", bad)
    return dep, wd


def _cash_before_flows(cash: float, trade_log: list, since, market: str,
                       until=None) -> float:
    """1DAY 분모의 현금 — 지금 현금에서 `since`(전 세션) **뒤**의 외부 입출금을 되돌린 값.

    ① 입출금 날짜는 원장 재생의 일정(`cash_ledger.effective_trade_log`)에서 읽는다.
    재생은 나중 입금의 일부를 앞선 매수의 부족분으로 **그 매수일에** 당겨 쓴다 (규칙은
    거기 하나). 원래 거래 내역의 입금일로 세면, 오늘 입금 $10,000 중 11-20 매수에 쓰인
    $3,450 까지 '오늘 들어온 돈' 으로 되돌려 분모가 $3,490.80 → $40.80 이 됐다 —
    1DAY +98.73% (맞는 값 +1.11%, ISSUES R-2). 자산곡선 둘이 이미 같은 일정을 쓴다.

    ② 새 돈이 아닌 입출금은 되돌리지 않는다 — '원장 정정' 현금 행, 짝이 맞는 '보유 등록'
    입금, `until`(시장 기준 오늘) 뒤 날짜의 행 (`_reconcile_cash_ids`,
    `_registration_deposit_ids`, `_flows_after`).

    ③ 되돌린 현금 = max(지금 현금 − (입금 − 출금), 0). 같은 기간의 매매는 되돌리지 않는다
    (분자·분모 모두 지금 수량 — 그 매수분은 주식 쪽 분모 '지금 수량 × 전일 종가' 에 이미
    있다). 그래서 위 값은 '그 매매를 전 세션 마감에 했으면 남았을 현금' 이고, 그것이 음수면
    그 매매를 원래 현금으로 다 못 치렀다는 뜻이다 — 모자란 만큼은 전 세션 뒤 입금이 치렀고,
    그 몫은 매수분과 함께 전 마감에 있었던 것으로 본다(0 에서 멈춘다). **원래 현금 먼저,
    입금은 모자란 만큼만** — 원장 재생이 나중 입금을 앞선 매수의 '부족분만' 당기는 규칙과
    같다. 안 그러면 새 계좌의 첫날(오늘 입금 + 오늘 매수) 분모가 수량 × (전일 종가 − 매수가)
    만 남아 1DAY 가 ±100% 근처로 튄다. 지금 현금이 이미 음수인 옛 기록은 그 값까지.
    입금·출금은 따로 센 뒤 뺀다 — '보유 등록' 은 짝 판정으로 빠지므로 같은 날 출금이 그
    면제를 지우지 않는다.
    한때 '입금 먼저'(min(입금, 매수금))로 바꿨다가 되돌렸다 (2026-11-25 재검토): 판 돈으로
    산 교체 매매 날의 놀고 있는 $5,000 입금이 분모에 남아 0.6292% → 0.5434%, 같은 날 출금이
    등록 입금 면제를 지워 0.3855% → 0.4877%, 원래 현금으로 충분한 매수 날의 $1,000 입금이
    1DAY 를 움직였다. 첫 번째 틀린 사례였던 '보유 등록' 은 짝 판정(②)으로 푼다.
    """
    from datetime import date as _date
    from backend.services.cash_ledger import effective_trade_log
    if until is None:
        until = _date.max       # 상한을 모르는 호출자 — 예전처럼 전 세션 뒤 전부
    skip = _reconcile_cash_ids(trade_log) | _registration_deposit_ids(trade_log, market)
    dep, wd = _flows_after(effective_trade_log(trade_log, market), since, until, skip)
    return max(cash - (dep - wd), min(cash, 0.0))


def _market_today(market: str, now: Optional[datetime]):
    """포트폴리오 시장 기준 오늘 날짜 — 원장 날짜와 같은 시계 (routers/portfolio._market_today)."""
    tz = KST if market == "KR" else ET
    if now is None:
        return (now_kst() if tz is KST else now_et()).date()
    if now.tzinfo is None:
        return now.date()
    return now.astimezone(tz).date()


def _flows_since(prevs: list, market: str):
    """'전 세션' 날짜 — **포트폴리오 시장의 세션 캘린더를 따르는 종목**의 전일 종가 날짜.

    예전에는 모든 종목의 `prev_as_of` 중 가장 늦은 날이었다. 미국 포트폴리오에 24시간
    자산(BTC-USD)이 하나라도 있으면 월요일의 그 값은 일요일이 되고(BTC 의 전일 종가),
    주식 분모는 금요일 종가인데 토·일 입금은 '전 세션 전' 으로 분모에 남았다 — $100,000
    토요일 입금에 1DAY 0.34% → 0.02% (자산곡선 TWRR 은 0.34%, 2026-11-25 검증).
    분모의 주식 쪽이 그 시장 세션의 종가이므로 입출금 기준일도 그 세션이다.

    그 시장 세션 종목이 하나도 계산되지 않았으면 세션 캘린더가 있는 아무 종목, 그것도
    없으면(24시간 자산뿐) 전 종목 — 그때 분모가 그 종목들의 전일 값이다.
    `prevs` 는 [(ticker, prev_as_of Timestamp)]. 없으면 None.
    """
    from backend.services.market_calendar import uses_session_calendar

    def own(t: str) -> bool:
        return uses_kr_session_calendar(t) if market == "KR" else uses_us_session_calendar(t)

    for pick in (own, uses_session_calendar, lambda t: True):
        ds = [d for t, d in prevs if d is not None and pick(t)]
        if ds:
            return max(ds).date()
    return None


def portfolio_daily_change(
    holdings: dict,
    raw_df: pd.DataFrame,
    live: Optional[dict] = None,
    now: Optional[datetime] = None,
    trade_log: Optional[list] = None,
    market: str = "US",
) -> PortfolioChange:
    """포트폴리오 전체 일변동 (금액, %, 기준일) + 그 값의 근거.

    각 종목의 실제 변동액을 합산한다 — 화면에 보이는 종목별 행의 합과
    정의상 일치한다. 현금은 분모(기준 자산)에만 포함되고 변동에는 기여하지 않는다.
    `chg_val is None` 은 계산 가능한 종목이 하나도 없다는 뜻이다.

    분모는 **전 세션 마감 시점의 자산**이다 — 종목은 전일 종가, 현금은 그 뒤의
    입출금을 뺀 값. 입출금은 성과가 아니다 (CLAUDE.md §2.9, 기간 수익률은 TWRR).
    예전에는 지금 현금을 그대로 더해, ₩500,000 출금에 1DAY 가 −1.13% → −1.26% 로,
    ₩10조 입금에 +0.00% 로 움직였다. `trade_log` 를 주면 전 세션 날짜 **뒤** · 시장 기준
    오늘 **이하**의 DEPOSIT/WITHDRAW 를 현금에서 되돌린다 — 날짜는 원장 재생이 쓴 일정이다
    (`_cash_before_flows`). 전 세션은 `market`(포트폴리오 시장) 세션 종목의 전일 종가
    날짜다 (`_flows_since`). '원장 정정' 현금 행과 짝이 맞는 '보유 등록' 입금은 새 돈이
    아니라 되돌리지 않는다. 주지
    않으면 예전처럼 지금 현금이다 (원장을 모르는 호출자). 같은 날의 매매는 되돌리지
    않는다 — 분자가 지금 수량 기준(화면의 종목별 행 합)이라 분모도 지금 수량으로 맞춘다.

    `counted`·`holdings_n`·`stale` 은 **임계값 없이 사실만** 싣는다. "몇 %
    미만이면 못 믿는가" 는 표시 계층의 결정이고, 여기서 정하면 근거 없는 상수가
    하나 더 생긴다.
    """
    live = live or {}
    chg_val = 0.0
    base    = 0.0
    as_of: Optional[pd.Timestamp] = None
    prevs: list[tuple[str, pd.Timestamp]] = []      # (종목, 전일 종가 날짜) — 입출금 기준일용
    counted = 0
    holdings_n = 0
    stale: list[str] = []

    for t, info in holdings.items():
        if t == "CASH":
            continue
        try:
            qty = float(info.get("q", 0) or 0)
        except (TypeError, ValueError):
            continue
        if qty == 0:
            continue
        holdings_n += 1

        dc = daily_change(raw_df, t, live.get(t), now)
        if dc is None:
            # 변동률을 못 구해도 보유 가치는 분모에 반영해 %가 과장되지 않게 한다
            p = last_price(raw_df, t, live.get(t), now)
            if p:
                base += p * qty
            continue

        chg_val += dc.chg_val * qty
        base    += dc.prev_close * qty
        counted += 1
        if _is_behind_own_market(t, dc.as_of, now):
            stale.append(t)
        if as_of is None or dc.as_of > as_of:
            as_of = dc.as_of
        if dc.prev_as_of is not None:
            prevs.append((t, dc.prev_as_of))

    if counted == 0:
        return PortfolioChange(None, None, None, 0, holdings_n, tuple(stale))

    try:
        cash = float(holdings.get("CASH", {}).get("q", 0) or 0)
    except (TypeError, ValueError):
        cash = 0.0
    since = _flows_since(prevs, market) if trade_log is not None else None
    if since is not None:
        # 상한은 '오늘' — 포트폴리오 시장과 계산한 종목들의 시장 중 가장 늦은 날짜. 원장
        # 날짜는 포트폴리오 시장의 시계로 적히지만(routers/portfolio._market_today), 시장을
        # 넘기지 않는 호출자(기본값 US)가 한국 종목을 넘기면 한국 날짜의 오늘 입금이 '미래'
        # 로 빠진다. 두 시계의 차이는 하루뿐이라 2099 같은 옛 미래 날짜는 그래도 걸러진다.
        until = max([_market_today(market, now)]
                    + [_market_now(t, now).date() for t, _d in prevs])
        cash = _cash_before_flows(cash, trade_log, since, market, until=until)
    base += cash

    if base <= 0:
        return PortfolioChange(None, None, as_of, counted, holdings_n, tuple(stale))
    return PortfolioChange(
        round(chg_val, 2), round(chg_val / base * 100, 4), as_of,
        counted, holdings_n, tuple(stale),
    )
