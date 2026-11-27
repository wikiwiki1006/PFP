"""
한국 종목명으로 매도할 때 이름 사전을 못 읽으면 503 — '미보유' 라는 틀린 이유로 거부하지 않는다.

`_resolve_sell_ticker` 는 이름 조회가 **예외를 올릴 때만** 503 이었다. 그런데 원천은 실패를
삼키고 빈 값을 준다 — `get_listed_all` 은 KIND 403(Cloud Run 에서 늘 그렇다)에 [] 를,
`name_map` 은 네이버 장애·캐시 만료에 {} 를 준다. 그래서 사전이 비면 'SK하이닉스' 가 [] 로
풀리고 입력 글자 그대로 재생에 가서 "SK하이닉스 미보유 — … 매도할 수 없습니다" 로 거부됐다
(000660.KS 를 갖고 있는데, 2026-11-25 검증 — 기존 테스트는 조회 함수를 예외로 바꿔서만 쟀다).

재검토(같은 날): 사전이 **일부만** 있어도 같다 — 운영은 KIND 가 막혀 사전이 네이버 시총 상위
350종뿐이라, 보유한 950130.KQ 를 '엑세스바이오' 로 팔면 '미보유' 였다. 사전에 없으면 원장
종목의 이름과 맞춰 보고, 이름을 모르는 원장 종목이 있으면 503 이다.

DB·네트워크 없이 잰다 — 라우터의 풀이 함수만 부른다.
"""
from __future__ import annotations

import logging

import pytest
from fastapi import HTTPException

from backend.routers import portfolio as prt
from backend.services import korea_universe as ku

_LISTED = [{"ticker": "005930.KS", "name": "삼성전자"}, {"ticker": "000660.KS", "name": "SK하이닉스"}]


@pytest.fixture
def sources(monkeypatch):
    """이름 원천 둘을 바꾼다. 기본은 '둘 다 실패해서 빈 값' — 운영에서 실제로 돌아오는 모양."""
    state = {"listed": [], "names": {}}
    monkeypatch.setattr(ku, "get_listed_all", lambda: state["listed"])
    monkeypatch.setattr(ku, "name_map", lambda: dict(state["names"]))
    monkeypatch.setattr(prt, "_kr_name_memo", None)
    return state


def test_an_empty_name_dictionary_is_503_not_a_false_unheld(sources, caplog):
    with caplog.at_level(logging.ERROR, logger="backend.routers.portfolio"):
        with pytest.raises(HTTPException) as e:
            prt._resolve_sell_ticker("SK하이닉스", "KR", {"000660.KS"})
    assert e.value.status_code == 503
    msg = str(e.value.detail)
    assert "종목명" in msg and "다시 시도" in msg, msg
    assert "모른다" not in msg and "000660" not in msg, "내부 사유가 응답에 실렸다 (routers/_errors.py)"
    # 원인은 로그로 (§2.3 — 실패는 신호를 남긴다)
    assert any("매도 종목명 확인" in r.getMessage() for r in caplog.records), caplog.records


def test_a_code_is_still_answered_without_the_dictionary(sources):
    """코드로 친 매도는 사전과 무관하다 — 원장에 있으면 그 티커, 없으면 그대로('미보유' 가 맞다)."""
    assert prt._resolve_sell_ticker("000660", "KR", {"000660.KS"}) == "000660.KS"
    assert prt._resolve_sell_ticker("005930", "KR", {"000660.KS"}) == "005930"
    assert prt._resolve_sell_ticker("005930.KS", "KR", {"000660.KS"}) == "005930.KS"


def test_with_a_dictionary_the_name_resolves_and_an_unknown_name_stays_as_typed(sources):
    sources["listed"] = _LISTED
    assert prt._resolve_sell_ticker("SK하이닉스", "KR", {"000660.KS"}) == "000660.KS"
    # 사전은 있는데 그 이름이 없다 — 모르는 게 아니라 없는 것이다. 재생이 '미보유' 로 말한다.
    assert prt._resolve_sell_ticker("없는이름", "KR", {"000660.KS"}) == "없는이름"


def test_names_alone_or_listing_alone_is_a_readable_dictionary(sources):
    sources["names"] = {"000660.KS": "SK하이닉스"}
    assert prt._resolve_sell_ticker("SK하이닉스", "KR", {"000660.KS"}) == "000660.KS"
    sources["names"], sources["listed"] = {}, _LISTED
    prt._kr_name_memo = None
    assert prt._resolve_sell_ticker("삼성전자", "KR", {"000660.KS"}) == "005930.KS"


def test_us_sells_never_touch_the_korean_dictionary(sources, monkeypatch):
    monkeypatch.setattr(ku, "name_map", lambda: pytest.fail("미국 매도가 한국 이름 사전을 불렀다"))
    assert prt._resolve_sell_ticker("AAPL", "US", {"AAPL"}) == "AAPL"


# ── 재검토: 사전이 일부만 있을 때 (운영의 모양 — KIND 막힘, 네이버 상위 350종만) ──────────

_TOP = {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스"}


def test_a_partial_dictionary_without_the_held_name_is_503(sources, caplog):
    sources["names"] = dict(_TOP)                          # 950130.KQ(엑세스바이오) 는 없다
    with caplog.at_level(logging.ERROR, logger="backend.routers.portfolio"):
        with pytest.raises(HTTPException) as e:
            prt._resolve_sell_ticker("엑세스바이오", "KR", {"950130.KQ", "000660.KS"})
    # 예전: '엑세스바이오' 그대로 → 재생이 '엑세스바이오 미보유' (갖고 있는데)
    assert e.value.status_code == 503
    assert "종목 코드 6자리" in str(e.value.detail)
    assert any("매도 종목명 확인" in r.getMessage() for r in caplog.records)
    # 코드로는 사전 없이도 팔 수 있다 — 503 문장이 안내하는 길
    assert prt._resolve_sell_ticker("950130", "KR", {"950130.KQ"}) == "950130.KQ"


def test_a_held_name_found_by_the_per_ticker_lookup_resolves(sources, monkeypatch):
    """사전 색인에 없어도 원장 종목의 이름 조회(`name_map_for`)가 알면 그 종목이다."""
    from backend.services import markets
    sources["names"] = dict(_TOP)
    monkeypatch.setattr(markets, "name_map_for", lambda tickers, market=None:
                        {t: {"950130.KQ": "엑세스바이오", **_TOP}.get(t, t) for t in tickers})
    assert prt._resolve_sell_ticker("엑세스 바이오", "KR", {"950130.KQ", "000660.KS"}) == "950130.KQ"


def test_when_every_held_name_is_known_an_unknown_name_is_really_unheld(sources):
    """원장 종목 이름을 다 아는데 없다 → 정말 없다. 입력 그대로 (재생이 '미보유' 로 말한다)."""
    sources["names"] = dict(_TOP)
    assert prt._resolve_sell_ticker("엑세스바이오", "KR", {"000660.KS"}) == "엑세스바이오"
    # 원장에 한국 종목이 없으면 무엇을 쳐도 '미보유' 가 맞다 — 사전이 비어도 503 이 아니다
    sources["names"] = {}
    prt._kr_name_memo = None
    assert prt._resolve_sell_ticker("엑세스바이오", "KR", set()) == "엑세스바이오"


def test_two_held_tickers_with_the_same_name_ask_for_the_code(sources):
    sources["names"] = {"111111.KS": "같은이름", "222222.KQ": "같은이름"}
    with pytest.raises(HTTPException) as e:
        prt._resolve_sell_ticker("같은이름", "KR", {"111111.KS", "222222.KQ"})
    assert e.value.status_code == 400 and "종목 코드 6자리" in str(e.value.detail)
