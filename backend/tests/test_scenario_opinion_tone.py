"""
시나리오·리포트 AI 생성물의 표현 — 매매 지시·개인 보유 전제가 아니라 일반 의견으로 (운영자 결정 2026-12-07).

네이버 로그인 검수가 '금융투자업 가능성' 으로 반려됐고, 소명 캡처의 시나리오 AI PICK 에
"NVDA 현재 보유분 50% 매도" · "TSLA 전량 매도" 가 보였다. 원인은 투자 전략 에이전트의 틀
("사야 할 것 · 줄이거나 팔아야 할 것 · 언제 청산할지"), 리스크 에이전트의 '대응 방법 — 현재 유지' ·
'손절 기준', 최종 판정 카드의 '포트폴리오에 미치는 구체적 영향' 이었다.

모델은 부르지 않는다 — 프롬프트 문자열과 사후 점검(경고만)만 본다.
"""
from __future__ import annotations

import logging
from unittest import mock

import pytest

from backend.services import ai_analysis as A
from backend.services import report_writer as RW


def _agents(market: str) -> dict[int, dict]:
    return {a["id"]: a for a in A._build_agents("관세 인상", "AAPL, MSFT", market=market)}


def _template(prompt: str, market: str) -> str:
    """표현 규칙 블록(나쁜 예를 일부러 담고 있다)을 뺀 에이전트 고유 틀."""
    rule = A.scenario_opinion_rule(market)
    assert rule in prompt
    return prompt.replace(rule, "")


# 프롬프트 틀에 남으면 안 되는 지시형·보유 전제 문구 (예전 틀에 있던 것)
_DIRECTIVE_TEMPLATE_PHRASES = (
    "사야 할 것", "팔아야 할 것", "줄이거나 팔아야", "살 것 2개", "팔 것 2개", "사고 파는",
    "매수 시점", "매도 시점", "언제 청산", "손절 기준", "현재 유지", "어떻게 포지션",
    "포트폴리오에 미치는", "헤지펀드", "CIO", "CRO",
)


@pytest.mark.parametrize("market", ["US", "KR"])
def test_agent_templates_have_no_directive_phrases(market):
    for ag_id, ag in _agents(market).items():
        body = _template(ag["prompt"], market)
        left = [p for p in _DIRECTIVE_TEMPLATE_PHRASES if p in body]
        assert not left, f"에이전트 #{ag_id}({ag['label']}) 틀에 지시형 문구: {left}"


@pytest.mark.parametrize("market", ["US", "KR"])
def test_every_agent_gets_the_opinion_rule(market):
    """앞 에이전트의 글이 뒤 에이전트의 입력(prev)으로 넘어가므로 전원에게 붙는다."""
    rule = A.scenario_opinion_rule(market)
    for ag in _agents(market).values():
        assert rule in ag["prompt"]
    assert "보유를 전제하지 마라" in rule
    assert "매매를 지시하지 마라" in rule
    assert "모델 포트폴리오 예시" in rule


@pytest.mark.parametrize("market", ["US", "KR"])
def test_strategy_agents_ask_for_opinions(market):
    ag = _agents(market)
    strategy = _template(ag[6]["prompt"], market)
    for phrase in ("비중 확대 관점", "비중 축소 관점", "모델 포트폴리오 예시 비중",
                   "상대 강세 관점", "상대 약세 관점", "자산 배분 예시"):
        assert phrase in strategy, phrase
    risk = _template(ag[7]["prompt"], market)
    assert "관점 무효화 기준" in risk
    assert "유리한 자산 관점" in risk
    verdict = _template(ag[9]["prompt"], market)
    assert "특정인의 보유·매매를 전제하지 말 것" in verdict
    # 판정 카드 JSON 키는 그대로다 — parse_verdict_cards · 화면이 이 키를 읽는다.
    for key in ('"cards"', '"title"', '"icon"', '"color"', '"headline"', '"summary"', '"details"'):
        assert key in verdict


def test_opinion_rule_examples_follow_the_market():
    """한국 시나리오에 미국 종목 예시를 주면 '국내 상장 종목만' 지시와 부딪힌다."""
    kr, us = A.scenario_opinion_rule("KR"), A.scenario_opinion_rule("US")
    assert "NVDA" not in kr and "TSLA" not in kr and "$" not in kr
    assert "삼성전자" in kr
    assert "NVDA" in us and "삼성전자" not in us


@pytest.mark.parametrize("text", [
    "NVDA 현재 보유분 50% 매도",
    "보유 물량의 절반 정리",
    "TSLA 전량 매도",
    "지금 사야 할 것: XLE",
    "팔아야 할 종목은 TSLA",
    "반도체 비중을 줄이세요",
    "지금 매도하세요",
    "포지션을 정리하라",
])
def test_opinion_tone_check_flags_directives(text):
    assert A.check_opinion_tone(text), text


@pytest.mark.parametrize("text", [
    "NVDA 비중 축소 의견",
    "TSLA 매도 관점",
    "XLU 비중 확대 관점, 모델 포트폴리오 예시 비중 10%",
    "KOSPI 2,400 을 깨면 위 관점을 다시 본다",
    "보유 종목 4개 중 3개가 상승했다",
])
def test_opinion_tone_check_passes_opinions(text):
    assert A.check_opinion_tone(text) == [], text


def test_opinion_tone_pass_warns_but_keeps_text(caplog):
    text = "NVDA 현재 보유분 50% 매도, TSLA 전량 매도"
    with caplog.at_level(logging.WARNING, logger=A.logger.name):
        out = A.opinion_tone_pass(text, "테스트")
    assert out == text                       # 고치지 않는다 — 경고만
    assert any("지시형·보유 전제" in r.getMessage() for r in caplog.records)


def test_run_macro_agents_checks_every_agent_output(caplog):
    """직접 작성과 AI PICK 이 같이 지나는 run_macro_agents 가 생성 뒤 점검한다 (경고만, 결과 그대로)."""
    bad = "NVDA 현재 보유분 50% 매도"

    def fake_call(prompt, model, max_tokens, perplexity_ctx="", should_cancel=None):
        return bad

    with mock.patch.object(A, "gather_yfinance_market_data", return_value="시장 지표"), \
         mock.patch.object(A, "gather_news_block", return_value=""), \
         mock.patch.object(A, "call_claude", side_effect=fake_call), \
         caplog.at_level(logging.WARNING, logger=A.logger.name):
        out = A.run_macro_agents("관세 인상", ["AAPL"], model_key="haiku", mode="fast", market="US")

    assert [a["id"] for a in out] == [1, 6, 9]
    assert all(a["text"] == bad and a["ok"] for a in out)
    warned = [r.getMessage() for r in caplog.records if "지시형·보유 전제" in r.getMessage()]
    assert len(warned) == 3, warned


def test_report_system_prompts_carry_the_opinion_rule():
    """종목·산업 리포트: 투자의견 라벨·목표주가는 그대로, 지시형·보유 전제 문장만 막는다."""
    for sp in (RW.EQUITY_SYSTEM_PROMPT, RW.INDUSTRY_SYSTEM_PROMPT):
        assert RW._OPINION_RULE in sp
        assert "11. " in sp
    # 투자의견 라벨은 남는다 (일반 리서치 의견)
    eq = RW._equity_prompt("AAPL", "Apple", "US")
    assert "투자의견: [BUY/HOLD/SELL]" in eq
    ind = RW._industry_prompt(RW.INDUSTRIES["ai_infra"], "US")
    assert "의견: [OVERWEIGHT/NEUTRAL/UNDERWEIGHT]" in ind


def test_report_pipelines_run_the_opinion_check():
    import inspect
    for fn in (RW.write_equity_report, RW.write_industry_report):
        assert "opinion_tone_pass(raw" in inspect.getsource(fn), fn.__name__
