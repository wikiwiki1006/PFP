"""
전날 브리핑의 뉴스 — 기준 세션 마감 뒤 기사 차단 · 시간대 표기 (ISSUES 낮음 두 건).

1) 'Why It Moved' 가 그 세션 **뒤에** 나온 기사(장 마감 후 실적 발표, 다음 날 아침 기사)를
   원인으로 인용할 수 있었다. `_collect_news` 가 종목별 헤드라인을 받은 그대로 프롬프트에
   실었기 때문이다. 이제 그 종목 시장의 정규 마감(미국 16:00 ET · 한국 15:30 KST)
   + `_NEWS_CLOSE_GRACE_MIN` 뒤 기사는 버리고, 유예 안 기사는 원인 목록과 다른 '장 마감 뒤
   보도' 블록에 싣고(조기 폐장일 마감은 13:00 ET — test_brief_after_close_and_early_close.py),
   게시 시각을 못 읽은 기사는 믿지 않고 버린다.
2) 브리핑 뉴스 시각이 UTC 로 바뀐 채 시간대 없이 `11/26 21:10` 처럼 나갔다 — 미국 장중
   기사가 다음 날 밤 기사로 읽혔다. 이제 `11/26 16:10 ET` · `11/26 15:10 KST`.

LLM·네트워크를 부르지 않는다. 수집 함수는 가로채고 조립 함수를 직접 부른다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.services import daily_report as dr

ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
SESSION = date(2026, 11, 25)       # 수요일 — 두 시장 모두 거래일


def _ts(d: datetime) -> int:
    return int(d.timestamp())


# ── 시각 파싱 ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, naive_tz, expected", [
    # FMP publishedDate — 시간대 없는 미 동부 시각
    ("2026-11-25 15:42:00", ET, datetime(2026, 11, 25, 15, 42, tzinfo=ET)),
    # 네이버 pubDate — RFC 822, +0900
    ("Wed, 25 Nov 2026 15:10:00 +0900", None, datetime(2026, 11, 25, 15, 10, tzinfo=KST)),
    # 야후 providerPublishTime — epoch 초 / 밀리초 / 숫자 문자열
    (1795638600, None, datetime.fromtimestamp(1795638600, tz=timezone.utc)),
    (1795638600123, None, datetime.fromtimestamp(1795638600, tz=timezone.utc)),
    ("1795638600", None, datetime.fromtimestamp(1795638600, tz=timezone.utc)),
    # ISO 8601 (야후 content.pubDate)
    ("2026-11-25T20:42:00Z", None, datetime(2026, 11, 25, 20, 42, tzinfo=timezone.utc)),
])
def test_news_epoch_reads_each_source_shape(raw, naive_tz, expected):
    assert dr._news_epoch(raw, naive_tz=naive_tz) == int(expected.timestamp())


@pytest.mark.parametrize("raw", [None, "", "not a date", 0, -5, True, "2026-11-25 15:42:00",
                                 float("nan"), "Wed, 25 Nov 2026 15:10:00"])
def test_news_epoch_does_not_guess(raw):
    """시간대 없는 문자열(시간대 힌트 없이)·0·쓰레기는 None — 추측한 시각을 믿지 않는다."""
    assert dr._news_epoch(raw) is None


# ── 마감 컷 (티커별 시장) ──────────────────────────────────────────────────────

def test_cutoff_is_per_ticker_market_close_plus_grace():
    us_close, us_cut = dr._session_close_cutoff("AAPL", SESSION)
    kr_close, kr_cut = dr._session_close_cutoff("005930.KS", SESSION)
    assert us_close == _ts(datetime(2026, 11, 25, 16, 0, tzinfo=ET))
    assert kr_close == _ts(datetime(2026, 11, 25, 15, 30, tzinfo=KST))
    assert us_cut - us_close == kr_cut - kr_close == dr._NEWS_CLOSE_GRACE_MIN * 60
    # 종목이 아닌 꼬리표는 브리프 시장을 따른다
    assert dr._session_close_cutoff("MACRO", SESSION, "KR")[0] == kr_close
    assert dr._session_close_cutoff("MACRO", SESSION, "US")[0] == us_close


def _items(tz, close_h, close_m):
    close = datetime(2026, 11, 25, close_h, close_m, tzinfo=tz)
    return [
        {"title": "다음 날 아침 기사", "_ts": _ts(close + timedelta(hours=15))},
        {"title": "장 마감 후 실적 발표", "_ts": _ts(close + timedelta(minutes=dr._NEWS_CLOSE_GRACE_MIN + 5))},
        {"title": "마감 정리 기사", "_ts": _ts(close + timedelta(minutes=10))},
        {"title": "시각 미상 기사", "_ts": None},
        {"title": "장중 기사", "_ts": _ts(close - timedelta(hours=2))},
        {"title": "전날 기사", "_ts": _ts(close - timedelta(hours=20))},
    ]


@pytest.mark.parametrize("market, ticker, tz, hm", [
    ("US", "AAPL", ET, (16, 0)),
    ("KR", "005930.KS", KST, (15, 30)),
])
def test_collect_news_drops_items_after_the_session_close(monkeypatch, market, ticker, tz, hm):
    raw = _items(tz, *hm)
    monkeypatch.setattr(dr, "_fetch_yf_news", lambda t, max_items=5, until=None: [dict(n) for n in raw])
    # 한국 종목은 네이버를 먼저 묻는다 — 이 검사는 야후 경로의 컷을 잰다 (네이버는
    # test_brief_after_close_and_early_close.py).
    monkeypatch.setattr(dr, "_fetch_naver_stock_news", lambda *a, **k: None, raising=False)
    price_data = {ticker: {"chg_pct": -4.0, "as_of": SESSION.isoformat()},
                  "__session": SESSION.isoformat()}

    news = dr._collect_news(price_data, market)[ticker]

    assert [n["title"] for n in news] == ["마감 정리 기사", "장중 기사", "전날 기사"], news
    assert [n["_after_close"] for n in news] == [True, False, False]


def test_collect_news_uses_each_tickers_own_session(monkeypatch):
    """종목마다 기준 세션이 다르면(한 종목 데이터가 하루 늦음) 그 종목 세션으로 자른다."""
    close_24 = datetime(2026, 11, 24, 16, 0, tzinfo=ET)
    raw = [{"title": "24일 장중", "_ts": _ts(close_24 - timedelta(hours=1))},
           {"title": "25일 장중", "_ts": _ts(close_24 + timedelta(hours=20))}]
    monkeypatch.setattr(dr, "_fetch_yf_news", lambda t, max_items=5, until=None: [dict(n) for n in raw])
    price_data = {"AAPL": {"chg_pct": 1.0, "as_of": "2026-11-24"},
                  "MSFT": {"chg_pct": 1.0, "as_of": "2026-11-25"},
                  "__session": "2026-11-25"}
    news = dr._collect_news(price_data, "US")
    assert [n["title"] for n in news["AAPL"]] == ["24일 장중"]
    assert [n["title"] for n in news["MSFT"]] == ["24일 장중", "25일 장중"]


def test_unknown_session_does_not_trust_headlines(monkeypatch, caplog):
    import logging
    monkeypatch.setattr(dr, "_fetch_yf_news",
                        lambda t, max_items=5, until=None: [{"title": "x", "_ts": 1795638600}])
    with caplog.at_level(logging.WARNING, logger=dr.__name__):
        news = dr._collect_news({"AAPL": {"chg_pct": 1.0}}, "US")
    assert news == {"AAPL": []}
    assert any("기준 세션을 몰라" in r.getMessage() for r in caplog.records)
    # 스크린 함수 자체도 세션 없이는 아무것도 믿지 않는다
    assert dr._screen_news_for_session("AAPL", [{"title": "x", "_ts": 1795638600}], None) == []


def test_brief_asks_fmp_for_news_up_to_the_session_date(monkeypatch):
    """최신 N건만 받으면 세션 뒤 기사가 잦은 종목은 세션 기사가 한 건도 안 남는다
    (실측 2026-11-27 NVDA: 최신 30건이 전부 다음 날). 브리프는 `to=세션` 으로 받는다."""
    from backend.services import fmp
    monkeypatch.setenv("FMP_API_KEY", "test")
    seen: list = []
    close = datetime(2026, 11, 25, 16, 0, tzinfo=ET)
    fmt = "%Y-%m-%d %H:%M:%S"
    # 날짜 단위 `to` 라 그날 밤 기사가 최신순 앞자리를 채운다 — 이것들이 건수를 먹으면 안 된다
    evening = [{"symbol": "NVDA", "publishedDate": (close + timedelta(hours=1, minutes=i)).strftime(fmt),
                "publisher": "X", "title": f"Nvidia evening story {i}", "url": f"https://x/e{i}"}
               for i in range(20)]
    rows = evening + [{"symbol": "NVDA", "publishedDate": (close - timedelta(hours=2)).strftime(fmt),
                       "publisher": "Reuters", "title": "Nvidia falls on export curbs", "url": "https://x/n"}]

    def fake_get(path, **params):
        seen.append((path, params))
        return rows

    monkeypatch.setattr(fmp, "get", fake_get)
    monkeypatch.setattr(fmp, "stock_news", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("세션을 줬는데 최신순 목록을 받았다")))
    out = dr._fetch_yf_news("NVDA", max_items=15, until=SESSION)
    assert seen and seen[0][0] == "news/stock"
    assert seen[0][1]["to"] == "2026-11-25" and seen[0][1]["from"] == "2026-11-21"
    assert [n["title"] for n in out] == ["Nvidia falls on export curbs"], out


def test_news_window_is_measured_from_the_session_not_now():
    """월요일 아침에 금요일 세션 브리프를 쓰면 '지금-72시간' 창은 금요일 장중부터다.
    세션 마감에서 잰다."""
    fri = date(2026, 11, 20)
    start = dr._window_start("AAPL", fri)
    close_cut = dr._session_close_cutoff("AAPL", fri)[1]
    assert start == close_cut - dr._NEWS_WINDOW_H * 3600


def test_fetch_price_data_records_the_session_for_the_news_cut(monkeypatch):
    """`_collect_news` 가 쓰는 `as_of`(종목별)·`__session`(브리프) 을 실제 경로가 채운다."""
    from backend.services import market_calendar as mc
    days = pd.DatetimeIndex(["2026-11-23", "2026-11-24", "2026-11-25"])
    frame = pd.DataFrame({"AAPL": [200.0, 202.0, 198.0], "SPY": [600.0, 601.0, 602.0],
                          "^VIX": [15.0, 16.0, 17.0], "^TNX": [4.1, 4.2, 4.3]},
                         index=days, dtype=float)
    monkeypatch.setattr("backend.services.market_data.get_close_df", lambda *a, **k: frame.copy())
    monkeypatch.setattr(dr, "_volatility_entry", lambda market: None)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: frozenset())
    out = dr._fetch_price_data({"AAPL": {"q": 1, "avg": 150.0}, "CASH": {"q": 0}}, "US",
                               now=datetime(2026, 11, 25, 18, 0, tzinfo=ET))
    assert out["AAPL"]["as_of"] == "2026-11-25"
    assert out["__session"] == "2026-11-25"


# ── 시간대 표기 ───────────────────────────────────────────────────────────────

def test_fmp_headline_time_is_eastern_with_label(monkeypatch):
    from backend.services import fmp
    monkeypatch.setenv("FMP_API_KEY", "test")
    pub = datetime.now(timezone.utc).astimezone(ET).replace(second=0, microsecond=0) - timedelta(hours=1)
    rows = [{"symbol": "AAPL", "publishedDate": pub.strftime("%Y-%m-%d %H:%M:%S"),
             "publisher": "Reuters", "title": "Apple unveils new chip", "url": "https://x/1"}]
    monkeypatch.setattr(fmp, "stock_news", lambda syms, limit=20: rows)
    out = dr._fetch_yf_news("AAPL", max_items=5)
    assert out[0]["time"] == pub.strftime("%m/%d %H:%M") + " ET", out
    assert out[0]["_ts"] == int(pub.timestamp())


def test_korean_yahoo_headline_time_is_kst_with_label(monkeypatch):
    pub = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(hours=1)
    found = SimpleNamespace(
        news=[{"title": "Samsung Electronics shares jump on HBM deal", "publisher": "Reuters",
               "relatedTickers": ["005930.KS"], "providerPublishTime": int(pub.timestamp()),
               "link": "https://x/s"}],
        quotes=[{"symbol": "005930.KS", "shortname": "Samsung Electronics"}],
    )
    monkeypatch.setattr(dr.yf, "Search", lambda *a, **kw: found)
    out = dr._fetch_yf_news("005930.KS", max_items=5)
    assert out[0]["time"] == pub.astimezone(KST).strftime("%m/%d %H:%M") + " KST", out


def test_untimed_headline_says_so_instead_of_a_dash():
    assert dr._news_time_label(None, "AAPL") == "시각 미상"


@pytest.mark.parametrize("market, zone, close", [("US", "ET", "16:00 ET"), ("KR", "KST", "15:30 KST")])
def test_prompt_marks_post_close_items_and_names_the_zone(market, zone, close):
    ticker = "AAPL" if market == "US" else "005930.KS"
    holdings = {ticker: {"q": 1, "avg": 100.0}, "CASH": {"q": 0}}
    prices = {ticker: {"close": 110.0, "chg_pct": -4.0, "pos_val": 110.0, "day_pnl": -4.4,
                       "sector": "Tech", "as_of": SESSION.isoformat()},
              "__date": dr.session_label(SESSION)}
    news = {ticker: [
        {"title": "마감 정리 기사", "publisher": "P", "time": f"11/25 16:10 {zone}", "_after_close": True},
        {"title": "장중 기사", "publisher": "P", "time": f"11/25 13:00 {zone}", "_after_close": False},
    ]}
    p = dr._build_prompt(holdings, prices, news, market)
    # 마감 뒤 기사는 원인 재료(종목 목록)가 아니라 따로 이름 붙은 블록에 간다.
    cause_block, after_block = p.split(f"[{dr._AFTER_CLOSE_HEADER}]", 1)
    assert '"마감 정리 기사" (P, 11/25 16:10 ' + zone + ')' in after_block
    assert '"마감 정리 기사"' not in cause_block
    assert f'"장중 기사" (P, 11/25 13:00 {zone})' in p
    assert f"(출처 / MM/DD HH:MM {zone})" in p
    assert f"마감({close})" in p and "섹션 2의 원인으로 쓰지 말고" in p


# ── ai_analysis.generate_daily_brief (화면 경로는 아니지만 같은 결함이 있었다) ────────

def test_generate_daily_brief_formats_and_cuts_news():
    from backend.services import ai_analysis
    close = datetime(2026, 11, 25, 16, 0, tzinfo=ET)
    prices = {"AAPL": {"price": 231.45, "chg_pct": 1.2, "pnl_pct": 0.0, "pos_val": 2314.5,
                       "day_pnl": 25.5, "as_of": "2026-11-25"}}
    news = [{"ticker": "AAPL", "headline": "장중 헤드라인", "datetime": _ts(close - timedelta(hours=3))},
            {"ticker": "AAPL", "headline": "다음 날 헤드라인", "datetime": _ts(close + timedelta(hours=14))},
            {"ticker": "AAPL", "headline": "시각 없는 헤드라인"}]
    with mock.patch.object(ai_analysis, "ANTHROPIC_API_KEY", "k"), \
         mock.patch.object(ai_analysis, "call_claude", lambda prompt, *a, **k: prompt), \
         mock.patch.object(ai_analysis, "build_macro_block", lambda m: "[macro]"):
        p = ai_analysis.generate_daily_brief({"AAPL": {"q": 10, "avg": 200}}, prices, news, "US")
    assert "- [AAPL] 장중 헤드라인 (11/25 13:00 ET)" in p
    assert "다음 날 헤드라인" not in p
    assert "- [AAPL] 시각 없는 헤드라인 (시각 미상)" in p
    assert str(_ts(close - timedelta(hours=3))) not in p, "유닉스 초를 그대로 적었다"
