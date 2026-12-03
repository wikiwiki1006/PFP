"""
동시 쓰기 경쟁 회귀 방지 — PUT/POST /holdings/{ticker}.

`routers/portfolio.py` 의 쓰기 엔드포인트 중 이 둘만 `user_write_lock` 이
빠져 있었다. 둘 다 read-modify-write 다:

- PUT  : `get_holdings` 로 old_q 를 읽고 delta 를 계산해 정정을 기록한 뒤
         **절대값**을 쓴다. 동시 2건이 같은 old_q 를 읽으면 정정이 두 번 남는데
         수량은 한 번만 오른다 → 원장과 보유가 갈라진다.
- POST : `if ticker in holdings: 409` 가 TOCTOU 다. 동시 2건이 모두 통과하면
         `save_holding` 이 `ON CONFLICT DO UPDATE` 라 **에러조차 안 난다.**
         등록 매수만 두 번 남는다.
(예전에는 CASH 로 재현했다 — 현금 개념이 없어져(2026-12-03) 종목으로 잰다.)

`portfolio_repo.user_write_lock` 의 docstring 이 이 사고를 이미 적어놨다 —
"제출 버튼 더블클릭만으로 재현". 두 테스트 모두 락이 들어오기 전에 먼저
실패하는 것을 확인했고, 락이 들어온 뒤 통과하는 것으로 수정을 증명했다.

실DB 배관(풀 생명주기·DB 가드·사용자 행)은 `conftest.py`, 동시 실행 하네스는
`helpers/concurrency.py` 에 있다. 왜 모킹으로 대체할 수 없는지도 거기 적혀 있다.
"""
from __future__ import annotations

import pytest

import backend.db as db
from backend.db.portfolio_repo import add_trade, save_holding
from backend.models.portfolio import HoldingItem, UpdateHoldingRequest
from backend.routers import portfolio as portfolio_router
from backend.tests.helpers.concurrency import delay_first_call, run_concurrently

MARKET = "US"


TICKER = "AAPL"


def _rows(uid: str):
    """(최종 수량, 그 종목 거래 행 [(유형, 수량)], 원장 순변화) — 원장은 부호를 붙여 합산한다.

    예전에는 현금(CASH)으로 경쟁을 재현했다 — 현금 개념이 없어져(2026-12-03) 같은 경쟁을 종목으로
    잰다: ✎ 정정은 ADJUST, 보유 등록은 매수(origin 'registration')를 남긴다."""
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT qty FROM holdings WHERE user_id=%s AND market=%s AND ticker=%s",
                (uid, MARKET, TICKER),
            )
            row = cur.fetchone()
            qty = float(row[0]) if row else 0.0
            cur.execute(
                "SELECT trade_type, qty FROM trade_log "
                "WHERE user_id=%s AND market=%s AND ticker=%s ORDER BY id",
                (uid, MARKET, TICKER),
            )
            trades = [(t, float(q)) for t, q in cur.fetchall()]
    ledger = sum(-q if t in ("SOLD", "SELL") else q for t, q in trades)
    return qty, trades, ledger


# 메시지 앞머리는 ASCII 로 둔다 — Windows 콘솔이 cp949 라 한글이 깨지는데,
# 조치에 필요한 숫자와 파일·함수 이름만은 깨진 출력에서도 읽혀야 한다.
# 환경변수(PYTHONIOENCODING)에 기대지 않으므로 CI·파일·파이프 어디로 흘러가도
# 같게 읽힌다.


def test_lock_is_actually_exercised(live_db):
    """DB 가 붙어 있어야 락이 실제로 걸린다 — 아니면 아래 두 테스트가 무의미하다.

    `user_write_lock` 은 DB 미연결이면 아무 일도 하지 않고 통과한다. 그래서
    "통과했지만 아무것도 증명 못 한" 상태와 진짜 통과를 구분해 둔다.
    """
    assert db.is_available(), (
        "no DB pool -- user_write_lock yields straight through, so nothing in "
        "this file proves anything. (DB 가 없으면 락을 재보지도 못한다.)"
    )


def test_concurrent_put_records_one_adjustment(db_uid, monkeypatch):
    """PUT 동시 2건: 같은 목표 수량이면 정정(ADJUST)은 1건이어야 한다.

    10주에서 두 요청이 모두 15주로 맞춘다.
    - 직렬화되면 A 가 +5 를 기록하고, B 는 이미 15 라 delta 가 0 → 기록 없음.
    - 직렬화되지 않으면 둘 다 old=10 을 읽어 +5 를 두 번 기록한다.
      수량은 15 인데 원장은 20 이라, 거래 이력과 보유가 갈라진다.
    """
    # 출발 보유도 거래 기록으로 둔다 — 보유는 거래 내역을 재생한 결과다 (원장 단일화).
    add_trade({"date": "2026-01-01", "ticker": TICKER, "type": "ADD",
               "q": 10.0, "price": 100.0, "memo": None}, db_uid, market=MARKET)
    save_holding(TICKER, 10.0, 100.0, "Tech", db_uid, market=MARKET)

    real, wrapper = delay_first_call(portfolio_router, "get_holdings")
    monkeypatch.setattr(portfolio_router, "get_holdings", wrapper)

    def put():
        return portfolio_router.update_holding(
            TICKER,
            UpdateHoldingRequest(q=15.0, avg=100.0),
            _auth={"uid": db_uid},
            market=MARKET,
        )

    results = run_concurrently([put, put])
    monkeypatch.setattr(portfolio_router, "get_holdings", real)

    errors = [r for kind, r in results if kind == "err"]
    assert not errors, f"PUT raised: {errors}"

    qty, trades, ledger = _rows(db_uid)

    assert qty == pytest.approx(15.0), f"qty={qty}, expected 15.0"
    adjusts = [t for t in trades if t[0] == "ADJUST"]
    assert len(adjusts) == 1, (
        f"ADJUST={len(adjusts)}, expected 1 (one +5) -- update_holding in "
        "routers/portfolio.py lacks user_write_lock. "
        "(두 요청이 같은 old_q 를 읽어 각자 +5 를 기록했다.)"
    )
    assert ledger == pytest.approx(qty), (
        f"ledger={ledger}, qty={qty} -- trade_log and holdings diverged. "
        "(거래 이력과 보유가 갈라졌다.)"
    )


def test_concurrent_post_creates_holding_once(db_uid, monkeypatch):
    """POST 동시 2건: 하나만 성공하고 나머지는 409 여야 한다.

    `if ticker in holdings: 409` 검사와 기록 사이가 벌어져 있으면 동시 두 요청이 모두 통과해
    보유 등록 매수가 두 번 남는다 — 없던 주식이 원장에 생긴다.
    """
    monkeypatch.setattr(portfolio_router, "_resolve_ticker",
                        lambda raw, market, known=frozenset(), label="": str(raw).upper())
    monkeypatch.setattr(portfolio_router, "_fetch_sector", lambda t: "Technology")
    # 락 밖의 원장 종목 조회(`_ledger_tickers`)가 지연된 첫 `get_holdings` 를 가져가면 경쟁이 락 안에서
    # 일어나지 않는다 — 그 조회는 비운다 (상장 확인도 위에서 바꿨다).
    monkeypatch.setattr(portfolio_router, "_ledger_tickers", lambda uid, market: set())
    real, wrapper = delay_first_call(portfolio_router, "get_holdings")
    monkeypatch.setattr(portfolio_router, "get_holdings", wrapper)

    def post():
        return portfolio_router.add_holding(
            TICKER,
            HoldingItem(q=10.0, avg=100.0, sector="Tech", date="2026-01-02"),
            _auth={"uid": db_uid},
            market=MARKET,
        )

    results = run_concurrently([post, post])
    monkeypatch.setattr(portfolio_router, "get_holdings", real)

    ok = [r for kind, r in results if kind == "ok"]
    conflicts = [r for kind, r in results if kind == "err" and getattr(r, "status_code", None) == 409]
    other = [r for kind, r in results if kind == "err" and getattr(r, "status_code", None) != 409]

    assert not other, f"non-409 exception raised: {other}"

    qty, trades, ledger = _rows(db_uid)

    assert len(ok) == 1 and len(conflicts) == 1, (
        f"ok={len(ok)}, 409={len(conflicts)}, expected 1/1 -- add_holding in "
        "routers/portfolio.py lacks user_write_lock, so the existence check "
        "and the write are TOCTOU. "
        "(동시 생성 2건이 모두 통과했다.)"
    )
    assert len(trades) == 1, (
        f"trades={trades}, expected one registration buy -- shares appeared in the ledger "
        "from nowhere. (없던 주식이 원장에 생겼다.)"
    )
    assert ledger == pytest.approx(qty), f"ledger={ledger}, qty={qty} -- they must match"
