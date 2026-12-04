"""한국 거래 검증 문장은 코드가 아니라 이름으로 — 시총 상위 사전이 비어 있어도 (QA 2026-12-04).

R-4 로 문장마다 `routers/portfolio._ticker_label` 을 거치게 했지만, 그 함수는 시총 상위 사전
(`korea_universe._NAME_KEY`, 수집기가 7일 TTL 로 다시 쓴다)만 봤다. 수집이 멈춘 개발 DB 에서는 그 키가
없어 — 상장목록(`_ALL_KEY`, 30일)은 캐시에 있는데도 —

    "2026-12-03 시점 005930.KS 보유 수량(20주)보다 많이 매도할 수 없습니다"
    "이 거래를 지우면 035720.KS 매도 1건의 취득원가가 사라집니다"

로 나갔다. 이제 `korea_universe.cached_name` 이 `name_map` 과 같은 겹(시총 상위 → 상장 전체 → ETF)을
**캐시만** 본다 — 이 문장은 쓰기 락 안에서 만들어지므로 원천(네트워크)은 부르지 않는다 (§2.2).
미국은 티커 그대로다.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.services import korea_universe as ku
from backend.services.cash_ledger import Violation

_LISTED = [{"ticker": "005930.KS", "name": "삼성전자"},
           {"ticker": "035720.KS", "name": "카카오"},
           {"ticker": "247540.KQ", "name": "에코프로비엠"}]
_ETF = {"rows": [{"ticker": "069500.KS", "name": "KODEX 200", "kind": "etf"}]}


def _no_network(*a, **k):
    raise AssertionError("문장용 종목명 조회가 원천(네트워크)을 불렀다")


@pytest.fixture
def caches(monkeypatch):
    """시총 상위 사전은 **없고**(개발 DB 실측), 상장목록·ETF 목록은 캐시에 있다."""
    state = {ku._NAME_KEY: None, ku._ALL_KEY: list(_LISTED), ku._ETF_KEY: dict(_ETF)}
    monkeypatch.setattr(ku, "_common", lambda key, remember_empty=False: state.get(key))
    monkeypatch.setattr(ku, "_stale", lambda key, max_age=3600.0: None)
    for fn in ("name_map", "get_listed_all", "fetch_top_by_marketcap", "fetch_listed_from_krx",
               "fetch_listed_from_naver", "fetch_etf_etn_from_naver"):
        if hasattr(ku, fn):
            monkeypatch.setattr(ku, fn, _no_network)
    return state


@pytest.mark.parametrize("ticker, want", [
    ("005930.KS", "삼성전자"),
    ("035720.KS", "카카오"),
    ("247540.KQ", "에코프로비엠"),
    ("069500.KS", "KODEX 200"),          # ETF — 상장법인 목록에 없다
    ("AAPL", "AAPL"),                    # 미국은 티커 그대로
    ("999999.KS", "999999.KS"),          # 모르면 코드 (지어내지 않는다)
])
def test_ticker_label_reads_every_cached_layer(caches, ticker, want):
    from backend.routers import portfolio as prt
    assert prt._ticker_label(ticker) == want


def test_top_names_still_win_over_the_listing(caches):
    """`name_map` 과 같은 우선순위 — 시총 상위 사전(개명이 빨리 든다)이 상장목록을 이긴다."""
    from backend.routers import portfolio as prt
    caches[ku._NAME_KEY] = {"035720.KS": "카카오(새 이름)"}
    assert prt._ticker_label("035720.KS") == "카카오(새 이름)"
    assert prt._ticker_label("005930.KS") == "삼성전자"


def test_a_broken_cache_falls_back_to_the_code_with_a_warning(monkeypatch, caplog):
    from backend.routers import portfolio as prt

    def boom(key, remember_empty=False):
        raise RuntimeError("db down")
    monkeypatch.setattr(ku, "_common", boom)
    with caplog.at_level("WARNING"):
        assert prt._ticker_label("005930.KS") == "005930.KS"
    assert any("종목명 캐시 조회 실패" in r.getMessage() for r in caplog.records)


def _v(ticker, held, q, typ="SOLD"):
    return Violation(kind="position", date="2026-12-03", ticker=ticker, shortfall=q - held,
                     held=held, trade_id=1, trade_type=typ, trade_ticker=ticker, trade_q=q)


@pytest.mark.parametrize("v, needle", [
    (_v("005930.KS", 20, 25), "2026-12-03 시점 삼성전자 보유 수량(20주)보다"),
    (_v("035720.KS", 0, 1), "카카오 미보유"),
    (_v("005930.KS", 2, 5, typ="ADJUST"), "삼성전자 보유 수량이 부족합니다"),
])
def test_violation_messages_name_the_korean_stock(caches, v, needle):
    from backend.routers import portfolio as prt
    msg = prt._violation_message(v, "KR")
    assert needle in msg, msg
    assert ".KS" not in msg


def test_us_violation_message_keeps_the_ticker(caches):
    from backend.routers import portfolio as prt
    msg = prt._violation_message(_v("AAPL", 20, 25), "US")
    assert "2026-12-03 시점 AAPL 보유 수량(20주)보다" in msg


# ── 실DB: 라우터를 끝까지 ─────────────────────────────────────────────────────

@pytest.fixture
def uid(db_uid, monkeypatch, caches):
    from backend.routers import portfolio as prt

    def exists(ticker="", market="US"):
        t = (ticker or "").upper().strip()
        for r in _LISTED:
            if r["ticker"].split(".")[0] == t.split(".")[0]:
                return {"ticker": r["ticker"], "exists": True, "name": r["name"]}
        return {"ticker": t, "exists": t in {"AAPL"}, "name": None}
    monkeypatch.setattr(prt, "ticker_exists", exists)
    monkeypatch.setattr(prt, "_new_position_has_price", lambda sym, market: True)
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    return db_uid


def _err(fn, status=400):
    with pytest.raises(HTTPException) as e:
        fn()
    assert e.value.status_code == status, (e.value.status_code, e.value.detail)
    return str(e.value.detail)


def test_overselling_and_orphaning_a_sell_name_the_korean_stock(uid):
    from backend.db.portfolio_repo import get_trade_log
    from backend.models.portfolio import AddTradeRequest
    from backend.routers import portfolio as prt

    def trade(**kw):
        return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth={"uid": uid}, market="KR")

    trade(ticker="005930.KS", type="BUY", q=20, price=70_000, date="2026-12-01")
    over = _err(lambda: trade(ticker="005930.KS", type="SELL", q=25, price=71_000, date="2026-12-03"))
    assert "2026-12-03 시점 삼성전자 보유 수량(20주)보다" in over, over
    assert "005930" not in over

    trade(ticker="035720.KS", type="BUY", q=3, price=40_000, date="2026-12-01")
    trade(ticker="035720.KS", type="SELL", q=1, price=41_000, date="2026-12-02")
    buy = next(t for t in get_trade_log(uid, market="KR")
               if t["ticker"] == "035720.KS" and t["type"] == "ADD")
    orphan = _err(lambda: prt.delete_trade_endpoint(buy["id"], _auth={"uid": uid}, market="KR"))
    assert orphan.startswith("이 거래를 지우면 카카오 매도 1건의 취득원가가 사라집니다"), orphan
    assert "035720" not in orphan
