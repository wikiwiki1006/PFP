"""
routers/internal.py
───────────────────
Cloud Scheduler 가 호출하는 내부 작업 엔드포인트.

Cloud Run 은 요청이 없으면 인스턴스를 0 으로 내린다. 그래서 프로세스 안에서
도는 백그라운드 스케줄러(ENABLE_SCHEDULER)는 실질적으로 동작하지 않는다 —
실제로 그 때문에 시세 거래량이 한 건도 수집되지 않아 매매신호 목록이 비어 있었다.
바깥에서 주기적으로 깨워 주는 편이 서버리스에 맞다.

이 서비스는 웹앱이 직접 호출해야 해서 공개(allow-unauthenticated)로 열려 있다.
따라서 "누가 불렀는지"를 앱이 직접 확인해야 한다. Cloud Scheduler 가 붙여 보내는
OIDC 토큰을 검증해, 지정한 서비스 계정이 지정한 audience 로 부른 요청만 받는다.
공유 비밀번호 방식보다 낫다 — 유출 시 회수가 IAM 으로 끝나고, 값을 코드나
환경변수에 둘 필요도 없다.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/internal", tags=["internal"])

# 이 서비스 계정이 보낸 요청만 받는다. 비어 있으면 엔드포인트를 열지 않는다.
SCHEDULER_SA = os.getenv("SCHEDULER_SERVICE_ACCOUNT", "").strip()
# OIDC 토큰의 audience. Cloud Scheduler 작업에 설정한 값과 같아야 한다.
SCHEDULER_AUDIENCE = os.getenv("SCHEDULER_AUDIENCE", "").strip()


def _verify_scheduler(authorization: Optional[str]) -> None:
    """Cloud Scheduler 의 OIDC 토큰 검증. 실패하면 404 로 막는다.

    401 이 아니라 404 를 쓰는 이유는, 인증 실패를 알려 주면 "여기에 내부
    엔드포인트가 있다"는 사실이 드러나기 때문이다. 존재 자체를 숨긴다.
    """
    if not SCHEDULER_SA:
        raise HTTPException(status_code=404, detail="찾을 수 없습니다.")

    token = ""
    if authorization:
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
    if not token:
        raise HTTPException(status_code=404, detail="찾을 수 없습니다.")

    try:
        from google.auth.transport import requests as g_requests
        from google.oauth2 import id_token

        claims = id_token.verify_oauth2_token(
            token, g_requests.Request(),
            audience=SCHEDULER_AUDIENCE or None,
        )
    except Exception as e:
        logger.warning(f"내부 엔드포인트 토큰 검증 실패: {e}")
        raise HTTPException(status_code=404, detail="찾을 수 없습니다.")

    if claims.get("email") != SCHEDULER_SA or not claims.get("email_verified"):
        logger.warning(f"내부 엔드포인트 호출자 불일치: {claims.get('email')}")
        raise HTTPException(status_code=404, detail="찾을 수 없습니다.")


# 수집 요청에서 장부 미리 받기가 끝나야 하는 시각(요청 시작부터 초). 한 묶음이 예산을 넘겨도 출처 호출
# 두 번 길이라, 한국 잡의 attempt-deadline(180초) 안에 응답한다.
_COLLECT_PREWARM_UNTIL = 120.0


@router.post("/collect-prices")
def collect_prices(
    max_tickers: int = Query(default=120, ge=1, le=500),
    market: str = Query(default="US", description="US 또는 KR"),
    authorization: Optional[str] = Header(default=None),
):
    """해당 시장의 종가·거래량 수집을 한 번 돌린다.

    미국은 S&P500, 한국은 시총 상위 350종목(KOSPI200 + KOSDAQ150)이 대상이다.
    두 시장은 마감 시각이 달라 Cloud Scheduler 작업도 따로 걸어야 한다
    (KRX 15:30 KST / NYSE 16:00 ET).

    max_tickers 로 한 번에 처리할 양을 제한한다. Cloud Run 은 요청이 끝나면
    CPU 를 회수하므로, 500 종목을 한 요청에서 받다가 타임아웃되면 아무것도
    남지 않는다. 나눠 받으면 매 호출이 진척을 남기고 남은 건 다음 호출이 잇는다.

    응답의 remaining 이 0 이 아니면 아직 받을 종목이 남았다는 뜻이다.
    """
    _verify_scheduler(authorization)

    import time as _time
    from backend.db.scheduler import _update_daily_prices
    from backend.services.markets import normalize

    t0 = _time.monotonic()
    mkt = normalize(market)
    try:
        result = _update_daily_prices(max_tickers=max_tickers, market=mkt)
    except Exception as e:
        logger.error(f"[{mkt}] 가격 수집 실패: {e}")
        raise HTTPException(status_code=500, detail="수집 중 오류가 발생했습니다.")

    logger.info(f"[{mkt}] 가격 수집 결과: {result}")

    # 탈퇴 중 DB 삭제가 실패해 남은 users 행(인증 계정은 이미 없음)을 찾아 지운다 — 운영에서만,
    # 프로세스당 한 시간에 한 번. 수집 결과와 무관하므로 실패해도 응답을 바꾸지 않는다(함수가 로그를 남긴다).
    # db/scheduler 가 아니라 여기서 부르는 이유: 판정 규칙(_may_delete_orphan_db_row·예약 주소)이 라우터에 있다.
    try:
        from backend.routers.auth import purge_orphan_user_rows
        purge_orphan_user_rows()
    except Exception as e:
        logger.warning(f"고아 users 행 정리 실패 (다음 주기에 다시): {e}")

    # 보유 종목 장부의 체결가 종가·분할 이력을 미리 받는다 — 장이 확정된 뒤 첫 사용자가 출처 호출을
    # 기다리지 않게 (services/ledger_prewarm, 2026-12-04). 공용 시세 데이터만 채운다(종목 기호 키).
    # 수집 결과와 무관하므로 실패해도 응답 코드를 바꾸지 않는다 (함수가 로그를 남긴다).
    # 시간: 요청 시작부터 `_COLLECT_PREWARM_UNTIL` 초까지만 — 한국 수집 잡의 스케줄러 attempt-deadline 이
    # 180초다 (2026-12-04 `gcloud scheduler jobs list`; 미국은 540초). 지난 7일 수집 자체는 최대 58초였다.
    prewarm = None
    try:
        from backend.services.ledger_prewarm import BUDGET_SECONDS, prewarm as _ledger_prewarm
        left = _COLLECT_PREWARM_UNTIL - (_time.monotonic() - t0)
        prewarm = _ledger_prewarm(mkt, budget_seconds=max(0.0, min(BUDGET_SECONDS, left)))
    except Exception as e:
        logger.warning(f"[{mkt}] 장부 미리 받기 실패 (다음 주기에 다시): {e}")
    return {**result, "market": mkt, "ledger_prewarm": prewarm}


# 한 호출의 전체 시간 한도. Cloud Run 요청 한도(600초)와 스케줄러 attempt-deadline 보다 짧게.
# 시장마다: Perplexity 2회(각 40초) + 네이버 + Anthropic 최대 2회(각 150초) ≈ 최악 390초.
_PRESET_BUDGET_SECONDS = 420


@router.post("/refresh-scenario-presets")
def refresh_scenario_presets(
    market: str = Query(default="ALL", description="ALL · US · KR"),
    force: int = Query(default=0, ge=0, le=1),
    authorization: Optional[str] = Header(default=None),
):
    """시장 시나리오 프리셋을 이번 주 것으로 만든다 (매주 월요일 00:00 KST, Cloud Scheduler).

    주 단위로 멱등이다 — 이번 주 세트가 이미 있으면 그 시장은 건너뛴다(`force=1` 이면 다시 만든다).
    두 시장은 병렬로, **이 요청 안에서** 만든다. Hosting 의 60초 한도는 Hosting 을 거치지 않는
    이 호출(Cloud Run 주소 직접)에는 없고, 응답 뒤의 스레드는 Cloud Run 이 CPU 를 거둬 멈춘다.
    한도(_PRESET_BUDGET_SECONDS)를 넘으면 남은 시장은 실패로 답한다.

    외부 API 비용이 나가는 경로라 관리자 스위치 `ai_enabled` 를 지난다 (§2.2). 꺼져 있으면
    아무것도 부르지 않고 200 `ai_disabled` — 재시도해도 결과가 같으므로 5xx 로 재시도를 부르지 않는다.
    한 시장이라도 실패하면 500 — 스케줄러가 재시도하고, 이미 만든 시장은 멱등으로 건너뛴다.
    실패한 시장은 옛 세트(또는 화면 기본값)가 그대로 보인다.
    """
    _verify_scheduler(authorization)

    import time as _time
    from concurrent.futures import ThreadPoolExecutor, wait

    from backend.services import scenario_presets
    from backend.services.auth import ai_enabled_for
    from backend.services.markets import normalize

    m = (market or "ALL").strip().upper()
    markets = ["US", "KR"] if m == "ALL" else [normalize(m)]

    if not ai_enabled_for(None):
        logger.info("시나리오 프리셋 갱신 건너뜀 — 관리자 스위치 ai_enabled 꺼짐")
        return {"status": "ai_disabled", "results": []}

    deadline = _time.monotonic() + _PRESET_BUDGET_SECONDS
    should_stop = lambda: _time.monotonic() > deadline  # noqa: E731

    pool = ThreadPoolExecutor(max_workers=len(markets), thread_name_prefix="scenario-presets")
    futs = {mk: pool.submit(scenario_presets.refresh, mk, force=bool(force), should_stop=should_stop)
            for mk in markets}
    wait(list(futs.values()), timeout=_PRESET_BUDGET_SECONDS)
    pool.shutdown(wait=False)

    results = []
    for mk, f in futs.items():
        if not f.done():
            logger.error(f"[{mk}] 시나리오 프리셋 갱신이 {_PRESET_BUDGET_SECONDS}초 안에 끝나지 않았다")
            results.append({"market": mk, "status": "timeout"})
            continue
        try:
            results.append(f.result())
        except Exception as e:
            logger.error(f"[{mk}] 시나리오 프리셋 갱신 실패: {e}", exc_info=True)
            results.append({"market": mk, "status": "failed"})

    logger.info(f"시나리오 프리셋 갱신 결과: {results}")

    # 새 세트를 만든 시장은 남은 시간으로 AI PICK 리포트를 바로 만들기 시작한다 — 나머지는
    # pregen-scenario-reports 가 잇는다. 이 단계의 실패는 프리셋 갱신의 결과를 바꾸지 않는다.
    fresh = [r["market"] for r in results if r.get("status") == "generated"]
    pregen = None
    if fresh:
        pregen_deadline = deadline - _PRESET_BUDGET_SECONDS + _PREGEN_BUDGET_SECONDS
        try:
            pregen = _run_pregen(fresh, pregen_deadline)
        except Exception as e:
            logger.error(f"프리셋 갱신 뒤 AI PICK 사전 생성 실패 ({fresh}): {e}", exc_info=True)
            pregen = {"status": "error"}

    ok = all(r.get("status") in ("generated", "skipped", "busy") for r in results)
    if not ok:
        raise HTTPException(status_code=500, detail="일부 시장의 프리셋을 만들지 못했습니다.")
    return {"status": "ok", "results": results, "pregen": pregen}


# ── AI PICK 리포트 사전 생성 ─────────────────────────────────────────────────

# 한 호출의 시간 예산. Cloud Run 요청 한도 600초 · 스케줄러 attempt-deadline(540초 권장)보다 짧게.
# 한 건을 시작하기 전에 남은 시간이 그 모드의 어림보다 짧으면 시작하지 않으므로, 실제 응답은 대개 이보다 이르다.
_PREGEN_BUDGET_SECONDS = 500


def _run_pregen(markets: list[str], deadline: float) -> dict:
    import time as _time

    from backend.services import scenario_picks
    t0 = _time.monotonic()
    out = scenario_picks.pregenerate(markets, deadline=deadline)
    # 비용이 큰 경로다 — 몇 개를 몇 초에 만들었는지 남긴다.
    logger.info(
        f"AI PICK 사전 생성 {markets}: 생성 {out.get('generated')} · 실패 {out.get('failed')} · "
        f"끊김 {out.get('interrupted')} · 남음 {out.get('remaining')} · {_time.monotonic() - t0:.0f}초 "
        f"· {out.get('markets')}")
    return out


@router.post("/pregen-scenario-reports")
def pregen_scenario_reports(
    market: str = Query(default="ALL", description="ALL · US · KR"),
    authorization: Optional[str] = Header(default=None),
):
    """이번 주 시나리오 프리셋 8개 × '전체'·'심층 분석' 리포트를 미리 만든다 (AI PICK, Cloud Scheduler).

    **증분이다.** 한 호출은 아직 없는 리포트 중 시간 예산(_PREGEN_BUDGET_SECONDS) 안에서 몇 개만
    만들고 `remaining` 을 답한다. 스케줄러가 월요일 새벽에 여러 번 부르면 다 채워진다. 다 있으면
    아무것도 부르지 않는다 (DB 한 번).

    관리자 스위치 `ai_enabled` 가 꺼져 있으면 아무것도 만들지 않고 200 `ai_disabled`.
    준비 상태를 읽지 못하면(DB) 500 — 모르는 채로 만들면 같은 것을 두 번 만들 수 있다.
    리포트 하나가 실패해도 200 이다 (실패 수가 응답·로그에) — 다음 호출이 다시 만든다.
    """
    _verify_scheduler(authorization)

    import time as _time

    from backend.services.auth import ai_enabled_for
    from backend.services.markets import normalize

    m = (market or "ALL").strip().upper()
    markets = ["US", "KR"] if m == "ALL" else [normalize(m)]

    if not ai_enabled_for(None):
        logger.info("AI PICK 사전 생성 건너뜀 — 관리자 스위치 ai_enabled 꺼짐")
        return {"status": "ai_disabled", "generated": 0, "remaining": None}

    try:
        out = _run_pregen(markets, _time.monotonic() + _PREGEN_BUDGET_SECONDS)
    except Exception as e:
        logger.error(f"AI PICK 사전 생성 실패 ({markets}): {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="사전 생성 중 오류가 발생했습니다.")
    if out.get("status") == "db_unavailable":
        raise HTTPException(status_code=500, detail="DB 를 읽지 못해 만들지 않았습니다.")
    return out
