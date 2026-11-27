"""
한국 포트폴리오 쓰기의 남은 문구·입력 (2026-11-25 3차 재검증, ISSUES R-4 와 작은 것들).

  · 거래 삭제 거부(뒤 매도의 취득원가가 사라질 때) 문장이 "000660.KS" 였다 — 바로 옆 거래
    표는 'SK하이닉스'. `/setup` 검증 행 라벨도 정식 티커("005930.KS: …")였다.
    이름은 `_ticker_label` 과 같은 **캐시만 보는** 조회다 — 이 문장들은 쓰기 락 안에서
    만들어진다 (§2.2 — 느린 네트워크는 락 밖). 그래서 원천(`name_map`)은 부르면 실패한다.
  · API 로 한국 **정확한 이름**으로 매도하면 풀지 않아 '미보유' 로 거부됐다 (매수는 푼다).
  · ✎ 정정이 원화 소수 평단(245,000.5)을 그대로 받았다 — 다른 원화 입력은 1원 단위.
    지금 평단 그대로(166,666.6667 처럼 매수 평균이라 소수인 값)를 다시 보내는 것은 된다.

실DB 다 (test_ledger_writes 와 같은 방식 — 라우터 함수를 직접 부른다). 상장 확인·시세
확인·섹터 조회만 바꾼다.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.db.portfolio_repo import get_holdings, get_trade_log
from backend.models.portfolio import (
    AddTradeRequest, HoldingItem, PortfolioSetupRequest, SetupHolding, UpdateHoldingRequest,
)
from backend.routers import portfolio as prt
from backend.services import korea_universe as ku

_LISTED = [{"ticker": "005930.KS", "name": "삼성전자"},
           {"ticker": "000660.KS", "name": "SK하이닉스"},
           {"ticker": "035420.KS", "name": "NAVER"}]
_NAMES = {r["ticker"]: r["name"] for r in _LISTED}


def _fake_exists(ticker: str = "", market: str = "US"):
    t = (ticker or "").upper().strip()
    if market == "KR":
        for r in _LISTED:
            if r["ticker"].split(".")[0] == t.split(".")[0] or r["name"].upper() == t:
                return {"ticker": r["ticker"], "exists": True, "name": r["name"]}
        return {"ticker": t, "exists": False, "name": None}
    return {"ticker": t, "exists": t in {"AAPL", "MSFT"}, "name": None}


@pytest.fixture
def uid(db_uid, monkeypatch):
    monkeypatch.setattr(prt, "ticker_exists", _fake_exists)
    monkeypatch.setattr(prt, "_new_position_has_price", lambda sym, market: True)
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    # 이름 사전 캐시(문장용) — 락 안에서는 이것만 본다.
    real = ku._common
    monkeypatch.setattr(ku, "_common", lambda key, remember_empty=False:
                        dict(_NAMES) if key == ku._NAME_KEY else real(key, remember_empty))
    # 상장목록·사전 원천 — 매도 이름 풀기(락 밖)가 쓴다. 메모는 비운다.
    monkeypatch.setattr(ku, "get_listed_all", lambda: _LISTED)
    monkeypatch.setattr(ku, "name_map", lambda: dict(_NAMES))
    monkeypatch.setattr(prt, "_kr_name_memo", None)
    return db_uid


@pytest.fixture
def no_name_source(monkeypatch):
    """락 안의 문장이 이름 원천(네트워크)을 부르면 실패한다."""
    monkeypatch.setattr(ku, "name_map", lambda: (_ for _ in ()).throw(
        AssertionError("락 안에서 종목명 원천(네트워크)을 불렀다")))


def _auth(uid):
    return {"uid": uid}


def _trade(uid, market="KR", **kw):
    return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth=_auth(uid), market=market)


def _setup(uid, rows, cash=0.0, market="KR"):
    return prt.setup_portfolio(
        PortfolioSetupRequest(holdings=[SetupHolding(**r) for r in rows], cash=cash),
        _auth=_auth(uid), market=market)


def _err(fn, status=400):
    with pytest.raises(HTTPException) as e:
        fn()
    assert e.value.status_code == status, (e.value.status_code, e.value.detail)
    return str(e.value.detail)


# ── R-4: 문장은 이름으로 ───────────────────────────────────────────────────────

def test_trade_delete_refusal_names_the_korean_stock(uid, no_name_source):
    _setup(uid, [dict(ticker="000660.KS", q=3, price=700_000, date="2026-10-01")], cash=2_000_000)
    _trade(uid, ticker="000660.KS", type="SELL", q=1, price=1_158_000, date="2026-11-24")
    buy = next(t for t in get_trade_log(uid, market="KR") if t["type"] == "ADD")
    msg = _err(lambda: prt.delete_trade_endpoint(buy["id"], _auth=_auth(uid), market="KR"))
    assert msg.startswith("이 거래를 지우면 SK하이닉스 매도 1건의 취득원가가 사라집니다"), msg
    assert "000660" not in msg


@pytest.mark.parametrize("row, needle", [
    (dict(ticker="000660.KS", q=1, price=700_000.5, date="2026-10-01"), "1원 단위"),
    (dict(ticker="000660.KS", q=0, price=700_000, date="2026-10-01"), "수량"),
    (dict(ticker="000660.KS", q=1, price=700_000, date=""), "매수일"),
])
def test_setup_row_labels_name_the_korean_stock(uid, row, needle):
    msg = _err(lambda: _setup(uid, [row]))
    assert msg.startswith("SK하이닉스: ") and needle in msg, msg
    assert "000660" not in msg
    assert get_trade_log(uid, market="KR") == []


def test_holding_messages_name_the_korean_stock(uid, no_name_source):
    _setup(uid, [dict(ticker="005930.KS", q=2, price=100_000, date="2026-10-01")])
    dup = _err(lambda: prt.add_holding("005930.KS", HoldingItem(q=1, avg=100_000, date="2026-10-02"),
                                       _auth=_auth(uid), market="KR"), status=409)
    assert dup.startswith("삼성전자는 이미 보유 중입니다"), dup
    gone = _err(lambda: prt.update_holding("000660.KS", UpdateHoldingRequest(q=1, avg=1),
                                           _auth=_auth(uid), market="KR"), status=404)
    assert gone.startswith("SK하이닉스 미보유"), gone


# ── 매도: 정확한 한국 이름도 푼다 ─────────────────────────────────────────────

def test_selling_by_the_exact_korean_name_sells_the_holding(uid):
    _setup(uid, [dict(ticker="000660.KS", q=3, price=700_000, date="2026-10-01")])
    _trade(uid, ticker="SK하이닉스", type="SELL", q=1, price=1_158_000, date="2026-11-24")
    assert get_holdings(uid, market="KR")["000660.KS"]["q"] == 2
    sold = [t for t in get_trade_log(uid, market="KR") if t["type"] == "SOLD"]
    assert [t["ticker"] for t in sold] == ["000660.KS"], "이름 글자가 티커로 저장됐다"
    # 공백·대소문자는 무시한다 (매수 쪽 `_kr_tickers_by_exact_name` 과 같은 규칙)
    _trade(uid, ticker="sk하이닉스 ", type="SELL", q=1, price=1_158_000, date="2026-11-24")
    assert get_holdings(uid, market="KR")["000660.KS"]["q"] == 1


def test_a_partial_name_is_not_guessed_and_an_unheld_name_says_so_by_name(uid):
    _setup(uid, [dict(ticker="000660.KS", q=3, price=700_000, date="2026-10-01")])
    before = get_trade_log(uid, market="KR")
    msg = _err(lambda: _trade(uid, ticker="SK하이", type="SELL", q=1, price=1_000, date="2026-11-24"))
    assert "미보유" in msg
    msg = _err(lambda: _trade(uid, ticker="삼성전자", type="SELL", q=1, price=1_000, date="2026-11-24"))
    assert msg.startswith("삼성전자 미보유"), msg
    assert get_trade_log(uid, market="KR") == before


def test_a_name_lookup_failure_is_503_not_a_false_unheld(uid, monkeypatch):
    _setup(uid, [dict(ticker="000660.KS", q=3, price=700_000, date="2026-10-01")])

    def boom(text):
        raise RuntimeError("naver down")
    monkeypatch.setattr(prt, "_kr_tickers_by_exact_name", boom)
    msg = _err(lambda: _trade(uid, ticker="SK하이닉스", type="SELL", q=1, price=1_000,
                              date="2026-11-24"), status=503)
    assert "종목명" in msg and "naver" not in msg


# ── ✎ 정정: 원화 평단은 1원 단위 (지금 평단 그대로면 소수도) ────────────────────

def test_pencil_edit_rejects_a_new_fractional_won_average(uid):
    # 1주 @100,000 + 2주 @100,001 → 평단 100,000.6667 (매수 평균이라 소수)
    _setup(uid, [dict(ticker="005930.KS", q=1, price=100_000, date="2026-10-01"),
                 dict(ticker="005930.KS", q=2, price=100_001, date="2026-10-02")])
    h = get_holdings(uid, market="KR")["005930.KS"]
    avg = float(h["avg"])
    assert avg != round(avg)

    def edit(q, a):
        return prt.update_holding("005930.KS", UpdateHoldingRequest(q=q, avg=a),
                                  _auth=_auth(uid), market="KR")

    before = get_trade_log(uid, market="KR")
    msg = _err(lambda: edit(4, 245_000.5))
    assert "1원 단위" in msg, msg
    assert get_trade_log(uid, market="KR") == before, "거부된 정정이 기록을 남겼다"
    # 화면은 수량만 고칠 때 지금 평단(소수)을 그대로 다시 보낸다 — 받아야 한다
    edit(4, avg)
    assert get_holdings(uid, market="KR")["005930.KS"]["q"] == 4
    edit(4, 101_000)
    assert float(get_holdings(uid, market="KR")["005930.KS"]["avg"]) == pytest.approx(101_000)


def test_pencil_edit_keeps_fractional_dollars(uid):
    prt.add_holding("CASH", HoldingItem(q=10_000, avg=1, date="2026-10-01"),
                    _auth=_auth(uid), market="US")
    _trade(uid, market="US", ticker="AAPL", type="BUY", q=2, price=200, date="2026-10-02")
    prt.update_holding("AAPL", UpdateHoldingRequest(q=2, avg=200.1234), _auth=_auth(uid), market="US")
    assert float(get_holdings(uid, market="US")["AAPL"]["avg"]) == pytest.approx(200.1234)
