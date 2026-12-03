"""
포트폴리오 주변의 작은 계약들 (2026-11-27).

  ① 수집기가 한국 상장목록을 미리 받아 둔다 (`korea_universe.warm_listing`). 운영은 KIND 가
     해외 IP 403 이라 네이버 전 페이지로 받는데, 그게 첫 한국 요청 안에서 돌아 ~11초를 기다렸다.
     있고 젊으면 아무것도 안 하고, 실패해도 가격 수집을 막지 않는다.
  ② `/ticker-price` — 상장 목록에 있는데 시세만 못 받았으면 **503**, 목록에 없으면 404.
     문장의 종목은 한국이면 이름이다 (코드가 아니라).
  ③ 조사는 `korean_text.josa` 한 곳의 규칙이다 — 숫자는 읽는 소리, 라틴은 '은(는)'.
  ④ 등록(/setup · 보유 등록)은 매수만 남긴다 — 현금 삭제(2026-12-03)로 시드·짝 입금이 없다.

네트워크·DB 없이 잰다.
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


# ── ④ 등록은 매수만 남긴다 (현금 삭제 2026-12-03) ──────────────────────────────
#
# 예전 ④ 는 '/setup 의 시드 입금은 origin=seed 로 알아본다' 였다. 현금이 없어지면서 시드 입금과
# 그 재계산 장치(`_seed_deposit` · `_is_early_buy` · `_seed_resync_plan`)가 없어졌다.

def _ledger_stub(monkeypatch, written):
    monkeypatch.setattr(prt, "_resolve_ticker", lambda raw, market, known=frozenset(), label="": str(raw).upper())
    monkeypatch.setattr(prt, "_ledger_tickers", lambda uid, market: set())
    monkeypatch.setattr(prt, "add_trade", lambda rec, uid, market="US": written.append(dict(rec)) or len(written))
    monkeypatch.setattr(prt, "user_write_lock", lambda uid: contextlib.nullcontext())
    monkeypatch.setattr(prt, "_start_sector_lookup", lambda *a, **k: None)
    def _write(uid, market, apply, **kw):
        ctx = SimpleNamespace(holdings={}, trades=[], sectors={}, new_tickers=[])
        return apply(ctx), ctx
    monkeypatch.setattr(prt, "_ledger_write", _write)


def test_setup_writes_only_buys(monkeypatch):
    """/setup 은 줄마다 매수 한 건 — 시드 입금이 없다. 보내 온 `cash` 는 읽지 않는다."""
    from backend.models.portfolio import PortfolioSetupRequest, SetupHolding
    written: list = []
    _ledger_stub(monkeypatch, written)
    out = prt.setup_portfolio(PortfolioSetupRequest(holdings=[SetupHolding(ticker="MSFT", q=1, price=250,
                                                                          date="2026-11-02")],
                                                    cash=1_500),
                              _auth={"uid": "u"}, market="US")
    assert [(r["ticker"], r["type"]) for r in written] == [("MSFT", "ADD")]
    assert all(r.get("origin") in (None, "user") for r in written)
    assert out["invested"] == pytest.approx(250.0) and "seed_deposit" not in out


def test_registering_a_holding_writes_one_marked_buy(monkeypatch):
    """보유 등록은 origin='registration' 매수 한 건 — 예전의 같은 금액 입금 짝이 없다."""
    written: list = []
    _ledger_stub(monkeypatch, written)
    prt.add_holding("NVDA", HoldingItem(q=2, avg=120, date="2026-11-02"), _auth={"uid": "u"}, market="US")
    assert [(r["ticker"], r["type"], r["origin"]) for r in written] == [("NVDA", "ADD", "registration")]
