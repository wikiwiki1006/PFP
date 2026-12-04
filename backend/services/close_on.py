"""
services/close_on.py
────────────────────
**그 날의 종가** 하나 — 거래 입력(등록 마법사·추가 매수/매도)의 단가 자동 채움용.

예전 입력 폼은 종목을 고르면 '오늘 현재가' 를 참고로만 보였다. 사용자가 넣는 것은 대개
지난 거래라 단가는 그날 종가가 더 가깝다 — 운영자 결정(2026-12-02): 거래일을 알면 그날
종가로 채우고, 사용자가 고치거나 덮어쓰게 한다.

규칙
  · 오늘이고 아직 확정 전 (미국 16:00 ET · 조기 폐장 13:00 ET / 한국 16:00 KST,
    `market_calendar`) → 실시간가 (`live_quotes`), settled=False. 화면은 '현재가 (장중)'.
  · 휴장일 → 그 날 이전 마지막 종가. date_used 가 요청일과 다르다 — 화면이 '11/28 종가' 로 말한다.
  · 확정된 날인데 출처에 그날 봉이 아직 없다(마감 직후 출처 지연 · 야후의 NaN 종가) — 그날이
    **마지막 확정 세션**이면 market_prices 의 확정 종가로 답한다(그 세션은 수정 종가 = 체결가, 캐시는
    30분). 그 밖에는 오늘이면 실시간가로, 지난날이면 그 앞 종가를 date_used 와 함께 그대로 말한다
    (위조하지 않는다). 앞 종가로 답하면 `gap` 이 이유를 말한다 ('holiday' · 'source_missing').
  · 못 받음 → 예외. 0 이나 지어낸 값을 돌려주지 않는다 (§2.3).

값은 **수정주가가 아니다.** market_prices·화면 차트는 배당 반영 수정주가라 지난 종가가 실제
체결가보다 낮게 나온다. 여기는 그날 실제로 찍힌 종가가 필요해 미조정 일봉을 따로 받는다
(FMP `historical-price-eod/full` · yfinance `auto_adjust=False`).

**분할 전 날짜는 그날의 실제 가격으로 되돌린다** (운영자 결정 2026-12-04 — 분할 전 거래는 자동 환산).
두 출처 모두 분할을 반영한 지금 단위라 NVDA 2024-05-01 이 $83.04 로 나온다. 그날 증권사 원장의
체결가는 $830.41 이다 — 장부는 거래를 그날 단위로 받아 `services/splits` 가 지금 단위로 환산하므로,
자동 입력도 그날 단위여야 증권사 원장 그대로 넣었을 때 10% 확인창이 뜨지 않는다.
    close = 출처 종가(지금 단위) × R(요청일)    R = 요청일 **뒤**에 분할일이 온 분할의 누적 비율
R 은 date_used(앞 종가로 답한 날)가 아니라 **요청일**의 것이다 — 그 날 적는 거래의 단위로 말한다
(분할일이 월요일이고 출처에 그날 봉이 없으면 금요일 종가를 새 단위로 답한다). 응답 `split_ratio` 가 R,
`close_split_adjusted` 가 출처 값(지금 단위)이다. 분할 이력을 모르면(`splits` 가 unavailable) 지난날은
503 — 지금 단위 값을 그날 가격인 양 줄 수 없다 (§2.3).

**스핀오프 전 날짜도 그날의 실제 가격으로** (2026-12-04, `services/splits` docstring '스핀오프'). 출처는
스핀오프일 전 가격을 남는 비율 f 로 조정해 둔다 (GE 2024-03-28 실제 $175.52 → 출처 $139.99, f = 5000/6269).
    R = 분할 비율 R ÷ Π f (요청일 **뒤**의 스핀오프)
`split_ratio` 는 이 합친 R 이다 (주식 수는 스핀오프로 안 바뀌지만, '출처 값 × R = 그날 가격' 이라는 뜻은 같다).

캐시: 확정된 날의 답은 공용 캐시(`close_on:{시장}:{티커}:{날짜}`)에 둔다 — 모두에게 같은
값이고(§3) 키에 시장이 들어 있다(§2.1). 값은 출처 값(지금 단위)이라 분할이 나면 단위가 바뀐다 —
분할·스핀오프 이력이 있는 종목은 키 끝에 마지막 분할·스핀오프일(`:s{날짜}`)을 붙여, 새 사건을 알면 새로 받는다.
확정 전 실시간가는 캐시하지 않는다(`live_quotes` 의 60초 캐시만).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

import pandas as pd

logger = logging.getLogger(__name__)

# 요청일 앞으로 이만큼(달력일) 받아 그 안의 마지막 종가를 쓴다. 설·추석 연휴(주말 포함 최대
# 9일 남짓)를 넘겨야 한다.
_WINDOW_DAYS = 14

# 공용 캐시 수명. 확정된 날의 종가는 바뀌지 않는다 (분할이 나면 값의 단위가 바뀌므로 무한은 아니다).
_TTL_SETTLED = 7 * 86400
# 요청일 봉이 없어 앞 종가를 쓴 답 — 휴장일이면 그대로 맞고, 출처 지연이면 곧 채워진다.
_TTL_GAP_RECENT = 30 * 60
_GAP_RECENT_DAYS = 7


class CloseOnError(Exception):
    """사용자에게 보일 문장을 가진 실패. status 는 HTTP 상태 (400·404·503)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _is_kr(sym: str) -> bool:
    from backend.services.market_calendar import uses_kr_session_calendar
    return uses_kr_session_calendar(sym)


def local_now(sym: str) -> datetime:
    """그 종목 거래소의 현지 시각 (한국 KST · 그 밖 ET)."""
    from backend.services import market_calendar as mc
    return mc.now_kst() if _is_kr(sym) else mc.now_et()


def round_price(px: float, sym: str) -> float:
    """화면 입력칸과 같은 단위로 — 원화는 1원(입력칸이 원 단위만 받는다), 달러는 센트
    ($1 미만은 소수 4자리). 반올림은 사사오입 (`toFixed` 와 같다, CLAUDE.md §2.4)."""
    q = Decimal("1") if _is_kr(sym) else (Decimal("0.01") if px >= 1 else Decimal("0.0001"))
    return float(Decimal(repr(float(px))).quantize(q, rounding=ROUND_HALF_UP))


def _session_day(sym: str, d: date) -> bool:
    """그 날이 그 종목 거래소의 개장일인가."""
    from backend.services import market_calendar as mc
    if _is_kr(sym):
        return mc.is_kr_trading_day(d)
    return mc.is_us_trading_day(d)


def _today_is_session(sym: str, now: datetime) -> bool:
    """오늘 세션이 열리는 날인가. 한국은 **평일 여부만** 본다 — 관측 기반 캘린더는 첫 체결 전에는
    오늘을 모른다 (`market_calendar.kr_market_status` 와 같은 판단)."""
    if _is_kr(sym):
        return now.weekday() < 5
    from backend.services.market_calendar import is_us_trading_day
    return is_us_trading_day(now.date())


def is_settled(sym: str, d: date, now: datetime) -> bool:
    """그 날의 종가가 확정됐는가 — 지난날이거나, 오늘 확정 시각 뒤."""
    from backend.services import market_calendar as mc
    if _is_kr(sym):
        return mc.is_kr_day_settled(d, now)
    if d < now.date():
        return True
    if not mc.is_us_trading_day(d):
        return True            # 오늘이 휴장일 — 받을 수 있는 종가는 전부 확정이다
    n = now if now.tzinfo is not None else now.replace(tzinfo=mc.ET)
    return n >= mc.us_close_datetime(d)


def _session(sym: str, now: datetime) -> str:
    """그 시각 그 거래소의 세션 — 'pre' | 'open' | 'post' | 'closed'. 실시간가 안내('장중'·'개장 전')에 쓴다."""
    from backend.services import market_calendar as mc
    if _is_kr(sym):
        return mc.kr_market_status(now)
    return mc.us_market_status(now)


def _raw_closes(sym: str, start: date, end: date) -> pd.Series:
    """미조정(배당 미반영·분할 반영) 일봉 종가. index=날짜(자정, tz 없음). 출처 실패는 예외."""
    from backend.services import price_source
    route = price_source.route(sym)
    if route[0] == "fmp":
        from backend.services import fmp
        df = fmp.eod(route[1], start, end, adjusted=False)
        s = df["close"] if "close" in df.columns else pd.Series(dtype=float)
    elif route[0] == "yf":
        import yfinance as yf
        from backend.db.market_cache import _yf_sem
        with _yf_sem:
            h = yf.Ticker(sym).history(start=start, end=end + timedelta(days=1), auto_adjust=False)
        if h is None or h.empty or "Close" not in h.columns:
            return pd.Series(dtype=float)
        s = h["Close"]
        if getattr(s.index, "tz", None) is not None:
            s.index = s.index.tz_localize(None)
        s.index = s.index.normalize()
    else:
        s = price_source.ohlcv(sym, start, end).get("Close", pd.Series(dtype=float))
    s = pd.to_numeric(s, errors="coerce")
    s = s[(s > 0) & s.notna()]
    return s[~s.index.duplicated(keep="last")].sort_index()


def _last_settled_session(sym: str, now: datetime) -> date:
    """그 종목 거래소의 마지막 확정 세션 (한국 16:00 KST · 미국 마감 뒤에 오늘이 든다)."""
    from backend.services import market_calendar as mc
    if _is_kr(sym):
        return mc.last_settled_kr_session(now)
    return mc.last_completed_session(now)


# 마지막 확정 세션 대신 답할 때, market_prices 의 직전 관측이 체결가와 이만큼 넘게 다르면 그 뒤에
# 배당 조정이 들어 있다는 뜻이다 — 그날 값도 수정 종가일 수 있어 쓰지 않는다.
_DB_MATCH_TOL = 0.002


def _db_close_on(sym: str, day: date, raw_before: pd.Series) -> Optional[float]:
    """market_prices 의 그날 확정 종가 — **그날이 마지막 확정 세션**일 때만 부른다. 그 뒤로 배당락이
    없으니 수정 종가 = 체결가다. 다만 오늘이 배당락일이고 DB 가 이미 다시 조정됐으면 그날 값도
    배당만큼 낮다 — 직전 관측(`raw_before` 의 마지막 날)을 체결가와 대조해 어긋나면 None.
    DB 를 못 쓰거나 그날 행이 없어도 None (호출자가 예전처럼 앞 종가로 답한다)."""
    from backend.db.market_cache import get_prices_from_db
    try:
        df = get_prices_from_db([sym], period="1mo", fill=False)
    except Exception:
        logger.warning("[close-on] %s market_prices 조회 실패 — 앞 종가로 답한다", sym, exc_info=True)
        return None
    if df is None or sym not in df.columns:
        return None
    col = pd.to_numeric(df[sym], errors="coerce").dropna()
    col.index = pd.DatetimeIndex(col.index).normalize()
    col = col[~col.index.duplicated(keep="last")]
    v = col.get(pd.Timestamp(day))
    if v is None or not (float(v) > 0):
        return None
    if raw_before is not None and not raw_before.empty:
        prev_day = pd.Timestamp(raw_before.index[-1]).normalize()
        db_prev = col.get(prev_day)
        if db_prev is None or abs(float(db_prev) / float(raw_before.iloc[-1]) - 1) > _DB_MATCH_TOL:
            logger.warning("[close-on] %s %s 출처에 그날 봉이 없고, market_prices 의 %s 값(%s)이 체결가(%s)와 "
                           "어긋나 그날 DB 값도 믿지 않는다 — 앞 종가로 답한다",
                           sym, day, prev_day.date(), db_prev, float(raw_before.iloc[-1]))
            return None
    return float(v)


def _last_close_on_or_before(sym: str, day: date, now: Optional[datetime] = None) -> Optional[dict]:
    """day 이전(포함) 마지막 종가 {'date_used', 'close'} — 창 안에 없으면 {'date_used': None}.
    출처 실패는 예외 (호출자가 실패로 기억한다).

    출처에 그날 봉이 없는데 그날이 **마지막 확정 세션**이면 market_prices 의 확정 종가로 답한다
    (`_db_close_on`, 'from': 'market_prices' — 캐시는 짧게). 야후 한국 일봉은 확정 뒤 몇 시간 동안
    그날 Close 가 NaN 인 때가 있다 (검증 2026-12-04 KR F3: 035420.KS 12-03 이 NaN 이라 12-02 종가
    166,200 을 줬고, 그날 매수가 2% 낮은 단가로 기록됐다 — DB 12-03 = 169,600)."""
    s = _raw_closes(sym, day - timedelta(days=_WINDOW_DAYS), day)
    if not s.empty:
        # 빈 계열은 RangeIndex 라 날짜와 비교할 수 없다 (상장 전 날짜 — yfinance 가 빈 표를 준다)
        s = s[pd.DatetimeIndex(s.index) <= pd.Timestamp(day)]
    has_day = (not s.empty) and s.index[-1].date() == day
    if (not has_day and now is not None and _session_day(sym, day)
            and day == _last_settled_session(sym, now)):
        v = _db_close_on(sym, day, s)
        if v is not None:
            logger.warning("[close-on] %s %s 출처에 그날 봉이 없어 market_prices 의 확정 종가로 답한다 "
                           "(마지막 확정 세션 — 수정 종가 = 체결가)", sym, day)
            return {"date_used": day.isoformat(), "close": v, "from": "market_prices"}
    if s.empty:
        return {"date_used": None, "close": None}
    return {"date_used": s.index[-1].date().isoformat(), "close": float(s.iloc[-1])}


def _cached_close(sym: str, day: date, today: date, now: Optional[datetime] = None,
                  split_epoch: str = "") -> Optional[dict]:
    """공용 캐시를 거친 `_last_close_on_or_before`. 받지 못하면 None. `split_epoch` 는 그 종목의
    마지막 분할일 — 값(지금 단위)의 단위를 키에 넣는다 (모듈 docstring '캐시')."""
    from backend.services import shared_cache as sc
    key = f"close_on:{sc.ticker_market(sym)}:{sym}:{day.isoformat()}"
    if split_epoch:
        key += f":s{split_epoch}"

    def ttl_of(v: dict) -> float:
        if v.get("from") == "market_prices":
            # 출처 구멍을 DB 로 메웠다 — 출처가 채우면 그 값으로 바뀌게 짧게.
            return _TTL_GAP_RECENT
        if v.get("date_used") == day.isoformat():
            return _TTL_SETTLED
        # 앞 종가로 답했다 — 휴장일이면 그대로 맞다. 최근이면 출처 지연일 수 있어 짧게.
        return _TTL_GAP_RECENT if (today - day).days <= _GAP_RECENT_DAYS else _TTL_SETTLED

    return sc.get_or_fetch(key, lambda: _last_close_on_or_before(sym, day, now),
                           ttl=_TTL_SETTLED, ttl_of=ttl_of, neg_ttl=60, label=f"그날 종가 {sym} {day}")


def _live_price(sym: str) -> Optional[float]:
    from backend.services.live_quotes import get_quote, DEFAULT_MAX_AGE
    try:
        q = get_quote(sym, max_age=DEFAULT_MAX_AGE, backfill=False, interval="5m")
    except Exception as e:
        logger.warning("[close-on] %s 실시간가 조회 실패: %s", sym, e)
        return None
    try:
        px = float((q or {}).get("price"))
    except (TypeError, ValueError):
        return None
    return px if px > 0 else None


def _md(d: date, today: date) -> str:
    """'11/28' — 올해가 아니면 '2019/1/2' (화면 lib/tradeEntry.shortDate 와 같은 표기)."""
    return f"{d.month}/{d.day}" if d.year == today.year else f"{d.year}/{d.month}/{d.day}"


def _split_ratio(sym: str, day: date, today: date, who: str) -> tuple[float, str]:
    """(요청일의 환산 비율 R, 마지막 분할·스핀오프일 또는 ''). 오늘은 언제나 1 (뒤의 사건이 없다).
    R = 분할 누적 비율 ÷ 그 뒤 스핀오프의 남는 비율 곱 (모듈 docstring '스핀오프').
    분할 이력을 모르면 지난날은 CloseOnError 503 (모듈 docstring)."""
    from backend.services import splits
    if day >= today or not splits.eligible(sym):
        return 1.0, ""
    info = splits.split_info([sym])
    if not info.checked(sym):
        raise CloseOnError(503, f"{who} 분할 이력을 지금 확인하지 못해 {_md(day, today)} 종가를 "
                                f"그날 가격으로 바꾸지 못했습니다 — 단가를 직접 입력해 주세요")
    d = day.isoformat()
    return info.ratio_after(sym, d) / info.spin_factor_after(sym, d), info.last_event_date(sym)


def close_on(sym: str, day: date, *, label: str = "", now: Optional[datetime] = None) -> dict:
    """{ticker, date_requested, date_used, close, currency, settled, source, split_ratio,
    close_split_adjusted}.

    source: 'close' (그 날 또는 앞 거래일의 확정 종가) | 'live' (실시간가 — 확정 전 오늘).
    source='live' 에만 session('pre'|'open'|'post'|'closed') — 화면이 '장중'·'개장 전' 을 가른다.
    close 는 **요청일 단위의 실제 가격**(분할 전 날짜면 분할 전 가격), split_ratio 는 그 환산 비율 R
    (분할 없음 1.0), close_split_adjusted 는 지금 단위 값 (모듈 docstring '분할').
    실패는 CloseOnError (문장은 사용자용, 원인은 로그).
    """
    from backend.services.markets import get_market, market_of_ticker
    sym = str(sym).upper().strip()
    who = label or sym
    n = now or local_now(sym)
    today = n.date()
    if day > today:
        raise CloseOnError(400, "미래 날짜의 종가는 없습니다 — 오늘이나 지난 날짜를 골라 주세요")
    # 통화는 화면 시장이 아니라 티커로 (§2.4)
    currency = get_market(market_of_ticker(sym)).currency
    settled = is_settled(sym, day, n)
    base = {"ticker": sym, "date_requested": day.isoformat(), "currency": currency, "settled": settled}

    def live(reason: str) -> dict:
        px = _live_price(sym)
        if px is None:
            logger.warning("[close-on] %s %s %s — 실시간가도 못 받았다", sym, day, reason)
            raise CloseOnError(503, f"{who} 현재가를 지금 받아오지 못했습니다 — 단가를 직접 입력해 주세요")
        close = round_price(px, sym)
        return {**base, "date_used": today.isoformat(), "close": close, "source": "live",
                "session": _session(sym, n), "split_ratio": 1.0, "close_split_adjusted": close}

    if day == today and _today_is_session(sym, n) and not settled:
        return live("확정 전")

    ratio, epoch = _split_ratio(sym, day, today, who)
    got = _cached_close(sym, day, today, now=n, split_epoch=epoch)
    if got is None:
        raise CloseOnError(503, f"{who} {_md(day, today)} 종가를 지금 받아오지 못했습니다 — 단가를 직접 입력해 주세요")
    used = got.get("date_used")
    if used != day.isoformat() and day == today and _today_is_session(sym, n):
        # 마감은 지났는데 출처에 오늘 봉이 아직 없다 — 어제 종가를 오늘 값으로 내지 않는다.
        return live("확정 뒤인데 오늘 봉이 아직 없다")
    if used is None or got.get("close") is None:
        raise CloseOnError(404, f"{_md(day, today)} 이전 2주 안에 {who} 종가가 없습니다 — 단가를 직접 입력해 주세요")
    raw = float(got["close"])
    out = {**base, "date_used": used, "close": round_price(raw * ratio, sym), "source": "close",
           "split_ratio": ratio, "close_split_adjusted": round_price(raw, sym)}
    if used != day.isoformat():
        # 앞 종가로 답한 이유 — 'holiday' 휴장일 · 'source_missing' 개장일인데 출처에 그날 봉이 없다.
        # 화면이 '(직전 거래일)' 이라고 말해도 되는지 가른다 (출처 구멍을 휴장일로 부르지 않게).
        if _session_day(sym, day):
            logger.warning("[close-on] %s %s 개장일인데 그날 봉이 없어 %s 종가로 답한다", sym, day, used)
            out["gap"] = "source_missing"
        else:
            out["gap"] = "holiday"
    return out
