"""
/setup 시드 입금의 출처 표식 — 실DB 왕복 (2026-11-27).

시드 입금(최초 입금)과 그 입금이 함께 치른 이른 매수는 `trade_log.origin = 'seed'` 다. 예전에는
메모('포트폴리오 등록' · '최초 입금에 포함')로만 알아봐서:
  · 시드 입금의 메모를 고치면 시드가 사라졌다 — 그 뒤 이른 매수를 지워도 최초 입금이 되돌아가지
    않아 매수금만큼 없던 현금이 남는다.
  · 사용자가 보통 입금·매수 메모에 같은 글자를 쓰면 시드처럼 읽혔다.
메모 판정은 표식 없는 옛 행(NULL)에만 남는다 (단위 검사: test_portfolio_misc_contracts ④).

test_seed_early_buy 와 같은 방식 — 라우터 함수를 직접 부른다.
"""
from __future__ import annotations

import pytest

from backend.db.portfolio_repo import get_holdings, get_trade_log
from backend.models.portfolio import AddTradeRequest, PortfolioSetupRequest, SetupHolding
from backend.routers import portfolio as prt


@pytest.fixture
def uid(db_uid, monkeypatch):
    monkeypatch.setattr(prt, "_resolve_ticker",
                        lambda raw, market, known=frozenset(), label="": str(raw).upper().strip())
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    monkeypatch.setattr(prt, "_start_sector_lookup", lambda tickers, uid, market: None)
    return db_uid


def _auth(uid):
    return {"uid": uid}


def _cash(uid) -> float:
    return float((get_holdings(uid).get("CASH") or {}).get("q", 0) or 0)


def _register(uid):
    prt.setup_portfolio(
        PortfolioSetupRequest(holdings=[SetupHolding(ticker="MSFT", q=1, price=250,
                                                     date="2026-11-02")], cash=1_500),
        _auth=_auth(uid), market="US")


def test_the_seed_rows_carry_the_marker(uid):
    _register(uid)
    log = get_trade_log(uid)
    dep = [t for t in log if t["ticker"] == "CASH"]
    assert [t["origin"] for t in dep] == ["seed"]
    r = prt.add_trade_endpoint(AddTradeRequest(ticker="AMZN", type="BUY", q=1, price=200,
                                               date="2026-10-05"), _auth=_auth(uid), market="US")
    assert r["initial_deposit_adjusted"] is not None
    early = next(t for t in get_trade_log(uid) if t["ticker"] == "AMZN")
    assert early["origin"] == "seed" and prt._EARLY_TAG in early["memo"]


def test_editing_the_seed_memo_keeps_it_the_seed_and_the_undo_still_works(uid):
    """시드 메모를 고친 뒤 이른 매수를 지워도 최초 입금이 원래대로 — 없던 현금이 생기지 않는다."""
    _register(uid)
    prt.add_trade_endpoint(AddTradeRequest(ticker="AMZN", type="BUY", q=1, price=200, date="2026-10-05"),
                           _auth=_auth(uid), market="US")
    seed = next(t for t in get_trade_log(uid) if t["ticker"] == "CASH")
    assert seed["q"] == pytest.approx(1_950)
    prt.update_trade_endpoint(seed["id"], prt.UpdateTradeRequest(
        date=str(seed["date"])[:10], ticker="CASH", type="DEPOSIT", q=seed["q"], memo="내 첫 입금"),
        _auth=_auth(uid), market="US")
    seed2 = next(t for t in get_trade_log(uid) if t["ticker"] == "CASH")
    assert seed2["origin"] == "seed" and not str(seed2["memo"]).startswith(prt._SEED_MEMO)
    assert prt._seed_deposit(get_trade_log(uid))["id"] == seed["id"]

    buy = next(t for t in get_trade_log(uid) if t["ticker"] == "AMZN")
    out = prt.delete_trade_endpoint(buy["id"], _auth=_auth(uid), market="US")
    assert out["initial_deposit_adjusted"] is not None, "시드를 못 찾아 최초 입금을 되돌리지 않았다"
    seed3 = next(t for t in get_trade_log(uid) if t["ticker"] == "CASH")
    assert (str(seed3["date"])[:10], seed3["q"]) == ("2026-11-02", pytest.approx(1_750))
    assert _cash(uid) == pytest.approx(1_500)


def test_a_user_deposit_with_the_seed_memo_is_an_ordinary_deposit(uid):
    """메모만 같은 사용자 입금은 시드가 아니다 — 그 앞의 매수를 '최초 입금' 으로 메우지 않는다."""
    prt.add_trade_endpoint(AddTradeRequest(ticker="CASH", type="DEPOSIT", q=1_000, date="2026-11-02",
                                           memo=prt._SEED_MEMO), _auth=_auth(uid), market="US")
    assert prt._seed_deposit(get_trade_log(uid)) is None
    r = prt.add_trade_endpoint(AddTradeRequest(ticker="AMZN", type="BUY", q=1, price=200, date="2026-10-05"),
                               _auth=_auth(uid), market="US")
    assert r["initial_deposit_adjusted"] is None, "사용자 입금을 시드로 보고 키웠다"
    log = get_trade_log(uid)
    dep = next(t for t in log if t["ticker"] == "CASH")
    buy = next(t for t in log if t["ticker"] == "AMZN")
    assert dep["q"] == pytest.approx(1_000) and dep["origin"] == "user"
    assert buy["origin"] == "user" and prt._EARLY_TAG not in str(buy["memo"] or "")
    assert _cash(uid) == pytest.approx(800), "매수가 현금을 줄이지 않았다"
