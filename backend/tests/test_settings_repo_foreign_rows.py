"""
site_settings 에 이 모듈이 모르는 행이 있어도 관리자 스위치를 읽어야 한다.

2026-11-23 dev DB: 개발 표식 `db_role = "dev"` 행을 `json.loads('dev')` 로 한 번 더
풀다 예외가 나서 테이블 전체 읽기가 실패했다. 관리자가 심층 분석을 켜도 PATCH 는
200 을 주고 값은 계속 False 였다 (ISSUES Q-42).
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from backend.db import settings_repo as sr


class _Cur:
    def __init__(self, store):
        self.store = store
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if sql.strip().upper().startswith("SELECT"):
            self._rows = list(self.store.items())
        else:   # INSERT … ON CONFLICT
            key, value, _by = params
            self.store[key] = value     # jsonb 원문 그대로 (json.dumps 결과)

    def fetchall(self):
        return self._rows


class _Conn:
    def __init__(self, store):
        self.store = store

    def cursor(self):
        return _Cur(self.store)

    def commit(self):
        pass


@pytest.fixture
def db(monkeypatch):
    # `SELECT key, value::text` 의 모양 — jsonb 원문 텍스트
    store = {"db_role": '"dev"', "deep_analysis_enabled": "false"}

    @contextmanager
    def fake_conn():
        yield _Conn(store)

    monkeypatch.setattr(sr, "get_conn", fake_conn)
    monkeypatch.setattr(sr, "is_available", lambda: True)
    monkeypatch.setattr(sr, "_cache", {})
    monkeypatch.setattr(sr, "_cache_at", 0.0)
    monkeypatch.setattr(sr, "_last_good", None)
    monkeypatch.setattr(sr, "_degraded", False)
    return store


def test_a_foreign_string_row_does_not_break_the_read(db):
    loaded = sr._load_from_db()
    assert loaded is not None, "a row from another module made the whole read fail"
    assert loaded == {"deep_analysis_enabled": False}


def test_an_admin_switch_round_trips_with_the_dev_marker_present(db):
    assert sr.set_flag("deep_analysis_enabled", True, updated_by="admin") is True
    assert sr.get_settings(force=True)["deep_analysis_enabled"] is True


def test_set_flag_reports_failure_when_the_value_does_not_stick(db, monkeypatch):
    """쓰기 뒤 재조회가 다른 값을 보이면 성공이라고 말하지 않는다."""
    monkeypatch.setattr(sr, "_load_from_db", lambda: None)   # 재조회 실패
    assert sr.set_flag("deep_analysis_enabled", True, updated_by="admin") is False
