"""
포트폴리오 주변의 작은 계약들 (2026-11-27).

  ① 수집기가 한국 상장목록을 미리 받아 둔다 (`korea_universe.warm_listing`). 운영은 KIND 가
     해외 IP 403 이라 네이버 전 페이지로 받는데, 그게 첫 한국 요청 안에서 돌아 ~11초를 기다렸다.
     있고 젊으면 아무것도 안 하고, 실패해도 가격 수집을 막지 않는다.
  ② `/ticker-price` — 상장 목록에 있는데 시세만 못 받았으면 **503**, 목록에 없으면 404.
     문장의 종목은 한국이면 이름이다 (코드가 아니라).
  ③ 조사는 `korean_text.josa` 한 곳의 규칙이다 — 숫자는 읽는 소리, 라틴은 '은(는)'.
  ④ /setup 의 시드 입금은 메모가 아니라 `origin='seed'` 로 알아본다 (메모는 옛 NULL 행만).

네트워크·DB 없이 잰다 (④ 의 실DB 왕복은 test_seed_origin_live 에 있다).
"""
from __future__ import annotations

import contextlib
import logging
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.models.portfolio import HoldingItem
from backend.routers import portfolio as prt
from backend.services import korea_universe as ku
from backend.services import live_quotes as lq


# ── ① 상장목록 예열 ───────────────────────────────────────────────────────────

@pytest.fixture
def listing_db(monkeypatch):
    """common_cache 의 상장목록 행 — {키: (값, 남은 수명 초)}. 원천 호출은 기록만."""
    state = {"entries": {}, "calls": []}

    def entries(keys):
        return state["entries"] if state["entries"] is not None else None
    monkeypatch.setattr("backend.db.market_cache.get_common_entries", entries)

    def fetch(refresh=False):
        state["calls"].append(refresh)
        return [{"ticker": "005930.KS", "name": "삼성전자"}]
    monkeypatch.setattr(ku, "get_listed_all", fetch)
    monkeypatch.setattr(ku, "_kind_down_until", 0.0)
    return state


_ROWS = [{"ticker": "005930.KS", "name": "삼성전자"}, {"ticker": "950130.KQ", "name": "엑세스바이오"}]


def test_a_young_listing_is_left_alone(listing_db):
    """7일보다 젊으면 원천을 부르지 않는다 — 20분마다 도는 수집기가 하는 일은 DB 조회 한 번."""
    listing_db["entries"] = {ku._ALL_KEY: (_ROWS, ku._LISTING_TTL_SEC - 3600)}
    out = ku.warm_listing()
    assert out["action"] == "fresh" and listing_db["calls"] == []


def test_a_missing_listing_is_fetched(listing_db):
    listing_db["entries"] = {}
    out = ku.warm_listing()
    assert out["action"] == "fetched" and listing_db["calls"] == [False]


def test_an_old_listing_is_refreshed_before_it_expires(listing_db):
    """만료(30일) 직후의 첫 요청도 원천을 기다린다 — 그 전에 새로 받는다 (refresh=True)."""
    listing_db["entries"] = {ku._ALL_KEY: (_ROWS, ku._LISTING_TTL_SEC - ku._LISTING_REFRESH_AGE_SEC - 60)}
    out = ku.warm_listing()
    assert out["action"] == "refreshed" and listing_db["calls"] == [True]


def test_warming_skips_while_the_sources_are_backing_off(listing_db, monkeypatch):
    import time
    listing_db["entries"] = {}
    monkeypatch.setattr(ku, "_kind_down_until", time.monotonic() + 600)
    assert ku.warm_listing()["action"] == "skipped" and listing_db["calls"] == []


def test_warming_never_raises(listing_db, monkeypatch, caplog):
    listing_db["entries"] = {}
    monkeypatch.setattr(ku, "get_listed_all", lambda refresh=False: (_ for _ in ()).throw(RuntimeError("naver 503")))
    with caplog.at_level(logging.WARNING):
        out = ku.warm_listing()
    assert out["action"] == "failed"
    assert any("예열 실패" in r.getMessage() for r in caplog.records)
    listing_db["entries"] = None                                  # DB 를 못 읽음
    assert ku.warm_listing()["action"] == "skipped"


def test_the_kr_collector_warms_the_listing_and_a_failure_does_not_stop_prices(monkeypatch):
    """수집기 훅 — 한국 수집이 예열을 부르고, 예열이 터져도 가격 수집은 이어진다. 미국은 안 부른다."""
    from backend.db import scheduler as sch
    from backend.services import price_source
    calls = []

    def boom():
        calls.append("warm")
        raise RuntimeError("listing down")
    monkeypatch.setattr(ku, "warm_listing", boom)
    monkeypatch.setattr(price_source, "purge_expired_once_a_day", lambda: None)
    # 예열 뒤의 첫 단계 — 여기까지 오면 가격 수집이 이어진 것이다. 대상 없음으로 일찍 끝낸다.
    monkeypatch.setattr(sch, "_universe_for", lambda market: calls.append(f"universe:{market}") or [])
    monkeypatch.setattr(sch, "_held_tickers", lambda market: [])
    out = sch._update_daily_prices(max_tickers=1, market="KR")
    assert calls == ["warm", "universe:KR"], calls
    assert out["processed"] == 0
    calls.clear()
    sch._update_daily_prices(max_tickers=1, market="US")
    assert calls == ["universe:US"], "미국 수집이 한국 상장목록을 예열했다"


# ── ② /ticker-price: 있는 종목의 시세 실패는 503, 문장은 이름 ────────────────────

@pytest.fixture
def kr_listed(monkeypatch):
    """한국 상장목록에 삼성전자가 있고, 시세 경로는 전부 비었다 (KR 은 FMP 가 아니라 yfinance)."""
    monkeypatch.setattr("backend.services.markets.universe_lookup",
                        lambda sym, market: {"ticker": "005930.KS", "name": "삼성전자"}
                        if sym.split(".")[0] in ("005930", "삼성전자") else None)
    monkeypatch.setattr(prt, "_kr_tickers_by_exact_name",
                        lambda raw: ["005930.KS"] if raw.strip() == "삼성전자" else [])
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: None)
    # 이름 사전 캐시는 비었다 — 상장 목록의 이름으로 말해야 한다 (코드가 아니라)
    monkeypatch.setattr(ku, "_common", lambda key, remember_empty=False: None)
    monkeypatch.setattr(ku, "_stale", lambda key, max_age=3600.0: None)
    return monkeypatch


class _EmptyHist:
    empty = True


@pytest.mark.parametrize("typed", ["005930", "삼성전자", "005930.KS"])
def test_a_listed_korean_stock_without_a_quote_is_503_named(kr_listed, typed):
    import yfinance as yf
    kr_listed.setattr(yf, "Ticker", lambda sym: SimpleNamespace(history=lambda period: _EmptyHist()))
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price(typed, _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 503, "있는 종목인데 404 — 화면이 종목을 놓는다"
    assert e.value.detail == "삼성전자 시세를 지금 받아오지 못했습니다 — 잠시 뒤 다시 시도해 주세요"
    assert "005930" not in e.value.detail


def test_a_quote_source_error_is_503_and_hides_the_exception(kr_listed):
    import yfinance as yf

    def boom(sym):
        raise RuntimeError("yahoo internal xyz")
    kr_listed.setattr(yf, "Ticker", boom)
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("005930", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 503
    assert "xyz" not in e.value.detail and "삼성전자" in e.value.detail


def test_an_unlisted_ticker_is_still_404(kr_listed, monkeypatch):
    """대조군 — 목록이 있는데 없는 종목은 404 다 (KR 은 목록이 있어야 '없음' 이라고 말한다)."""
    monkeypatch.setattr(prt, "_kr_listing_or_503", lambda raw: None)
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("123456", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 404


def test_the_same_name_message_uses_the_josa_rule(kr_listed, monkeypatch):
    monkeypatch.setattr(prt, "_kr_tickers_by_exact_name", lambda raw: ["111111.KS", "222222.KQ"])
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("같은이름", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 404
    assert e.value.detail.startswith("'같은이름'과 같은 이름의 종목이 2개"), e.value.detail


# ── ③ 조사는 한 곳의 규칙 ──────────────────────────────────────────────────────

def test_the_router_has_no_private_josa():
    assert not hasattr(prt, "_josa"), "라우터 전용 조사 함수가 남았다 — korean_text.josa 를 쓴다"
    from backend.services.korean_text import josa
    assert prt.josa is josa


def test_an_impossible_date_reads_the_digit():
    """'2026-02-30 은(는)' 이 아니라 읽는 소리('영') 대로 '2026-02-30은'."""
    with pytest.raises(HTTPException) as e:
        prt._parse_date("2026-02-30", "US")
    assert "2026-02-30은 없는 날짜입니다" in e.value.detail, e.value.detail


@pytest.mark.parametrize("label, expected", [
    ("삼성전자", "삼성전자는 이미 보유 중입니다"),
    ("KODEX 200", "KODEX 200은 이미 보유 중입니다"),     # 숫자 끝 — 예전: 'KODEX 200은(는)'
    ("NAVER", "NAVER은(는) 이미 보유 중입니다"),         # 라틴 끝 — 두 형태
    ("AAPL", "AAPL은(는) 이미 보유 중입니다"),
])
def test_already_held_uses_the_shared_josa(monkeypatch, label, expected):
    """보유 등록 중복(409) 문장 — 락·원장은 대역으로, 문장만 본다."""
    monkeypatch.setattr(prt, "_resolve_ticker", lambda raw, market, known=frozenset(), label="": "X.KS")
    monkeypatch.setattr(prt, "_ledger_tickers", lambda uid, market: set())
    monkeypatch.setattr(prt, "_ticker_label", lambda t: label)
    monkeypatch.setattr(prt, "user_write_lock", lambda uid: contextlib.nullcontext())
    monkeypatch.setattr(prt, "_ledger_write",
                        lambda uid, market, apply, **kw: (apply(SimpleNamespace(holdings={"X.KS": {}})), None))
    with pytest.raises(HTTPException) as e:
        prt.add_holding("X.KS", HoldingItem(q=1, avg=100, date="2026-10-02"), _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 409
    assert e.value.detail.startswith(expected), e.value.detail


# ── ④ 시드는 출처 표식으로 ─────────────────────────────────────────────────────

def _dep(id_, memo, origin, date="2026-11-02", q=1_750.0):
    return {"id": id_, "date": date, "ticker": "CASH", "type": "DEPOSIT", "q": q, "price": 1.0,
            "memo": memo, "origin": origin}


def _buy(id_, memo, origin, date="2026-10-05"):
    return {"id": id_, "date": date, "ticker": "AMZN", "type": "ADD", "q": 1.0, "price": 200.0,
            "memo": memo, "origin": origin}


def test_a_user_deposit_with_the_seed_memo_is_not_the_seed():
    """사용자가 입금 메모에 '포트폴리오 등록' 이라고 써도 시드가 아니다 (표식 'user')."""
    trades = [_dep(1, "포트폴리오 등록", "user", date="2026-09-01"), _dep(2, "포트폴리오 등록", "seed")]
    assert prt._seed_deposit(trades)["id"] == 2


def test_a_seed_with_an_edited_memo_is_still_the_seed():
    """시드 입금의 메모를 고쳐도(update_trade_by_id 는 origin 을 그대로 둔다) 시드다."""
    seed = _dep(7, "내가 고친 메모 (원래 입금 2026-11-02 · 1750)", "seed", date="2026-10-05", q=1_950.0)
    assert prt._seed_deposit([seed])["id"] == 7
    assert prt._seed_origin(seed)[:2] == ("2026-11-02", 1750.0)


def test_legacy_rows_without_a_marker_still_use_the_memo():
    assert prt._seed_deposit([_dep(3, "포트폴리오 등록", None)])["id"] == 3
    assert prt._seed_deposit([_dep(4, "그냥 입금", None)]) is None
    assert prt._is_early_buy(_buy(5, "최초 입금에 포함", None)) is True


def test_an_early_buy_needs_the_marker_and_the_tag():
    assert prt._is_early_buy(_buy(1, "최초 입금에 포함", "seed")) is True
    # 사용자가 메모에 꼬리표 글자를 직접 쓴 보통 매수 — 시드 입금을 부풀리면 없던 현금이 생긴다
    assert prt._is_early_buy(_buy(2, "최초 입금에 포함", "user")) is False
    # 날짜를 고쳐 꼬리표가 떨어진 이른 매수 (표식은 남는다) — 더는 시드가 치르지 않는다
    assert prt._is_early_buy(_buy(3, "메모", "seed")) is False


def test_a_spoofed_early_tag_does_not_inflate_the_seed():
    seed = _dep(1, "포트폴리오 등록", "seed")
    assert prt._seed_resync_plan([seed, _buy(2, "최초 입금에 포함", "user")]) is None
    plan = prt._seed_resync_plan([seed, _buy(3, "최초 입금에 포함", "seed")])
    assert plan is not None and plan["q"] == pytest.approx(1_950.0) and plan["date"] == "2026-10-05"


def test_setup_writes_the_seed_marker(monkeypatch):
    """/setup 의 시드 입금은 origin='seed' 로 기록된다 (매수는 사용자 행 'user')."""
    from backend.models.portfolio import PortfolioSetupRequest, SetupHolding
    written = []
    monkeypatch.setattr(prt, "_resolve_ticker", lambda raw, market, known=frozenset(), label="": str(raw).upper())
    monkeypatch.setattr(prt, "add_trade", lambda rec, uid, market="US": written.append(dict(rec)) or len(written))
    monkeypatch.setattr(prt, "user_write_lock", lambda uid: contextlib.nullcontext())
    monkeypatch.setattr(prt, "_start_sector_lookup", lambda *a, **k: None)
    monkeypatch.setattr(prt, "_ledger_write",
                        lambda uid, market, apply, **kw: (apply(SimpleNamespace(holdings={}, trades=[],
                                                                                keep_cash_row=False)), None))
    prt.setup_portfolio(PortfolioSetupRequest(holdings=[SetupHolding(ticker="MSFT", q=1, price=250,
                                                                    date="2026-11-02")], cash=1_500),
                        _auth={"uid": "u"}, market="US")
    dep = [r for r in written if r["ticker"] == "CASH"]
    assert len(dep) == 1 and dep[0]["origin"] == "seed"
    assert all(r.get("origin") in (None, "user") for r in written if r["ticker"] != "CASH")
    from backend.db.portfolio_repo import TRADE_ORIGINS
    assert "seed" in TRADE_ORIGINS
