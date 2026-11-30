"""
NYSE 조기 폐장(13:00 ET) · 브리프의 '장 마감 뒤 보도' 분리 · 뉴스 시각 읽기의 두 구멍.

1) 캘린더는 16:00 하나만 알았다. 2026-11-27(추수감사절 다음 날) 13:00~16:00 ET 에 이미
   끝난 세션을 '장중' 으로 보고, last_completed_session 이 11-25 에 머물렀다. 조기 폐장일에는
   시간외(late trading)도 20:00 이 아니라 17:00 에 끝난다 (nyse.com/markets/hours-calendars).
2) 마감 뒤 30분 유예 안의 기사(16:01~16:30 ET 실적, 15:30 KST 직후 공시)가 종목 헤드라인
   목록에 '장 마감 직후 보도' 꼬리표만 달고 실렸고, 프롬프트는 그 꼬리표의 뜻을 말하지 않았다.
   이제 원인 목록과 다른 블록에 싣고 섹션 2 에 쓰지 말라고 적는다.
3) `_news_epoch` 가 날짜만 있는 문자열(`2026-11-25`, `2026-W48-3`)을 그날 00:00 ET 로 읽어
   저녁 기사를 장전 기사로 통과시켰다.
4) 터무니없는 RFC 822 연도에서 OverflowError 가 새어 나와 브리프 잡을 죽였다.
5) 한국 종목 헤드라인은 야후(거의 늘 0건)에서만 받았다 — 네이버(시각 있는 국내 기사)를 먼저.

LLM·네트워크를 부르지 않는다. 시계는 고정하고 수집 함수는 가로챈다.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

from backend.services import daily_report as dr
from backend.services import market_calendar as mc

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
BLACK_FRIDAY = date(2026, 11, 27)


def _et(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ET)


def _ts(d: datetime) -> int:
    return int(d.timestamp())


# ── 1) 조기 폐장 캘린더 ──────────────────────────────────────────────────────

# NYSE 가 공표한 조기 폐장일 (모듈을 오라클로 쓰지 않는다). 2024·2025 는 지난 달력,
# 2026~2028 은 nyse.com/markets/hours-calendars (2026-11-27 조회).
_NYSE_EARLY_CLOSES = {
    2024: {date(2024, 7, 3), date(2024, 11, 29), date(2024, 12, 24)},
    2025: {date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)},
    2026: {date(2026, 11, 27), date(2026, 12, 24)},       # 7/3 은 대체 휴장 (7/4 토)
    2027: {date(2027, 11, 26)},                            # 12/24 는 대체 휴장 (12/25 토), 7/2 정상
    2028: {date(2028, 7, 3), date(2028, 11, 24)},          # 12/24 는 일요일
}


@pytest.mark.parametrize("year", sorted(_NYSE_EARLY_CLOSES))
def test_early_close_days_match_the_published_nyse_calendar(year):
    d = date(year, 1, 1)
    got = set()
    while d.year == year:
        if mc.is_us_early_close(d):
            got.add(d)
        d += timedelta(days=1)
    assert got == _NYSE_EARLY_CLOSES[year]


@pytest.mark.parametrize("now, status, last, ext", [
    (_et(2026, 11, 27, 12, 59), "open", date(2026, 11, 25), True),
    (_et(2026, 11, 27, 13, 0),  "post", date(2026, 11, 27), True),   # 세션은 13:00 에 끝났다
    (_et(2026, 11, 27, 15, 30), "post", date(2026, 11, 27), True),   # 예전: open / 11-25
    (_et(2026, 11, 27, 16, 59), "post", date(2026, 11, 27), True),
    (_et(2026, 11, 27, 17, 0),  "post", date(2026, 11, 27), False),  # late trading 17:00 종료
    # 보통 날은 그대로
    (_et(2026, 11, 25, 15, 30), "open", date(2026, 11, 24), True),
    (_et(2026, 11, 25, 16, 0),  "post", date(2026, 11, 25), True),
    (_et(2026, 11, 25, 19, 59), "post", date(2026, 11, 25), True),
])
def test_session_state_follows_the_early_close(now, status, last, ext):
    assert mc.us_market_status(now) == status
    assert mc.is_us_market_open(now) is (status == "open")
    assert mc.last_completed_session(now) == last
    assert mc.is_us_extended_hours(now) is ext


def test_close_time_helpers():
    assert mc.us_close_time(BLACK_FRIDAY).strftime("%H:%M") == "13:00"
    assert mc.us_close_time(date(2026, 11, 25)).strftime("%H:%M") == "16:00"
    assert mc.us_close_datetime(BLACK_FRIDAY) == _et(2026, 11, 27, 13, 0)
    # datetime 을 넘겨도 날짜로 읽는다 (Timestamp 도 datetime 이다)
    assert mc.is_us_early_close(_et(2026, 12, 24, 9, 0)) is True


def test_live_gate_stops_us_stocks_at_17_on_an_early_close_day(monkeypatch):
    """price_can_move 가 17:00 뒤에도 True 면 밤 8시까지 고정된 가격을 계속 다시 받는다."""
    monkeypatch.setattr(mc, "now_et", lambda: _et(2026, 11, 27, 17, 30))
    assert mc.price_can_move("AAPL") is False
    assert mc.market_session("AAPL") == "post"
    monkeypatch.setattr(mc, "now_et", lambda: _et(2026, 11, 27, 14, 0))
    assert mc.price_can_move("AAPL") is True
    assert mc.market_session("AAPL") == "post"        # 예전: open ('장중')


def test_last_session_for_sees_the_early_close(monkeypatch):
    """종목 상세의 기준일(`expected_as_of`)이 13:00 뒤에는 오늘이어야 한다."""
    from backend.services import market_data
    monkeypatch.setattr(mc, "now_et", lambda: _et(2026, 11, 27, 14, 0))
    assert market_data.last_session_for("AAPL") == BLACK_FRIDAY


# ── 2) 브리프 — 조기 폐장 마감 컷과 '장 마감 뒤 보도' 블록 ──────────────────────

def test_news_cutoff_uses_the_early_close():
    close, cut = dr._session_close_cutoff("AAPL", BLACK_FRIDAY)
    assert close == _ts(_et(2026, 11, 27, 13, 0))
    assert cut == close + dr._NEWS_CLOSE_GRACE_MIN * 60
    assert dr._session_close_label("AAPL", BLACK_FRIDAY) == "13:00 ET"
    assert dr._session_close_label("005930.KS", BLACK_FRIDAY) == "15:30 KST"


def test_collect_news_on_an_early_close_day_drops_the_afternoon(monkeypatch):
    raw = [
        {"title": "15:00 기사 — 장 마감 두 시간 뒤", "_ts": _ts(_et(2026, 11, 27, 15, 0))},
        {"title": "13:10 마감 정리", "_ts": _ts(_et(2026, 11, 27, 13, 10))},
        {"title": "11:00 장중 기사", "_ts": _ts(_et(2026, 11, 27, 11, 0))},
    ]
    monkeypatch.setattr(dr, "_fetch_yf_news", lambda t, max_items=5, until=None: [dict(n) for n in raw])
    news = dr._collect_news({"AAPL": {"chg_pct": -1.0, "as_of": BLACK_FRIDAY.isoformat()},
                             "__session": BLACK_FRIDAY.isoformat()}, "US")["AAPL"]
    assert [(n["title"], n["_after_close"]) for n in news] == [
        ("13:10 마감 정리", True), ("11:00 장중 기사", False)]


def _prompt(market, ticker, session, news):
    holdings = {ticker: {"q": 1, "avg": 100.0}, "CASH": {"q": 0}}
    prices = {ticker: {"close": 110.0, "chg_pct": -4.0, "pos_val": 110.0, "day_pnl": -4.4,
                       "sector": "Tech", "as_of": session.isoformat()},
              "__date": dr.session_label(session), "__session": session.isoformat()}
    return dr._build_prompt(holdings, prices, news, market)


@pytest.mark.parametrize("market, ticker, zone", [("US", "NVDA", "ET"), ("KR", "005930.KS", "KST")])
def test_after_close_items_are_not_offered_as_causes(market, ticker, zone):
    """16:20 ET 실적 발표가 '관련 뉴스' 목록에 있으면 모델은 그걸 그 세션 하락의 원인으로 쓴다."""
    session = date(2026, 11, 25)
    news = {ticker: [
        {"title": "Record Q3 revenue, guides above estimates", "publisher": "Reuters",
         "time": f"11/25 16:20 {zone}", "_after_close": True},
        {"title": "Shares slide on export curbs", "publisher": "Bloomberg",
         "time": f"11/25 11:00 {zone}", "_after_close": False},
    ]}
    p = _prompt(market, ticker, session, news)
    cause_part, after_part = p.split(f"[{dr._AFTER_CLOSE_HEADER}]", 1)
    assert "Shares slide on export curbs" in cause_part
    assert "Record Q3 revenue" not in cause_part, "마감 뒤 실적이 원인 목록에 섞였다"
    assert "Record Q3 revenue" in after_part.split("=== 지시사항 ===")[0]
    # 그 블록의 뜻을 지시사항이 말한다
    rules = p.split("=== 지시사항 ===", 1)[1]
    assert dr._AFTER_CLOSE_HEADER in rules
    assert "원인이 될 수 없다" in rules and "섹션 3에서만" in rules


def test_no_after_close_block_when_nothing_came_after_the_close():
    session = date(2026, 11, 25)
    p = _prompt("US", "AAPL", session, {"AAPL": [
        {"title": "장중", "publisher": "P", "time": "11/25 11:00 ET", "_after_close": False}]})
    assert f"[{dr._AFTER_CLOSE_HEADER}]" not in p


def test_prompt_names_the_early_close():
    p = _prompt("US", "AAPL", BLACK_FRIDAY, {})
    assert "마감(13:00 ET)" in p
    assert "마감(16:00 ET)" not in p


def test_generate_daily_brief_labels_after_close_items():
    from backend.services import ai_analysis
    close = _et(2026, 11, 25, 16, 0)
    prices = {"NVDA": {"price": 180.0, "chg_pct": -3.2, "pnl_pct": 0.0, "pos_val": 1800.0,
                       "day_pnl": -59.0, "as_of": "2026-11-25"}}
    news = [{"ticker": "NVDA", "headline": "실적 발표", "datetime": _ts(close + timedelta(minutes=20))},
            {"ticker": "NVDA", "headline": "장중 기사", "datetime": _ts(close - timedelta(hours=2))}]
    with mock.patch.object(ai_analysis, "ANTHROPIC_API_KEY", "k"), \
         mock.patch.object(ai_analysis, "call_claude", lambda prompt, *a, **k: prompt), \
         mock.patch.object(ai_analysis, "build_macro_block", lambda m: "[macro]"):
        p = ai_analysis.generate_daily_brief({"NVDA": {"q": 10, "avg": 150}}, prices, news, "US")
    line = next(x for x in p.splitlines() if "실적 발표" in x)
    assert "장 마감 뒤 보도" in line and "원인으로 쓰지 말 것" in line, line
    assert "장 마감 뒤" not in next(x for x in p.splitlines() if "장중 기사" in x)


# ── 3) 날짜만 있는 문자열은 시각이 아니다 ──────────────────────────────────────

@pytest.mark.parametrize("raw", ["2026-11-25", "2026-W48-3", "20261125", "2026-11-25T",
                                 "Wed, 25 Nov 2026"])
def test_date_only_strings_are_unparseable_even_with_a_zone_hint(raw):
    assert dr._news_epoch(raw, naive_tz=ET) is None


@pytest.mark.parametrize("raw, expected", [
    ("2026-11-25 16:20:00", _et(2026, 11, 25, 16, 20)),
    ("2026-11-25T16:20", _et(2026, 11, 25, 16, 20)),
    ("20261125T1620", _et(2026, 11, 25, 16, 20)),
    ("Wed, 25 Nov 2026 9:05:00 -0500", _et(2026, 11, 25, 9, 5)),
])
def test_strings_with_a_time_still_parse(raw, expected):
    assert dr._news_epoch(raw, naive_tz=ET) == _ts(expected)


def test_fmp_date_only_item_is_dropped_from_the_brief(monkeypatch):
    """FMP 가 시각 없이 날짜만 주면 그 기사는 장전 기사로 남지 않는다 (시각 미상 → 버림)."""
    from backend.services import fmp
    rows = [{"title": "Evening story with a date only", "publishedDate": "2026-11-25",
             "publisher": "X", "url": "u1"},
            {"title": "Midday story", "publishedDate": "2026-11-25 12:00:00",
             "publisher": "X", "url": "u2"}]
    monkeypatch.setattr(fmp, "get", lambda *a, **k: rows)
    monkeypatch.setattr("backend.services.price_source.route", lambda t: ("fmp", t))
    monkeypatch.setattr(dr, "_window_start", lambda t, until: 0)
    got = dr._collect_news({"AAPL": {"chg_pct": 1.0, "as_of": "2026-11-25"},
                            "__session": "2026-11-25"}, "US")["AAPL"]
    assert [n["title"] for n in got] == ["Midday story"]


# ── 4) 예외를 내지 않는다 ──────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", ["Mon, 23 Nov 99999999999 10:30:00 +0900", 10 ** 400,
                                 "9999-12-31T23:59:59+14:00", float("inf")])
def test_news_epoch_never_raises(raw):
    assert dr._news_epoch(raw) is None


def test_one_bad_ticker_does_not_abort_the_brief_news(monkeypatch, caplog):
    def fetch(t, max_items=5, until=None):
        if t == "BAD":
            raise OverflowError("Python int too large to convert to C long")
        return [{"title": "ok", "_ts": _ts(_et(2026, 11, 25, 12, 0))}]
    monkeypatch.setattr(dr, "_fetch_yf_news", fetch)
    with caplog.at_level(logging.WARNING, logger=dr.__name__):
        news = dr._collect_news({"AAPL": {"chg_pct": 2.0, "as_of": "2026-11-25"},
                                 "BAD": {"chg_pct": 1.0, "as_of": "2026-11-25"},
                                 "__session": "2026-11-25"}, "US")
    assert news["BAD"] == [] and [n["title"] for n in news["AAPL"]] == ["ok"]
    assert any("BAD" in r.getMessage() for r in caplog.records)


# ── 5) 한국 종목 헤드라인은 네이버 먼저 ─────────────────────────────────────────

def _naver_hits():
    k = lambda *a: _ts(datetime(*a, tzinfo=KST))     # noqa: E731
    return [  # 최신순 (naver_news.search_news 와 같다)
        {"title": "삼성전자 다음 날 아침 기사", "url": "https://www.hankyung.com/a", "datetime": k(2026, 11, 26, 8, 0)},
        {"title": "삼성전자 장 마감 뒤 공시", "url": "https://www.mk.co.kr/b", "datetime": k(2026, 11, 25, 15, 45)},
        {"title": "삼성전자 장중 급등", "url": "https://www.yna.co.kr/c", "datetime": k(2026, 11, 25, 11, 0)},
        {"title": "삼성전자 시각 없음", "url": "https://x.kr/d", "datetime": None},
    ]


def test_kr_brief_headlines_come_from_naver_with_the_same_screening(monkeypatch):
    from backend.services import korea_universe, naver_news
    seen = {}

    def search(q, **kw):
        seen.update(q=q, **kw)
        return _naver_hits()
    monkeypatch.setattr(naver_news, "search_news", search)
    monkeypatch.setattr(korea_universe, "news_query_name", lambda t: "삼성전자")
    monkeypatch.setattr(dr, "_fetch_yf_news",
                        lambda *a, **k: pytest.fail("네이버가 됐는데 야후로 내려갔다"))
    news = dr._collect_news({"005930.KS": {"chg_pct": 4.0, "as_of": "2026-11-25"},
                             "__session": "2026-11-25"}, "KR")["005930.KS"]
    assert seen["q"] == "삼성전자" and seen["must_contain"] == "삼성전자" and seen["market"] == "KR"
    assert [(n["title"], n["_after_close"]) for n in news] == [
        ("삼성전자 장 마감 뒤 공시", True), ("삼성전자 장중 급등", False)]
    assert news[1]["time"] == "11/25 11:00 KST" and news[1]["publisher"] == "yna.co.kr"


def test_kr_brief_falls_back_to_yahoo_when_naver_is_unavailable(monkeypatch):
    from backend.services import korea_universe, naver_news

    def down(*a, **k):
        raise naver_news.NaverNewsUnavailable("키 없음")
    monkeypatch.setattr(naver_news, "search_news", down)
    monkeypatch.setattr(korea_universe, "news_query_name", lambda t: "삼성전자")
    monkeypatch.setattr(dr, "_fetch_yf_news", lambda t, max_items=5, until=None: [
        {"title": "yahoo", "_ts": _ts(datetime(2026, 11, 25, 10, 0, tzinfo=KST))}])
    news = dr._collect_news({"005930.KS": {"chg_pct": 4.0, "as_of": "2026-11-25"},
                             "__session": "2026-11-25"}, "KR")["005930.KS"]
    assert [n["title"] for n in news] == ["yahoo"]


def test_kr_brief_falls_back_to_yahoo_when_naver_has_no_session_items(monkeypatch):
    """네이버는 최신순 100건이라 기사가 많은 종목은 다음 날 기사로 찬다 — 그때는 예전 경로로."""
    from backend.services import korea_universe, naver_news
    late = _ts(datetime(2026, 11, 26, 20, 0, tzinfo=KST))
    monkeypatch.setattr(naver_news, "search_news", lambda *a, **k: [
        {"title": "삼성전자 다음 날 저녁", "url": "https://a.kr/x", "datetime": late}])
    monkeypatch.setattr(korea_universe, "news_query_name", lambda t: "삼성전자")
    monkeypatch.setattr(dr, "_fetch_yf_news", lambda t, max_items=5, until=None: [
        {"title": "yahoo", "_ts": _ts(datetime(2026, 11, 25, 10, 0, tzinfo=KST))}])
    news = dr._collect_news({"005930.KS": {"chg_pct": 4.0, "as_of": "2026-11-25"},
                             "__session": "2026-11-25"}, "KR")["005930.KS"]
    assert [n["title"] for n in news] == ["yahoo"]


def test_naver_is_not_asked_for_us_tickers_or_unknown_names(monkeypatch):
    from backend.services import korea_universe, naver_news
    monkeypatch.setattr(naver_news, "search_news", lambda *a, **k: pytest.fail("물으면 안 된다"))
    monkeypatch.setattr(korea_universe, "news_query_name", lambda t: "")
    assert dr._fetch_naver_stock_news("AAPL", 5, date(2026, 11, 25)) is None
    assert dr._fetch_naver_stock_news("123456.KQ", 5, date(2026, 11, 25)) is None
