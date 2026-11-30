"""
services/ex_dividend.py
───────────────────────
보유 표의 '배당락' 표시용 — 그 행의 등락이 가리키는 세션이 배당락일인가.

왜 필요한가 (운영자 결정 2026-11-30): 보유 행의 일변동(chg_pct)과 포트폴리오 1DAY 는
**수정 종가**(배당 반영)로 계산한다 — 원장에 배당 거래 유형이 없어 수정주가가 배당을
포함한 총수익을 대신한다. 종목 상세의 헤더 등락은 **체결가(미수정)** 다. 배당락일에는 둘이
대략 배당만큼 다르다. 보유 쪽 값은 그대로 두고, 그날만 행에 '배당락' 표시를 붙인다.

출처는 수정주가를 만든 곳과 같다 — 그래서 표시와 실제 조정이 어긋나지 않는다:
  미국 주식·ETF (FMP 경로)  `fmp.dividends` — 선언된 다음 배당락까지 준다.
  그 밖 (한국 · FMP 키 없음)  yfinance 일봉의 `Dividends` 열 — **지난** 배당락만 준다.
값은 종목 단위 공용 캐시(services/shared_cache)에 둔다 — 요청마다 바깥을 부르지 않는다.

판정 (`ex_dividend_on`) — 모르면 None, 지어내지 않는다 (CLAUDE.md §2.3):
  True   그 날이 배당락일이다 (금액도 준다)
  False  아니라고 **측정했다** — FMP 목록이 그 날을 덮고 거기 없음, 또는 yfinance 이력을
         그 세션이 확정된 뒤에 받았는데 거기 없음
  None   조회 실패 · 대상 아님(지수·환율·암호화폐) · 이력이 그 날을 덮지 못함 ·
         yfinance 이력을 그 세션 마감 전에 받아 아직 그 날 배당이 실렸는지 모름
날짜는 **그 종목 거래소의 날짜**다 (미국 ET · 한국 KST) — 보유 행의 `as_of` 와 같은 뜻.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_TTL_FMP = 6 * 3600     # 선언된 배당 목록 — 하루에 몇 번 바뀌지 않는다
_TTL_YF = 3600          # 지난 배당만 준다 — 마감 직후의 '모름' 이 오래 남지 않게 짧게
_NEG_TTL = 300
_YF_PERIOD = "3mo"      # 보유 행의 as_of 는 최근 1개월 안이다 (holdings-detail 의 period="1mo")
_FMP_LIMIT = 12


def _key(ticker: str) -> str:
    from backend.services import shared_cache
    # 시장을 키에 넣는다 (§2.1) — 티커로 정한다.
    return f"ex_div:v1:{shared_cache.ticker_market(ticker)}:{ticker}"


def eligible(ticker: str) -> bool:
    """배당락이라는 개념이 있는 종목인가 — 자기 캘린더를 가진 주식·ETF (지수·환율·암호화폐·선물 제외)."""
    from backend.services.market_calendar import uses_session_calendar
    t = str(ticker).upper().strip()
    return bool(t) and t != "CASH" and not t.startswith("^") and uses_session_calendar(t)


def _amount(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x > 0 else None


def _fetch_fmp(ticker: str, sym: str) -> Optional[dict]:
    from backend.services import fmp
    try:
        rows = fmp.dividends(sym, limit=_FMP_LIMIT)
    except fmp.FMPError as e:
        logger.warning("배당락일 조회 실패 (%s, FMP) — 배당락 표시를 비운다: %s", ticker, e)
        return None
    days: dict[str, float] = {}
    seen: list[date] = []
    for r in rows or []:
        try:
            d = date.fromisoformat(str(r.get("date", ""))[:10])
        except ValueError:
            continue
        seen.append(d)
        amt = _amount(r.get("dividend", r.get("adjDividend")))
        if amt is not None:
            days[d.isoformat()] = amt
    # limit 개만 받으므로 가장 오래된 행보다 앞은 목록이 덮지 못한다. 행이 하나도 없으면
    # (무배당 종목) 어느 날이든 '배당락 아님' 이다 — 성공한 응답의 빈 목록은 측정값이다.
    frm = min(seen).isoformat() if len(seen) >= _FMP_LIMIT else None
    return {"src": "fmp", "days": days, "from": frm,
            "fetched_at": datetime.now(timezone.utc).isoformat()}


def _fetch_yf(ticker: str) -> Optional[dict]:
    import yfinance as yf
    from backend.db.market_cache import _yf_sem
    try:
        with _yf_sem:
            h = yf.Ticker(ticker).history(period=_YF_PERIOD, auto_adjust=False, actions=True)
    except Exception as e:
        logger.warning("배당락일 조회 실패 (%s, yfinance) — 배당락 표시를 비운다: %s", ticker, e)
        return None
    if h is None or h.empty:
        logger.warning("배당락일 조회: 일봉이 비어 있다 (%s) — 배당락 표시를 비운다", ticker)
        return None
    if "Dividends" not in h.columns:
        logger.warning("배당락일 조회: Dividends 열이 없다 (%s) — 배당락 표시를 비운다", ticker)
        return None
    # 인덱스는 거래소 현지 시각이다 — .date() 가 그 거래소의 날짜다.
    idx = [ts.date() if hasattr(ts, "date") else ts for ts in h.index]
    days: dict[str, float] = {}
    for d, v in zip(idx, h["Dividends"].tolist()):
        amt = _amount(v)
        if amt is not None:
            days[d.isoformat()] = amt
    return {"src": "yf", "days": days, "from": min(idx).isoformat(),
            "fetched_at": datetime.now(timezone.utc).isoformat()}


def _fetch(ticker: str) -> Optional[dict]:
    from backend.services.price_source import route
    r = route(ticker)
    if r[0] == "fmp":
        return _fetch_fmp(ticker, r[1])
    return _fetch_yf(ticker)


def ex_dividend_entries(tickers: list[str]) -> dict[str, Optional[dict]]:
    """{티커: 배당락 이력 | None}. 대상이 아닌 티커는 빠진다. 공용 캐시를 거친다.

    블로킹 I/O 다 — `def` 엔드포인트(스레드풀)에서만 부른다 (§2.8).
    """
    from backend.services import shared_cache
    want = [t for t in dict.fromkeys(tickers) if eligible(t)]
    if not want:
        return {}
    fetches = {_key(t): (lambda t=t: _fetch(t)) for t in want}
    got = shared_cache.get_or_fetch_many(
        fetches, ttl=_TTL_FMP, neg_ttl=_NEG_TTL,
        ttl_of=lambda v: _TTL_YF if (v or {}).get("src") == "yf" else _TTL_FMP,
        label=lambda k: f"배당락일 {k.split(':', 3)[-1]}", max_workers=8)
    return {t: got.get(_key(t)) for t in want}


def _session_settled_at(ticker: str, day: date) -> datetime:
    """그 세션의 종가가 확정되는 시각 (시간대 포함) — 미국 정규장 마감 · 한국 16:00 KST."""
    from backend.services.market_calendar import (
        kr_settle_datetime, us_close_datetime, uses_kr_session_calendar,
    )
    if uses_kr_session_calendar(ticker):
        return kr_settle_datetime(day)
    return us_close_datetime(day)


def ex_dividend_on(entry: Optional[dict], ticker: str,
                   day: "date | str | None") -> tuple[Optional[bool], Optional[float]]:
    """(그 날이 배당락일인가, 주당 배당). 모르면 (None, None). 모듈 docstring 의 판정표."""
    if entry is None or day is None:
        return None, None
    try:
        if isinstance(day, datetime):
            day = day.date()
        elif isinstance(day, str):
            day = date.fromisoformat(day[:10])
        days = entry.get("days") or {}
        amt = days.get(day.isoformat())
        if amt is not None:
            return True, float(amt)
        frm = entry.get("from")
        if frm and day < date.fromisoformat(str(frm)[:10]):
            return None, None                   # 받은 이력이 그 날을 덮지 못한다
        src = entry.get("src")
        if src == "fmp":
            return False, None                  # 선언된 배당까지 담긴 목록에 없다
        if src == "yf":
            # yfinance 는 지난 배당만 준다 — 그 세션이 확정된 뒤에 받은 이력이어야 '없음' 이 측정값이다.
            fetched = datetime.fromisoformat(str(entry.get("fetched_at")))
            if fetched.tzinfo is None:
                return None, None
            return (False, None) if fetched >= _session_settled_at(ticker, day) else (None, None)
    except Exception:
        logger.warning("배당락 판정 실패 (%s, %s) — 표시를 비운다", ticker, day, exc_info=True)
        return None, None
    return None, None
