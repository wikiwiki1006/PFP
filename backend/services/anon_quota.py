"""
services/anon_quota.py
──────────────────────
비로그인 **시세 경로**의 IP 레이트 리밋 (ISSUES D-3, 운영자 결정 2026-11-23).

대상: `/api/signals/regime` `/technical-chart` `/pairs-auto` `/signal-score`
`/api/ticker/{t}/detail` `/api/portfolio/ticker-exists`. 전부 로그인 없이 **임의 티커**를
받아 공급원(미국 FMP · 한국 yfinance)을 부른다. 미국은 FMP 키 하나의 분당 300회를
모든 사용자가 나눠 쓰므로, 한 사람이 없는 티커를 바꿔 가며 부르면 다른 사용자의
시세가 429 로 밀린다. 로그인 사용자는 제한하지 않는다.

한도: IP 당 분당 30 · 시간당 300, 비로그인 전체 분당 300 · 시간당 3000.
기록은 `anon_rate_limit` 테이블(`rate_limit_repo.check_and_record_windows`) —
Cloud Run 인스턴스 수와 무관한 한 한도다.

## 확인이 안 되면 **연다** (AI 경로와 반대)

CLAUDE.md §2.2 는 안전장치는 실패 시 닫으라고 한다. 비용이 나가는 AI 경로
(`/api/optimizer/ai-optimize-job`)는 그대로 닫는다 (503). 여기는 연다. 이유:

- 이 경로들은 공개 시세를 읽기만 한다. DB 가 흔들리는 동안 닫으면 비로그인 방문자의
  차트·국면·페어 화면이 **전부** 503 이 된다 — 남용 억제 장치가 가용성 장애가 된다.
- 열려도 상한이 없지는 않다. ① 프로세스 안 대체 한도(`_LocalLimiter`, 같은 IP 한도)가
  인스턴스마다 걸리고, ② `services/fmp.py` 의 속도 조절(초당 5 · 분당 200/프로세스)이
  공급원 쪽 상한을 지킨다. 잃는 것은 "인스턴스를 넘는 정확한 한도" 뿐이다.
- 열렸다는 사실은 로그에 남는다 (분당 한 번 — 매 요청 찍으면 장애 중 로그가 묻힌다).

## IP

`routers/optimizer._client_ip` 를 그대로 쓴다 (`X-Forwarded-For` 첫 값). 첫 값은
호출자가 위조할 수 있다 — ISSUES O-2 가 한곳에서 고친다. 전체 한도가 위조의 상한이다.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from typing import Optional

from fastapi import Depends, HTTPException, Request

from backend.services.auth import optional_user

logger = logging.getLogger(__name__)

BUCKET = "quote"
PER_IP_PER_MIN = 30
PER_IP_PER_HOUR = 300
GLOBAL_PER_MIN = 300
GLOBAL_PER_HOUR = 3000
LIMITS = [(60, PER_IP_PER_MIN, GLOBAL_PER_MIN), (3600, PER_IP_PER_HOUR, GLOBAL_PER_HOUR)]

_OPEN_LOG_INTERVAL = 60.0
_last_open_log = -math.inf
_open_log_gate = threading.Lock()


class _LocalLimiter:
    """DB 확인이 안 될 때의 프로세스 안 대체 한도 — IP 당 같은 창·같은 한도.

    인스턴스마다 따로 세므로 정확한 한도가 아니다. "DB 가 죽은 동안 무제한" 만 막는다.
    """

    def __init__(self, limits: "list[tuple[int, int, int]]", max_ips: int = 10000):
        self._limits = [(w, per_ip) for w, per_ip, _ in limits]
        self._widest = max(w for w, _ in self._limits)
        self._hits: "dict[str, deque[float]]" = {}
        self._lock = threading.Lock()
        self._max_ips = max_ips

    def check(self, ip: str, now: Optional[float] = None) -> tuple[bool, int]:
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.setdefault(ip, deque())
            while q and now - q[0] >= self._widest:
                q.popleft()
            for w, per_ip in self._limits:
                inside = [t for t in q if now - t < w]
                if len(inside) >= per_ip:
                    oldest = inside[len(inside) - per_ip]
                    return False, max(1, math.floor(w - (now - oldest)) + 1)
            q.append(now)
            if len(self._hits) > self._max_ips:        # 메모리 상한 — 먼저 들어온 IP 부터 버린다
                for k in list(self._hits)[: len(self._hits) - self._max_ips]:
                    if k != ip:
                        self._hits.pop(k, None)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_local = _LocalLimiter(LIMITS)


def limited_detail(wait_sec: int) -> str:
    """429 본문. 화면은 `detail` 을 그대로 그린다 — 기다릴 시간을 문장에 넣는다.

    IP 한도와 전체 한도를 구분하지 않는다 (전체 한도에 걸린 사람에게 "당신이 30번
    썼다" 는 거짓이다). 숫자는 상수에서 읽는다.
    """
    wait = max(1, int(wait_sec))
    when = f"약 {wait}초" if wait < 90 else f"약 {math.ceil(wait / 60)}분"
    return (
        f"로그인하지 않은 상태의 시세 조회가 한도에 닿았습니다 "
        f"(IP 당 분당 {PER_IP_PER_MIN}회 · 시간당 {PER_IP_PER_HOUR}회). "
        f"로그인하면 이 제한을 받지 않습니다. {when} 뒤에 다시 시도해 주세요."
    )


def _log_open(ip: str, e: BaseException) -> None:
    global _last_open_log
    now = time.monotonic()
    with _open_log_gate:
        if now - _last_open_log < _OPEN_LOG_INTERVAL:
            return
        _last_open_log = now
    logger.warning(
        "비로그인 시세 레이트 리밋을 DB 로 확인하지 못했다 — 프로세스 안 한도로만 거른다 "
        "(인스턴스 단위, 분당 한 번만 남긴다) ip=%s: %s: %s", ip, type(e).__name__, e)


def check(ip: str) -> tuple[bool, int]:
    """(통과, 재시도까지 초). DB 확인이 안 되면 프로세스 안 한도로 판정한다 (모듈 docstring)."""
    from backend.db import rate_limit_repo
    try:
        return rate_limit_repo.check_and_record_windows(BUCKET, ip, LIMITS)
    except Exception as e:      # noqa: BLE001 — 열어 두는 이유는 모듈 docstring
        _log_open(ip, e)
        return _local.check(ip)


def anon_quote_limit(request: Request,
                     user: Optional[dict] = Depends(optional_user)) -> Optional[dict]:
    """FastAPI 의존성. 로그인 사용자는 그대로 통과(사용자 dict 를 돌려준다),
    비로그인은 IP 한도를 한 칸 쓰고 None — 넘으면 429 + Retry-After.

    동기 `def` 다 — DB 를 부른다 (CLAUDE.md §2.8).
    """
    if user is not None:
        return user
    from backend.routers.optimizer import _client_ip      # 한 구현 (ISSUES O-2 가 고친다)
    ip = _client_ip(request)
    allowed, wait = check(ip)
    if not allowed:
        wait = max(1, int(math.ceil(wait)))
        logger.info("비로그인 시세 한도 초과 (ip=%s, path=%s, retry_after=%ss)",
                    ip, request.url.path, wait)
        raise HTTPException(status_code=429, detail=limited_detail(wait),
                            headers={"Retry-After": str(wait)})
    return None
