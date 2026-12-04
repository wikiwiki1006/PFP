"""
services/cash_ledger.py
───────────────────────
거래 원장(trade_log) 재생 — 보유의 **유일한 출처**.

운영자 결정 (2026-11-23, ISSUES "원장 단일화"): 보유는 거래 원장을 처음부터 재생한
결과로만 만든다. 모든 쓰기는

    입력 검증 → 거래 기록 → 그 사용자·시장의 원장 전체 재생
    → "모든 시점에서 보유 ≥ 0" 검사 → 재생 결과로 holdings 다시 쓰기

를 한 트랜잭션에서 한다 (routers/portfolio.py `_ledger_write`). 예전에는 엔드포인트가
holdings 를 증분으로 고치고 일부 경로만 재생했다. 두 방식이 섞여서
  · 거래를 고치면 주식이 돌아왔고 (P-1 — 매도일을 매수일 앞으로 당기면),
  · 직접 쓴 값은 다음 재생 때 조용히 되돌아갔고 (P-2 — ✎ 수정),
  · 같은 종목 두 줄은 보유와 원장이 갈렸다 (P-3).
재생 규칙은 이 파일의 `replay_ledger` 하나다. 규칙이 바뀌면 여기만 본다 — 단,
일별 곡선(`holdings_returns.build_book`)과 실현손익(`portfolio_calculator.realized_pnl_from_log`)이
같은 유형을 따로 재생하므로 유형을 추가하면 그 둘도 같이 고친다.

## 현금은 없다 (운영자 결정 2026-12-03)

입금·출금·현금 잔고·'현금 부족' 검사를 없앴다. 매수는 현금 없이 언제든 기록할 수 있고,
남은 검사는 **보유 ≥ 0** 하나다 (보유보다 많이 팔 수 없다). 예전 현금 기록(CASH 입출금·
CASH 보유 행·현금만 옮기던 '원장 정정')은 `db/schema.py` 의 정리 문장이 지운다 — 그 전에
남아 있어도 이 재생은 CASH 행을 건너뛰므로 보유는 같다 (모듈 이름은 그대로 둔다 — 호출부가 많다).

## 주식 분할 (운영자 결정 2026-12-04)

기록은 사용자가 넣은 그날의 단위 그대로다. 재생에 넘기기 **전에** 호출자가 분할 이력으로 지금 단위로
바꾼다 (`services/splits.SplitInfo.adjust` — q×R · p÷R). 재생 규칙은 단위를 모른다 — 그래서 검사·holdings
동기화·평단·실현 손익·곡선이 같은 환산을 본다. 정합화(`reconciliation_records`)는 분할 정보를 받으면
환산한 재생과 비교하고, '분할 때문에 낡은 캐시' 인 종목에는 정정 거래를 만들지 않는다.

## 거래 유형

    ADD/BUY   수량 +q, 원가 +q·p
    SOLD/SELL 수량 −q, 원가는 매도 비율만큼 감소(이동평균)
    UPDATE    (옛 서버 유형) 수량을 q 로 — 주당 평단 유지
    ADJUST    (서버 전용, 2026-11-23) 보유 정정: 수량 += q (음수 가능), 원가 += price
              — price 는 **원가 합계의 변화량**(음수 가능).
    SPINOFF   (재생 전용, 2026-12-04) 스핀오프 원가 배분: 원가 × factor, 수량 그대로. 원장에 저장되지
              않는다 — 환산된 거래의 `spinoffs` 표식에서 재생이 만든다 (`with_spinoffs`, `services/splits`
              docstring '스핀오프'). id −1 이라 같은 날 거래보다 먼저다 (스핀오프일 거래는 이미 그 뒤다).

ADJUST 는 ✎ 보유 수정(P-2)과 옛 데이터 정합화(`reconciliation_records`)가 만든다.
사용자가 직접 ADJUST/UPDATE 를 기록하지는 못한다 (라우터의 유형 화이트리스트).
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from backend.db.portfolio_repo import (
    ORIGIN_RECONCILE, get_holdings, save_holding, delete_holding, get_trade_log,
)

logger = logging.getLogger(__name__)


# ── 규칙 상수 ─────────────────────────────────────────────────────────────────

# 이 차이 이하의 수량은 같은 것으로 본다. 보유 수량은 소수점 6자리까지 저장한다.
# 보유 0.123456 주를 0.1234559 로 팔면 0.0000001 주가 화면에 0 으로 보이는
# 찌꺼기로 남았다 (ISSUES P-11). 이 차이 안의 매도는 전량 매도다.
QTY_DUST = 1e-6

_TYPE_ALIASES = {"BUY": "ADD", "SELL": "SOLD"}

# 예전 현금 기록의 티커. 재생은 이 행을 건너뛴다 (모듈 docstring).
CASH_TICKER = "CASH"

RECONCILE_MEMO = "원장 정정 — 기존 보유값 유지"


def money_quantum(market: str) -> Decimal:
    """금액을 적는 단위. 원화는 1원, 그 밖은 1센트."""
    return Decimal("1") if market == "KR" else Decimal("0.01")


def money_tolerance(market: str) -> Decimal:
    """금액이 '같다' 고 볼 차이. 표기 단위의 절반이다."""
    return Decimal("0.5") if market == "KR" else Decimal("0.005")


def dec(x) -> Decimal:
    """float → **사용자가 친 십진수**. 가장 짧은 십진 표기(`repr`)로 읽는다.

    화면은 금액을 그렇게 읽는다 — `formatMoney`(`toLocaleString`)도, 등록 마법사의
    합계(`lib/portfolioInput.moneyTotal`)도 `String(x)` 의 십진수를 사사오입한다
    (node 실측: 1.005 → "1.01", 2.675 → "2.68"). `Decimal(x)` 로 이진수 값을 정확히
    옮기면 1.00499… 이 되어 1.00 으로 내려가고, 993.107 × $385 의 미리보기와 서버 값이
    1센트 갈렸다 (A2 대조 4,001건 중 20건, ISSUES P-15).
    비어 있거나 유한하지 않으면 0."""
    if x is None:
        return Decimal(0)
    if isinstance(x, Decimal):
        return x
    try:
        f = float(x)
    except (TypeError, ValueError):
        return Decimal(0)
    if not math.isfinite(f):
        logger.warning("원장에 유한하지 않은 금액이 있다 (%r) — 0 으로 읽는다", x)
        return Decimal(0)
    return Decimal(repr(f))


def round_money(value, market: str) -> Decimal:
    """금액 반올림 — 그 시장 자리로 **사사오입**(ROUND_HALF_UP, 0 에서 먼 쪽).

    값은 `dec()` 로 읽은 십진수다 (화면과 같은 값에 같은 규칙). 파이썬 `round()` 는
    짝수 쪽으로 내려 15,075.625 가 .62 가 됐다 (마법사 미리보기 .63 과 불일치, P-15)."""
    return dec(value).quantize(money_quantum(market), rounding=ROUND_HALF_UP)


def _num(x) -> float:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


def is_cash_row(t: dict) -> bool:
    """예전 현금 기록(CASH 입출금)인가 — 재생·곡선·실현손익이 모두 건너뛴다."""
    return str(t.get("ticker", "") or "").upper().strip() == CASH_TICKER


# ── 재생 결과 ─────────────────────────────────────────────────────────────────

@dataclass
class Position:
    qty: float = 0.0
    cost: float = 0.0          # 원가 **합계** (주당 평단 = cost / qty)

    @property
    def avg(self) -> float:
        return self.cost / self.qty if self.qty > 0 else 0.0


@dataclass(frozen=True)
class Violation:
    """재생 중 한 시점의 불가능한 상태 — 보유보다 많이 팔았거나 정정했다.

    kind      "position" (현금 검사가 없어진 뒤 유일한 종류. 호출자 호환으로 남긴다)
    date      그 사건의 날짜
    ticker    종목
    shortfall 모자란 수량
    held      그 사건 직전의 보유 수량
    trade_*   그 상태를 만든 사건
    """
    kind: str
    date: str
    ticker: str
    shortfall: float
    held: float
    trade_id: "int | None"
    trade_type: str
    trade_ticker: str
    trade_q: float

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.date, self.ticker)


@dataclass
class LedgerState:
    positions: dict[str, Position] = field(default_factory=dict)
    violations: list[Violation] = field(default_factory=list)
    trades: int = 0
    # 재생이 **실제로 쓴** 사건 목록 (재생 순서, CASH 행 제외). 일별 곡선·1DAY 가 이걸 그대로
    # 재생한다 (`effective_trade_log`).
    schedule: list[dict] = field(default_factory=list)

    def held(self) -> dict[str, Position]:
        """수량이 남아 있는 종목만 (저장 정밀도 6자리 기준)."""
        return {t: p for t, p in self.positions.items() if round(p.qty, 6) > 0}

    def worst(self) -> dict[tuple, float]:
        """위반 키 → 그 키에서 가장 크게 모자란 양."""
        out: dict[tuple, float] = {}
        for v in self.violations:
            if v.shortfall > out.get(v.key, -1.0):
                out[v.key] = v.shortfall
        return out


def _normalized(trades: list) -> list[dict]:
    rows = []
    for t in trades or []:
        ticker = str(t.get("ticker", "") or "").upper().strip()
        ttype = str(t.get("type", "") or "").upper().strip()
        ttype = _TYPE_ALIASES.get(ttype, ttype)
        raw_px = t.get("price")
        try:
            tid = int(t.get("id") or 0)
        except (TypeError, ValueError):
            tid = 0
        rows.append({
            "id": tid,
            "date": str(t.get("date", "") or "")[:10],
            "ticker": ticker,
            "type": ttype,
            "q": _num(t.get("q")),
            "price": None if raw_px is None else _num(raw_px),
            "origin": t.get("origin"),
            "memo": t.get("memo"),
            # 분할 환산(`services/splits.SplitInfo.adjust`)을 거친 행이면 원본과 비율 — 거래 표식이
            # 사용자가 넣은 수량·단가를 그대로 보여 주려고 싣고 간다. 재생 계산에는 쓰지 않는다.
            "split_ratio": t.get("split_ratio"),
            "q_raw": t.get("q_raw"),
            "price_raw": t.get("price_raw"),
            "factor": t.get("factor"),
        })
    return rows


SPINOFF = "SPINOFF"
SPINOFF_ID = -1


def with_spinoffs(trades: list) -> list:
    """거래 + 스핀오프 원가 배분 사건. 환산된 행(`SplitInfo.adjust`)의 `spinoffs` 표식 [[날짜, f], …]을
    (종목, 날짜)마다 한 번씩 SPINOFF 행으로 덧붙인다. 이미 SPINOFF 행이 있으면(재생 일정을 다시 재생 —
    `effective_trade_log` 를 자른 것) 또 만들지 않는다. 표식이 없으면 입력 리스트를 그대로 돌려준다."""
    have = {(str(t.get("ticker", "") or "").upper().strip(), str(t.get("date", ""))[:10])
            for t in trades or [] if str(t.get("type", "") or "").upper() == SPINOFF}
    extra: dict = {}
    for t in trades or []:
        tk = str(t.get("ticker", "") or "").upper().strip()
        for ex, f in t.get("spinoffs") or []:
            k = (tk, str(ex)[:10])
            if k not in have and k not in extra:
                extra[k] = {"id": SPINOFF_ID, "date": k[1], "ticker": tk, "type": SPINOFF,
                            "q": 0.0, "price": None, "factor": float(f), "origin": "spinoff"}
    if not extra:
        return trades
    return list(trades or []) + [extra[k] for k in sorted(extra)]


def replay_ledger(trades: list, market: str = "US") -> LedgerState:
    """원장 전체를 처음부터 재생한다. 보유·위반, 그리고 재생 일정(`schedule`)을 돌려준다.

    정렬은 (날짜, id) — 같은 날의 사건은 기록 순서대로다. CASH 행(예전 현금 기록)과
    티커가 빈 행은 건너뛴다. 계산 규칙: 단가가 비어 있으면 0, 수량 이상 매도는 0 으로
    자른다(그리고 위반으로 기록).

    `market` 은 지금 쓰지 않는다 — 호출자 호환으로 받는다 (예전에는 현금 허용치를 골랐다).
    스핀오프 표식이 있으면 원가 배분 사건(SPINOFF)을 끼워 재생하고 일정에도 싣는다 (`with_spinoffs`).
    """
    rows = [r for r in _normalized(with_spinoffs(trades)) if r["ticker"] and r["ticker"] != CASH_TICKER]
    rows.sort(key=lambda r: (r["date"], r["id"]))

    st = LedgerState(trades=sum(1 for r in rows if r["type"] != SPINOFF))
    for r in rows:
        t, typ, q = r["ticker"], r["type"], r["q"]
        px = r["price"] if r["price"] is not None else 0.0
        pos = st.positions.setdefault(t, Position())

        def _violation(held: float, short: float) -> None:
            st.violations.append(Violation(
                kind="position", date=r["date"], ticker=t,
                shortfall=short, held=held,
                trade_id=r["id"] or None, trade_type=typ, trade_ticker=t, trade_q=q,
            ))

        if typ == "ADD":
            held = pos.qty
            pos.cost += q * px
            pos.qty += q
            if pos.qty < -QTY_DUST:
                # 음수 수량 매수 — 검증이 생기기 전에 들어온 옛 기록 (P-1 "ADD -5")
                _violation(held, -pos.qty)
            if pos.qty <= QTY_DUST:
                pos.qty, pos.cost = 0.0, 0.0
        elif typ == "SOLD":
            if q > pos.qty + QTY_DUST:
                _violation(pos.qty, q - pos.qty)
            if q >= pos.qty - QTY_DUST:
                pos.qty, pos.cost = 0.0, 0.0          # 전량 매도 — 찌꺼기를 남기지 않는다
            elif pos.qty > 0:
                pos.cost *= (1.0 - q / pos.qty)
                pos.qty -= q
            else:
                pos.qty -= q                          # 옛 음수 매도 기록
        elif typ == "UPDATE":
            # 수량만 정정 — 주당 평단 유지 (test_update_keeps_the_cost_basis 의 관례)
            if pos.qty > 0:
                pos.cost = pos.cost / pos.qty * max(0.0, q)
            pos.qty = max(0.0, q)
        elif typ == "ADJUST":
            held = pos.qty
            pos.qty += q
            pos.cost += px
            if pos.qty < -QTY_DUST:
                _violation(held, -pos.qty)
            if pos.qty <= QTY_DUST:
                pos.qty, pos.cost = 0.0, 0.0
        elif typ == SPINOFF:
            # 원가 배분 — 넘어간 (1 − f) 몫의 원가가 손실 없이 포지션을 떠난다 (수량 그대로)
            pos.cost *= _num(r.get("factor")) or 1.0
        else:
            # 모르는 유형(검증이 생기기 전의 'FOO' 등). 일별 곡선도 건너뛴다.
            logger.debug("원장 재생: 모르는 거래 유형 %r (%s) 을 건너뛴다", typ, t)

    st.schedule = [{"id": r["id"], "date": r["date"], "ticker": r["ticker"], "type": r["type"],
                    "q": r["q"], "price": r["price"], "origin": r["origin"], "memo": r["memo"],
                    "split_ratio": r["split_ratio"], "q_raw": r["q_raw"], "price_raw": r["price_raw"],
                    **({"factor": r["factor"]} if r["type"] == SPINOFF else {})}
                   for r in rows]
    return st


def effective_trade_log(trades: list, market: str = "US") -> list[dict]:
    """일별 곡선·1DAY 가 재생할 사건 목록 — 검증(`replay_ledger`)과 **같은 순서**로.

    행은 `{id, date, ticker, type, q, price, origin, memo}` — 티커는 대문자, 유형은
    BUY→ADD · SELL→SOLD 로 정규화돼 있고 CASH 행은 빠져 있다. 예전에는 '나중 입금이
    앞선 부족분을 메운다' 규칙으로 날짜를 옮긴 입금 조각이 섞여 있었다 (현금 삭제로 없어졌다)."""
    return replay_ledger(trades, market).schedule


def new_violations(before: LedgerState, after: LedgerState,
                   market: str = "US") -> list[Violation]:
    """`after` 에서 **새로 생겼거나 더 나빠진** 위반만.

    이미 깨져 있던 옛 데이터(검증이 생기기 전의 기록)가 사용자를 잠그면 안 된다 —
    고치려는 쓰기까지 막힌다. 그래서 쓰기 전후의 위반을 (종류, 날짜, 종목) 키로
    대조한다. 같은 키라도 모자란 양이 더 커졌으면 새 위반으로 본다.
    """
    base = before.worst()
    out: list[Violation] = []
    seen: set = set()
    for v in after.violations:
        prev = base.get(v.key)
        if prev is not None and v.shortfall <= prev + QTY_DUST:
            continue
        if v.key in seen:
            continue
        seen.add(v.key)
        out.append(v)
    return out


# ── 옛 데이터 정합화 ───────────────────────────────────────────────────────────

def _avg_off(a: float, b: float) -> bool:
    """주당 평단이 '다르다' 고 볼 차이. 옛 증분 경로가 매수마다 평단을 4자리로
    반올림해 누적했기 때문에 재생값과 미세하게 갈린다 — 그걸 정정 거래로 남기면
    거래 내역에 의미 없는 줄이 생긴다."""
    return abs(a - b) > max(1e-3, 1e-6 * abs(b))


def reconciliation_records(trades: list, holdings: dict, market: str,
                           today: str, splits=None) -> list[dict]:
    """재생 결과가 지금 화면의 보유(holdings 행)와 다르면, 그 차이를 메우는 ADJUST 를
    만든다. **사용자가 보던 값을 그대로 지킨다.**

    원장 단일화 전의 데이터는 holdings 와 원장이 갈라져 있을 수 있다 (P-2 ✎ 수정,
    P-3 중복 등록). 그대로 재생 결과로 덮으면 사용자는 아무것도 안 했는데 보유가
    바뀌는 것을 본다. 그래서 첫 쓰기 때 한 번, 차이를 ADJUST 로 원장에 적고 그 위에
    쓰기를 얹는다. CASH 행은 보지 않는다 (현금은 없다).

    날짜는 오늘(시장 기준) — 원장에 오늘보다 늦은 옛 기록이 있으면 그 날짜 —
    다. 재생 순서의 맨 끝에 와야 재생 결과가 정확히 holdings 가 된다.

    `splits`(`services/splits.SplitInfo`)를 주면 `trades` 는 **원본**이고, 지금 단위로 바꿔 재생한다.
    holdings 행이 예전 분할 목록으로 맞춘 값이면(`splits.stale_holdings` — 마지막 쓰기 뒤에 분할이
    났다) 그 종목은 정정하지 않는다: 정정하면 예전 단위를 지키는 거래가 되어 환산을 되돌린다.
    정정 거래의 수량·원가는 지금 단위이고 날짜가 오늘이라 그 뒤 분할이 없다 — 환산되지 않는다.
    """
    stale: dict = {}
    if splits is not None:
        from backend.services.splits import stale_holdings
        stale = stale_holdings(trades, holdings, splits)
        trades = splits.adjust(trades)
    st = replay_ledger(trades, market)
    last = max([today] + [str(t.get("date", ""))[:10] for t in trades or []])
    recs: list[dict] = []

    hold = {}
    for k, v in (holdings or {}).items():
        ku = str(k).upper().strip()
        if ku and ku != CASH_TICKER and isinstance(v, dict):
            hold[ku] = v

    tickers = sorted(
        {t for t, p in st.positions.items() if round(p.qty, 6) > 0}
        | {t for t, v in hold.items() if _num(v.get("q")) > 0}
    )
    for t in tickers:
        if t in stale:
            continue                      # 분할 때문에 낡은 캐시 — sync_holdings 가 지금 단위로 다시 쓴다
        if splits is not None and not splits.checked(t):
            # 분할 이력을 모른다 — 캐시가 환산된 값인지 판단할 수 없다. 여기서 정정하면 '환산 없는 재생'
            # 과의 차이(분할 비율만큼)가 영구 거래로 남아, 이력을 다시 알게 되면 수량이 두 번 불어난다.
            logger.warning("원장 정합화 — %s 의 분할 이력을 몰라 정정 여부를 판단하지 않는다", t)
            continue
        hv = hold.get(t) or {}
        hq, havg = round(_num(hv.get("q")), 6), _num(hv.get("avg"))
        pos = st.positions.get(t) or Position()
        rq = round(pos.qty, 6)
        if hq <= 0 and rq <= 0:
            continue
        q_off = abs(hq - rq) > QTY_DUST
        a_off = hq > 0 and _avg_off(pos.avg if rq > 0 else 0.0, havg)
        if not (q_off or a_off):
            continue
        recs.append({
            "date": last, "ticker": t, "type": "ADJUST",
            "q": round(hq - rq, 6),
            "price": (hq * havg) - pos.cost,
            "memo": RECONCILE_MEMO,
            "origin": ORIGIN_RECONCILE,
        })
    return recs


# ── 재생 결과 → holdings ───────────────────────────────────────────────────────

# 저장하는 평단의 자릿수. 예전 4자리는 **화면 반올림 앞에서 한 번 더 반올림**한 셈이라
# 51주@180.12 + 50주@180.13 (정확히 180.124950…) 이 180.1250 으로 저장돼 $180.13 으로
# 1센트 높게 보였다 (검증 2026-11-30). 컬럼은 NUMERIC 이라(ISSUES P-15) 자릿수를 아낄
# 이유가 없다. 10자리는 재생(float)의 이진 꼬리(100.12499999999999)만 정리한다 —
# 사람이 친 값은 그 안에서 그대로 남는다 (180.255 → 180.255).
AVG_DP = 10
_AVG_TOL = 0.5 * 10 ** -AVG_DP


def stored_avg(pos: "Position") -> float:
    """holdings.avg_cost 에 쓸 평단 — 원가 합계 / 수량, 소수 AVG_DP 자리."""
    return round(pos.cost / pos.qty, AVG_DP) if pos.qty > 0 else 0.0


def sync_holdings(uid: str, market: str, state: LedgerState, holdings: dict, *,
                  sectors: "dict[str, str] | None" = None) -> dict:
    """holdings 행을 재생 결과와 같게 만든다. 바뀐 행만 쓴다.

    holdings 는 **원장의 캐시**다 — 읽기 경로(보유 표·지표·리포트)가 매번 재생하지
    않도록 둔다. 쓰는 곳은 여기 하나다.

    섹터는 기존 행의 것을 지킨다 (섹터는 원장에 없다). `sectors` 로 덮어쓸 수 있다.
    예전 CASH 행은 `portfolio_repo.get_holdings` 가 읽지 않고 `db/schema.py` 가 지운다.

    돌려주는 값: {"saved": [...], "deleted": [...]}
    """
    sectors = {k.upper(): v for k, v in (sectors or {}).items()}
    by_upper: dict[str, tuple[str, dict]] = {}
    for raw, row in (holdings or {}).items():
        ku = str(raw).upper().strip()
        if ku != CASH_TICKER and isinstance(row, dict):
            by_upper[ku] = (raw, row)

    want: dict[str, tuple[float, float]] = {}
    for t, pos in state.positions.items():
        q = round(pos.qty, 6)
        if q > 0:
            want[t] = (q, stored_avg(pos))

    saved, deleted = [], []
    for t, (q, avg) in sorted(want.items()):
        raw, cur = by_upper.get(t, (None, None))
        sector = sectors.get(t) or ((cur or {}).get("sector") if cur else None) or "Other"
        if raw is not None and raw != t:
            # 옛 경로가 소문자 등으로 저장한 행. 같은 종목을 두 행으로 두지 않는다.
            delete_holding(raw, uid, market=market)
            deleted.append(raw)
            cur = None
        if (cur is None or abs(_num(cur.get("q")) - q) > 5e-7
                or abs(_num(cur.get("avg")) - avg) > _AVG_TOL
                or (cur.get("sector") or "Other") != sector):
            save_holding(t, q, avg, sector, uid, market=market)
            saved.append(t)
    for t, (raw, _row) in sorted(by_upper.items()):
        if t not in want:
            delete_holding(raw, uid, market=market)
            deleted.append(raw)
    return {"saved": saved, "deleted": deleted}


def _recalculate_holding_from_trades(ticker: str, uid: str,
                                     market: str = "US",
                                     drop_when_no_trades: bool = False,
                                     splits=None) -> None:
    """한 종목의 보유를 원장 재생(`replay_ledger`)으로 다시 만든다. 수량 0 이면 삭제.

    라우터의 쓰기 경로는 이걸 부르지 않고 원장 전체를 재생해 holdings 전체를
    맞춘다 (`sync_holdings`). 이 함수는 한 종목만 보는 호출자(테스트·관리 도구)를
    위해 **같은 재생 규칙**을 쓴다 — 규칙이 두 벌이면 다시 갈라진다. 분할 환산도 같다
    (`splits` 를 안 주면 그 종목의 이력을 받는다 — 네트워크다, 락 밖에서 부른다).

    drop_when_no_trades 는 "이 종목의 거래가 방금 지워졌다" 는 뜻이다. 거래가 한
    건도 없는 종목은 (원장 단일화 전에) 직접 등록한 보유일 수 있어, 그 경우는
    호출자가 정한다:
      ① 거래 이력 없이 직접 등록한 보유 → 지우면 사용자가 입력한 보유가 사라진다.
      ② 매수 이력을 지워서 거래가 0건이 된 경우 → 남기면 근거 없는 보유가 된다.
    """
    if ticker.upper() == CASH_TICKER:
        return
    ticker = ticker.upper()
    trades = [t for t in get_trade_log(uid, market=market)
              if str(t.get("ticker", "")).upper() == ticker]
    if not trades:
        if drop_when_no_trades:
            delete_holding(ticker, uid, market=market)
        return

    if splits is None:
        from backend.services.splits import split_info
        splits = split_info([ticker])
    pos = replay_ledger(splits.adjust(trades), market).positions.get(ticker) or Position()
    existing = get_holdings(uid, market=market).get(ticker, {})
    sector = existing.get("sector", "Other")
    qty = round(pos.qty, 6)
    if qty <= 0:
        delete_holding(ticker, uid, market=market)
    else:
        save_holding(ticker, qty, stored_avg(pos), sector, uid, market=market)
