"""
backend/services/daily_report.py
──────────────────────────────────
데일리 브리프 생성 서비스 (pfp/daily_portfolio_report.py 이식)
"""
from __future__ import annotations

import contextvars
import logging
import os
import re
from datetime import date, datetime, timezone
from typing import Callable

import yfinance as yf

logger = logging.getLogger(__name__)


# 장중 판정이 필요해지면 `market_calendar.is_us_market_open()` 을 쓴다.
# 이 파일에도 `_is_market_open()` 이 있었는데, 주말만 보고 공휴일을 개장으로
# 오판하는 구현이었다 — market_calendar 가 대체한 사본 셋 중 하나다.
# 호출자가 없어 아무 증상이 없었고, 그래서 옮겨지지 않은 채 남아 있었다.


# 시장별 벤치마크. 한국 브리핑에 SPY·VIX 를 붙이면 "내 종목이 S&P 대비
# 언더퍼폼" 같은, 한국 투자자에게 의미가 옅은 서술이 나온다.
_BENCHMARKS = {
    "US": [("SPY", "SPY"), ("VIX", "^VIX"), ("TNX", "^TNX")],
    "KR": [("KOSPI", "^KS11"), ("KOSDAQ", "^KQ11"), ("USDKRW", "USDKRW=X")],
}

# 전날 브리핑 모델 (운영자 결정 2026-12-02: Sonnet 4.6 → Haiku 4.5, 비용 약 1/3).
# 웹검색 대체 호출도 같은 모델이다 — web_search_20250305(기본형)는 Haiku 4.5 에서 쓸 수 있다.
BRIEF_MODEL = "claude-haiku-4-5-20251001"


def _vol_outside_benchmarks(market: str) -> str | None:
    """그 시장 변동성 지수가 `_BENCHMARKS` 로 받아지지 않으면 그 이름, 받아지면 None.

    미국 VIX 는 `^VIX` 로 위 표에 있어 다른 지표와 같은 시세 프레임 · 같은 기준 세션에서
    나온다. 한국 VKOSPI 는 야후에 없어서(`markets.KR` 주석 참고) 표에 넣을 수 없고,
    `market_data.volatility_index` 로 따로 받는다 → `price_data["__VOL"]`.

    이름은 시장 정의에서 읽는다. 여기에 'VKOSPI' 를 적지 않는다.
    """
    from backend.services.markets import get_market
    vi = get_market(market).volatility_index or {}
    bench_syms = {sym for _, sym in _BENCHMARKS.get(market, _BENCHMARKS["US"])}
    if vi.get("symbol") and vi["symbol"] not in bench_syms:
        return vi.get("label")
    return None


def _volatility_entry(market: str) -> dict | None:
    """`price_data["__VOL"]` 한 칸. 값을 못 받았으면 None — 프롬프트가 '데이터 없음' 으로 적는다.

    **기준일을 같이 담는다.** 이 값은 시세 프레임이 아니라 다른 출처의 마지막 행이라,
    브리프가 다루는 세션(`_brief_session`)과 날짜가 같다는 보장이 없다. 날짜를 안
    적으면 모델은 스냅샷과 같은 날로 읽는다.
    """
    try:
        from backend.services.market_data import volatility_index
        vi = volatility_index(market)
    except Exception:
        # `volatility_index` 는 자기 실패를 value=None 으로 돌려준다. 여기로 오는
        # 것은 그 바깥(임포트·시장 정의)이 깨진 경우다.
        logger.warning("변동성 지수 조회가 예외로 끝났다 (market=%s) — 브리프에 없다고 적는다",
                       market, exc_info=True)
        return None
    if vi.get("value") is None:
        return None          # 원인은 volatility_index 가 경고로 남겼다
    return {
        "close":   round(float(vi["value"]), 2),
        "prev":    vi.get("prev_close"),
        "chg_pct": vi.get("change_pct"),
        "as_of":   str(vi["as_of"])[:10] if vi.get("as_of") else None,
    }


# ── 표현 규칙: 매매 지시가 아니라 '점검해 볼 거리' 로 (운영자 지시 2026-11-30) ─────────
#
# 전날 브리핑·AI 피드백은 매매를 직접 지시하거나 권유하는 말투를 쓰지 않는다. 사실·수치·근거는
# 그대로 두고 **행동을 말하는 방식만** 바꾼다 — "검토해 볼 만합니다" · "살펴볼 여지가 있습니다".
# (QA 2026-11-30 미국 브리핑: "현금 비중 34.3%를 활용한 AAPL 단기 모멘텀 추가 편입 … 을 검토할
# 시점이다".) 법정 고지(`disclaimer.py`)는 그대로 붙는다. 규칙 문장은 두 프롬프트가 같이 쓴다 —
# `ai_analysis._analyst_feedback_prompt` 가 이걸 import 한다. 현금 개념이 없어진 뒤(2026-12-03)
# 예시에서 현금 문장을 뺐고, 현금을 지어내지 말라는 줄을 더했다 (자료에 현금 줄이 없다).
REVIEW_TONE_RULE = (
    "표현 규칙 — 매매를 직접 지시하거나 권유하지 마라. 사실·수치·근거는 그대로 두고, 행동은 "
    "'점검해 볼 거리' 로만 제시한다.\n"
    "  나쁜 예: \"AAPL 비중 확대를 권장합니다\" · \"지금 매수하세요\" · \"지금 팔아라\" · "
    "\"비중을 늘려라\" · \"포지션 조정을 권장\" · \"추가 매수할 시점이다\" · "
    "\"NVDA 현재 보유분 50% 매도\" · \"전량 매도\"\n"
    "  좋은 예: \"AAPL 비중을 다시 확인해 보는 것도 방법입니다\" · \"섹터 쏠림 여부를 살펴볼 여지가 "
    "있습니다\" · \"금리 민감도 관점에서 점검해 볼 수 있습니다\" · \"분할 접근을 검토해 볼 만합니다\"\n"
    "  포트폴리오 자료에는 현금(예수금)이 없다 — 보유 종목만 기록한다. 현금 비중·현금 활용을 지어내 "
    "언급하지 마라.\n"
    "  네가 하는 제안은 '추천/권장/권고' 라는 말로 쓰지 마라 — 나쁜 예: \"분할 매수를 추천합니다\" "
    "→ 좋은 예: \"분할 접근을 검토해 볼 만합니다\".\n"
    "  다른 사람의 말(애널리스트 의견·당국 발표·기사 제목)은 고치지 말고 **누가 한 말인지 밝혀 원문 "
    "그대로** 옮겨라 — 예: \"골드만삭스는 '매수' 의견을 유지했다(로이터)\" · \"금융위원회는 레버리지 "
    "ETF 투자 자제를 권고했다\" · 기사 제목은 따옴표 안에 원문 그대로. 그것을 네 권유처럼 바꿔 쓰지 마라.\n"
)

# 생성물에 남은 직접 권유 표현 — **막지도 고치지도 않고 경고만** 남긴다 (`check_review_tone`).
# 자동으로 바꾸던 단계는 지웠다 (운영자 결정 2026-11-30): 제3자 발언·인용·기사 제목("애널리스트는
# 매수 의견을 추천합니다" · "금융위원회는 … 권고한다" · 「…매수 추천합니다」)까지 바꿔 사실을
# 고쳤고, "비추천합니다" 는 "비검토해 볼 만합니다" 가 됐다. 그 몫은 프롬프트 규칙(위)이 맡는다.
# 오탐을 줄이려 활용형을 좁혔다 — '권고함에 따라'(서술) · '확인할 시점이다'(매매가 아닌 행동)는 아니다.
_DIRECT_ADVICE = (
    re.compile(r"(?<!비)(?:추천|권장|권고)(?:합니다|드립니다|한다(?=[\s.,!)」』\"']|$)|드려요)"),
    re.compile(r"(?:매수|매도|편입|매집|손절|익절)(?:하세요|하십시오|하라|해라|하시기 바랍니다)"),
    re.compile(r"(?:사세요|파세요|사라|팔아라)(?=[\s.,!·)]|$)"),
    re.compile(r"비중을\s*(?:늘려라|줄여라|늘리세요|줄이세요|확대하라|축소하라|확대하세요|축소하세요)"),
    re.compile(r"(?:매수|매도|편입|진입|매집|손절|익절|차익\s*실현|비중\s*(?:확대|축소)|담을|살|팔)"
               r"\s*(?:할|해야\s*할)?\s*시점(?:이다|입니다)"),
    re.compile(r"포지션\s*(?:조정|축소|확대)을?\s*(?:권장|권고|추천)"),
    # 보유 전제·지시형 (운영자 결정 2026-12-07 — 시나리오·리포트와 같은 검사, 사본은 여기 하나)
    # "현재 보유분 50% 매도" · "보유 물량의 절반 정리" · "보유분 전량 처분"
    re.compile(r"보유\s*(?:분|물량|주식|지분|포지션)(?:의|을|를)?\s*(?:\d+(?:\.\d+)?\s*%|절반|전량|일부)?\s*"
               r"(?:매도|매수|정리|처분|축소|청산|차익\s*실현)"),
    # "전량 매도" · "전량 정리" — 서술형("전량 매도했다")도 걸린다(경고만)
    re.compile(r"전량\s*(?:매도|정리|처분|청산)"),
    # "사야 할 것" · "팔아야 할 종목"
    re.compile(r"(?:사야|팔아야|매수해야|매도해야)\s*할\s*(?:것|종목|자산)"),
    re.compile(r"(?:정리|처분|청산)(?:하라|해라|하세요|하십시오)"),
)

# 뭉뚱그린 출처 — 브리핑이 매체명 대신 적었다 (QA 2026-11-30 한국: '연합뉴스 계열' · '국내 경제지').
_VAGUE_SOURCES = ("연합뉴스 계열", "국내 경제지", "외신", "업계")


def check_review_tone(text: str) -> list[str]:
    """남아 있는 직접 권유 표현 (중복 없이, 나온 순서). 비면 규칙을 지킨 것이다.

    제3자 발언 안의 표현도 걸릴 수 있다 — 경고만 하므로 그 비용은 로그 한 줄이다."""
    hits: list[str] = []
    for pat in _DIRECT_ADVICE:
        for m in pat.finditer(text or ""):
            if m.group(0) not in hits:
                hits.append(m.group(0))
    return hits


def review_tone_pass(text: str, what: str) -> str:
    """생성 뒤 한 번: 직접 권유 표현이 남았으면 경고로 남긴다. 글은 **그대로** 돌려준다."""
    left = check_review_tone(text or "")
    if left:
        logger.warning("%s: 직접 매매 권유 표현이 남았다 — %s", what, left[:5])
    return text


def _vague_sources(text: str) -> list[str]:
    """'(출처 / 시각)' 자리에 뭉뚱그린 출처가 들어간 곳."""
    return [v for v in _VAGUE_SOURCES
            if re.search(r"\(\s*" + re.escape(v) + r"\s*(?:/|,|\))", text or "")]


_KO_WEEKDAYS = "월화수목금토일"


def session_label(d: date) -> str:
    """브리프 기준 세션의 사람이 읽는 표기 — `2026년 11월 23일 (월)`.

    예전에는 `strftime("… (%a)")` 였다. `%a` 는 프로세스 로캘을 타고 Cloud Run·로컬 모두
    C 로캘이라 `(Mon)` 이 나갔다 — 브리핑 제목·이력·본문 머리에 영어 요일이 섞였다
    (QA 2026-11-25). 요일은 로캘에 묻지 않고 직접 고른다.
    """
    return f"{d.year}년 {d.month:02d}월 {d.day:02d}일 ({_KO_WEEKDAYS[d.weekday()]})"


def _brief_session(market: str, now: datetime | None) -> date:
    """이 브리프가 다루는 세션 — 그 시장에서 **종가가 확정된 마지막 거래일**.

    판정은 market_calendar 에 묻는다. 캘린더가 실패하면(`_holidays_for_year` 는
    예외를 올린다) 그대로 올린다 — 세션을 모르는 채로 만든 브리프는 숫자가 틀려도
    티가 안 난다. 호출부(`routers/reports.py`)가 500 과 사유로 돌려준다.

    한국은 15:30 캘린더가 아니라 16:00 KST 확정 세션이다 (`last_settled_kr_session`) — 저장
    가드가 16:00 전 같은 날 행을 받지 않아, 15:30~16:00 에 만들면 머리는 오늘인데 숫자는 전날
    이었고 뒤처짐 판정도 16:00 기준이라 경고 없이 오늘 세션으로 저장됐다 (2026-11-30 검토).
    """
    from backend.services.market_calendar import (
        ET, KST, last_completed_session, last_settled_kr_session,
    )
    if market == "KR":
        return last_settled_kr_session(now.astimezone(KST) if now is not None else None)
    return last_completed_session(now.astimezone(ET) if now is not None else None)


def brief_session_date(market: str, now: datetime | None = None) -> date:
    """지금 브리핑을 만들면 다룰 세션 (`_brief_session` 의 공개 이름). 실패는 그대로 올린다."""
    return _brief_session(market, now)


# 브리핑 재사용 지문의 형식 — 브리핑 본문 규칙을 크게 바꿔 같은 날 옛 브리핑을 다시 쓰면 안 될 때 올린다.
_BRIEF_REUSE_FORMAT = "v1"


def brief_fingerprint(trade_log: list, market: str, session: date) -> str:
    """같은 세션 브리핑을 다시 만들 필요가 있는지 가르는 지문 (운영자 요청 2026-12-07).

    브리핑은 **그 세션 마감까지의 거래**로 정해지는 보유를 서술한다 (`_session_holdings`). 그래서
    세션 날짜 이하의 원장 행(날짜·종목·유형·수량·가격)만 넣는다 — 세션 뒤(오늘)의 매매는 그 세션
    브리핑을 바꾸지 않으므로 지문도 그대로고, 세션 안쪽 거래를 고치거나 더하면 지문이 바뀌어 새로 만든다.
    """
    import hashlib
    import json
    from backend.services.cash_ledger import effective_trade_log
    cut = session.isoformat()
    rows = sorted(
        (str(r.get("date", ""))[:10], str(r.get("ticker", "")).upper(), str(r.get("type", "")).upper(),
         repr(float(r.get("q") or 0)), repr(float(r.get("price") or 0)))
        for r in effective_trade_log(trade_log, market)
        if str(r.get("date", ""))[:10] <= cut
    )
    blob = json.dumps([_BRIEF_REUSE_FORMAT, market, cut, rows], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def _trim_to_session(frame, ref: date):
    """기준 세션 **뒤의** 행을 버린다 (아래 `_fetch_price_data` 의 주석 참고)."""
    import pandas as pd
    idx = frame.index.tz_localize(None) if frame.index.tz is not None else frame.index
    return frame[idx.normalize() <= pd.Timestamp(ref)]


def _refetch_behind(raw, symbols: list[str], ref: date, market: str,
                    now: datetime | None):
    """기준 세션 종가가 프레임에 없는 티커를 **지금** 받아 DB 에서 다시 읽어 바꿔 끼운다.

    `get_close_df` 는 DB 가 뒤처진 티커를 **백그라운드 스레드**로 갱신하고, 방금 읽은
    낡은 프레임을 그대로 돌려준다 (화면 요청이 출처를 기다리지 않게). 화면 조회에는 맞는
    설계지만 브리프는 한 번 만들면 이력에 남는 결과물이라, 같은 실행 중에 들어온 종가를
    놓치면 틀린 서술이 영구히 남는다.

    2026-11-25 dev 실측 (QA): DB 의 SPY·^TNX 가 11-20 까지였다(마지막 기록 11-21). 미국
    브리핑을 요청하자 프레임은 11-20 에서 끝났고, 같은 실행 중 백그라운드가 11-23 종가
    (SPY 722.29)를 저장했지만(updated_at 01:19:34 KST — 브리핑 01:20) 브리프는 이미
    "벤치마크(S&P 500) 등락 데이터가 없어 대비 성과는 판단하지 않았습니다" 로 나갔다.

    브리프는 잡 스레드에서 돌므로 여기서 기다려도 된다(§2.8 — 이벤트 루프가 아니다).
    뒤처진 티커만, 한 번만 받는다. 판정은 `_change` 와 같은 규칙이다(마지막 두 실제 관측치
    · 자기 시장 확정 세션). 출처에도 그 세션 종가가 아직 없으면(마감 직후 등) 그대로 둔다
    — `_change` 가 사유와 함께 '데이터 없음' 으로 적는다.

    get_close_df 가 띄운 백그라운드 갱신과 겹쳐 같은 종목을 한 번 더 받을 수 있다.
    저장은 upsert 라 결과는 같고, 비용은 뒤처진 종목 수만큼의 호출이다.
    """
    import pandas as pd
    from backend.services.price_series import _is_behind_own_market, daily_change

    behind: list[str] = []
    for t in symbols:
        # DB 에 아예 없던 종목은 get_close_df 가 이미 동기로 받았다(신규 티커 경로) —
        # 그래도 없으면 출처에 없는 것이라 다시 받아도 같다.
        if t not in raw.columns:
            continue
        dc = daily_change(raw, t, now=now)
        if dc is None or _is_behind_own_market(t, dc.as_of, now):
            behind.append(t)
    if not behind:
        return raw

    from backend.db import is_available
    if not is_available():
        # DB 없음 경로 — 프레임이 출처에서 바로 왔다. 다시 받아도 같은 것이다.
        return raw

    logger.info("브리프(%s): 기준 세션 %s 종가가 프레임에 없는 %d종목을 지금 받는다 — %s",
                market, ref, len(behind), behind)
    try:
        from backend.db.market_cache import get_prices_from_db
        from backend.services.market_data import canonical_period
        from backend.services.price_source import refresh_prices
        res = refresh_prices(behind, period=canonical_period("1mo"), with_volume=False)
        # 메모리 캐시를 거치지 않고 DB 에서 바로 읽는다 — get_close_df 는 방금 돌려준
        # 낡은 프레임을 TTL 동안 그대로 준다.
        fresh = get_prices_from_db(behind, "1mo", fill=False)
    except Exception:
        logger.warning("브리프(%s): 뒤처진 종목 즉시 수집 실패 — 읽은 프레임으로 진행한다 (%s)",
                       market, behind, exc_info=True)
        return raw
    failed = (res or {}).get("failed") or {}
    if failed:
        logger.warning("브리프(%s): 즉시 수집이 일부 실패했다 — %s", market, failed)
    if fresh is None or fresh.empty:
        logger.warning("브리프(%s): 즉시 수집 뒤 DB 재조회가 비었다 — 읽은 프레임으로 진행한다 (%s)",
                       market, behind)
        return raw
    cols = [c for c in behind if c in fresh.columns]
    if not cols:
        return raw
    merged = pd.concat([raw.drop(columns=cols), fresh[cols]], axis=1).sort_index()
    return _trim_to_session(merged, ref)


def _session_holdings(holdings: dict, trade_log: list, market: str, ref: date) -> dict:
    """기준 세션 `ref` **마감 시점의** 보유 — 원장 재생을 그 날짜까지만 (§2.9).

    브리핑은 그 세션을 서술하는데 예전에는 **지금** 보유를 썼다: 11-30 에 산 NVDA 가 11-27
    브리핑에 들어가고, 11-30 에 판 뒤의 수량(삼성전자 15주)으로 11-27 손익을 쟀다 (QA
    2026-11-30 — 미국 브리핑 +$43.04/+0.73% · 카드 +0.48%, 한국은 20주 대신 15주).
    현금은 없다 (운영자 결정 2026-12-03). 종목 메타(섹터·이름)는 지금 보유에서 옮긴다.
    """
    from backend.services.cash_ledger import effective_trade_log, replay_ledger
    cut = ref.isoformat()
    rows = [r for r in effective_trade_log(trade_log, market) if str(r.get("date", ""))[:10] <= cut]
    st = replay_ledger(rows, market)
    out: dict = {}
    for t, pos in st.held().items():
        meta = {k: v for k, v in (holdings.get(t) or {}).items() if k not in ("q", "avg")}
        out[t] = {**meta, "q": float(pos.qty), "avg": float(pos.avg)}
    return out


def _fetch_price_data(holdings: dict, market: str = "US",
                      now: datetime | None = None, trade_log: list | None = None) -> dict:
    """브리프가 다룰 세션의 보유 종목·벤치마크 등락.

    **판정은 전부 이미 있는 것에 묻는다** — 여기서 새 규칙을 만들지 않는다.
      · 어느 세션인가  `_brief_session` → market_calendar.last_completed_(kr_)session
      · 시세           market_data.get_close_df(fill=False) — 실제 관측치만 남긴 희소 프레임
                       (`/api/macro/daily-brief` 와 같은 입구)
      · 등락           price_series.daily_change — 티커별 마지막 두 실제 관측치
      · 뒤처짐         price_series._is_behind_own_market — 자기 시장 확정 세션보다 앞선 관측
                       (프레임이 뒤처졌으면 `_refetch_behind` 가 그 종목만 지금 받아 다시 읽는다)

    예전에는 yf.download 프레임을 **합집합 날짜로 ffill** 해 '마지막 행' 을 세션으로
    삼고, "장중이면 전날" 을 UTC 날짜로 골랐다. 합성 프레임·시각 고정으로 재현한 것:
      · 추석 뒤 월요일 08:00 KST — 원/달러만 값이 있는 휴장일 09-25 가 세션이 되고
        보유 종목·KOSPI 가 전부 +0.00% (ffill 이 전일 값을 복제)
      · 추수감사절 다음 날 08:00 ET — 24시간 자산이나 유령행 하나로 11-26 이 세션,
        AAPL·SPY·VIX·TNX 전부 +0.00%
      · KR 09-18 08:00 KST 에 09-16, US 09-17 17:00 ET 에 09-16 (한 세션 늦음)
      · 기준일 행이 없는 종목 하나는 전일 값이 복제돼 +0.00%

    반환: 티커별 등락 · `__KOSPI` 같은 벤치마크 · `__date`(기준 세션) · `__missing`
    ({티커: 사유}) · 한국이면 `__VOL`. 등락을 못 구한 보유 종목은 조용히 빼지 않고
    `__missing` 에 남긴다 — 프롬프트가 '데이터 없음' 으로 적고 합계를 막는다.

    `trade_log` 를 주면 **그 세션 마감의 보유**로 쓴다 (`_session_holdings`) — 세션 뒤에 산
    종목은 빠지고, 세션 뒤에 판 종목은 그때 수량으로 들어간다. 종목별 1일 손익과 합계는 화면
    1DAY 카드와 같은 정의(세션 하루의 TWRR, `price_series.portfolio_daily_change` — 그날 체결은
    체결가로)이고, 합계는 `__pnl` 에 싣는다. 안 주면 예전처럼 받은 보유 그대로다.

    `now` 는 시간대가 붙은 시각이다 (없으면 지금). 측정·테스트 이음매.
    """
    from backend.services.market_data import get_close_df
    from backend.services.price_series import (
        _RECENT_TRADE_DAYS, _is_behind_own_market, daily_change,
    )

    ref = _brief_session(market, now)
    current = holdings
    if trade_log is not None:
        holdings = _session_holdings(current, trade_log, market, ref)
    tickers = [t for t in holdings if t != "CASH"]
    sold_in_window: list[str] = []
    if trade_log is not None:
        # 세션 중에 다 판 종목 — 세션 마감 보유에는 없지만 그 세션 손익에는 있다.
        from datetime import timedelta as _td
        lo, hi = (ref - _td(days=_RECENT_TRADE_DAYS)).isoformat(), ref.isoformat()
        sold_in_window = sorted({
            str(tr.get("ticker", "")).upper() for tr in trade_log
            if str(tr.get("type", "")).upper() in ("ADD", "BUY", "SOLD", "SELL")
            and lo <= str(tr.get("date", ""))[:10] <= hi
            and str(tr.get("ticker", "")).upper() not in ("", "CASH")
        } - set(tickers))
    if not tickers and not sold_in_window:
        return {}
    bench = _BENCHMARKS.get(market, _BENCHMARKS["US"])
    raw = get_close_df(tickers + sold_in_window + [sym for _, sym in bench], period="1mo", ttl=60,
                       include_market=False, fill=False)
    if raw is None or raw.empty:
        # 시세를 못 받은 것이다 — '그 세션에 보유가 없다' 와 다르다. 비워 돌려주면 호출자가 둘을
        # 구별하지 못해 사용자에게 '보유한 종목이 없습니다' 라고 말했다 (검증 2026-11-30, §2.3).
        logger.warning("브리프(%s): %s 세션 시세 프레임이 비었다 — 시세 출처 실패 (%d종목)",
                       market, ref, len(tickers) + len(sold_in_window))
        return {"__fetch_failed": True, "__date": session_label(ref), "__session": ref.isoformat()}
    # 기준 세션 **뒤의** 행은 버린다. 야후는 장중에도 당일 봉의 Close 를 채우므로
    # (§1.5) DB 가 아닌 경로로 온 프레임에는 미확정 봉이 있을 수 있다. 브리프는
    # 확정 종가 기준이다.
    raw = _trim_to_session(raw, ref)
    # DB 가 기준 세션보다 뒤처진 티커는 get_close_df 가 백그라운드로만 갱신한다 — 같은 실행
    # 안에서 기다려 받아 다시 읽는다 (QA 2026-11-25, 미국 브리핑의 '벤치마크 데이터 없음').
    raw = _refetch_behind(raw, tickers + sold_in_window + [sym for _, sym in bench], ref, market, now)

    def _change(t: str):
        """(DailyChange, None) 또는 (None, 못 구한 사유)."""
        dc = daily_change(raw, t, now=now)
        if dc is None:
            # daily_change 는 관측치 부족과 전일 종가 0 이하를 둘 다 None 으로 준다.
            return None, f"{ref} 까지 쓸 수 있는 실제 종가 두 개가 없음"
        # 마지막 관측이 기준 세션보다 앞이면 그건 **다른 날의 등락**이다. 기준일
        # 등락으로 적으면 이번에 고친 결함과 같은 형태가 된다. 24시간 자산은 세션이
        # 없어 판정하지 않는다(그 함수의 규칙). 캘린더 실패는 위 `ref` 에서 이미 올라왔다.
        if _is_behind_own_market(t, dc.as_of, now):
            return None, f"{ref} 종가 없음 (마지막 {dc.as_of.date()})"
        return dc, None

    result: dict = {}
    missing: dict[str, str] = {}
    for t in tickers:
        dc, why = _change(t)
        if dc is None:
            missing[t] = why
            logger.warning("브리프(%s): %s 등락 없음 — %s", market, t, why)
            continue
        qty      = holdings[t].get("q", 0)
        avg_cost = holdings[t].get("avg", 0)
        result[t] = {
            "close":     dc.price,
            "prev":      dc.prev_close,
            "chg_pct":   round(dc.chg_pct, 2),
            "qty":       qty,
            "avg_cost":  avg_cost,
            "pos_val":   round(dc.price * qty, 2),
            "day_pnl":   round(dc.chg_val * qty, 2),
            "total_pnl": round((dc.price - avg_cost) * qty, 2),
            # 기본값을 두지 않는다. `holdings` 는 DB 열을 그대로 주므로 NULL 이면 키는
            # 있고 값이 None 이다 — 예전 기본값 "N/A" 는 쓰이지도 않고 "섹터 None" 이 나갔다.
            "sector":    holdings[t].get("sector") or None,
            # 이 종목 등락의 기준 세션(그 종목 시장의 날짜). 브리프 뉴스는 이 세션 마감
            # 뒤 기사를 버린다 (`_screen_news_for_session`).
            "as_of":     dc.as_of.date().isoformat() if dc.as_of is not None else None,
        }

    if trade_log is not None:
        _session_pnl(result, missing, current, holdings, raw, trade_log, market, now, ref,
                     sold_in_window)

    for meta_key, sym in bench:
        dc, why = _change(sym)
        if dc is None:
            # 넣지 않으면 프롬프트가 "{이름}: 데이터 없음" 으로 적는다 (`_bench_text`).
            logger.warning("브리프(%s): 벤치마크 %s(%s) 등락 없음 — %s", market, meta_key, sym, why)
            continue
        result[f"__{meta_key}"] = {
            "close":   round(dc.price, 2),
            "prev":    round(dc.prev_close, 2),
            "chg_pct": round(dc.chg_pct, 2),
        }

    # 표로 못 받는 변동성 지수(한국 VKOSPI). 미국은 ^VIX 가 표에 있어 부르지 않는다.
    if _vol_outside_benchmarks(market):
        vol = _volatility_entry(market)
        if vol is not None:
            result["__VOL"] = vol

    result["__missing"] = missing
    result["__date"] = session_label(ref)
    result["__session"] = ref.isoformat()      # 기계용 — 뉴스 마감 컷 (`_collect_news`)
    return result


def _session_pnl(result: dict, missing: dict, current: dict, session_h: dict, raw,
                 trade_log: list, market: str, now, ref: date, sold_in_window: list) -> None:
    """종목별 1일 손익·합계를 화면 1DAY 카드와 같은 정의로 바꿔 넣는다 (제자리 수정).

    `price_series.portfolio_daily_change` 에 **지금** 보유와 원장을 주면 세션 뒤 매매를 되돌려
    그 세션 하루의 손익을 잰다 — 카드가 쓰는 함수 그대로다. 세션 안에서 판 종목은 '세션 중
    매도' 로 남기고(평가액 0), 손익 합계는 `__pnl` 에 싣는다. 계산이 안 되면 예전 값(세션 마감
    수량 × 등락)을 그대로 두고 남긴다.
    """
    from backend.services.price_series import daily_change, portfolio_daily_change
    try:
        pc = portfolio_daily_change(current, raw, None, now, trade_log=trade_log, market=market)
    except Exception:
        logger.warning("브리프(%s): 세션 손익 계산 실패 — 세션 마감 수량 × 등락으로 적는다",
                       market, exc_info=True)
        return
    by = pc.by_ticker or {}
    if pc.as_of is not None and pc.as_of.date() != ref:
        logger.warning("브리프(%s): 세션 손익의 기준일 %s 가 브리핑 세션 %s 와 다르다 — "
                       "합계를 싣지 않는다", market, pc.as_of.date(), ref)
        return
    for t in sold_in_window:
        if t in by and t not in result and t not in missing:
            dc = daily_change(raw, t, now=now)
            if dc is None:
                continue
            result[t] = {"close": dc.price, "prev": dc.prev_close, "chg_pct": round(dc.chg_pct, 2),
                         "qty": 0.0, "avg_cost": None, "pos_val": 0.0, "day_pnl": 0.0,
                         "total_pnl": None, "sector": (current.get(t) or {}).get("sector") or None,
                         "as_of": dc.as_of.date().isoformat(), "sold_in_session": True}
    for t, row in result.items():
        if t.startswith("__"):
            continue
        got = by.get(t)
        if got is None:
            continue
        row["day_pnl"] = round(got["pnl"], 2)
        row["traded_in_session"] = abs(got["q_session"] - got["q_prev"]) > 1e-9
    if pc.chg_val is not None and not missing:
        result["__pnl"] = {"val": pc.chg_val, "pct": pc.chg_pct}


_WIRE_PUBLISHERS = {"globenewswire", "prnewswire", "businesswire", "accessnewswire", "accesswire"}
_NEWS_WINDOW_H = 72      # 브리프는 '전날' 이다 — 주말을 건너도 직전 세션 기사가 들어오게

# 'Why It Moved' 는 기준 세션의 등락을 설명한다. 그 세션 **마감 뒤** 기사는 원인일 수 없다
# (장 마감 후 실적 발표·다음 날 아침 기사가 전날 하락의 원인으로 인용될 수 있었다 —
# ISSUES 낮음). 종목 헤드라인은 그 종목 시장의 마감(미국 16:00 ET · 조기 폐장일 13:00 ET ·
# 한국 15:30 KST) + 아래 유예 이내에 나온 것만 프롬프트에 싣는다.
# 유예 안(마감 뒤)의 기사는 **원인 재료와 다른 블록**에 싣는다(`_build_prompt`). 미국 실적은
# 대개 16:01~16:30 ET 에 나오고 한국 공시도 15:30 직후에 몰린다 — 같은 목록에 꼬리표만
# 붙여 두었더니 '장 마감 직후 보도' 가 무슨 뜻인지 프롬프트가 말하지 않아, 장 마감 후 실적이
# 그 세션 등락의 원인으로 인용될 수 있었다. 버리지 않고 따로 두는 이유: 그 실적·공시는
# 섹션 3(오늘 볼 것)의 가장 중요한 재료다.
# 한계: 수능일 같은 KRX 시간 변경은 캘린더에 없어 15:30 으로 자른다.
_NEWS_CLOSE_GRACE_MIN = 30
_AFTER_CLOSE_HEADER = "장 마감 뒤 보도 — 그 세션 등락의 원인 아님"


def _news_tz(ticker: str, market: str | None = None):
    """(ZoneInfo, 표기) — 이 종목 뉴스의 시각을 적고 마감을 잴 시간대.

    통화와 같이 **티커**로 정한다(KR 종목은 KST, 그 밖은 ET). 'MACRO' 같은 종목이 아닌
    꼬리표는 브리프 시장(`market`)을 따른다.
    """
    from zoneinfo import ZoneInfo
    from backend.services.market_calendar import uses_kr_session_calendar
    t = str(ticker or "").upper().strip()
    is_security = bool(t) and t not in {"MACRO", "?"}
    kr = uses_kr_session_calendar(t) if is_security else (str(market or "").upper() == "KR")
    return (ZoneInfo("Asia/Seoul"), "KST") if kr else (ZoneInfo("America/New_York"), "ET")


def _news_epoch(raw, naive_tz=None) -> int | None:
    """뉴스 항목의 게시 시각 → 유닉스 초. 못 읽으면 None (추측하지 않는다).

    받는 모양: 야후 epoch(초·밀리초, 숫자 또는 숫자 문자열) · ISO 8601(`Z`/오프셋 포함) ·
    네이버 RFC 822(`Mon, 23 Nov 2026 10:30:00 +0900`) · FMP 의 시간대 없는
    `YYYY-MM-DD HH:MM:SS`. 시간대가 없는 문자열은 `naive_tz` 가 있을 때만 그 시간대로
    읽고(FMP 는 미 동부 — `_fetch_fmp_news` 참고), 없으면 None 이다. 0·음수·2000년 이전·
    2100년 이후는 값이 아니라 결측으로 본다.

    문자열은 **시각(시:분)이 적혀 있어야** 한다. `fromisoformat` 은 `2026-11-25` ·
    `2026-W48-3` · `20261125` 같은 날짜만 있는 문자열도 받아 그날 00:00 으로 만든다 —
    그러면 저녁 기사가 '00:00 ET' 장전 기사로 마감 컷을 통과했다. 날짜만 있으면 None.
    이 함수는 예외를 내지 않는다 — 터무니없는 연도(`… 99999999999 …`)의 OverflowError 가
    수집 루프를 지나 브리프 잡 전체를 죽였다.
    """
    if raw is None or isinstance(raw, bool):
        return None
    ts: float | None = None
    try:
        if isinstance(raw, (int, float)):
            ts = float(raw)
        else:
            s = str(raw).strip()
            if not s:
                return None
            if re.fullmatch(r"\d+(\.\d+)?", s):
                ts = float(s)
            else:
                # 시각이 있는가: ISO 의 `T10:30`·`T1030`, 공백 뒤 `10:30` (FMP·RFC 822).
                if not re.search(r"T\d{2}(?::?\d{2})|\s\d{1,2}:\d{2}", s):
                    return None
                dt = None
                try:
                    dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace("z", "+00:00"))
                except ValueError:
                    try:
                        from email.utils import parsedate_to_datetime
                        dt = parsedate_to_datetime(s)
                    except (TypeError, ValueError, IndexError, OverflowError):
                        dt = None
                if dt is None:
                    return None
                if dt.tzinfo is None:
                    if naive_tz is None:
                        return None
                    dt = dt.replace(tzinfo=naive_tz)
                ts = dt.timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        logger.debug("뉴스 시각을 읽지 못했다: %r", raw, exc_info=True)
        return None
    if ts != ts:              # NaN
        return None
    if ts > 1e12:             # 밀리초
        ts /= 1000.0
    if not (946684800 <= ts < 4102444800):      # 2000-01-01 ~ 2100-01-01 UTC
        return None
    return int(ts)


def _news_time_label(ts: int | None, ticker: str, market: str | None = None) -> str:
    """`11/26 15:42 ET` · `11/26 14:10 KST` — 시간대를 늘 붙인다. 시각을 모르면 '시각 미상'.

    예전에는 UTC 로 바꿔 시간대 없이 `%m/%d %H:%M` 만 적었다 — 미국 장중 기사가 다음 날
    새벽 시각으로 읽혔다 (ISSUES 낮음).
    """
    if ts is None:
        return "시각 미상"
    tz, label = _news_tz(ticker, market)
    return datetime.fromtimestamp(ts, tz=tz).strftime("%m/%d %H:%M") + f" {label}"


def _session_close_label(ticker: str, session: date, market: str | None = None) -> str:
    """그 세션의 정규 마감 표기 — `15:30 KST` · `16:00 ET` · 조기 폐장일 `13:00 ET`."""
    from datetime import time as _dtime
    from backend.services.market_calendar import us_close_time
    _, label = _news_tz(ticker, market)
    close = _dtime(15, 30) if label == "KST" else us_close_time(session)
    return f"{close.strftime('%H:%M')} {label}"


def _session_close_cutoff(ticker: str, session: date, market: str | None = None) -> tuple[int, int]:
    """(마감 시각, 마감 + 유예) 유닉스 초 — 그 종목 시장의 그날 정규 마감 기준.

    미국은 `market_calendar.us_close_time` 이 준다 — 조기 폐장일(추수감사절 다음 날 등)은
    13:00 ET 다. 16:00 으로 자르면 그날 13:00~16:30 의 장 마감 뒤 기사가 장중 기사로 들어왔다.
    """
    from datetime import time as _dtime, timedelta
    from backend.services.market_calendar import us_close_time
    tz, label = _news_tz(ticker, market)
    close = _dtime(15, 30) if label == "KST" else us_close_time(session)
    close_dt = datetime.combine(session, close, tzinfo=tz)
    return (int(close_dt.timestamp()),
            int((close_dt + timedelta(minutes=_NEWS_CLOSE_GRACE_MIN)).timestamp()))


def _screen_news_for_session(ticker: str, items: list[dict], session: date | None,
                             *, market: str | None = None, ts_key: str = "_ts",
                             max_items: int | None = None,
                             max_after_close: int | None = None) -> list[dict]:
    """기준 세션 마감(+유예) 전에 나온 기사만 남긴다. 원래 항목은 고치지 않는다.

    건수 상한은 마감 전(원인 재료)과 마감 뒤 유예(`_after_close`)를 **따로** 센다 —
    `max_items` 는 마감 전 기사, `max_after_close` 는 마감 뒤 기사(None 이면 `max_items` 와 같다).
    한 상한을 같이 쓰면 최신순이라 실적 발표 저녁의 마감 뒤 기사 5건이 자리를 다 차지해,
    세션 기사를 받아 놓고도 'Why It Moved' 에 원인 목록이 하나도 안 갔다.

    · 게시 시각을 못 읽은 항목은 **버린다** — 세션 전 기사인지 알 수 없는 것을 원인 근거로
      믿지 않는다(시각 없는 기사가 세션 뒤 기사일 수 있다).
    · 마감과 마감+유예 사이 항목은 `_after_close=True` 를 붙여 남긴다 (프롬프트가 표시).
    · 세션을 모르면(`session=None`) 전부 버린다 — 무엇이 '뒤' 인지 판단할 수 없다.
    버린 건수는 로그에 남는다. 화면에는 '뉴스 없음' 과 같아 보이므로.
    """
    if not items:
        return []
    if session is None:
        logger.warning("브리프 뉴스(%s): 기준 세션을 몰라 헤드라인 %d건을 싣지 않는다",
                       ticker, len(items))
        return []
    close_ts, cutoff_ts = _session_close_cutoff(ticker, session, market)
    cap_after = max_items if max_after_close is None else max_after_close
    kept: list[dict] = []
    n_before = n_after = 0
    late = untimed = 0
    for n in items:
        if (max_items is not None and n_before >= max_items
                and cap_after is not None and n_after >= cap_after):
            break
        ts = _news_epoch(n.get(ts_key))
        if ts is None:
            untimed += 1
            continue
        if ts > cutoff_ts:
            late += 1
            continue
        after = ts > close_ts
        if after:
            if cap_after is not None and n_after >= cap_after:
                continue
            n_after += 1
        else:
            if max_items is not None and n_before >= max_items:
                continue
            n_before += 1
        kept.append({**n, "_after_close": after})
    if late or untimed:
        logger.info("브리프 뉴스(%s): 세션 %s 마감+%d분 뒤 %d건 · 시각 미상 %d건 제외",
                    ticker, session, _NEWS_CLOSE_GRACE_MIN, late, untimed)
    return kept


def _is_after(ts, close_ts: int | None) -> bool:
    return close_ts is not None and ts is not None and ts > close_ts


def _fits_cap(out: list[dict], ts, close_ts: int | None, max_items: int) -> bool:
    """수집 단계의 건수 상한 — 이 기사를 담을 자리가 있는가. 마감 전과 마감 뒤(유예)를 **따로**
    센다 (`close_ts` 가 None 이면 — 뉴스 탭 — 전체 건수). `_screen_news_for_session` 과 같은
    이유: 최신순이라 한 상한을 같이 쓰면 실적 발표 저녁의 마감 뒤 기사가 자리를 다 차지한다."""
    if close_ts is None:
        return len(out) < max_items
    after = _is_after(ts, close_ts)
    return sum(1 for n in out if _is_after(n.get("_ts"), close_ts) == after) < max_items


def _caps_full(out: list[dict], close_ts: int | None, max_items: int) -> bool:
    if close_ts is None:
        return len(out) >= max_items
    n_after = sum(1 for n in out if _is_after(n.get("_ts"), close_ts))
    return n_after >= max_items and len(out) - n_after >= max_items


# 기관 보유 변동 공시(13F)를 옮긴 자동 생성 기사. FMP 종목 뉴스에 많이 섞인다
# (2026-11-22 AAPL 20건 중 6건 — "Apple Inc. $AAPL Holdings Trimmed by …",
# "Beacon Bank & Trust Sells 1,873 Shares of Apple Inc. $AAPL"). 회사 소식이 아니다.
_HOLDINGS_FILING_TITLE = re.compile(
    r"\$[A-Z][A-Z0-9.\-]* (Holdings|Shares|Stake|Position) "
    r"(Lifted|Trimmed|Cut|Raised|Lowered|Decreased|Increased|Reduced|Boosted|Sold|Bought|Acquired|Purchased)\b"
    r"|\b(Sells|Buys|Acquires|Purchases) [\d,]+ Shares of\b",
    re.I,
)


def _window_start(ticker: str, until: date | None) -> float:
    """뉴스 창의 시작(유닉스 초). 기본은 지금부터 `_NEWS_WINDOW_H` 전.

    `until`(브리프 기준 세션)이 있으면 그 세션 마감+유예에서 거꾸로 잰다 — 지금 기준이면
    월요일 아침에 금요일 세션을 쓸 때 창이 금요일 장중부터로 좁아졌다.
    """
    now = datetime.now(timezone.utc).timestamp()
    anchor = now if until is None else min(now, _session_close_cutoff(ticker, until)[1])
    return anchor - _NEWS_WINDOW_H * 3600


def _fetch_fmp_news(ticker: str, sym: str, max_items: int,
                    until: date | None = None) -> list[dict]:
    """FMP 종목 뉴스 — `_fetch_yf_news` 와 같은 모양의 목록. 실패하면 빈 목록 + 경고.

    FMP 뉴스는 **종목별로 태깅돼** 온다 (`symbols=` 로 그 종목 기사만). 야후 검색처럼
    다른 회사 기사가 섞이지 않으므로 relatedTickers·제목 이름 대조는 하지 않는다.
    기관 보유 공시 기사만 거른다 (`_HOLDINGS_FILING_TITLE`).

    `publishedDate` 는 시간대 표기가 없는 "YYYY-MM-DD HH:MM:SS" 다. 미 동부 시각으로
    읽는다 — FMP 의 다른 시각 필드(분봉)와 같은 기준으로 둔 가정이며, 틀려도 72시간
    창의 경계가 몇 시간 움직일 뿐이다.

    `until`(브리프 기준 세션)을 주면 FMP 에 `from`/`to` 로 그 세션 날짜까지만 달라고 한다.
    최신순 N건만 받으면 세션 뒤 기사가 잦은 종목(실측 2026-11-27 NVDA: 최신 30건이 전부
    세션 다음 날)은 세션 기사가 한 건도 안 남았다. 날짜 단위라 그날 밤 기사도 오므로
    정확한 마감 컷은 `_screen_news_for_session` 이 한다.
    """
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from backend.services import fmp
    limit = max(20, max_items * 4)
    try:
        if until is None:
            rows = fmp.stock_news([sym], limit=limit)
        else:
            rows = fmp.get("news/stock", symbols=sym, limit=limit,
                           **{"from": (until - timedelta(days=4)).isoformat(),
                              "to": until.isoformat()})
            if not isinstance(rows, list):
                logger.warning("FMP 뉴스 응답이 목록이 아니다 (%s: %s) — 헤드라인 없이 진행",
                               ticker, type(rows).__name__)
                rows = []
    except fmp.FMPError:
        logger.warning("FMP 뉴스 조회 실패 (%s) — 이 종목 헤드라인 없이 진행",
                       ticker, exc_info=True)
        return []
    et = ZoneInfo("America/New_York")
    cutoff = _window_start(ticker, until)
    # 세션 뒤 기사는 건수(max_items)에 세지 않는다 — 최신순이라 세면 세션 기사가 밀려난다.
    # 마감 뒤(유예 안) 기사는 따로 센다 (`_fits_cap`).
    close_ts, upper = _session_close_cutoff(ticker, until) if until is not None else (None, None)
    out = []
    for item in rows:
        title = str(item.get("title") or "").strip()
        if not title or _HOLDINGS_FILING_TITLE.search(title):
            continue
        raw = item.get("publishedDate")
        ts = _news_epoch(raw, naive_tz=et)
        if ts is None:
            # 남겨 두되(뉴스 탭) 시각은 비운다 — 브리프는 `_screen_news_for_session` 이 버린다.
            logger.debug("FMP 뉴스 시각을 읽지 못했다 (%s: %r)", ticker, raw)
        if ts and (ts < cutoff or (upper is not None and ts > upper)):
            continue
        if not _fits_cap(out, ts, close_ts, max_items):
            continue
        out.append({
            "title":     title,
            "publisher": item.get("publisher") or item.get("site") or "",
            "time":      _news_time_label(ts, ticker),
            "link":      item.get("url") or "",
            "_ts":       ts,
        })
        if _caps_full(out, close_ts, max_items):
            break
    return out


def _fetch_yf_news(ticker: str, max_items: int = 5, until: date | None = None) -> list[dict]:
    """종목 헤드라인. 미국(FMP 경로)은 FMP 종목 뉴스(`_fetch_fmp_news`), 그 밖은 야후.
    실패하면 빈 목록 + 경고. 이름은 호출부(`market_data.get_portfolio_news`)가 쓴다.

    `until` 은 브리프 기준 세션이다(뉴스 탭은 주지 않는다). 창을 그 세션 마감에서 재고,
    FMP 에는 그 날짜까지만 달라고 한다. 세션 마감 컷 자체는 `_screen_news_for_session`.
    `time` 은 시간대가 붙은 표기(`_news_time_label`), `_ts` 는 유닉스 초(모르면 None).

    아래는 야후 경로의 설명이다.

    `yf.Ticker(t).news` 를 쓰지 않는다. 그 엔드포인트(`/xhr/ncp?queryRef=latestNews`)가
    2026-10 현재 404 를 주는데, 404 본문도 JSON 이라 yfinance 는 예외 없이 `[]` 를
    돌려준다 — 그래서 전 종목 '뉴스 0건' 이 정상처럼 보였다 (yfinance 1.4.1, main 도 같다).
    `yf.Search(...).news` 는 동작한다. 다만 검색이라 다른 종목 기사가 섞이므로
    `relatedTickers` 에 이 종목이 있고 **제목에 회사 이름이나 티커가 나오는** 최근
    기사만 남긴다 — 관련 종목만 보면 시장 보고서 보도자료(GlobeNewswire)나 다른
    회사 기사가 절반을 넘었다(2026-10-05 AAPL 20건 중 본인 기사 3건). 한국 종목은 Search 도
    거의 비어 있어 국내 매체 수집(`_collect_korean_news`)이 주 재료다.
    """
    from backend.services.price_source import route
    r = route(ticker)
    if r[0] == "fmp":
        return _fetch_fmp_news(ticker, r[1], max_items, until=until)

    base = ticker.upper()
    try:
        found = yf.Search(ticker, news_count=20, max_results=1)
        items = found.news or []
        quotes = found.quotes or []
    except Exception:
        # 빈 목록은 "이 종목 뉴스 없음" 과 같은 값이라, 조회가 죽어도 프롬프트에는
        # "수집된 뉴스 없음" 으로만 나간다. 어느 쪽이었는지는 여기에만 남는다.
        logger.warning("야후 뉴스 검색 실패 (%s) — 이 종목 헤드라인 없이 진행",
                       ticker, exc_info=True)
        return []
    cutoff = _window_start(ticker, until)
    # 세션 뒤 기사는 건수(max_items)에 세지 않는다 — 최신순이라 세면 세션 기사가 밀려난다.
    close_ts, upper = _session_close_cutoff(ticker, until) if until is not None else (None, None)
    # 제목에서 찾을 이름: 티커 + 회사 이름 첫 단어 ('Apple Inc.' → apple, 'NVIDIA Corporation' → nvidia)
    q = next((x for x in quotes if str(x.get("symbol", "")).upper() == base), {})
    words_ = [w for w in re.split(r"[^a-z0-9]+", str(q.get("shortname") or q.get("longname") or "").lower()) if w]
    keys = {k for k in re.split(r"[^a-z0-9]+", base.lower()) if len(k) >= 2}   # BRK-B → brk, 005930.KS → 005930, ks
    keys.discard("ks"); keys.discard("kq")
    if words_ and len(words_[0]) >= 3:
        keys.add(words_[0])                       # 'Apple Inc.' → apple
    if len(words_) >= 2:
        keys.add(words_[0] + words_[1])           # 'JP Morgan Chase' → jpmorgan
    out = []
    for item in items:
        related = [str(r).upper() for r in (item.get("relatedTickers") or [])]
        if base not in related:
            continue
        content = item.get("content") or {}
        # epoch 이 보통이지만 새 응답 모양(content.pubDate ISO)도 받는다. 못 읽으면 None.
        ts = _news_epoch(item.get("providerPublishTime")) or _news_epoch(content.get("pubDate"))
        if ts and (ts < cutoff or (upper is not None and ts > upper)):
            continue
        title = item.get("title") or content.get("title", "")
        if not title:
            continue
        words = set(re.findall(r"[a-z0-9]+", title.lower()))
        if not keys & words:
            continue
        publisher = item.get("publisher") or content.get("provider", {}).get("displayName", "")
        # 보도자료 배포사의 '시장 보고서' 는 제목 끝에 대형주 이름을 줄줄이 단다. 여러
        # 종목이 걸린 배포사 기사는 뺀다 — 회사가 직접 낸 보도자료는 보통 자기 티커 하나다.
        if publisher.lower().replace(" ", "") in _WIRE_PUBLISHERS and len(related) > 1:
            continue
        if not _fits_cap(out, ts, close_ts, max_items):
            continue
        out.append({
            "title":     title,
            "publisher": publisher,
            "time":      _news_time_label(ts, ticker),
            "link":      item.get("link") or content.get("canonicalUrl", {}).get("url", ""),
            "_ts":       ts,      # 원 시각 (뉴스 탭 정렬 · 브리프의 세션 마감 컷)
        })
        if _caps_full(out, close_ts, max_items):
            break
    return out


# 브리프의 한국 종목 헤드라인을 네이버에서 몇 쪽(100건씩)까지 받는가. 종목당 요청 상한이다.
_NAVER_BRIEF_PAGES = 3


def _fetch_naver_stock_news(ticker: str, max_items: int, until: date) -> list[dict] | None:
    """한국 종목 헤드라인을 네이버 뉴스 검색에서 — `_fetch_yf_news` 와 같은 모양의 목록.

    **None 이면 야후로 내려가라는 뜻**이다 (한국 종목이 아니다 · 종목명을 모른다 · 네이버를
    지금 쓸 수 없다). 빈 목록은 "네이버는 됐는데 세션 기사가 없다" (`_collect_news` 는 둘 다
    야후로 내려간다 — 네이버는 한 쪽에 최신순 100건이라 `_NAVER_BRIEF_PAGES` 쪽까지 이어
    받는데, 그래도 세션에 닿지 못하는 종목이 있을 수 있다).
    야후 검색은 한국 종목에서 거의 늘 0건이라 브리프의 종목 헤드라인이 비어 있었다
    (뉴스 탭은 이미 네이버를 쓴다 — `market_data._naver_news_items` 와 같은 검색어·제목 대조).
    시각은 RFC 822(+0900)라 `_news_epoch` 가 그대로 읽고, 창·마감 컷은 다른 출처와 같다.
    """
    if not str(ticker).upper().endswith((".KS", ".KQ")):
        return None
    from urllib.parse import urlparse
    from backend.services import naver_news
    try:
        from backend.services.korea_universe import news_query_name
        query = news_query_name(ticker)
    except Exception:
        logger.warning("한국 종목명 조회 실패 (%s) — 브리프 헤드라인은 야후 경로로", ticker, exc_info=True)
        return None
    if not query:
        return None
    start = _window_start(ticker, until)
    close_ts, upper = _session_close_cutoff(ticker, until)
    try:
        # 최신순 100건 한 쪽으로는 기사가 많은 종목의 세션에 닿지 않는다 — 창 시작보다 오래된
        # 데까지(또는 `_NAVER_BRIEF_PAGES` 쪽까지) 이어 받는다.
        hits = naver_news.search_news(query, display=100, market="KR", must_contain=query,
                                      pages=_NAVER_BRIEF_PAGES, stop_before=int(start))
    except naver_news.NaverNewsUnavailable:
        return None          # 경고는 naver_news 가 실패 창마다 한 번 남겼다
    out = []
    for n in hits:
        ts = _news_epoch(n.get("datetime"))
        # 세션 뒤 기사는 건수에 세지 않는다 (최신순 — 세면 세션 기사가 밀려난다).
        if ts is None or ts < start or ts > upper:
            continue
        if not _fits_cap(out, ts, close_ts, max_items):
            continue                       # 마감 뒤(유예) 기사는 따로 센다
        url = str(n.get("url") or "")
        host = urlparse(url).netloc.lower()
        out.append({
            "title":     n.get("title") or "",
            "publisher": host[4:] if host.startswith("www.") else host,
            "time":      _news_time_label(ts, ticker),
            "link":      url,
            "_ts":       ts,
        })
        if _caps_full(out, close_ts, max_items):
            break
    return out


# 웹 수집 질의의 공통 규칙 — 출처는 매체 이름 그대로, 등락은 거래일을 붙여서. 브리핑 본문은
# 이 블록에서 매체명·날짜를 옮긴다 (QA 2026-11-30: '연합뉴스 계열' · 기준 세션 뒤 날짜의 나스닥 등락).
_SOURCE_RULE_EN = ("Rules: name the exact outlet for every item (e.g. Reuters, Bloomberg, Yonhap, "
                   "Hankyung, Maeil Business) — never a generic label like 'Korean press', "
                   "'Yonhap affiliates' or 'foreign media'; if the outlet is unknown write "
                   "'outlet unknown'. Tag every index or stock move with its trading date.")


def _session_line(session: date | None) -> str:
    if session is None:
        return ""
    return (f"Reference trading session: {session.isoformat()} — label which items are before or "
            "after that session's close.\n")


def _collect_korean_news(tickers: list[str], names: dict, session: date | None = None,
                         *, session_note: str | None = None) -> str:
    """한국 종목 뉴스를 국내 경제지에서 모은다.

    yfinance 의 news 는 한국 종목에서 거의 비어 있고, 있어도 영문 통신사
    기사다. 그 재료로는 국내 수급·정책 맥락이 나오지 않는다.

    `session_note` 를 주면 기준 세션 줄(`_session_line`) 대신 그 줄을 싣는다 — 장중 브리핑
    (`intraday_report`)이 '오늘 장이 진행 중' 을 알린다. 전날 브리핑은 주지 않는다.
    """
    if not tickers:
        return ""
    from backend.services.news_sources import focus_block
    today = datetime.now().strftime("%Y-%m-%d")
    listed = ", ".join(f"{names.get(t, t)}({t})" for t in tickers[:12])
    line = session_note if session_note is not None else _session_line(session)
    prompt = f"""Today: {today}
{line}Korean stocks in this portfolio: {listed}

Collect **in English**, concise bullets, last 48 hours:
{_SOURCE_RULE_EN}
[Per-stock news] 1-2 items each for the most-moved names (title, exact outlet, date, one line)
[KOSPI/KOSDAQ session] foreign & institutional flows, sector rotation
[Macro] KRW/USD, rates, policy or regulation affecting these names
{focus_block("KR")}"""
    return _perplexity_search(prompt, market="KR")


def _collect_us_news(tickers: list[str], session: date | None = None,
                     *, session_note: str | None = None) -> str:
    """미국 종목 뉴스를 웹에서 모은다 (Perplexity). `session_note` 는 `_collect_korean_news` 와 같다.

    예전에는 미국 브리프가 야후 헤드라인에만 기댔고, 웹 수집은 3% 넘게 움직인
    종목이 있을 때만 돌았다. 야후 헤드라인이 끊기자 평범한 날의 미국 브리프는
    전부 '뉴스 미확보' 로 나갔다 (2026-10-05 pfp_main 의 미국 브리프 2건).
    """
    if not tickers:
        return ""
    from backend.services.news_sources import focus_block
    today = datetime.now().strftime("%Y-%m-%d")
    line = session_note if session_note is not None else _session_line(session)
    prompt = f"""Today: {today}
{line}US stocks in this portfolio: {", ".join(tickers[:12])}

Collect concise bullets, last 48 hours:
{_SOURCE_RULE_EN}
[Per-stock news] 1-2 items each (title, exact outlet, date, one line)
[US session] index moves, sector rotation relevant to these names
[Macro] rates, Fed, policy or regulation affecting these names
{focus_block("US")}"""
    return _perplexity_search(prompt, market="US")


def _iso_date(v) -> date | None:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        logger.warning("브리프 세션 날짜를 읽지 못했다: %r", v)
        return None


def _collect_news(price_data: dict, market: str = "US") -> dict:
    stock_keys = sorted(
        [k for k in price_data if not k.startswith("__")],
        key=lambda t: abs(price_data[t]["chg_pct"]),
        reverse=True,
    )
    # 세션 마감 뒤 기사를 버리므로 넉넉히 받아서 자른다 (`_screen_news_for_session`).
    # 기준 세션은 종목마다 그 종목 시장의 날짜(`as_of`), 없으면 브리프 세션.
    brief_session = _iso_date(price_data.get("__session"))
    news = {}
    for t in stock_keys:
        session = _iso_date(price_data[t].get("as_of")) or brief_session
        if session is None:
            # 무엇이 세션 '뒤' 인지 판단할 수 없다 — 받지도 싣지도 않는다 (§2.3: 닫는 쪽).
            logger.warning("브리프 뉴스(%s): 기준 세션을 몰라 헤드라인을 싣지 않는다", t)
            news[t] = []
            continue
        try:
            # 한국 종목은 네이버(시각 있는 국내 기사)를 먼저, 못 쓰거나 세션 기사가 없으면 야후
            # (예전 경로). 네이버 검색은 한 쪽이 최신순 100건이라 기사가 많은 종목은 첫 쪽이
            # 다음 날 저녁 기사로 찬다 (실측 2026-11-27 22:00 KST 삼성전자: 제목 일치 12건이
            # 전부 17:56 뒤) — `_fetch_naver_stock_news` 가 몇 쪽 더 받는다.
            raw = _fetch_naver_stock_news(t, 15, session)
            if not raw:
                raw = _fetch_yf_news(t, max_items=15, until=session)
            news[t] = _screen_news_for_session(t, raw, session, market=market, max_items=5,
                                               max_after_close=3)
        except Exception:
            # 한 종목 응답이 이상하다고 브리프 잡 전체가 죽으면 안 된다 — 그 종목만 뺀다.
            # 조용히 빼지 않는다: 프롬프트에는 '뉴스 없음' 과 같아 보이므로 로그가 유일한 흔적.
            logger.warning("브리프 뉴스(%s): 헤드라인 수집·선별 실패 — 이 종목 없이 진행",
                           t, exc_info=True)
            news[t] = []
    # 한국 종목은 야후 검색에 기사가 원래 거의 없다 — 거기서 울리면 매번 울리는 경보가
    # 되어 정작 미국 소스가 죽었을 때 묻힌다. 미국만 본다.
    if market != "KR" and len(stock_keys) >= 2 and not any(news.values()):
        # 종목이 여럿인데 전부 0건이면 '뉴스 없는 날' 보다 소스 고장일 가능성이 크다.
        # Ticker.news 가 404 를 [] 로 삼키던 동안 이 신호가 없어서 아무도 몰랐다 (§1.3).
        logger.warning("종목 헤드라인 전 종목 0건 (%d종목, 미국은 FMP·그 밖은 야후) — 소스 이상 의심",
                       len(stock_keys))
    return news


def _news_section(news_text: str, kr_press: str | None, web_ctx: str,
                  market: str = "KR", *, movers_window: str = "전 거래일") -> str:
    """'=== 관련 뉴스 ===' 섹션 본문.

    뉴스는 세 곳에서 온다 — 종목별 yfinance 헤드라인, 한국이면 국내 매체 수집
    (`_collect_korean_news`), 급등락 종목이 있으면 그 원인 수집. **한 섹션에 모으고
    '뉴스 없음' 은 셋 다 비었을 때만 적는다.**

    예전에는 뒤의 둘을 `_generate_with_claude` 가 출력 형식 **뒤에** 이어 붙였고,
    이 섹션은 첫째만 보고 "수집된 뉴스 없음 … 확보하지 못했다고 밝혀라" 를 적었다.
    한국 종목은 yfinance 뉴스가 거의 비어 있어서, 급등락 원인을 받아 온 한국
    브리프도 같은 프롬프트 안에서 "뉴스 없음" 지시를 함께 받았다 (미국도 헤드라인이
    빈 날은 같다). 어느 쪽을 따르라는 말은 프롬프트 어디에도 없었다.

    `movers_window` 는 급등락 원인 수집이 요청한 범위의 표기다 — 전날 브리핑은 '전 거래일',
    장중 브리핑(`intraday_report`)은 오늘 장중.

    `kr_press` 는 None 과 "" 가 다르다. None 은 수집하지 않은 경로(미국)이고,
    "" 는 수집했는데 받은 것이 없다 — 한국 지시문이 "근거는 국내 경제지를 우선한다"
    고 말하므로, 그 재료가 없다는 것을 적어야 모델이 있는 척 인용하지 않는다.
    """
    from backend.services.perplexity import window_notice

    # 인자 이름은 kr_press 지만 미국도 웹 뉴스 수집(_collect_us_news) 결과가 이 자리로 온다.
    press_label = "국내 매체 수집" if market == "KR" else "웹 뉴스 수집"
    press_missing = ("국내 경제지·증권사 보도를 근거로 인용하지 마라." if market == "KR"
                     else "웹 기사를 근거로 인용하지 마라.")
    blocks = []
    if news_text.strip():
        blocks.append(news_text.strip("\n"))
    press_missing_at = None
    if kr_press is not None:
        if kr_press.strip():
            # 요청 범위는 `_collect_korean_news` 의 "last 48 hours" 다.
            blocks.append(f"[{press_label}]\n{window_notice('48시간')}\n{kr_press.strip()}")
        else:
            press_missing_at = len(blocks)
    if web_ctx and web_ctx.strip():
        # 급등락 원인 질의는 '전일' 을 요청한다.
        blocks.append(f"[급등락 종목 원인 수집]\n{window_notice(movers_window)}\n{web_ctx.strip()}")

    if not blocks:
        return "수집된 뉴스 없음. 뉴스에 근거한 서술을 하지 말고, 뉴스를 확보하지 못했다고 밝혀라."
    if press_missing_at is not None:
        blocks.insert(press_missing_at,
                      f"[{press_label}] 받은 것 없음 — {press_missing}")
    return "\n\n".join(blocks)


def _bench_text(label: str, info: dict | None, unit: str = "") -> str:
    """매크로 지표 한 칸. **없으면 없다고, 있으면 있는 대로 적는다.**

    예전에는 `info.get('close', '?')` · `info.get('chg_pct', 0)` 이었다. 두 지표 중
    하나만 빠지면 `원/달러: ? (+0.00%)` 가 나갔다 — `?` 는 모델이 값처럼 인용하고
    (B2), `+0.00%` 는 '보합' 이라는 관측이다 (§1.3a).
    """
    if not info or info.get("close") is None:
        return f"{label}: 데이터 없음"
    chg = info.get("chg_pct")
    move = f"{chg:+.2f}%" if chg is not None else "전일 대비 불명"
    # 다른 출처에서 온 값(`__VOL`)만 기준일을 들고 온다 (`_volatility_entry`).
    when = f", {info['as_of']} 기준" if info.get("as_of") else ""
    return f"{label}: {info['close']}{unit} ({move}{when})"


def _macro_line(parts: list[tuple[str, dict | None, str]]) -> str:
    """매크로 지표 줄. 받은 지표가 **하나도** 없을 때만 '매크로 데이터 없음'.

    예전 미국 줄은 VIX 가 있는지만 보고 줄 전체를 정해서, VIX 가 빠지면 받아 온
    10년물 금리까지 '매크로 데이터 없음' 으로 사라졌다.
    """
    if not any(info and info.get("close") is not None for _, info, _ in parts):
        return "매크로 데이터 없음"
    return "  ".join(_bench_text(label, info, unit) for label, info, unit in parts)


# ── 뉴스 제목 링크 (운영자 요청 2026-11-30) ─────────────────────────────────────
# 브리핑의 '주요 관련 뉴스' 제목을 눌러 기사를 열 수 있게 한다. **URL 은 모델이 쓰지 않는다.**
# 프롬프트의 종목 헤드라인마다 번호 표식([N3])을 붙이고 모델에게 인용할 때 그 표식만 옮기게
# 한 뒤, 생성이 끝나면 `link_cited_news` 가 표식을 수집한 기사의 URL 로 바꾼다. 모델이 직접 쓴
# 링크는 수집한 URL 이 아니면 전부 글자로 푼다 — 지어낸 URL 이 사용자 화면에서 눌리면 안 된다.
# 웹 수집 블록(Perplexity)은 응답이 준 출처 주소에 [W2] 번호를 매긴다 (`_number_web_sources`) —
# 같은 표식·검증·치환을 쓴다. 웹 출처는 제목 대조를 하지 않는다: 블록은 요약(한국은 영문 번역)
# 이라 인용 제목이 원문 제목과 다르다. 대신 주소는 그 API 응답에 있던 것만이다.

_NEWS_ID_PREFIX = "N"
_WEB_ID_PREFIX = "W"
_NEWS_MARKER_RE = re.compile(r"\[([NW]\d{1,3})\]")
# 본문에 남은 표식을 지운다 — 한 괄호에 모은 꼴([N1, N2]) · 이어 쓴 꼴([N1], [N2]) · 괄호로 감싼
# 꼴(([N1], [N2]) → 빈 괄호가 남지 않게 괄호째). 실측(2026-11-30 미국 라이브): 모델이 본문 문장에
# '…기대가 높아졌고([N1], [N2])' 처럼 인용 표식을 달았고, 표식만 지우면 '(,)' 가 남았다.
_ONE_MARKER = r"\[[NW]\d{1,3}(?:[ \t]*[,·/][ \t]*[NW]?\d{1,3})*\]"
_MARKER_RUN = _ONE_MARKER + r"(?:[ \t]*[,·/]?[ \t]*" + _ONE_MARKER + r")*"
_NEWS_MARKER_ANY_RE = re.compile(
    r"[ \t]?[(（][ \t]*" + _MARKER_RUN + r"[ \t]*[)）]|[ \t]?" + _MARKER_RUN)
_QUOTE_OPEN, _QUOTE_CLOSE = "\"“", "\"”"
# 따옴표 안 제목 — 닫는 따옴표 뒤가 출처 괄호·대시·줄 끝일 때까지 늘린다. 제목 안에 따옴표가
# 있어도(한국 기사 제목에 흔하다: 삼성 "HBM 공급" 확대) 중간 따옴표에서 끊지 않는다.
_QUOTED_TAIL = r"(?=[ \t]*(?:[(（—–\-·,]|\[[NW]\d|$))"
_MARKER_THEN_QUOTE_RE = re.compile(
    r"\[([NW]\d{1,3})\][ \t]*[\"“](?P<t>[^\n]+?)[\"”]" + _QUOTED_TAIL, re.M)
# 표식을 따옴표 안에 넣은 꼴 — "[N20] 제목" (실측 2026-11-30).
_MARKER_IN_QUOTE_RE = re.compile(
    r"[\"“]\[([NW]\d{1,3})\][ \t]*(?P<t>[^\n]+?)[\"”]" + _QUOTED_TAIL, re.M)
_QUOTE_THEN_MARKER_RE = re.compile(
    r"[\"“](?P<t>[^\n\"“”]+)[\"”][ \t]*\[([NW]\d{1,3})\]", re.M)
# 위 둘의 느슨한 꼴 — 닫는 따옴표 뒤가 문장으로 이어지는 본문 인용('…" 헤드라인(Reuters …)').
# 제목 안 따옴표는 허용하지 않는다 (어디서 끝나는지 모른다). 엄격한 꼴을 먼저 돌린다.
_MARKER_THEN_QUOTE_LOOSE_RE = re.compile(r"\[([NW]\d{1,3})\][ \t]*[\"“](?P<t>[^\n\"“”]+)[\"”]")
_MARKER_IN_QUOTE_LOOSE_RE = re.compile(r"[\"“]\[([NW]\d{1,3})\][ \t]*(?P<t>[^\n\"“”]+)[\"”]")
_ANY_QUOTED_RE = re.compile(r"[\"“](?P<t>[^\n\"“”]+?)[\"”]")
# 마크다운 인라인 링크·이미지 · 자동 링크 · 참조 정의 — 모델이 직접 쓴 것을 검사한다.
_MD_LINK_RE = re.compile(
    r"(?P<img>!?)\[(?P<text>(?:\\.|[^\[\]\\\n])*)\]"
    r"\(\s*(?P<dest><[^<>\n]*>|[^\s()<>]*(?:\([^\s()]*\)[^\s()<>]*)*)"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*\)")
_AUTOLINK_RE = re.compile(r"<(?P<u>[A-Za-z][A-Za-z0-9+.\-]{1,31}:[^<>\s]*)>")
# 참조 정의는 대상이 주소 꼴일 때만 본다 — '[모니터링 리스크]: VIX ...' 같은 본문 줄을 지우지 않게.
_REF_DEF_RE = re.compile(
    r"^[ ]{0,3}\[[^\]\n]+\]:[ \t]*<?(?P<u>(?:[A-Za-z][A-Za-z0-9+.\-]*://|"
    r"(?i:javascript|vbscript|data|file):)[^\s>]*)>?[^\n]*$\n?", re.M)


def _safe_news_url(raw) -> str | None:
    """기사 URL 을 링크 대상으로 쓸 수 있으면 마크다운에 넣을 꼴로, 아니면 None.

    http(s) 이고 호스트가 있어야 한다. 공백·제어문자가 든 주소는 버린다 (실제 기사 주소에는
    없다 — 있으면 응답이 이상한 것이다). 괄호·꺾쇠는 퍼센트 인코딩 — 마크다운 링크 대상이
    그 문자에서 끊긴다.
    """
    from urllib.parse import urlparse
    s = str(raw or "").strip()
    if not s or any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in s):
        return None
    try:
        p = urlparse(s)
    except ValueError:
        return None
    if p.scheme.lower() not in ("http", "https") or not p.netloc:
        return None
    for ch, enc in (("\\", "%5C"), ("(", "%28"), (")", "%29"), ("<", "%3C"), (">", "%3E"),
                    ('"', "%22")):
        s = s.replace(ch, enc)
    return s


def _news_catalog(news: dict, price_data: dict) -> list[tuple[str, str, dict]]:
    """프롬프트에 싣는 종목 헤드라인의 번호 목록 [(번호, 티커, 기사)].

    `_build_prompt` 와 `link_cited_news` 가 **같은 함수로** 번호를 매긴다 — 순서를 두 곳에서
    따로 정하면 표식이 엉뚱한 기사로 이어진다. 순서는 프롬프트의 종목 순서(등락 오름차순).
    """
    stock_keys = sorted([k for k in price_data if not k.startswith("__")],
                        key=lambda t: price_data[t]["chg_pct"])
    out: list[tuple[str, str, dict]] = []
    for t in stock_keys:
        for n in (news or {}).get(t) or []:
            out.append((f"{_NEWS_ID_PREFIX}{len(out) + 1}", t, n))
    return out


def _title_key(s: str) -> str:
    import html
    import unicodedata
    s = unicodedata.normalize("NFKC", html.unescape(str(s or ""))).lower()
    return "".join(c for c in s if c.isalnum())


def _same_title(cited: str, original: str) -> bool:
    """모델이 옮긴 제목이 그 번호의 기사 제목인가. 번호를 잘못 붙인 인용에 링크를 걸지 않는다.

    원문 그대로 옮기라고 시키지만 말줄임·공백·따옴표 차이는 있다 — 정규화한 뒤 거의 같거나
    한쪽이 다른 쪽을 (충분히 길게) 품으면 같은 기사로 본다. 번역된 제목은 링크하지 않는다.
    """
    from difflib import SequenceMatcher
    a, b = _title_key(cited.rstrip("…").rstrip(".")), _title_key(original)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 8 and short in long_:
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def _md_link_text(s: str) -> str:
    """링크 글자 안의 마크다운 메타 문자를 막는다 — 제목의 [단독] 이 링크 문법을 깨지 않게."""
    return re.sub(r"([\\\[\]<>`*_])", r"\\\1", s)


def link_cited_news(report: str, catalog: list[tuple[str, str, dict]]) -> str:
    """브리핑 본문의 뉴스 인용을 수집한 기사 링크로 바꾼다. 링크는 **수집한 URL 로만** 건다.

    1) 모델이 직접 쓴 링크(인라인·이미지·자동 링크·참조 정의)는 수집한 URL 이 아니면 글자로 푼다.
    2) `[N3] "제목"` · `"제목" [N3]` → `"[제목](url)"` — 그 번호의 기사이고 제목이 맞을 때만.
       웹 출처 `[W2]` 는 그 API 응답의 주소로 링크한다 (제목 대조 없음 — 위 머리 주석).
    3) 표식 없이 수집한 기사 제목을 그대로 옮긴 인용도 같은 기사 하나로만 읽히면 링크한다.
    4) 남은 표식은 지운다 (모르는 번호·URL 없는 기사·제목 불일치).
    """
    if not report:
        return report
    by_id: dict[str, tuple[str, str | None]] = {}
    web_ids: set[str] = set()
    for nid, _t, n in catalog:
        by_id[nid] = (str(n.get("title") or ""), _safe_news_url(n.get("link")))
        if nid.startswith(_WEB_ID_PREFIX):
            web_ids.add(nid)
    allowed = {u for _, u in by_id.values() if u}

    unlinked: list[str] = []

    def _dest_ok(dest: str) -> bool:
        d = dest.strip()
        if d.startswith("<") and d.endswith(">"):
            d = d[1:-1].strip()
        return d in allowed or _safe_news_url(d) in allowed

    def _unlink(m: re.Match) -> str:
        if not m.group("img") and _dest_ok(m.group("dest")):
            return m.group(0)
        unlinked.append(m.group("dest"))
        return m.group("text")

    out = _MD_LINK_RE.sub(_unlink, report)

    def _unlink_auto(m: re.Match) -> str:
        if _dest_ok(m.group("u")):
            return m.group(0)
        unlinked.append(m.group("u"))
        return m.group("u")

    out = _AUTOLINK_RE.sub(_unlink_auto, out)
    def _drop_ref(m: re.Match) -> str:
        if _dest_ok(m.group("u")):
            return m.group(0)
        unlinked.append(m.group("u"))
        return ""

    out = _REF_DEF_RE.sub(_drop_ref, out)

    linked = dropped = 0

    def _link(nid: str, cited: str) -> str | None:
        # 번호 정규화 — 모델이 [N03] 처럼 써도 같은 번호다.
        key = f"{nid[0]}{int(nid[1:])}"
        title, url = by_id.get(key, ("", None))
        if not url or not cited.strip():
            return None
        # 웹 출처([W])는 제목을 대조하지 않는다 — 블록이 요약·번역이라 인용 제목이 원문과 다르다.
        # 주소는 그 API 응답에 있던 것뿐이다 (`_number_web_sources`).
        if key in web_ids or _same_title(cited, title):
            return f"\"[{_md_link_text(cited)}]({url})\""
        return None

    def _sub_marker_first(m: re.Match) -> str:
        nonlocal linked, dropped
        got = _link(m.group(1), m.group("t"))
        if got:
            linked += 1
            return got
        dropped += 1
        return f"\"{m.group('t')}\""

    def _sub_marker_after(m: re.Match) -> str:
        nonlocal linked, dropped
        got = _link(m.group(2), m.group("t"))
        if got:
            linked += 1
            return got
        dropped += 1
        return f"\"{m.group('t')}\""

    out = _MARKER_THEN_QUOTE_RE.sub(_sub_marker_first, out)
    out = _MARKER_IN_QUOTE_RE.sub(_sub_marker_first, out)
    out = _MARKER_THEN_QUOTE_LOOSE_RE.sub(_sub_marker_first, out)
    out = _MARKER_IN_QUOTE_LOOSE_RE.sub(_sub_marker_first, out)
    out = _QUOTE_THEN_MARKER_RE.sub(_sub_marker_after, out)

    # 표식을 빠뜨린 인용 — 제목이 수집한 기사와 **정확히** 같고 그 제목이 한 URL 로만 읽힐 때.
    url_by_title: dict[str, set] = {}
    for title, url in by_id.values():
        if url and _title_key(title):
            url_by_title.setdefault(_title_key(title), set()).add(url)

    def _sub_plain(m: re.Match) -> str:
        nonlocal linked
        t = m.group("t")
        urls = url_by_title.get(_title_key(t))
        if t.startswith("[") or not urls or len(urls) != 1:
            return m.group(0)
        linked += 1
        return f"\"[{_md_link_text(t)}]({next(iter(urls))})\""

    out = _ANY_QUOTED_RE.sub(_sub_plain, out)

    leftover = _NEWS_MARKER_ANY_RE.findall(out)
    if leftover:
        dropped += len(leftover)
        out = _NEWS_MARKER_ANY_RE.sub("", out)

    if unlinked:
        # 모델이 수집하지 않은 주소를 썼다 — 화면에서 눌리지 않게 풀었다. 지어낸 URL 일 수 있다.
        logger.warning("브리핑 뉴스 링크: 수집하지 않은 링크 %d개를 글자로 풀었다 — %s",
                       len(unlinked), unlinked[:5])
    if dropped:
        logger.info("브리핑 뉴스 링크: 표식 %d개는 링크하지 않았다 (모르는 번호·URL 없음·제목 불일치)",
                    dropped)
    logger.info("브리핑 뉴스 링크: %d개 연결 (수집 기사 %d건)", linked, len(catalog))
    return out


# ── 브리핑 프롬프트의 규칙 문장 — 개인 브리핑(`_build_prompt`)과 공용 종목 블록(`_build_why_prompt`)이
# 같은 문장을 쓴다. 두 곳에 따로 적으면 한쪽만 고쳐지는 사본이 된다.

def _rule_news_time(news_zone: str) -> str:
    return (f"뉴스 시각은 위 목록의 표기를 시간대({news_zone})까지 그대로 옮기고, 시각을 모르면 날짜만, "
            "날짜도 모르면 적지 마라.\n")


def _rule_dates(date_str: str) -> str:
    # 날짜: 미국 11-27 세션 브리핑이 웹 수집 블록의 '11월 30일 나스닥 +2.31% 반등' 을 옮겼다
    # (QA 2026-11-30). 수집은 오늘 하므로 그 뒤 날짜의 등락이 섞여 들어온다.
    return (f"이 브리핑의 모든 시장 등락(지수·종목의 %·포인트·종가)은 기준 세션 {date_str} 의 것이다. "
            f"웹 수집 블록에 {date_str} 아닌 날짜의 지수·종목 등락이 있어도 인용하지 말고, 본문에 다른 날짜의 "
            "시장 등락을 쓰지 마라. 위 자료에 없는 날짜를 만들어 적지 마라.\n")


def _rule_sources() -> str:
    # 출처: 한국 브리핑이 '연합뉴스 계열' · '국내 경제지' 를 출처로 적었다 (QA 2026-11-30).
    return ("주요 관련 뉴스의 출처는 위 목록에 적힌 매체명을 그대로 옮긴다. 웹 수집 블록에서 인용하면 그 "
            "블록에 적힌 매체명만 쓰고, 매체명이 없으면 '웹 수집(매체 미상)' 이라고 적어라. "
            f"{'·'.join(repr(x) for x in _VAGUE_SOURCES)} 처럼 뭉뚱그린 출처를 지어내지 마라.\n")


# 링크: 시스템이 번호 표식을 수집한 기사 주소로 바꾼다 (`link_cited_news`). 모델은 주소를 모른다.
_RULE_MARKERS = (
    "위 목록의 기사를 인용할 때는 그 기사 앞의 번호 표식(예: [N3])을 따옴표 제목 바로 앞에 그대로 "
    "붙이고, 제목은 목록의 원문 그대로(번역·요약 없이) 옮겨라. 웹 수집 블록에서 인용하면 그 내용에 "
    "달린 출처 번호(예: [W2], 블록 끝 '출처 목록' 참고)를 같은 자리에 붙인다. 번호가 없는 기사에는 "
    "번호를 지어 붙이지 마라. 번호 표식은 따옴표 제목 바로 앞에만 쓰고 본문 문장 안에는 쓰지 "
    "마라. URL·마크다운 링크는 쓰지 마라 — 링크는 시스템이 번호로 붙인다. 그 종목의 [N] 기사가 "
    "있으면 '주요 관련 뉴스' 에 그 기사를 먼저 싣고 웹 수집 블록 기사는 그 뒤에 둬라.\n"
)

# 한국: 네이버 종목 헤드라인([N])은 시각이 확인된 국내 기사이고 주소가 있다. 웹 수집은
# 영문 요약이다 — 라이브(2026-11-30)에서 모델이 [N] 12건을 두고 웹 요약만 인용했다.
_RULE_KR_NAVER = (
    "한국 종목의 '관련 뉴스' 목록([N])은 게시 시각이 확인된 국내 기사다. 섹션 2(Why It Moved)의 "
    "핵심 원인과 주요 관련 뉴스는 이 목록을 첫 근거로 삼고, 그 종목에 [N] 기사가 있으면 주요 "
    "관련 뉴스에 반드시 1개 이상 [N] 번호와 원문 제목으로 싣는다. 웹 수집 블록은 [N] 에 없는 "
    "맥락(수급·정책)을 보탤 때만 쓴다.\n"
)

# 한국 시장 관점 — 개인 브리핑의 문체 줄과 공용 종목 블록이 같이 쓴다.
_KR_VIEW = (
    "**한국 투자자 관점**으로 쓴다. 코스피·코스닥 수급, 원/달러 환율, 외국인·기관 매매,\n"
    "국내 업황과 정책을 축으로 해석하고, 해외 이슈는 국내 시장에 전이되는 경로로만 다뤄라.\n"
    "근거는 국내 경제지(한국경제·매일경제·연합인포맥스·이데일리·조선비즈 등)를 우선한다.\n"
    "금액은 원화(조/억)로 쓰고 달러로 환산하지 마라."
)


def _section2_format(stock_slot: str, news_zone: str) -> str:
    """섹션 2(Why It Moved)의 종목 블록 형식 — 개인 프롬프트(옛 형식)와 공용 블록 프롬프트가 같이 쓴다."""
    return (f"### 🚀 [{stock_slot}] ([+X.XX%]) — [핵심 이유 한 줄 요약]\n"
            "* **핵심 원인:** [구체적 원인 2문장]\n"
            "* **주요 관련 뉴스:**\n"
            f"  - [N번호] \"[헤드라인]\" (출처 / MM/DD HH:MM {news_zone})\n")


def _build_prompt(holdings: dict, price_data: dict, news: dict,
                  market: str = "US", *, kr_press: str | None = None,
                  web_ctx: str = "", names: dict | None = None) -> str:
    """브리프 프롬프트. 바깥을 보지 않는다 — 수집은 호출자가 끝내고 넘긴다.

    `kr_press` · `web_ctx` 는 `_news_section` 을 본다. `names` 는 {티커: 종목명}
    (호출자가 `markets.name_map_for` 로 구해 넘긴다).

    한국 브리핑 소제목이 코드였다 — "005930.KS (-7.01%)", "005930·000660" (ISSUES L-1·
    Q-26). 프롬프트가 종목을 코드로만 주고 형식도 `[Ticker]` 였으니 모델은 코드를 썼다.
    한국은 스냅샷에 종목명을 붙이고 소제목·요약을 종목명으로 쓰게 한다. 미국 티커는
    그 자체가 읽히는 이름이라 형식을 바꾸지 않는다.
    """
    def _lbl(t: str) -> str:
        n = (names or {}).get(t)
        return f"{n}({t})" if n and n != t else t
    # 통화 포맷을 여기서 다시 만들지 않는다. `cur + 포맷 지정자` 로 조립하면
    # 원화 소수 자릿수 같은 규칙이 이 파일에만 빠지는 사본이 하나 더 생긴다 —
    # `_fmt_amount` 가 프론트와 갈렸던 것이 정확히 그렇게 시작했다 (§1.4).
    from backend.services.report_writer import _fmt_price

    is_kr    = market == "KR"
    cur_code = "KRW" if is_kr else "USD"

    def _money(v) -> str:
        return _fmt_price(v, cur_code)

    def _signed(v) -> str:
        """손익은 부호가 보여야 한다. 음수 부호는 `_fmt_price` 가 붙인다."""
        return f"+{_money(v)}" if v > 0 else _money(v)

    stock_keys = sorted(
        [k for k in price_data if not k.startswith("__")],
        key=lambda t: price_data[t]["chg_pct"],
    )
    # 등락을 못 구한 보유 종목 (`_fetch_price_data` 의 `__missing`). 스냅샷에서 빼면
    # 그 종목이 없었던 것처럼 되고 합계도 조용히 줄어든다 — 모델은 알 방법이 없다
    # (§1.3·B3). `ai_analysis.generate_daily_brief` 가 이미 같은 규칙으로 적는다.
    missing: dict = price_data.get("__missing") or {}
    date_str   = price_data.get("__date", datetime.now().strftime("%Y년 %m월 %d일"))
    total_val  = sum(price_data[t]["pos_val"] for t in stock_keys)
    total_pnl  = sum(price_data[t]["day_pnl"]  for t in stock_keys)
    # 현금은 없다 (운영자 결정 2026-12-03) — 프롬프트에 현금 줄을 싣지 않는다.
    session_pnl = price_data.get("__pnl")

    def _trade_note(row: dict) -> str:
        if row.get("sold_in_session"):
            return "  (세션 중 전량 매도 — 1일 P&L 은 체결가 기준)"
        if row.get("traded_in_session"):
            return "  (세션 중 매매 있음 — 1일 P&L 은 체결가 반영)"
        return ""

    snap_lines = [
        f"  {_lbl(t)}: 종가 {_money(price_data[t]['close'])}  전일대비 {price_data[t]['chg_pct']:+.2f}%  "
        f"1일 P&L {_signed(price_data[t]['day_pnl'])}  "
        # 섹터가 없으면 없다고 적는다. 값 자리에 'N/A'·'None' 을 넣으면 모델이 그걸
        # 섹터 이름처럼 옮긴다 (B2).
        f"섹터 {price_data[t].get('sector') or '정보 없음'}"
        + _trade_note(price_data[t])
        for t in stock_keys
    ] + [f"  {_lbl(t)}: 데이터 없음 — {why}" for t, why in missing.items()]

    if missing:
        miss_names = ", ".join(_lbl(t) for t in missing)
        total_lines = (f"전체 주식 평가액: {miss_names} 의 평가액이 없어 합산 불가\n"
                       f"전일 총 P&L: {miss_names} 데이터 없음 — 합산 불가")
    elif session_pnl and session_pnl.get("pct") is not None:
        # 화면 1DAY 카드와 같은 값 — 그 세션 하루의 보유 종목 시간가중 수익률 (그날 체결은
        # 체결가로). 비율을 같이 준다: 모델이 '평가액 대비' 같은 다른 분모로 % 를 지어냈다
        # (QA 2026-11-30: 미국 +0.73% · 카드 +0.48%, 한국 '주식 평가액 기준 +5.78%').
        total_lines = (f"전체 주식 평가액: {_money(total_val)}\n"
                       f"전일 총 P&L: {_signed(session_pnl['val'])} ({session_pnl['pct']:+.2f}% — "
                       "보유 종목의 세션 하루 수익률(그날 매매는 체결가 기준). 이 비율만 인용하고 "
                       "다른 분모로 새 % 를 만들지 마라)")
    else:
        total_lines = (f"전체 주식 평가액: {_money(total_val)}\n"
                       f"전일 총 P&L: {_signed(total_pnl)}")

    if is_kr:
        bench_key, bench_name = "KOSPI", "KOSPI"
        macro_parts = [
            ("KOSDAQ",  price_data.get("__KOSDAQ"), ""),
            # 방향을 말로 붙인다 — 모델이 USD/KRW 하락을 '원화 약세' 로 뒤집어 읽었다 (QA 2026-11-30)
            ("원/달러" + ("" if not (price_data.get("__USDKRW") or {}).get("chg_pct")
                         else "(하락 = 원화 강세 · 달러 약세)" if price_data["__USDKRW"]["chg_pct"] < 0
                         else "(상승 = 원화 약세 · 달러 강세)"), price_data.get("__USDKRW"), ""),
        ]
    else:
        bench_key, bench_name = "SPY", "S&P 500"
        macro_parts = [
            ("VIX",     price_data.get("__VIX"), ""),
            ("10Y TNX", price_data.get("__TNX"), "%"),
        ]
    # 그 시장의 변동성 지수가 위 목록에 없으면(한국 VKOSPI) 여기서 더한다. 미국
    # 브리프에는 VIX 가 있는데 한국 브리프에는 변동성 지표가 하나도 없었다.
    # 못 받았으면 "VKOSPI: 데이터 없음" 으로 나간다 — 빼지 않는다.
    vol_label = _vol_outside_benchmarks(market)
    if vol_label:
        macro_parts.append((vol_label, price_data.get("__VOL"), ""))
    macro_line = _macro_line(macro_parts)
    # 벤치마크 등락도 같은 규칙이다. `.get('chg_pct', 0)` 이면 값이 없을 때 '보합' 이 된다.
    bench_chg = (price_data.get(f"__{bench_key}") or {}).get("chg_pct")
    spy_line = (f"{bench_key} 전일 변동: {bench_chg:+.2f}%" if bench_chg is not None
                else f"{bench_key} 데이터 없음")
    # 그리고 없으면 비교를 시키지 않는다. 스냅샷은 "KOSPI 데이터 없음" 이라고 적고
    # 출력 형식은 "[아웃퍼폼/언더퍼폼]" 을 채우라고 하면, 채울 곳은 기억뿐이다.
    # 보유 종목 일부의 등락이 없을 때도 같다 — 포트폴리오 쪽 합계가 '합산 불가' 다.
    if bench_chg is None:
        no_cmp = f"벤치마크({bench_name}) 등락 데이터가 없어"
    elif missing:
        no_cmp = f"보유 종목 일부({', '.join(_lbl(t) for t in missing)})의 등락이 없어"
    else:
        no_cmp = None
    bench_cmp = (
        f"전일 포트폴리오 전체 자산은 벤치마크({bench_name}) 대비 [아웃퍼폼/언더퍼폼] 했습니다. "
        "[구체적 수치 포함 1~2문장]"
        if no_cmp is None else
        f"{no_cmp} 대비 성과는 판단하지 않았습니다. [포트폴리오 자체 수치로 1~2문장]"
    )

    # 시각은 `_news_time_label` 이 시간대(ET/KST)를 붙여 둔다.
    # 마감 뒤(유예 안) 기사는 원인 재료와 **다른 블록**에 싣는다. 같은 목록에 '장 마감 직후
    # 보도' 꼬리표만 달았을 때는 그 뜻을 프롬프트가 말하지 않아, 16:20 ET 실적 발표가 그 세션
    # 등락의 원인으로 인용될 수 있었다. 버리지 않는 것은 섹션 3(오늘 볼 것)의 재료라서다.
    # 헤드라인마다 번호 표식([N3])을 붙인다 — 인용한 기사에 링크를 거는 열쇠다
    # (`link_cited_news`). 번호는 `_news_catalog` 하나가 매긴다.
    nid_of = {id(n): nid for nid, _t, n in _news_catalog(news, price_data)}
    news_text = ""
    after_lines: list[str] = []
    for t in stock_keys:
        items = news.get(t, [])
        before = [n for n in items if not n.get("_after_close")]
        if before:
            news_text += f"\n[{_lbl(t)} 관련 뉴스]\n"
            for n in before:
                news_text += f"  - [{nid_of[id(n)]}] \"{n['title']}\" ({n['publisher']}, {n['time']})\n"
        after_lines += [f"  - [{_lbl(t)}] [{nid_of[id(n)]}] \"{n['title']}\" ({n['publisher']}, {n['time']})\n"
                        for n in items if n.get("_after_close")]
    if after_lines:
        news_text += f"\n[{_AFTER_CLOSE_HEADER}]\n" + "".join(after_lines)

    big_movers = [t for t in stock_keys if abs(price_data[t]["chg_pct"]) >= 3.0]
    # "전 종목 3% 미만" 은 등락을 모르는 종목까지 단정한다. 모르는 종목이 있으면 범위를 적는다.
    big_movers_str = (", ".join(_lbl(t) for t in big_movers) if big_movers
                      else "없음 (전 종목 3% 미만 변동)" if not missing
                      else "없음 (등락을 구한 종목 기준 — 데이터 없는 종목은 제외)")

    tz_label = "한국시간" if is_kr else "미국 동부시간"
    # 뉴스 시각의 시간대 표기와 기준 세션 마감 — 종목 헤드라인은 `_collect_news` 가 이미
    # 마감+유예로 잘랐다. 웹 수집 블록(Perplexity)은 시각이 없는 글이라 자를 수 없어서
    # 지시로 막는다: 마감 뒤 사건은 섹션 2(원인)가 아니라 섹션 3(오늘 볼 것)에서만.
    news_zone = "KST" if is_kr else "ET"
    # 마감 시각은 그 세션의 것이다 — 조기 폐장일은 13:00 ET (`market_calendar.us_close_time`).
    brief_session = _iso_date(price_data.get("__session"))
    close_label = (_session_close_label("MACRO", brief_session, market) if brief_session is not None
                   else "15:30 KST" if is_kr else "16:00 ET")
    session_rule = (
        f"'관련 뉴스' 목록은 기준 세션({date_str}) 마감({close_label}) 전에 나온 기사다. "
        f"'{_AFTER_CLOSE_HEADER}' 블록은 마감 뒤 {_NEWS_CLOSE_GRACE_MIN}분 안에 나온 기사(장 마감 후 "
        "실적·공시·마감 정리 기사)라 그 세션 등락의 원인이 될 수 없다 — 섹션 2의 핵심 원인·주요 관련 "
        "뉴스로 쓰지 말고 섹션 3에서만 다뤄라. "
        "웹 수집 블록에 마감보다 늦게 나온 사건(장 마감 후 공시·다음 날 보도 등)이 "
        "있어도 섹션 2의 원인으로 쓰지 말고 섹션 3에서만 다뤄라.\n"
        + _rule_news_time(news_zone)
        + _rule_dates(date_str)
        + _rule_sources()
        + _RULE_MARKERS
        + (_RULE_KR_NAVER if is_kr else "")
        + REVIEW_TONE_RULE
    )
    # 출력 형식에서 종목을 가리키는 자리. 한국은 종목명 — 코드로 쓴 소제목
    # ("005930.KS (-7.01%)")이 읽히지 않았다 (L-1). 미국 티커는 그대로 읽힌다.
    stock_slot = "종목명" if is_kr else "Ticker"
    name_rule = ("종목은 위 스냅샷의 종목명(괄호 앞 이름)으로 쓴다. 소제목·요약·본문에 "
                 "숫자 종목 코드만 적지 마라.\n" if is_kr else "")
    # 이 프롬프트를 받는 호출(generate_daily_report 의 마지막 messages.create)에는
    # web_search 도구가 없다. 검색은 그 앞 단계에서 이미 끝나 '웹서치 추가 컨텍스트'
    # 로 붙어 온다. 여기서 "웹서치로 보완하라"고 시키면 모델은 못 한다고 말하지
    # 않고 학습 지식으로 채우고, 그 결과가 오늘 날짜가 박힌 리포트에 최신 뉴스인
    # 것처럼 실린다. 있는 자료로만 쓰라고 한다.
    style_line = (
        "아래 제공된 데이터로만 작성하라. 검색하거나 기억에 의존하지 마라.\n"
        "아래 형식을 엄격히 따른 데일리 브리프를 한국어로 작성하라.\n"
        + _KR_VIEW
        if is_kr else
        "아래 제공된 데이터로만 작성하라. 검색하거나 기억에 의존하지 마라.\n"
        "아래 형식을 엄격히 따른 월가 인텔리전스 스타일 데일리 브리프를 한국어로 작성하라."
    )

    # 섹션 3 의 '매크로 변수' 는 **위 스냅샷의 매크로 지표**만 가리킨다. 예전에는
    # "금리/환율/VIX" 를 두 시장에 똑같이 물었는데 한국 스냅샷에는 VIX 가 없다
    # (`_BENCHMARKS["KR"]` 은 KOSPI·KOSDAQ·원/달러). 값 없이 물으면 모델이 채울
    # 곳은 기억뿐이고, 그렇게 채워지는 것도 한국 변동성이 아니라 미국 VIX 다.
    # 목록을 시장별로 다시 적으면 `_BENCHMARKS` 와 어긋나는 사본이 하나 더 생긴다.

    # 섹션 2(Why It Moved). `price_data["__why"]`(생성 경로 `_generate_daily_report` 가 싣는다)가 있으면
    # 섹션 2 는 모든 사용자가 같이 쓰는 종목 블록으로 시스템이 채운다 (운영자 요청 2026-12-07) — 모델은
    # 그 자리 표식(WHY_SLOT)만 남기고 섹션 1·3 을 쓴다. 섹션 2 에 실릴 종목 목록은 받는다 (섹션 1 이
    # 그 목록과 어긋나지 않게). 없으면 옛 형식 — 모델이 섹션 2 까지 쓴다 (운영 경로는 쓰지 않는다).
    why = price_data.get("__why")
    if why is None:
        why_rule = ("절대 변동 3% 이상 종목은 반드시 섹션 2에 포함하고, 원인 분석은 뉴스 + 금융공학적 "
                    "시각으로 작성하라.\n")
        section2 = ("## 2. 주요 종목별 등락 원인 분석 (Why It Moved)\n"
                    "[변동성 종목 각각에 대해 아래 블록 반복. 상승은 🚀, 하락은 📉 이모지 사용.]\n\n"
                    + _section2_format(stock_slot, news_zone) + "\n---\n\n")
    else:
        listed = ", ".join(f"{_lbl(t)}({price_data[t]['chg_pct']:+.2f}%)" for t in why
                           if t in price_data) or "없음"
        why_rule = (f"섹션 2(Why It Moved)는 시스템이 종목별 원인 분석으로 채운다 — 직접 쓰지 말고, 출력 형식의 "
                    f"{WHY_SLOT} 줄을 글자 그대로 그 자리에 둬라. 섹션 2에 실리는 종목: {listed}. "
                    "섹션 1·3에서 이 종목들의 등락 원인을 다시 풀어 쓰지 마라.\n")
        section2 = f"{WHY_SLOT}\n\n"

    return f"""아래는 {date_str} 기준 포트폴리오 데이터와 관련 뉴스입니다.

=== 포트폴리오 스냅샷 ===
{chr(10).join(snap_lines)}
{total_lines}
{spy_line}
매크로 지표: {macro_line}
절대 변동 3% 이상 종목: {big_movers_str}

=== 관련 뉴스 ===
{_news_section(news_text, kr_press, web_ctx, market)}

=== 지시사항 ===
{style_line}
{name_rule}미사여구 없이 핵심만. 섹션 순서·제목·구분선(---)을 정확히 유지할 것.
{why_rule}{session_rule}
=== 출력 형식 ===
# 📊 ALPHA TERMINAL DAILY BRIEF ({date_str} 정산({tz_label}))

## 1. 포트폴리오 전일 요약 (Portfolio Snapshot)
* **최고 상승 종목:** [{stock_slot}] ([+X.XX%])
* **최대 하락 종목:** [{stock_slot}] ([-X.XX%])
* **특이 사항:** {bench_cmp}

---

{section2}## 3. 오늘 장 시작 전 매크로 및 섹터 헤드업 (Today's Watch Items)
* **[매크로 변수]:** [위 '매크로 지표' 가 보유 종목에 미칠 영향 1문장. 거기 없는 지표는 끌어오지 말 것]
* **[모니터링 리스크]:** [오늘 실적 발표 또는 경제지표가 있는 종목 경고 1문장]
* **[검토해 볼 만한 점]:** [현재 모멘텀·수급에서 살펴볼 거리 1문장 — 매매 지시가 아니라 점검할 점으로]
"""


def _perplexity_search(query: str, market: str = "US") -> str:
    """Perplexity sonar로 실시간 웹 검색. API 키 없거나 오류 시 빈 문자열 반환.

    두 경우 모두 "" 를 돌려주므로, 어느 쪽이었는지는 로그에만 남는다.
    호출자가 추측해서 기록하면 진단이 엉뚱한 곳으로 간다.

    브리핑 생성 중(`generate_daily_report` 가 `_WEB_SOURCES` 를 연 동안)에는 응답의 출처 주소에
    [W] 번호를 매겨 본문 인용 번호를 바꾸고 출처 목록을 붙인다 (`_number_web_sources`).
    """
    from backend.services import perplexity
    registry = _WEB_SOURCES.get()
    if registry is None:
        return perplexity.search(query, market=market, max_tokens=1500,
                                 label="daily-report")
    got: list = []
    text = perplexity.search(query, market=market, max_tokens=1500,
                             label="daily-report", sources=got)
    return _number_web_sources(text, got, registry)


# 브리핑 한 번의 웹 출처 번호표. `generate_daily_report` 가 열고 닫는다. 인자로 넘기지 않는 것은
# 수집 함수(`_collect_*_news`·`_generate_with_claude`)의 시그니처를 바꾸지 않기 위해서다 — 잡 스레드
# 하나가 브리핑 하나를 만들므로 컨텍스트 변수가 그 브리핑에만 묶인다.
_WEB_SOURCES: "contextvars.ContextVar[list | None]" = contextvars.ContextVar(
    "daily_brief_web_sources", default=None)
_PPLX_CITE_RE = re.compile(r"([ \t]*)\[(\d{1,2})\]")


def _number_web_sources(text: str, sources: list[dict], registry: list[dict]) -> str:
    """웹 수집 본문의 인용 번호([1])를 브리핑 전체 번호([W3])로 바꾸고 출처 목록을 붙인다.

    `sources` 는 그 응답의 출처(`perplexity.response_sources`). http(s) 주소만 번호를 받고
    `registry` 에 쌓인다 — 링크 단계(`link_cited_news`)가 이 표로만 주소를 붙인다. 번호를 못 받은
    인용([7] 인데 출처 7 이 없거나 주소가 이상함)은 지운다 — 모델이 엉뚱한 번호로 옮기지 않게.
    """
    from urllib.parse import urlparse
    if not text:
        return text
    local: dict[int, str] = {}
    lines = []
    for s in sources:
        url = _safe_news_url(s.get("url"))
        if not url:
            continue
        wid = f"{_WEB_ID_PREFIX}{len(registry) + 1}"
        registry.append({"id": wid, "title": str(s.get("title") or ""), "link": url,
                         "date": str(s.get("date") or "")})
        local[int(s.get("n") or 0)] = wid
        host = urlparse(url).netloc.lower()
        host = host[4:] if host.startswith("www.") else host
        meta = ", ".join(x for x in (host, str(s.get("date") or "")[:10]) if x)
        title = str(s.get("title") or "").strip()
        lines.append(f"  - [{wid}] " + (f"\"{title}\" ({meta})" if title else f"({meta})"))

    def _renumber(m: re.Match) -> str:
        wid = local.get(int(m.group(2)))
        return f"{m.group(1)}[{wid}]" if wid else ""

    body = _PPLX_CITE_RE.sub(_renumber, text)
    if lines:
        body += "\n출처 목록 (본문의 [W] 번호):\n" + "\n".join(lines)
    return body


def _web_catalog(registry: list[dict] | None) -> list[tuple[str, str, dict]]:
    """웹 출처 번호표를 `link_cited_news` 의 목록 꼴로."""
    return [(r["id"], "", r) for r in (registry or [])]


# ── 섹션 2 — 모든 사용자가 같이 쓰는 종목 블록 (운영자 요청 2026-12-07) ──────────────────────
#
# "데일리 브리핑도 하루 단위로 종목별로 모든 사용자에게 똑같이 … 두 사용자가 겹치는 종목이 포함되면
# 해당 종목에 대한 분석과 뉴스 링크는 최초 사용자 때 만들어진 것을 저장해서 다른 사용자에게도 사용해서
# 똑같이 보여 주도록". 범위는 섹션 2(Why It Moved)의 종목 블록뿐이다 — 섹션 1·3 은 지금처럼 사용자마다
# 모델이 쓴다 (통합 범위 정정 2026-12-07).
#
#   · 키 = (그 종목 **자기 시장**, 그 시장의 확정 세션 = 그 종목 등락의 기준일 `as_of`, 티커).
#     미국 종목은 16:00 ET(조기 폐장 13:00) 확정 세션, 한국 종목은 16:00 KST 확정 세션 — 사용자
#     화면 시장·접속 시각과 무관하다. 다음 세션이 확정되면 `as_of` 가 바뀌어 새 블록이다.
#   · 블록에는 개인 정보가 없다. 블록을 만드는 모델 호출은 **따로** 하고 그 프롬프트에는 종가·등락률·
#     섹터·뉴스만 싣는다 (`_build_why_prompt` — 보유 수량·평가액·손익·매입가·매매는 넘기지 않는다).
#   · 처음 그 종목을 다룬 사용자의 브리핑 때 만들어 `common_cache` 에 두고(`shared_cache`, 인스턴스
#     사이 lease), 같은 키의 다른 사용자는 글자 그대로 쓴다 — 같은 분석, 같은 링크.
#   · 인용 링크(`link_cited_news`)와 어조 검사(`review_tone_pass`)는 블록을 만들 때 적용하고, 저장된
#     블록에 그대로 남는다. 개인 부분은 개인 부분의 링크 목록으로 따로 링크한다 — 한 번에 링크하면
#     개인 목록에 없는 블록의 링크가 글자로 풀린다.
#   · 실패(모델 예외·형식 어긋남·등락 없음)는 저장하지 않는다 — 짧은 실패 표식(neg)만. 그 종목은 그
#     사용자의 섹션 2 에 '분석을 만들지 못했다' 로 나가고, 그 브리핑은 재사용 대상이 아니다
#     (`__why_failed` → routers/reports 의 complete=false).

# 개인 프롬프트의 섹션 2 자리 — 모델이 이 줄을 남기고, 조립(`_assemble_brief`)이 블록으로 바꾼다.
WHY_SLOT = "[[섹션 2 자리]]"

# 섹션 2 에 싣는 종목 (코드가 정한다 — 예전에는 모델이 '변동성 종목' 을 골랐다):
#   |전일 대비| ≥ 3% 인 보유 종목 **전부**, 그런 종목이 3개보다 적으면 |등락|이 큰 순으로 3개까지 채운다.
#   등락을 못 구한 종목(`__missing`)은 넣지 않는다 (섹션 1 에 '데이터 없음' 으로 나간다).
#   순서: |등락| 큰 순, 같으면 티커 순.
_WHY_MOVE_PCT = 3.0
_WHY_MIN_ITEMS = 3

_WHY_PREFIX = "brief_why"          # shared_cache.SHARED_PREFIXES 에 등록돼 있다 (만료 행 정리)
_WHY_FORMAT = "v1"                 # 블록 형식·규칙을 크게 바꾸면 올린다 (같은 세션의 옛 블록을 버린다)
# 블록은 그 세션 동안만 새로 읽힌다 — 지난 브리핑은 reports 본문에 통째로 저장돼 다시 열 때 이 캐시를
# 보지 않는다. 주말·연휴를 건너 같은 세션을 다시 보는 경우만 덮으면 된다.
_WHY_TTL = 4 * 86400
_WHY_NEG_TTL = 120                 # 실패 표식 — 사용자 수만큼 모델을 다시 부르지 않게 짧게만
_WHY_WAIT = 180.0                  # 다른 인스턴스가 만드는 블록을 기다리는 상한 (모델 호출은 30~60초)
_WHY_BATCH = 6                     # 모델 한 번에 싣는 종목 수 — 길어지면 출력이 잘린다
_WHY_GATHER_SEC = 0.15             # 같은 브리핑의 키들이 한 번의 모델 호출로 모이기를 기다리는 시간
_WHY_FAILED_NOTE = "원인 분석을 만들지 못했습니다 — 잠시 뒤 브리핑을 다시 만들면 새로 작성합니다."

# 블록 구분 줄 — `=== 블록: 005930.KS ===`.
_WHY_DELIM_RE = re.compile(r"^[ \t]*=+[ \t]*블록[ \t]*[:：][ \t]*(?P<t>[^\s=]+)[ \t]*=+[ \t]*$", re.M)


def why_it_moved_tickers(price_data: dict) -> list[str]:
    """섹션 2 에 실을 종목 — 위 규칙 (`_WHY_MOVE_PCT`·`_WHY_MIN_ITEMS`). 결정적이다."""
    rows = [(t, float(r["chg_pct"])) for t, r in price_data.items()
            if not t.startswith("__") and isinstance(r, dict) and r.get("chg_pct") is not None]
    rows.sort(key=lambda x: (-abs(x[1]), x[0]))
    big = [t for t, c in rows if abs(c) >= _WHY_MOVE_PCT]
    if len(big) >= _WHY_MIN_ITEMS:
        return big
    return [t for t, _ in rows[:_WHY_MIN_ITEMS]]


def _stock_market(ticker: str) -> str:
    """종목 자기 시장 — 세션·시간대와 같은 판정(`market_calendar.uses_kr_session_calendar`)."""
    from backend.services.market_calendar import uses_kr_session_calendar
    return "KR" if uses_kr_session_calendar(ticker) else "US"


def why_block_key(ticker: str, session: date) -> str:
    """공용 블록 키 — `brief_why:v1:{종목 시장}:{세션}:{티커}`. 개인 정보는 들어가지 않는다 (§2.2)."""
    t = str(ticker).upper().strip()
    return f"{_WHY_PREFIX}:{_WHY_FORMAT}:{_stock_market(t)}:{session.isoformat()}:{t}"


def _why_session(ticker: str, row: dict, price_data: dict, market: str) -> date | None:
    """블록 키의 세션 — 그 종목 등락의 기준일(`as_of`, 자기 시장 확정 세션). 없으면 브리핑 세션을
    쓰되 브리핑 시장과 종목 시장이 같을 때만 (다른 시장의 세션 날짜를 빌리지 않는다)."""
    s = _iso_date(row.get("as_of"))
    if s is not None:
        return s
    if _stock_market(ticker) == market:
        return _iso_date(price_data.get("__session"))
    return None


def _public_row(row: dict) -> dict:
    """블록 프롬프트에 넘기는 칸 — 모두에게 같은 것만 (종가·등락·섹터·기준일)."""
    return {k: row.get(k) for k in ("close", "prev", "chg_pct", "sector", "as_of")}


def _before_close(news: dict, tickers) -> dict:
    """블록에는 그 세션 마감 전 기사만 — 마감 뒤 기사는 그 세션 등락의 원인이 아니다."""
    return {t: [n for n in (news or {}).get(t) or [] if not n.get("_after_close")] for t in tickers}


def _movers_query(market: str, movers: list[str], names: dict, date_str: str) -> str:
    """급등락 종목 원인 웹 수집 질의."""
    if market == "KR":
        # 종목 코드(005930.KS)로 물으면 국내 기사가 잘 안 걸린다. 회사명을 쓴다.
        subjects = ", ".join(names.get(t, t) for t in movers)
        return (
            f"{date_str} 한국 증시에서 다음 종목의 주가 급등락 원인: "
            f"{subjects}. 한국 경제지 기사를 근거로 종목별 핵심 헤드라인과 원인을 "
            f"2~3줄로 요약. 국내 수급·업황·공시 중심으로."
        )
    return (
        f"다음 주식들의 {date_str} 주가 급등락 원인: "
        f"{', '.join(movers)}. 각 종목 핵심 뉴스 헤드라인과 원인 2~3줄 요약."
    )


def _build_why_prompt(rows: dict, news: dict, market: str, session: date, *,
                      kr_press: str | None = None, web_ctx: str = "",
                      names: dict | None = None) -> str:
    """공용 종목 블록 프롬프트. `rows` 는 {티커: `_public_row`} — 한 시장·한 세션의 종목들.

    **개인 정보를 싣지 않는다.** 이 프롬프트로 만든 글은 그 종목을 가진 모든 사용자에게 그대로 간다.
    규칙 문장(뉴스 시각·날짜·출처·인용 번호·한국 [N] 우선·어조)은 개인 프롬프트와 같은 함수를 쓴다.
    """
    from backend.services.report_writer import _fmt_price
    is_kr = market == "KR"
    cur = "KRW" if is_kr else "USD"

    def _lbl(t: str) -> str:
        n = (names or {}).get(t)
        return f"{n}({t})" if n and n != t else t

    order = sorted(rows, key=lambda t: rows[t]["chg_pct"])        # `_news_catalog` 와 같은 순서
    lines = []
    for t in order:
        r = rows[t]
        close = _fmt_price(r["close"], cur) if r.get("close") is not None else "정보 없음"
        lines.append(f"  {_lbl(t)}: 종가 {close}  전일대비 {r['chg_pct']:+.2f}%  "
                     f"섹터 {r.get('sector') or '정보 없음'}")

    sub = _before_close(news, order)
    nid_of = {id(n): nid for nid, _t, n in _news_catalog(sub, rows)}
    news_text = ""
    for t in order:
        if sub.get(t):
            news_text += f"\n[{_lbl(t)} 관련 뉴스]\n"
            for n in sub[t]:
                news_text += f"  - [{nid_of[id(n)]}] \"{n['title']}\" ({n['publisher']}, {n['time']})\n"

    date_str = session_label(session)
    close_label = _session_close_label("MACRO", session, market)
    news_zone = "KST" if is_kr else "ET"
    stock_slot = "종목명" if is_kr else "Ticker"
    rules = (
        f"'관련 뉴스' 목록은 기준 세션({date_str}) 마감({close_label}) 전에 나온 기사다. 웹 수집 블록에 "
        "마감보다 늦게 나온 사건(장 마감 후 공시·다음 날 보도 등)이 있어도 그 세션 등락의 원인으로 쓰지 마라.\n"
        + _rule_news_time(news_zone)
        + _rule_dates(date_str)
        + _rule_sources()
        + _RULE_MARKERS
        + (_RULE_KR_NAVER if is_kr else "")
        + REVIEW_TONE_RULE
    )
    privacy = ("이 글은 이 종목을 가진 여러 사용자의 브리핑에 글자 그대로 실리는 공용 종목 분석이다. 특정 "
               "사용자의 보유 수량·평가액·손익·매입가·매매는 자료에 없으니 지어내지 말고, '보유'·'포트폴리오'·"
               "'비중'·'계좌' 같은 개인 관점의 말을 쓰지 마라. 종목 자체의 등락과 그 원인만 쓴다.\n")
    style = ("아래 제공된 데이터로만 작성하라. 검색하거나 기억에 의존하지 마라.\n"
             "아래 형식을 엄격히 따라 종목별 전일 등락 원인 분석을 한국어로 작성하라.\n"
             + (_KR_VIEW + "\n" if is_kr else ""))
    name_rule = ("종목은 위 목록의 종목명(괄호 앞 이름)으로 쓴다. 소제목·요약·본문에 "
                 "숫자 종목 코드만 적지 마라.\n" if is_kr else "")
    first = order[0] if order else "티커"
    return f"""아래는 {date_str} {'한국' if is_kr else '미국'} 정규장 마감({close_label}) 기준 종목별 등락과 관련 뉴스입니다.

=== 종목 등락 ===
{chr(10).join(lines)}

=== 관련 뉴스 ===
{_news_section(news_text, kr_press, web_ctx, market)}

=== 지시사항 ===
{style}{name_rule}{privacy}미사여구 없이 핵심만. 원인 분석은 뉴스 + 금융공학적 시각으로 작성하라.
{rules}
=== 출력 형식 ===
위 '종목 등락' 의 종목마다 아래 블록을 그 순서대로 하나씩, 빠짐없이 쓴다. 각 블록의 첫 줄은 구분 줄
`=== 블록: 티커 ===` 이다 — 티커는 목록 괄호 안의 코드를 그대로 쓴다. 구분 줄 밖의 머리말·맺음말·
구분선(---)은 쓰지 마라. 상승은 🚀, 하락은 📉 이모지를 쓴다.

=== 블록: {first} ===
{_section2_format(stock_slot, news_zone)}"""


def _why_system(market: str) -> str:
    return (("당신은 한국 증권사 리서치센터의 종목 애널리스트입니다. 코스피·코스닥 수급, 원/달러 환율, "
             "외국인·기관 매매, 국내 업황과 정책을 축으로 해석합니다. 금액은 원화(조/억)로 씁니다. "
             if market == "KR" else
             "당신은 월가 리서치의 종목 애널리스트입니다. ")
            + "지정된 구분 줄과 마크다운 형식을 정확히 따르고, 미사여구 없이 핵심 수치와 원인만 기술하세요. "
              "종목 블록마다 5~8줄로 간결하게 작성하세요.")


def _call_brief_model(api_key: str, prompt: str, *, system: str | None = None,
                      max_tokens: int = 4000, tools: list | None = None) -> str:
    """공용 블록 생성의 모델 호출 (시험 이음매). 본문 글자만 돌려준다.

    출력이 길이 한도로 잘렸으면 마지막 블록은 잘렸을 수 있다 — 그 블록을 버린다(저장하지 않는다)."""
    from anthropic import Anthropic
    client = Anthropic(api_key=api_key)
    kw: dict = {"model": BRIEF_MODEL, "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
    if system:
        kw["system"] = system
    if tools:
        kw["tools"] = tools
    resp = client.messages.create(**kw)
    text = "\n".join(b.text for b in resp.content if getattr(b, "text", None))
    if getattr(resp, "stop_reason", None) == "max_tokens":
        marks = list(_WHY_DELIM_RE.finditer(text))
        logger.warning("브리핑 모델 출력이 길이 한도(%d)에서 잘렸다 — 마지막 블록을 버린다", max_tokens)
        text = text[:marks[-1].start()] if marks else text
    return text


def _split_why_blocks(text: str, tickers: list[str]) -> dict[str, str]:
    """모델 출력을 구분 줄로 잘라 {티커: 블록}. 형식이 어긋난 블록·모르는 티커는 버린다(경고)."""
    want = {t.upper(): t for t in tickers}
    marks = list(_WHY_DELIM_RE.finditer(text or ""))
    out: dict[str, str] = {}
    for i, m in enumerate(marks):
        t = want.get(m.group("t").strip("`*[]()").upper())
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end():end].strip()
        body = re.sub(r"(?:\n[ \t]*-{3,}[ \t]*)+\Z", "", body).strip()
        body = re.sub(r"\A(?:-{3,}[ \t]*\n)+", "", body).strip()
        if t is None or t in out:
            logger.warning("종목 블록: 요청하지 않았거나 겹친 구분 줄을 버린다 (%r)", m.group("t"))
            continue
        if not body.startswith("### "):
            logger.warning("종목 블록(%s): 소제목(###)으로 시작하지 않아 버린다", t)
            continue
        out[t] = body
    lost = [t for t in tickers if t not in out]
    if lost:
        logger.warning("종목 블록: 모델 출력에 없는 종목 %s — 저장하지 않는다", lost)
    return out


def _generate_why_blocks(market: str, session: date, rows: dict, news: dict,
                         api_key: str, log: Callable[[str], None]) -> dict[str, str]:
    """한 시장·한 세션 종목들의 공용 블록을 **모델 한 번**으로 만든다. {티커: 완성 마크다운}.

    웹 수집도 이 종목들만으로 따로 한다 — 사용자의 다른 보유 종목 목록이 공용 프롬프트에 섞이지 않게.
    웹 출처 번호표는 여기서 따로 연다 (이 함수는 shared_cache 의 일꾼 스레드에서 돌 수 있고, 거기에는
    브리핑의 컨텍스트 변수가 없다). 모델 예외는 올린다 — 호출자가 실패로 기록한다(저장 안 함).
    """
    tickers = sorted(rows, key=lambda t: rows[t]["chg_pct"])
    names: dict = {}
    if market == "KR":
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(tickers, "KR")
        except Exception:
            logger.warning("종목 블록: 한국 종목명 조회 실패 — 코드로 쓴다", exc_info=True)
    token = _WEB_SOURCES.set([])
    try:
        if market == "KR":
            press = _collect_korean_news(tickers, names, session)
        else:
            press = _collect_us_news(tickers, session)
        if not press:
            logger.warning("종목 블록(%s %s): 웹 뉴스 수집 결과 없음 — 프롬프트에 없다고 적는다",
                           market, session)
        movers = [t for t in tickers if abs(rows[t]["chg_pct"]) >= _WHY_MOVE_PCT]
        web_ctx = ""
        if movers:
            log(f"Perplexity 웹서치: {', '.join(movers)} 최신 뉴스 수집 중...")
            query = _movers_query(market, movers, names, session_label(session))
            web_ctx = _perplexity_search(query, market)
            if not web_ctx:
                log("Perplexity 결과 없음 — Claude 웹서치로 대체 중...")
                try:
                    web_ctx = _call_brief_model(
                        api_key, query, max_tokens=3000,
                        tools=[{"type": "web_search_20250305", "name": "web_search"}])
                except Exception:
                    logger.warning("종목 블록: 웹서치 대체 실패 — 원인 수집 없이 진행", exc_info=True)
        prompt = _build_why_prompt(rows, news, market, session, kr_press=press, web_ctx=web_ctx,
                                   names=names)
        text = _call_brief_model(api_key, prompt, system=_why_system(market),
                                 max_tokens=min(4000, 400 + 450 * len(tickers)))
        blocks = _split_why_blocks(text, tickers)
        catalog = _news_catalog(_before_close(news, tickers), rows) + _web_catalog(_WEB_SOURCES.get())
        out: dict[str, str] = {}
        for t, md in blocks.items():
            md = review_tone_pass(md, f"전날 브리핑 종목 블록({t})")
            vague = _vague_sources(md)
            if vague:
                logger.warning("종목 블록(%s): 뭉뚱그린 출처가 남았다 — %s", t, vague)
            try:
                md = link_cited_news(md, catalog)
            except Exception:
                logger.warning("종목 블록(%s): 뉴스 링크 연결 실패 — 링크 없이 둔다", t, exc_info=True)
                md = _NEWS_MARKER_ANY_RE.sub("", md)
            out[t] = md
        return out
    finally:
        _WEB_SOURCES.reset(token)


class _WhyGen:
    """shared_cache 가 키마다 부르는 fetch 를 **모델 호출 몇 번**으로 모은다.

    `get_or_fetch_many` 는 이 브리핑이 잡은(lease) 키마다 fetch 를 거의 동시에 부른다. 처음 온 호출이
    잠깐(`_WHY_GATHER_SEC`) 기다려 그사이 들어온 키를 모아 한 번에 만들고(시장·세션별, `_WHY_BATCH` 씩),
    늦게 온 키는 다음 차례로 만든다. 남(다른 인스턴스·다른 브리핑)이 잡은 키는 fetch 가 불리지 않으므로
    여기서 만들지 않는다 — 그 사람이 만든 것을 shared_cache 가 기다려 준다.
    """

    def __init__(self, plan: dict, rows: dict, news: dict, api_key: str, log: Callable[[str], None]):
        import threading
        self._plan, self._rows, self._news = plan, rows, news
        self._api_key, self._log = api_key, log
        self._cv = threading.Condition()
        self._pending: set[str] = set()
        self._results: dict[str, dict | None] = {}
        self._running = False
        self.generated: list[str] = []

    def get(self, key: str):
        import time
        with self._cv:
            if key in self._results:
                return self._results[key]
            self._pending.add(key)
            if self._running:
                while key not in self._results:
                    self._cv.wait()
                return self._results[key]
            self._running = True
        time.sleep(_WHY_GATHER_SEC)
        while True:
            with self._cv:
                round_keys = sorted(self._pending - set(self._results))
                self._pending.clear()
                if not round_keys:
                    self._running = False
                    self._cv.notify_all()
                    break
            try:
                got = self._make(round_keys)
            except Exception:
                logger.warning("종목 블록 생성이 예외로 끝났다 — 저장하지 않는다", exc_info=True)
                got = {}
            with self._cv:
                for k in round_keys:
                    self._results[k] = got.get(k)
                self._cv.notify_all()
        return self._results.get(key)

    def _make(self, keys: list[str]) -> dict[str, dict | None]:
        from datetime import datetime as _dt
        groups: dict[tuple[str, date], list[str]] = {}
        for k in keys:
            mkt, sess, t = self._plan[k]
            groups.setdefault((mkt, sess), []).append(t)
        out: dict[str, dict | None] = {}
        for (mkt, sess), tickers in sorted(groups.items()):
            tickers.sort(key=lambda t: (-abs(self._rows[t]["chg_pct"]), t))
            for i in range(0, len(tickers), _WHY_BATCH):
                chunk = tickers[i:i + _WHY_BATCH]
                self._log(f"종목 원인 분석 작성: {', '.join(chunk)}")
                try:
                    got = _generate_why_blocks(mkt, sess, {t: self._rows[t] for t in chunk},
                                               self._news, self._api_key, self._log)
                except Exception:
                    logger.warning("종목 블록(%s %s %s) 생성 실패 — 저장하지 않는다", mkt, sess, chunk,
                                   exc_info=True)
                    got = {}
                now = _dt.now(timezone.utc).isoformat(timespec="seconds")
                for t in chunk:
                    md = got.get(t)
                    out[why_block_key(t, sess)] = (
                        {"md": md, "ticker": t, "market": mkt, "session": sess.isoformat(),
                         "chg_pct": self._rows[t]["chg_pct"], "created_at": now} if md else None)
                    if md:
                        self.generated.append(t)
        return out


def _decode_why(d):
    """저장된 블록 — 모양이 어긋나면 None (없는 것으로 보고 다시 만든다)."""
    if isinstance(d, dict) and isinstance(d.get("md"), str) and d["md"].strip():
        return d
    return None


def _why_blocks(price_data: dict, tickers: list[str], news: dict, api_key: str,
                log: Callable[[str], None], market: str) -> dict[str, str | None]:
    """섹션 2 종목들의 공용 블록 {티커: 마크다운 | None(만들지 못함)}.

    메모리 → DB(common_cache) → 없는 것만 모아 모델 (`_WhyGen`). 다른 인스턴스가 만드는 중인 키는
    그 결과를 기다린다 (`shared_cache.get_or_fetch_many` — 키는 정렬해 잠근다).
    """
    from backend.services import shared_cache
    plan: dict[str, tuple[str, date, str]] = {}
    for t in tickers:
        sess = _why_session(t, price_data[t], price_data, market)
        if sess is None:
            logger.warning("종목 블록(%s): 기준 세션을 몰라 공용 블록을 쓰지 않는다", t)
            continue
        plan[why_block_key(t, sess)] = (_stock_market(t), sess, t)
    if not plan:
        return {t: None for t in tickers}
    rows = {t: _public_row(price_data[t]) for _m, _s, t in plan.values()}
    gen = _WhyGen(plan, rows, news, api_key, log)
    got = shared_cache.get_or_fetch_many(
        {k: (lambda k=k: gen.get(k)) for k in sorted(plan)},
        ttl=_WHY_TTL, neg_ttl=_WHY_NEG_TTL, decode=_decode_why, wait_seconds=_WHY_WAIT,
        label=lambda k: f"전날 브리핑 종목 블록 {k}", max_workers=min(16, len(plan)))
    out: dict[str, str | None] = {}
    for k, (_m, _s, t) in plan.items():
        v = got.get(k)
        md = v.get("md") if isinstance(v, dict) else None
        if md and v.get("chg_pct") is not None \
                and abs(float(v["chg_pct"]) - float(price_data[t]["chg_pct"])) > 0.05:
            # 같은 세션인데 등락이 다르다 — 출처가 종가를 고쳤다(배당·분할 조정). 블록은 처음 만든 값이다.
            logger.warning("종목 블록(%s): 저장된 등락 %+.2f%% 가 지금 %+.2f%% 와 다르다 — 저장된 블록을 쓴다",
                           t, v["chg_pct"], price_data[t]["chg_pct"])
        out[t] = md
    made = len(gen.generated)
    log(f"종목 원인 분석: 공용 {sum(1 for v in out.values() if v) - made}개 재사용 · {made}개 새로 작성"
        + (f" · {sum(1 for t in tickers if not out.get(t))}개 실패" if any(not out.get(t) for t in tickers) else ""))
    return {t: out.get(t) for t in tickers}


def _why_section(tickers: list[str], blocks: dict, price_data: dict) -> str:
    """섹션 2 본문 — 공용 블록을 순서대로. 못 만든 종목은 그렇다고 적는다(0% 나 빈칸으로 숨기지 않는다)."""
    names: dict = {}
    kr = [t for t in tickers if _stock_market(t) == "KR" and not blocks.get(t)]
    if kr:
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(kr, "KR")
        except Exception:
            logger.warning("섹션 2: 한국 종목명 조회 실패 — 코드로 쓴다", exc_info=True)
    parts = ["## 2. 주요 종목별 등락 원인 분석 (Why It Moved)"]
    for t in tickers:
        md = blocks.get(t)
        if md:
            parts.append(md.strip())
            continue
        chg = float(price_data[t]["chg_pct"])
        emoji = "🚀" if chg > 0 else "📉" if chg < 0 else "➖"
        parts.append(f"### {emoji} {names.get(t) or t} ({chg:+.2f}%)\n* {_WHY_FAILED_NOTE}")
    return "\n\n".join(parts) + "\n\n---\n"


_SEC2_HEAD_RE = re.compile(r"^##[ \t]*2\.", re.M)
_SEC3_HEAD_RE = re.compile(r"^##[ \t]*3\.", re.M)


def _assemble_brief(body: str, section2: str) -> str:
    """개인 본문(섹션 1·3)에 공용 섹션 2 를 끼운다 — 자리 표식(`WHY_SLOT`), 없으면 섹션 3 앞, 그것도
    없으면 끝. 모델이 지시를 어기고 섹션 2 를 직접 썼으면 걷어낸다 (공용 블록과 다른 분석이 같이 나간다)."""
    m2 = _SEC2_HEAD_RE.search(body)
    if m2:
        m3 = _SEC3_HEAD_RE.search(body, m2.end())
        ends = [i for i in (body.find(WHY_SLOT, m2.end()), m3.start() if m3 else -1) if i >= 0]
        end = min(ends) if ends else len(body)
        logger.warning("전날 브리핑: 모델이 섹션 2 를 직접 썼다 — 걷어내고 공용 블록을 넣는다")
        body = body[:m2.start()].rstrip() + "\n\n" + body[end:].lstrip("\n")
    sec2 = section2.strip()
    if WHY_SLOT in body:
        head, _, tail = body.partition(WHY_SLOT)
        tail = tail.replace(WHY_SLOT, "")
        return head.rstrip() + "\n\n" + sec2 + "\n\n" + tail.lstrip("\n")
    m3 = _SEC3_HEAD_RE.search(body)
    if m3:
        logger.warning("전날 브리핑: 섹션 2 자리 표식이 없다 — 섹션 3 앞에 넣는다")
        return body[:m3.start()].rstrip() + "\n\n" + sec2 + "\n\n" + body[m3.start():]
    logger.warning("전날 브리핑: 섹션 2 자리 표식도 섹션 3 도 없다 — 끝에 붙인다")
    return body.rstrip() + "\n\n" + sec2 + "\n"


def generate_daily_report(
    holdings: dict,
    log: Callable[[str], None] | None = None,
    market: str = "US",
    on_progress: Callable[[int, str], None] | None = None,
    trade_log: list | None = None,
) -> tuple[str, dict]:
    """
    포트폴리오 데일리 브리프 생성.
    Returns: (markdown_report, price_data_dict)

    `on_progress(pct, stage)` — 백그라운드 잡(`routers/reports.py`
    `daily_brief_start`)이 화면에 진행률을 싣는 데 쓴다. 단계 경계에서만 부른다.

    `trade_log` — 사용자의 거래 원장. 주면 그 세션 마감의 보유로 브리핑한다
    (`_fetch_price_data(trade_log=)`). 안 주면 받은 보유 그대로 (옛 호출자).

    이 브리핑 동안 웹 출처 번호표(`_WEB_SOURCES`)를 연다 — 웹 수집 인용에 링크를 거는 재료다.
    """
    token = _WEB_SOURCES.set([])
    try:
        return _generate_daily_report(holdings, log, market, on_progress, trade_log)
    finally:
        _WEB_SOURCES.reset(token)


def _generate_daily_report(holdings, log, market, on_progress, trade_log) -> tuple[str, dict]:
    _progress = on_progress or (lambda pct, stage: None)
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
    _log = log or (lambda m: print(f"  {m}"))
    # 키는 **수집 전에** 본다. 예전에는 3단계에서 봐서, 키가 없어도 시세·뉴스를
    # 다 모으고 한국이면 Perplexity 비용까지 쓴 뒤에 실패했다.
    if not anthropic_key:
        raise RuntimeError("ANTHROPIC_API_KEY가 설정되지 않았습니다.")

    _progress(5, "가격 데이터 수집 중")
    _log("1/3 가격 데이터 수집 중...")
    price_data = _fetch_price_data(holdings, market, trade_log=trade_log)
    if price_data.get("__fetch_failed"):
        # 사용자용 문장 — routers/reports `_BRIEF_USER_REASONS` 의 첫 문형에 맞춘다.
        raise RuntimeError(
            f"가격 데이터를 가져오지 못했습니다. {price_data.get('__date', '기준 세션')} 시세를 시세 "
            "출처에서 받지 못했습니다 — 잠시 후 다시 시도해 주세요.")
    if not price_data and trade_log is not None and any(t != "CASH" for t in holdings):
        # 지금은 보유가 있는데 그 세션에는 없었다 (세션 뒤에 처음 산 경우). 사용자용 문장 —
        # routers/reports `_BRIEF_USER_REASONS` 의 둘째 문형에 맞춘다.
        ref = _brief_session(market, None)
        raise RuntimeError(
            f"{session_label(ref)} 기준 보유 종목 등락을 하나도 구하지 못했습니다 — 그 세션에 보유한 "
            "종목이 없습니다. 그 뒤에 산 종목은 다음 세션 브리핑에 들어갑니다.")
    if not price_data:
        raise RuntimeError("가격 데이터를 가져오지 못했습니다.")
    # 보유 종목 등락을 **하나도** 못 구했으면 브리프를 만들지 않는다. 전 종목이
    # '데이터 없음' 인 브리프는 LLM 비용만 쓰고, 리포트 목록에 쓸모없는 한 건으로
    # 남는다. 사유를 그대로 돌려준다 — 장 마감 직후라 기준일 종가가 출처에도 아직
    # 없는 경우가 대표적이다 (`_refetch_behind` 가 이번 실행에서 이미 한 번 받아 봤다 —
    # 출처에 들어온 뒤 다시 누르면 만들어진다).
    if not any(not k.startswith("__") for k in price_data):
        missing = price_data.get("__missing") or {}
        raise RuntimeError(
            f"{price_data.get('__date', '기준일')} 기준 보유 종목 등락을 하나도 구하지 못했습니다 — "
            + "; ".join(f"{t}: {why}" for t, why in missing.items())
        )

    _progress(30, "뉴스 수집 중")
    _log("2/3  뉴스 헤드라인 수집 중...")
    news = _collect_news(price_data, market)

    # 섹션 2 — 모든 사용자가 같이 쓰는 종목 블록. 실을 종목은 코드가 정하고(`why_it_moved_tickers`),
    # 이미 누가 만든 블록은 그대로, 없는 것만 따로 모델에 묻는다 (개인 정보 없는 호출).
    why = why_it_moved_tickers(price_data)
    price_data["__why"] = why          # 개인 프롬프트가 섹션 2 를 쓰지 않고 자리만 남긴다 (`_build_prompt`)
    _progress(40, "종목별 등락 원인 분석 중")
    why_blocks = _why_blocks(price_data, why, news, anthropic_key, _log, market)
    failed = [t for t in why if not why_blocks.get(t)]
    if failed:
        # 그 종목은 섹션 2 에 '만들지 못했다' 로 나간다. 이 브리핑은 재사용하지 않는다 (routers/reports).
        price_data["__why_failed"] = failed
        logger.warning("전날 브리핑(%s): 종목 원인 분석을 만들지 못한 종목 %s", market, failed)
    # 한국 종목은 yfinance 뉴스가 사실상 비어 있어 국내 매체로 따로 채운다.
    #
    # **받은 것을 프롬프트까지 넘긴다.** 이 수집은 345f240(2026-09-11) 에서
    # `_generate_with_claude(extra_context=)` 와 함께 들어왔는데 호출부가 그 인자를
    # 넘기지 않아, 그날부터 한국 브리프마다 국내 매체 수집(Perplexity)을 부르고
    # 결과는 버렸다. 뉴스 섹션에는 "수집된 뉴스 없음" 이 나갔다.
    kr_press: str | None = None          # 이름은 kr_ 이지만 두 시장 모두 쓴다
    if market != "KR":
        _stocks = [k for k in price_data if not k.startswith("__")]
        kr_press = _collect_us_news(_stocks, _iso_date(price_data.get("__session")))
        if not kr_press:
            logger.warning("미국 브리프: 웹 뉴스 수집 결과 없음 — 프롬프트에 없다고 적는다")
    else:
        _stocks = [k for k in price_data if not k.startswith("__")]
        try:
            from backend.services.markets import name_map_for
            _names = name_map_for(_stocks, "KR")
        except Exception:
            # 이름 없이도 코드로 검색은 된다. 다만 국내 기사가 덜 걸리므로 남긴다.
            logger.warning("국내 매체 수집용 종목명 조회 실패 — 코드로 진행", exc_info=True)
            _names = {}
        kr_press = _collect_korean_news(_stocks, _names, _iso_date(price_data.get("__session")))
        if not kr_press:
            # 원인(키 미설정·호출 실패)은 perplexity.search 가 남겼다. 여기서는
            # 이 브리프가 국내 매체 없이 나간다는 결과를 남긴다.
            logger.warning("한국 브리프: 국내 매체 수집 결과 없음 — 프롬프트에 없다고 적는다")

    _progress(60, "AI 브리프 작성 중")
    _log("3/3  AI 브리프 생성 중 (약 30~60초)...")
    # 개인 부분(섹션 1·3) — 사용자마다 모델이 쓴다. 링크·어조 검사는 이 부분만 (공용 블록은 만들 때 끝났다).
    report = _generate_with_claude(holdings, price_data, news, anthropic_key, _log, market,
                                   kr_press=kr_press)
    # 표현 규칙의 사후 점검 — 고정 권유 표현은 바꾸고 남은 것은 경고 (막지 않는다).
    report = review_tone_pass(report, f"전날 브리핑({market})")
    vague = _vague_sources(report)
    if vague:
        logger.warning("전날 브리핑(%s): 뭉뚱그린 출처가 남았다 — %s", market, vague)
    # 인용한 헤드라인에 기사 링크를 건다 — 수집한 URL 로만 (`link_cited_news`). 저장 본문에
    # 들어가므로 기록에서 다시 열어도 링크가 있다.
    try:
        report = link_cited_news(report, _news_catalog(news, price_data)
                                 + _web_catalog(_WEB_SOURCES.get()))
    except Exception:
        # 링크는 덧붙이는 기능이다 — 실패해도 브리핑은 낸다. 다만 번호 표식이 본문에 남지 않게
        # 지우고, 링크 없이 나갔다는 것을 남긴다 (§2.3).
        logger.warning("전날 브리핑(%s): 뉴스 링크 연결 실패 — 링크 없이 낸다", market, exc_info=True)
        report = _NEWS_MARKER_ANY_RE.sub("", report)
    # 개인 본문을 링크한 **뒤에** 공용 섹션 2 를 끼운다 — 앞에서 끼우면 개인 링크 목록에 없는 블록의
    # 링크가 '수집하지 않은 링크' 로 풀린다.
    report = _assemble_brief(report, _why_section(why, why_blocks, price_data))
    _progress(100, "완료")
    # 고지는 본문에 직접 붙인다. 화면에만 붙이면 내려받은 브리프에는 빠진다.
    from backend.services.disclaimer import append_disclaimer, AI_LABEL_BRIEF
    return append_disclaimer(report, ai_label=AI_LABEL_BRIEF), price_data


def _generate_with_claude(holdings, price_data, news, api_key, log,
                          market: str = "US", kr_press: str | None = None) -> str:
    from anthropic import Anthropic
    client = Anthropic(api_key=api_key)

    big_movers = [t for t in price_data if not t.startswith("__") and abs(price_data[t]["chg_pct"]) >= 3.0]
    # 한국은 종목명을 프롬프트에 싣는다 (L-1). 이름 조회가 죽으면 코드로 쓰되 남긴다.
    names: dict = {}
    if market == "KR":
        _held = [t for t in price_data if not t.startswith("__")] + list(price_data.get("__missing") or {})
        try:
            from backend.services.markets import name_map_for
            names = name_map_for(_held, "KR")
        except Exception:
            logger.warning("브리핑 종목명 조회 실패 — 소제목이 종목 코드로 나갈 수 있다", exc_info=True)
    web_ctx = ""
    # 섹션 2 를 공용 블록이 채우면(`__why`) 급등락 원인 수집은 블록을 만들 때 한다
    # (`_generate_why_blocks`) — 여기서 또 하면 사용자마다 같은 수집 비용이 든다.
    if big_movers and price_data.get("__why") is None:
        log(f"Perplexity 웹서치: {', '.join(big_movers)} 최신 뉴스 수집 중...")
        query = _movers_query(market, big_movers, names, price_data.get('__date', '전일'))
        web_ctx = _perplexity_search(query, market)

        if not web_ctx:
            # 원인을 여기서 단정하지 않는다. _perplexity_search 는 키 미설정과
            # 호출 실패 둘 다 "" 를 돌려준다 — 네트워크 실패를 '미설정'으로
            # 적어 두면 진단하는 사람이 키 설정만 들여다본다. 실제 원인은
            # 그쪽이 로그에 남긴다.
            log("Perplexity 결과 없음 — Claude 웹서치로 대체 중...")
            try:
                sr = client.messages.create(
                    model=BRIEF_MODEL,
                    max_tokens=3000,
                    tools=[{"type": "web_search_20250305", "name": "web_search"}],
                    messages=[{"role": "user", "content": query}],
                )
                web_ctx = "\n".join(b.text for b in sr.content if hasattr(b, "text"))
            except Exception as e:
                log(f"웹서치 오류 (계속 진행): {e}")

    # 수집한 뉴스는 전부 `_build_prompt` 의 뉴스 섹션으로 들어간다. 여기서 프롬프트
    # 끝에 이어 붙이지 않는다 — 그러면 뉴스 섹션이 "뉴스 없음" 이라고 말하는
    # 프롬프트 뒤에 뉴스가 붙는다 (`_news_section` 참고).
    full_prompt = _build_prompt(holdings, price_data, news, market,
                                kr_press=kr_press, web_ctx=web_ctx, names=names)

    resp = client.messages.create(
        model=BRIEF_MODEL,
        max_tokens=4000,
        system=(
            ("당신은 한국 증권사 리서치센터의 수석 포트폴리오 애널리스트입니다. "
             "코스피·코스닥 수급, 원/달러 환율, 외국인·기관 매매, 국내 업황과 정책을 "
             "축으로 해석합니다. 해외 이슈는 국내 시장에 전이되는 경로로만 다룹니다. "
             "금액은 원화(조/억)로 씁니다. "
             if market == "KR" else
             "당신은 월가 헤지펀드의 수석 포트폴리오 애널리스트입니다. ")
            + "지정된 마크다운 형식을 정확히 따르고, 미사여구 없이 핵심 수치와 원인만 기술하세요. "
              "최대 2페이지 분량(약 800~1200 토큰)으로 간결하게 작성하세요."
        ),
        messages=[{"role": "user", "content": full_prompt}],
    )
    return resp.content[0].text
