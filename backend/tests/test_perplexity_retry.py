"""
Perplexity 429 재시도 · 동시성 상한 · '근거 없이 생성됨' 표시 (2026-12-08).

예전에는 429 한 번이면 재시도 없이 "뉴스 없이 진행" 으로 넘어가, 근거 없는 리포트가 아무 표시
없이 나갔다 (7일 429 16건). 바깥 호출은 하지 않는다 — `requests.post` 를 대역으로 바꾼다.
시계도 대역이다 — 잠은 시계를 앞으로 돌릴 뿐 실제로 자지 않는다.
"""
from __future__ import annotations

import logging
import threading
import types
from unittest import mock

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from backend.services import perplexity as P


class _Resp:
    def __init__(self, code: int = 200, body: dict | None = None, headers: dict | None = None,
                 bad_json: bool = False):
        self.status_code = code
        self._body = body if body is not None else {"choices": [{"message": {"content": "news"}}]}
        self.headers = headers or {}
        self._bad_json = bad_json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}")

    def json(self):
        if self._bad_json:
            raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
        return self._body


def _ok(text: str = "news") -> _Resp:
    return _Resp(200, {"choices": [{"message": {"content": text}}]})


def _refused() -> requests.exceptions.ConnectionError:
    """요청을 보내기 전에 끊긴 연결 — requests 가 실제로 올리는 모양 (MaxRetryError(NewConnectionError))."""
    return requests.exceptions.ConnectionError(
        MaxRetryError(None, "/chat/completions", reason=NewConnectionError(None, "refused")))


def _aborted() -> requests.exceptions.ConnectionError:
    """응답을 읽다 끊긴 연결 — 서버가 답을 만들었을 수 있다."""
    return requests.exceptions.ConnectionError(
        ProtocolError("Connection aborted.", ConnectionResetError("RemoteDisconnected")))


class _Slow:
    """이 응답(또는 예외)을 주기 전에 시계를 `secs` 만큼 돌린다 — 오래 걸린 요청."""
    def __init__(self, secs: float, reply):
        self.secs, self.reply = secs, reply


@pytest.fixture
def post(monkeypatch):
    """`requests.post` 대역. `post.replies` 에 차례로 돌려줄 응답(또는 예외)을 넣는다."""
    monkeypatch.setenv("PERPLEXITY_API_KEY", "test-key")
    clock = {"t": 1000.0}
    sleeps: list[float] = []

    def fake_sleep(s):
        sleeps.append(s)
        clock["t"] += s

    monkeypatch.setattr(P, "_sleep", fake_sleep)
    monkeypatch.setattr(P, "_clock", lambda: clock["t"])
    # 자리는 테스트마다 새로 — 다른 테스트가 남긴 상태를 물려받지 않게.
    monkeypatch.setattr(P, "_slots", threading.BoundedSemaphore(P.MAX_CONCURRENCY))
    monkeypatch.setattr(P, "_slow_slots", threading.BoundedSemaphore(P.SLOW_CONCURRENCY))
    calls: list[dict] = []
    replies: list = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "timeout": timeout})
        r = replies.pop(0)
        if isinstance(r, _Slow):
            clock["t"] += r.secs
            r = r.reply
        if isinstance(r, BaseException):
            raise r
        return r

    monkeypatch.setattr(P.requests, "post", fake_post)
    fake_post.calls, fake_post.replies, fake_post.sleeps = calls, replies, sleeps
    return fake_post


# 로그 문구로 '자리 없이 보냈다' 를 가른다.
_FAIL_OPEN = "자리 없이 보낸다"


# ── 재시도 ────────────────────────────────────────────────────────────────────

def test_429_then_success_retries_and_honours_retry_after(post):
    post.replies += [_Resp(429, headers={"Retry-After": "3"}), _ok("found it")]
    with P.tracking() as log:
        assert P.search("q", market="US", normalize_krw=False) == "found it"
    assert len(post.calls) == 2
    assert sum(post.sleeps) == pytest.approx(3.0), "Retry-After 를 그대로 기다린다"
    assert not log.failed and log.calls == 1
    assert not P.evidence_missing(log)


def test_429_is_retried_up_to_max_with_backoff(post):
    post.replies += [_Resp(429), _Resp(429), _ok()]
    assert P.search("q", normalize_krw=False) == "news"
    assert len(post.calls) == P.MAX_RETRIES + 1
    assert 6.0 <= sum(post.sleeps) <= 7.0, "2초 + 4초 (+지터)"


def test_retries_exhausted_records_failure(post):
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    with P.tracking() as log:
        assert P.search("q", label="equity:AAPL", normalize_krw=False) == ""
    assert len(post.calls) == P.MAX_RETRIES + 1
    assert log.failures == [{"label": "equity:AAPL", "reason": "rate_limited"}]
    assert P.evidence_missing(log)


def test_5xx_is_retried_only_once(post):
    post.replies += [_Resp(503), _Resp(502), _ok()]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert len(post.calls) == 1 + P.MAX_5XX_RETRIES == 2
    assert log.failures[0]["reason"] == "server_error"


def test_504_is_not_retried(post):
    """504 는 게이트웨이가 오래 기다리다 끊은 것 — 뒤에서 답이 만들어졌을 수 있다(과금)."""
    post.replies += [_Resp(504), _ok()]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert len(post.calls) == 1 and post.sleeps == []
    assert log.failures[0]["reason"] == "server_error"


def test_connection_refused_before_send_is_retried(post):
    post.replies += [_refused(), _ok()]
    assert P.search("q", normalize_krw=False) == "news"
    assert len(post.calls) == 2


def test_connection_aborted_while_reading_is_not_retried(post):
    """응답을 읽다 끊긴 연결도 ConnectionError 지만, 서버가 답을 만들었을 수 있다 — 다시 묻지 않는다."""
    post.replies += [_aborted(), _ok()]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert len(post.calls) == 1
    assert log.failures[0]["reason"] == "connection"


def test_retry_after_beyond_budget_gives_up_without_waiting(post):
    post.replies += [_Resp(429, headers={"Retry-After": "120"})]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False, retry_budget=P.REQUEST_PATH_RETRY_BUDGET) == ""
    assert len(post.calls) == 1 and post.sleeps == []
    assert log.failures[0]["reason"] == "rate_limited"


def test_wall_clock_deadline_shortens_the_retry_timeout(post):
    """전체 시간 상한 = 자리 기다림 + timeout + 대기 예산. 오래 걸린 첫 요청 뒤 재시도는 남은 시간만 쓴다."""
    budget = P._QUEUE_WAIT + 30 + 20
    post.replies += [_Slow(budget - 15, _Resp(429, headers={"Retry-After": "1"})), _ok()]
    assert P.search("q", normalize_krw=False, timeout=30, retry_budget=20) == "news"
    assert post.calls[0]["timeout"] == 30
    assert post.calls[1]["timeout"] == pytest.approx(14.0), "남은 15초 - 대기 1초"


def test_wall_clock_deadline_gives_up_when_no_time_left(post):
    budget = P._QUEUE_WAIT + 30 + 20
    post.replies += [_Slow(budget - 3, _Resp(429, headers={"Retry-After": "1"})), _ok()]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False, timeout=30, retry_budget=20) == ""
    assert len(post.calls) == 1, "남은 시간으로는 답을 받을 수 없다 — 보내지 않는다"
    assert log.failures[0]["reason"] == "rate_limited"


def test_read_timeout_is_not_retried(post):
    """읽기 타임아웃은 서버가 답을 만들었을 수 있다(과금) — 다시 묻지 않는다."""
    post.replies += [requests.exceptions.ReadTimeout("slow")]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert len(post.calls) == 1
    assert log.failures[0]["reason"] == "timeout"


def test_client_error_is_not_retried(post):
    post.replies += [_Resp(401)]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert len(post.calls) == 1 and log.failures[0]["reason"] == "http_error"


def test_non_json_body_is_bad_response(post):
    post.replies += [_Resp(200, bad_json=True)]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert len(post.calls) == 1 and log.failures[0]["reason"] == "bad_response"


def test_missing_key_is_a_failure(monkeypatch):
    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    with P.tracking() as log:
        assert P.search("q") == ""
    assert log.failures[0]["reason"] == "no_key"


# ── 취소 ─────────────────────────────────────────────────────────────────────

def test_cancelled_job_does_not_send(post):
    with P.tracking(should_cancel=lambda: True) as log:
        assert P.search("q", normalize_krw=False) == ""
    assert post.calls == []
    assert log.failures[0]["reason"] == "cancelled"


def test_cancel_during_retry_wait_stops(post, monkeypatch):
    state = {"cancel": False}
    post.replies += [_Resp(429, headers={"Retry-After": "10"}), _ok()]
    orig_sleep = P._sleep

    def sleep_then_cancel(s):
        orig_sleep(s)
        state["cancel"] = True

    monkeypatch.setattr(P, "_sleep", sleep_then_cancel)
    assert P.search("q", normalize_krw=False, should_cancel=lambda: state["cancel"]) == ""
    assert len(post.calls) == 1, "취소된 잡은 다시 묻지 않는다"
    assert sum(post.sleeps) <= P._POLL, "대기를 쪼개 자며 취소를 본다"


# ── 동시성 상한 ──────────────────────────────────────────────────────────────

def test_concurrency_cap_fails_open_after_waiting(post, monkeypatch, caplog):
    """자리를 못 받아도 보낸다 — 닫으면 묻지도 않고 '검색 실패' 가 되고 브리핑은 유료 대체로 간다."""
    sem = threading.BoundedSemaphore(1)
    sem.acquire()                              # 자리 하나가 이미 쓰이고 있다
    monkeypatch.setattr(P, "_slots", sem)
    monkeypatch.setattr(P, "_QUEUE_WAIT", 0.0)
    post.replies += [_ok()]
    with caplog.at_level(logging.WARNING, logger=P.__name__):
        with P.tracking() as log:
            assert P.search("q", normalize_krw=False) == "news"
    assert len(post.calls) == 1 and not log.failed
    assert any(_FAIL_OPEN in r.getMessage() for r in caplog.records), "열렸다는 사실은 로그로 남긴다"
    sem.release()      # 자리 없이 보낸 호출이 남의 자리를 풀었다면 여기서 ValueError (BoundedSemaphore)


def test_slot_is_released_after_failure(post, monkeypatch, caplog):
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(P, "_slots", sem)
    monkeypatch.setattr(P, "_QUEUE_WAIT", 0.0)
    post.replies += [_Resp(401), _ok()]
    with caplog.at_level(logging.WARNING, logger=P.__name__):
        assert P.search("q", normalize_krw=False) == ""
        assert P.search("q", normalize_krw=False) == "news"
    assert not any(_FAIL_OPEN in r.getMessage() for r in caplog.records), "실패한 호출이 자리를 돌려줬다"


def test_slot_is_not_held_during_retry_wait(post, monkeypatch):
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(P, "_slots", sem)
    free_while_sleeping: list[bool] = []
    orig_sleep = P._sleep

    def sleep_and_probe(s):
        got = sem.acquire(blocking=False)
        free_while_sleeping.append(got)
        if got:
            sem.release()
        orig_sleep(s)

    monkeypatch.setattr(P, "_sleep", sleep_and_probe)
    post.replies += [_Resp(429, headers={"Retry-After": "1"}), _ok()]
    assert P.search("q", normalize_krw=False) == "news"
    assert free_while_sleeping and all(free_while_sleeping), "재시도 대기 중에는 자리를 놓는다"


def test_slow_calls_use_their_own_lane(post, monkeypatch, caplog):
    """최적화 AI 뷰(timeout 120초)는 따로 줄을 선다 — 뉴스 검색 자리가 다 차 있어도 기다리지 않는다."""
    full = threading.BoundedSemaphore(1)
    full.acquire()
    monkeypatch.setattr(P, "_slots", full)
    monkeypatch.setattr(P, "_QUEUE_WAIT", 0.0)
    post.replies += [_ok("{}")]
    with caplog.at_level(logging.WARNING, logger=P.__name__):
        assert P.search("q", normalize_krw=False, timeout=120) == "{}"
    assert not any(_FAIL_OPEN in r.getMessage() for r in caplog.records)
    full.release()


# ── 빈 결과 · 대체 경로 ──────────────────────────────────────────────────────

def test_empty_result_is_not_a_failure(post):
    post.replies += [_ok("")]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert log.calls == 1 and log.empty == 1 and not log.failed
    assert not P.evidence_missing(log)


def test_fallback_evidence_suppresses_the_notice(post):
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    with P.tracking() as log:
        P.search("q", normalize_krw=False)
    assert P.evidence_missing(log)
    assert P.evidence_missing(log, "", None)
    assert not P.evidence_missing(log, "Claude 웹 검색으로 얻은 원인 요약"), \
        "대체 경로로 근거를 얻었으면 표시하지 않는다"


def test_nested_tracking_records_in_both(post):
    post.replies += [_Resp(401)]
    with P.tracking() as outer:
        with P.tracking() as inner:
            P.search("q", normalize_krw=False)
    assert inner.failed and outer.failed


# ── 리포트 ───────────────────────────────────────────────────────────────────

@pytest.fixture
def rw(monkeypatch):
    import backend.services.report_writer as mod
    monkeypatch.setattr(mod, "gather_equity_yfinance",
                        lambda t, market="US": ("Apple", "지표", {}))
    monkeypatch.setattr(mod, "gather_industry_yfinance",
                        lambda meta, market="US": ("지표", {}))
    monkeypatch.setattr(mod, "_call_haiku", lambda *a, **k: "## II. 요약\n본문")
    monkeypatch.setattr(mod, "_quality_pass", lambda raw, **k: (raw, [], False))
    return mod


def test_equity_report_marks_no_news_when_search_failed(rw, post):
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    out = rw.write_equity_report("AAPL", "basic")
    assert out["news_unavailable"] is True
    assert out["quality_warnings"] == [rw.NO_NEWS_WARNING]
    assert rw.QUALITY_WARNING_MARKER in out["raw"] and rw.NO_NEWS_WARNING in out["raw"]
    assert out["raw"].rstrip().endswith("AI 생성물입니다."), "고지는 여전히 맨 끝"


def test_equity_report_retry_success_has_no_notice(rw, post):
    post.replies += [_Resp(429, headers={"Retry-After": "1"}), _ok("Apple beat estimates")]
    out = rw.write_equity_report("AAPL", "basic")
    assert out["news_unavailable"] is False
    assert out["quality_warnings"] == [] and rw.NO_NEWS_WARNING not in out["raw"]


def test_equity_report_empty_news_is_not_marked(rw, post):
    post.replies += [_ok("")]
    out = rw.write_equity_report("AAPL", "basic")
    assert out["news_unavailable"] is False and rw.NO_NEWS_WARNING not in out["raw"]


def test_industry_report_marks_no_news_when_search_failed(rw, post):
    post.replies += [requests.exceptions.ReadTimeout("slow")]
    ind = next(iter(rw.INDUSTRIES))
    out = rw.write_industry_report(ind, "basic")
    assert out["news_unavailable"] is True
    assert rw.NO_NEWS_WARNING in out["quality_warnings"]


def test_no_news_warning_merges_with_existing_quality_block(rw):
    raw = "## II. 요약\n본문\n\n" + rw._quality_warning_block(["목표주가 불일치"]) + "\n"
    new_raw, ws = rw._add_no_news_warning(raw, ["목표주가 불일치"])
    assert ws == ["목표주가 불일치", rw.NO_NEWS_WARNING]
    assert new_raw.count(rw.QUALITY_WARNING_MARKER) == 1, "경고 블록은 하나"
    assert "> - 목표주가 불일치" in new_raw and f"> - {rw.NO_NEWS_WARNING}" in new_raw


# ── 리포트 라우터: 저장 → 공용 캐시 ──────────────────────────────────────────

class _SyncThread:
    def __init__(self, target=None, daemon=None, name=None):
        self._target = target

    def start(self):
        self._target()


class _FakeStore:
    def __init__(self):
        self.done: dict = {}

    def cancel_token(self, job_id):
        return lambda: False

    def update_if(self, job_id, expect, data):
        self.done[job_id] = data
        return True


@pytest.fixture
def router_env(monkeypatch, rw, post):
    """리포트 라우터를 DB 없이 — 저장은 기록만, 공용 캐시 조회는 마지막 저장본을 돌려준다."""
    from backend.routers import reports as R
    saved: list[dict] = []
    store = _FakeStore()
    monkeypatch.setattr(R, "threading", types.SimpleNamespace(Thread=_SyncThread))
    monkeypatch.setattr(R, "_store", store)
    monkeypatch.setattr(R, "_job_set", lambda *a, **k: None)
    monkeypatch.setattr(R, "resolve_model_tier", lambda *a, **k: "basic")
    monkeypatch.setattr(R, "save_report",
                        lambda filename, content, **kw: saved.append(
                            {"filename": filename, "content": content, **kw}) or 1)
    hit = {"age_hours": 0.0}

    def fresh(report_type, subject_key, model_tier="basic", market="US"):
        if not saved:
            return None
        s = saved[-1]
        return {"filename": s["filename"], "content": s["content"], "metadata": s["metadata"],
                "created_at": "2026-12-08T00:00:00+00:00", "age_hours": hit["age_hours"]}

    monkeypatch.setattr(R, "find_fresh_shared_report", fresh)
    return types.SimpleNamespace(R=R, saved=saved, store=store, hit=hit)


def _start_equity(env):
    req = env.R.EquityResearchStartRequest(ticker="AAPL", model_tier="basic")
    return env.R.equity_research_start(req, _auth={"uid": "u1"}, market="US")


def test_no_news_report_round_trips_through_shared_cache(router_env, post, rw):
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    started = _start_equity(router_env)
    result = router_env.store.done[started["job_id"]]["result"]
    assert result["news_unavailable"] is True
    meta = router_env.saved[-1]["metadata"]
    assert meta["news_unavailable"] is True, "공용 캐시·이력 저장본에도 플래그가 실린다"
    assert rw.NO_NEWS_WARNING in meta["quality_warnings"]

    # 다른 사용자가 30분 뒤 같은 종목 → 공용 캐시가 같은 표시와 함께 나간다.
    router_env.hit["age_hours"] = 0.5
    cached = router_env.R._cached_shared_result("equity_research", "AAPL", "basic", market="US")
    assert cached is not None and cached["from_cache"] is True
    assert cached["news_unavailable"] is True
    assert rw.NO_NEWS_WARNING in cached["quality_warnings"]


def test_no_news_shared_report_is_reused_only_briefly(router_env, post):
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    _start_equity(router_env)
    router_env.hit["age_hours"] = router_env.R.NO_NEWS_SHARED_TTL_HOURS + 0.5
    assert router_env.R._cached_shared_result("equity_research", "AAPL", "basic", market="US") is None, \
        "근거 없이 만든 공용 리포트는 짧게만 재사용하고 새로 만든다"


def test_report_with_news_keeps_full_shared_ttl(router_env, post):
    post.replies += [_ok("Apple beat estimates")]
    _start_equity(router_env)
    assert router_env.saved[-1]["metadata"]["news_unavailable"] is False
    router_env.hit["age_hours"] = 20.0
    cached = router_env.R._cached_shared_result("equity_research", "AAPL", "basic", market="US")
    assert cached is not None and cached["news_unavailable"] is False


# ── 시나리오 (직접 작성 · AI PICK 공통 경로) ─────────────────────────────────

_CLAUDE_CALLS: list[int] = []


def _run_scenario(mode: str = "standard", **kw):
    from backend.services import ai_analysis as A

    def fake_call(prompt, model, max_tokens, perplexity_ctx="", should_cancel=None):
        return "분석 본문"

    with mock.patch.object(A, "gather_yfinance_market_data", return_value="시장 지표"), \
         mock.patch.object(A, "call_claude", side_effect=fake_call) as claude:
        try:
            return A.run_macro_agents("관세 인상", ["AAPL"], model_key="haiku", mode=mode,
                                      market="US", **kw)
        finally:
            _CLAUDE_CALLS.append(claude.call_count)


def test_scenario_marks_news_agents_and_result_head_when_search_failed(post):
    from backend.services.ai_analysis import scenario_news_fields
    post.replies += [_Resp(503)] * (1 + P.MAX_5XX_RETRIES)
    agents = _run_scenario("standard")
    out = {a["id"]: a for a in agents}
    for news_agent in (1, 3):
        assert out[news_agent]["text"].startswith(f"> {P.NO_EVIDENCE_NOTICE}")
        assert out[news_agent]["news_unavailable"] is True
        assert out[news_agent]["ok"]
    for other in (6, 8, 9):
        assert out[other]["text"] == "분석 본문", "JSON 을 표로 그리는 8·9 와 뉴스 없는 에이전트는 그대로"
        assert "news_unavailable" not in out[other]
    # 결과 머리 — 카드가 접혀 있어도 화면이 늘 보이는 자리.
    assert scenario_news_fields(agents) == {"news_unavailable": True, "news_notice": P.NO_EVIDENCE_NOTICE}


def test_scenario_with_news_or_empty_result_is_not_marked(post):
    from backend.services.ai_analysis import scenario_news_fields
    post.replies += [_ok("Tariff headlines")]
    agents = _run_scenario("fast")
    assert all("news_unavailable" not in a and a["text"] == "분석 본문" for a in agents)
    assert scenario_news_fields(agents) == {"news_unavailable": False, "news_notice": None}
    post.replies += [_ok("")]
    assert not scenario_news_fields(_run_scenario("fast"))["news_unavailable"]


def test_scenario_require_news_stops_before_any_model_call(post):
    from backend.services.ai_analysis import NewsUnavailable
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    with pytest.raises(NewsUnavailable):
        _run_scenario("full", require_news=True)
    assert _CLAUDE_CALLS[-1] == 0, "뉴스가 없으면 모델 비용이 나가기 전에 멈춘다"


def test_scenario_router_result_carries_head_flag(monkeypatch):
    """직접 작성 시나리오의 잡 결과에 news_unavailable · news_notice 가 실린다."""
    from backend.routers import macro as M
    from backend.models.macro import MacroAnalysisRequest
    store = _FakeStore()
    monkeypatch.setattr(M, "threading", types.SimpleNamespace(Thread=_SyncThread))
    monkeypatch.setattr(M, "_store", store)
    monkeypatch.setattr(M, "_job_set", lambda *a, **k: None)
    monkeypatch.setattr(M, "save_report", lambda *a, **k: 1)
    monkeypatch.setattr(M, "resolve_model_tier", lambda *a, **k: "basic")
    agents = [{"id": 1, "name": "이벤트 분석", "text": "x", "elapsed": 1.0, "ok": True,
               "news_unavailable": True},
              {"id": 9, "name": "최종 판정", "text": "{}", "elapsed": 1.0, "ok": True}]
    monkeypatch.setattr(M, "run_macro_agents", lambda **kw: agents)
    req = MacroAnalysisRequest(event="관세 인상", tickers=[], mode="fast")
    started = M.analyze_macro(req, _auth={"uid": "u1"}, market="US")
    result = store.done[started["job_id"]]["result"]
    assert result["news_unavailable"] is True and result["news_notice"] == P.NO_EVIDENCE_NOTICE


# ── AI PICK: 공용 결과는 근거 없이 만들지 않는다 (마지막 기회만 표시와 함께) ──

def _picks_env(monkeypatch):
    from backend.services import scenario_picks as SPK
    from backend.services.ai_analysis import NewsUnavailable
    seen: list[bool] = []

    def run_agents(*, require_news=False, **kw):
        seen.append(require_news)
        if require_news:
            raise NewsUnavailable("뉴스 검색 실패")
        return [{"id": 1, "name": "이벤트 분석", "text": "> 표시\n\n본문", "ok": True, "news_unavailable": True},
                {"id": 8, "name": "종목별 영향", "ok": True,
                 "text": '[{"ticker": "AAPL", "impact": "긍정", "reason": "r", "horizon": "단기(1개월)"}]'},
                {"id": 9, "name": "최종 판정", "ok": True,
                 "text": '{"cards": [{"title": "기본", "headline": "h", "summary": "s", "color": "info"}]}'}]

    monkeypatch.setattr(SPK, "_run_agents", run_agents)
    return SPK, seen


def test_pick_generation_refuses_without_news_before_calling_models(monkeypatch):
    SPK, seen = _picks_env(monkeypatch)
    with pytest.raises(SPK.PickGenerationError, match="뉴스"):
        SPK.generate_one("US", {"prompt": "관세"}, "full")
    assert seen == [True]


def test_pick_last_chance_is_made_and_marked(monkeypatch):
    SPK, seen = _picks_env(monkeypatch)
    value = SPK.generate_one("US", {"prompt": "관세"}, "full", require_news=False)
    assert seen == [False]
    assert value["result"]["news_unavailable"] is True
    assert value["result"]["news_notice"] == P.NO_EVIDENCE_NOTICE
