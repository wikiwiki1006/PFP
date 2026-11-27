"""
한국 뉴스는 네이버 뉴스 검색에서 **한국어 종목명**으로 찾는다 — ISSUES Q-3 (운영자 결정).

예전 한국 뉴스 탭은 야후 검색(^KS11·^KQ11·USDKRW=X)이라 영문 일반 기사 4건, 그중 2건은
미국 회사의 6일 전 기사였다. 재는 것:

- 출처 순서: NAVER API HUB(X-NCP-APIGW-API-KEY-ID/KEY) → 개발자센터(X-Naver-Client-Id/
  Secret, 검색 키 → 로그인 앱 키). 한쪽이 401 이어도 다른 쪽을 쓴다
- API HUB 본문은 `text/plain;charset=UTF-8` 이다 — Content-Type 과 무관하게 UTF-8 JSON 으로 읽는다
- `<b>` 태그·HTML 엔티티 제거, pubDate 파싱, 중복 제거, 최신순, 제목 거름
- 둘 다 못 쓰면 `NaverNewsUnavailable` — 실패 창 동안 다시 부르지 않고 경고는 한 번.
  `market_data` 는 그때 예전 경로(야후)로 내려간다. 기사를 지어내지 않는다
- 오류 본문 모양이 무엇이든(개발자센터·API Gateway·HTML) 터지지 않는다

HTTP 는 `requests.get` 대역이다 (conftest 가 네트워크와 네이버 키를 막는다).
"""
from __future__ import annotations

import json
import logging
from unittest import mock

import pytest

from backend.services import market_data as md
from backend.services import naver_news as nn

HUB = "https://naverapihub.apigw.ntruss.com/search/v1/news"
DEV = "https://openapi.naver.com/v1/search/news.json"


class _Resp:
    def __init__(self, status: int, body, content_type="text/plain;charset=UTF-8"):
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        if isinstance(body, (dict, list)):
            self.content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            self.content = str(body).encode("utf-8")
        # requests 가 text/plain 에 charset 이 없을 때 하는 일 — ISO-8859-1 로 읽어 한글이 깨진다
        self.text = self.content.decode("latin-1")

    def json(self):
        return json.loads(self.text)


def _item(title, url, pub, desc=""):
    return {"title": title, "originallink": url, "link": url + "?naver", "description": desc,
            "pubDate": pub}


_OK_BODY = {"lastBuildDate": "Mon, 23 Nov 2026 10:00:00 +0900", "total": 3, "start": 1, "display": 3,
            "items": [
                _item("<b>삼성전자</b>, &quot;HBM4&quot; 양산 &amp; 공급", "https://a.kr/1",
                      "Mon, 23 Nov 2026 09:00:00 +0900"),
                _item("반도체 업황 — <b>삼성전자</b> 실적", "https://a.kr/2",
                      "Mon, 23 Nov 2026 10:30:00 +0900"),
                _item("<b>삼성전자</b>, &quot;HBM4&quot; 양산 &amp; 공급", "https://b.kr/dup",
                      "Mon, 23 Nov 2026 09:05:00 +0900"),          # 같은 제목 — 하나만
                _item("코스피 마감 시황", "https://a.kr/3", "Mon, 23 Nov 2026 08:00:00 +0900",
                      desc="<b>삼성전자</b> 2% 상승"),            # 제목에 이름이 없다
                _item("날짜를 못 읽는 기사", "https://a.kr/4", "not a date"),
            ]}


@pytest.fixture
def http(monkeypatch):
    """requests.get 대역. `routes` 에 URL → 응답(또는 예외)을 둔다."""
    calls: list[tuple[str, dict, dict]] = []
    routes: dict = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {}), dict(headers or {})))
        r = routes.get(url)
        if isinstance(r, Exception):
            raise r
        if r is None:
            raise AssertionError(f"unexpected URL {url}")
        return r

    monkeypatch.setattr("requests.get", fake_get)
    md._cache.clear()
    nn.reset_state()
    yield {"calls": calls, "routes": routes}
    md._cache.clear()
    nn.reset_state()


@pytest.fixture
def hub_keys(monkeypatch):
    monkeypatch.setenv("NAVER_API_HUB_CLIENT_ID", "hub-id")
    monkeypatch.setenv("NAVER_API_HUB_CLIENT_SECRET", "hub-secret")


@pytest.fixture
def dev_keys(monkeypatch):
    monkeypatch.setenv("NAVER_CLIENT_ID", "login-id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "login-secret")


def test_api_hub_first_with_its_headers_and_text_plain_json(http, hub_keys, dev_keys):
    http["routes"][HUB] = _Resp(200, _OK_BODY)
    out = nn.search_news("삼성전자", display=50, must_contain="삼성전자")
    url, params, headers = http["calls"][0]
    assert url == HUB and len(http["calls"]) == 1
    assert headers == {"X-NCP-APIGW-API-KEY-ID": "hub-id", "X-NCP-APIGW-API-KEY": "hub-secret"}
    assert params == {"query": "삼성전자", "display": 50, "start": 1, "sort": "date"}
    titles = [n["title"] for n in out]
    assert titles == ["반도체 업황 — 삼성전자 실적", '삼성전자, "HBM4" 양산 & 공급'], titles
    assert out[0]["url"] == "https://a.kr/2"                 # originallink 를 쓴다
    assert out[0]["datetime"] == 1795397400                  # 2026-11-23 10:30 KST


def test_hub_failure_falls_through_to_developers_center(http, hub_keys, dev_keys):
    http["routes"][HUB] = _Resp(401, {"error": {"errorCode": "200", "message": "Authentication Failed",
                                                "details": "Invalid authentication information."}})
    http["routes"][DEV] = _Resp(200, _OK_BODY, content_type="application/json")
    out = nn.search_news("삼성전자", must_contain="삼성전자")
    assert [c[0] for c in http["calls"]] == [HUB, DEV]
    assert http["calls"][1][2] == {"X-Naver-Client-Id": "login-id", "X-Naver-Client-Secret": "login-secret"}
    assert len(out) == 2
    # 다음 검색어: 실패한 HUB 는 실패 창이라 건너뛴다
    http["calls"].clear()
    nn.search_news("SK하이닉스")
    assert [c[0] for c in http["calls"]] == [DEV]


def test_search_key_beats_login_app_key(http, dev_keys, monkeypatch):
    monkeypatch.setenv("NAVER_SEARCH_CLIENT_ID", "search-id")
    monkeypatch.setenv("NAVER_SEARCH_CLIENT_SECRET", "search-secret")
    http["routes"][DEV] = _Resp(200, _OK_BODY)
    nn.search_news("삼성전자")
    assert [c[0] for c in http["calls"]] == [DEV]            # HUB 키가 없어 HUB 는 부르지 않는다
    assert http["calls"][0][2]["X-Naver-Client-Id"] == "search-id"


@pytest.mark.parametrize("hub, dev", [
    (_Resp(401, {"error": {"errorCode": "200", "message": "Authentication Failed"}}),
     _Resp(401, {"errorMessage": "Scopes are Empty", "errorCode": "024"})),
    (_Resp(429, "<html>Too Many Requests</html>"), _Resp(403, "")),
    (_Resp(200, {"unexpected": "shape"}), _Resp(200, "not json at all")),
    (ConnectionError("down"), TimeoutError("slow")),
], ids=["401-both", "429-html-403-empty", "shape-changed", "network"])
def test_both_failing_raises_once_logs_and_stops_calling(http, hub_keys, dev_keys, caplog, hub, dev):
    http["routes"][HUB], http["routes"][DEV] = hub, dev
    with caplog.at_level(logging.WARNING, logger="backend.services.naver_news"):
        with pytest.raises(nn.NaverNewsUnavailable):
            nn.search_news("삼성전자")
        with pytest.raises(nn.NaverNewsUnavailable):
            nn.search_news("SK하이닉스")
    assert len(http["calls"]) == 2, "inside the failure window Naver must not be called again"
    warns = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warns) == 2, [r.getMessage() for r in warns]        # 출처마다 한 번
    assert not any("hub-secret" in r.getMessage() or "login-secret" in r.getMessage() for r in warns)


def test_developers_scope_error_is_reported_readably(http, dev_keys, caplog):
    http["routes"][DEV] = _Resp(401, {"errorMessage": "Scopes are Empty : Authentication failed.",
                                      "errorCode": "024"})
    with caplog.at_level(logging.WARNING, logger="backend.services.naver_news"):
        with pytest.raises(nn.NaverNewsUnavailable):
            nn.search_news("삼성전자")
    assert any("024" in r.getMessage() and "Scopes are Empty" in r.getMessage() for r in caplog.records)


def test_no_keys_means_no_http(http):
    with pytest.raises(nn.NaverNewsUnavailable):
        nn.search_news("삼성전자")
    assert http["calls"] == []


def test_results_are_cached_per_market_and_query(http, hub_keys):
    http["routes"][HUB] = _Resp(200, _OK_BODY)
    nn.search_news("삼성전자")
    nn.search_news("삼성전자", must_contain="실적")
    assert len(http["calls"]) == 1
    assert any(k.startswith("naver_news:KR:삼성전자") for k in md._cache)


@pytest.mark.parametrize("raw, want", [
    ("<b>삼성전자</b> &quot;HBM&quot; &amp; 3&lt;4", '삼성전자 "HBM" & 3<4'),
    ("  여러   칸\n줄  ", "여러 칸 줄"), (None, ""),
])
def test_clean_text(raw, want):
    assert nn.clean_text(raw) == want


# ── market_data 연결 ──────────────────────────────────────────────────────────

def test_korean_news_tab_uses_naver_by_korean_name(monkeypatch):
    asked = []

    def fake_search(query, display=20, market="KR", must_contain=None):
        asked.append((query, must_contain, market))
        return [{"title": f"{query} 기사", "url": f"https://n/{query}", "datetime": 1795397400,
                 "description": ""}]
    monkeypatch.setattr(nn, "search_news", fake_search)
    monkeypatch.setattr(md, "_cached", lambda key, ttl, f: f())
    monkeypatch.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    monkeypatch.setattr("backend.services.korea_universe.name_map",
                        lambda: {"005930.KS": "삼성전자", "035420.KS": "NAVER"})
    with mock.patch("yfinance.Search", side_effect=AssertionError("한국 뉴스를 야후로")), \
         mock.patch("backend.services.daily_report._fetch_yf_news",
                    side_effect=AssertionError("한국 종목 뉴스를 야후로")):
        out = md.get_portfolio_news(["005930.KS", "035420.KS"], market="KR")
    queries = {q for q, _, _ in asked}
    assert {"삼성전자", "네이버"} <= queries, asked          # 코드가 아니라 이름 · NAVER 는 한글로
    assert {"코스피", "코스닥", "원달러 환율"} <= queries
    assert all(m == "KR" for _, _, m in asked)
    assert {o["ticker"] for o in out} == {"005930.KS", "035420.KS", "MACRO"}


def test_korean_news_falls_back_to_yahoo_when_naver_is_unavailable(monkeypatch):
    monkeypatch.setattr(nn, "search_news",
                        mock.Mock(side_effect=nn.NaverNewsUnavailable("401")))
    monkeypatch.setattr(md, "_cached", lambda key, ttl, f: f())
    monkeypatch.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    monkeypatch.setattr("backend.services.korea_universe.name_map", lambda: {"005930.KS": "삼성전자"})
    searched, per_ticker = [], []

    def fake_search(sym, *a, **kw):
        searched.append(sym)
        r = mock.Mock()
        r.news = []
        return r
    with mock.patch("yfinance.Search", fake_search), \
         mock.patch("backend.services.daily_report._fetch_yf_news",
                    lambda sym, max_items=2: per_ticker.append(sym) or []):
        out = md.get_portfolio_news(["005930.KS"], market="KR")
    assert sorted(searched) == sorted(md._MACRO_NEWS_QUERIES["KR"])
    assert per_ticker == ["005930.KS"]
    assert out == [], "nothing came back from either source -- no item may be invented"


def test_us_news_never_touches_naver(monkeypatch):
    monkeypatch.setattr(nn, "search_news", mock.Mock(side_effect=AssertionError("미국 뉴스를 네이버로")))
    monkeypatch.setattr(md, "_cached", lambda key, ttl, f: f())
    monkeypatch.setattr("backend.services.shared_cache.get_or_fetch", lambda key, fetch, **kw: fetch())   # 공용 캐시도 거치지 않는다
    with mock.patch("yfinance.Search", lambda *a, **k: mock.Mock(news=[])), \
         mock.patch("backend.services.daily_report._fetch_yf_news", lambda sym, max_items=2: []):
        md.get_portfolio_news(["AAPL"], market="US")
