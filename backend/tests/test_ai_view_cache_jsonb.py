"""
db/ai_view_cache.get_ai_views 는 jsonb 를 한 곳(db/jsonb.decode_jsonb)으로 푼다 (2026-11-30).

예전에는 psycopg2 가 풀어 준 dict 만 받았다 — 같은 값이 원문 문자열('{"expected_return": …}')로
오면(`::text` 로 고른 열·다른 드라이버·이중 인코딩된 옛 행) 멀쩡한 뷰를 '깨진 행' 으로 버리고
AI 를 다시 불렀다. 다른 common_cache 읽기(get_common·get_common_entries)와 같은 규칙이어야 한다.
DB 없이 — 커넥션만 가짜.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from backend.db import ai_view_cache as avc

VIEW = {"expected_return": 0.08, "confidence": 0.6, "sentiment": "Bullish", "key_driver": "AI 수요"}


def _fake_conn(rows):
    class Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            self.params = params

        def fetchall(self):
            return rows

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return Cur()

    return lambda: Conn()


@pytest.mark.parametrize("raw", [VIEW, json.dumps(VIEW), json.dumps(VIEW).encode()],
                         ids=["decoded", "text", "bytes"])
def test_view_rows_are_read_through_the_jsonb_helper(monkeypatch, raw):
    key = avc._cache_key("US", 12, "AAPL")
    at = datetime(2026, 11, 30, 1, 2, 3, tzinfo=timezone.utc)
    monkeypatch.setattr(avc, "is_available", lambda: True)
    monkeypatch.setattr(avc, "get_conn", _fake_conn([(key, raw, at)]))
    got = avc.get_ai_views("US", 1, ["aapl"])
    assert set(got) == {"AAPL"}
    assert {k: got["AAPL"][k] for k in VIEW} == VIEW
    assert got["AAPL"]["cached_at"] == at.isoformat()


def test_a_broken_row_is_still_rejected(monkeypatch):
    key = avc._cache_key("US", 12, "AAPL")
    monkeypatch.setattr(avc, "is_available", lambda: True)
    monkeypatch.setattr(avc, "get_conn", _fake_conn([(key, '"not a view"', datetime.now(timezone.utc))]))
    assert avc.get_ai_views("US", 1, ["AAPL"]) == {}
