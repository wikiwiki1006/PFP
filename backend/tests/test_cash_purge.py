"""현금 기록 정리(`db/schema.purge_cash_records`) — 지워도 **모든 사용자의 보유가 그대로**인가 (실DB).

운영자 결정 (2026-12-03): 현금 개념을 지운다. 예전 현금 기록(CASH 입출금 · CASH 보유 행 · 현금만
맞추던 '원장 정정')을 DB 에서 지우는데, 그 판정이 틀리면 사용자의 보유 수량·원가가 조용히 바뀐다.
그래서 두 가지를 본다:

  1. **실데이터 전체** — 개발 브랜치(운영 사본, 표식 확인은 conftest 가 한다)의 모든 사용자·시장에 대해
     정리 전후의 원장 재생 결과(종목별 수량·원가)와 holdings 종목 행이 같은가. 정리는 한 트랜잭션
     안에서 돌리고 **되돌린다** — 여러 창이 함께 쓰는 개발 브랜치의 기록을 지우지 않는다.
  2. **판정 하나하나** — 합성 행으로: 지워지는 것(사용자·시드·등록·정정 입출금, 철자가 다른 'cash',
     CASH 보유 행)과 남는 것(종목 매수·매도, 종목 '원장 정정' ADJUST), 옛 보유 등록 짝의 표식 옮기기,
     최초 입금 꼬리표 떼기, 두 번 돌리면 0행(멱등).
"""
from __future__ import annotations

from collections import defaultdict

import pytest

from backend import db
from backend.db import schema
from backend.services.cash_ledger import replay_ledger


def _trade_rows(cur, uid: "str | None" = None) -> list[tuple]:
    sql = ("SELECT user_id, market, id, trade_date::text, ticker, trade_type, qty, price, memo, origin "
           "FROM trade_log")
    args: tuple = ()
    if uid is not None:
        sql += " WHERE user_id=%s"
        args = (uid,)
    cur.execute(sql + " ORDER BY user_id, market, trade_date, id", args)
    return cur.fetchall()


def _positions(rows: list[tuple]) -> dict:
    """(사용자, 시장) → {종목: (수량, 원가)} — 지금 재생 규칙으로."""
    by: dict = defaultdict(list)
    for u, m, i, d, t, typ, q, p, memo, origin in rows:
        by[(u, m)].append({"id": i, "date": d, "ticker": t, "type": typ,
                           "q": None if q is None else float(q),
                           "price": None if p is None else float(p), "memo": memo, "origin": origin})
    out = {}
    for key, trades in by.items():
        st = replay_ledger(trades, key[1])
        out[key] = {t: (round(p.qty, 9), round(p.cost, 6)) for t, p in st.positions.items()
                    if round(p.qty, 9) != 0 or round(p.cost, 6) != 0}
    return {k: v for k, v in out.items() if v}


def _stock_rows(rows: list[tuple]) -> list[tuple]:
    """CASH 가 아닌 거래 행의 보유를 움직이는 칸 (id·날짜·종목·유형·수량·단가)."""
    return sorted((u, m, i, d, t, typ, q, p) for u, m, i, d, t, typ, q, p, _memo, _o in rows
                  if str(t).upper().strip() != "CASH")


def _holding_rows(cur) -> list[tuple]:
    cur.execute("SELECT user_id, market, ticker, qty, avg_cost FROM holdings "
                "WHERE upper(btrim(ticker)) <> 'CASH' ORDER BY 1, 2, 3")
    return cur.fetchall()


def test_purge_keeps_every_users_holdings_on_real_data(live_db):
    """개발 브랜치의 실데이터 전체 — 정리 전후 보유(재생 결과·holdings 종목 행)가 같다. 되돌린다."""
    with db.get_conn() as conn:
        try:
            with conn.cursor() as cur:
                before = _trade_rows(cur)
                h_before = _holding_rows(cur)
                cur.execute("SELECT count(*), count(DISTINCT user_id) FROM trade_log "
                            "WHERE upper(btrim(ticker)) = 'CASH'")
                cash_rows, cash_users = cur.fetchone()

                counts = schema.purge_cash_records(cur)

                after = _trade_rows(cur)
                h_after = _holding_rows(cur)
                cur.execute("SELECT count(*) FROM trade_log WHERE upper(btrim(ticker)) = 'CASH'")
                left_trades = cur.fetchone()[0]
                cur.execute("SELECT count(*) FROM holdings WHERE upper(btrim(ticker)) = 'CASH'")
                left_holdings = cur.fetchone()[0]
        finally:
            conn.rollback()          # 공유 개발 브랜치 — 아무것도 남기지 않는다

    print(f"\n현금 정리 dry-run: {counts} · CASH 거래 {cash_rows}건 · 사용자 {cash_users}명")
    assert left_trades == 0 and left_holdings == 0
    assert counts["cash_trades_deleted"] == cash_rows
    assert _stock_rows(after) == _stock_rows(before), "현금 아닌 거래 행이 바뀌었다"
    assert _positions(after) == _positions(before), "정리 뒤 재생한 보유(수량·원가)가 다르다"
    assert h_after == h_before, "holdings 의 종목 행이 바뀌었다"


def _ins(cur, uid, market, date, ticker, typ, q, price, memo=None, origin=None) -> int:
    cur.execute("INSERT INTO trade_log(user_id, market, trade_date, ticker, trade_type, qty, price, "
                "memo, origin) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (uid, market, date, ticker, typ, q, price, memo, origin))
    return cur.fetchone()[0]


def test_purge_rules_on_synthetic_rows(live_db, db_uid):
    """무엇이 지워지고 무엇이 남는가 — 행 하나하나. 한 트랜잭션 안에서 넣고 지우고 되돌린다."""
    uid = db_uid
    with db.get_conn() as conn:
        try:
            with conn.cursor() as cur:
                gone = {
                    "user_dep": _ins(cur, uid, "US", "2026-01-02", "CASH", "DEPOSIT", 10_000, 1, None, "user"),
                    "user_wd": _ins(cur, uid, "US", "2026-03-02", "CASH", "WITHDRAW", 500, 1, None, "user"),
                    "seed_dep": _ins(cur, uid, "US", "2026-01-02", "CASH", "DEPOSIT", 5_000, 1,
                                     "포트폴리오 등록", "seed"),
                    "recon_cash": _ins(cur, uid, "US", "2026-03-03", "CASH", "DEPOSIT", 12.5, 1,
                                       "원장 정정", "reconcile"),
                    "odd_case": _ins(cur, uid, "US", "2026-03-04", " cash ", "DEPOSIT", 1, 1),
                    "legacy_reg_dep": _ins(cur, uid, "KR", "2026-02-02", "CASH", "DEPOSIT", 700_000, 1,
                                           "005930.KS 보유 등록", None),
                }
                kept = {
                    "buy": _ins(cur, uid, "US", "2026-01-05", "AAPL", "ADD", 10, 180, "포트폴리오 등록"),
                    "sell": _ins(cur, uid, "US", "2026-02-05", "AAPL", "SOLD", 4, 200),
                    "recon_adjust": _ins(cur, uid, "US", "2026-03-03", "AAPL", "ADJUST", 1, 150,
                                         "원장 정정 — 기존 보유값 유지", "reconcile"),
                    "early": _ins(cur, uid, "US", "2025-12-01", "MSFT", "ADD", 2, 400,
                                  "메모 · 최초 입금에 포함", "seed"),
                    "legacy_reg_buy": _ins(cur, uid, "KR", "2026-02-02", "005930.KS", "ADD", 10, 70_000,
                                           "보유 등록", None),
                    "user_reg_like": _ins(cur, uid, "KR", "2026-02-03", "000660.KS", "ADD", 1, 100_000,
                                          "보유 등록", None),     # 짝 입금 없음 — 등록 아님
                }
                cur.execute("INSERT INTO holdings(user_id, market, ticker, qty, avg_cost, sector) "
                            "VALUES(%s,'US','CASH',14512.5,1,'Cash'),(%s,'US','AAPL',7,175,'Tech')",
                            (uid, uid))
                before = _positions(_trade_rows(cur, uid))

                first = schema.purge_cash_records(cur)

                rows = {r[2]: r for r in _trade_rows(cur, uid)}
                assert not (set(gone.values()) & set(rows)), "현금 행이 남았다"
                assert set(kept.values()) <= set(rows), "종목 행이 지워졌다"
                assert rows[kept["legacy_reg_buy"]][9] == "registration", \
                    "표식 없는 옛 보유 등록 매수에 표식을 옮기지 않았다"
                assert rows[kept["user_reg_like"]][9] is None, "짝 없는 매수를 등록으로 바꿨다"
                assert rows[kept["early"]][8] == "메모", "최초 입금 꼬리표가 남았다"
                assert rows[kept["recon_adjust"]][5] == "ADJUST"
                cur.execute("SELECT ticker FROM holdings WHERE user_id=%s ORDER BY 1", (uid,))
                assert [r[0] for r in cur.fetchall()] == ["AAPL"], "CASH 보유 행이 남았거나 종목 행이 지워졌다"
                assert _positions(_trade_rows(cur, uid)) == before

                second = schema.purge_cash_records(cur)
                assert first["cash_trades_deleted"] >= len(gone)
                assert first["cash_holdings_deleted"] >= 1
                assert first["registration_marked"] >= 1 and first["early_tag_removed"] >= 1
                assert second == {k: 0 for k in second}, f"두 번째 정리가 0행이 아니다: {second}"
        finally:
            conn.rollback()


def test_purge_is_not_part_of_the_shared_test_ddl():
    """pytest 의 conftest 는 `_DDL` 을 공유 개발 브랜치에 적용한다 — 데이터 삭제가 거기 섞이면 테스트
    한 번에 다른 창의 기록이 사라진다. 정리는 앱 기동(`init_schema`)만 돈다."""
    assert "DELETE FROM trade_log" not in schema._DDL
    import inspect
    assert "purge_cash_records" in inspect.getsource(schema.init_schema)
