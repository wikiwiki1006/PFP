"""
backend/services/perplexity.py
──────────────────────────────
Perplexity sonar 호출을 한 곳으로 모은다.

이 함수는 리포 안에 **여섯 벌**이 있었다. 전부 같은 엔드포인트에 같은 모양의
본문을 보내는데, 하나가 고쳐져도 나머지는 그대로였다. 실제로 실패를 조용히
삼키는 결함을 `ai_analysis` 에서 고친 뒤 `report_writer` 에 둘, `daily_report`
에 하나가 같은 상태로 남아 있었고, 각각 따로 찾아 고쳐야 했다.

증상을 여러 벌 고치는 것으로는 끝나지 않는다 — 사본이 남아 있는 한 다음
변경에서 다시 갈린다. 호출부마다 다른 것(프롬프트·응답 길이·모델)만 인자로
받고 나머지는 여기서 한 번만 정한다.

## 실패 처리

실패하면 `""` 를 돌려주고 **이유를 로그에 남긴다.** 조용히 "" 를 돌려주면
뉴스로 쓴 리포트와 뉴스 없이 쓴 리포트가 겉보기에 같아진다 (§1.3).

호출자는 그 사실을 **프롬프트에도 적어야 한다.** 블록을 그냥 빼면 모델에게는
"없음" 이 아니라 아무 정보도 아니고, 그래서 사전지식으로 채운다.

그리고 **사용자에게도 보여야 한다** (2026-12-08). 예전에는 429 한 번이면 재시도 없이
"뉴스 없이 진행" 으로 넘어가, 근거 없는 리포트가 아무 표시 없이 나갔다 (7일 429 16건,
대부분 배치가 겹친 때). 지금은:

- **재시도는 답을 만들지 않은 요청만.** 429 는 최대 `MAX_RETRIES` 번, 500·502·503 은
  `MAX_5XX_RETRIES` 번, 연결 실패는 **요청을 보내기 전에 끊긴 것**(연결 거부·DNS·연결 타임아웃)만.
  `Retry-After` 를 존중한다. 다시 묻지 않는 것: 읽기 타임아웃 · 504 · 응답을 읽다 끊긴 연결
  (RemoteDisconnected 등) — 서버가 답을 이미 만들었을 수 있어(과금) 같은 값을 또 낼 수 있다.
- **시간 상한.** 재시도 대기(sleep) 합계는 `retry_budget` 초, 호출 한 번의 전체 시간(자리 기다림 ·
  요청 · 대기 전부)은 `_QUEUE_WAIT + timeout + retry_budget` 초를 넘지 않는다 — 재시도의 요청
  타임아웃을 남은 시간으로 줄인다. 잡이 취소되면(`should_cancel`) 자리 기다림·대기 중에도 곧 멈춘다.
- **동시성 상한** — 프로세스 전체에서 `MAX_CONCURRENCY` 개만 동시에 보낸다. 429 의 대부분이
  배치(리포트·브리핑·프리셋)가 같은 키로 겹친 때였다. 느린 호출(최적화 AI 뷰, timeout 120초)은
  따로 줄을 선다(`SLOW_CONCURRENCY`) — 뉴스 검색이 그 뒤에 묶이지 않게. 자리는 요청하는 동안만
  쥐고 재시도 대기 중에는 놓는다. **자리를 `_QUEUE_WAIT` 초 안에 못 받으면 자리 없이 보낸다** —
  이 상한은 429 를 줄이려는 조절이지 안전장치가 아니다. 닫으면 Perplexity 에 묻지도 않은 채
  "검색 실패" 가 되고, 브리핑은 그걸 실패로 읽어 유료 대체 경로(Claude 웹 검색)로 간다.
  열렸다는 사실은 경고 로그로 남긴다 (§2.3).
- **기록** — `tracking()` 블록 안의 검색은 성공·실패를 남긴다. 리포트·시나리오가 이걸로
  "근거 없이 만들어졌다" 를 본문과 결과 플래그에 적는다 (`evidence_missing`).
  빈 결과(뉴스 0건)는 실패가 아니다 (§2.3) — 성공으로 센다.
"""
from __future__ import annotations

import contextvars
import logging
import os
import random
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Iterator, Optional

import requests

logger = logging.getLogger(__name__)

# ── 재시도·동시성 ──────────────────────────────────────────────────────────────

# 첫 시도 뒤 다시 묻는 최대 횟수. 429(그리고 보내기 전에 끊긴 연결)는 MAX_RETRIES,
# 500·502·503 은 MAX_5XX_RETRIES — 서버 오류는 오래 붙잡힌 뒤 오기도 해 한 번만.
MAX_RETRIES = 2
MAX_5XX_RETRIES = 1
# 호출 한 번이 재시도로 **기다리는**(sleep) 합계 상한(초). 지금 호출자는 전부 잡·배치 스레드라
# 기본값을 쓴다. `REQUEST_PATH_RETRY_BUDGET` 는 사용자 요청을 붙잡는 경로에서 부를 때 넘길 값이다 —
# 2026-12-08 현재 그런 호출자는 없다.
DEFAULT_RETRY_BUDGET = 20.0
REQUEST_PATH_RETRY_BUDGET = 3.0
# Retry-After 가 없을 때의 지수 백오프 (2 → 4초 + 지터).
_BACKOFF_BASE = 2.0
_RATE_LIMIT_STATUS = 429
_RETRY_5XX = frozenset({500, 502, 503})
# 504 는 다시 묻지 않는다 — 게이트웨이가 오래 기다리다 끊은 것이라 뒤에서 답이 만들어졌을 수 있다.
_NO_RETRY_5XX = frozenset({504})
# 재시도 요청에 남은 시간이 이보다 짧으면 보내지 않는다 (답을 받을 수 없는 요청은 비용만 든다).
_MIN_ATTEMPT_SECONDS = 5.0


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "") or default))
    except ValueError:
        logger.warning("%s 값이 정수가 아니다 — 기본값 %d 를 쓴다", name, default)
        return default


# 프로세스 전체 동시 요청 상한 (모듈 docstring 참고). 느린 호출은 따로 센다.
MAX_CONCURRENCY = _env_int("PERPLEXITY_MAX_CONCURRENCY", 3)
SLOW_CONCURRENCY = _env_int("PERPLEXITY_SLOW_CONCURRENCY", 2)
# timeout 이 이보다 긴 호출이 '느린 호출' 이다 (최적화 AI 뷰 120초. 뉴스 수집은 30초).
_SLOW_TIMEOUT = 60
# 자리를 기다리는 상한(초). 넘으면 자리 없이 보낸다 (닫지 않는다 — 위 docstring).
_QUEUE_WAIT = 30.0
# 자리 기다림·재시도 대기를 이 간격으로 쪼개 취소를 본다.
_POLL = 1.0
_slots = threading.BoundedSemaphore(MAX_CONCURRENCY)
_slow_slots = threading.BoundedSemaphore(SLOW_CONCURRENCY)

# 테스트가 바꿔 끼운다 (실제로 자지 않게).
_sleep = time.sleep
_clock = time.monotonic


# ── 근거 수집 기록 ─────────────────────────────────────────────────────────────

# 사용자에게 보이는 한 줄. 시나리오는 결과 머리(`news_notice`)와 뉴스를 받는 에이전트 본문 머리에,
# 리포트는 자동 검사 경고 블록에(`report_writer`) 붙는다. 대체 경로(Claude 웹 검색 등)로 근거를
# 얻었으면 붙이지 않는다.
NO_EVIDENCE_NOTICE = "※ 최신 뉴스 검색에 실패해 이번 결과는 뉴스 근거 없이 작성되었습니다."


@dataclass
class SearchLog:
    """`tracking()` 블록 안에서 일어난 검색의 기록."""
    calls: int = 0
    empty: int = 0                                  # 성공했지만 본문이 빈 응답 (실패 아님)
    failures: list = field(default_factory=list)    # [{"label", "reason"}]
    should_cancel: Optional[Callable[[], bool]] = None

    @property
    def failed(self) -> bool:
        return bool(self.failures)


_LOGS: "contextvars.ContextVar[tuple]" = contextvars.ContextVar("perplexity_logs", default=())


@contextmanager
def tracking(should_cancel: Optional[Callable[[], bool]] = None) -> Iterator[SearchLog]:
    """이 블록(같은 스레드·컨텍스트) 안의 `search` 결과를 기록한다. 겹쳐 열면 바깥 기록에도 남는다.

    `should_cancel` 을 주면 블록 안의 검색이 자리 기다림·재시도 대기 중에 그것을 보고 멈춘다
    (잡 취소). 인자로 넘기지 않는 것은 수집 함수(`gather_*`)의 시그니처를 바꾸지 않기 위해서다 —
    대역이 많다. 스레드풀 안의 검색은 기록되지 않는다(컨텍스트가 넘어가지 않는다). 검색은 그 앞에서 한다.
    """
    log = SearchLog(should_cancel=should_cancel)
    token = _LOGS.set(_LOGS.get() + (log,))
    try:
        yield log
    finally:
        _LOGS.reset(token)


def _record(*, label: str, reason: Optional[str], empty: bool = False) -> None:
    for log in _LOGS.get():
        log.calls += 1
        if reason is not None:
            log.failures.append({"label": label, "reason": reason})
        elif empty:
            log.empty += 1


def _cancel_check(explicit: Optional[Callable[[], bool]]) -> Callable[[], bool]:
    """명시한 취소 함수 + 열린 `tracking()` 블록들의 취소 함수 중 하나라도 True 면 취소."""
    fns = [f for f in ([explicit] + [lg.should_cancel for lg in _LOGS.get()]) if f is not None]

    def cancelled() -> bool:
        for f in fns:
            try:
                if f():
                    return True
            except Exception:
                logger.warning("Perplexity 취소 확인 함수가 실패했다 — 취소로 보지 않는다", exc_info=True)
        return False
    return cancelled


def evidence_missing(log: Optional[SearchLog], *fallbacks: Optional[str]) -> bool:
    """근거 없이 만들어졌다고 **표시해야 하는가.**

    검색이 실패했고(빈 결과는 실패가 아니다) 대체 경로로 얻은 본문(`fallbacks`)도 없을 때만 True.
    """
    if log is None or not log.failed:
        return False
    return not any((f or "").strip() for f in fallbacks)

_ENDPOINT = "https://api.perplexity.ai/chat/completions"

# 뉴스 수집용 기본 모델. 예측용으로 `sonar-pro` 를 쓰는 호출부가 있어
# 모델은 인자로 받는다 (portfolio_optimizer 의 PERPLEXITY_MODEL).
DEFAULT_MODEL = "sonar"

# 뉴스·사실 수집은 매번 같은 답이 나오는 편이 낫다. 예측처럼 다른 값이
# 필요한 호출부는 인자로 올린다.
DEFAULT_TEMPERATURE = 0.0


def window_notice(window: str) -> str:
    """수집 **요청** 범위를 적는 문구.

    **이건 검증이 아니라 표시다.** 프롬프트가 "최근 48시간" 을 요구해도 응답이
    그 범위라는 보장은 없다 — 6개월 전 기사가 섞여도 우리는 모른다. 그래서
    "48시간 이내로 확인됨" 같은 말을 만들면 안 된다. 하지 않은 검증을 한 것처럼
    보이게 하는 것이 침묵보다 나쁘다.

    적는 사실은 둘이다: 무엇을 **요청했는가**, 그리고 **확인하지 않았다**.
    """
    return (f"(수집 요청 범위: 최근 {window}. 실제 기사 시점은 확인되지 않았습니다 — "
            f"기사 날짜를 말해야 한다면 본문에 적힌 날짜만 쓰고, 없으면 쓰지 마세요.)")


def _api_key() -> str:
    # 모듈 로드 시점에 읽어 두면 테스트나 키 교체 후 재로딩이 안 먹는다.
    return os.getenv("PERPLEXITY_API_KEY", "")


def _post(
    prompt: str,
    *,
    market: str,
    max_tokens: int,
    who: str,
    model: str,
    temperature: float,
    system: Optional[str],
    timeout: int,
    scope_by_market: bool,
    retry_budget: float = DEFAULT_RETRY_BUDGET,
    status: Optional[dict] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> Optional[dict]:
    """요청(재시도 포함). 성공하면 응답 JSON, 실패하면 None — 이유는 로그와 `status["reason"]` 에."""
    st = status if status is not None else {}
    key = _api_key()
    if not key:
        logger.warning("%sPerplexity 검색 건너뜀 — PERPLEXITY_API_KEY 미설정", who)
        st["reason"] = "no_key"
        return None

    body: dict = {
        "model": model,
        "messages": (
            ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": prompt}]
        ),
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if scope_by_market:
        from backend.services.news_sources import perplexity_extra
        body.update(perplexity_extra(market))

    return _post_with_retry(key, body, market=market, who=who, timeout=timeout,
                            retry_budget=retry_budget, st=st,
                            cancelled=_cancel_check(should_cancel))


def _retry_after_seconds(resp) -> Optional[float]:
    """`Retry-After` 헤더(초 또는 HTTP 날짜) → 초. 없거나 못 읽으면 None."""
    raw = (getattr(resp, "headers", None) or {}).get("Retry-After")
    if raw is None:
        return None
    raw = str(raw).strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        at = parsedate_to_datetime(raw)
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return max(0.0, (at - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        logger.warning("Perplexity Retry-After 헤더를 읽지 못했다 (%r) — 기본 백오프를 쓴다", raw[:60])
        return None


def _never_sent(e: BaseException) -> bool:
    """요청이 서버에 닿기 **전에** 끊긴 연결인가 (연결 거부·DNS·연결 타임아웃).

    `requests` 는 응답을 읽다 끊긴 연결(RemoteDisconnected·Connection aborted)도 ConnectionError
    로 올린다 — 그건 서버가 답을 만들었을 수 있어 다시 묻지 않는다.
    """
    if isinstance(e, requests.exceptions.ConnectTimeout):
        return True
    try:
        from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, NewConnectionError
    except ImportError:          # pragma: no cover — requests 가 urllib3 를 끌고 온다
        return False
    reason = e.args[0] if e.args else None
    if isinstance(reason, MaxRetryError):
        reason = reason.reason
    return isinstance(reason, (NewConnectionError, ConnectTimeoutError))


def _take_slot(sem, *, wait: float, cancelled: Callable[[], bool]) -> Optional[bool]:
    """자리를 `wait` 초까지 기다린다. True 받음 · False 못 받음(자리 없이 보낸다) · None 취소."""
    end = _clock() + max(0.0, wait)
    while True:
        if cancelled():
            return None
        if sem.acquire(blocking=False):
            return True
        left = end - _clock()
        if left <= 0:
            return False
        if sem.acquire(timeout=min(_POLL, left)):
            return True


def _sleep_unless_cancelled(seconds: float, cancelled: Callable[[], bool]) -> bool:
    """`seconds` 를 쪼개 자며 취소를 본다. 끝까지 잤으면 True, 취소면 False."""
    left = seconds
    while left > 0:
        if cancelled():
            return False
        step = min(_POLL, left)
        _sleep(step)
        left -= step
    return not cancelled()


def _post_with_retry(key: str, body: dict, *, market: str, who: str, timeout: int,
                     retry_budget: float, st: dict,
                     cancelled: Callable[[], bool] = lambda: False) -> Optional[dict]:
    sem = _slow_slots if timeout > _SLOW_TIMEOUT else _slots
    lane = "느린 호출" if sem is _slow_slots else "검색"
    # 전체 시간 상한 — 자리 기다림 + 요청 + 재시도 대기를 모두 포함한다 (모듈 docstring).
    deadline = _clock() + _QUEUE_WAIT + timeout + retry_budget
    waited = 0.0          # 재시도 대기(sleep) 합계 — retry_budget 과 비교한다
    attempt = 0
    retries = {"rate_limited": 0, "server_error": 0, "connection": 0}
    while True:
        attempt += 1
        st["attempts"] = attempt
        retry_after: Optional[float] = None

        # 자리는 요청하는 동안만 쥔다 (재시도 대기 중에는 놓는다).
        slot_wait = _QUEUE_WAIT if attempt == 1 else max(0.0, min(
            _QUEUE_WAIT, deadline - _clock() - _MIN_ATTEMPT_SECONDS))
        got = _take_slot(sem, wait=slot_wait, cancelled=cancelled)
        if got is None:
            logger.info("%sPerplexity 검색 취소 (market=%s) — 잡이 취소됐다", who, market)
            st["reason"] = "cancelled"
            return None
        if not got:
            # 열어 둔다 — 상한은 조절이지 안전장치가 아니다 (모듈 docstring). 열렸다는 사실은 남긴다.
            logger.warning("%sPerplexity %s 자리를 %.0f초 기다렸지만 동시 %d개가 안 끝났다 — "
                           "자리 없이 보낸다 (market=%s)", who, lane, slot_wait,
                           SLOW_CONCURRENCY if sem is _slow_slots else MAX_CONCURRENCY, market)
        req_timeout = min(float(timeout), max(_MIN_ATTEMPT_SECONDS, deadline - _clock()))
        try:
            resp = requests.post(
                _ENDPOINT,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=req_timeout,
            )
            code = getattr(resp, "status_code", 200)
            if code == _RATE_LIMIT_STATUS:
                reason, allowed = "rate_limited", MAX_RETRIES
                retry_after = _retry_after_seconds(resp)
                what = f"HTTP {code}"
            elif code in _RETRY_5XX or code in _NO_RETRY_5XX:
                reason = "server_error"
                allowed = MAX_5XX_RETRIES if code in _RETRY_5XX else 0
                retry_after = _retry_after_seconds(resp)
                what = f"HTTP {code}"
            else:
                # raise_for_status 를 쓴다. `if resp.ok:` 로 두고 else 를 안 쓰면
                # 4xx·5xx 가 아무 흔적 없이 "" 가 된다 — 실제로 그런 사본이 있었다.
                resp.raise_for_status()
                try:
                    data = resp.json()
                except ValueError:
                    # 200 인데 본문이 JSON 이 아니다 (requests 의 JSONDecodeError 는 ValueError 다).
                    # 다시 묻지 않는다 — 답은 이미 만들어졌다(과금).
                    logger.warning("%sPerplexity 응답 본문이 JSON 이 아니다 (market=%s) — 뉴스 없이 진행",
                                   who, market, exc_info=True)
                    st["reason"] = "bad_response"
                    return None
                if attempt > 1:
                    logger.info("%sPerplexity 검색이 %d번째 시도에 성공했다 (market=%s, 대기 %.1f초)",
                                who, attempt, market, waited)
                st.pop("reason", None)
                return data
        except requests.exceptions.ReadTimeout:
            # 다시 묻지 않는다 — 서버가 답을 만들었을 수 있다(과금). 모듈 docstring 참고.
            logger.warning("%sPerplexity 검색 실패 (market=%s) — %.0f초 응답 없음, 다시 묻지 않는다. "
                           "뉴스 없이 진행", who, market, req_timeout)
            st["reason"] = "timeout"
            return None
        except requests.exceptions.ConnectionError as e:
            if not _never_sent(e):
                # 응답을 읽다 끊겼다 — 서버가 답을 만들었을 수 있어 다시 묻지 않는다.
                logger.warning("%sPerplexity 검색 실패 (market=%s) — 응답 중 연결이 끊겼다 (%s), "
                               "다시 묻지 않는다. 뉴스 없이 진행", who, market, type(e).__name__)
                st["reason"] = "connection"
                return None
            reason, allowed = "connection", MAX_RETRIES
            what = f"연결 실패 ({type(e).__name__})"
        except Exception:
            logger.warning("%sPerplexity 검색 실패 (market=%s) — 뉴스 없이 진행",
                           who, market, exc_info=True)
            st["reason"] = "http_error"
            return None
        finally:
            if got:
                sem.release()
                got = False

        st["reason"] = reason
        if retries[reason] >= allowed:
            logger.warning("%sPerplexity 검색 실패 (market=%s) — %s, %d번 시도 뒤 포기. 뉴스 없이 진행",
                           who, market, what, attempt)
            return None
        wait = (retry_after if retry_after is not None
                else _BACKOFF_BASE * (2 ** retries[reason]) + random.uniform(0, 0.5))
        if waited + wait > retry_budget or _clock() + wait + _MIN_ATTEMPT_SECONDS > deadline:
            logger.warning("%sPerplexity 검색 실패 (market=%s) — %s, 다음 대기 %.1f초가 남은 대기 예산 "
                           "%.1f초 · 전체 시간 상한을 넘어 포기 (%d번 시도). 뉴스 없이 진행",
                           who, market, what, wait, max(0.0, retry_budget - waited), attempt)
            return None
        retries[reason] += 1
        logger.info("%sPerplexity %s — %.1f초 뒤 다시 묻는다 (%s %d/%d)",
                    who, what, wait, reason, retries[reason], allowed)
        if not _sleep_unless_cancelled(wait, cancelled):
            logger.info("%sPerplexity 재시도 대기 중 취소 (market=%s)", who, market)
            st["reason"] = "cancelled"
            return None
        waited += wait


def search(
    prompt: str,
    *,
    market: str = "US",
    max_tokens: int = 1500,
    label: str = "",
    model: str = DEFAULT_MODEL,
    temperature: float = DEFAULT_TEMPERATURE,
    system: Optional[str] = None,
    timeout: int = 30,
    scope_by_market: bool = True,
    normalize_krw: bool = True,
    sources: Optional[list] = None,
    retry_budget: float = DEFAULT_RETRY_BUDGET,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> str:
    """Perplexity 검색 결과 텍스트. 실패하면 `""` 이고, 이유는 로그에 남는다.

    `label` 은 로그에만 쓴다 — 어느 리포트의 뉴스가 빠졌는지 알아야
    나중에 그 리포트가 왜 얇은지 설명할 수 있다.

    `normalize_krw` 는 원화 금액의 영문 단위를 조·억·만으로 바꾼다 (아래 본문 참고).

    `scope_by_market` 은 검색 출처를 그 시장 쪽으로 좁힌다(한국이면 국내
    경제지). 프롬프트로 관점만 바꾸고 출처가 미국 매체뿐이면 한국 이야기가
    나오지 않는다. 끌 이유가 있는 호출부만 끈다.

    `sources` 에 빈 목록을 주면 응답이 준 출처를 채운다 — `response_sources` 참고. 본문의
    `[1]` 같은 인용 번호가 그 목록의 `n` 이다. 주소는 **응답에 있던 것만** 담는다.

    `retry_budget` 은 재시도로 기다리는(sleep) 합계 상한(초). 사용자 요청을 붙잡는 경로에서
    부르면 `REQUEST_PATH_RETRY_BUDGET` 를 넘긴다(지금은 그런 호출자가 없다). `should_cancel` 이
    True 가 되면 자리 기다림·재시도 대기를 멈추고 "" 를 준다 — 열린 `tracking(should_cancel=)`
    의 취소 함수도 같이 본다. 결과(성공·빈 결과·실패와 이유)는 열려 있는 `tracking()` 기록에 남는다.
    """
    who = f"[{label}] " if label else ""
    st: dict = {}
    data = _post(prompt, market=market, max_tokens=max_tokens, who=who, model=model,
                 temperature=temperature, system=system, timeout=timeout,
                 scope_by_market=scope_by_market, retry_budget=retry_budget, status=st,
                 should_cancel=should_cancel)
    if data is None:
        _record(label=label, reason=st.get("reason") or "unknown")
        return ""
    try:
        text = data["choices"][0]["message"]["content"]
        if not isinstance(text, str):
            raise TypeError(type(text).__name__)
    except Exception:
        logger.warning("%sPerplexity 응답 형식이 예상과 다르다 — 뉴스 없이 진행 (keys=%s)",
                       who, list(data)[:6] if isinstance(data, dict) else type(data).__name__)
        _record(label=label, reason="bad_response")
        return ""
    _record(label=label, reason=None, empty=not text.strip())
    # 영문 기사의 원화 금액("KRW 437.7 billion", "₩130.5bn")을 조·억·만으로 바꿔서
    # 넘긴다. 이 텍스트는 그대로 모델 입력이 되고, 모델은 bn 을 옮겨 적거나 billion 을
    # 억으로 잘못 옮겼다 — 조선 리포트의 KPI 표 ₩437.7bn / 본문 437.7억 (10배, ISSUES Q-22).
    # 결과를 쓰는 곳이 여럿이라(리포트·브리핑·매크로·최적화) 여기 한 곳에서 한다.
    if normalize_krw:
        from backend.services.report_writer import normalize_krw_amounts
        text = normalize_krw_amounts(text)
    if sources is not None:
        sources.extend(response_sources(data, who=who))
    return text


def response_sources(data: dict, *, who: str = "") -> list[dict]:
    """응답의 출처 목록 [{n, url, title, date}] — `n` 은 본문 인용 번호([1] = 1).

    Perplexity 는 `citations`(주소 목록, 본문 [n] 의 순서)와 `search_results`(제목·주소·날짜)를
    준다. 번호는 `citations` 순서를 따르고 제목·날짜는 같은 주소의 `search_results` 에서 붙인다.
    `citations` 가 없으면 `search_results` 순서로 번호를 매긴다. 형식이 이상하면 빈 목록 + 경고.
    """
    try:
        results = [r for r in (data.get("search_results") or []) if isinstance(r, dict)]
        by_url = {str(r.get("url") or ""): r for r in results}
        cites = [c for c in (data.get("citations") or []) if isinstance(c, str)]
        order = cites if cites else [str(r.get("url") or "") for r in results]
        out = []
        for i, url in enumerate(order, 1):
            if not url:
                continue
            r = by_url.get(url) or {}
            out.append({"n": i, "url": url, "title": str(r.get("title") or ""),
                        "date": str(r.get("date") or "")})
        return out
    except Exception:
        logger.warning("%sPerplexity 출처 목록을 읽지 못했다 — 출처 없이 진행", who, exc_info=True)
        return []
