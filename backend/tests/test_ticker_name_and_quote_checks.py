"""
종목 입력 — 정확한 한국 종목명을 받고, 시세가 없는 종목은 새로 담지 않는다. 페어 문구.

  · 입력칸 예시가 '삼성전자' 인데 /ticker-price 는 코드로만 찾아 "티커 삼성전자를 찾을 수
    없습니다" 였다. 정확히 같은 이름이 한 종목일 때만 받는다 — 비슷한 후보를 고르지 않는다.
  · 상장 목록엔 있는데 시세가 없는 종목(NE-A·NE-W·AAC-U)이 거래 기록에 들어갔다.
  · 페어 "AAPL 는 현재 선택한 시장의 종목이 아닙니다" — 조사를 받침으로 고른다 (ISSUES Q-12).
네트워크·DB 없이 잰다.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.routers import portfolio as prt
from backend.services import korea_universe as ku
from backend.services import live_quotes as lq

LISTED = [{"ticker": "005930.KS", "name": "삼성전자"},
          {"ticker": "005930.KS", "name": "삼성전자"},              # 상장목록에 두 번 있는 종목
          {"ticker": "035420.KS", "name": "NAVER"},
          {"ticker": "111111.KS", "name": "같은이름"},
          {"ticker": "222222.KQ", "name": "같은이름"},
          {"ticker": "028260.KS", "name": "삼성물산"}]
NAMES = {"005930.KS": "삼성전자", "035420.KS": "NAVER", "033780.KS": "KT&G"}


@pytest.fixture
def kr_lists(monkeypatch):
    monkeypatch.setattr(ku, "get_listed_all", lambda: LISTED)
    monkeypatch.setattr(ku, "name_map", lambda: dict(NAMES))
    monkeypatch.setattr(prt, "_kr_name_memo", None)

    def lookup(sym):
        code = str(sym).upper().split(".")[0]
        for r in LISTED:
            if r["ticker"].split(".")[0] == code:
                return {"ticker": r["ticker"], "name": r["name"], "is_etf": False}
        return None
    monkeypatch.setattr(ku, "lookup", lookup)
    return lookup


def test_exact_name_only(kr_lists):
    assert prt._kr_tickers_by_exact_name("삼성전자") == ["005930.KS"]
    assert prt._kr_tickers_by_exact_name(" 삼성 전자 ") == ["005930.KS"]       # 공백 무시
    assert prt._kr_tickers_by_exact_name("naver") == ["035420.KS"]            # 대소문자 무시
    assert prt._kr_tickers_by_exact_name("삼성") == []                         # 접두 일치는 안 받는다
    assert prt._kr_tickers_by_exact_name("네이버") == []                       # 별칭도 안 받는다
    assert prt._kr_tickers_by_exact_name("같은이름") == ["111111.KS", "222222.KQ"]


def test_ticker_exists_resolves_an_exact_name_and_reports_ambiguity(kr_lists):
    assert prt.ticker_exists("삼성전자", market="KR") == {
        "ticker": "005930.KS", "exists": True, "name": "삼성전자"}
    amb = prt.ticker_exists("같은이름", market="KR")
    assert amb["exists"] is False and amb["ambiguous"] == 2
    assert prt.ticker_exists("삼성", market="KR")["exists"] is False


def test_ticker_price_accepts_the_full_korean_name(kr_lists, monkeypatch):
    from backend.services import markets
    monkeypatch.setattr(markets, "universe_lookup",
                        lambda t, m=None: kr_lists(t) if m == "KR" else None)
    asked = []
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: asked.append(sym) or {
        "price": 189_400.0, "change_1d_pct": 6.7, "session": "closed", "age_sec": 3.0})
    out = prt.get_ticker_price("삼성전자", _auth={"uid": "u"}, market="KR")
    assert out["ticker"] == "005930.KS" and out["price"] == 189_400.0
    assert asked == ["005930.KS"]
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("같은이름", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 404 and "2개" in e.value.detail
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("삼성", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 404


def test_resolve_ticker_takes_an_exact_name_before_a_write(kr_lists, monkeypatch):
    monkeypatch.setattr(prt, "_new_position_has_price", lambda sym, market: True)
    assert prt._resolve_ticker("삼성전자", "KR") == "005930.KS"
    with pytest.raises(HTTPException) as e:
        prt._resolve_ticker("같은이름", "KR")
    assert "같은 이름의 종목이 2개" in e.value.detail


# ── 시세를 얻을 수 없는 새 종목 ───────────────────────────────────────────────

def test_a_listed_ticker_without_any_quote_is_rejected(monkeypatch):
    monkeypatch.setattr(prt, "ticker_exists", lambda ticker="", market="US": {
        "ticker": ticker, "exists": True, "name": ""})
    monkeypatch.setattr(lq, "last_stored_dates", lambda t: {})
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: None)
    with pytest.raises(HTTPException) as e:
        prt._resolve_ticker("NE-A", "US")
    assert e.value.status_code == 400 and "시세를 받을 수 없는 종목" in e.value.detail


def test_a_quote_or_a_recent_db_close_is_enough(monkeypatch):
    from datetime import date, timedelta
    monkeypatch.setattr(prt, "ticker_exists", lambda ticker="", market="US": {
        "ticker": ticker, "exists": True, "name": ""})
    monkeypatch.setattr(lq, "last_stored_dates", lambda t: {"AAPL": date.today() - timedelta(days=3)})
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: pytest.fail("DB 종가가 있는데 시세를 물었다"))
    assert prt._resolve_ticker("AAPL", "US") == "AAPL"
    monkeypatch.setattr(lq, "last_stored_dates", lambda t: {})
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: {"price": 231.0, "age_sec": 30.0})
    assert prt._resolve_ticker("AAPL", "US") == "AAPL"
    # 몇 달 묵은 스냅샷은 '얻을 수 있는 시세' 가 아니다
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: {"price": 231.0, "age_sec": 90 * 86400.0})
    with pytest.raises(HTTPException):
        prt._resolve_ticker("AAPL", "US")


def test_existing_holdings_are_not_rechecked(monkeypatch):
    monkeypatch.setattr(prt, "_new_position_has_price", lambda s, m: pytest.fail("기존 보유를 다시 검사했다"))
    assert prt._resolve_ticker("ne-a", "US", known={"NE-A"}) == "NE-A"


# ── 페어 문구 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ticker, subject", [
    ("AAPL", "AAPL은(는)"),        # 라틴 문자 끝 — 읽는 법이 하나가 아니라 두 형태 (korean_text)
])
def test_pairs_other_market_message_has_no_fixed_particle(ticker, subject):
    from backend.routers import signals
    with pytest.raises(HTTPException) as e:
        signals.pairs_auto(ticker=ticker, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert e.value.status_code == 400
    assert e.value.detail == f"{subject} 현재 선택한 시장의 종목이 아닙니다."
    assert " 는 " not in e.value.detail


# 티커 모양이 아닌 입력(한글 이름이 그대로 온 것)은 시장 탓이 아니라 '찾지 못했다' 다 (QA 2026-11-30 —
# 'KODEX 200' 이 "…은 현재 선택한 시장의 종목이 아닙니다" 였다). 예전에는 '삼성'·'하이브' 도 위 문장의
# 조사 검사에 쓰였다 — 그 입력은 이제 이 문장으로 간다.
@pytest.mark.parametrize("ticker", ["삼성", "하이브", "KODEX 200"])
def test_pairs_name_input_is_not_found_not_other_market(ticker):
    from backend.routers import signals
    with pytest.raises(HTTPException) as e:
        signals.pairs_auto(ticker=ticker, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert e.value.status_code == 400
    assert e.value.detail.startswith(f"'{ticker}' 종목을 찾지 못했습니다")
    assert "시장의 종목이 아닙니다" not in e.value.detail
