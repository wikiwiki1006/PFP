"""
포트폴리오 AI 피드백은 없다 (운영자 결정 2026-12-08).

사용자 보유(섹터 비중·베타·당일 등락)를 넣고 AI 가 '점검해 볼 점' 을 쓰는 기능이었다 — 특정인의 개별
사정을 반영한 투자판단 조언(자본시장법 제6조 투자자문업, 대법원 2018도4413)에 가까워 지웠다.
여기서는 세 가지를 고정한다:

- 엔드포인트가 없다 (`POST /api/macro/analyst-feedback/auto` → 404). 되살리면 이 검사가 먼저 깨진다.
- 생성 함수·프롬프트 빌더·피드백 전용 표기가 없다 (호출부가 몰래 되살아나지 않게).
- 저장돼 있던 사용자별 결과(analysis_cache 'analyst_feedback')는 기동 정비가 지운다 — `_DDL` 이 아니라
  `init_schema` 의 정비 단계다(conftest 가 `_DDL` 을 공유 개발 브랜치에 적용하므로).
"""
from __future__ import annotations

import inspect
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import schema
from backend.routers import macro
from backend.services import ai_analysis, disclaimer
from backend.services.auth import ai_feature_user, current_user


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(macro.router)
    app.dependency_overrides[ai_feature_user] = lambda: {"uid": "u-test"}
    app.dependency_overrides[current_user] = lambda: {"uid": "u-test"}
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("market", ["US", "KR"])
def test_the_feedback_endpoint_is_gone(client, market):
    r = client.post(f"/api/macro/analyst-feedback/auto?market={market}", json={})
    assert r.status_code == 404, r.text[:200]


def test_no_route_mentions_feedback():
    paths = [getattr(r, "path", "") for r in macro.router.routes]
    assert not [p for p in paths if "feedback" in p], paths


@pytest.mark.parametrize("mod, name", [
    (ai_analysis, "get_ai_analyst_feedback"),
    (ai_analysis, "_analyst_feedback_prompt"),
    (disclaimer, "AI_LABEL_FEEDBACK"),
    (macro, "analyst_feedback_auto"),
    (macro, "_feedback_session_key"),
])
def test_feedback_code_is_gone(mod, name):
    assert not hasattr(mod, name), f"{mod.__name__}.{name} 가 되살아났다"


def test_frontend_copy_of_the_label_is_gone_too():
    """disclaimer.py 와 Disclaimer.tsx 는 같이 고친다 — 한쪽에만 남으면 사본이 어긋난다."""
    from pathlib import Path
    tsx = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "Disclaimer.tsx"
    assert "AI_LABEL_FEEDBACK" not in re.sub(r"//[^\n]*", "", tsx.read_text(encoding="utf-8"))


# ── 저장분 정리 ───────────────────────────────────────────────────────────────────

class _Cur:
    def __init__(self, log, rowcount):
        self.log, self.rowcount = log, rowcount

    def execute(self, sql, params=None):
        self.log.append((sql, params))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, log, rowcount):
        self.log, self.rowcount = log, rowcount

    def cursor(self):
        return _Cur(self.log, self.rowcount)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_purge_deletes_only_feedback_rows(monkeypatch):
    log: list = []
    monkeypatch.setattr(schema, "get_conn", lambda: _Conn(log, 7))
    assert schema.purge_analyst_feedback() == 7
    (sql, params), = log
    assert re.match(r"\s*DELETE FROM analysis_cache WHERE analysis_type = %s\s*$", sql), sql
    assert params == ("analyst_feedback",)


def test_purge_runs_at_startup_but_not_in_shared_test_ddl():
    assert "purge_analyst_feedback" in inspect.getsource(schema.init_schema)
    assert not re.search(r"\bDELETE\s+FROM\s+analysis_cache\b", schema._DDL, re.I)


def _stub_startup(monkeypatch, *, purge):
    """DDL·다른 정비는 성공으로 두고 피드백 정리만 바꾼다 — 실DB 에 닿지 않는다."""
    monkeypatch.setattr(schema, "is_available", lambda: True)
    monkeypatch.setattr(schema, "_apply_ddl_outcome", lambda: schema._OK)
    monkeypatch.setattr(schema, "drop_redundant_indexes", lambda: [])
    monkeypatch.setattr(schema, "purge_kakao_accounts", lambda: {})
    monkeypatch.setattr(schema, "purge_cash_records", lambda cur: {})
    monkeypatch.setattr(schema, "get_conn", lambda: _Conn([], 0))
    monkeypatch.setattr(schema, "purge_analyst_feedback", purge)


def test_startup_logs_deleted_row_count(monkeypatch, caplog):
    _stub_startup(monkeypatch, purge=lambda: 3)
    with caplog.at_level("WARNING", logger=schema.logger.name):
        assert schema.init_schema() is True
    assert any("AI 피드백 저장분 3행" in r.getMessage() for r in caplog.records), caplog.text


def test_startup_purge_failure_is_logged_but_schema_result_kept(monkeypatch, caplog):
    """정리 실패는 신호를 남긴다(§2.3) — 다만 스키마 적용 결과(True)는 바꾸지 않고 다음 기동에 다시 한다."""
    def boom():
        raise RuntimeError("db down")

    _stub_startup(monkeypatch, purge=boom)
    with caplog.at_level("ERROR", logger=schema.logger.name):
        assert schema.init_schema() is True
    errs = [r for r in caplog.records if r.levelname == "ERROR" and "AI 피드백 저장분 정리 실패" in r.getMessage()]
    assert errs, caplog.text
    assert "db down" in errs[0].getMessage()
