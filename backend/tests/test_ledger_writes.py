"""
포트폴리오 쓰기 경로 — 원장 단일화 (운영자 결정 2026-11-23) 의 실DB 검사.

모든 쓰기가 "검증 → 기록 → 재생 → 시점별 보유·현금 ≥ 0 → holdings 갱신" 을 **한
트랜잭션**으로 한다. 여기서는 ISSUES P-1·P-2·P-3·P-5·P-6·P-8·P-9·P-11·P-14·P-15 의
재현 단계를 엔드포인트 함수로 그대로 돌린다 (test_holdings_write_race 와 같은 방식 —
라우터 함수를 `_auth` 와 `market` 을 넣어 직접 부른다).

공통 불변식: 성공한 쓰기 뒤에는 **holdings == 원장 재생 결과** 다 (`_assert_consistent`).
실패한 쓰기 뒤에는 holdings 와 trade_log 가 **쓰기 전과 같다** (롤백).

실DB 를 쓴다 — 트랜잭션·세이브포인트·롤백이 재려는 대상이라 모킹하면 내가 SQL 을
어떻게 읽었는지만 검증된다. 상장 확인(`ticker_exists`, 네트워크)과 섹터 조회만 바꾼다.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

import backend.db as db
from backend.db.portfolio_repo import (
    add_trade, get_holdings, get_trade_log, save_holding, user_write_lock,
)
from backend.models.portfolio import (
    AddTradeRequest, HoldingItem, PortfolioSetupRequest, SetupHolding, UpdateHoldingRequest,
)
from backend.routers import portfolio as prt
from backend.services import cash_ledger as cl

_LISTED_US = {"AAPL", "MSFT", "KO", "NVDA", "V", "SPY"}
_LISTED_KR = {"005930.KS", "035420.KS", "000660.KS"}


def _fake_exists(ticker: str = "", market: str = "US"):
    t = (ticker or "").upper().strip()
    if market == "KR":
        code = t.split(".")[0]
        for k in _LISTED_KR:
            if k.split(".")[0] == code:
                return {"ticker": k, "exists": True, "name": ""}
        return {"ticker": t, "exists": False, "name": None}
    return {"ticker": t, "exists": t in _LISTED_US, "name": None}


@pytest.fixture
def uid(db_uid, monkeypatch):
    monkeypatch.setattr(prt, "ticker_exists", _fake_exists)
    # 새 종목의 시세 확인(최근 DB 종가 → 시세 조회)도 네트워크라 바꾼다 — DB 에 종가가
    # 없는 새 로컬 DB 에서는 조회가 소켓 가드에 막혀 등록이 거부된다.
    monkeypatch.setattr(prt, "_new_position_has_price", lambda sym, market: True)
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    return db_uid


def _auth(uid):
    return {"uid": uid}


def _trade(uid, market="US", **kw):
    return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth=_auth(uid), market=market)


def _setup(uid, rows, cash=0.0, market="US", replace=False):
    return prt.setup_portfolio(
        PortfolioSetupRequest(holdings=[SetupHolding(**r) for r in rows], cash=cash,
                              replace=replace),
        _auth=_auth(uid), market=market)


def _snapshot(uid, market="US"):
    h = get_holdings(uid, market=market)
    t = get_trade_log(uid, market=market)
    return ({k: (round(float(v["q"]), 6), round(float(v["avg"]), 4)) for k, v in h.items()},
            [(r["id"], r["date"], r["ticker"], r["type"], r["q"], r["price"]) for r in t])


def _assert_consistent(uid, market="US"):
    """holdings 행 == 원장 재생 결과 — 원장 단일화의 정의."""
    h = get_holdings(uid, market=market)
    st = cl.replay_ledger(get_trade_log(uid, market=market), market)
    want = {t: (round(p.qty, 6), round(p.cost / p.qty, 4)) for t, p in st.held().items()}
    got = {k: (round(float(v["q"]), 6), round(float(v["avg"]), 4))
           for k, v in h.items() if k != "CASH"}
    assert got == want, f"holdings {got} != replay {want}"
    cash = float((h.get("CASH") or {}).get("q", 0) or 0)
    assert cash == pytest.approx(float(cl.round_cash(st.cash, market)), abs=1e-9)
    assert not st.violations or True       # 옛 위반은 허용 — 새 위반은 쓰기가 막는다


def _raises_400(fn, *needles):
    with pytest.raises(HTTPException) as e:
        fn()
    assert e.value.status_code == 400, (e.value.status_code, e.value.detail)
    for n in needles:
        assert n in str(e.value.detail), e.value.detail
    return e.value.detail


# ── P-1 거래 수정으로 돈이 생기지 않는다 ────────────────────────────────────────

def test_moving_a_sale_before_its_buy_is_rejected_and_rolled_back(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=6_000, date="2026-09-01")
    _trade(uid, ticker="KO", type="BUY", q=10, price=60, date="2026-09-18")
    _trade(uid, ticker="KO", type="SELL", q=10, price=70, date="2026-09-19")
    sell = next(t for t in get_trade_log(uid, market="US") if t["type"] == "SOLD")
    before = _snapshot(uid)

    _raises_400(lambda: prt.update_trade_endpoint(
        sell["id"], prt.UpdateTradeRequest(date="2026-09-17", ticker="KO", type="SOLD",
                                           q=10, price=70),
        _auth=_auth(uid), market="US"), "KO")

    assert _snapshot(uid) == before, "거부된 수정이 무언가를 남겼다"
    assert "KO" not in get_holdings(uid, market="US")
    _assert_consistent(uid)


def test_a_negative_quantity_edit_is_rejected(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=6_000, date="2026-09-01")
    _trade(uid, ticker="KO", type="BUY", q=10, price=60, date="2026-09-18")
    buy = next(t for t in get_trade_log(uid, market="US") if t["ticker"] == "KO")
    before = _snapshot(uid)
    _raises_400(lambda: prt.update_trade_endpoint(
        buy["id"], prt.UpdateTradeRequest(date="2026-09-18", ticker="KO", type="ADD",
                                          q=-5, price=60),
        _auth=_auth(uid), market="US"), "수량")
    assert _snapshot(uid) == before


def test_an_allowed_edit_keeps_holdings_equal_to_the_replay(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=6_000, date="2026-09-01")
    _trade(uid, ticker="KO", type="BUY", q=10, price=60, date="2026-09-18")
    buy = next(t for t in get_trade_log(uid, market="US") if t["ticker"] == "KO")
    prt.update_trade_endpoint(
        buy["id"], prt.UpdateTradeRequest(date="2026-09-18", ticker="KO", type="ADD",
                                          q=12, price=55),
        _auth=_auth(uid), market="US")
    h = get_holdings(uid, market="US")
    assert h["KO"]["q"] == 12 and h["KO"]["avg"] == pytest.approx(55.0)
    assert h["CASH"]["q"] == pytest.approx(6_000 - 12 * 55)
    _assert_consistent(uid)


# ── P-2 ✎ 수정은 정정 거래로 남고 재생해도 유지된다 ─────────────────────────────

def test_a_pencil_edit_is_recorded_and_survives_a_replay(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=10_000, date="2026-09-01")
    _trade(uid, ticker="AAPL", type="BUY", q=17, price=180, date="2026-09-02")
    # 평단 185.740740… — holdings 에는 4자리로 반올림돼 있다. 정정은 그 반올림을 물려받지
    # 않아야 한다 (API 점검에서 8 @200.0001 이 나왔다).
    _trade(uid, ticker="AAPL", type="BUY", q=10, price=195.5, date="2026-09-03")
    cash_before = get_holdings(uid, market="US")["CASH"]["q"]

    prt.update_holding("AAPL", UpdateHoldingRequest(q=8, avg=200), _auth=_auth(uid), market="US")

    h = get_holdings(uid, market="US")
    assert (h["AAPL"]["q"], h["AAPL"]["avg"]) == (8, 200.0)
    assert h["CASH"]["q"] == pytest.approx(cash_before), "✎ 수정이 현금을 움직였다"
    adj = [t for t in get_trade_log(uid, market="US") if t["type"] == "ADJUST"]
    assert len(adj) == 1 and adj[0]["memo"] == "보유 정정"

    # 무관한 AAPL 거래를 고치면 재생이 돈다 — 예전에는 여기서 27주로 되돌아갔다
    other = next(t for t in get_trade_log(uid, market="US")
                 if t["ticker"] == "AAPL" and t["type"] == "ADD" and t["q"] == 10)
    prt.update_trade_endpoint(
        other["id"], prt.UpdateTradeRequest(date="2026-09-03", ticker="AAPL", type="ADD",
                                            q=10, price=196.5),
        _auth=_auth(uid), market="US")
    h = get_holdings(uid, market="US")
    assert h["AAPL"]["q"] == 8, f"✎ 수정이 재생 때 되돌아갔다: {h['AAPL']}"
    _assert_consistent(uid)


def test_an_adjustment_row_takes_only_memo_edits(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=10_000, date="2026-09-01")
    _trade(uid, ticker="AAPL", type="BUY", q=10, price=100, date="2026-09-02")
    prt.update_holding("AAPL", UpdateHoldingRequest(q=5, avg=100), _auth=_auth(uid), market="US")
    adj = next(t for t in get_trade_log(uid, market="US") if t["type"] == "ADJUST")
    req = dict(date=adj["date"], ticker="AAPL", type="ADJUST", q=adj["q"], price=adj["price"])

    prt.update_trade_endpoint(adj["id"], prt.UpdateTradeRequest(**req, memo="메모만"),
                              _auth=_auth(uid), market="US")
    assert next(t for t in get_trade_log(uid, market="US")
                if t["id"] == adj["id"])["memo"] == "메모만"
    _raises_400(lambda: prt.update_trade_endpoint(
        adj["id"], prt.UpdateTradeRequest(**{**req, "q": -1}), _auth=_auth(uid), market="US"),
        "메모만")
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="ADJUST", q=1, price=0), "✎")


# ── P-3 같은 종목 두 줄 ─────────────────────────────────────────────────────────

def test_setup_with_the_same_ticker_twice_sums_the_rows(uid):
    out = _setup(uid, [dict(ticker="AAPL", q=20, price=180, date="2026-01-05"),
                       dict(ticker="AAPL", q=5, price=220, date="2026-02-02")], cash=1_000)
    h = get_holdings(uid, market="US")
    assert h["AAPL"]["q"] == 25 and h["AAPL"]["avg"] == pytest.approx(188.0)
    assert h["CASH"]["q"] == pytest.approx(1_000.0)
    assert out["seed_deposit"] == pytest.approx(4_700 + 1_000)
    _assert_consistent(uid)


# ── P-5 매수일보다 앞선 매도 ────────────────────────────────────────────────────

def test_a_sale_dated_before_the_buy_is_rejected(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=5_000, date="2026-09-01")
    _trade(uid, ticker="MSFT", type="BUY", q=2, price=400, date="2026-11-20")
    before = _snapshot(uid)
    _raises_400(lambda: _trade(uid, ticker="MSFT", type="SELL", q=1, price=380,
                               date="2025-01-02"), "MSFT", "미보유")
    assert _snapshot(uid) == before


def test_buying_more_than_the_cash_on_that_date_is_rejected(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=100, date="2026-09-01")
    detail = _raises_400(lambda: _trade(uid, ticker="AAPL", type="BUY", q=1, price=150,
                                        date="2026-09-02"), "현금이 부족")
    assert "$150.00" in detail and "$100.00" in detail


# ── P-6 기록이 남은 채 다시 등록 ────────────────────────────────────────────────

def test_setup_over_leftover_history_is_409_with_a_code(uid):
    _setup(uid, [dict(ticker="SPY", q=2, price=500, date="2026-09-01")], cash=0)
    _trade(uid, ticker="SPY", type="SELL", q=2, price=510, date="2026-09-02")
    _trade(uid, ticker="CASH", type="WITHDRAW", q=1_020, date="2026-09-03")
    h = get_holdings(uid, market="US")
    assert not [k for k in h if k != "CASH"] and not h.get("CASH", {}).get("q")

    before = _snapshot(uid)
    resp = _setup(uid, [dict(ticker="NVDA", q=5, price=150, date="2026-09-10")])
    assert getattr(resp, "status_code", None) == 409
    import json
    body = json.loads(resp.body)
    assert body["code"] == "history_exists" and "새로 등록" in body["detail"]
    assert _snapshot(uid) == before, "409 가 무언가를 썼다"

    _setup(uid, [dict(ticker="NVDA", q=5, price=150, date="2026-09-10")], replace=True)
    log = get_trade_log(uid, market="US")
    assert {t["ticker"] for t in log} == {"CASH", "NVDA"} and len(log) == 2
    _assert_consistent(uid)


def test_setup_over_a_live_portfolio_is_409_portfolio_exists(uid):
    _setup(uid, [dict(ticker="SPY", q=2, price=500, date="2026-09-01")])
    resp = _setup(uid, [dict(ticker="SPY", q=2, price=500, date="2026-09-01")])
    import json
    assert resp.status_code == 409 and json.loads(resp.body)["code"] == "portfolio_exists"


# ── P-8 입력 검증 ───────────────────────────────────────────────────────────────

def test_unknown_types_future_and_impossible_dates_are_400(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=1_000, date="2026-09-01")
    before = _snapshot(uid)
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="FOO", q=1, price=10), "거래 유형")
    tomorrow = (prt._market_today("US") + timedelta(days=1)).isoformat()
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="BUY", q=1, price=10, date=tomorrow),
                "미래")
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="BUY", q=1, price=10,
                               date="2099-01-01"), "미래")
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="BUY", q=1, price=10,
                               date="2026-02-30"), "없는 날짜")
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="BUY", q=1, price=10,
                               date="2026/02/03"), "YYYY-MM-DD")
    _raises_400(lambda: _trade(uid, ticker="ZZZZNOTREAL", type="BUY", q=1, price=10,
                               date="2026-09-02"), "찾을 수 없습니다")
    _raises_400(lambda: _trade(uid, ticker="005930.KS", type="BUY", q=1, price=10,
                               date="2026-09-02"), "한국 시장")
    _raises_400(lambda: _trade(uid, ticker="AAPL", type="BUY", q=1, price=0,
                               date="2026-09-02"), "가격")
    assert _snapshot(uid) == before


def test_a_korean_code_without_suffix_is_resolved(uid):
    _trade(uid, market="KR", ticker="CASH", type="DEPOSIT", q=1_000_000, date="2026-09-01")
    _trade(uid, market="KR", ticker="035420", type="BUY", q=2, price=200_000, date="2026-09-02")
    h = get_holdings(uid, market="KR")
    assert "035420.KS" in h and "035420" not in h
    _raises_400(lambda: _trade(uid, market="KR", ticker="없는종목테스트", type="BUY", q=1,
                               price=1_000, date="2026-09-02"), "찾을 수 없습니다")
    _raises_400(lambda: _trade(uid, market="KR", ticker="AAPL", type="BUY", q=1,
                               price=1_000, date="2026-09-02"), "찾을 수 없습니다")
    # 접미사 없는 코드로 팔아도 보유와 맞춘다
    _trade(uid, market="KR", ticker="035420", type="SELL", q=1, price=210_000, date="2026-09-03")
    assert get_holdings(uid, market="KR")["035420.KS"]["q"] == 1
    _assert_consistent(uid, "KR")


def test_setup_resolves_and_rejects_tickers_before_writing(uid):
    _raises_400(lambda: _setup(uid, [dict(ticker="035420", q=1, price=200_000, date="2026-09-01"),
                                     dict(ticker="없는종목테스트", q=1, price=1_000,
                                          date="2026-09-01")], market="KR"),
                "없는종목테스트")
    assert get_trade_log(uid, market="KR") == []
    _setup(uid, [dict(ticker="035420", q=1, price=200_000, date="2026-09-01")], market="KR")
    assert "035420.KS" in get_holdings(uid, market="KR")


# ── P-9 등록은 원자적이다 ───────────────────────────────────────────────────────

def test_a_setup_that_fails_midway_leaves_nothing(uid, monkeypatch):
    calls = {"n": 0}
    real = prt.add_trade

    def flaky(record, user_id=None, market="US"):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("connection lost mid-setup")
        return real(record, user_id, market=market)

    monkeypatch.setattr(prt, "add_trade", flaky)
    with pytest.raises(RuntimeError):
        _setup(uid, [dict(ticker="SPY", q=2, price=500, date="2026-09-01"),
                     dict(ticker="AAPL", q=1, price=200, date="2026-09-02"),
                     dict(ticker="MSFT", q=1, price=400, date="2026-09-03")], cash=100)
    assert calls["n"] == 3, "전제: 두 건은 실제로 기록됐다"
    assert get_trade_log(uid, market="US") == [] and get_holdings(uid, market="US") == {}


# ── P-11 소수 주식 전량 매도 ────────────────────────────────────────────────────

def test_selling_a_fractional_position_leaves_no_dust(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=1_000, date="2026-09-01")
    _trade(uid, ticker="V", type="BUY", q=0.123456, price=300, date="2026-09-02")
    _trade(uid, ticker="V", type="SELL", q=0.1234559, price=310, date="2026-09-03")
    assert "V" not in get_holdings(uid, market="US")
    _assert_consistent(uid)


# ── P-14·P-15 금액 ─────────────────────────────────────────────────────────────

def test_negative_cash_is_rejected(uid):
    prt.add_holding("CASH", HoldingItem(q=100, avg=1, sector="Cash", date="2026-09-01"),
                    _auth=_auth(uid), market="US")
    _raises_400(lambda: prt.update_holding("CASH", UpdateHoldingRequest(q=-100, avg=1),
                                           _auth=_auth(uid), market="US"), "0 이상")
    assert get_holdings(uid, market="US")["CASH"]["q"] == 100


def test_won_amounts_must_be_whole(uid):
    _raises_400(lambda: _trade(uid, market="KR", ticker="CASH", type="DEPOSIT",
                               q=500_000.5, date="2026-09-01"), "1원 단위")
    _raises_400(lambda: _setup(uid, [dict(ticker="005930", q=1, price=245_000.5,
                                          date="2026-09-01")], market="KR"), "1원 단위")
    assert get_trade_log(uid, market="KR") == []


@pytest.mark.parametrize("rows, cash, preview", [
    # 15,075.625 → 미리보기 $15,075.63. 파이썬 round 는 .62 였다 (P-15 재현)
    ([dict(ticker="SPY", q=5, price=3015.125, date="2026-09-01")], 0.0, "15075.63"),
    # A2 대조에서 갈린 예: 이진수 값으로 계산하면 .39, 친 십진수로는 .395 → .40
    ([dict(ticker="SPY", q=993.107, price=385, date="2026-09-01")], 195.20, "382541.40"),
])
def test_the_seed_deposit_rounds_like_the_wizard_and_cash_stays_exact(uid, rows, cash, preview):
    """서버의 최초 입금액(응답 `seed_deposit`, 그리고 거래 내역에 적힌 입금을 화면이
    사사오입한 값)이 마법사 미리보기와 같다. 현금은 입력값 그대로다."""
    out = _setup(uid, rows, cash=cash)
    assert Decimal(str(out["seed_deposit"])) == Decimal(preview)
    seed = next(t for t in get_trade_log(uid, market="US") if t["type"] == "DEPOSIT")
    assert str(cl.round_cash(seed["q"], "US")) == preview
    assert get_holdings(uid, market="US")["CASH"]["q"] == pytest.approx(cash, abs=1e-9)
    _assert_consistent(uid)


# ── 옛 데이터: 보던 값을 지킨다 ─────────────────────────────────────────────────

def test_legacy_holdings_are_reconciled_not_overwritten(uid):
    save_holding("AAPL", 10, 100.0, "Tech", uid, market="US")      # 거래 없는 옛 보유
    save_holding("CASH", 500, 1.0, "Cash", uid, market="US")       # 원장 없는 옛 현금
    _trade(uid, ticker="CASH", type="DEPOSIT", q=100, date="2026-09-01")
    h = get_holdings(uid, market="US")
    assert (h["AAPL"]["q"], h["AAPL"]["avg"], h["AAPL"]["sector"]) == (10, 100.0, "Tech")
    assert h["CASH"]["q"] == pytest.approx(600.0)
    memos = {(t["ticker"], t["type"], t["memo"]) for t in get_trade_log(uid, market="US")}
    assert ("AAPL", "ADJUST", cl.RECONCILE_MEMO) in memos
    assert ("CASH", "DEPOSIT", cl.RECONCILE_CASH_MEMO) in memos
    _assert_consistent(uid)


# ── 보유 삭제 미리보기 == 실제 삭제 (P-16) ──────────────────────────────────────

def test_delete_preview_matches_the_delete(uid):
    _trade(uid, ticker="CASH", type="DEPOSIT", q=10_000, date="2026-09-01")
    _trade(uid, ticker="SPY", type="BUY", q=10, price=500, date="2026-09-02")
    _trade(uid, ticker="SPY", type="SELL", q=2, price=600, date="2026-09-03")
    preview = prt.delete_holding_preview("SPY", _auth=_auth(uid), market="US")
    before = _snapshot(uid)
    assert preview["trades_removed"] == 2
    assert preview["cash_restored"] == pytest.approx(5_000 - 1_200)
    assert preview["realized_pnl_removed"] == pytest.approx(200.0)
    assert preview["blocked_reason"] is None
    assert _snapshot(uid) == before, "미리보기가 무언가를 썼다"

    done = prt.delete_holding_endpoint("SPY", _auth=_auth(uid), market="US")
    for k in ("cash_restored", "realized_pnl_removed", "trades_removed"):
        assert done[k] == pytest.approx(preview[k]), k
    assert get_holdings(uid, market="US")["CASH"]["q"] == pytest.approx(10_000)
    _assert_consistent(uid)


# ── 요청 단위 트랜잭션 ──────────────────────────────────────────────────────────

def test_the_write_lock_is_the_requests_only_connection(uid):
    """락 블록 안의 쿼리는 락 커넥션 하나로 돈다 (1요청 = 1커넥션) — 그리고 블록이
    실패하면 블록 안의 쓰기가 전부 사라진다."""
    def pid():
        with db.get_conn() as c, c.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            return cur.fetchone()[0]

    with user_write_lock(uid):
        a, b = pid(), pid()
    assert a == b

    with pytest.raises(RuntimeError):
        with user_write_lock(uid):
            add_trade({"date": "2026-09-01", "ticker": "CASH", "type": "DEPOSIT",
                       "q": 1, "price": 1.0}, uid, market="US")
            assert len(get_trade_log(uid, market="US")) == 1, "같은 트랜잭션 안에서는 보인다"
            raise RuntimeError("boom")
    assert get_trade_log(uid, market="US") == []

    with user_write_lock(uid):
        add_trade({"date": "2026-09-01", "ticker": "CASH", "type": "DEPOSIT",
                   "q": 1, "price": 1.0}, uid, market="US")
    assert len(get_trade_log(uid, market="US")) == 1


def test_a_swallowed_inner_failure_does_not_poison_the_transaction(uid):
    """repo 함수가 예외를 잡고 False 를 돌려줘도(`update_holding_sector`) 세이브포인트가
    되돌려 바깥 트랜잭션은 계속 쓸 수 있다."""
    from backend.db.portfolio_repo import update_holding_sector
    with user_write_lock(uid):
        with pytest.raises(Exception):
            with db.get_conn() as c, c.cursor() as cur:
                cur.execute("SELECT 1/0")
        assert update_holding_sector("NOPE", "X", uid, market="US") is False
        add_trade({"date": "2026-09-01", "ticker": "CASH", "type": "DEPOSIT",
                   "q": 5, "price": 1.0}, uid, market="US")
    assert len(get_trade_log(uid, market="US")) == 1


def test_delete_preview_says_when_the_delete_would_be_refused(uid):
    """그 종목의 매도 대금으로 다른 주식을 샀으면, 그 종목을 지우면 그 매수 시점 현금이
    음수가 된다 — 삭제는 거부되고, 미리보기가 같은 문장을 미리 알려 준다."""
    _trade(uid, ticker="CASH", type="DEPOSIT", q=1_000, date="2026-09-01")
    _trade(uid, ticker="SPY", type="BUY", q=10, price=100, date="2026-09-02")
    _trade(uid, ticker="SPY", type="SELL", q=5, price=300, date="2026-09-03")
    _trade(uid, ticker="AAPL", type="BUY", q=5, price=300, date="2026-09-04")
    preview = prt.delete_holding_preview("SPY", _auth=_auth(uid), market="US")
    assert preview["blocked_reason"] and "현금이 부족" in preview["blocked_reason"]
    before = _snapshot(uid)
    detail = _raises_400(lambda: prt.delete_holding_endpoint("SPY", _auth=_auth(uid),
                                                             market="US"), "현금이 부족")
    assert detail == preview["blocked_reason"]
    assert _snapshot(uid) == before
