"""
시장 시나리오 주간 프리셋 — services/scenario_presets · GET /api/macro/presets ·
POST /api/internal/refresh-scenario-presets (운영자 요청 2026-12-01).

Perplexity·Anthropic 은 부르지 않는다 — `gather_events`·`_ask_model` 을 바꿔 끼운다.
DB(common_cache)는 메모리 dict 로 바꿔 끼운다.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import market_cache
from backend.routers import internal, macro
from backend.services import scenario_presets as sp

KST = timezone(timedelta(hours=9))
MON = datetime(2026, 11, 30, 0, 5, tzinfo=KST)       # 월요일 00:05 KST
TODAY = MON.date()


def _item(i: int, **kw) -> dict:
    d = {
        "title": f"한국은행 금리 결정 {i}",
        "description": f"한국은행이 이번 회의에서 기준금리를 조정한다고 가정합니다 {i}",
        "prompt": ("한국은행이 물가와 성장 사이에서 기준금리를 조정하고 추가 조정 가능성을 열어 두었습니다. "
                   f"시장 금리와 원화 환율이 함께 움직이면서 업종별로 영향이 엇갈리고 있습니다 {i}."),
        "basis": f"2026-11-27 한국은행 금융통화위원회 회의 결과 {i}",
        "as_of": "2026-11-28",
    }
    d.update(kw)
    return d


def _good(n: int = 8) -> dict:
    return {"presets": [_item(i) for i in range(n)]}


# ── DB 대역 ──────────────────────────────────────────────────────────────────

class FakeDB:
    def __init__(self):
        self.rows: dict[str, object] = {}
        self.leases: dict[str, str] = {}
        self.available = True
        self.writes = 0

    def get_common_entries(self, keys):
        if not self.available:
            return None
        return {k: (json.loads(json.dumps(self.rows[k])), 1e6) for k in keys if k in self.rows}

    def save_common_many(self, rows):
        if not self.available:
            return False
        self.writes += 1
        for k, v, _ttl in rows:
            self.rows[k] = json.loads(json.dumps(v))
        return True

    def try_lease(self, name, ttl, token):
        if not self.available:
            return None
        if name in self.leases:
            return False
        self.leases[name] = token
        return True

    def release_lease(self, name, token):
        if self.leases.get(name) == token:
            del self.leases[name]


@pytest.fixture
def db(monkeypatch):
    f = FakeDB()
    for name in ("get_common_entries", "save_common_many", "try_lease", "release_lease"):
        monkeypatch.setattr(market_cache, name, getattr(f, name))
    sp._read_cache.clear()
    yield f
    sp._read_cache.clear()


@pytest.fixture
def calls(monkeypatch):
    """수집·모델 호출 기록. 모델은 기본으로 올바른 8개를 준다."""
    log = {"gather": [], "model": [], "reply": [json.dumps(_good(), ensure_ascii=False)]}

    def gather(market, today):
        log["gather"].append(market)
        return {"global": "- 2026-11-27 global item", "market": f"- {market} item", "headlines": ""}

    def ask(prompt):
        log["model"].append(prompt)
        replies = log["reply"]
        return replies.pop(0) if len(replies) > 1 else replies[0]

    monkeypatch.setattr(sp, "gather_events", gather)
    monkeypatch.setattr(sp, "_ask_model", ask)
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    return log


def _stored(market: str, week_of: str, title: str = "저장된 제목") -> dict:
    return {"market": market, "week_of": week_of, "generated_at": f"{week_of}T00:05+09:00",
            "presets": [_item(i, title=f"{title} {i}") for i in range(8)]}


# ── 검증 ─────────────────────────────────────────────────────────────────────

def test_valid_set_passes_and_is_normalised():
    raw = _good()
    raw["presets"][0]["title"] = "  한국은행   금리 결정 0 "
    out = sp.validate_presets(raw, today=TODAY)
    assert len(out) == 8
    assert out[0]["title"] == "한국은행 금리 결정 0"
    assert set(out[0]) == {"title", "description", "prompt", "basis", "as_of"}


@pytest.mark.parametrize("mutate, why", [
    (lambda r: r["presets"].pop(), "정확히 8개"),
    (lambda r: r["presets"].append(_item(99)), "정확히 8개"),
    (lambda r: r["presets"][2].update(title=""), "비었다"),
    (lambda r: r["presets"][2].pop("basis"), "비었다"),
    (lambda r: r["presets"][3].update(prompt="The Bank of Korea cuts rates sharply and the won weakens "
                                             "against the dollar while exporters rally on the news today."),
     "한국어가 아니다"),
    (lambda r: r["presets"][1].update(title="한국은행 금리 결정과 원화 환율 급변 시나리오"), "너무 길다"),
    (lambda r: r["presets"][1].update(prompt="짧은 문장입니다."), "너무 짧다"),
    (lambda r: r["presets"][4].update(description="반도체 수출이 늘어난다고 가정합니다 \U0001F680"), "이모지"),
    (lambda r: r["presets"][4].update(description="반도체 업황이 역대급으로 좋아진다고 가정합니다"), "과장 표현"),
    (lambda r: r["presets"][4].update(description="반도체 수출이 크게 늘어난다고 가정합니다!"), "느낌표"),
    (lambda r: r["presets"][4].update(title="11월 고용 쇼크"), "과장 표현"),
    (lambda r: r["presets"][4].update(title="국제유가 급등"), "과장 표현"),
    (lambda r: r["presets"][5].update(title=r["presets"][6]["title"]), "겹치는"),
    (lambda r: r["presets"][5].update(as_of="2026-12-05"), "as_of"),
    (lambda r: r["presets"][5].update(as_of="2026-10-01"), "as_of"),
    (lambda r: r["presets"][5].update(as_of="11월 28일"), "as_of"),
])
def test_invalid_sets_are_rejected_whole(mutate, why):
    raw = _good()
    mutate(raw)
    with pytest.raises(sp.PresetValidationError, match=why):
        sp.validate_presets(raw, today=TODAY)


def test_factual_surge_is_fine_in_prompt_text():
    raw = _good()
    raw["presets"][0]["prompt"] = ("호르무즈 해협의 통행이 막히면서 국제유가가 급등했습니다. "
                                   "에너지 비용이 오르면서 항공과 운송 업종의 비용 부담이 커지고 있습니다.")
    assert sp.validate_presets(raw, today=TODAY)[0]["prompt"].startswith("호르무즈")


def test_search_retries_once_and_serialises(monkeypatch):
    from backend.services import perplexity
    seen = []

    def fake_search(prompt, **kw):
        seen.append(sp._search_lock.locked())
        return "" if len(seen) == 1 else "- 2026-11-28 item"
    monkeypatch.setattr(perplexity, "search", fake_search)
    monkeypatch.setattr(sp, "_SEARCH_RETRY_WAIT", 0.0)
    assert sp._search("q", market="KR", scoped=True, label="t") == "- 2026-11-28 item"
    assert seen == [True, True]          # 두 번, 둘 다 잠금 안에서

    seen.clear()
    monkeypatch.setattr(perplexity, "search", lambda prompt, **kw: seen.append(1) or "")
    assert sp._search("q", market="US", scoped=False, label="t") == ""
    assert len(seen) == 2                # 다시 묻는 것은 한 번뿐


def test_week_label_counts_by_thursday():
    assert sp.week_start(MON) == date(2026, 11, 30)
    assert sp.week_start(datetime(2026, 12, 6, 23, 59, tzinfo=KST)) == date(2026, 11, 30)
    assert sp.week_label(date(2026, 11, 30)) == "12월 1주차"     # 목요일 12/3
    assert sp.week_label(date(2026, 11, 23)) == "11월 4주차"
    assert sp.week_label(date(2026, 12, 28)) == "12월 5주차"     # 목요일 12/31


def test_model_retry_once_then_gives_up(db, calls):
    calls["reply"] = ["설명 없이 아무 말", json.dumps(_good(), ensure_ascii=False)]
    assert sp.refresh("KR")["status"] == "generated"
    assert len(calls["model"]) == 2
    assert "rejected" in calls["model"][1]           # 두 번째 질문에 거절 사유를 준다

    db.rows.clear()
    calls["model"].clear()
    calls["reply"] = [json.dumps(_good(7), ensure_ascii=False)]
    assert sp.refresh("KR")["status"] == "failed"
    assert len(calls["model"]) == 2                  # 두 번까지만
    assert sp._key("KR") not in db.rows


def test_no_events_no_generation(db, calls, monkeypatch):
    monkeypatch.setattr(sp, "gather_events", lambda m, t: {"global": "", "market": " ", "headlines": ""})
    assert sp.refresh("US")["status"] == "failed"
    assert calls["model"] == []                      # 근거 없이 모델을 부르지 않는다
    assert db.rows == {}


# ── 기본값으로 물러서기 ───────────────────────────────────────────────────────

def test_nothing_stored_means_default(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    r = sp.current_presets("KR")
    assert r["source"] == "default" and r["presets"] is None and r["market"] == "KR"


def test_db_down_means_default(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    db.available = False
    assert sp.current_presets("US")["source"] == "default"


def test_stale_set_is_not_served(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    db.rows[sp._key("US")] = _stored("US", "2026-10-26")       # 5주 전
    assert sp.current_presets("US")["source"] == "default"


def test_last_week_set_is_served_but_not_current(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    db.rows[sp._key("US")] = _stored("US", "2026-11-23")
    r = sp.current_presets("US")
    assert r["source"] == "generated" and r["current"] is False
    assert r["week_label"] == "11월 4주차" and len(r["presets"]) == 8


def test_broken_latest_falls_back_to_prev(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    db.rows[sp._key("KR")] = {"market": "KR", "week_of": "2026-11-30", "presets": [{"title": "x"}]}
    db.rows[sp._prev_key("KR")] = _stored("KR", "2026-11-23", "지난주")
    r = sp.current_presets("KR")
    assert r["source"] == "generated" and r["presets"][0]["title"] == "지난주 0"


def test_failed_generation_keeps_old_set(db, calls, monkeypatch):
    old = _stored("KR", "2026-11-23", "지난주")
    db.rows[sp._key("KR")] = old

    def boom(prompt):
        raise RuntimeError("anthropic down")
    monkeypatch.setattr(sp, "_ask_model", boom)
    assert sp.refresh("KR")["status"] == "failed"
    assert db.rows[sp._key("KR")] == old
    assert sp.current_presets("KR")["presets"][0]["title"] == "지난주 0"
    assert db.leases == {}                            # 실패해도 표식은 풀린다


def test_endpoint_default_shape(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    app = FastAPI()
    app.include_router(macro.router)
    c = TestClient(app)
    r = c.get("/api/macro/presets?market=KR")
    assert r.status_code == 200
    assert r.json() == {"market": "KR", "source": "default", "presets": None, "week_of": None,
                        "week_label": None, "generated_at": None, "current": False}


# ── 시장 분리 ────────────────────────────────────────────────────────────────

def test_markets_do_not_share_sets(db, calls):
    calls["reply"] = [json.dumps(_good(), ensure_ascii=False)]
    assert sp.refresh("KR")["status"] == "generated"
    assert sp._key("KR") in db.rows and sp._key("US") not in db.rows
    assert calls["gather"] == ["KR"]
    assert sp.current_presets("US")["source"] == "default"
    assert sp.current_presets("KR")["source"] == "generated"
    assert "KR" in sp._key("KR") and sp._key("KR") != sp._key("US")


def test_value_stored_under_wrong_market_is_ignored(db, monkeypatch):
    monkeypatch.setattr(sp, "_now_kst", lambda: MON)
    db.rows[sp._key("US")] = _stored("KR", "2026-11-30")      # 키는 US, 값은 KR
    assert sp.current_presets("US")["source"] == "default"


def test_prompt_is_market_specific():
    ev = {"global": "g", "market": "m", "headlines": "- 2026-11-28 코스피"}
    kr = sp._prompt("KR", TODAY, ev)
    us = sp._prompt("US", TODAY, {"global": "g", "market": "m", "headlines": ""})
    assert "SOUTH KOREAN" in kr and "Korean press headlines" in kr
    assert "US stock market" in us and "SOUTH KOREAN" not in us


# ── 주 단위 멱등 ──────────────────────────────────────────────────────────────

def test_this_week_exists_skips_without_calls(db, calls):
    db.rows[sp._key("US")] = _stored("US", "2026-11-30")
    r = sp.refresh("US")
    assert r["status"] == "skipped"
    assert calls["gather"] == [] and calls["model"] == []


def test_force_regenerates_same_week_and_keeps_prev(db, calls):
    last_week = _stored("US", "2026-11-23", "지난주")
    db.rows[sp._prev_key("US")] = last_week
    db.rows[sp._key("US")] = _stored("US", "2026-11-30", "이번주 첫판")
    assert sp.refresh("US", force=True)["status"] == "generated"
    assert db.rows[sp._key("US")]["presets"][0]["title"] == "한국은행 금리 결정 0"
    assert db.rows[sp._prev_key("US")] == last_week   # 같은 주를 다시 만들어도 prev 는 지난주


def test_new_week_moves_old_set_to_prev(db, calls):
    old = _stored("US", "2026-11-23", "지난주")
    db.rows[sp._key("US")] = old
    r = sp.refresh("US")
    assert r["status"] == "generated" and r["week_of"] == "2026-11-30"
    assert db.rows[sp._prev_key("US")] == old
    assert db.rows[sp._key("US")]["week_of"] == "2026-11-30"
    # 두 번째 호출(스케줄러 재시도)은 아무것도 부르지 않는다.
    calls["model"].clear()
    assert sp.refresh("US")["status"] == "skipped"
    assert calls["model"] == []


def test_busy_lease_does_not_generate(db, calls):
    db.leases[sp._lease_name("KR")] = "someone-else"
    assert sp.refresh("KR")["status"] == "busy"
    assert calls["model"] == []


def test_db_unavailable_does_not_spend(db, calls):
    db.available = False
    assert sp.refresh("KR")["status"] == "db_unavailable"
    assert calls["gather"] == [] and calls["model"] == []


# ── 내부 엔드포인트: 인증 · 관리자 스위치 ─────────────────────────────────────

SA = "pfp-scheduler@example.iam.gserviceaccount.com"


@pytest.fixture
def internal_client(monkeypatch):
    app = FastAPI()
    app.include_router(internal.router)
    monkeypatch.setattr(internal, "SCHEDULER_SA", SA)
    monkeypatch.setattr(internal, "SCHEDULER_AUDIENCE", "https://aud.example")

    from google.oauth2 import id_token

    def verify(token, request, audience=None):
        if token != "good":
            raise ValueError("bad token")
        return {"email": SA, "email_verified": True, "aud": audience}
    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def refresh_log(monkeypatch):
    log = []

    def fake_refresh(market, *, force=False, should_stop=None, now=None):
        log.append((market, force))
        return {"market": market, "status": "generated", "week_of": "2026-11-30"}
    monkeypatch.setattr(sp, "refresh", fake_refresh)
    # 새 세트를 만들면 AI PICK 사전 생성이 이어진다 — 여기서는 부르지 않는다 (test_scenario_picks 가 본다).
    from backend.services import scenario_picks
    monkeypatch.setattr(scenario_picks, "pregenerate", lambda markets, **kw: {"status": "ok"})
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: True)
    return log


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "good"}])
def test_internal_endpoint_requires_scheduler_token(internal_client, refresh_log, headers):
    r = internal_client.post("/api/internal/refresh-scenario-presets", headers=headers)
    assert r.status_code == 404
    assert refresh_log == []


def test_internal_endpoint_closed_without_configured_account(internal_client, refresh_log, monkeypatch):
    monkeypatch.setattr(internal, "SCHEDULER_SA", "")
    r = internal_client.post("/api/internal/refresh-scenario-presets",
                             headers={"Authorization": "Bearer good"})
    assert r.status_code == 404 and refresh_log == []


def test_internal_endpoint_runs_both_markets(internal_client, refresh_log):
    r = internal_client.post("/api/internal/refresh-scenario-presets?force=1",
                             headers={"Authorization": "Bearer good"})
    assert r.status_code == 200, r.text
    assert sorted(refresh_log) == [("KR", True), ("US", True)]
    assert {x["market"] for x in r.json()["results"]} == {"US", "KR"}


def test_internal_endpoint_single_market(internal_client, refresh_log):
    r = internal_client.post("/api/internal/refresh-scenario-presets?market=KR",
                             headers={"Authorization": "Bearer good"})
    assert r.status_code == 200 and refresh_log == [("KR", False)]


def test_internal_endpoint_respects_ai_switch(internal_client, refresh_log, monkeypatch):
    seen = []
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: seen.append(user) or False)
    r = internal_client.post("/api/internal/refresh-scenario-presets",
                             headers={"Authorization": "Bearer good"})
    assert r.status_code == 200 and r.json()["status"] == "ai_disabled"
    assert refresh_log == []
    assert seen == [None]                 # 스케줄러는 관리자가 아니다 — 스위치를 그대로 따른다


def test_internal_endpoint_failure_is_500(internal_client, monkeypatch):
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: True)
    monkeypatch.setattr(sp, "refresh", lambda m, **kw: {"market": m, "status": "failed" if m == "KR" else "generated"})
    from backend.services import scenario_picks
    monkeypatch.setattr(scenario_picks, "pregenerate", lambda markets, **kw: {"status": "ok"})
    r = internal_client.post("/api/internal/refresh-scenario-presets",
                             headers={"Authorization": "Bearer good"})
    assert r.status_code == 500
