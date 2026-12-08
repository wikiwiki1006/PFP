"""
backend/services/intraday_report.py
────────────────────────────────────
장중 브리핑 — 정규장이 열려 있는 동안 **지금** 보유 종목의 등락·손익 지표와 공용 뉴스 정리 (운영자 요청
2026-12-07 · 객관화 2026-12-08: 섹션 1 은 코드가 지표로, 섹션 2·3 은 모든 이용자에게 같은 공용 콘텐츠).

전날 브리핑(`daily_report`)과 같은 틀이다. 다른 것만 여기 있다:
  · 기준 시각   마지막 확정 세션이 아니라 **지금**(분 단위). 값은 장중 값이라 마감까지 바뀐다.
  · 시세        실시간가(`live_prices._get_live_prices` — 60초 캐시, market_snapshot 에만 기록) vs
                그 종목의 전일 확정 종가. `market_prices` 에는 쓰지 않는다 (§2.6).
  · 손익        화면 1DAY 카드와 **같은 함수·같은 입력** (`price_series.portfolio_daily_change`,
                `routers/portfolio.portfolio_metrics` 의 1DAY 입력과 같은 프레임·실시간가) — 카드와 숫자가 맞는다.
  · 보유        지금 보유 (오늘 산 종목 포함, 오늘 체결은 체결가로 — 카드와 같은 정의).
  · 뉴스        전일 정규장 마감 ~ 지금. '장 마감 뒤 보도' 블록은 없다 (장중에는 '마감 뒤' 가 아직 없다).
  · 장중 판정   정규장만 (`us_market_status`·`kr_market_status` == 'open'). 한국 평일 공휴일은
                `kr_market_status` 가 'open' 으로 오판하므로 시작 때 벤치마크 시세의 거래일로 한 번 더 본다
                (`ensure_session_today`).

수집·인용 링크·어조 검사·고지는 전날 브리핑의 것을 그대로 쓴다 (`daily_report` 의 함수들).
"""
from __future__ import annotations

import logging
import os
import re
import time as _time
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from backend.services import daily_report as dr

logger = logging.getLogger(__name__)

# 같은 사용자·시장·오늘·같은 보유로 만든 장중 브리핑을 다시 보여 주는 창 (분) — 운영자 요청 2026-12-07
# '같은 종목으로 두 번 만들면 기존 것을 보여 준다' 의 장중판. 장중 값은 계속 움직이므로 창을 둔다.
INTRADAY_REUSE_MIN = 30

# 벤치마크 시세의 거래일이 오늘이 아니어도 '휴장' 이라 단정하지 않는 장 시작 뒤 시간 (분).
# 야후 한국 시세는 약 20분 늦다 — 09:00 직후의 메타는 아직 전 세션 체결이다.
_OPEN_GRACE_MIN = 30


class IntradayClosed(Exception):
    """지금은 장중 브리핑을 만들 수 없다 — 사용자용 문장을 담는다 (라우터가 400 으로)."""


class IntradayUnverified(Exception):
    """오늘 장이 열렸는지 확인하지 못했다 — 사용자용 문장을 담는다 (라우터가 503 으로, 닫힌 쪽)."""


# ── 시각 ─────────────────────────────────────────────────────────────────────

def _tz(market: str):
    from backend.services.market_calendar import ET, KST
    return KST if market == "KR" else ET


def local_now(market: str, now: datetime | None = None) -> datetime:
    """그 시장 거래소 시각의 지금 (시간대 포함). `now` 는 시간대가 붙은 시각."""
    from backend.services.market_calendar import now_et, now_kst
    if now is None:
        return now_kst() if market == "KR" else now_et()
    if now.tzinfo is None:
        raise ValueError("now 는 시간대가 붙은 시각이어야 한다")
    return now.astimezone(_tz(market))


def market_status(market: str, now: datetime | None = None) -> str:
    """'pre' | 'open' | 'post' | 'closed' — 정규장 기준 (`market_calendar`)."""
    from backend.services.market_calendar import kr_market_status, us_market_status
    n = local_now(market, now)
    return kr_market_status(n) if market == "KR" else us_market_status(n)


def regular_open_at(market: str, d: date) -> datetime:
    from backend.services.market_calendar import _KRX_OPEN, _MARKET_OPEN
    return datetime.combine(d, _KRX_OPEN if market == "KR" else _MARKET_OPEN, tzinfo=_tz(market))


def regular_close_at(market: str, d: date) -> datetime:
    """그 날 정규장 마감 — 미국은 조기 폐장일 13:00 ET (`us_close_datetime`), 한국 15:30 KST."""
    from backend.services.market_calendar import _KRX_CLOSE, us_close_datetime
    if market == "KR":
        return datetime.combine(d, _KRX_CLOSE, tzinfo=_tz("KR"))
    return us_close_datetime(d)


def intraday_status(market: str, now: datetime | None = None) -> dict:
    """`GET /intraday-brief/status` 의 본문. 실패는 그대로 올린다 — 호출자가 5xx 로 (열림으로 위장하지 않는다).

    휴일 확인(벤치마크 시세)은 하지 않는다 — 무겁고, 시작 때 서버가 다시 본다 (`ensure_session_today`).
    """
    n = local_now(market, now)
    st = market_status(market, n)
    closes = regular_close_at(market, n.date()).isoformat() if st == "open" else None
    return {"market": market, "open": st == "open", "status": st, "closes_at": closes}


def _next_us_session_day(n: datetime) -> date:
    from backend.services.market_calendar import is_us_trading_day, us_market_status
    d = n.date()
    if us_market_status(n) in ("pre", "open"):
        return d
    for _ in range(15):
        d += timedelta(days=1)
        if is_us_trading_day(d):
            return d
    raise RuntimeError(f"15일 안에 다음 미국 거래일이 없다 ({n.date()})")


def regular_hours_text(market: str, now: datetime | None = None) -> str:
    """'정규장(한국 시각 23:30~06:00)' — 다음(또는 오늘) 정규장의 시각. 미국은 서머타임·조기 폐장 반영."""
    from backend.services.market_calendar import KST, is_us_early_close
    if market == "KR":
        return "정규장(09:00~15:30)"
    n = local_now("US", now)
    d = _next_us_session_day(n)
    o, c = regular_open_at("US", d).astimezone(KST), regular_close_at("US", d).astimezone(KST)
    early = " — 그날은 조기 폐장" if is_us_early_close(d) else ""
    return f"정규장(한국 시각 {o:%H:%M}~{c:%H:%M}{early})"


def closed_sentence(market: str, now: datetime | None = None) -> str:
    name = "한국" if market == "KR" else "미국"
    return (f"지금은 {name} 정규장 시간이 아니라 장중 브리핑을 만들 수 없습니다. "
            f"{regular_hours_text(market, now)}에 다시 시도해 주세요.")


def ensure_regular_session(market: str, now: datetime | None = None) -> None:
    """정규장이 아니면 IntradayClosed. 캘린더 실패는 그대로 올린다 (라우터가 5xx)."""
    if market_status(market, now) != "open":
        raise IntradayClosed(closed_sentence(market, now))


# 벤치마크 거래일 확인 — 프로세스 메모 {(시장, 오늘): (만료 시각, 거래일)}
_BENCH_DAY_MEMO: dict = {}
_BENCH_DAY_OK_TTL = 6 * 3600
_BENCH_DAY_BAD_TTL = 120


def benchmark_session_day(market: str) -> date:
    """그 시장 기준 지수(`markets.benchmark_for`)의 **마지막 체결이 일어난 거래일** (거래소 현지 날짜).

    야후 차트 메타(`regularMarketTime`) 한 번 — `live_quotes.fetch_session_close`. 실시간 스냅샷
    (market_snapshot)에는 거래일이 없어서 메타를 직접 읽는다. 못 읽으면 예외.
    """
    from backend.services.live_quotes import fetch_session_close
    from backend.services.markets import benchmark_for
    sym = benchmark_for(market)
    rec = fetch_session_close(sym)
    if not rec or rec.get("day") is None:
        raise RuntimeError(f"{sym} 시세 메타에 체결 시각이 없다")
    return rec["day"]


def ensure_session_today(market: str, now: datetime | None = None) -> None:
    """오늘 그 시장이 실제로 열렸는가 — 벤치마크 시세의 거래일이 오늘인가 (통합 결정 2026-12-07).

    `kr_market_status` 는 평일만 보고 한국 공휴일을 'open' 으로 오판한다. 그날 장중 브리핑을 만들면
    전 세션 종가를 '오늘 장중' 으로 서술한다. 그래서 시작 때 한 번 본다:
      · 거래일 == 오늘         → 통과
      · 거래일 < 오늘          → 장 시작 뒤 `_OPEN_GRACE_MIN` 분 안이면 '아직 확인 안 됨'(시세 지연),
                                 그 뒤면 '휴장일' — 둘 다 IntradayClosed (400)
      · 확인 실패(출처 장애)   → 한국: IntradayUnverified (503, 닫힌 쪽 — §2.3).
                                 미국: NYSE 휴장일은 규칙 캘린더(+ 임시 휴장 표)로 이미 걸렀으므로
                                 **열어 둔다** — 그 사실을 경고로 남긴다. FMP 가 주 출처인 미국에서
                                 야후 한 번의 실패로 버튼 전체를 막지 않기 위해서다.
    """
    n = local_now(market, now)
    today = n.date()
    key = (market, today)
    hit = _BENCH_DAY_MEMO.get(key)
    if hit is not None and hit[0] > _time.time():
        day = hit[1]
    else:
        try:
            day = benchmark_session_day(market)
        except Exception:
            if market == "KR":
                logger.warning("장중 브리핑(KR): 벤치마크 거래일 확인 실패 — 휴장일일 수 있어 닫는다",
                               exc_info=True)
                raise IntradayUnverified("오늘 한국 증시가 열렸는지 확인하지 못했습니다. "
                                         "잠시 후 다시 시도해 주세요.")
            logger.warning("장중 브리핑(US): 벤치마크 거래일 확인 실패 — NYSE 규칙 캘린더로만 판단해 "
                           "진행한다 (확인 없이 열림)", exc_info=True)
            return
        if isinstance(day, datetime):
            day = day.date()
        _BENCH_DAY_MEMO[key] = (_time.time() + (_BENCH_DAY_OK_TTL if day == today else _BENCH_DAY_BAD_TTL),
                                day)
        if len(_BENCH_DAY_MEMO) > 32:
            for k in [k for k, v in _BENCH_DAY_MEMO.items() if v[0] <= _time.time()]:
                _BENCH_DAY_MEMO.pop(k, None)
    if day >= today:
        if day > today:
            logger.warning("장중 브리핑(%s): 벤치마크 거래일 %s 가 오늘 %s 보다 뒤다 — 시계를 의심한다, 진행",
                           market, day, today)
        return
    name = "한국" if market == "KR" else "미국"
    since_open = (n - regular_open_at(market, today)).total_seconds() / 60
    if since_open < _OPEN_GRACE_MIN:
        raise IntradayClosed(f"{name} 장이 막 열려 오늘 시세가 아직 확인되지 않습니다 (마지막 체결 {day}). "
                             "잠시 후 다시 시도해 주세요.")
    logger.info("장중 브리핑(%s): 벤치마크 마지막 거래일 %s ≠ 오늘 %s — 휴장일로 본다", market, day, today)
    raise IntradayClosed(f"오늘은 {name} 증시가 열리지 않은 날(휴장일)이라 장중 브리핑을 만들 수 없습니다. "
                         "전날 브리핑을 이용해 주세요.")


# ── 표기 ─────────────────────────────────────────────────────────────────────

def _tz_label(market: str) -> str:
    return "KST" if market == "KR" else "ET"


def as_of_label(market: str, at: datetime) -> str:
    """`2026년 12월 07일 (월) 10:32 ET` — 그 시장 거래소 시각, 분 단위."""
    at = at.astimezone(_tz(market))
    return f"{dr.session_label(at.date())} {at:%H:%M} {_tz_label(market)}"


# 본문 머리말·저장 제목에서 기준 시각을 읽는다 (`routers/reports.report_title`).
_AS_OF_RE = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*\([^)]*\)\s*(\d{1,2}):(\d{2})\s*(ET|KST)")


def as_of_from_text(text: str | None) -> str | None:
    """본문 머리말의 기준 시각 → `as_of_label` 표기. 없으면 None."""
    m = _AS_OF_RE.search(text or "")
    if not m:
        return None
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return f"{dr.session_label(d)} {int(m.group(4)):02d}:{m.group(5)} {m.group(6)}"


def intraday_filename(market: str, at: datetime) -> str:
    """`intraday_brief_{시장}_{YYYYMMDD_HHMM}.md` — 시각은 그 시장 거래소 시각 (제목과 같다)."""
    at = at.astimezone(_tz(market))
    return f"intraday_brief_{market}_{at:%Y%m%d_%H%M}.md"


def intraday_fingerprint(trade_log: list, market: str, today: date) -> str:
    """재사용 지문 — 오늘까지의 거래 (= 지금 보유를 정하는 거래). `brief_fingerprint` 를 오늘 세션으로."""
    return dr.brief_fingerprint(trade_log, market, today)


def _header(market: str, at: datetime) -> str:
    """시스템이 붙이는 머리말 — 제목과 기준 시각(분) 한 줄. 모델에게 맡기지 않는다.
    섹션 구성을 설명하던 안내 문단은 지웠다 (운영자 요청 2026-12-09)."""
    from backend.services.market_calendar import KST
    at = at.astimezone(_tz(market))
    label = as_of_label(market, at)
    extra = ""
    if market != "KR":
        k = at.astimezone(KST)
        extra = f" (한국 시각 {k.month:02d}월 {k.day:02d}일 {k:%H:%M})"
    return f"# ⏱ ALPHA TERMINAL INTRADAY BRIEF ({label} 기준)\n\n> 장중 값 · 기준 {label}{extra}\n\n"


# ── 시세 ─────────────────────────────────────────────────────────────────────

def _qty(v) -> float:
    try:
        return float((v or {}).get("q") or 0)
    except (TypeError, ValueError):
        return 0.0


def _daily_series(sym: str) -> bool:
    """실시간 틱이 없는 일별 계열(국채 금리)인가 — 실시간가를 '오늘' 값으로 쓰지 않는다."""
    try:
        from backend.services.price_source import route
        return route(sym)[0] == "treasury"
    except Exception:
        logger.warning("시세 경로 판정 실패 (%s) — 일별 계열로 본다", sym, exc_info=True)
        return True


def _fetch_intraday_price_data(holdings: dict, trade_log: list | None, market: str,
                               now: datetime | None = None) -> dict:
    """지금 보유 종목의 장중 등락·손익과 벤치마크.

    **1DAY 카드와 같은 입력이다** (`routers/portfolio.portfolio_metrics`): 종목 목록(지금 보유 + 최근
    `_RECENT_TRADE_DAYS` 일에 매매한 종목), 희소 프레임(`get_close_df(1mo, ttl=1800, fill=False)` →
    `_ensure_prev_close`), 실시간가(`_get_live_prices`), 계산(`portfolio_daily_change`). 그래서 합계·
    종목별 손익이 카드와 같다. 종목별 등락률은 보유 표와 같은 `daily_change(실시간가)`.

    실시간가를 못 받은 종목은 **'데이터 없음'** 이다 (`__missing`) — `daily_change` 는 실시간가가 없으면
    마지막 두 확정 종가(전 세션 등락)를 주는데, 그걸 오늘 장중 등락으로 쓰면 틀린 값이 된다 (§2.3).
    그런 종목이 있으면 합계(`__pnl`)를 싣지 않는다 — 카드는 그 종목을 전 세션 값으로 섞어 센다.

    반환 키: 티커별 행 · `__{벤치마크}` · `__VOL`(한국) · `__missing` · `__pnl` · `__date`(기준 시각 표기) ·
    `__session`(오늘, ISO) · `__as_of`(ISO 시각). 시세 프레임이 비면 `__fetch_failed`.
    """
    from backend.services.live_prices import _ensure_prev_close, _get_live_prices
    from backend.services.market_data import get_close_df
    from backend.services.price_series import (_RECENT_TRADE_DAYS, daily_change,
                                               portfolio_daily_change)

    at = local_now(market, now)
    today = at.date()
    meta = {"__date": as_of_label(market, at), "__session": today.isoformat(),
            "__as_of": at.isoformat(timespec="minutes")}
    held = [t for t, v in holdings.items() if t != "CASH" and _qty(v) != 0]
    recent_from = (today - timedelta(days=_RECENT_TRADE_DAYS)).isoformat()
    sold_recent = sorted({
        str(tr.get("ticker", "")).upper() for tr in (trade_log or [])
        if str(tr.get("type", "")).upper() in ("ADD", "BUY", "SOLD", "SELL")
        and str(tr.get("date", ""))[:10] >= recent_from
    } - set(held) - {"", "CASH"})
    t1d = held + sold_recent
    if not t1d:
        return {}

    raw = get_close_df(t1d, period="1mo", ttl=1800, include_market=False, fill=False)
    if raw is None or raw.empty:
        logger.warning("장중 브리핑(%s): 시세 프레임이 비었다 — 시세 출처 실패 (%d종목)", market, len(t1d))
        return {"__fetch_failed": True, **meta}
    raw = _ensure_prev_close(raw, t1d)

    bench = dr._BENCHMARKS.get(market, dr._BENCHMARKS["US"])
    bench_syms = [s for _, s in bench]
    live = _get_live_prices(t1d + [s for s in bench_syms if not _daily_series(s)])
    live_1d = {t: live[t] for t in t1d if t in live}

    pc = None
    try:
        pc = portfolio_daily_change(holdings, raw, live_1d, now, trade_log=trade_log, market=market)
    except Exception:
        logger.warning("장중 브리핑(%s): 1DAY 계산 실패 — 종목별 손익은 수량 × 등락, 합계 없음",
                       market, exc_info=True)
    by = {}
    if pc is not None and pc.as_of is not None and pc.as_of.date() == today:
        by = pc.by_ticker or {}
    elif pc is not None and pc.as_of is not None:
        logger.warning("장중 브리핑(%s): 1DAY 기준일 %s 가 오늘 %s 가 아니다 — 합계를 싣지 않는다",
                       market, pc.as_of.date(), today)
        pc = None

    result: dict = {}
    missing: dict[str, str] = {}
    for t in t1d:
        lp = live_1d.get(t)
        is_held = t in held
        if lp is None:
            if is_held or t in by:
                missing[t] = "실시간 시세를 받지 못함"
                logger.warning("장중 브리핑(%s): %s 실시간가 없음 — 데이터 없음으로 적는다", market, t)
            continue
        dc = daily_change(raw, t, lp, now)
        if dc is None:
            if is_held or t in by:
                missing[t] = "전일 종가가 없어 등락을 잴 수 없음"
                logger.warning("장중 브리핑(%s): %s 전일 종가 없음", market, t)
            continue
        got = by.get(t)
        if not is_held and got is None:
            continue                       # 최근 매매했지만 오늘 세션에 관여하지 않은 종목
        info = holdings.get(t) or {}
        qty = _qty(info) if is_held else 0.0
        avg = info.get("avg") if is_held else None
        row = {
            "close":     dc.price,
            "prev":      dc.prev_close,
            "chg_pct":   round(dc.chg_pct, 2),
            "qty":       qty,
            "avg_cost":  avg,
            "pos_val":   round(dc.price * qty, 2),
            "day_pnl":   round(dc.chg_val * qty, 2),
            "total_pnl": round((dc.price - float(avg)) * qty, 2) if avg is not None else None,
            "sector":    info.get("sector") or None,
            "as_of":     today.isoformat(),
            "prev_as_of": dc.prev_as_of.date().isoformat() if dc.prev_as_of is not None else None,
        }
        if got is not None:
            row["day_pnl"] = round(got["pnl"], 2)
            row["traded_in_session"] = abs(got["q_session"] - got["q_prev"]) > 1e-9
            row["q_prev"] = float(got["q_prev"])  # 세션 시작 수량 — 기여(%p)의 분모
        if not is_held:
            row["sold_in_session"] = True
        result[t] = row

    braw = get_close_df(bench_syms, period="1mo", ttl=60, include_market=False, fill=False)
    for key, sym in bench:
        lp = None if _daily_series(sym) else live.get(sym)
        dc = daily_change(braw, sym, lp, now) if braw is not None and not braw.empty else None
        if dc is None:
            logger.warning("장중 브리핑(%s): 벤치마크 %s(%s) 등락 없음", market, key, sym)
            continue
        entry = {"close": round(dc.price, 2), "prev": round(dc.prev_close, 2),
                 "chg_pct": round(dc.chg_pct, 2), "live": dc.is_live}
        if not dc.is_live:
            # 실시간이 아니다 — 마지막 확정 세션의 등락이다. 날짜를 붙여 오늘 값으로 읽히지 않게.
            entry["as_of"] = dc.as_of.date().isoformat()
        result[f"__{key}"] = entry

    if dr._vol_outside_benchmarks(market):
        vol = dr._volatility_entry(market)
        if vol is not None:
            result["__VOL"] = vol

    if pc is not None and pc.chg_val is not None and pc.chg_pct is not None and not missing:
        result["__pnl"] = {"val": pc.chg_val, "pct": pc.chg_pct}
    result["__missing"] = missing
    result.update(meta)
    return result


# ── 뉴스 ─────────────────────────────────────────────────────────────────────

def _screen_news_intraday(ticker: str, items: list[dict], since_ts: int, now_ts: int,
                          *, max_items: int = 5) -> list[dict]:
    """전일 정규장 마감(`since_ts`) ~ 지금 사이 기사만, 최신순 `max_items` 건. 원래 항목은 고치지 않는다.

    게시 시각을 못 읽은 기사는 버린다 (전날 브리핑과 같은 이유 — 창 안인지 모른다). 장중에는 '마감 뒤
    보도' 가 아직 없으므로 `_after_close` 는 늘 False 다. 버린 건수는 로그로.
    """
    kept: list[dict] = []
    old = untimed = future = 0
    for n in items or []:
        if len(kept) >= max_items:
            break
        ts = dr._news_epoch(n.get("_ts"))
        if ts is None:
            untimed += 1
            continue
        if ts < since_ts:
            old += 1
            continue
        if ts > now_ts + 300:              # 시계 차이 5분까지는 받는다
            future += 1
            continue
        kept.append({**n, "_after_close": False})
    if old or untimed or future:
        logger.info("장중 브리핑 뉴스(%s): 전일 마감 전 %d건 · 시각 미상 %d건 · 미래 %d건 제외",
                    ticker, old, untimed, future)
    return kept


def _collect_intraday_news(price_data: dict, market: str, now: datetime | None = None) -> dict:
    """종목 헤드라인 — 출처는 전날 브리핑과 같다 (한국 네이버 먼저, 아니면 FMP/야후). 창만 다르다."""
    at = local_now(market, now)
    today = at.date()
    now_ts = int(at.timestamp())
    stock_keys = sorted([k for k in price_data if not k.startswith("__")],
                        key=lambda t: abs(price_data[t]["chg_pct"]), reverse=True)
    news: dict = {}
    for t in stock_keys:
        prev = dr._iso_date(price_data[t].get("prev_as_of"))
        if prev is None:
            logger.warning("장중 브리핑 뉴스(%s): 전일 세션을 몰라 헤드라인을 싣지 않는다", t)
            news[t] = []
            continue
        try:
            since_ts = dr._session_close_cutoff(t, prev, market)[0]
            # `until=today` — 출처 함수의 창은 지금부터 72시간 전, 상한은 오늘 마감(+유예)이라 지금까지 다 온다.
            raw = dr._fetch_naver_stock_news(t, 15, today)
            if not raw:
                raw = dr._fetch_yf_news(t, max_items=15, until=today)
            news[t] = _screen_news_intraday(t, raw, since_ts, now_ts, max_items=5)
        except Exception:
            logger.warning("장중 브리핑 뉴스(%s): 헤드라인 수집·선별 실패 — 이 종목 없이 진행", t, exc_info=True)
            news[t] = []
    if market != "KR" and len(stock_keys) >= 2 and not any(news.values()):
        logger.warning("장중 브리핑: 종목 헤드라인 전 종목 0건 (%d종목) — 소스 이상 의심", len(stock_keys))
    return news


def _web_session_note(price_data: dict, market: str) -> str:
    """웹 수집 질의의 기준 줄 (`_collect_*_news(session_note=)`)."""
    prevs = sorted({v.get("prev_as_of") for k, v in price_data.items()
                    if not k.startswith("__") and v.get("prev_as_of")})
    prev = prevs[-1] if prevs else "the previous session"
    return (f"Intraday: today's regular session ({price_data.get('__session')}) is IN PROGRESS — "
            f"as of {price_data.get('__date')}. Collect news published since the previous session's "
            f"close ({prev}). Today's index/stock moves are intraday and not final — tag them as "
            "intraday with the time if known.\n")


# ── 섹션 2 — 종목 뉴스 요약 (종목·시간 구간별 공용, 운영자 결정 2026-12-08) ─────────────────────
#
# 예전에는 사용자마다 모델이 보유 스냅샷(손익 포함)을 받아 '장중 등락 원인' 과 '남은 장 체크포인트'(검토해
# 볼 만한 점)를 썼다 — 개인 사정을 반영한 조언으로 읽힐 수 있다. 이제 종목 부분은 **뉴스 요약만**이고,
# 같은 종목·같은 시간 구간(`INTRA_NEWS_BUCKET_MIN`)이면 모든 이용자에게 같은 글이다. 프롬프트·키·저장값에
# 개인 정보가 없다. 2026-12-09 부터 요약은 등락의 배경을 보도에 기대어 설명한다 — 프롬프트에는 작성 시각의
# 방향(상승·하락·보합)만 싣고 숫자는 싣지 않는다(30분 공용 글이라 낡는다). 방향이 바뀌면 다른 글이어야 하므로
# 방향을 키에 넣는다 (`intra_news_key(…, chg)`).

INTRA_NEWS_PREFIX = "brief_intra_news"   # shared_cache.SHARED_PREFIXES 에 등록 (만료 행 정리)
INTRA_NEWS_FORMAT = "v2"               # v2 = 보도에 기댄 등락 설명 · 키에 방향 (2026-12-09)
INTRA_NEWS_BUCKET_MIN = 30
INTRA_NEWS_TTL = 3 * 3600                # 키에 구간이 있다 — 수명은 정리용
INTRA_NEWS_NEG_TTL = 120
_SECTION2_TITLE = "## 2. 주요 종목 뉴스 요약 (Stock News)"


def news_bucket(ticker: str, now: datetime | None = None) -> str:
    """그 종목 **자기 시장** 거래소 시각의 구간 시작 — `2026-12-08T10:30`."""
    n = local_now(dr._stock_market(ticker), now)
    m = (n.hour * 60 + n.minute) // INTRA_NEWS_BUCKET_MIN * INTRA_NEWS_BUCKET_MIN
    return f"{n.date().isoformat()}T{m // 60:02d}:{m % 60:02d}"


def _direction(chg) -> str:
    return "up" if chg > 0 else "down" if chg < 0 else "flat"


def intra_news_key(ticker: str, bucket: str, chg: float | None = None) -> str:
    """`brief_intra_news:v2:{종목 시장}:{구간}:{티커}[:{up|down|flat}]` — 사용자·보유는 들어가지 않는다 (§2.2).
    `chg` 를 주면 그 방향을 붙인다 — 같은 구간에 상승에서 하락으로 바뀌면 '올랐다' 는 글을 다시 쓰지 않게."""
    t = str(ticker).upper().strip()
    key = f"{INTRA_NEWS_PREFIX}:{INTRA_NEWS_FORMAT}:{dr._stock_market(t)}:{bucket}:{t}"
    return key if chg is None else f"{key}:{_direction(float(chg))}"


def _decode_intra(d):
    if isinstance(d, dict) and isinstance(d.get("summary"), str) and d["summary"].strip():
        return d
    return None


def _make_intra_blocks(mkt: str, bucket: str, rows: dict, api_key: str, log, now: datetime | None) -> dict:
    """한 시장·한 구간 종목들의 공용 요약. {티커: {"summary", "news_md", …}}. 모델 예외는 올린다."""
    tickers = sorted(rows)
    names: dict = {}
    if mkt == "KR":
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(tickers, "KR")
        except Exception:
            logger.warning("장중 종목 요약: 한국 종목명 조회 실패 — 코드로 쓴다", exc_info=True)
    at = local_now(mkt, now)
    label = as_of_label(mkt, at)
    token = dr._WEB_SOURCES.set([])
    try:
        mini = {**rows, "__session": at.date().isoformat(), "__date": label}
        news = _collect_intraday_news(mini, mkt, now)
        note = _web_session_note(mini, mkt)
        if mkt == "KR":
            press = dr._collect_korean_news(tickers, names, None, session_note=note)
        else:
            press = dr._collect_us_news(tickers, None, session_note=note)
        if not press:
            logger.warning("장중 종목 요약(%s %s): 웹 뉴스 수집 결과 없음 — 프롬프트에 없다고 적는다", mkt, bucket)
        summaries = dr._summarize_news(mkt, at.date(), rows, news, api_key=api_key, kr_press=press,
                                       names=names, what=f"장중 종목 요약({mkt} {bucket})",
                                       intraday_label=label)
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        ko = dr._listed_titles_ko(news, [t for t in tickers if summaries.get(t)], mkt)
        return {t: {"summary": summaries[t], "news_md": dr._news_list_md(news.get(t) or [], ko=ko),
                    "ticker": t, "market": mkt, "bucket": bucket, "as_of": label, "created_at": created}
                for t in tickers if summaries.get(t)}
    finally:
        dr._WEB_SOURCES.reset(token)


def _intra_blocks(price_data: dict, tickers: list[str], api_key: str, log, now: datetime | None) -> dict:
    """{티커: 공용 요약 dict | None}. 메모리 → DB → 없는 것만 모아 모델 (`daily_report._shared_blocks`)."""
    plan: dict = {}
    for t in tickers:
        b = news_bucket(t, now)
        plan[intra_news_key(t, b, price_data[t]["chg_pct"])] = (dr._stock_market(t), b, t)
    if not plan:
        return {}
    # 공용 프롬프트에 넘기는 칸 — 시세 일부(정렬·뉴스 창용)와 전일 세션. 수량·손익은 없다.
    rows = {t: {"close": price_data[t].get("close"), "prev": price_data[t].get("prev"),
                "chg_pct": price_data[t]["chg_pct"], "prev_as_of": price_data[t].get("prev_as_of")}
            for _m, _b, t in plan.values()}

    def _make(mkt: str, bucket, chunk: list[str]) -> dict:
        return _make_intra_blocks(mkt, bucket, {t: rows[t] for t in chunk}, api_key, log, now)

    got, made = dr._shared_blocks(plan, _make, log=log, ttl=INTRA_NEWS_TTL, neg_ttl=INTRA_NEWS_NEG_TTL,
                                  decode=_decode_intra, label="장중 종목 요약",
                                  order=lambda t: -abs(rows[t]["chg_pct"]))
    out = {t: got.get(k) for k, (_m, _b, t) in plan.items()}
    log(f"종목 뉴스 요약: 공용 {sum(1 for v in out.values() if v) - len(made)}개 재사용 · {len(made)}개 새로 작성")
    return out


def _intra_section(tickers: list[str], blocks: dict, price_data: dict, names: dict, at: datetime,
                   market: str) -> str:
    """섹션 2 — 종목별 공용 요약. 수집된 뉴스가 없는 종목은 끝에 '관련 뉴스 없음' 한 줄로 묶는다
    (운영자 요청 2026-12-09, 전날 브리핑 `_why_section` 과 같다)."""
    parts = [_SECTION2_TITLE]
    if not tickers:
        parts.append("* 시세를 구한 보유 종목이 없습니다.")
    quiet: list[str] = []
    for t in tickers:
        r = price_data[t]
        chg = float(r["chg_pct"])
        b = blocks.get(t)
        if b and b.get("summary") == dr._NO_NEWS_SUMMARY and "수집된 기사 없음" in (b.get("news_md") or ""):
            quiet.append(f"{dr._stock_label(t, names)} {chg:+.2f}%")
            continue
        head = (f"### {dr._move_emoji(chg)} {dr._stock_label(t, names)} ({chg:+.2f}% 장중)\n"
                + dr._indicator_line(t, r, None, intraday=True))
        if b:
            parts.append(f"{head}\n* **뉴스 요약:** {b['summary']}\n{b.get('news_md') or ''}".rstrip())
        else:
            parts.append(f"{head}\n* {dr._WHY_FAILED_NOTE}")
    if quiet:
        parts.append(dr._no_news_line(quiet))
    return "\n\n".join(parts) + "\n\n---\n"


# ── 생성 ─────────────────────────────────────────────────────────────────────

def generate_intraday_report(
    holdings: dict,
    log: Callable[[str], None] | None = None,
    market: str = "US",
    on_progress: Callable[[int, str], None] | None = None,
    trade_log: list | None = None,
    now: datetime | None = None,
) -> tuple[str, dict]:
    """장중 브리핑 (마크다운, price_data). `daily_report.generate_daily_report` 와 같은 계약 —
    만들지 않기로 한 사유는 사용자용 문장의 RuntimeError (`routers/reports._BRIEF_USER_REASONS`).

    구성 (운영자 결정 2026-12-08):
      1. 포트폴리오 장중 현황 — 코드가 지표 문장으로 (`daily_report.snapshot_section(intraday=True)`).
      2. 주요 종목 뉴스 요약 — 종목·30분 구간별 공용 (`_intra_blocks`).
      3. 지금 시장에서 화제인 사건 2~3개 — 시장·60분 구간별 공용 (`brief_digest.hot_topics`).
    '남은 장 체크포인트' 같은 행동 지향 항목은 없다. 사용자별 모델·웹 수집 호출도 없다.
    """
    token = dr._WEB_SOURCES.set([])
    try:
        return _generate(holdings, log, market, on_progress, trade_log, now)
    finally:
        dr._WEB_SOURCES.reset(token)


def _generate(holdings, log, market, on_progress, trade_log, now) -> tuple[str, dict]:
    _progress = on_progress or (lambda pct, stage: None)
    _log = log or (lambda m: logger.info("장중 브리핑: %s", m))
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not anthropic_key:
        raise RuntimeError("ANTHROPIC_API_KEY가 설정되지 않았습니다.")

    at = local_now(market, now)
    _progress(5, "실시간 시세 수집 중")
    _log("1/3 실시간 시세 수집 중...")
    price_data = _fetch_intraday_price_data(holdings, trade_log, market, at)
    if price_data.get("__fetch_failed"):
        raise RuntimeError("가격 데이터를 가져오지 못했습니다. 보유 종목 시세를 시세 출처에서 받지 "
                           "못했습니다 — 잠시 후 다시 시도해 주세요.")
    if not price_data:
        raise RuntimeError(f"{as_of_label(market, at)} 기준 보유 종목 등락을 하나도 구하지 못했습니다 — "
                           "보유 종목이 없습니다.")
    if not any(not k.startswith("__") for k in price_data):
        miss = price_data.get("__missing") or {}
        raise RuntimeError(f"{price_data['__date']} 기준 보유 종목 등락을 하나도 구하지 못했습니다 — "
                           + "; ".join(f"{t}: {why}" for t, why in miss.items())
                           + ". 잠시 후 다시 시도해 주세요.")

    stocks = [k for k in price_data if not k.startswith("__")]
    names: dict = {}
    kr_held = [t for t in stocks + list(price_data.get("__missing") or {}) if dr._stock_market(t) == "KR"]
    if kr_held:
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(kr_held, "KR")
        except Exception:
            logger.warning("장중 브리핑 종목명 조회 실패 — 종목 코드로 적는다", exc_info=True)

    _progress(20, "포트폴리오 지표 정리 중")
    _log("1/3 포트폴리오 지표 정리 중...")
    section1 = dr.snapshot_section(price_data, market, names=names, intraday=True)

    why = dr.why_it_moved_tickers(price_data)
    _progress(35, "종목 뉴스 요약 중")
    _log("2/3 종목 뉴스 요약 (공용) ...")
    blocks = _intra_blocks(price_data, why, anthropic_key, _log, at)
    failed = [t for t in why if not blocks.get(t)]
    if failed:
        price_data["__why_failed"] = failed
        logger.warning("장중 브리핑(%s): 종목 뉴스 요약을 만들지 못한 종목 %s", market, failed)

    _progress(70, "지금 화제인 사건 정리 중")
    _log("3/3 지금 시장에서 화제인 사건 (공용) ...")
    from backend.services import brief_digest
    try:
        hot = brief_digest.hot_topics(market, now=at, api_key=anthropic_key, log=_log)
    except Exception:
        logger.warning("장중 브리핑(%s): 화제 사건 단계가 예외로 끝났다 — 만들지 못했다고 적는다",
                       market, exc_info=True)
        hot = {"status": "failed", "md": None}
    if hot.get("status") != "ok":
        price_data["__shared_failed"] = [f"hot:{hot.get('status')}"]

    report = (_header(market, at) + section1 + "\n" + _intra_section(why, blocks, price_data, names, at, market)
              + "\n" + brief_digest.hot_section(hot, market))
    _progress(100, "완료")
    from backend.services.disclaimer import AI_LABEL_BRIEF, append_disclaimer
    return append_disclaimer(report, ai_label=AI_LABEL_BRIEF), price_data
