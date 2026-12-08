"""
routers/reports.py
───────────────────
데일리 브리프 · LENS 종목 레포트 · 산업 레포트 API.
레포트를 DB(reports 테이블)에 저장.
백그라운드 잡 시스템: POST → job_id 즉시 반환, 완료 후 GET /job/{id} 폴링.
"""
from __future__ import annotations

import logging
import re
import threading
import uuid
from datetime import date, datetime, timezone

from backend.routers._errors import log_hidden, user_sentence
from backend.services.markets import market_param
from backend.services.auth import (ai_feature_user, current_user,
                                   enforce_deep_limit, resolve_model_tier)
from fastapi import Depends, APIRouter, HTTPException
from pydantic import BaseModel

from backend.services.job_store import JobCancelled, JobStore
from backend.db.portfolio_repo import get_holdings, get_trade_log
from backend.db.reports_repo import (
    save_report, list_reports, get_report_content,
    find_fresh_shared_report, find_daily_brief, find_intraday_brief, SHARED_TTL_HOURS,
)
from backend.services.report_writer import (industries_for, industry_meta, report_data_version,
                                            write_equity_report, write_industry_report)
from backend.services.daily_report import (brief_fingerprint, brief_session_date,
                                           generate_daily_report, session_label)
from backend.services import intraday_report as intraday
from backend.services.intraday_report import (INTRADAY_REUSE_MIN, IntradayClosed, IntradayUnverified,
                                              generate_intraday_report)

router = APIRouter(prefix="/api/reports", tags=["reports"])

# 이 모듈에는 로거가 없었다 — 그래서 아래 실패들은 `detail=str(e)` 로 응답에만
# 실리고 로그에는 한 줄도 안 남았다 (§1.3: 로거가 없으면 먼저 만든다).
logger = logging.getLogger(__name__)

# 생성이 실패했을 때 사용자에게 보내는 문장. 원인은 로그로만 남긴다 (_errors.py).
_REPORT_FAILED = "리포트를 만드는 중 서버 오류가 났습니다. 잠시 후 다시 시도해 주세요."

# 데일리 브리프를 **만들지 않기로 한** 사유 — backend/services/daily_report.py 의
# generate_daily_report 가 사용자용 문장으로 올리는 RuntimeError 들이다. 문구가
# 바뀌면 여기 목록에서 빠져 일반 안내로 떨어진다(내부 문자열이 새지는 않는다).
_BRIEF_USER_REASONS = (
    re.compile(r"가격 데이터를 가져오지 못했습니다\."),
    # 앞은 기준일이다 — 서비스가 "2026년 09월 17일 (Thu)" 같은 표기로 적는다
    # (없으면 "기준일"). 날짜 표기가 바뀌어도 맞도록 한 줄 40자 안의 아무 글자로 둔다.
    re.compile(r"[^\n]{1,40} 기준 보유 종목 등락을 하나도 구하지 못했습니다"),
)



# ── 백그라운드 잡 스토어 ──────────────────────────────────────────────────────────
# { job_id: { "status": "pending"|"done"|"error"|"cancelled", "result"?: dict, "message"?: str, "_ts": float } }

_store = JobStore(kind="reports", max_jobs=50)

# 뉴스 검색이 (재시도 뒤에도) 실패해 **뉴스 근거 없이** 만든 공용 리포트를 다른 사용자에게 다시 주는
# 시간(시간 단위). 보통 공용 리포트는 종목 24h · 산업 72h 를 그대로 재사용하는데, 근거 없는 결과가
# 그만큼 퍼지지 않게 이 시간이 지나면 새로 만든다 (2026-12-08). 짧게라도 재사용하는 것은 같은
# 실패(429 폭주) 중에 모든 요청이 다시 만들어 비용을 키우지 않으려는 것이다.
NO_NEWS_SHARED_TTL_HOURS = 1.0


def _cached_shared_result(
    report_type: str, subject_key: str, model_tier: str = "basic",
    market: str = "US",
) -> dict | None:
    """유효시간 내 공용 리포트가 있으면 잡 결과 형태로 복원해 반환.

    종목·산업 리서치는 분석 대상이 같으면 사용자와 무관하게 결과가 같다.
    최초 1인이 만든 것을 재사용해 중복 생성(LLM 비용·대기시간)을 없앤다.
    유효시간: 종목 24h / 산업 72h (reports_repo.SHARED_TTL_HOURS).
    분석 등급(basic/deep)이 일치하는 리포트만 재사용한다.
    """
    hit = find_fresh_shared_report(report_type, subject_key, model_tier, market=market)
    if not hit:
        return None
    meta = hit.get("metadata") or {}
    # 데이터·규칙이 바뀐 뒤의 옛 저장본은 재사용하지 않는다 (report_writer.REPORT_DATA_VERSION).
    try:
        saved_ver = int(meta.get("data_version") or 1)
    except (TypeError, ValueError):
        saved_ver = 1
    if saved_ver != report_data_version(report_type):
        logger.info("공용 리포트 캐시 무시 (%s %s %s) — 데이터 버전 %s ≠ 현재 %s, 새로 만든다",
                    report_type, subject_key, market, saved_ver, report_data_version(report_type))
        return None
    news_unavailable = bool(meta.get("news_unavailable", False))
    if news_unavailable and float(hit.get("age_hours") or 0.0) > NO_NEWS_SHARED_TTL_HOURS:
        logger.info("공용 리포트 캐시 무시 (%s %s %s) — 뉴스 근거 없이 만든 것이 %.1f시간 지났다, 새로 만든다",
                    report_type, subject_key, market, float(hit.get("age_hours") or 0.0))
        return None
    # 예전에 저장된 리포트는 metadata 에 sections 가 없다 → 원문에서 파싱해 복원
    sections = meta.get("sections")
    if not sections:
        try:
            from backend.services.report_writer import _parse_sections
            sections = _parse_sections(hit["content"])
        except Exception:
            sections = {}
    kind = "equity" if report_type == "equity_research" else "industry"
    warnings = meta.get("quality_warnings")
    if warnings is None:
        # 규칙 검사 이전에 저장된 리포트 — 저장본으로 검사만 다시 한다 (모델 호출 없음).
        # 고쳐 쓰지는 않는다: 캐시 재사용은 비용 0 이 약속이다.
        try:
            from backend.services.report_writer import check_report, report_facts
            facts = report_facts(meta.get("market_data")) if kind == "equity" else None
            warnings = [i["message"] for i in check_report(hit["content"] or "", kind=kind,
                                                           market=market, facts=facts)]
        except Exception:
            logger.warning("캐시 리포트 규칙 검사 실패 (%s %s) — 경고 없이 돌려준다",
                           report_type, subject_key, exc_info=True)
            warnings = None
    result = {
        "raw":            hit["content"],
        "sections":       sections,
        "file_path":      hit["filename"],
        "model_tier":     meta.get("model_tier", "basic"),
        "cache_tier":     model_tier,
        "market":         market,
        # 캐시 재사용임을 화면에서 알 수 있도록 출처 정보를 함께 내려보낸다.
        # 새로 만든 결과도 같은 키를 갖는다 (from_cache=False, cached_at=None) — 화면이
        # 키의 유무가 아니라 값으로 가르게 (Q-26).
        "from_cache":     True,
        "cached_at":      hit["created_at"],
        "generated_at":   meta.get("generated_at") or hit["created_at"],
        "cache_age_hours": hit["age_hours"],
        "cache_ttl_hours": SHARED_TTL_HOURS.get(report_type, 24),
        # 저장 당시 남은 규칙 검사 경고 (옛 저장본은 지금 다시 잰 것, 잴 수 없으면 None)
        "quality_warnings": warnings,
        "quality_repaired": bool(meta.get("quality_repaired", False)),
        # 뉴스 검색이 실패해 근거 없이 만든 리포트 (새로 만든 결과와 같은 키 — 옛 저장본은 False).
        "news_unavailable": news_unavailable,
        "title":          report_title({"type": report_type, "metadata": meta}, market),
    }
    if report_type == "equity_research":
        result.update({
            "report_type":  "equity",
            "ticker":       meta.get("ticker", subject_key),
            "company_name": meta.get("company", subject_key),
            "market_data":  meta.get("market_data"),
        })
    else:
        result.update({
            "report_type":      "industry",
            "industry_id":      meta.get("industry_id", subject_key),
            "industry_name_kr": meta.get("industry_name_kr"),
            "industry_name_en": meta.get("industry_name_en"),
        })
    return result


# ── 이력 표시용 이름 (ISSUES Q-26) ────────────────────────────────────────────────
#
# 이력 목록이 파일명(`lens_industry_Shipbuilding_&_Machinery_20261122_2357.md`,
# `daily_brief_….md`)을 그대로 보였다. 파일명은 저장 키라 사람이 읽으라고 만든 것이
# 아니다. 서버가 metadata 로 제목을 만들어 `title` 로 준다 — 화면이 파일명을 되짚어
# 추측하지 않게.

_MARKET_KO = {"US": "미국", "KR": "한국"}
_TIER_KO = {"basic": "기본", "deep": "심층"}


def _equity_names(rows: list[dict], market: str) -> dict[str, str]:
    """이력의 종목 리포트 티커 → 표시 이름. 한국은 상장 목록의 한글명(옛 리포트는
    metadata 의 회사명이 영문이다 — 'SK hynix Inc.'). 실패하면 빈 사전 + 경고."""
    tickers = sorted({(r.get("metadata") or {}).get("ticker") for r in rows
                      if r.get("type") == "equity_research"} - {None})
    if not tickers or market != "KR":
        return {}
    try:
        from backend.services.markets import name_map_for
        return name_map_for(tickers, market)
    except Exception:
        logger.warning("이력 종목명 조회 실패 (%d개) — metadata 의 회사명으로 쓴다",
                       len(tickers), exc_info=True)
        return {}


# 2026-11-25 전에 저장된 브리핑의 세션 표기는 `strftime('%a')` 라 영어 요일이다
# (`2026년 11월 23일 (Mon)`, 로캘이 C). 새 브리핑은 `daily_report.session_label` 이 한글로
# 쓴다. 이력 제목은 저장값을 그대로 보이므로 옛 행도 여기서 한글로 읽어 준다 (QA 2026-11-25).
_EN_WEEKDAY_KO = {"Mon": "월", "Tue": "화", "Wed": "수", "Thu": "목",
                  "Fri": "금", "Sat": "토", "Sun": "일"}
_EN_WEEKDAY_RE = re.compile(r"\((Mon|Tue|Wed|Thu|Fri|Sat|Sun)\)")


def _ko_weekday(session: str) -> str:
    return _EN_WEEKDAY_RE.sub(lambda m: f"({_EN_WEEKDAY_KO[m.group(1)]})", session)


# 브리핑 이력 제목의 날짜 (운영자 보고 2026-11-27: 과거 브리핑 목록에 분석 날짜가 안 보였다).
# 날짜는 **브리핑이 다룬 세션**이다 — 만든 시각이 아니다. 밤에 만든 미국 브리핑과
# 다음 날 아침에 만든 브리핑은 같은 세션을 다룬다. 찾는 순서:
#   1. metadata.session          — 2026-11-24 부터 저장 때 싣는다
#   2. 본문 첫 줄의 머리말        — `# 📊 ALPHA TERMINAL DAILY BRIEF (2026년 11월 18일 (Wed) 정산(…))`.
#                                   그 전 브리핑은 metadata 에 세션이 없어 제목이 `전날 브리핑 (미국)`
#                                   뿐이었다. 화면은 서버 제목을 먼저 쓰므로 파일명의 시각도 못 썼다.
#   3. created_at 을 그 시장 시간대(한국 KST · 미국 ET)의 날짜로 — 세션이 아니라 작성일이므로
#                                   `작성` 을 붙여 구별한다.
# 저장값은 고치지 않는다 (읽을 때 계산 — 이전 행까지 한 번에 맞는다).
_KO_DATE_RE = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")


def _session_from_text(text: str | None) -> str | None:
    """`2026년 11월 18일 (Wed)` 같은 문장 속 첫 날짜 → `session_label` 표기. 없으면 None."""
    m = _KO_DATE_RE.search(text or "")
    if not m:
        return None
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return session_label(d)


def brief_session_text(row: dict, market: str) -> str | None:
    """브리핑 이력 행이 다룬 날짜의 표기. 위 1→2→3 순. 아무것도 모르면 None."""
    meta = row.get("metadata") or {}
    if meta.get("session"):
        # 저장된 표기 그대로 (요일만 한글로) — 예전과 같은 결과.
        return _ko_weekday(str(meta["session"]))
    head = (row.get("head") or "").lstrip()
    if head:
        hit = _session_from_text(head.splitlines()[0])
        if hit:
            return hit
    created = row.get("created_at")
    if not created:
        return None
    try:
        from backend.services.market_calendar import ET, KST
        ts = created if isinstance(created, datetime) else datetime.fromisoformat(str(created))
        if ts.tzinfo is None:          # DB 는 timestamptz — 오프셋 없는 값은 UTC 로 읽는다
            ts = ts.replace(tzinfo=timezone.utc)
        local = ts.astimezone(KST if market == "KR" else ET).date()
    except Exception:
        logger.warning("브리핑 이력 created_at 을 읽지 못했다 (%r) — 제목에 날짜 없음", created,
                       exc_info=True)
        return None
    return f"{session_label(local)} 작성"


def intraday_as_of_text(row: dict, market: str) -> str | None:
    """장중 브리핑 행의 기준 시각 표기 (`2026년 12월 07일 (월) 10:32 ET`). 찾는 순서는 전날 브리핑과
    같다 — metadata.session → 본문 머리말 → created_at(그 시장 시각, `작성` 을 붙여 구별). 모르면 None."""
    meta = row.get("metadata") or {}
    if meta.get("session"):
        return str(meta["session"])
    hit = intraday.as_of_from_text((row.get("head") or "")[:400])
    if hit:
        return hit
    created = row.get("created_at")
    if not created:
        return None
    try:
        ts = created if isinstance(created, datetime) else datetime.fromisoformat(str(created))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    except Exception:
        logger.warning("장중 브리핑 이력 created_at 을 읽지 못했다 (%r) — 제목에 시각 없음", created,
                       exc_info=True)
        return None
    return f"{intraday.as_of_label(market, ts)} 작성"


def report_title(row: dict, market: str, names: dict[str, str] | None = None) -> str:
    """이력 한 줄의 사람이 읽는 제목. 모르는 종류는 파일명 그대로."""
    meta = row.get("metadata") or {}
    kind = row.get("type")
    if kind == "equity_research":
        t = meta.get("ticker")
        name = (names or {}).get(t) or meta.get("company") or t or "종목"
        return f"{name} 종목 리포트"
    if kind == "industry_research":
        name = (meta.get("industry_name_kr")
                or (industry_meta(meta.get("industry_id") or "") or {}).get("name_kr")
                or "산업")
        return f"{name} 산업 리포트"
    if kind == "daily_brief":
        title = f"전날 브리핑 ({_MARKET_KO.get(market, market)})"
        session = brief_session_text(row, market)
        return f"{title} — {session}" if session else title
    if kind == "intraday_brief":
        title = f"장중 브리핑 ({_MARKET_KO.get(market, market)})"
        at = intraday_as_of_text(row, market)
        return f"{title} — {at}" if at else title
    if kind == "macro_scenario":
        ev = str(meta.get("event") or "").strip()
        return f"매크로 시나리오 — {ev[:40]}" if ev else "매크로 시나리오"
    return row.get("name") or ""


def _size_kb(row: dict) -> float | None:
    """크기(KB). 모르면 None — 0.0 은 '빈 파일' 이라는 값이다 (§2.3).

    `size` 는 `reports_repo.list_reports` 가 준다. 그 값이 본문이 아니라 **파일명의
    길이**(`len(filename)`)였다 — 그래서 브리핑이 `size: 28`, 리포트가 `0.0 KB` 였다
    (Q-26). 고칠 곳은 저장소의 SELECT 다 (본문 바이트 수).
    """
    size = row.get("size")
    return round(size / 1024, 1) if isinstance(size, (int, float)) and size > 0 else None


def _job_set(job_id: str, data: dict, owner: str | None = None) -> None:
    _store.set(job_id, data, owner=owner)


def _job_get(job_id: str, owner: str | None = None) -> dict | None:
    return _store.get(job_id, owner=owner)


# ── 데일리 브리프 ─────────────────────────────────────────────────────────────────

# 잡 경로의 일반 실패 문장 (원인은 로그로만).
_BRIEF_FAILED = ("브리핑을 만드는 중 서버 오류가 났습니다. 잠시 후 다시 시도해 주세요. "
                 "계속되면 관리자에게 알려 주세요.")


# 같은 사용자·시장의 진행 중 브리핑에 붙는 시간 — 이만큼 갱신이 없으면 버려진 잡으로 본다.
_BRIEF_PENDING_FRESH_SEC = 600
_BRIEF_REUSED_NOTE = "같은 세션·같은 보유로 이미 만든 브리핑이 있어 새로 만들지 않고 그것을 보여 드립니다."


def _brief_start_locked(uid: str, market: str, decide):
    """`decide()` 를 사용자·시장별 트랜잭션 락 안에서 돌린다 — 동시에 두 번 눌러도 잡은 하나다.

    락은 `pg_advisory_xact_lock` 이다 (§2.2 — Neon pooler 에서는 세션 락이 요청에 붙지 않는다).
    블록 안의 잡 저장·조회는 같은 트랜잭션으로 가고, 블록이 끝나면 커밋된다. 락을 못 잡으면
    DBBusy 가 그대로 올라가 503 이다 (닫힌 쪽). DB 가 없으면(메모리 잡) 락 없이 돈다 — 그때는
    인스턴스 하나라 메모리 잡 조회로 충분하다.
    """
    from backend.db import is_available, transaction
    if not is_available():
        return decide()
    with transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"brief_start:{uid}:{market}",))
        return decide()


@router.post("/daily-brief/start")
def daily_brief_start(_auth: dict = Depends(ai_feature_user), market: str = Depends(market_param)):
    """전날 브리핑 백그라운드 잡 시작. 즉시 {job_id} — 상태는 GET /job/{job_id}.

    위의 `/daily-brief`(한 요청으로 만들어 돌려줌)를 잡으로 바꾼 것이다. 보유 종목
    **전부**의 뉴스를 찾게 되면서(2026-10) 걸리는 시간이 종목 수에 비례하게 됐는데,
    운영의 요청 경로(Firebase Hosting → Cloud Run rewrite)는 **60초**에서 끊는다.
    예전 브리핑도 평균 48초였다. 끊기면 화면은 오류를 보이는데 서버는 끝까지 만들어
    기록에 저장했다 — 실패처럼 보이는 성공이다.

    진행 중 잡에는 `pct`(0~100)·`stage`(단계 문구)가 실린다. 화면이 경과 시간으로
    진행률을 흉내 내지 않게 하려는 것이다 — 종목 수에 따라 걸리는 시간이 다르다.

    **같은 브리핑을 두 번 만들지 않는다** (운영자 요청 2026-12-07). 누를 때마다 모델을 다시 불러
    같은 날 같은 브리핑이 이력에 두 개씩 쌓였다.
      · 같은 사용자·시장의 브리핑이 이미 만들어지는 중이면 그 잡 번호를 돌려준다 (새 잡 없음).
      · 같은 기준 세션 · 같은 보유 지문(`brief_fingerprint` — 세션 마감까지의 거래)으로 만든 완전한
        브리핑이 있으면 그 본문을 담은 '완료' 잡을 돌려준다 (`result.reused = true`, 모델 호출 없음).
        세션이 넘어갔거나 그 세션까지의 거래가 바뀌었으면 새로 만든다.
    """
    uid = _auth["uid"]
    holdings = get_holdings(uid, market=market)
    # 보유 주식이 없는 것은 실패가 아니라 정상 상태다 (§2.3, 운영자 결정 2026-11-23).
    # 400 대신 200 + is_empty 로 답하고 잡을 만들지 않는다 — 브리핑할 종목이 없으면
    # 모델 호출(비용)도 없다.
    if not any(t != "CASH" for t in holdings):
        return {"job_id": None, "is_empty": True,
                "detail": "보유 종목이 없어 브리핑할 내용이 없습니다. 종목을 추가한 뒤 다시 시도해 주세요."}

    trade_log = get_trade_log(uid, market=market)
    # 재사용 열쇠 — 캘린더(한국은 시세에서 만든다)는 느릴 수 있어 락 **밖에서** 구한다 (§2.2).
    # 못 구하면 재사용만 건너뛴다: 생성 경로가 같은 캘린더를 다시 묻고, 실패하면 사유를 보인다.
    reuse_key: dict | None = None
    try:
        ref = brief_session_date(market)
        reuse_key = {"session_date": ref.isoformat(),
                     "holdings_sig": brief_fingerprint(trade_log, market, ref)}
    except Exception as e:
        logger.warning("전날 브리핑 재사용 확인을 건너뛴다 (%s): %s", market, e)

    tag = {"brief_market": market}     # 진행 중 잡을 찾는 표식 — 갱신마다 싣는다 (find_pending)

    def _decide() -> tuple[str, str]:
        pending = _store.find_pending(uid, tag, _BRIEF_PENDING_FRESH_SEC)
        if pending:
            return "joined", pending
        jid = str(uuid.uuid4())
        row = find_daily_brief(uid, market, **reuse_key) if reuse_key else None
        if row is not None:
            meta = row.get("metadata") or {}
            _job_set(jid, {"status": "done", "result": {
                "report": row["content"], "file_path": row["filename"],
                "logs": [_BRIEF_REUSED_NOTE],
                "title": report_title({"type": "daily_brief", "metadata": meta}, market),
                "market": market, "session": meta.get("session"), "saved": True,
                "reused": True, "created_at": row.get("created_at"),
            }}, owner=uid)
            return "reused", jid
        _job_set(jid, {"status": "pending", "pct": 0, "stage": "준비 중", **tag}, owner=uid)
        return "new", jid

    how, job_id = _brief_start_locked(uid, market, _decide)
    if how != "new":
        logger.info("전날 브리핑 %s (%s) — 새로 만들지 않음 job=%s", how, market, job_id[:8])
        return {"job_id": job_id, "reused": how == "reused", "joined": how == "joined"}
    should_cancel = _store.cancel_token(job_id)

    def _progress(pct: int, stage: str) -> None:
        # pending 일 때만 바꾼다 — 취소된 잡을 진행 중으로 되살리지 않는다.
        _store.update_if(job_id, "pending", {"status": "pending", "pct": pct, "stage": stage, **tag})

    def _run() -> None:
        logs: list[str] = []
        try:
            # 원장을 같이 넘긴다 — 브리핑은 그 세션 마감의 보유로 손익을 잰다 (지금 보유로 재면
            # 세션 뒤에 산 종목·판 뒤 수량이 전날 손익에 들어갔다, QA 2026-11-30).
            # 분할 전 거래는 지금 단위로 (운영자 결정 2026-12-04, `splits.view`) — 시세와 같은 단위.
            from backend.services import splits as _splits
            _sv = _splits.view(holdings, market, trade_log=trade_log)
            report, _price_data = generate_daily_report(_sv.holdings, logs.append, market,
                                                        on_progress=_progress,
                                                        trade_log=_sv.trades)
            # 취소한 브리핑은 기록에 남기지 않는다.
            if should_cancel():
                return
            date_str = datetime.now().strftime("%Y%m%d_%H%M")
            # 파일명에 시장을 넣는다. 화면은 이 이름으로 PDF 를 저장하는데, 미·한 브리핑이
            # 둘 다 `daily_brief_20261122_2352.pdf` 였다 (Q-26). 앞머리 `daily_brief_` 는
            # 그대로 둔다 — `/daily-brief/file/{filename}` 이 그걸로 종류를 가른다.
            filename = f"daily_brief_{market}_{date_str}.md"
            session = (_price_data or {}).get("__date")
            meta = {"user_id": uid, "session": session}
            # 재사용 열쇠는 **실제로 다룬 세션**으로 다시 잰다 (시작과 생성 사이에 세션이 넘어갈 수 있다).
            # 등락을 못 구한 종목이 있거나 섹션 2 의 공용 종목 요약을 못 만든 종목이 있거나(`__why_failed`)
            # 섹션 3 빅 이벤트를 못 만들었으면(`__shared_failed` — 실패·ai_enabled 꺼짐) complete=false —
            # 그 브리핑은 다시 쓰지 않는다 (다시 누르면 빠진 부분을 새로 만든다).
            try:
                s_iso = (_price_data or {}).get("__session")
                if s_iso:
                    meta.update(session_date=s_iso,
                                holdings_sig=brief_fingerprint(trade_log, market, date.fromisoformat(s_iso)),
                                complete=not (_price_data or {}).get("__missing")
                                and not (_price_data or {}).get("__why_failed")
                                and not (_price_data or {}).get("__shared_failed"))
            except Exception as e:
                logger.warning("전날 브리핑 재사용 열쇠를 기록하지 못했다 (%s) — 이 브리핑은 재사용되지 않는다: %s",
                               market, e)
            saved = save_report(filename, report, report_type="daily_brief",
                                metadata=meta, user_id=uid, market=market) is not None
            if not saved:
                # save_report 는 실패를 로그만 남기고 None 을 준다. 잡은 '완료' 로 끝나는데
                # 이력에는 없다 — 2026-11-23 실측(DB 교착). 결과에 적어 화면이 알게 한다 (§2.3).
                logger.warning("데일리 브리프를 이력에 저장하지 못했다 (%s, %s)", market, filename)
            # price_data 는 싣지 않는다 — 화면이 쓰지 않고, 잡 결과는 JSON 으로 저장된다.
            result = {"report": report, "file_path": filename, "logs": logs,
                      "title": report_title({"type": "daily_brief", "metadata": meta}, market),
                      "market": market, "session": session, "saved": saved}
            if not _store.update_if(job_id, "pending", {"status": "done", "result": result}):
                logger.info("데일리 브리프 잡 %s: 완료 시점에 이미 pending 이 아니다(취소)", job_id)
        except Exception as e:
            # 만들지 않기로 한 사유(서비스가 사용자용 문장으로 올린 것)는 그대로,
            # 그 밖은 일반 안내 — 원인은 로그로만 (§1.3, _errors.py).
            reason = user_sentence(e, _BRIEF_USER_REASONS) if isinstance(e, RuntimeError) else None
            if reason is not None:
                logger.warning("데일리 브리프를 만들지 않았다 (%s): %s", market, reason)
                message = reason
            else:
                log_hidden(logger, f"데일리 브리프 잡 ({market})", e)
                message = _BRIEF_FAILED
            _store.update_if(job_id, "pending", {"status": "error", "message": message})

    threading.Thread(target=_run, daemon=True, name=f"daily-brief-{job_id[:8]}").start()
    return {"job_id": job_id}


#: 브리핑 기록에 함께 싣는 종류 → 응답의 `kind` (장중 브리핑 2026-12-07)
_BRIEF_KINDS = {"daily_brief": "daily", "intraday_brief": "intraday"}


@router.get("/daily-brief/history")
def daily_brief_history(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """전날·장중 브리핑 기록 — 둘이 섞여 최신순, 행마다 `kind`('daily'|'intraday')."""
    uid = _auth["uid"]
    rows = list_reports(uid, report_type=tuple(_BRIEF_KINDS), limit=20, market=market)
    # `title`·`created_at`·`size_kb` 를 더했다 (Q-26 — 목록이 파일명과 `size: 28` 을
    # 보였다). `size` 는 바이트, 모르면 None.
    return [{"name": r["name"], "path": r["name"],
             "title": report_title(r, market),
             "created_at": r.get("created_at"),
             "size": r.get("size") or None,
             "size_kb": _size_kb(r),
             "market": market,
             "kind": _BRIEF_KINDS.get(r.get("type") or "daily_brief", "daily")} for r in rows]


@router.get("/daily-brief/file/{filename}")
def get_daily_brief_file(filename: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """기록에서 연 브리핑 본문 — 전날(`daily_brief_`)·장중(`intraday_brief_`) 둘 다. 남의 것은 404."""
    kind = next((k for k in _BRIEF_KINDS if filename.startswith(k + "_")), None)
    if kind is None:
        raise HTTPException(status_code=400, detail="잘못된 파일명")
    content = get_report_content(filename, _auth["uid"])
    if content is None:
        raise HTTPException(status_code=404, detail="파일 없음")
    # 제목은 이력 목록의 `title` 과 같은 규칙이다 — 기준 세션(시각)은 본문 머리말에서 읽는다.
    return {"content": content, "name": filename, "kind": _BRIEF_KINDS[kind],
            "title": report_title({"type": kind, "head": content[:400]}, market)}


# ── 장중 브리핑 (운영자 요청 2026-12-07) ──────────────────────────────────────────

_INTRADAY_PENDING_FRESH_SEC = 600
_INTRADAY_STATUS_FAILED = "장 상태를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."


@router.get("/intraday-brief/status")
def intraday_brief_status(market: str = Depends(market_param)):
    """그 시장 정규장 상태 — 화면이 장중 브리핑 버튼을 보일지 정한다. 로그인 불필요(공개 달력 정보).

    `{"market", "open", "status": pre|open|post|closed, "closes_at": ISO|null}`. 휴일 확인(벤치마크
    시세)은 하지 않는다 — 한국 평일 공휴일에는 버튼이 보일 수 있고, 누르면 시작 엔드포인트가 이유를
    말한다. 캘린더가 실패하면 `open:false` 로 위장하지 않고 503 이다 (§2.3).
    """
    try:
        return intraday.intraday_status(market)
    except Exception as e:
        log_hidden(logger, f"장중 브리핑 상태 ({market})", e)
        raise HTTPException(status_code=503, detail=_INTRADAY_STATUS_FAILED)


def _intraday_start_locked(uid: str, market: str, decide):
    """`_brief_start_locked` 의 장중판 — 같은 규칙(사용자·시장별 `pg_advisory_xact_lock`, §2.2), 키만 다르다
    (`intraday_start:` — 전날 브리핑 시작과 서로 막지 않는다). DB 가 없으면(메모리 잡) 락 없이 돈다."""
    from backend.db import is_available, transaction
    if not is_available():
        return decide()
    with transaction() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"intraday_start:{uid}:{market}",))
        return decide()


def _reused_intraday_note(meta: dict) -> str:
    at = meta.get("session")
    head = f"{at} 기준으로 " if at else ""
    return (f"{head}{INTRADAY_REUSE_MIN}분 안에 같은 보유로 만든 장중 브리핑이 있어 새로 만들지 않고 그것을 "
            "보여 드립니다. 그 뒤 시세가 움직였을 수 있습니다.")


@router.post("/intraday-brief/start")
def intraday_brief_start(_auth: dict = Depends(ai_feature_user), market: str = Depends(market_param)):
    """장중 브리핑 백그라운드 잡 시작 — 응답·폴링은 전날 브리핑과 같다 (`{job_id, is_empty?, detail?,
    reused?, joined?}` → GET /job/{id}).

      · 정규장이 아니면 400 (미국 09:30~16:00 ET · 조기 폐장 13:00, 한국 09:00~15:30 KST — 시간외 아님)
      · 보유가 없으면 200 `is_empty` (전날 브리핑과 같은 문장)
      · 한국 평일 공휴일(벤치마크 시세 거래일 ≠ 오늘)이면 400, 그걸 확인하지 못하면 503
      · 만드는 중이면 그 잡(`joined`), 같은 사용자·시장·오늘·같은 보유 지문으로 `INTRADAY_REUSE_MIN`분
        안에 만든 완전한 장중 브리핑이 있으면 그 본문의 완료 잡(`reused`)
    """
    uid = _auth["uid"]
    try:
        intraday.ensure_regular_session(market)
    except IntradayClosed as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        log_hidden(logger, f"장중 브리핑 장 상태 ({market})", e)
        raise HTTPException(status_code=503, detail=_INTRADAY_STATUS_FAILED)

    holdings = get_holdings(uid, market=market)
    if not any(t != "CASH" for t in holdings):
        return {"job_id": None, "is_empty": True,
                "detail": "보유 종목이 없어 브리핑할 내용이 없습니다. 종목을 추가한 뒤 다시 시도해 주세요."}

    # 휴일 확인은 출처(야후) 한 번 — 느릴 수 있어 락 밖에서 (§2.2).
    try:
        intraday.ensure_session_today(market)
    except IntradayClosed as e:
        raise HTTPException(status_code=400, detail=str(e))
    except IntradayUnverified as e:
        raise HTTPException(status_code=503, detail=str(e))

    trade_log = get_trade_log(uid, market=market)
    reuse_key: dict | None = None
    try:
        today = intraday.local_now(market).date()
        reuse_key = {"session_date": today.isoformat(),
                     "holdings_sig": intraday.intraday_fingerprint(trade_log, market, today)}
    except Exception as e:
        logger.warning("장중 브리핑 재사용 확인을 건너뛴다 (%s): %s", market, e)

    tag = {"intraday_market": market}  # 진행 중 잡을 찾는 표식 — 갱신마다 싣는다 (find_pending)

    def _decide() -> tuple[str, str]:
        pending = _store.find_pending(uid, tag, _INTRADAY_PENDING_FRESH_SEC)
        if pending:
            return "joined", pending
        jid = str(uuid.uuid4())
        row = (find_intraday_brief(uid, market, max_age_min=INTRADAY_REUSE_MIN, **reuse_key)
               if reuse_key else None)
        if row is not None:
            meta = row.get("metadata") or {}
            note = _reused_intraday_note(meta)
            _job_set(jid, {"status": "done", "result": {
                "report": row["content"], "file_path": row["filename"],
                "logs": [note],
                "title": report_title({"type": "intraday_brief", "metadata": meta,
                                       "head": row["content"][:400]}, market),
                "market": market, "session": meta.get("session"), "saved": True,
                "kind": "intraday", "reused": True, "created_at": row.get("created_at"),
                "reused_note": note,
            }}, owner=uid)
            return "reused", jid
        _job_set(jid, {"status": "pending", "pct": 0, "stage": "준비 중", **tag}, owner=uid)
        return "new", jid

    how, job_id = _intraday_start_locked(uid, market, _decide)
    if how != "new":
        logger.info("장중 브리핑 %s (%s) — 새로 만들지 않음 job=%s", how, market, job_id[:8])
        return {"job_id": job_id, "reused": how == "reused", "joined": how == "joined"}
    should_cancel = _store.cancel_token(job_id)

    def _progress(pct: int, stage: str) -> None:
        _store.update_if(job_id, "pending", {"status": "pending", "pct": pct, "stage": stage, **tag})

    def _run() -> None:
        logs: list[str] = []
        try:
            from backend.services import splits as _splits
            _sv = _splits.view(holdings, market, trade_log=trade_log)
            at = intraday.local_now(market)
            report, price_data = generate_intraday_report(_sv.holdings, logs.append, market,
                                                          on_progress=_progress, trade_log=_sv.trades,
                                                          now=at)
            if should_cancel():
                return
            price_data = price_data or {}
            filename = intraday.intraday_filename(market, at)
            session = price_data.get("__date") or intraday.as_of_label(market, at)
            meta = {"user_id": uid, "kind": "intraday", "session": session,
                    "as_of": price_data.get("__as_of")}
            # 재사용 열쇠 — 실제로 다룬 날(오늘)로 다시 잰다. 시세가 빠진 종목·공용 요약/화제 사건을 못 만든
            # 부분이 있으면 complete=false.
            try:
                s_iso = price_data.get("__session")
                if s_iso:
                    meta.update(session_date=s_iso,
                                holdings_sig=intraday.intraday_fingerprint(trade_log, market,
                                                                           date.fromisoformat(s_iso)),
                                complete=not price_data.get("__missing")
                                and not price_data.get("__why_failed")
                                and not price_data.get("__shared_failed"))
            except Exception as e:
                logger.warning("장중 브리핑 재사용 열쇠를 기록하지 못했다 (%s) — 재사용되지 않는다: %s",
                               market, e)
            saved = save_report(filename, report, report_type="intraday_brief",
                                metadata=meta, user_id=uid, market=market) is not None
            if not saved:
                logger.warning("장중 브리핑을 이력에 저장하지 못했다 (%s, %s)", market, filename)
            result = {"report": report, "file_path": filename, "logs": logs,
                      "title": report_title({"type": "intraday_brief", "metadata": meta}, market),
                      "market": market, "session": session, "saved": saved, "kind": "intraday"}
            if not _store.update_if(job_id, "pending", {"status": "done", "result": result}):
                logger.info("장중 브리핑 잡 %s: 완료 시점에 이미 pending 이 아니다(취소)", job_id)
        except Exception as e:
            reason = user_sentence(e, _BRIEF_USER_REASONS) if isinstance(e, RuntimeError) else None
            if reason is not None:
                logger.warning("장중 브리핑을 만들지 않았다 (%s): %s", market, reason)
                message = reason
            else:
                log_hidden(logger, f"장중 브리핑 잡 ({market})", e)
                message = _BRIEF_FAILED
            _store.update_if(job_id, "pending", {"status": "error", "message": message})

    threading.Thread(target=_run, daemon=True, name=f"intraday-brief-{job_id[:8]}").start()
    return {"job_id": job_id}


# ── LENS 종목 레포트 (기존 동기 엔드포인트 유지) ─────────────────────────────────

# ── 산업 목록 ──────────────────────────────────────

@router.get("/industries")
def list_industries(market: str = Depends(market_param)):
    """시장에 맞는 산업 목록. 한국은 조선·엔터처럼 국내 증시의 축이 되는
    산업군을, 미국은 기존 목록을 돌려준다."""
    return [
        {
            "id":        k,
            "name_kr":   v["name_kr"],
            "name_en":   v["name_en"],
            "tagline":   v["tagline"],
            "benchmark": v["benchmark"],
            "coverage":  v["coverage"],
            "icon":      v["icon"],
        }
        for k, v in industries_for(market).items()
    ]


# ── 백그라운드 잡: 종목 레포트 ────────────────────────────────────────────────────

class EquityResearchStartRequest(BaseModel):
    ticker: str
    model_tier: str = "basic"   # "basic" = Haiku 전용 / "deep" = Haiku+Sonnet


@router.post("/equity-research/start")
def equity_research_start(
    req: EquityResearchStartRequest,
    _auth: dict = Depends(ai_feature_user),
    market: str = Depends(market_param),
):
    """종목 레포트 백그라운드 잡 시작. 즉시 {job_id} 반환."""
    if not req.ticker.strip():
        raise HTTPException(status_code=400, detail="티커를 입력하세요.")

    ticker         = req.ticker.strip().upper()
    model_tier     = resolve_model_tier(req.model_tier, _auth)
    if model_tier == "deep":
        enforce_deep_limit(_auth, "equity_research")
    uid            = _auth["uid"]
    job_id         = str(uuid.uuid4())

    # 공용 캐시 확인 — 다른 사용자가 24시간 내에 같은 종목을 이미 분석했으면 재사용.
    # 같은 종목이면 결과가 동일하므로 중복 생성(비용·시간)을 피한다.
    cached = _cached_shared_result("equity_research", ticker, model_tier, market=market)
    if cached is not None:
        _job_set(job_id, {"status": "done", "result": cached}, owner=uid)
        return {"job_id": job_id, "cached": True}

    if model_tier == "deep":
        # 캐시로 돌려준 경우는 위에서 이미 반환됐다 — 여기 왔다는 건 실제로 만든다는 뜻.
        # 확인과 기록을 한 트랜잭션에 묶는다. 나눠 두면 동시 요청 둘이 모두 0 을
        # 보고 통과해 1일 1회 제한에 심층이 두 번 나간다.
        #
        # 잡을 만들기 **전에** 소비한다 — 뒤에 두면 429 로 끝난 요청이 pending
        # 잡을 남긴다. 예외는 잡지 않는다: DBBusy 는 503, 나머지는 500 이고
        # 둘 다 '닫힘' 이 맞다 (§1.3).
        from backend.db import usage_repo
        if not usage_repo.consume(uid, "equity_research"):
            raise HTTPException(status_code=429,
                                detail="심층 분석은 24시간에 한 번만 사용할 수 있습니다.")

    _job_set(job_id, {"status": "pending"}, owner=uid)
    should_cancel = _store.cancel_token(job_id)

    def _run() -> None:
        try:
            write_result = write_equity_report(ticker, model_tier=model_tier, market=market,
                                               should_cancel=should_cancel)
            company_name = write_result.get("company_name", ticker)
            raw          = write_result.get("raw", "")

            date_str = datetime.now().strftime("%Y%m%d_%H%M")
            slug     = re.sub(r"[^\w]", "", ticker)
            filename = f"lens_{slug}_{date_str}.md"
            # 생성 직후~저장 사이의 짧은 틈에 취소됐을 수 있다.
            # 취소한 리포트를 저장하면 공용 캐시로 남아 다른 사용자에게도 노출된다.
            if should_cancel():
                return
            saved = save_report(
                filename, raw,
                report_type="equity_research",
                metadata={
                    "ticker": ticker, "company": company_name, "model_tier": model_tier,
                    "data_version": report_data_version("equity_research"),
                    # 캐시 재사용 시 결과를 그대로 복원하기 위해 파싱된 섹션도 함께 보관
                    "sections": write_result.get("sections", {}),
                    "market_data": write_result.get("market_data"),
                    # 규칙 검사에서 남은 경고 — 공용 캐시로 다른 사용자가 받아도 보이게 (Q-23).
                    "quality_warnings": write_result.get("quality_warnings") or [],
                    "quality_repaired": bool(write_result.get("quality_repaired")),
                    # 뉴스 근거 없이 만들었다 — 공용 재사용을 짧게(NO_NEWS_SHARED_TTL_HOURS) 하고 이력에도 싣는다.
                    "news_unavailable": bool(write_result.get("news_unavailable")),
                    "generated_at": write_result.get("generated_at"),
                },
                user_id=uid,
                scope="shared",
                subject_key=ticker, market=market,) is not None
            if not saved:
                # 저장 실패는 save_report 가 로그만 남긴다 — 이력·공용 캐시에 없다는 걸 결과에도 적는다.
                logger.warning("종목 리포트를 이력에 저장하지 못했다 (%s, %s)", ticker, market)

            result = {**write_result, "report_type": "equity", "file_path": filename, "saved": saved,
                      "title": report_title({"type": "equity_research",
                                             "metadata": {"ticker": ticker, "company": company_name}},
                                            market)}
            # pending 일 때만 done 으로 바꾼다 — 취소된 잡을 되살리지 않는다.
            _store.update_if(job_id, "pending", {"status": "done", "result": result})

        except JobCancelled:
            return   # 취소는 실패가 아니다. 상태는 이미 cancelled 로 바뀌어 있다.
        except Exception as exc:
            # 잡 상태는 GET /job/{id} 로 그대로 나간다 — 예외 문자열은 로그로만.
            log_hidden(logger, f"종목 리포트 잡 ({ticker}, {market}, {model_tier})", exc)
            _store.update_if(job_id, "pending", {"status": "error", "message": _REPORT_FAILED})

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


# ── 백그라운드 잡: 산업 레포트 ────────────────────────────────────────────────────

class IndustryResearchStartRequest(BaseModel):
    industry_id: str
    model_tier: str = "basic"   # "basic" = Haiku 전용 / "deep" = Haiku+Sonnet


@router.post("/industry-research/start")
def industry_research_start(
    req: IndustryResearchStartRequest,
    _auth: dict = Depends(ai_feature_user),
    market: str = Depends(market_param),
):
    """산업 레포트 백그라운드 잡 시작. 즉시 {job_id} 반환."""
    if not req.industry_id.strip():
        raise HTTPException(status_code=400, detail="산업 ID를 입력하세요.")
    if industry_meta(req.industry_id) is None:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 산업: {req.industry_id}")

    industry_id   = req.industry_id
    model_tier    = resolve_model_tier(req.model_tier, _auth)
    if model_tier == "deep":
        enforce_deep_limit(_auth, "industry_research")
    uid           = _auth["uid"]
    job_id        = str(uuid.uuid4())

    # 공용 캐시 확인 — 산업은 변화 속도가 느려 72시간까지 재사용
    cached = _cached_shared_result("industry_research", industry_id, model_tier, market=market)
    if cached is not None:
        _job_set(job_id, {"status": "done", "result": cached}, owner=uid)
        return {"job_id": job_id, "cached": True}

    if model_tier == "deep":
        # equity 쪽과 같다 — 캐시 반환은 위에서 끝났으므로 여기가 '실제로 만든다'
        # 가 확정되는 지점이고, 잡을 만들기 전에 원자적으로 소비한다.
        from backend.db import usage_repo
        if not usage_repo.consume(uid, "industry_research"):
            raise HTTPException(status_code=429,
                                detail="심층 분석은 24시간에 한 번만 사용할 수 있습니다.")

    _job_set(job_id, {"status": "pending"}, owner=uid)
    should_cancel = _store.cancel_token(job_id)

    def _run() -> None:
        try:
            write_result = write_industry_report(industry_id, model_tier=model_tier, market=market,
                                                 should_cancel=should_cancel)
            raw          = write_result.get("raw", "")
            meta         = industry_meta(industry_id)

            date_str = datetime.now().strftime("%Y%m%d_%H%M")
            ind_name = meta["name_en"].replace(" ", "_")
            filename = f"lens_industry_{ind_name}_{date_str}.md"
            if should_cancel():
                return
            saved = save_report(
                filename, raw,
                report_type="industry_research",
                metadata={
                    "industry_id": industry_id, "model_tier": model_tier,
                    "data_version": report_data_version("industry_research"),
                    "sections": write_result.get("sections", {}),
                    "industry_name_kr": write_result.get("industry_name_kr"),
                    "industry_name_en": write_result.get("industry_name_en"),
                    "quality_warnings": write_result.get("quality_warnings") or [],
                    "quality_repaired": bool(write_result.get("quality_repaired")),
                    # 뉴스 근거 없이 만들었다 — 공용 재사용을 짧게(NO_NEWS_SHARED_TTL_HOURS) 하고 이력에도 싣는다.
                    "news_unavailable": bool(write_result.get("news_unavailable")),
                    "generated_at": write_result.get("generated_at"),
                },
                user_id=uid,
                scope="shared",
                subject_key=industry_id, market=market,) is not None
            if not saved:
                logger.warning("산업 리포트를 이력에 저장하지 못했다 (%s, %s)", industry_id, market)

            result = {**write_result, "report_type": "industry", "file_path": filename, "saved": saved,
                      "title": report_title({"type": "industry_research",
                                             "metadata": {"industry_id": industry_id,
                                                          "industry_name_kr": write_result.get("industry_name_kr")}},
                                            market)}
            _store.update_if(job_id, "pending", {"status": "done", "result": result})

        except JobCancelled:
            return
        except Exception as exc:
            # 잡 상태는 GET /job/{id} 로 그대로 나간다 — 예외 문자열은 로그로만.
            log_hidden(logger, f"산업 리포트 잡 ({industry_id}, {market}, {model_tier})", exc)
            _store.update_if(job_id, "pending", {"status": "error", "message": _REPORT_FAILED})

    threading.Thread(target=_run, daemon=True).start()
    return {"job_id": job_id}


# ── 잡 상태 조회 / 취소 ──────────────────────────────────────────────────────────

@router.get("/job/{job_id}")
def get_report_job_status(job_id: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """레포트 잡 상태 조회 (본인 잡만). status: pending | done | error | cancelled"""
    job = _job_get(job_id, owner=_auth["uid"])
    if job is None:
        raise HTTPException(status_code=404, detail="잡을 찾을 수 없습니다. 서버가 재시작됐을 수 있습니다.")
    return job


@router.delete("/job/{job_id}")
def cancel_report_job(job_id: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    """실행 중인 레포트 잡 취소 (본인 잡만).

    _store.cancel() 은 상태를 바꾸는 동시에 취소 신호를 올린다. 작업 스레드는
    그 신호를 보고 LLM 스트리밍을 끊고 빠져나온다 — 상태만 바꾸던 예전 방식은
    화면에서만 멈춘 것처럼 보이고 생성은 끝까지 진행됐다.
    """
    state = _store.cancel(job_id, owner=_auth["uid"])
    if state is None:
        raise HTTPException(status_code=404, detail="잡을 찾을 수 없습니다.")
    # `status` 는 취소 **뒤의** 실제 상태다 — 예전에는 이전 상태('pending')를 그대로
    # 내보내 취소가 안 된 것처럼 보였다 (Q-26). 이미 끝난 잡이면 'done' 이 그대로 나간다.
    return {"ok": True, "status": state, "cancelled": state == "cancelled"}


# ── 레포트 이력 (전체) ───────────────────────────────────────────────────────────

@router.get("/history")
def report_history(_auth: dict = Depends(current_user), market: str = Depends(market_param)):
    uid = _auth["uid"]
    rows = list_reports(uid, limit=30, market=market)
    names = _equity_names(rows, market)
    return [
        {
            "name":       r["name"],
            # 사람이 읽는 제목 — 화면은 파일명 대신 이것을 보인다 (Q-26).
            "title":      report_title(r, market, names),
            "type":       r["type"],
            "size_kb":    _size_kb(r),
            "mtime":      r.get("created_at"),
            "created_at": r.get("created_at"),
            "model_tier": (r.get("metadata") or {}).get("model_tier", "basic"),
            "tier_label": _TIER_KO.get((r.get("metadata") or {}).get("model_tier") or "basic"),
            "market":     market,
            # 저장 당시 규칙 검사에서 남은 경고 (없으면 빈 목록 — 옛 리포트는 검사 전이라 None).
            "quality_warnings": (r.get("metadata") or {}).get("quality_warnings"),
            # 검사에 걸려 한 번 고쳐 썼는가 — 화면이 경고와 함께 머리에 보인다 (QA 2026-11-25:
            # 두 값 모두 화면이 읽지 않아 경고가 접힌 마지막 섹션에만 있었다).
            "quality_repaired": bool((r.get("metadata") or {}).get("quality_repaired", False)),
            # 뉴스 검색이 실패해 근거 없이 만든 리포트 (옛 저장본은 False). 문장은 quality_warnings 에 있다.
            "news_unavailable": bool((r.get("metadata") or {}).get("news_unavailable", False)),
            # 종목 리포트의 티커. 화면은 파일명(`lens_005930KS_…`)이 아니라 이 값으로
            # 종목 이름을 찾는다 — 파일명의 티커는 점이 빠진 형태라 되짚으려면 추측이
            # 필요하다. 저장 때 metadata 에 넣는다(두 생성 경로 모두). 산업은 None.
            "ticker":     (r.get("metadata") or {}).get("ticker"),
            # 목록에는 본인이 만든 것만 담긴다(list_reports 참고).
            # shared 는 "내 리포트가 공용으로도 재사용된다"는 표시일 뿐,
            # 남의 리포트라는 뜻이 아니다.
            "shared":     r.get("shared", False),
            "mine":       True,
        }
        for r in rows
    ]


@router.get("/file/{filename}")
def get_report_file(filename: str, _auth: dict = Depends(current_user), market: str = Depends(market_param)):
    content = get_report_content(filename, _auth["uid"])
    if content is None:
        raise HTTPException(status_code=404, detail="파일 없음")
    return {"content": content, "name": filename}




