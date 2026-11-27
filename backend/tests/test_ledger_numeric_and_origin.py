"""
금액 컬럼 NUMERIC (ISSUES P-15 나머지) · 거래 출처 표식 `trade_log.origin` (2026-11-27).

① `holdings.qty/avg_cost` · `trade_log.qty/price` 가 float8 이라, 재생이 Decimal 로 맞춘
   현금이 저장 때 다시 이진수로 깎였다 ($10조 + $1,755,999.10 → 10000001755999.099609375).
   이제 NUMERIC 이고 쓰기는 Decimal(재생 값 그대로, 또는 `repr` 의 십진수)이다. 읽기는
   float 로 돌려준다 — 이 값을 쓰는 쪽이 전부 float 산술이다.
② 1DAY 분모가 '보유 등록' 짝과 '원장 정정' 행을 **메모 문자열**로 알아봤다. 사용자가
   입금 메모에 '원장 정정' 이라고 쓰면 그 입금이 입출금에서 빠졌고, 등록 입금의 메모를
   고치면 짝이 깨졌다. 이제 서버가 만든 행은 `origin` 을 달고, 메모는 표식 없는 옛 행에만
   쓴다.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import backend.db as db
from backend.db import portfolio_repo as repo
from backend.services import cash_ledger as cl
from backend.services.price_series import _reconcile_cash_ids, _registration_deposit_ids


def _t(i, date, ticker, typ, q, price=1.0, memo=None, **extra):
    return {"id": i, "date": date, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": memo, **extra}


# ── ② 원장 정정: 표식이 있으면 메모를 보지 않는다 ───────────────────────────────

def test_a_user_deposit_memo_reading_reconcile_is_still_a_deposit():
    rows = [_t(1, "2026-11-20", "CASH", "DEPOSIT", 1_000.0, memo=cl.RECONCILE_CASH_MEMO,
               origin="user")]
    assert _reconcile_cash_ids(rows) == frozenset()


def test_a_reconcile_row_is_found_by_its_origin_even_with_another_memo():
    rows = [_t(2, "2026-11-20", "CASH", "DEPOSIT", 50_000.0, memo="사용자가 고친 메모",
               origin="reconcile")]
    assert _reconcile_cash_ids(rows) == frozenset({2})


def test_legacy_rows_without_origin_still_use_the_memo():
    rows = [_t(3, "2026-11-20", "CASH", "DEPOSIT", 50_000.0, memo=cl.RECONCILE_CASH_MEMO),
            _t(4, "2026-11-20", "CASH", "DEPOSIT", 50_000.0, memo=cl.RECONCILE_CASH_MEMO,
               origin=None),
            _t(5, "2026-11-20", "CASH", "DEPOSIT", 1.0, memo="그냥 입금")]
    assert _reconcile_cash_ids(rows) == frozenset({3, 4})


def test_reconciliation_records_carry_the_reconcile_origin():
    holdings = {"AAPL": {"q": 10, "avg": 100.0}, "CASH": {"q": 500.0}}
    recs = cl.reconciliation_records([], holdings, "US", "2026-11-27")
    assert {r["ticker"] for r in recs} == {"AAPL", "CASH"}
    assert all(r.get("origin") == repo.ORIGIN_RECONCILE for r in recs), recs


# ── ② 보유 등록: 짝은 표식으로 ──────────────────────────────────────────────────

_DAY = "2026-11-25"


def test_a_registration_pair_survives_a_memo_edit():
    rows = [_t(3, _DAY, "CASH", "DEPOSIT", 4_000.0, memo="메모를 고쳤다", origin="registration"),
            _t(4, _DAY, "MSFT", "ADD", 10, 400.0, memo="보유 등록", origin="registration")]
    assert _registration_deposit_ids(rows, "US") == frozenset({3})


def test_a_user_deposit_that_looks_like_a_registration_is_a_deposit():
    """사용자가 직접 입금하고 같은 날 같은 금액을 샀다 — 메모가 '○○ 보유 등록' 이어도
    현금 중립이 아니다 (예전에는 짝으로 빠졌다)."""
    rows = [_t(3, _DAY, "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록", origin="user"),
            _t(4, _DAY, "MSFT", "BUY", 10, 400.0, memo=None, origin="user")]
    assert _registration_deposit_ids(rows, "US") == frozenset()


def test_a_registration_deposit_pairs_only_with_a_registration_buy():
    rows = [_t(3, _DAY, "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록", origin="registration"),
            _t(4, _DAY, "MSFT", "ADD", 10, 400.0, origin="user")]        # 사용자 매수
    assert _registration_deposit_ids(rows, "US") == frozenset()
    # 금액을 고쳤으면 짝이 아니다
    edited = [_t(3, _DAY, "CASH", "DEPOSIT", 4_100.0, origin="registration"),
              _t(4, _DAY, "MSFT", "ADD", 10, 400.0, origin="registration")]
    assert _registration_deposit_ids(edited, "US") == frozenset()
    # 같은 날 같은 금액 등록 둘 — 하나씩 짝
    two = [_t(3, _DAY, "CASH", "DEPOSIT", 4_000.0, origin="registration"),
           _t(4, _DAY, "MSFT", "ADD", 10, 400.0, origin="registration"),
           _t(5, _DAY, "CASH", "DEPOSIT", 4_000.0, origin="registration"),
           _t(6, _DAY, "AAPL", "ADD", 20, 200.0, origin="registration"),
           _t(7, _DAY, "CASH", "DEPOSIT", 4_000.0, origin="registration")]   # 짝 없음
    assert _registration_deposit_ids(two, "US") == frozenset({3, 5})


def test_legacy_registration_rows_still_pair_by_memo():
    rows = [_t(3, _DAY, "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록"),
            _t(4, _DAY, "MSFT", "ADD", 10, 400.0, memo="보유 등록")]
    assert _registration_deposit_ids(rows, "US") == frozenset({3})


# ── ① 저장 경계 (모킹) ──────────────────────────────────────────────────────────

class _Cur:
    def __init__(self, sink):
        self.sink = sink

    def execute(self, sql, params=None):
        self.sink.append((" ".join(sql.split()), list(params or [])))

    def fetchone(self):
        return (77,)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, sink):
        self.sink = sink

    def cursor(self):
        return _Cur(self.sink)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def sink(monkeypatch):
    calls: list = []
    monkeypatch.setattr(repo, "is_available", lambda: True)
    monkeypatch.setattr(repo, "get_conn", lambda: _Conn(calls))
    return calls


def test_writes_pass_decimals_as_typed(sink):
    repo.add_trade({"date": "2026-11-20", "ticker": "CASH", "type": "DEPOSIT",
                    "q": 1.005, "price": 1.0}, "u1", market="US")
    repo.save_holding("CASH", Decimal("10000001755999.10"), 1.0, "Cash", "u1", market="US")
    (_, trade_params), (_, hold_params) = sink
    assert Decimal("1.005") in trade_params           # repr 의 십진수 — Decimal(1.005) 가 아니다
    assert Decimal("10000001755999.10") in hold_params
    assert not any(isinstance(p, float) for p in trade_params + hold_params), (trade_params,
                                                                              hold_params)


def test_add_trade_marks_user_rows_and_refuses_unknown_origins(sink):
    repo.add_trade({"date": "2026-11-20", "ticker": "CASH", "type": "DEPOSIT", "q": 1},
                   "u1", market="US")
    sql, params = sink[0]
    assert "origin" in sql and params[-1] == repo.ORIGIN_USER
    with pytest.raises(ValueError):
        repo.add_trade({"date": "2026-11-20", "ticker": "CASH", "type": "DEPOSIT", "q": 1,
                        "origin": "admin"}, "u1", market="US")
    with pytest.raises(ValueError):
        repo.add_trade({"date": "2026-11-20", "ticker": "CASH", "type": "DEPOSIT",
                        "q": float("nan")}, "u1", market="US")


# ── 실DB ───────────────────────────────────────────────────────────────────────

def test_the_money_columns_are_numeric_and_origin_exists(live_db):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
                       WHERE table_schema = current_schema()
                         AND table_name IN ('holdings', 'trade_log')
                         AND column_name IN ('qty', 'avg_cost', 'price', 'origin')""")
        got = {(t, c): d for t, c, d in cur.fetchall()}
    assert got == {("holdings", "qty"): "numeric", ("holdings", "avg_cost"): "numeric",
                   ("trade_log", "qty"): "numeric", ("trade_log", "price"): "numeric",
                   ("trade_log", "origin"): "text"}, got


@pytest.fixture
def uid(db_uid, monkeypatch):
    from backend.routers import portfolio as prt
    monkeypatch.setattr(prt, "ticker_exists",
                        lambda ticker="", market="US": {"ticker": ticker.upper(), "exists": True,
                                                        "name": None})
    monkeypatch.setattr(prt, "_new_position_has_price", lambda sym, market: True)
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    return db_uid


def _raw_cash(uid, market):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT qty FROM holdings WHERE user_id=%s AND market=%s AND ticker='CASH'",
                    (uid, market))
        return cur.fetchone()[0]


def _trade(uid, market, **kw):
    from backend.models.portfolio import AddTradeRequest
    from backend.routers import portfolio as prt
    return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth={"uid": uid}, market=market)


def test_ten_trillion_in_and_out_leaves_exact_cash(uid):
    """$10조 + $1,755,999.10 → 정확히 그 값, 그리고 $10조 출금 뒤 정확히 $1,755,999.10.
    float8 에서는 10000001755999.099609375 로 저장됐다."""
    _trade(uid, "US", ticker="CASH", type="DEPOSIT", q=10_000_000_000_000, date="2026-09-01")
    _trade(uid, "US", ticker="CASH", type="DEPOSIT", q=1_755_999.10, date="2026-09-02")
    assert _raw_cash(uid, "US") == Decimal("10000001755999.10")
    assert isinstance(_raw_cash(uid, "US"), Decimal)
    _trade(uid, "US", ticker="CASH", type="WITHDRAW", q=10_000_000_000_000, date="2026-09-03")
    assert _raw_cash(uid, "US") == Decimal("1755999.10")
    # 읽기 경계는 float 를 준다 — 산술하는 쪽이 전부 float 다
    h = repo.get_holdings(uid, market="US")
    assert type(h["CASH"]["q"]) is float and h["CASH"]["q"] == 1755999.10
    assert all(type(t["q"]) is float for t in repo.get_trade_log(uid, market="US"))


def test_won_ten_trillion_round_trip_is_exact(uid):
    _trade(uid, "KR", ticker="CASH", type="DEPOSIT", q=10_000_000_000_000, date="2026-09-01")
    _trade(uid, "KR", ticker="CASH", type="DEPOSIT", q=1_755_999, date="2026-09-02")
    _trade(uid, "KR", ticker="CASH", type="WITHDRAW", q=10_000_000_000_000, date="2026-09-03")
    assert _raw_cash(uid, "KR") == Decimal("1755999")


def test_server_rows_carry_their_origin(uid):
    from backend.models.portfolio import HoldingItem
    from backend.routers import portfolio as prt
    from backend.db.portfolio_repo import save_holding

    # 옛 계정: 원장에 없는 현금 → 첫 쓰기 때 정정 행
    save_holding("CASH", 500, 1.0, "Cash", uid, market="US")
    _trade(uid, "US", ticker="CASH", type="DEPOSIT", q=100, date="2026-09-01",
           memo=cl.RECONCILE_CASH_MEMO)                 # 사용자가 같은 글자를 쓴 실제 입금
    prt.add_holding("MSFT", HoldingItem(q=10, avg=400, date="2026-09-02"),
                    _auth={"uid": uid}, market="US")
    log = repo.get_trade_log(uid, market="US")
    by = {(t["ticker"], t["type"], t["origin"]): t for t in log}
    assert ("CASH", "DEPOSIT", "reconcile") in by
    assert ("CASH", "DEPOSIT", "user") in by
    assert ("CASH", "DEPOSIT", "registration") in by and ("MSFT", "ADD", "registration") in by

    reconcile_ids = _reconcile_cash_ids(log)
    assert reconcile_ids == {by[("CASH", "DEPOSIT", "reconcile")]["id"]}
    assert _registration_deposit_ids(log, "US") == {by[("CASH", "DEPOSIT", "registration")]["id"]}
