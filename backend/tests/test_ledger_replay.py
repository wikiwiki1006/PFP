"""
원장 재생(`services/cash_ledger.replay_ledger`) 의 규칙 — DB 없이.

운영자 결정 (2026-11-23 원장 단일화): 보유는 거래 원장을 재생한 결과로만 만들고,
모든 쓰기는 "모든 시점에서 보유 ≥ 0" 을 재생으로 검사한다. 현금은 없다 (운영자 결정
2026-12-03) — 예전 '현금 ≥ 0' 검사와 '나중 입금이 앞선 부족분을 메운다' 규칙을 재던 시험은
'CASH 행은 보유에 영향이 없다' · '현금 없이 산 매수는 위반이 아니다' 로 바꿨다.
쓰기 경로 전체(실DB)는 test_ledger_writes.py 에 있다.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from decimal import Decimal

import pytest

from backend.services import cash_ledger as cl


def _t(i, date, ticker, typ, q, price=None, **kw):
    return {"id": i, "date": date, "ticker": ticker, "type": typ, "q": q, "price": price, **kw}


def _dep(i, date, q):
    return _t(i, date, "CASH", "DEPOSIT", q, 1.0)


# ── 같은 종목 여러 줄 (P-3) ─────────────────────────────────────────────────────

def test_two_buys_of_the_same_ticker_add_up():
    """AAPL 20@180 + 5@220 → 25주 @188. 예전에는 보유를 티커 키로 덮어써 5주 @220 이 남았다."""
    st = cl.replay_ledger([
        _t(2, "2026-01-02", "AAPL", "ADD", 20, 180.0),
        _t(3, "2026-01-05", "AAPL", "ADD", 5, 220.0),
    ])
    pos = st.positions["AAPL"]
    assert pos.qty == 25
    assert pos.avg == pytest.approx(188.0)
    assert st.violations == []


# ── 현금은 없다 (2026-12-03) ────────────────────────────────────────────────────

def test_a_buy_without_any_deposit_is_not_a_violation():
    """예전에는 '현금이 음수' 위반이었다 — 매수는 이제 현금과 무관하다."""
    st = cl.replay_ledger([_t(1, "2026-01-03", "AAPL", "ADD", 1, 150.0)])
    assert st.violations == [] and st.positions["AAPL"].qty == 1


def test_leftover_cash_rows_do_not_touch_holdings():
    """정리(`db/schema.purge_cash_records`) 전에 남은 CASH 입출금 행은 재생이 건너뛴다 —
    있든 없든 보유와 일정(`schedule`)이 같다. 철자가 다른 ' cash ' 도 같다."""
    stock = [_t(2, "2026-01-02", "AAPL", "ADD", 10, 100.0),
             _t(4, "2026-02-02", "AAPL", "SOLD", 4, 120.0)]
    cash = [_dep(1, "2026-01-02", 1_000), _t(3, "2026-01-20", " cash ", "WITHDRAW", 50, 1.0),
            _t(5, "2026-03-01", "CASH", "DEPOSIT", 10, 1.0, origin="reconcile")]
    with_cash, without = cl.replay_ledger(stock + cash), cl.replay_ledger(stock)
    assert {t: (p.qty, p.cost) for t, p in with_cash.positions.items()} == \
           {t: (p.qty, p.cost) for t, p in without.positions.items()}
    assert with_cash.schedule == without.schedule
    assert with_cash.violations == [] and not hasattr(with_cash, "cash")


# ── 시점별 보유 (P-1·P-5) ───────────────────────────────────────────────────────

def test_a_sale_dated_before_its_buy_is_a_violation():
    """매수일보다 앞선 매도는 그 시점에 보유가 없다 (P-5). 현재 보유로 검사하면 통과한다."""
    st = cl.replay_ledger([
        _t(2, "2026-11-20", "MSFT", "ADD", 2, 400.0),
        _t(3, "2025-01-02", "MSFT", "SOLD", 1, 380.0),
    ])
    kinds = [(v.kind, v.ticker, v.date) for v in st.violations]
    assert ("position", "MSFT", "2025-01-02") in kinds


def test_moving_a_sale_before_the_buy_is_caught():
    """P-1 의 첫 재현: KO 매도일을 매수일 앞으로 당기면 주식이 돌아왔다. 재생은 그 매도를
    '미보유 매도' 로 본다."""
    ok = [_t(2, "2026-11-18", "KO", "ADD", 10, 60.0),
          _t(3, "2026-11-19", "KO", "SOLD", 10, 70.0)]
    moved = ok[:1] + [_t(3, "2026-11-17", "KO", "SOLD", 10, 70.0)]
    before, after = cl.replay_ledger(ok), cl.replay_ledger(moved)
    assert before.violations == []
    new = cl.new_violations(before, after)
    assert new and new[0].kind == "position" and new[0].ticker == "KO"


def test_a_negative_buy_is_a_violation():
    """P-1 의 둘째 재현: 매수 수량 −5 가 통과했다."""
    st = cl.replay_ledger([_t(2, "2026-11-02", "KO", "ADD", -5, 60.0)])
    assert any(v.kind == "position" for v in st.violations)


def test_same_day_events_replay_in_record_order():
    """같은 날짜 안에서는 기록 순서(id)다 — 같은 날 산 것을 같은 날 판다."""
    st = cl.replay_ledger([_t(2, "2026-01-05", "AAPL", "SOLD", 1, 110.0),
                           _t(1, "2026-01-05", "AAPL", "ADD", 1, 100.0)])
    assert st.violations == [] and st.positions["AAPL"].qty == 0


# ── 옛 위반은 잠그지 않는다 — 단, 더 나빠지면 막는다 ───────────────────────────

def test_an_existing_violation_does_not_lock_the_user_out():
    broken = [_t(2, "2026-01-03", "AAPL", "SOLD", 1, 150.0)]
    fixing = broken + [_t(3, "2026-01-04", "MSFT", "ADD", 1, 100.0)]
    assert cl.new_violations(cl.replay_ledger(broken), cl.replay_ledger(fixing)) == []


def test_making_an_existing_violation_worse_is_new():
    """이미 모자란 날에 더 많이 파는 것은 통과시키지 않는다."""
    broken = [_t(1, "2026-01-02", "AAPL", "ADD", 1, 100.0), _t(2, "2026-01-03", "AAPL", "SOLD", 2, 1.0)]
    worse = [_t(1, "2026-01-02", "AAPL", "ADD", 1, 100.0), _t(2, "2026-01-03", "AAPL", "SOLD", 5, 1.0)]
    new = cl.new_violations(cl.replay_ledger(broken), cl.replay_ledger(worse))
    assert new and new[0].kind == "position"


# ── 전량 매도 찌꺼기 (P-11) ─────────────────────────────────────────────────────

def test_selling_within_dust_of_the_holding_sells_everything():
    st = cl.replay_ledger([_t(2, "2026-01-02", "V", "ADD", 0.123456, 300.0),
                           _t(3, "2026-01-03", "V", "SOLD", 0.1234559, 310.0)])
    assert st.violations == []
    assert st.positions["V"].qty == 0 and "V" not in st.held()


def test_selling_the_rounded_display_value_is_still_an_oversell():
    """0.123456 주를 표의 0.1235 로 팔면 0.000044 주 초과다 — 그건 찌꺼기가 아니다.
    화면이 원값을 보내야 한다 (A2, P-11)."""
    st = cl.replay_ledger([_t(2, "2026-01-02", "V", "ADD", 0.123456, 300.0),
                           _t(3, "2026-01-03", "V", "SOLD", 0.1235, 310.0)])
    assert any(v.kind == "position" for v in st.violations)


# ── ADJUST — 보유 정정 (P-2) ────────────────────────────────────────────────────

def test_an_adjustment_moves_quantity_and_cost():
    st = cl.replay_ledger([_t(2, "2026-01-02", "AAPL", "ADD", 27, 185.78),
                           _t(3, "2026-11-23", "AAPL", "ADJUST", -19, 8 * 200 - 27 * 185.78)])
    pos = st.positions["AAPL"]
    assert pos.qty == pytest.approx(8)
    assert pos.avg == pytest.approx(200.0)


def test_an_adjustment_below_zero_is_a_violation():
    st = cl.replay_ledger([_t(2, "2026-01-02", "AAPL", "ADD", 2, 100.0),
                           _t(3, "2026-01-03", "AAPL", "ADJUST", -5, -500.0)])
    assert any(v.kind == "position" and v.trade_type == "ADJUST" for v in st.violations)


# ── 옛 데이터 정합화 ────────────────────────────────────────────────────────────

def test_reconciliation_makes_the_replay_equal_what_the_user_sees():
    """P-3 로 망가진 계정: 보유는 5주 @220, 원장은 25주. 정합화 거래(ADJUST)를 얹으면 재생이
    화면 값이 된다. 남은 CASH 보유 행은 보지 않는다 — 현금 정정 행을 만들지 않는다."""
    trades = [_t(2, "2026-01-02", "AAPL", "ADD", 20, 180.0),
              _t(3, "2026-01-02", "AAPL", "ADD", 5, 220.0)]
    holdings = {"AAPL": {"q": 5, "avg": 220.0}, "CASH": {"q": 250.0}, "MSFT": {"q": 3, "avg": 400.0}}
    recs = cl.reconciliation_records(trades, holdings, "US", "2026-11-23")
    assert {r["memo"] for r in recs} == {cl.RECONCILE_MEMO}
    assert {r["type"] for r in recs} == {"ADJUST"} and "CASH" not in {r["ticker"] for r in recs}
    st = cl.replay_ledger(trades + [{**r, "id": 100 + i} for i, r in enumerate(recs)])
    assert st.positions["AAPL"].qty == pytest.approx(5)
    assert st.positions["AAPL"].avg == pytest.approx(220.0)
    assert st.positions["MSFT"].qty == pytest.approx(3)      # 거래 없던 옛 보유도 남는다
    assert st.positions["MSFT"].avg == pytest.approx(400.0)


def test_reconciliation_is_quiet_when_nothing_differs():
    trades = [_t(2, "2026-01-02", "AAPL", "ADD", 2, 100.0)]
    holdings = {"AAPL": {"q": 2, "avg": 100.0}, "CASH": {"q": 800.0}}
    assert cl.reconciliation_records(trades, holdings, "US", "2026-11-23") == []


# ── 반올림은 화면의 금액 표기와 같다 (P-15, CLAUDE.md §2.4) ─────────────────

_SAMPLES = [15075.625, 1.005, 0.125, 2.675, 1234.565, 0.015, 99.995, 10.0, 0.0,
            993.107 * 385 + 195.2, 382541.395, 0.285, 1.115]


def test_money_rounding_matches_the_screens_money_format():
    """손으로 옮긴 기대값이 아니라 **진짜 node** 에 묻는다 (§2.4). 비교 대상은 화면의
    `formatMoney` 가 쓰는 `toLocaleString` 이다 — `toFixed` 가 아니다. 둘은 다르다
    (node: 1.005 → toFixed "1.00" · toLocaleString "1.01"). 화면은 사용자가 친 십진수를
    사사오입하고, 서버도 그래야 미리보기(등록 마법사 합계)와 응답이 같다."""
    node = shutil.which("node")
    if node is None:
        pytest.fail("node 가 없다 — 프론트 반올림과 대조할 수 없다 (npm run build 에도 필요하다)")
    js = (f"console.log(JSON.stringify({json.dumps(_SAMPLES)}.map(x => x.toLocaleString("
          "'en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2, useGrouping: false}))))")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    expected = json.loads(out.stdout)
    got = [str(cl.round_money(x, "US")) for x in _SAMPLES]
    assert got == expected
    assert str(cl.round_money(15075.625, "US")) == "15075.63"


def test_won_rounding_is_to_the_whole_won():
    assert cl.round_money(71916.5, "KR") == Decimal("71917")
    assert cl.round_money(-0.5, "KR") == Decimal("-1"), "사사오입은 0 에서 먼 쪽 (화면과 같다)"
