"""
services/ledger_prewarm.py
──────────────────────────
수집기(Cloud Scheduler 20분 주기, `/api/internal/collect-prices`)가 보유 종목 장부의 **느린 공용 데이터**를
미리 받아 둔다 (2026-12-04, ISSUES '보유 종목 수익률의 첫 조회 지연').

보유 종목 장부(/metrics · /equity-curve · /period-returns)는 종목마다 두 가지를 읽는다.
  · 체결가 종가 5년치 — `market_data.unadjusted_closes`. 키에 확정 세션이 들어 있어 세션이 확정될 때마다 새 키다.
  · 분할 이력 — `splits.histories` (12시간).
둘 다 공용 캐시라 한 번 받으면 모든 사용자가 같이 쓴다. 그런데 장이 확정된 뒤 **첫 사용자**가 그 출처 호출을
기다렸다 (로컬 실측: 미국 7종목 분할 이력 4.2초 + 체결가 종가 4.0초).

대상은 그 시장의 원장에 나온 종목이다 — 지금 보유 먼저, 그다음 매도 완료 종목 (`portfolio_repo.ledger_tickers`).
**종목 기호만** 모은다: 누가 무엇을 가졌는지는 읽지도 남기지도 않고, 공용 캐시 키에도 종목과 시장만 들어간다
(§2.2 · §3). 수집기가 이미 보유 종목을 일봉 수집 대상에 넣는 것(`db/scheduler._held_tickers`)과 같은 성격이다.
이미 받은 키는 캐시 읽기 한 번으로 끝나므로, 매 주기 불러도 출처 호출은 세션(체결가 종가)·12시간(분할)마다
종목당 한 번이다 — 첫 사용자가 어차피 했을 호출을 먼저 할 뿐이다.

한도: 종목 수(`MAX_TICKERS`)와 시간(`BUDGET_SECONDS`). 넘으면 남은 종목은 다음 주기가 잇는다(경고로 남긴다).
실패는 경고만 — 수집 응답을 바꾸지 않고, 그 종목은 사용자가 처음 볼 때 예전처럼 받는다.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)

MAX_TICKERS = 300          # 한 시장·한 주기에 미리 받을 종목 수 상한
BUDGET_SECONDS = 60.0      # 한 주기의 시간 예산 상한 — 수집 요청 안에서 일봉 수집 뒤에 돈다. 실제 예산은 호출자가
                           # 요청 전체 한도에서 남은 시간으로 줄여 넘긴다 (`routers/internal.collect_prices`)
CHUNK = 8                  # 한 번에 공용 캐시를 묻는 종목 수 — 공용 캐시의 출처 호출 폭(8)과 같게: 한 묶음이 한 물결이라
                           # 예산을 넘기는 양이 출처 호출 한 번 길이를 넘지 않는다


def prewarm(market: str, *, max_tickers: int = MAX_TICKERS, budget_seconds: float = BUDGET_SECONDS) -> dict:
    """그 시장 원장 종목의 체결가 종가·분할 이력을 공용 캐시에 채운다. 결과 요약 dict 를 돌려준다:
    `tickers` 대상 수 · `warmed` 이번에 훑은 수 · `remaining` 시간 예산 때문에 남긴 수 · `failed_steps` 예외로
    끝난 묶음 수 · `seconds`. 종목 목록을 못 읽으면 `error: True` (경고 로그)."""
    from backend.db.portfolio_repo import ledger_tickers
    from backend.services import splits
    from backend.services.market_data import traded_close_eligible, unadjusted_closes

    t0 = time.monotonic()
    deadline = t0 + float(budget_seconds)
    try:
        tickers = ledger_tickers(market, limit=max_tickers)
    except Exception:
        logger.warning("[%s] 장부 미리 받기: 원장 종목 목록을 읽지 못했다 — 이번 주기는 건너뛴다", market,
                       exc_info=True)
        return {"tickers": 0, "warmed": 0, "remaining": None, "failed_steps": 0,
                "seconds": round(time.monotonic() - t0, 2), "error": True}

    targets = [t for t in tickers if traded_close_eligible(t) or splits.eligible(t)]
    warmed = failed = 0
    for i in range(0, len(targets), CHUNK):
        if time.monotonic() >= deadline:
            break
        chunk = targets[i:i + CHUNK]
        sp = [t for t in chunk if splits.eligible(t)]
        raw = [t for t in chunk if traded_close_eligible(t)]
        if sp:
            try:
                splits.histories(sp)
            except Exception:
                failed += 1
                logger.warning("[%s] 장부 미리 받기: 분할 이력 실패 (%s…)", market, sp[:3], exc_info=True)
        if raw:
            try:
                unadjusted_closes(raw)
            except Exception:
                failed += 1
                logger.warning("[%s] 장부 미리 받기: 체결가 종가 실패 (%s…)", market, raw[:3], exc_info=True)
        warmed += len(chunk)
    remaining = len(targets) - warmed
    secs = round(time.monotonic() - t0, 2)
    if remaining:
        logger.warning("[%s] 장부 미리 받기: 시간 예산 %.0f초를 넘겨 %d종목을 다음 주기로 넘긴다",
                       market, budget_seconds, remaining)
    logger.info("[%s] 장부 미리 받기: %d/%d종목 (%.1f초)", market, warmed, len(targets), secs)
    return {"tickers": len(targets), "warmed": warmed, "remaining": remaining, "failed_steps": failed,
            "seconds": secs}
