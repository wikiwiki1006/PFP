"""
db/jsonb.py
───────────
jsonb 컬럼 값 → 파이썬 값. **이 함수 하나만** 쓴다 (ISSUES Q-42 의 뒷정리).

예전에는 같은 일을 여러 곳이 따로 했다 — `db_role()` · `market_cache.get_common` ·
`reports_repo`(메타데이터·분석 캐시) · `ticker_analytics_repo` · `job_store` · 시드 스크립트.
규칙이 조금씩 달라서(문자열을 한 번 더 풀까, 바이트를 볼까, 실패하면 예외냐 원문이냐) 한 곳이
psycopg2 가 이미 풀어 준 값을 다시 풀다 개발 DB 표식("dev")에서 예외를 냈다 (Q-42).

드라이버가 주는 모양은 둘이다.
  · 이미 풀린 값 — psycopg2 는 jsonb 를 dict·list·수·bool·None·str 로 준다. str 은 JSON 문자열
    스칼라("dev" → 'dev')다.
  · 풀리지 않은 원문 — `value::text` 로 고른 열, 다른 드라이버·대역: '{"a": 1}' · '"dev"' · b'...'.
str 이 어느 쪽인지는 값만 봐서는 모른다. 그래서 **원문으로 읽어 보고, JSON 이 아니면 그 문자열
그대로**다 ('dev' → 'dev', '"dev"' → 'dev', '{"a":1}' → dict). 이 규칙은 예전 `get_common`·
`db_role` 과 같다 — 남는 모호함: 문자열 스칼라 자체가 JSON 처럼 생겼으면('123' · 'true') 풀린다.
저장 쪽이 그런 문자열을 쓰지 않는다 (common_cache 의 값은 dict·list·수·bool 이다).

예외를 올리지 않는다 — 읽을 수 없는 값은 받은 그대로(바이트는 문자열로) 돌려준다. 모양 검사
(dict 이어야 한다 등)는 호출자 몫이다 (`as_dict`).
"""
from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

_DECODED = (dict, list, bool, int, float)


def decode_jsonb(value: Any) -> Any:
    """jsonb 값(풀렸든 원문이든) → 파이썬 값. None 은 None (SQL NULL 과 JSON null 이 같다)."""
    if value is None or isinstance(value, _DECODED):
        return value
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:          # JSONDecodeError 포함 — 이미 풀린 문자열 스칼라다
            return value
    return value


def as_dict(value: Any, *, what: str = "jsonb") -> "dict | None":
    """jsonb 값 → dict. 비었으면(None·빈 문자열) None, dict 이 아니면 경고를 남기고 None.

    호출자가 '없음' 을 어떻게 채울지(빈 dict · 캐시 미스) 정한다.
    """
    v = decode_jsonb(value)
    if v is None or v == "":
        return None
    if isinstance(v, dict):
        return v
    logger.warning("%s 값이 객체(dict)가 아니다 (%s) — 없는 것으로 읽는다", what, type(v).__name__)
    return None
