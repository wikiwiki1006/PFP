"""
jsonb 디코드는 `backend/db/jsonb.py` 하나다 (ISSUES Q-42 의 뒷정리).

예전에는 `db_role()` · `market_cache.get_common` · `reports_repo` · `ticker_analytics_repo` ·
`job_store` · 시드 스크립트가 각자 풀었고 규칙이 조금씩 달랐다 — 그 중복에서 Q-42(이미 풀린
"dev" 를 다시 풀다 예외)가 났다. 여기서는 helper 의 규칙과, 호출부마다 드라이버가 줄 수 있는
모양(풀린 dict·list·스칼라 / JSON 원문 / 바이트 / 비어 있음 / 객체가 아닌 값)에서의 답을 고정한다.

DB 없이 잰다 — 커넥션은 대역이다.
"""
from __future__ import annotations

import contextlib
import json

import pytest

from backend.db import jsonb


# ── helper 규칙 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, want", [
    ({"a": 1}, {"a": 1}),                 # psycopg2 가 이미 푼 객체
    ([1, 2], [1, 2]),                     # 이미 푼 배열
    (True, True), (3, 3), (1.5, 1.5),     # 이미 푼 스칼라
    (None, None),                         # SQL NULL · JSON null
    ('{"a": 1}', {"a": 1}),               # 원문 (value::text · 다른 드라이버)
    ("[1, 2]", [1, 2]),
    ('"dev"', "dev"),                     # 원문 문자열 스칼라
    ("dev", "dev"),                       # 이미 푼 문자열 스칼라 — 다시 풀다 예외를 내지 않는다 (Q-42)
    ("null", None),
    (b'{"a": 1}', {"a": 1}),              # 바이트 원문
    (b'"dev"', "dev"),
    (memoryview(b"[3]"), [3]),
    ("", ""),                             # JSON 이 아닌 문자열은 그대로
    ("not json {", "not json {"),
])
def test_decode_jsonb_reads_decoded_values_and_raw_text_alike(value, want):
    assert jsonb.decode_jsonb(value) == want


def test_decode_jsonb_never_raises_on_garbage():
    assert jsonb.decode_jsonb(b"\xff\xfe") == "��"
    obj = object()
    assert jsonb.decode_jsonb(obj) is obj


@pytest.mark.parametrize("value, want", [
    ({"a": 1}, {"a": 1}), ('{"a": 1}', {"a": 1}), (b'{"a": 1}', {"a": 1}),
    (None, None), ("", None),
    ([1], None), ("[1]", None), ("dev", None), (3, None),
])
def test_as_dict_only_returns_objects(value, want, caplog):
    assert jsonb.as_dict(value, what="t") == want


def test_as_dict_warns_when_value_is_not_an_object(caplog):
    with caplog.at_level("WARNING", logger="backend.db.jsonb"):
        assert jsonb.as_dict([1, 2], what="reports.metadata") is None
    assert any("reports.metadata" in r.getMessage() for r in caplog.records)


# ── 대역 커넥션 ───────────────────────────────────────────────────────────────

class _Cur:
    def __init__(self, one=None, many=None):
        self._one, self._many = one, many

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.sql = sql

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._many or []


class _Conn:
    def __init__(self, **kw):
        self._cur = _Cur(**kw)

    def cursor(self):
        return self._cur


def _patch_conn(monkeypatch, module, **kw):
    @contextlib.contextmanager
    def _gc(*a, **k):
        yield _Conn(**kw)
    monkeypatch.setattr(module, "get_conn", _gc)
    monkeypatch.setattr(module, "is_available", lambda: True)


# ── 호출부: common_cache ──────────────────────────────────────────────────────

@pytest.mark.parametrize("stored, want", [
    ({"k": [1, 2]}, {"k": [1, 2]}),
    ([["2026-11-27", 1.0]], [["2026-11-27", 1.0]]),
    ('{"k": 1}', {"k": 1}),
    ("plain text", "plain text"),
    (True, True),
    (b'[1]', [1]),                        # 예전 _decode_common 은 바이트를 그대로 돌려줬다
])
def test_get_common_decodes_every_driver_shape(monkeypatch, stored, want):
    from backend.db import market_cache as mc
    _patch_conn(monkeypatch, mc, one=(stored,))
    assert mc.get_common("k") == want


def test_get_common_entries_uses_the_same_decode(monkeypatch):
    from backend.db import market_cache as mc
    _patch_conn(monkeypatch, mc, many=[("a", '{"x": 1}', 10.0), ("b", [1], None), ("c", "dev", 5.0)])
    assert mc.get_common_entries(["a", "b", "c"]) == {
        "a": ({"x": 1}, 10.0), "b": ([1], None), "c": ("dev", 5.0)}


# ── 호출부: reports_repo ──────────────────────────────────────────────────────

_SHARED_ROW = ("f.md", "body", None, None, "u1", 1.0)


@pytest.mark.parametrize("meta, want", [
    ({"model_tier": "deep"}, {"model_tier": "deep"}),
    ('{"model_tier": "deep"}', {"model_tier": "deep"}),
    (None, {}), ("", {}),
    ("[1]", {}),                          # 객체가 아닌 메타데이터는 빈 dict (경고)
])
def test_shared_report_metadata(monkeypatch, meta, want):
    from backend.db import reports_repo as rr
    row = list(_SHARED_ROW)
    row[2] = meta
    _patch_conn(monkeypatch, rr, one=tuple(row))
    out = rr.find_fresh_shared_report("equity", "AAPL")
    assert out is not None and out["metadata"] == want


def test_report_list_metadata_shapes(monkeypatch):
    from backend.db import reports_repo as rr
    rows = [("a.md", "equity", {"x": 1}, None, "private", "u1", 10, None),
            ("b.md", "equity", '{"y": 2}', None, "shared", "u1", 10, None),
            ("c.md", "equity", None, None, None, "u2", 10, None),
            ("d.md", "equity", [1, 2], None, None, "u1", 10, None)]
    _patch_conn(monkeypatch, rr, many=rows)
    out = rr.list_reports("u1", market="US")
    # 예전에는 이미 풀린 list 메타데이터 하나(d.md)가 json.loads(list) TypeError 로 목록 전체를 지웠다.
    assert [r["metadata"] for r in out] == [{"x": 1}, {"y": 2}, {}, {}]


@pytest.mark.parametrize("stored, want", [
    ({"a": 1}, {"a": 1}), ('{"a": 1}', {"a": 1}),
    ([1], None), ("dev", None),           # 객체가 아니면 캐시 미스
])
def test_get_analysis_shapes(monkeypatch, stored, want):
    from backend.db import reports_repo as rr
    _patch_conn(monkeypatch, rr, one=(stored,))
    assert rr.get_analysis("analyst_feedback", "k", user_id="u1") == want


# ── 호출부: ticker_analytics_repo ─────────────────────────────────────────────

@pytest.mark.parametrize("stored, want", [
    ({"ticker": "AAPL"}, {"ticker": "AAPL", "_cache_age_hours": 1.5}),
    ('{"ticker": "AAPL"}', {"ticker": "AAPL", "_cache_age_hours": 1.5}),
    ("[1]", None), ([1], None),
])
def test_ticker_analytics_payload_shapes(monkeypatch, stored, want):
    from backend.db import ticker_analytics_repo as ta
    _patch_conn(monkeypatch, ta, one=(stored, 1.5))
    assert ta.get_cached("AAPL", "1y") == want


# ── 호출부: job_store ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("stored, want", [
    ({"progress": 50}, {"progress": 50, "status": "running"}),
    ('{"progress": 50}', {"progress": 50, "status": "running"}),
    (None, {"status": "running"}),
    ("not json {", {"status": "running"}),   # 예전에는 json.loads 예외가 GET 을 500 으로 만들었다
])
def test_job_result_shapes(monkeypatch, stored, want):
    import backend.db as db
    from backend.services import job_store as js
    @contextlib.contextmanager
    def _gc(*a, **k):
        yield _Conn(one=("running", stored, None, "u1", False))
    monkeypatch.setattr(db, "get_conn", _gc)
    monkeypatch.setattr(db, "is_available", lambda: True)
    assert js.JobStore("t").get("j1", owner="u1") == want


# ── 호출부: db_role · settings_repo · 시드 스크립트 ───────────────────────────

class _RoleCur(_Cur):
    def execute(self, sql, params=None):
        self._last = "regclass" if "to_regclass" in sql else "select"

    def fetchone(self):
        return (True,) if self._last == "regclass" else self._one


class _RoleConn:
    def __init__(self, one):
        self._cur = _RoleCur(one=one)

    def cursor(self):
        return self._cur


@pytest.mark.parametrize("stored, want", [
    ("dev", "dev"), ('"dev"', "dev"), (b'"dev"', "dev"), (bytearray(b'"dev"'), "dev"),
    ({"role": "dev"}, '{"role": "dev"}'), (None, "null"), ("prod", "prod"),
])
def test_db_role_shapes(stored, want):
    import backend.db as db
    assert db.db_role(_RoleConn((stored,))) == want


def test_settings_repo_decodes_text_once(monkeypatch):
    from backend.db import settings_repo as sr
    key = next(iter(sr.DEFAULTS))
    _patch_conn(monkeypatch, sr, many=[(key, json.dumps(True)), ("db_role", '"dev"')])
    out = sr._load_from_db()
    assert out == {key: True}


@pytest.mark.parametrize("value, want", [
    ("dev", True), ('"dev"', True), (b'"dev"', True),
    ("prod", False), (None, False), ({"role": "dev"}, False), ('"prod"', False),
])
def test_seed_script_dev_marker(value, want):
    from backend.scripts import seed_test_user as st
    assert st._db_role_is_dev(value) is want
