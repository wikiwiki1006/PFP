"""
AI PICK — 시나리오 프리셋 8개 × '전체'·'심층 분석' 리포트 사전 생성과 조회
(services/scenario_picks · GET /api/macro/picks · GET /api/macro/picks/{idx}/report ·
POST /api/internal/pregen-scenario-reports, 운영자 요청 2026-12-02).

에이전트(Anthropic·Perplexity)는 부르지 않는다 — `_run_agents` 를 바꿔 끼운다.
DB(common_cache)는 메모리 dict 로 바꿔 끼운다.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import market_cache
from backend.routers import internal, macro
from backend.services import scenario_picks as P
from backend.services import scenario_presets as SP
from backend.services import shared_cache
from backend.services.job_store import JobCancelled

KST = timezone(timedelta(hours=9))
MON = datetime(2026, 11, 30, 1, 0, tzinfo=KST)


def _set(market: str, tag: str = "a", week_of: str = "2026-11-30") -> dict:
    return {"market": market, "week_of": week_of, "generated_at": f"{week_of}T00:05+09:00",
            "presets": [{"title": f"{market} 제목 {tag}{i}", "description": f"설명 {i}",
                         "prompt": f"{market} 시나리오 문장 {tag}{i}", "basis": f"근거 {i}",
                         "as_of": "2026-11-28"} for i in range(8)]}


class Fake:
    def __init__(self):
        self.rows: dict[str, object] = {}
        self.leases: dict[str, str] = {}
        self.sets: dict[str, dict | None] = {"US": _set("US"), "KR": _set("KR")}
        self.available = True
        self.calls: list[dict] = []
        self.clock = 0.0
        self.agent_seconds = 0.0          # 한 건이 쓰는 (가짜) 시간
        self.agent_result = "ok"          # ok · error · cancel · bad_verdict

    # DB
    def present(self, keys):
        if not self.available:
            return None
        return {k: (self.rows[k] if k.endswith("::fails") else True) for k in keys if k in self.rows}

    def load(self, key):
        return json.loads(json.dumps(self.rows[key])) if key in self.rows else None

    def save(self, key, value):
        if not self.available:
            return False
        self.rows[key] = json.loads(json.dumps(value))
        return True

    def save_many(self, rows):
        for k, v, _t in rows:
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

    def served(self, market, *, fresh, now=None):
        return self.sets.get(market)

    # 에이전트
    def run_agents(self, *, event, tickers, model_key, mode, should_cancel, market, require_news=False):
        self.calls.append({"event": event, "tickers": tickers, "model": model_key, "mode": mode,
                           "market": market, "require_news": require_news})
        self.clock += self.agent_seconds
        if self.agent_result == "cancel" or should_cancel():
            raise JobCancelled()
        ids = [1, 2, 3, 4, 5, 6, 7, 8, 9]
        out = [{"id": i, "name": f"에이전트 {i}", "text": f"본문 {i}", "elapsed": 1.0, "ok": True} for i in ids]
        out[7]["text"] = json.dumps([{"ticker": tickers[0], "impact": "긍정", "reason": "이유", "horizon": "단기(1개월)"}],
                                    ensure_ascii=False)
        out[8]["text"] = json.dumps({"cards": [{"title": "기본", "headline": "h", "summary": "s", "color": "info"}]},
                                    ensure_ascii=False)
        if self.agent_result == "error":
            out[2] = {**out[2], "text": "[오류: rate limit]", "ok": False}
        if self.agent_result == "bad_verdict":
            out[8]["text"] = "판정 없음"
        return out


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(P, "_present", f.present)
    monkeypatch.setattr(P, "_load", f.load)
    monkeypatch.setattr(P, "_save", f.save)
    monkeypatch.setattr(P, "_served", f.served)
    monkeypatch.setattr(P, "_run_agents", f.run_agents)
    monkeypatch.setattr(market_cache, "try_lease", f.try_lease)
    monkeypatch.setattr(market_cache, "release_lease", f.release_lease)
    monkeypatch.setattr(market_cache, "save_common_many", f.save_many)
    # 화면 응답(current_presets)도 같은 세트를 본다.
    monkeypatch.setattr(SP, "served_set", lambda m, now=None, fresh=False: f.sets.get(m))
    monkeypatch.setattr(SP, "_now_kst", lambda: MON)
    P._status_cache.clear()
    P._report_cache.clear()
    yield f
    P._status_cache.clear()
    P._report_cache.clear()


def _run(f: Fake, markets=("US", "KR"), deadline=1e9, **kw):
    return P.pregenerate(list(markets), deadline=deadline, clock=lambda: f.clock, **kw)


def _key(f: Fake, market: str, idx: int, mode: str) -> str:
    return P.report_key(market, P.set_id(f.sets[market]), idx, mode)


# ── 사전 생성 ────────────────────────────────────────────────────────────────

def test_generates_all_missing_full_first(fake):
    out = _run(fake, workers=1)
    assert out["generated"] == 32 and out["remaining"] == 0 and out["status"] == "ok"
    # '전체'(haiku) 16개를 먼저, 그다음 '심층 분석'(sonnet). 두 시장을 번갈아.
    assert [c["model"] for c in fake.calls[:16]] == ["haiku"] * 16
    assert [c["model"] for c in fake.calls[16:]] == ["sonnet"] * 16
    assert [c["market"] for c in fake.calls[:4]] == ["US", "KR", "US", "KR"]
    assert all(c["mode"] == "full" for c in fake.calls)       # 분석 범위는 둘 다 '전체'
    saved = fake.rows[_key(fake, "KR", 3, "deep")]
    assert saved["result"]["event"] == "KR 시나리오 문장 a3"
    assert saved["result"]["verdict_cards"] and saved["result"]["ticker_impacts"]
    assert saved["mode"] == "deep" and saved["model"] == "sonnet"


def test_only_missing_items_are_made(fake):
    for i in range(8):
        for m in P.MODE_ORDER:
            fake.rows[_key(fake, "US", i, m)] = {"result": {"event": "x"}}
    fake.rows.pop(_key(fake, "US", 5, "deep"))
    out = _run(fake, markets=("US",))
    assert out["generated"] == 1
    assert [c["event"] for c in fake.calls] == ["US 시나리오 문장 a5"]


def test_nothing_missing_calls_nothing(fake):
    _run(fake)
    fake.calls.clear()
    out = _run(fake)
    assert out["generated"] == 0 and out["remaining"] == 0 and fake.calls == []


def test_stops_starting_when_budget_is_short(fake):
    fake.agent_seconds = 200.0
    out = _run(fake, markets=("US",), deadline=500.0, workers=1)
    # 0 → 200 → 400: 세 번째는 400+180 > 500 이라 시작하지 않는다.
    assert out["generated"] == 2
    assert out["remaining"] == 14 and out["status"] == "partial"
    assert len(fake.calls) == 2


def test_short_budget_prefers_shorter_mode(fake):
    # '전체' 는 다 있고 '심층 분석' 만 남았는데 시간이 '전체' 한 건만큼 남았다 → 시작하지 않는다.
    for i in range(8):
        fake.rows[_key(fake, "US", i, "full")] = {"result": {}}
    out = _run(fake, markets=("US",), deadline=P.EST_SECONDS["full"] + 1)
    assert out["generated"] == 0 and fake.calls == [] and out["remaining"] == 8


def test_in_flight_item_cut_by_deadline_is_not_saved(fake):
    fake.agent_result = "cancel"
    out = _run(fake, markets=("US",), max_items=1)
    assert out["interrupted"] == 1 and out["generated"] == 0
    assert not any(k.startswith(P.KEY_PREFIX) for k in fake.rows)    # 실패 횟수도 남기지 않는다


def test_failure_is_not_stored_and_retried_until_limit(fake):
    fake.agent_result = "error"
    key = _key(fake, "US", 0, "full")
    for n in range(1, P.FAIL_LIMIT + 1):
        out = _run(fake, markets=("US",), max_items=1)
        assert out["failed"] == 1 and key not in fake.rows
        assert fake.rows[P.fail_key("US", P.set_id(fake.sets["US"]), 0, "full")]["count"] == n
    # 한도에 닿으면 그 항목은 더 만들지 않는다 (다음 항목으로).
    fake.calls.clear()
    _run(fake, markets=("US",), max_items=1)
    assert fake.calls[0]["event"] == "US 시나리오 문장 a1"
    # 화면은 '준비하지 못했다' 로 본다.
    P._status_cache.clear()
    view = P.picks_view("US")
    assert view["reports"][0]["full"] == "failed"


def test_unparseable_verdict_is_a_failure(fake):
    fake.agent_result = "bad_verdict"
    out = _run(fake, markets=("KR",), max_items=1)
    assert out["failed"] == 1 and out["generated"] == 0
    assert _key(fake, "KR", 0, "full") not in fake.rows


def test_busy_lease_skips_item(fake):
    sid = P.set_id(fake.sets["US"])
    fake.leases[P._lease_name("US", sid, 0, "full")] = "someone"
    out = _run(fake, markets=("US",), max_items=2)
    assert out["busy"] == 1 and out["generated"] == 1
    assert [c["event"] for c in fake.calls] == ["US 시나리오 문장 a1"]


def test_rechecks_after_lease_so_nothing_is_made_twice(fake, monkeypatch):
    key = _key(fake, "US", 0, "full")
    real = fake.try_lease

    def lease_then_other_instance_finishes(name, ttl, token):
        got = real(name, ttl, token)
        fake.rows[key] = {"result": {"event": "다른 인스턴스"}}
        return got
    monkeypatch.setattr(market_cache, "try_lease", lease_then_other_instance_finishes)
    out = _run(fake, markets=("US",), max_items=1)
    assert fake.calls == [] and out["generated"] == 0
    assert fake.leases == {}                       # 표식은 풀었다


def test_lease_released_after_each_item(fake):
    _run(fake, markets=("KR",), max_items=3)
    assert fake.leases == {}


def test_db_unavailable_makes_nothing(fake):
    fake.available = False
    out = _run(fake)
    assert out["status"] == "db_unavailable" and fake.calls == []


def test_no_generated_set_makes_nothing(fake):
    fake.sets["KR"] = None
    out = _run(fake, markets=("KR",))
    assert out["markets"]["KR"]["status"] == "no_set" and fake.calls == []


def test_inputs_are_market_representatives_not_personal(fake):
    _run(fake, max_items=2)
    by_market = {c["market"]: c["tickers"] for c in fake.calls}
    assert by_market["US"] == P.REPRESENTATIVE_TICKERS["US"]
    assert all(t.endswith((".KS", ".KQ")) for t in by_market["KR"])
    assert not any(t.endswith((".KS", ".KQ")) for t in by_market["US"])


def test_new_set_gets_new_keys(fake):
    _run(fake, markets=("US",), max_items=1)
    old = _key(fake, "US", 0, "full")
    fake.sets["US"] = _set("US", tag="b")         # 같은 주에 세트를 다시 만들었다
    assert _key(fake, "US", 0, "full") != old
    P._status_cache.clear()
    assert P.picks_view("US")["reports"][0]["full"] == "pending"


def test_prefix_is_purged_with_other_caches(fake):
    key = _key(fake, "US", 0, "full")
    assert key.split(":", 1)[0] in shared_cache.OTHER_CACHE_PREFIXES
    assert P.fail_key("US", "s", 0, "full").split(":", 1)[0] in shared_cache.OTHER_CACHE_PREFIXES


# ── 조회 ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def client(fake):
    app = FastAPI()
    app.include_router(macro.router)
    return TestClient(app, raise_server_exceptions=False)


def test_picks_view_shows_status_per_mode_and_market(fake, client):
    fake.rows[_key(fake, "US", 2, "deep")] = {"result": {"event": "e"}}
    us = client.get("/api/macro/picks?market=US").json()
    kr = client.get("/api/macro/picks?market=KR").json()
    assert us["market"] == "US" and us["source"] == "generated" and us["set_id"]
    assert us["reports"][2] == {"full": "pending", "deep": "ready"}
    assert all(r == {"full": "pending", "deep": "pending"} for r in kr["reports"])
    assert kr["presets"][0]["title"].startswith("KR")
    assert [m["key"] for m in us["modes"]] == ["full", "deep"]
    assert [m["label"] for m in us["modes"]] == ["전체", "심층 분석"]


def test_picks_view_without_generated_set(fake, client):
    fake.sets["US"] = None
    r = client.get("/api/macro/picks?market=US").json()
    assert r["source"] == "default" and r["reports"] is None and r["set_id"] is None


def test_picks_view_db_error_is_not_pending(fake, client):
    fake.available = False
    r = client.get("/api/macro/picks?market=KR").json()
    assert r["status_error"] is True and r["reports"] is None


def test_report_ready(fake, client):
    _run(fake, markets=("KR",), max_items=1)
    sid = P.set_id(fake.sets["KR"])
    r = client.get(f"/api/macro/picks/0/report?market=KR&mode=full&set_id={sid}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["market"] == "KR" and body["mode_label"] == "전체"
    assert body["title"] == "KR 제목 a0"
    assert body["result"]["event"] == "KR 시나리오 문장 a0"
    assert body["tickers"] == P.REPRESENTATIVE_TICKERS["KR"]


def test_report_not_ready_is_404_not_fabricated(fake, client):
    r = client.get("/api/macro/picks/0/report?market=US&mode=deep")
    assert r.status_code == 404 and "준비 중" in r.json()["detail"]


def test_report_is_market_isolated(fake, client):
    _run(fake, markets=("US",), max_items=1)
    assert client.get("/api/macro/picks/0/report?market=US&mode=full").status_code == 200
    assert client.get("/api/macro/picks/0/report?market=KR&mode=full").status_code == 404


def test_report_set_changed(fake, client):
    _run(fake, markets=("US",), max_items=1)
    r = client.get("/api/macro/picks/0/report?market=US&mode=full&set_id=2026-11-23-deadbeef")
    assert r.status_code == 404 and "새로 바뀌었" in r.json()["detail"]


def test_report_bad_mode(fake, client):
    assert client.get("/api/macro/picks/0/report?market=US&mode=fast").status_code == 400


def test_report_bad_index(fake, client):
    assert client.get("/api/macro/picks/8/report?market=US&mode=full").status_code == 400


def test_report_db_down_is_503(fake, client):
    fake.available = False
    assert client.get("/api/macro/picks/0/report?market=US&mode=full").status_code == 503


# ── 내부 엔드포인트 ──────────────────────────────────────────────────────────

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
def pregen_log(monkeypatch):
    log = []

    def fake_pregen(markets, *, deadline, **kw):
        log.append(list(markets))
        return {"status": "partial", "generated": 3, "failed": 0, "interrupted": 0, "busy": 0,
                "remaining": 13, "markets": {}}
    monkeypatch.setattr(P, "pregenerate", fake_pregen)
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: True)
    return log


H = {"Authorization": "Bearer good"}


def test_pregen_endpoint_requires_scheduler_token(internal_client, pregen_log):
    assert internal_client.post("/api/internal/pregen-scenario-reports").status_code == 404
    assert pregen_log == []


def test_pregen_endpoint_runs_and_reports_remaining(internal_client, pregen_log):
    r = internal_client.post("/api/internal/pregen-scenario-reports?market=ALL", headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["remaining"] == 13 and pregen_log == [["US", "KR"]]
    r = internal_client.post("/api/internal/pregen-scenario-reports?market=KR", headers=H)
    assert pregen_log[-1] == ["KR"]


def test_pregen_endpoint_respects_ai_switch(internal_client, pregen_log, monkeypatch):
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: False)
    r = internal_client.post("/api/internal/pregen-scenario-reports", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "ai_disabled" and r.json()["generated"] == 0
    assert pregen_log == []


def test_pregen_endpoint_ai_switch_off_spends_nothing_end_to_end(internal_client, fake, monkeypatch):
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: False)
    internal_client.post("/api/internal/pregen-scenario-reports", headers=H)
    assert fake.calls == []


def test_pregen_endpoint_db_down_is_500(internal_client, fake, monkeypatch):
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: True)
    fake.available = False
    r = internal_client.post("/api/internal/pregen-scenario-reports", headers=H)
    assert r.status_code == 500 and fake.calls == []


def test_preset_refresh_chains_pregen_only_for_new_sets(internal_client, pregen_log, monkeypatch):
    status = {"US": "generated", "KR": "skipped"}
    monkeypatch.setattr(SP, "refresh", lambda m, **kw: {"market": m, "status": status[m]})
    r = internal_client.post("/api/internal/refresh-scenario-presets", headers=H)
    assert r.status_code == 200 and pregen_log == [["US"]]
    assert r.json()["pregen"]["generated"] == 3
    status["US"] = "skipped"
    pregen_log.clear()
    internal_client.post("/api/internal/refresh-scenario-presets", headers=H)
    assert pregen_log == []


def test_preset_refresh_survives_pregen_error(internal_client, monkeypatch):
    monkeypatch.setattr("backend.services.auth.ai_enabled_for", lambda user: True)
    monkeypatch.setattr(SP, "refresh", lambda m, **kw: {"market": m, "status": "generated"})

    def boom(markets, **kw):
        raise RuntimeError("x")
    monkeypatch.setattr(P, "pregenerate", boom)
    r = internal_client.post("/api/internal/refresh-scenario-presets", headers=H)
    assert r.status_code == 200 and r.json()["pregen"] == {"status": "error"}


# ── 뉴스 근거 (2026-12-08) ───────────────────────────────────────────────────

def test_requires_news_until_the_last_chance(fake):
    """공용 결과라 뉴스 근거 없이 만들지 않는다 — 마지막 기회(FAIL_LIMIT 번째)에만 근거 없이 만든다."""
    sid = P.set_id(fake.sets["US"])
    fake.rows[P.fail_key("US", sid, 1, "full")] = {"count": P.FAIL_LIMIT - 1}
    _run(fake, markets=("US",), max_items=2, workers=1)
    by_event = {c["event"]: c["require_news"] for c in fake.calls}
    assert by_event["US 시나리오 문장 a0"] is True, "처음에는 뉴스를 요구한다"
    assert by_event["US 시나리오 문장 a1"] is False, "마지막 기회에는 근거 없이라도 만든다(표시와 함께)"


def test_news_failure_is_counted_and_not_stored(fake, monkeypatch):
    from backend.services.ai_analysis import NewsUnavailable

    def no_news(**kw):
        fake.calls.append(kw)
        raise NewsUnavailable("뉴스 검색 실패")

    monkeypatch.setattr(P, "_run_agents", no_news)
    out = _run(fake, markets=("US",), max_items=1)
    assert out["failed"] == 1 and out["generated"] == 0
    assert _key(fake, "US", 0, "full") not in fake.rows
    sid = P.set_id(fake.sets["US"])
    assert fake.rows[P.fail_key("US", sid, 0, "full")]["count"] == 1
