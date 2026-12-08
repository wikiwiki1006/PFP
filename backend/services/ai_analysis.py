"""
services/ai_analysis.py
────────────────────────
시장 지표 수집: yfinance + FRED (신뢰성 있는 실제 수치)
뉴스·서사 수집: Perplexity sonar (최신 뉴스·전문가 코멘트)
단순 분류·사실 나열: Claude Haiku (에이전트 1·2·4·5)
심층 분석·종합 판단: Claude Sonnet (에이전트 3·6·7·8·9)
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import anthropic
import requests
from dotenv import load_dotenv

from backend.services.job_store import JobCancelled

load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger(__name__)

ANTHROPIC_API_KEY  = os.getenv("ANTHROPIC_API_KEY", "")
CONTEXT_CHAR_LIMIT   = 3200   # 20% 절감
PHASE2_CONTEXT_LIMIT = 8000   # 20% 절감

# AI PICK(services/scenario_picks — 매주 공용 리포트)의 항목. **바꾸지 않는다** —
# tests/test_scenario_direct_objective.py 가 프롬프트·항목을 해시로 고정한다.
ANALYSIS_MODES = {
    "fast":     [1, 6, 9],
    "standard": [1, 3, 6, 8, 9],
    "full":     [1, 2, 3, 4, 5, 6, 7, 8, 9],
}

# 시나리오 에이전트 구성 두 갈래 (운영자 결정 2026-12-08 — 투자자문업 위험 제거).
#   VARIANT_PICK   AI PICK. 모든 사용자에게 같은 공용 리포트. 위 ANALYSIS_MODES · `_build_agents`.
#   VARIANT_DIRECT 직접 시나리오(이용자가 사건 문장을 써서 실행). **산업·요인 설명만** —
#                  투자 전략(6)·종목별 영향(8)·최종 판정(9)이 없고, 종목 입력을 받지 않으며,
#                  리스크는 헤지·매매 조언 없는 '위험 요인 설명'(7)이다. `_build_direct_agents`.
VARIANT_PICK = "pick"
VARIANT_DIRECT = "direct"

# 직접 시나리오의 항목. 전부 id ≤ 7 이라 Phase 1(병렬)에서 끝난다.
DIRECT_ANALYSIS_MODES = {
    "fast":     [1, 3, 4],
    "standard": [1, 2, 3, 4, 7],
    "full":     [1, 2, 3, 4, 5, 7],
}

MODEL_OPTIONS = {
    "sonnet": "claude-sonnet-4-6",
    "haiku":  "claude-haiku-4-5-20251001",
}

# 에이전트별 기본 모델 티어
# "haiku": 단순 분류·사실 나열 / "sonnet": 심층 분석·전략·종합
# user가 "haiku"를 선택하면 전체 haiku로 오버라이드됨
_AGENT_MODEL_TIER: dict[int, str] = {
    1: "haiku",   # 이벤트 분석 — 사실 정리
    2: "haiku",   # 역사적 유사 사례 — 단순 검색
    3: "sonnet",  # 시장 반응 전망 — 복합 예측
    4: "haiku",   # 섹터 영향 분석 — 분류 작업
    5: "haiku",   # 현재 vs 과거 비교 — 단순 비교
    6: "sonnet",  # 투자 전략 — 핵심 전략 판단
    7: "sonnet",  # 리스크 관리(AI PICK) · 리스크 요인(직접 시나리오) — 시나리오 분석
    8: "sonnet",  # 종목별 영향 — 입력 종목의 펀더멘털 영향
    9: "sonnet",  # 최종 판정 — 종합 결론
}


def _today() -> str:
    """오늘 날짜. **호출할 때마다** 계산한다.

    예전에는 모듈 상수였다. 서버가 뜬 시각에 한 번 정해지므로, Cloud Run
    인스턴스가 자정을 넘겨 살아 있으면 그 뒤로 만드는 모든 리포트가 **기동일**
    로 날짜를 박는다. 브리프 제목이 어제 날짜로 나가고, 같은 값이 Perplexity
    검색 프롬프트의 "Today:" 로도 들어가 엉뚱한 날의 뉴스를 모은다.
    """
    return datetime.now().strftime("%Y년 %m월 %d일")


# ── yfinance + FRED: 시장 지표 수집 ──────────────────────────────────────────

def build_macro_block(market: str) -> str:
    """그 시장의 거시지표를 프롬프트에 넣을 블록으로 만든다.

    한 곳에만 둔다. 이전에는 시장 분기가 `gather_yfinance_market_data` 에만
    있고 `/daily-brief` 경로에는 없어서, 한국 브리프가 연준 금리와 미 국채
    스프레드를 근거로 쓰였다 — 통화 포맷이 두 곳에 갈라져 한쪽만 고쳐졌던
    것과 같은 형태다.

    값이 없는 항목은 수치로 넣지 않는다. 'N/A' 를 넣으면 모델이 그걸 수치처럼
    인용한다 (`korea_macro.format_for_prompt` 와 같은 이유). 대신 **무엇이
    없는지는 적는다** — 이름 없이 빼면 모델은 그 지표를 물어보지 않은 것과
    구별하지 못하고 사전지식으로 메운다.

    **빈 문자열을 돌려주지 않는다.** 돌려주면 매크로 섹션이 프롬프트에서 통째로
    사라지는데, 생략은 모델에게 '데이터 없음' 이 아니라 지시가 아예 없는 것이라
    빈 자리를 기억으로 채운다 (§1.3·C2). 호출자가 각자 보완하게 두면 한쪽만
    보완한다 — 실제로 `gather_yfinance_market_data` 는 조용히 건너뛰고
    `generate_daily_brief` 는 실패 줄을 넣고 있었다.
    """
    from backend.services.markets import normalize

    is_kr = normalize(market) == "KR"
    title = "[한국 거시지표]" if is_kr else "[US macro indicators]"

    def _failed(why: str) -> str:
        note = (f"  (수집 실패 — {why}. 거시지표 수치를 인용하거나 추정하지 마세요.)"
                if is_kr else
                f"  (unavailable — {why}. Do not cite or infer macro figures.)")
        return f"{title}\n{note}"

    try:
        if is_kr:
            from backend.services.korea_macro import get_korea_macro, format_for_prompt
            block = format_for_prompt(get_korea_macro(ttl=3600))
            if not block.strip():
                logger.warning("한국 거시지표를 하나도 받지 못했다")
                return _failed("한국은행 지표를 하나도 받지 못했습니다")
            # 이 블록의 값(기준금리·국고채·물가)에는 전일 대비 등락이 없다. 같은
            # 프롬프트의 시장 지표 블록에는 미국 10년물의 등락이 있어서, 모델이 그 등락을
            # 국고채에 붙였다 — "국고채 10년물 3.857% (전일 -2.38%)" (Q-23, 2026-11-22 PDF).
            # 등락이 없다는 사실을 블록 안에 적는다.
            return (block.rstrip() + "\n  (위 한국 지표는 최신 발표·고시 수준값이며 전일 대비 "
                    "등락은 제공되지 않습니다 — 등락률을 붙이지 말고, 다른 줄(해외 참고 지표)의 "
                    "등락을 한국 지표에 옮기지 마세요.)")

        from backend.services.market_data import get_fred_macro
        fred = get_fred_macro(ttl=3600)
        # 폴백은 FRED 를 못 읽었을 때 쓰는 하드코딩 값이다. 실제 관측치인 척
        # 프롬프트에 넣지 않는다.
        if fred.get("source") == "fallback":
            logger.warning("FRED 거시지표 폴백 — 실측값 없이 진행")
            return _failed("FRED lookup failed")

        rows = [
            ("Fed funds",               fred.get("fed_rate"),        "%",  "{:.2f}"),
            ("Unemployment",            fred.get("unemployment"),    "%",  "{:.1f}"),
            ("CPI YoY",                 fred.get("cpi"),             "%",  "{:.1f}"),
            ("GDP growth (latest qtr)", fred.get("gdp"),             "%",  "{:.1f}"),
            ("10Y-2Y spread",           fred.get("t10y2y"),          "pp", "{:+.3f}"),
            ("HY spread",               fred.get("bamlh0a0hym2"),    "bp", "{:.0f}"),
        ]
        lines = [f"  {label}: {fmt.format(value)}{unit}"
                 for label, value, unit, fmt in rows if value is not None]
        if not lines:
            logger.warning("FRED 거시지표를 하나도 받지 못했다")
            return _failed("no FRED figures came back")

        block = f"{title}\n" + "\n".join(lines)
        # 일부만 받았으면 그 사실을 적는다. 행을 조용히 빼면 모델은 '못 받은
        # 지표' 와 '애초에 안 넣은 지표' 를 구별하지 못해 기억으로 메운다.
        #
        # 빠진 지표의 **이름은 적지 않는다.** 이름만 적힌 줄이 값처럼 읽힐 여지를
        # 두지 않으려는 것이고(B2), 모델에게 필요한 지시는 "여기 있는 것만
        # 인용하라" 라서 이름이 없어도 성립한다.
        #
        # 생산자의 `missing` 을 믿지 않고 행 값에서 직접 본다 — 한때 부분 폴백이
        # `source: "FRED"` 로 나가 위 가드를 통과했다.
        if any(value is None for _, value, *_ in rows):
            logger.warning("FRED 거시지표 일부 없음 (market=%s)", market)
            block += ("\n  (some indicators were unavailable and are omitted;"
                      " cite only what is listed above, do not infer the rest.)")
        return block
    except Exception:
        logger.warning("거시지표 수집 실패 (market=%s)", market, exc_info=True)
        return _failed("한국은행 지표 조회가 오류로 끝났습니다" if is_kr
                       else "collection raised")


def _vol_label(market: str) -> str:
    """그 시장의 변동성 지수 이름 — US 'VIX' · KR 'VKOSPI'.

    이름을 프롬프트에 박지 않고 시장 정의(`MarketSpec.volatility_index`)에서
    읽는다. 예전에는 프롬프트마다 'VIX' 가 적혀 있어서, 한국 포트폴리오에
    VKOSPI 값(2026-09-17 43.02)이 들어오면 모델에게는 'VIX 지수: 43.0' 으로
    나간다 — 같은 날 미국 VIX 는 15.66 이었다.
    """
    from backend.services.markets import get_market
    return get_market(market).volatility_index["label"]


def _volatility_row(market: str) -> str:
    """시장 지표 블록에 넣을 그 시장 변동성 지수 한 줄.

    가격 표(DB 캐시·yfinance)로는 못 받는 지수에만 쓴다 — VKOSPI 는 야후에
    없다. 미국 VIX 는 가격 표에 이미 있어서 부르지 않는다.

    **못 읽었으면 못 읽었다고 적는다.** 줄을 빼면 한국 블록에 남는 변동성
    지표는 참고용 미국 VIX 뿐이라, '시장 변동성' 을 묻는 에이전트에게 쓸 수
    있는 근거가 그것밖에 없다 — 이 줄을 넣은 이유가 그 대체를 막는 것이다.
    """
    label = _vol_label(market)
    try:
        from backend.services.market_data import volatility_index
        vi = volatility_index(market)
    except Exception:
        # `volatility_index` 는 자기 실패를 value=None 으로 돌려준다. 여기로
        # 오는 것은 그 바깥(임포트·시장 정의)이 깨진 경우다.
        logger.warning("변동성 지수 조회가 예외로 끝났다 (market=%s)", market,
                       exc_info=True)
        vi = {}

    value = vi.get("value")
    if value is None:
        return f"  {label}: 조회 실패 — {label} 수준·등락을 인용하거나 추정하지 마세요"
    chg = vi.get("change_pct")
    # 출처가 가격 표와 달라서 기준일이 같다는 보장이 없다. 날짜를 붙여 둔다.
    when = f", {str(vi['as_of'])[:10]} 기준" if vi.get("as_of") else ""
    move = f"{chg:+.2f}% d/d" if chg is not None else "d/d 불명 — 전일 값 없음"
    return f"  {label}: {value:.2f} ({move}{when})"


# 가격 표 안에서 '그 시장 변동성 지수 줄' 이 들어갈 자리. 가격 조회 대상이 아니다.
_VOL_ROW = "__volatility_index__"
# 한국 블록에서 해외 참고 지표 앞에 머리줄이 들어갈 자리 (가격 조회 대상 아님).
_REF_HEAD = "__reference_head__"
# 값이 금리(%)인 티커 — 등락을 상대 %가 아니라 bp 로 적는다.
_RATE_TICKERS = {"^TNX", "^IRX"}

# 상단 시세 띠(`/api/market/snapshot`)와 **같은 인자**로 실시간 시세를 읽는다 — 같은
# market_snapshot 행을 읽으므로 같은 시각에는 같은 값이 나간다 (ISSUES Q-4).
_LIVE_MAX_AGE_SEC = 60
_LIVE_INTERVAL = "5m"
# 이보다 오래된 실시간 값은 '지금 값' 으로 쓰지 않는다. 출처 재조회가 실패하면
# get_quotes 는 묵은 캐시를 그대로 돌려준다 — 그걸 실시간이라고 적으면 거짓이다.
# (routers/market 의 스냅샷 신선도 한계와 같은 15분.) 장이 닫혀 값이 움직일 수 없는
# 티커는 마지막 종가 확정 뒤에 기록된 값이면 나이와 무관하게 현재 값이다.
_LIVE_ACCEPT_AGE_SEC = 15 * 60


def _pos_float(v) -> "float | None":
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) and f > 0 else None


def _closed_and_current(ticker: str, quote: dict) -> bool:
    """장이 닫혀 값이 움직일 수 없고, 캐시 값이 마지막 종가 확정 뒤에 기록됐는가."""
    try:
        from backend.services.market_calendar import price_can_move
        from backend.services.live_quotes import _predates_last_close
        return (not price_can_move(ticker)) and not _predates_last_close(ticker, quote)
    except Exception:
        # 판단을 못 하면 실시간으로 인정하지 않는다 — 일봉 종가로 내려가고 그렇게 적힌다.
        logger.warning("실시간 시세 신선도 판단 실패 (%s) — 일봉 종가로 대체", ticker,
                       exc_info=True)
        return False


def _live_market_quotes(tickers: list[str]) -> dict[str, dict]:
    """시나리오 입력용 실시간 시세 — 상단 시세 띠와 같은 출처 (`live_quotes`, 60초 캐시).

    반환 {ticker: {"price", "prev", "pct", "at"(UTC datetime), "as_of"}}. `pct` 는 띠가 그리는
    `change_1d_pct` 그대로다 (직전 거래일 종가 대비). 못 받았거나 묵은 티커는 빠진다 —
    호출자가 일봉 종가로 메우고 **그렇게 적는다**. `as_of` 는 일별 관측값(국채 금리)의
    관측일('YYYY-MM-DD'), 실시간 틱이면 None — 그 줄은 시각이 아니라 날짜로 적는다.

    예전 시나리오 입력은 일봉 DB 의 마지막 두 관측치였다. 장중이면 어제 종가이고, 24시간
    자산은 주말 행을 지운 탓에 기준일까지 어긋나, 같은 시각 상단 띠와 BTC 가 $58,883
    −4.88% 대 약 $60.7k +1.1%, WTI 가 +0.24% 대 +2.13% 로 달랐다 (ISSUES Q-4).
    """
    from datetime import datetime, timedelta, timezone
    want = list(dict.fromkeys(tickers))
    if not want:
        return {}
    # 띠에 있는 티커는 **띠와 똑같은 목록**으로 묻는다. yfinance 일괄 다운로드는 묶음의
    # 시간대로 날짜 경계를 정해서, 같은 CL=F 라도 묶음에 한국 지수가 있으면 KST, 없으면
    # ET 기준 '전일' 이 된다 (2026-11-27 실측: +1.17% 대 +4.57%). 다른 묶음으로 다시 받으면
    # 다른 기준의 값이 공용 캐시(market_snapshot)에 덮여 띠까지 흔들린다.
    try:
        from backend.services.market_data import SNAPSHOT_TICKERS
        marquee = list(SNAPSHOT_TICKERS)
    except Exception:
        logger.warning("상단 띠 티커 목록을 못 읽었다 — 한 묶음으로 묻는다", exc_info=True)
        marquee = []
    groups = []
    if any(t in marquee for t in want):
        groups.append(marquee)
    rest = [t for t in want if t not in marquee]
    if rest:
        groups.append(rest)

    raw: dict = {}
    for group in groups:
        try:
            from backend.services.live_quotes import get_quotes
            raw.update(get_quotes(group, max_age=_LIVE_MAX_AGE_SEC,
                                  backfill=False, interval=_LIVE_INTERVAL) or {})
        except Exception:
            logger.warning("시장 지표 실시간 시세 조회 실패 — 일봉 종가로 진행 (%d종목)",
                           len(group), exc_info=True)
    raw = {t: raw[t] for t in want if t in raw}

    now = datetime.now(timezone.utc)
    out: dict[str, dict] = {}
    stale: list[str] = []
    for t, q in (raw or {}).items():
        if not isinstance(q, dict):
            continue
        px = _pos_float(q.get("price"))
        if px is None:
            continue
        try:
            age = float(q.get("age_sec"))
        except (TypeError, ValueError):
            stale.append(t)
            continue
        if age > _LIVE_ACCEPT_AGE_SEC and not _closed_and_current(t, q):
            stale.append(t)
            continue
        prev = _pos_float(q.get("prev_close"))
        try:
            pct = float(q.get("change_1d_pct"))
            if pct != pct:
                pct = None
        except (TypeError, ValueError):
            pct = None
        if pct is None and prev:
            pct = (px / prev - 1) * 100
        if prev is None and pct is not None and pct > -100:
            prev = px / (1 + pct / 100)
        # 일별 관측값(국채 금리 — FMP treasury-rates)은 받은 시각이 아니라 **관측일**이 기준이다.
        # age_sec 0 만 보고 '오늘 HH:MM 실시간' 으로 적었다 (live_quotes._poll_treasury).
        as_of = str(q.get("as_of") or "")[:10] or None
        out[t] = {"price": px, "prev": prev, "pct": pct,
                  "at": now - timedelta(seconds=max(age, 0.0)), "as_of": as_of}
    if stale:
        logger.warning("실시간 시세가 묵어 일봉 종가로 대체: %s", stale[:10])
    return out


def _weekday_rows_only(ticker: str, s):
    """일봉 시리즈에서 주말 행을 뺀다 — **주말에 거래가 없는 티커만.**

    평일 세션 캘린더(`market_data.session_calendar_of` 가 'US'·'KR'·None)인 티커와 환율·
    선물(주말 휴장)은 주말 행이 ffill·NaN 행이라 빼야 '0% 변동' 이 안 생긴다. 암호화폐는
    주말에도 거래한다 — 예전에는 모든 티커의 주말 행을 지워 일요일에 BTC 가 목→금
    등락으로 'd/d' 에 실렸다.
    """
    try:
        from backend.services.market_data import session_calendar_of
        cal = session_calendar_of(ticker)
    except Exception:
        logger.warning("세션 캘린더 판정 실패 (%s) — 주말 행을 뺀다", ticker, exc_info=True)
        cal = None
    t = str(ticker).upper().strip()
    if cal == "24H" and not t.endswith(("=X", "=F")):
        return s                     # 암호화폐 — 매일 거래한다
    return s[s.index.dayofweek < 5]


def _fmt_live_as_of(at, market: str) -> str:
    """실시간 시세 기준 시각을 그 시장 시간대로. 시간대를 못 구하면 UTC."""
    from backend.services.market_calendar import ET, KST
    from backend.services.markets import normalize as _nz
    tz, label = (KST, "KST") if _nz(market) == "KR" else (ET, "ET")
    if tz is None:
        return at.strftime("%Y-%m-%d %H:%M UTC")
    return at.astimezone(tz).strftime(f"%Y-%m-%d %H:%M {label}")


# 환율 줄의 방향 풀이. 'USD/KRW −0.47%' 는 달러당 원이 줄었다 = **원화 강세** 인데, 한 매크로
# 시나리오 결과가 같은 움직임을 '원화 약세' 와 '소폭 강세' 로 함께 적었다 (QA 2026-11-30).
# 숫자만 주면 모델이 부호를 통화 쪽으로 뒤집어 읽는다 — 방향을 말로 붙인다. 표시 자리수
# (소수 둘째)에서 0 이면 붙이지 않는다 (보합).
_FX_QUOTE_CCY = {"USDKRW=X": ("원/달러", "원화"), "USDJPY=X": ("엔/달러", "엔화")}


def _fx_direction_hint(ticker: str, pct) -> list[str]:
    spec = _FX_QUOTE_CCY.get(str(ticker).upper())
    if spec is None or pct is None:
        return []
    try:
        r = round(float(pct), 2)
    except (TypeError, ValueError):
        return []
    if r != r or r == 0:
        return []
    pair, ccy = spec
    if r < 0:
        return [f"    → {pair} 하락 = {ccy} 강세 · 달러 약세 ('{ccy} 약세' 로 쓰지 말 것)"]
    return [f"    → {pair} 상승 = {ccy} 약세 · 달러 강세 ('{ccy} 강세' 로 쓰지 말 것)"]


def gather_yfinance_market_data(market: str = "US") -> str:
    """시장 지표 수집. 실시간 시세(상단 시세 띠와 같은 출처) 우선, 못 받은 티커만
    일봉 종가(DB 캐시 → 핵심 지수 누락 시 직접 다운로드)로 메우고 그렇게 표시한다.
    배경 스레드에서 실행되므로 블로킹 다운로드 가능."""
    try:
        import pandas as pd

        PRICE_TICKERS: list[tuple[str, str, str, str]] = [
            ("^GSPC",    "S&P 500",          ",.0f",  ""),
            ("^DJI",     "Dow Jones",        ",.0f",  ""),
            ("^IXIC",    "Nasdaq",            ",.0f",  ""),
            ("^RUT",     "Russell 2000",      ",.0f",  ""),
            ("^KS11",    "KOSPI",             ",.0f",  ""),
            ("^N225",    "Nikkei 225",        ",.0f",  ""),
            ("^VIX",     "VIX",              ".2f",   ""),
            ("^TNX",     "미국 10년물 금리",   ".3f",   "%"),
            ("^IRX",     "미국 3개월물 금리",  ".3f",   "%"),
            ("DX-Y.NYB", "DXY",              ".2f",   ""),
            ("USDKRW=X", "USD/KRW",           ",.0f",  "원"),
            ("USDJPY=X", "USD/JPY",           ".2f",   "엔"),
            ("CL=F",     "WTI Crude",        ".2f",   "$/bbl"),
            ("GC=F",     "금(Gold)",          ",.0f",  "$/oz"),
            ("BTC-USD",  "Bitcoin",           ",.0f",  "$"),
        ]
        SECTOR_TICKERS: list[tuple[str, str]] = [
            ("XLK", "기술(XLK)"),
            ("XLF", "금융(XLF)"),
            ("XLE", "에너지(XLE)"),
            ("XLV", "헬스케어(XLV)"),
            ("XLI", "산업재(XLI)"),
            ("XLU", "유틸리티(XLU)"),
        ]

        # 시장에 맞게 재구성한다.
        #
        # 프롬프트로 "한국 관점에서 쓰라"고 해도, 건네주는 데이터가 S&P500 을
        # 맨 위에 두고 섹터가 전부 미국 ETF 면 모델은 그 숫자를 근거로 답한다.
        # 실제로 한국 시나리오 결과에 KOSPI 는 0회, S&P·NVDA 만 나왔다.
        # 근거 데이터부터 그 시장 것으로 바꿔야 한다.
        from backend.services.markets import (get_market as _gm, normalize as _nz,
                                              sector_label as _sector_label)
        if _nz(market) == "KR":
            _spec = _gm("KR")
            _kr_first = [
                ("^KS11",    "KOSPI",            ",.0f", ""),
                ("^KQ11",    "KOSDAQ",           ",.2f", ""),
                ("USDKRW=X", "원/달러 환율",       ",.0f", "원"),
                ("^KS200",   "KOSPI200",         ",.2f", ""),
            ]
            # 해외 지표는 참고용으로 뒤에 남긴다 — 한국 증시는 미국장·환율에
            # 크게 연동되므로 아예 빼면 인과를 설명할 수 없다.
            _kept = {"^GSPC", "^IXIC", "^VIX", "^TNX", "CL=F", "USDJPY=X"}
            # 한국 시장의 변동성은 VKOSPI 다. 한국 지수 바로 뒤에 두고, 참고용
            # VIX 에는 '미국' 을 붙인다. 예전 한국 블록은 변동성 지표가 'VIX'
            # 하나뿐이었는데 에이전트 3 은 "시장 변동성(VIX)" 을 물었다.
            # 해외 줄 앞에 머리를 단다. 한국 매크로 PDF 가 "국고채 10년물 3.857% (전일
            # -2.38%)" 라고 썼는데 −2.38% 는 같은 블록의 미국 10년물 등락이었다 — 국고채
            # (ECOS)에는 등락이 없고 바로 옆 줄에만 있으니 모델이 그걸 붙였다 (Q-23).
            PRICE_TICKERS = (
                _kr_first
                + [(_VOL_ROW, "", "", "")]
                + [(_REF_HEAD, "", "", "")]
                + [(t, "미국 VIX" if t == "^VIX" else name, fmt, unit)
                   for t, name, fmt, unit in PRICE_TICKERS if t in _kept]
            )
            # 그 시장이 정의한 섹터를 **전부** 넣는다. 예전에는 `[:6]` 으로
            # 잘라서 에너지화학·철강·IT하드웨어가 빠졌는데, 한국 증시에서
            # 작은 섹터가 아니다. 더 나쁜 건 아래 '미수집' 알림이 그 셋을
            # 못 잡는다는 것이다 — 요청조차 안 했으니 실패한 적도 없고,
            # 짧아진 목록이 전부인 것처럼 보인다.
            #
            # 이름은 `sector_label` 로 한글화한다. `ENERGY_CHEM` 같은 내부 키가
            # 한국어 리포트에 그대로 실리면 모델이 뭘로 옮길지 모른다.
            SECTOR_TICKERS = [(etf, f"{_sector_label(label)}({etf})")
                              for label, etf in _spec.sector_etfs]
        all_price_tickers  = [t for t, *_ in PRICE_TICKERS if t not in (_VOL_ROW, _REF_HEAD)]
        all_sector_tickers = [t for t, _ in SECTOR_TICKERS]
        all_tickers = all_price_tickers + all_sector_tickers

        lines = [f"[Current market data] as of {_today()}"]
        cur_price:  dict[str, float] = {}
        prev_price: dict[str, float] = {}
        data_source = ""
        # 일봉 종가로 메운 티커 → 그 종가의 날짜. 실시간과 섞이면 줄마다 적는다.
        close_day: dict[str, str] = {}

        # 0) 실시간 시세 — 상단 시세 띠와 같은 출처·같은 기준(직전 거래일 종가 대비).
        #    못 받은 티커만 아래 일봉 종가로 메운다 (Q-4).
        live = _live_market_quotes(all_tickers)
        for t, q in live.items():
            cur_price[t] = q["price"]
            if q["prev"] is not None:
                prev_price[t] = q["prev"]

        # 1) DB 캐시 시도
        try:
            from backend.db import is_available
            from backend.db.market_cache import get_prices_from_db
            from backend.services.market_data import ALWAYS_FETCH
            if is_available():
                # `fill=False`. ffill 된 프레임의 마지막 두 행을 빼면, 종가가
                # 확정되지 않은 날은 전일 값이 복제돼 있어 **모든 지수가 정확히
                # +0.00% d/d** 가 된다. 실측으로 장중에 KOSPI·KOSDAQ·S&P·VIX·
                # 원달러가 전부 보합으로 프롬프트에 실렸다 — /daily-brief 에서
                # 고친 것과 같은 결함이다 (§1.3a·§1.6).
                # 필요한 티커를 전부 묻는다. 예전에는 `ALWAYS_FETCH` 만 물었는데
                # 거기에는 US 섹터 ETF 일부와 **한국 섹터 ETF 가 하나도 없다.**
                # 그래서 한국 시나리오는 섹터 데이터를 한 번도 받지 못했고,
                # 아래 ②(yfinance 직접)는 핵심 지수가 있으면 안 돌아 보완도
                # 안 됐다. DB 에 없는 티커는 그냥 빠지므로 더 물어서 손해는 없다.
                df_cache = get_prices_from_db(all_tickers, "5d", fill=False)
                if df_cache is not None and not df_cache.empty:
                    # 티커마다 **실제 관측치** 마지막 둘을 고른다. 프레임의 행
                    # 위치로 고르면 24/7 자산 하나가 인덱스를 오늘까지 끌어와
                    # 주식 티커의 '마지막 행' 이 빈 칸이 된다.
                    for t in all_tickers:
                        if t in live or t not in df_cache.columns:
                            continue
                        s = _weekday_rows_only(t, df_cache[t]).dropna()
                        if len(s) >= 1:
                            cur_price[t] = float(s.iloc[-1])
                            close_day[t] = str(s.index[-1])[:10]
                        if len(s) >= 2:
                            prev_price[t] = float(s.iloc[-2])
                    if close_day:
                        data_source = "DB 캐시"
        except Exception:
            # ①: 아래 ②(yfinance 직접)가 이어받고, 둘 다 실패하면 프롬프트에
            # "(market price data unavailable …)" 이 적힌다. 그래서 계속 가되
            # 조용히 가지는 않는다 — 캐시가 상시 죽어 있어도 ②가 매번 받아내면
            # 지표는 나오고 비용과 지연만 늘어난다. 그 상태가 로그에 안 남는다.
            logger.warning("시장 지표 DB 캐시 조회 실패 — 직접 조회로 진행",
                           exc_info=True)

        # 2) 직접 다운로드 (핵심 지수 누락 시). 출처는 티커마다 price_source 가
        #    고른다 — 미국 지수·ETF·환율·금·BTC 는 FMP, 한국·WTI·DXY 등은 yfinance.
        #    DB 를 거치지 않는다 (①이 DB 였고, 여기는 그게 실패했을 때다).
        core_ok = all(t in cur_price for t in ("^GSPC", "^IXIC", "^KS11"))
        if not core_ok:
            try:
                from backend.services.price_source import download_close
                closes = download_close(all_tickers, "5d")
                if closes is not None and not closes.empty:
                    if not closes.empty:
                        # ①과 같은 이유로 티커별 실제 관측치에서 고른다. 행
                        # 위치로 고르면 한 자산이 오늘 행을 만들었을 때 나머지
                        # 티커의 '오늘' 이 빈 칸이라 전일 값과 짝이 어긋난다.
                        for t in all_tickers:
                            if t in live or t not in closes.columns:
                                continue
                            s = _weekday_rows_only(t, closes[t]).dropna()
                            if len(s) >= 1:
                                cur_price[t] = float(s.iloc[-1])
                                close_day[t] = str(s.index[-1])[:10]
                            if len(s) >= 2:
                                prev_price[t] = float(s.iloc[-2])
                        if close_day:
                            data_source = "직접 조회"
                        missing_direct = [t for t in all_tickers if t not in closes.columns]
                        if missing_direct:
                            logger.warning("시장 지표 직접 조회에서 %d종목을 못 받았다: %s",
                                           len(missing_direct), missing_direct[:10])
                else:
                    logger.warning("시장 지표 직접 조회가 빈 프레임을 돌려줬다 (%d종목)",
                                   len(all_tickers))
            except Exception:
                # ②까지 실패하면 아래 `if not cur_price:` 가 프롬프트에 못 받았다고
                # 적는다. 모델에게는 그걸로 충분하지만 원인은 여기에만 있다.
                logger.warning("시장 지표 직접 조회 실패", exc_info=True)

        if not cur_price:
            lines.append("  (market price data unavailable — network error or DB not ready)")
        else:
            # 출처를 적는다. 실시간과 일봉 종가가 섞이면 줄마다 어느 쪽인지 적는다 —
            # 장중에 한 줄은 지금 값, 옆 줄은 어제 종가인데 표시가 없으면 모델은 둘을
            # 같은 시각의 값으로 읽는다 (§2.3).
            # 일별 관측값(국채 금리)은 시세 캐시에서 왔어도 틱이 아니다 — 기준 시각 계산에서
            # 빼고 그 줄에 관측일을 적는다. 예전에는 받은 시각(age 0)이 그대로 'HH:MM 기준' 이
            # 돼, 전 거래일 관측치가 지금 값처럼 실렸다.
            live_used = [t for t in all_tickers if t in live and not live[t].get("as_of")]
            obs_used = [t for t in all_tickers if t in live and live[t].get("as_of")]
            daily_used = [t for t in all_tickers if t in close_day]
            mixed = bool(live_used) and bool(daily_used)
            if live_used:
                oldest = min(live[t]["at"] for t in live_used)
                src = (f"실시간 시세 — 상단 시세 띠와 같은 출처, {_fmt_live_as_of(oldest, market)} 기준"
                       " (장중 값은 확정 종가가 아님). 등락은 직전 거래일 종가 대비")
                if daily_used:
                    src += (f"; 실시간 시세를 못 받은 {len(daily_used)}종목은 일봉 종가({data_source})"
                            " — 그 줄에 [일봉 종가 날짜] 표시")
                if obs_used:
                    src += (f"; 일별로만 나오는 {len(obs_used)}종목(금리 등)은 그 관측일 값"
                            " — 그 줄에 [일별 관측 날짜] 표시, 실시간 아님")
            elif obs_used and not daily_used:
                days = sorted({live[t]["as_of"] for t in obs_used})
                rng = days[0] if len(days) == 1 else f"{days[0]}~{days[-1]}"
                src = (f"일별 관측값 — 관측일 {rng}. 실시간 시세를 받지 못해 장중이면 오늘 움직임이"
                       " 빠져 있음. 등락은 그 관측일의 직전 관측일 대비")
            else:
                days = sorted(set(close_day.values()))
                rng = "" if not days else (days[0] if len(days) == 1 else f"{days[0]}~{days[-1]}")
                src = (f"일봉 종가 — {data_source}, 종가일 {rng}. 실시간 시세를 받지 못해 장중이면 "
                       "오늘 움직임이 빠져 있음. 등락은 그 종가의 직전 거래일 대비")
            lines.append(f"  (source: {src})")
            lines.append("")
            lines.append("  [Indices & assets]")
            for t, name, fmt, unit in PRICE_TICKERS:
                if t == _VOL_ROW:
                    lines.append(_volatility_row(market))
                    continue
                if t == _REF_HEAD:
                    lines.append("  [해외 참고 지표 — 한국 지표가 아님. 아래 등락을 한국 금리·지수에 옮기지 말 것]")
                    continue
                c = cur_price.get(t)
                p = prev_price.get(t)
                if c is None:
                    continue
                lq = live.get(t)
                tag = f" [일봉 종가 {close_day[t]} — 실시간 없음]" if mixed and t in close_day else ""
                if lq is not None and lq.get("as_of"):
                    tag = f" [일별 관측 {lq['as_of']} — 실시간 아님]"
                # 전일가가 없으면 등락을 쓰지 않는다. '+0.00% d/d' 는 모델에게
                # '보합' 이지 '모름' 이 아니다 — 그 지수가 안 움직였다는 근거로
                # 답을 쓰게 된다 (§1.3a).
                try:
                    if p and t in _RATE_TICKERS:
                        # 금리는 bp 로 적는다. 금리 수준의 '%' 옆에 상대 등락 '%' 를 붙이면
                        # (4.92% → −2.38%) 금리가 2.38%p 내린 것처럼 읽힌다 — 실제로는 −12bp.
                        lines.append(f"  {name}: {c:{fmt}}{unit} (전일 대비 {(c - p) * 100:+.1f}bp){tag}")
                    elif lq is not None and lq["pct"] is not None:
                        # 실시간은 띠가 그리는 등락 그대로 (같은 값이 같은 시각에 나가야 한다).
                        lines.append(f"  {name}: {c:{fmt}}{unit} ({lq['pct']:+.2f}% d/d){tag}")
                        lines += _fx_direction_hint(t, lq["pct"])
                    elif lq is None and p:
                        chg = (c / p - 1) * 100
                        lines.append(f"  {name}: {c:{fmt}}{unit} ({chg:+.2f}% d/d){tag}")
                        lines += _fx_direction_hint(t, chg)
                    else:
                        lines.append(f"  {name}: {c:{fmt}}{unit} (d/d 불명 — 전일 종가 없음){tag}")
                except Exception:
                    lines.append(f"  {name}: {c:{fmt}}{unit}{tag}")

            lines.append("")
            lines.append("  [Sector ETF 1d change]")
            # 못 구한 섹터는 **이름을 모아 적는다.** 그냥 빼면 모델은 짧아진
            # 목록을 전부로 읽고 "이 섹터들만 움직였다" 를 쓴다. 어느 섹터가
            # 빠졌는지 모르면 그게 조회 실패인지 원래 없는 섹터인지도 모른다.
            missing_sectors: list[str] = []
            for t, name in SECTOR_TICKERS:
                c = cur_price.get(t)
                p = prev_price.get(t)
                lq = live.get(t)
                if lq is not None:
                    if lq["pct"] is None:
                        missing_sectors.append(name)
                    else:
                        lines.append(f"  {name}: {lq['pct']:+.2f}%")
                    continue
                if c is None or p is None:
                    missing_sectors.append(name)
                    continue
                try:
                    chg = (c / p - 1) * 100
                    tag = f" [일봉 종가 {close_day[t]} — 실시간 없음]" if mixed and t in close_day else ""
                    lines.append(f"  {name}: {chg:+.2f}%{tag}")
                except Exception:
                    # p 가 0 이면 여기로 온다 — 0 은 가격이 아니다.
                    logger.warning("섹터 변동률 계산 실패 (%s, cur=%s prev=%s)",
                                   t, c, p, exc_info=True)
                    missing_sectors.append(name)
            if missing_sectors:
                logger.warning("섹터 변동률 누락: %s", ", ".join(missing_sectors))
                lines.append(f"  (미수집: {', '.join(missing_sectors)} — 이 섹터는 판단에서 제외하세요)")

        # 거시 지표 — 시장에 맞는 것을 넣는다.
        # 한국 시나리오에 Fed 금리·미국 실업률을 넣으면 모델이 그걸 근거로
        # 한국 시장을 논하게 된다.
        macro_block = build_macro_block(market)
        if macro_block:
            lines.append("")
            lines.append(macro_block)

        return "\n".join(lines)

    except Exception as exc:
        return f"(시장 데이터 수집 오류: {exc})"


# ── Perplexity: 뉴스·서사 수집 전담 ─────────────────────────────────────────

def _call_perplexity(prompt: str, max_tokens: int = 1200, market: str = "US") -> str:
    """Perplexity sonar로 실시간 웹 검색. 실패 시 빈 문자열 반환.

    한국이면 검색 범위를 국내 경제지로 좁힌다 — 출처가 미국 매체뿐이면
    프롬프트로 관점만 바꿔 봐야 한국 이야기가 나오지 않는다.
    """
    from backend.services import perplexity
    return perplexity.search(prompt, market=market, max_tokens=max_tokens,
                             label="macro-news")


def gather_perplexity_context(ev: str, market: str = "US", variant: str = VARIANT_PICK) -> str:
    """Perplexity로 이벤트 관련 최신 뉴스·전문가 코멘트만 수집.
    시장 수치는 yfinance에서 별도로 가져오므로 여기서는 서사·뉴스만 요청한다.

    검색 방향도 시장을 따른다. 그러지 않으면 로이터·골드만 같은 미국 매체
    기사만 모이고, 모델은 그 재료로 답을 쓴다 — 프롬프트에 "한국 관점으로
    쓰라"고 해도 근거가 미국뿐이면 한국 이야기가 나올 수 없다.

    `variant` — AI PICK(기본)은 아래 프롬프트 그대로 (회사명·셀사이드 의견까지 모은다 — 종목별 영향을
    쓰는 공용 리포트다). 직접 시나리오는 `_direct_news_prompt` — 산업·국가·자산군 단위로만 묻고
    회사·증권사 의견·목표가를 요청하지 않는다 (종목을 들지 말라는 에이전트에게 종목 재료를 주지 않는다).
    """
    from backend.services.markets import normalize
    is_kr = normalize(market) == "KR"
    if variant == VARIANT_DIRECT:
        return _call_perplexity(_direct_news_prompt(ev, is_kr), max_tokens=1200, market=market)
    if variant != VARIANT_PICK:
        raise ValueError(f"알 수 없는 시나리오 갈래: {variant!r}")

    # 영어로 수집 — 이 텍스트는 그대로 Claude 입력이 되며, 같은 내용도
    # 한국어는 영어의 약 3배 토큰을 쓴다 (실측 2,308 → 791).
    focus = (
        """
[Focus: SOUTH KOREA]
- Prioritise Korean market impact: KOSPI/KOSDAQ, KRW/USD, exports, foreign investor flows
- Name **Korea-listed companies** affected (Samsung Electronics, SK Hynix, Hyundai Motor, etc.)
- Include Korean press and analyst views (Korea Economic Daily, Maeil Business, local brokerages)
- Mention US/global items only where they transmit into the Korean market"""
        if is_kr else
        """
[Focus: UNITED STATES]
- Prioritise US market impact and US-listed companies"""
    )
    prompt = f"""Today: {_today()}
Event to analyze: {ev}

Collect the following **in English**, concise bullet points.
Do NOT quote index levels or rates — narrative and commentary only.
{focus}

[Latest news on this event, last 48 hours]
- 3-5 major press items (title, source, date, one-sentence summary each)
- Sell-side commentary if available
- Assets, countries and companies directly affected (market narrative)"""
    return _call_perplexity(prompt, max_tokens=1200, market=market)


def _direct_news_prompt(ev: str, is_kr: bool) -> str:
    """직접 시나리오의 뉴스 검색 프롬프트 — 산업·국가·자산군·금리·환율 단위. 회사·증권사 의견을 묻지 않는다."""
    focus = (
        """
[Focus: SOUTH KOREA]
- Prioritise Korean market impact: KOSPI/KOSDAQ, KRW/USD, exports, foreign investor flows
- Use Korean press (Korea Economic Daily, Maeil Business) for reported facts
- Mention US/global items only where they transmit into the Korean market"""
        if is_kr else
        """
[Focus: UNITED STATES]
- Prioritise US market impact: indices, rates, the dollar, US industries"""
    )
    return f"""Today: {_today()}
Event to analyze: {ev}

Collect the following **in English**, concise bullet points.
Do NOT quote index levels or rates — narrative and reported facts only.
Report at the level of countries, industries, asset classes, rates and currencies.
Do NOT name individual firms or tickers. Do NOT include analyst ratings, price targets,
or buy/sell/hold/overweight/underweight calls.
{focus}

[Latest news on this event, last 48 hours]
- 3-5 major press items (title, source, date, one-sentence summary each)
- Industries, countries and asset classes directly affected, and through which channel"""


# 직접 시나리오 뉴스에서 뺄 줄 — 증권사 투자의견·목표가 (검색 프롬프트가 묻지 않아도 실려 올 수 있다).
# 줄 단위로 뺀다: 사실 보도(수출·환율·운임)는 남기고, 종목 판정 재료만 에이전트에 가지 않게 한다.
_ANALYST_CALL_RE = re.compile(
    r"\bprice[- ]targets?\b|\btarget[- ]prices?\b"
    r"|\b(?:overweight|underweight|outperform\w*|underperform\w*|equal[- ]weight|market[- ]perform|sector[- ]perform)\b"
    r"|\b(?:to|at|rated|reiterat\w*|maintain\w*|initiat\w*(?:\s+coverage)?(?:\s+with|\s+at)?)\s+(?:a\s+)?(?:strong\s+)?(?:buy|sell|hold)\b"
    r"|\b(?:buy|sell|hold)\s+(?:ratings?|recommendations?|calls?)\b"
    r"|\btop\s+picks?\b",
    re.IGNORECASE,
)
_ANALYST_CALL_RE_CS = re.compile(
    r"\b(?:TP|PT)\b"
    r"|목표\s*주?가|투자\s*의견|(?:매수|매도|중립|보유)\s*(?:의견|추천|등급)|최선호|추천\s*종목"
    r"|비중\s*(?:확대|축소)|(?:탑|Top)\s*픽"
)


def _strip_analyst_calls(news: str) -> tuple[str, int]:
    """뉴스 본문에서 증권사 의견·목표가 줄을 뺀다 → (남은 본문, 뺀 줄 수)."""
    kept, dropped = [], 0
    for line in (news or "").splitlines():
        if _ANALYST_CALL_RE.search(line) or _ANALYST_CALL_RE_CS.search(line):
            dropped += 1
        else:
            kept.append(line)
    return "\n".join(kept), dropped


def gather_news_block(ev: str, market: str = "US", variant: str = VARIANT_PICK) -> str:
    """뉴스 블록만. 못 받았으면 **못 받았다고 적은 블록**을 돌려준다(빈 문자열 아님).

    시장 지표와 분리해 둔다. 예전에는 `gather_context` 가 둘을 한 문자열로
    합쳤고, `inject_perplexity` 플래그가 그 합친 것을 통째로 막았다 — 이름은
    뉴스를 말하는데 실제로는 시장 지표까지 잘랐다. 둘을 나누면 "어느
    에이전트에 무엇을 주는가" 가 서로 독립된 결정이 된다.

    `variant=VARIANT_DIRECT` — 직접 시나리오용 검색(`_direct_news_prompt`)을 하고, 그래도 실려 온
    증권사 의견·목표가 줄은 빼고 몇 줄 뺐는지 로그로 남긴다. AI PICK(기본)은 예전과 바이트 단위로 같다.
    """
    from backend.services import perplexity
    direct = variant == VARIANT_DIRECT
    if not direct and variant != VARIANT_PICK:
        raise ValueError(f"알 수 없는 시나리오 갈래: {variant!r}")
    stripped_all = False
    with perplexity.tracking() as log:
        if direct:
            news_data = gather_perplexity_context(ev, market, variant=VARIANT_DIRECT)
        else:
            news_data = gather_perplexity_context(ev, market)
    if direct and news_data.strip():
        news_data, dropped = _strip_analyst_calls(news_data)
        if dropped:
            logger.info("직접 시나리오 뉴스(%s): 증권사 의견·목표가 %d줄을 뺐다", market, dropped)
        stripped_all = dropped > 0 and not news_data.strip()
    if news_data.strip():
        if direct:
            return ("[Latest news — Perplexity]\n"
                    + perplexity.window_notice("48시간") + "\n" + news_data)
        return ("[Latest news & expert commentary — Perplexity]\n"
                # 요청한 범위는 `gather_perplexity_context` 의 "last 48 hours" 다.
                + perplexity.window_notice("48시간") + "\n" + news_data)
    # 뉴스 블록을 조용히 빼면, 받아 본 모델은 뉴스가 없다는 사실 자체를
    # 알 수 없어 "최근 보도에 따르면" 같은 서술을 그대로 쓴다. 없다는
    # 것을 적어 두면 모델도 사용자도 그 리포트의 근거 범위를 안다.
    # 실패와 빈 결과를 가른다 — 검색이 성공했는데 비어 있던 것은 실패가 아니다 (§2.3).
    what = ("News collection failed for this run." if log.failed else
            "News search returned only analyst ratings or price targets, which this analysis does not use."
            if stripped_all else
            "News search returned nothing for this run." if log.calls else
            "News collection failed or returned nothing for this run.")
    return (
        "[News unavailable]\n"
        f"  {what} "
        "Base the analysis on the market data above only. "
        "Do NOT cite recent news, press coverage or analyst commentary, "
        "and state plainly that current news was unavailable."
    )


def gather_context(ev: str, market: str = "US") -> str:
    """시장 지표 + 뉴스를 합친 문자열. 둘을 함께 원하는 호출자를 위해 남긴다."""
    return gather_yfinance_market_data(market) + "\n\n" + gather_news_block(ev, market)


# ── Claude: 분석·출력 전담 ────────────────────────────────────────────────────

# 지시는 영어, 출력은 한국어 — 토큰을 아끼면서 사용자 화면은 그대로 유지한다.
_CLAUDE_SYSTEM = (
    "**Write your entire answer in Korean.** These instructions are in English only.\n"
    "Complete every section, finishing naturally within the token limit. "
    "Spread the length evenly across sections so the last one also ends in a complete sentence.\n"
    "IMPORTANT: the user's event is a HYPOTHETICAL scenario, not a reported fact. "
    "Analyze it conditionally (\"if this were to happen\"). "
    "For real market figures (index levels, rates), use the provided market data."
)


def call_claude(prompt: str, model: str, max_tokens: int, perplexity_ctx: str = "",
                should_cancel: Optional[Callable[[], bool]] = None) -> str:
    """Claude 호출. 토큰 한도로 잘린 경우 후속 호출로 마무리 문장을 복구한다.

    스트리밍으로 받는다 — 응답을 통째로 기다리면 사용자가 중단을 눌러도
    그 호출이 끝날 때까지 멈출 수 없다. 조각마다 취소를 확인하고,
    취소면 JobCancelled 를 올려 연결을 끊는다.
    """
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    full_prompt = (
        f"[시장 데이터·뉴스 — 분석에 활용하세요]\n{perplexity_ctx}\n\n---\n\n{prompt}"
        if perplexity_ctx else prompt
    )

    def _check() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    def _stream(**kw) -> tuple[str, Optional[str]]:
        parts: list[str] = []
        _check()
        with client.messages.stream(**kw) as st:
            for piece in st.text_stream:
                _check()
                parts.append(piece)
            stop_reason = st.get_final_message().stop_reason
        return "".join(parts), stop_reason

    text, stop_reason = _stream(
        model=model,
        max_tokens=max_tokens,
        system=_CLAUDE_SYSTEM,
        messages=[{"role": "user", "content": full_prompt}],
    )

    # 토큰 한도로 잘린 경우: 끊긴 마지막 문장만 완성
    if stop_reason == "max_tokens" and text.strip():
        # 끊긴 문장을 잇는 데 원본 프롬프트 전체를 되보낼 이유가 없다.
        # 예전 방식은 출력 80~200 토큰을 얻으려고 입력 3~4천 토큰을 썼다.
        # 끊긴 자리의 반쪽 단어는 떼고 그 앞에서부터 잇는다 — 그대로 이으면 "$87.29/b" 뒤에
        # "아) 상승" 이 붙어 "$87.29/b아)" 가 나갔다 (운영 한국 AI PICK, 2026-12-04).
        from backend.services.report_writer import cut_partial_word, splice_tail
        base = cut_partial_word(text)
        try:
            tail, _ = _stream(
                model=model,
                max_tokens=200,
                messages=[
                    {"role": "user", "content": (
                        "Below is the tail of a Korean analysis that was cut off mid-sentence "
                        "by a token limit. Write ONLY the few words or one sentence needed to "
                        "finish that last incomplete sentence naturally, in Korean. "
                        "Do not repeat the text, do not add new sections or headings.\n\n"
                        f"---\n{base.rstrip()[-600:]}"
                    )},
                ],
            )
            text = splice_tail(text, base, tail)
        except JobCancelled:
            raise
        except Exception:
            # 복구 실패 시 원본(문장 중간에서 끊긴) 텍스트를 돌려준다 — 왜 끊겼는지는 남긴다(§2.3).
            logger.warning("분석 꼬리 이어붙이기 실패 (model=%s) — 끊긴 문장으로 남는다",
                           model, exc_info=True)

    return text


# ── 에이전트 프롬프트 정의 ────────────────────────────────────────────────────

# ── 표현 규칙: 지시가 아니라 일반 의견으로 (운영자 결정 2026-12-07) ─────────────────────
#
# 시나리오 분석(직접 작성 · AI PICK)은 불특정 다수가 읽는 **일반 의견**이다. 네이버 로그인 검수가
# '금융투자업 가능성' 으로 반려됐고, 소명 캡처의 AI PICK 에 "NVDA 현재 보유분 50% 매도" ·
# "TSLA 전량 매도" 가 그대로 보였다 — 읽는 사람의 보유를 전제한 매매 지시이고, 화면 고지("매매 권유가
# 아닌 투자 참고자료")와 정면으로 부딪힌다. 원인은 투자 전략 에이전트의 틀("사야 할 것 · 줄이거나
# 팔아야 할 것")과 최종 판정 카드의 "포트폴리오에 미치는 구체적 영향" 이었다.
# 기능의 성격(종목별 의견·비중 의견·시나리오 대응 전략)은 그대로 두고 **말하는 방식만** 바꾼다:
# 비중 % 는 '모델 포트폴리오 예시 비중' 으로 남기되, '보유분의 x% 매도' 꼴은 쓰지 않는다.
# 모든 에이전트에 붙인다 — 앞 에이전트 결과가 뒤 에이전트의 입력(prev)으로 넘어가 말투가 번진다.
def scenario_opinion_rule(market: str) -> str:
    """시나리오 에이전트 공통 표현 규칙. 예시 종목은 시장을 따른다 — 한국 시나리오에 미국 종목을
    예로 들면 '국내 상장 종목만' 지시와 부딪힌다."""
    if market == "KR":
        bad_hold, bad_all = "\"삼성전자 현재 보유분 50% 매도\"", "\"SK하이닉스 전량 매도\""
        good = ("\"삼성전자 비중 축소 의견\" · \"SK하이닉스 매도 관점\" · \"한국전력 비중 확대 관점\" · "
                "\"모델 포트폴리오 예시 비중 10%\"")
    else:
        bad_hold, bad_all = "\"NVDA 현재 보유분 50% 매도\"", "\"TSLA 전량 매도\""
        good = ("\"NVDA 비중 축소 의견\" · \"TSLA 매도 관점\" · \"XLU 비중 확대 관점\" · "
                "\"모델 포트폴리오 예시 비중 10%\"")
    return (
        "**표현 규칙 — 일반 의견으로 쓴다.** 이 분석은 불특정 다수가 읽는 참고자료이고, 읽는 사람의 "
        "보유 종목·수량·비중은 주어지지 않았다.\n"
        f"- 읽는 사람의 보유를 전제하지 마라. 나쁜 예: {bad_hold} · \"보유 물량 절반 정리\" · "
        "\"기존 포지션 유지\".\n"
        f"- 매매를 지시하지 마라. 나쁜 예: \"매도하라\" · {bad_all} · \"지금 사야 할 종목\" · "
        "\"팔아야 할 것\" · \"손절하세요\".\n"
        f"- 대신 의견으로 쓴다. 좋은 예: {good} · \"이 수준을 깨면 위 관점을 다시 본다\".\n"
        "- 비중 % 는 특정인의 계좌가 아니라 '모델 포트폴리오 예시' 로만 제시한다."
    )


def check_opinion_tone(text: str) -> list[str]:
    """남아 있는 직접 권유·보유 전제·지시형 표현 (중복 없이, 나온 순서). 비면 규칙을 지킨 것.

    전날 브리핑과 **같은 검사**(`daily_report.check_review_tone`)다 — 보유분 x% 매도 · 전량 매도 ·
    사야 할 것 꼴도 그쪽 `_DIRECT_ADVICE` 에 있다(사본 하나). 막지 않고 경고만 남긴다. 역사 사례
    서술("외국인이 전량 매도했다")도 걸릴 수 있다 — 경고만 하므로 그 비용은 로그 한 줄이다.
    """
    from backend.services.daily_report import check_review_tone
    return check_review_tone(text or "")


def opinion_tone_pass(text: str, what: str) -> str:
    """생성 뒤 한 번: 지시형·보유 전제 표현이 남았으면 경고로 남긴다. 글은 **그대로** 돌려준다.

    고치지 않는 이유는 `daily_report._DIRECT_ADVICE` 주석과 같다 — 자동 치환은 제3자 발언·역사
    서술까지 바꿔 사실을 고쳤다. 그 몫은 프롬프트 규칙(`scenario_opinion_rule`)이 맡는다.
    """
    left = check_opinion_tone(text or "")
    if left:
        logger.warning("%s: 지시형·보유 전제 표현이 남았다 — %s", what, left[:5])
    return text


def _build_agents(
    ev: str,
    watchlist_str: str,
    prev_results: list[str] | None = None,
    context_limit: int = CONTEXT_CHAR_LIMIT,
    market: str = "US",
) -> list[dict]:
    prev = "\n\n---\n\n".join([r for r in (prev_results or []) if r])[-context_limit:]
    ev = f"[가상 시나리오] {ev}"  # 사용자 입력은 가상 시나리오임을 명시

    # 시장 관점. 프롬프트에 S&P500 을 박아 두면 한국 시나리오인데도 모델이
    # 미국 지수를 기준으로 답하고, 종목 예시도 미국 기업을 든다.
    from backend.services.markets import get_market
    spec = get_market(market)
    is_kr = spec.code == "KR"
    idx_main   = "KOSPI" if is_kr else "S&P500"
    # 변동성 지수 이름은 시장 정의에서 읽는다 (US VIX · KR VKOSPI). 한국 목록에는
    # 원래 변동성 지수가 없었고, 아래 에이전트 3 은 시장을 가리지 않고
    # "시장 변동성(VIX)" 을 물었다 — 한국 시나리오에도 미국 VIX 를 물은 것이다.
    # 이 이름을 쓰는 근거 줄은 `gather_yfinance_market_data` 가 넣는다.
    vol_label  = _vol_label(market)
    idx_list   = (f"KOSPI·KOSDAQ·{vol_label}·원/달러 환율·국고채 금리" if is_kr
                  else f"S&P500·NASDAQ·{vol_label}·미 국채 금리")
    stance = (
        "**분석 관점: 한국 주식시장.** 지수는 KOSPI/KOSDAQ 기준으로 말하고, "
        "금액은 원화로 씁니다. 종목을 예로 들 때는 **국내 상장 종목만** 사용하세요 "
        "(삼성전자·SK하이닉스·현대차 등). 미국 종목이나 달러 금액을 예시로 들지 마세요. "
        "환율·수출·외국인 수급처럼 한국 시장에 실제로 작동하는 경로를 우선 다루세요."
        if is_kr else
        "**분석 관점: 미국 주식시장.** 지수는 S&P500/NASDAQ 기준으로, 금액은 달러로 씁니다. "
        "종목 예시는 미국 상장 종목을 사용하세요."
    ) + "\n\n" + scenario_opinion_rule(spec.code)
    return [
        {
            "id": 1, "label": "이벤트 분석", "max_tokens": 1200, "inject_perplexity": True,
            "prompt": f"""{stance}\n\n당신은 거시경제 분석 전문가입니다. 오늘 날짜: {_today()}

분석할 이벤트: {ev}

위에 제공된 시장 지표와 뉴스 데이터를 바탕으로 아래 형식으로 한국어 분석을 작성하세요.
전문 용어는 반드시 괄호 안에 용어 설명을 추가하세요.

## 🔍 이벤트 성격
어떤 종류의 충격인지 한 줄로 설명 (예: 중앙은행 정책 변화, 지정학적 위기, 원자재 공급 충격 등)

## 📊 현재 시장 상황
제공된 시장 지표({idx_list} 등)의 현재 레벨 정리

## 🌐 영향을 받는 나라/지역
어느 나라와 산업이 가장 먼저 타격을 받는지

## ⚠️ 핵심 변수 (3~5개)
이 이벤트에서 가장 중요하게 봐야 할 것들을 번호로 나열

## 🚨 긴급도
높음 / 보통 / 낮음 — 이유를 한 문장으로

## 🔗 시장 전달 경로
이 이벤트가 어떤 경로로 주가/금리/환율에 영향을 미치는지 2~3문장으로""",
        },
        {
            "id": 2, "label": "역사적 유사 사례", "max_tokens": 1150, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 금융 역사 전문가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

비슷한 역사적 사례 2~3개를 찾아 한국어로 설명하세요.
일반 투자자가 읽기 쉽게, 전문 용어는 풀어서 쓰세요.

각 사례마다 아래 형식:

### [사례 이름] (연도)
**유사도:** X/100점 — 왜 비슷한지 한 줄

**당시 상황:** 1~2문장으로 쉽게 설명

**시장 반응:**
- 주식시장({idx_main}): 얼마나 떨어졌고 회복까지 얼마나 걸렸는지
- 유가/금리: 어떻게 변했는지

**이때 배운 교훈:** 한 줄

---

## 결론: 가장 비슷한 사례
1~2문장으로, 지금 상황에 어떻게 적용할 수 있는지""",
        },
        {
            "id": 3, "label": "시장 반응 전망", "max_tokens": 1500, "inject_perplexity": True,
            "prompt": f"""{stance}\n\n당신은 거시경제 리서치 전문가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

제공된 시장 지표와 뉴스 데이터를 참고해, 이 시나리오가 발생할 경우 시장에 어떤 영향을 줄 수 있는지 한국어로 분석하세요.

## 📈 현재 시장 출발점
제공된 데이터 기준 {idx_list} 현황 정리

## ⏱️ 단기 영향 분석 (이벤트 후 4주)
- 주식시장에 미칠 수 있는 영향 및 리스크 요인
- 달러·금·금리 등 안전자산 수요 변화 가능성
- 시장 변동성({vol_label}) 변화 요인 분석

## 📅 중기 시나리오 (1~3개월)
안정화 조건과 추가 하락 요인을 시나리오별로 구분해 분석

## 🔭 장기 구조적 영향 (3~12개월)
이 이벤트가 거시경제 구조에 미치는 중장기 함의

## 🔄 유사 과거 사례 패턴 2가지
역사적으로 비슷한 상황에서 반복된 시장 패턴을 쉽게 설명""",
        },
        {
            "id": 4, "label": "섹터 영향 분석", "max_tokens": 1150, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 산업 분석가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

한국어로 작성하세요. 어려운 용어는 쉽게 풀어서 쓰세요.

## 혜택을 받는 산업 TOP 3

| 순위 | 산업 | 대표 종목 | 예상 수익률 | 이유 | 일시적/구조적 |
|------|------|-----------|------------|------|--------------|
| 1 | (산업명) | (티커) | (범위) | (한 줄) | (구분) |
| 2 | ... | ... | ... | ... | ... |
| 3 | ... | ... | ... | ... | ... |

## 피해를 받는 산업 TOP 3

| 순위 | 산업 | 대표 종목 | 예상 하락률 | 이유 | 회복까지 기간 |
|------|------|-----------|------------|------|-------------|
| 1 | (산업명) | (티커) | (범위) | (한 줄) | (기간) |
| 2 | ... | ... | ... | ... | ... |
| 3 | ... | ... | ... | ... | ... |

## 투자자들이 자주 저지르는 실수
이런 이벤트 때 본능적으로 하지만 틀린 판단 한 가지를 쉽게 설명""",
        },
        {
            "id": 5, "label": "현재 vs 과거 비교", "max_tokens": 950, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 거시경제 전략가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

한국어로 작성하세요. 쉬운 말로 비교해주세요.

## 과거 사례와 지금의 공통점 (2~3가지)
각각 한 문장씩, 왜 비슷한지

## 결정적으로 다른 점 3가지

### 1. 금리 환경
과거에는 어땠고, 지금 2025년은 어떻게 다른지

### 2. 글로벌 공급망
세계화가 약해지고 각국이 자국 중심으로 바뀐 점이 어떻게 영향을 주는지

### 3. AI·반도체
AI와 반도체가 새로운 변수로 등장한 점이 어떻게 다른지

## 결론
과거 데이터를 그대로 적용할 수 없는 이유를 1~2문장으로""",
        },
        {
            "id": 6, "label": "투자 전략", "max_tokens": 2000, "inject_perplexity": False,
            # 섹션 틀이 지시형("사야 할 것 · 줄이거나 팔아야 할 것 · 언제 청산할지")이면 모델은
            # "NVDA 현재 보유분 50% 매도" 를 쓴다 (운영 AI PICK, 2026-12-07 검수 반려 캡처). 의견형 틀로.
            "prompt": f"""{stance}\n\n당신은 증권사 리서치센터의 투자전략 책임자(스트래티지스트)입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

한국어로 작성하세요. 일반 투자자가 이해할 수 있도록 명확하게 설명하세요. 2000토큰 내에서 글이 잘리지 않도록 작성하세요.
각 아이디어는 '비중 확대 관점' · '비중 축소 의견' 처럼 리서치 의견으로 쓰고, 특정인의 계좌를 전제하지 마세요.

## 단기 관점 (0~1개월)
**비중 확대 관점:** 종목/ETF, 그렇게 보는 조건, 모델 포트폴리오 예시 비중 (전체 100% 대비 각각 몇 %)
**비중 축소 관점:** 종목, 그렇게 보는 조건

## 단기 전략 (1~3개월)
주목할 아이디어 2개, 왜 유리하다고 보는지, 어떤 조건이면 관점을 거두는지

## 중장기 테마 (3~12개월)
앞으로 부각될 수 있는 구조적 테마, 관련 종목, 예상 수익률 범위

## 페어 아이디어 (상대 강약 관점)
**상대 강세 관점 2개:** 종목 + 이유
**상대 약세 관점 2개:** 종목 + 이유

## 자산 배분 예시 (모델 포트폴리오)
현금 / 채권 / 주식 / 원자재 / 금 = 합계 100%로 숫자 제시, 이유 한 줄씩

## 아이디어별 확신도
0~100점으로 각 아이디어에 점수를 매기고 이유 한 줄""",
        },
        {
            "id": 7, "label": "리스크 관리", "max_tokens": 1150, "inject_perplexity": False,
            # '대응 방법 — 현재 유지' 는 읽는 사람의 포지션을, '손절 기준' 은 그 사람의 손실 확정을
            # 전제한다. 같은 내용을 '유리한 자산 관점' · '관점 무효화 기준' 으로 묻는다 (2026-12-07).
            "prompt": f"""{stance}\n\n당신은 증권사 리서치센터의 리스크 분석 책임자입니다. 오늘: {_today()}
이벤트: {ev}
앞선 전략 분석: {prev}

한국어로 작성하세요. 위험 요소를 설명하세요.

## 전략이 틀릴 수 있는 상황 (2~3가지)
이 분석이 완전히 빗나가는 구체적인 조건을 하나씩 설명

## 3가지 시나리오

| 시나리오 | 확률 | 조건 | 6개월 후 주식시장 | 유리한 자산 관점 |
|---------|------|------|-----------------|---------|
| 낙관 (상승) | ?% | 어떤 조건이 갖춰지면 | {idx_main} +?% 예상 | 어떤 자산이 유리하다고 보는지 |
| 기본 (중립) | ?% | 현재 흐름 지속 시 | {idx_main} ±?% 예상 | 중립 관점의 근거 |
| 비관 (하락) | ?% | 악재가 겹치면 | {idx_main} -?% 예상 | 방어적 자산 관점 |

## 관점 무효화 기준
위 전략 관점을 다시 봐야 하는 구체적인 지수·가격·지표 수준을 명시 ("이 수준을 깨면 위 관점이 무효" 꼴로)

## 극단적 위험 대비 방법 (테일리스크 헤지)
최악의 상황에 대비하는 보험 수단(헤지 수단) 1~2가지를 일반적인 방법으로 설명""",
        },
        {
            "id": 8, "label": "종목별 영향", "max_tokens": 1500, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 증권사 리서치센터의 애널리스트입니다. 오늘: {_today()}
매크로 이벤트: {ev}
전체 분석 내용: {prev}

분석 대상 종목 (조회자가 직접 입력한 목록):
{watchlist_str}

위 이벤트가 각 종목의 펀더멘털에 어떤 영향을 주는지 분석해
아래 JSON 배열로만 반환하세요. (마크다운, 설명 텍스트 없이 JSON만)

**특정인의 보유 수량·평가금액·손익을 전제하지 마세요.** 이 목록은 조회자가 입력한
관심 종목일 뿐이고 보유 여부·비중·매입가는 주어지지 않았습니다.
"비중을 줄이세요", "현 포지션을 유지하세요" 처럼 특정인의 포지션을 전제한 표현은
쓰지 말고, 이벤트가 그 기업에 주는 영향만 서술하세요.

impact: "긍정" / "부정" / "중립" 중 하나 — 이벤트가 그 기업 펀더멘털에 주는 방향.
horizon: "단기(1개월)" / "중기(3개월)" / "장기(1년)" 중 하나 — 영향이 나타날 시계.
reason: 한국어 1문장.

[
  {{
    "ticker": "AAPL",
    "impact": "중립",
    "reason": "이 이벤트가 해당 기업의 매출 구조에 주는 직접 영향은 제한적입니다.",
    "horizon": "중기(3개월)"
  }}
]""",
        },
        {
            "id": 9, "label": "최종 판정", "max_tokens": 2100, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 거시경제 종합 분석 전문가입니다. 오늘: {_today()}
분석 이벤트: {ev}
전체 분석 요약: {prev}

아래 형식의 JSON만 반환하세요. 마크다운, 설명 텍스트 없이 JSON만.
한국어로 작성하되, 일반 투자자가 이해하기 쉽게 쓰세요.

각 카드는 서로 다른 시나리오를 다뤄야 합니다 (기본·낙관·비관·테일리스크).
"details"는 2~3문장(120자 이내)으로 간결하게.

{{
  "cards": [
    {{
      "title": "시나리오 제목 (짧게, 예: 기본 시나리오)",
      "icon": "이모지 1개 (예: ⚖️, 📉, 🟢, ⚡)",
      "color": "danger 또는 warning 또는 success 또는 info 중 하나",
      "headline": "핵심 한 줄 (30자 이내)",
      "summary": "1줄 요약 (40자 이내)",
      "details": "2~3문장, 120자 이내. 시장·업종·자산군에 미치는 구체적 영향 포함 (특정인의 보유·매매를 전제하지 말 것)."
    }}
  ]
}}

규칙:
- "cards"는 정확히 4개.
- "color"는 danger / warning / success / info 중 하나 (소문자).
- JSON은 반드시 {{ 로 시작하고 }} 로 끝나야 합니다. 중간에 끊기면 안 됩니다.""",
        },
    ]


# ── 직접 시나리오: 산업·요인 설명만 (운영자 결정 2026-12-08) ─────────────────────────
#
# 자본시장법 제6조의 투자자문업은 대가 요건이 없고, '특정' 은 개별 사정을 반영했는가로 본다
# (대법원 2018도4413). 직접 시나리오는 이용자가 쓴 사건 문장으로 AI 가 글을 쓰는 경로라, 종목 판정·
# 비중·매매 관점·확신도가 들어가면 그 이용자를 위한 투자판단 조언으로 읽힌다. 그래서 이 갈래는
# 항목을 **사건·시장·산업·요인의 설명**으로만 꾸리고(`DIRECT_ANALYSIS_MODES`), 프롬프트에서
# 종목 추천·비중·매수/매도·확신도·예상 수익률의 지시와 출력 필드를 뺐다. AI PICK(`_build_agents`)은
# 그대로 둔다 — 한 줄도 공유하지 않게 따로 적었다 (AI PICK 프롬프트가 바이트 단위로 같아야 한다).

def direct_scope_rule() -> str:
    """직접 시나리오 에이전트 공통 범위 규칙. 시장과 무관하게 같은 문장이다 (예시 종목을 들지 않는다)."""
    return (
        "**범위 규칙 — 산업·요인 설명만 쓴다.** 이 분석은 모든 이용자에게 같은 형식으로 제공되는 "
        "일반 정보이며 투자 권유나 투자 판단 조언이 아니다. 읽는 사람의 보유 종목·계좌·투자 성향은 "
        "주어지지 않았고, 전제하지도 않는다.\n"
        "- 개별 종목·ETF 의 이름이나 티커를 들지 않는다. 시장·지수·산업·자산군·금리·환율 단위로 설명한다.\n"
        "- 사거나 팔거나 들고 있으라는 말, 비중을 늘리거나 줄이라는 의견을 쓰지 않는다 (관점·의견 꼴도 쓰지 않는다).\n"
        "- 포트폴리오 비중·자산배분 비율·목표가·예상 수익률·확신도 점수를 제시하지 않는다.\n"
        "- 헤지 방법이나 대응 전략을 제안하지 않는다. 위험은 '무엇이 어떤 경로로 작동할 수 있는가' 로만 설명한다."
    )


def _direct_stance(market: str) -> str:
    from backend.services.markets import get_market
    is_kr = get_market(market).code == "KR"
    head = (
        "**분석 대상 시장: 한국 주식시장.** 지수는 KOSPI/KOSDAQ 기준으로 말하고, 금액은 원화로 씁니다. "
        "환율·수출·외국인 수급처럼 한국 시장에 실제로 작동하는 경로를 우선 다루세요."
        if is_kr else
        "**분석 대상 시장: 미국 주식시장.** 지수는 S&P500/NASDAQ 기준으로, 금액은 달러로 씁니다."
    )
    return head + "\n\n" + direct_scope_rule()


def _build_direct_agents(
    ev: str,
    prev_results: list[str] | None = None,
    context_limit: int = CONTEXT_CHAR_LIMIT,
    market: str = "US",
) -> list[dict]:
    """직접 시나리오 에이전트 — 이벤트 분석 · 역사적 유사 사례 · 시장 반응 전망 · 섹터(산업) 영향 ·
    현재와 과거 비교 · 리스크 요인. 종목 목록을 받지 않는다 (인자에 없다)."""
    prev = "\n\n---\n\n".join([r for r in (prev_results or []) if r])[-context_limit:]
    ev = f"[가상 시나리오] {ev}"
    from backend.services.markets import get_market
    is_kr = get_market(market).code == "KR"
    idx_main = "KOSPI" if is_kr else "S&P500"
    vol_label = _vol_label(market)
    idx_list = (f"KOSPI·KOSDAQ·{vol_label}·원/달러 환율·국고채 금리" if is_kr
                else f"S&P500·NASDAQ·{vol_label}·미 국채 금리")
    fx_rate = "원/달러 환율·국고채 금리" if is_kr else "달러 가치·미 국채 금리"
    stance = _direct_stance(market)
    return [
        {
            "id": 1, "label": "이벤트 분석", "max_tokens": 1200, "inject_perplexity": True,
            "prompt": f"""{stance}\n\n당신은 거시경제 분석 전문가입니다. 오늘 날짜: {_today()}

분석할 이벤트: {ev}

위에 제공된 시장 지표와 뉴스 데이터를 바탕으로 아래 형식으로 한국어 분석을 작성하세요.
전문 용어는 반드시 괄호 안에 용어 설명을 추가하세요.

## 🔍 이벤트 성격
어떤 종류의 충격인지 한 줄로 설명 (예: 중앙은행 정책 변화, 지정학적 위기, 원자재 공급 충격 등)

## 📊 현재 시장 상황
제공된 시장 지표({idx_list} 등)의 현재 레벨 정리

## 🌐 영향을 받는 나라/지역
어느 나라와 산업이 가장 먼저 영향을 받는지

## ⚠️ 핵심 변수 (3~5개)
이 이벤트에서 가장 중요하게 봐야 할 경제 변수들을 번호로 나열

## 🚨 긴급도
높음 / 보통 / 낮음 — 이유를 한 문장으로

## 🔗 시장 전달 경로
이 이벤트가 어떤 경로로 주가/금리/환율에 영향을 미치는지 2~3문장으로""",
        },
        {
            "id": 2, "label": "역사적 유사 사례", "max_tokens": 1150, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 금융 역사 전문가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

비슷한 역사적 사례 2~3개를 찾아 한국어로 설명하세요.
일반 투자자가 읽기 쉽게, 전문 용어는 풀어서 쓰세요.

각 사례마다 아래 형식:

### [사례 이름] (연도)
**유사도:** 높음 / 보통 / 낮음 — 왜 비슷한지 한 줄

**당시 상황:** 1~2문장으로 쉽게 설명

**당시 시장 흐름:**
- 주식시장({idx_main}): 당시 어떤 흐름을 보였고 안정되기까지 어떤 과정을 거쳤는지
- 유가/금리/환율: 어떻게 변했는지

**당시 확인된 점:** 한 줄 (시장이 어떤 경로로 반응했는지)

---

## 정리: 가장 비슷한 사례
1~2문장으로, 지금 상황과 어떤 점에서 비교할 수 있는지""",
        },
        {
            "id": 3, "label": "시장 반응 전망", "max_tokens": 1500, "inject_perplexity": True,
            "prompt": f"""{stance}\n\n당신은 거시경제 리서치 전문가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

제공된 시장 지표와 뉴스 데이터를 참고해, 이 시나리오가 발생할 경우 시장·자산군·금리·환율이 어떤 경로로
영향을 받을 수 있는지 한국어로 설명하세요. 수익률 숫자를 예측하지 말고, 방향과 작동 경로를 설명하세요.

## 📈 현재 시장 출발점
제공된 데이터 기준 {idx_list} 현황 정리

## ⏱️ 단기 작동 요인 (이벤트 후 4주)
- 주식시장 전반에 작용할 수 있는 요인
- 안전자산(채권·금 등) 수요와 {fx_rate}에 작용할 수 있는 요인
- 시장 변동성({vol_label})을 움직일 수 있는 요인

## 📅 중기 전개 (1~3개월)
상황이 안정되는 조건과 악화되는 조건을 나눠 설명

## 🔭 장기 구조적 영향 (3~12개월)
이 이벤트가 거시경제 구조(성장·물가·금리·교역)에 미칠 수 있는 중장기 함의

## 🧭 요인별 정리
| 요인 | 작용 방향 (상승 압력 / 하락 압력 / 불확실) | 작동 경로 |
|------|------|------|
| 주식시장 | ... | ... |
| 금리 | ... | ... |
| 환율 | ... | ... |
| 원자재 | ... | ... |""",
        },
        {
            "id": 4, "label": "섹터 영향 분석", "max_tokens": 1150, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 산업 분석가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

한국어로 작성하세요. 어려운 용어는 쉽게 풀어서 쓰세요. 산업 단위로만 쓰고 개별 기업은 들지 마세요.

## 우호적인 영향을 받을 수 있는 산업 (3개)

| 산업 | 영향 경로 | 일시적/구조적 |
|------|----------|--------------|
| (산업명) | (한 줄) | (구분) |

## 부담을 받을 수 있는 산업 (3개)

| 산업 | 영향 경로 | 부담이 줄어드는 조건 |
|------|----------|--------------------|
| (산업명) | (한 줄) | (한 줄) |

## 흔한 오해
이런 이벤트에서 영향의 크기나 경로를 잘못 읽기 쉬운 점 한 가지를 쉽게 설명""",
        },
        {
            "id": 5, "label": "현재 vs 과거 비교", "max_tokens": 950, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 거시경제 분석가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

한국어로 작성하세요. 쉬운 말로 비교해주세요.

## 과거 사례와 지금의 공통점 (2~3가지)
각각 한 문장씩, 왜 비슷한지

## 결정적으로 다른 점 3가지

### 1. 금리 환경
과거에는 어땠고, 지금은 어떻게 다른지

### 2. 글로벌 공급망
세계화가 약해지고 각국이 자국 중심으로 바뀐 점이 어떻게 영향을 주는지

### 3. AI·반도체
AI와 반도체가 새로운 변수로 등장한 점이 어떻게 다른지

## 정리
과거 흐름을 그대로 적용할 수 없는 이유를 1~2문장으로""",
        },
        {
            "id": 7, "label": "리스크 요인", "max_tokens": 1150, "inject_perplexity": False,
            "prompt": f"""{stance}\n\n당신은 거시경제 리스크 분석가입니다. 오늘: {_today()}
이벤트: {ev}
앞선 분석: {prev}

한국어로 작성하세요. 위험 요인이 무엇이고 어떤 경로로 작동하는지만 설명하세요 (대응 방법은 쓰지 않습니다).

## 이 분석의 전제가 달라질 수 있는 상황 (2~3가지)
위 분석과 다르게 전개될 수 있는 구체적인 조건을 하나씩 설명

## 세 가지 전개

| 전개 | 조건 | 시장·금리·환율에 나타날 수 있는 모습 |
|------|------|------------------------------------|
| 완화 | 어떤 조건이 갖춰지면 | (설명) |
| 기본 | 현재 흐름 지속 시 | (설명) |
| 악화 | 악재가 겹치면 | (설명) |

## 확인할 지표
어떤 경제 지표·발표·정책 결정이 위 전개를 가르는지 3~4개, 각각 왜 중요한지 한 줄

## 꼬리 위험 (드물지만 영향이 큰 위험)
가능성은 낮지만 {idx_main}·금리·환율에 큰 충격을 줄 수 있는 경우 1~2가지와 그 작동 경로""",
        },
    ]


# 직접 시나리오 결과에 남으면 안 되는 표현 — 생성 뒤 경고만 남긴다 (`opinion_tone_pass` 와 같은 원칙:
# 자동 치환은 역사 서술까지 바꾼다). 지시형·보유 전제 검사(`check_opinion_tone`)에 더해 본다.
# 정확한 구만 찾던 첫 판은 종목명·티커와 어미·띄어쓰기가 다른 비중 의견을 놓쳤다 (반박 리뷰 2026-12-08) —
# 그래서 ① 비중·매매 의견·확신도·목표가 꼴을 정규식으로, ② 영문 대문자 티커 꼴(지수·지표 약어는 허용 목록),
# ③ 한국 종목명(시총 상위 사전, 캐시만) · 자주 나오는 미국 대형주 이름을 본다.
_DIRECT_OFF_SCOPE_RE = re.compile(
    r"비중\s*(?:확대|축소)"
    r"|비중을?\s*(?:늘|줄|높이|낮추|키우|확대|축소)"
    r"|(?:매수|매도)\s*(?:관점|의견|추천|권고|기회|시점|타이밍|전략)"
    r"|모델\s*포트폴리오|자산\s*배분\s*(?:예시|비율)|자산배분\s*(?:예시|비율)"
    r"|확신도|목표\s*주?가|(?:예상|기대)\s*수익률"
    r"|(?:수혜|관련|추천|유망|최선호|테마)주"
    r"|손절|익절"
    r"|\d{6}\.K[SQ]"
)
# 대문자 2~5자 — 앞뒤가 영숫자가 아니어야 한다 (KOSPI200·VKOSPI 처럼 붙은 것은 보지 않는다).
_TICKER_LIKE_RE = re.compile(r"(?<![A-Za-z0-9&.])[A-Z]{2,5}(?![A-Za-z0-9&])")
# 티커 꼴이지만 종목이 아닌 약어 — 지수·지표·기관·통화·산업·기술 용어.
_NOT_TICKERS = frozenset("""
KOSPI KRX NYSE CBOE CME VIX ETF ETFS ETN ETNS REIT REITS SPX NDX DJIA MSCI FTSE
GDP GNP CPI PPI PCE PMI ISM NFP ADP JOLTS YOY QOQ MOM
FOMC FED FRB ECB BOJ BOK BOE PBOC RBA SNB IMF OECD OPEC WTO IEA EIA BIS FSB SEC CFTC FDIC OCC
MPC CBDC IRA CHIPS NATO ASEAN APEC RCEP FTA USMCA NAFTA CPTPP TPP UN WHO EU UK US USA UAE GCC
WTI LNG LPG USD KRW JPY CNY CNH EUR GBP CHF AUD CAD DXY FX
AI AGI LLM GPU CPU NPU HBM DRAM NAND SSD OLED LCD EV EVS HEV PHEV BEV ICE ESS SMR LFP NCM
IT SW HW PC AR VR XR IOT ADAS
EM DM QE QT IPO CEO CFO CDS MBS ABS CLO HY IG OIS SOFR TIPS UST KTB JGB BEI ROE EPS PER PBR PSR
EBIT CAPEX OPEX ESG BTC ETH ADR OTC PF SOC LTV DSR DTI NPL RRP TGA SLR LCR
KDI BLS BEA FRED ECOS CBO OMB CNBC CNN WSJ FT NYT BBC AP KBS MBC SBS YTN
""".split())
# 자주 나오는 미국 대형주 — 한글 표기와 영문 이름. 애플은 '애플리케이션' 을 피한다.
_US_COMPANY_RE = re.compile(
    r"애플(?!리)|엔비디아|마이크로소프트|테슬라|아마존|알파벳|구글|넷플릭스|브로드컴|인텔|마이크론|퀄컴"
    r"|엑슨모빌|셰브론|JP모건|골드만삭스|보잉|록히드|버크셔|월마트|코스트코|일라이\s*릴리|화이자"
    r"|\b(?:Apple|Nvidia|NVIDIA|Microsoft|Tesla|Amazon|Alphabet|Google|Netflix|Broadcom|Intel|Micron"
    r"|Qualcomm|Exxon|Chevron|JPMorgan|Goldman|Boeing|Lockheed|Berkshire|Walmart|Costco|Pfizer)\b"
)
# 두 글자 이름은 일반어와 겹친다 ('대상' '동서' '한일') — 알려진 몇 개만 본다.
_KR_SHORT_NAMES_OK = frozenset({"기아", "한화", "효성", "농심"})


def _kr_stock_names() -> list[str]:
    """한국 종목명 (시총 상위 사전, 캐시만 — 네트워크 없음). 못 읽거나 비었으면 경고 후 빈 목록 (검사만 건너뛴다)."""
    try:
        from backend.services import korea_universe
        raw = korea_universe.cached_name_dict()
    except Exception as e:
        logger.warning("직접 시나리오 사후 점검: 한국 종목명 사전을 읽지 못해 종목명 검사를 건너뛴다 — %s", e)
        return []
    names = {str(n).strip() for n in (raw or {}).values()}
    names = sorted((n for n in names if len(n) >= 3 or n in _KR_SHORT_NAMES_OK), key=len, reverse=True)
    if not names:
        logger.warning("직접 시나리오 사후 점검: 한국 종목명 사전이 비어 종목명 검사를 건너뛴다")
    return names


def check_direct_scope(text: str, kr_names: "list[str] | None" = None) -> list[str]:
    """직접 시나리오 글에 남은 종목·티커·비중·매매 의견·확신도 표현 (중복 없이, 나온 순서).

    `kr_names` 를 주지 않으면 `_kr_stock_names()` 로 읽는다 — 여러 글을 볼 때는 한 번 읽어 넘긴다.
    """
    t = text or ""
    if kr_names is None:
        kr_names = _kr_stock_names()
    hits: list[tuple[int, str]] = []
    hits += [(m.start(), m.group(0)) for m in _DIRECT_OFF_SCOPE_RE.finditer(t)]
    hits += [(m.start(), m.group(0)) for m in _TICKER_LIKE_RE.finditer(t)
             if m.group(0) not in _NOT_TICKERS]
    hits += [(m.start(), m.group(0)) for m in _US_COMPANY_RE.finditer(t)]
    for name in kr_names:
        i = t.find(name)
        if i >= 0:
            hits.append((i, name))
    return list(dict.fromkeys(h for _i, h in sorted(hits)))


def _company_names(tickers) -> dict[str, str]:
    """티커 → 회사명. 실패하면 빈 사전(이름 없이 진행).

    한국 종목은 코드만 보면 어느 회사인지 알 수 없고, **모델은 모르면 지어낸다.**
    실측으로 005380.KS(현대자동차)가 브리프에 "LG전자" 로 실렸다 — 코드와 섹터만
    주면 그럴듯한 이름을 채워 넣는다. 리포트를 읽는 사람은 그게 조회된 이름인지
    추측인지 구별할 수 없다.

    `report_writer` 와 `daily_report` 는 이미 이름을 붙여 넘긴다. 여기만 빠져 있었다.
    """
    try:
        from backend.services.markets import name_map_for
        return name_map_for([t for t in tickers if t != "CASH"])
    except Exception:
        logger.warning("종목명 조회 실패 — 티커만으로 진행", exc_info=True)
        return {}


def _label(ticker: str, names: dict[str, str]) -> str:
    name = names.get(ticker)
    return f"{ticker} ({name})" if name else ticker


def _format_watchlist(tickers: "list[str] | None", market: str) -> str:
    """조회자가 입력한 티커 목록을 프롬프트용 텍스트로 적는다.

    `_format_portfolio` 와 **일부러 다르다** — 수량·평균단가·섹터를 적지 않는다.
    매크로 시나리오 에이전트에 넘어가던 것이 원래 `_format_portfolio` 의 결과였고,
    거기에는 그 사람의 보유 수량과 매입 단가, 즉 재산상황이 들어 있었다. 여기에는
    종목 코드와 공개된 회사명만 있다.

    `market` 인자는 회사명 조회의 시장 맥락으로만 쓴다 — 통화가 등장하지 않으므로
    §1.4 의 통화 혼입 문제는 이 경로에 없다.
    """
    syms = [str(t).strip().upper() for t in (tickers or []) if str(t).strip()]
    # 중복은 접는다. 같은 종목이 두 줄로 들어가면 모델이 비중 신호로 읽는다.
    seen: set[str] = set()
    uniq = [t for t in syms if not (t in seen or seen.add(t))]
    if not uniq:
        return "지정된 종목 없음"
    names = _company_names(uniq)
    return "\n".join(_label(t, names) for t in uniq)


def _format_portfolio(holdings: dict, market: str) -> str:
    """보유 종목을 프롬프트용 텍스트로 적는다 — **데일리 브리프 전용**.

    매크로 시나리오 에이전트는 더 이상 이것을 쓰지 않는다 (`_format_watchlist`).
    데일리 브리프는 본인의 보유 현황을 본인에게 요약해 주는 화면이라 수량·단가가
    필요하고, 그 출력은 투자판단이 아니라 사실 집계여야 한다.

    `market` 에 기본값을 두지 않는다. 통화를 빠뜨린 호출부가 조용히 달러가
    되는 것이 이 함수에서 실제로 일어난 일이다 — 원화 금액에 `$` 가 붙어
    나갔고 모델은 그 숫자를 달러로 읽었다. 인자를 빠뜨리면 TypeError 로
    즉시 드러나는 편이 낫다.

    포맷은 `report_writer` 의 것을 그대로 쓴다. 같은 규칙을 두 곳에 따로
    구현한 탓에 한쪽만 고쳐지고 이쪽이 남아 있었다 (§1.4 의 '$333605.94B').
    """
    from backend.services.markets import get_market
    from backend.services.report_writer import _fmt_price

    cur = get_market(market).currency

    if not holdings:
        return "포트폴리오 없음"
    names = _company_names(holdings.keys())
    lines = []
    for t, info in holdings.items():
        if t == "CASH":
            continue        # 현금은 없다 (운영자 결정 2026-12-03) — 남은 옛 행도 싣지 않는다
        lines.append(
            f"{_label(t, names)}: {info['q']} sh @ avg {_fmt_price(info.get('avg'), cur)} "
            f"(sector: {info.get('sector', '-')})"
        )
    return "\n".join(lines) if lines else "포트폴리오 없음"


# ── 2단계 파이프라인 실행 ─────────────────────────────────────────────────────

def _resolve_model(ag_id: int, user_model_key: str) -> str:
    """에이전트 ID와 사용자 선택 모델로 실제 모델 ID 결정.
    user_model_key == "haiku" → 전체 haiku (비용 절감 오버라이드)
    user_model_key == "sonnet" → 에이전트 티어에 따라 haiku/sonnet 분기
    """
    if user_model_key == "haiku":
        return MODEL_OPTIONS["haiku"]
    tier = _AGENT_MODEL_TIER.get(ag_id, "sonnet")
    return MODEL_OPTIONS[tier]


def _agents_for(variant: str, ev: str, watchlist_str: str, prev_results: list[str] | None,
                context_limit: int, market: str) -> list[dict]:
    """갈래별 에이전트 목록. 모르는 갈래는 오류다 — 조용히 AI PICK 구성(종목 판정 포함)으로 떨어지지 않게."""
    if variant == VARIANT_PICK:
        return _build_agents(ev, watchlist_str, prev_results=prev_results,
                             context_limit=context_limit, market=market)
    if variant == VARIANT_DIRECT:
        return _build_direct_agents(ev, prev_results=prev_results,
                                    context_limit=context_limit, market=market)
    raise ValueError(f"알 수 없는 시나리오 갈래: {variant!r}")


def _run_parallel_agents(
    selected_ids: list[int],
    ev: str,
    watchlist_str: str,
    model_key: str,
    market_ctx: str,
    news_ctx: str,
    should_cancel: Optional[Callable[[], bool]] = None,
    market: str = "US",
    variant: str = VARIANT_PICK,
) -> dict[int, tuple[str, float]]:
    """Phase 1: 선택된 에이전트를 컨텍스트 없이 병렬 실행.

    취소되면 아직 시작하지 않은 에이전트는 건너뛰고, 진행 중인 것은
    스트리밍 도중 스스로 멈춘다.
    """
    all_agents = _agents_for(variant, ev, watchlist_str, [], CONTEXT_CHAR_LIMIT, market)
    agent_map = {a["id"]: a for a in all_agents if a["id"] in selected_ids}

    results: dict[int, tuple[str, float]] = {}

    def _call(ag: dict):
        t0 = time.time()
        if should_cancel is not None and should_cancel():
            # 큐에서 대기하다 취소된 에이전트 — LLM 을 부르지 않고 끝낸다.
            return ag["id"], "[취소됨]", 0.0
        try:
            # 시장 지표는 **전원**에게 준다. 예전에는 이 한 줄이 뉴스와 시장
            # 지표를 함께 막아서, 9개 중 2개만 지수·섹터·거시를 받았다.
            # 나머지 7개는 빈 문자열을 받았는데 그건 '데이터 없음' 이 아니라
            # 아무 지시도 아니라서, 모델이 기억으로 채웠다 — 판정 카드가
            # KOSPI 를 2,800 이라고 썼고 실제는 7,034 였다.
            ctx = market_ctx
            if ag.get("inject_perplexity") and news_ctx:
                ctx = ctx + "\n\n" + news_ctx
            model = _resolve_model(ag["id"], model_key)
            text = call_claude(ag["prompt"], model, ag["max_tokens"], perplexity_ctx=ctx,
                               should_cancel=should_cancel)
            return ag["id"], text, time.time() - t0
        except JobCancelled:
            return ag["id"], "[취소됨]", time.time() - t0
        except Exception as exc:
            return ag["id"], f"[오류: {exc}]", time.time() - t0

    with ThreadPoolExecutor(max_workers=min(len(agent_map), 6)) as executor:
        futures = [executor.submit(_call, ag) for ag in agent_map.values()]
        for f in as_completed(futures):
            ag_id, text, t = f.result()
            results[ag_id] = (text, round(t, 2))

    return results


def _run_contextual_agents(
    selected_ids: list[int],
    ev: str,
    watchlist_str: str,
    model_key: str,
    context_texts: list[str],
    market_ctx: str,
    news_ctx: str,
    should_cancel: Optional[Callable[[], bool]] = None,
    market: str = "US",
    variant: str = VARIANT_PICK,
) -> dict[int, tuple[str, float]]:
    """Phase 2: Phase 1 결과를 컨텍스트로 받아 순차 실행 (agents 8, 9)."""
    all_agents = _agents_for(variant, ev, watchlist_str, context_texts, PHASE2_CONTEXT_LIMIT, market)
    agent_map = {a["id"]: a for a in all_agents if a["id"] in selected_ids}

    results: dict[int, tuple[str, float]] = {}
    for ag_id in sorted(selected_ids):
        if ag_id not in agent_map:
            continue
        ag = agent_map[ag_id]
        t0 = time.time()
        # 순차 실행이라 남은 에이전트를 그냥 건너뛰면 된다.
        if should_cancel is not None and should_cancel():
            raise JobCancelled()
        try:
            # 시장 지표는 **전원**에게 준다. 예전에는 이 한 줄이 뉴스와 시장
            # 지표를 함께 막아서, 9개 중 2개만 지수·섹터·거시를 받았다.
            # 나머지 7개는 빈 문자열을 받았는데 그건 '데이터 없음' 이 아니라
            # 아무 지시도 아니라서, 모델이 기억으로 채웠다 — 판정 카드가
            # KOSPI 를 2,800 이라고 썼고 실제는 7,034 였다.
            ctx = market_ctx
            if ag.get("inject_perplexity") and news_ctx:
                ctx = ctx + "\n\n" + news_ctx
            model = _resolve_model(ag_id, model_key)
            text = call_claude(ag["prompt"], model, ag["max_tokens"], perplexity_ctx=ctx,
                               should_cancel=should_cancel)
        except JobCancelled:
            raise
        except Exception as exc:
            text = f"[오류: {exc}]"
        results[ag_id] = (text, round(time.time() - t0, 2))

    return results


def run_macro_agents(
    event: str,
    tickers: list[str],
    model_key: str = "sonnet",
    mode: str = "fast",
    should_cancel: Optional[Callable[[], bool]] = None,
    market: str = "US",
    require_news: bool = False,
    variant: str = VARIANT_PICK,
) -> list[dict]:
    """
    `variant` — VARIANT_PICK(기본, AI PICK 의 9-에이전트 구성) · VARIANT_DIRECT(직접 시나리오:
    산업·요인 설명만, `tickers` 를 쓰지 않는다). 위 `DIRECT_ANALYSIS_MODES` 주석 참고.

    기본 분석(model_key=haiku): Claude Haiku (전체 에이전트)
    심층 분석(model_key=sonnet): 에이전트 티어에 따라 Haiku/Sonnet 자동 분기 (_AGENT_MODEL_TIER)
    Phase 1 (id ≤ 7): 병렬 독립 분석
    Phase 2 (id > 7): Phase 1 전체 결과를 컨텍스트로 순차 종합

    모델 제공자는 고를 수 없다. GPT 경로가 도달 불가여서 삭제했고, `provider`
    인자도 호출부와 함께 없앴다.

    **두 번째 인자는 `portfolio: dict` 였다.** 호출자의 `holdings` 를 그대로 받아
    수량·평균단가·섹터까지 프롬프트에 실었다. 그 순간 같은 이벤트를 물어도
    사용자마다 다른 답이 나가고(개별성), 프롬프트에 그 사람의 재산상황이 담긴다.
    지금은 **조회자가 직접 입력한 티커 목록**만 받는다 — 수량도 단가도 없다.
    같은 목록이면 누가 넣어도 같은 결과가 나온다.

    뉴스 검색이 (재시도 뒤에도) 실패하면 뉴스를 받는 에이전트에 `news_unavailable` 를 달고 본문 머리에
    근거 없음 한 줄을 붙인다 — 결과 머리 표시는 `scenario_news_fields(결과)` 로 만든다.
    `require_news=True` 면 그때 **에이전트를 부르기 전에** `NewsUnavailable` 를 올린다 (AI PICK 이
    공용 결과를 근거 없이 만들지 않으려고 쓴다 — 모델 비용이 나가기 전이다).
    """
    effective_model_key = model_key  # haiku → 전체 Haiku; sonnet → _AGENT_MODEL_TIER 분기

    if variant == VARIANT_DIRECT:
        # 종목 판정이 없는 갈래 — 종목 목록은 프롬프트 어디에도 싣지 않는다 (회사명 조회도 하지 않는다).
        if tickers:
            logger.warning("직접 시나리오(%s): 종목 %d개가 넘어왔지만 쓰지 않는다", market, len(tickers))
        selected_ids = DIRECT_ANALYSIS_MODES.get(mode, DIRECT_ANALYSIS_MODES["fast"])
        watchlist_str = ""
    elif variant == VARIANT_PICK:
        selected_ids = ANALYSIS_MODES.get(mode, ANALYSIS_MODES["fast"])
        watchlist_str = _format_watchlist(tickers, market)
    else:
        raise ValueError(f"알 수 없는 시나리오 갈래: {variant!r}")

    def _check() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    # Pre-phase: yfinance로 시장 지표 + Perplexity로 뉴스 수집.
    # **따로 들고 다닌다.** 시장 지표는 모든 에이전트에게, 뉴스는 필요한
    # 에이전트에게만 간다. 한 문자열로 합쳐 두면 하나를 막을 때 나머지가
    # 딸려 간다.
    _check()
    market_ctx = gather_yfinance_market_data(market)
    # 검색이 (재시도 뒤에도) 실패했는지 기록한다 — 뉴스를 받는 에이전트에 표시한다 (아래).
    from backend.services import perplexity
    with perplexity.tracking(should_cancel=should_cancel) as news_log:
        if variant == VARIANT_DIRECT:
            news_ctx = gather_news_block(event, market, variant=VARIANT_DIRECT)
        else:
            news_ctx = gather_news_block(event, market)
    _check()
    all_agents = _agents_for(variant, event, watchlist_str, None, CONTEXT_CHAR_LIMIT, market)
    news_ids = {ag["id"] for ag in all_agents
                if ag.get("inject_perplexity") and ag["id"] in selected_ids}
    news_unavailable = bool(news_ids) and perplexity.evidence_missing(news_log)
    if news_unavailable:
        if require_news:
            raise NewsUnavailable(f"뉴스 검색 실패 {news_log.failures}")
        logger.warning("시나리오(%s): 뉴스 검색 실패 %s — 뉴스를 받는 에이전트와 결과 머리에 근거 없음을 적는다",
                       market, news_log.failures)

    phase1_ids = [i for i in selected_ids if i <= 7]
    phase2_ids = [i for i in selected_ids if i > 7]
    all_results: dict[int, tuple[str, float]] = {}

    if phase1_ids:
        all_results.update(
            _run_parallel_agents(phase1_ids, event, watchlist_str, effective_model_key,
                                 market_ctx, news_ctx, should_cancel, market, variant)
        )
    _check()

    if phase2_ids:
        p1_texts = [
            all_results[i][0] for i in sorted(phase1_ids)
            if i in all_results and not all_results[i][0].startswith("[오류")
        ]
        all_results.update(
            _run_contextual_agents(phase2_ids, event, watchlist_str, effective_model_key,
                                   p1_texts, market_ctx, news_ctx, should_cancel, market, variant)
        )
    _check()

    # 표현 규칙의 사후 점검 (운영자 결정 2026-12-07) — 지시형·보유 전제 표현이 남았으면 경고만.
    # 직접 작성과 AI PICK(scenario_picks.generate_one) 둘 다 여기를 지난다.
    kr_names = _kr_stock_names() if variant == VARIANT_DIRECT else []
    for ag_id, (text, _secs) in all_results.items():
        if text and not text.startswith("[오류"):
            opinion_tone_pass(text, f"시나리오 에이전트 #{ag_id}({market})")
            if variant == VARIANT_DIRECT:
                off = check_direct_scope(text, kr_names)
                if off:
                    logger.warning("직접 시나리오 에이전트 #%d(%s): 범위 밖 표현이 남았다 — %d건 %s",
                                   ag_id, market, len(off), off[:8])

    out = [
        {
            "id":      ag["id"],
            "name":    ag["label"],
            "text":    all_results.get(ag["id"], ("[오류: 결과 없음]", 0.0))[0],
            "elapsed": all_results.get(ag["id"], ("[오류: 결과 없음]", 0.0))[1],
            "ok":      not all_results.get(ag["id"], ("[오류: 결과 없음]", 0.0))[0].startswith("[오류"),
        }
        for ag in all_agents if ag["id"] in selected_ids
    ]
    if news_unavailable:
        _mark_news_unavailable(out, news_ids)
    return out


class NewsUnavailable(RuntimeError):
    """`run_macro_agents(require_news=True)` 에서 뉴스 검색이 실패했다 — 에이전트는 부르지 않았다."""


def _mark_news_unavailable(agents: list[dict], news_ids: set) -> None:
    """뉴스를 받기로 된 에이전트에 `news_unavailable` 를 달고, 본문이 있으면 머리에 근거 없음 한 줄을 붙인다.

    본문 표시는 **뉴스를 받는 에이전트**(이벤트 분석·시장 반응 전망)에만 한다 — 그 둘이 뉴스 없이 쓴
    것이다. 판정(9)·종목 영향(8)은 화면이 JSON 을 표로 그리므로 본문에 붙이지 않는다(파싱이 깨진다).
    그 둘을 포함한 결과 전체의 표시는 결과 머리(`scenario_news_fields`)가 한다 — 에이전트 카드는
    기본으로 접혀 있다. 오류·취소된 에이전트는 플래그만 달고 본문은 건드리지 않는다.
    """
    from backend.services.perplexity import NO_EVIDENCE_NOTICE
    for a in agents:
        if a.get("id") not in news_ids:
            continue
        a["news_unavailable"] = True
        text = a.get("text") or ""
        if a.get("ok") and not text.startswith("[취소됨]"):
            a["text"] = f"> {NO_EVIDENCE_NOTICE}\n\n{text}"


def scenario_news_fields(agents: list[dict]) -> dict:
    """시나리오 결과 머리에 둘 근거 표시 — `{"news_unavailable": bool, "news_notice": 문장|None}`.

    직접 작성(routers/macro)과 AI PICK(scenario_picks.generate_one)이 결과 dict 에 펼쳐 넣는다.
    화면은 `news_unavailable` 이면 에이전트 목록 위에 `news_notice` 를 늘 보이게 그린다.
    """
    from backend.services.perplexity import NO_EVIDENCE_NOTICE
    missing = any(a.get("news_unavailable") for a in agents or [])
    return {"news_unavailable": missing, "news_notice": NO_EVIDENCE_NOTICE if missing else None}


# ── Final Verdict JSON 파싱 ───────────────────────────────────────────────────

def parse_verdict_cards(raw_text: str) -> list[dict] | None:
    """판정 카드 JSON 파싱. 온전한 파싱 → 잘린 JSON 복구 → 실패 시 None.

    앞 두 단계의 실패는 **설계된 폴백**이다. 모델 출력이 토큰 한도에서 잘리는
    일이 흔해서 복구 경로를 따로 둔 것이라, 1단계 실패는 정상 동작에 가깝다.
    그래서 그 둘은 `debug` 로 남긴다 — `warning` 으로 올리면 정상 상황에서
    경고가 쏟아지고, 그러면 아무도 경고를 안 본다.

    반면 **둘 다 실패한 것**은 다르다. 그때는 판정 카드가 통째로 없는 리포트가
    나가고, 호출자는 `None` 을 받아 그 섹션을 비운다. 그건 남긴다.
    """
    VALID_COLORS = {"danger", "warning", "success", "info"}

    def _normalize(cards: list[dict]) -> list[dict]:
        for c in cards:
            if c.get("color") not in VALID_COLORS:
                c["color"] = "info"
        return cards

    try:
        match = re.search(r"\{.*\}", raw_text, re.DOTALL)
        if match:
            data = json.loads(match.group())
            cards = data.get("cards", [])
            if isinstance(cards, list) and cards:
                return _normalize(cards)
    except Exception:
        logger.debug("판정 카드 JSON 파싱 실패 — 잘린 JSON 복구를 시도한다",
                     exc_info=True)

    # 잘린 JSON 부분 복구
    try:
        recovered = []
        depth, start = 0, None
        for i, ch in enumerate(raw_text):
            if ch == "{":
                depth += 1
                if depth == 2:
                    start = i
            elif ch == "}":
                if depth == 2 and start is not None:
                    chunk = raw_text[start:i + 1]
                    if '"title"' in chunk:
                        try:
                            obj = json.loads(chunk)
                            if "title" in obj:
                                recovered.append(obj)
                        except Exception:
                            # 조각 단위 복구다. 못 읽는 조각이 섞여 있는 것이
                            # 이 경로의 전제라 건너뛰는 것이 맞다.
                            logger.debug("판정 카드 조각 복구 실패", exc_info=True)
                    start = None
                depth -= 1
        if recovered:
            return _normalize(recovered)
    except Exception:
        logger.debug("잘린 판정 카드 복구 경로 자체가 실패", exc_info=True)

    # 여기까지 왔으면 카드가 하나도 없다. 호출자는 None 을 받아 그 섹션을
    # 비우는데, 화면에서는 '판정이 없는 리포트' 와 '판정을 못 읽은 리포트' 가
    # 똑같이 보인다. 둘을 구별할 수 있는 곳은 여기뿐이다.
    logger.warning("판정 카드를 파싱하지 못했다 — 리포트에서 판정 섹션이 빈다 (%d자)",
                   len(raw_text or ""))
    return None


def parse_ticker_impacts(raw_text: str) -> list[dict] | None:
    """종목별 이벤트 영향 JSON 파싱. 실패하면 None.

    예전 이름은 `parse_portfolio_actions` 였다. 담기는 내용이 보유 종목별
    매수/매도 지시에서 '입력된 종목별 영향 서술' 로 바뀌었고, 이름이 옛
    뜻을 계속 주장하면 다음 사람이 그대로 되돌린다.

    카드 쪽과 달리 **복구 경로가 없다.** 한 번 실패하면 그걸로 끝이고,
    사용자는 영향 표가 없는 리포트를 받는다. 그래서 `debug` 가 아니라
    `warning` 이다 — 여기가 유일한 신호다.
    """
    try:
        match = re.search(r"\[.*\]", raw_text, re.DOTALL)
        if match:
            impacts = json.loads(match.group())
            if isinstance(impacts, list):
                return impacts
        logger.warning("종목별 영향 JSON 배열을 찾지 못했다 (%d자)", len(raw_text or ""))
    except Exception:
        logger.warning("종목별 영향 파싱 실패 — 영향 표가 빈다 (%d자)",
                       len(raw_text or ""), exc_info=True)
    return None


# ── AI Analyst 실시간 피드백 ──────────────────────────────────────────────────

# 보유 종목의 섹터는 영문 GICS 이름으로 저장된다("Technology", "Communication
# Services" — yfinance·FMP 가 주는 값). 그걸 그대로 프롬프트에 넣으니 한국어 피드백
# 문장 안에 영문 섹터명이 섞였다 (ISSUES L-2). 시장 정의의 섹터 키로 옮긴 뒤
# `markets.sector_label` 로 한글화한다 — 섹터 ETF 등락도 같은 키로 찾는다.
#
# 영문 표기 접기는 `sector_lookup.normalize_sector`(GICS 표준명)가 하고, 이 표는 그
# 표준명 → 키만 담는다. TODO(통합): markets.py 의 SECTOR_LABEL_KO 옆으로 옮길 수 있다.
_GICS_SECTOR_KEY: dict[str, str] = {
    "Technology":             "TECHNOLOGY",
    "Financials":             "FINANCIALS",
    "Communication Services": "COMMUNICATION",
    "Consumer Discretionary": "CONSUMER_DISC",
    "Healthcare":             "HEALTHCARE",
    "Industrials":            "INDUSTRIALS",
    "Consumer Staples":       "CONSUMER_STAPLES",
    "Energy":                 "ENERGY",
    "Utilities":              "UTILITIES",
    "Materials":              "MATERIALS",
    "Real Estate":            "REAL_ESTATE",
}


def sector_key(raw: "str | None") -> "str | None":
    """보유 종목의 섹터 문자열 → 시장 정의의 섹터 키 (`TECHNOLOGY` …). 모르면 None."""
    s = (raw or "").strip()
    if not s:
        return None
    from backend.services.markets import SECTOR_LABEL_KO
    if s.upper() in SECTOR_LABEL_KO:
        return s.upper()
    try:
        from backend.services.sector_lookup import normalize_sector
        g = normalize_sector(s)
    except Exception:
        logger.warning("섹터 표기 정규화 실패 (%r) — 원문으로 찾는다", s, exc_info=True)
        g = s
    if g in _GICS_SECTOR_KEY:
        return _GICS_SECTOR_KEY[g]
    # "Tech" 처럼 줄인 표기 — 키의 단어와 한쪽이 다른 쪽을 포함하면 같다고 본다
    # (예전 라우터의 ETF 대조 규칙을 그대로 옮긴 것).
    low = s.lower()
    if len(low) < 4:
        return None
    for key in SECTOR_LABEL_KO:
        words = key.lower().replace("_", " ")
        if words in low or low in words:
            return key
    return None


def sector_name_ko(raw: "str | None") -> str:
    """보유 종목 섹터 → 한국어 이름. 키를 모르면 원문, 비었으면 '섹터 미확인'."""
    key = sector_key(raw)
    if key:
        from backend.services.markets import sector_label
        return sector_label(key)
    return (raw or "").strip() or "섹터 미확인"


# 변동성 지수 등급 경계 (하한, 등급). **두 시장에 같은 값을 쓴다.**
#
# 20·30 은 VIX 의 관행 경계다. VKOSPI 에도 맞는지는 두 지수의 일별 종가 분포를
# 같은 구간(VKOSPI 이력이 있는 2013-08 이후)으로 잘라 비교해서 정했다
# (2026-09-17 측정 · VIX 야후 ^VIX · VKOSPI 인베스팅 956761):
#
#   분포의 몸통이 거의 같다 — 사분위 VIX 13.5/16.2/20.5 · VKOSPI 13.4/16.3/20.6.
#   20 의 백분위 VIX 73.5 · VKOSPI 72.6,  30 의 백분위 VIX 95.2 · VKOSPI 91.0.
#
# 즉 같은 숫자가 각자의 이력에서 같은 자리를 가리킨다. 30 의 차이는 2025–26 년
# VKOSPI 가 장기간 30 위에 머문 데서 온다 (2024 년까지만 자르면 VIX 95.0 ·
# VKOSPI 97.3 으로 방향이 반대다). 다시 재려면 두 출처의 일별 종가를 같은 구간으로
# 잘라 사분위와 `(s < 20).mean()` · `(s < 30).mean()` 을 비교한다.
_VOL_BANDS: tuple[tuple[float, str], ...] = ((30.0, "위험"), (20.0, "주의"))


def _analyst_feedback_prompt(
    vix: "float | None",
    portfolio_beta: "float | None",
    today_chg_pct: "float | None",
    sector_summary: str,
    is_portfolio_sectors: bool,
    market: str,
) -> str:
    """`get_ai_analyst_feedback` 가 모델에 보내는 문자열. 바깥을 보지 않는다.

    `vix` 는 **그 시장의** 변동성 지수 값이다 (US VIX · KR VKOSPI). 인자 이름은
    호출부(`metrics["vix"]` · `LiveMetrics.vix`)와 맞춰 두었다.
    """
    label = _vol_label(market)
    # 표현 규칙은 전날 브리핑과 같은 문장이다 (운영자 지시 2026-11-30 — 매매 지시가 아니라
    # '점검해 볼 거리' 로). 사본을 두 벌 두면 한쪽만 고쳐진다.
    from backend.services.daily_report import REVIEW_TONE_RULE

    # 변동성 지수도 베타와 같은 규칙을 받는다. 예전에는 `float` 만 받아서, 호출부가
    # 조회 실패를 18.0(장기 평균)이나 20.0 같은 상수로 메워 넘겨야 했다.
    # 그 값이 프롬프트에 실측처럼 실리면 모델은 '변동성 정상' 을 근거로
    # 리스크를 서술한다 — 아무도 지수를 못 읽었는데도 (§1.3a·B4).
    if vix is None:
        vol_line = f"- {label} 지수: 산출 불가 ({label} 수준이나 변동성 국면은 언급하지 말 것)"
    else:
        # 등급은 **적힌 숫자**로 가른다. 원값으로 가르면 19.97 이 "20.0 (정상)",
        # 20.0 이 "20.0 (주의)" 로 나가 같은 숫자에 두 등급이 붙는다.
        shown = f"{vix:.1f}"
        grade = next((g for floor, g in _VOL_BANDS if float(shown) >= floor), "정상")
        vol_line = f"- {label} 지수: {shown} ({grade})"
    # 베타를 못 구했으면 '1.00' 이라고 단정하지 않는다. 1.0 은 '시장과 동일하게
    # 움직인다'는 판단이라, 모르는 것을 아는 것처럼 적으면 모델이 그 전제로
    # 리스크를 서술한다.
    beta_line = (f"- 포트폴리오 베타: {portfolio_beta:.2f}"
                 if portfolio_beta is not None else
                 "- 포트폴리오 베타: 산출 불가 (베타는 언급하지 말 것)")
    # 변동률도 같다. `+0.00%` 는 '보합' 이라는 관측이지 '모름' 이 아니다 —
    # 모델은 그걸 근거로 "오늘은 큰 움직임이 없었다" 를 쓴다 (§1.3a).
    # 그리고 `float` 로 선언해 둔 탓에 `None` 이 오면 여기서 TypeError 가 나고
    # 이 라우트에는 try/except 가 없어 그대로 500 이 됐다.
    chg_line = (f"- 오늘 포트폴리오 변동률: {today_chg_pct:+.2f}%"
                if today_chg_pct is not None else
                "- 오늘 포트폴리오 변동률: 산출 불가 (오늘 등락은 언급하지 말 것)")

    if is_portfolio_sectors:
        return f"""다음 데이터를 바탕으로 투자자에게 3~4문장(120자 이내)의 포트폴리오 섹터 분석 피드백을 한국어로 작성해줘.
보유 섹터의 오늘 흐름과 리스크를 관찰 기반 코멘트 톤으로, 구체적 수치를 인용해서 작성해.

{vol_line}
{beta_line}
{chg_line}
- 보유 섹터 비중 및 오늘 변동: {sector_summary}

{REVIEW_TONE_RULE}마지막 문장은 '점검해 볼 점' 으로 맺어라 (예: "~ 비중을 다시 확인해 보는 것도 방법입니다").
출력은 텍스트 3~4문장만, 따옴표나 마크다운 없이. 보유 섹터를 중심으로 분석할 것."""
    # 예전 문구는 '매매 방향성 피드백' 이었다 — 그 이름이 매수·매도 지시를 부른다.
    return f"""다음 데이터를 바탕으로 투자자에게 1~2문장(80자 이내)의 간결한 점검 포인트 피드백을 한국어로 작성해줘.
조언이 아닌 관찰 기반 코멘트 톤으로, 구체적 수치를 인용해서 작성해.

{vol_line}
{beta_line}
{chg_line}
- 주도 섹터(1일): {sector_summary}

{REVIEW_TONE_RULE}출력은 텍스트 1~2문장만, 따옴표나 마크다운 없이."""


def get_ai_analyst_feedback(
    vix: "float | None",
    portfolio_beta: "float | None",
    today_chg_pct: "float | None",
    sector_summary: str,
    is_portfolio_sectors: bool = False,
    *,
    market: str,
) -> str:
    """포트폴리오 AI 피드백. `vix` 는 그 시장의 변동성 지수 값이다.

    `market` 에 기본값을 두지 않는다 (`_format_portfolio` 와 같은 이유). 이
    함수가 시장을 모르면 지수 이름을 붙일 수 없고, 한동안 실제로 그랬다 —
    한국 포트폴리오 피드백에도 'VIX 지수' 라는 이름이 붙었다. 빠뜨린 호출부는
    기본값으로 조용히 미국이 되는 대신 TypeError 로 드러난다.
    """
    if not ANTHROPIC_API_KEY:
        return "ANTHROPIC_API_KEY 미설정"
    prompt = _analyst_feedback_prompt(vix, portfolio_beta, today_chg_pct,
                                      sector_summary, is_portfolio_sectors, market)
    # 표현 규칙의 사후 점검 — 고정 권유 표현은 바꾸고 남은 것은 경고만 (막지 않는다).
    from backend.services.daily_report import review_tone_pass
    return review_tone_pass(call_claude(prompt, MODEL_OPTIONS["haiku"], 1200),
                            f"AI 피드백({market})")


# ── 데일리 브리프 생성 ────────────────────────────────────────────────────────

def _review_tone_rule() -> str:
    """전날 브리핑과 같은 표현 규칙 (`daily_report.REVIEW_TONE_RULE`, 운영자 지시 2026-11-30)."""
    from backend.services.daily_report import REVIEW_TONE_RULE
    return REVIEW_TONE_RULE


def generate_daily_brief(
    holdings: dict,
    price_data: dict,
    news_items: list[dict],
    market: str,
) -> str:
    """Claude Haiku로 월가 스타일 데일리 브리프 마크다운 생성.

    `market` 은 필수다 — 이 브리프의 금액 표기와 거시지표가 여기서 갈린다.
    거시지표는 `build_macro_block` 이 시장에 맞는 것을 준다. 호출자가
    FRED 를 직접 넘기던 때에는 한국 브리프도 연준 금리를 근거로 받았다.
    """
    from backend.services.markets import get_market, normalize as normalize_market
    from backend.services.report_writer import _fmt_price

    if not ANTHROPIC_API_KEY:
        return "ANTHROPIC_API_KEY 미설정"

    cur = get_market(market).currency
    holdings_summary = _format_portfolio(holdings, market)
    names = _company_names(set(holdings) | set(price_data))

    # 금액은 전부 계산해서 넘긴다. 비율만 주면 모델이 수량을 곱해 금액을
    # 지어내는데 그 산술이 틀린다 — 실측으로 1일 손익 +₩10,239 를
    # +₩688,000 으로, 총자산 ₩24,480,000 을 ₩13,350,000 으로 썼다.
    price_lines = []
    for t, d in price_data.items():
        # 값이 없으면 0 을 적지 않는다. '0.00%' 는 '보합' 이지 '모름' 이 아니고,
        # 모델은 그 차이를 알 수 없다 (§1.3).
        chg = d.get("chg_pct")
        pnl = d.get("pnl_pct")
        day_pnl = d.get("day_pnl")
        chg_str = f"{chg:+.2f}%" if chg is not None else "전일 대비 불명"
        pnl_str = f"{pnl:+.2f}%" if pnl is not None else "불명"
        day_str = _fmt_price(day_pnl, cur) if day_pnl is not None else "불명"
        price_lines.append(
            f"  {_label(t, names)}: {_fmt_price(d.get('price'), cur)} ({chg_str})"
            f" | 평가액 {_fmt_price(d.get('pos_val'), cur)}"
            f" | 1일 손익 {day_str}"
            f" | 누적 P&L {pnl_str}"
        )
    price_block = "\n".join(price_lines) if price_lines else "  (데이터 없음)"

    # 이 수치가 어느 세션의 것인지 적는다. 리포트는 오늘 만들지만 종가가
    # 확정된 마지막 거래일은 어제일 수 있다 — 안 적으면 모델이 전 거래일
    # 등락을 "오늘" 로 서술한다. 한국은 특히 갈린다(KRX·NYSE 캘린더가 다르다).
    sessions = {d["as_of"] for d in price_data.values() if d.get("as_of")}
    # 제목 날짜도 같은 세션을 쓴다. 본문은 09-10 장을 서술하는데 제목만
    # 오늘(09-11)이면 독자는 오늘 장이 끝난 줄로 읽는다.
    brief_date = sessions.copy().pop() if len(sessions) == 1 else _today()
    # 거시지표는 **같은 날짜가 아니다.** 환율·금리는 조회 시점의 현재값이고
    # 위 표는 확정 종가라, 장중에 돌리면 두 블록이 하루 어긋난다. 실측으로
    # 09-10 종가 브리프에 09-11 장중 환율 1,347원이 근거로 실렸다. 한쪽만
    # 날짜를 붙이면 나머지도 같은 날로 읽힌다.
    _macro_note = " 아래 거시지표는 조회 시점의 현재값이라 이 날짜와 다를 수 있습니다."
    if len(sessions) == 1:
        session_line = (f"\n위 수치는 {brief_date} 종가 기준입니다. 그 날짜로 서술하세요."
                        + _macro_note)
    elif sessions:
        session_line = (f"\n종목마다 기준일이 다릅니다 ({', '.join(sorted(sessions))})."
                        " 한 날짜로 뭉뚱그리지 마세요." + _macro_note)
    else:
        session_line = ""

    # 합계의 기준은 `price_data` 가 아니라 **보유 종목**이다. 가격을 못 받은
    # 종목은 조립부에서 통째로 빠지므로, price_data 만 보고 더하면 그 종목이
    # 없었던 것처럼 평가액이 줄어든다 — 빠졌다는 사실은 프롬프트 어디에도
    # 없어서 모델이 알 방법이 없다 (§1.3·B3). 현금은 없다 (운영자 결정 2026-12-03).
    held     = [t for t in holdings if t != "CASH"]

    def _missing(field: str) -> list[str]:
        return [t for t in held if (price_data.get(t) or {}).get(field) is None]

    def _sum(field: str) -> float:
        return sum(float(price_data[t][field]) for t in held)

    no_val = _missing("pos_val")
    no_pnl = _missing("day_pnl")

    if no_val:
        # 종목 줄은 `평가액 —` 로 나간다. 여기서 남은 것만 더해 '보유 평가액' 이라고
        # 적으면 같은 프롬프트 안에서 두 줄이 서로 다른 말을 하게 된다.
        total_line = f"  보유 평가액: {', '.join(no_val)} 의 평가액이 없어 합산 불가"
    else:
        total_line = f"  보유 평가액 {_fmt_price(_sum('pos_val'), cur)}"

    # 보유가 있을 때만 손익 합계를 붙인다. 보유가 없는데 `₩0` 을 적으면
    # '오늘 손익 0' 이라는 관측이 되는데, 실제로는 더할 것이 없었을 뿐이다
    # (§1.3a). 예전에는 `if not held: pass` 로 써서 예외를 삼키는 자리처럼
    # 보였다 — 삼키는 게 아니라 붙일 것이 없는 경우다.
    if held:
        if no_pnl:
            total_line += f"  ·  오늘 손익 합계: {', '.join(no_pnl)} 데이터 없음 — 합산 불가"
        else:
            total_line += f"  ·  오늘 손익 합계 {_fmt_price(_sum('day_pnl'), cur)}"

    # `get_portfolio_news` 는 `headline` 키를 준다. 여기서는 `n['title']` 을
    # 읽고 있었고, 그건 **뉴스가 하나라도 있으면 KeyError → 500** 이다.
    # 테스트가 news_items=[] 로만 돌려서 드러나지 않았다. 생산자가 주는
    # 이름을 확인하지 않고 짐작한 결과다.
    #
    # `title` 도 받아 준다 — 이 리포에서 뉴스 항목 모양이 이미 한 번 바뀌었다.
    # 다만 조용히 넘기지는 않는다. 제목이 없어 버린 항목은 로그에 남긴다.
    #
    # 시각: `datetime` 은 유닉스 초다. 예전에는 그 숫자를 그대로 `(1795397400)` 로 적었다 —
    # 모델도 사람도 읽을 수 없고 시간대도 없었다. `daily_report` 와 같은 표기(`11/26 15:42 ET`
    # · `KST`)로 적고, 못 읽으면 '시각 미상' 으로 **표시**한다. 기준 세션이 있으면 그 종목 시장
    # 마감 + 유예 뒤 기사는 뺀다 — 이 브리프의 총평·주목 종목은 그 세션 등락의 원인을 묻는다.
    from datetime import date as _date
    from backend.services.daily_report import (
        _news_epoch, _news_time_label, _session_close_cutoff,
    )
    news_lines, dropped, late = [], 0, 0
    for n in news_items:
        if len(news_lines) >= 8:
            break
        headline = n.get("headline") or n.get("title")
        if not headline:
            dropped += 1
            continue
        tag = n.get("ticker", "?")
        ts = _news_epoch(n.get("datetime"))
        sess = (price_data.get(tag) or {}).get("as_of") or (brief_date if len(sessions) == 1 else None)
        after = ""
        if ts is not None and sess:
            try:
                sess_d = _date.fromisoformat(str(sess)[:10])
            except ValueError:
                sess_d = None
            if sess_d is not None:
                close_ts, cutoff_ts = _session_close_cutoff(tag, sess_d, market)
                if ts > cutoff_ts:
                    late += 1
                    continue
                # 마감 뒤(유예 안) — 장 마감 후 실적·공시. 그 세션 등락의 원인이 아니라고
                # 그 줄에 적는다 (daily_report 는 따로 블록을 둔다 — `_AFTER_CLOSE_HEADER`).
                if ts > close_ts:
                    after = " · 장 마감 뒤 보도 — 오늘 등락의 원인으로 쓰지 말 것"
        news_lines.append(f"  - [{tag}] {headline} ({_news_time_label(ts, tag, market)}{after})")
    if dropped:
        logger.warning("뉴스 %d건에 제목이 없어 제외했다 (키 목록이 바뀌었을 수 있다)",
                       dropped)
    if late:
        logger.info("브리프 뉴스: 기준 세션 마감 뒤 기사 %d건 제외", late)
    top_news = "\n".join(news_lines)

    # `build_macro_block` 은 이제 빈 문자열을 돌려주지 않으므로 이 `or` 는
    # 도달하지 않는다. **죽은 코드지만 일부러 남긴다** — 그 보장이 깨지는
    # 순간(새 반환 경로가 생기거나 누가 조용히 "" 를 돌려주면) 매크로 섹션이
    # 흔적 없이 사라지고, 모델은 그 빈자리를 기억으로 메운다. 한 줄로 사는
    # 방어선이라 지우지 않는다. `test_daily_brief_fills_in_when_the_block_is_empty`
    # 가 이 동작을 고정한다.
    macro_block = build_macro_block(market) or "  (거시지표 수집 실패 — 인용하지 마세요)"

    # 관점도 시장을 따른다. 한국 포트폴리오에 '월가 헤지펀드 매니저' 를 씌우면
    # 모델은 나스닥·연준을 축으로 해석하고 코스피 수급이나 외국인 매매는 안
    # 본다 — 거시지표를 FRED 로 주던 것과 같은 형태다. 문구는
    # `daily_report.generate_daily_report` 의 것을 따른다(새로 짓지 않는다).
    persona = (
        "당신은 한국 증권사 리서치센터의 수석 포트폴리오 애널리스트입니다. "
        "코스피·코스닥 수급, 원/달러 환율, 외국인·기관 매매, 국내 업황과 정책을 "
        "축으로 해석합니다. 해외 이슈는 국내 시장에 전이되는 경로로만 다룹니다."
        if normalize_market(market) == "KR" else
        "당신은 월가 톱 헤지펀드의 포트폴리오 매니저입니다."
    )

    # '매크로 헤드업' 은 **위에 준 매크로 지표**만 가리킨다. 예전에는
    # "금리/달러/VIX 흐름" 을 두 시장에 똑같이 물었는데, 이 프롬프트에는 어느
    # 시장에도 VIX 값이 없다(`build_macro_block` 은 FRED·한국은행 지표다).
    # 값 없이 물으면 모델이 채울 곳은 기억뿐이고, 한국 브리프는 거기에 더해
    # 한국 포트폴리오의 변동성을 미국 지수로 물은 셈이었다. 목록을 시장별로
    # 다시 적으면 `build_macro_block` 과 어긋나는 사본이 하나 더 생긴다.
    prompt = f"""{persona}
아래 데이터를 바탕으로 오늘의 포트폴리오 브리프를 작성하세요.

# 포트폴리오
{holdings_summary}

# 오늘의 등락
{price_block}
{total_line}
{session_line}

금액은 위에 계산해 두었습니다. 직접 곱하거나 더해서 새 금액을 만들지 말고
그대로 인용하세요. 없는 값은 '불명' 으로 적혀 있으니 추정하지 마세요.

# 매크로 지표
{macro_block}

# 주요 뉴스
{top_news if top_news else '  (없음)'}

{_review_tone_rule()}
---

# 출력 형식 (마크다운)
**📊 데일리 브리프 — {brief_date}**

## 포트폴리오 총평
(3~4문장: 오늘 전체 등락 원인 분석)

## 주목 종목
(등락 상위/하위 2~3개, 원인 한 줄씩)

## 매크로 헤드업
(위 '매크로 지표' 에 있는 지표의 흐름이 포트폴리오에 미치는 영향 1~2문장. 거기 없는 지표는 끌어오지 말 것)

## 내일 주시 포인트
(구체적인 1~2가지 모니터링 포인트)

---
*본 브리프는 AI 자동 생성 참고용으로, 투자 조언이 아닙니다.*"""

    return call_claude(prompt, MODEL_OPTIONS["haiku"], 1200)
