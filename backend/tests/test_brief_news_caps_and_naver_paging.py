"""
브리프 종목 헤드라인의 두 구멍 (batch 2A 'brief-calendar' 검토에서 나온 것).

1) 마감 뒤 유예(30분) 안의 기사가 마감 전 기사와 **같은 건수 상한**을 썼다. 출처는 최신순이라
   실적 발표 저녁(16:00~16:30 ET 기사 5건 이상)이면 5칸이 전부 마감 뒤 기사로 차서, 세션 기사를
   받아 놓고도 'Why It Moved' 원인 목록이 비었다 (마감 뒤 기사는 원인으로 쓰지 말라는 블록으로
   간다). 수집 단계의 15건 상한(FMP·야후·네이버)도 같은 모양이다. 이제 둘을 따로 센다.
2) `naver_news.search_news` 는 최신 100건 한 쪽만 받았다 (`start=` 없음). 기사가 많은 종목
   (삼성전자: 2026-11-27 22:08 KST 최신 100건이 17:56 뒤)은 그날 장중 기사에 닿지 않아
   브리프 헤드라인이 0건이었다. 이제 `start=` 로 몇 쪽 더 받고, 창보다 오래된 데까지 오면 멈춘다.

네트워크·LLM 을 부르지 않는다 (requests.get·fmp.get·search_news 를 가로챈다).
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from email.utils import format_datetime
from zoneinfo import ZoneInfo

import pytest

from backend.services import daily_report as dr
from backend.services import market_data as md
from backend.services import naver_news as nn

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
SESSION = date(2026, 11, 25)


def _ts(d: datetime) -> int:
    return int(d.timestamp())


def _earnings_evening(zone=ET, close=(16, 0)):
    """최신순: 마감 뒤 6건(+20~+25분) → 장중 2건."""
    c = datetime(2026, 11, 25, *close, tzinfo=zone)
    after = [{"title": f"after {m}", "_ts": _ts(c + timedelta(minutes=m))} for m in range(25, 19, -1)]
    before = [{"title": "midday cause", "_ts": _ts(c - timedelta(hours=5))},
              {"title": "morning cause", "_ts": _ts(c - timedelta(hours=6))}]
    return after + before


# ── 1) 마감 전·마감 뒤를 따로 센다 ──────────────────────────────────────────────

def test_screen_caps_after_close_items_separately():
    kept = dr._screen_news_for_session("NVDA", _earnings_evening(), SESSION, market="US",
                                       max_items=5, max_after_close=3)
    before = [n["title"] for n in kept if not n["_after_close"]]
    after = [n["title"] for n in kept if n["_after_close"]]
    assert before == ["midday cause", "morning cause"], "마감 뒤 기사가 원인 자리를 다 먹었다"
    assert after == ["after 25", "after 24", "after 23"]


def test_collect_news_keeps_pre_close_causes_on_an_earnings_evening(monkeypatch):
    monkeypatch.setattr(dr, "_fetch_yf_news",
                        lambda t, max_items=5, until=None: [dict(n) for n in _earnings_evening()])
    news = dr._collect_news({"NVDA": {"chg_pct": -5.0, "as_of": SESSION.isoformat()},
                             "__session": SESSION.isoformat()}, "US")["NVDA"]
    assert [n["title"] for n in news if not n["_after_close"]] == ["midday cause", "morning cause"]
    assert sum(n["_after_close"] for n in news) == 3


def test_screen_single_cap_still_applies_to_each_group_when_after_cap_is_omitted():
    kept = dr._screen_news_for_session("NVDA", _earnings_evening(), SESSION, market="US", max_items=2)
    assert [n["_after_close"] for n in kept] == [True, True, False, False]


def _fmp_rows():
    """FMP 모양 (미 동부, 시간대 표기 없음). 마감 뒤 20건이 앞에 온다."""
    rows = [{"title": f"After close story {i}", "publishedDate": f"2026-11-25 16:{i:02d}:00",
             "publisher": "X", "url": f"a{i}"} for i in range(29, 9, -1)]
    rows += [{"title": "Midday cause story", "publishedDate": "2026-11-25 12:00:00",
              "publisher": "X", "url": "m"},
             {"title": "Morning cause story", "publishedDate": "2026-11-25 10:00:00",
              "publisher": "X", "url": "n"}]
    return rows


def test_fmp_fetch_does_not_fill_its_cap_with_after_close_items(monkeypatch):
    from backend.services import fmp
    monkeypatch.setattr(fmp, "get", lambda *a, **k: _fmp_rows())
    monkeypatch.setattr("backend.services.price_source.route", lambda t: ("fmp", t))
    got = dr._fetch_yf_news("NVDA", max_items=15, until=SESSION)
    titles = [n["title"] for n in got]
    assert "Midday cause story" in titles and "Morning cause story" in titles
    assert len(titles) == 17                               # 마감 뒤 15 + 마감 전 2
    news = dr._collect_news({"NVDA": {"chg_pct": -5.0, "as_of": SESSION.isoformat()},
                             "__session": SESSION.isoformat()}, "US")["NVDA"]
    assert [n["title"] for n in news if not n["_after_close"]] == ["Midday cause story",
                                                                   "Morning cause story"]


def test_news_tab_fetch_keeps_one_overall_cap(monkeypatch):
    """`until` 없이(뉴스 탭) 부르면 예전처럼 전체 건수 상한 하나다."""
    from backend.services import fmp
    monkeypatch.setattr(fmp, "stock_news", lambda syms, limit=20: _fmp_rows())
    monkeypatch.setattr("backend.services.price_source.route", lambda t: ("fmp", t))
    monkeypatch.setattr(dr, "_window_start", lambda t, until: 0)
    assert len(dr._fetch_yf_news("NVDA", max_items=5)) == 5


def test_yahoo_fetch_does_not_fill_its_cap_with_after_close_items(monkeypatch):
    c = datetime(2026, 11, 25, 16, 0, tzinfo=ET)
    items = [{"title": f"Apple after close {m}", "relatedTickers": ["AAPL"], "publisher": "P",
              "providerPublishTime": _ts(c + timedelta(minutes=m))} for m in range(29, 9, -1)]
    items += [{"title": "Apple midday cause", "relatedTickers": ["AAPL"], "publisher": "P",
               "providerPublishTime": _ts(c - timedelta(hours=4))}]

    class _Search:
        def __init__(self, *a, **k):
            self.news = items
            self.quotes = [{"symbol": "AAPL", "shortname": "Apple Inc."}]
    monkeypatch.setattr("backend.services.price_source.route", lambda t: ("yfinance", t))
    monkeypatch.setattr(dr.yf, "Search", _Search)
    got = dr._fetch_yf_news("AAPL", max_items=15, until=SESSION)
    assert "Apple midday cause" in [n["title"] for n in got]


def test_naver_fetch_does_not_fill_its_cap_with_after_close_items(monkeypatch):
    from backend.services import korea_universe, naver_news
    c = datetime(2026, 11, 25, 15, 30, tzinfo=KST)
    hits = [{"title": f"삼성전자 공시 {m}", "url": f"https://a.kr/{m}",
             "datetime": _ts(c + timedelta(minutes=m))} for m in range(29, 9, -1)]
    hits += [{"title": "삼성전자 장중 급등", "url": "https://a.kr/x", "datetime": _ts(c - timedelta(hours=4))}]
    monkeypatch.setattr(naver_news, "search_news", lambda *a, **k: hits)
    monkeypatch.setattr(korea_universe, "news_query_name", lambda t: "삼성전자")
    got = dr._fetch_naver_stock_news("005930.KS", 15, SESSION)
    assert "삼성전자 장중 급등" in [n["title"] for n in got]


# ── 2) 네이버 검색의 쪽 넘김 ─────────────────────────────────────────────────

HUB = nn.PROVIDERS[0].url


class _Resp:
    def __init__(self, body, status=200):
        self.status_code = status
        self.headers = {"Content-Type": "text/plain;charset=UTF-8"}
        self.content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.text = self.content.decode("latin-1")

    def json(self):
        return json.loads(self.text)


def _pub(d: datetime) -> str:
    return format_datetime(d)                    # RFC 822 (+0900)


def _items(titles_times):
    return [{"title": t, "originallink": f"https://n.kr/{abs(hash(t))}", "link": "", "description": "",
             "pubDate": _pub(d)} for t, d in titles_times]


@pytest.fixture
def pages(monkeypatch):
    """requests.get 대역 — `pages[start]` 가 그 쪽의 기사 목록(또는 예외)."""
    calls: list[dict] = []
    table: dict = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        assert url == HUB
        calls.append(dict(params or {}))
        r = table.get(params["start"], [])
        if isinstance(r, Exception):
            raise r
        if isinstance(r, int):                     # HTTP 상태 (429 등)
            return _Resp({"errorCode": "012", "errorMessage": "rate limit"}, status=r)
        return _Resp({"items": r})
    monkeypatch.setattr("requests.get", fake_get)
    monkeypatch.setattr(nn, "_PAGE_GAP_S", 0, raising=False)
    monkeypatch.setenv("NAVER_API_HUB_CLIENT_ID", "hub-id")
    monkeypatch.setenv("NAVER_API_HUB_CLIENT_SECRET", "hub-secret")
    md._cache.clear()
    nn.reset_state()
    yield {"calls": calls, "table": table}
    md._cache.clear()
    nn.reset_state()


def _k(day, h, mi=0):
    return datetime(2026, 11, day, h, mi, tzinfo=KST)


def test_search_pages_with_start_and_merges_newest_first(pages):
    pages["table"].update({
        1: _items([("삼성전자 a", _k(27, 20)), ("삼성전자 b", _k(27, 19))]),
        3: _items([("삼성전자 c", _k(26, 9)), ("코스피 d", _k(26, 8))]),
        5: _items([("삼성전자 e", _k(25, 11))]),          # 덜 찬 쪽 = 결과 끝
    })
    out = nn.search_news("삼성전자", display=2, must_contain="삼성전자", pages=4)
    assert [c["start"] for c in pages["calls"]] == [1, 3, 5]
    assert all(c["display"] == 2 for c in pages["calls"])
    assert [n["title"] for n in out] == ["삼성전자 a", "삼성전자 b", "삼성전자 c", "삼성전자 e"]


def test_search_stops_once_a_page_reaches_past_the_window(pages):
    pages["table"].update({
        1: _items([("삼성전자 a", _k(27, 20)), ("삼성전자 b", _k(25, 9))]),
        3: _items([("삼성전자 c", _k(24, 9)), ("삼성전자 d", _k(24, 8))]),
    })
    out = nn.search_news("삼성전자", display=2, pages=4, stop_before=_ts(_k(26, 0)))
    assert [c["start"] for c in pages["calls"]] == [1]
    assert [n["title"] for n in out] == ["삼성전자 a", "삼성전자 b"]


def test_search_pages_are_bounded(pages):
    for s in range(1, 30, 2):
        pages["table"][s] = _items([(f"삼성전자 {s}", _k(27, 20) - timedelta(minutes=s)),
                                    (f"삼성전자 {s}b", _k(27, 20) - timedelta(minutes=s, seconds=30))])
    nn.search_news("삼성전자", display=2, pages=99)
    assert len(pages["calls"]) == nn._MAX_PAGES


def test_a_later_page_failure_keeps_what_came_and_warns(pages, caplog):
    pages["table"].update({
        1: _items([("삼성전자 a", _k(27, 20)), ("삼성전자 b", _k(27, 19))]),
        3: ConnectionError("boom"),
    })
    with caplog.at_level(logging.WARNING, logger=nn.__name__):
        out = nn.search_news("삼성전자", display=2, pages=3)
    assert [n["title"] for n in out] == ["삼성전자 a", "삼성전자 b"]
    assert any("2쪽" in r.getMessage() for r in caplog.records)


def test_a_first_page_failure_still_raises(pages):
    pages["table"][1] = ConnectionError("boom")
    with pytest.raises(nn.NaverNewsUnavailable):
        nn.search_news("삼성전자", display=2, pages=3)


def test_a_repeated_multi_page_search_is_served_from_one_cache_entry(pages):
    pages["table"].update({
        1: _items([("삼성전자 a", _k(27, 20)), ("삼성전자 b", _k(27, 19))]),
        3: _items([("삼성전자 c", _k(26, 9))]),
    })
    nn.search_news("삼성전자", display=2, pages=3)
    assert len(pages["calls"]) == 2
    nn.search_news("삼성전자", display=2, pages=3)
    assert len(pages["calls"]) == 2


def _feed(new: int, n: int = 8):
    """최신순 기사 흐름 — 새 기사 `new` 건이 맨 위에 붙는다."""
    top = [(f"삼성전자 새 {j}", _k(27, 21, j)) for j in range(new, 0, -1)]
    old = [(f"삼성전자 옛 {i}", _k(27, 20) - timedelta(minutes=i)) for i in range(n)]
    return top + old


def _serve(pages_fx, feed, display=2):
    pages_fx["table"].clear()
    for start in range(1, len(feed) + 1, display):
        pages_fx["table"][start] = _items(feed[start - 1:start - 1 + display])


def test_page_caches_do_not_expire_out_of_step(pages):
    """첫 쪽(뉴스 탭과 같은 키)만 새로 받고 둘째 쪽은 옛것이면 쪽 경계 기사가 조용히 빠졌다."""
    _serve(pages, _feed(0))
    nn.search_news("삼성전자", display=2, pages=3)
    _serve(pages, _feed(2))                                 # 그 사이 새 기사 2건
    md._cache.pop("naver_news:KR:삼성전자:2", None)         # 첫 쪽 캐시만 먼저 만료
    out = nn.search_news("삼성전자", display=2, pages=3)
    olds = [n["title"] for n in out if "옛" in n["title"]]
    assert olds[:2] == ["삼성전자 옛 0", "삼성전자 옛 1"], f"쪽 경계 기사가 빠졌다: {[n['title'] for n in out]}"
    # 통째 캐시가 만료되면 모든 쪽을 같은 때에 다시 받는다 — 빠진 것 없이 새 기사부터
    md._cache.clear()
    out = nn.search_news("삼성전자", display=2, pages=3)
    assert [n["title"] for n in out] == ["삼성전자 새 2", "삼성전자 새 1", "삼성전자 옛 0",
                                         "삼성전자 옛 1", "삼성전자 옛 2", "삼성전자 옛 3"]


def test_a_later_page_429_does_not_close_the_source(pages):
    pages["table"].update({
        1: _items([("삼성전자 a", _k(27, 20)), ("삼성전자 b", _k(27, 19))]),
        3: 429,
    })
    out = nn.search_news("삼성전자", display=2, pages=3)
    assert [n["title"] for n in out] == ["삼성전자 a", "삼성전자 b"]
    assert not nn._is_down("api_hub"), "다음 쪽 429 로 출처 전체가 10분 닫혔다"
    pages["table"][1] = _items([("SK하이닉스 x", _k(27, 20))])
    assert [n["title"] for n in nn.search_news("SK하이닉스", display=2)] == ["SK하이닉스 x"]
    # 덜 받은 결과는 짧게만 캐시한다
    key = "naver_news:KR:삼성전자:2:p3:bNone"
    assert md._cache[key][2] == nn._PARTIAL_TTL


def test_a_first_page_429_still_closes_the_source(pages):
    pages["table"][1] = 429
    with pytest.raises(nn.NaverNewsUnavailable):
        nn.search_news("삼성전자", display=2, pages=3)
    assert nn._is_down("api_hub")


def test_pages_are_spaced_apart(pages, monkeypatch):
    slept = []
    monkeypatch.setattr(nn, "_PAGE_GAP_S", 0.2, raising=False)
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    _serve(pages, _feed(0))
    nn.search_news("삼성전자", display=2, pages=3)
    assert len(pages["calls"]) == 3 and slept == [0.2, 0.2]


def test_brief_reaches_the_session_on_a_later_naver_page(pages, monkeypatch):
    """첫 쪽 100건이 전부 다음 날 기사인 종목(삼성전자 실측) — 둘째 쪽의 세션 기사가 브리프에 온다."""
    from backend.services import korea_universe
    monkeypatch.setattr(korea_universe, "news_query_name", lambda t: "삼성전자")
    monkeypatch.setattr(dr, "_fetch_yf_news",
                        lambda *a, **k: pytest.fail("네이버 둘째 쪽에 세션 기사가 있는데 야후로 내려갔다"))
    pages["table"][1] = _items([(f"삼성전자 다음 날 {i}", _k(27, 20) - timedelta(minutes=i))
                                for i in range(100)])
    pages["table"][101] = _items([("삼성전자 장 마감 뒤 공시", _k(25, 15, 45)),
                                  ("삼성전자 장중 급등", _k(25, 11)),
                                  ("삼성전자 오래된 기사", _k(20, 9))])
    news = dr._collect_news({"005930.KS": {"chg_pct": 4.0, "as_of": SESSION.isoformat()},
                             "__session": SESSION.isoformat()}, "KR")["005930.KS"]
    assert [c["start"] for c in pages["calls"]] == [1, 101]
    assert [(n["title"], n["_after_close"]) for n in news] == [
        ("삼성전자 장 마감 뒤 공시", True), ("삼성전자 장중 급등", False)]
