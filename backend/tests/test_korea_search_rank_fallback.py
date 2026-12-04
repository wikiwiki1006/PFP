"""
한국 검색 정렬 — 스캔 유니버스가 비었을 때의 시총 순위 예비 (`korea_universe.search_rank`, 점검 2026-12-04).

검색은 같은 묶음(완전일치 · 시작 · 포함) 안에서 큰 회사를 먼저 보여 준다. 그 '큰 회사' 를 스캔 유니버스
(수집기가 채우는 시총순 350종)로만 쟀는데, 수집기를 끈 로컬·개발 DB 나 운영의 유니버스 캐시가 빈 사이에는
순위가 통째로 없어 이름 길이 → 코드 순이 됐다:

    '삼성'  → 삼성화재 · 삼성제약 · 삼성전자 …   (Enter 는 첫 줄 — 삼성화재가 열렸다)
    'SK'    → SK · SKC · SK우 · SK증권 · SK가스  (SK하이닉스가 5위 밖)

이제 유니버스가 비면 같은 네이버 시총 순위를 공용 캐시로 한 번 받아 쓴다.
test_korea_search.py 가 유니버스가 있을 때의 순서 규칙을 고정한다. 여기서는 예비 경로만.
"""
from __future__ import annotations

import pytest

from backend.services import korea_universe as ku
from backend.services import shared_cache as sc

# 개발 DB 의 실제 상장목록에서 옮긴 행 (이름 길이가 같은 것끼리 코드 순이면 엉뚱한 것이 앞선다)
_LISTED = [
    ("000810.KS", "삼성화재"), ("001360.KS", "삼성제약"), ("005930.KS", "삼성전자"),
    ("006660.KS", "삼성공조"), ("009150.KS", "삼성전기"), ("028260.KS", "삼성물산"),
    ("207940.KS", "삼성바이오로직스"),
    ("034730.KS", "SK"), ("011790.KS", "SKC"), ("03473K.KS", "SK우"), ("001510.KS", "SK증권"),
    ("018670.KS", "SK가스"), ("000660.KS", "SK하이닉스"), ("402340.KS", "SK스퀘어"),
    ("096770.KS", "SK이노베이션"),
]
# 네이버 시총 순위(보통주, 내림차순) — fetch_top_by_marketcap 대역
_CAP_ORDER = ["005930.KS", "000660.KS", "207940.KS", "402340.KS", "028260.KS", "009150.KS",
              "034730.KS", "096770.KS", "000810.KS", "011790.KS", "018670.KS", "001510.KS"]


# conftest 가 기본으로 막아 두는(`_offline_rank`) 진짜 함수 — 이 파일이 재는 것이 그 함수다.
_REAL_FETCH_CAP_RANK = ku._fetch_cap_rank


@pytest.fixture
def lists(monkeypatch):
    monkeypatch.setattr(ku, "_fetch_cap_rank", _REAL_FETCH_CAP_RANK)
    monkeypatch.setattr(ku, "get_listed_all", lambda refresh=False: [
        {"ticker": t, "name": n} for t, n in _LISTED])
    monkeypatch.setattr(ku, "name_map", lambda: {})
    monkeypatch.setattr(ku, "etf_listing", lambda fetch=True: [])
    monkeypatch.setattr(ku, "get_scan_universe", lambda: [])      # 수집기가 아직 안 채웠다


@pytest.fixture
def cache(monkeypatch):
    """공용 캐시 대역 — 키별로 한 번만 받고(성공·실패 모두 기억) 호출을 센다."""
    calls: list[str] = []
    memo: dict[str, object] = {}

    def fake_get_or_fetch(key, fetch, **kw):
        calls.append(key)
        if key not in memo:
            try:
                memo[key] = fetch()
            except Exception:
                memo[key] = None
        return memo[key]
    monkeypatch.setattr(sc, "get_or_fetch", fake_get_or_fetch)
    return calls


def _names(q, limit=5):
    return [r["name"] for r in ku.search_listed(q, limit)]


def test_empty_universe_falls_back_to_naver_market_cap(lists, cache, monkeypatch):
    fetched = []
    monkeypatch.setattr(ku, "fetch_top_by_marketcap",
                        lambda: (fetched.append(1) or list(_CAP_ORDER), {}))

    samsung = _names("삼성")
    assert samsung == ["삼성전자", "삼성바이오로직스", "삼성물산", "삼성전기", "삼성화재"], (
        f"'삼성' → {samsung} -- Enter picks the first row; before the fix it was 삼성화재")
    sk = _names("SK")
    # 완전일치('SK')가 먼저 — 묶음 순서는 그대로, 묶음 안이 시총순
    assert sk == ["SK", "SK하이닉스", "SK스퀘어", "SK이노베이션", "SKC"], f"'SK' top 5 → {sk}"

    assert cache == [ku._CAP_RANK_KEY] * 2, "the fallback must go through the shared cache key"
    assert fetched == [1], "the Naver ranking is fetched once and reused"


def test_universe_present_does_not_touch_the_fallback(lists, cache, monkeypatch):
    monkeypatch.setattr(ku, "get_scan_universe", lambda: list(_CAP_ORDER))
    monkeypatch.setattr(ku, "fetch_top_by_marketcap",
                        lambda: pytest.fail("the scan universe is there -- do not call Naver"))
    assert _names("삼성")[0] == "삼성전자"
    assert cache == []


def test_fallback_failure_still_answers(lists, cache, monkeypatch):
    """예비 순위도 못 받으면 검색은 그대로 답한다 (순위 없이) — 예외로 검색이 죽지 않는다."""
    def boom():
        raise RuntimeError("naver down")
    monkeypatch.setattr(ku, "fetch_top_by_marketcap", boom)
    got = _names("삼성", 10)
    assert set(got) == {n for _, n in _LISTED if n.startswith("삼성")}
    assert ku.search_rank() == {}


def test_empty_naver_answer_is_a_failure_not_a_ranking(lists, cache, monkeypatch):
    """0행은 '순위 없음' 이지 순위가 아니다 — None 으로 돌려 공용 캐시가 실패로(짧게) 기억한다."""
    monkeypatch.setattr(ku, "fetch_top_by_marketcap", lambda: ([], {}))
    assert ku._fetch_cap_rank() is None


def test_fallback_key_is_purged_with_other_shared_rows():
    """만료 24시간 지난 행은 접두사 목록에 있어야 지워진다 (CLAUDE.md §3)."""
    assert ku._CAP_RANK_KEY.split(":")[0] in sc.SHARED_PREFIXES
