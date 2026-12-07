"""
리포트·AI 화면 자잘한 것의 서버 쪽 (ISSUES Q-26).

  · 잡 취소 응답이 `{"ok": true, "status": "pending"}` 였다 — 취소는 됐는데 응답은
    '진행 중' 이라고 말했다. 이제 취소 **뒤의** 실제 상태를 준다.
  · 이력 목록이 파일명(`lens_industry_Shipbuilding_&_Machinery_….md`)을 그대로 보였다 —
    서버가 `title` 을 준다.
  · 크기가 `0.0` KB / `size: 28` — 모르면 None (0.0 은 '빈 파일' 이라는 값이다).
  · 브리핑 파일명에 시장이 없어 미·한 PDF 가 같은 이름이었다.
  · 공용 캐시 재사용 결과와 새 결과가 같은 키(`from_cache`·`cached_at`)를 갖는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import macro, reports
from backend.services.auth import current_user
from backend.services.job_store import JobStore


# ── 잡 취소 ─────────────────────────────────────────────────────────────────────

def test_cancel_reports_the_state_after_cancelling():
    st = JobStore()
    st.set("j", {"status": "pending"}, owner="alice")
    assert st.cancel("j", owner="alice") == "cancelled"
    assert st.get("j", owner="alice")["status"] == "cancelled"


def test_cancelling_a_finished_job_reports_it_finished():
    st = JobStore()
    st.set("j", {"status": "done", "result": {}}, owner="alice")
    assert st.cancel("j", owner="alice") == "done"
    assert st.cancel("nope", owner="alice") is None


@pytest.mark.parametrize("router, prefix", [(reports, "/api/reports"), (macro, "/api/macro")])
def test_cancel_route_says_cancelled(monkeypatch, router, prefix):
    st = JobStore(kind="t")
    monkeypatch.setattr(router, "_store", st)
    st.set("j1", {"status": "pending"}, owner="u1")
    st.set("j2", {"status": "done", "result": {}}, owner="u1")
    app = FastAPI()
    app.include_router(router.router)
    app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    c = TestClient(app)
    assert c.delete(f"{prefix}/job/j1").json() == {"ok": True, "status": "cancelled", "cancelled": True}
    assert c.delete(f"{prefix}/job/j2").json() == {"ok": True, "status": "done", "cancelled": False}
    assert c.delete(f"{prefix}/job/zz").status_code == 404


# ── 이력 제목 · 크기 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("row, market, title", [
    ({"type": "equity_research", "metadata": {"ticker": "AMD", "company": "Advanced Micro Devices, Inc."}},
     "US", "Advanced Micro Devices, Inc. 종목 리포트"),
    ({"type": "industry_research", "metadata": {"industry_id": "kr_shipbuilding"}},
     "KR", "조선 & 기계 산업 리포트"),
    ({"type": "industry_research", "metadata": {"industry_name_kr": "방산 & 항공우주"}},
     "US", "방산 & 항공우주 산업 리포트"),
    ({"type": "daily_brief", "metadata": {}}, "US", "전날 브리핑 (미국)"),
    # 저장값은 옛 형식(`%a` → 영어 요일) 그대로, 제목은 한글 요일 (QA 2026-11-25 — 예전 기대값
    # `(Fri)` 는 영어 요일이 화면에 나가던 결함을 그대로 고정하고 있었다)
    ({"type": "daily_brief", "metadata": {"session": "2026년 11월 21일 (Fri)"}}, "KR",
     "전날 브리핑 (한국) — 2026년 11월 21일 (금)"),
    ({"type": "macro_scenario", "metadata": {"event": "Fed 긴축 충격"}}, "US",
     "매크로 시나리오 — Fed 긴축 충격"),
])
def test_report_title(row, market, title):
    assert reports.report_title(row, market) == title


def test_korean_equity_title_uses_the_korean_name():
    row = {"type": "equity_research", "metadata": {"ticker": "000660.KS", "company": "SK hynix Inc."}}
    assert reports.report_title(row, "KR", {"000660.KS": "SK하이닉스"}) == "SK하이닉스 종목 리포트"


@pytest.mark.parametrize("size, kb", [(None, None), (0, None), (28_000, 27.3), (1_684, 1.6)])
def test_size_kb_is_none_when_unknown(size, kb):
    assert reports._size_kb({"size": size}) == kb


def test_history_routes_carry_titles(monkeypatch):
    rows = [{"name": "lens_industry_Shipbuilding_&_Machinery_20261122_2357.md",
             "type": "industry_research", "metadata": {"industry_id": "kr_shipbuilding",
                                                       "model_tier": "basic"},
             "created_at": "2026-11-22T14:57:00+00:00", "size": 18_065},
            {"name": "daily_brief_KR_20261122_2352.md", "type": "daily_brief",
             "metadata": {"session": "2026년 11월 21일 (Fri)"}, "created_at": "2026-11-22T14:52:00+00:00",
             "size": 1_684}]
    monkeypatch.setattr(reports, "list_reports",
                        lambda uid, report_type=None, limit=30, market="US":
                        [r for r in rows if report_type is None
                         or r["type"] in ((report_type,) if isinstance(report_type, str) else report_type)])
    app = FastAPI()
    app.include_router(reports.router)
    app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    c = TestClient(app)
    hist = c.get("/api/reports/history?market=KR").json()
    assert [h["title"] for h in hist] == ["조선 & 기계 산업 리포트",
                                          "전날 브리핑 (한국) — 2026년 11월 21일 (금)"]
    assert hist[0]["size_kb"] == 17.6 and hist[0]["tier_label"] == "기본"
    brief = c.get("/api/reports/daily-brief/history?market=KR").json()
    assert brief == [{"name": rows[1]["name"], "path": rows[1]["name"],
                      "title": "전날 브리핑 (한국) — 2026년 11월 21일 (금)",
                      "created_at": rows[1]["created_at"], "size": 1_684, "size_kb": 1.6,
                      "market": "KR", "kind": "daily"}]


def test_macro_history_has_mode_labels(monkeypatch):
    monkeypatch.setattr(macro, "list_reports", lambda uid, report_type=None, limit=30, market="US": [
        {"name": "macro_x.json", "metadata": {"event": "유가 급등", "mode": "fast"}, "created_at": "t"},
        {"name": "macro_y.json", "metadata": {"event": "", "mode": "weird"}, "created_at": "t"}])
    app = FastAPI()
    app.include_router(macro.router)
    app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    got = TestClient(app).get("/api/macro/reports?market=KR").json()
    assert [(g["mode_label"], g["title"]) for g in got] == [("빠름", "매크로 시나리오 — 유가 급등"),
                                                           (None, "매크로 시나리오")]


# ── 브리핑 파일명 ───────────────────────────────────────────────────────────────

def test_brief_filename_carries_the_market():
    """PDF 이름이 이 파일명에서 나온다 — 미·한이 같은 이름이었다."""
    src = (Path(__file__).resolve().parents[1] / "routers" / "reports.py").read_text(encoding="utf-8")
    names = re.findall(r'filename\s*=\s*f"(daily_brief_[^"]+)"', src)
    assert names == ["daily_brief_{market}_{date_str}.md"], names


# ── 공용 캐시 재사용 결과 ────────────────────────────────────────────────────────

_RAW = "## HEADER\n투자의견: BUY\n현재주가: $424.00 [A]\n시가총액: $690.50B [A]\n" \
       "Bull 목표주가: $520.00\nBear 목표주가: $550.00\n"


def test_cached_result_exposes_cache_fields_and_rechecks_old_reports(monkeypatch):
    monkeypatch.setattr(reports, "find_fresh_shared_report", lambda *a, **k: {
        "filename": "lens_AMD_20261122_2300.md", "content": _RAW,
        "metadata": {"ticker": "AMD", "company": "AMD", "model_tier": "basic",
                     # 현재 데이터 버전의 저장본 — 옛 버전은 재사용하지 않는다 (report_data_version)
                     "data_version": reports.report_data_version("equity_research"),
                     "market_data": {"currentPrice": 424.0, "marketCap": 690.5e9, "currency": "USD"}},
        "created_at": "2026-11-22T14:00:00+00:00", "age_hours": 2.0, "author": "x"})
    out = reports._cached_shared_result("equity_research", "AMD", "basic", market="US")
    assert out["from_cache"] is True and out["cached_at"] == "2026-11-22T14:00:00+00:00"
    assert out["generated_at"] == out["cached_at"] and out["title"] == "AMD 종목 리포트"
    assert any("목표주가 순서" in w for w in out["quality_warnings"]), \
        "an old cached report is re-checked (no model call) so its problems show"


def test_cached_result_uses_stored_warnings(monkeypatch):
    monkeypatch.setattr(reports, "find_fresh_shared_report", lambda *a, **k: {
        "filename": "lens_industry_x.md", "content": "본문",
        "metadata": {"industry_id": "kr_shipbuilding", "quality_warnings": [],
                     "industry_name_kr": "조선 & 기계"},
        "created_at": "t", "age_hours": 1.0, "author": "x"})
    out = reports._cached_shared_result("industry_research", "kr_shipbuilding", "basic", market="KR")
    assert out["quality_warnings"] == [] and out["title"] == "조선 & 기계 산업 리포트"
    assert out["market"] == "KR"
