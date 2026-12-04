"""토큰 한도로 끊긴 응답의 마무리 조각 잇기 — 접합부는 단어 경계여야 한다.

운영 한국 AI PICK '전체' 리포트(2026-12-04, 프리셋 "Fed 12월 금리 인상 확정", 시장 반응 전망)에
"유가(현재 $87.29/b아) 상승" 이 나갔다. 그 에이전트(max_tokens 1500)의 출력이 "$87.29/b" 에서
토큰 한도로 끊겼고, 마무리 호출이 "아) 상승, …" 을 돌려줬고, 코드가 그 둘을 그대로
`text += tail` 로 붙였다. 마무리 조각의 내용은 모델 몫이지만, 반쪽 단어 뒤에 붙이는 것은
코드다 — 반쪽 단어를 떼고 그 앞에서부터 잇게 한다.

LLM 은 부르지 않는다: anthropic 클라이언트를 대역으로 바꾼다.
"""
from __future__ import annotations

import pytest

from backend.services import ai_analysis, report_writer
from backend.services.report_writer import cut_partial_word, splice_tail

_CUT = "수입 물가 상승: 유가(현재 $87.29/b"
_TAIL = "$87.29/배럴) 상승으로 국내 생산 원가가 증가합니다."


@pytest.mark.parametrize("text, expected", [
    (_CUT, "수입 물가 상승: 유가(현재 "),
    ("문장이 끝났다. ", "문장이 끝났다. "),               # 이미 경계
    ("줄 끝\n다음줄의반", "줄 끝\n"),
    ("공백없는" * 20, "공백없는" * 20),                   # 가까이 경계가 없으면 그대로
    ("", ""),
])
def test_cut_partial_word(text, expected):
    assert cut_partial_word(text) == expected


def test_splice_keeps_the_original_when_the_tail_is_empty():
    assert splice_tail(_CUT, cut_partial_word(_CUT), "  ") == _CUT


def _fake_client(monkeypatch, module, sent: list[str]):
    outputs = [("앞 문단.\n\n" + _CUT, "max_tokens"), (_TAIL, "end_turn")]

    class FakeStream:
        def __init__(self, out):
            self._out = out

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @property
        def text_stream(self):
            text = self._out[0]
            for i in range(0, len(text), 3):          # 토큰처럼 조각으로
                yield text[i:i + 3]

        def get_final_message(self):
            class M:
                stop_reason = self._out[1]
            return M()

    def stream(_self, **kw):
        sent.append(kw["messages"][-1]["content"])
        return FakeStream(outputs[len(sent) - 1])

    class FakeClient:
        def __init__(self, **kw):
            self.messages = type("M", (), {"stream": stream})()

    monkeypatch.setattr(module.anthropic, "Anthropic", FakeClient)


@pytest.mark.parametrize("call", [
    lambda: ai_analysis.call_claude("p", "m", 1500),
    lambda: report_writer._call_claude("m", "p", "s", 1500),
], ids=["ai_analysis.call_claude", "report_writer._call_claude"])
def test_a_cut_off_answer_is_continued_from_a_word_boundary(monkeypatch, call):
    sent: list[str] = []
    _fake_client(monkeypatch, ai_analysis, sent)    # 두 모듈이 같은 anthropic 모듈을 본다

    text = call()

    assert len(sent) == 2, "no continuation call was made for a max_tokens stop"
    assert sent[1].endswith("유가(현재"), (
        f"the continuation prompt still ends mid-word: …{sent[1][-20:]!r}"
    )
    assert "/b아" not in text and "/b$" not in text, text
    assert text.endswith("유가(현재 " + _TAIL), text
