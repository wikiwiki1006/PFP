"""
services/market_calendar.py
───────────────────────────
미국 증시(NYSE) 거래일·장중 상태 판정의 단일 진실 공급원.

이 모듈이 생기기 전에는 `_is_market_open()` 이 3곳에 중복 구현돼 있었고
(routers/portfolio.py, services/market_data.py, services/daily_report.py),
모두 "주말이 아니면 거래일"로 간주해 **공휴일을 전혀 처리하지 못했다**.
그 결과 공휴일에는 장이 열린 것으로 오판하고, 전일 종가를 그대로 복사한
유령 행이 당일 종가로 저장·표시돼 일변동률이 0%가 되는 버그가 발생했다.

pandas 내장 holiday 규칙만 사용한다 (신규 의존성 없음).
2026년 기준 실제 NYSE 휴장일 10일과 정확히 일치함을 검증했다:
  01-01, 01-19, 02-16, 04-03, 05-25, 06-19, 07-03, 09-07, 11-26, 12-25
"""
from __future__ import annotations

import logging
import time as _time
from datetime import date, datetime, time as _dtime, timedelta
from functools import lru_cache
from typing import Literal, Optional

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    try:
        import pytz  # type: ignore
        ET = pytz.timezone("America/New_York")
    except Exception:
        ET = None  # type: ignore

_MARKET_OPEN  = _dtime(9, 30)
_MARKET_CLOSE = _dtime(16, 0)

# 미국 증시 캘린더를 따르지 않는 티커 (24/7 또는 해외 거래소)
_NON_US_EXACT = {"^KS11", "^KQ11", "^N225", "^TOPX", "^HSI", "^STOXX50E", "^FTSE", "^GDAXI"}
_NON_US_SUFFIX = (
    "-USD",   # 암호화폐 (BTC-USD)
    "=X",     # 환율 (USDKRW=X)
    "=F",     # 선물 (GC=F, CL=F)
    ".KS", ".KQ",          # 한국
    ".T",  ".HK", ".SS", ".SZ",   # 일본·홍콩·중국
    ".L",  ".DE", ".PA", ".AS", ".SW", ".MI",  # 유럽
    ".TO", ".V",           # 캐나다
    ".AX",                 # 호주
)


def uses_us_session_calendar(ticker: str) -> bool:
    """해당 티커가 NYSE 거래일 캘린더를 따르는지.

    False 인 종목(암호화폐·환율·선물·해외 상장)은 주말/미국 공휴일에도
    실제로 거래되므로, 거래일 필터·유령행 제거 대상에서 제외해야 한다.
    """
    t = str(ticker).upper().strip()
    if t in _NON_US_EXACT:
        return False
    return not t.endswith(_NON_US_SUFFIX)


# maxsize 는 조회하는 서로 다른 연도 수보다 커야 한다. 32 였을 때 41개 연도를
# 훑으면 캐시가 완전히 무너졌다 — 32개 연도 2회 조회 339ms(적중 32) 대 41개 연도
# 2회 조회 798ms(적중 0). LRU 라 매 조회가 직전 것을 밀어내 적중률이 0이 된다.
# 값은 연도당 frozenset 10개짜리라 256개를 들고 있어도 메모리는 무시할 만하다.
_HOLIDAY_ERROR_LOGGED: set[int] = set()


# 규칙 밖의 NYSE 임시 휴장 (국가 애도일·재해). 규칙으로는 구할 수 없어 표로 둔다 — 보관 5년
# 안의 날짜가 빠지면 저장 가드가 그날 ffill 가짜 종가를 받고, 기대 세션이 존재하지 않는 날을
# 가리켜 그 다음 날까지 모든 미국 종목이 '뒤처짐' 이 된다 (2026-11-30 검토: 2025-01-09 카터 애도일).
# **새 임시 휴장이 발표되면 여기에 날짜를 더한다** (출처: NYSE 공지 · nyse.com/markets/hours-calendars).
# 임시 조기 폐장은 `_early_closes_for_year` 가 규칙만 안다 — 필요하면 그쪽에 같은 방식의 표를 둔다.
_US_ADHOC_CLOSURES: frozenset[date] = frozenset({
    date(2001, 9, 11), date(2001, 9, 12), date(2001, 9, 13), date(2001, 9, 14),  # 9·11
    date(2004, 6, 11),                       # 레이건 애도일
    date(2007, 1, 2),                        # 포드 애도일
    date(2012, 10, 29), date(2012, 10, 30),  # 허리케인 샌디
    date(2018, 12, 5),                       # 부시(41대) 애도일
    date(2025, 1, 9),                        # 카터 애도일
})


@lru_cache(maxsize=256)
def _holidays_for_year(year: int) -> frozenset[date]:
    """해당 연도의 NYSE 정기 휴장일 집합 (연도별 메모이제이션)."""
    from pandas.tseries.holiday import (
        AbstractHolidayCalendar, Holiday, nearest_workday, sunday_to_monday,
        USMartinLutherKingJr, USPresidentsDay, GoodFriday,
        USMemorialDay, USLaborDay, USThanksgivingDay,
    )

    class _NYSECalendar(AbstractHolidayCalendar):
        rules = [
            Holiday("NewYears", month=1, day=1, observance=sunday_to_monday),
            USMartinLutherKingJr,
            USPresidentsDay,
            GoodFriday,
            USMemorialDay,
            Holiday("Juneteenth", month=6, day=19,
                    start_date="2022-06-20", observance=nearest_workday),
            Holiday("IndependenceDay", month=7, day=4, observance=nearest_workday),
            USLaborDay,
            USThanksgivingDay,
            Holiday("Christmas", month=12, day=25, observance=nearest_workday),
        ]

    # 실패를 삼키지 않는다. 예전에는 `except Exception: return frozenset()` 였다.
    # 빈 집합은 "휴장일이 없다" 는 단정이라 **모든 평일이 거래일**이 되고:
    #   · 저장 가드(§1.6)가 추수감사절 같은 휴장일의 ffill 가짜 종가를 영구 저장한다
    #   · next_close_reset 이 휴장일 16:30 을 초기화 시각으로 준다
    #   · 로그는 한 줄도 없다
    # 게다가 lru_cache 가 그 빈 집합을 붙들어, 원인이 사라져도 프로세스가 끝날
    # 때까지 계속 틀렸다. (테스트 역할이 AbstractHolidayCalendar.holidays 를
    # 망가뜨려 재현했다 — pandas 를 올리면 실제로 생길 수 있는 일이다.)
    #
    # 예외는 lru_cache 에 남지 않으므로 원인이 고쳐지면 다음 호출부터 맞는다.
    # 호출자 쪽은: 저장 가드가 전체를 try 로 감싸 경고 + 저장 안 함(닫힌 방향),
    # 장 상태 판정은 오류가 그대로 드러난다.
    try:
        days = _NYSECalendar().holidays(f"{year}-01-01", f"{year}-12-31")
        return frozenset(d.date() for d in days) | frozenset(
            d for d in _US_ADHOC_CLOSURES if d.year == year)
    except Exception:
        if year not in _HOLIDAY_ERROR_LOGGED:        # 호출마다 쏟아지지 않게 연도당 한 번
            _HOLIDAY_ERROR_LOGGED.add(year)
            logger.error("NYSE 휴장일 계산 실패 (%d) — 거래일을 판정할 수 없다", year,
                         exc_info=True)
        raise


def now_et() -> datetime:
    """현재 시각(미 동부). tz 정보가 없으면 UTC-4 근사."""
    if ET is not None:
        return datetime.now(ET)
    from datetime import timezone
    return datetime.now(timezone.utc) + timedelta(hours=-4)


try:
    KST = ZoneInfo("Asia/Seoul")
except Exception:  # pragma: no cover
    KST = None  # type: ignore


def now_kst() -> datetime:
    """현재 시각(한국). 로그·화면 표시용."""
    n = now_et()
    return n.astimezone(KST) if KST is not None else n


try:
    JST = ZoneInfo("Asia/Tokyo")
except Exception:  # pragma: no cover
    JST = None  # type: ignore


def now_jst() -> datetime:
    """현재 시각(일본). 도쿄증권거래소 세션 판정용."""
    n = now_et()
    return n.astimezone(JST) if JST is not None else n


def et_to_kst_label(et_hour: int, et_minute: int = 0) -> str:
    """ET 기준 시각을 오늘 날짜로 환산한 KST 표기 (예: '17:00 ET' → '06:00 KST (익일)').

    서머타임 때문에 ET↔KST 시차가 13/14시간으로 바뀌므로 고정 문자열을 쓰면 안 되고,
    실제 날짜로 변환해야 한다. 스케줄 **판정 로직은 ET 를 그대로 쓴다** — KST 로
    고정하면 서머타임 전환 때 장 마감 전에 수집이 돌아 미확정 종가를 저장하게 된다.
    """
    if ET is None or KST is None:
        return f"{et_hour:02d}:{et_minute:02d} ET"
    base = now_et().replace(hour=et_hour, minute=et_minute, second=0, microsecond=0)
    k = base.astimezone(KST)
    day = "" if k.date() == base.date() else " (익일)"
    return f"{k.strftime('%H:%M')} KST{day}"


def is_us_trading_day(d: date) -> bool:
    """해당 날짜가 실제 NYSE 정규 거래일인지 (주말·공휴일 제외)."""
    if hasattr(d, "date") and not isinstance(d, date):
        d = d.date()  # type: ignore[assignment]
    if d.weekday() >= 5:
        return False
    return d not in _holidays_for_year(d.year)


# ── 조기 폐장 (13:00 ET) ─────────────────────────────────────────────────────
#
# NYSE 는 1년에 2~3번 13:00 ET 에 정규장을 닫는다 (시간외 late trading 도 20:00 이
# 아니라 17:00 에 끝난다 — nyse.com/markets/hours-calendars 각주). 예전에는 16:00
# 하나만 알아서, 2026-11-27(추수감사절 다음 날) 13:00~16:00 ET 에 이미 끝난 세션을
# '장중' 으로 표시하고 last_completed_session 이 직전 세션(11-25)에 머물렀다.
#
# 규칙 (2026~2028 공식 달력과 대조):
#   · 추수감사절 다음 날(금) — 매년
#   · 7월 3일 — 그날이 거래일일 때만. 7/4 가 토요일이면 7/3(금)이 대체 휴장이라
#     조기 폐장이 없고(2026), 7/4 가 일·월요일이면 7/3 은 주말이다(2027 은 7/2 금요일
#     정상 마감). 2028-07-03(월)은 조기 폐장.
#   · 12월 24일 — 그날이 거래일일 때만. 12/25 가 토요일이면 12/24(금)이 대체 휴장
#     (2027), 12/25 가 일·월요일이면 12/24 는 주말이다.
# 임시 결정(국가 애도일 휴장·특별 조기 폐장)은 규칙이 아니라 이 표에 없다.
_EARLY_CLOSE     = _dtime(13, 0)
_EARLY_EXT_CLOSE = _dtime(17, 0)


@lru_cache(maxsize=256)
def _early_closes_for_year(year: int) -> frozenset[date]:
    """해당 연도의 NYSE 조기 폐장일 (13:00 ET)."""
    nov1 = date(year, 11, 1)
    thanksgiving = nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)   # 넷째 목요일
    days = {thanksgiving + timedelta(days=1)}
    for d in (date(year, 7, 3), date(year, 12, 24)):
        if is_us_trading_day(d):
            days.add(d)
    return frozenset(days)


def is_us_early_close(d: date) -> bool:
    """그 날이 NYSE 조기 폐장일(13:00 ET)인지."""
    if hasattr(d, "date") and not isinstance(d, date):
        d = d.date()  # type: ignore[assignment]
    if isinstance(d, datetime):
        d = d.date()
    return d in _early_closes_for_year(d.year)


def us_close_time(d: date) -> _dtime:
    """그 날 NYSE 정규장 마감 시각 (ET) — 보통 16:00, 조기 폐장일 13:00.

    마감을 기준으로 자르는 곳(종가 확정·뉴스 마감 컷·캐시 초기화)은 16:00 을 직접
    쓰지 말고 이것을 부른다.
    """
    return _EARLY_CLOSE if is_us_early_close(d) else _MARKET_CLOSE


def us_close_datetime(d: date) -> datetime:
    """그 날 정규장 마감 시각 (ET 시간대가 붙은 datetime)."""
    if isinstance(d, datetime):
        d = d.date()
    return datetime.combine(d, us_close_time(d), tzinfo=ET)


def _as_et(n: datetime) -> datetime:
    """시간대가 붙은 시각은 ET 로 바꾼다. 없는 시각은 이미 ET 현지 시각으로 본다.

    예전에는 붙은 시간대를 그대로 읽어 20:30Z(= 15:30 ET)를 '20:30 → 오늘 마감 뒤' 로 봤다.
    """
    if n.tzinfo is not None and ET is not None:
        return n.astimezone(ET)
    return n


def us_market_status(now: Optional[datetime] = None) -> Literal["pre", "open", "post", "closed"]:
    """현재 미국 증시 상태.

    closed — 오늘이 거래일이 아님 (주말·공휴일)
    pre    — 거래일이지만 09:30 ET 이전
    open   — 09:30 ~ 마감(16:00 ET, 조기 폐장일 13:00 ET)
    post   — 마감 이후
    """
    n = _as_et(now) if now is not None else now_et()
    if not is_us_trading_day(n.date()):
        return "closed"
    t = n.time()
    if t < _MARKET_OPEN:
        return "pre"
    if t < us_close_time(n.date()):
        return "open"
    return "post"


def is_us_market_open(now: Optional[datetime] = None) -> bool:
    return us_market_status(now) == "open"


# 시간외 거래 시간대 (프리마켓 04:00, 애프터마켓 20:00 ET)
_EXT_OPEN  = _dtime(4, 0)
_EXT_CLOSE = _dtime(20, 0)


def is_us_extended_hours(now: Optional[datetime] = None) -> bool:
    """미국 주식 가격이 **변할 수 있는** 시간대인지 (프리·정규·애프터마켓).

    정규장 마감 후에도 20:00 ET 까지는 시간외 거래로 가격이 실제로 움직인다.
    이 시간대 밖(심야·주말·공휴일)에는 가격이 고정이므로 캐시를 재수집할 필요가 없다.
    조기 폐장일에는 시간외(late trading)도 17:00 ET 에 끝난다.
    """
    n = _as_et(now) if now is not None else now_et()
    if not is_us_trading_day(n.date()):
        return False
    ext_close = _EARLY_EXT_CLOSE if is_us_early_close(n.date()) else _EXT_CLOSE
    return _EXT_OPEN <= n.time() < ext_close


def last_completed_session(now: Optional[datetime] = None) -> date:
    """마지막으로 **종가가 확정된** 거래일.

    오늘이 거래일이고 마감(16:00 ET, 조기 폐장일 13:00 ET)을 지났으면 오늘,
    아니면 직전 거래일. 장전·장중·주말·공휴일에는 모두 '직전에 끝난 거래일'을 가리킨다.
    """
    n = _as_et(now) if now is not None else now_et()
    d = n.date()
    if is_us_trading_day(d) and n.time() >= us_close_time(d):
        return d
    d -= timedelta(days=1)
    for _ in range(15):  # 연휴가 아무리 길어도 15일 내에 거래일 존재
        if is_us_trading_day(d):
            return d
        d -= timedelta(days=1)
    return d


def us_price_cutoff(now: Optional[datetime] = None) -> date:
    """미국 주식 가격 시계열에서 **허용되는 가장 늦은 날짜**.

    09:30 ET 이후(장중·장후)에는 오늘 날짜의 실시간/당일 봉이 유효하므로 오늘.
    그 이전(장전·주말·공휴일)에는 오늘 날짜 행이 존재하더라도 그것은
    아직 거래가 없었다는 뜻이므로 → 마지막 확정 거래일까지만 인정한다.
    이 규칙이 "장전 유령행"을 값 비교가 아닌 **캘린더 기준**으로 잘라낸다.
    """
    n = _as_et(now) if now is not None else now_et()
    d = n.date()
    if is_us_trading_day(d) and n.time() >= _MARKET_OPEN:
        return d
    return last_completed_session(n)


# ── 한국 증시 (KRX) ──────────────────────────────────────────────────────────
#
# 미국은 공휴일이 규칙으로 정의돼 계산할 수 있지만, 한국은 설·추석이 음력이라
# 규칙만으로는 구할 수 없다. 대체공휴일·임시공휴일도 해마다 바뀐다.
#
# 그래서 규칙을 짜는 대신 **실제 거래가 있었던 날**을 KOSPI 지수 시세에서
# 읽는다. 지수가 존재하는 날이 곧 개장일이고, 음력 명절도 자동으로 반영된다.
# 결과는 DB 에 캐시해 두고 하루 한 번만 갱신한다.

_KRX_OPEN  = _dtime(9, 0)
_KRX_CLOSE = _dtime(15, 30)
# 같은 날 한국 일봉을 **확정 종가**로 믿는 시각. 정규장은 15:30 동시호가로 끝나지만 야후
# 한국 시세는 약 20분 늦어, 그 전의 같은 날 일봉은 동시호가 전 값일 수 있다 (운영 11-27
# 삼성전자 15:45 저장 178,800 · 공식 179,100). 캘린더(`last_completed_kr_session`)는 15:30,
# 확정 판정(`last_settled_kr_session` · `is_kr_day_settled`)은 이 시각이다.
KR_SETTLE_AT = _dtime(16, 0)


# 캘린더를 지수 하나로 만들지 않는다.
#
# ^KS11 은 정규 거래일인데도 행이 통째로 빠질 때가 있다. 2026-09-10(목)이
# ^KS11 과 ^KQ11 양쪽 모두에 없었지만 005930.KS 와 000660.KS 에는 정상 봉이
# 있었다 — KRX 는 열려 있었고 야후의 **지수 피드만** 구멍이 났다.
#
# 이 집합은 "없으면 휴장"으로 읽히므로 그 구멍이 그대로 휴장일이 된다. 그러면
# save_prices_to_db 의 가드가 그날 종가를 영구히 거부하고(가드는 날짜 선후가
# 아니라 개장 여부를 보므로 나중에 다시 받아도 통과하지 못한다),
# last_completed_kr_session 은 그 전날을 가리켜 수집기는 이미 최신이라고 믿는다.
# 아무도 모르는 채로 하루가 영구히 사라진다. 실제로 09-10 종가는 ^KS11 과
# 005930.KS 모두 DB 에 없었다.
#
# 그래서 지수 + 대형주 두 종목의 **합집합**으로 만든다. 어느 하나라도 거래된
# 날은 개장일이다 — 정의상 맞는 판정이고, 세 소스가 같은 날을 동시에 빠뜨려야
# 구멍이 생긴다. 소스끼리 어긋나면 경고로 남긴다: 합집합이 고장 난 소스를
# 조용히 덮어 주면 피드가 망가진 것을 아무도 모른다.
_KRX_CALENDAR_SOURCES = ("^KS11", "005930.KS", "000660.KS")


# 프로세스 안 메모. DB 캐시(2시간)만으로는 부족하다 — save_prices_to_db 는
# 프레임의 **행마다** is_kr_trading_day 를 부르고, 그 한 번이 DB 왕복 1회다.
# 2년 프레임 한 장이면 약 500회, 측정으로 992ms 가 캘린더 재조회에만 쓰였다.
# 2시간 동안 바뀌지 않는 집합을 500번 다시 읽는 것이므로 전부 낭비다.
#
# TTL 을 DB 쪽(7200s)보다 훨씬 짧게 둔다. 길게 잡으면 DB 캐시가 스스로 고쳐진
# 뒤에도 이 프로세스만 옛 스냅샷을 들고 있게 된다. 실패는 더 짧게 기억한다 —
# 소스가 잠깐 죽었을 때 10분씩 평일 폴백에 머물 이유가 없다.
#
# 락은 걸지 않는다. 경합하면 조회가 두 번 날 뿐 결과는 같다.
_KRX_MEMO_TTL      = 600.0
_KRX_MEMO_TTL_FAIL = 60.0
_krx_memo: tuple = (0.0, frozenset())


def reset_krx_calendar_memo() -> None:
    """프로세스 메모를 비운다 (테스트·수동 갱신용). DB 캐시는 건드리지 않는다."""
    global _krx_memo
    _krx_memo = (0.0, frozenset())


def _krx_trading_days() -> frozenset:
    """최근 2년간 KRX 실제 개장일 (프로세스 메모 → DB 캐시 → 소스)."""
    global _krx_memo
    ts, memo = _krx_memo
    if ts and (_time.monotonic() - ts) < (_KRX_MEMO_TTL if memo else _KRX_MEMO_TTL_FAIL):
        return memo
    days = _krx_trading_days_fetch()
    _krx_memo = (_time.monotonic(), days)
    return days


def _krx_trading_days_fetch() -> frozenset:
    """DB 캐시 우선, 없으면 소스에서 새로 만든다.

    **오늘도 들어 있다.** 야후는 장중에도 당일 봉의 Close 를 실시간 값으로
    채워 주므로 첫 체결이 찍힌 뒤로는 오늘이 개장일로 잡힌다. 예전 주석들은
    "오늘은 항상 빠져 있다"고 적혀 있었는데, 그때는 야후가 미확정 종가를 NaN
    으로 내려 줬기 때문이다. 외부 계약이 바뀌었고 그 전제는 더 이상 참이 아니다.
    종가 확정 여부는 이 집합이 아니라 last_completed_kr_session 이 판단한다
    (15:30 KST 를 지났는지 직접 본다).

    TTL 이 24시간이 아니라 2시간인 것은 이 집합이 관측 기반이기 때문이다.
    09:00 이전에 갱신되면 오늘이 아직 없고, 그 스냅샷이 오래 남을수록 그
    상태가 길어진다. 2시간이면 늦어도 오전 중에 스스로 메워진다.
    (사고 기록: 09-07 마감 직후 캐시된 값이 09-08 오전까지 남아 포트폴리오
    화면에 09-04 종가가 최신으로 표시됐다.)
    """
    from backend.db.market_cache import get_common, save_common

    # 캐시 키에 소스 구성을 넣는다. 넣지 않으면 소스를 고쳐도 옛 결과가 최대
    # 2시간 동안 계속 나온다 — 실제로 소스를 하나에서 셋으로 늘린 직후 옛
    # 484일 목록(09-10 이 빠진 것)이 그대로 반환됐다. 키가 구성을 담으면
    # 코드 변경이 곧 캐시 무효화가 된다.
    # v2: 개장일 판정에 Open·Volume 도 쓴다 (Close 가 비는 마감 직후 창). 규칙이 바뀌면
    # 옛 판정으로 만든 목록이 2시간 남지 않게 키를 바꾼다.
    key = "krx_trading_days:v2:" + ",".join(_KRX_CALENDAR_SOURCES)

    cached = get_common(key)
    if cached:
        return frozenset(date.fromisoformat(d) for d in cached)

    try:
        import yfinance as yf
    except Exception as e:
        logger.warning("KRX 개장일 수집 실패 — yfinance 를 불러올 수 없습니다: %s", e)
        return frozenset()

    per_source: dict[str, set] = {}
    for tkr in _KRX_CALENDAR_SOURCES:
        try:
            hist = yf.Ticker(tkr).history(period="2y")
            # 체결 흔적이 있는 날을 센다 — Close·Open 중 하나라도 있거나 거래량이 있으면.
            # 값이 전부 없는 행(거래정지·데이터 공백)은 개장일의 증거가 되지 못한다.
            #
            # Close 만 보면 안 된다: 야후는 한국 장 마감 뒤 몇 시간 동안 당일 봉을
            # Open·High·Low·Volume 은 채우고 **Close 만 NaN** 으로 둔다 (2026-11-25
            # 02:17 KST 실측, 세 소스 모두 11-24). 그 사이 캐시가 다시 만들어지면 그날이
            # 휴장일로 빠져 last_completed_kr_session 이 하루 뒤로 물러나고, 그날 종가가
            # save_prices_to_db 에서 '비거래일' 로 거부된다 (2026-09-10 사고와 같은 꼴).
            evidence = hist["Close"].notna()
            if "Open" in hist.columns:
                evidence |= hist["Open"].notna()
            if "Volume" in hist.columns:
                evidence |= hist["Volume"].fillna(0) > 0
            got = {d.date() for d in hist.index[evidence]}
            if got:
                per_source[tkr] = got
            else:
                logger.warning("KRX 캘린더 소스 %s 가 빈 시계열을 돌려줬습니다", tkr)
        except Exception as e:
            logger.warning("KRX 캘린더 소스 %s 조회 실패: %s", tkr, e)

    if not per_source:
        # 여기서 빈 집합을 돌려주면 is_kr_trading_day 가 '평일이면 개장'으로
        # 내려간다. 그 폴백은 의도된 것이지만, 조용히 일어나면 안 된다.
        logger.warning("KRX 개장일을 한 소스도 받지 못했습니다 — 평일 폴백으로 내려갑니다")
        return frozenset()

    days = set().union(*per_source.values())

    # 방금 끝난 세션이 일봉에 아직 없을 수 있다. 야후는 마감 뒤 몇 시간 동안 그날
    # 행을 Close 만 비우거나(→ 위 판정이 Open·Volume 으로 잡는다) **행 자체를 빼고**
    # 준다 (2026-11-25 02:28 KST 실측: history·download 모두 11-24 행 없음). 그동안
    # 캘린더가 그날을 휴장으로 보면 last_completed_kr_session 이 하루 물러나고 그날
    # 종가가 DB 쓰기 가드에서 거부된다. 지수의 차트 메타(`regularMarketTime`)가 가리키는
    # 세션 날짜를 개장일 증거로 더한다 — 그 날 체결이 있었다는 직접 증거다.
    meta_added = None
    try:
        from backend.services.live_quotes import fetch_session_close
        rec = fetch_session_close(_KRX_CALENDAR_SOURCES[0])
        meta_day = rec.get("day") if rec else None
        if (meta_day is not None and meta_day.weekday() < 5
                and meta_day <= now_kst().date() and meta_day not in days
                and (not days or meta_day > max(days))):
            days.add(meta_day)
            meta_added = meta_day
            logger.info("KRX 캘린더: 일봉에 아직 없는 세션 %s 를 차트 메타로 더했다", meta_day)
    except Exception as e:
        logger.warning("KRX 캘린더: 차트 메타로 최근 세션 확인 실패 (일봉만 쓴다): %s", e)

    # 합집합이 메워 준 구멍을 남긴다. 최근 30일만 본다 — 2년 전 거래정지까지
    # 전부 찍으면 신호가 아니라 소음이 된다.
    recent = now_kst().date() - timedelta(days=30)
    for tkr, got in per_source.items():
        # 메타로 더한 날은 '다른 소스가 메운 구멍' 이 아니다 — 세 소스 모두 아직 그 행이 없다.
        gaps = sorted(d for d in days - got if d >= recent and d != meta_added)
        if gaps:
            logger.warning(
                "KRX 캘린더: %s 에 최근 개장일 %d일이 없습니다 (%s%s) — 다른 소스로 메웠습니다",
                tkr, len(gaps), ", ".join(d.isoformat() for d in gaps[:5]),
                " 외" if len(gaps) > 5 else "",
            )

    if len(per_source) < len(_KRX_CALENDAR_SOURCES):
        logger.warning(
            "KRX 캘린더를 소스 %d/%d 개로만 만들었습니다 (%s) — 구멍 방어력이 낮습니다",
            len(per_source), len(_KRX_CALENDAR_SOURCES), ", ".join(per_source),
        )

    save_common(key, [d.isoformat() for d in sorted(days)], ttl_seconds=7200)
    return frozenset(days)


def is_kr_trading_day(d: date) -> bool:
    """KRX 개장일인지.

    캘린더를 못 받았을 때는 '평일이면 개장'으로 본다. 데이터를 못 읽었다는
    이유로 멀쩡한 거래일을 휴장으로 처리하면 그날 시세가 통째로 버려진다.

    반대로 캘린더 **범위 안**의 빠진 날은 휴장으로 본다. 범위 안에서는 구멍과
    공휴일을 구별할 수 없고, 둘 중 하나를 골라야 한다면 휴장이 맞다: 평일로
    돌리면 설·추석마다 last_completed_kr_session 이 존재하지 않는 종가를
    가리켜 수집기가 같은 종목을 무한히 다시 받는다(연 십수 일). 구멍 쪽은
    _KRX_CALENDAR_SOURCES 합집합으로 막고 어긋나면 경고를 남긴다.
    """
    if hasattr(d, "date") and not isinstance(d, date):
        d = d.date()  # type: ignore[assignment]
    days = _krx_trading_days()
    if not days:
        return d.weekday() < 5
    if d < min(days):
        return d.weekday() < 5     # 캐시 범위 밖의 과거
    return d in days


def kr_market_status(now: Optional[datetime] = None) -> Literal["pre", "open", "post", "closed"]:
    """현재 한국 증시 상태 (정규장 09:00~15:30 KST).

    거래일 판정에 _krx_trading_days() 를 쓰지 않는다. 그 캘린더는 **관측 기반**
    이라 첫 체결이 찍히기 전에는 오늘을 알 수 없다 — 08:50 에 물어보면 '개장일
    아님'이 나오고, 그걸로 판단하면 09:00 직후 화면의 LIVE 배지가 꺼진 채로
    시작한다. 캐시가 어제 갱신됐다면 더 오래 간다.

    평일 여부만 본다. 한국 공휴일에는 'open' 으로 오판하지만(연 십수 일),
    장중에 '마감'이라고 하는 것보다 낫다. is_kr_extended_hours 와 같은 규칙이다.
    과거 날짜의 개장 여부가 필요한 곳(시세 저장 가드·stale 판정)은 그대로
    is_kr_trading_day / last_completed_kr_session 을 쓴다.
    """
    n = now or now_kst()
    if n.weekday() >= 5:
        return "closed"
    t = n.time()
    if t < _KRX_OPEN:
        return "pre"
    if t < _KRX_CLOSE:
        return "open"
    return "post"


def is_kr_market_open(now: Optional[datetime] = None) -> bool:
    return kr_market_status(now) == "open"


_KRX_EXT_OPEN  = _dtime(8, 30)    # 장전 시간외
_KRX_EXT_CLOSE = _dtime(18, 0)    # 장후 시간외 종료


def is_kr_extended_hours(now: Optional[datetime] = None) -> bool:
    """한국 주식 가격이 **변할 수 있는** 시간대인지 (시간외 포함 08:30~18:00 KST).

    거래일 판정에 _krx_trading_days() 를 쓰지 않는다. 그 캘린더는 관측 기반이라
    첫 체결 전에는 오늘을 알 수 없다 — 08:30 시간외 시작 시점에 물어보면 '거래일
    아님'이 나온다. 그걸로 실시간 수집을 막으면 정작 장중에 시세가 멈춘다.

    그래서 평일 여부만 본다. 공휴일에 불필요한 조회가 조금 생기지만(연 십수 일),
    장중에 시세가 멈추는 것보다 훨씬 낫다. is_kr_trading_day 도 캘린더가 없을 때
    같은 판단(평일=개장)으로 내려간다.
    """
    n = now or now_kst()
    if n.weekday() >= 5:
        return False
    return _KRX_EXT_OPEN <= n.time() < _KRX_EXT_CLOSE


def kr_price_cutoff(now: Optional[datetime] = None) -> date:
    """한국 주식 가격 시계열에서 **허용되는 가장 늦은 날짜**.

    09:00 KST 이후(장중·장후)에는 오늘 봉이 유효하므로 오늘. 그 이전이나
    주말이면 직전 평일까지만.

    last_completed_kr_session 을 쓰지 않는다. 그 함수는 15:30 KST 를 지나야
    오늘을 돌려주므로, 장중에 자산곡선을 그걸로 자르면 한국 포트폴리오의
    오늘자 평가액이 사라진다. 여기서 필요한 것은 '종가가 확정된 날'이 아니라
    '값이 존재할 수 있는 가장 늦은 날'이다.
    """
    n = now or now_kst()
    d = n.date()
    if n.weekday() < 5 and n.time() >= _KRX_OPEN:
        return d
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def last_completed_kr_session(now: Optional[datetime] = None) -> date:
    """마지막으로 **종가가 확정된** KRX 거래일.

    오늘이 개장일이고 15:30 KST 를 지났으면 오늘, 아니면 직전 개장일.
    미국의 last_completed_session 과 같은 역할이다.
    """
    n = now or now_kst()
    d = n.date()
    if is_kr_trading_day(d) and n.time() >= _KRX_CLOSE:
        return d
    d -= timedelta(days=1)
    for _ in range(15):   # 설·추석 연휴도 15일을 넘지 않는다
        if is_kr_trading_day(d):
            return d
        d -= timedelta(days=1)
    return d


def is_kr_day_settled(day: date, now: Optional[datetime] = None) -> bool:
    """그 날의 한국 일봉 종가를 공식 종가로 믿어도 되는가 — 지난날이거나, 오늘 16:00 KST 뒤.

    시각만 본다 (거래일 여부는 묻지 않는다 — 그건 캘린더의 몫이다).
    """
    n = now or now_kst()
    if n.tzinfo is not None:
        n = n.astimezone(KST)
    if isinstance(day, datetime):
        day = day.date()
    return day < n.date() or (day == n.date() and n.time() >= KR_SETTLE_AT)


def kr_settle_datetime(day: date) -> datetime:
    """그 날의 한국 확정 시각 (16:00 KST, 시간대가 붙은 datetime)."""
    if isinstance(day, datetime):
        day = day.date()
    return datetime.combine(day, KR_SETTLE_AT, tzinfo=KST)


def last_settled_kr_session(now: Optional[datetime] = None) -> date:
    """한국의 마지막 **확정** 세션 — 오늘은 16:00 KST(`KR_SETTLE_AT`)를 지나야 든다.

    `last_completed_kr_session` 은 15:30(정규장 마감)에 오늘로 넘어간다. 그 사이의 같은 날
    일봉은 동시호가 전 값이라, 저장 가드·신선도·기준일 판정은 이 함수를 쓴다
    (`market_cache.save_prices_to_db` · `get_stale_tickers` · `market_data.last_session_for` ·
    `price_series._is_behind_own_market` · `routers/signals` 의 신호 점수 기준일).
    """
    n = now or now_kst()
    if n.tzinfo is not None:
        n = n.astimezone(KST)
    d = last_completed_kr_session(n)
    if d == n.date() and not is_kr_day_settled(d, n):
        # 그날 09:00 에 물으면 '직전에 끝난 세션' 이다
        d = last_completed_kr_session(datetime.combine(d, _KRX_OPEN, tzinfo=n.tzinfo))
    return d


def seconds_until_settle(ticker: str, now: Optional[datetime] = None) -> Optional[float]:
    """이 티커의 **오늘 세션이 확정되기까지** 남은 초. 이미 확정됐거나 오늘 세션이 없거나
    캘린더가 없는 티커(24시간 자산·해외)면 None.

    확정 시각: 한국 16:00 KST(`KR_SETTLE_AT`), 미국 그날 마감(`us_close_datetime`, 조기 폐장 13:00 ET).
    확정 전에 받은 일봉·거래량을 담는 캐시가 그 시각을 넘어 살지 않게 수명을 자르는 데 쓴다 —
    5분·15분짜리 사본이 16:00 직후 '확정 값' 으로 읽혔다 (2026-11-30 검토).
    """
    if uses_kr_session_calendar(ticker):
        n = now or now_kst()
        n = n.astimezone(KST) if n.tzinfo is not None else n.replace(tzinfo=KST)
        settle = kr_settle_datetime(n.date())
    elif uses_us_session_calendar(ticker):
        n = _as_et(now) if now is not None else now_et()
        if n.tzinfo is None:
            n = n.replace(tzinfo=ET)
        if not is_us_trading_day(n.date()):
            return None
        settle = us_close_datetime(n.date())
    else:
        return None
    left = (settle - n).total_seconds()
    return left if left > 0 else None


# 도쿄증권거래소. 2024-11 에 종가가 15:00 → 15:30 으로 연장됐다.
# 11:30~12:30 점심 휴장이 있지만 세션 안으로 둔다 — 그 한 시간을 'closed' 로
# 부르면 장중인데 마감으로 표시된다.
_TSE_OPEN      = _dtime(9, 0)
_TSE_CLOSE     = _dtime(15, 30)
_TSE_EXT_OPEN  = _dtime(8, 30)
_TSE_EXT_CLOSE = _dtime(16, 0)


def uses_jp_session_calendar(ticker: str) -> bool:
    """도쿄증권거래소 세션을 따르는 티커인지 (닛케이·토픽스와 .T)."""
    t = str(ticker).upper().strip()
    return t.endswith(".T") or t in {"^N225", "^TOPX"}


def jp_market_status(now: Optional[datetime] = None) -> Literal["pre", "open", "post", "closed"]:
    """현재 일본 증시 상태 (정규장 09:00~15:30 JST).

    한국과 같은 이유로 **평일 여부만 본다.** 일본 공휴일 캘린더가 이 리포에
    없어서 연 십수 일은 'open' 으로 오판한다. 그래도 '항상 open' 보다는
    낫다 — 그게 지금까지의 동작이었고, 도쿄가 닫힌 18시간 동안 매분
    yfinance 를 부르게 했다.

    **확정 종가 판정(uses_session_calendar)에는 쓰지 않는다.** 그쪽은 틀리면
    휴장일 종가를 지어내므로 진짜 캘린더가 필요하다. 여기는 틀려도 조회가
    조금 늘 뿐이라 감당할 수 있는 오차다 — 같은 구분을 한국에서도 한다
    (kr_market_status 는 평일만 보고, is_kr_trading_day 는 관측 캘린더를 본다).
    """
    n = now or now_jst()
    if n.weekday() >= 5:
        return "closed"
    t = n.time()
    if t < _TSE_OPEN:
        return "pre"
    if t < _TSE_CLOSE:
        return "open"
    return "post"


def is_jp_extended_hours(now: Optional[datetime] = None) -> bool:
    """일본 지수 값이 **변할 수 있는** 시간대인지 (08:30~16:00 JST 평일)."""
    n = now or now_jst()
    if n.weekday() >= 5:
        return False
    return _TSE_EXT_OPEN <= n.time() < _TSE_EXT_CLOSE


def next_close_reset(market: str, now: Optional[datetime] = None,
                     delay_minutes: int = 30) -> datetime:
    """다음 **'장 마감 + delay_minutes'** 시각 (시간대가 붙은 datetime).

    하루 단위로 갱신하는 공용 캐시의 만료 시각으로 쓴다 — 그 시장의 장이
    끝나고 종가가 들어올 여유를 둔 뒤에 다음 날 분을 새로 만든다. 첫 사용처는
    포트폴리오 최적화의 종목별 AI 뷰 재사용이다.

      미국  거래일 16:00 ET(조기 폐장일 13:00 ET) + delay. NYSE 캘린더는 규칙이라 미래 날짜도 맞다.
      한국  평일 15:30 KST + delay. 관측 캘린더(_krx_trading_days)는 **미래를
            모르므로** 평일만 본다. 공휴일에는 거래가 없는 날 한 번 더
            초기화될 뿐이라 해가 없다 — 반대로 관측 캘린더를 쓰면 오늘이
            휴장인지 첫 체결 전에는 알 수 없어 오늘 초기화를 건너뛸 수 있다.

    `now` 가 시간대를 가지면 그 시장 시간대로 옮기고, 없으면 그 시장의 현지
    시각으로 읽는다 (price_series._market_now 와 같은 규칙).
    반환값은 항상 `now` 보다 **엄격히 뒤**다 — 정확히 초기화 시각에 부르면
    다음 날 것을 준다.
    """
    m = str(market).upper()
    if m == "KR":
        tz, close_of = KST, (lambda d: _KRX_CLOSE)       # noqa: E731
        is_session_day = lambda d: d.weekday() < 5          # noqa: E731
        default_now = now_kst
    elif m == "US":
        tz, close_of = ET, us_close_time
        is_session_day = is_us_trading_day
        default_now = now_et
    else:
        raise ValueError(f"알 수 없는 시장: {market!r}")

    n = now if now is not None else default_now()
    n = n.astimezone(tz) if n.tzinfo is not None else n.replace(tzinfo=tz)

    d = n.date()
    for _ in range(20):          # 연휴가 아무리 길어도 20일 안에 거래일이 있다
        if is_session_day(d):
            candidate = datetime.combine(d, close_of(d), tzinfo=tz) + timedelta(minutes=delay_minutes)
            if candidate > n:
                return candidate
        d += timedelta(days=1)
    raise RuntimeError(f"{m}: 20일 안에 다음 초기화 시각을 찾지 못했다 (now={n})")


def price_can_move(ticker: str) -> bool:
    """이 티커의 가격이 **지금 변할 수 있는가.**

    실시간 시세를 받아올지 결정하는 유일한 판단 지점이다. 가격이 고정인
    시간대에 조회하면 요청만 늘고 yfinance 차단 위험이 커진다.

      · 미국 주식  → 프리·정규·애프터마켓 (04:00~20:00 ET, 거래일만)
      · 한국 주식  → 시간외 포함 08:30~18:00 KST, 평일만
      · 일본 지수  → 08:30~16:00 JST, 평일만 (^N225 는 마퀴에 실린다)
      · 환율       → 주말 휴장(금 17:00 → 일 17:00 ET) 밖에서만
      · 그 외      → 항상 True (암호화폐·선물)

    **시장 하나로 뭉뚱그리면 안 된다.** live_prices 는
    `is_us_market_open()` 하나로 전 종목을 게이트하고 있었다. KRX 정규장
    (09:00~15:30 KST)은 ET 로 20:00~02:30 이라 미국장이 닫혀 있는 시간이다.
    그래서 한국 종목은 **한국장이 열려 있는 내내 실시간이 붙지 않았고**,
    반대로 미국장 시간(22:30~05:00 KST)에는 KRX 가 닫혀 있는데도 한국 종목을
    계속 조회했다. 같은 응답 안에서 metrics 는 `market_open: true` 를 주고
    보유 목록은 전부 `is_live: false` 였다.
    """
    # 구체적으로 알아보는 것부터 묻는다. uses_us_session_calendar 는 "모르면
    # 미국" 인 폴백이라 먼저 물으면 새 거래소를 미국으로 삼킨다 — 실제로
    # ^N225 는 _NON_US_EXACT 에 등록돼 있어 동작하고 ^TOPX 는 아니어서
    # 같은 시각에 한쪽은 post, 한쪽은 pre 였다. 두 곳에 등록해야 동작하는
    # 결합을 순서로 없앤다.
    if uses_kr_session_calendar(ticker):
        return is_kr_extended_hours()
    if uses_jp_session_calendar(ticker):
        return is_jp_extended_hours()
    if is_fx_ticker(ticker):
        return fx_weekend_closed_since() is None
    if uses_us_session_calendar(ticker):
        return is_us_extended_hours()
    return True


def is_fx_ticker(ticker: str) -> bool:
    """야후 환율 티커 (`USDKRW=X`, `JPYKRW=X`)."""
    return str(ticker).upper().strip().endswith("=X")


def fx_weekend_closed_since(now=None):
    """외환시장 주말 휴장(금 17:00 ET → 일 17:00 ET) 중이면 그 시작 시각, 아니면 None.

    휴장 중에는 가격이 변하지 않으므로 다시 조회하지 않고(`price_can_move`), 휴장
    시작 전에 기록된 캐시는 한 번 다시 받는다(`live_quotes._predates_last_close`).
    """
    if ET is None:
        return None
    n = (now or now_et()).astimezone(ET)
    wd = n.weekday()                     # 월 0 … 금 4, 토 5, 일 6
    fri = (n - timedelta(days=(wd - 4) % 7)).replace(hour=17, minute=0, second=0, microsecond=0)
    if (wd == 4 and n >= fri) or wd == 5 or (wd == 6 and n.hour < 17):
        return fri
    return None


def uses_session_calendar(ticker: str) -> bool:
    """이 티커에 **확정 종가라는 개념이 있는가.**

    "미국이 아니다" 와 "24시간 자산이다" 는 다른 말인데 한동안 같이 쓰였다.
    `uses_us_session_calendar()` 는 `.KS`/`.KQ` 에 False 를 주는데, 한국
    주식은 24시간 자산이 아니라 **자기 캘린더와 확정 종가를 가진 종목**이다.
    그 둘을 섞은 탓에 `seed_closing_prices` 가 한국 종목을 통째로 건너뛰어,
    확정 종가가 스냅샷에 영원히 반영되지 않았다.

    남는 한계: 일본·홍콩·유럽 주식은 종가가 있지만 이 리포에 그 캘린더가
    없어 여전히 False 다. 넓히려면 먼저 캘린더를 들여와야 한다 — 캘린더
    없이 True 로 만들면 휴장일 종가를 지어내게 된다.
    """
    return uses_us_session_calendar(ticker) or uses_kr_session_calendar(ticker)


def market_session(ticker: str) -> str:
    """이 티커가 속한 거래소의 **현재** 세션 (pre/open/post/closed).

    시장 하나로 뭉뚱그린 라벨을 티커에 붙이면 안 된다. 두 장은 겹치지
    않으므로(KRX 09:00 KST = 20:00 ET) 하나가 open 일 때 다른 하나는 반드시
    닫혀 있고, 전역 라벨은 둘 중 하나에 대해 항상 틀린다.

    실측 (11:20 KST · KRX 개장 · NYSE 마감):
        ^KS11   session=post    ← 개장 중인데 마감으로 기록
        ^GSPC   session=open    ← 7.3시간 전 값이라 그때는 맞았다

    24시간 자산(암호화폐·환율·선물)은 세션 개념이 없어 'open' 을 준다.
    """
    # price_can_move 와 같은 순서를 쓴다 (폴백을 마지막에).
    if uses_kr_session_calendar(ticker):
        return kr_market_status()
    if uses_jp_session_calendar(ticker):
        return jp_market_status()
    if is_fx_ticker(ticker):
        return "closed" if fx_weekend_closed_since() is not None else "open"
    if uses_us_session_calendar(ticker):
        return us_market_status()
    return "open"


def uses_kr_session_calendar(ticker: str) -> bool:
    """KRX 거래일 캘린더를 따르는 티커인지 (.KS / .KQ 와 코스피·코스닥 지수)."""
    t = str(ticker).upper().strip()
    return t.endswith((".KS", ".KQ")) or t in {"^KS11", "^KQ11", "^KS200"}
