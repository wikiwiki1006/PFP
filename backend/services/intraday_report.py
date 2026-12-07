"""
backend/services/intraday_report.py
────────────────────────────────────
장중 브리핑 — 정규장이 열려 있는 동안 **지금** 보유 종목의 등락·손익과 그 이유 (운영자 요청 2026-12-07).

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
from datetime import date, datetime, timedelta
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
    """시스템이 붙이는 머리말 — 기준 시각(분)과 '장중 값' 안내. 모델에게 맡기지 않는다."""
    from backend.services.market_calendar import KST
    at = at.astimezone(_tz(market))
    label = as_of_label(market, at)
    extra = ""
    if market != "KR":
        k = at.astimezone(KST)
        extra = f" (한국 시각 {k.month:02d}월 {k.day:02d}일 {k:%H:%M})"
    close = regular_close_at(market, at.date()).strftime("%H:%M")
    return (f"# ⏱ ALPHA TERMINAL INTRADAY BRIEF ({label} 기준)\n\n"
            f"> **장중 값입니다.** 기준 시각 {label}{extra}. 정규장 마감({close} {_tz_label(market)})까지 "
            "등락·손익이 바뀔 수 있습니다.\n\n")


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


# ── 프롬프트 ─────────────────────────────────────────────────────────────────

def _build_intraday_prompt(holdings: dict, price_data: dict, news: dict, market: str = "US", *,
                           kr_press: str | None = None, web_ctx: str = "",
                           names: dict | None = None) -> str:
    """장중 브리핑 프롬프트. `daily_report._build_prompt` 와 같은 규칙(통화·데이터 없음·인용 번호·출처·
    어조)을 쓰고, 기준 시각·'장중 값'·뉴스 창·마감 뒤 보도 규칙만 다르다. 바깥을 보지 않는다."""
    from backend.services.report_writer import _fmt_price

    def _lbl(t: str) -> str:
        n = (names or {}).get(t)
        return f"{n}({t})" if n and n != t else t

    is_kr = market == "KR"
    cur_code = "KRW" if is_kr else "USD"

    def _money(v) -> str:
        return _fmt_price(v, cur_code)

    def _signed(v) -> str:
        return f"+{_money(v)}" if v > 0 else _money(v)

    stock_keys = sorted([k for k in price_data if not k.startswith("__")],
                        key=lambda t: price_data[t]["chg_pct"])
    missing: dict = price_data.get("__missing") or {}
    as_of = price_data.get("__date") or "지금"
    total_val = sum(price_data[t]["pos_val"] for t in stock_keys)
    total_pnl = sum(price_data[t]["day_pnl"] for t in stock_keys)
    pnl = price_data.get("__pnl")

    def _trade_note(row: dict) -> str:
        if row.get("sold_in_session"):
            return "  (오늘 전량 매도 — 오늘 P&L 은 체결가 기준)"
        if row.get("traded_in_session"):
            return "  (오늘 매매 있음 — 오늘 P&L 은 체결가 반영)"
        return ""

    snap_lines = [
        f"  {_lbl(t)}: 현재가 {_money(price_data[t]['close'])}  전일 종가 {_money(price_data[t]['prev'])} "
        f"대비 {price_data[t]['chg_pct']:+.2f}%  오늘 P&L {_signed(price_data[t]['day_pnl'])}  "
        f"섹터 {price_data[t].get('sector') or '정보 없음'}" + _trade_note(price_data[t])
        for t in stock_keys
    ] + [f"  {_lbl(t)}: 데이터 없음 — {why}" for t, why in missing.items()]

    if missing:
        miss = ", ".join(_lbl(t) for t in missing)
        total_lines = (f"보유 평가액(지금): {miss} 의 시세가 없어 합산 불가\n"
                       f"오늘 총 P&L: {miss} 데이터 없음 — 합산 불가")
    elif pnl and pnl.get("pct") is not None:
        total_lines = (f"보유 평가액(지금): {_money(total_val)}\n"
                       f"오늘 총 P&L: {_signed(pnl['val'])} ({pnl['pct']:+.2f}% — 화면 1DAY 카드와 같은 "
                       "보유 종목 오늘 수익률(오늘 매매는 체결가 기준). 이 비율만 인용하고 다른 분모로 새 % 를 "
                       "만들지 마라)")
    else:
        total_lines = (f"보유 평가액(지금): {_money(total_val)}\n"
                       f"오늘 총 P&L: {_signed(total_pnl)}")

    if is_kr:
        bench_key, bench_name = "KOSPI", "KOSPI"
        usd = price_data.get("__USDKRW") or {}
        macro_parts = [
            ("KOSDAQ", price_data.get("__KOSDAQ"), ""),
            ("원/달러" + ("" if not usd.get("chg_pct")
                         else "(하락 = 원화 강세 · 달러 약세)" if usd["chg_pct"] < 0
                         else "(상승 = 원화 약세 · 달러 강세)"), price_data.get("__USDKRW"), ""),
        ]
    else:
        bench_key, bench_name = "SPY", "S&P 500"
        macro_parts = [("VIX", price_data.get("__VIX"), ""), ("10Y TNX", price_data.get("__TNX"), "%")]
    vol_label = dr._vol_outside_benchmarks(market)
    if vol_label:
        macro_parts.append((vol_label, price_data.get("__VOL"), ""))
    macro_line = dr._macro_line(macro_parts)

    bench = price_data.get(f"__{bench_key}") or {}
    # 장중 비교는 **실시간** 벤치마크만 — 실시간이 아니면 그건 전 세션 등락이라 오늘과 비교할 수 없다.
    bench_chg = bench.get("chg_pct") if bench.get("live") else None
    if bench_chg is not None:
        spy_line = f"{bench_key} 장중 변동(지금): {bench_chg:+.2f}%"
    elif bench:
        spy_line = (f"{bench_key} 실시간 시세 없음 (마지막 확정 세션 {bench.get('as_of')} 등락 "
                    f"{bench['chg_pct']:+.2f}% — 오늘 값이 아니다)")
    else:
        spy_line = f"{bench_key} 데이터 없음"
    if bench_chg is None:
        no_cmp = f"벤치마크({bench_name})의 장중 등락이 없어"
    elif missing:
        no_cmp = f"보유 종목 일부({', '.join(_lbl(t) for t in missing)})의 시세가 없어"
    else:
        no_cmp = None
    bench_cmp = (
        f"지금까지 포트폴리오는 벤치마크({bench_name}) 대비 [아웃퍼폼/언더퍼폼] 중입니다. [구체적 수치 포함 1~2문장]"
        if no_cmp is None else
        f"{no_cmp} 대비 성과는 판단하지 않았습니다. [포트폴리오 자체 수치로 1~2문장]"
    )

    nid_of = {id(n): nid for nid, _t, n in dr._news_catalog(news, price_data)}
    news_text = ""
    for t in stock_keys:
        items = news.get(t, [])
        if items:
            news_text += f"\n[{_lbl(t)} 관련 뉴스]\n"
            for n in items:
                news_text += f"  - [{nid_of[id(n)]}] \"{n['title']}\" ({n['publisher']}, {n['time']})\n"

    big_movers = [t for t in stock_keys if abs(price_data[t]["chg_pct"]) >= 3.0]
    big_movers_str = (", ".join(_lbl(t) for t in big_movers) if big_movers
                      else "없음 (전 종목 3% 미만 변동)" if not missing
                      else "없음 (시세를 구한 종목 기준 — 데이터 없는 종목은 제외)")

    news_zone = _tz_label(market)
    session_rule = (
        f"이 브리핑은 오늘 정규장이 **진행 중인** {as_of} 기준이다. 위 등락·손익은 장중 값이라 마감까지 "
        "바뀐다 — '마감했다'·'종가' 처럼 확정된 것으로 쓰지 말고 '지금'·'장중' 으로 써라.\n"
        "'관련 뉴스' 목록은 전일 정규장 마감 뒤부터 지금까지 나온 기사다. 웹 수집 블록에 그보다 오래된 "
        "사건이 있으면 배경으로만 쓰고 오늘 등락의 직접 원인으로 단정하지 마라.\n"
        f"뉴스 시각은 위 목록의 표기를 시간대({news_zone})까지 그대로 옮기고, 시각을 모르면 날짜만, 날짜도 "
        "모르면 적지 마라.\n"
        f"이 브리핑의 시장 등락(지수·종목의 %·현재가)은 위 스냅샷의 {as_of} 값만 쓴다. 웹 수집 블록의 다른 "
        "날짜·다른 시각의 지수·종목 등락은 인용하지 마라. 위 자료에 없는 날짜·시각을 만들어 적지 마라.\n"
        "주요 관련 뉴스의 출처는 위 목록에 적힌 매체명을 그대로 옮긴다. 웹 수집 블록에서 인용하면 그 "
        "블록에 적힌 매체명만 쓰고, 매체명이 없으면 '웹 수집(매체 미상)' 이라고 적어라. "
        f"{'·'.join(repr(x) for x in dr._VAGUE_SOURCES)} 처럼 뭉뚱그린 출처를 지어내지 마라.\n"
        "위 목록의 기사를 인용할 때는 그 기사 앞의 번호 표식(예: [N3])을 따옴표 제목 바로 앞에 그대로 "
        "붙이고, 제목은 목록의 원문 그대로(번역·요약 없이) 옮겨라. 웹 수집 블록에서 인용하면 그 내용에 "
        "달린 출처 번호(예: [W2], 블록 끝 '출처 목록' 참고)를 같은 자리에 붙인다. 번호가 없는 기사에는 "
        "번호를 지어 붙이지 마라. 번호 표식은 따옴표 제목 바로 앞에만 쓰고 본문 문장 안에는 쓰지 "
        "마라. URL·마크다운 링크는 쓰지 마라 — 링크는 시스템이 번호로 붙인다. 그 종목의 [N] 기사가 "
        "있으면 '주요 관련 뉴스' 에 그 기사를 먼저 싣고 웹 수집 블록 기사는 그 뒤에 둬라.\n"
        + ("한국 종목의 '관련 뉴스' 목록([N])은 게시 시각이 확인된 국내 기사다. 섹션 2의 핵심 원인과 주요 "
           "관련 뉴스는 이 목록을 첫 근거로 삼고, 그 종목에 [N] 기사가 있으면 주요 관련 뉴스에 반드시 1개 "
           "이상 [N] 번호와 원문 제목으로 싣는다. 웹 수집 블록은 [N] 에 없는 맥락(수급·정책)을 보탤 때만 "
           "쓴다.\n" if is_kr else "")
        + dr.REVIEW_TONE_RULE
    )
    stock_slot = "종목명" if is_kr else "Ticker"
    name_rule = ("종목은 위 스냅샷의 종목명(괄호 앞 이름)으로 쓴다. 소제목·요약·본문에 숫자 종목 코드만 "
                 "적지 마라.\n" if is_kr else "")
    style_line = (
        "아래 제공된 데이터로만 작성하라. 검색하거나 기억에 의존하지 마라.\n"
        "아래 형식을 엄격히 따른 장중 브리프를 한국어로 작성하라.\n"
        "**한국 투자자 관점**으로 쓴다. 코스피·코스닥 수급, 원/달러 환율, 외국인·기관 매매,\n"
        "국내 업황과 정책을 축으로 해석하고, 해외 이슈는 국내 시장에 전이되는 경로로만 다뤄라.\n"
        "근거는 국내 경제지(한국경제·매일경제·연합인포맥스·이데일리·조선비즈 등)를 우선한다.\n"
        "금액은 원화(조/억)로 쓰고 달러로 환산하지 마라."
        if is_kr else
        "아래 제공된 데이터로만 작성하라. 검색하거나 기억에 의존하지 마라.\n"
        "아래 형식을 엄격히 따른 월가 인텔리전스 스타일 장중 브리프를 한국어로 작성하라."
    )

    return f"""아래는 {as_of} 기준(오늘 정규장 진행 중) 포트폴리오 데이터와 관련 뉴스입니다.

=== 포트폴리오 스냅샷 (장중) ===
{chr(10).join(snap_lines)}
{total_lines}
{spy_line}
매크로 지표: {macro_line}
절대 변동 3% 이상 종목: {big_movers_str}

=== 관련 뉴스 ===
{dr._news_section(news_text, kr_press, web_ctx, market, movers_window="오늘 장중")}

=== 지시사항 ===
{style_line}
{name_rule}미사여구 없이 핵심만. 섹션 순서·제목·구분선(---)을 정확히 유지할 것.
제목 줄(# …)과 기준 시각 안내는 쓰지 마라 — 시스템이 붙인다. '## 1.' 부터 시작하라.
절대 변동 3% 이상 종목은 반드시 섹션 2에 포함하고, 원인 분석은 뉴스 + 금융공학적 시각으로 작성하라.
{session_rule}
=== 출력 형식 ===
## 1. 포트폴리오 장중 현황 (Intraday Snapshot)
* **현재 최고 상승 종목:** [{stock_slot}] ([+X.XX%])
* **현재 최대 하락 종목:** [{stock_slot}] ([-X.XX%])
* **특이 사항:** {bench_cmp}

---

## 2. 주요 종목별 장중 등락 원인 (Why It's Moving)
[변동성 종목 각각에 대해 아래 블록 반복. 상승은 🚀, 하락은 📉 이모지 사용.]

### 🚀 [{stock_slot}] ([+X.XX%] 장중) — [핵심 이유 한 줄 요약]
* **핵심 원인:** [구체적 원인 2문장]
* **주요 관련 뉴스:**
  - [N번호] "[헤드라인]" (출처 / MM/DD HH:MM {news_zone})

---

## 3. 남은 장 체크포인트 (Watch for the Rest of the Session)
* **[매크로 변수]:** [위 '매크로 지표' 가 보유 종목에 미칠 영향 1문장. 거기 없는 지표는 끌어오지 말 것]
* **[모니터링 리스크]:** [오늘 장 마감 전후 실적 발표·경제지표가 있는 종목 경고 1문장]
* **[검토해 볼 만한 점]:** [지금 모멘텀·수급에서 살펴볼 거리 1문장 — 매매 지시가 아니라 점검할 점으로]
"""


_LEADING_H1_RE = re.compile(r"\A\s*(?:#[^#\n][^\n]*\n|>[^\n]*\n|\s*\n)*")


def _strip_model_title(report: str) -> str:
    """모델이 지시를 어기고 쓴 제목(#)·인용 안내 줄을 첫 '## ' 앞에서 걷어낸다 — 머리말은 시스템이 붙인다."""
    i = (report or "").find("## ")
    if i <= 0:
        return report or ""
    head = report[:i]
    if _LEADING_H1_RE.fullmatch(head):
        return report[i:]
    return report


# ── 생성 ─────────────────────────────────────────────────────────────────────

def _generate_with_claude(holdings: dict, price_data: dict, news: dict, api_key: str, log,
                          market: str, kr_press: str | None) -> str:
    """급등락 원인 웹 수집 → 장중 프롬프트 → 모델. `daily_report._generate_with_claude` 의 사본이다 —
    전날 브리핑 생성 경로는 다른 작업(공용 캐시 재구성, agent/briefshare)이 고치고 있어 그 함수에
    프롬프트 인자를 더하지 않고 여기 따로 둔다 (통합 지시 2026-12-07). 다른 점은 질의 문구(오늘 장중)와
    프롬프트(`_build_intraday_prompt`)뿐이다. 모델·웹 출처 번호·대체 웹검색은 같다."""
    from anthropic import Anthropic
    client = Anthropic(api_key=api_key)
    stocks = [t for t in price_data if not t.startswith("__")]
    big_movers = [t for t in stocks if abs(price_data[t]["chg_pct"]) >= 3.0]
    names: dict = {}
    if market == "KR":
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(stocks + list(price_data.get("__missing") or {}), "KR")
        except Exception:
            logger.warning("장중 브리핑 종목명 조회 실패 — 소제목이 종목 코드로 나갈 수 있다", exc_info=True)
    web_ctx = ""
    when = f"{price_data.get('__date', '오늘')} 현재 장중"
    if big_movers:
        log(f"웹 수집: {', '.join(big_movers)} 장중 급등락 원인...")
        if market == "KR":
            subjects = ", ".join(names.get(t, t) for t in big_movers)
            query = (f"{when} 한국 증시에서 다음 종목의 주가 급등락 원인: {subjects}. 한국 경제지 기사를 "
                     "근거로 종목별 핵심 헤드라인과 원인을 2~3줄로 요약. 국내 수급·업황·공시 중심으로.")
        else:
            query = (f"다음 주식들의 {when} 주가 급등락 원인: {', '.join(big_movers)}. "
                     "각 종목 핵심 뉴스 헤드라인과 원인 2~3줄 요약.")
        web_ctx = dr._perplexity_search(query, market)
        if not web_ctx:
            log("Perplexity 결과 없음 — Claude 웹서치로 대체 중...")
            try:
                sr = client.messages.create(
                    model=dr.BRIEF_MODEL, max_tokens=3000,
                    tools=[{"type": "web_search_20250305", "name": "web_search"}],
                    messages=[{"role": "user", "content": query}],
                )
                web_ctx = "\n".join(b.text for b in sr.content if hasattr(b, "text"))
            except Exception as e:
                logger.warning("장중 브리핑 대체 웹검색 실패 — 원인 수집 없이 진행: %s", e)
                log("웹서치 오류 (계속 진행)")
    prompt = _build_intraday_prompt(holdings, price_data, news, market,
                                    kr_press=kr_press, web_ctx=web_ctx, names=names)
    resp = client.messages.create(
        model=dr.BRIEF_MODEL,
        max_tokens=4000,
        system=(
            ("당신은 한국 증권사 리서치센터의 수석 포트폴리오 애널리스트입니다. "
             "코스피·코스닥 수급, 원/달러 환율, 외국인·기관 매매, 국내 업황과 정책을 "
             "축으로 해석합니다. 해외 이슈는 국내 시장에 전이되는 경로로만 다룹니다. "
             "금액은 원화(조/억)로 씁니다. "
             if market == "KR" else
             "당신은 월가 헤지펀드의 수석 포트폴리오 애널리스트입니다. ")
            + "지금은 정규장이 진행 중이고 수치는 장중 값입니다. "
              "지정된 마크다운 형식을 정확히 따르고, 미사여구 없이 핵심 수치와 원인만 기술하세요. "
              "최대 2페이지 분량(약 800~1200 토큰)으로 간결하게 작성하세요."
        ),
        messages=[{"role": "user", "content": prompt}],
    )
    return resp.content[0].text


def generate_intraday_report(
    holdings: dict,
    log: Callable[[str], None] | None = None,
    market: str = "US",
    on_progress: Callable[[int, str], None] | None = None,
    trade_log: list | None = None,
    now: datetime | None = None,
) -> tuple[str, dict]:
    """장중 브리핑 (마크다운, price_data). `daily_report.generate_daily_report` 와 같은 계약 —
    만들지 않기로 한 사유는 사용자용 문장의 RuntimeError (`routers/reports._BRIEF_USER_REASONS`)."""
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

    _progress(30, "뉴스 수집 중")
    _log("2/3 뉴스 헤드라인 수집 중...")
    news = _collect_intraday_news(price_data, market, at)
    stocks = [k for k in price_data if not k.startswith("__")]
    note = _web_session_note(price_data, market)
    if market == "KR":
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(stocks, "KR")
        except Exception:
            logger.warning("장중 브리핑: 국내 매체 수집용 종목명 조회 실패 — 코드로 진행", exc_info=True)
            names = {}
        kr_press = dr._collect_korean_news(stocks, names, None, session_note=note)
    else:
        kr_press = dr._collect_us_news(stocks, None, session_note=note)
    if not kr_press:
        logger.warning("장중 브리핑(%s): 웹 뉴스 수집 결과 없음 — 프롬프트에 없다고 적는다", market)

    _progress(55, "AI 브리프 작성 중")
    _log("3/3 AI 브리프 생성 중 (약 30~60초)...")
    report = _generate_with_claude(holdings, price_data, news, anthropic_key, _log, market, kr_press)
    report = dr.review_tone_pass(report, f"장중 브리핑({market})")
    vague = dr._vague_sources(report)
    if vague:
        logger.warning("장중 브리핑(%s): 뭉뚱그린 출처가 남았다 — %s", market, vague)
    try:
        report = dr.link_cited_news(report, dr._news_catalog(news, price_data)
                                    + dr._web_catalog(dr._WEB_SOURCES.get()))
    except Exception:
        logger.warning("장중 브리핑(%s): 뉴스 링크 연결 실패 — 링크 없이 낸다", market, exc_info=True)
        report = dr._NEWS_MARKER_ANY_RE.sub("", report)
    report = _header(market, at) + _strip_model_title(report).lstrip()
    _progress(100, "완료")
    from backend.services.disclaimer import AI_LABEL_BRIEF, append_disclaimer
    return append_disclaimer(report, ai_label=AI_LABEL_BRIEF), price_data
