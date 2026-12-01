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

from backend.db import transaction
from backend.db.portfolio_repo import (
    get_holdings, delete_holding, update_holding_sector, user_write_lock,
    get_trade_log, add_trade, wipe_portfolio,
    update_trade_by_id, delete_trade_by_id, ORIGIN_SEED, ORIGIN_USER,
)
from backend.models.portfolio import (
    HoldingItem, AddTradeRequest, UpdateHoldingRequest, PortfolioSetupRequest,
)
from backend.services.market_data import get_close_df
from backend.services.portfolio_calculator import (
    calculate_metrics,
    get_holdings_detail,
    build_return_pct_curve,
    return_pct_to_records,
    realized_pnl_from_log,
)

# ─── 시세·현금·섹터 로직은 services 로 분리 ──────────────────────────────────
from backend.services.live_prices import (
    _get_live_prices, _ensure_prev_close, _inject_live, _live_extended,
)
# 보유·현금은 원장 재생으로만 만든다 (ISSUES P-1~P-15). 규칙은 cash_ledger 한 곳.
from backend.services.cash_ledger import (
    LedgerState, QTY_DUST, _cash_event_delta, cash_quantum, cash_tolerance, dec,
    new_violations, reconciliation_records, replay_ledger, round_cash, sync_holdings,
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
    "코스피" 라고 말하면서 값은 비어 있는 상태였다.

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
    from backend.services.markets import benchmark_for, get_market
    vol = get_market(market).volatility_index or {}
    vol_sym = [vol["symbol"]] if vol.get("source") == "yahoo" and vol.get("symbol") else []
    tickers = sorted(set(
        [t for t in holdings if t != "CASH"]
        + (extra_tickers or [])
        + [benchmark_for(market)] + vol_sym
    ))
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


def _period_covering_first_trade(trade_log: list, minimum: str = "2y") -> str:
    """첫 거래일(입금 포함)까지 포함하는 최소 가격 기간을 고른다 — 최대 "5y".

    period 를 "2y" 로 고정하면 그보다 오래된 계좌는 그래프 왼쪽이 잘려
    "최초 입금일부터" 보이지 않는다. 첫 거래일까지의 경과 연수를 보고
    이를 덮는 가장 짧은 구간을 고른다 (길게 받으면 조회·계산 비용만 는다).

    **상한은 5년이다.** 일봉 DB 는 최근 5년만 둔다(price_source.RETENTION_YEARS)
    — "10y"/"max" 를 달라고 해도 DB 에는 그 앞이 없고, FMP 도 보관 기간 앞은
    요청하지 않는다. 첫 거래가 5년보다 오래된 계좌는 곡선이 보관 범위 첫날에서
    시작한다: build_equity_curve 는 그 앞의 거래를 첫 날짜에 몰아서 재생하므로
    (searchsorted side="left") 첫 점의 보유·현금은 맞고, 누적 수익률은 그 날을
    기준(0%)으로 잰다.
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
# 운영자 결정 (2026-11-23, ISSUES "원장 단일화"): 보유·현금은 거래 원장(trade_log)을
# 재생한 결과로만 만든다. 모든 쓰기 엔드포인트가 같은 순서를 밟는다.
#
#   ① 입력 검증 — 유형·수량·가격·날짜·티커. 느린 확인(티커 존재)은 **락 밖에서**.
#   ② 락 + 트랜잭션 (`user_write_lock` — 락 커넥션이 곧 이 요청의 트랜잭션이다)
#   ③ 옛 데이터 정합화 — 재생 결과가 지금 보유·현금과 다르면 정정 거래를 먼저 적는다
#      (`cash_ledger.reconciliation_records`). 사용자가 보던 값을 지킨다.
#   ④ 거래 기록 (add / update / delete)
#   ⑤ 원장 전체 재생 → "모든 시점에서 보유 ≥ 0, 현금 ≥ 0" — 쓰기 전에 없던 위반이
#      생겼으면 400 + 롤백 (`cash_ledger.new_violations`)
#   ⑥ 재생 결과로 holdings 다시 쓰기 (`cash_ledger.sync_holdings`)
#
# 예전에는 엔드포인트마다 holdings 를 증분으로 고쳤다 (`_adjust_cash`, `save_holding`
# 의 수량 계산). 그래서 거래 수정이 돈을 만들었고(P-1), ✎ 수정이 다음 재생 때
# 되돌아갔고(P-2), 등록 마법사의 같은 종목 두 줄이 보유를 틀었고(P-3), 중간에 끊기면
# 반쪽이 남았다(P-9).

_USER_TYPES = frozenset({"ADD", "SOLD", "DEPOSIT", "WITHDRAW"})
_SERVER_TYPES = frozenset({"ADJUST", "UPDATE"})     # 서버만 만든다 — 사용자 입력으로 받지 않는다
_CASH_TYPES = frozenset({"DEPOSIT", "WITHDRAW"})
_TYPE_ALIASES = {"BUY": "ADD", "SELL": "SOLD"}
_ADJUST_MEMO = "보유 정정"
_DATE_RE = _re.compile(r"\d{4}-\d{2}-\d{2}")
_TYPE_HINT = "거래 유형을 확인해 주세요 (매수·매도·입금·출금)."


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
    """원화는 1원 단위다. 245,000.5 원 평단·500,000.5 원 입금이 저장되고 화면은
    반올림해 보여 줬다 (ISSUES P-15)."""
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


def _parse_cash(raw, market: str, *, allow_zero: bool = False, label: str = "") -> float:
    """현금 금액 — 0 이상(입출금은 0 초과). 원화는 1원 단위, 달러는 센트로 반올림
    (ROUND_HALF_UP — 화면의 `toFixed` 와 같다)."""
    f = _finite(raw, "금액", label)
    if f < 0:
        # 서버가 음수 현금을 받았다 — PUT /holdings/CASH q=-100 → 잔고 −$100 (ISSUES P-14)
        raise _bad(f"{label}현금은 0 이상이어야 합니다.")
    if market == "KR":
        _whole_won(f, "금액", label)
    v = float(round_cash(f, market))
    if v <= 0 and not allow_zero:
        raise _bad(f"{label}금액은 0보다 커야 합니다.")
    return v


def _ledger_tickers(uid: str, market: str) -> set:
    """이 사용자·시장의 원장에 이미 있는 종목 (보유 + 거래 이력).

    이미 원장에 있는 종목은 상장 확인을 다시 하지 않는다 — 상장폐지·거래정지
    종목도 팔 수는 있어야 한다. 락 밖에서 읽는다 (확인할지 말지만 정한다)."""
    held = get_holdings(uid, market=market)
    logged = get_trade_log(uid, market=market)
    names = {str(t).upper() for t in held} | {str(t.get("ticker", "")).upper() for t in logged}
    return names - {"", "CASH"}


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
        return t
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
    못 찾으면 코드 그대로 둔다 — 문장이 틀리는 것이 아니라 덜 친절할 뿐이다."""
    from backend.services.markets import market_of_ticker
    t = str(ticker or "").upper()
    if not t or market_of_ticker(t) != "KR":
        return t
    try:
        from backend.services import korea_universe as _ku
        names = _ku._common(_ku._NAME_KEY) or _ku._stale(_ku._NAME_KEY) or {}
        name = str(names.get(t) or "").strip()
    except Exception:
        logger.warning("종목명 사전 조회 실패 (%s) — 문장에 종목 코드를 쓴다", t, exc_info=True)
        name = ""
    return name or t


def _violation_message(v, market: str) -> str:
    """재생이 찾은 위반 → 사용자 문장. 현금 부족은 '현금이 부족' 으로 시작한다
    (화면이 그 문구로 경고 상자를 고른다 — AlphaTerminal tradeMut). 종목은
    `_ticker_label` 로 적는다 (한국은 이름)."""
    from backend.services.markets import get_market
    from backend.services.report_writer import _fmt_price
    cur = get_market(market).currency
    if v.kind == "cash":
        what = "출금" if v.trade_type == "WITHDRAW" else f"{_ticker_label(v.trade_ticker)} 매수"
        return (f"현금이 부족합니다. {v.date} {what}에 필요 {_fmt_price(v.trade_amount, cur)} · "
                f"그 시점 보유 {_fmt_price(v.held, cur)}")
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
    trades: list                      # 정합화 뒤의 원장
    before: LedgerState
    sectors: dict = field(default_factory=dict)
    keep_cash_row: bool = False
    new_tickers: list = field(default_factory=list)
    trades_after: "list | None" = None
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
    """
    today = _market_today(market).isoformat()
    with transaction():
        holdings = get_holdings(uid, market=market)
        trades = get_trade_log(uid, market=market)
        if reconcile:
            recs = reconciliation_records(trades, holdings, market, today)
            if recs:
                for r in recs:
                    add_trade(r, uid, market=market)
                logger.warning(
                    "원장 정정 — 보유·현금이 거래 내역의 재생 결과와 달라 정정 거래 %d건을 "
                    "먼저 기록했다 (uid=%s, market=%s, 종목=%s)",
                    len(recs), uid, market, sorted({r["ticker"] for r in recs}))
                trades = get_trade_log(uid, market=market)
        before = LedgerState() if fresh else replay_ledger(trades, market)
        ctx = _LedgerCtx(uid=uid, market=market, today=today, holdings=holdings,
                         trades=trades, before=before)

        result = apply(ctx)

        trades_after = get_trade_log(uid, market=market)
        after = replay_ledger(trades_after, market)
        bad = new_violations(before, after, market)
        if bad:
            raise _bad(_violation_message(bad[0], market))
        sync_holdings(uid, market, after, get_holdings(uid, market=market),
                      keep_cash_row=ctx.keep_cash_row, sectors=ctx.sectors)
        ctx.trades_after, ctx.after = trades_after, after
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
    """
    from backend.services.markets import name_map_for

    holdings = get_holdings(_auth["uid"], market=market)
    tickers = [t for t in holdings if t != "CASH"]
    names = name_map_for(tickers, market) if tickers else {}
    for t, row in holdings.items():
        if t != "CASH" and isinstance(row, dict):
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

    · 현금 — 차이만큼 입금/출금 (사용자가 고른 날짜).
    · 종목 — ADJUST 1건: 수량 차이, 원가 합계 차이 (현금과 무관). 날짜는 시장 기준 오늘.
    예전에는 holdings 행만 고쳐서 거래 내역에 안 남았고, 그 종목의 무관한 거래를
    하나 고치면 재생이 돌아 27주 @$185.78 로 조용히 되돌아갔다.
    """
    uid = _auth["uid"]
    ticker = ticker.upper().strip()
    if ticker == "CASH":
        new_cash = _parse_cash(body.q, market, allow_zero=True)
        event_date = _parse_date(body.date, market)
    else:
        new_q = _parse_qty(body.q)
        # 원화 평단은 **지금 평단 그대로일 때만** 소수를 받는다 — 매수 평균이라 원 단위가
        # 아닐 수 있고(166,666.6667), 화면은 수량만 고칠 때도 지금 평단을 다시 보낸다.
        # 새로 정하는 평단은 다른 원화 입력처럼 1원 단위다 (아래 apply, 지금 값과 비교).
        new_avg = _finite(body.avg, "평균 단가")
        if new_avg < 0:
            raise _bad("평균 단가는 0 이상이어야 합니다.")

    def apply(ctx: _LedgerCtx):
        # 읽기부터 쓰기까지 전부 락 안이다. 밖에서 읽으면 두 요청이 같은 old_q 를 읽고
        # 같은 delta 를 계산해 DEPOSIT 이 두 번 남는다 (제출 버튼 더블클릭으로 재현).
        if ticker not in ctx.holdings:
            raise HTTPException(status_code=404, detail=f"{_ticker_label(ticker)} 미보유")
        if ticker == "CASH":
            old = round_cash(ctx.holdings["CASH"].get("q") or 0, market)
            delta = round_cash(new_cash, market) - old
            if abs(delta) >= cash_quantum(market):
                add_trade({
                    "date":   event_date,
                    "ticker": "CASH",
                    "type":   "DEPOSIT" if delta > 0 else "WITHDRAW",
                    "q":      float(abs(delta)),
                    "price":  1.0,
                    "memo":   None,
                }, uid, market=market)
            ctx.keep_cash_row = True
        else:
            # 차이는 **재생 결과**(정확한 원가 합계)에서 잰다. holdings 의 평단은 4자리로
            # 반올림된 표시값이라, 그걸로 빼면 8주 @200 정정이 @200.0001 이 됐다. 정합화
            # 뒤라 재생은 사용자가 보던 값과 같다.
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
            if abs(dq) > QTY_DUST or abs(dcost) > float(cash_tolerance(market)):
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
    uid = _auth["uid"]
    raw = ticker.upper().strip()
    if raw == "CASH":
        amount = _parse_cash(item.q, market, allow_zero=True)
        event_date = _parse_date(item.date, market)
        resolved = "CASH"
    else:
        q = _parse_qty(item.q)
        # 평단이 없으면 받지 않는다. 원장이 유일한 출처라 근거 없는 보유를 둘 수 없고,
        # `price=0` 인 매수는 실현손익에서 무상취득으로 읽혀 **100% 이익을 지어낸다.**
        avg = _parse_price(item.avg, market, required=True, what="평균 단가")
        event_date = _parse_date(item.date, market)
        resolved = _resolve_ticker(raw, market, _ledger_tickers(uid, market))   # 락 밖

    def apply(ctx: _LedgerCtx):
        # 존재 검사가 락 밖에 있으면 TOCTOU 다. 동시 두 요청이 모두 "없음" 을 보고
        # 통과해 DEPOSIT 만 두 번 남는다.
        if any(str(k).upper() == resolved for k in ctx.holdings):
            # 사용자 문장 — 한국은 이름, 할 일은 화면의 말로 (예전: "… 이미 존재. PUT으로 수정하세요.")
            _lbl = _ticker_label(resolved)
            raise HTTPException(status_code=409, detail=(
                f"{josa(_lbl, '은는')} 이미 보유 중입니다. "
                f"보유 목록의 ✎ 로 수량·평단을 고치거나 매수로 기록해 주세요."))
        if resolved == "CASH":
            if amount > 0:
                add_trade({"date": event_date, "ticker": "CASH", "type": "DEPOSIT",
                           "q": amount, "price": 1.0, "memo": None}, uid, market=market)
            ctx.keep_cash_row = True
        else:
            # "이미 갖고 있다" = 밖에서 그만큼 들어와 그 종목이 됐다. 입금과 매수를 같은
            # 금액으로 남겨 **현금 중립**이다 (/setup 과 같은 형태). 입금은 반올림하지
            # 않는다 — 반올림하면 매수 차감과 어긋나 현금이 1센트씩 움직인다.
            # 1DAY 분모는 이 짝을 `origin='registration'`(portfolio_repo.ORIGIN_REGISTRATION)
            # 으로 알아본다 (price_series._registration_deposit_ids). 메모는 화면용이다.
            add_trade({"date": event_date, "ticker": "CASH", "type": "DEPOSIT",
                       "q": float(dec(q) * dec(avg)), "price": 1.0,
                       "memo": f"{resolved} 보유 등록", "origin": "registration"},
                      uid, market=market)
            add_trade({"date": event_date, "ticker": resolved, "type": "ADD",
                       "q": q, "price": avg, "memo": "보유 등록", "origin": "registration"},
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
    with user_write_lock(uid):
        return _delete_holding_locked(ticker.upper().strip(), uid, market)


def _delete_effect(before_trades: list, after_trades: list, ticker: str, market: str,
                   before: "LedgerState | None" = None,
                   after: "LedgerState | None" = None) -> dict:
    """보유 삭제가 무엇을 바꾸는가 — 삭제와 미리보기가 **같은 함수**로 잰다."""
    before = before or replay_ledger(before_trades, market)
    after = after or replay_ledger(after_trades, market)
    restored = round_cash(after.cash, market) - round_cash(before.cash, market)
    rb, ra = realized_pnl_from_log(before_trades), realized_pnl_from_log(after_trades)
    removed_pnl = (round(rb.pnl - ra.pnl, 2)
                   if rb.pnl is not None and ra.pnl is not None else None)
    return {
        "cash_restored":        float(restored),
        # 모르면 None — 그 종목 때문에 실현손익을 계산할 수 없는 상태였으면 얼마가
        # 사라지는지도 모른다.
        "realized_pnl_removed": removed_pnl,
        "trades_removed":       sum(1 for t in before_trades
                                    if str(t.get("ticker", "")).upper() == ticker),
    }


def _delete_holding_locked(ticker: str, uid: str, market: str):
    """보유 삭제 = **그 종목의 거래 기록을 전부 지운다** ("처음부터 없었던 것처럼").

    운영자 결정 (2026-11-23): 동작은 그대로 두고 의미를 명확히 한다. 그 종목의 매수가
    쓴 현금은 돌아오고(평가액이 아니라 순원가 — ISSUES P-16), 그 종목의 매도가 남긴
    실현손익은 사라진다. 화면은 지우기 전에 `/delete-preview` 로 그 숫자를 보여 준다.
    재생 검사는 여기에도 걸린다 — 그 종목의 매도 대금으로 산 다른 주식이 있으면
    그 시점 현금이 음수가 되므로 거부된다.
    """
    def apply(ctx: _LedgerCtx):
        if ticker not in ctx.holdings:
            raise HTTPException(status_code=404, detail=f"{_ticker_label(ticker)} 미보유")
        removed = [t for t in ctx.trades if str(t.get("ticker", "")).upper() == ticker]
        delete_holding(ticker, uid, with_trades=True, market=market)
        # 최초 입금에 포함됐던 이른 매수를 지웠으면 최초 입금도 되돌린다 — 안 그러면
        # 그 매수금만큼 없던 현금이 생긴다.
        if any(_is_early_buy(t) for t in removed):
            _resync_seed_deposit(uid, market)
        return None

    _none, ctx = _ledger_write(uid, market, apply)
    eff = _delete_effect(ctx.trades, ctx.trades_after, ticker, market,
                         before=ctx.before, after=ctx.after)
    return {"ok": True, "ticker": ticker, **eff}


@router.get("/holdings/{ticker}/delete-preview")
def delete_holding_preview(
    ticker: str,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    """보유를 지우면 무엇이 바뀌는지 — 지우지 않고 계산만 한다 (ISSUES P-16).

    `cash_restored` 돌려받는 현금 · `realized_pnl_removed` 사라지는 실현손익(모르면
    None) · `trades_removed` 지워지는 거래 수 · `blocked_reason` 삭제가 거부될
    경우 그 문장(아니면 None). 실제 삭제와 같은 규칙(정합화 → 그 종목 거래 제거 →
    최초 입금 재계산 → 재생)을 메모리에서 돌린다.
    """
    uid = _auth["uid"]
    ticker = ticker.upper().strip()
    holdings = get_holdings(uid, market=market)
    if ticker not in holdings:
        raise HTTPException(status_code=404, detail=f"{_ticker_label(ticker)} 미보유")
    trades = get_trade_log(uid, market=market)
    recs = reconciliation_records(trades, holdings, market, _market_today(market).isoformat())
    next_id = max([int(t.get("id") or 0) for t in trades] + [0]) + 1
    base = list(trades) + [{**r, "id": next_id + i} for i, r in enumerate(recs)]
    removed = [t for t in base if str(t.get("ticker", "")).upper() == ticker]
    after = [t for t in base if str(t.get("ticker", "")).upper() != ticker]
    if any(_is_early_buy(t) for t in removed):
        plan = _seed_resync_plan(after)
        if plan is not None:
            after = [{**t, **plan["record"]} if t.get("id") == plan["id"] else t for t in after]
    b, a = replay_ledger(base, market), replay_ledger(after, market)
    eff = _delete_effect(base, after, ticker, market, before=b, after=a)
    bad = new_violations(b, a, market)
    return {"ticker": ticker, **eff,
            "blocked_reason": _violation_message(bad[0], market) if bad else None}


# ── Trade Log ──────────────────────────────────────────────────────────────────

@router.get("/trades")
def get_trades(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    return get_trade_log(_auth["uid"], market=market)


@router.post("/trades")
def add_trade_endpoint(
    body: AddTradeRequest,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
    # 유형 화이트리스트 — 'FOO' 가 200 으로 저장됐다 (ISSUES P-8). 보유 정정(ADJUST)과
    # 옛 수량 정정(UPDATE)은 서버만 만든다.
    trade_type = _norm_type(body.type)
    if trade_type not in _USER_TYPES:
        if trade_type in _SERVER_TYPES:
            raise _bad("보유 정정은 거래로 직접 기록할 수 없습니다. 보유 목록의 ✎ 로 "
                       "수량·평단을 고쳐 주세요.")
        raise _bad(_TYPE_HINT)
    raw = str(body.ticker or "").upper().strip()
    if trade_type in _CASH_TYPES:
        ticker = raw or "CASH"
    elif trade_type == "ADD":
        # 새 종목이면 상장 확인 — 네트워크라 락 밖에서 (user_write_lock docstring)
        ticker = _resolve_ticker(raw, market, _ledger_tickers(uid, market))
    else:
        # 매도는 원장에 있는 종목만 의미가 있다. 없으면 재생이 '미보유' 로 거부한다.
        # 한국 종목명도 매수처럼 정확한 것만 푼다 — 네트워크일 수 있어 락 밖에서.
        ticker = _resolve_sell_ticker(raw, market, _ledger_tickers(uid, market))
    body = body.model_copy(update={"ticker": ticker})
    # 사용자별 쓰기 직렬화 — 동시 매매의 read-modify-write 경쟁 방지
    ctxs: list = []
    with user_write_lock(uid):
        result = _add_trade_locked(body, uid, market, ctx_out=ctxs)
    _start_sector_lookup(ctxs[0].new_tickers if ctxs else [], uid, market)
    return result


# ── 최초 입금(시드 입금) 재계산 ──────────────────────────────────────────────
#
# 포트폴리오 등록(/setup)은 '최초 입금 = 매수금 전액 + 현금' 을 가장 이른 매수일에
# 메모 '포트폴리오 등록' 으로 기록한다. 그 뒤 원래 입금일(**등록일** — `_seed_origin`,
# 이미 당겨진 날짜가 아니다)보다 **이른 매수**를 넣었는데 **그 시점까지 기록된 실제
# 입금으로는 치를 수 없으면**, 그 매수도 최초 입금이 충당한 것으로 본다 — 최초 입금을
# 그 날짜로 당기고 금액을 매수금만큼 늘린다(등록 때와 같은 규칙). 현금 잔고는 그대로다.
# 등록 화면의 현금은 '등록일 현재 현금' 이라, 그 전에 산 주식값은 이미 빠져 있다.
#
# 실제 입금이 치를 수 있으면 **보통 매수**다 — 현금이 준다 (`_funded_before_seed`).
# 예전에는 등록일보다 이르기만 하면 무조건 최초 입금에 넣어, 10-01 에 $20,000 을 입금해
# 두고 10-05·10-20 에 산 주식이 현금을 한 푼도 줄이지 않았다 (ISSUES N3: 현금
# $21,752.60 그대로, 최초 입금 1,750 → 7,950).
#
# 되돌릴 수 있어야 한다. 날짜를 잘못 넣은 매수를 지우면 최초 입금도 원래대로 돌아가야
# 하고, 안 그러면 없던 현금이 생긴다. 그래서 상태를 원장 안에 적어 둔다:
#   · 포함된 매수의 메모에 _EARLY_TAG
#   · 시드 입금 메모 끝에 '(원래 입금 날짜 · 금액)'
# 매수를 추가·수정·삭제할 때마다 `_resync_seed_deposit` 이 표시된 매수들로 시드 입금을
# 다시 계산한다 (원래 금액 + 포함 매수금, 날짜는 원래 입금일과 포함 매수일 중 가장 이른 날).
# 현금은 따로 고치지 않는다 — 원장 재생이 입금 변화와 매수 차감을 함께 반영한다.
#
# 대상은 등록 시드 입금뿐이다. 실제 입금(add_holding CASH)이나 '○○ 보유 등록' 입금을
# 고치면 그 돈이 실제로 들어온 날이 장부에서 사라진다.
#
# **무엇이 시드인지는 출처 표식이 정한다** (`trade_log.origin = 'seed'`, portfolio_repo.ORIGIN_SEED).
# 시드 입금과 그 입금이 함께 치른 이른 매수가 이 표식을 단다. 메모는 사용자가 고칠 수 있고
# 같은 글자를 직접 쓸 수도 있다 — 예전에는 '포트폴리오 등록' 메모의 입금이 전부 시드였고,
# 시드 입금의 메모를 고치면 시드가 사라졌다. 메모로 판정하는 것은 표식이 생기기 전의 행
# (origin NULL)뿐이다. 이른 매수의 _EARLY_TAG 는 표식과 **함께** 본다 — 표식은 바꿀 수 없고
# (update_trade_by_id 는 origin 을 그대로 둔다), 날짜를 고쳐 더는 이르지 않은 매수는 꼬리표를
# 떼어 빠진다 (PUT /trades). 그래서 표식만으로도, 꼬리표만으로도 이른 매수가 아니다.
_SEED_MEMO = "포트폴리오 등록"
_EARLY_TAG = "최초 입금에 포함"
# 금액은 지수 표기도 받는다 — 예전 메모가 `{:g}` 로 적혀 '1.23457e+06' 이 있을 수 있다.
_ORIG_RE = _re.compile(r"\s*\(원래 입금 (\d{4}-\d{2}-\d{2}) · (-?[\d.]+(?:e[+-]?\d+)?)\)\s*$")


def _num_text(x: float) -> str:
    """메모에 적을 금액 — 지수 표기 없이, 정밀도를 잃지 않게.

    예전에는 `{:g}` 였다. 유효숫자 6자리라 15,075.625 가 '15075.6' 으로,
    1,234,567.89 가 '1.23457e+06' 으로 적혀 원래 금액을 되살릴 수 없었다."""
    s = format(Decimal(repr(float(x))), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _is_seed_row(t: dict) -> bool:
    """/setup 이 만든 시드 행인가 — 출처 표식으로, 표식 없는 옛 행만 메모로."""
    origin = t.get("origin")
    if origin is not None:
        return origin == ORIGIN_SEED
    return str(t.get("memo") or "").startswith(_SEED_MEMO)


def _seed_deposit(trades: list) -> "dict | None":
    """등록 시드 입금. 표식(origin='seed') 행이면 **가장 먼저 기록된**(id 가 가장 작은) 것 —
    /setup 이 처음 쓴 그 입금이다. 날짜로 고르면 시드 표식이 남은 다른 행을 더 이른 날짜의
    입금으로 바꿨을 때 그 행이 시드를 가로챘다 (2026-11-30 검토: 이른 매수를 09-01 입금 $100 으로
    고치자 시드가 그 행으로 바뀌어 현금 +$200). 표식 없는 옛 행은 예전처럼 가장 이른 날짜."""
    seeds = [t for t in trades
             if str(t.get("ticker", "")).upper() == "CASH"
             and str(t.get("type", "")).upper() == "DEPOSIT"
             and _is_seed_row(t)]
    if not seeds:
        return None
    marked = [t for t in seeds if t.get("origin") == ORIGIN_SEED and t.get("id") is not None]
    if marked:
        return min(marked, key=lambda t: t["id"])
    return min(seeds, key=lambda t: (str(t["date"])[:10], t.get("id") or 0))


def _seed_origin(seed: dict) -> "tuple[str, float, str]":
    """(원래 입금일, 원래 금액, 꼬리표를 뗀 메모)."""
    memo = str(seed.get("memo") or "")
    m = _ORIG_RE.search(memo)
    if m:
        return m.group(1), float(m.group(2)), memo[:m.start()]
    return str(seed["date"])[:10], float(seed.get("q") or 0), memo


def _is_early_buy(t: dict) -> bool:
    """최초 입금이 함께 치른 이른 매수인가. 표식(origin='seed')과 꼬리표(_EARLY_TAG)를 같이 본다 —
    사용자가 메모에 꼬리표 글자를 써도(origin='user') 이른 매수가 아니다. 옛 행(NULL)은 꼬리표만."""
    if not (str(t.get("type", "")).upper() == "ADD"
            and str(t.get("ticker", "")).upper() != "CASH"
            and _EARLY_TAG in str(t.get("memo") or "")):
        return False
    origin = t.get("origin")
    return origin is None or origin == ORIGIN_SEED


def _seed_resync_plan(trades: list) -> "dict | None":
    """표시된 이른 매수로 시드 입금을 다시 계산한 결과. 바뀔 것이 없으면 None.

    순수 함수다 — 보유 삭제 미리보기(`delete-preview`)가 DB 를 건드리지 않고 같은
    규칙을 돌린다."""
    seed = _seed_deposit(trades)
    if seed is None:
        return None
    orig_date, base_q, base_memo = _seed_origin(seed)
    early = [t for t in trades if _is_early_buy(t)]
    if early:
        new_date = min([orig_date] + [str(t["date"])[:10] for t in early])
        # 반올림하지 않는다(부동소수 잡음만 걷는다) — 센트로 자르면 늘어난 입금과
        # 매수 차감이 어긋나 현금이 1센트씩 움직인다.
        new_q = float(dec(base_q) + sum((dec(t["q"]) * dec(t.get("price")) for t in early),
                                        Decimal(0)))
        new_memo = f"{base_memo} (원래 입금 {orig_date} · {_num_text(base_q)})"
    else:
        new_date, new_q, new_memo = orig_date, round(base_q, 6), base_memo
    old_date, old_q = str(seed["date"])[:10], float(seed.get("q") or 0)
    if new_date == old_date and abs(new_q - old_q) < 1e-6 and new_memo == (seed.get("memo") or ""):
        return None
    return {
        "id": int(seed["id"]),
        "record": {"date": new_date, "ticker": "CASH", "type": "DEPOSIT",
                   "q": new_q, "price": 1.0, "memo": new_memo},
        "date": new_date, "q": new_q, "previous_date": old_date, "previous_q": old_q,
    }


def _resync_seed_deposit(uid: str, market: str) -> "dict | None":
    """표시된 이른 매수로 시드 입금을 다시 계산해 기록한다. 현금은 재생이 맞춘다.

    바뀐 것이 없으면 None, 바뀌었으면
    {date, q, previous_date, previous_q, original_date, original_q}.
    `previous_*` 는 **이번 쓰기 직전**의 입금(이미 당겨졌을 수 있다), `original_*` 는
    등록 때의 입금(= 등록일)이다. 화면이 '등록일보다 이른 매수' 라고 말할 때 쓰는 날짜는
    `original_date` 다 — 예전 화면은 `previous_date` 를 썼고, 두 번째 이른 매수부터는
    이미 당겨진 날짜(10-05)를 '최초 입금일' 이라 불러 10-20 매수를 "10-05 보다 이른
    매수" 라고 적었다 (ISSUES N3).
    """
    trades = get_trade_log(uid, market=market)
    plan = _seed_resync_plan(trades)
    if plan is None:
        return None
    ok = update_trade_by_id(plan["id"], plan["record"], uid, market=market)
    if not ok:
        # 방금 읽은 입금 행이 사라졌다 (동시 삭제). 성공처럼 넘기지 않는다 (§1.3).
        logger.error("최초 입금 재계산 실패 — 입금 행(id=%s)을 찾지 못함 (uid=%s, market=%s)",
                     plan["id"], uid, market)
        raise HTTPException(status_code=409,
                            detail="최초 입금 기록을 갱신하지 못했습니다. 거래 내역을 새로고침해 확인해 주세요.")
    out = {k: plan[k] for k in ("date", "q", "previous_date", "previous_q")}
    seed = next((t for t in trades if t.get("id") == plan["id"]), None)
    if seed is not None:
        out["original_date"], out["original_q"], _memo = _seed_origin(seed)
    return out


def _funded_before_seed(trades: list, seed: dict, origin: str, buy: dict, market: str) -> bool:
    """등록일 **전** 구간을 등록 입금 없이 재생했을 때, 이 매수를 실제 입금으로 치를 수 있는가.

    재생 규칙은 원장 검증과 같다 (`replay_ledger` — 나중 입금이 앞선 부족분을 메운다).
    빼는 것: 등록 입금 자체, 이미 최초 입금에 포함된 이른 매수(그 돈은 등록 입금이
    냈다), 등록일 이후의 모든 사건(등록 입금이 치르는 구간이다). 이 구간에 새로 현금
    위반이 생기면 실제 입금으로는 못 치른 것이다. 일부만 치를 수 있어도 전부 최초 입금에
    넣는다 — 한 매수를 두 돈으로 나누면 되돌리기(`_seed_resync_plan`)가 금액을 알 수 없다.
    """
    window = [t for t in trades
              if str(t.get("date", ""))[:10] < origin
              and t.get("id") != seed.get("id")
              and not _is_early_buy(t)]
    probe = {**buy, "id": max([int(t.get("id") or 0) for t in trades] + [0]) + 1}
    before = replay_ledger(window, market)
    after = replay_ledger(window + [probe], market)
    return not any(v.kind == "cash" for v in new_violations(before, after, market))


def _early_buy_message(adj: dict, buy_date: str, amount: float, market: str) -> str:
    """'최초 입금에 포함' 안내 문장 — 화면이 그대로 보여 준다 (`initial_deposit_adjusted.message`)."""
    from backend.services.markets import get_market
    from backend.services.report_writer import _fmt_price
    cur = get_market(market).currency

    def _m(x) -> str:
        # 화면 금액 표기와 같은 반올림 (사사오입, §2.4) 뒤에 통화 표기
        return _fmt_price(float(round_cash(x, market)), cur)

    origin = adj.get("original_date") or adj["previous_date"]
    return (f"{buy_date} 매수는 포트폴리오 등록일({origin})보다 이르고, 그때까지 기록된 입금으로는 "
            f"이 매수금({_m(amount)})을 치를 수 없어 등록 때의 최초 입금이 함께 치른 것으로 "
            f"봤습니다.\n"
            f"최초 입금 {adj['previous_date']} · {_m(adj['previous_q'])} → "
            f"{adj['date']} · {_m(adj['q'])}\n"
            f"현금 잔고는 그대로입니다.")


def _add_trade_locked(body: AddTradeRequest, uid: str, market: str, *,
                      ctx_out: "list | None" = None):
    """거래 1건 — 검증 → 기록 → 재생 → 검사 → 보유 갱신. 응답 dict 를 돌려준다.

    티커는 이미 정규화·상장 확인됐다고 본다 (네트워크는 락 밖 — `add_trade_endpoint`).
    유형은 사용자 유형 + 옛 서버 유형 UPDATE 를 받는다 — 엔드포인트가 UPDATE/ADJUST
    를 먼저 거르므로 사용자는 못 보낸다. UPDATE 를 여기서 막지 않는 것은 그 재생
    규칙(평단 유지)을 재는 검사가 이 경로로 기록하기 때문이다.
    `ctx_out` 을 주면 쓰기 상태(_LedgerCtx)를 담아 준다 — 커밋 뒤 섹터 조회용."""
    trade_type = _norm_type(body.type)
    if trade_type not in _USER_TYPES | {"UPDATE"}:
        raise _bad(_TYPE_HINT)
    ticker = str(body.ticker or "").upper().strip()
    if not ticker:
        raise _bad("종목 코드를 입력해 주세요.")

    # ── 입력 검증 ────────────────────────────────────────────────────────────
    # 수량이 양수가 아니면 받지 않는다 — 음수 출금이 잔고를 늘리고(test_cash_events_agree),
    # 음수 매수가 현금을 만든다 (ISSUES P-1 "KO ADD -5" → 현금 +$900).
    if trade_type in _CASH_TYPES:
        if ticker != "CASH":
            raise _bad("입금·출금은 현금(CASH)으로만 기록합니다.")
        qty = _parse_cash(body.q, market)
        price = 1.0
    else:
        if ticker == "CASH":
            raise _bad("현금은 입금·출금으로 기록해 주세요.")
        qty = _parse_qty(body.q)
        price = _parse_price(body.price, market, required=trade_type in ("ADD", "SOLD"))
    trade_date = _parse_date(body.date, market)
    # 입출금이 현금을 얼마나 옮겨야 하는가 — 재생 결과와 대조한다 (아래 검산)
    expected_move = _cash_event_delta(trade_type, qty) if ticker == "CASH" else None

    def apply(ctx: _LedgerCtx):
        memo = body.memo
        initial_deposit = None
        if ticker != "CASH" and trade_type == "ADD":
            # ── 등록일보다 이른 매수 ─────────────────────────────────────────────
            # 그 시점까지의 실제 입금으로 치를 수 없을 때만 최초 입금이 충당한 것으로 본다
            # (위 `_resync_seed_deposit` 주석). 비교는 **원래 등록일**(`_seed_origin`)과 —
            # 이미 당겨진 입금 날짜와 비교하면 두 번째 이른 매수부터 기준이 흔들린다.
            # 예전에는 이르기만 하면 무조건 넣어, 실제로 입금해 둔 돈으로 산 매수가 현금을
            # 줄이지 않았다 (ISSUES N3).
            seed = _seed_deposit(ctx.trades)
            if seed is not None:
                origin = _seed_origin(seed)[0]
                buy = {"date": trade_date, "ticker": ticker, "type": "ADD",
                       "q": qty, "price": price}
                if trade_date < origin and not _funded_before_seed(ctx.trades, seed, origin,
                                                                   buy, market):
                    initial_deposit = seed
                    memo = f"{memo} · {_EARLY_TAG}" if (memo or "").strip() else _EARLY_TAG
            if not any(str(k).upper() == ticker for k in ctx.holdings):
                ctx.new_tickers.append(ticker)
        record = {
            "date":   trade_date,
            "ticker": ticker,
            "type":   trade_type,
            "q":      qty,
            "price":  price,
            "memo":   memo,
        }
        if initial_deposit is not None:
            record["origin"] = ORIGIN_SEED          # 최초 입금이 치른 매수 (`_is_early_buy`)
        record["id"] = add_trade(record, uid, market=market)
        adjusted = _resync_seed_deposit(uid, market) if initial_deposit is not None else None
        if adjusted is not None:
            # 화면 안내의 계약: `message` 를 그대로 보여 준다. 구조 필드도 함께 싣는다 —
            # `original_date` 가 등록일, `previous_*` 는 이번 쓰기 직전 값이다.
            amount = dec(qty) * dec(price)
            adjusted = {**adjusted, "buy_date": trade_date,
                        "buy_amount": float(round_cash(amount, market)),
                        "message": _early_buy_message(adjusted, trade_date, amount, market)}
        return {"ok": True, "record": record, "initial_deposit_adjusted": adjusted}

    result, ctx = _ledger_write(uid, market, apply)

    if expected_move is not None:
        # 검산 — 입출금은 재생 순서와 무관하게 현금을 정확히 그만큼 옮긴다. 어긋나면
        # 재생 규칙과 기록이 갈린 것이다 (예: 음수 수량 관례가 바뀜). 응답은 막지 않는다.
        moved = float(ctx.after.cash - ctx.before.cash)
        if abs(moved - expected_move) > float(cash_tolerance(market)):
            logger.error("입출금 검산 불일치 — 기록 %s, 재생 %s (uid=%s, market=%s)",
                         expected_move, moved, uid, market)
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
    raw = str(body.ticker or "").upper().strip()
    if raw and raw != "CASH" and new_type == "ADD":
        body = body.model_copy(update={
            "ticker": _resolve_ticker(raw, market, _ledger_tickers(uid, market))})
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
    돌아오고 현금 $5,869 도 그대로였고, 매수 수량을 −5 로 바꾸면 현금이 +$900 이
    됐다. 지금은 그 수정들이 '그 시점 보유·현금' 위반으로 거부된다.
    """
    new_type = _norm_type(body.type)
    new_ticker = str(body.ticker or "").upper().strip()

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
            return {"ok": True, "initial_deposit_adjusted": None}

        # ── 새 값 검증 (POST /trades 와 같은 규칙) ───────────────────────────────
        if new_type not in _USER_TYPES:
            raise _bad(_TYPE_HINT)
        if not new_ticker:
            raise _bad("종목 코드를 입력해 주세요.")
        if new_type in _CASH_TYPES:
            if new_ticker != "CASH":
                raise _bad("입금·출금은 현금(CASH)으로만 기록합니다.")
            q, price = _parse_cash(body.q, market), 1.0
        else:
            if new_ticker == "CASH":
                raise _bad("현금은 입금·출금으로 기록해 주세요.")
            q = _parse_qty(body.q)
            price = _parse_price(body.price, market, required=True)
        payload = {"date": _parse_date(body.date, market), "ticker": new_ticker,
                   "type": new_type, "q": q, "price": price, "memo": body.memo}
        # 유형·종목을 바꾼 행은 **사용자의 새 거래**다 — 서버가 만든 행의 표식(시드·등록 짝 등)을
        # 이어받지 않는다. 예전에는 표식이 남아, 이른 매수(origin='seed')를 더 이른 날짜의 입금으로
        # 고치면 그 행이 시드 입금으로 읽혔다 (2026-11-30 검토, 현금 +$200).
        if (old_trade.get("origin") != ORIGIN_USER
                and (new_type != old_type
                     or new_ticker != str(old_trade.get("ticker", "")).upper())):
            payload["origin"] = ORIGIN_USER

        # 시드 입금 자체를 고쳤으면 그 금액이 '포함 매수까지 더한 총액' 이라고 보고 원래
        # 금액을 다시 적는다 — 안 그러면 아래 재계산이 사용자가 고친 금액을 옛 기준으로
        # 덮어쓴다.
        if (str(old_trade.get("ticker", "")).upper() == "CASH"
                and _is_seed_row(old_trade)
                and _ORIG_RE.search(str(old_trade.get("memo") or ""))):
            early_sum = sum(float(t["q"] or 0) * float(t.get("price") or 0)
                            for t in all_trades if _is_early_buy(t))
            orig_date = _seed_origin(old_trade)[0]
            memo_in = _ORIG_RE.sub("", str(payload.get("memo") or old_trade.get("memo") or "")).rstrip()
            payload["memo"] = (f"{memo_in} (원래 입금 {orig_date} · "
                               f"{_num_text(float(payload['q']) - early_sum)})")

        # 최초 입금에 포함된 매수였는데 더는 '원래 입금일보다 이른 매수' 가 아니게 고쳤으면
        # 표시를 뗀다 — 그러면 아래 재계산이 최초 입금에서 그 금액을 뺀다.
        _seed = _seed_deposit(all_trades)
        if _is_early_buy(old_trade):
            still_early = (payload["type"] == "ADD" and payload["ticker"] != "CASH" and _seed is not None
                           and str(payload.get("date") or "")[:10] < _seed_origin(_seed)[0])
            memo_now = str(payload.get("memo") or "")
            if still_early and _EARLY_TAG not in memo_now:
                payload["memo"] = f"{memo_now} · {_EARLY_TAG}" if memo_now.strip() else _EARLY_TAG
            elif not still_early and _EARLY_TAG in memo_now:
                payload["memo"] = memo_now.replace(f" · {_EARLY_TAG}", "").replace(_EARLY_TAG, "").strip() or None

        ok = update_trade_by_id(trade_id, payload, uid, market=market)
        if not ok:
            raise HTTPException(status_code=404, detail="거래 내역 없음")
        adjusted = _resync_seed_deposit(uid, market)
        return {"ok": True, "initial_deposit_adjusted": adjusted}

    result, _ctx = _ledger_write(uid, market, apply)
    return result


@router.delete("/trades/{trade_id}")
def delete_trade_endpoint(
    trade_id: int,
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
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
        _remaining = [t for t in all_trades if t.get("id") != trade_id]
        if (realized_pnl_from_log(all_trades).reason is None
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
        # 보유·현금은 재생이 맞춘다 — 그 종목의 마지막 거래였으면 보유도 사라진다
        # (근거 없는 보유를 남기지 않는다). 최초 입금에 포함됐던 매수를 지웠으면
        # 최초 입금도 그만큼 되돌린다.
        adjusted = _resync_seed_deposit(uid, market) if _is_early_buy(trade) else None
        return {"ok": True, "initial_deposit_adjusted": adjusted}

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
                                detail=f"{sym} 종목을 지금 확인하지 못했습니다 — 잠시 뒤 다시 시도해 주세요")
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

    응답 {ticker, date_requested, date_used, close, currency, settled, source[, session]}.
      · 확정 전 오늘 → 실시간가 (source='live', settled=False, session=pre|open|post) — 화면 '현재가 (장중)'
      · 휴장일 → 그 앞 마지막 종가 (date_used ≠ date_requested) — 화면 '11/28 종가'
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
        if ticker == "CASH":
            continue
        current_sector = info.get("sector", "Other")
        if current_sector and current_sector != "Other":
            continue
        sector = _fetch_sector(ticker)
        if sector and sector != "Other":
            # 섹터만 UPDATE — save_holding 으로 스냅샷을 되쓰면, yfinance 응답을
            # 기다리는 수 초 사이에 사용자가 체결한 매매가 되돌아간다.
            if update_holding_sector(ticker, sector, uid, market=market):
                updated.append({"ticker": ticker, "sector": sector})
    return {"updated": updated, "count": len(updated)}


# ── 분석 데이터 ─────────────────────────────────────────────────────────────────

@router.get("/metrics")
def get_metrics(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    uid = _auth["uid"]
    holdings  = get_holdings(uid, market=market)
    trade_log = get_trade_log(uid, market=market)
    if not holdings and not trade_log:
        # 보유가 없는 것은 **새 사용자의 정상 상태**다 (§1.3 마지막 항목).
        # 예전에는 400 을 던졌는데, 그러면 서버가 정상 상태를 클라이언트
        # 오류라고 부르고 그 사용자는 화면을 열 때마다 콘솔에 400 을 둘씩
        # 쌓는다. 같은 파일의 /holdings-detail·/sector-weights·/refresh 는
        # 이미 200 + 빈 값을 준다.
        #
        # **값을 여기서 조립하지 않는다.** 한동안 그렇게 했고, 계산기가 필드를
        # 늘릴 때마다 이 분기만 안 따라왔다 — market_open · realized_* 다섯 ·
        # beta_* 셋 · priced_* 둘. 빈 계정은 아무도 개발하지 않아서 그 어긋남이
        # 화면에 안 나타나고, 프론트는 **빈 계정에서만** `undefined` 를 만난다.
        #
        # 계산기가 빈 입력을 직접 처리하므로 그냥 부른다. 빈 프레임을 넘기는
        # 것이 요점이다 — 아무것도 없는 사용자를 위해 가격을 받아올 이유가
        # 없고, 그 조회가 이 경로에서 제일 비싼 부분이다.
        #
        # `trade_log` 는 `[]` 다. `None` 은 "호출자가 안 알려줬다" 라는 다른
        # 뜻이고 실현손익 사유가 `no_trade_log` 로 갈린다.
        metrics = calculate_metrics(
            {}, pd.DataFrame(), pd.Series(dtype=float),
            live={}, market=market, trade_log=[],
        )
        # 라우터가 더하는 것은 이것 하나다. 소비자가 0 을 보고 "빈 포트폴리오"
        # 와 "전량 매도해 평가액이 0" 을 구별할 수 없다 — 후자는 trade_log 가
        # 있어 이 분기로 오지 않지만, 그 구별을 값 추론에 맡기면 조건이 바뀔 때
        # 조용히 틀린다.
        return {**metrics, "is_empty": True}
    # 과거 매도 종목 포함 → 전량 매도 이후에도 수익률 계산 가능
    traded_tickers = list({
        str(tr.get("ticker", "")).upper()
        for tr in (trade_log or [])
        if str(tr.get("ticker", "")).upper() not in ("CASH", "")
    })
    _period = _period_covering_first_trade(trade_log)
    close_df = _portfolio_close_df(holdings, period=_period, ttl=300,
                                   extra_tickers=traded_tickers, market=market)
    if close_df.empty:
        raise HTTPException(status_code=400, detail="가격 데이터 없음")
    # 원장을 **한 번만** 재생한다. TWRR 곡선(기간 수익률·1D 폴백·알파)과 그 자산
    # 시계열을 같이 얻어 둘 다 넘긴다 — 예전에는 자산곡선(build_equity_curve)을 여기서,
    # TWRR 곡선을 calculate_metrics 안에서 따로 재생했다 (날짜 × 종목 루프 두 번).
    # 지표가 자산 시계열에서 읽는 것은 거래일 인덱스와 '총자산이 0 일 때의 대체값'
    # 뿐이라 어느 재생의 자산이어도 같은 답이다.
    _rp, _hbd, _init, _cf, equity_curve = build_return_pct_curve(
        holdings, trade_log, close_df, market=market)

    # 1일 변동은 곡선의 위치 기반 차분(iloc[-1]-iloc[-2])이 아니라
    # 종목별 '마지막 두 실제 관측치'의 합으로 계산한다 →
    # 화면의 종목별 행 합계와 정의상 일치하고, 유령 행에 영향받지 않는다.
    _1d_tickers = [t for t in holdings if t != "CASH"]
    # 최근에 다 판 종목도 넣는다 — 1DAY 는 세션 하루의 TWRR 이라 오늘 판 종목의 장중 등락과
    # 체결가 대비 손익이 들어간다 (`price_series.portfolio_daily_change`, 2026-11-30). 보유
    # 목록에만 기대면 그 종목의 전일 종가가 없어 그만큼 분모·분자가 빠진다.
    from datetime import timedelta as _td
    from backend.services.price_series import _RECENT_TRADE_DAYS
    _recent_from = (_market_today(market) - _td(days=_RECENT_TRADE_DAYS)).isoformat()
    _1d_tickers += sorted({
        str(tr.get("ticker", "")).upper() for tr in (trade_log or [])
        if str(tr.get("type", "")).upper() in ("ADD", "BUY", "SOLD", "SELL")
        and str(tr.get("date", ""))[:10] >= _recent_from
        and str(tr.get("ticker", "")).upper() not in ("CASH", "")
    } - set(_1d_tickers))
    raw_df = (
        get_close_df(_1d_tickers, period="1mo", ttl=1800, include_market=False, fill=False)
        if _1d_tickers else pd.DataFrame()
    )
    # /holdings-detail 과 동일하게 얇은 종목을 보완한다. 빠뜨리면 그 종목만
    # daily_change 가 None 이 되어 변동액에서는 빠지고 분모에는 그대로 남아
    # 포트폴리오 변동률이 실제보다 작게 나온다.
    if _1d_tickers and not raw_df.empty:
        raw_df = _ensure_prev_close(raw_df, _1d_tickers)
    # 개장 여부로 미리 거르지 않는다. _is_market_open() 은 **미국** 하나만
    # 답하는데 보유 목록에는 시장이 섞인다 — KRX 정규장(ET 20:00~02:30)에는
    # False 라 한국 종목의 실시간이 통째로 막혔다. 반대로 미국장 시간에는
    # True 라 KRX 가 닫힌 한국 종목까지 계속 조회했다.
    # 가격이 변할 수 있는지는 _get_live_prices 가 티커별로 판단한다
    # (market_calendar.price_can_move).
    live = _get_live_prices(_1d_tickers) if _1d_tickers else {}
    # trade_log 를 **그대로** 넘긴다. `or []` 로 뭉개면 안 된다 —
    # None 은 "호출자가 안 알려줬다", [] 는 "거래 이력이 실제로 없다" 로
    # 의미가 다르고, calculate_metrics 가 그 둘을 갈라 판정한다.
    metrics = calculate_metrics(holdings, close_df, equity_curve, raw_df=raw_df,
                                live=live, market=market, trade_log=trade_log,
                                twrr_curve=(_rp, equity_curve), curve_frame=True)

    # total_return_pct 를 곡선 마지막 점으로 덮어쓰던 블록을 지웠다.
    #
    # 그 보정은 "calculate_metrics 가 equity_curve 를 쓰므로 추가 입금 시
    # 왜곡된다" 는 전제에서 나왔다. **그 전제가 낡았다.** 지금은
    # portfolio_calculator:640 이 취득원가 기준으로 계산하고 곡선을 쓰지
    # 않는다 — 입금은 현금을 바꾸지 주식 평가액도 원가도 안 바꾸므로
    # 구조적으로 입금에 면역이다. 고치려던 왜곡이 사라졌는데 보정만 남았다.
    #
    # 그래서 **맞는 값이 다른 정의의 값으로 교체되고 있었다.** 곡선 마지막
    # 점은 창(window)에 의존하는 시간가중수익률이고, 원가 기준과는 기준일만
    # 다른 게 아니라 다른 양이다. 합성 이력에서 575.82 대 6.60 이 나온다.
    # 그 결과 화면의 세 숫자(총자산·원가·누적수익)로 서로를 검산할 수 없었다.
    #
    # dropna() 가드도 함께 지웠다. 그건 **곡선 값을 쓰는 동안** NaN 이 응답에
    # 새는 것을 막는 가드였다 — 곡선 값을 안 쓰면 지킬 대상이 없다. 조각만
    # 남기면 다음 사람이 왜 있는지 모른다.
    #
    # 남는 트레이드오프: 원가 기준은 **매도로 실현한 손익을 포함하지 않는다**
    # (현금에 남고 현금은 이 계산에서 빠진다). 매도가 많은 사용자에게는 누적
    # 수익이 과소 표시된다. 그 답은 실현손익 별도 필드지, 옆 두 숫자와 기준이
    # 다른 필드가 아니다.
    # `calculate_metrics` 는 프레임이 비었거나 **행이 2개 미만**이면 `{}` 를
    # 돌려준다 (portfolio_calculator:697·703). 위의 `close_df.empty` 가드는
    # 그중 앞의 절반만 막는다 — 행이 정확히 1개면 통과해서 `{}` 가 200 으로
    # 나간다.
    #
    # 그러면 화면이 **아무 말 없이 빈다.** 프론트는 `isError` 도 아니고
    # `is_empty` 도 아니라서 오류도 "보유 없음" 도 못 띄우고, 지표 바의
    # 게이트(`typeof m.total_equity === 'number'`)만 조용히 거짓이 된다.
    # 실패가 성공처럼 보이는 자리다 (§1.3).
    #
    # 바로 위 `close_df.empty` 와 같은 답을 준다 — 원인이 같기 때문이다
    # (지표를 낼 만큼의 가격 이력이 없다).
    if not metrics:
        raise HTTPException(status_code=400, detail="가격 데이터 부족")

    return metrics


@router.get("/equity-curve")
def get_equity_curve(
    benchmark: Optional[str] = "sp500",
    _auth: dict = Depends(current_user),
    market: str = Depends(market_param),
):
    uid = _auth["uid"]
    holdings  = get_holdings(uid, market=market)
    trade_log = get_trade_log(uid, market=market)
    if not holdings and not trade_log:
        # /metrics 와 같은 이유로 200 + 빈 목록이다. 곡선은 원래 레코드
        # 목록이므로 "그릴 점이 없다" 가 그대로 `[]` 다 — 별도 표식이
        # 필요 없고, /holdings-detail 이 이미 같은 모양을 쓴다.
        return []

    # 과거 매도 종목도 가격 데이터 포함 — close_df에 없으면 해당 기간 수익률이 0으로 계산됨
    traded_tickers = list({
        str(tr.get("ticker", "")).upper()
        for tr in (trade_log or [])
        if str(tr.get("ticker", "")).upper() not in ("CASH", "")
    })
    _period = _period_covering_first_trade(trade_log)
    extended: dict = {}
    close_df = _portfolio_close_df(holdings, period=_period, ttl=300,
                                   extra_tickers=traded_tickers, market=market,
                                   extended_out=extended)

    return_pct, holdings_by_date, initial_equity, cash_events, equity = build_return_pct_curve(
        holdings, trade_log, close_df, market=market)

    # 주식 매매 포인트 마커 (매수/매도 날짜에 점 표시용)
    trade_markers = [
        tr for tr in (trade_log or [])
        if str(tr.get("ticker", "")).upper() not in ("CASH", "")
        and tr.get("type", "") in ("ADD", "BUY", "SOLD", "SELL")
        and float(tr.get("price") or 0) > 0
    ]

    # market 을 넘겨야 비교선이 그 시장의 기준 지수가 된다 (US ^GSPC · KR ^KS11).
    # 안 넘기면 기본값 "US" 로 한국 차트에도 S&P 500 이 그려진다.
    # extended: 마지막 점의 '시간외 가격' 은 시계가 아니라 시간외 체결이 실제로 들어간 칸으로 (O-3)
    return return_pct_to_records(return_pct, holdings_by_date, close_df, trade_markers,
                                 initial_equity, cash_events, equity, market=market,
                                 extended=extended)


@router.get("/holdings-detail")
def get_holdings_detail_endpoint(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    uid = _auth["uid"]
    holdings = get_holdings(uid, market=market)
    if not holdings:
        return []
    tickers = [t for t in holdings if t != "CASH"]
    # 현금만 있는 경우: 가격 조회 없이 CASH 행 직접 반환
    if not tickers:
        cash_q = float(holdings.get("CASH", {}).get("q", 0))
        return [{
            "ticker": "CASH", "sector": "Cash",
            "qty": round(cash_q, 2), "avg_cost": 1.0,
            "current_price": 1.0, "chg_pct": 0.0,
            "pnl_pct": 0.0, "pnl": 0.0,
            "market_value": round(cash_q, 2), "weight": 1.0,
            "price_source": None, "session": None,
            "ex_dividend": None, "ex_dividend_amount": None,
        }]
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
    # 안 넘기면 그 종목이 가격 ₩0 행으로 표시되고, 표 합계가 총자산과
    # 어긋난다 (실측 차이 1,500,000). 채운 행은 마지막 확정 종가를 쓰고
    # chg_pct·as_of 는 null 로 둔다 — 0.0 을 넣으면 '보합' 이 된다.
    _period = _period_covering_first_trade(get_trade_log(uid, market=market))
    close_df = _portfolio_close_df(holdings, period=_period, ttl=300, market=market)

    rows = get_holdings_detail(holdings, raw_df, live=live, fallback_df=close_df)

    # 화면용 이름을 붙인다. 한국 종목은 '034020.KS' 처럼 숫자 코드라
    # 목록만 보고는 어느 회사인지 알 수 없다.
    from backend.services.markets import name_map_for
    from backend.services.market_calendar import market_session
    names = name_map_for([r["ticker"] for r in rows if r.get("ticker") != "CASH"], market)
    for r in rows:
        t = r.get("ticker")
        if t and t != "CASH":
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
        elif t == "CASH":
            r["session"] = None
            r["extended_hours"] = False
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
    거래소의 날짜(`as_of`: 미국 ET · 한국 KST)다. 등락이 없는 행(시세 없음·지난 종가 채움·
    CASH)은 설명할 등락이 없어 None. 모르면 None 이다 — 표시가 없을 뿐 지어내지 않는다.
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
    uid = _auth["uid"]
    holdings = get_holdings(uid, market=market)
    if not holdings:
        return {}
    tickers = [t for t in holdings if t != "CASH"]
    # holdings-detail 과 동일 캐시키 공유 (5d, include_market=False, 같은 tickers)
    close_df = _inject_live(get_close_df(tickers, period="5d", ttl=1800, include_market=False)) if tickers else None
    rows: dict[str, float] = {}
    for t, info in holdings.items():
        price = 1.0
        if t != "CASH":
            # 시세가 없으면 취득원가로 친다 — 총자산·보유 표와 같은 규칙 (ISSUES P-7).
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
    return {s: round(v / total, 4) for s, v in sorted(rows.items(), key=lambda x: -x[1])}


# ── 포트폴리오 최초 등록 ───────────────────────────────────────────────────────

class _SetupConflict(Exception):
    """등록을 막는 기존 기록. 락 밖에서 409 + `code` 로 바꾼다 (트랜잭션은 롤백된다)."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


@router.post("/setup")
def setup_portfolio(body: PortfolioSetupRequest, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """포트폴리오 최초 등록 / 새로 등록.

    사용자는 "지금 이만큼 갖고 있다"를 입력하는 것이지 거래를 하는 게 아니다.
    그런데 내부 장부는 거래의 누적으로 잔고를 만든다. 그 간극을 여기서 메운다.

      ① 최초 거래일에 (매수금 합계 + 현재 현금) 을 입금한 것으로 기록한다.
         이 입금이 없으면 매수 시점마다 현금이 모자라 잔고가 음수가 된다.
      ② 각 종목을 입력한 매수일·단가로 매수 처리한다.
      ③ 보유·현금은 그 원장을 재생해 만든다 — 현금은 입력값과 정확히 같다.

    같은 종목을 두 줄 넣으면 매수 두 건이다 — AAPL 20@180 + 5@220 → 25주 @188
    (재생 결과). 예전에는 보유를 티커 키로 덮어써 5주 @220 이 남고 원장은 25주였다
    (ISSUES P-3). 전부 한 트랜잭션이라 중간에 실패하면 아무것도 남지 않는다 (P-9).

    그래프와 이력에는 ①의 입금이 시작점으로 보이므로, 수익률이 "입금 이후의
    성과"로 올바르게 계산된다.
    """
    uid = _auth["uid"]

    # ── 검증: 저장을 시작하기 전에 전부 확인한다 ────────────────────────────
    cash = _parse_cash(body.cash or 0, market, allow_zero=True, label="현금: ")

    parsed = []
    for h in body.holdings:
        name = (h.ticker or "").upper().strip()
        if not name or name == "CASH":
            raise _bad("종목 코드를 확인해 주세요")
        # 행 라벨도 한국은 이름으로 — 마법사가 보내는 것은 정식 티커(005930.KS)라
        # "005930.KS: 매수 단가를…" 로 나갔다 (ISSUES R-4). 캐시만 본다.
        label = f"{_ticker_label(name)}: "
        q = _parse_qty(h.q, label)
        price = _parse_price(h.price, market, required=True, label=label, what="매수 단가")
        if not str(h.date or "").strip():
            raise _bad(f"{label}매수일을 입력해 주세요.")
        d = _parse_date(h.date, market, label)
        parsed.append((name, q, price, d))

    if not parsed and cash <= 0:
        raise _bad("보유 종목이나 현금 중 하나는 입력해 주세요")

    # 티커 정규화·상장 확인 — 네트워크라 락 밖에서. 접미사 없는 한국 코드(035420)와
    # 없는 종목이 그대로 저장됐다 (ISSUES P-8). 새로 등록이면 옛 원장은 지워지므로
    # 옛 종목이라고 확인을 건너뛰지 않는다.
    resolved: dict[str, str] = {}
    for name, *_ in parsed:
        if name not in resolved:
            resolved[name] = _resolve_ticker(name, market, frozenset())
    rows = [{"ticker": resolved[n], "q": q, "price": p, "date": d} for n, q, p, d in parsed]

    # 금액은 **사용자가 친 십진수**로 정확히 곱하고 더한 뒤 사사오입한다 — 화면의
    # 미리보기(`lib/portfolioInput.moneyTotal`)와 같은 값에 같은 규칙이다. 예전에는
    # 부동소수로 더해 파이썬 `round` (짝수 쪽)로 잘라 $15,075.63 vs $15,075.62 가 됐고
    # (ISSUES P-15), 이진수 값을 그대로 쓰면 993.107 × $385 + $195.20 이 미리보기
    # $382,541.40 · 서버 $382,541.39 로 갈린다. 시드 입금은 자르지 않고 그대로 적는다 —
    # 자르면 매수 차감과 어긋나 입력한 현금과 1센트가 달라진다.
    invested = sum((dec(r["q"]) * dec(r["price"]) for r in rows), Decimal(0))
    seed = invested + dec(cash)
    first_date = min((r["date"] for r in rows), default=None) or _market_today(market).isoformat()

    def apply(ctx: _LedgerCtx):
        existing = ctx.holdings
        has_holdings = (any(str(k).upper() != "CASH" for k in existing)
                        or float((existing.get("CASH") or {}).get("q", 0) or 0) != 0)
        if not body.replace:
            if has_holdings:
                raise _SetupConflict(
                    "portfolio_exists",
                    "이미 등록된 포트폴리오가 있습니다. 새로 등록하려면 기존 정보를 삭제해야 합니다.")
            if ctx.trades:
                # 보유는 비었는데 거래 기록이 남아 있다 (전량 매도 + 전액 출금). 그 위에
                # 등록하면 옛 거래 28건과 '포트폴리오 등록' 입금 두 건이 섞였다 (P-6).
                raise _SetupConflict(
                    "history_exists",
                    "이전 거래 기록이 남아 있습니다. '새로 등록'으로 기존 기록을 지우고 다시 등록하세요.")
        if body.replace:
            wipe_portfolio(uid, market=market)

        # ① 시드 입금 — 매수금 전액 + 남은 현금. 시드는 출처 표식으로 알아본다 (`_is_seed_row`).
        if seed > 0:
            add_trade({"date": first_date, "ticker": "CASH", "type": "DEPOSIT",
                       "q": float(seed), "price": 1.0,
                       "memo": _SEED_MEMO, "origin": ORIGIN_SEED}, uid, market=market)
        # ② 종목 매수 — 매수일 순서대로 기록해 이력이 시간순으로 읽히게 한다
        for r in sorted(rows, key=lambda x: x["date"]):
            add_trade({"date": r["date"], "ticker": r["ticker"], "type": "ADD",
                       "q": r["q"], "price": r["price"], "memo": _SEED_MEMO}, uid,
                      market=market)
        # ③ 현금 행은 0 이어도 둔다 — 등록한 포트폴리오의 현금 칸이다
        ctx.keep_cash_row = True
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
        "invested": float(round_cash(invested, market)),
        "cash": cash,
        "seed_deposit": float(round_cash(seed, market)),
        "first_date": first_date,
    }


# ── 사용자 관리 ─────────────────────────────────────────────────────────────────
#
# GET /users (전체 사용자 목록)와 POST /users/{id} (임의 계정 생성)는 삭제했다.
# 전자는 모든 가입자의 ID·이메일을 인증 없이 노출했고, 후자는 아무나 계정을
# 만들 수 있게 했다. 계정 수명주기는 이제 Firebase Auth 와 /api/auth 가 맡는다.
