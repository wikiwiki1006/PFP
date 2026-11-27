"""
한국 이름 검색 — 별칭과 메모리 캐시 (ISSUES Q-14).

- '네이버' 가 결과 없음이었다 (등록명 'NAVER'). 사람이 치는 말 → 목록의 표기 별칭을 한
  곳(`_NAME_ALIASES`)에 둔다: 한글 읽기('엘지전자' → 'LG전자'), 로마자('samsung' → '삼성'),
  띄어쓰기 무시('SK 하이닉스').
- 한국 검색 한 번이 common_cache 를 세 번 DB 에서 읽어 0.9초(개발 DB)–6초(운영)였고, 상단
  검색은 타자마다 부른다. 세 목록을 프로세스 메모리에 10분 둔다 — 두 번째 검색부터 DB 를
  부르지 않고, 2,600행 목록에서도 300ms 안에 끝난다.

test_korea_search.py 가 순서 규칙(완전일치 → 시작 → 포함, 큰 회사 먼저)을 고정한다.
여기서는 그 위에 얹은 것만 잰다.
"""
from __future__ import annotations

import time

import pytest

from backend.services import korea_universe as ku

_LISTED = [
    {"ticker": "035420.KS", "name": "NAVER"}, {"ticker": "066570.KS", "name": "LG전자"},
    {"ticker": "003550.KS", "name": "LG"}, {"ticker": "000660.KS", "name": "SK하이닉스"},
    {"ticker": "005930.KS", "name": "삼성전자"}, {"ticker": "028260.KS", "name": "삼성물산"},
    {"ticker": "323410.KS", "name": "카카오뱅크"}, {"ticker": "035720.KS", "name": "카카오"},
    {"ticker": "005490.KS", "name": "POSCO홀딩스"}, {"ticker": "000270.KS", "name": "기아"},
]
_UNIVERSE = ["005930.KS", "000660.KS", "066570.KS", "035420.KS", "028260.KS", "003550.KS",
             "035720.KS", "323410.KS", "005490.KS", "000270.KS"]


@pytest.fixture
def store(monkeypatch):
    """common_cache 대역 — 읽힌 횟수를 센다."""
    reads: list[str] = []
    data = {ku._ALL_KEY: _LISTED, ku._NAME_KEY: {r["ticker"]: r["name"] for r in _LISTED},
            ku._SCAN_KEY: _UNIVERSE}

    def fake_get(key):
        reads.append(key)
        return data.get(key)
    monkeypatch.setattr("backend.db.market_cache.get_common", fake_get)
    monkeypatch.setattr("backend.db.market_cache.save_common", lambda *a, **k: None)
    ku.clear_memory_cache()
    yield {"reads": reads, "data": data}
    ku.clear_memory_cache()


def _first(q):
    rows = ku.search_listed(q, 5)
    return (rows[0]["ticker"], rows[0]["name"]) if rows else None


@pytest.mark.parametrize("q, want", [
    ("네이버", ("035420.KS", "NAVER")),
    ("naver", ("035420.KS", "NAVER")),
    ("엘지전자", ("066570.KS", "LG전자")),
    ("엘지", ("003550.KS", "LG")),
    ("에스케이하이닉스", ("000660.KS", "SK하이닉스")),
    ("SK 하이닉스", ("000660.KS", "SK하이닉스")),
    ("samsung", ("005930.KS", "삼성전자")),
    ("Samsung전자", ("005930.KS", "삼성전자")),
    ("포스코", ("005490.KS", "POSCO홀딩스")),
    ("kia", ("000270.KS", "기아")),
    ("삼성 전자", ("005930.KS", "삼성전자")),
], ids=lambda v: v if isinstance(v, str) else None)
def test_what_people_type_finds_the_listed_name(store, q, want):
    assert _first(q) == want, ku.search_listed(q, 5)


def test_the_original_spelling_still_wins(store):
    assert _first("NAVER") == ("035420.KS", "NAVER")
    assert _first("LG") == ("003550.KS", "LG")
    assert [r["ticker"] for r in ku.search_listed("카카오", 5)] == ["035720.KS", "323410.KS"]


def test_repeat_searches_do_not_read_the_db_again(store):
    ku.search_listed("삼성", 5)
    first = len(store["reads"])
    assert first >= 3
    for q in ("삼", "삼성", "삼성전", "네이버", "000660"):
        ku.search_listed(q, 5)
    assert len(store["reads"]) == first, (
        f"each keystroke read common_cache again: {store['reads'][first:]}")


def test_a_saved_rebuild_is_visible_without_waiting_for_the_ttl(store):
    assert ku.get_scan_universe() == _UNIVERSE
    ku._remember(ku._SCAN_KEY, ["005930.KS"])
    assert ku.get_scan_universe() == ["005930.KS"]


def test_empty_values_are_not_remembered(store):
    store["data"].pop(ku._SCAN_KEY)
    assert ku.get_scan_universe() == []
    store["data"][ku._SCAN_KEY] = ["005930.KS"]
    assert ku.get_scan_universe() == ["005930.KS"], "an empty universe was cached and hid the rebuild"


def test_a_different_source_does_not_see_another_sources_values(store, monkeypatch):
    ku.get_scan_universe()
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda key: None)
    assert ku.get_scan_universe() == []


def test_warm_search_over_a_full_listing_is_fast(store):
    big = [{"ticker": f"{i:06d}.KS", "name": f"종목{i}"} for i in range(2700)] + _LISTED
    store["data"][ku._ALL_KEY] = big
    ku.clear_memory_cache()
    ku.search_listed("삼성", 5)                      # 데움
    t = time.perf_counter()
    for q in ("삼성", "네이버", "SK", "000660", "카카오뱅크"):
        ku.search_listed(q, 5)
    per = (time.perf_counter() - t) / 5
    assert per < 0.3, f"warm Korean search took {per * 1000:.0f} ms"


def test_kind_failure_is_not_retried_on_every_call(monkeypatch):
    calls = []
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda key: None)
    monkeypatch.setattr("backend.db.market_cache.save_common", lambda *a, **k: None)
    monkeypatch.setattr(ku, "fetch_listed_from_krx",
                        lambda: calls.append(1) or (_ for _ in ()).throw(RuntimeError("403")))
    # KIND 가 실패하면 네이버 전 페이지로 받는다 — 그 원천도 막힌 상태로 둔다 (바깥 네트워크 금지).
    monkeypatch.setattr(ku, "fetch_listed_from_naver",
                        lambda: (_ for _ in ()).throw(RuntimeError("naver down")))
    monkeypatch.setattr(ku, "_kind_down_until", 0.0)
    ku.clear_memory_cache()
    assert ku.get_listed_all() == []
    assert ku.get_listed_all() == []
    assert calls == [1], "KRX KIND was asked again right after it failed"


def test_lookup_uses_a_code_index(store):
    assert ku.lookup("000660")["ticker"] == "000660.KS"
    assert ku.lookup("000660.KQ")["name"] == "SK하이닉스"
    assert ku.lookup("999999") is None


def test_news_query_name_reads_korean(store):
    assert ku.news_query_name("035420.KS") == "네이버"
    assert ku.news_query_name("005930.KS") == "삼성전자"
    assert ku.news_query_name("999999.KS") == ""
