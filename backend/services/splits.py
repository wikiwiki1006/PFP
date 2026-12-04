"""
services/splits.py
──────────────────
주식 분할 — 이력(출처)과 거래 단위 환산 (운영자 결정 2026-12-04: 분할 전 거래는 자동 환산한다).

## 왜

거래 기록은 사용자가 증권사 원장대로 넣은 **그날의 단위**다 ('NVDA 10주 @ $830.41, 2024-05-01').
시세 출처(FMP·yfinance·market_prices)는 전부 분할을 반영한 **지금 단위**다 (그날 종가 $83.04).
예전 장부는 둘을 그대로 섞어 평가액이 1/10, 곡선이 매수일에 −90%, 보유 표가 10주였다.

## 규칙 — 기록은 원본 그대로, 계산할 때만 지금 단위로

    R = Π (그 거래일 **뒤**에 분할일(ex-date)이 온 분할의 비율)      비율 = 새 주식 수 ÷ 옛 주식 수
    수량 q' = q × R      단가 p' = p ÷ R      → 원가 q × p 는 그대로

· 분할일 당일의 거래는 이미 새 단위다 — 그날부터 새 가격으로 거래된다 (배당락과 같은 경계). 날짜로만
  가른다: 분할일이 월요일이면 그 앞 토·일에 적은 거래는 옛 단위다.
· ✎ 보유 정정(ADJUST)의 price 는 원가 **합계**의 변화라 그대로 두고 수량만 × R. 옛 UPDATE(수량을 q 로)도 수량만.
· 오늘(그 거래소 날짜)보다 뒤의 분할은 아직 일어나지 않은 것이다 — 출처가 예고를 줘도 쓰지 않는다.
· 역분할(병합)은 비율 < 1 (1:8 → 0.125). 한국 무상증자(1주당 0.02주 → 1.02)와 인적분할의 주식 병합
  (에코프로 2021-05 → 0.83)도 야후가 분할로 싣고 가격도 같은 비율로 조정한다 — 그대로 쓴다.
  단주(소수 주)는 실제로는 현금으로 받지만 장부에는 소수 주로 남는다 (한계).

모든 거래를 **거래일 당시 실제 단위**로 본다 (운영자 결정 2026-12-04 — 기존 기록의 단위는 따로 가리지
않는다). 그래서 분할 전 날짜에 분할 뒤 단위로 넣은 옛 기록은 이중으로 환산된다 (한계, 보고에 적었다).

환산은 재생 입력에서 한다 (`SplitInfo.adjust`). 보유 ≥ 0 검사 · holdings 동기화 · 평단 · 실현 손익 ·
곡선 · r_t · 기간 막대 · 보유 표가 모두 같은 환산된 거래를 재생한다 — 재생 규칙(`cash_ledger`)은 그대로다.
환산된 행은 원본을 `q_raw`·`price_raw` 로, 적용한 비율을 `split_ratio` 로 함께 싣는다.

## holdings 캐시 — 분할이 그 뒤에 나면

holdings 는 쓰기 때 재생 결과로 맞춘 캐시다. 마지막 쓰기 **뒤에** 분할이 나면(또는 이 규칙 전에 맞춘
캐시면) 캐시는 예전 단위로 남는다. 읽을 때 `view` 가 그 종목을 지금 단위로 바로잡고(`stale_holdings`:
'분할 목록의 앞부분만 알던 때의 재생 결과' 와 같은 행만 — 다른 이유로 어긋난 옛 행은 건드리지 않는다),
다음 쓰기의 정합화(`cash_ledger.reconciliation_records`)는 그런 행에 정정 거래를 만들지 않는다
(예전 단위를 지키는 정정이 되기 때문이다). holdings 행 자체는 다음 쓰기 때 지금 단위로 다시 쓰인다.

## 출처 — 가격과 같은 곳 (`price_source.route`)

  미국 주식·ETF (FMP)    `/stable/splits?symbol=` — date(= ex-date, NVDA 2024-06-10 실측), numerator/
                         denominator, splitType. 'spin-off' 는 분할에서 뺀다: 모회사 주식 수는 안 바뀐다 (가격
                         출처는 그 비율로 과거 가격을 조정한다 — 아래 '스핀오프'). 'stock-split' 이지만 비율이
                         분할답지 않은 것(DHR 141:125, MRK 131:125 — 실제로는 스핀오프)도 스핀오프로 본다.
                         'stock-dividend' 는 주식 수가 바뀌므로 쓴다.
  그 밖 (한국 · 키 없음)  yfinance 일봉(period=max)의 `Stock Splits` 열 — 날짜는 거래소 현지 날짜(= ex-date,
                         에코프로 5:1 은 재상장일 2024-04-25). 한국은 비율을 그대로 쓰고, 그 밖(키 없는
                         미국)은 FMP 와 같은 '분할다운 비율' 거름을 쓴다 (야후는 GE 스핀오프를 1.253 분할로 싣는다).
  지수·환율·암호화폐·선물  분할이 없다 — 조회하지 않는다.

## 스핀오프 — 원가 배분 (운영자 결정 2026-12-04, ISSUES '미국 스핀오프')

모회사가 자회사 주식을 나눠 주면(GE 2024-04-02 → GE Vernova) 모회사 주가는 넘어간 가치만큼 떨어지고 주식
수는 그대로다. 가격 출처는 그 비율 r(= 이전 종가 ÷ (이전 종가 − 넘어간 가치), FMP numerator/denominator ·
야후 'Stock Splits' 의 분할답지 않은 비율)로 **그날 전의 가격을 모두 ÷ r** 해 둔다. 예전 장부는 r 을 버려
그날 전 거래(실제 체결가)가 조정된 가격과 만나 매수일에 가짜 손실(GE −20%)이 났다.

    남는 비율 f = 1 ÷ r     (GE 5000/6269 = 0.7976 · MMM 250/299 = 0.8361 · DHR 125/141 = 0.8865)

세법·회계의 원가 배분과 같은 모양으로 처리한다 — 신설 회사 주식은 장부에 넣지 않는다:
  · 스핀오프일(ex-date) 전에 산 보유는 그날 **원가 합계 × f** (주식 수 그대로). 넘어간 (1 − f) 몫은 손실
    없이 포지션을 떠난 가치다. 그날 거래는 이미 그 뒤다 (분할과 같은 경계, 날짜로만 가른다).
  · 장부 가격도 그날 전은 **실제 체결가**(출처 값 × r)로 되돌린다 — 곡선의 과거 평가액·매도 실현 손익은
    실제 달러다. 그날 r_t 는 넘어간 가치를 흐름(매도)이 아닌 자본 반환으로 보고 전 세션 기준가를 f 배로 잰다
    — 결과는 출처의 조정 가격 수익률(P_D ÷ (f·P_{D−1}) − 1)과 같다 (`holdings_returns` docstring).
  · 그날 뒤 매도의 실현 손익은 배분된 원가(평단 × f) 기준이다.
f 는 출처가 가격을 조정한 바로 그 비율이다 — 공시된 세법상 배분과는 조금 다르다 (공시는 그날 시장가로 다시
잰다: GE 79.74%(예시) · 3M 84.48% · DHR 88.34%(예시) vs 위의 f). 장부 가격과 같은 잣대여야 그날 점프가 없다.

데이터는 분할과 **같은 조회**에서 온다 (FMP `splits` 의 spin-off·분할답지 않은 비율 / 야후의 분할답지 않은
비율 — 위 '출처'). 따로 묻지 않고 캐시·실패도 분할과 같다 — 이력을 모르면 스핀오프도 모르고 그 종목은
`split_unavailable` 에 실린다. 한국은 야후가 비율을 그대로 분할로 싣고 그대로 쓰므로(인적분할 병합 포함)
스핀오프가 없다. r ≤ 1 이거나 f < `_SPIN_MIN_FACTOR` 인 이상한 비율은 경고만 남기고 쓰지 않는다.
분할답지 않은 진짜 주식 배당(21:20 'stock-split')을 스핀오프로 읽어도 평가손익률은 맞다 — 수량·평단만
(1 − f) 만큼 작게 보인다.

재생 규칙: `SplitInfo.adjust` 가 행에 `spinoffs`(그 거래일 **뒤**의 스핀오프 [(날짜, f)])를 싣고, 재생
(`cash_ledger.replay_ledger` · `portfolio_calculator.realized_pnl_from_log`)이 그것으로 원가 배분 사건
(유형 'SPINOFF', id −1 — 그날 거래보다 먼저)을 끼워 넣는다 (`cash_ledger.with_spinoffs`). 재생 일정에
그 사건이 있으므로 일별 장부(`holdings_returns.build_book`)·1DAY·브리핑도 같은 사건을 본다. 사건 행은
원장(trade_log)에 저장되지 않는다 — 거래 내역·거래 수에는 나오지 않는다.

## 캐시 · 실패 (§2.3 — 모름을 '분할 없음' 으로 위장하지 않는다)

공용 캐시 `splits:v1:{시장}:{티커}` (12시간). 받은 값은 예비 사본 `splits_last:v1:…`(60일)에도 둔다.
출처 실패 → 예비 사본(경고 로그, `stale`) → 그것도 없으면 **모름**(`unavailable`):
  · 읽기(곡선·지표·보유) — 그 종목은 환산 없이 계산하고 응답 `split_unavailable` 에 싣는다.
  · 쓰기 — 기록은 단위와 무관하게 원본 그대로 맞다. 재생은 그 종목만 환산 없이 하고 응답
    (`split_unavailable`)·경고 로그에 남긴다. 캐시는 다음 읽기의 `view` 가 바로잡는다.
  · 그날 종가(`close_on`) — 지난날 값을 그날 실제 가격으로 되돌릴 수 없으니 503 (단가를 직접 넣게).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from fractions import Fraction
from typing import Callable, Optional

logger = logging.getLogger(__name__)

_TTL = 12 * 3600               # 출처를 다시 묻는 간격 — 분할은 드물고, 새 분할을 반나절 안에 안다
_BACKUP_TTL = 60 * 86400       # 출처가 막혔을 때 쓸 예비 사본
_NEG_TTL = 300
_MAX_SIMPLE = 10               # '분할다운 비율' — 기약분수의 작은 쪽이 이 이하 (10:1 · 3:2 · 1:250 …)
_KEY = "splits:v1"
# 스핀오프의 남는 비율 f 가 이보다 작으면 이상한 행으로 본다 (모회사 가치의 95% 넘게 나간 스핀오프는 없다)
_SPIN_MIN_FACTOR = 0.05
_BACKUP_KEY = "splits_last:v1"

STATUS_OK = "ok"
STATUS_STALE = "stale"
STATUS_UNAVAILABLE = "unavailable"
STATUS_NOT_APPLICABLE = "not_applicable"


# ── 출처 ─────────────────────────────────────────────────────────────────────

def eligible(ticker: str) -> bool:
    """분할이라는 개념이 있는 종목인가 — 자기 캘린더를 가진 주식·ETF (지수·환율·암호화폐·선물 제외)."""
    from backend.services.market_calendar import uses_session_calendar
    t = str(ticker or "").upper().strip()
    return bool(t) and t != "CASH" and not t.startswith("^") and uses_session_calendar(t)


def _key(ticker: str, prefix: str = _KEY) -> str:
    from backend.services import shared_cache
    # 시장을 키에 넣는다 (§2.1) — 티커로 정한다.
    return f"{prefix}:{shared_cache.ticker_market(ticker)}:{ticker}"


def _is_kr(ticker: str) -> bool:
    from backend.services.market_calendar import uses_kr_session_calendar
    return uses_kr_session_calendar(ticker)


def split_like(num: int, den: int) -> bool:
    """분할(병합)다운 비율인가 — 기약분수에서 작은 쪽이 `_MAX_SIMPLE` 이하.
    10:1 · 3:2 · 5:4 · 1:8 · 1:250 은 그렇고, 스핀오프가 분할로 실린 6269:5000 · 141:125 는 아니다."""
    if num <= 0 or den <= 0:
        return False
    f = Fraction(num, den)
    return min(f.numerator, f.denominator) <= _MAX_SIMPLE


def _float_fraction(x: float) -> "Optional[Fraction]":
    """야후의 소수 비율(0.125 · 1.253) → 분수. 1000 분모 안에서 맞는 분수가 없으면 None."""
    if not (x > 0 and math.isfinite(x)):
        return None
    f = Fraction(x).limit_denominator(1000)
    return f if abs(float(f) - x) <= 1e-6 * x else None


def _event(d: str, ratio: float, **extra) -> dict:
    return {"date": d, "ratio": float(ratio), **extra}


def _fetch_fmp(ticker: str, sym: str) -> Optional[dict]:
    from backend.services import fmp
    try:
        rows = fmp.splits(sym)
    except fmp.FMPError as e:
        logger.warning("분할 이력 조회 실패 (%s, FMP): %s", ticker, e)
        return None
    events, skipped = [], []
    for r in rows or []:
        d = str(r.get("date") or "")[:10]
        try:
            date.fromisoformat(d)
            num, den = float(r.get("numerator")), float(r.get("denominator"))
        except (TypeError, ValueError):
            logger.warning("분할 이력에 읽을 수 없는 행 (%s, FMP): %r", ticker, r)
            continue
        if not (num > 0 and den > 0 and math.isfinite(num) and math.isfinite(den)):
            logger.warning("분할 이력에 비율이 이상한 행 (%s, FMP): %r", ticker, r)
            continue
        kind = str(r.get("splitType") or "").strip().lower()
        ratio = num / den
        if kind == "spin-off":
            skipped.append(_event(d, ratio, kind=kind))
            continue
        if kind != "stock-dividend" and not (num.is_integer() and den.is_integer()
                                              and split_like(int(num), int(den))):
            # 'stock-split' 로 실린 스핀오프 (DHR 2023-10-02 141:125) — 주식 수가 안 바뀐다
            skipped.append(_event(d, ratio, kind=kind or "unknown"))
            continue
        events.append(_event(d, ratio, kind=kind or "stock-split"))
    return {"src": "fmp", "events": sorted(events, key=lambda e: e["date"]),
            "skipped": skipped, "fetched_at": datetime.now(timezone.utc).isoformat()}


def _fetch_yf(ticker: str) -> Optional[dict]:
    import yfinance as yf
    from backend.db.market_cache import _yf_sem
    try:
        with _yf_sem:
            h = yf.Ticker(ticker).history(period="max", auto_adjust=False, actions=True)
    except Exception as e:
        logger.warning("분할 이력 조회 실패 (%s, yfinance): %s", ticker, e)
        return None
    # yfinance 는 실패를 빈 표로 삼킨다 — 상장 종목의 이력이 통째로 비면 '분할 없음' 이 아니라 실패다.
    if h is None or h.empty:
        logger.warning("분할 이력 조회: 일봉이 비어 있다 (%s, yfinance) — 모름으로 둔다", ticker)
        return None
    if "Stock Splits" not in h.columns:
        logger.warning("분할 이력 조회: Stock Splits 열이 없다 (%s, yfinance) — 모름으로 둔다", ticker)
        return None
    kr = _is_kr(ticker)
    events, skipped = [], []
    for ts, v in zip(h.index, h["Stock Splits"].tolist()):
        try:
            ratio = float(v)
        except (TypeError, ValueError):
            continue
        if not (ratio > 0 and math.isfinite(ratio)) or ratio == 1.0:
            continue
        # 인덱스는 거래소 현지 시각이다 — .date() 가 그 거래소의 날짜(= 분할일)다.
        d = (ts.date() if hasattr(ts, "date") else ts).isoformat()
        if not kr:
            f = _float_fraction(ratio)
            if f is None or not split_like(f.numerator, f.denominator):
                skipped.append(_event(d, ratio, kind="spin-off?"))
                continue
        events.append(_event(d, ratio))
    return {"src": "yf", "events": sorted(events, key=lambda e: e["date"]),
            "skipped": skipped, "fetched_at": datetime.now(timezone.utc).isoformat()}


def _fetch(ticker: str) -> Optional[dict]:
    from backend.services.price_source import route
    r = route(ticker)
    val = _fetch_fmp(ticker, r[1]) if r[0] == "fmp" else _fetch_yf(ticker)
    if val is not None:
        # 예비 사본 — 출처가 막힌 날에도 어제까지 알던 이력으로 계산한다 (`histories`).
        from backend.services import shared_cache
        try:
            shared_cache.store(_key(ticker, _BACKUP_KEY), val, ttl=_BACKUP_TTL)
        except Exception:
            logger.warning("분할 이력 예비 사본을 남기지 못했다 (%s)", ticker, exc_info=True)
    return val


_warned_spin: set = set()


def _spinoffs_of(val: dict, ticker: str) -> list[dict]:
    """받은 이력의 `skipped`(분할에서 뺀 행) 중 스핀오프 — `{date, ratio, spinoff: True}` (ratio = r > 1).
    r ≤ 1(분할답지 않은 병합) · 남는 비율이 너무 작은 행은 쓰지 않는다 (모듈 docstring '스핀오프')."""
    out = []
    for e in val.get("skipped") or []:
        d = str(e.get("date") or "")[:10]
        r = _num(e.get("ratio"))
        try:
            date.fromisoformat(d)
        except ValueError:
            continue
        if r is None or r <= 1.0 or 1.0 / r < _SPIN_MIN_FACTOR:
            # 캐시된 값을 읽을 때마다 부른다 — 같은 행은 프로세스마다 한 번만 말한다
            wk = (ticker, d, e.get("ratio"))
            if wk in _warned_spin:
                continue
            _warned_spin.add(wk)
            logger.warning("분할답지 않은 비율을 스핀오프로도 쓰지 않는다 (%s %s, 비율 %r, 종류 %s) — "
                           "가격 출처의 조정과 장부가 어긋날 수 있다", ticker, d, e.get("ratio"), e.get("kind"))
            continue
        out.append({"date": d, "ratio": r, "spinoff": True, "kind": e.get("kind")})
    return out


def histories(tickers) -> dict[str, tuple[Optional[list], str]]:
    """{티커: (분할 목록 | None, 상태)}. 상태는 ok · stale(출처 실패 — 예비 사본) ·
    unavailable(모름) · not_applicable(분할이 없는 종류). 공용 캐시를 거친다.
    목록에는 스핀오프도 `spinoff: True` 표식을 달고 함께 들어 있다 (`_spinoffs_of`, `split_info` 가 가른다).

    블로킹 I/O 다 — `def` 엔드포인트(스레드풀)·잡 스레드에서만 부른다 (§2.8)."""
    from backend.services import shared_cache
    want = [str(t).upper().strip() for t in dict.fromkeys(tickers or [])]
    out: dict[str, tuple[Optional[list], str]] = {}
    targets = []
    for t in want:
        if not t:
            continue
        if eligible(t):
            targets.append(t)
        else:
            out[t] = ([], STATUS_NOT_APPLICABLE)
    if not targets:
        return out
    fetches = {_key(t): (lambda t=t: _fetch(t)) for t in targets}
    got = shared_cache.get_or_fetch_many(
        fetches, ttl=_TTL, neg_ttl=_NEG_TTL,
        label=lambda k: f"분할 이력 {k.split(':', 3)[-1]}", max_workers=8)
    for t in targets:
        val = got.get(_key(t))
        if isinstance(val, dict) and isinstance(val.get("events"), list):
            out[t] = (val["events"] + _spinoffs_of(val, t), STATUS_OK)
            continue
        try:
            found, old = shared_cache.peek(_key(t, _BACKUP_KEY), mem_ttl=_TTL)
        except Exception:
            logger.warning("분할 이력 예비 사본을 읽지 못했다 (%s)", t, exc_info=True)
            found, old = False, None
        if found and isinstance(old, dict) and isinstance(old.get("events"), list):
            logger.warning("분할 이력을 지금 받지 못해 예비 사본(%s 에 받은 것)으로 계산한다 (%s)",
                           old.get("fetched_at"), t)
            out[t] = (old["events"] + _spinoffs_of(old, t), STATUS_STALE)
        else:
            logger.warning("분할 이력을 모른다 (%s) — 그 종목은 분할 환산 없이 계산하고 응답에 밝힌다", t)
            out[t] = (None, STATUS_UNAVAILABLE)
    return out


# ── 환산 ─────────────────────────────────────────────────────────────────────

def _local_today(ticker: str) -> str:
    from backend.services import market_calendar as mc
    return (mc.now_kst() if _is_kr(ticker) else mc.now_et()).date().isoformat()


def _num(x) -> "Optional[float]":
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


@dataclass
class SplitInfo:
    """종목별 분할 목록과 그걸로 거래를 지금 단위로 바꾸는 규칙 (모듈 docstring '규칙').

    events   {티커: [(분할일 'YYYY-MM-DD', 비율), …]} — 날짜 오름차순, **이미 일어난 것만**
             (그 거래소의 오늘 이하). 모르는 종목은 키가 없다.
    status   {티커: ok | stale | unavailable | not_applicable}
    spinoffs {티커: [(스핀오프일, 남는 비율 f), …]} — 날짜 오름차순, 이미 일어난 것만 (모듈 docstring '스핀오프')

    `upto` (`stale_holdings` — holdings 캐시를 맞추던 때 알던 목록): {티커: k} 는 분할 앞 k 개 + 스핀오프 전부,
    {티커: (k, m)} 는 분할 앞 k 개 + 스핀오프 앞 m 개.
    """
    events: dict = field(default_factory=dict)
    status: dict = field(default_factory=dict)
    spinoffs: dict = field(default_factory=dict)

    @property
    def unavailable(self) -> list[str]:
        return sorted(t for t, s in self.status.items() if s == STATUS_UNAVAILABLE)

    @property
    def stale(self) -> list[str]:
        return sorted(t for t, s in self.status.items() if s == STATUS_STALE)

    def checked(self, ticker: str) -> bool:
        """이 종목의 분할 이력을 알고 계산했는가 (모름이면 False — 환산 없이 계산했다)."""
        return self.status.get(str(ticker).upper().strip()) != STATUS_UNAVAILABLE

    def events_of(self, ticker: str) -> list:
        return self.events.get(str(ticker).upper().strip()) or []

    def spinoffs_of(self, ticker: str) -> list:
        return self.spinoffs.get(str(ticker).upper().strip()) or []

    def last_event_date(self, ticker: str) -> str:
        """마지막 분할·스핀오프일 ('' = 없음) — 출처 가격의 단위가 바뀐 마지막 날 (`close_on` 캐시 키)."""
        ds = [d for d, _ in self.events_of(ticker)] + [d for d, _ in self.spinoffs_of(ticker)]
        return max(ds) if ds else ""

    def spinoffs_after(self, ticker: str, day: str, upto=None) -> list:
        """`day` 뒤(초과)의 스핀오프 [(날짜, f)] — 그 날 거래한 보유가 앞으로 원가 배분을 받는 사건."""
        evs = self.spinoffs_of(ticker)
        if isinstance(upto, tuple):
            evs = evs[:upto[1]]
        d = str(day or "")[:10]
        return [(ex, f) for ex, f in evs if ex > d]

    def spin_factor_after(self, ticker: str, day: str) -> float:
        """`day` 뒤 스핀오프의 남는 비율 곱 Π f — 출처 가격(조정됨) ÷ 이 값 = 그날 실제 가격 (`close_on`)."""
        f = 1.0
        for _, x in self.spinoffs_after(ticker, day):
            f *= x
        return f

    def extend(self, tickers) -> "SplitInfo":
        """아직 모르는 종목만 더 받아 합친다 (쓰기 중에 새로 생긴 종목). 자기 자신을 돌려준다."""
        missing = [t for t in dict.fromkeys(str(x).upper().strip() for x in (tickers or []))
                   if t and t != "CASH" and t not in self.status]
        if missing:
            more = split_info(missing)
            self.events.update(more.events)
            self.status.update(more.status)
            self.spinoffs.update(more.spinoffs)
        return self

    @staticmethod
    def tickers_of(trades) -> list[str]:
        """거래 기록의 종목 (CASH·빈 티커 제외)."""
        return [t for t in dict.fromkeys(str(r.get("ticker", "") or "").upper().strip()
                                         for r in (trades or [])) if t and t != "CASH"]

    def ratio_after(self, ticker: str, day: str, upto=None) -> float:
        """`day` 뒤(초과)에 분할일이 온 분할의 누적 비율. `upto` 를 주면 목록의 앞 `upto` 개만 안다고 본다
        (holdings 캐시를 맞추던 때의 분할 목록 — `stale_holdings`, 클래스 docstring)."""
        evs = self.events_of(ticker)
        if upto is not None:
            evs = evs[:upto[0] if isinstance(upto, tuple) else upto]
        d = str(day or "")[:10]
        r = 1.0
        for ex, ratio in evs:
            if ex > d:
                r *= ratio
        return r

    def adjust(self, trades, upto: "Optional[dict]" = None) -> list[dict]:
        """거래를 지금 단위로 바꾼 **사본** (원본 리스트·행은 건드리지 않는다).

        q·price 는 환산된 값, `q_raw`·`price_raw` 는 원본, `split_ratio` 는 적용한 R (분할 없음 1.0).
        유형별: ADD/BUY·SOLD/SELL 은 q×R · p÷R, ADJUST 는 q×R (price 는 원가 합계의 변화라 그대로),
        UPDATE 는 q×R. CASH·빈 티커는 그대로 (재생이 건너뛴다). `upto` = {티커: 앞 k 개만} (클래스 docstring).
        그 거래일 뒤에 스핀오프가 있으면 `spinoffs` = [[날짜, f], …] 를 싣는다 — 재생이 그 날 원가 배분
        사건을 끼워 넣는다 (`cash_ledger.with_spinoffs`, 모듈 docstring '스핀오프'). 없으면 키도 없다."""
        out = []
        for t in trades or []:
            row = dict(t)
            tk = str(row.get("ticker", "") or "").upper().strip()
            q_raw, p_raw = row.get("q"), row.get("price")
            row["q_raw"], row["price_raw"] = q_raw, p_raw
            if not tk or tk == "CASH":
                row["split_ratio"] = 1.0
                out.append(row)
                continue
            r = self.ratio_after(tk, row.get("date"), (upto or {}).get(tk))
            row["split_ratio"] = r
            spins = self.spinoffs_after(tk, row.get("date"), (upto or {}).get(tk))
            if spins:
                row["spinoffs"] = [[ex, f] for ex, f in spins]
            if r != 1.0:
                typ = str(row.get("type", "") or "").upper().strip()
                q = _num(q_raw)
                if q is not None:
                    row["q"] = round(q * r, 9)
                if typ in ("ADD", "BUY", "SOLD", "SELL"):
                    p = _num(p_raw)
                    if p is not None:
                        row["price"] = p / r
            out.append(row)
        return out


def split_info(tickers, *, today: "Optional[dict]" = None) -> SplitInfo:
    """종목들의 분할 정보 (`histories` + 아직 안 일어난 분할 거르기). `today` = {티커: 'YYYY-MM-DD'} (시험용).
    `spinoff: True` 표식이 달린 행은 스핀오프다 — 남는 비율 f = 1 ÷ 비율로 `spinoffs` 에 넣는다."""
    info = SplitInfo()
    for t, (evs, st) in histories(tickers).items():
        info.status[t] = st
        if not evs:
            continue
        cut = (today or {}).get(t) or _local_today(t)
        seq, spins = [], []
        for e in evs:
            d = str(e.get("date") or "")[:10]
            r = _num(e.get("ratio"))
            if len(d) == 10 and r is not None and r > 0 and d <= cut:
                if e.get("spinoff"):
                    if r > 1.0:
                        spins.append((d, 1.0 / r))
                else:
                    seq.append((d, r))
        if seq:
            info.events[t] = sorted(seq)
        if spins:
            info.spinoffs[t] = sorted(spins)
    return info


def warm(tickers) -> None:
    """쓰기 락을 잡기 **전에** 분할 이력을 공용 캐시에 채운다 (§2.2 — 느린 네트워크는 락 밖).
    락 안의 `split_info` 는 메모리에서 읽는다. 실패는 `histories` 가 로그로 남긴다."""
    try:
        histories(tickers)
    except Exception:
        logger.warning("분할 이력 미리 받기 실패 — 락 안에서 다시 시도한다", exc_info=True)


# ── holdings 캐시를 지금 단위로 ───────────────────────────────────────────────

def _matches(row: "Optional[dict]", pos) -> bool:
    """holdings 행이 재생 결과(pos)와 같은가 — 수량(저장 정밀도 6자리)·평단(`cash_ledger._avg_off`)."""
    from backend.services.cash_ledger import QTY_DUST, _avg_off, _num as _f
    rq = round(pos.qty, 6) if pos is not None else 0.0
    if row is None:
        return rq <= 0
    hq = round(_f(row.get("q")), 6)
    if abs(hq - rq) > QTY_DUST:
        return False
    return hq <= 0 or not _avg_off(pos.avg if rq > 0 else 0.0, _f(row.get("avg")))


def stale_holdings(trades, holdings: dict, info: SplitInfo) -> dict:
    """holdings 캐시가 **예전 분할 목록**으로 맞춘 값인 종목 → 지금 단위 재생 결과(Position).

    예전 분할 목록 = 지금 목록의 앞 k 개(k < 전체). k = 0 은 분할 환산이 없던 때(이 규칙 전)다.
    holdings 행이 어느 k 의 재생 결과와 같으면 '분할 때문에 낡은 캐시' 다. 지금 단위 재생과 같거나,
    어느 k 와도 다르면(분할과 무관한 옛 어긋남 — 정합화의 몫) 넣지 않는다.
    스핀오프(원가 배분)도 같다 — 분할 앞 k 개 × 스핀오프 앞 m 개의 모든 조합을 본다 (m = 0 은 원가 배분이
    없던 때다. 그때의 캐시는 그 뒤 분할은 알고 스핀오프는 모른 채 맞춘 값일 수 있다)."""
    from backend.services.cash_ledger import replay_ledger, CASH_TICKER
    by: dict[str, list] = {}
    for t in trades or []:
        tk = str(t.get("ticker", "") or "").upper().strip()
        if tk and tk != CASH_TICKER:
            by.setdefault(tk, []).append(t)
    hold: dict[str, dict] = {}
    for k, v in (holdings or {}).items():
        ku = str(k).upper().strip()
        if ku and ku != CASH_TICKER and isinstance(v, dict):
            hold[ku] = v
    out = {}
    for tk, rows in by.items():
        evs, spins = info.events_of(tk), info.spinoffs_of(tk)
        if not evs and not spins:
            continue
        first = min(str(r.get("date", ""))[:10] for r in rows)
        if not any(ex > first for ex, _ in evs + spins):
            continue                                   # 모든 거래가 모든 분할 뒤 — 환산할 것이 없다
        full = replay_ledger(info.adjust(rows)).positions.get(tk)
        row = hold.get(tk)
        if _matches(row, full):
            continue
        combos = [(k, m) for k in range(len(evs) + 1) for m in range(len(spins) + 1)
                  if (k, m) != (len(evs), len(spins))]
        for k, m in combos:
            cand = replay_ledger(info.adjust(rows, upto={tk: (k, m)})).positions.get(tk)
            if _matches(row, cand):
                from backend.services.cash_ledger import Position
                out[tk] = full if full is not None else Position()
                break
    return out


_log_lock = threading.Lock()
_last_log: dict = {}
_LOG_EVERY = 3600.0


def _log_fixed(market: str, fixed) -> None:
    """바로잡은 사실은 남기되, 다음 쓰기 전까지 요청마다 같은 줄을 찍지 않는다 (종목 묶음당 한 시간에 한 번)."""
    key = (market, tuple(sorted(fixed)))
    now = time.monotonic()
    with _log_lock:
        if now - _last_log.get(key, -math.inf) < _LOG_EVERY:
            return
        _last_log[key] = now
        if len(_last_log) > 2048:
            _last_log.clear()
    logger.info("holdings 캐시가 예전 분할 기준이라 지금 단위로 바꿔 읽는다 (market=%s, 종목=%s) — "
                "다음 쓰기 때 다시 저장된다", market, sorted(fixed))


@dataclass
class LedgerView:
    """읽기 경로가 쓰는 지금 단위의 원장 — 보유(holdings 캐시를 바로잡은 것)와 환산된 거래."""
    holdings: dict
    trades: "Optional[list]"
    info: SplitInfo
    fixed: list = field(default_factory=list)

    @property
    def unavailable(self) -> list[str]:
        """분할 이력을 몰라 환산 없이 계산한 종목 — 응답 `split_unavailable` (§2.3)."""
        return self.info.unavailable

    def spinoffs_applied(self) -> dict:
        """{티커: [{date, factor}]} — 이 원장에서 원가 배분을 받은 스핀오프 (그 전에 거래가 있었던 것).
        보유 표의 '스핀오프 반영' 표시용 (`routers/portfolio` holdings-detail)."""
        return spinoffs_applied(self.trades)


def spinoffs_applied(trades) -> dict:
    """환산된 거래(`SplitInfo.adjust`)의 `spinoffs` 표식을 종목별로 모은다 — {티커: [{date, factor}]}."""
    out: dict = {}
    for r in trades or []:
        tk = str(r.get("ticker", "") or "").upper().strip()
        for ex, f in r.get("spinoffs") or []:
            out.setdefault(tk, {})[ex] = f
    return {t: [{"date": d, "factor": round(float(f), 6)} for d, f in sorted(v.items())]
            for t, v in out.items()}


def view(holdings: dict, market: str, *, trade_log: "Optional[list]" = None,
         load_trade_log: "Optional[Callable[[], list]]" = None) -> LedgerView:
    """holdings(캐시)와 거래 기록(원본)을 지금 단위로.

    `trade_log` 를 주면 그것을, 안 주면 보유 종목에 분할 이력이 있을 때만 `load_trade_log()` 로 읽는다
    (분할 없는 보유는 캐시가 그대로 맞다 — 거래 기록을 읽을 필요가 없다).
    돌려주는 `trades` 는 환산된 사본(원본은 `q_raw`·`price_raw`), 거래 기록이 없으면 None."""
    held = [str(k).upper().strip() for k in (holdings or {})]
    info = split_info([t for t in dict.fromkeys(held + SplitInfo.tickers_of(trade_log))
                       if t and t != "CASH"])
    if trade_log is None and load_trade_log is not None and any(
            info.events_of(t) or info.spinoffs_of(t) for t in held):
        trade_log = load_trade_log()
        info.extend(SplitInfo.tickers_of(trade_log))
    if trade_log is None:
        return LedgerView(holdings=holdings, trades=None, info=info)
    fixed = stale_holdings(trade_log, holdings, info)
    out = holdings
    if fixed:
        from backend.services.cash_ledger import stored_avg
        out = {}
        by_upper = {str(k).upper().strip(): k for k in (holdings or {})}
        for k, v in (holdings or {}).items():
            if str(k).upper().strip() not in fixed:
                out[k] = v
        for tk, pos in fixed.items():
            key = by_upper.get(tk, tk)
            q = round(pos.qty, 6)
            if q <= 0:
                continue
            row = dict((holdings or {}).get(key) or {"sector": "Other"})
            row["q"], row["avg"] = q, stored_avg(pos)
            out[key] = row
        _log_fixed(market, fixed)
    return LedgerView(holdings=out, trades=info.adjust(trade_log), info=info, fixed=sorted(fixed))


# ── 응답에 싣는 환산 정보 ─────────────────────────────────────────────────────

def trade_fields(row: dict, info: "Optional[SplitInfo]" = None) -> dict:
    """거래 행(원본 또는 `adjust` 의 사본)에 붙이는 환산 정보 — `/trades` · equity-curve trades 공통.

    split_ratio     적용한 R (분할 없음 1.0)
    qty_adjusted    지금 단위 수량 (q × R)
    price_adjusted  지금 단위 단가 (price ÷ R, ✎ 정정은 None — price 가 단가가 아니다)
    split_checked   그 종목의 분할 이력을 알고 계산했는가 (False = 출처 실패, 환산 없이 계산)"""
    q_raw = row.get("q_raw", row.get("q"))
    p_raw = row.get("price_raw", row.get("price"))
    r = row.get("split_ratio")
    if r is None:
        r = info.ratio_after(row.get("ticker", ""), row.get("date")) if info is not None else 1.0
    typ = str(row.get("type", "") or "").upper().strip()
    q = _num(q_raw)
    p = _num(p_raw)
    unit_price = typ not in ("ADJUST", "UPDATE")
    return {
        "split_ratio": r,
        "qty_adjusted": None if q is None else round(q * r, 9),
        "price_adjusted": (None if (p is None or not unit_price) else p / r),
        "split_checked": True if info is None else info.checked(row.get("ticker", "")),
    }
