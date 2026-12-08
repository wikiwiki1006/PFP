"""
한국 상장목록이 KIND 없이도 채워지고, 못 채우면 '없는 종목' 이 아니라 '확인 불가'(503)다.

운영(Cloud Run 싱가포르)에서 KRX KIND 는 해외 IP 403 이다. 대신할 원천이 없어 운영의 상장목록이
**비어 있었다** (2026-11-27 운영 실측: `/api/portfolio/ticker-exists?ticker=005930&market=KR` →
exists:false, 검색은 이름 사전으로 삼성전자를 찾는데). 그 결과:
  · `korea_universe.lookup` 이 모든 한국 종목에 None
  · 거래 바의 현재가 조회(`/ticker-price`)가 '삼성전자'·'SK하이닉스'·005930.KS 전부 404 →
    화면은 "삼성전자은(는) 유효하지 않은 종목입니다" 로 칸을 지웠다
  · 매수(`_resolve_ticker` → `ticker_exists`)는 "한국 상장 종목에서 찾을 수 없습니다"

고친 것:
  ① 상장목록은 공공데이터포털 KRX상장종목정보(`fetch_listed_from_datagokr`, 2026-12-08 — 그 전엔 KIND 가
     막히면 네이버 시총 전 페이지)로 만들고, 그게 실패하면 KIND 로 받는다.
  ② 상장목록에 없으면 `lookup` 이 이름 사전(시총 상위)을 본다.
  ③ 둘 다 없으면(목록 자체가 없음) 404 가 아니라 503 — 확인을 못 한 것이다 (§2.3).

네트워크·DB 없이 잰다.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.routers import portfolio as prt
from backend.services import korea_universe as ku
from backend.services import live_quotes as lq


# ── ① 공공데이터포털 KRX상장종목정보 (모든 쪽) ────────────────────────────────

def _items(code, name, mrkt="KOSPI"):
    # KRX상장종목정보는 단축코드에 'A' 를 붙여 줄 수 있다 — 떼어 내야 한다.
    return {"basDt": "20261127", "srtnCd": f"A{code}", "isinCd": f"KR7{code}003", "mrktCtg": mrkt,
            "itmsNm": name, "crno": "1301110006246", "corpNm": f"{name}(주)"}


ROWS = ([_items("005930", "삼성전자"), _items("000660", "SK하이닉스"), _items("950130", "엑세스바이오", "KOSDAQ"),
         _items("278990", "코넥스종목", "KONEX")]
        + [_items(f"9{i:05d}", f"코스피{i}") for i in range(230)])


def _portal(rows, page_rows=100, fail_page=None):
    """basDt·pageNo 로 잘라 주는 가짜 datagokr._http_get. 20261127(금) 만 자료가 있다."""
    import json
    calls = []

    def get(url, params):
        calls.append((params.get("basDt"), int(params.get("pageNo", 1)), int(params.get("numOfRows", 10))))
        if fail_page is not None and int(params.get("pageNo", 1)) == fail_page and int(params["numOfRows"]) > 1:
            from backend.services import datagokr
            raise datagokr.DataGoKrError("HTTP 503", code="503")
        have = rows if params.get("basDt") == "20261127" else []
        n, p = int(params["numOfRows"]), int(params["pageNo"])
        chunk = have[(p - 1) * n: p * n]
        return json.dumps({"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                                        "body": {"numOfRows": n, "pageNo": p, "totalCount": len(have),
                                                 "items": {"item": chunk} if chunk else ""}}})
    get.calls = calls
    return get


@pytest.fixture
def portal(monkeypatch):
    from datetime import datetime

    from backend.services import datagokr
    from backend.services import market_calendar as mcal
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "a" * 64)
    monkeypatch.setattr(datagokr, "PAGE_ROWS", 100)
    # 2026-11-30 (월) 10:00 — 자료가 있는 최근일은 11-27 (금)
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 11, 30, 10, 0, tzinfo=mcal.KST))
    return datagokr


def test_official_listing_reads_every_page_and_keeps_kospi_kosdaq(monkeypatch, portal):
    get = _portal(ROWS)
    monkeypatch.setattr(portal, "_http_get", get)
    rows = ku.fetch_listed_from_datagokr()
    by = {r["ticker"]: r["name"] for r in rows}
    assert by["005930.KS"] == "삼성전자" and by["000660.KS"] == "SK하이닉스"
    # 시총 상위 150 밖의 코스닥 — 예전 운영에서는 이름 사전에도 없었다
    assert by["950130.KQ"] == "엑세스바이오"
    assert not any(t.startswith("278990") for t in by), "코넥스는 목록 밖이다"
    assert len(rows) == len(ROWS) - 1
    assert sorted(p for b, p, n in get.calls if n > 1) == [1, 2, 3]       # 234행 → 3쪽


def test_a_missing_page_is_an_error_not_a_half_list(monkeypatch, portal):
    """반쪽 목록을 30일 저장하면 빠진 종목이 그동안 '없는 종목' 이 된다."""
    monkeypatch.setattr(portal, "_http_get", _portal(ROWS, fail_page=2))
    with pytest.raises(Exception):
        ku.fetch_listed_from_datagokr()


@pytest.fixture
def empty_cache(monkeypatch):
    """DB 캐시가 빈 상태 (운영에서 KIND 가 한 번도 성공하지 못한 모양)."""
    saved = {}
    get_common = saved.get                       # 같은 객체여야 메모리 캐시가 출처를 알아본다
    monkeypatch.setattr(ku, "_source", lambda: get_common)
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda key, val, ttl_seconds=None: saved.__setitem__(key, val))
    monkeypatch.setattr(ku, "_kind_down_until", 0.0)
    ku.clear_memory_cache()
    yield saved
    ku.clear_memory_cache()


def test_official_listing_is_stored_without_asking_kind(monkeypatch, empty_cache):
    monkeypatch.setattr(ku, "fetch_listed_from_krx",
                        lambda: (_ for _ in ()).throw(AssertionError("공공데이터포털이 됐는데 KIND 를 불렀다")))
    monkeypatch.setattr(ku, "fetch_listed_from_datagokr",
                        lambda: [{"ticker": "950130.KQ", "name": "엑세스바이오", "board": "코스닥", "sector": ""}])
    rows = ku.get_listed_all()
    assert [r["ticker"] for r in rows] == ["950130.KQ"]
    assert empty_cache.get("kr_listed_all") == rows, "받은 목록을 저장해야 다음 요청이 원천을 다시 부르지 않는다"
    assert ku.lookup("950130") == {"ticker": "950130.KQ", "name": "엑세스바이오", "is_etf": False}


def test_official_failure_falls_back_to_kind(monkeypatch, empty_cache):
    def portal_down():
        raise RuntimeError("DATA_GO_KR_API_KEY 없음")
    monkeypatch.setattr(ku, "fetch_listed_from_datagokr", portal_down)
    monkeypatch.setattr(ku, "fetch_listed_from_krx",
                        lambda: [{"ticker": "005930.KS", "name": "삼성전자", "board": "유가", "sector": ""}])
    assert [r["ticker"] for r in ku.get_listed_all()] == ["005930.KS"]


def test_both_sources_down_gives_an_empty_list_and_is_not_retried_every_call(monkeypatch, empty_cache):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("down")
    monkeypatch.setattr(ku, "fetch_listed_from_krx", boom)
    monkeypatch.setattr(ku, "fetch_listed_from_datagokr", boom)
    assert ku.get_listed_all() == []
    assert ku.get_listed_all() == []
    assert len(calls) == 2, f"원천을 매 호출마다 다시 불렀다 ({len(calls)}번) — 30분 쉬어야 한다"
    assert ku.listing_available() is False


# ── ② 상장목록이 비어도 이름 사전의 종목은 찾는다 ────────────────────────────────

NAMES = {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스", "247540.KQ": "에코프로비엠"}


@pytest.fixture
def dictionary_only(monkeypatch):
    """운영의 실제 모양 — 상장목록 [] · 이름 사전은 시총 상위."""
    state = {"listed": [], "names": dict(NAMES)}
    monkeypatch.setattr(ku, "get_listed_all", lambda refresh=False: state["listed"])
    monkeypatch.setattr(ku, "name_map", lambda: dict(state["names"]))
    # lookup 은 **받아 둔** 사전(common_cache)만 본다 — 같은 사전을 캐시 자리에도 둔다.
    def get_common(key):
        return dict(state["names"]) if key == ku._NAME_KEY else None
    monkeypatch.setattr(ku, "_source", lambda: get_common)
    monkeypatch.setattr(prt, "_kr_name_memo", None)
    ku.clear_memory_cache()
    yield state
    ku.clear_memory_cache()


def test_lookup_falls_back_to_the_name_dictionary(dictionary_only):
    assert ku.lookup("005930") == {"ticker": "005930.KS", "name": "삼성전자", "is_etf": False}
    assert ku.lookup("247540.KQ")["ticker"] == "247540.KQ"
    assert ku.lookup("123456") is None


def test_ticker_exists_answers_names_and_codes_from_the_dictionary(dictionary_only):
    assert prt.ticker_exists("삼성전자", market="KR") == {
        "ticker": "005930.KS", "exists": True, "name": "삼성전자"}
    assert prt.ticker_exists("sk하이닉스", market="KR")["ticker"] == "000660.KS"
    assert prt.ticker_exists("005930", market="KR")["exists"] is True


def test_ticker_price_answers_a_dictionary_name(dictionary_only, monkeypatch):
    monkeypatch.setattr(lq, "get_quote", lambda sym, **kw: {
        "price": 179_500.0, "change_1d_pct": 4.8, "session": "closed", "age_sec": 3.0})
    out = prt.get_ticker_price("삼성전자", _auth={"uid": "u"}, market="KR")
    assert out["ticker"] == "005930.KS" and out["price"] == 179_500.0


# ── ③ 목록 자체가 없으면 503 — '없는 종목' 이라고 말하지 않는다 ─────────────────

def test_without_a_listing_an_unknown_name_is_503_not_404(dictionary_only):
    """사전(시총 상위) 밖의 종목일 수 있다 — 확인을 못 한 것을 '없음' 으로 답하지 않는다."""
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("엑세스바이오", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 503 and "다시 시도" in e.value.detail
    with pytest.raises(HTTPException) as e:
        prt.ticker_exists("엑세스바이오", market="KR")
    assert e.value.status_code == 503
    with pytest.raises(HTTPException) as e:
        prt._resolve_ticker("엑세스바이오", "KR")
    assert e.value.status_code == 503, "매수가 '찾을 수 없습니다'(400) 로 거부됐다 — 확인 불가는 503"


def test_with_a_listing_an_unknown_name_is_still_404(dictionary_only):
    """대조군 — 전체 목록이 있는데 없으면 정말 없는 종목이다."""
    dictionary_only["listed"] = [{"ticker": "005930.KS", "name": "삼성전자"}]
    with pytest.raises(HTTPException) as e:
        prt.get_ticker_price("없는회사", _auth={"uid": "u"}, market="KR")
    assert e.value.status_code == 404
    assert prt.ticker_exists("없는회사", market="KR")["exists"] is False
