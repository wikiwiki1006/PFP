"""
금액 컬럼 NUMERIC (ISSUES P-15 나머지) · 거래 출처 표식 `trade_log.origin` (2026-11-27).

① `holdings.qty/avg_cost` · `trade_log.qty/price` 가 float8 이라, 재생이 맞춘 값이 저장 때 다시
   이진수로 깎였다 ($10조 + $1,755,999.10 → 10000001755999.099609375). 이제 NUMERIC 이고 쓰기는
   Decimal(재생 값 그대로, 또는 `repr` 의 십진수)이다. 읽기는 float 로 돌려준다 — 이 값을 쓰는 쪽이
   전부 float 산술이다.
② 서버가 만든 행은 `origin` 을 단다 — 메모는 사용자가 고칠 수 있고 같은 글자를 직접 쓸 수도 있다.
   현금이 없어진 뒤(2026-12-03) 남는 표식: 'reconcile'(옛 계정 정합화 ADJUST) · 'registration'
   (보유 등록 매수 — 1DAY·일별 장부가 기록으로 다룬다). 예전의 '원장 정정' 현금 행·보유 등록 입금 짝
   시험은 그 행과 함께 지웠다.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import backend.db as db
from backend.db import portfolio_repo as repo
from backend.services import cash_ledger as cl
from backend.services.price_series import registration_buy_ids


def _t(i, date, ticker, typ, q, price=1.0, memo=None, **extra):
    return {"id": i, "date": date, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": memo, **extra}


# ── ② 원장 정정: 종목 ADJUST 만, 표식을 단다 ────────────────────────────────────

def test_reconciliation_records_carry_the_reconcile_origin():
    holdings = {"AAPL": {"q": 10, "avg": 100.0}, "CASH": {"q": 500.0}}
    recs = cl.reconciliation_records([], holdings, "US", "2026-11-27")
    assert {(r["ticker"], r["type"]) for r in recs} == {("AAPL", "ADJUST")}, "현금 정정 행을 만들었다"
    assert all(r.get("origin") == repo.ORIGIN_RECONCILE for r in recs), recs


# ── ② 보유 등록: 표식으로 ───────────────────────────────────────────────────────

_DAY = "2026-11-25"


def test_a_registration_buy_is_found_by_its_origin_even_with_another_memo():
    rows = [_t(4, _DAY, "MSFT", "ADD", 10, 400.0, memo="메모를 고쳤다", origin="registration")]
    assert registration_buy_ids(rows) == frozenset({4})


def test_a_user_buy_that_reads_like_a_registration_is_a_trade():
    """사용자가 메모에 '보유 등록' 이라고 써도 등록이 아니다 — 체결이다."""
    rows = [_t(4, _DAY, "MSFT", "BUY", 10, 400.0, memo="보유 등록", origin="user"),
            _t(5, _DAY, "MSFT", "ADD", 10, 400.0, memo="보유 등록", origin=None)]
    assert registration_buy_ids(rows) == frozenset()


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
    repo.add_trade({"date": "2026-11-20", "ticker": "AAPL", "type": "ADD",
                    "q": 1.005, "price": 1.0}, "u1", market="US")
    repo.save_holding("AAPL", Decimal("10000001755999.10"), 1.0, "Tech", "u1", market="US")
    (_, trade_params), (_, hold_params) = sink
    assert Decimal("1.005") in trade_params           # repr 의 십진수 — Decimal(1.005) 가 아니다
    assert Decimal("10000001755999.10") in hold_params
    assert not any(isinstance(p, float) for p in trade_params + hold_params), (trade_params,
                                                                              hold_params)


def test_add_trade_marks_user_rows_and_refuses_unknown_origins(sink):
    repo.add_trade({"date": "2026-11-20", "ticker": "AAPL", "type": "ADD", "q": 1},
                   "u1", market="US")
    sql, params = sink[0]
    assert "origin" in sql and params[-1] == repo.ORIGIN_USER
    with pytest.raises(ValueError):
        repo.add_trade({"date": "2026-11-20", "ticker": "AAPL", "type": "ADD", "q": 1,
                        "origin": "admin"}, "u1", market="US")
    with pytest.raises(ValueError):
        repo.add_trade({"date": "2026-11-20", "ticker": "AAPL", "type": "ADD",
                        "q": float("nan")}, "u1", market="US")


def test_reads_skip_leftover_cash_rows(sink):
    """정리 전에 남은 현금 행은 읽지 않는다 — 조건이 SQL 에 있다 (정리 문장과 같은 조건)."""
    for fn in (repo.get_holdings, repo.get_trade_log):
        sink.clear()
        try:
            fn("u1", market="US")
        except Exception:
            pass                       # 가짜 커서는 행을 주지 않는다 — SQL 만 본다
        assert sink and repo.CASH_ROW_SQL in sink[0][0], sink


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


def _raw(uid, market, ticker, col):
    with db.get_conn() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {col} FROM holdings WHERE user_id=%s AND market=%s AND ticker=%s",
                    (uid, market, ticker))
        return cur.fetchone()[0]


def _trade(uid, market, **kw):
    from backend.models.portfolio import AddTradeRequest
    from backend.routers import portfolio as prt
    return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth={"uid": uid}, market=market)


def test_a_ten_trillion_price_round_trips_exactly(uid):
    """$10조 + $1,755,999.10 짜리 1주 → 평단이 정확히 그 값 (float8 이면 …099609375 로 깎였다).
    예전에는 같은 값을 현금 입출금으로 쟀다 — 현금이 없어져 평단으로 잰다."""
    _trade(uid, "US", ticker="AAPL", type="BUY", q=1, price=10_000_001_755_999.10, date="2026-09-01")
    assert _raw(uid, "US", "AAPL", "avg_cost") == Decimal("10000001755999.1")
    assert isinstance(_raw(uid, "US", "AAPL", "avg_cost"), Decimal)
    # 읽기 경계는 float 를 준다 — 산술하는 쪽이 전부 float 다
    h = repo.get_holdings(uid, market="US")
    assert type(h["AAPL"]["avg"]) is float and h["AAPL"]["avg"] == 10_000_001_755_999.10
    assert all(type(t["q"]) is float for t in repo.get_trade_log(uid, market="US"))


def test_won_ten_trillion_round_trip_is_exact(uid):
    _trade(uid, "KR", ticker="005930.KS", type="BUY", q=1, price=10_000_000_000_000, date="2026-09-01")
    _trade(uid, "KR", ticker="005930.KS", type="BUY", q=1, price=1_755_998, date="2026-09-02")
    assert _raw(uid, "KR", "005930.KS", "avg_cost") == Decimal("5000000877999")


def test_server_rows_carry_their_origin(uid):
    from backend.models.portfolio import HoldingItem
    from backend.routers import portfolio as prt
    from backend.db.portfolio_repo import save_holding

    # 옛 계정: 원장에 없는 보유 → 첫 쓰기 때 정정 행. 남은 옛 현금 행은 정정하지 않는다.
    save_holding("AAPL", 3, 100.0, "Tech", uid, market="US")
    save_holding("CASH", 500, 1.0, "Cash", uid, market="US")
    _trade(uid, "US", ticker="NVDA", type="BUY", q=1, price=100, date="2026-09-01",
           memo="원장 정정")                                  # 사용자가 같은 글자를 쓴 실제 매수
    prt.add_holding("MSFT", HoldingItem(q=10, avg=400, date="2026-09-02"),
                    _auth={"uid": uid}, market="US")
    log = repo.get_trade_log(uid, market="US")
    by = {(t["ticker"], t["type"], t["origin"]): t for t in log}
    assert set(by) == {("AAPL", "ADJUST", "reconcile"), ("NVDA", "ADD", "user"),
                       ("MSFT", "ADD", "registration")}, set(by)
    assert registration_buy_ids(log) == {by[("MSFT", "ADD", "registration")]["id"]}
