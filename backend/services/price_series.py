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
    # 종목별 세션 손익 {종목: {"q_session", "q_prev", "pnl", "price", "prev"}} — 브리핑이 카드와
    # 같은 정의의 종목별 1일 손익을 쓴다 (`daily_report._fetch_price_data`). 값을 낸 종목만.
    by_ticker:  Optional[dict] = None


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
    현금 먼저' 규칙(`funded_at_open`)이 이미 있던 현금으로 그 매수를 치른 것으로 읽어,
    오늘 등록하면 현금 $1,600 이 분모에서 사라졌다 (0.81% → 0.98%, 2026-11-25 검증).

    짝은 출처 표식으로 찾는다 (2026-11-27): `origin='registration'` 입금 ↔ 같은 날
    `origin='registration'` 매수, 금액이 같은 것. 메모는 보지 않는다 — 사용자가 메모를
    고쳐도 등록은 등록이고, 사용자가 일반 입금에 '○○ 보유 등록' 이라고 써도 등록이 아니다.
    표식 없는 옛 행은 예전 규칙 그대로다: 메모 '{티커} 보유 등록' + 같은 날 그 종목·같은
    금액의 매수. 어느 쪽이든 짝이 깨졌으면(날짜·금액을 고쳤거나 매수를 지웠으면) 일반 입금이다.
    """
    return _registration_pairs(trade_log, market)[0]


def _registration_pairs(trade_log: list, market: str) -> tuple[frozenset, frozenset]:
    """(등록 입금 id, 그 짝인 등록 매수 id) — 규칙은 `_registration_deposit_ids` 의 설명 그대로.

    매수 쪽 id 도 돌려주는 이유: 1DAY 는 그날 체결한 매매를 **체결가**로 센다
    (`portfolio_daily_change`). 보유 등록은 체결이 아니라 '이미 갖고 있다' 는 신고라서 그
    매수를 체결가(=평단)로 세면 평단과 전일 종가의 차이 전부가 오늘 수익이 된다 (평단 $150 ·
    전일 $230 이면 하루 +53%). 짝이 맞는 등록 매수는 전 세션부터 보유한 것으로 본다.
    """
    from backend.db.portfolio_repo import ORIGIN_REGISTRATION
    from backend.services.cash_ledger import cash_tolerance, dec
    tol = cash_tolerance(market)
    buys: dict = {}          # 표식 없는·사용자 매수: (종목, 날짜) → [(금액, id)]
    reg_buys: dict = {}      # 등록 매수: 날짜 → [(금액, id)]
    for tr in trade_log or []:
        if str(tr.get("type", "")).upper() in ("ADD", "BUY"):
            day = str(tr.get("date", ""))[:10]
            amount = dec(tr.get("q")) * dec(tr.get("price"))
            try:
                bid = int(tr.get("id") or 0)
            except (TypeError, ValueError):
                bid = 0
            if tr.get("origin") == ORIGIN_REGISTRATION:
                reg_buys.setdefault(day, []).append((amount, bid))
            else:
                key = (str(tr.get("ticker", "")).upper().strip(), day)
                buys.setdefault(key, []).append((amount, bid))
    ids = set()
    buy_ids = set()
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
        hit = next((i for i, (a, _b) in enumerate(amounts) if abs(a - want) <= tol), None)
        if hit is None:
            continue
        _amt, bid = amounts.pop(hit)       # 매수 하나는 입금 하나와만 짝이다
        if bid > 0:
            buy_ids.add(bid)
        try:
            tid = int(tr.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if tid > 0:
            ids.add(tid)
    return frozenset(ids), frozenset(buy_ids)


# 예전 1DAY 분모의 '전 세션 뒤 입출금 되돌리기'(`_flows_after`·`_cash_before_flows`)는 원장 재생의
# 차이(`session_window`)로 바뀌었다 (2026-11-30) — 그 규칙(재생 일정의 날짜 · 원장 정정·보유 등록은
# 새 돈이 아님 · 오늘 뒤 날짜는 되돌리지 않음 · 원래 현금 먼저)은 거기 그대로 있다.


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


_BUY_TYPES = ("ADD", "BUY")
_SELL_TYPES = ("SOLD", "SELL")
_QTY_DUST = 1e-6                 # cash_ledger.QTY_DUST 와 같은 값 — 그 안쪽은 0주
_RECENT_TRADE_DAYS = 14          # 다 판 종목을 1DAY 후보로 다시 볼 기간 (세션 두 개를 넉넉히 덮는다)


class SessionWindow(NamedTuple):
    """세션 창 (P, D] 의 원장 사실 — 카드(`portfolio_daily_change`)와 곡선
    (`portfolio_calculator.build_return_pct_curve`)이 **같은 분류**를 쓴다.

      during   {종목: [(부호 수량, 체결가)]} — (P, D] 의 **체결** 매수·매도
      x        그 순매수 금액 Σ s·p (매수 +, 매도 −)
      deposits (P, D] 의 외부 입금 합 (보유 등록 입금·'원장 정정' 현금 제외)
      recon    (P, D] 의 '원장 정정' 현금 (부호 포함) — 이미 있던 돈이라 하루 시작에 둔다
      q_prev   {종목: P 마감 수량}   q_sess {종목: D 마감 수량}
      cash_prev P 마감 현금 (지금 현금 기준으로 되돌린 값, '원장 정정' 현금은 더해 둔다)
    """
    during:    dict
    x:         float
    deposits:  float
    recon:     float
    q_prev:    dict
    q_sess:    dict
    cash_prev: float


def record_ids(trade_log: list, market: str) -> tuple[frozenset, frozenset, frozenset]:
    """(보유 등록 입금 id, 보유 등록 매수 id, '원장 정정' 현금 id) — 체결·입출금이 아닌 **기록**.

    보유 등록(입금 + 같은 금액 매수)은 '이미 갖고 있다' 는 신고이고 원장 정정은 화면 값을
    장부에 옮겨 적은 것이다. 둘 다 성과도 외부 입출금도 아니다 (운영자 결정 2026-11-30).
    카드와 곡선이 이 함수 하나로 고른다.
    """
    reg_dep, reg_buy = _registration_pairs(trade_log, market)
    return reg_dep, reg_buy, _reconcile_cash_ids(trade_log)


def _row_id(r: dict) -> int:
    try:
        return int(r.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def session_window(holdings_q: dict, cash_now: float, trade_log: list, market: str,
                   since, session, until) -> SessionWindow:
    """(P=`since`, D=`session`] 창의 원장 사실. 수량·현금은 **지금 보유에서 되돌려** 잰다.

    되돌릴 양은 재생 일정(`cash_ledger.effective_trade_log`)을 날짜까지 잘라 재생한 결과의 차이다
    — `until`(시장 기준 오늘)까지의 재생 − P(또는 D)까지의 재생. 그래서 매매·ADJUST·UPDATE·보유
    등록·입출금 어느 종류든 D 마감 **뒤** 날짜의 사건은 전부 다음 세션 몫으로 되돌아간다
    (예전에는 매수·매도만 되돌려, 장 전에 적은 ✎ 수정·보유 등록이 전날 카드에 새었다).
    `until` 뒤 날짜(옛 검증이 받은 2099 같은 미래 날짜)는 되돌리지 않는다 — 그 돈은 지금 현금에
    이미 있고 '전 마감과 지금 사이' 에 들어온 돈이 아니다.

    지금 보유를 기준으로 되돌리는 이유: 원장과 보유가 어긋난 옛 계정(정합화 전)도 화면에 보이는
    값으로 잰다. 원장에 한 번도 나오지 않은 보유는 그 수량 그대로다.
    """
    from backend.services.cash_ledger import effective_trade_log, replay_ledger
    reg_dep, reg_buy, recon_ids = record_ids(trade_log, market)
    sched = effective_trade_log(trade_log, market)

    def _upto(day):
        cut = day.isoformat()
        return replay_ledger([r for r in sched if str(r.get("date", ""))[:10] <= cut], market)

    st_p, st_d, st_u = _upto(since), _upto(session), _upto(until)

    def _q(st, t) -> float:
        pos = st.positions.get(t)
        return float(pos.qty) if pos is not None else 0.0

    tickers = set(holdings_q) | set(st_u.positions) | set(st_p.positions)
    q_prev, q_sess = {}, {}
    for t in tickers:
        if t in ("", "CASH"):
            continue
        now_q = float(holdings_q.get(t, 0.0))
        q_prev[t] = now_q - (_q(st_u, t) - _q(st_p, t))
        q_sess[t] = now_q - (_q(st_u, t) - _q(st_d, t))

    during: dict[str, list[tuple[float, float]]] = {}
    x = deposits = recon = 0.0
    lo, hi = since.isoformat(), session.isoformat()
    for r in sched:
        d = str(r.get("date", ""))[:10]
        if not (lo < d <= hi):
            continue
        t = str(r.get("ticker", "")).upper()
        typ = str(r.get("type", "")).upper()
        rid = _row_id(r)
        try:
            q = abs(float(r.get("q") or 0))
            p = float(r.get("price") or 0)
        except (TypeError, ValueError):
            _logger.warning("1DAY: 수량·가격을 못 읽은 원장 행 (id %s) — 세션 창에서 뺐다", rid)
            continue
        if t == "CASH":
            if rid in reg_dep:
                continue
            signed = q if typ == "DEPOSIT" else -q if typ == "WITHDRAW" else 0.0
            if rid in recon_ids:
                recon += signed
            elif typ == "DEPOSIT":
                deposits += q
        elif typ in _BUY_TYPES + _SELL_TYPES and rid not in reg_buy and q > 0:
            s = q if typ in _BUY_TYPES else -q
            during.setdefault(t, []).append((s, p))
            x += s * p
    cash_prev = cash_now - (float(st_u.cash) - float(st_p.cash)) + recon
    return SessionWindow(during, x, deposits, recon, q_prev, q_sess, cash_prev)


def funded_at_open(x: float, cash_open: float, deposits: float) -> float:
    """하루 시작부터 운용된 것으로 볼 입금 — **원래 현금 먼저, 입금은 모자란 만큼만**.

    그날 순매수(`x`)가 하루 시작 현금(`cash_open`)보다 크면 그 차액은 그날 입금이 치렀다. 그 몫은
    체결가에 투자된 돈이라 그날 수익률의 분모에 넣는다 — 그래야 수익률이 '체결가부터의 등락' 이
    된다. 나머지 입금(놀던 돈)은 하루 끝의 흐름이라 분모를 부풀리지 않는다. 카드와 곡선이 같이 쓴다.
    """
    if x <= 0 or deposits <= 0:
        return 0.0
    return min(max(0.0, x - cash_open), deposits)


def portfolio_daily_change(
    holdings: dict,
    raw_df: pd.DataFrame,
    live: Optional[dict] = None,
    now: Optional[datetime] = None,
    trade_log: Optional[list] = None,
    market: str = "US",
) -> PortfolioChange:
    """포트폴리오 전체 일변동 (금액, %, 기준일) + 그 값의 근거.

    **정의 (2026-11-30, 운영자 결정): 세션 D 의 1DAY = 자산곡선의 D 걸음** (단일 출처는 곡선,
    `portfolio_calculator.build_return_pct_curve`). D 는 보유 종목 가격의 기준일(장중이면 오늘,
    아니면 마지막 확정 세션), P 는 그 전 세션.

      분자  Σ 종목 [ P 마감 수량 × (현재가 − 전일 종가) + Σ_D 체결 s × (현재가 − 체결가) ]
      분모  Σ P 마감 수량 × 전일 종가 + P 마감 현금 + '원장 정정' 현금 + 그날 매수를 치른 입금

    · D 안에 체결한 매매는 **체결가로** 센다 (한국 QA: 카드 +5.34% · 곡선 +4.69%, 2026-11-30).
    · D 마감 **뒤** 날짜의 사건은 종류와 상관없이 다음 세션 몫이다 (`session_window`).
    · 보유 등록·✎ ADJUST·UPDATE 는 기록이지 성과가 아니다 — 그날 생긴 수량은 그날 손익도 분모도
      없다 (곡선은 그 값을 그날 가격의 현물 흐름으로 뺀다). 전 세션 마감 이전 날짜의 기록은 P 마감
      수량에 이미 있다.
    · 입출금은 성과가 아니다 (§2.9). 그날 매수를 치른 입금만 하루 시작에 두고(`funded_at_open`)
      나머지는 하루 끝의 흐름이다 — 놀던 입금은 1DAY 를 움직이지 않는다.
    · '원장 정정' 현금은 이미 있던 돈이라 하루 시작에 둔다 (ISSUES 2026-11-25 A).
    · 오늘 다 판 종목도 센다 — 보유 목록에 없어도 원장에서 찾는다 (`_RECENT_TRADE_DAYS`).
    · 새 계정의 첫날(P 마감 자산 0)은 곡선이 0% 기준점이라 걸음이 없다. 카드는 그날 매수를 치른
      입금을 분모로 '체결가부터의 수익률' 을 낸다 — 곡선에 비교할 걸음이 없는 유일한 경우다.

    `trade_log` 를 안 주면(원장을 모르는 호출자) 예전처럼 지금 보유 × 가격 변화 · 지금 현금이다.

    `counted`·`holdings_n`·`stale` 은 **임계값 없이 사실만** 싣는다. `holdings_n` 은 세션 D 에
    관여한 종목 수다 (P 마감 보유 · D 마감 보유 · D 체결 중 하나라도 있는 종목).
    """
    from datetime import date as _date, timedelta as _td
    live = live or {}

    held: dict[str, float] = {}
    key_of: dict[str, str] = {}          # 대문자 → 호출자가 준 키 (프레임 열 이름)
    for t, info in holdings.items():
        if t == "CASH":
            continue
        try:
            qty = float(info.get("q", 0) or 0)
        except (TypeError, ValueError):
            continue
        if qty == 0:
            continue
        up = str(t).upper().strip()
        held[up] = held.get(up, 0.0) + qty
        key_of.setdefault(up, t)
    try:
        cash = float(holdings.get("CASH", {}).get("q", 0) or 0)
    except (TypeError, ValueError):
        cash = 0.0

    today_mkt = _market_today(market, now)
    recent: set[str] = set()
    if trade_log is not None:
        lo = today_mkt - _td(days=_RECENT_TRADE_DAYS)
        for tr in trade_log:
            up = str(tr.get("ticker", "")).upper().strip()
            if up in ("", "CASH") or up in held:
                continue
            try:
                if _date.fromisoformat(str(tr.get("date", ""))[:10]) >= lo:
                    recent.add(up)
            except ValueError:
                continue

    def _key(up: str) -> str:
        return key_of.get(up, up)

    dcs: dict[str, Optional[DailyChange]] = {
        up: daily_change(raw_df, _key(up), live.get(_key(up)), now)
        for up in list(held) + sorted(recent)
    }

    # 세션 D 와 전 세션 P — 포트폴리오 시장 세션 종목에서 (`_flows_since` 의 고르는 순서).
    # 지금 보유가 먼저, 다 팔아 현금만 남았으면 최근에 판 종목으로.
    def _dates(attr: str):
        for pool in ([u for u in held if dcs.get(u)], [u for u in dcs if dcs.get(u)]):
            pairs = [(_key(u), getattr(dcs[u], attr)) for u in pool]
            got = _flows_since(pairs, market)
            if got is not None:
                return got, pairs
        return None, []

    since, prev_pairs = _dates("prev_as_of") if trade_log is not None else (None, [])
    session, _pairs = _dates("as_of") if trade_log is not None else (None, [])
    win: Optional[SessionWindow] = None
    if since is not None and session is not None:
        # 상한은 '오늘' — 포트폴리오 시장과 계산한 종목들의 시장 중 가장 늦은 날짜. 원장
        # 날짜는 포트폴리오 시장의 시계로 적히지만(routers/portfolio._market_today), 시장을
        # 넘기지 않는 호출자(기본값 US)가 한국 종목을 넘기면 한국 날짜의 오늘 입금이 '미래'
        # 로 빠진다. 두 시계의 차이는 하루뿐이라 2099 같은 옛 미래 날짜는 그래도 걸러진다.
        until = max([today_mkt] + [_market_now(t, now).date() for t, _d in prev_pairs])
        win = session_window(held, cash, trade_log, market, since, max(session, since), until)

    chg_val = 0.0
    base    = 0.0
    as_of: Optional[pd.Timestamp] = None
    counted = 0
    holdings_n = 0
    stale: list[str] = []
    by_ticker: dict[str, dict] = {}

    names = set(held) if win is None else (set(held) | set(win.q_prev) | set(win.during))
    for up in sorted(names):
        trades_t = win.during.get(up, []) if win else []
        q_d = win.q_sess.get(up, held.get(up, 0.0)) if win else held.get(up, 0.0)
        q_p = win.q_prev.get(up, held.get(up, 0.0)) if win else held.get(up, 0.0)
        if abs(q_d) <= _QTY_DUST:
            q_d = 0.0
        if abs(q_p) <= _QTY_DUST:
            q_p = 0.0
        if q_d == 0 and q_p == 0 and not trades_t:
            continue                                         # D 에 관여하지 않았다 (D 뒤에 생긴 종목)
        if q_p < 0 or q_d < 0:
            _logger.warning("1DAY: %s 의 세션 보유가 음수다 (P %.6g · D %.6g) — 원장과 보유가 "
                            "어긋났다. 그대로 센다", up, q_p, q_d)
        holdings_n += 1
        k = _key(up)
        dc = dcs[up] if up in dcs else daily_change(raw_df, k, live.get(k), now)
        if dc is None:
            # 변동률을 못 구해도 보유 가치는 분모에 반영해 %가 과장되지 않게 한다.
            # 체결가 대비 손익은 현재가만 있으면 잰다.
            p0 = last_price(raw_df, k, live.get(k), now)
            if p0:
                base += p0 * q_p
                chg_val += sum(s * (p0 - p) for s, p in trades_t)
            elif trades_t or q_p:
                _logger.warning("1DAY: %s 의 가격이 없다 — 이 종목의 세션 손익·분모가 빠진다", up)
            continue

        price, prev = dc.price, dc.prev_close
        if q_d == 0 and since is not None and dc.as_of.date() <= since:
            # 다 판 종목은 실시간가를 안 받을 수 있다 — 그러면 마지막 관측이 전 세션 종가다.
            prev = price
        # 그날 기록으로 생긴 수량(q_d − q_p − Σs)은 손익도 분모도 없다 — 곡선이 그날 가격으로 뺀다.
        chg_t = q_p * (price - prev) + sum(s * (price - p) for s, p in trades_t)
        chg_val += chg_t
        base    += q_p * prev
        by_ticker[k] = {"q_session": q_d, "q_prev": q_p, "pnl": round(chg_t, 4),
                        "price": price, "prev": prev}
        counted += 1
        if q_d > 0 and _is_behind_own_market(k, dc.as_of, now):
            stale.append(k)
        if as_of is None or dc.as_of > as_of:
            as_of = dc.as_of

    if counted == 0:
        return PortfolioChange(None, None, None, 0, holdings_n, tuple(stale))

    if win is not None:
        cash_open = max(win.cash_prev, min(cash, 0.0))
        cash = cash_open + funded_at_open(win.x, cash_open, win.deposits)
    base += cash

    if base <= 0:
        return PortfolioChange(None, None, as_of, counted, holdings_n, tuple(stale), by_ticker)
    return PortfolioChange(
        round(chg_val, 2), round(chg_val / base * 100, 4), as_of,
        counted, holdings_n, tuple(stale), by_ticker,
    )
