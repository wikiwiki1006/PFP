"""
현금 입금·출금은 **금액**으로 기록한다 — 화면이 본 잔고가 낡아도 기록이 틀리지 않는다.

예전 화면(AlphaTerminal cashMut)은 '화면 잔고 ± 금액' 을 새 잔고로 `PUT /holdings/CASH` 에
보냈고, 서버는 락 안에서 읽은 자기 잔고와의 차이를 입금/출금으로 적었다. 화면 잔고는 5분
캐시(holdings-raw)라 다른 기기에서 매도한 뒤면 낡아 있다 — 화면 $1,500 · 서버 $5,500 에서
$500 입금을 누르면 q=$2,000 이 가고 **출금 $3,500** 이 남았다 (2026-11-25 검토, 재현 확인).
이제 화면은 `POST /trades {ticker: CASH, type: DEPOSIT|WITHDRAW, q: 금액, date}` 를 보낸다
(lib/portfolioInput.cashFlowTrade — node 단위 검사가 몸체를 잰다). 여기서는 그 경로를 잰다:
금액 그대로 한 건 · 금액 > 0 · 원화 1원 단위 · 현금 ≥ 0 (원장 재생) · 현금 행이 없는 계정.

실DB 다 (test_ledger_writes 와 같은 방식 — 라우터 함수를 직접 부른다). 상장·시세·섹터 확인만 바꾼다.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.db.portfolio_repo import get_holdings, get_trade_log
from backend.models.portfolio import AddTradeRequest
from backend.routers import portfolio as prt


@pytest.fixture
def uid(db_uid, monkeypatch):
    monkeypatch.setattr(prt, "ticker_exists", lambda ticker="", market="US":
                        {"ticker": (ticker or "").upper(), "exists": True, "name": None})
    monkeypatch.setattr(prt, "_new_position_has_price", lambda sym, market: True)
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    return db_uid


def _post(uid, market="US", **kw):
    return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth={"uid": uid}, market=market)


def _cash_flow(uid, kind, amount, date, market="US"):
    """화면이 보내는 몸체 그대로 (lib/portfolioInput.cashFlowTrade)."""
    return _post(uid, market, ticker="CASH", type="WITHDRAW" if kind == "withdraw" else "DEPOSIT",
                 q=amount, date=date)


def _cash(uid, market="US"):
    row = get_holdings(uid, market=market).get("CASH")
    return None if row is None else float(row["q"])


def _err(fn, status=400) -> str:
    with pytest.raises(HTTPException) as e:
        fn()
    assert e.value.status_code == status, (e.value.status_code, e.value.detail)
    return str(e.value.detail)


def test_a_stale_screen_balance_never_changes_the_recorded_amount(uid):
    _cash_flow(uid, "deposit", 5_000, "2026-10-01")
    _post(uid, ticker="AAPL", type="BUY", q=10, price=350, date="2026-10-02")
    stale_screen_cash = _cash(uid)                       # 이 탭이 본 잔고 — 이후 다시 읽지 않는다
    assert stale_screen_cash == pytest.approx(1_500)

    # 다른 기기에서 매도 → 서버 잔고 $5,500. 이 탭의 화면은 여전히 $1,500.
    _post(uid, ticker="AAPL", type="SELL", q=10, price=400, date="2026-11-20")
    assert _cash(uid) == pytest.approx(5_500)

    # 예전 화면이면 q = 1,500 + 500 = 2,000 을 새 잔고로 보내 '출금 $3,500' 이 남았다.
    _cash_flow(uid, "deposit", 500, "2026-11-24")
    last = get_trade_log(uid, market="US")[-1]
    assert (last["ticker"], last["type"], float(last["q"])) == ("CASH", "DEPOSIT", 500.0)
    assert _cash(uid) == pytest.approx(6_000)

    # 화면 잔고($1,500)보다 큰 출금도 서버 잔고로는 된다 — 낡은 화면 잔고로 막지 않는다.
    _cash_flow(uid, "withdraw", 2_000, "2026-11-24")
    last = get_trade_log(uid, market="US")[-1]
    assert (last["type"], float(last["q"])) == ("WITHDRAW", 2_000.0)
    assert _cash(uid) == pytest.approx(4_000)


def test_a_first_deposit_creates_the_cash_row(uid):
    assert _cash(uid) is None
    _cash_flow(uid, "deposit", 1_000, "2026-11-24")
    assert _cash(uid) == pytest.approx(1_000)
    log = get_trade_log(uid, market="US")
    assert [(t["ticker"], t["type"], float(t["q"])) for t in log] == [("CASH", "DEPOSIT", 1_000.0)]


def test_a_withdrawal_without_cash_is_refused_and_records_nothing(uid):
    msg = _err(lambda: _cash_flow(uid, "withdraw", 100, "2026-11-24"))
    assert msg.startswith("현금이 부족합니다"), msg       # 화면이 이 문구로 경고 상자를 고른다
    assert get_trade_log(uid, market="US") == []
    assert _cash(uid) is None


def test_a_withdrawal_above_the_server_balance_is_refused(uid):
    _cash_flow(uid, "deposit", 1_000, "2026-11-20")
    before = get_trade_log(uid, market="US")
    msg = _err(lambda: _cash_flow(uid, "withdraw", 1_000.01, "2026-11-24"))
    assert msg.startswith("현금이 부족합니다"), msg
    assert get_trade_log(uid, market="US") == before
    assert _cash(uid) == pytest.approx(1_000)
    # 전액 출금은 된다 — 현금 행은 0 으로 남는다 ('포트폴리오 없음' 으로 바뀌지 않게)
    _cash_flow(uid, "withdraw", 1_000, "2026-11-24")
    assert _cash(uid) == 0.0


@pytest.mark.parametrize("amount, needle", [(0, "0보다"), (-100, "0 이상"), (500_000.5, "1원 단위")])
def test_bad_amounts_are_refused(uid, amount, needle):
    msg = _err(lambda: _cash_flow(uid, "deposit", amount, "2026-11-24", market="KR"))
    assert needle in msg, msg
    assert get_trade_log(uid, market="KR") == []


def test_won_deposit_is_whole_won_and_stays_in_its_market(uid):
    _cash_flow(uid, "deposit", 1_000_000, "2026-11-24", market="KR")
    assert _cash(uid, "KR") == pytest.approx(1_000_000)
    assert _cash(uid, "US") is None, "한국 입금이 미국 현금을 건드렸다"
    _err(lambda: _cash_flow(uid, "deposit", 10, "2099-01-01", market="KR"))     # 미래 날짜
