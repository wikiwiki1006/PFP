"""
services/scenario_picks.py
──────────────────────────
시장 시나리오(/macro) 화면의 **AI PICK** — 이번 주 프리셋 8개마다 '전체' · '심층 분석' 리포트를
서버가 미리 만들어 두고, 사용자는 기다리지 않고 바로 본다 (운영자 요청 2026-12-02).

  매주 월요일  services/scenario_presets 가 시장별 8개 세트를 만든다 (00:00 KST)
     ↓
  POST /api/internal/pregen-scenario-reports (Cloud Scheduler 가 여러 번 부른다)
     한 번의 호출이 '아직 없는 리포트' 중 시간 예산 안에서 몇 개만 만들고, 남은 수를 답한다.
     2시장 × 8개 × 2모드 = 32개를 한 요청에 다 돌리지 않는다 — Cloud Run 요청 한도(600초)를 넘는다.
     ↓
  common_cache `scenario_pick_report:v1:{시장}:{세트 id}:{번호}:{모드}`
     ↓
  GET /api/macro/picks                 → 8개 + 모드별 준비 상태 (ready · pending · failed)
  GET /api/macro/picks/{번호}/report    → 저장된 리포트 (없으면 404 — 지어내지 않는다)

규칙:
  · 공용 데이터다 (§2.2). 입력은 프리셋 문장과 **시장 대표 종목**(REPRESENTATIVE_TICKERS)뿐 —
    누구의 보유 종목도 쓰지 않는다. 개인 데이터가 없으므로 common_cache 에 둔다.
  · 시장은 키에 들어간다 (§2.1). 세트 id 에는 주와 프리셋 문장의 해시가 들어간다 — 같은 주에 세트를
    다시 만들면(force) 옛 리포트가 새 제목 밑에 붙지 않는다.
  · 비용이 나가는 경로라 관리자 스위치 `ai_enabled` 를 지난다 — 호출자(routers/internal)가 본다.
  · 실패는 값으로 저장하지 않는다 (§2.3). 에이전트 하나라도 오류면 저장하지 않고, 다음 호출이 다시
    만든다. 같은 항목이 `FAIL_LIMIT` 번 실패하면 그 세트에서는 그만 만든다(비용) — 화면은 '준비하지
    못했어요' 로 그 사실을 그대로 보인다.
  · 같은 항목을 두 인스턴스가 동시에 만들지 않는다 — common_cache 의 lease 행 (shared_cache 와 같은 방식).
  · **뉴스 근거 없이 만들지 않는다** (2026-12-08). 공용 결과라 3주 동안 모두가 같은 것을 본다. 뉴스 검색이
    (재시도 뒤에도) 실패하면 에이전트를 부르기 **전에** 멈추고(모델 비용 0) 실패로 센다 — 다음 호출이 다시
    시도한다. 마지막 기회(`FAIL_LIMIT` 번째)에는 근거 없이라도 만들고, 결과 머리에 그 사실을 적는다
    (`news_unavailable` · `news_notice`) — '준비하지 못했어요' 보다 표시된 결과가 낫다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_VERSION = "v1"
KEY_PREFIX = "scenario_pick_report"      # shared_cache.OTHER_CACHE_PREFIXES 에 들어 있다 (만료 행 정리)

# 화면의 두 모드. 분석 범위는 둘 다 '전체'(에이전트 9개), 등급만 다르다 — 화면의 '직접 작성' 쪽
# '분석 모드: 전체' + '분석 등급: 기본 분석 / 심층 분석' 과 같은 조합이다.
PICK_MODES: dict[str, dict[str, str]] = {
    "full": {"mode": "full", "model": "haiku", "label": "전체"},
    "deep": {"mode": "full", "model": "sonnet", "label": "심층 분석"},
}
MODE_ORDER = ("full", "deep")       # 만드는 순서 — 싸고 빠른 '전체' 를 먼저 다 채운다

# 분석 대상 종목 — 시장 대표 대형주 (업종이 겹치지 않게). 종목별 영향 에이전트가 '지정된 종목
# 없음' 을 받으면 예시 JSON 의 티커를 지어 쓸 수 있어 비워 두지 않는다.
REPRESENTATIVE_TICKERS: dict[str, list[str]] = {
    "US": ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "JPM", "XOM", "LLY"],
    "KR": ["005930.KS", "000660.KS", "373220.KS", "005380.KS",
           "207940.KS", "105560.KS", "035420.KS", "329180.KS"],
}

# 저장 수명. 세트는 매주 바뀌지만, 다음 주 프리셋 생성이 실패하면 화면은 지난 세트를 계속 보인다
# (scenario_presets.MAX_AGE_DAYS 까지) — 그 동안 리포트도 남아 있게 3주.
_STORE_TTL = 21 * 24 * 3600
FAIL_LIMIT = 3
# 만드는 중 표식. 한 호출의 예산(routers/internal 의 _PREGEN_BUDGET_SECONDS)보다 넉넉히 —
# 잡은 인스턴스가 죽으면 이 시간이 지나 다음 호출이 다시 잡는다.
_LEASE_SECONDS = 900
# 한 건에 걸리는 시간 어림 (초). 남은 예산이 이보다 짧으면 새로 시작하지 않는다 — 시작했다가
# 한도에서 끊기면 그때까지 쓴 비용이 그대로 버려진다. 2026-12-02 로컬 실측(한국 1건씩): 전체 75초
# (haiku 16회 · 입력 39k · 출력 13k 토큰), 심층 분석 102초 (sonnet 8회 · 입력 28k · 출력 7k + haiku 8회).
# 두 건을 같이 돌리면 느려질 수 있어 1.5배 넘게 잡는다.
EST_SECONDS = {"full": 120.0, "deep": 180.0}
# 동시에 만드는 수. 한 건이 에이전트 최대 6개를 병렬로 부르므로 2건이면 Anthropic 동시 12요청.
WORKERS = 2

# 준비 상태 응답 캐시 (프로세스). 리포트는 몇 분에 한 번 생기므로 짧게.
_STATUS_TTL = 60.0
_status_cache: dict[tuple[str, str], tuple[float, dict]] = {}
# 리포트 본문 캐시 — 한 번 저장된 키의 값은 바뀌지 않는다 (세트 id 가 다르면 키가 다르다).
_REPORT_CACHE_MAX = 64
_report_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()


class PickGenerationError(RuntimeError):
    """리포트를 만들었지만 쓸 수 없다 (에이전트 오류·판정 파싱 실패). 저장하지 않는다."""


# ── 키 ───────────────────────────────────────────────────────────────────────

def set_id(preset_set: dict) -> str:
    """세트 식별자 — '2026-11-30-1a2b3c4d' (주 + 프리셋 문장 해시)."""
    prompts = [str(p.get("prompt", "")) for p in preset_set.get("presets") or []]
    h = hashlib.sha1(json.dumps(prompts, ensure_ascii=False).encode("utf-8")).hexdigest()[:8]
    return f"{preset_set.get('week_of')}-{h}"


def report_key(market: str, sid: str, idx: int, mode: str) -> str:
    return f"{KEY_PREFIX}:{_VERSION}:{market}:{sid}:{idx}:{mode}"


def fail_key(market: str, sid: str, idx: int, mode: str) -> str:
    # 첫 마디가 같아 만료 행 정리에 같이 걸린다.
    return report_key(market, sid, idx, mode) + "::fails"


def _lease_name(market: str, sid: str, idx: int, mode: str) -> str:
    return report_key(market, sid, idx, mode)


# ── DB (common_cache) ────────────────────────────────────────────────────────

def _present(keys: list[str]) -> Optional[dict[str, Any]]:
    """keys 중 살아 있는 행. {키: 값} — 리포트 본문은 읽지 않는다(수십 KB × 16), 실패 횟수 행만 값을.

    DB 를 못 읽으면 None — '없음'(빈 dict)과 구별한다. 모르면 만들지 않는다 (§2.3).
    """
    from backend.db import get_conn, is_available
    from backend.db.jsonb import decode_jsonb
    if not keys:
        return {}
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT cache_type,
                              CASE WHEN right(cache_type, 7) = '::fails' THEN data ELSE NULL END
                         FROM common_cache
                        WHERE cache_type = ANY(%s)
                          AND (expires_at IS NULL OR expires_at > NOW())""",
                    (list(keys),),
                )
                rows = cur.fetchall()
        return {r[0]: (decode_jsonb(r[1]) if r[1] is not None else True) for r in rows}
    except Exception as e:
        logger.warning("AI PICK 준비 상태를 DB 에서 읽지 못했다: %s", e)
        return None


def _load(key: str) -> Optional[Any]:
    from backend.db.market_cache import get_common
    return get_common(key)


def _save(key: str, value: Any) -> bool:
    from backend.db.market_cache import save_common_many
    return save_common_many([(key, value, _STORE_TTL)])


def _fail_count(v: Any) -> int:
    try:
        return int(v.get("count", 0)) if isinstance(v, dict) else 0
    except (TypeError, ValueError):
        return 0


def _record_failure(market: str, sid: str, idx: int, mode: str, reason: str) -> int:
    """실패 횟수 +1 (값 자리는 건드리지 않는다). 새 횟수. 기록 실패는 경고만 — 다음 호출이 또 시도한다."""
    k = fail_key(market, sid, idx, mode)
    cur = _present([k]) or {}
    n = _fail_count(cur.get(k)) + 1
    from backend.db.market_cache import save_common_many
    if not save_common_many([(k, {"count": n, "last_reason": reason[:300],
                                  "at": datetime.now().astimezone().isoformat(timespec="seconds")},
                              _STORE_TTL)]):
        logger.warning("[%s] AI PICK 실패 횟수를 기록하지 못했다 (%s #%d %s)", market, sid, idx, mode)
    return n


# ── 세트 ─────────────────────────────────────────────────────────────────────

def _served(market: str, *, fresh: bool, now: Optional[datetime] = None) -> Optional[dict]:
    """화면에 보이는 프리셋 세트 (scenario_presets 와 같은 고르기). 없으면 None."""
    from backend.services import scenario_presets
    return scenario_presets.served_set(market, now=now, fresh=fresh)


def _items(market: str, preset_set: dict) -> list[tuple[str, str, int, str, dict]]:
    sid = set_id(preset_set)
    return [(market, sid, i, mode, p)
            for i, p in enumerate(preset_set.get("presets") or [])
            for mode in MODE_ORDER]


# ── 조회 (화면) ──────────────────────────────────────────────────────────────

def picks_view(market: str, *, now: Optional[datetime] = None) -> dict:
    """GET /api/macro/picks 응답. 프리셋 응답(current_presets)에 세트 id 와 모드별 준비 상태를 더한다.

    `reports`: 프리셋 순서대로 [{"full": 상태, "deep": 상태}] — 상태는 ready · pending · failed.
      기본 프리셋(만든 세트가 없음)이면 None — 미리 만든 리포트가 없다.
    `status_error`: 준비 상태를 확인하지 못했다 (DB). 이때 `reports` 는 None — '준비 중' 으로 꾸미지 않는다.
    """
    from backend.services import scenario_presets
    base = scenario_presets.current_presets(market, now=now)
    out = {**base, "set_id": None, "reports": None, "status_error": False,
           "modes": [{"key": k, "label": PICK_MODES[k]["label"]} for k in MODE_ORDER],
           "tickers": REPRESENTATIVE_TICKERS.get(market, [])}
    if base.get("source") != "generated":
        return out
    chosen = _served(market, fresh=False, now=now)
    if chosen is None or chosen.get("week_of") != base.get("week_of"):
        return out
    sid = set_id(chosen)
    out["set_id"] = sid

    with _cache_lock:
        c = _status_cache.get((market, sid))
        if c is not None and time.monotonic() - c[0] < _STATUS_TTL:
            out["reports"] = c[1]
            return out

    keys: list[str] = []
    for i in range(len(chosen["presets"])):
        for m in MODE_ORDER:
            keys += [report_key(market, sid, i, m), fail_key(market, sid, i, m)]
    present = _present(keys)
    if present is None:
        out["status_error"] = True
        return out
    reports = []
    for i in range(len(chosen["presets"])):
        row = {}
        for m in MODE_ORDER:
            if report_key(market, sid, i, m) in present:
                row[m] = "ready"
            elif _fail_count(present.get(fail_key(market, sid, i, m))) >= FAIL_LIMIT:
                row[m] = "failed"
            else:
                row[m] = "pending"
        reports.append(row)
    with _cache_lock:
        _status_cache[(market, sid)] = (time.monotonic(), reports)
    out["reports"] = reports
    return out


class PickNotFound(LookupError):
    """요청한 리포트가 없다 — reason: 'no_set' · 'set_changed' · 'not_ready'."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def get_report(market: str, idx: int, mode: str, *, sid: Optional[str] = None,
               now: Optional[datetime] = None) -> dict:
    """저장된 리포트 하나. 없으면 PickNotFound, DB 를 못 읽으면 RuntimeError (호출자가 503).

    `sid` 를 주면 그 세트여야 한다 — 화면이 목록을 받은 뒤 세트가 바뀌었으면 다른 시나리오의
    리포트를 옛 제목 밑에 보이지 않게 'set_changed' 로 거절한다.
    """
    if mode not in PICK_MODES:
        raise ValueError("mode")
    chosen = _served(market, fresh=False, now=now)
    if chosen is None:
        raise PickNotFound("no_set")
    cur = set_id(chosen)
    if sid is not None and sid != cur:
        raise PickNotFound("set_changed")
    presets = chosen["presets"]
    if not 0 <= idx < len(presets):
        raise ValueError("idx")
    key = report_key(market, cur, idx, mode)
    with _cache_lock:
        hit = _report_cache.get(key)
    if hit is None:
        # 본문부터 읽는다 — 화면은 준비 상태가 ready 인 리포트만 열므로 대개 여기서 끝난다 (DB 한 번).
        # 예전에는 있는지(_present) 먼저 묻고 본문을 다시 읽어 늘 두 번이었다. `_load` 는 '없음' 과
        # 'DB 를 못 읽음' 을 둘 다 None 으로 주므로, 못 받았을 때만 _present 로 둘을 가른다 (§2.3).
        hit = _load(key)
        if hit is None:
            if _present([key]) is None:
                raise RuntimeError("DB 를 읽지 못했다")
            raise PickNotFound("not_ready")
        if not isinstance(hit, dict) or not isinstance(hit.get("result"), dict):
            # 방금 만료됐거나 모양이 다르다 — 없는 것으로 (값을 지어내지 않는다).
            raise PickNotFound("not_ready")
        with _cache_lock:
            if len(_report_cache) >= _REPORT_CACHE_MAX:
                _report_cache.pop(next(iter(_report_cache)))
            _report_cache[key] = hit
    p = presets[idx]
    return {
        "market": market, "set_id": cur, "idx": idx, "mode": mode,
        "mode_label": PICK_MODES[mode]["label"],
        "title": p.get("title"), "basis": p.get("basis"),
        "week_of": chosen.get("week_of"),
        "generated_at": hit.get("generated_at"),
        "tickers": hit.get("tickers") or [],
        "result": hit["result"],
    }


# ── 생성 ─────────────────────────────────────────────────────────────────────

def _run_agents(**kw) -> list[dict]:
    from backend.services.ai_analysis import run_macro_agents
    return run_macro_agents(**kw)


def generate_one(market: str, preset: dict, mode: str,
                 should_cancel: Optional[Callable[[], bool]] = None,
                 require_news: bool = True) -> dict:
    """한 건 만들기. 저장할 값(dict) 또는 예외 — PickGenerationError(쓸 수 없는 결과) · JobCancelled(한도).

    `require_news` 면 뉴스 검색이 실패했을 때 에이전트를 부르기 전에 PickGenerationError (모듈 docstring).
    """
    from backend.services.ai_analysis import (NewsUnavailable, parse_ticker_impacts,
                                              parse_verdict_cards, scenario_news_fields)
    cfg = PICK_MODES[mode]
    tickers = list(REPRESENTATIVE_TICKERS[market])
    event = str(preset["prompt"])
    try:
        agents = _run_agents(event=event, tickers=tickers, model_key=cfg["model"], mode=cfg["mode"],
                             should_cancel=should_cancel, market=market, require_news=require_news)
    except NewsUnavailable as e:
        raise PickGenerationError(f"뉴스 검색 실패 — 근거 없이 만들지 않는다 ({e})") from e
    bad = [a for a in agents if not a.get("ok")]
    if bad:
        raise PickGenerationError(
            "에이전트 오류: " + "; ".join(f"{a.get('id')} {str(a.get('text'))[:120]}" for a in bad))
    verdict_cards = ticker_impacts = None
    for ag in agents:
        if ag.get("id") == 9:
            verdict_cards = parse_verdict_cards(ag.get("text") or "")
        if ag.get("id") == 8:
            ticker_impacts = parse_ticker_impacts(ag.get("text") or "")
    if not verdict_cards:
        raise PickGenerationError("최종 판정을 읽지 못했다")
    if not ticker_impacts:
        raise PickGenerationError("종목별 영향을 읽지 못했다")
    return {
        "result": {"event": event, "agents": agents,
                   "verdict_cards": verdict_cards, "ticker_impacts": ticker_impacts,
                   **scenario_news_fields(agents)},
        "tickers": tickers,
        "model": cfg["model"],
        "analysis_mode": cfg["mode"],
    }


def pregenerate(markets: list[str], *, deadline: float,
                clock: Callable[[], float] = time.monotonic,
                workers: int = WORKERS, max_items: Optional[int] = None,
                now: Optional[datetime] = None) -> dict:
    """아직 없는 AI PICK 리포트를 `deadline`(clock 기준) 안에서 만든다. 결과 요약 dict.

    한 건을 시작하기 전에 남은 시간이 그 모드의 어림(EST_SECONDS)보다 짧으면 시작하지 않는다.
    이미 시작한 건은 deadline 을 넘으면 취소 신호로 멈추고 저장하지 않는다 (다음 호출이 다시 만든다).

    status: "ok"(이번 세트의 리포트가 다 있다 / 만들 것이 없다) · "partial"(남은 것이 있다) ·
            "db_unavailable"(준비 상태를 몰라 아무것도 만들지 않았다).
    """
    from backend.db.market_cache import release_lease, try_lease
    from backend.services.job_store import JobCancelled

    t0 = clock()
    summary: dict[str, Any] = {"status": "ok", "generated": 0, "failed": 0, "interrupted": 0,
                               "busy": 0, "remaining": 0, "markets": {}}
    todo: list[tuple[str, str, int, str, dict]] = []
    prior_fails: dict[str, int] = {}     # 리포트 키 → 지금까지 실패 횟수 (마지막 기회만 근거 없이 만든다)
    for mk in markets:
        chosen = _served(mk, fresh=True, now=now)
        if chosen is None:
            summary["markets"][mk] = {"status": "no_set"}
            continue
        items = _items(mk, chosen)
        keys = []
        for (_m, sid, i, mode, _p) in items:
            keys += [report_key(mk, sid, i, mode), fail_key(mk, sid, i, mode)]
        present = _present(keys)
        if present is None:
            logger.error("[%s] AI PICK 사전 생성: 준비 상태를 읽지 못해 만들지 않는다", mk)
            summary["markets"][mk] = {"status": "db_unavailable"}
            summary["status"] = "db_unavailable"
            continue
        missing = [it for it in items if report_key(mk, it[1], it[2], it[3]) not in present]
        for it in missing:
            prior_fails[report_key(mk, it[1], it[2], it[3])] = _fail_count(
                present.get(fail_key(mk, it[1], it[2], it[3])))
        given_up = [it for it in missing
                    if _fail_count(present.get(fail_key(mk, it[1], it[2], it[3]))) >= FAIL_LIMIT]
        summary["markets"][mk] = {"status": "ok", "set_id": set_id(chosen),
                                  "total": len(items), "ready": len(items) - len(missing),
                                  "given_up": len(given_up)}
        todo += [it for it in missing if it not in given_up]

    # 순서: 모드(전체 먼저) → 번호 → 시장. 두 시장이 번갈아 채워진다.
    todo.sort(key=lambda it: (MODE_ORDER.index(it[3]), it[2], markets.index(it[0])))
    if max_items is not None:
        todo_run = todo[:max_items]
    else:
        todo_run = todo
    if not todo_run:
        summary["remaining"] = len(todo)
        if summary["status"] == "ok" and todo:
            summary["status"] = "partial"
        return summary

    queue = list(todo_run)
    qlock = threading.Lock()
    done_keys: set[str] = set()
    should_stop = lambda: clock() > deadline  # noqa: E731

    def _next():
        with qlock:
            while queue:
                it = queue[0]
                if clock() + EST_SECONDS[it[3]] > deadline:
                    # 이 모드는 시간이 모자란다. 더 짧은 모드가 뒤에 있으면 그것을 고른다.
                    alt = next((x for x in queue if clock() + EST_SECONDS[x[3]] <= deadline), None)
                    if alt is None:
                        return None
                    queue.remove(alt)
                    return alt
                return queue.pop(0)
            return None

    def _bump(field: str) -> None:
        with qlock:
            summary[field] += 1

    def _work():
        while True:
            it = _next()
            if it is None:
                return
            mk, sid, idx, mode, preset = it
            key = report_key(mk, sid, idx, mode)
            token = uuid.uuid4().hex
            got = try_lease(_lease_name(mk, sid, idx, mode), _LEASE_SECONDS, token)
            if got is None:
                logger.error("[%s] AI PICK: DB 를 쓸 수 없어 만들지 않는다 (#%d %s)", mk, idx, mode)
                _bump("busy")
                continue
            if not got:
                logger.info("[%s] AI PICK #%d %s: 다른 쪽이 만드는 중 — 건너뜀", mk, idx, mode)
                _bump("busy")
                continue
            try:
                # 표식을 잡은 사이에 남이 다 만들고 풀었을 수 있다 — 다시 본다 (두 번 만들지 않게).
                again = _present([key])
                if again is None or key in again:
                    if again is not None:
                        with qlock:
                            done_keys.add(key)
                    continue
                t1 = time.monotonic()
                # 마지막 기회(이번이 FAIL_LIMIT 번째)에는 뉴스 근거 없이라도 만들고 표시한다.
                require_news = prior_fails.get(key, 0) < FAIL_LIMIT - 1
                try:
                    value = generate_one(mk, preset, mode, should_cancel=should_stop,
                                         require_news=require_news)
                except JobCancelled:
                    logger.warning("[%s] AI PICK #%d %s: 시간 한도에서 끊겼다 — 저장하지 않고 다음 호출에 넘긴다",
                                   mk, idx, mode)
                    _bump("interrupted")
                    continue
                except Exception as e:
                    n = _record_failure(mk, sid, idx, mode, str(e))
                    logger.error("[%s] AI PICK #%d %s 생성 실패 (%d/%d, %.0f초): %s", mk, idx, mode, n,
                                 FAIL_LIMIT, time.monotonic() - t1, e,
                                 exc_info=not isinstance(e, PickGenerationError))
                    _bump("failed")
                    continue
                secs = round(time.monotonic() - t1, 1)
                value.update({"market": mk, "set_id": sid, "idx": idx, "mode": mode,
                              "title": preset.get("title"), "elapsed_s": secs,
                              "generated_at": datetime.now().astimezone().isoformat(timespec="minutes")})
                if not _save(key, value):
                    logger.error("[%s] AI PICK #%d %s: 만들었지만 저장하지 못했다", mk, idx, mode)
                    _record_failure(mk, sid, idx, mode, "저장 실패")
                    _bump("failed")
                    continue
                logger.info("[%s] AI PICK #%d %s 저장 (%s, %.0f초): %s", mk, idx, mode, sid, secs,
                            preset.get("title"))
                with qlock:
                    done_keys.add(key)
                _bump("generated")
            finally:
                release_lease(_lease_name(mk, sid, idx, mode), token)

    n_workers = max(1, min(workers, len(todo_run)))
    with ThreadPoolExecutor(max_workers=n_workers, thread_name_prefix="scenario-pick") as pool:
        for f in [pool.submit(_work) for _ in range(n_workers)]:
            f.result()

    with _cache_lock:
        for mk in markets:
            for k in [k for k in _status_cache if k[0] == mk]:
                _status_cache.pop(k, None)

    summary["remaining"] = sum(1 for it in todo if report_key(it[0], it[1], it[2], it[3]) not in done_keys)
    if summary["status"] == "ok" and summary["remaining"]:
        summary["status"] = "partial"
    summary["elapsed_s"] = round(clock() - t0, 1)
    return summary
