"""
AI 피드백 — 고지·AI 표기, 한국어 섹터명, 빈 포트폴리오 (ISSUES L-2).

운영자 결정(2026-11-23): 보유를 쓰는 AI 피드백은 **유지**하고, 빠진 고지만 붙인다.
첫 사용자 점검에서 이 카드에만 법정 고지와 "AI 생성물" 표기가 없었고, 한국어 문장
안에 "Technology" · "Communication Services" 가 섞였고, 보유가 없으면 400 이었다.

라우터·지표 계산·프롬프트 빌더는 진짜고, 바깥만 가로챈다 — 기존 검사
(`test_analyst_feedback._World`)의 세계를 그대로 쓴다.
"""
from __future__ import annotations

import pytest

from backend.routers import macro
from backend.services import ai_analysis
from backend.services.disclaimer import AI_LABEL_FEEDBACK, AI_LABEL_MARKER, DISCLAIMER_TEXT
from backend.tests.test_analyst_feedback import UID, _World


@pytest.fixture
def world(monkeypatch):
    return _World(monkeypatch)


@pytest.mark.parametrize("market", ["US", "KR"])
def test_feedback_carries_the_legal_notice_and_ai_label(world, market):
    first, _ = world.call(market)
    again, _ = world.call(market)          # 같은 장 — 캐시에서 나온다
    for r in (first, again):
        body = r.json()
        assert r.status_code == 200
        assert body["disclaimer"] == DISCLAIMER_TEXT
        assert body["ai_label"] == AI_LABEL_FEEDBACK and AI_LABEL_MARKER in body["ai_label"]
        assert body["is_empty"] is False
    assert again.json()["from_cache"] is True


def test_label_starts_like_every_other_ai_label():
    """프론트 `endsWithAiLabel` 이 '※' 로 시작하고 표지를 담은 줄을 표기로 읽는다."""
    assert AI_LABEL_FEEDBACK.startswith("※") and AI_LABEL_MARKER in AI_LABEL_FEEDBACK


@pytest.mark.parametrize("market", ["US", "KR"])
def test_sector_names_reach_the_prompt_in_korean(world, market, monkeypatch):
    holdings = {"US": {"AAPL": {"q": 10, "avg": 150.0, "sector": "Technology"},
                       "GOOGL": {"q": 5, "avg": 150.0, "sector": "Communication Services"}},
                "KR": {"005930.KS": {"q": 10, "avg": 70000, "sector": "Technology"},
                       "035420.KS": {"q": 5, "avg": 200000, "sector": "Communication Services"}}}
    monkeypatch.setattr(macro, "_load_holdings", lambda uid, market="US": holdings[market])
    r, prompts = world.call(market)
    assert r.status_code == 200 and len(prompts) == 1
    line = next(ln for ln in prompts[0].splitlines() if ln.startswith("- 보유 섹터"))
    assert "기술(" in line and "커뮤니케이션(" in line, line
    assert "Technology" not in line and "Communication" not in line, line
    # 섹터 ETF 등락도 같은 키로 찾는다 (대역은 모든 섹터 ETF 에 +1.2%)
    assert "오늘+1.2%" in line, line


@pytest.mark.parametrize("raw, ko", [
    ("Technology", "기술"), ("Information Technology", "기술"), ("Financial Services", "금융"),
    ("Communication Services", "커뮤니케이션"), ("Consumer Cyclical", "소비재"),
    ("Tech", "기술"), ("TECHNOLOGY", "기술"), (None, "섹터 미확인"), ("", "섹터 미확인"),
    ("Shell Companies", "Shell Companies"),          # 모르면 지어내지 않고 원문
])
def test_sector_name_ko(raw, ko):
    assert ai_analysis.sector_name_ko(raw) == ko


@pytest.mark.parametrize("holdings", [{}, {"CASH": {"q": 5000.0}}])
def test_an_empty_portfolio_is_200_with_is_empty(world, monkeypatch, holdings):
    """§2.3 — 빈 포트폴리오는 400 이 아니라 200 + 빈 값 + is_empty. 모델은 부르지 않는다."""
    monkeypatch.setattr(macro, "_load_holdings", lambda uid, market="US": holdings)
    r, prompts = world.call("KR")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_empty"] is True and body["feedback"] is None and prompts == []


def test_an_emptied_portfolio_does_not_get_last_sessions_feedback(world, monkeypatch):
    """같은 장에 만든 피드백이 있어도, 보유를 다 지웠으면 그 피드백을 다시 보이지 않는다."""
    first, _ = world.call("US")
    assert first.json()["is_empty"] is False
    monkeypatch.setattr(macro, "_load_holdings", lambda uid, market="US": {"CASH": {"q": 1.0}})
    second, _ = world.call("US")
    assert second.json()["is_empty"] is True and second.json()["feedback"] is None
    assert world.loaded_for[0] == (UID, "US")
