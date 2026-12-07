"""
routers/portfolio.py
─────────────────────
포트폴리오 CRUD + 에쿼티 커브 + 핵심 지표 API.
데이터 저장: DB 우선 (portfolio_repo), DB 미연결 시 JSON 파일 폴백.
"""
from __future__ import annotations

import math
import re as _re
import threading
import time as _time_mod
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date as _date, datetime
from decimal import Decimal
from typing import Optional

import pandas as pd
from backend.routers._errors import hidden_http_error
from backend.services.auth import current_user
from backend.services.markets import market_param
from fastapi import Depends, APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.db import DBBusy, transaction
from backend.db.portfolio_repo import (
    get_holdings, delete_holding, update_holding_sector, user_write_lock,
    get_trade_log, get_ledger, add_trade, wipe_portfolio,
    update_trade_by_id, delete_trade_by_id, ORIGIN_REGISTRATION, ORIGIN_USER,
)
from backend.models.portfolio import (
    HoldingItem, AddTradeRequest, UpdateHoldingRequest, PortfolioSetupRequest,
)
from backend.services.market_data import get_close_df, unadjusted_closes
from backend.services.portfolio_calculator import (
    calculate_metrics,
    get_holdings_detail,
    last_point_session,
    realized_pnl_from_log,
)
from backend.services import holdings_returns
# 분할 전 거래는 지금 단위로 환산해 재생한다 (운영자 결정 2026-12-04) — 규칙은 services/splits 한 곳.
from backend.services import splits as _splits

# ─── 시세·섹터 로직은 services 로 분리 ───────────────────────────────────────
from backend.services.live_prices import (
    _get_live_prices, _ensure_prev_close, _inject_live, _live_extended,
)
# 보유는 원장 재생으로만 만든다 (ISSUES P-1~P-15). 규칙은 cash_ledger 한 곳.
# 현금은 없다 (운영자 결정 2026-12-03) — 입출금·현금 잔고·현금 부족 검사를 지웠다.
from backend.services.cash_ledger import (
    LedgerState, QTY_DUST, dec, money_tolerance, new_violations,
    reconciliation_records, replay_ledger, round_money, sync_holdings,
)
from backend.services.sector_lookup import _fetch_sector
# 조사는 한 곳의 규칙으로 (한글 받침 · 숫자는 읽는 소리 · 라틴은 '은(는)'). 예전에는 이 파일에
# 따로 조사 함수가 있어 라틴·숫자 끝에 '는' 을 붙였고, 호출부가 그걸 피하려고 '은(는)' 을 손으로 붙였다.
from backend.services.korean_text import josa


import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])




def _portfolio_close_df(
    holdings: dict,
    period: str = "2y",
    ttl: int = 3600,
    extra_tickers: list | None = None,
    market: str = "US",
    extended_out: dict | None = None,
):
    """
    포트폴리오 전용 close_df.
    extra_tickers: 현재 미보유이나 이력이 필요한 종목 (매도 완료 종목 등).
    metrics 와 equity-curve 가 동일 파라미터로 호출 → 두 번째 요청은 메모리 캐시 히트.

    벤치마크는 **시장을 따라간다** (US→^GSPC, KR→^KS11). 예전에는 ^GSPC 가
    하드코딩이라 한국 포트폴리오의 프레임에 ^KS11 이 없었고, 베타·알파가
    계산 자체를 못 해 영구히 null 이었다 — 응답은 benchmark_label 로
    "코스피" 라고 말하면서 값은 비어 있는 상태였다. 기간별 수익 막대의 비교 지수
    (`markets.period_benchmarks_for` — US S&P 500·NASDAQ · KR 코스피·코스닥)도 같이 넣는다:
    세 엔드포인트(metrics·equity-curve·period-returns)가 같은 프레임(같은 캐시 키)을 쓰고,
    지수 막대가 보유 종목과 같은 세션 행·같은 확정 규칙으로 잰다.

    **프레임에는 그 시장의 것만 넣는다** — 보유·매도 종목 + 기준 지수 + 그 시장의
    변동성 지수(야후에 있을 때만: 미국 ^VIX. 한국 VKOSPI 는 야후에 없어 계산기가
    `market_data.volatility_index("KR")` 에서 따로 받는다).
    예전에는 ^VIX 를 시장과 무관하게 넣었다. 한국 프레임에서 ^VIX 는 지표에 쓰이지
    않으면서 **미국 세션 날짜의 행**을 만들었고, 그 행은 ^VIX 실시간가가 있을 때만
    생겼다 — 같은 요청 두 번(8초 간격)에 한국 1W 가 −9.57% ↔ −4.22%, 곡선이
    127점(11-24 끝) ↔ 126점(11-23 끝)으로 갈렸다. 마지막 가격 행 뒤의 거래는 그 행에
    얹히므로 매도가 그날의 성과로 셌다 빠졌다 했다. 실시간 주입도 이 시장 종목만
    새 행을 만들게 한다 (`_inject_live(market=)`).
    """
    tickers = _close_frame_tickers(holdings, extra_tickers, market)
    df = get_close_df(tickers, period=period, ttl=ttl, include_market=False)
    # extended_out: 시간외 체결을 넣은 칸 {종목: 날짜} — 자산곡선 마지막 점의 '시간외 가격' 판정 (O-3).
    # 묻는 호출자(자산곡선)만 넘긴다 — 나머지 호출은 예전 호출 모양 그대로.
    df = (_inject_live(df, market=market) if extended_out is None
          else _inject_live(df, market=market, extended_out=extended_out))
    # 이 프레임은 에쿼티 곡선·베타·알파 전용이다 (곡선 밀도를 위해 ffill 유지).
    # 일변동률은 더 이상 여기서 계산하지 않고 services/price_series.py 의
    # '마지막 두 실제 관측치' primitive 가 담당한다. 예전의 유령행 제거 휴리스틱은
    # 전 종목 값 일치를 요구하고 한 행만 지워 실제로 동작하지 않았으므로 제거했다.
    return df


def _close_frame_tickers(holdings, extra_tickers, market: str) -> list:
    """`_portfolio_close_df` 의 열 — 보유·추가 종목 + 기준·비교 지수 + 그 시장의 변동성 지수(야후에 있을 때)."""
    from backend.services.markets import benchmark_for, get_market, period_benchmarks_for
    vol = get_market(market).volatility_index or {}
    vol_sym = [vol["symbol"]] if vol.get("source") == "yahoo" and vol.get("symbol") else []
    return sorted(set(
        list(holdings)
        + (extra_tickers or [])
        + [benchmark_for(market)] + [b["symbol"] for b in period_benchmarks_for(market)]
        + vol_sym
    ))


def _period_covering_first_trade(trade_log: list, minimum: str = "2y") -> str:
    """첫 거래일까지 포함하는 최소 가격 기간을 고른다 — 최대 "5y".

    period 를 "2y" 로 고정하면 그보다 오래된 계좌는 그래프 왼쪽이 잘려
    "첫 거래일부터" 보이지 않는다. 첫 거래일까지의 경과 연수를 보고
    이를 덮는 가장 짧은 구간을 고른다 (길게 받으면 조회·계산 비용만 는다).

    **상한은 5년이다.** 일봉 DB 는 최근 5년만 둔다(price_source.RETENTION_YEARS)
    — "10y"/"max" 를 달라고 해도 DB 에는 그 앞이 없고, FMP 도 보관 기간 앞은
    요청하지 않는다. 첫 거래가 5년보다 오래된 계좌는 곡선이 보관 범위 첫날에서
    시작한다: `holdings_returns.build_book` 은 그 앞의 거래를 첫 날 전에 이미 있던 보유로
    재생하므로 첫 점의 보유·원가는 맞고, 일별 수익률은 그 날부터 잰다.
    """
    from datetime import date
    dates = []
    for tr in (trade_log or []):
        d = str(tr.get("date", ""))[:10]
        if len(d) == 10:
            try:
                dates.append(date.fromisoformat(d))
            except ValueError:
                pass
    if not dates:
        return minimum

    years = (date.today() - min(dates)).days / 365.25
    # 문자열 비교("10y" >= "2y" 는 False)로 최소값을 강제하면 안 된다 — 연수로 비교한다.
    _MIN_YEARS = {"1y": 1, "2y": 2, "5y": 5, "10y": 10}.get(minimum, 2)
    # 첫 거래일을 확실히 덮도록 여유를 두되, 최소 기간보다 짧아지지 않게 한다.
    need = max(years + 0.05, _MIN_YEARS)
    return "2y" if need <= 2 else "5y"      # 5y 가 보관 상한 (docstring)


# ── 원장 쓰기: 검증 → 기록 → 재생 → 검사 → 보유 갱신 (한 트랜잭션) ─────────────
#
# 운영자 결정 (2026-11-23, ISSUES "원장 단일화"): 보유는 거래 원장(trade_log)을
# 재생한 결과로만 만든다. 모든 쓰기 엔드포인트가 같은 순서를 밟는다.
#
#   ① 입력 검증 — 유형·수량·가격·날짜·티커. 느린 확인(티커 존재)은 **락 밖에서**.
#   ② 락 + 트랜잭션 (`user_write_lock` — 락 커넥션이 곧 이 요청의 트랜잭션이다)
#   ③ 옛 데이터 정합화 — 재생 결과가 지금 보유와 다르면 정정 거래(ADJUST)를 먼저 적는다
#      (`cash_ledger.reconciliation_records`). 사용자가 보던 값을 지킨다.
#   ④ 거래 기록 (add / update / delete)
#   ⑤ 원장 전체 재생 → "모든 시점에서 보유 ≥ 0" — 쓰기 전에 없던 위반이 생겼으면
#      400 + 롤백 (`cash_ledger.new_violations`)
#   ⑥ 재생 결과로 holdings 다시 쓰기 (`cash_ledger.sync_holdings`)
#
# 예전에는 엔드포인트마다 holdings 를 증분으로 고쳤다 (`save_holding` 의 수량 계산).
# 그래서 거래 수정이 주식을 되살렸고(P-1), ✎ 수정이 다음 재생 때 되돌아갔고(P-2),
# 등록 마법사의 같은 종목 두 줄이 보유를 틀었고(P-3), 중간에 끊기면 반쪽이 남았다(P-9).
#
# **현금은 없다** (운영자 결정 2026-12-03). 입금·출금 유형과 CASH 티커는 400 으로 거절하고,
# 매수는 현금과 무관하게 언제든 기록된다 — 남은 검사는 보유 ≥ 0 하나다.

_USER_TYPES = frozenset({"ADD", "SOLD"})
_SERVER_TYPES = frozenset({"ADJUST", "UPDATE"})     # 서버만 만든다 — 사용자 입력으로 받지 않는다
_CASH_TYPES = frozenset({"DEPOSIT", "WITHDRAW"})    # 예전 현금 유형 — 받지 않는다
_TYPE_ALIASES = {"BUY": "ADD", "SELL": "SOLD"}
_ADJUST_MEMO = "보유 정정"
_DATE_RE = _re.compile(r"\d{4}-\d{2}-\d{2}")
_TYPE_HINT = "거래 유형을 확인해 주세요 (매수·매도)."
_NO_CASH = "현금 입금·출금은 기록하지 않습니다. 보유 종목의 매수·매도만 기록해 주세요."


def _reject_cash(trade_type: str = "", ticker: str = "") -> None:
    """현금 유형·CASH 티커면 400 — 현금 개념이 없다 (운영자 결정 2026-12-03)."""
    if trade_type in _CASH_TYPES or str(ticker or "").upper().strip() == "CASH":
        raise _bad(_NO_CASH)


def _bad(msg: str) -> HTTPException:
    """사용자에게 보내는 400. 문장은 "무엇을 하면 되는지" 다 (routers/_errors.py)."""
    return HTTPException(status_code=400, detail=msg)


def _norm_type(raw) -> str:
    t = str(raw or "").upper().strip()
    return _TYPE_ALIASES.get(t, t)


def _market_today(market: str) -> _date:
    """**그 시장의** 오늘 날짜. 미국은 뉴욕, 한국은 서울.

    서버 시계(UTC)나 브라우저의 `toISOString()` 을 쓰면 한국 자정~09시 사이에
    오늘이 어제가 된다 (ISSUES P-12: 11-23 00:02 KST 에 오늘을 고를 수 없었다).
    """
    from backend.services.market_calendar import now_et, now_kst
    return (now_kst() if market == "KR" else now_et()).date()


def _parse_date(raw, market: str, label: str = "") -> str:
    """거래일 — 비어 있으면 시장 기준 오늘. 형식은 정확히 YYYY-MM-DD, 실제 있는 날짜,
    시장 기준 오늘 이하.

    예전에는 검사가 없어서 2099-01-01 이 통과했고, 2026-02-30 은 DB 가 거부해
    **500** 이 났다 (ISSUES P-8)."""
    today = _market_today(market)
    s = str(raw or "").strip()
    if not s:
        return today.isoformat()
    if not _DATE_RE.fullmatch(s):
        raise _bad(f"{label}날짜는 YYYY-MM-DD 형식으로 입력해 주세요.")
    try:
        d = _date.fromisoformat(s)
    except ValueError:
        raise _bad(f"{label}{josa(s, '은는')} 없는 날짜입니다. 날짜를 확인해 주세요.")
    if d < _date(1900, 1, 1):
        raise _bad(f"{label}날짜({s})가 너무 이릅니다. 날짜를 확인해 주세요.")
    if d > today:
        where = "한국" if market == "KR" else "미국 동부"
        raise _bad(f"{label}미래 날짜({s})로는 기록할 수 없습니다. "
                   f"오늘은 {today.isoformat()} ({where} 기준)입니다.")
    return s


def _quoted(word) -> str:
    """문장 안의 사용자 입력 — 작은따옴표로 감싼다 (조사는 `josa` 가 따옴표 안의 말에 맞춘다)."""
    return f"'{word}'"


def _finite(raw, what: str, label: str = "") -> float:
    try:
        f = float(raw)
    except (TypeError, ValueError):
        raise _bad(f"{label}{what} 값이 올바르지 않습니다.")
    if not math.isfinite(f):
        raise _bad(f"{label}{what} 값이 올바르지 않습니다.")
    return f


def _parse_qty(raw, label: str = "") -> float:
    """수량 — 0 보다 큰 유한한 수, 소수점 6자리 (보유 저장 정밀도)."""
    f = _finite(raw, "수량", label)
    if f <= 0:
        raise _bad(f"{label}수량은 0보다 커야 합니다.")
    q = round(f, 6)
    if q <= 0:
        raise _bad(f"{label}수량은 소수점 여섯째 자리까지 입력할 수 있습니다.")
    return q


def _whole_won(f: float, what: str, label: str = "") -> None:
    """원화는 1원 단위다. 245,000.5 원 평단이 저장되고 화면은 반올림해 보여 줬다
    (ISSUES P-15)."""
    if abs(f - round(f)) > 1e-9:
        raise _bad(f"{label}원화 {josa(what, '은는')} 1원 단위로 입력해 주세요 (소수점 없이).")


def _parse_price(raw, market: str, *, required: bool, label: str = "",
                 what: str = "가격") -> "float | None":
    """단가 — 유한, 0 이상 (`required` 면 0 보다 커야). 원화는 1원 단위."""
    if raw is None:
        if required:
            raise _bad(f"{label}{josa(what, '을를')} 입력해 주세요.")
        return None
    f = _finite(raw, what, label)
    if f < 0 or (required and f <= 0):
        raise _bad(f"{label}{josa(what, '은는')} 0보다 커야 합니다.")
    if market == "KR":
        _whole_won(f, what, label)
        f = float(round(f))
    return f


def _ledger_tickers(uid: str, market: str) -> set:
    """이 사용자·시장의 원장에 이미 있는 종목 (보유 + 거래 이력).

    이미 원장에 있는 종목은 상장 확인을 다시 하지 않는다 — 상장폐지·거래정지
    종목도 팔 수는 있어야 한다. 락 밖에서 읽는다 (확인할지 말지만 정한다)."""
    held = get_holdings(uid, market=market)
    logged = get_trade_log(uid, market=market)
    names = {str(t).upper() for t in held} | {str(t.get("ticker", "")).upper() for t in logged}
    return names - {"", "CASH"}


def _warm_splits(uid: str, market: str, *extra, known: "set | None" = None) -> None:
    """쓰기 락을 잡기 **전에** 원장 종목(+ 새 종목)의 분할 이력을 공용 캐시에 채운다 — 락 안의 재생이
    메모리에서 읽게 (§2.2 — 느린 네트워크는 락 밖). 실패해도 쓰기는 계속한다 (`_ledger_write`)."""
    try:
        tickers = set(known) if known is not None else _ledger_tickers(uid, market)
    except Exception:
        logger.warning("분할 이력 미리 받기 — 원장 종목을 읽지 못했다 (uid=%s, market=%s)",
                       uid, market, exc_info=True)
        tickers = set()
    tickers |= {str(t).upper().strip() for t in extra if t}
    if tickers:
        _splits.warm(sorted(tickers))


def _match_known(raw: str, known: set) -> "str | None":
    """원장에 있는 티커와 맞춘다. 한국은 접미사 없는 코드(005930)도 받는다."""
    if raw in known:
        return raw
    code = raw.split(".")[0]
    hits = [k for k in known if k.split(".")[0] == code and k.endswith((".KS", ".KQ"))]
    return hits[0] if len(hits) == 1 else None


def _resolve_sell_ticker(raw: str, market: str, known: set) -> str:
    """매도할 종목 — 원장에 있는 티커·코드, 한국은 **정확한** 종목명(SK하이닉스)도.

    매수는 이름을 풀었는데(`_resolve_ticker` → `ticker_exists`) 매도는 원장 대조만 해서,
    API 로 'SK하이닉스' 를 팔면 그 글자가 티커로 저장될 뻔하고 재생이 'SK하이닉스 미보유'
    로 거부했다 — 갖고 있는데 (2026-11-25 검증). 상장 확인·시세 확인은 하지 않는다 —
    상장폐지·거래정지 종목도 팔 수는 있어야 한다. 이름은 정확히 같은 것만 (비슷한 이름을
    고르면 다른 종목이 팔린다), 같은 이름이 여럿이면 원장에 있는 하나만 받는다.
    못 풀면 입력 그대로 — 재생이 '미보유' 로 거부한다. **네트워크를 탈 수 있다 — 락 밖에서.**

    이름 사전을 못 읽었으면 503 이다. 원천은 실패를 삼키고 빈 사전을 주므로(KIND 403 ·
    네이버 장애 · 캐시 만료) 예외만 보면 그 경로가 죽어 있었다 — 빈 사전에서 'SK하이닉스'
    는 [] 로 풀리고 그대로 재생에 가서 'SK하이닉스 미보유' 라는 틀린 이유로 거부됐다
    (갖고 있는데, 2026-11-25 검증).

    사전에서 못 찾았으면 **원장에 있는 한국 종목의 이름**과 맞춰 본다 (`_ledger_tickers_by_name`).
    사전이 일부만 있을 때도 같은 일이 났다 — 운영(Cloud Run)은 KIND 상장목록이 막혀 사전이
    네이버 시총 상위 350종뿐이라, 보유한 950130.KQ 를 '엑세스바이오' 로 팔면 입력 그대로
    재생에 가서 '미보유' 였다 (2026-11-25 재검토). 원장 종목 중 이름을 모르는 것이 있으면
    그 종목일 수 있으므로 503 이다 — '미보유' 라고 단정하지 않는다 (§2.3). 원장 종목 이름을
    다 아는데도 없으면 정말 없는 것이다 → 입력 그대로 ('미보유'). 6자리 코드는 사전을 보지
    않는다 (사전이 죽어도 코드로는 팔 수 있다 — 503 문장이 그 길을 안내한다).
    """
    hit = _match_known(raw, known)
    if hit is not None or market != "KR" or not raw or raw == "CASH":
        return hit or raw
    if _re.fullmatch(r"\d{6}(\.K[SQ])?", raw):
        return raw          # 코드인데 원장에 없다 — 이름 사전과 무관하게 '미보유' 가 맞는 답이다
    try:
        named = _kr_tickers_by_exact_name(raw) or _ledger_tickers_by_name(raw, known)
    except Exception as e:
        # 이름을 확인하지 못했다 — 입력 그대로 두면 '미보유' 라는 틀린 이유로 거부된다.
        raise hidden_http_error(
            logger, f"매도 종목명 확인 ({raw})", e, status_code=503,
            message="종목명을 지금 확인할 수 없습니다. 잠시 뒤 다시 시도하거나 종목 코드 6자리로 "
                    "입력해 주세요.")
    codes = {t.split(".")[0] for t in named}
    held = sorted(k for k in known if k.split(".")[0] in codes and k.endswith((".KS", ".KQ")))
    if len(held) == 1:
        return held[0]
    if len(held) > 1:
        # 같은 이름의 원장 종목이 여럿 — 하나를 고르면 다른 종목이 팔린다.
        raise _bad(f"{josa(_quoted(raw), '과와')} 같은 이름의 보유 종목이 {len(held)}개 있습니다. "
                   f"종목 코드 6자리로 입력해 주세요.")
    # 원장에 없는 종목의 이름이면 그 티커로 — 거부 문장이 이름으로 나간다 (`_ticker_label`).
    return named[0] if len(named) == 1 else raw


def _ledger_tickers_by_name(raw: str, known: set) -> list:
    """원장에 있는 한국 종목 중 이름이 `raw` 와 정확히 같은 것 (공백·대소문자 무시).

    이름은 종목별 조회(`markets.name_map_for` — 이름 사전, 없으면 상장목록)로 구한다. 이름을
    모르는 원장 종목이 하나라도 있으면(조회가 코드를 그대로 돌려줬으면) **예외** — 그 종목이
    `raw` 일 수 있다. 호출자(`_resolve_sell_ticker`)가 503 으로 바꾼다."""
    held_kr = sorted(k for k in known if str(k).upper().endswith((".KS", ".KQ")))
    if not held_kr:
        return []
    from backend.services.markets import name_map_for
    names = name_map_for(held_kr, "KR") or {}
    key = _name_key(raw)
    label = {k: str(names.get(k) or "").strip() for k in held_kr}
    hits = [k for k in held_kr if label[k] and label[k].upper() != k and _name_key(label[k]) == key]
    if hits:
        return hits
    unknown = [k for k in held_kr if not label[k] or label[k].upper() == k]
    if unknown:
        raise LookupError(f"원장 한국 종목 {len(unknown)}개의 이름을 모른다 ({', '.join(unknown[:5])}) — "
                          f"'{raw}' 가 그 중 하나일 수 있다")
    return []


def _resolve_ticker(raw, market: str, known=frozenset(), label: str = "") -> str:
    """사용자가 넣은 티커 → 저장할 정식 티커. **네트워크를 탈 수 있다 — 락 밖에서 부른다.**

    · 대문자·공백 제거. 원장에 이미 있는 종목이면 그대로.
    · 한국: 6자리 코드(005930) → 상장 목록에서 `.KS`/`.KQ` 를 붙인다. 정확한 종목명
      (삼성전자)도 받는다 — 같은 이름이 한 종목일 때만 (`_kr_tickers_by_exact_name`).
      목록에 없으면 거부.
    · 미국: 한국 종목 모양(.KS/.KQ, 6자리 숫자)·지수(^) 는 거부. 상장 확인
      (`ticker_exists` — 상장 목록 → FMP/yfinance) 에 실패하면 거부.
    · 새로 담는 종목은 시세를 실제로 얻을 수 있어야 한다 (`_new_position_has_price`).
    예전에는 `035420` 이 접미사 없이, `없는종목테스트`·`ZZZZNOTREAL` 이 그대로 저장돼
    가격 0 · −100% 행이 됐다 (ISSUES P-8·P-7). 확인을 못 하면 통과가 아니다 (§2.3).
    """
    t = str(raw or "").upper().strip()
    if not t:
        raise _bad(f"{label}종목 코드를 입력해 주세요.")
    if t == "CASH":
        raise _bad(f"{label}{_NO_CASH}")
    hit = _match_known(t, set(known))
    if hit is not None:
        return hit
    if t.startswith("^"):
        raise _bad(f"{label}{t}: 지수는 보유 종목으로 등록할 수 없습니다.")

    from backend.services.markets import market_of_ticker
    if market == "KR":
        info = ticker_exists(ticker=t, market="KR")
        if not (info.get("exists") and info.get("ticker")):
            if info.get("ambiguous"):
                raise _bad(f"{label}{t}: 같은 이름의 종목이 {info['ambiguous']}개 있습니다. "
                           f"목록에서 고르거나 종목 코드 6자리로 입력해 주세요.")
            raise _bad(f"{label}{t}: 한국 상장 종목(코스피·코스닥)에서 찾을 수 없습니다. "
                       f"종목 코드 6자리나 정확한 종목명을 확인해 주세요.")
        resolved = str(info["ticker"]).upper()
        if resolved in set(known):
            return resolved                       # 이름으로 친 기존 보유 — 다시 검사하지 않는다
    else:
        if market_of_ticker(t) != "US" or _re.fullmatch(r"\d{6}", t.split(".")[0]):
            raise _bad(f"{label}{_ticker_label(t)}: 한국 종목은 한국 시장 화면에서 등록해 주세요.")
        info = ticker_exists(ticker=t, market="US")
        if not info.get("exists"):
            raise _bad(f"{label}{t}: 미국 상장 종목에서 찾을 수 없습니다. 티커를 확인해 주세요.")
        resolved = t
    if not _new_position_has_price(resolved, market):
        # 한국은 코드가 아니라 이름으로 말한다 (`_ticker_label`, 캐시만 본다)
        raise _bad(f"{label}{_ticker_label(resolved)}: 시세를 받을 수 없는 종목이라 등록할 수 없습니다. 거래되지 않는 "
                   f"종목(워런트·유닛 등)이거나 시세 제공이 잠시 끊겼을 수 있습니다 — 잠시 뒤에도 "
                   f"같으면 티커를 확인해 주세요.")
    return resolved


# 새 종목을 받아 주는 '최근 DB 종가' 의 범위 (달력일). 연휴(설·추석·연말)를 넘는 길이.
_PRICE_RECENT_DAYS = 14


def _new_position_has_price(sym: str, market: str) -> bool:
    """새로 담을 종목의 시세를 실제로 얻을 수 있는가 — 최근 DB 종가 또는 시세 스냅샷.

    상장 목록에는 있는데 시세가 없는 종목(NE-A·NE-W·AAC-U·AAC-W — 워런트·유닛)이
    `ticker_exists` 를 통과해 원장에 들어갔다 (2026-11-25 검증: NE-A 저장). 그 행은 가격을
    못 받아 원가로 평가되고, 실시간 조회가 매번 비어 돌아온다.

    ① market_prices 의 마지막 종가가 `_PRICE_RECENT_DAYS` 안이면 통과 (DB 한 번).
    ② 아니면 `get_quote` — 스냅샷이 없거나 낡았으면 출처에 한 번 묻는다 (네트워크).
    둘 다 못 하면 False — 확인 불가는 통과가 아니다 (§2.3). **락 밖에서 부른다.**
    이미 원장에 있는 종목은 이 검사를 지나지 않는다 (`_resolve_ticker` — 팔 수는 있어야 한다).
    """
    from datetime import date as _date, timedelta as _td
    from backend.services.live_quotes import get_quote, last_stored_dates
    try:
        have = last_stored_dates([sym]) or {}
        d = have.get(sym)
        if d is not None and d >= _date.today() - _td(days=_PRICE_RECENT_DAYS):
            return True
    except Exception:
        logger.warning("새 종목 시세 확인: DB 종가 조회 실패 (%s, %s) — 시세 조회로 확인한다",
                       sym, market, exc_info=True)
    try:
        q = get_quote(sym, backfill=False, interval="5m")
    except Exception:
        logger.warning("새 종목 시세 확인 실패 (%s, %s) — 등록을 거부한다", sym, market, exc_info=True)
        return False
    try:
        px, age = float((q or {}).get("price")), float((q or {}).get("age_sec"))
    except (TypeError, ValueError):
        logger.info("새 종목 시세 없음 (%s, %s) — 등록을 거부한다", sym, market)
        return False
    return px > 0 and age == age and age <= _PRICE_RECENT_DAYS * 86400


# 이름 색인 메모 — (상장목록 객체 id, 길이, 사전 객체 id, 길이, 색인). 두 목록 모두
# korea_universe 의 메모리 캐시라 같은 객체가 오면 다시 만들지 않는다.
_kr_name_memo: "tuple | None" = None


def _name_key(name) -> str:
    return "".join(str(name or "").split()).upper()


def _kr_tickers_by_exact_name(text: str) -> list:
    """한국 종목 **이름이 정확히 같은** 티커들 (정렬). 없으면 [].

    입력칸 예시가 '삼성전자' 라 사람은 목록에서 고르지 않고 이름을 다 친다. 상장목록은
    코드로만 찾아서 그 입력이 "티커 삼성전자를 찾을 수 없습니다" 가 됐다.
    목록 첫 줄을 고르는 검색(`search_listed`)과 다르다 — 별칭·접두·포함 일치는 쓰지
    않는다. 비슷한 후보를 조용히 고르면 다른 종목이 담긴다. 이름은 두 벌(상장목록
    정식명 · 화면 사전 통칭, `search_listed` 주석)이 다 맞고, 공백·대소문자는 무시한다.
    결과가 둘 이상이면 호출자가 '여럿' 이라고 말한다 — 하나를 고르지 않는다.
    """
    key = _name_key(text)
    if not key:
        return []
    return sorted(_kr_name_index().get(key, {}).values())


def _kr_name_index() -> dict:
    """이름 키 → {6자리 코드: 티커}.

    원천(`get_listed_all` · `name_map`)은 실패를 삼키고 빈 값(또는 일부)을 준다 (KIND 403,
    네이버 장애, 캐시 만료). 그래서 여기 없다고 '그런 종목이 없다' 는 뜻이 아니다 — 매도는
    원장 종목의 이름을 따로 확인한다 (`_resolve_sell_ticker` · `_ledger_tickers_by_name`)."""
    global _kr_name_memo
    from backend.services.korea_universe import get_listed_all, name_map
    rows, names = get_listed_all() or [], name_map() or {}
    # name_map() 은 부를 때마다 새 dict 라 객체 id 로는 못 가른다 — 길이로 본다.
    stamp = (id(rows), len(rows), len(names))
    memo = _kr_name_memo
    if memo is not None and memo[0] == stamp:
        index = memo[1]
    else:
        # 이름 → {6자리 코드: 티커}. 같은 종목이 자료에 따라 .KS/.KQ 로 다르게 적히므로
        # (korea_universe.lookup 주석) 코드로 접는다 — 안 접으면 한 종목이 '여럿' 이 된다.
        # 티커는 상장목록 쪽을 먼저 쓴다 (lookup 이 돌려주는 정식 티커와 같다).
        index: dict = {}
        for tk, n in names.items():
            tk = str(tk).upper()
            index.setdefault(_name_key(n), {})[tk.split(".")[0]] = tk
        for r in rows:
            if r.get("ticker"):
                tk = str(r["ticker"]).upper()
                index.setdefault(_name_key(r.get("name")), {})[tk.split(".")[0]] = tk
        index.pop("", None)
        _kr_name_memo = (stamp, index)
    return index


KR_LISTING_UNAVAILABLE = ("한국 종목 목록을 지금 불러올 수 없어 종목을 확인하지 못했습니다. "
                          "잠시 뒤 다시 시도해 주세요.")


def _kr_listing_or_503(raw: str) -> None:
    """한국 종목을 못 찾았을 때 — 전체 상장목록이 없으면(KIND·네이버 둘 다 실패) **503**.

    목록이 없는데 '찾을 수 없습니다'(404)라고 하면 화면은 "삼성전자은(는) 유효하지 않은
    종목입니다" 로 칸을 지운다 — 있는 종목인데 (2026-11-27 운영: 상장목록이 비어 ticker-exists 가
    005930 에도 exists:false 였다). 확인 불가는 '없음' 이 아니다 (§2.3)."""
    from backend.services.korea_universe import listing_available
    try:
        ok = listing_available()
    except Exception as e:
        raise hidden_http_error(logger, f"한국 상장목록 확인 ({raw})", e, status_code=503,
                                message=KR_LISTING_UNAVAILABLE)
    if not ok:
        logger.error("한국 상장목록이 비어 '%s' 를 확인하지 못했다 — 503 으로 답한다", raw)
        raise HTTPException(status_code=503, detail=KR_LISTING_UNAVAILABLE)


US_LISTING_UNAVAILABLE = ("미국 종목 목록을 지금 불러올 수 없어 종목을 확인하지 못했습니다. "
                          "잠시 뒤 다시 시도해 주세요.")


def _us_listing_recheck(sym: str) -> "dict | None":
    """미국 상장 목록에서 못 찾았을 때 다시 본다 — `_kr_listing_or_503` 의 미국판.

    `ticker_universe.lookup` 은 DB 가 없거나 조회가 실패해도 None 을 준다 ('없음' 과 같은 값).
    그 None 을 404 로 돌려주면 화면은 있는 종목을 '없는 종목' 으로 놓는다 (2026-11-30 검토).
    여기서는 실패를 실패로 본다:
      · 그 심볼 행이 있으면 그 행 (앞 조회가 순간 실패였다)
      · 목록이 채워져 있는데 그 심볼이 없으면 None — **이때만** 호출자가 404 다
      · DB 없음 · 조회 실패 · 목록이 비었음 → 503
    """
    from backend.db import get_conn, is_available
    if not is_available():
        logger.error("미국 상장 목록 확인 불가 (DB 미연결) — '%s' 에 503 으로 답한다", sym)
        raise HTTPException(status_code=503, detail=US_LISTING_UNAVAILABLE)
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT ticker, name, is_etf FROM ticker_universe "
                        "WHERE ticker = %s AND active = TRUE", (sym,))
            r = cur.fetchone()
            loaded = True
            if r is None:
                cur.execute("SELECT EXISTS (SELECT 1 FROM ticker_universe WHERE active = TRUE)")
                loaded = bool(cur.fetchone()[0])
    except Exception as e:
        raise hidden_http_error(logger, f"미국 상장 목록 확인 ({sym})", e, status_code=503,
                                message=US_LISTING_UNAVAILABLE)
    if r is not None:
        return {"ticker": r[0], "name": r[1] or "", "is_etf": bool(r[2])}
    if not loaded:
        logger.error("미국 상장 목록이 비어 '%s' 를 확인하지 못했다 — 503 으로 답한다", sym)
        raise HTTPException(status_code=503, detail=US_LISTING_UNAVAILABLE)
    return None


def _qty_text(x: float) -> str:
    s = f"{float(x):,.6f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def _ticker_label(ticker: str) -> str:
    """사용자 문장에 쓸 종목 표기 — 한국 종목은 이름(삼성전자), 그 밖은 티커(AAPL).

    한국 종목은 '035420.KS' 같은 숫자 코드라 사람이 읽고 어느 회사인지 모른다
    (검증 실측: "2026-11-25 시점 035420.KS 보유 수량(5주)보다…"). 어느 시장인지는 화면
    시장이 아니라 **티커**로 정한다 (§2.4 와 같은 이유).

    **캐시만 본다** (프로세스 메모리 → DB `common_cache`). 이 문장은 쓰기 락·트랜잭션
    안에서 만들어지고, 사전이 비었을 때 `name_map()` 이 하는 네이버 조회(2초)를 락 안에서
    하면 같은 사용자의 다른 쓰기가 그만큼 묶인다 (§2.2 — 느린 네트워크는 락 밖). 이름을
    못 찾으면 코드 그대로 둔다 — 문장이 틀리는 것이 아니라 덜 친절할 뿐이다.

    사전은 `korea_universe.cached_name` — 시총 상위 사전 · 상장 전체 · ETF 를 다 본다. 예전에는 시총
    상위 사전(7일 TTL, 수집기가 갱신)만 봐서, 그 키가 만료된 동안 상장목록이 캐시에 있어도 코드가
    나갔다 (QA 2026-12-04: "2026-12-03 시점 005930.KS 보유 수량(20주)보다…")."""
    from backend.services.markets import market_of_ticker
    t = str(ticker or "").upper()
    if not t or market_of_ticker(t) != "KR":
        return t
    from backend.services.korea_universe import cached_name
    return cached_name(t) or t


def _violation_message(v, market: str) -> str:
    """재생이 찾은 위반(보유보다 많이 팔았다·정정했다) → 사용자 문장. 종목은
    `_ticker_label` 로 적는다 (한국은 이름). 현금 부족 문장은 없다 — 현금 개념이 없다."""
    name = _ticker_label(v.ticker)
    if v.trade_type == "ADJUST":
        return (f"{name} 보유 수량이 부족합니다. {v.date} 보유 정정({_qty_text(v.trade_q)}주) "
                f"시점의 보유가 {_qty_text(v.held)}주라 적용할 수 없습니다.")
    if v.held <= QTY_DUST:
        return (f"{name} 미보유 — {v.date} 시점에는 보유한 수량이 없어 매도할 수 없습니다. "
                f"매도일이 매수일보다 앞서지 않는지 확인해 주세요.")
    return (f"{v.date} 시점 {name} 보유 수량({_qty_text(v.held)}주)보다 많이 매도할 수 "
            f"없습니다 (매도 {_qty_text(v.trade_q)}주).")


@dataclass
class _LedgerCtx:
    """한 쓰기의 상태. `apply` 가 읽고(holdings·trades), 고친다(sectors 등)."""
    uid: str
    market: str
    today: str
    holdings: dict                    # 쓰기 전 holdings 행 = 사용자가 보던 값
    trades: list                      # 정합화 뒤의 원장 (**원본** — 사용자가 넣은 그날 단위)
    before: LedgerState
    splits: "_splits.SplitInfo | None" = None
    trades_adj: "list | None" = None  # `trades` 를 지금 단위로 환산한 것 (재생·실현손익은 이것으로)
    sectors: dict = field(default_factory=dict)
    new_tickers: list = field(default_factory=list)
    trades_after: "list | None" = None
    trades_after_adj: "list | None" = None
    after: "LedgerState | None" = None

    @property
    def last_date(self) -> str:
        """오늘 — 원장에 오늘보다 늦은 옛 기록이 있으면 그 날짜. 정정 거래는 재생
        순서의 맨 끝이어야 의도한 값이 된다."""
        return max([self.today] + [str(t.get("date", ""))[:10] for t in self.trades])


def _ledger_write(uid: str, market: str, apply, *, reconcile: bool = True,
                  fresh: bool = False):
    """원장 쓰기 한 건 (위 ③~⑥). `apply(ctx)` 가 ④를 하고 응답을 돌려준다.

    한 트랜잭션이다 — 보통은 `user_write_lock` 안에서 불리고 그 트랜잭션에 합류한다.
    락 없이 불려도(테스트가 `_add_trade_locked` 를 직접 부른다) 자기 트랜잭션을 연다.
    어디서든 예외가 나면 정합화 거래까지 전부 사라진다.

    `fresh` — 쓰기 전 상태를 빈 원장으로 본다 (`/setup`: 기존 기록을 지우고 새로 쓴다.
    옛 위반을 새 원장의 면죄부로 쓰면 안 된다).

    **분할** (운영자 결정 2026-12-04): 기록은 사용자가 넣은 그날 단위 그대로 쓰고, 재생·검사·holdings
    동기화는 지금 단위로 환산한 거래로 한다 (`services/splits`). 분할 이력은 락 밖에서 미리 받아 둔다
    (`_warm_splits`). 이력을 모르는 종목은 환산 없이 재생하고 응답 `split_unavailable`·로그로 밝힌다 —
    기록 자체는 단위와 무관하게 맞고, holdings 캐시는 다음 읽기에서 `splits.view` 가 바로잡는다.
    """
    today = _market_today(market).isoformat()
    with transaction():
        holdings = get_holdings(uid, market=market)
        trades = get_trade_log(uid, market=market)
        info = _splits.SplitInfo()
        if reconcile or not fresh:
            info.extend(_splits.SplitInfo.tickers_of(trades))
        if reconcile:
            recs = reconciliation_records(trades, holdings, market, today, splits=info)
            if recs:
                for r in recs:
                    add_trade(r, uid, market=market)
                logger.warning(
                    "원장 정정 — 보유가 거래 내역의 재생 결과와 달라 정정 거래 %d건을 "
                    "먼저 기록했다 (uid=%s, market=%s, 종목=%s)",
                    len(recs), uid, market, sorted({r["ticker"] for r in recs}))
                trades = get_trade_log(uid, market=market)
        trades_adj = info.adjust(trades) if (reconcile or not fresh) else None
        before = LedgerState() if fresh else replay_ledger(trades_adj, market)
        ctx = _LedgerCtx(uid=uid, market=market, today=today, holdings=holdings,
                         trades=trades, before=before, splits=info, trades_adj=trades_adj)

        result = apply(ctx)

        trades_after = get_trade_log(uid, market=market)
        info.extend(_splits.SplitInfo.tickers_of(trades_after))
        if ctx.trades_adj is None:
            ctx.trades_adj = info.adjust(trades)
        trades_after_adj = info.adjust(trades_after)
        after = replay_ledger(trades_after_adj, market)
        bad = new_violations(before, after, market)
        if bad:
            raise _bad(_violation_message(bad[0], market))
        sync_holdings(uid, market, after, get_holdings(uid, market=market), sectors=ctx.sectors)
        ctx.trades_after, ctx.trades_after_adj, ctx.after = trades_after, trades_after_adj, after
    # 장부 캐시는 원장 내용을 키로 쓰므로 비우지 않아도 옛 장부를 내지 않는다 — 메모리만 바로 돌려준다.
    _book_forget(uid, market)
    unknown = [t for t in info.unavailable
               if any(str(r.get("ticker", "")).upper() == t for r in trades_after)]
    if unknown:
        logger.warning("원장 쓰기 — 분할 이력을 모르는 종목은 환산 없이 재생했다 (uid=%s, market=%s, 종목=%s)",
                       uid, market, unknown)
        if isinstance(result, dict):
            result = {**result, "split_unavailable": unknown}
    return result, ctx


def _start_sector_lookup(tickers, uid: str, market: str) -> None:
    """새 종목의 섹터를 백그라운드로 채운다. **트랜잭션이 커밋된 뒤에** 부른다 —
    백그라운드 스레드는 자기 커넥션을 쓰므로, 커밋 전이면 새 행이 안 보여 섹터
    갱신이 조용히 0건이 된다."""
    tickers = [t for t in dict.fromkeys(tickers or []) if t and t != "CASH"]
    if not tickers:
        return

    def _bg():
        for t in tickers:
            try:
                sector = _fetch_sector(t)
                if sector and sector != "Other":
                    # 섹터만 UPDATE — 조회를 기다리는 사이 체결된 매매를 되돌리지 않는다
                    update_holding_sector(t, sector, uid, market=market)
            except Exception as e:
                # 데몬 스레드라 예외를 안 잡으면 stderr 트레이스백만 남고 끝난다.
                # 섹터는 부가 정보라 요청을 실패시킬 이유는 없지만, 어디서 왜
                # 실패했는지는 남겨야 한다.
                logger.warning(f"섹터 자동 조회 실패 (ticker={t}, uid={uid}, "
                               f"market={market}): {e}")
    threading.Thread(target=_bg, daemon=True).start()


# ── Holdings ───────────────────────────────────────────────────────────────────

@router.get("/holdings")
def get_holdings_endpoint(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """보유 종목. 각 항목에 화면용 이름(name)을 함께 담는다.

    한국 종목은 '034020.KS' 처럼 숫자 코드라 목록에서 어느 회사인지 알 수 없다.
    이름을 프론트가 따로 조회하게 하면 종목 수만큼 왕복이 생기므로 여기서 채운다.
    CASH 행은 없다 (현금 개념 삭제, 2026-12-03 — `portfolio_repo.get_holdings` 가 거른다).
    """
    from backend.services.markets import name_map_for

    uid = _auth["uid"]
    # 마지막 쓰기 뒤에 분할이 났으면 캐시가 예전 단위다 — 지금 단위로 읽는다 (`splits.view`).
    holdings = _splits.view(get_holdings(uid, market=market), market,
                            load_trade_log=lambda: get_trade_log(uid, market=market)).holdings
    tickers = list(holdings)
    names = name_map_for(tickers, market) if tickers else {}
    for t, row in holdings.items():
        if isinstance(row, dict):
            row["name"] = names.get(t, t)
    return holdings


@router.put("/holdings/{ticker}")
def update_holding(
    ticker: str,
    body: UpdateHoldingRequest,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    """✎ 보유 수정. **정정 거래로 기록한다** (운영자 결정 2026-11-23, ISSUES P-2).

    ADJUST 1건: 수량 차이, 원가 합계 차이. 날짜는 시장 기준 오늘.
    예전에는 holdings 행만 고쳐서 거래 내역에 안 남았고, 그 종목의 무관한 거래를
    하나 고치면 재생이 돌아 27주 @$185.78 로 조용히 되돌아갔다.
    현금(CASH)은 고칠 것이 없다 — 400 (현금 개념 삭제, 2026-12-03).
    """
    uid = _auth["uid"]
    ticker = ticker.upper().strip()
    _reject_cash(ticker=ticker)
    new_q = _parse_qty(body.q)
    # 원화 평단은 **지금 평단 그대로일 때만** 소수를 받는다 — 매수 평균이라 원 단위가
    # 아닐 수 있고(166,666.6667), 화면은 수량만 고칠 때도 지금 평단을 다시 보낸다.
    # 새로 정하는 평단은 다른 원화 입력처럼 1원 단위다 (아래 apply, 지금 값과 비교).
    new_avg = _finite(body.avg, "평균 단가")
    if new_avg < 0:
        raise _bad("평균 단가는 0 이상이어야 합니다.")

    def apply(ctx: _LedgerCtx):
        # 읽기부터 쓰기까지 전부 락 안이다. 밖에서 읽으면 두 요청이 같은 old_q 를 읽고
        # 같은 delta 를 계산해 정정이 두 번 남는다 (제출 버튼 더블클릭으로 재현).
        if ticker not in ctx.holdings:
            raise HTTPException(status_code=404, detail=f"{_ticker_label(ticker)} 미보유")
        # 차이는 **재생 결과**(정확한 원가 합계)에서 잰다. holdings 의 평단은 반올림된
        # 표시값이라, 그걸로 빼면 8주 @200 정정이 @200.0001 이 됐다. 정합화 뒤라 재생은
        # 사용자가 보던 값과 같다.
        pos = ctx.before.positions.get(ticker)
        cur_q = pos.qty if pos is not None else float(ctx.holdings[ticker].get("q") or 0)
        cur_cost = (pos.cost if pos is not None
                    else cur_q * float(ctx.holdings[ticker].get("avg") or 0))
        if market == "KR" and abs(new_avg - round(new_avg)) > 1e-9:
            # 소수 원 평단: 지금 평단(화면이 다시 보낸 저장값, 또는 재생 원가 ÷ 수량의
            # 4자리 반올림)과 같을 때만 통과. API 로 직접 245,000.5 원을 넣으면 저장됐다.
            stored = ctx.holdings[ticker].get("avg")
            unchanged = ((stored is not None and abs(new_avg - float(stored)) <= 1e-6)
                         or (cur_q > 0 and abs(new_avg - cur_cost / cur_q) <= 5e-5 + 1e-9))
            if not unchanged:
                _whole_won(new_avg, "평균 단가")
        dq = round(new_q - cur_q, 6)
        dcost = new_q * new_avg - cur_cost
        if abs(dq) > QTY_DUST or abs(dcost) > float(money_tolerance(market)):
            add_trade({
                "date":   ctx.last_date,
                "ticker": ticker,
                "type":   "ADJUST",
                "q":      dq,
                "price":  dcost,          # 원가 합계의 변화량 (cash_ledger 의 ADJUST)
                "memo":   _ADJUST_MEMO,
            }, uid, market=market)
        if body.sector:
            ctx.sectors[ticker] = body.sector
        return {"ok": True, "ticker": ticker}

    _warm_splits(uid, market, ticker)
    with user_write_lock(uid):
        result, _ctx = _ledger_write(uid, market, apply)
    return result


@router.post("/holdings/{ticker}")
def add_holding(
    ticker: str,
    item: HoldingItem,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    """보유 등록 — "이미 이만큼 갖고 있다" 를 매수 1건(origin 'registration')으로 남긴다.

    체결이 아니라 신고다: 평단은 그날의 체결가가 아니므로 일별 수익률(`holdings_returns`)은 그날
    평단→종가 차이를 하루 수익으로 세지 않는다 (그날 종가로 들어온 기록). 예전에는 같은 금액의
    입금과 짝으로 남겨 현금 중립이었다 — 현금이 없어진 뒤(2026-12-03) 매수 한 건뿐이다.
    """
    uid = _auth["uid"]
    raw = ticker.upper().strip()
    _reject_cash(ticker=raw)
    q = _parse_qty(item.q)
    # 평단이 없으면 받지 않는다. 원장이 유일한 출처라 근거 없는 보유를 둘 수 없고,
    # `price=0` 인 매수는 실현손익에서 무상취득으로 읽혀 **100% 이익을 지어낸다.**
    avg = _parse_price(item.avg, market, required=True, what="평균 단가")
    event_date = _parse_date(item.date, market)
    known = _ledger_tickers(uid, market)
    resolved = _resolve_ticker(raw, market, known)   # 락 밖
    _warm_splits(uid, market, resolved, known=known)

    def apply(ctx: _LedgerCtx):
        # 존재 검사가 락 밖에 있으면 TOCTOU 다. 동시 두 요청이 모두 "없음" 을 보고
        # 통과해 등록이 두 번 남는다.
        if any(str(k).upper() == resolved for k in ctx.holdings):
            # 사용자 문장 — 한국은 이름, 할 일은 화면의 말로 (예전: "… 이미 존재. PUT으로 수정하세요.")
            _lbl = _ticker_label(resolved)
            raise HTTPException(status_code=409, detail=(
                f"{josa(_lbl, '은는')} 이미 보유 중입니다. "
                f"보유 목록의 ✎ 로 수량·평단을 고치거나 매수로 기록해 주세요."))
        add_trade({"date": event_date, "ticker": resolved, "type": "ADD",
                   "q": q, "price": avg, "memo": "보유 등록", "origin": ORIGIN_REGISTRATION},
                  uid, market=market)
        sector = (item.sector or "").strip()
        ctx.sectors[resolved] = sector or "Other"
        if sector in ("", "Other", "기타"):
            ctx.new_tickers.append(resolved)
        return {"ok": True, "ticker": resolved}

    with user_write_lock(uid):
        result, ctx = _ledger_write(uid, market, apply)
    _start_sector_lookup(ctx.new_tickers, uid, market)
    return result


@router.delete("/holdings/{ticker}")
def delete_holding_endpoint(
    ticker: str,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
    _warm_splits(uid, market)
    with user_write_lock(uid):
        return _delete_holding_locked(ticker.upper().strip(), uid, market)


def _delete_effect(before_trades: list, after_trades: list, ticker: str) -> dict:
    """보유 삭제가 무엇을 바꾸는가 — 삭제와 미리보기가 **같은 함수**로 잰다."""
    rb, ra = realized_pnl_from_log(before_trades), realized_pnl_from_log(after_trades)
    removed_pnl = (round(rb.pnl - ra.pnl, 2)
                   if rb.pnl is not None and ra.pnl is not None else None)
    return {
        # 모르면 None — 그 종목 때문에 실현손익을 계산할 수 없는 상태였으면 얼마가
        # 사라지는지도 모른다.
        "realized_pnl_removed": removed_pnl,
        "trades_removed":       sum(1 for t in before_trades
                                    if str(t.get("ticker", "")).upper() == ticker),
    }


def _delete_holding_locked(ticker: str, uid: str, market: str):
    """보유 삭제 = **그 종목의 거래 기록을 전부 지운다** ("처음부터 없었던 것처럼").

    운영자 결정 (2026-11-23): 동작은 그대로 두고 의미를 명확히 한다. 그 종목의 매도가
    남긴 실현손익은 사라진다. 화면은 지우기 전에 `/delete-preview` 로 그 숫자를 보여 준다.
    (예전 응답의 `cash_restored` — 돌려받는 현금 — 은 현금 삭제로 없어졌다.)
    """
    def apply(ctx: _LedgerCtx):
        if ticker not in ctx.holdings:
            raise HTTPException(status_code=404, detail=f"{_ticker_label(ticker)} 미보유")
        delete_holding(ticker, uid, with_trades=True, market=market)
        return None

    _none, ctx = _ledger_write(uid, market, apply)
    # 실현손익은 지금 단위로 환산한 거래로 잰다 (원가는 환산에도 그대로지만, 분할 뒤 매도 수량이
    # 분할 전 매수 수량보다 많으면 원본으로는 '보유 없는 매도' 가 된다).
    eff = _delete_effect(ctx.trades_adj, ctx.trades_after_adj, ticker)
    return {"ok": True, "ticker": ticker, **eff}


@router.get("/holdings/{ticker}/delete-preview")
def delete_holding_preview(
    ticker: str,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    """보유를 지우면 무엇이 바뀌는지 — 지우지 않고 계산만 한다 (ISSUES P-16).

    `realized_pnl_removed` 사라지는 실현손익(모르면 None) · `trades_removed` 지워지는
    거래 수 · `blocked_reason` 삭제가 거부될 경우 그 문장(아니면 None). 실제 삭제와 같은
    규칙(정합화 → 그 종목 거래 제거 → 재생)을 메모리에서 돌린다.
    """
    uid = _auth["uid"]
    ticker = ticker.upper().strip()
    holdings = get_holdings(uid, market=market)
    if ticker not in holdings:
        raise HTTPException(status_code=404, detail=f"{_ticker_label(ticker)} 미보유")
    trades = get_trade_log(uid, market=market)
    info = _splits.split_info(_splits.SplitInfo.tickers_of(trades))
    recs = reconciliation_records(trades, holdings, market, _market_today(market).isoformat(),
                                  splits=info)
    next_id = max([int(t.get("id") or 0) for t in trades] + [0]) + 1
    base = info.adjust(list(trades) + [{**r, "id": next_id + i} for i, r in enumerate(recs)])
    after = [t for t in base if str(t.get("ticker", "")).upper() != ticker]
    b, a = replay_ledger(base, market), replay_ledger(after, market)
    eff = _delete_effect(base, after, ticker)
    bad = new_violations(b, a, market)
    return {"ticker": ticker, **eff,
            "blocked_reason": _violation_message(bad[0], market) if bad else None}


# ── Trade Log ──────────────────────────────────────────────────────────────────

@router.get("/trades")
def get_trades(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """거래 내역 — 행은 **사용자가 넣은 그대로**(q·price = 그날 단위)에 분할 환산 정보를 붙인다
    (`splits.trade_fields`): split_ratio(적용한 R, 분할 없음 1.0) · qty_adjusted · price_adjusted
    (지금 단위, ✎ 정정은 None) · split_checked(분할 이력을 알고 계산했는가 — False 면 환산 없이 계산)."""
    trades = get_trade_log(_auth["uid"], market=market)
    info = _splits.split_info(_splits.SplitInfo.tickers_of(trades))
    return [{**t, **_splits.trade_fields(a, info)} for t, a in zip(trades, info.adjust(trades))]


@router.post("/trades")
def add_trade_endpoint(
    body: AddTradeRequest,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
    # 유형 화이트리스트 — 'FOO' 가 200 으로 저장됐다 (ISSUES P-8). 보유 정정(ADJUST)과
    # 옛 수량 정정(UPDATE)은 서버만 만든다. 입금·출금은 없다 (2026-12-03).
    trade_type = _norm_type(body.type)
    _reject_cash(trade_type, body.ticker)
    if trade_type not in _USER_TYPES:
        if trade_type in _SERVER_TYPES:
            raise _bad("보유 정정은 거래로 직접 기록할 수 없습니다. 보유 목록의 ✎ 로 "
                       "수량·평단을 고쳐 주세요.")
        raise _bad(_TYPE_HINT)
    raw = str(body.ticker or "").upper().strip()
    known = _ledger_tickers(uid, market)
    if trade_type == "ADD":
        # 새 종목이면 상장 확인 — 네트워크라 락 밖에서 (user_write_lock docstring)
        ticker = _resolve_ticker(raw, market, known)
    else:
        # 매도는 원장에 있는 종목만 의미가 있다. 없으면 재생이 '미보유' 로 거부한다.
        # 한국 종목명도 매수처럼 정확한 것만 푼다 — 네트워크일 수 있어 락 밖에서.
        ticker = _resolve_sell_ticker(raw, market, known)
    body = body.model_copy(update={"ticker": ticker})
    _warm_splits(uid, market, ticker, known=known)   # 분할 이력도 락 밖에서
    # 사용자별 쓰기 직렬화 — 동시 매매의 read-modify-write 경쟁 방지
    ctxs: list = []
    with user_write_lock(uid):
        result = _add_trade_locked(body, uid, market, ctx_out=ctxs)
    _start_sector_lookup(ctxs[0].new_tickers if ctxs else [], uid, market)
    return result


# /setup 이 만든 매수의 메모. 예전에는 같은 메모의 '최초 입금'(시드 입금)이 함께 있었고, 등록일보다
# 이른 매수를 그 입금이 치른 것으로 당기는 장치(`_resync_seed_deposit` 등)가 이 파일에 있었다 —
# 현금이 없어지면서(2026-12-03) 그 장치도 없어졌다.
_SEED_MEMO = "포트폴리오 등록"


def _add_trade_locked(body: AddTradeRequest, uid: str, market: str, *,
                      ctx_out: "list | None" = None):
    """거래 1건 — 검증 → 기록 → 재생 → 검사 → 보유 갱신. 응답 dict 를 돌려준다.

    티커는 이미 정규화·상장 확인됐다고 본다 (네트워크는 락 밖 — `add_trade_endpoint`).
    유형은 사용자 유형(매수·매도) + 옛 서버 유형 UPDATE 를 받는다 — 엔드포인트가 UPDATE/ADJUST
    를 먼저 거르므로 사용자는 못 보낸다. UPDATE 를 여기서 막지 않는 것은 그 재생
    규칙(평단 유지)을 재는 검사가 이 경로로 기록하기 때문이다.
    `ctx_out` 을 주면 쓰기 상태(_LedgerCtx)를 담아 준다 — 커밋 뒤 섹터 조회용."""
    trade_type = _norm_type(body.type)
    _reject_cash(trade_type, body.ticker)
    if trade_type not in _USER_TYPES | {"UPDATE"}:
        raise _bad(_TYPE_HINT)
    ticker = str(body.ticker or "").upper().strip()
    if not ticker:
        raise _bad("종목 코드를 입력해 주세요.")

    # ── 입력 검증 ────────────────────────────────────────────────────────────
    # 수량이 양수가 아니면 받지 않는다 — 음수 매수가 보유를 줄이는 길이 된다
    # (ISSUES P-1 "KO ADD -5").
    qty = _parse_qty(body.q)
    price = _parse_price(body.price, market, required=trade_type in ("ADD", "SOLD"))
    trade_date = _parse_date(body.date, market)

    def apply(ctx: _LedgerCtx):
        if trade_type == "ADD" and not any(str(k).upper() == ticker for k in ctx.holdings):
            ctx.new_tickers.append(ticker)
        record = {
            "date":   trade_date,
            "ticker": ticker,
            "type":   trade_type,
            "q":      qty,
            "price":  price,
            "memo":   body.memo,
        }
        record["id"] = add_trade(record, uid, market=market)
        return {"ok": True, "record": record}

    result, ctx = _ledger_write(uid, market, apply)
    if ctx_out is not None:
        ctx_out.append(ctx)
    return result


class UpdateTradeRequest(BaseModel):
    date:   str
    ticker: str
    type:   str
    q:      float
    price:  Optional[float] = None
    memo:   Optional[str]   = None


@router.put("/trades/{trade_id}")
def update_trade_endpoint(
    trade_id: int,
    body: UpdateTradeRequest,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
    # 거래를 다른 **새** 종목의 매수로 바꾸면 상장 확인이 필요하다 — 락 밖에서.
    new_type = _norm_type(body.type)
    _reject_cash(new_type, body.ticker)
    raw = str(body.ticker or "").upper().strip()
    known = _ledger_tickers(uid, market)
    if raw and new_type == "ADD":
        body = body.model_copy(update={"ticker": _resolve_ticker(raw, market, known)})
    _warm_splits(uid, market, str(body.ticker or "").upper().strip(), known=known)
    with user_write_lock(uid):
        return _update_trade_locked(trade_id, body, uid, market)


def _same_number(a, b, tol: float) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


def _update_trade_locked(trade_id: int, body: "UpdateTradeRequest", uid: str, market: str):
    """거래 수정 — 새 값을 검증하고 원장을 다시 재생해 **모든 시점**을 검사한다.

    예전에는 검증이 없었다 (ISSUES P-1): 매도일을 매수일 앞으로 당기면 KO 10주가
    돌아왔고, 매수 수량을 −5 로 바꾸면 보유가 줄었다. 지금은 그 수정들이 '그 시점 보유'
    위반으로 거부된다.
    """
    new_type = _norm_type(body.type)
    new_ticker = str(body.ticker or "").upper().strip()
    _reject_cash(new_type, new_ticker)

    def apply(ctx: _LedgerCtx):
        all_trades = ctx.trades
        old_trade = next((t for t in all_trades if t.get("id") == trade_id), None)
        if old_trade is None:
            raise HTTPException(status_code=404, detail="거래 내역 없음")
        old_type = _norm_type(old_trade.get("type"))

        if old_type in _SERVER_TYPES:
            # 정정 기록(✎·옛 데이터 정합화)은 메모만 고친다. 수량·원가 차이를 직접
            # 고치게 두면 사용자가 원가 합계의 '변화량' 이라는 내부 표현을 다뤄야 한다.
            unchanged = (str(body.date or "")[:10] == str(old_trade.get("date", ""))[:10]
                         and new_ticker == str(old_trade.get("ticker", "")).upper()
                         and new_type == old_type
                         and _same_number(body.q, old_trade.get("q"), 1e-6)
                         and (body.price is None
                              or _same_number(body.price, old_trade.get("price"), 0.005)))
            if not unchanged:
                raise _bad("보유 정정 기록은 메모만 고칠 수 있습니다. 수량·평단은 보유 목록의 "
                           "✎ 로 다시 정정하거나 이 기록을 지워 주세요.")
            ok = update_trade_by_id(trade_id, {
                "date": str(old_trade["date"])[:10], "ticker": old_trade["ticker"],
                "type": old_trade["type"], "q": old_trade["q"],
                "price": old_trade.get("price"), "memo": body.memo,
            }, uid, market=market)
            if not ok:
                raise HTTPException(status_code=404, detail="거래 내역 없음")
            return {"ok": True}

        # ── 새 값 검증 (POST /trades 와 같은 규칙) ───────────────────────────────
        if new_type not in _USER_TYPES:
            raise _bad(_TYPE_HINT)
        if not new_ticker:
            raise _bad("종목 코드를 입력해 주세요.")
        q = _parse_qty(body.q)
        price = _parse_price(body.price, market, required=True)
        payload = {"date": _parse_date(body.date, market), "ticker": new_ticker,
                   "type": new_type, "q": q, "price": price, "memo": body.memo}
        # 유형·종목을 바꾼 행은 **사용자의 새 거래**다 — 서버가 만든 행의 표식(보유 등록 등)을
        # 이어받지 않는다. 예전에는 표식이 남아 다른 행으로 읽혔다 (2026-11-30 검토).
        if (old_trade.get("origin") != ORIGIN_USER
                and (new_type != old_type
                     or new_ticker != str(old_trade.get("ticker", "")).upper())):
            payload["origin"] = ORIGIN_USER

        ok = update_trade_by_id(trade_id, payload, uid, market=market)
        if not ok:
            raise HTTPException(status_code=404, detail="거래 내역 없음")
        return {"ok": True}

    result, _ctx = _ledger_write(uid, market, apply)
    return result


@router.delete("/trades/{trade_id}")
def delete_trade_endpoint(
    trade_id: int,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
    _warm_splits(uid, market)
    with user_write_lock(uid):
        return _delete_trade_locked(trade_id, uid, market)


def _delete_trade_locked(trade_id: int, uid: str, market: str):
    def apply(ctx: _LedgerCtx):
        all_trades = ctx.trades
        trade = next((t for t in all_trades if t.get("id") == trade_id), None)
        if not trade:
            raise HTTPException(status_code=404, detail="거래 내역 없음")

        # ── 지우면 원가가 사라지는가 ─────────────────────────────────────────
        #
        # 매수를 지우고 매도가 남으면 그 매도의 취득원가를 알 수 없게 된다. 그러면
        # `realized_pnl_from_log` 가 `no_cost_basis` 로 **포트폴리오 전체**의
        # 실현손익을 null 로 만든다 (부분 합계를 안 내보낸다). (지금은 그 매도가
        # 재생 검사에서 '미보유 매도' 로도 걸린다 — 문장은 이쪽이 더 구체적이다.)
        #
        # 판정을 새로 쓰지 않고 **같은 함수에 묻는다.** 이미 깨진 로그는 막지 않는다
        # — 정리하려는 것일 수 있다. **성립하던 것이 깨지는 경우**만 거부한다.
        _LOST_BASIS = ("no_cost_basis", "missing_buy_price")
        # 지금 단위로 환산한 거래로 묻는다 — 분할 뒤 매도가 분할 전 매수보다 수량이 많으면 원본으로는
        # 처음부터 '보유 없는 매도' 라 판정이 틀린다.
        _all_adj = ctx.trades_adj if ctx.trades_adj is not None else all_trades
        _remaining = [t for t in _all_adj if t.get("id") != trade_id]
        if (realized_pnl_from_log(_all_adj).reason is None
                and realized_pnl_from_log(_remaining).reason in _LOST_BASIS):
            _tk = str(trade.get("ticker", "")).upper()
            _n = sum(1 for t in _remaining
                     if str(t.get("ticker", "")).upper() == _tk
                     and str(t.get("type", "")).upper() in ("SOLD", "SELL"))
            # 문장의 종목은 이름으로 (한국) — 바로 옆 거래 표는 'SK하이닉스' 인데 거부 문장만
            # '000660.KS' 였다 (ISSUES R-4). 캐시만 보는 조회라 락 안에서 불러도 된다.
            raise HTTPException(
                status_code=400,
                detail=(f"이 거래를 지우면 {_ticker_label(_tk)} 매도 {_n}건의 취득원가가 사라집니다. "
                        f"매도를 먼저 지우거나 수정한 뒤 다시 시도하세요."),
            )

        ok = delete_trade_by_id(trade_id, uid, market=market)
        if not ok:
            raise HTTPException(status_code=404, detail="거래 내역 없음")
        # 보유는 재생이 맞춘다 — 그 종목의 마지막 거래였으면 보유도 사라진다
        # (근거 없는 보유를 남기지 않는다).
        return {"ok": True}

    result, _ctx = _ledger_write(uid, market, apply)
    return result



# 시총 순 미국 상장 주요 티커 (rank 낮을수록 대형주)
_US_TICKERS: list[tuple[str, str]] = [
    ("AAPL","Apple Inc."),("MSFT","Microsoft Corp."),("NVDA","NVIDIA Corp."),
    ("AMZN","Amazon.com Inc."),("GOOGL","Alphabet Inc."),("META","Meta Platforms"),
    ("TSLA","Tesla Inc."),("BRK-B","Berkshire Hathaway"),("AVGO","Broadcom Inc."),
    ("LLY","Eli Lilly"),("JPM","JPMorgan Chase"),("V","Visa Inc."),
    ("XOM","ExxonMobil"),("UNH","UnitedHealth Group"),("MA","Mastercard"),
    ("COST","Costco Wholesale"),("NFLX","Netflix Inc."),("WMT","Walmart Inc."),
    ("PG","Procter & Gamble"),("JNJ","Johnson & Johnson"),
    ("HD","Home Depot"),("CRM","Salesforce Inc."),("BAC","Bank of America"),
    ("ORCL","Oracle Corp."),("ABBV","AbbVie Inc."),("MRK","Merck & Co."),
    ("CVX","Chevron Corp."),("KO","Coca-Cola Co."),("CSCO","Cisco Systems"),
    ("AMD","Advanced Micro Devices"),("ADBE","Adobe Inc."),("PEP","PepsiCo"),
    ("ACN","Accenture"),("INTC","Intel Corp."),("DIS","Walt Disney Co."),
    ("TXN","Texas Instruments"),("MCD","McDonald's Corp."),("VZ","Verizon"),
    ("QCOM","Qualcomm Inc."),("CAT","Caterpillar Inc."),("WFC","Wells Fargo"),
    ("TMO","Thermo Fisher"),("AMGN","Amgen Inc."),("IBM","IBM Corp."),
    ("SPGI","S&P Global"),("INTU","Intuit Inc."),("MS","Morgan Stanley"),
    ("GS","Goldman Sachs"),("BKNG","Booking Holdings"),("LOW","Lowe's Cos."),
    ("PFE","Pfizer Inc."),("UBER","Uber Technologies"),("ISRG","Intuitive Surgical"),
    ("RTX","RTX Corp."),("AMAT","Applied Materials"),("AXP","American Express"),
    ("LRCX","Lam Research"),("NOW","ServiceNow"),("DE","Deere & Co."),
    ("T","AT&T Inc."),("HON","Honeywell"),("C","Citigroup"),
    ("GILD","Gilead Sciences"),("ETN","Eaton Corp."),("BMY","Bristol-Myers"),
    ("BSX","Boston Scientific"),("MDT","Medtronic"),("SYK","Stryker Corp."),
    ("REGN","Regeneron Pharma"),("PANW","Palo Alto Networks"),("ADI","Analog Devices"),
    ("KLAC","KLA Corp."),("MU","Micron Technology"),("VRTX","Vertex Pharma"),
    ("PLD","Prologis"),("SNPS","Synopsys"),("CDNS","Cadence Design"),
    ("MMC","Marsh & McLennan"),("BLK","BlackRock"),("CI","Cigna Group"),
    ("SHW","Sherwin-Williams"),("CME","CME Group"),("ZTS","Zoetis"),
    ("TMUS","T-Mobile US"),("PGR","Progressive Corp."),("AON","Aon plc"),
    ("GEV","GE Vernova"),("COP","ConocoPhillips"),("SO","Southern Co."),
    ("DUK","Duke Energy"),("NEE","NextEra Energy"),("APD","Air Products"),
    ("FI","Fiserv Inc."),("MCO","Moody's Corp."),("DASH","DoorDash"),
    ("SHOP","Shopify Inc."),("SNOW","Snowflake"),("PLTR","Palantir"),
    ("ARM","Arm Holdings"),("ASML","ASML Holding"),("TSM","TSMC"),
    ("NVO","Novo Nordisk"),("SAP","SAP SE"),("SONY","Sony Group"),
    ("TM","Toyota Motor"),("BABA","Alibaba Group"),("PDD","PDD Holdings"),
    ("JD","JD.com"),("BIDU","Baidu"),("NKE","Nike Inc."),
    ("SBUX","Starbucks"),("BA","Boeing Co."),("MMM","3M Co."),
    ("GE","GE Aerospace"),("F","Ford Motor"),("GM","General Motors"),
    ("RIVN","Rivian Auto."),("LCID","Lucid Group"),("NIO","NIO Inc."),
    ("XPEV","Xpeng Inc."),("LI","Li Auto"),("COIN","Coinbase"),
    ("HOOD","Robinhood Markets"),("XYZ","Block Inc."),("PYPL","PayPal"),
    ("SOFI","SoFi Technologies"),("AFRM","Affirm Holdings"),("UPST","Upstart"),
    ("APP","Applovin Corp."),("RBLX","Roblox Corp."),("U","Unity Software"),
    ("DKNG","DraftKings"),("PENN","PENN Entertainment"),("MGM","MGM Resorts"),
    ("WYNN","Wynn Resorts"),("LVS","Las Vegas Sands"),("CZR","Caesars"),
    ("MAR","Marriott Intl."),("HLT","Hilton Worldwide"),("H","Hyatt Hotels"),
    ("UAL","United Airlines"),("DAL","Delta Air Lines"),("AAL","American Airlines"),
    ("LUV","Southwest Airlines"),("CCL","Carnival Corp."),("RCL","Royal Caribbean"),
    ("NCLH","Norwegian Cruise"),("MO","Altria Group"),("PM","Philip Morris"),
    ("BTI","British American"),("KMB","Kimberly-Clark"),("CL","Colgate-Palmolive"),
    ("CHD","Church & Dwight"),("EL","Estee Lauder"),("ULTA","Ulta Beauty"),
    ("LULU","Lululemon"),("GPS","Gap Inc."),("PVH","PVH Corp."),
    ("RL","Ralph Lauren"),("TPR","Tapestry"),("CPRI","Capri Holdings"),
    ("TGT","Target Corp."),("DLTR","Dollar Tree"),("DG","Dollar General"),
    ("KR","Kroger Co."),("SYY","Sysco Corp."),("MKC","McCormick"),
    ("CPB","Campbell Soup"),("HRL","Hormel Foods"),("GIS","General Mills"),
    ("K","Kellanova"),("HSY","Hershey Co."),("MDLZ","Mondelez Intl."),
    ("TSN","Tyson Foods"),("CAG","Conagra Brands"),("ADM","Archer-Daniels"),
    ("BG","Bunge Global"),("MOS","Mosaic Co."),("CF","CF Industries"),
    ("NTR","Nutrien Ltd."),("DVN","Devon Energy"),("OXY","Occidental Petroleum"),
    ("HAL","Halliburton"),("SLB","SLB (Schlumberger)"),("BKR","Baker Hughes"),
    ("FANG","Diamondback Energy"),("EOG","EOG Resources"),("MPC","Marathon Petroleum"),
    ("VLO","Valero Energy"),("PSX","Phillips 66"),("HES","Hess Corp."),
    ("APA","APA Corp."),("PXD","Pioneer Natural"),("AR","Antero Resources"),
    ("RRC","Range Resources"),("EQT","EQT Corp."),("CTRA","Coterra Energy"),
    ("ACGL","Arch Capital"),("ALL","Allstate"),("CB","Chubb Ltd."),
    ("TRV","Travelers Cos."),("MET","MetLife"),("PRU","Prudential Fin."),
    ("AFL","Aflac"),("LNC","Lincoln National"),("UNM","Unum Group"),
    ("HIG","Hartford Financial"),("GL","Globe Life"),("CINF","Cincinnati Fin."),
    ("WRB","W.R. Berkley"),("AJG","Arthur Gallagher"),("MMB","Marsh McLennan"),
    ("USB","U.S. Bancorp"),("TFC","Truist Financial"),("PNC","PNC Financial"),
    ("FITB","Fifth Third"),("KEY","KeyCorp"),("RF","Regions Financial"),
    ("CFG","Citizens Financial"),("HBAN","Huntington Bancshares"),("MTB","M&T Bank"),
    ("CMA","Comerica"),("ZION","Zions Bancorp"),("WAL","Western Alliance"),
    ("WBS","Webster Financial"),("VLY","Valley National"),("PACW","PacWest"),
    ("SCHW","Charles Schwab"),("RJF","Raymond James"),("ETFC","E*TRADE"),
    ("IBKR","Interactive Brokers"),("LPLA","LPL Financial"),("SF","Stifel Fin."),
    ("HDB","HDFC Bank"),("ITUB","Itau Unibanco"),("BBD","Bradesco"),
    ("SAN","Banco Santander"),("ING","ING Groep"),("CS","Credit Suisse"),
    ("UBS","UBS Group"),("DB","Deutsche Bank"),("BCS","Barclays"),
    ("LYG","Lloyds Banking"),("NWG","NatWest Group"),("HSBC","HSBC Holdings"),
    ("TD","Toronto-Dominion"),("RY","Royal Bank Canada"),("BMO","Bank of Montreal"),
    ("CM","CIBC"),("BNS","Bank of Nova Scotia"),("MFC","Manulife Fin."),
    ("SU","Suncor Energy"),("CNQ","Canadian Natural"),("CVE","Cenovus Energy"),
    ("ENB","Enbridge"),("TRP","TC Energy"),("BCE","BCE Inc."),
    ("AMCR","Amcor plc"),("IP","Intl. Paper"),("PKG","Packaging Corp."),
    ("WRK","WestRock"),("SON","Sonoco Products"),("SEE","Sealed Air"),
    ("BALL","Ball Corp."),("BLL","Ball Corp."),("AVY","Avery Dennison"),
    ("IFF","Intl. Flavors"),("EMN","Eastman Chemical"),("LYB","LyondellBasell"),
    ("HUN","Huntsman Corp."),("CC","Chemours Co."),("OLN","Olin Corp."),
    ("CE","Celanese"),("ASH","Ashland Inc."),("RPM","RPM Intl."),
    ("ECL","Ecolab"),("PPG","PPG Industries"),("FMC","FMC Corp."),
    ("NUE","Nucor Corp."),("STLD","Steel Dynamics"),("X","U.S. Steel"),
    ("CLF","Cleveland-Cliffs"),("CMC","Commercial Metals"),("MTX","Minerals Tech."),
    ("MLM","Martin Marietta"),("VMC","Vulcan Materials"),("MDU","MDU Resources"),
    ("PKX","POSCO Holdings"),("VALE","Vale S.A."),("FCX","Freeport-McMoRan"),
    ("SCCO","Southern Copper"),("HBM","Hudbay Minerals"),("TECK","Teck Resources"),
    ("AA","Alcoa Corp."),("CENX","Century Aluminum"),("KALU","Kaiser Aluminum"),
    ("ARNC","Arconic"),("ATI","ATI Inc."),("HWM","Howmet Aerospace"),
    ("GD","General Dynamics"),("LMT","Lockheed Martin"),("NOC","Northrop Grumman"),
    ("LHX","L3Harris"),("HII","Huntington Ingalls"),("TDG","TransDigm"),
    ("SPR","Spirit AeroSystems"),("HXL","Hexcel Corp."),("TXT","Textron"),
    ("PWR","Quanta Services"),("FLR","Fluor Corp."),("J","Jacobs Solutions"),
    ("ACM","AECOM"),("MTZ","MasTec"),("MYR","MYR Group"),("MYRG","MYR Group"),
    ("EME","EMCOR Group"),("TTEK","Tetra Tech"),("ABM","ABM Industries"),
    ("AYI","Acuity Brands"),("CSGP","CoStar Group"),("VNO","Vornado Realty"),
    ("SLG","SL Green"),("BXP","BXP Inc."),("KIM","Kimco Realty"),
    ("O","Realty Income"),("SPG","Simon Property"),("MAC","Macerich"),
    ("CBL","CBL & Associates"),("WPG","WP Glimcher"),("SKT","Tanger Factory"),
    ("ADC","Agree Realty"),("NNN","NNN REIT"),("EPRT","Essential Prop."),
    ("STAG","STAG Industrial"),("EGP","EastGroup Prop."),("REXR","Rexford Ind."),
    ("FR","First Industrial"),("DRE","Duke Realty"),("TRNO","Terreno Realty"),
    ("AMT","American Tower"),("CCI","Crown Castle"),("SBAC","SBA Comm."),
    ("IRM","Iron Mountain"),("DLR","Digital Realty"),("EQIX","Equinix"),
    ("QTS","QTS Realty"),("CONE","CyrusOne"),("NLOK","NortonLifeLock"),
    ("AKAM","Akamai Tech."),("FTNT","Fortinet"),("CRWD","CrowdStrike"),
    ("S","SentinelOne"),("ZS","Zscaler"),("OKTA","Okta Inc."),
    ("CYBR","CyberArk"),("QLYS","Qualys"),("VRNS","Varonis Systems"),
    ("TENB","Tenable Holdings"),("RPD","Rapid7"),("BB","BlackBerry"),
    ("NET","Cloudflare"),("FSLY","Fastly"),("DDOG","Datadog"),
    ("GTLB","GitLab"),("MDB","MongoDB"),("ESTC","Elastic N.V."),
    ("NEWR","New Relic"),("SUMO","Sumo Logic"),("SPLK","Splunk"),
    ("SMAR","Smartsheet"),("APPN","Appian Corp."),("ASAN","Asana"),
    ("TEAM","Atlassian"),("ZM","Zoom Video"),("RNG","RingCentral"),
    ("TWLO","Twilio"),("BAND","Bandwidth"),("CIEN","Ciena Corp."),
    ("JNPR","Juniper Networks"),("ANET","Arista Networks"),("NTAP","NetApp"),
    ("NTNX","Nutanix"),("DT","Dynatrace"),("NCNO","nCino"),
    ("ALTR","Altair Eng."),("PTC","PTC Inc."),("CDLX","Cardlytics"),
    ("TTD","The Trade Desk"),("PUBM","PubMatic"),("MGNI","Magnite"),
    ("DV","DoubleVerify"),("IAS","Integral Ad Sci."),("CARG","CarGurus"),
    ("CAR","Avis Budget"),("HTZ","Hertz Global"),("URI","United Rentals"),
    ("GATX","GATX Corp."),("AL","Air Lease"),("AER","AerCap Holdings"),
    ("FTAI","FTAI Aviation"),("WSC","WillScot Mobile"),
    ("FWLD","Foreworld Corp."),
    ("HIMS","Hims & Hers"),("W","Wayfair"),("CHWY","Chewy"),
    ("ETSY","Etsy Inc."),("EBAY","eBay"),("OSTK","Overstock.com"),
    ("FTCH","Farfetch"),("RH","RH (Restoration)"),("WSM","Williams-Sonoma"),
    ("BBY","Best Buy"),("GME","GameStop"),("BBBY","Bed Bath Beyond"),
    ("SFIX","Stitch Fix"),("REAL","RealReal"),("POSH","Poshmark"),
    ("ACMR","ACM Research"),("BRKS","Brooks Automation"),("CEVA","CEVA Inc."),
    ("DIOD","Diodes Inc."),("ENTG","Entegris"),("FN","Fabrinet"),
    ("MKSI","MKS Instruments"),("ONTO","Onto Innovation"),("ACLS","Axcelis"),
    ("CAMT","Camtek Ltd."),("COHU","Cohu Inc."),("ICHR","Ichor Holdings"),
    ("KLIC","Kulicke & Soffa"),("NXPI","NXP Semiconductors"),
    ("ON","ON Semiconductor"),("SWKS","Skyworks"),("QRVO","Qorvo"),
    ("MCHP","Microchip Tech."),("MPWR","Monolithic Power"),("WOLF","Wolfspeed"),
    ("AEHR","Aehr Test"),("LSCC","Lattice Semi."),("MLAB","Mesa Labs"),
    ("PI","Impinj"),("FORM","FormFactor"),("ACMR","ACM Research"),
    ("AAON","AAON Inc."),("AIR","AAR Corp."),("ALLE","Allegion"),
    ("AWK","American Water"),("ATO","Atmos Energy"),("CNP","CenterPoint"),
    ("LNT","Alliant Energy"),("IDA","IDACORP"),("PNW","Pinnacle West"),
    ("AEE","Ameren Corp."),("WEC","WEC Energy"),("PPL","PPL Corp."),
    ("FE","FirstEnergy"),("NI","NiSource"),("AES","AES Corp."),
    ("CMS","CMS Energy"),("ETR","Entergy"),("EXC","Exelon"),
    ("PCG","PG&E Corp."),("SCG","SCANA Corp."),("XEL","Xcel Energy"),
    ("SRE","Sempra"),("AWR","American States"),("CTWS","ConnSavings"),
    ("MSEX","Middlesex Water"),("SJW","SJW Group"),("YORW","York Water"),
    ("CPK","Chesapeake Utils."),("LADR","Ladder Capital"),("KREF","KKR Real Estate"),
    ("GPMT","Granite Point"),("RC","Ready Capital"),("BXMT","Blackstone Mtg."),
    ("ARI","Apollo Commercial"),("BRSP","BrightSpire"),("TPVG","TriplePoint Vent."),
    ("GAIN","Gladstone Invest."),("MAIN","Main Street Capital"),
    ("ARCC","Ares Capital"),("FSCO","FS Credit Opps"),
]


@router.get("/ticker-search")
def ticker_search(q: str = "", limit: int = 5, market: str = Depends(market_param),
                  indices: bool = False):
    """상장 티커 검색. 시장에 따라 찾는 목록이 다르다.

    `indices=true` 면 한국 지수(코스피 → ^KS11 · 코스닥 → ^KQ11)도 찾는다 — 국면·종목 상세 칸만 쓴다.
    기본은 빼 둔다: 포트폴리오·최적화 칸은 지수를 담을 수 없다.

    미국은 ticker_universe(NASDAQ+NYSE 전 종목)를, 한국은 KRX 상장목록을 본다.
    한 목록에서 둘 다 찾으면 안 된다 — 한국 화면에서 'LG' 를 쳤을 때 미국
    종목이 섞여 나오면 그대로 등록되어 시장 구분이 깨진다.
    """
    if not q:
        return []
    if market == "KR":
        from backend.services.korea_universe import search_listed
        return search_listed(q, limit, include_index=indices)
    q = q.upper().strip()

    try:
        from backend.db import get_conn, is_available
        if is_available():
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """SELECT ticker, name FROM ticker_universe
                           WHERE active AND (ticker LIKE %s OR UPPER(name) LIKE %s)
                           ORDER BY
                             CASE WHEN ticker = %s THEN 0
                                  WHEN ticker LIKE %s THEN 1
                                  ELSE 2 END,
                             is_etf,          -- 보통주를 ETF보다 앞에
                             length(ticker),
                             ticker
                           LIMIT %s""",
                        (f"%{q}%", f"%{q}%", q, f"{q}%", limit),
                    )
                    rows = cur.fetchall()
            if rows:
                return [{"ticker": r[0], "name": r[1] or ""} for r in rows]
    except Exception as e:
        # 폴백은 내장 시총 상위 목록이라 검색 결과가 조용히 좁아진다. 값이
        # 틀리지는 않지만 "왜 이 종목이 안 나오지" 의 원인이 로그에만 남는다.
        logger.warning(f"종목 검색 DB 조회 실패, 내장 목록으로 폴백 (q={q!r}): {e}")

    # 폴백: 내장 시총 상위 목록
    prefix  = [(t, n) for t, n in _US_TICKERS if t.startswith(q)]
    in_mid  = [(t, n) for t, n in _US_TICKERS if q in t and not t.startswith(q)]
    by_name = [(t, n) for t, n in _US_TICKERS if q in n.upper() and not t.startswith(q) and q not in t]
    merged = (prefix + in_mid + by_name)[:limit]
    return [{"ticker": t, "name": n} for t, n in merged]


from backend.services.anon_quota import anon_quote_limit as _anon_quote_limit   # ticker_exists 전용 (D-3)

_EXISTS_FAIL_TTL = 60     # 종목 확인 조회가 실패한 심볼을 다시 묻지 않는 초 (그동안 503)


def _yf_says_missing(ticker_obj) -> bool:
    """yfinance 의 빈 `history()` 가 **야후 자신의 '데이터 없음' 답**이었는가.

    yfinance 1.x 는 실패를 삼키고 빈 프레임을 준다. 둘을 가르는 것은 마지막 오류 문구다
    (`PriceHistory._last_error`): 야후가 응답했으면 그 응답의 오류(`Yahoo error = "No data found,
    symbol may be delisted"`)가 들어 있고, 요청 자체가 실패했으면(연결·프록시·타임아웃) 응답이
    없어 그 표시가 없다. 표시가 있을 때만 '없음' 으로 읽는다 — 모르면 '없음' 이 아니다 (§2.3).
    yfinance 내부 모양이 바뀌어 읽지 못해도 False(→ 확인 불가)다.
    """
    ph = getattr(ticker_obj, "_price_history", None)
    err = str(getattr(ph, "_last_error", None) or "")
    return "Yahoo error" in err or "Yahoo status_code = 404" in err


@router.get("/ticker-exists")
def ticker_exists(ticker: str = "", market: str = Depends(market_param),
                  _quota: Optional[dict] = Depends(_anon_quote_limit)):
    """티커가 실제 시장에 존재하는지 확인. 로그인 불필요 — 포트폴리오 최적화처럼
    비로그인에서도 종목을 입력받는 화면이 저장 전에 검증할 수 있어야 한다.

    ① 상장 목록(ticker_universe, DB) 조회 — 몇 ms, 대부분의 US 종목을 커버.
    ② 목록에 없으면 yfinance 로 최종 확인 — 목록 동기화 지연·ETF 등 예외 대응.
    결과는 1시간 캐시한다 — 오탈자를 여러 번 시도해도 같은 티커에 yfinance 를
    반복 호출하지 않는다.

    비로그인은 IP 한도를 지난다 (`anon_quota`, ISSUES D-3) — ②가 공급원을 부른다.
    """
    from backend.services.markets import universe_lookup
    from backend.services.market_data import _cached

    sym = ticker.upper().strip()
    if not sym:
        return {"ticker": sym, "exists": False, "name": None}

    if market == "KR":
        # 한국은 KRX 상장목록에서 바로 확인한다. 코드만 입력해도(005930)
        # 접미사를 붙여 준다 — 사용자가 '.KS' 를 알 이유가 없다.
        # `lookup` 은 메모리에 둔 코드 색인이다 — 2,600행을 매번 훑지 않는다 (Q-14).
        from backend.services.korea_universe import lookup as _kr_lookup
        row = _kr_lookup(sym)
        if row is not None:
            return {"ticker": row["ticker"], "exists": True, "name": row.get("name", "")}
        # 코드가 아니면 **정확한** 종목명으로 (삼성전자). 같은 이름이 둘 이상이면 고르지
        # 않고 `ambiguous` 로 그 수를 알린다 (_kr_tickers_by_exact_name).
        named = _kr_tickers_by_exact_name(ticker)
        if len(named) == 1:
            row = _kr_lookup(named[0])
            if row is not None:
                return {"ticker": row["ticker"], "exists": True, "name": row.get("name", "")}
        if len(named) > 1:
            return {"ticker": sym, "exists": False, "name": None, "ambiguous": len(named)}
        _kr_listing_or_503(ticker)
        return {"ticker": sym, "exists": False, "name": None}

    known = universe_lookup(sym, market)
    if known is not None:
        return {"ticker": sym, "exists": True, "name": known.get("name", "")}

    from backend.services.price_source import fmp_symbol
    fsym = fmp_symbol(sym)

    def _check_fmp():
        """FMP quote 로 확인. 없는 심볼이면 빈 응답 → False.

        조회 자체가 실패하면 None — 캐시에 남지 않고(_cached 는 None 을 다시
        계산한다) 이번 응답은 503 으로 닫힌다 (§2.3: 확인 불가는 통과도 '없음' 도 아니다).
        """
        from backend.services import fmp
        try:
            return fmp.quote(fsym) is not None
        except fmp.FMPError as e:
            logger.warning(f"[ticker-exists] {sym} FMP 확인 실패: {e}")
            return None

    def _check_yfinance():
        """yfinance 로 확인. 행이 있으면 True. 빈 응답은 **야후가 '그런 심볼 없음' 이라고 답했을
        때만** False (`_yf_says_missing`), 그 밖의 빈 응답·예외는 None(확인 불가) — FMP 와 같다.

        yfinance 1.x 는 네트워크가 끊겨도 예외 대신 빈 프레임을 준다 (2026-11-30 검토 실측:
        프록시를 막으면 AAPL 이 빈 프레임). 예전에는 그 빈 프레임을 '없는 종목' 으로 1시간
        캐시했다 — 장애 한 번에 있는 종목이 한 시간 동안 없는 종목이었다."""
        try:
            import yfinance as yf
            from backend.db.market_cache import _yf_sem
            t = yf.Ticker(sym)
            with _yf_sem:
                hist = t.history(period="5d")
        except Exception as e:
            logger.warning(f"[ticker-exists] {sym} yfinance 확인 실패: {type(e).__name__}: {e}")
            return None
        if hist is not None and not hist.empty:
            return True
        if _yf_says_missing(t):
            return False
        logger.warning("[ticker-exists] %s yfinance 가 빈 응답인데 야후의 '없음' 답이 아니다 "
                       "(네트워크·레이트리밋일 수 있다) — 확인 불가로 둔다", sym)
        return None

    # 확인 불가는 '없음' 이 아니다 (§2.3) — 503 으로 닫고, 같은 심볼을 짧게 쉰다(공급원을 두드리지
    # 않게). 그 실패는 1시간 캐시에 남지 않는다 (`_cached` 는 None 을 저장값으로 쓰지 않는다).
    from backend.services.market_data import _cache_get, _cache_put
    fail_key = f"ticker_exists_fail::{sym}"
    unavailable = HTTPException(status_code=503,
                                detail=f"{_ticker_label(sym)} 종목을 지금 확인하지 못했습니다 — 잠시 뒤 다시 시도해 주세요")
    if _cache_get(fail_key, _EXISTS_FAIL_TTL) is not None:
        raise unavailable
    exists = _cached(f"ticker_exists::{sym}", 3600,
                     _check_fmp if fsym is not None else _check_yfinance)
    if exists is None:
        _cache_put(fail_key, True)
        raise unavailable
    return {"ticker": sym, "exists": bool(exists), "name": None}


@router.get("/ticker-price")
def get_ticker_price(ticker: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """티커 현재가 조회 — 거래 입력 폼의 가격 자동 채움용.

    **속도가 핵심인 경로다.** 사용자가 티커를 입력하고 값이 채워질 때까지
    기다리는 화면이라, 예전에는 없는 심볼에 17초까지 걸렸다. 원인은 yfinance 를
    순차로 최대 네 번 부른 것이었다(폴링 → 종가 백필 → 단일조회 → fast_info).

    지금은 이렇게 줄였다.
      ① 상장 목록(11,000여 종목)에서 심볼 존재 여부를 먼저 본다 — 없으면 즉시
         404. 타이핑 중간값처럼 존재하지 않는 심볼을 yfinance 에 물어보느라
         수 초를 쓰지 않는다.
      ② 확정 종가 백필을 건너뛴다 — 여기서 필요한 건 현재가 하나뿐이고,
         일별 종가는 스케줄러가 채운다.
      ③ 마지막 수단인 단일 조회도 fast_info 를 부르지 않는다 — 이름은 이미
         상장 목록에 있다.

    **404 와 503 을 가른다.** 404 는 '상장 목록에 없는 종목'(또는 같은 이름이 여럿)뿐이다.
    목록에 **있는데** 시세만 못 받았으면 503 이다 — 화면(거래 바)은 404 에 종목을 놓고
    503 에는 종목을 그대로 둔다 (`lib/portfolioInput.priceLookupFailure`). 예전에는 둘 다
    404 라 출처가 잠깐 흔들리면 있는 종목이 '없는 종목' 이 됐다.
    문장의 종목은 한국이면 이름이다 (`_ticker_label`, 없으면 상장 목록의 이름).
    """
    from backend.services.live_quotes import get_quote, DEFAULT_MAX_AGE
    from backend.services.markets import universe_lookup, get_market, market_of_ticker

    sym = ticker.upper().strip()
    if not sym:
        raise HTTPException(status_code=400, detail="티커를 입력하세요")
    # 통화는 시장이 정한다. 한국 종목에 USD 를 붙이면 25만원짜리 주식이
    # 25만 달러로 읽힌다.
    currency = get_market(market).currency

    # ① 상장 목록 조회 (DB, 약 1ms). 목록에 없으면 여기서 끝낸다 —
    #    타이핑 중간값 같은 없는 심볼을 yfinance 에 물어보면 수 초가 그냥 날아간다.
    known = universe_lookup(sym, market)
    if known is None and market == "KR":
        # 이름을 다 친 경우 (입력칸 예시가 '삼성전자' 다). **정확히 같은 이름**이 한 종목일
        # 때만 — 비슷한 후보를 조용히 고르지 않는다 (_kr_tickers_by_exact_name).
        named = _kr_tickers_by_exact_name(ticker)
        if len(named) > 1:
            raise HTTPException(status_code=404, detail=(
                f"{josa(_quoted(ticker.strip()), '과와')} 같은 이름의 종목이 {len(named)}개 있습니다. "
                f"목록에서 골라 주세요."))
        if named:
            known = universe_lookup(named[0], market)
        if known is None:
            _kr_listing_or_503(ticker)
    elif known is None:
        # 목록 조회 실패·빈 목록은 503 — '목록이 있고 그 심볼이 없다' 일 때만 404 (_us_listing_recheck)
        known = _us_listing_recheck(sym)
    if known is None:
        raise HTTPException(status_code=404, detail=f"'{ticker.strip()}' 종목을 찾을 수 없습니다")
    # 사용자가 '005930' 만 입력했어도 시세 조회에는 정식 심볼('005930.KS')이 필요하다.
    sym = known.get("ticker") or sym

    try:
        # interval="5m": 화면에 값 하나 채우는 용도라 1분봉까지 받을 이유가 없다.
        q = get_quote(sym, max_age=DEFAULT_MAX_AGE, backfill=False, interval="5m")
    except Exception as e:
        logger.warning(f"[ticker-price] {sym} 조회 오류: {e}")
        q = None

    if q and q.get("price"):
        return {
            "ticker":        sym,
            "price":         round(float(q["price"]), 4),
            "name":          (known or {}).get("name", ""),
            "currency":      currency,
            "change_pct":    q.get("change_1d_pct"),
            "volume":        q.get("volume"),
            "as_of_session": q.get("session"),
            "age_sec":       round(float(q.get("age_sec") or 0), 1),
        }

    # 상장은 돼 있는데 시세만 못 받은 경우 — 마지막으로 직접 조회한다. 여기서부터의 실패는
    # 전부 '있는 종목인데 지금 시세를 못 받음' 이라 503 이다 (위 docstring).
    _lbl = _ticker_label(sym)
    if _lbl == sym and market_of_ticker(sym) == "KR" and str(known.get("name") or "").strip():
        _lbl = str(known["name"]).strip()          # 이름 사전이 비었으면 상장 목록의 이름
    no_quote = f"{_lbl} 시세를 지금 받아오지 못했습니다 — 잠시 뒤 다시 시도해 주세요"
    from backend.services.price_source import fmp_symbol
    fsym = fmp_symbol(sym)
    if fsym is not None:
        from backend.services import fmp
        try:
            fq = fmp.quote(fsym)
        except fmp.FMPError as e:
            raise hidden_http_error(logger, f"현재가 직접 조회 ({sym}, {market}, FMP)", e, status_code=503,
                                    message=no_quote)
        try:
            px = float((fq or {}).get("price"))
        except (TypeError, ValueError):
            px = None
        if px is None or not (px > 0):
            logger.warning("[ticker-price] %s 상장 종목인데 FMP 시세가 비었다 — 503", sym)
            raise HTTPException(status_code=503, detail=no_quote)
        return {
            "ticker":   sym,
            "price":    round(px, 4),
            "name":     known.get("name", ""),
            "currency": currency,
        }
    try:
        import yfinance as yf
        hist = yf.Ticker(sym).history(period="5d")
        if hist.empty:
            logger.warning("[ticker-price] %s 상장 종목인데 yfinance 5일 시세가 비었다 — 503", sym)
            raise HTTPException(status_code=503, detail=no_quote)
        return {
            "ticker":   sym,
            "price":    round(float(hist["Close"].iloc[-1]), 4),
            "name":     known.get("name", ""),
            "currency": currency,
        }
    except HTTPException:
        raise
    except Exception as e:
        # 라이브러리 예외 문구는 로그로만 (routers/_errors.py). 있는 종목의 시세 실패라 503.
        raise hidden_http_error(logger, f"현재가 직접 조회 ({sym}, {market})", e, status_code=503,
                                message=no_quote)


@router.get("/close-on")
def get_close_on(ticker: str, date: str, _auth: dict = Depends(current_user),
                 market: str = Depends(market_param)):
    """그 날의 종가 — 거래 입력(등록 마법사·추가 매수/매도)의 단가 자동 채움용.

    응답 {ticker, date_requested, date_used, close, currency, settled, source[, session][, gap]}.
      · 확정 전 오늘 → 실시간가 (source='live', settled=False, session=pre|open|post) — 화면 '현재가 (장중)'
      · 휴장일 → 그 앞 마지막 종가 (date_used ≠ date_requested, gap='holiday') — 화면 '11/28 종가'
      · 개장일인데 출처에 그날 봉이 없다 → 마지막 확정 세션이면 DB 확정 종가, 아니면 앞 종가
        (gap='source_missing' — 휴장일이 아니다)
      · 못 받음 → 503 (확인 불가) / 404 (그 날 앞 2주 안에 종가 없음). 0 이나 지어낸 값은 없다 (§2.3)
    규칙은 `services/close_on.py`. 화면은 실패하면 칸을 비워 두고 짧게 말한다.
    """
    from backend.services.close_on import close_on, CloseOnError
    from backend.services.markets import universe_lookup, market_of_ticker

    sym = (ticker or "").upper().strip()
    if not sym:
        raise HTTPException(status_code=400, detail="티커를 입력하세요")
    try:
        day = _date.fromisoformat((date or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="거래일은 YYYY-MM-DD 형식이어야 합니다")
    # '005930' 처럼 접미사 없이 와도 정식 심볼로 (상장 목록, DB 1ms). 목록에 없으면 받은 그대로 —
    # 종목 확인은 /ticker-price 의 몫이고, 여기서는 출처가 답을 정한다.
    try:
        known = universe_lookup(sym, market)
    except Exception as e:
        logger.warning("[close-on] %s 상장 목록 조회 실패 — 받은 심볼 그대로: %s", sym, e)
        known = None
    sym = (known or {}).get("ticker") or sym
    label = _ticker_label(sym)
    if label == sym and market_of_ticker(sym) == "KR" and str((known or {}).get("name") or "").strip():
        label = str(known["name"]).strip()
    try:
        return close_on(sym, day, label=label)
    except CloseOnError as e:
        raise HTTPException(status_code=e.status, detail=e.message)
    except Exception as e:
        # 출처 라이브러리의 문장은 로그로만 (routers/_errors.py)
        raise hidden_http_error(logger, f"그날 종가 ({sym}, {day}, {market})", e, status_code=503,
                                message=f"{label} 종가를 지금 받아오지 못했습니다 — 단가를 직접 입력해 주세요")


@router.post("/auto-sector")
def auto_sector(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """보유 종목 중 sector='Other'인 종목의 섹터를 yfinance로 자동 분류."""
    uid      = _auth["uid"]
    holdings = get_holdings(uid, market=market)
    updated  = []
    for ticker, info in holdings.items():
        current_sector = info.get("sector", "Other")
        if current_sector and current_sector != "Other":
            continue
        sector = _fetch_sector(ticker)
        if sector and sector != "Other":
            # 섹터만 UPDATE — save_holding 으로 스냅샷을 되쓰면, yfinance 응답을
            # 기다리는 수 초 사이에 사용자가 체결한 매매가 되돌아간다.
            if update_holding_sector(ticker, sector, uid, market=market):
                _book_forget(uid, market)
                updated.append({"ticker": ticker, "sector": sector})
    return {"updated": updated, "count": len(updated)}


# ── 분석 데이터 ─────────────────────────────────────────────────────────────────
#
# 현금이 없어진 뒤(운영자 결정 2026-12-03) 세 엔드포인트가 **보유 종목 기준**으로 같은 장부를 쓴다
# (`holdings_returns.build_book`): 같은 가격 프레임(`_ledger_frame`), 같은 원장 재생, 같은 r_t.
#   /metrics         보유 평가액 · 보유 종목 수익 · 1D/1W/1M · 베타 · 변동성 · 실현 손익
#   /equity-curve    일별 평가손익률 곡선 + 거래 표식
#   /period-returns  기간별(1w·1m·3m·6m) 보유 종목 수익률 + 비교 지수


def _traded_tickers(trade_log: list) -> list:
    """원장에 나온 종목 (매도 완료 포함) — 가격 프레임에 넣어야 과거 날짜를 평가한다."""
    return sorted({str(tr.get("ticker", "")).upper() for tr in (trade_log or [])}
                  - {"", "CASH"})


def _priced_frame(holdings: dict, trade_log: list, market: str,
                  extended_out: "dict | None" = None) -> pd.DataFrame:
    """`_ledger_frame` 의 앞 절반 — 일봉(DB) + 실시간가·확정 종가 주입. 체결가로 바꾸기 전이다.
    장부 캐시의 **가격 지문**이 이 프레임이다 (`_shared_book`)."""
    return _portfolio_close_df(holdings, period=_period_covering_first_trade(trade_log), ttl=300,
                               extra_tickers=_traded_tickers(trade_log), market=market,
                               extended_out=extended_out)


def _ledger_frame(holdings: dict, trade_log: list, market: str,
                  extended_out: "dict | None" = None,
                  basis_out: "dict | None" = None,
                  priced: "pd.DataFrame | None" = None,
                  reasons_out: "dict | None" = None) -> pd.DataFrame:
    """장부용 종가 프레임 — 첫 거래까지 덮는 기간, 보유·매도 종목 + 기준·비교 지수, 실시간가 주입.
    세 엔드포인트가 같은 인자로 부른다 (두 번째부터는 메모리 캐시).

    종목 열은 **체결가 단위**로 바꾼다 (`holdings_returns` docstring '가격 단위', 2026-12-04) — 거래
    단가·그날 종가 입력·실시간가·가격 지수와 같은 단위. 지수 열과 마지막 행(오늘 점)은 그대로다.
    `basis_out` 에 `{price_basis, adjusted_tickers}` 를 적는다 — 응답이 그대로 싣는다:
      price_basis  'traded' 전부 체결가 · 'mixed' 일부 종목은 수정 종가(배당 반영) · 'adjusted' 전부 수정 종가
      adjusted_tickers  체결가 이력을 못 써 수정 종가로 잰 종목 (출처 실패·분할 반영 어긋남)
    `priced` — 같은 원장으로 방금 만든 `_priced_frame` (지문을 잰 바로 그 프레임). 주면 다시 받지 않는다
    (그때 `extended_out` 은 호출자가 이미 채웠다).
    `reasons_out` — {수정 종가로 남은 종목: 이유} (`holdings_returns.TRADED_FALLBACK_REASONS`). 응답에는
    싣지 않는다 — 장부 캐시가 일시 실패('unavailable')만 짧게 두려고 읽는다.
    """
    df = priced if priced is not None else _priced_frame(holdings, trade_log, market,
                                                         extended_out=extended_out)
    df, basis = _traded_basis(df, holdings, trade_log, reasons_out=reasons_out)
    if basis_out is not None:
        basis_out.update(basis)
    return df


_basis_warned: dict[str, float] = {}
_BASIS_WARN_EVERY = 600


def _traded_basis(df: pd.DataFrame, holdings: dict, trade_log: list,
                  reasons_out: "dict | None" = None) -> "tuple[pd.DataFrame, dict]":
    """`_ledger_frame` 의 종목 열을 체결가로 (`holdings_returns.to_traded_prices`). 못 바꾼 종목은 수정
    종가로 남기고 로그와 응답 표지로 알린다 (§2.3) — 같은 종목 묶음의 경고는 10분에 한 번."""
    from backend.services.market_data import traded_close_eligible
    basis = {"price_basis": "traded", "adjusted_tickers": []}
    if df is None or df.empty:
        return df, basis
    cands = [t for t in sorted(set(holdings or {}) | set(_traded_tickers(trade_log)))
             if t in df.columns and traded_close_eligible(t)]
    if not cands:
        return df, basis
    try:
        raw = unadjusted_closes(cands)
    except Exception:
        logger.warning("체결가 종가 이력 조회가 예외 — 장부를 수정 종가로 잰다 (%s)", cands, exc_info=True)
        raw = {t: None for t in cands}
    df, fallback = holdings_returns.to_traded_prices(df, raw, cands)
    if reasons_out is not None:
        reasons_out.update(fallback or {})
    if fallback:
        basis = {"price_basis": "adjusted" if len(fallback) >= len(cands) else "mixed",
                 "adjusted_tickers": sorted(fallback)}
        import time as _time
        key = ",".join(f"{t}:{r}" for t, r in sorted(fallback.items()))
        now = _time.time()
        if now - _basis_warned.get(key, 0.0) >= _BASIS_WARN_EVERY:
            if len(_basis_warned) > 1000:
                _basis_warned.clear()
            _basis_warned[key] = now
            logger.warning("보유 종목 장부: 체결가 이력을 못 써 수정 종가(배당 반영)로 잰 종목 %s — "
                           "응답 price_basis=%s", fallback, basis["price_basis"])
    return df, basis


def _book_benchmarks(market: str) -> list:
    from backend.services.markets import benchmark_for, period_benchmarks_for
    return list(dict.fromkeys([benchmark_for(market)]
                              + [b["symbol"] for b in period_benchmarks_for(market)]))


def _book(close_df: pd.DataFrame, trade_log: list, market: str):
    return holdings_returns.build_book(trade_log, close_df, market, benchmarks=_book_benchmarks(market))


def _book_resumed(close_df: pd.DataFrame, trade_log: list, market: str, prefix=None):
    """`_book` 과 같은 장부 + 이 입력의 체크포인트 (`holdings_returns.resume_book`). `prefix` 는 **같은
    사용자·같은 시장** 항목의 것만 넘긴다 (`_shared_book`). 맞지 않으면 resume_book 이 처음부터 재생한다."""
    return holdings_returns.resume_book(prefix, trade_log, close_df, market,
                                        benchmarks=_book_benchmarks(market))


# ── 장부 공유 (2026-12-04 성능 · 2026-12-08 입력 지문) ───────────────────────────
#
# 포트폴리오 화면은 /metrics · /equity-curve · /period-returns · /holdings-detail 을 **동시에** 부르고,
# /metrics · /holdings-detail 은 60초마다 다시 부른다. 넷은 같은 원장·같은 프레임을 쓴다 (위 '분석 데이터').
# 예전에는 엔드포인트마다 분할 환산 → 프레임(일봉 DB 읽기 · 실시간가 · 체결가 5년치) → 장부를 따로 만들었다.
#
# 장부는 (사용자, 시장) 마다 하나를 두고, **입력이 같으면** 다시 쓴다:
#   · 사용자 전용 프로세스 메모리다 — 공용 캐시(`shared_cache`·`common_cache`)에 넣지 않는다 (§2.2·§3).
#     키에 uid 와 시장이 있다 (§2.1).
#   · 원장 지문 — 보유 캐시 + 거래 기록 **전부**(id·날짜·수량·단가·유형·메모 …)의 해시. 요청마다 DB 에서
#     읽은 원본으로 잰다 — 다른 인스턴스에서 거래를 고쳐도 다음 읽기가 새 지문이라 옛 장부를 내지 않는다.
#     이 인스턴스의 쓰기는 `_book_forget` 이 바로 비운다(메모리 정리).
#   · 가격 지문 — 장부에 들어가는 가격 프레임 그대로(`_priced_frame`: 일봉 DB + 실시간가·확정 종가 주입,
#     티커별 값과 날짜 칸)의 해시 + 시간외 칸 + 세션 자르기(`_trim_to_session`)가 남기는 행 수. 시세가
#     그대로면(장외·주말·휴장, 장중이라도 값이 안 바뀐 분) 장부를 다시 쓰고, 한 칸이라도 바뀌면 새로 만든다.
#     예전 키는 '분' 이라 60초 폴링마다 사실상 매번 새로 만들었다 (운영 p95 5초대, 2026-12-08 점검).
#     프레임을 다시 받는 값은 싸다 — 일봉은 메모리 캐시(300초), 실시간가는 공용 60초 캐시다. 비싼 것(분할
#     환산 · 체결가 5년치 · 원장 재생)을 건너뛴다.
#     **효과는 장외·주말·휴장에 있다.** 보유 종목의 실시간가가 움직이는 시간(미국 04:00–20:00 ET · 한국
#     08:30–18:00 KST, §2.7)에는 거의 매 폴링마다 값이 바뀌어 프레임은 다시 만든다 — 장부(원장 재생)는
#     처음부터가 아니라 **증분 재생**한다 (아래).
#   · 증분 재생 (2026-12-08) — 항목은 장부와 함께 체크포인트(`holdings_returns.BookPrefix`, 마지막 세션 행
#     바로 앞 행까지 재생한 상태)를 들고 있다. 같은 원장 지문·다른 가격 지문이면(장중 틱 · 장 열림·확정 경계)
#     프레임을 새로 만들고 `holdings_returns.resume_book` 으로 그 뒤 행만 재생한다. 체크포인트가 맞는지는
#     resume_book 이 **루프 입력 앞부분의 내용 지문**(분할 환산 뒤 일정 · 체결가 변환·스핀오프 ÷f 뒤 가격 ·
#     세션 인덱스)으로 다시 잰다 — 과거 거래·과거 가격(배당·분할 교체 · 체결가 이력)·분할·스핀오프가 바뀌면
#     처음부터 재생한다. 원장 지문이 다르면(다른 인스턴스의 쓰기 포함) 체크포인트를 아예 넘기지 않고,
#     `_book_forget` 은 항목째(체크포인트 포함) 버린다. 체크포인트는 그 (사용자, 시장) 항목 안에만 있다.
#     체크포인트의 수명은 장부 재사용 수명과 따로다(`_BOOK_PREFIX_MAX_AGE`) — 내용 지문으로 다시 재므로 오래돼도
#     틀린 값을 내지 않는다. 60초짜리 일시 실패 장부는 폴링(60초)마다 만료돼 매 틱 처음부터 재생했다(리뷰 재현).
#     그래도 항목이 남는 기한은 보통 장부 수명을 넘지 않는다 (아래 '수명 상한' 의 정리 주기 그대로).
#   · 수명 상한 — 지문이 같아도 `_BOOK_MAX_AGE` 를 넘기지 않는다. 지문 밖의 입력(분할 이력 12시간 캐시 ·
#     체결가 이력)이 바뀌어도 그 안에 따라온다. 입력 일부가 **일시적으로** 실패한 장부(체결가 이력 출처
#     실패 · 분할 이력 모름 · 빈 프레임 · 환산 뒤 프레임 재구성)는 예전처럼 `_BOOK_DEGRADED_MAX_AGE`(60초)만 —
#     출처가 살아나면 곧 따라간다 (§2.3). 출처가 살아도 안 바뀌는 대체(분할 반영 어긋남 · 겹치는 날 없음 ·
#     이력 없음)는 보통 수명이다 — 짧게 두면 그 사용자는 폴링마다 다시 만들 뿐 값은 같다.
#   · 크기 상한 — 개수 `_BOOK_MAX_ENTRIES` 와 어림 바이트 `_BOOK_MAX_BYTES`. 넘으면 가장 오래 안 쓴 사용자부터
#     버린다 (LRU). 실측(tracemalloc, 5년·10종목 장부 ≈ 4.5MB, 30종목 ≈ 12MB — 일별 종목 튜플·dict 가
#     대부분)이라 개수만 세면 최악 수 GB 다. 만료된 것은 넣을 때와 (60초에 한 번) 읽을 때 치운다 — 조용한
#     인스턴스에 탈퇴자 장부가 오래 남지 않게.
#   · 같은 사용자·시장을 동시에 물으면 하나만 만들고 나머지는 기다린다 (사용자·시장별 락, 보통의 single-flight).
#     기다린 요청은 자기가 도착한 뒤 **들어온** 장부를 받는다 — 그 빌드가 가격을 읽은 것은 도착 조금 전일 수
#     있다(빌드 시간만큼, 몇 초). 원장은 지문으로 늘 맞춘다. 가격을 재 본 요청은 같은 가격 지문만 받는다.
# 값은 엔드포인트가 따로 만들던 것과 같다 — 같은 함수에 같은 입력이다. 읽기 전용으로만 쓴다.

_BOOK_MAX_AGE = 600
_BOOK_DEGRADED_MAX_AGE = 60
# 체크포인트를 든 항목을 남기는 기한 — 장부 재사용 수명(`max_age`)이 더 짧아도 이만큼은 체크포인트를 이어 쓴다.
# 보통 장부 수명과 같게 둔다: 탈퇴자 장부가 메모리에 남는 최대 기한이 그대로다.
_BOOK_PREFIX_MAX_AGE = _BOOK_MAX_AGE
_BOOK_MAX_ENTRIES = 256
# 어림 바이트 상한 (`_book_entry_bytes`). 인스턴스 메모리 2GB 중 실사용 약 600MB(2026-12-08 점검) ·
# 프로세스 2개를 전제로 프로세스당 160MB — 5년·10종목 장부면 약 35명, 1년·5종목이면 수백 명이 남는다.
# 폴링으로 재사용되는 것은 지금 화면을 열어 둔 사용자뿐이라 그 이상은 이득이 없다.
_BOOK_MAX_BYTES = 160 * 1024 * 1024
_BOOK_BYTES_PER_CELL = 320        # 장부 하루 × (프레임 열+1) 당 실측 약 260~280 바이트 → 넉넉히
_BOOK_PREFIX_BYTES_PER_DAY = 72   # 체크포인트의 튜플 칸 (배열 9개 × 8바이트) — 안의 객체는 장부와 같이 쓴다
_BOOK_SWEEP_EVERY = 60            # 읽기 경로의 만료 정리 간격 (초)
_book_cache: "OrderedDict[tuple, _BookEntry]" = OrderedDict()   # (uid, market) → _BookEntry (LRU 순)
_book_bytes = 0                   # _book_cache 의 nbytes 합
_book_last_sweep = 0.0
_book_locks: dict = {}            # (uid, market) → Lock
_book_guard = threading.Lock()
_book_gen = 0                     # 장부를 넣을 때마다 +1 (시계가 아니라 순번 — Windows 시계는 15ms 단위다)


@dataclass
class _SharedBook:
    """한 원장의 장부 묶음 — 엔드포인트들이 **읽기만** 한다."""
    holdings: dict                 # 지금 단위 보유 (`splits.view`)
    trades: "list | None"          # 지금 단위 거래 (환산된 사본)
    split_unavailable: list
    close_df: "pd.DataFrame | None" = None
    book: object = None            # 프레임이 비면 None — 호출자가 예전처럼 직접 만든다
    basis: dict = field(default_factory=dict)
    extended: dict = field(default_factory=dict)
    _names: "dict | None" = None
    _names_lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def is_empty(self) -> bool:
        return not self.holdings and not self.trades

    def names(self, market: str) -> dict:
        """장부에 나온 종목(거래 표식 · 곡선 보유)의 이름 — /equity-curve 와 /period-returns 가 같은 목록을
        묻는다. 한 번만 찾는다."""
        with self._names_lock:
            if self._names is None:
                from backend.services.markets import name_map_for
                tickers = sorted({m["ticker"] for m in self.book.trades}
                                 | set(holdings_returns.curve_tickers(self.book)))
                self._names = name_map_for(tickers, market) if tickers else {}
            return self._names

    def spinoffs_applied(self) -> dict:
        """원가 배분을 받은 스핀오프 {티커: [{date, factor}]} — 보유 표의 '스핀오프 반영' 표시
        (`splits.LedgerView.spinoffs_applied` 와 같은 함수)."""
        return _splits.spinoffs_applied(self.trades)


@dataclass
class _BookEntry:
    ledger_fp: str
    price_fp: "str | None"         # None = 빈 원장 (프레임을 만들지 않았다)
    sb: _SharedBook
    built_at: float
    max_age: float
    gen: int = 0                   # 넣은 순번 (`_book_gen`) — 기다린 요청이 '내가 도착한 뒤 들어온 것' 을 가린다
    nbytes: int = 0                # 어림 크기 (`_book_entry_bytes`)
    prefix: object = None          # 증분 재생 체크포인트 (`holdings_returns.BookPrefix`) — 이 사용자·시장 것만


def _book_entry_bytes(sb: "_SharedBook") -> int:
    """장부 묶음의 어림 크기 — 프레임(numpy) + 장부의 일별 파이썬 객체(날짜 × (종목+1) 칸).
    정확한 값이 아니라 상한을 거는 잣대다 (실측은 위 '크기 상한'). 항목의 증분 재생 체크포인트는 일별 값·
    표식을 장부와 **같은 객체**로 가리키고 튜플 칸(하루 9개 × 8바이트)만 더 쓴다 — 그만큼(`_BOOK_PREFIX_BYTES_PER_DAY`)
    을 날짜 수에 곱해 더한다."""
    n = 0
    df = sb.close_df
    if df is not None:
        try:
            n += int(df.memory_usage(index=True, deep=False).sum())
        except Exception:
            n += len(df) * (len(df.columns) + 1) * 8
    book = sb.book
    if book is not None:
        width = len(df.columns) if df is not None else 1
        days = len(getattr(book, "dates", []) or [])
        n += days * ((width + 1) * _BOOK_BYTES_PER_CELL + _BOOK_PREFIX_BYTES_PER_DAY)
    n += 1024 * (1 + len(sb.trades or []) + len(sb.holdings or {}))   # 원장 사본 · 보유 dict
    return n


def _ledger_fingerprint(holdings: dict, trade_log: list) -> str:
    import hashlib
    import json as _json
    payload = _json.dumps([sorted((str(k), v) for k, v in (holdings or {}).items()), trade_log or []],
                          sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _price_fingerprint(df: "pd.DataFrame | None", extended: dict, market: str) -> str:
    """장부에 들어가는 가격의 지문 — `_priced_frame` 의 열·날짜·값 전부 + 시간외 칸 + 세션 자르기 결과.

    세션 자르기(`portfolio_calculator._trim_to_session` — 장부가 쓰는 같은 함수)는 시계를 본다: 같은
    프레임이라도 장이 열리면 오늘 행이 들어온다. 자르기는 앞에서부터 남기므로 남는 행 수가 결과를 정한다."""
    import hashlib
    from backend.services import portfolio_calculator as _pc
    h = hashlib.sha256()
    if df is None or df.empty:
        h.update(b"empty")
        return h.hexdigest()
    # `_trim_to_session` 은 캘린더 판정이 실패하면 스스로 프레임 전체를 돌려준다(예외를 밖으로 내지 않는다)
    # — 장부도 같은 결과를 보므로 그 행 수가 그대로 지문이다.
    kept = len(_pc._trim_to_session(df, market))
    h.update(repr((market, [str(c) for c in df.columns], sorted((extended or {}).items()), kept)).encode())
    h.update(pd.util.hash_pandas_object(df, index=True).to_numpy().tobytes())
    return h.hexdigest()


def _book_lock(uid: str, market: str) -> threading.Lock:
    with _book_guard:
        lk = _book_locks.get((uid, market))
        if lk is None:
            if len(_book_locks) > 4 * _BOOK_MAX_ENTRIES:
                # 쥐고 있지 않은 락만 버린다 — 쥔 락을 버리면 같은 키에 락이 둘이 된다.
                for k in [k for k, v in _book_locks.items() if not v.locked()]:
                    _book_locks.pop(k, None)
            lk = _book_locks[(uid, market)] = threading.Lock()
        return lk


def _book_pop_locked(key) -> None:
    """`_book_guard` 안에서만 — 항목 하나를 빼고 바이트 합을 맞춘다."""
    global _book_bytes
    e = _book_cache.pop(key, None)
    if e is not None:
        _book_bytes -= e.nbytes


def _book_entry_alive(e: _BookEntry, now: float) -> bool:
    """항목을 남길지 — 장부 재사용 수명(`max_age`) 또는, 체크포인트가 있으면 `_BOOK_PREFIX_MAX_AGE` 중 긴 쪽."""
    keep = max(e.max_age, _BOOK_PREFIX_MAX_AGE) if e.prefix is not None else e.max_age
    return now - e.built_at < keep


def _book_sweep_locked(now: float) -> None:
    """`_book_guard` 안에서만 — 남길 기한(`_book_entry_alive`)이 지난 항목을 전부 뺀다."""
    global _book_last_sweep
    _book_last_sweep = now
    for k in [k for k, e in _book_cache.items() if not _book_entry_alive(e, now)]:
        _book_pop_locked(k)


def _book_forget(uid: str, market: str) -> None:
    """그 사용자·시장의 장부를 버린다 (원장 쓰기 뒤)."""
    with _book_guard:
        _book_pop_locked((uid, market))


def _book_clear() -> None:
    """전부 버린다 (시험용 — 테스트마다 프레임 대역이 다르다)."""
    global _book_bytes, _book_last_sweep
    with _book_guard:
        _book_cache.clear()
        _book_bytes = 0
        _book_last_sweep = 0.0


def _book_peek(uid: str, market: str, ledger_fp: str, now: float) -> "_BookEntry | None":
    """같은 원장으로 만든, 수명 안의 장부 (없으면 None). 쓰면 LRU 앞으로. 만료 정리도 겸한다
    (`_BOOK_SWEEP_EVERY` 에 한 번 — 넣기가 없는 조용한 인스턴스에도 묵은 장부가 남지 않게)."""
    with _book_guard:
        if now - _book_last_sweep >= _BOOK_SWEEP_EVERY:
            _book_sweep_locked(now)
        e = _book_cache.get((uid, market))
        if e is None or e.ledger_fp != ledger_fp or now - e.built_at >= e.max_age:
            return None
        _book_cache.move_to_end((uid, market))
        return e


def _book_checkpoint(uid: str, market: str, ledger_fp: str, now: float):
    """같은 원장으로 만든 항목의 증분 재생 체크포인트 — 장부 재사용 수명이 지났어도 남길 기한 안이면 준다
    (위 '증분 재생'). 맞는지는 `holdings_returns.resume_book` 이 내용 지문으로 다시 잰다."""
    with _book_guard:
        e = _book_cache.get((uid, market))
        if e is None or e.ledger_fp != ledger_fp or not _book_entry_alive(e, now):
            return None
        return e.prefix


def _book_put(uid: str, market: str, entry: _BookEntry) -> None:
    global _book_gen, _book_bytes
    with _book_guard:
        _book_gen += 1
        entry.gen = _book_gen
        _book_sweep_locked(_time_mod.time())
        _book_pop_locked((uid, market))
        _book_cache[(uid, market)] = entry
        _book_bytes += entry.nbytes
        # 가장 오래 안 쓴 사용자부터 — 방금 넣은 것은 (혼자 상한을 넘어도) 남긴다.
        while len(_book_cache) > 1 and (len(_book_cache) > _BOOK_MAX_ENTRIES
                                        or _book_bytes > _BOOK_MAX_BYTES):
            _book_pop_locked(next(iter(_book_cache)))


def _shared_book(uid: str, market: str, holdings: dict, trade_log: list) -> _SharedBook:
    """(보유 캐시, 거래 기록) — DB 에서 방금 읽은 원본 — 으로 장부 묶음을 만들거나, 원장과 가격이 같은
    장부를 다시 준다 (위 '장부 공유')."""
    t0 = _time_mod.time()
    with _book_guard:
        gen0 = _book_gen                             # 이 요청이 도착한 시점의 순번
    ledger_fp = _ledger_fingerprint(holdings, trade_log)
    priced = None
    extended: dict = {}
    price_fp = None
    hit = _book_peek(uid, market, ledger_fp, t0)
    if hit is not None:
        if hit.price_fp is None:
            return hit.sb                            # 빈 원장 — 가격을 보지 않는다
        priced = _priced_frame(holdings, trade_log, market, extended_out=extended)
        price_fp = _price_fingerprint(priced, extended, market)
        if price_fp == hit.price_fp:
            return hit.sb
    with _book_lock(uid, market):
        e = _book_peek(uid, market, ledger_fp, _time_mod.time())
        if e is not None and (e.price_fp == price_fp if price_fp is not None else e.gen > gen0):
            # 기다리는 사이 다른 요청이 만들었다(같은 원장 — `_book_peek` 이 지문으로 가렸다). 가격을 재 본
            # 요청은 그 가격으로 만든 장부만 받는다. 재지 않은 요청(캐시가 비어 있던 첫 조회)은 자기가 도착한
            # 뒤에 **들어온** 장부를 받는다 — 그 빌드는 도착 전에 시작했을 수 있다(보통의 single-flight:
            # 화면이 네 엔드포인트를 동시에 부를 때 한 번만 만든다). 가격이 빌드 시간만큼 이를 수 있다.
            return e.sb
        # 같은 원장(지문)·같은 사용자·같은 시장 항목의 체크포인트만 넘긴다 — 맞는지는 resume_book 이 다시 잰다.
        # 장부 재사용 수명이 지난 항목(60초짜리 일시 실패 장부)의 것도 준다 (`_book_checkpoint`).
        prefix = _book_checkpoint(uid, market, ledger_fp, _time_mod.time())
        sb, price_fp, max_age, new_prefix = _build_shared_book(
            holdings, trade_log, market, priced=priced,
            extended=extended if priced is not None else None, prefix=prefix)
        _book_put(uid, market, _BookEntry(ledger_fp=ledger_fp, price_fp=price_fp, sb=sb,
                                          built_at=_time_mod.time(), max_age=max_age,
                                          nbytes=_book_entry_bytes(sb), prefix=new_prefix))
        return sb


def _frame_inputs(holdings, trade_log, market: str) -> tuple:
    """`_ledger_frame` 이 원장에서 읽는 것 전부 — 열(`_close_frame_tickers`), 기간, 체결가 후보 종목."""
    traded = _traded_tickers(trade_log)
    return (tuple(_close_frame_tickers(holdings, traded, market)),
            _period_covering_first_trade(trade_log),
            tuple(sorted(set(holdings or {}) | set(traded))))


def _build_shared_book(holdings: dict, trade_log: list, market: str,
                       priced: "pd.DataFrame | None" = None,
                       extended: "dict | None" = None,
                       prefix=None) -> "tuple[_SharedBook, str | None, float, object]":
    """분할 환산 · 장부 프레임 · 장부 → (장부 묶음, 가격 지문, 수명, 체크포인트). 그날 첫 조회의 느린 출처 호출 셋을
    **나란히** 돌린다:
      ① 분할 이력 (`splits.view` — 공용 캐시 12시간)
      ② 체결가 종가 5년치 (`unadjusted_closes` — 공용 캐시, 확정 세션마다 새 키)
      ③ 장부 프레임 (일봉 DB · 실시간가 주입 → ②를 읽어 체결가로)
    예전에는 ①→③(→②) 순서라 셋의 합만큼 기다렸다.

    ③을 ①과 나란히 돌릴 수 있는 이유: 프레임은 원장의 **종목 집합과 날짜**만 본다 (`_ledger_frame` —
    열 = 보유 ∪ 거래 종목 + 지수, 기간 = 첫 거래일). 분할 환산은 수량·단가만 바꾸고 날짜·종목은 그대로이며,
    `splits.view` 가 바로잡는 보유 종목도 거래 기록에 있는 종목이다 — 환산 전 원장으로 만든 프레임이
    환산 뒤 원장으로 만든 프레임과 같다. ②는 공용 캐시를 미리 채우기만 한다(③의 `_traded_basis` 가 같은
    키를 읽는다). 실패는 ③이 다시 받으며 원래 규칙대로 알린다 — 여기서는 경고만.

    `priced`·`extended` — 호출자가 지문을 재느라 방금 만든 ③의 앞 절반(`_priced_frame`)과 그 시간외 칸.
    주면 그 프레임으로 만든다 (지문과 장부가 같은 값을 본다). 가격 지문은 체결가로 바꾸기 **전** 프레임으로
    잰다 — 다음 요청도 같은 단계의 프레임과 비교한다.

    `prefix` — 같은 사용자·시장 항목의 증분 재생 체크포인트 (위 '증분 재생'). 장부는 그것으로 이어 가거나
    (입력 앞부분이 같을 때) 처음부터 재생하고, 어느 쪽이든 이 입력의 새 체크포인트를 돌려준다."""
    from concurrent.futures import ThreadPoolExecutor
    from backend.services.market_data import traded_close_eligible
    if not holdings and not trade_log:
        sv = _splits.view(holdings, market, trade_log=trade_log)
        sb = _SharedBook(holdings=sv.holdings, trades=sv.trades, split_unavailable=sv.unavailable)
        return sb, None, (_BOOK_DEGRADED_MAX_AGE if sv.unavailable else _BOOK_MAX_AGE), None
    traded = _traded_tickers(trade_log)
    raw_cands = [t for t in sorted(set(holdings or {}) | set(traded)) if traded_close_eligible(t)]

    def _warm_raw():
        try:
            unadjusted_closes(raw_cands)
        except Exception:
            logger.warning("체결가 종가 미리 받기 실패 — 장부 프레임이 다시 받는다 (%s)", raw_cands, exc_info=True)

    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="book")
    try:
        f_split = pool.submit(_splits.view, holdings, market, trade_log=trade_log)
        if raw_cands:
            pool.submit(_warm_raw)
        if priced is None:
            extended = {}
            priced = _priced_frame(holdings, trade_log, market, extended_out=extended)
        extended = dict(extended or {})
        price_fp = _price_fingerprint(priced, extended, market)
        basis: dict = {}
        reasons: dict = {}
        close_df = _ledger_frame(holdings, trade_log, market, basis_out=basis, priced=priced,
                                 reasons_out=reasons)
        sv = f_split.result()
    finally:
        pool.shutdown(wait=False)
    rebuilt = _frame_inputs(holdings, trade_log, market) != _frame_inputs(sv.holdings, sv.trades, market)
    if rebuilt:
        # 위 근거가 깨지는 원장(보유 캐시 키와 거래 종목이 어긋난 옛 계정 등)은 환산 뒤 원장으로 다시
        # 만든다 — 값은 언제나 예전(환산 → 프레임) 순서와 같아야 한다. 출처는 공용 캐시라 두 번째는 싸다.
        # 가격 지문은 환산 전 프레임의 것이라 이 장부를 다 덮지 못한다 — 수명을 짧게 둔다.
        logger.info("장부 프레임: 분할 환산 뒤 종목·기간이 달라 다시 만든다")
        extended, basis, reasons = {}, {}, {}
        close_df = _ledger_frame(sv.holdings, sv.trades, market, extended_out=extended, basis_out=basis,
                                 reasons_out=reasons)
    book, new_prefix = None, None
    if not close_df.empty:
        res = _book_resumed(close_df, sv.trades, market, prefix)
        book, new_prefix = res.book, res.prefix
    sb = _SharedBook(holdings=sv.holdings, trades=sv.trades, split_unavailable=sv.unavailable,
                     close_df=close_df, book=book, basis=basis, extended=extended)
    # 일시 실패만 짧게 (위 '장부 공유' 의 수명 상한). split_mismatch·no_overlap·empty 는 출처가 살아도
    # 그대로라 짧게 두면 폴링마다 같은 값을 다시 만들 뿐이다.
    degraded = (rebuilt or close_df.empty or bool(sv.unavailable)
                or any(r == "unavailable" for r in reasons.values()))
    return sb, price_fp, (_BOOK_DEGRADED_MAX_AGE if degraded else _BOOK_MAX_AGE), new_prefix


@router.get("/metrics")
def get_metrics(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """상단 지표 — 전부 **보유 종목 기준**이다 (현금 없음, 운영자 결정 2026-12-03).

    `holdings_value` 보유 평가액 · `total_return_pct` 보유 종목 수익(지금 평가손익률) ·
    `today_change_pct`·`perf_1w`·`perf_1m` 보유 종목 시간가중 수익률 · `portfolio_beta`·
    `volatility_pct` 보유 종목 일별 수익률로 잰 베타·연율 변동성 · `realized_*` 실현 손익.
    키 목록과 정의는 `portfolio_calculator.calculate_metrics`. 여기서 `price_basis`·`adjusted_tickers`
    (1W·1M·베타·변동성의 가격 단위, `_ledger_frame`)를 덧붙인다.

    `prices_can_move` — 보유 종목이나 그 시장 기준 지수 중 **지금 가격이 움직일 수 있는** 것이 있는가
    (`market_calendar.price_can_move`, 티커별 게이트 §2.7 — 미국 04:00–20:00 ET · 한국 08:30–18:00 KST
    평일 · 24시간 자산은 늘). 화면이 이것으로 주기 조회 간격을 고른다 (false 면 5분). AI 피드백의
    `metrics_snapshot` 도 화면의 /metrics 와 같아야 해서(그 계약의 시험이 있다) `portfolio_metrics` 가 붙인다 —
    프롬프트는 정해진 키만 읽으므로 이 값은 프롬프트에 들어가지 않는다.
    """
    return portfolio_metrics(_auth["uid"], market)


def _prices_can_move(holdings, market: str) -> bool:
    """`/metrics` 의 `prices_can_move` (위 docstring). 판정이 예외면 true — 화면이 예전처럼 60초로 조회한다
    (덜 묵는 쪽이다). 그 사실은 로그로 남긴다."""
    try:
        from backend.services.market_calendar import price_can_move
        from backend.services.markets import benchmark_for
        tickers = [t for t in (holdings or {}) if t and t != "CASH"] + [benchmark_for(market)]
        return any(price_can_move(t) for t in tickers)
    except Exception:
        logger.warning("가격 변동 가능 판정 실패 — prices_can_move=true 로 낸다 (화면은 60초 조회)",
                       exc_info=True)
        return True


def portfolio_metrics(uid: str, market: str) -> dict:
    """`/metrics` 의 본문 — 화면 상단 지표와 **같은 값**이 필요한 다른 경로(AI 피드백 프롬프트,
    `routers/macro.analyst_feedback_auto`)도 이것을 부른다. 장부는 `_shared_book` 으로 나눠 쓴다.

    가격 데이터가 없으면 HTTPException(400) — 호출자가 그 뜻을 정한다.
    """
    # 분할 전 거래는 지금 단위로 (운영자 결정 2026-12-04, `splits.view`) — 보유·원장 둘 다.
    # 장부는 /equity-curve · /period-returns · /holdings-detail 과 나눠 쓴다 (`_shared_book`).
    sb = _shared_book(uid, market, *get_ledger(uid, market=market))
    holdings, trade_log = sb.holdings, sb.trades
    if not holdings and not trade_log:
        # 보유가 없는 것은 **새 사용자의 정상 상태**다 (§2.3 마지막 항목) — 400 이 아니라
        # 200 + 빈 값 + `is_empty`. **값을 여기서 조립하지 않는다** — 계산기가 필드를 늘릴 때마다
        # 이 분기만 안 따라왔다. 빈 프레임을 넘기는 것이 요점이다 (가격 조회가 가장 비싸다).
        # `trade_log` 는 `[]` 다 — `None` 은 "호출자가 안 알려줬다" 라는 다른 뜻이다.
        metrics = calculate_metrics({}, pd.DataFrame(), live={}, market=market, trade_log=[])
        return {**metrics, "is_empty": True, "prices_can_move": _prices_can_move({}, market)}
    basis = dict(sb.basis)
    close_df = sb.close_df
    if close_df.empty:
        raise HTTPException(status_code=400, detail="가격 데이터 없음")
    book = sb.book

    # 1일 변동은 장부의 마지막 걸음이 아니라 종목별 '마지막 두 실제 관측치'로 다시 잰다 —
    # 같은 정의(r_t)를 희소 프레임·실시간가로 재므로 ffill 로 복제된 유령 행에 속지 않고,
    # 화면의 종목별 행과 합이 맞는다 (`price_series.portfolio_daily_change`).
    _1d_tickers = list(holdings)
    # 최근에 다 판 종목도 넣는다 — 1DAY 는 세션 하루의 시간가중 수익률이라 오늘 판 종목의 체결가
    # 대비 손익이 들어간다 (2026-11-30). 보유 목록에만 기대면 그 종목의 전일 종가가 없어 빠진다.
    from datetime import timedelta as _td
    from backend.services.price_series import _RECENT_TRADE_DAYS
    _recent_from = (_market_today(market) - _td(days=_RECENT_TRADE_DAYS)).isoformat()
    _1d_tickers += sorted({
        str(tr.get("ticker", "")).upper() for tr in (trade_log or [])
        if str(tr.get("type", "")).upper() in ("ADD", "BUY", "SOLD", "SELL")
        and str(tr.get("date", ""))[:10] >= _recent_from
    } - set(_1d_tickers) - {"", "CASH"})
    raw_df = (
        get_close_df(_1d_tickers, period="1mo", ttl=1800, include_market=False, fill=False)
        if _1d_tickers else pd.DataFrame()
    )
    # /holdings-detail 과 동일하게 얇은 종목을 보완한다. 빠뜨리면 그 종목만 변동액에서
    # 빠지고 분모에는 남아 1DAY 가 실제보다 작게 나온다.
    if _1d_tickers and not raw_df.empty:
        raw_df = _ensure_prev_close(raw_df, _1d_tickers)
    # 가격이 변할 수 있는지는 _get_live_prices 가 티커별로 판단한다 (market_calendar.price_can_move).
    live = _get_live_prices(_1d_tickers) if _1d_tickers else {}
    # trade_log 를 **그대로** 넘긴다 — None 과 [] 의 뜻이 다르다 (calculate_metrics).
    metrics = calculate_metrics(holdings, close_df, raw_df=raw_df, live=live, market=market,
                                trade_log=trade_log, book=book, curve_frame=True)
    if not metrics:
        # 계산기가 빈 dict 를 주는 경로는 없지만, 생기면 '가격 데이터 없음' 과 같은 원인이다.
        raise HTTPException(status_code=400, detail="가격 데이터 부족")
    # 1W·1M·베타·변동성(r_t)의 가격 단위 — `_ledger_frame` docstring. 1DAY 는 이 표지와 무관하다.
    metrics.update(basis)
    # 분할 이력을 몰라 환산 없이 계산한 종목 (§2.3 — '분할 없음' 으로 위장하지 않는다)
    metrics["split_unavailable"] = list(sb.split_unavailable)
    # 화면의 주기 조회 간격 (`get_metrics` docstring)
    metrics["prices_can_move"] = _prices_can_move(holdings, market)
    return metrics


@router.get("/equity-curve")
def get_equity_curve(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """보유 종목 평가손익률 곡선 (운영자 결정 2026-12-03).

    응답 `{points, trades, is_empty, as_of, session}`:
      · points  `[{date, return_pct, market_value, cost_basis, holdings}]` — 첫 거래 세션부터 오늘까지 일별.
                return_pct = (그날 보유 평가액 − 매입원가) ÷ 매입원가 × 100, 보유 0 이면 null.
                holdings = 그날 마감 보유 종목 `[[k, 평가액, 원가, 평가손익률 %|null], …]` 평가액 큰 순
                (툴팁, 2026-12-04 — `holdings_returns.curve_points`). k 는 `holding_tickers` 의 순번.
      · holding_tickers `[{ticker, name}]` — 점의 holdings 가 가리키는 종목 (한 번만 싣는다: 종목 수 ×
                일수만큼 이름을 되풀이하지 않게).
      · trades  `[{date, point_date, ticker, name, side, qty, price, amount, realized_pnl,
                realized_pct, registration, id}]` — 매도의 실현 손익은 평균단가 기준.
      · session 마지막 점의 가격 세션 ('pre'·'regular'·'post'·'closed') — 시간외 체결가면 화면이
                '시간외 가격' 으로 표시한다 (O-3, `last_point_session`).
      · price_basis · adjusted_tickers  평가 가격의 단위 (`_ledger_frame`) — 'traded' 면 전부 체결가.
      · split_unavailable  분할 이력을 몰라 환산 없이 계산한 종목 (`services/splits`)
      · spinoffs  `[{ticker, date, factor}]` 원가 배분한 스핀오프 (있을 때만 — `holdings_returns` docstring
                '스핀오프'). 스핀오프일 전 점은 실제 체결가로 평가했고 그날 원가가 × factor 로 줄었다.
    trades 의 qty·price·amount 는 사용자가 넣은 그대로(그날 단위)이고, 분할 전 거래는 지금 단위로
    환산해 계산한다 — `split_ratio`·`qty_adjusted`·`price_adjusted` (`holdings_returns._marker`).
    기준 지수 비교선은 없다 — 비교는 `/period-returns`.
    """
    uid = _auth["uid"]
    sb = _shared_book(uid, market, *get_ledger(uid, market=market))
    holdings, trade_log = sb.holdings, sb.trades
    if not holdings and not trade_log:
        # /metrics 와 같은 이유로 200 + 빈 값이다.
        return {"points": [], "trades": [], "holding_tickers": [], "is_empty": True, "as_of": None,
                "session": None}

    extended = sb.extended
    basis = sb.basis
    close_df = sb.close_df
    if sb.book is None:
        book = _book(close_df, trade_log, market)
        from backend.services.markets import name_map_for
        _tk = sorted({m["ticker"] for m in book.trades} | set(holdings_returns.curve_tickers(book)))
        names = name_map_for(_tk, market) if _tk else {}
    else:
        book = sb.book
        names = sb.names(market)

    held = holdings_returns.curve_tickers(book)
    points = holdings_returns.curve_points(book, holdings=True)
    session = _curve_session(points[-1]["date"], holdings, extended, market) if points else None
    out = {"points": points, "trades": holdings_returns.trade_markers(book, names),
           "holding_tickers": [{"ticker": t, "name": names.get(t, t)} for t in held],
           "is_empty": False, "as_of": book.as_of, "session": session, **basis,
           "split_unavailable": list(sb.split_unavailable)}
    if book.spinoffs:
        out["spinoffs"] = [{**s, "name": names.get(s["ticker"], s["ticker"])} for s in book.spinoffs]
    return out


def _curve_session(last_date: str, held, extended: "dict | None", market: str, now=None) -> str:
    """곡선 마지막 점의 가격 세션 (O-3, `portfolio_calculator.last_point_session`). 시간외 표시는
    **보유 중인 종목**의 그 날 칸에 시간외 체결이 실제로 들어갔을 때만 — 시계만 보면 정규장 종가에
    '시간외' 가 붙는다 (2026-11 검토). `extended` 는 `_inject_live(extended_out=)` 의 {종목: 날짜}."""
    held_ext = any((extended or {}).get(t) == last_date for t in held)
    return last_point_session(last_date, market, now, extended=held_ext)


@router.get("/period-returns")
def get_period_returns(
    interval: str = "1m",
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    """기간별 보유 종목 수익률 막대 + 같은 기간 비교 지수 (운영자 결정 2026-12-03).

    `interval` — 1w(월~금 달력 주) · 1m(달력 월) · 3m(분기) · 6m(반기).
    응답 `{interval, benchmarks, periods, is_empty, as_of}`:
      · benchmarks `[{symbol, label}]` — `markets.period_benchmarks_for` (US S&P 500·NASDAQ ·
                   KR 코스피·코스닥)
      · periods    `[{start, end, label, partial, portfolio_pct, benchmarks: {심볼: %}, tickers}]` — 첫 거래
                   세션이 든 기간부터 오늘이 든 기간까지. 라벨은 1w '11/03 주'(그 주 월요일) · 1m
                   '2026.10' · 3m '2026 Q4' · 6m '2026 H2'. 진행 중인 기간은 partial=true, end=오늘.
                   첫 기간의 start 는 첫 거래 세션. 값이 없으면 null.
                   tickers `[{ticker, name, pct, contribution_pct, partial_hold}]` — 그 기간 종목별
                   시간가중 수익률·기여도·일부 기간 보유 (툴팁, `holdings_returns.period_tickers`).
    portfolio_pct 는 그 기간 세션들의 Π(1 + r_t) − 1 (r_t: `holdings_returns` docstring) — 매수·매도로
    생긴 점프는 빠지고 보유 종목 가격 움직임만 이어 붙인 시간가중 수익률이다. 체결가 기준 **가격
    수익률**이라(배당 제외) 비교 지수(가격 지수)와 같은 잣대다 — `price_basis`·`adjusted_tickers` 는
    `_ledger_frame` docstring.
    """
    from backend.services.markets import period_benchmarks_for
    iv = str(interval or "").lower().strip()
    if iv not in holdings_returns.INTERVALS:
        raise _bad("기간 간격은 1w · 1m · 3m · 6m 중에서 골라 주세요.")
    benches = period_benchmarks_for(market)
    uid = _auth["uid"]
    sb = _shared_book(uid, market, *get_ledger(uid, market=market))
    holdings, trade_log = sb.holdings, sb.trades
    if not holdings and not trade_log:
        return {"interval": iv, "benchmarks": benches, "periods": [], "is_empty": True,
                "as_of": None}
    basis = sb.basis
    if sb.book is None:
        book = _book(sb.close_df, trade_log, market)
        from backend.services.markets import name_map_for
        tickers = sorted({m["ticker"] for m in book.trades} | set(holdings_returns.curve_tickers(book)))
        names = name_map_for(tickers, market) if tickers else {}
    else:
        book = sb.book
        names = sb.names(market)
    periods = holdings_returns.period_returns(book, iv, _market_today(market),
                                              [b["symbol"] for b in benches], names=names)
    return {"interval": iv, "benchmarks": benches, "periods": periods, "is_empty": False,
            "as_of": book.as_of, **basis, "split_unavailable": list(sb.split_unavailable)}


@router.get("/holdings-detail")
def get_holdings_detail_endpoint(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """보유 종목 표. 비중은 **종목만으로** 100% 다 (현금 칸 없음, 2026-12-03)."""
    uid = _auth["uid"]
    # 보유와 거래 기록을 한 커넥션으로 읽는다. 분할 환산(`splits.view`)과 채움용 종가 프레임은
    # /metrics 와 **같은 장부**(`_shared_book`)에서 받는다 — 60초 폴링마다 따로 만들지 않고, 두 표의
    # 가격 채움이 같은 프레임이다 (2026-12-08).
    holdings, _log = get_ledger(uid, market=market)
    if not holdings:
        return []
    try:
        sb = _shared_book(uid, market, holdings, _log)
        holdings, close_df, _spin = sb.holdings, sb.close_df, sb.spinoffs_applied()
    except DBBusy:
        raise
    except Exception:
        # 장부(체결가 5년치 · 원장 재생)가 실패해도 보유 표는 그 둘이 필요 없다 — 예전의 가벼운 경로
        # (분할 환산 + 채움용 종가 프레임)로 따로 그린다. 같은 함수에 같은 입력이라 값은 같다. /metrics 는
        # 같은 장부라 그쪽이 실패를 낸다 (§2.3 — 여기서는 경고를 남기고 표만 살린다).
        logger.warning("보유 표: 공유 장부 실패 — 분할 환산 + 종가 프레임으로 따로 그린다 (uid=%s, %s)",
                       uid, market, exc_info=True)
        _sv = _splits.view(holdings, market, load_trade_log=lambda: _log)
        holdings = _sv.holdings
        close_df = _portfolio_close_df(holdings, period=_period_covering_first_trade(_log), ttl=300,
                                       market=market)
        _spin = _sv.spinoffs_applied()
    if not holdings:
        return []
    tickers = list(holdings)
    # fill=False: 실제 관측치만 담은 희소 프레임.
    # ffill 된 프레임을 쓰면 유령 행이 '마지막 종가'로 잡혀 변동률이 0%가 된다.
    # period="1mo": 연휴+공휴일이 겹쳐도 모든 종목에 실제 관측치가 2개 이상 남도록 넉넉히.
    raw_df = get_close_df(tickers, period="1mo", ttl=1800, include_market=False, fill=False)
    # 전일 종가가 없는 종목(DB에 1행만 존재)을 yfinance에서 보완
    raw_df = _ensure_prev_close(raw_df, tickers)

    # 장중에만 실시간 가격을 쓰는 것은 맞지만, **어느 장인지는 티커마다 다르다.**
    # _is_market_open() 은 미국 하나만 답해서 한국 종목이 장중 내내 종가로
    # 표시됐다 — 실측으로 삼성전자가 269,000(전일 종가) 대 259,250(실시간)
    # 으로 3.6% 과대 표시됐다. _get_live_prices 가 티커별로 거른다.
    live = _get_live_prices(tickers)
    ext_hours = _live_extended(live)

    # 희소 프레임(raw_df)에 관측치가 없는 종목을 채울 **ffill 된 종가 프레임**.
    # 안 넘기면 그 종목이 가격 ₩0 행으로 표시되고, 표 합계가 보유 평가액과
    # 어긋난다 (실측 차이 1,500,000). 채운 행은 마지막 확정 종가를 쓰고
    # chg_pct·as_of 는 null 로 둔다 — 0.0 을 넣으면 '보합' 이 된다.
    # 장부 프레임이다 (`/metrics` 의 보유 평가액 채움과 같은 프레임). 종목 열은 체결가 단위지만 채움은
    # 마지막 관측치만 읽고, 마지막 행은 바꾸지 않는다 (`holdings_returns.to_traded_prices`) — 값은 같다.
    if close_df is None:
        close_df = pd.DataFrame()

    rows = get_holdings_detail(holdings, raw_df, live=live, fallback_df=close_df)

    # 화면용 이름을 붙인다. 한국 종목은 '034020.KS' 처럼 숫자 코드라
    # 목록만 보고는 어느 회사인지 알 수 없다.
    from backend.services.markets import name_map_for
    from backend.services.market_calendar import market_session
    names = name_map_for([r["ticker"] for r in rows], market)
    for r in rows:
        t = r.get("ticker")
        r["name"] = names.get(t, t)
        # 평단은 화면이 반올림한다 (`formatPrice` = toLocaleString, 가장 짧은 십진 표현 기준).
        # 계산기의 `round(avg, 2)` 는 파이썬 float 반올림이라 사용자가 친 180.255 가
        # 180.25 로 내려갔다 — 화면 규칙(§2.4)이면 $180.26 이다 (QA 2026-11-30).
        r["avg_cost"] = _avg_cost_for_display(holdings.get(t, {}).get("avg"), r.get("avg_cost"))
        # 그 종목 거래소의 **지금** 세션 (pre/open/post/closed). 티커별이다: 한 포트폴리오에
        # 두 시장이 섞일 수 있고 두 장은 겹치지 않는다 (CLAUDE.md §2.7).
        try:
            r["session"] = market_session(t)
        except Exception:
            logger.warning("세션 판정 실패 (%s) — session 을 비운다", t, exc_info=True)
            r["session"] = None
        # '시간외 가격' 표시는 시계가 아니라 **값의 출처**로 (ISSUES O-3, 2026-11 검토) —
        # 실시간가가 시간외 체결일 때만 (`live_prices._is_extended_trade`). 장 마감 뒤의
        # 실시간가는 대개 그날 정규장 종가다.
        r["extended_hours"] = bool(r.get("is_live")) and t in ext_hours
    # 스핀오프 원가 배분을 받은 보유 — 화면의 '스핀오프 반영' 표시 (`services/splits` docstring '스핀오프').
    # 없는 행에는 키를 넣지 않는다.
    for r in rows:
        if _spin.get(r.get("ticker")):
            r["spinoffs"] = _spin[r["ticker"]]
    _attach_ex_dividend(rows)
    return rows


def _avg_cost_for_display(raw, fallback):
    """평단을 **화면이 반올림하도록** 넘긴다 — 저장된 값 그대로(소수 10자리까지).

    반올림은 화면 한 곳에서만 한다 (`formatPrice` = toLocaleString — 가장 짧은 십진 표현을
    사사오입, CLAUDE.md §2.4). 계산기의 `round(avg, 2)` 는 파이썬 float 반올림이라 사용자가
    친 180.255 가 180.25 로 내려갔고(QA 2026-11-30), 여기서 4자리로 끊던 것은 반대로
    180.12495… 를 180.125 로 올려 $180.13 을 만들었다 (검증 2026-11-30). **중간 반올림이
    있으면 어느 쪽으로든 1센트가 틀린다.** 10자리는 저장 정밀도(cash_ledger.AVG_DP)와 같고,
    float 의 이진 꼬리만 정리한다 — `Decimal(repr(x))` 로 읽어 사람이 친 값이 그대로 남는다.
    값이 없거나 이상하면 계산기가 준 값(`fallback`)을 그대로 둔다.
    """
    from decimal import ROUND_HALF_UP, InvalidOperation
    from backend.services.cash_ledger import AVG_DP
    try:
        f = float(raw)
        if not math.isfinite(f):
            return fallback
        return float(Decimal(repr(f)).quantize(Decimal(1).scaleb(-AVG_DP), rounding=ROUND_HALF_UP))
    except (TypeError, ValueError, InvalidOperation):
        return fallback


def _attach_ex_dividend(rows: list[dict]) -> None:
    """행마다 `ex_dividend`(그 행 `as_of` 세션이 배당락일인가 — True/False/None)와
    `ex_dividend_amount`(주당 배당, 모르면 None)를 붙인다 (운영자 결정 2026-11-30).

    행의 일변동은 수정 종가(배당 포함 총수익)라 배당락일에는 종목 상세의 체결가 등락과
    배당만큼 다르다 — 값은 그대로 두고 화면이 '배당락' 표시를 단다. 날짜는 그 종목
    거래소의 날짜(`as_of`: 미국 ET · 한국 KST)다. 등락이 없는 행(시세 없음·지난 종가 채움)은
    설명할 등락이 없어 None. 모르면 None 이다 — 표시가 없을 뿐 지어내지 않는다.
    """
    from backend.services.ex_dividend import ex_dividend_entries, ex_dividend_on
    for r in rows:
        r["ex_dividend"] = None
        r["ex_dividend_amount"] = None
    targets = [r for r in rows
               if r.get("ticker") not in (None, "CASH")
               and r.get("chg_pct") is not None and r.get("as_of")]
    if not targets:
        return
    try:
        entries = ex_dividend_entries([r["ticker"] for r in targets])
    except Exception:
        # 표시용 정보다 — 못 구하면 표시를 빼고(None) 표는 그대로 낸다. 실패는 로그로.
        logger.warning("배당락일 조회 실패 — 보유 표의 배당락 표시를 비운다", exc_info=True)
        return
    for r in targets:
        flag, amt = ex_dividend_on(entries.get(r["ticker"]), r["ticker"], r["as_of"])
        r["ex_dividend"] = flag
        r["ex_dividend_amount"] = amt


@router.get("/sector-weights")
def get_sector_weights(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """섹터 비중 — **종목만으로** 100% (현금 칸 없음, 2026-12-03)."""
    uid = _auth["uid"]
    holdings = get_holdings(uid, market=market)
    if not holdings:
        return {}
    holdings = _splits.view(holdings, market,
                            load_trade_log=lambda: get_trade_log(uid, market=market)).holdings
    tickers = list(holdings)
    # holdings-detail 과 동일 캐시키 공유 (5d, include_market=False, 같은 tickers)
    close_df = _inject_live(get_close_df(tickers, period="5d", ttl=1800, include_market=False),
                            market=market)
    rows: dict[str, float] = {}
    for t, info in holdings.items():
        # 시세가 없으면 취득원가로 친다 — 보유 평가액·보유 표와 같은 규칙 (ISSUES P-7).
        # 0 으로 치면 그 종목의 섹터가 비중에서 사라진다.
        col = (close_df[t].dropna() if close_df is not None and t in close_df.columns
               else pd.Series(dtype=float))
        last = float(col.iloc[-1]) if len(col) else 0.0
        price = last if last > 0 else float(info.get("avg") or 0)
        val = price * info["q"]
        sector = info.get("sector", "Other")
        rows[sector] = rows.get(sector, 0) + val
    total = sum(rows.values())
    if total <= 0:
        return {}
    # 반올림하지 않는다 — 화면이 한 번만 반올림한다 (보유 표 비중과 같은 이유, 이중 반올림 KR F7).
    return {s: v / total for s, v in sorted(rows.items(), key=lambda x: -x[1])}


# ── 포트폴리오 최초 등록 ───────────────────────────────────────────────────────

class _SetupConflict(Exception):
    """등록을 막는 기존 기록. 락 밖에서 409 + `code` 로 바꾼다 (트랜잭션은 롤백된다)."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


@router.post("/setup")
def setup_portfolio(body: PortfolioSetupRequest, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """포트폴리오 최초 등록 / 새로 등록.

    사용자는 "이만큼을 이 날 이 값에 샀다" 를 입력한다. 각 줄을 그 매수일·단가의 매수
    한 건으로 기록하고, 보유는 그 원장을 재생해 만든다. 현금 입력은 없다 (운영자 결정
    2026-12-03 — 예전에는 '매수금 + 현금' 을 가장 이른 매수일에 입금한 것으로 함께 적었다).

    같은 종목을 두 줄 넣으면 매수 두 건이다 — AAPL 20@180 + 5@220 → 25주 @188
    (재생 결과). 예전에는 보유를 티커 키로 덮어써 5주 @220 이 남고 원장은 25주였다
    (ISSUES P-3). 전부 한 트랜잭션이라 중간에 실패하면 아무것도 남지 않는다 (P-9).
    """
    uid = _auth["uid"]

    # ── 검증: 저장을 시작하기 전에 전부 확인한다 ────────────────────────────
    parsed = []
    for h in body.holdings:
        name = (h.ticker or "").upper().strip()
        if not name:
            raise _bad("종목 코드를 확인해 주세요")
        _reject_cash(ticker=name)
        # 행 라벨도 한국은 이름으로 — 마법사가 보내는 것은 정식 티커(005930.KS)라
        # "005930.KS: 매수 단가를…" 로 나갔다 (ISSUES R-4). 캐시만 본다.
        label = f"{_ticker_label(name)}: "
        q = _parse_qty(h.q, label)
        price = _parse_price(h.price, market, required=True, label=label, what="매수 단가")
        if not str(h.date or "").strip():
            raise _bad(f"{label}매수일을 입력해 주세요.")
        d = _parse_date(h.date, market, label)
        parsed.append((name, q, price, d))

    if not parsed:
        raise _bad("보유 종목을 하나 이상 입력해 주세요")

    # 티커 정규화·상장 확인 — 네트워크라 락 밖에서. 접미사 없는 한국 코드(035420)와
    # 없는 종목이 그대로 저장됐다 (ISSUES P-8). 새로 등록이면 옛 원장은 지워지므로
    # 옛 종목이라고 확인을 건너뛰지 않는다.
    resolved: dict[str, str] = {}
    for name, *_ in parsed:
        if name not in resolved:
            resolved[name] = _resolve_ticker(name, market, frozenset())
    rows = [{"ticker": resolved[n], "q": q, "price": p, "date": d} for n, q, p, d in parsed]
    _warm_splits(uid, market, *resolved.values(), known=set())

    # 금액은 **사용자가 친 십진수**로 정확히 곱하고 더한 뒤 사사오입한다 — 화면의
    # 미리보기(`lib/portfolioInput.moneyTotal`)와 같은 값에 같은 규칙이다 (ISSUES P-15).
    invested = sum((dec(r["q"]) * dec(r["price"]) for r in rows), Decimal(0))
    first_date = min(r["date"] for r in rows)

    def apply(ctx: _LedgerCtx):
        if not body.replace:
            if ctx.holdings:
                raise _SetupConflict(
                    "portfolio_exists",
                    "이미 등록된 포트폴리오가 있습니다. 새로 등록하려면 기존 정보를 삭제해야 합니다.")
            if ctx.trades:
                # 보유는 비었는데 거래 기록이 남아 있다 (전량 매도). 그 위에 등록하면 옛 거래와
                # 등록 매수가 섞였다 (P-6).
                raise _SetupConflict(
                    "history_exists",
                    "이전 거래 기록이 남아 있습니다. '새로 등록'으로 기존 기록을 지우고 다시 등록하세요.")
        if body.replace:
            wipe_portfolio(uid, market=market)
        # 종목 매수 — 매수일 순서대로 기록해 이력이 시간순으로 읽히게 한다
        for r in sorted(rows, key=lambda x: x["date"]):
            add_trade({"date": r["date"], "ticker": r["ticker"], "type": "ADD",
                       "q": r["q"], "price": r["price"], "memo": _SEED_MEMO}, uid,
                      market=market)
        return None

    try:
        with user_write_lock(uid):
            _ledger_write(uid, market, apply, reconcile=False, fresh=True)
    except _SetupConflict as c:
        # `code` — 화면이 문장을 대조하지 않고 분기한다 ('새로 등록' 확인창을 띄울지).
        return JSONResponse(status_code=409, content={"detail": c.detail, "code": c.code})

    # 섹터는 백그라운드로 채운다 — 등록 응답을 그만큼 기다리게 할 이유가 없다.
    # 커밋 뒤에 시작한다 (`_start_sector_lookup` docstring).
    _start_sector_lookup([r["ticker"] for r in rows], uid, market)

    return {
        "ok": True,
        "holdings": len(rows),
        "invested": float(round_money(invested, market)),
        "first_date": first_date,
    }



# ── 사용자 관리 ─────────────────────────────────────────────────────────────────
#
# GET /users (전체 사용자 목록)와 POST /users/{id} (임의 계정 생성)는 삭제했다.
# 전자는 모든 가입자의 ID·이메일을 인증 없이 노출했고, 후자는 아무나 계정을
# 만들 수 있게 했다. 계정 수명주기는 이제 Firebase Auth 와 /api/auth 가 맡는다.
