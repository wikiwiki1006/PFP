"""
routers/optimizer.py
─────────────────────
포트폴리오 최적화 + 몬테카를로 시뮬레이션 API
"""
from __future__ import annotations

import logging
import math
import re
import threading
import uuid
from typing import Optional

from backend.db import rate_limit_repo
from backend.routers._errors import hidden_http_error, log_hidden, user_sentence
from backend.services.auth import AI_DISABLED_DETAIL, ai_enabled_for, optional_user
from backend.services.job_store import JobStore, ANONYMOUS, Owner
from fastapi import Depends, APIRouter, HTTPException, Request

from backend.services.markets import market_param
from pydantic import BaseModel

from backend.services.portfolio_optimizer import run_ai_optimization

router = APIRouter(prefix="/api/optimizer", tags=["optimizer"])

# 이 모듈에는 로거가 없었다 — 최적화 실패는 `detail` 로 응답에만 실리고 로그에는
# 남지 않았다 (§1.3: 로거가 없으면 먼저 만든다).
logger = logging.getLogger(__name__)

_OPTIMIZE_FAILED = "최적화 중 서버 오류가 났습니다. 잠시 후 다시 시도해 주세요."

# run_ai_optimization 이 **사용자용 문장**으로 올리는 ValueError
# (backend/services/portfolio_optimizer.py). `except ValueError` 는 numpy·pandas·
# pypfopt 의 ValueError 도 같이 잡으므로 타입만으로는 사용자 문장인지 알 수 없다.
_OPTIMIZE_USER_REASONS = (
    re.compile(r"가격 데이터 조회 실패 — 종목 티커를 확인해주세요\."),
    # `portfolio_optimizer._insufficient_data_sentence` — 종목을 이름으로 적은 문장.
    # 예전 문장은 `(유효: ['AAPL'])` 로 파이썬 리스트를 내보냈다 (ISSUES Q-25).
    re.compile(r"최적화하려면 시세가 \d+거래일 이상 있는 종목이 2개 이상 필요합니다\."),
)


def _optimize_failure(e: Exception, what: str) -> tuple[int, str]:
    """실패를 (상태 코드, 사용자에게 보낼 문장) 으로. 사용자 문장이 아니면 로그로만 남긴다."""
    reason = user_sentence(e, _OPTIMIZE_USER_REASONS) if isinstance(e, ValueError) else None
    if reason is not None:
        return 400, reason
    log_hidden(logger, what, e)
    return 500, _OPTIMIZE_FAILED

# ── AI-Optimize 잡 스토어 (in-process, 재시작 시 초기화) ─────────────────────
# 잡 상태는 DB 에 둔다 — Cloud Run 은 인스턴스를 여러 개 띄우고 세션 고정이 없어서,
# 메모리에 두면 폴링이 다른 인스턴스로 갈 때 잡을 찾지 못한다.
_store = JobStore(kind="optimizer", max_jobs=50)


def _job_owner(auth: Optional[dict]) -> Owner:
    """조회·취소에 넘길 소유자 값.

    **이 엔드포인트는 `optional_user` 다.** 비로그인에 `None` 을 넘기면
    job_store 가 그것을 "소유자 검사를 하지 마" 로 읽어 남의 잡까지 보여
    준다. 한 값이 두 뜻을 갖고 있었고, 익명 호출자가 그 틈으로 들어갔다.

    잡 **생성** 쪽은 계속 `None` 이다 (아래 `_owner`). 거기서는 "이 잡에
    소유자가 없다" 라는 뜻이고, 그건 비로그인 최적화 잡의 실제 상태다.
    읽는 쪽의 `None`(검사 생략)과 뜻이 다르므로 같이 두지 않는다.
    """
    return auth["uid"] if auth else ANONYMOUS


# ── 비로그인 레이트 리밋 ───────────────────────────────────────────────────────
#
# 이 엔드포인트는 `optional_user` 다 — 비로그인도 잡을 띄울 수 있고, 그 잡은
# Perplexity 와 Anthropic 을 부른다. 계정이 없으니 비용을 셀 열쇠가 IP 뿐이다.
# 로그인 사용자는 여기 걸리지 않는다 (계정 단위 할당량은 별도).
#
# 두 겹이다. IP 당 한도는 한 사람의 반복을 막고, 전체 한도는 IP 를 바꿔 가며
# 들어오는 분산 남용의 **비용 상한**이다 — IP 한도만 있으면 상한이 없다.
# 기록은 DB(`anon_rate_limit`)라 Cloud Run 인스턴스 수와 무관하게 한 한도다.
_ANON_BUCKET = "optimizer_ai"
_ANON_PER_IP_LIMIT = 3          # IP 당, 1시간 창
_ANON_GLOBAL_LIMIT = 60         # 전체 비로그인, 1시간 창
_ANON_WINDOW_SEC = 3600
_ANON_LIMIT_UNAVAILABLE = (
    "비로그인 최적화 요청을 지금 확인할 수 없습니다. "
    "로그인하거나 잠시 후 다시 시도해 주세요."
)


def _anon_limited_detail(wait_sec: int) -> str:
    """429 본문. 화면은 `detail` 을 그대로 그리고 `Retry-After` 는 읽지 않는다
    (Optimizer.tsx) — 그래서 기다릴 시간을 문장에 넣는다.

    숫자는 위 상수에서 읽는다. 문장에 "3번" 을 박아 두면 상수를 바꿀 때
    같이 안 바뀌고, 그 불일치를 알려주는 신호가 없다 (§7.9 "숫자를 문서에
    박지 마라").

    "요청이 한도에 닿았다" 라고만 말한다 — IP 한도와 전체 한도를 저장소가
    구분해 주지 않고, 전체 한도에 걸린 사람에게 "당신이 3번 썼다" 는 거짓이다.
    """
    if _ANON_WINDOW_SEC % 3600 == 0:
        window = f"{_ANON_WINDOW_SEC // 3600}시간"
    else:
        window = f"{max(1, _ANON_WINDOW_SEC // 60)}분"
    minutes = max(1, math.ceil(wait_sec / 60))
    return (
        f"비로그인 AI 최적화 요청이 한도에 닿았습니다 "
        f"(IP 당 {window} {_ANON_PER_IP_LIMIT}회). "
        f"로그인하면 이 제한을 받지 않습니다. "
        f"약 {minutes}분 뒤에 다시 시도할 수 있습니다."
    )


def _client_ip(request: Request) -> str:
    """레이트 리밋에 쓸 호출자 IP.

    Firebase Hosting → Cloud Run 경로에서는 `request.client.host` 가 프록시
    주소라 모든 사용자가 하나로 묶인다. `X-Forwarded-For` 의 **첫 값**이 원
    호출자다 (뒤로 갈수록 프록시가 덧붙인 홉). 헤더가 없으면 직접 연결이고
    그때는 `client.host` 가 맞다.

    첫 값은 호출자가 직접 적어 보낼 수 있다 — 프록시는 덮어쓰지 않고 뒤에
    덧붙인다. 그래서 IP 한도는 **일반 사용자의 반복**을 막는 장치이지 위조에
    대한 방어가 아니고, 위조해 가며 들어오는 쪽의 상한은 전체 한도
    (`_ANON_GLOBAL_LIMIT`)가 진다.
    """
    xff = request.headers.get("x-forwarded-for") or ""
    first = xff.split(",")[0].strip().lower()
    if first:
        return first
    client = request.client
    host = ((client.host if client else "") or "").strip().lower()
    if host:
        return host
    # 둘 다 없는 요청은 정상 경로에서 나오지 않는다. 그래도 통과시키지 않는다 —
    # 한 열쇠로 묶어 한도를 그대로 건다. 배관이 틀렸다는 신호는 로그로 남긴다.
    logger.warning("비로그인 최적화 요청의 호출자 IP 를 알 수 없다 — 'unknown' 으로 묶어 제한한다")
    return "unknown"


def _enforce_anon_limit(request: Request) -> None:
    """비로그인 호출자의 IP 한도를 확인하고 한 칸을 소비한다. 넘으면 429.

    확인이 **불가능하면 503 이다.** DB 가 흔들리는 동안 통과시키면 그 시간은
    한도가 없는 시간이고, 신호는 청구서뿐이다 (§1.3(c)). 어차피 잡 저장소도
    DB 라 통과시켜 봐야 폴링이 깨진다.
    """
    ip = _client_ip(request)
    try:
        allowed, retry_after = rate_limit_repo.check_and_record(
            _ANON_BUCKET, ip, _ANON_PER_IP_LIMIT, _ANON_GLOBAL_LIMIT, _ANON_WINDOW_SEC,
        )
    except Exception as e:
        # DBBusy 도 여기서 503 이다 — main.py 핸들러에 맡기지 않는 이유는 이 함수가
        # 라우터만 얹은 앱(테스트)에서도 같은 코드를 내야 하기 때문이다.
        raise hidden_http_error(
            logger, f"비로그인 최적화 레이트 리밋 확인 (ip={ip})", e,
            status_code=503, message=_ANON_LIMIT_UNAVAILABLE,
        )
    if not allowed:
        # 0 은 "지금 다시 해도 된다" 라 화면이 즉시 재시도해 다시 429 를 받는다.
        # 저장소가 1 미만을 줄 일은 없지만 (FLOOR+1) 응답 쪽에서도 한 번 더 막는다.
        wait = max(1, math.ceil(retry_after))
        logger.info(f"비로그인 최적화 한도 초과 (ip={ip}, retry_after={wait}s)")
        raise HTTPException(status_code=429, detail=_anon_limited_detail(wait),
                            headers={"Retry-After": str(wait)})



def _resolve_tickers(explicit: Optional[list[str]]) -> list[str]:
    """최적화 대상 종목 결정 — **입력한 티커만 쓴다.**

    예전에는 티커를 비우면 로그인 사용자의 `holdings` 를 읽어 "내 포트폴리오"를
    최적화했다. 그 경로를 없앴다. 이유는 성능이나 취향이 아니라 업태다 —
    보유 종목을 입력으로 받는 순간 같은 요청이 사용자마다 다른 답을 내고,
    그것이 자본시장법이 말하는 '개별성' 이다. 개별성이 붙은 투자판단 제공은
    유사투자자문업(제101조)이 아니라 투자자문업(제6조 제7항)이라 금융위 등록
    대상이 된다.

    이제 이 함수는 개인 데이터를 전혀 읽지 않는다. 같은 티커 목록이면 누가
    넣어도 같은 결과가 나온다 — 로그인 여부와도 무관하다.

    **서로 다른 종목 2개 미만은 여기서 400 이다** (ISSUES Q-25). 예전에는 1개도
    통과해서 잡이 뜨고, 뉴스(Perplexity)까지 받고, 비로그인의 시간당 3회 중 1회를
    쓴 뒤 6초 후에 서비스가 "2개 미만" 으로 실패했다. 종목 하나로는 비중을 나눌
    수 없으니 비용이 나가기 전에 닫는다. 같은 티커를 두 번 넣은 것도 1개다 —
    공분산이 특이행렬이 되고 비중이 두 칸으로 갈린다.
    """
    cleaned = [t.strip().upper() for t in (explicit or [])
               if isinstance(t, str) and t.strip()]
    unique = list(dict.fromkeys(cleaned))     # 입력 순서를 지키며 중복 제거
    # 지수(^KS11 · ^GSPC …)는 살 수 없다 — 비중을 줘도 그대로 따라 할 방법이 없다. 포트폴리오 거래 검증과
    # 같은 선이다 (routers/portfolio `_resolve_ticker`). 한국 검색이 '코스피' 로 ^KS11 을 찾게 된 뒤
    # (2026-11-30) 최적화 칸에서 '코스피' 가 지수로 풀려 들어왔다 — 비용(AI·시세)이 나가기 전에 닫는다.
    indices = [t for t in unique if t.startswith("^")]
    if indices:
        raise HTTPException(
            status_code=400,
            detail=(f"{', '.join(indices)}: 지수는 최적화 종목으로 넣을 수 없습니다. "
                    "지수를 따르는 ETF(예: KODEX 200 · SPY)를 입력해 주세요."))
    if len(unique) >= 2:
        return unique
    if not unique:
        detail = "최적화할 종목을 직접 입력해 주세요 (서로 다른 종목 2개 이상)."
    else:
        detail = ("종목이 1개뿐이라 비중을 나눌 수 없습니다. "
                  "서로 다른 종목을 2개 이상 입력해 주세요.")
    raise HTTPException(status_code=400, detail=detail)


# ══════════════════════════════════════════════════════════════════════════════
# AI Portfolio Optimizer (Black-Litterman + AI Views) — 잡 기반 비동기 경로만 남겼다.
# 동기 /ai-optimize 와 /max-sharpe · /black-litterman 은 호출부가 없어 지웠다.
# ══════════════════════════════════════════════════════════════════════════════

class AIOptimizeRequest(BaseModel):
    tickers:              Optional[list[str]] = None   # 필수 — 비면 400
    period:               str   = "1y"                 # "3mo" | "6mo" | "1y" | "2y"
    target_return:        float = 0.10                 # 목표 수익률 (Efficient Return 모드)
    risk_free_rate:       float = 0.04
    holding_period_years: float = 1.0                  # AI 뷰 수익률 예측 기간
    weight_bounds:        list[float] = [0.0, 1.0]     # [최소, 최대] 비중


# ── 잡 기반 비동기 최적화 ─────────────────────────────────────────────────────

@router.post("/ai-optimize-job")
def start_ai_optimize_job(
    req: AIOptimizeRequest,
    request: Request,
    _auth: Optional[dict] = Depends(optional_user),
    market: str = Depends(market_param),
):
    """비동기 최적화 잡 시작 → job_id 반환. 완료 여부는 GET으로 폴링."""
    # 입력 검증이 먼저다 — 400 으로 끝날 요청이 비로그인 한도 한 칸을 쓰면 안 된다.
    tickers = _resolve_tickers(req.tickers)
    wb = tuple(req.weight_bounds) if len(req.weight_bounds) == 2 else (0.0, 1.0)

    # 비로그인이면 IP 한도를 지난다. 잡을 만들기 **전에** 건다 — 뒤에 두면 429 로
    # 끝난 요청이 pending 잡을 남기고 화면은 그걸 영원히 폴링한다.
    # 관리자 스위치(ai_enabled)가 먼저다. 이 경로는 optional_user 라 ai_feature_user
    # 를 못 쓰고, 그래서 스위치를 내려도 계속 돌았다 — 비용을 멈추는 손잡이가
    # 이 경로에는 없었다 (검수 지적). 관리자는 지나간다 (ai_enabled_for 참고).
    if not ai_enabled_for(_auth):
        raise HTTPException(status_code=503, detail=AI_DISABLED_DETAIL)

    if _auth is None:
        _enforce_anon_limit(request)

    job_id = str(uuid.uuid4())
    # 비로그인 잡은 사용자가 직접 입력한 공개 티커만 다루므로 소유자가 없다.
    _owner = _auth["uid"] if _auth else None
    _store.set(job_id, {"status": "running", "stage": 0, "stage_text": "준비 중..."},
               owner=_owner)

    def _on_stage(n: int, text: str) -> None:
        # 진행 단계는 사용자에게 보여줄 뿐이라, 이미 끝난 잡이면 굳이 덮지 않는다.
        _store.update_if(job_id, "running",
                         {"status": "running", "stage": n, "stage_text": text})

    def _run() -> None:
        try:
            result = run_ai_optimization(
                tickers=tickers, period=req.period,
                target_return=req.target_return, risk_free_rate=req.risk_free_rate,
                holding_period_years=req.holding_period_years, weight_bounds=wb,
                on_stage=_on_stage, market=market,
            )
            _store.update_if(job_id, "running",
                             {"status": "done", "stage": 3, "stage_text": "완료", "result": result})
        except Exception as e:
            # 잡 상태의 detail 은 화면(최적화 페이지)이 그대로 보여 준다.
            _, message = _optimize_failure(e, f"AI 최적화 잡 ({market})")
            _store.update_if(job_id, "running",
                             {"status": "error", "stage": 0, "stage_text": "오류", "detail": message})

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


@router.get("/ai-optimize-job/{job_id}")
def get_ai_optimize_job(job_id: str, _auth: Optional[dict] = Depends(optional_user), market: str = Depends(market_param)):
    """잡 상태 조회 (본인 잡 또는 비로그인 잡)."""
    # 남의 잡이면 존재 여부조차 알리지 않는다 (get 이 None 을 돌려준다).
    #
    # 비로그인이면 `None` 이 아니라 `ANONYMOUS` 다. `(_auth or {}).get("uid")`
    # 는 비로그인에 `None` 을 주는데, job_store 에서 `None` 은 **"소유자 검사를
    # 하지 마"** 라는 뜻이라 익명 호출자가 검사 면제 경로를 탔다 — 위 주석이
    # 로그인 호출자에게만 참이었다.
    job = _store.get(job_id, owner=_job_owner(_auth))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.delete("/ai-optimize-job/{job_id}")
def cancel_ai_optimize_job(job_id: str, _auth: Optional[dict] = Depends(optional_user), market: str = Depends(market_param)):
    """잡 취소 (본인 잡 또는 비로그인 잡)."""
    # 조회와 같은 판정을 지난다 — 읽을 수 없는 잡은 취소도 못 한다.
    _store.cancel(job_id, owner=_job_owner(_auth))
    return {"ok": True}
