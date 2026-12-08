"""
routers/macro.py
─────────────────
매크로 시나리오 API — 직접 시나리오(산업·요인 설명) · AI PICK 조회 · AI 피드백
분석은 백그라운드 스레드에서 실행되어 프론트엔드 새로고침에도 중단되지 않는다.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from datetime import datetime
from typing import Optional

from backend.routers._errors import log_hidden
from backend.services.auth import (ai_feature_user, current_user,
                                   enforce_deep_limit, resolve_model_tier)
from fastapi import Depends, APIRouter, Header, HTTPException

from backend.services.markets import market_param

from backend.models.macro import MacroAnalysisRequest
from backend.services.ai_analysis import (
    run_macro_agents,
    scenario_news_fields,
    DIRECT_ANALYSIS_MODES,
    MODEL_OPTIONS,
    VARIANT_DIRECT,
)
from backend.services.job_store import JobCancelled, JobStore
from backend.db.reports_repo import save_report, list_reports, get_report_content

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/macro", tags=["macro"])

# ── 백그라운드 분석 잡 스토어 ─────────────────────────────────────────────────
# { job_id: { "status": "pending"|"done"|"error", "result"?: dict, "message"?: str, "_ts": float } }
_store = JobStore(kind="macro", max_jobs=50)

# 직접 시나리오 결과의 형식 표지 (2026-12-08 부터 — 산업·요인 설명만). 화면(lib/macroScenario.ts)도 이 값을 본다.
DIRECT_KIND = "direct"


def _job_set(job_id: str, data: dict, owner: str | None = None) -> None:
    _store.set(job_id, data, owner=owner)


def _job_get(job_id: str, owner: str | None = None) -> dict | None:
    return _store.get(job_id, owner=owner)


# ── 거시경제 분석 ─────────────────────────────────────────────────────────────

@router.post("/analyze")
def analyze_macro(
    req: MacroAnalysisRequest,
    _auth: dict = Depends(ai_feature_user),
    market: str = Depends(market_param),
):
    """
    직접 시나리오 분석 (백그라운드 잡) — **산업·요인 설명만** (운영자 결정 2026-12-08).
    즉시 { job_id } 를 반환하고, 분석은 백그라운드 스레드에서 계속 실행된다.
    GET /api/macro/job/{job_id} 로 완료 여부를 폴링하면 된다.

    이벤트 분석 · 역사적 유사 사례 · 시장 반응 전망 · 섹터(산업) 영향 · 현재와 과거 비교 · 리스크 요인.
    투자 전략·종목별 영향·최종 판정은 없다 (`ai_analysis.VARIANT_DIRECT`). AI PICK(공용 주간
    리포트, services/scenario_picks)은 이 경로가 아니고 예전 구성 그대로다.
    """
    if not req.event.strip():
        raise HTTPException(status_code=400, detail="이벤트를 입력하세요.")

    # 스레드에 전달할 값을 미리 캡처 (req 객체가 스레드 내에서 변경될 수 있으므로)
    ev           = req.event
    req_model    = req.model
    req_mode     = req.mode
    # 종목 입력은 없다 (2026-12-08). 종목별 판정을 없앴으므로 종목을 받을 이유가 없다 —
    # 옛 화면(새로고침 전 탭)이 `tickers` 를 보내도 422 로 막지 않고 **버린다**. 버렸다는 사실은 남긴다.
    if req.tickers:
        logger.warning("직접 시나리오: 옛 클라이언트가 종목 %d개를 보냈다 — 쓰지 않는다 (%s)",
                       len(req.tickers), market)
    uid          = _auth["uid"]

    # 심층 분석이 잠겨 있으면 sonnet 요청을 basic(haiku)으로 낮춘다.
    tier = resolve_model_tier("deep" if "sonnet" in req_model else "basic", _auth)
    if tier == "deep":
        enforce_deep_limit(_auth, "macro_scenario")
        # 할당량은 여기서 **원자적으로** 소비한다. 위 enforce_deep_limit 은
        # 사전 검사로 남겨 두지만, 그것과 기록이 떨어져 있으면 TOCTOU 다 —
        # 동시 요청 둘이 모두 통과한 뒤 둘 다 기록해 1일 1회 제한에 심층
        # 분석이 두 번 나간다. 심층은 LLM 호출이라 비용이 바로 발생한다.
        #
        # 예외를 잡지 않는다. DBBusy 는 503, 나머지는 500 으로 나가야 하고
        # 둘 다 "닫힘" 이 맞다. 확인할 수 없는 상태에서 통과시키면 제한이
        # 사실상 없어진다 (§1.3).
        from backend.db import usage_repo
        if not usage_repo.consume(uid, "macro_scenario"):
            raise HTTPException(
                status_code=429,
                detail="심층 분석은 24시간에 한 번만 사용할 수 있습니다.",
            )

    # 잡은 할당량을 소비한 **뒤에** 만든다. 먼저 만들면 429·503·500 으로
    # 거절된 요청도 pending 잡을 남기고, 화면은 끝나지 않는 분석을 폴링한다.
    job_id = str(uuid.uuid4())
    _job_set(job_id, {"status": "pending"}, owner=uid)
    should_cancel = _store.cancel_token(job_id)

    def _run() -> None:
        try:
            agent_results = run_macro_agents(
                event=ev,
                tickers=[],
                model_key="sonnet" if tier == "deep" else "haiku",
                mode=req_mode,
                should_cancel=should_cancel,
                market=market,
                variant=VARIANT_DIRECT,
            )

            # verdict_cards · ticker_impacts 는 싣지 않는다 — 최종 판정·종목별 영향 항목이 없다.
            result = {
                "event":             ev,
                "agents":            agent_results,
                # 지금 형식의 표지. 이것이 없는 저장본(옛 형식)은 읽을 때 걸러 낸다 (`_direct_view`).
                "scenario_kind":     DIRECT_KIND,
                # 뉴스 검색이 실패해 근거 없이 만들었으면 화면이 에이전트 목록 위에 한 줄을 늘 보인다
                # (에이전트 카드는 접혀 있다). news_unavailable · news_notice.
                **scenario_news_fields(agent_results),
            }

            date_str   = datetime.now().strftime("%Y%m%d_%H%M")
            event_slug = re.sub(r"[^\w가-힣]", "_", ev[:30]).strip("_")
            filename   = f"macro_{date_str}_{event_slug}.json"
            # 취소한 분석을 과거 목록에 남기지 않는다.
            if should_cancel():
                return
            # 매크로 시나리오는 **개인 전용**이다.
            # 사용자가 입력한 이벤트/프롬프트에 종속된 결과라 다른 사용자와 공유할 수 없고,
            # 프롬프트 내용 자체가 사생활일 수 있으므로 scope='private' 를 명시한다.
            save_report(
                filename,
                json.dumps(result, ensure_ascii=False),
                report_type="macro_scenario",
                metadata={"event": ev[:200], "mode": req_mode, "model": req_model},
                user_id=uid,
                scope="private",
                # 시장을 넘긴다 (§1.1). 빠져 있어 한국에서 돌린 시나리오가 'US' 로 저장되고,
                # 두 시장의 과거 기록 목록이 같은 내용을 보여 줬다.
                market=market,
            )

            # pending 일 때만 done 으로 바꾼다 — 취소된 잡을 되살리지 않는다.
            _store.update_if(job_id, "pending", {"status": "done", "result": result})
        except JobCancelled:
            return   # 취소는 실패가 아니다. 상태는 이미 cancelled 다.
        except Exception as exc:
            # 잡 상태는 GET /job/{id} 로 그대로 나간다 — 예외 문자열은 로그로만.
            # 예전에는 로그 없이 str(exc) 만 잡에 남아, 서버에는 흔적이 없었다.
            log_hidden(logger, f"매크로 시나리오 잡 ({market}, {req_mode}, {tier})", exc)
            _store.update_if(job_id, "pending", {
                "status": "error",
                "message": "분석 중 서버 오류가 났습니다. 잠시 후 다시 시도해 주세요.",
            })

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


@router.get("/job/{job_id}")
def get_job_status(job_id: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """분석 잡 상태 조회 (본인 잡만). status: pending | done | error | cancelled"""
    job = _job_get(job_id, owner=_auth["uid"])
    if job is None:
        raise HTTPException(status_code=404, detail="잡을 찾을 수 없습니다. 서버가 재시작됐을 수 있습니다.")
    return job


@router.delete("/job/{job_id}")
def cancel_job(job_id: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """실행 중인 분석 잡 취소 (본인 잡만).

    _store.cancel() 이 상태 변경과 취소 신호를 함께 처리한다 — 신호가 없으면
    9개 에이전트가 끝까지 돌아 화면에서만 멈춘 것처럼 보인다.
    """
    state = _store.cancel(job_id, owner=_auth["uid"])
    if state is None:
        raise HTTPException(status_code=404, detail="잡을 찾을 수 없습니다.")
    # 취소 **뒤의** 실제 상태 (Q-26 — 예전에는 이전 상태 'pending' 이 나갔다).
    return {"ok": True, "status": state, "cancelled": state == "cancelled"}


@router.get("/reports")
def list_macro_reports(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """저장된 시나리오 레포트 목록 반환."""
    uid = _auth["uid"]
    rows = list_reports(uid, report_type="macro_scenario", limit=30, market=market)
    return [
        {
            "name":       r["name"],
            "event":      r["metadata"].get("event", ""),
            "mode":       r["metadata"].get("mode", ""),
            # 이력에 원시값 "fast"/"standard" 가 보였다 (Q-26). 화면(MacroScenario 의
            # 모드 라벨)과 같은 말을 준다. 모르는 모드는 None — 원시값을 지어 붙이지 않는다.
            "mode_label": _MODE_LABEL.get(r["metadata"].get("mode", "")),
            "title":      _scenario_title(r["metadata"].get("event", "")),
            "created_at": r["created_at"],
        }
        for r in rows
    ]


# 화면 `MacroScenario.tsx` 의 모드 라벨과 같은 말 (ANALYSIS_MODES 의 키).
_MODE_LABEL = {"fast": "빠름", "standard": "표준", "full": "전체"}


def _scenario_title(event: str) -> str:
    ev = str(event or "").strip()
    return f"매크로 시나리오 — {ev[:40]}" if ev else "매크로 시나리오"


@router.get("/reports/{filename}")
def get_macro_report(filename: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """특정 시나리오 레포트 내용 반환 (본인 또는 공용 리포트만)."""
    if not filename.startswith("macro_"):
        raise HTTPException(status_code=400, detail="잘못된 파일명")
    content = get_report_content(filename, _auth["uid"])
    if content is None:
        raise HTTPException(status_code=404, detail="레포트를 찾을 수 없습니다.")
    try:
        data = json.loads(content)
    except Exception:
        logger.warning("시나리오 레포트 파싱 실패: %s", filename, exc_info=True)
        raise HTTPException(status_code=500, detail="레포트 파싱 실패")
    return _direct_view(data)


# 옛 형식 저장본에서 보여 줄 항목 — 이벤트 분석 · 역사적 유사 사례 · 시장 반응 전망 · 현재 vs 과거 비교.
# 옛 투자 전략(6)·리스크 관리(7, 헤지·관점 무효화)·종목별 영향(8)·최종 판정(9)과, 대표 종목·예상 수익률
# 칸이 있던 옛 섹터 영향(4)은 내보내지 않는다 — 지금 직접 시나리오가 하지 않는 종목 판정·비중 의견이다.
_LEGACY_KEEP_IDS = frozenset({1, 2, 3, 5})


def _direct_view(data):
    """직접 시나리오 저장본 → 응답. 지금 형식이면 그대로, 옛 형식이면 종목 판정·비중 항목을 걷어 낸다.

    걷어 냈으면 `legacy_trimmed: true` — 화면이 '예전 형식이라 일부 항목을 표시하지 않는다' 를 알린다
    (조용히 빠지면 왜 항목이 줄었는지 모른다, §2.3).
    """
    if not isinstance(data, dict) or data.get("scenario_kind") == DIRECT_KIND:
        return data
    agents = data.get("agents") if isinstance(data.get("agents"), list) else []
    kept = []
    for a in agents:
        try:
            if isinstance(a, dict) and int(a.get("id")) in _LEGACY_KEEP_IDS:
                kept.append(a)
        except (TypeError, ValueError):
            continue    # id 를 못 읽는 항목은 무엇인지 모르므로 내보내지 않는다 (닫힌 쪽)
    # 남긴 항목도 옛 표현 규칙(비중 확대 관점 예시를 권하던 `scenario_opinion_rule`)으로 쓰였다 —
    # 종목·티커·비중·매매 의견이 남아 있으면 그 항목도 내보내지 않는다 (반박 리뷰 2026-12-08).
    if kept:
        from backend.services import ai_analysis
        kr_names = ai_analysis._kr_stock_names()
        clean = [a for a in kept if not ai_analysis.check_direct_scope(str(a.get("text") or ""), kr_names)]
        if len(clean) != len(kept):
            logger.info("옛 시나리오 기록: 범위 밖 표현이 있는 항목 %d개를 더 뺐다", len(kept) - len(clean))
        kept = clean
    out = {k: v for k, v in data.items()
           if k not in ("agents", "verdict_cards", "ticker_impacts", "portfolio_actions")}
    out["agents"] = kept
    out["legacy_trimmed"] = True
    return out


@router.get("/presets")
def get_scenario_presets(market: str = Depends(market_param)):
    """이번 주 시나리오 프리셋 (services/scenario_presets — 매주 월요일 00:00 KST 생성).

    로그인 없이 읽는다 — 공용 데이터이고 DB 를 읽을 뿐 외부 호출이 없다.
    만든 세트가 없거나 오래됐으면 `source: "default"`, `presets: null` — 화면이 기본 8개
    (lib/macroScenario.ts)를 쓴다. `current` 가 False 면 이번 주 생성이 실패해 지난 세트를 보이는 중이다.
    """
    from backend.services import scenario_presets
    return scenario_presets.current_presets(market)


@router.get("/picks")
def get_scenario_picks(market: str = Depends(market_param)):
    """AI PICK — 이번 주 프리셋 8개 + 각 '전체'·'심층 분석' 리포트의 준비 상태 (services/scenario_picks).

    /presets 처럼 로그인 없이 읽는다 — 공용 데이터이고 DB 를 읽을 뿐 외부 호출이 없다.
    `reports[i][mode]` 는 ready · pending · failed. 기본 프리셋이면 `reports: null`(미리 만든 리포트 없음),
    상태를 읽지 못했으면 `status_error: true` + `reports: null`.
    """
    from backend.services import scenario_picks
    return scenario_picks.picks_view(market)


@router.get("/picks/{idx}/report")
def get_scenario_pick_report(
    idx: int,
    mode: str = "full",
    set_id: Optional[str] = None,
    market: str = Depends(market_param),
):
    """AI PICK 리포트 하나 (미리 만든 것만 — 여기서 만들지 않는다). 로그인 없이 읽는다.

    `set_id` 는 목록(/picks)에서 받은 세트 — 그 사이 세트가 바뀌었으면 404 로 알린다
    (다른 시나리오의 리포트를 옛 제목 밑에 보이지 않게).
    """
    from backend.services import scenario_picks
    if mode not in scenario_picks.PICK_MODES:
        raise HTTPException(status_code=400, detail="모드는 '전체' 또는 '심층 분석' 이어야 합니다.")
    try:
        return scenario_picks.get_report(market, idx, mode, sid=set_id)
    except scenario_picks.PickNotFound as e:
        detail = {
            "set_changed": "이번 주 시나리오가 새로 바뀌었습니다. 화면을 새로고침해 주세요.",
            "no_set": "이번 주 AI PICK 리포트가 아직 없습니다.",
        }.get(e.reason, "아직 준비 중인 리포트입니다. 잠시 후 다시 확인해 주세요.")
        raise HTTPException(status_code=404, detail=detail)
    except ValueError:
        raise HTTPException(status_code=400, detail="없는 시나리오 번호입니다.")
    except RuntimeError as e:
        log_hidden(logger, f"AI PICK 리포트 조회 ({market}, #{idx}, {mode})", e)
        raise HTTPException(status_code=503, detail="리포트를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.")


@router.get("/modes")
def list_modes():
    """직접 시나리오의 분석 모드 + 모델 목록. 모드별 항목은 `DIRECT_ANALYSIS_MODES` (AI PICK 과 다르다)."""
    return {
        "modes":  {k: v for k, v in DIRECT_ANALYSIS_MODES.items()},
        "models": list(MODEL_OPTIONS.keys()),
    }


# ── 제거된 엔드포인트 ─────────────────────────────────────────────────────────
#
#   POST /api/macro/daily-brief — 화면이 부르지 않는 두 번째 데일리 브리프라 지웠다.
#        화면의 '전날 브리핑' 은 /api/reports/daily-brief (services/daily_report.py) 다.
#
#   POST /api/macro/analyst-feedback/auto — 포트폴리오 AI 피드백. 운영자 결정 2026-12-08 로 지웠다:
#        사용자 보유(섹터 비중·베타·당일 등락)를 넣고 AI 가 '점검해 볼 점' 을 쓰는 것은 특정인의 개별
#        사정을 반영한 투자판단 조언(자본시장법 제6조 투자자문업, 대법원 2018도4413)에 가깝다. 저장돼
#        있던 사용자별 결과(analysis_cache 'analyst_feedback')는 기동 정비가 지운다
#        (`db/schema.purge_analyst_feedback`).
