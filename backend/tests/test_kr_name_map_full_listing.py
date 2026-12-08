"""
한국 종목 이름 사전은 **상장 전체 + ETF·ETN** 이다 — 시총 상위 350종만이 아니다 (운영 신고 2026-11-30).

증상: 한국 포트폴리오에 휴니드테크놀러지스(005870.KS)·기가레인(049080.KQ)을 담자 보유 표에는
이름이 보이는데 거래 내역·실적/배당 표·종목 상세·차트 툴팁에는 코드가 보였다.

원인: 보유 표는 종목별 조회(`markets.name_map_for` → 사전에 없으면 상장목록)로 이름을 찾고,
나머지 화면은 `/api/market/ticker-names` 의 사전(`korea_universe.name_map`)을 통째로 받아
인덱싱한다. 그 사전은 저장된 `_NAME_KEY` 가 있으면 그것 + ETF 만 돌려줬는데, `_NAME_KEY` 는
수집기의 유니버스 재생성이 시총 상위 이름으로 다시 쓰는 값이다 — 만료된 사전 위에 합치면
350종만 남는다. 개발 DB 실측: `kr_name_map` 354종 · `kr_listed_all` 2,662종, 005870·049080 은
상장목록에만 있었다.

고친 뒤: `name_map` 은 ETF(바닥) < 상장 전체 < 시총 상위(위) 를 언제나 쌓는다. 받아 둔 캐시만
읽고 요청마다 원천으로 나가지 않는다. 못 찾은 종목은 사전에 없고 화면은 코드로 떨어진다.
"""
from __future__ import annotations

import pytest

from backend.services import korea_universe as ku
from backend.services import markets

TOP = {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스"}          # 시총 상위만 남은 사전
LISTED = [
    {"ticker": "005930.KS", "name": "삼성전자(옛 이름)", "board": "유가"},
    {"ticker": "005870.KS", "name": "휴니드테크놀러지스", "board": "유가"},
    {"ticker": "049080.KQ", "name": "기가레인", "board": "코스닥"},
    {"ticker": "123450.KQ", "name": "", "board": "코스닥"},        # 이름 없는 행은 넣지 않는다
]
ETFS = [
    {"ticker": "069500.KS", "name": "KODEX 200", "kind": "etf"},
    {"ticker": "005870.KS", "name": "(ETF 이름이 상장명을 이기면 안 된다)", "kind": "etf"},
]


@pytest.fixture
def sources(monkeypatch):
    ku.clear_memory_cache()
    state = {"top": dict(TOP), "listed": list(LISTED), "etfs": list(ETFS), "top_fetches": 0}

    def fake_common(key, remember_empty=False):
        return dict(state["top"]) if key == ku._NAME_KEY and state["top"] else None

    def fake_fetch_top():
        state["top_fetches"] += 1
        raise RuntimeError("시총 순위 출처 막힘 (검사)")

    monkeypatch.setattr(ku, "_common", fake_common)
    monkeypatch.setattr(ku, "_stale", lambda key, max_age=3600.0: None)
    monkeypatch.setattr(ku, "get_listed_all", lambda refresh=False: state["listed"])
    monkeypatch.setattr(ku, "etf_listing", lambda fetch=True: list(state["etfs"]))
    monkeypatch.setattr(ku, "fetch_top_by_marketcap", fake_fetch_top)
    monkeypatch.setattr(ku, "_top_names_retry_after", 0.0, raising=False)
    yield state
    ku.clear_memory_cache()


def test_small_caps_and_etfs_are_in_the_dictionary_even_when_the_top_one_is_cached(sources):
    names = ku.name_map()
    assert names.get("005870.KS") == "휴니드테크놀러지스", (
        "a KOSPI small cap is missing from the name dictionary -- screens that index it "
        "(trade history, earnings table, ticker detail) show 005870.KS instead of the name. "
        "(상장목록에만 있는 중소형주가 이름 사전에 없다.)")
    assert names.get("049080.KQ") == "기가레인", "코스닥 중소형주가 이름 사전에 없다"
    assert names.get("069500.KS") == "KODEX 200", "ETF 이름이 사전에 없다"


def test_fresher_layers_win_and_blank_names_are_not_entries(sources):
    names = ku.name_map()
    assert names["005930.KS"] == "삼성전자", "시총 상위(방금 받은 이름)가 상장목록의 옛 이름을 이겨야 한다"
    assert names["005870.KS"] == "휴니드테크놀러지스", "ETF 목록이 상장 법인 이름을 덮었다"
    assert "123450.KQ" not in names, "빈 이름을 사전에 넣으면 화면이 빈 칸을 그린다 — 코드로 떨어져야 한다"
    assert all((n or "").strip() for n in names.values())


def test_the_dictionary_does_not_call_naver_when_the_listing_already_names_things(sources):
    """시총 사전이 비어도 상장목록이 있으면 요청 안에서 네이버로 나가지 않는다."""
    sources["top"] = {}
    names = ku.name_map()
    assert sources["top_fetches"] == 0, "상장목록이 있는데 요청마다 시총 페이지를 불렀다"
    assert names.get("049080.KQ") == "기가레인"


def test_with_nothing_cached_a_failed_top_fetch_is_not_retried_per_request(sources, caplog):
    sources.update(top={}, listed=[], etfs=[])
    assert ku.name_map() == {}
    assert ku.name_map() == {}
    assert sources["top_fetches"] == 1, (
        f"the market-cap page was fetched {sources['top_fetches']} times for two requests -- "
        "a blocked source gets hammered once per request. (실패한 수집을 요청마다 되풀이했다.)")
    assert "한국 종목명(시총 상위) 수집 실패" in caplog.text


def test_ticker_names_endpoint_full_dictionary_has_small_caps(sources):
    from backend.routers.market import ticker_names
    full = ticker_names(tickers="", market="KR")
    assert full.get("005870.KS") == "휴니드테크놀러지스"
    assert full.get("049080.KQ") == "기가레인"
    assert ticker_names(tickers="", market="US") == {}


def test_ticker_names_endpoint_for_given_tickers_uses_the_single_lookup(sources):
    """접미사가 어긋난 코드(049080.KS)도 6자리 코드로 찾고, 모르는 코드는 빼서 화면이 코드로 떨어진다."""
    from backend.routers.market import ticker_names
    got = ticker_names(tickers="049080.KQ,069500.KS,999990.KS", market="KR")
    assert got == {"049080.KQ": "기가레인", "069500.KS": "KODEX 200"}, got


def test_name_map_for_names_every_listed_kr_ticker_and_falls_back_to_the_code(sources):
    got = markets.name_map_for(["005870.KS", "049080.KQ", "069500.KS", "999990.KS"], "KR")
    assert got["005870.KS"] == "휴니드테크놀러지스"
    assert got["049080.KQ"] == "기가레인"
    assert got["069500.KS"] == "KODEX 200"
    assert got["999990.KS"] == "999990.KS", "모르는 종목은 빈 칸이 아니라 코드여야 한다"
