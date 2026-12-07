"""
backend/db/reports_repo.py
────────────────────────────
레포트 저장소 + AI 분석 결과 캐시.
DB 전용 — 파일시스템(outputs/)에 쓰지 않음 (클라우드 배포 대응).
"""
from __future__ import annotations

import json
import logging
from typing import Optional, Sequence

from backend.db import get_conn, is_available, require_uid
from backend.db.jsonb import as_dict

logger = logging.getLogger(__name__)


# ── Reports ────────────────────────────────────────────────────────────────────

# 공용 리포트 재사용 유효시간 (시간)
SHARED_TTL_HOURS: dict[str, int] = {
    "equity_research":   24,   # 종목: 하루 단위로 시황·주가가 바뀌므로 24시간
    "industry_research": 72,   # 산업: 변화 속도가 느려 72시간
}


def save_report(
    filename: str,
    content: str,
    report_type: str = "other",
    metadata: Optional[dict] = None,
    user_id: "str | None" = None,
    scope: str = "private",
    subject_key: Optional[str] = None,
    market: str = "US",
) -> Optional[int]:
    """보고서를 DB에 저장. DB 미연결 시 경고 후 None 반환.

    scope='shared' + subject_key 를 주면 다른 사용자도 재사용할 수 있는
    공용 리포트가 된다 (find_fresh_shared_report 로 조회).
    """
    user_id = require_uid(user_id)
    if not is_available():
        logger.error("DB 미연결 — 레포트를 저장할 수 없습니다.")
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                # 충돌 대상이 scope 마다 다르다 (schema.py 의 부분 유니크 참고).
                # shared 는 전역 한 행을 공유하고, private 는 사용자·시장별로
                # 갈린다. 하나로 쓰면 private 저장이 남의 행을 덮는다.
                # shared 키의 등급 식은 find_fresh_shared_report 의 WHERE 절과
                # 글자 그대로 같아야 한다 — 저장과 조회가 같은 정체성을 써야
                # 남의 기본 리포트가 내 심층 행을 덮지 않는다.
                conflict = ("(market, filename,"
                            " (COALESCE(metadata->>'model_tier', 'basic')))"
                            " WHERE scope = 'shared'"
                            if scope == "shared"
                            else "(user_id, market, filename) WHERE scope <> 'shared'")
                cur.execute(
                    f"""INSERT INTO reports
                           (user_id, report_type, filename, content, metadata, scope,
                            subject_key, market)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT {conflict} DO UPDATE
                       SET content=EXCLUDED.content,
                           metadata=EXCLUDED.metadata,
                           scope=EXCLUDED.scope,
                           subject_key=EXCLUDED.subject_key,
                           market=EXCLUDED.market,
                           created_at=NOW()
                       RETURNING id""",
                    (user_id, report_type, filename, content,
                     json.dumps(metadata or {}), scope,
                     subject_key.upper() if subject_key else None, market),
                )
                row = cur.fetchone()
        return row[0] if row else None
    except Exception as e:
        logger.error(f"DB save_report 실패: {e}")
        return None


def find_fresh_shared_report(
    report_type: str,
    subject_key: str,
    model_tier: str = "basic",
    max_age_hours: Optional[int] = None,
    market: str = "US",
) -> Optional[dict]:
    """유효시간 내 공용 리포트 조회. 없으면 None.

    누가 만들었는지는 따지지 않는다 — 같은 종목/산업이면 결과가 동일하므로
    최초 1인이 만든 것을 전체가 공유한다.

    단 **분석 등급(model_tier)은 구분한다.** basic(기본)과 deep(심층)은 사용하는
    모델과 분석 깊이가 달라 결과물의 성격이 다르므로, 심층을 요청한 사용자에게
    기본 리포트를 주면 기대와 어긋난다. 등급이 정확히 일치할 때만 재사용한다.
    (구 버전 리포트는 metadata 에 model_tier 가 없으므로 basic 으로 간주)

    반환: {filename, content, metadata, created_at, age_hours, author}
    """
    if not is_available() or not subject_key:
        return None
    ttl = max_age_hours if max_age_hours is not None else SHARED_TTL_HOURS.get(report_type, 24)
    tier = model_tier if model_tier in ("basic", "deep") else "basic"
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT filename, content, metadata, created_at, user_id,
                              EXTRACT(EPOCH FROM (NOW() - created_at)) / 3600.0
                       FROM reports
                       WHERE scope='shared' AND market=%s
                         AND report_type=%s AND subject_key=%s
                         AND COALESCE(metadata->>'model_tier', 'basic') = %s
                         AND created_at >= NOW() - (%s * INTERVAL '1 hour')
                       ORDER BY created_at DESC
                       LIMIT 1""",
                    (market, report_type, subject_key.upper(), tier, ttl),
                )
                r = cur.fetchone()
        if not r:
            return None
        return {
            "filename":   r[0],
            "content":    r[1],
            "metadata":   as_dict(r[2], what="reports.metadata") or {},
            "created_at": r[3].isoformat() if r[3] else None,
            "author":     r[4],
            "age_hours":  round(float(r[5]), 2),
        }
    except Exception as e:
        logger.error(f"DB find_fresh_shared_report 실패: {e}")
        return None


def list_reports(
    user_id: str,
    report_type: "str | Sequence[str] | None" = None,
    limit: int = 30,
    market: str = "US",
) -> list[dict]:
    """DB에서 **본인이 만든** 레포트 목록 조회.

    scope 와 무관하게 작성자 본인 것만 돌려준다.

    `report_type` 은 한 종류(문자열) 또는 여러 종류(순서열)다 — 브리핑 기록은 전날·장중 브리핑을
    한 목록에 최신순으로 싣는다 (2026-12-07). 여러 종류도 한 문장이라 `limit` 은 합친 목록의 상한이다.

    예전에는 공용(scope='shared') 리포트를 작성자와 무관하게 전부 포함했다.
    그 결과 '과거 레포트' 목록에 남이 만든 리포트가 섞여 보였다 — 목록은
    "내가 무엇을 분석했는가"의 기록인데 남의 활동이 노출되는 셈이었다.

    공용 리포트의 재사용은 목록이 아니라 **조회 시점**에 일어난다:
    사용자가 종목을 검색하거나 산업을 고르면 find_fresh_shared_report() 가
    유효시간 내 공용 리포트를 찾아 그때만 보여준다. 그 경로가 공유의 유일한
    통로이고, 여기서 다시 열어줄 이유가 없다.
    """
    if not is_available():
        return []
    try:
        sql = (
            # 크기는 본문 바이트 수다. 예전에는 `len(filename)` 을 크기로 실어 이력에
            # `size: 28`, `0.0 KB` 가 떴다 (ISSUES Q-26).
            # 브리핑은 본문 머리(첫 줄의 기준 세션)도 싣는다. 2026-11-24 전 브리핑은
            # metadata 에 session 이 없어 이력 제목에 날짜가 빠졌다 — 머리말에서 읽는다
            # (routers/reports.report_title). 다른 종류는 본문을 읽지 않는다.
            "SELECT filename, report_type, metadata, created_at, scope, user_id, "
            "octet_length(content), "
            # 장중 브리핑도 머리말(기준 시각)을 싣는다 — 같은 이유의 폴백 (routers/reports.intraday_as_of_text).
            "CASE WHEN report_type IN ('daily_brief', 'intraday_brief') THEN left(content, 300) END "
            "FROM reports WHERE user_id=%s AND market=%s"
        )
        params: list = [user_id, market]
        if isinstance(report_type, str):
            if report_type:
                sql += " AND report_type=%s"
                params.append(report_type)
        elif report_type is not None:
            types = [str(t) for t in report_type]
            if not types:
                return []
            sql += " AND report_type = ANY(%s)"
            params.append(types)
        sql += " ORDER BY created_at DESC LIMIT %s"
        params.append(limit)

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
        return [
            {
                "name":       r[0],
                "type":       r[1],
                "metadata":   as_dict(r[2], what="reports.metadata") or {},
                "created_at": r[3].isoformat() if r[3] else None,
                "size":       r[6],
                "scope":      r[4] or "private",
                "shared":     (r[4] == "shared"),
                "mine":       (r[5] == user_id),
                "head":       r[7],
            }
            for r in rows
        ]
    except Exception as e:
        logger.error(f"DB list_reports 실패: {e}")
        return []


def find_daily_brief(user_id: str, market: str, session_date: str, holdings_sig: str) -> Optional[dict]:
    """같은 사용자·시장·기준 세션·보유 지문으로 이미 만든 **완전한** 전날 브리핑 (운영자 요청 2026-12-07).

    있으면 `{filename, content, metadata, created_at}`, 없으면 None. 등락을 못 구한 종목이 있던
    브리핑(`metadata.complete = false`)은 다시 쓰지 않는다 — 일시적인 시세 실패가 하루 내내 굳지 않게.
    지문이 없는 옛 브리핑(2026-12-07 전)은 맞출 수 없으니 재사용하지 않는다.

    조회가 실패하면 None (새로 만든다) — 그 대가는 중복 생성 한 번이라 경고만 남긴다.
    """
    if not is_available():
        return None
    user_id = require_uid(user_id)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT filename, content, metadata, created_at FROM reports
                       WHERE user_id=%s AND market=%s AND report_type='daily_brief'
                         AND metadata->>'session_date'=%s AND metadata->>'holdings_sig'=%s
                         AND metadata->>'complete'='true'
                       ORDER BY created_at DESC LIMIT 1""",
                    (user_id, market, session_date, holdings_sig),
                )
                r = cur.fetchone()
        if not r or not r[1]:
            return None
        return {
            "filename":   r[0],
            "content":    r[1],
            "metadata":   as_dict(r[2], what="reports.metadata") or {},
            "created_at": r[3].isoformat() if r[3] else None,
        }
    except Exception as e:
        logger.warning(f"DB find_daily_brief 실패 — 기존 브리핑 재사용을 건너뛴다: {e}")
        return None


def find_intraday_brief(user_id: str, market: str, session_date: str, holdings_sig: str,
                        max_age_min: int) -> Optional[dict]:
    """같은 사용자·시장·날짜(그 시장의 오늘)·보유 지문으로 **`max_age_min` 분 안에** 만든 완전한 장중
    브리핑 (2026-12-07 — `find_daily_brief` 의 장중판). 장중 값은 계속 움직이므로 시간 창을 둔다.

    시간은 DB 시계(`NOW()` vs `created_at`)로 잰다 — 쓰는 시계와 읽는 시계를 맞춘다 (`save_analysis`
    docstring 의 교훈). 시세가 빠진 종목이 있던 것(`complete=false`)은 다시 쓰지 않는다.
    조회 실패는 None (새로 만든다) + 경고.
    """
    if not is_available():
        return None
    user_id = require_uid(user_id)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT filename, content, metadata, created_at FROM reports
                       WHERE user_id=%s AND market=%s AND report_type='intraday_brief'
                         AND metadata->>'session_date'=%s AND metadata->>'holdings_sig'=%s
                         AND metadata->>'complete'='true'
                         AND created_at >= NOW() - (%s * INTERVAL '1 minute')
                       ORDER BY created_at DESC LIMIT 1""",
                    (user_id, market, session_date, holdings_sig, int(max_age_min)),
                )
                r = cur.fetchone()
        if not r or not r[1]:
            return None
        return {
            "filename":   r[0],
            "content":    r[1],
            "metadata":   as_dict(r[2], what="reports.metadata") or {},
            "created_at": r[3].isoformat() if r[3] else None,
        }
    except Exception as e:
        logger.warning(f"DB find_intraday_brief 실패 — 기존 장중 브리핑 재사용을 건너뛴다: {e}")
        return None


def get_report_content(filename: str, user_id: str) -> Optional[str]:
    """DB에서 레포트 내용 조회 — **반드시 소유자 검사를 거친다**.

    예전에는 filename 만으로 조회했다. 파일명은 추측 가능하므로 그대로 두면
    남의 개인 리포트를 그대로 읽을 수 있었다(IDOR). list_reports 와 동일하게
    "본인 것 또는 공용" 조건을 건다.
    """
    if not is_available() or not user_id:
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT content FROM reports "
                    "WHERE filename=%s AND (user_id=%s OR scope='shared')",
                    (filename, user_id),
                )
                row = cur.fetchone()
        return row[0] if row else None
    except Exception as e:
        logger.error(f"DB get_report_content 실패: {e}")
        return None


# ── Analysis Cache ─────────────────────────────────────────────────────────────

def save_analysis(
    analysis_type: str,
    cache_key: str,
    result: dict,
    ttl_hours: int = 24,
    user_id: "str | None" = None,
):
    """AI 분석 결과 저장 (upsert, TTL 설정).

    **만료 시각을 DB 시계로 만든다.** 예전에는 `datetime.now()`(프로세스의
    naive 로컬 시각)로 만들었는데, 만료 검사는 `get_analysis` 가 `NOW()` 로
    한다 — 즉 **쓰는 시계와 읽는 시계가 달랐다.** `expires_at` 은 timestamptz
    라 naive 입력을 세션 TimeZone 으로 해석하므로, 프로세스 시간대가 DB 세션과
    다르면 수명이 그 차이만큼 어긋난다.

    실측 (KST 머신 · DB 세션 UTC · ttl_hours=24):
        고치기 전  만료까지 33.00시간  (+9.00)
        고친 후    만료까지 24.00시간
    운영(Cloud Run)은 프로세스도 UTC 라 둘이 우연히 맞았다. 우연에 기대고
    있었다는 뜻이다.
    """
    user_id = require_uid(user_id)
    if not is_available():
        return
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO analysis_cache
                           (user_id, analysis_type, cache_key, result, created_at, expires_at)
                       VALUES(%s,%s,%s,%s,NOW(), NOW() + (%s * INTERVAL '1 hour'))
                       ON CONFLICT(user_id, analysis_type, cache_key) DO UPDATE
                       SET result=EXCLUDED.result,
                           created_at=NOW(),
                           expires_at=EXCLUDED.expires_at""",
                    (user_id, analysis_type, cache_key, json.dumps(result), ttl_hours),
                )
    except Exception as e:
        logger.error(f"DB save_analysis 실패: {e}")


def get_analysis(
    analysis_type: str,
    cache_key: str,
    user_id: "str | None" = None,
) -> Optional[dict]:
    """만료되지 않은 분석 결과 반환. 없으면 None."""
    user_id = require_uid(user_id)
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT result FROM analysis_cache
                       WHERE user_id=%s AND analysis_type=%s AND cache_key=%s
                         AND (expires_at IS NULL OR expires_at > NOW())
                       ORDER BY created_at DESC LIMIT 1""",
                    (user_id, analysis_type, cache_key),
                )
                row = cur.fetchone()
        if row:
            return as_dict(row[0], what="analysis_cache.result")
    except Exception as e:
        logger.error(f"DB get_analysis 실패: {e}")
    return None


def purge_expired_analysis() -> Optional[int]:
    """만료된 analysis_cache 행을 지운다. 지운 행 수, 실패면 None.

    이 테이블은 사용자별 AI 포트폴리오 피드백(보유 종목에서 계산)이라 개인 데이터다. 읽기는
    `expires_at > NOW()` 로 거르기만 해서, 만료된 행이 지워지지 않고 계속 쌓였다 (2026-12-02 확인).
    목적이 끝난 개인정보는 지체 없이 파기한다 — 만료 즉시 지운다(유예 없음: 만료 행은 어떤 읽기도
    쓰지 않는다). 만료 없는 행(expires_at IS NULL)은 `<` 비교가 거짓이라 남는다.

    수집기(db/scheduler._update_daily_prices)가 매 호출 부른다. 실패는 올리지 않는다 — 정리 실패가
    시세 수집을 멈추면 안 된다. 대신 경고 로그를 남기고 다음 주기에 다시 한다.
    """
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM analysis_cache WHERE expires_at < NOW()")
                n = cur.rowcount
        if n:
            logger.info("만료된 analysis_cache %d행을 지웠다", n)
        return n
    except Exception as e:
        logger.warning(f"analysis_cache 만료 행 정리 실패 (다음 주기에 다시 시도): {e}")
        return None
