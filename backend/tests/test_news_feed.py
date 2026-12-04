"""
포트폴리오 뉴스 탭의 두 갈래 — 시장·매크로 / 종목 (services/news_feed.py, 운영자 요청 2026-12-04).

예전 탭은 보유 종목 기사(종목당 2건)와 시장 기사를 한 목록에 섞어 18건으로 잘랐다. 재는 것:

- 시장 기사는 시장별 출처다 (§2.1): 한국은 네이버(코스피·코스닥·환율·금리·한은), 미국은 FMP 일반
  뉴스 — 서로의 출처를 부르지 않는다. 네이버가 죽으면 야후 짝이 있는 자리만 야후로, 없는 자리는 실패로 센다
- 종목 기사는 종목마다: 한국은 네이버를 한국어 이름으로, 미국은 FMP 종목 뉴스(기관 보유 공시 기사 거름)
- 종목당 건수 상한 · 최근 7일 창 · 중복 제거(주소/제목) · 두 종목에 걸린 기사는 한 건 + tickers 둘
- 한 종목 실패는 그 종목만 status='failed' — 나머지는 정상, 빈 결과는 'empty' (실패와 구별, §2.3)
- 공용 캐시 키에 시장이 들어가고 사용자 식별자는 없다
- 라우터: 전부 실패면 503, 종목 경로는 로그인 필수

외부 호출은 전부 대역이다 (conftest 가 네트워크를 막는다).
"""
from __future__ import annotations

import time
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.services import fmp
from backend.services import naver_news as nn
from backend.services import news_feed as nf

NOW = 1_796_000_000                       # 2026-12 중순 어느 시각 (고정)
H = 3600


@pytest.fixture
def keys(monkeypatch):
    """공용 캐시 대역 — 키를 기록하고 받기 함수를 그대로 부른다."""
    seen: list[str] = []

    def fake_many(fetches, **kw):
        seen.extend(fetches)
        return {k: f() for k, f in fetches.items()}
    monkeypatch.setattr("backend.services.shared_cache.get_or_fetch_many", fake_many)
    return seen


def _hit(title, url, ts):
    return {"title": title, "url": url, "datetime": ts, "description": ""}


# ── 시장·매크로 ────────────────────────────────────────────────────────────────

def test_kr_macro_uses_naver_topics_dedupes_and_windows(monkeypatch, keys):
    asked = []

    def fake_search(query, display=20, market="KR", must_contain=None, **kw):
        asked.append((query, must_contain, market))
        if query == "코스피":
            return [_hit("코스피 2% 상승 마감", "https://www.yna.co.kr/a?x=1", NOW - H),
                    _hit("코스피·코스닥 동반 상승", "https://www.hankyung.com/b", NOW - 2 * H),
                    _hit("코스피 옛 기사", "https://mk.co.kr/old", NOW - 9 * 86400)]     # 7일 창 밖
        if query == "코스닥":
            return [_hit("코스피·코스닥 동반 상승", "https://www.hankyung.com/b", NOW - 2 * H)]  # 겹침
        return []
    monkeypatch.setattr(nn, "search_news", fake_search)
    monkeypatch.setattr(fmp, "general_news", mock.Mock(side_effect=AssertionError("한국 시장 뉴스를 FMP 로")))
    out = nf.get_market_news("KR", now=NOW)

    assert {q for q, _, _ in asked} == {"코스피", "코스닥", "원달러 환율", "기준금리", "한은"}
    assert all(m == "KR" for _, _, m in asked)
    assert ("기준금리", "금리", "KR") in asked                         # 제목 거름말
    heads = [i["headline"] for i in out["items"]]
    assert heads == ["코스피 2% 상승 마감", "코스피·코스닥 동반 상승"]   # 최신순 · 중복 한 번 · 창 밖 제외
    assert out["items"][0]["ticker"] == "MACRO" and out["items"][0]["topic"] == "코스피"
    assert out["items"][0]["source"] == "연합뉴스"                     # 도메인 → 매체 이름
    assert out["failed_sources"] == [] and out["sources"] == 5
    assert all(k.startswith("news:v2:KR:macro:") for k in keys)
    assert not any("body" in i or "description" in i for i in out["items"])   # 본문은 싣지 않는다


def test_kr_macro_falls_back_to_yahoo_only_where_a_pair_exists(monkeypatch, keys):
    monkeypatch.setattr(nn, "search_news", mock.Mock(side_effect=nn.NaverNewsUnavailable("401")))
    searched = []

    def fake_yahoo(sym, n):
        searched.append(sym)
        return [{"headline": f"{sym} news", "url": f"https://y/{sym}", "source": "Yahoo", "datetime": NOW - H}]
    monkeypatch.setattr(nf, "_yahoo_search", fake_yahoo)
    out = nf.get_market_news("KR", now=NOW)
    assert sorted(searched) == ["USDKRW=X", "^KQ11", "^KS11"]
    assert sorted(out["failed_sources"]) == ["bok", "rate"]        # 야후 짝이 없는 자리는 실패로
    assert len(out["items"]) == 3


def test_us_macro_uses_fmp_general_once_and_never_naver(monkeypatch, keys):
    monkeypatch.setenv("FMP_API_KEY", "test")
    monkeypatch.setattr(nn, "search_news", mock.Mock(side_effect=AssertionError("미국 뉴스를 네이버로")))
    calls = []

    def fake_general(limit=20):
        calls.append(limit)
        return [{"title": "Fed holds rates", "url": "https://r/1", "publisher": "Reuters",
                 "publishedDate": "2026-12-01 09:00:00"},
                {"title": "", "url": "https://r/2", "publishedDate": "2026-12-01 09:00:00"},    # 제목 없음
                {"title": "No time", "url": "https://r/3", "publishedDate": None},            # 시각 없음
                {"title": "Foo Inc. (FOO) Q4 2026 Earnings Call Transcript", "url": "https://r/4",
                 "publishedDate": "2026-12-01 09:00:00"}]                                     # 회사 녹취록 — 시장 기사 아님
    monkeypatch.setattr(fmp, "general_news", fake_general)
    out = nf.get_market_news("US", now=1_796_200_000)
    assert len(calls) == 1
    assert [i["headline"] for i in out["items"]] == ["Fed holds rates"]
    assert out["items"][0]["source"] == "Reuters"
    assert keys == [nf.macro_key("US", "fmp_general", 40)]


def test_macro_failure_is_none_not_empty(monkeypatch, keys):
    monkeypatch.setenv("FMP_API_KEY", "test")
    monkeypatch.setattr(fmp, "general_news", mock.Mock(side_effect=fmp.FMPError("boom")))
    out = nf.get_market_news("US", now=NOW)
    assert out["items"] == [] and out["failed_sources"] == ["fmp_general"]


# ── 종목 ──────────────────────────────────────────────────────────────────────

def test_stock_news_per_ticker_cap_window_partial_failure_and_merge(monkeypatch, keys):
    monkeypatch.setenv("FMP_API_KEY", "test")
    monkeypatch.setattr("backend.services.korea_universe.name_map",
                        lambda: {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스", "035420.KS": "NAVER"})
    shared = _hit("삼성전자·SK하이닉스 HBM 경쟁", "https://www.edaily.co.kr/s", NOW - H // 2)

    def fake_search(query, display=20, market="KR", must_contain=None, **kw):
        assert must_contain == query                               # 제목에 이름
        if query == "삼성전자":
            return [shared] + [_hit(f"삼성전자 기사 {i}", f"https://a/{i}", NOW - i * H) for i in range(1, 13)]
        if query == "SK하이닉스":
            return [shared, _hit("SK하이닉스 옛 기사", "https://b/old", NOW - 8 * 86400)]
        if query == "네이버":
            return []
        raise AssertionError(query)
    monkeypatch.setattr(nn, "search_news", fake_search)

    def fake_stock(symbols, limit=20):
        assert symbols == ["AAPL"]
        return [{"title": "Apple unveils", "url": "https://f/1", "publisher": "CNBC",
                 "publishedDate": "2026-12-12 10:00:00"},
                {"title": "$AAPL Shares Sold by Foo Capital", "url": "https://f/2",
                 "publishedDate": "2026-12-12 09:00:00"}]                 # 기관 보유 공시 — 거른다
    monkeypatch.setattr(fmp, "stock_news", fake_stock)

    # BAD 는 받기가 실패한다 (None) — 그 종목만 빠진다
    real_fetch = nf._fetch_stock
    monkeypatch.setattr(nf, "_fetch_stock", lambda t, n, since: None if t == "BAD" else real_fetch(t, n, since))

    out = nf.get_stock_news(["005930.KS", "000660.KS", "035420.KS", "AAPL", "BAD", "aapl", "CASH"],
                            market="KR", per_ticker=5, now=NOW)
    st = {t["ticker"]: t for t in out["tickers"]}
    assert list(st) == ["005930.KS", "000660.KS", "035420.KS", "AAPL", "BAD"]   # 대문자·중복·CASH 정리, 순서 유지
    assert st["BAD"]["status"] == "failed" and out["failed"] == ["BAD"]
    assert st["035420.KS"]["status"] == "empty" and st["035420.KS"]["count"] == 0
    assert st["005930.KS"]["count"] == 5                           # 종목당 상한
    # 두 종목에 걸린 기사는 한 건, tickers 둘 — SK하이닉스 쪽에서도 센다
    merged = [i for i in out["items"] if i["headline"] == shared["title"]]
    assert len(merged) == 1 and merged[0]["tickers"] == ["005930.KS", "000660.KS"]
    sk = [i for i in out["items"] if "000660.KS" in i["tickers"]]
    assert sk and all(i["datetime"] >= NOW - 7 * 86400 for i in sk)
    assert st["000660.KS"]["count"] == len(sk)
    assert [i["datetime"] for i in out["items"]] == sorted((i["datetime"] for i in out["items"]), reverse=True)
    assert keys == [nf.stock_key("KR", t, 5) for t in st]
    assert all(k.startswith("news:v2:KR:stock:") for k in keys)


def test_us_stock_news_from_fmp_filters_filings(monkeypatch, keys):
    monkeypatch.setenv("FMP_API_KEY", "test")
    monkeypatch.setattr(nn, "search_news", mock.Mock(side_effect=AssertionError("미국 종목을 네이버로")))
    ts = "2026-12-12 10:00:00"
    monkeypatch.setattr(fmp, "stock_news", lambda symbols, limit=20: [
        {"title": "Apple unveils", "url": "https://f/1", "publisher": "CNBC", "publishedDate": ts},
        {"title": "Apple unveils", "url": "https://f/1?utm=x", "publisher": "CNBC", "publishedDate": ts},  # 중복
        {"title": "$AAPL Shares Sold by Foo Capital", "url": "https://f/2", "publishedDate": ts},
    ])
    now = 1_797_100_000
    out = nf.get_stock_news(["AAPL"], market="US", now=now)
    assert [i["headline"] for i in out["items"]] == ["Apple unveils"]
    assert out["items"][0]["source"] == "CNBC" and out["items"][0]["tickers"] == ["AAPL"]
    assert out["tickers"] == [{"ticker": "AAPL", "status": "ok", "count": 1}]
    assert keys == ["news:v2:US:stock:AAPL:8"]


def test_kr_stock_falls_back_to_yahoo_when_naver_is_down(monkeypatch, keys):
    monkeypatch.setattr(nn, "search_news", mock.Mock(side_effect=nn.NaverNewsUnavailable("429")))
    monkeypatch.setattr("backend.services.korea_universe.name_map", lambda: {"005930.KS": "삼성전자"})
    seen = []
    monkeypatch.setattr("backend.services.daily_report._fetch_yf_news",
                        lambda t, max_items=5: seen.append(t) or
                        [{"title": "Samsung item", "link": "https://y/1", "publisher": "Yahoo", "_ts": NOW - H}])
    out = nf.get_stock_news(["005930.KS"], market="KR", now=NOW)
    assert seen == ["005930.KS"]
    assert out["tickers"][0]["status"] == "ok"


def test_kr_stock_naver_down_and_yahoo_empty_is_failed_not_empty(monkeypatch, keys):
    """네이버가 닫히고 야후도 비면 '기사 없음' 이 아니라 실패 (§2.3) — 이름을 몰라 야후로 간 종목은 'empty'."""
    monkeypatch.setattr(nn, "search_news", mock.Mock(side_effect=nn.NaverNewsUnavailable("429")))
    monkeypatch.setattr("backend.services.korea_universe.name_map", lambda: {"005930.KS": "삼성전자"})
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: None)
    monkeypatch.setattr("backend.services.daily_report._fetch_yf_news", lambda t, max_items=5: [])
    out = nf.get_stock_news(["005930.KS", "999999.KS"], market="KR", now=NOW)
    st = {t["ticker"]: t["status"] for t in out["tickers"]}
    assert st == {"005930.KS": "failed", "999999.KS": "empty"}
    assert out["failed"] == ["005930.KS"]


def test_ticker_cap_reports_omitted(monkeypatch, keys):
    monkeypatch.setattr(nf, "_fetch_stock", lambda t, n, since: [])
    many = [f"T{i}" for i in range(nf.STOCK_MAX_TICKERS + 3)]
    out = nf.get_stock_news(many, market="US", now=NOW)
    assert len(out["tickers"]) == nf.STOCK_MAX_TICKERS
    assert out["omitted"] == many[nf.STOCK_MAX_TICKERS:]
    assert all(t["status"] == "empty" for t in out["tickers"])


def test_no_tickers_is_empty_not_failure(keys):
    out = nf.get_stock_news([], market="US", now=NOW)
    assert out["items"] == [] and out["tickers"] == [] and out["failed"] == []


@pytest.mark.parametrize("url, want", [
    ("https://www.yna.co.kr/view/AKR1", "연합뉴스"),
    ("https://biz.chosun.com/x", "조선비즈"),
    ("https://news.chosun.com/x", "조선일보"),
    ("https://n.news.naver.com/a/1", "네이버"),
    ("https://www.unknown-paper.kr/a", "unknown-paper.kr"),
    ("", ""),
])
def test_publisher_of(url, want):
    assert nf.publisher_of(url) == want


def test_dedupe_by_url_or_title():
    items = [{"headline": "A 기사!", "url": "https://x/1?a=1"},
             {"headline": "A 기사", "url": "https://x/2"},            # 제목 같음(기호 무시)
             {"headline": "B", "url": "https://x/1"},                  # 주소 같음(쿼리 무시)
             {"headline": "C", "url": "https://x/3"}]
    assert [i["headline"] for i in nf.dedupe(items)] == ["A 기사!", "C"]


# ── 라우터 ────────────────────────────────────────────────────────────────────

def _client(user=True):
    from backend.routers import market as mr
    from backend.services.auth import current_user
    from backend.services.markets import market_param
    app = FastAPI()
    app.include_router(mr.router)
    if user:
        app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    return TestClient(app, raise_server_exceptions=False), market_param


def test_route_macro_all_failed_is_503_partial_is_200(monkeypatch):
    c, _ = _client()
    monkeypatch.setattr(nf, "get_market_news", lambda market: {
        "market": market, "items": [], "failed_sources": ["a", "b"], "sources": 2})
    r = c.get("/api/market/news/macro?market=KR")
    assert r.status_code == 503 and "다시 시도해" in r.json()["detail"]
    monkeypatch.setattr(nf, "get_market_news", lambda market: {
        "market": market, "items": [], "failed_sources": ["a"], "sources": 2})
    r = c.get("/api/market/news/macro?market=KR")
    assert r.status_code == 200 and r.json()["failed_sources"] == ["a"]


def test_route_stocks_reads_holdings_by_token_uid_not_query(monkeypatch):
    """종목은 토큰 uid 의 보유에서 (§2.2) — 쿼리의 티커는 받지 않는다. 원가 큰 순."""
    got, asked = {}, []

    def fake_holdings(uid, market="US"):
        asked.append((uid, market))
        return {"MSFT": {"q": 1, "avg": 100.0}, "AAPL": {"q": 10, "avg": 200.0}, "NVDA": {"q": 1, "avg": 100.0}}
    monkeypatch.setattr("backend.db.portfolio_repo.get_holdings", fake_holdings)

    def fake(tickers, market="US", per_ticker=8):
        got.update(tickers=tickers, market=market, per=per_ticker)
        return {"market": market, "items": [], "tickers": [{"ticker": t, "status": "empty", "count": 0} for t in tickers],
                "failed": [], "omitted": [], "per_ticker": per_ticker, "window_days": 7}
    monkeypatch.setattr(nf, "get_stock_news", fake)
    anon, _ = _client(user=False)
    assert anon.get("/api/market/news/stocks").status_code in (401, 403)
    c, _ = _client()
    r = c.get("/api/market/news/stocks?tickers=TSLA,GME&per=5&market=KR")
    assert r.status_code == 200
    assert asked == [("u1", "KR")]
    assert got == {"tickers": ["AAPL", "MSFT", "NVDA"], "market": "KR", "per": 5}   # 쿼리 티커 무시 · 원가 순
    assert c.get("/api/market/news/stocks?per=11").status_code == 422    # 종목당 상한


def test_route_stocks_no_holdings_is_200_empty(monkeypatch):
    monkeypatch.setattr("backend.db.portfolio_repo.get_holdings", lambda uid, market="US": {})
    monkeypatch.setattr(nf, "_fetch_stock", mock.Mock(side_effect=AssertionError("보유 없는데 출처 호출")))
    c, _ = _client()
    r = c.get("/api/market/news/stocks")
    assert r.status_code == 200
    assert r.json()["items"] == [] and r.json()["tickers"] == []


def test_route_stocks_holdings_db_failure_is_503_without_internal_text(monkeypatch):
    monkeypatch.setattr("backend.db.portfolio_repo.get_holdings",
                        mock.Mock(side_effect=RuntimeError("DB 미연결 — secret-host:5432")))
    c, _ = _client()
    r = c.get("/api/market/news/stocks")
    assert r.status_code == 503
    assert "secret-host" not in r.text


def test_route_stocks_all_failed_is_503(monkeypatch):
    c, _ = _client()
    monkeypatch.setattr("backend.db.portfolio_repo.get_holdings", lambda uid, market="US": {"AAPL": {"q": 1, "avg": 1}})
    monkeypatch.setattr(nf, "get_stock_news", lambda tickers, market="US", per_ticker=8: {
        "market": market, "items": [], "tickers": [{"ticker": "AAPL", "status": "failed", "count": 0}],
        "failed": ["AAPL"], "omitted": [], "per_ticker": 8, "window_days": 7})
    assert c.get("/api/market/news/stocks").status_code == 503


def test_kr_stock_pages_further_only_when_first_page_is_short(monkeypatch, keys):
    """첫 쪽(최신 100건)이 몇 시간 치뿐이라 제목 일치가 0건이던 종목(에코프로비엠, 2026-12-04 실측)."""
    monkeypatch.setattr("backend.services.korea_universe.name_map",
                        lambda: {"247540.KQ": "에코프로비엠", "005930.KS": "삼성전자"})
    calls = []

    def fake_search(query, display=20, market="KR", must_contain=None, pages=1, stop_before=None):
        calls.append((query, pages, stop_before))
        if query == "삼성전자":
            return [_hit(f"삼성전자 {i}", f"https://s/{i}", NOW - i * 60) for i in range(1, 20)]
        if pages == 1:
            return []
        return [_hit("에코프로비엠 기관 순매도", "https://e/1", NOW - 24 * H)]
    monkeypatch.setattr(nn, "search_news", fake_search)
    out = nf.get_stock_news(["247540.KQ", "005930.KS"], market="KR", now=NOW)
    st = {t["ticker"]: t for t in out["tickers"]}
    assert st["247540.KQ"] == {"ticker": "247540.KQ", "status": "ok", "count": 1}
    assert st["005930.KS"]["count"] == nf.STOCK_PER_TICKER_DEFAULT
    assert [c for c in calls if c[0] == "삼성전자"] == [("삼성전자", 1, None)]      # 넉넉하면 더 받지 않는다
    paged = [c for c in calls if c[0] == "에코프로비엠" and c[1] > 1]
    assert len(paged) == 1 and paged[0][2] % 3600 == 0 and paged[0][2] <= NOW - 7 * 86400
