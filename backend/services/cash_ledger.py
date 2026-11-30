"""
services/cash_ledger.py
───────────────────────
거래 원장(trade_log) 재생 — 보유·현금의 **유일한 출처**.

운영자 결정 (2026-11-23, ISSUES "원장 단일화"): 보유와 현금은 거래 원장을
처음부터 재생한 결과로만 만든다. 모든 쓰기는

    입력 검증 → 거래 기록 → 그 사용자·시장의 원장 전체 재생
    → "모든 시점에서 보유 ≥ 0, 현금 ≥ 0" 검사 → 재생 결과로 holdings 다시 쓰기

를 한 트랜잭션에서 한다 (routers/portfolio.py `_ledger_write`). 예전에는 엔드포인트가
holdings 를 증분으로 고치고(`_adjust_cash`, `save_holding` 의 수량 계산) 일부 경로만
재생했다(현금은 재생하지 않았다). 두 방식이 섞여서
  · 거래를 고치면 돈이 생겼고 (P-1 — 매도일을 매수일 앞으로 당기면 주식이 돌아오고
    현금은 그대로),
  · 직접 쓴 값은 다음 재생 때 조용히 되돌아갔고 (P-2 — ✎ 수정),
  · 같은 종목 두 줄은 보유와 원장이 갈렸다 (P-3).
재생 규칙은 이 파일의 `replay_ledger` 하나다. 규칙이 바뀌면 여기만 본다 — 단,
자산곡선(`portfolio_calculator.build_equity_curve`·`build_return_pct_curve`)과
실현손익(`realized_pnl_from_log`)이 같은 유형을 따로 재생하므로 유형을 추가하면
그 셋도 같이 고친다 (ADJUST 가 그렇게 들어갔다). **사건의 날짜와 순서**(나중 입금이
앞선 부족분을 메우는 규칙)는 곡선이 따로 구현하지 않는다 — 이 재생이 만든 일정
(`effective_trade_log`)을 그대로 재생한다 (ISSUES N1).

## 거래 유형

    DEPOSIT   현금 +q
    WITHDRAW  현금 −q
    ADD/BUY   수량 +q, 원가 +q·p, 현금 −q·p
    SOLD/SELL 수량 −q, 원가는 매도 비율만큼 감소(이동평균), 현금 +q·p
    UPDATE    (옛 서버 유형) 수량을 q 로 — 주당 평단 유지
    ADJUST    (서버 전용, 2026-11-23) 보유 정정: 수량 += q (음수 가능), 원가 += price
              — price 는 **원가 합계의 변화량**(음수 가능). 현금과 무관하다.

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

# 같은 날짜 안의 순서. 그날 들어온 입금은 그날 매수보다 먼저, 그날 출금은 그날
# 매매보다 뒤에 둔다 — 사용자가 같은 날 입금하고 산 것을 "현금 부족" 으로 막지
# 않기 위해서다. 그 밖에는 기록 순서(id)를 따른다.
_RANK = {"DEPOSIT": 0, "WITHDRAW": 2}

_TYPE_ALIASES = {"BUY": "ADD", "SELL": "SOLD"}

RECONCILE_MEMO = "원장 정정 — 기존 보유값 유지"
RECONCILE_CASH_MEMO = "원장 정정"


def cash_quantum(market: str) -> Decimal:
    """현금을 저장할 단위. 원화는 1원, 그 밖은 1센트."""
    return Decimal("1") if market == "KR" else Decimal("0.01")


def cash_tolerance(market: str) -> Decimal:
    """현금이 '같다' 고 볼 차이. 저장 단위의 절반이다."""
    return Decimal("0.5") if market == "KR" else Decimal("0.005")


def dec(x) -> Decimal:
    """float → **사용자가 친 십진수**. 가장 짧은 십진 표기(`repr`)로 읽는다.

    화면은 금액을 그렇게 읽는다 — `formatMoney`(`toLocaleString`)도, 등록 마법사의
    합계(`lib/portfolioInput.moneyTotal`)도 `String(x)` 의 십진수를 사사오입한다
    (node 실측: 1.005 → "1.01", 2.675 → "2.68"). `Decimal(x)` 로 이진수 값을 정확히
    옮기면 1.00499… 이 되어 1.00 으로 내려가고, 993.107 × $385 + $195.20 의 미리보기
    $382,541.40 이 서버에서 $382,541.39 가 됐다 (A2 대조 4,001건 중 20건, ISSUES P-15).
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


_dec = dec      # 아래 재생 코드가 쓰는 이름


def round_cash(value, market: str) -> Decimal:
    """현금 반올림 — 그 시장 자리로 **사사오입**(ROUND_HALF_UP, 0 에서 먼 쪽).

    값은 `dec()` 로 읽은 십진수다 (화면과 같은 값에 같은 규칙). 파이썬 `round()` 는
    짝수 쪽으로 내려 15,075.625 가 .62 가 됐다 (마법사 미리보기 .63 과 불일치, P-15)."""
    return dec(value).quantize(cash_quantum(market), rounding=ROUND_HALF_UP)


def _num(x) -> float:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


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
    """재생 중 한 시점의 불가능한 상태.

    kind      "position" (보유보다 많이 팔았다·정정했다) | "cash" (현금이 음수)
    date      그 사건의 (재생상) 날짜
    ticker    position 이면 종목, cash 면 "CASH"
    shortfall 모자란 양 (주 / 통화)
    held      그 사건 직전의 보유 수량 / 현금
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
    trade_amount: float        # 그 사건이 현금에서 뺀 금액 (cash 위반일 때)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.date, self.ticker)


@dataclass
class LedgerState:
    positions: dict[str, Position] = field(default_factory=dict)
    cash: Decimal = Decimal(0)
    violations: list[Violation] = field(default_factory=list)
    trades: int = 0
    # 재생이 **실제로 쓴** 사건 목록 — 날짜는 재생상 날짜(당겨진 입금 조각 포함),
    # 순서는 재생 순서다. 자산곡선 둘이 이걸 그대로 재생한다 (`effective_trade_log`).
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
        })
    return rows


def _is_deposit(r: dict) -> bool:
    return r["ticker"] == "CASH" and r["type"] == "DEPOSIT"


def _order_key(r: dict) -> tuple:
    """재생 순서: (재생상 날짜, 순위, id, 조각 번호). 순위는 `_RANK`."""
    return (r["eff"], _RANK.get(r["type"], 1) if r["ticker"] == "CASH" else 1,
            r["id"], r.get("piece", 0))


def replay_ledger(trades: list, market: str = "US") -> LedgerState:
    """원장 전체를 처음부터 재생한다. 보유·현금·위반, 그리고 재생 일정(`schedule`)을 돌려준다.

    정렬은 (날짜, 순위, id) — 순위는 입금 0 · 매매 1 · 출금 2 (`_RANK`).

    ## 나중 입금이 앞선 부족분을 메운다 — **모자란 만큼만, 모자란 날로**

    첫 주식 거래일 이후 어느 시점에 현금이 모자라면(과거 날짜의 매수, 그 뒤 출금),
    **그 뒤에 기록된 입금**에서 모자란 만큼만 떼어 그 시점으로 당긴다 (가장 가까운
    입금부터). 사용자가 과거에 산 주식을 기록하면서 현금은 오늘 날짜로 넣는 일이
    흔하다 — 그 돈이 그 매수를 치렀다고 본다. 당겨 올 입금이 없으면 위반이다.
    첫 주식 거래 전(현금만 오가는 구간)의 출금은 당기지 않는다.

    예전 규칙은 "첫 주식 거래일보다 늦은 입금은 **전부** 첫 주식 거래일로" 였고,
    `build_return_pct_curve`(TWRR·화면 곡선)는 그 보정 없이 음수 현금을 '암묵적 입금'
    으로 메웠다. 두 규칙이 갈려 총자산(재생)과 곡선 마지막 점이 그 매수금만큼
    달랐다 — 오늘 $10,000 입금 + 2025-06-02 AAPL $2,000 매수 → 총자산 $11,515.66,
    곡선 $13,515.66 (곡선에 없던 $2,000 입금이 생겼다, ISSUES N1). 그래서 규칙을
    여기 하나로 두고 두 곡선이 이 재생의 `schedule` 을 그대로 재생한다
    (`effective_trade_log`).

    **검증 결과는 예전 규칙과 같다.** 시점 t 에서 당길 수 있는 최대치는 '**t 뒤의 입금
    전부**' 이고, 예전 규칙이 t 에 준 현금이 정확히 그 값이었다 — 그래서 어떤 이력이
    위반인지, 모자란 양이 얼마인지, 최종 현금이 얼마인지는 바뀌지 않는다. 바뀌는 것은
    곡선이다: 예전 `build_equity_curve` 는 나중 입금 전액을 첫 거래일로 옮겨, 실제로는
    없던 현금이 몇 달씩 계좌에 있는 것처럼 그렸다(수익률이 그만큼 희석된다). 이제는
    모자란 만큼만, 모자란 날로 옮긴다. 당겨진 조각은 그 날의 **외부 입금**이다 —
    TWRR 에서는 그 날의 현금흐름이지 성과가 아니다.

    계산 규칙은 자산곡선과 같은 관례를 따른다: 출금·입금은 부호 그대로(`q`),
    단가가 비어 있으면 0, 수량 이상 매도는 0 으로 자른다(그리고 위반으로 기록).
    """
    rows = _normalized(trades)
    tol = cash_tolerance(market)

    stock_dates = [r["date"] for r in rows if r["ticker"] not in ("CASH", "")]
    first_stock = min(stock_dates) if stock_dates else None

    for r in rows:
        r["eff"] = r["date"]
    rows.sort(key=_order_key)

    # 앞으로 올 입금 — 모자란 현금을 당겨 올 수 있는 돈 (재생 순서대로).
    # `left` 는 아직 제자리에 남은 몫이다. 그 입금 차례가 오면 남은 몫만 들어온다.
    deposits: list[tuple[int, dict]] = []
    for i, r in enumerate(rows):
        if _is_deposit(r):
            r["left"] = _dec(r["q"])
            deposits.append((i, r))
    moved: list[dict] = []       # 당겨진 입금 조각
    nxt = 0                      # deposits 탐색 시작점 — 지나간 입금·다 쓴 입금은 다시 안 본다

    def _fund(i: int, r: dict, need: Decimal) -> Decimal:
        """i 번째 사건(r)의 부족분 `need` 를 그 뒤 입금에서 떼어 r 의 날짜로 당긴다."""
        nonlocal nxt
        got = Decimal(0)
        while got < need:
            while nxt < len(deposits) and (deposits[nxt][0] <= i or deposits[nxt][1]["left"] <= 0):
                nxt += 1
            if nxt >= len(deposits):
                break
            dep = deposits[nxt][1]
            take = min(dep["left"], need - got)
            dep["left"] -= take
            got += take
            last = moved[-1] if moved else None
            if last is not None and last["id"] == dep["id"] and last["eff"] == r["eff"]:
                last["amount"] += take               # 같은 날 같은 입금에서 또 — 한 조각으로
            else:
                moved.append({"id": dep["id"], "eff": r["eff"], "ticker": "CASH",
                              "type": "DEPOSIT", "price": dep["price"], "amount": take,
                              "moved_from": dep["date"], "piece": len(moved) + 1})
        return got

    def _cover(i: int, r: dict) -> Decimal:
        """현금이 허용치 아래면 나중 입금으로 메운다. 메운 금액을 돌려준다."""
        if cash < -tol and first_stock is not None and r["eff"] >= first_stock:
            return _fund(i, r, -cash)
        return Decimal(0)

    st = LedgerState(trades=len(rows))
    cash = Decimal(0)

    def _cash_check(r, amount: Decimal, before: Decimal) -> None:
        if cash < -tol:
            st.violations.append(Violation(
                kind="cash", date=r["eff"], ticker="CASH",
                shortfall=float(-cash), held=float(before),
                trade_id=r["id"] or None, trade_type=r["type"],
                trade_ticker=r["ticker"], trade_q=r["q"], trade_amount=float(amount),
            ))

    for i, r in enumerate(rows):
        t, typ, q = r["ticker"], r["type"], r["q"]
        px = r["price"] if r["price"] is not None else 0.0
        if not t:
            continue
        if t == "CASH":
            if typ == "DEPOSIT":
                cash += r["left"]                # 앞으로 당겨진 몫은 이미 들어갔다
            elif typ == "WITHDRAW":
                before = cash
                cash -= _dec(q)
                got = _cover(i, r)
                cash += got
                # '그 시점 보유' 는 당겨 올 수 있던 돈까지 — 예전 규칙의 그 시점 현금과 같다
                _cash_check(r, _dec(q), before + got)
            continue

        pos = st.positions.setdefault(t, Position())

        def _position_violation(held: float, short: float) -> None:
            st.violations.append(Violation(
                kind="position", date=r["eff"], ticker=t,
                shortfall=short, held=held,
                trade_id=r["id"] or None, trade_type=typ, trade_ticker=t,
                trade_q=q, trade_amount=0.0,
            ))

        if typ == "ADD":
            amount = _dec(q) * _dec(px)
            before = cash
            held = pos.qty
            pos.cost += q * px
            pos.qty += q
            cash -= amount
            got = _cover(i, r)
            cash += got
            _cash_check(r, amount, before + got)
            if pos.qty < -QTY_DUST:
                # 음수 수량 매수 — 검증이 생기기 전에 들어온 옛 기록 (P-1 "ADD -5")
                _position_violation(held, -pos.qty)
            if pos.qty <= QTY_DUST:
                pos.qty, pos.cost = 0.0, 0.0
        elif typ == "SOLD":
            if q > pos.qty + QTY_DUST:
                _position_violation(pos.qty, q - pos.qty)
            if q >= pos.qty - QTY_DUST:
                pos.qty, pos.cost = 0.0, 0.0          # 전량 매도 — 찌꺼기를 남기지 않는다
            elif pos.qty > 0:
                pos.cost *= (1.0 - q / pos.qty)
                pos.qty -= q
            else:
                pos.qty -= q                          # 옛 음수 매도 기록 — 곡선과 같은 관례
            cash += _dec(q) * _dec(px)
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
                st.violations.append(Violation(
                    kind="position", date=r["eff"], ticker=t,
                    shortfall=-pos.qty, held=held,
                    trade_id=r["id"] or None, trade_type=typ, trade_ticker=t,
                    trade_q=q, trade_amount=0.0,
                ))
            if pos.qty <= QTY_DUST:
                pos.qty, pos.cost = 0.0, 0.0
        else:
            # 모르는 유형(검증이 생기기 전의 'FOO' 등). 자산곡선도 건너뛴다.
            logger.debug("원장 재생: 모르는 거래 유형 %r (%s) 을 건너뛴다", typ, t)

    st.cash = cash
    st.schedule = _schedule(rows, moved)
    return st


def _schedule(rows: list[dict], moved: list[dict]) -> list[dict]:
    """재생이 쓴 사건 목록 — 자산곡선이 그대로 재생할 모양으로.

    `date` 는 재생상 날짜다. 당겨진 입금 조각은 `moved_from` 에 원래 입금일을 단다.
    일부만 당겨진 입금은 남은 몫만 제자리에 남는다 (전부 당겨졌으면 제자리 행이 없다).
    """
    out: list[dict] = []
    for r in rows:
        q = r["q"]
        if _is_deposit(r) and r["left"] != _dec(q):
            if r["left"] == 0:
                continue
            q = float(r["left"])
        out.append({"id": r["id"], "eff": r["eff"], "ticker": r["ticker"], "type": r["type"],
                    "q": q, "price": r["price"], "moved_from": None, "piece": 0})
    for m in moved:
        out.append({"id": m["id"], "eff": m["eff"], "ticker": "CASH", "type": "DEPOSIT",
                    "q": float(m["amount"]), "price": m["price"],
                    "moved_from": m["moved_from"], "piece": m["piece"]})
    out.sort(key=_order_key)
    return [{"id": r["id"], "date": r["eff"], "ticker": r["ticker"], "type": r["type"],
             "q": r["q"], "price": r["price"], "moved_from": r["moved_from"]} for r in out]


def effective_trade_log(trades: list, market: str = "US") -> list[dict]:
    """자산곡선이 재생할 사건 목록 — 검증(`replay_ledger`)이 **실제로 쓴** 날짜·순서 그대로.

    `build_equity_curve`·`build_return_pct_curve` 가 원장을 직접 읽지 않고 이걸 읽는다.
    규칙(나중 입금이 앞선 부족분을 메운다)을 곡선마다 다시 구현하면 다시 갈린다
    (ISSUES N1: 총자산 $11,515.66 · 곡선 $13,515.66). 행은
    `{id, date, ticker, type, q, price, moved_from}` — 티커는 대문자, 유형은
    BUY→ADD · SELL→SOLD 로 정규화돼 있다. `moved_from` 이 있으면 그 날짜의 입금에서
    당겨 온 조각이다."""
    return replay_ledger(trades, market).schedule


def new_violations(before: LedgerState, after: LedgerState,
                   market: str = "US") -> list[Violation]:
    """`after` 에서 **새로 생겼거나 더 나빠진** 위반만.

    이미 깨져 있던 옛 데이터(검증이 생기기 전의 기록)가 사용자를 잠그면 안 된다 —
    고치려는 쓰기까지 막힌다. 그래서 쓰기 전후의 위반을 (종류, 날짜, 종목) 키로
    대조한다. 같은 키라도 모자란 양이 더 커졌으면 새 위반으로 본다 — 안 그러면
    이미 음수인 날에 출금을 얼마든지 더 얹을 수 있다.
    """
    tol_cash = float(cash_tolerance(market))
    base = before.worst()
    out: list[Violation] = []
    seen: set = set()
    for v in after.violations:
        tol = tol_cash if v.kind == "cash" else QTY_DUST
        prev = base.get(v.key)
        if prev is not None and v.shortfall <= prev + tol:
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
                           today: str) -> list[dict]:
    """재생 결과가 지금 화면의 보유·현금(holdings 행)과 다르면, 그 차이를 메우는
    거래를 만든다. **사용자가 보던 값을 그대로 지킨다.**

    원장 단일화 전의 데이터는 holdings 와 원장이 갈라져 있을 수 있다 (P-2 ✎ 수정,
    P-3 중복 등록, 증분 현금 조정). 그대로 재생 결과로 덮으면 사용자는 아무것도
    안 했는데 보유가 바뀌는 것을 본다. 그래서 첫 쓰기 때 한 번, 차이를
    ADJUST(종목)·DEPOSIT/WITHDRAW(현금)로 원장에 적고 그 위에 쓰기를 얹는다.

    날짜는 오늘(시장 기준) — 원장에 오늘보다 늦은 옛 기록이 있으면 그 날짜 —
    다. 재생 순서의 맨 끝에 와야 재생 결과가 정확히 holdings 가 된다.
    """
    st = replay_ledger(trades, market)
    last = max([today] + [str(t.get("date", ""))[:10] for t in trades or []])
    recs: list[dict] = []

    hold = {}
    for k, v in (holdings or {}).items():
        ku = str(k).upper().strip()
        if ku and isinstance(v, dict):
            hold[ku] = v

    tickers = sorted(
        {t for t, p in st.positions.items() if round(p.qty, 6) > 0}
        | {t for t, v in hold.items() if t != "CASH" and _num(v.get("q")) > 0}
    )
    for t in tickers:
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

    h_cash = _dec((hold.get("CASH") or {}).get("q")) if "CASH" in hold else Decimal(0)
    r_cash = round_cash(st.cash, market)
    diff = h_cash - r_cash
    if abs(diff) > cash_tolerance(market):
        recs.append({
            "date": last, "ticker": "CASH",
            "type": "DEPOSIT" if diff > 0 else "WITHDRAW",
            "q": float(abs(diff)), "price": 1.0,
            "memo": RECONCILE_CASH_MEMO,
            "origin": ORIGIN_RECONCILE,     # 1DAY 가 메모 대신 이걸로 알아본다 (price_series)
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
                  keep_cash_row: bool = False,
                  sectors: "dict[str, str] | None" = None) -> dict:
    """holdings 행을 재생 결과와 같게 만든다. 바뀐 행만 쓴다.

    holdings 는 이제 **원장의 캐시**다 — 읽기 경로(보유 표·지표·리포트)가 매번
    재생하지 않도록 둔다. 쓰는 곳은 여기 하나다.

    섹터는 기존 행의 것을 지킨다 (섹터는 원장에 없다). `sectors` 로 덮어쓸 수 있다.
    현금 행은 현금이 0 이 아니거나, 이미 있었거나, `keep_cash_row` 일 때 둔다 —
    전부 출금해 0 이 된 현금 행을 지우면 화면이 '포트폴리오 없음' 으로 바뀐다.

    돌려주는 값: {"saved": [...], "deleted": [...], "cash": float}
    """
    sectors = {k.upper(): v for k, v in (sectors or {}).items()}
    by_upper: dict[str, tuple[str, dict]] = {}
    for raw, row in (holdings or {}).items():
        ku = str(raw).upper().strip()
        if ku != "CASH" and isinstance(row, dict):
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

    cash_dec = round_cash(state.cash, market)
    cash = float(cash_dec)
    cur_cash = (holdings or {}).get("CASH")
    if cash != 0 or cur_cash is not None or keep_cash_row:
        if not isinstance(cur_cash, dict) or dec(cur_cash.get("q")) != cash_dec:
            # 재생의 Decimal 을 그대로 저장한다 (NUMERIC, ISSUES P-15). float 로 넘기면
            # 유효숫자 15자리를 넘는 금액이 이진수로 한 번 더 깎인다.
            save_holding("CASH", cash_dec, 1.0, "Cash", uid, market=market)
            saved.append("CASH")
    return {"saved": saved, "deleted": deleted, "cash": cash}


# ── 옛 증분 헬퍼 ───────────────────────────────────────────────────────────────
#
# 아래 넷은 원장 단일화 전의 증분 경로다. **라우터는 더 이상 부르지 않는다** —
# 보유·현금은 `replay_ledger` → `sync_holdings` 로만 쓴다. 남겨 둔 이유는
# test_market_isolation 이 이 이름들의 시그니처(market 인자)를 검사하고,
# test_trade_delete_holding·test_update_keeps_the_cost_basis 가
# `_recalculate_holding_from_trades` 를 재생 경로로 부르기 때문이다. 새 코드에서
# `_adjust_cash` 를 부르지 않는다 — 원장에 없는 현금이 생긴다 (P-1·P-14).

def _cash_event_delta(trade_type: str, q: float) -> float:
    """CASH 입출금 이벤트의 잔고 변화량. DEPOSIT → +q, WITHDRAW → -q."""
    t = str(trade_type).upper()
    if t == "DEPOSIT":
        return +abs(q)
    if t == "WITHDRAW":
        return -abs(q)
    return 0.0


def _revert_cash_event(uid: str, trade_type: str, q: float,
                       market: str = "US") -> None:
    """(옛 경로) 삭제된 CASH 입출금 이벤트를 잔고에서 되돌린다."""
    d = _cash_event_delta(trade_type, q)
    if d:
        _adjust_cash(uid, -d, market=market)


def _cash_delta(trade_type: str, q: float, price: float) -> float:
    """거래 유형에 따른 현금 변화량 반환. BUY → 음수(차감), SELL → 양수(증가)."""
    t = trade_type.upper()
    if t in ("ADD", "BUY"):
        return -(q * price)
    if t in ("SOLD", "SELL"):
        return +(q * price)
    return 0.0


def _adjust_cash(uid: str, delta: float, market: str = "US") -> None:
    """(옛 경로) CASH 잔고에 delta 를 가감. **원장에 기록하지 않는다** — 그래서 쓰지 않는다.

    market 은 반드시 넘겨야 한다. 미국·한국 포트폴리오는 CASH 행까지 따로
    관리되므로, 이 값을 빠뜨리면 한국 거래가 미국 현금을 건드린다.
    """
    if abs(delta) < 0.001:
        return
    holdings_ = get_holdings(uid, market=market)
    cash_h = holdings_.get("CASH")
    if cash_h is None:
        if delta > 0:
            save_holding("CASH", round(delta, 2), 1.0, "Cash", uid, market=market)
        return
    cur = float(cash_h.get("q", 0)) if isinstance(cash_h, dict) else float(cash_h or 0)
    save_holding("CASH", round(cur + delta, 2), 1.0, "Cash", uid, market=market)


def _recalculate_holding_from_trades(ticker: str, uid: str,
                                     market: str = "US",
                                     drop_when_no_trades: bool = False) -> None:
    """한 종목의 보유를 원장 재생(`replay_ledger`)으로 다시 만든다. 수량 0 이면 삭제.

    라우터의 쓰기 경로는 이걸 부르지 않고 원장 전체를 재생해 holdings 전체를
    맞춘다 (`sync_holdings`). 이 함수는 한 종목만 보는 호출자(테스트·관리 도구)를
    위해 **같은 재생 규칙**을 쓴다 — 규칙이 두 벌이면 다시 갈라진다.

    drop_when_no_trades 는 "이 종목의 거래가 방금 지워졌다" 는 뜻이다. 거래가 한
    건도 없는 종목은 (원장 단일화 전에) 직접 등록한 보유일 수 있어, 그 경우는
    호출자가 정한다:
      ① 거래 이력 없이 직접 등록한 보유 → 지우면 사용자가 입력한 보유가 사라진다.
      ② 매수 이력을 지워서 거래가 0건이 된 경우 → 남기면 근거 없는 보유가 된다.
    """
    if ticker.upper() == "CASH":
        return
    ticker = ticker.upper()
    trades = [t for t in get_trade_log(uid, market=market)
              if str(t.get("ticker", "")).upper() == ticker]
    if not trades:
        if drop_when_no_trades:
            delete_holding(ticker, uid, market=market)
        return

    pos = replay_ledger(trades, market).positions.get(ticker) or Position()
    existing = get_holdings(uid, market=market).get(ticker, {})
    sector = existing.get("sector", "Other")
    qty = round(pos.qty, 6)
    if qty <= 0:
        delete_holding(ticker, uid, market=market)
    else:
        save_holding(ticker, qty, stored_avg(pos), sector, uid, market=market)
