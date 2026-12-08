from __future__ import annotations
from typing import Optional
from pydantic import BaseModel, Field


class MacroAnalysisRequest(BaseModel):
    event: str = Field(..., description="분석할 거시경제 이벤트")
    # 기본은 저비용 모델. 심층 분석(sonnet)은 호출부가 명시적으로 지정한다 —
    # 기본값을 비싼 쪽에 두면 실수로 비용이 몇 배가 된다.
    model: str = Field(default="claude-haiku-4-5", description="사용할 Claude 모델")
    mode: str = Field(default="fast", description="fast(3) | standard(5) | full(6) — ai_analysis.DIRECT_ANALYSIS_MODES")
    # `provider` 를 뺐다. GPT 경로(call_gpt·_GPT_URL·GPT_API_KEY)가 전부
    # 제거돼 선택지가 하나뿐이었고, 남겨 두면 "고를 수 있다" 는 계약이
    # 화면·API 에 계속 남는다.
    #
    # 옛 클라이언트 호환은 확인했다. 이 모델은 extra 를 지정하지 않아
    # pydantic v2 기본값(`ignore`)을 따르므로, `provider` 를 보내던 요청은
    # 422 가 아니라 **조용히 무시되고 통과**한다.
    # **쓰지 않는다** (2026-12-08). 직접 시나리오는 산업·요인 설명만 하고 종목 판정이 없어
    # 종목 입력을 없앴다. 옛 화면(새로고침 전 탭)이 보내는 값을 422 로 막지 않으려고 필드만 남긴다 —
    # routers/macro.analyze_macro 가 경고 로그를 남기고 버린다.
    # (그 전에는 `portfolio: Optional[dict]` → 입력 티커 목록이었다.)
    tickers: Optional[list[str]] = None
