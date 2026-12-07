"""
Perplexity 429 재시도 · 동시성 상한 · '근거 없이 생성됨' 표시 (2026-12-08).

예전에는 429 한 번이면 재시도 없이 "뉴스 없이 진행" 으로 넘어가, 근거 없는 리포트가 아무 표시
없이 나갔다 (7일 429 16건). 바깥 호출은 하지 않는다 — `requests.post` 를 대역으로 바꾼다.
"""
from __future__ import annotations

import threading
from unittest import mock

import pytest
import requests

from backend.services import perplexity as P


class _Resp:
    def __init__(self, code: int = 200, body: dict | None = None, headers: dict | None = None):
        self.status_code = code
        self._body = body if body is not None else {"choices": [{"message": {"content": "news"}}]}
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code}")

    def json(self):
        return self._body


def _ok(text: str = "news") -> _Resp:
    return _Resp(200, {"choices": [{"message": {"content": text}}]})


@pytest.fixture
def post(monkeypatch):
    """`requests.post` 대역. `post.replies` 에 차례로 돌려줄 응답(또는 예외)을 넣는다."""
    monkeypatch.setenv("PERPLEXITY_API_KEY", "test-key")
    sleeps: list[float] = []
    monkeypatch.setattr(P, "_sleep", sleeps.append)
    calls: list[dict] = []
    replies: list = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "timeout": timeout})
        r = replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    monkeypatch.setattr(P.requests, "post", fake_post)
    fake_post.calls, fake_post.replies, fake_post.sleeps = calls, replies, sleeps
    return fake_post


# ── 재시도 ────────────────────────────────────────────────────────────────────

def test_429_then_success_retries_and_honours_retry_after(post):
    post.replies += [_Resp(429, headers={"Retry-After": "3"}), _ok("found it")]
    with P.tracking() as log:
        assert P.search("q", market="US", normalize_krw=False) == "found it"
    assert len(post.calls) == 2
    assert post.sleeps == [3.0], "Retry-After 를 그대로 기다린다"
    assert not log.failed and log.calls == 1
    assert not P.evidence_missing(log)


def test_5xx_and_connection_errors_are_retried_with_backoff(post):
    post.replies += [_Resp(503), requests.exceptions.ConnectionError("reset"), _ok()]
    assert P.search("q", normalize_krw=False) == "news"
    assert len(post.calls) == 3
    assert len(post.sleeps) == 2 and 2.0 <= post.sleeps[0] <= 2.5 and 4.0 <= post.sleeps[1] <= 4.5


def test_retries_exhausted_records_failure(post):
    post.replies += [_Resp(429)] * (P.MAX_RETRIES + 1)
    with P.tracking() as log:
        assert P.search("q", label="equity:AAPL", normalize_krw=False) == ""
    assert len(post.calls) == P.MAX_RETRIES + 1
    assert log.failures == [{"label": "equity:AAPL", "reason": "rate_limited"}]
    assert P.evidence_missing(log)


def test_retry_after_beyond_budget_gives_up_without_waiting(post):
    post.replies += [_Resp(429, headers={"Retry-After": "120"})]
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False, retry_budget=P.REQUEST_PATH_RETRY_BUDGET) == ""
    assert len(post.calls) == 1 and post.sleeps == []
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


def test_missing_key_is_a_failure(monkeypatch):
    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    with P.tracking() as log:
        assert P.search("q") == ""
    assert log.failures[0]["reason"] == "no_key"


# ── 동시성 상한 ──────────────────────────────────────────────────────────────

def test_concurrency_cap_fails_closed_when_no_slot(post, monkeypatch):
    sem = threading.BoundedSemaphore(1)
    sem.acquire()                              # 자리 하나가 이미 쓰이고 있다
    monkeypatch.setattr(P, "_slots", sem)
    monkeypatch.setattr(P, "_QUEUE_WAIT", 0.01)
    with P.tracking() as log:
        assert P.search("q", normalize_krw=False) == ""
    assert post.calls == [], "자리를 못 받으면 보내지 않는다"
    assert log.failures[0]["reason"] == "busy"
    sem.release()


def test_slot_is_released_after_failure(post, monkeypatch):
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(P, "_slots", sem)
    post.replies += [_Resp(401), _ok()]
    assert P.search("q", normalize_krw=False) == ""
    assert P.search("q", normalize_krw=False) == "news", "실패한 호출이 자리를 돌려줬다"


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


# ── 시나리오 (직접 작성 · AI PICK 공통 경로) ─────────────────────────────────

def _run_scenario(mode: str = "standard"):
    from backend.services import ai_analysis as A

    def fake_call(prompt, model, max_tokens, perplexity_ctx="", should_cancel=None):
        return "분석 본문"

    with mock.patch.object(A, "gather_yfinance_market_data", return_value="시장 지표"), \
         mock.patch.object(A, "call_claude", side_effect=fake_call):
        return A.run_macro_agents("관세 인상", ["AAPL"], model_key="haiku", mode=mode, market="US")


def test_scenario_marks_news_agents_when_search_failed(post):
    post.replies += [_Resp(503)] * (P.MAX_RETRIES + 1)
    out = {a["id"]: a for a in _run_scenario("standard")}
    for news_agent in (1, 3):
        assert out[news_agent]["text"].startswith(f"> {P.NO_EVIDENCE_NOTICE}")
        assert out[news_agent]["news_unavailable"] is True
        assert out[news_agent]["ok"]
    for other in (6, 8, 9):
        assert out[other]["text"] == "분석 본문", "JSON 을 표로 그리는 8·9 와 뉴스 없는 에이전트는 그대로"
        assert "news_unavailable" not in out[other]


def test_scenario_with_news_or_empty_result_is_not_marked(post):
    post.replies += [_ok("Tariff headlines")]
    assert all("news_unavailable" not in a and a["text"] == "분석 본문" for a in _run_scenario("fast"))
    post.replies += [_ok("")]
    assert all("news_unavailable" not in a for a in _run_scenario("fast"))
