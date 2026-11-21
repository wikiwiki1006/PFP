"""
비로그인 AI 최적화는 **IP 단위로** 제한된다 — `POST /api/optimizer/ai-optimize-job`.

이 엔드포인트는 `optional_user` 라 로그인 없이도 잡을 띄울 수 있고, 그 잡은
Perplexity 와 Anthropic 을 부른다. 계정이 없으니 비용을 셀 열쇠가 IP 뿐이다
(ISSUES S-2). 로그인 사용자는 여기 걸리지 않는다.

재는 것은 라우터의 **판정과 응답**이다. 저장소(`rate_limit_repo.check_and_record`)
는 대역으로 갈아끼운다 — 실DB 가 있어야 도는 COUNT/INSERT 트랜잭션은 이 파일의
대상이 아니고, 라우터가 저장소에 **무엇을 넘기고 결과를 어떻게 번역하는가**가
대상이다. 잡 실행(스레드)도 막는다 — 안 막으면 `run_ai_optimization` 이 진짜로
돌면서 바깥으로 나간다.

## 상태 코드는 HTTP 를 지나야 보인다

`test_job_ownership.py` 와 같은 이유로 라우터만 얹은 미니 앱을 세운다.
`backend.main.app` 은 startup(DB 풀·스케줄러)이 돈다.

## 닫힘을 잰다

저장소가 예외를 올리면 **503 이지 통과가 아니다** (§1.3(c)). DB 가 흔들리는
동안 비로그인을 통과시키면 그 시간은 한도가 없는 시간이고, 신호는 청구서뿐이다.
그래서 예외 경로에서는 상태 코드와 함께 **잡이 생기지 않았는지**와 **로그가
남았는지**를 본다.
"""
from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import DBBusy, rate_limit_repo
from backend.routers import optimizer as opt
from backend.services.auth import optional_user
from backend.services.markets import market_param

UID = "signed-in-uid"
_BODY = {"tickers": ["AAA", "BBB", "CCC"], "period": "1y"}
_PATH = "/api/optimizer/ai-optimize-job"


class _NoThread:
    """`threading.Thread` 의 자리 — 잡 본문을 **실행하지 않는다.**

    `start()` 가 아무것도 하지 않으므로 `run_ai_optimization` 은 불리지 않고
    바깥(yfinance·Perplexity·Anthropic)으로 나가는 길이 없다. 재는 것은 잡이
    만들어졌는가까지다.
    """

    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass


@pytest.fixture
def store(monkeypatch):
    """잡 저장소를 메모리로 고정한다 (`test_job_ownership.py` 와 같은 방식)."""
    monkeypatch.setattr(opt._store, "_jobs", {}, raising=False)
    monkeypatch.setattr(opt._store, "_events", {}, raising=False)
    monkeypatch.setattr("backend.services.job_store._db", lambda: None)
    monkeypatch.setattr(opt.threading, "Thread", _NoThread)
    return opt._store


@pytest.fixture
def limiter(monkeypatch):
    """`check_and_record` 의 대역. 받은 인자를 기록하고 정해 둔 결과를 돌려준다.

    `outcome` 이 예외 인스턴스면 던진다 — 저장소가 실제로 그렇게 올린다
    (DBBusy · RuntimeError).
    """
    class _Limiter:
        calls: list[tuple] = []
        outcome = (True, 0)

        def __call__(self, bucket, ip, per_ip_limit, global_limit, window_seconds):
            self.calls.append((bucket, ip, per_ip_limit, global_limit, window_seconds))
            if isinstance(self.outcome, BaseException):
                raise self.outcome
            return self.outcome

    fake = _Limiter()
    # 라우터는 `rate_limit_repo.check_and_record` 를 모듈 속성으로 부른다 —
    # 함수 이름을 직접 import 했다면 여기 패치가 닿지 않았을 것이다.
    monkeypatch.setattr(rate_limit_repo, "check_and_record", fake)
    return fake


@pytest.fixture
def client(store, limiter):
    """optimizer 라우터만 얹은 앱. 인증은 테스트가 갈아끼운다."""
    app = FastAPI()
    app.include_router(opt.router)
    app.dependency_overrides[market_param] = lambda: "US"

    def as_user(uid):
        if uid is None:
            app.dependency_overrides[optional_user] = lambda: None
        else:
            app.dependency_overrides[optional_user] = lambda: {"uid": uid}

    c = TestClient(app, raise_server_exceptions=False)
    c.as_user = as_user
    as_user(None)
    return c


def _job_count(store) -> int:
    # `set()` 은 잡을 담기 전에 취소 이벤트부터 만든다. 둘 다 세어야 '만들다 만'
    # 흔적도 잡힌다.
    return len(store._jobs) + len(store._events)


# ── 한도 안 ───────────────────────────────────────────────────────────────────

def test_anonymous_under_the_limit_starts_a_job(client, store, limiter):
    """대조군 — 한도 안의 비로그인은 그대로 통과해 잡이 생긴다.

    이게 없으면 아래 거절 검사들은 "비로그인을 전부 막는" 구현으로도 통과한다.
    그건 S-2 가 요구한 "비로그인 최적화는 유지" 를 어긴 것이다.
    """
    r = client.post(_PATH, json=_BODY)

    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert store._jobs[job_id]["_owner"] is None, "비로그인 잡은 소유자가 없어야 한다"
    assert len(limiter.calls) == 1, "한 요청에 한 칸만 소비한다"


def test_the_limiter_receives_the_designed_limits(client, limiter):
    """저장소에 넘기는 한도 — IP 당 3회, 전체 60회, 60분 창.

    숫자는 라우터 상수에 있고 저장소는 받은 대로 센다. 상수를 바꾸면 여기도
    같이 바뀌어야 한다 — 그게 이 검사의 목적이다: 한도가 **실수로** 바뀌는
    것을 막는다.
    """
    client.post(_PATH, json=_BODY)

    bucket, _ip, per_ip, global_, window = limiter.calls[0]
    assert bucket == "optimizer_ai"
    assert (per_ip, global_, window) == (3, 60, 3600)


# ── 한도 초과 ─────────────────────────────────────────────────────────────────

def test_anonymous_over_the_limit_gets_429_with_retry_after(client, store, limiter):
    """넘으면 429 다. 본문은 로그인을 권하고, Retry-After 는 저장소가 준 초다."""
    limiter.outcome = (False, 1234)
    before = _job_count(store)

    r = client.post(_PATH, json=_BODY)

    assert r.status_code == 429, r.text
    assert r.headers.get("retry-after") == "1234", (
        f"Retry-After header missing or wrong: {dict(r.headers)}"
    )
    detail = r.json()["detail"]
    assert "로그인" in detail, f"detail 이 로그인을 권하지 않는다: {detail}"
    assert _job_count(store) == before, (
        "a rejected request created a job -- the UI will poll an optimization "
        "that never runs, so the rejection never reaches the user."
    )


def test_retry_after_is_never_zero(client, limiter):
    """저장소가 0 이나 음수를 줘도 Retry-After 는 최소 1 이다.

    0 은 "지금 다시 해도 된다" 라 화면이 즉시 재시도해 다시 429 를 받는다.
    """
    limiter.outcome = (False, 0)

    r = client.post(_PATH, json=_BODY)

    assert r.status_code == 429
    assert int(r.headers["retry-after"]) >= 1


def test_429_detail_carries_the_limit_and_the_wait(client, limiter, monkeypatch):
    """본문의 숫자는 라우터 상수와 저장소가 준 대기 시간에서 나온다.

    화면(Optimizer.tsx)은 `detail` 을 그대로 그리고 `Retry-After` 헤더는 읽지
    않는다 — 사용자가 얼마나 기다려야 하는지는 **문장에** 있어야 한다. 그리고
    "3번" 을 문장에 박아 두면 상수를 바꿀 때 같이 안 바뀌므로 상수에서 읽는다.
    """
    limiter.outcome = (False, 1234)          # 20분 34초 → 올림해 21분
    # 상수를 기본값(3)과 다른 값으로 바꿔 본다 — 3 그대로면 문장에 '3회' 를 박아
    # 둔 구현도 통과해 이 검사가 아무것도 못 잡는다.
    monkeypatch.setattr(opt, "_ANON_PER_IP_LIMIT", 7)

    r = client.post(_PATH, json=_BODY)

    detail = r.json()["detail"]
    assert "7회" in detail and "3회" not in detail, detail
    assert "21분" in detail, detail


# ── 확인 불가 → 닫힘 ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("exc, why", [
    (RuntimeError("DB 미연결 — 비로그인 레이트 리밋을 확인할 수 없다"), "DB 미연결"),
    (DBBusy("요청이 몰려 지금 처리할 수 없습니다."), "락 대기 초과"),
])
def test_limiter_failure_is_503_not_pass_through(client, store, limiter, caplog, exc, why):
    """저장소가 예외를 올리면 503 이다 — 통과가 아니다 (§1.3(c)).

    통과시키면 DB 가 흔들리는 동안 한도가 없다. 잡이 생기지 않았는지, 그리고
    실패가 로그에 남았는지까지 본다 — 조용히 닫히면 아무도 원인을 못 찾는다.
    """
    limiter.outcome = exc
    before = _job_count(store)

    with caplog.at_level(logging.ERROR, logger=opt.logger.name):
        r = client.post(_PATH, json=_BODY)

    assert r.status_code == 503, f"{why}: got {r.status_code} -- body={r.text[:200]}"
    assert _job_count(store) == before, f"{why}: a job was created for a rejected request"
    assert "미연결" not in r.text and "락" not in r.text, (
        "내부 예외 문자열이 응답에 실렸다 — 원인은 로그로만 남긴다 (_errors.py)"
    )
    assert any(rec.levelno >= logging.ERROR for rec in caplog.records), (
        f"{why}: the limiter failed but nothing was logged at ERROR -- "
        "the only signal would be the bill. (§1.3)"
    )


# ── 로그인 사용자는 걸리지 않는다 ─────────────────────────────────────────────

def test_signed_in_user_never_touches_the_limiter(client, store, limiter):
    """로그인 사용자는 저장소를 **부르지도 않는다.**

    "부르되 무시한다" 와 구별해야 한다 — 그 구현은 DB 가 흔들릴 때 로그인
    사용자까지 503 을 받는다. 저장소가 터지게 해 두고 200 을 확인한다.
    """
    limiter.outcome = RuntimeError("로그인 사용자가 여기 오면 안 된다")
    client.as_user(UID)

    r = client.post(_PATH, json=_BODY)

    assert r.status_code == 200, r.text
    assert limiter.calls == [], "로그인 사용자 요청이 레이트 리미터를 불렀다"
    assert store._jobs[r.json()["job_id"]]["_owner"] == UID


# ── 호출자 IP ─────────────────────────────────────────────────────────────────

def test_x_forwarded_for_first_hop_is_the_client(client, limiter):
    """`X-Forwarded-For` 가 있으면 **첫 값**이 호출자다.

    Firebase Hosting → Cloud Run 에서는 `request.client.host` 가 프록시 주소라
    모든 사용자가 하나로 묶인다 — 그러면 첫 세 명 뒤로 전 세계가 429 다.
    뒤쪽 값은 프록시가 덧붙인 홉이므로 쓰지 않는다.
    """
    client.post(_PATH, json=_BODY,
                headers={"X-Forwarded-For": " 203.0.113.7 , 10.0.0.1, 10.0.0.2"})

    assert limiter.calls[0][1] == "203.0.113.7"


def test_client_ip_is_normalized(client, limiter):
    """공백을 벗기고 소문자로 — IPv6 의 대소문자가 서로 다른 열쇠가 되면 한도가 둘이 된다."""
    client.post(_PATH, json=_BODY, headers={"X-Forwarded-For": "2001:DB8::ABCD"})

    assert limiter.calls[0][1] == "2001:db8::abcd"


def test_without_the_header_the_socket_peer_is_used(client, limiter):
    """헤더가 없으면 직접 연결이고 `request.client.host` 가 맞다. (TestClient 는 'testclient'.)"""
    client.post(_PATH, json=_BODY)

    assert limiter.calls[0][1] == "testclient"


# ── 400 은 한 칸을 쓰지 않는다 ────────────────────────────────────────────────

def test_invalid_request_does_not_consume_a_slot(client, limiter):
    """티커가 없어 400 으로 끝나는 요청은 한도를 소비하지 않는다.

    입력 검증이 한도보다 먼저다 — 안 그러면 빈 요청 세 번으로 자기 한도를
    다 쓰고, 정작 제대로 넣은 네 번째가 429 를 받는다.
    """
    r = client.post(_PATH, json={"tickers": []})

    assert r.status_code == 400
    assert limiter.calls == []


# ── 저장소 자체의 닫힘 ────────────────────────────────────────────────────────

def test_repo_refuses_without_a_database(monkeypatch):
    """DB 가 없으면 저장소는 `(True, 0)` 이 아니라 **예외**다.

    `is_available()` 이 False 일 때 조용히 허용하면 라우터의 503 경로는 영원히
    안 돈다 — 풀이 안 떴을 때가 바로 한도가 필요한 순간인데도.
    """
    monkeypatch.setattr(rate_limit_repo, "is_available", lambda: False)

    with pytest.raises(RuntimeError):
        rate_limit_repo.check_and_record("optimizer_ai", "203.0.113.7", 3, 60, 3600)


def test_repo_refuses_an_empty_key(monkeypatch):
    """빈 bucket/ip 는 거절한다 — 빈 열쇠로 세면 모두가 한 버킷이거나 아무도 안 센다."""
    monkeypatch.setattr(rate_limit_repo, "is_available", lambda: True)

    with pytest.raises(ValueError):
        rate_limit_repo.check_and_record("", "203.0.113.7", 3, 60, 3600)
    with pytest.raises(ValueError):
        rate_limit_repo.check_and_record("optimizer_ai", "", 3, 60, 3600)


# ── 관리자 스위치 ──────────────────────────────────────────────────────────────

@pytest.fixture
def ai_switch(monkeypatch):
    """`ai_enabled_for` 의 대역 — 라우터가 import 한 이름을 바꾼다."""
    state = {"enabled": True, "calls": []}

    def fake(user):
        state["calls"].append(user)
        return state["enabled"]

    monkeypatch.setattr(opt, "ai_enabled_for", fake)
    return state


@pytest.mark.parametrize("uid", [None, UID])
def test_ai_switch_off_closes_the_route_for_everyone_but_admins(client, store, limiter, ai_switch, uid):
    """관리자가 ai_enabled 를 내리면 비로그인도 로그인 사용자도 503 이다.

    예전에는 이 경로가 `optional_user` 라 `ai_feature_user` 를 못 쓰고 스위치를
    지나쳤다 — 비용을 멈추려고 스위치를 내려도 최적화는 계속 돌았다.
    잡은 생기지 않고, 비로그인 한도 칸도 소비되지 않는다.
    """
    ai_switch["enabled"] = False
    client.as_user(uid)

    r = client.post(_PATH, json=_BODY)

    assert r.status_code == 503, r.text
    assert "중지" in r.json()["detail"]
    assert _job_count(store) == 0
    assert limiter.calls == [], "limiter consumed a slot for a request the switch refused"


def test_ai_switch_on_lets_the_request_through(client, store, limiter, ai_switch):
    """대조군 — 스위치가 켜져 있으면 예전처럼 지나간다 (한도 검사도 그대로)."""
    ai_switch["enabled"] = True

    r = client.post(_PATH, json=_BODY)

    assert r.status_code == 200, r.text
    assert ai_switch["calls"] == [None]
    assert len(limiter.calls) == 1
