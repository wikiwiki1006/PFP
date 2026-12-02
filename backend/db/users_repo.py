"""
db/users_repo.py
────────────────
사용자 레코드 관리.

users 에 두는 것 (2026-12-02 기준 — 가입 화면 고지·개인정보 처리방침과 같아야 한다):
  계정 — Firebase uid · 이메일(카카오는 없을 수 있음) · 닉네임(name) · 아이디(username)
         · 가입 공급자 · 이메일 인증 여부 · 프로필 사진 주소(소셜 가입, 메뉴 아바타)
  이용 — 가입·마지막 로그인 시각 · 기본 시장 · 비활성/관리자 표식
  동의 — 약관 버전·동의 시각 · 만 14세 이상 확인 시각
비밀번호는 저장하지 않는다 (Firebase Auth 가 관리 — 이메일 가입·로그인 때 서버를 거쳐
Firebase 로 전달만 된다). 나이는 2026-12-02 부터 받지 않는다 (쓰는 곳이 없었다 — schema.py).
전화번호·생년월일 등은 받지도 저장하지도 않는다.
"""
from __future__ import annotations

import logging
from typing import Optional

from backend.db import DBBusy, get_conn, is_available

logger = logging.getLogger(__name__)

# 탈퇴자가 남긴 공용 리포트의 작성자 자리 (schema.py 가 이 행을 만들어 둔다).
ANONYMIZED_UID = "__deleted__"


def upsert_user(
    uid: str,
    email: Optional[str] = None,
    name: Optional[str] = None,
    provider: Optional[str] = None,
    email_verified: bool = False,
    photo_url: Optional[str] = None,
    username: Optional[str] = None,
    terms_version: Optional[str] = None,
    age14_confirmed: bool = False,
) -> bool:
    """로그인 시 사용자 레코드 생성/갱신 + 최종 로그인 시각 기록.

    이름·사진은 사용자가 앱에서 바꿨을 수 있으므로 이미 값이 있으면 덮어쓰지
    않는다(COALESCE). 이메일·인증여부·공급자는 항상 최신으로 맞춘다.

    terms_version · age14_confirmed 는 가입 경로(routers/auth 의 signup · social/register)만
    넘긴다 — 동의한 약관 버전과 그 시각, 만 14세 이상 확인 시각을 DB 시계로 남긴다.
    넘기지 않는 호출(시드 스크립트 등)은 기존 기록을 지우지 않는다(COALESCE).
    """
    if not is_available() or not uid:
        return False
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO users(id, email, name, provider, email_verified,
                                         photo_url, username, last_login_at,
                                         terms_version, terms_agreed_at, age14_confirmed_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,NOW(),
                               %s,
                               CASE WHEN %s::text IS NOT NULL THEN NOW() END,
                               CASE WHEN %s THEN NOW() END)
                       ON CONFLICT (id) DO UPDATE SET
                         email          = COALESCE(EXCLUDED.email, users.email),
                         name           = COALESCE(users.name, EXCLUDED.name),
                         provider       = COALESCE(EXCLUDED.provider, users.provider),
                         email_verified = EXCLUDED.email_verified,
                         photo_url      = COALESCE(users.photo_url, EXCLUDED.photo_url),
                         username       = COALESCE(users.username, EXCLUDED.username),
                         last_login_at  = NOW(),
                         terms_version      = COALESCE(EXCLUDED.terms_version, users.terms_version),
                         terms_agreed_at    = COALESCE(EXCLUDED.terms_agreed_at,
                                                       users.terms_agreed_at),
                         age14_confirmed_at = COALESCE(EXCLUDED.age14_confirmed_at,
                                                       users.age14_confirmed_at)""",
                    (uid, (email or "").lower() or None, name, provider,
                     bool(email_verified), photo_url, username,
                     terms_version, terms_version, bool(age14_confirmed)),
                )
        return True
    except Exception as e:
        logger.error(f"upsert_user({uid}) 실패: {e}")
        return False


def touch_login(uid: str) -> bool:
    """최종 로그인 시각만 갱신한다 — **행을 만들지 않는다**.

    upsert_user 를 로그인마다 부르면 가입한 적 없는 계정도 행이 생겨
    "가입 여부"를 판정할 수 없게 된다. 그래서 갱신 전용 함수를 따로 둔다.
    """
    if not is_available() or not uid:
        return False
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE users SET last_login_at=NOW() WHERE id=%s", (uid,))
            return cur.rowcount > 0
    except Exception as e:
        logger.debug(f"touch_login({uid}) 실패: {e}")
        return False


def user_exists(uid: str) -> bool:
    """users 행이 있는가. **DB 를 읽지 못하면 `DBUnavailable`(→ 503) 을 올린다.**

    `get_user` 는 'DB 를 못 읽음' 과 '행이 없음' 을 둘 다 None 으로 돌려준다.
    가입 확인이 그걸 '미가입' 으로 읽어, DB 가 잠깐 흔들리면 로그인한 사용자가
    403 "가입되지 않은 계정" 을 받고 화면에서 로그아웃됐다 (ISSUES Q-41).
    `find_by_email` 과 같은 관례다 — 실패는 예외, False 는 진짜 '없음' 이다.
    """
    from backend.db import DBUnavailable
    if not uid:
        return False
    if not is_available():
        raise DBUnavailable("지금 계정을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM users WHERE id = %s", (uid,))
                return cur.fetchone() is not None
    except Exception as e:
        raise DBUnavailable("지금 계정을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.") from e


def get_user(uid: str) -> Optional[dict]:
    if not is_available() or not uid:
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT id, email, name, provider, email_verified, photo_url,
                              created_at, last_login_at, disabled, username,
                              COALESCE(is_admin, FALSE), COALESCE(default_market, 'US'),
                              terms_version, terms_agreed_at, age14_confirmed_at
                       FROM users WHERE id = %s""",
                    (uid,),
                )
                r = cur.fetchone()
        if not r:
            return None
        return {
            "uid": r[0], "email": r[1], "name": r[2], "provider": r[3],
            "email_verified": r[4], "photo_url": r[5],
            "created_at": r[6].isoformat() if r[6] else None,
            "last_login_at": r[7].isoformat() if r[7] else None,
            "disabled": bool(r[8]),
            "username": r[9],
            "is_admin": bool(r[10]),
            "default_market": r[11],
            "terms_version": r[12],
            "terms_agreed_at": r[13].isoformat() if r[13] else None,
            "age14_confirmed_at": r[14].isoformat() if r[14] else None,
        }
    except Exception as e:
        logger.error(f"get_user({uid}) 실패: {e}")
        return None


def update_profile(uid: str, name: Optional[str] = None,
                   default_market: Optional[str] = None) -> bool:
    """닉네임·기본 시장 변경. 이메일은 Firebase Auth 쪽이 원본이라 여기서 바꾸지 않는다.

    나이는 2026-12-02 부터 받지 않는다 — 쓰는 곳이 없는 개인정보였다 (schema.py).
    """
    if not is_available() or not uid:
        return False
    sets, args = [], []
    if name is not None:
        sets.append("name=%s"); args.append(name.strip()[:100])
    if default_market is not None:
        # 아는 시장만 저장한다. 임의 문자열이 들어가면 조회가 전부 빗나가
        # 화면이 조용히 빈 채로 열린다.
        from backend.services.markets import normalize
        sets.append("default_market=%s"); args.append(normalize(default_market))
    if not sets:
        return False
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=%s", (*args, uid))
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"update_profile({uid}) 실패: {e}")
        return False


def delete_user(uid: str) -> dict:
    """계정 삭제 — 개인 데이터 전부 제거 (탈퇴 요구 대응).

    holdings/trade_log/reports 는 FK ON DELETE CASCADE 로 함께 지워진다.
    공용 리서치 리포트(scope='shared')는 특정 개인의 것이 아니므로,
    작성자만 익명 처리하고 내용은 남긴다.

    FK 가 없는 테이블은 여기서 **같은 트랜잭션으로** 지운다 (2026-12-02). 예전에는 탈퇴해도 남았다:
      · analysis_cache      — 사용자별 AI 포트폴리오 피드백(보유 종목에서 계산, 12일 TTL).
                              user_id 컬럼이 곧 uid 다 (routers/macro.py → reports_repo.save_analysis)
      · jobs                — 분석 잡의 상태·결과(브리핑·최적화 결과에 보유 분석이 담긴다).
                              돌던 잡은 `update_if`(UPDATE 만)로 끝나므로 지운 행이 되살아나지 않는다.
      · deep_analysis_usage — AI 기능 이용 기록 (db/usage_repo). **할당량 창(WINDOW_HOURS) 안의 행은
                              남긴다.** 카카오·네이버 uid 는 고정(`kakao:<id>`)이라, 지우면 탈퇴→재가입으로
                              '하루 1회' 심층 분석 한도를 바로 다시 쓸 수 있었다 (비용 안전장치가 열린다, §2.3).
                              남은 행(uid·기능·시각뿐)은 창이 지나면 `usage_repo.purge_orphan_usage` 가 지운다.
    한 트랜잭션이라 중간에 실패하면 전부 되돌아간다.

    결과: `deleted` 는 users 행을 실제로 지웠는지. **실패면 `error` 키가 있다** — 호출자는
    '행이 원래 없었다'(error 없음, deleted=False) 와 '지우지 못했다'(error 있음)를 이 키로 가른다.
    """
    if not uid:
        return {"deleted": False}
    if not is_available():
        logger.error(f"delete_user({uid}) 실패: DB 미연결")
        return {"deleted": False, "error": "DB 미연결"}
    if uid == ANONYMIZED_UID:
        # 탈퇴자들의 공용 리포트가 매달린 자리다. 지우면 그 리포트들이
        # CASCADE 로 함께 사라진다.
        return {"deleted": False, "error": "익명 사용자 행은 삭제할 수 없습니다."}
    from backend.db.usage_repo import WINDOW_HOURS
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE reports SET user_id=%s "
                    "WHERE user_id=%s AND scope='shared'", (ANONYMIZED_UID, uid),
                )
                anonymized = cur.rowcount
                cur.execute("DELETE FROM analysis_cache WHERE user_id=%s", (uid,))
                cache_rows = cur.rowcount
                cur.execute("DELETE FROM jobs WHERE user_id=%s", (uid,))
                job_rows = cur.rowcount
                cur.execute(
                    "DELETE FROM deep_analysis_usage WHERE user_id=%s "
                    "AND used_at < NOW() - (%s * INTERVAL '1 hour')", (uid, WINDOW_HOURS),
                )
                usage_rows = cur.rowcount
                cur.execute("DELETE FROM users WHERE id=%s", (uid,))
                deleted = cur.rowcount > 0
        return {"deleted": deleted, "shared_reports_anonymized": anonymized,
                "analysis_cache_deleted": cache_rows, "jobs_deleted": job_rows,
                "usage_rows_deleted": usage_rows}
    except Exception as e:
        logger.error(f"delete_user({uid}) 실패: {e}")
        return {"deleted": False, "error": str(e)}


def list_account_refs() -> list[tuple[str, Optional[str]]]:
    """모든 users 행의 (uid, email). **읽지 못하면 예외** — 빈 목록은 '사용자 없음' 이다.

    인증 저장소에 없는 행을 찾는 정리 작업(routers/auth.purge_orphan_user_rows)이 쓴다.
    익명화 자리(ANONYMIZED_UID)는 사용자가 아니라 빼고 준다.
    """
    from backend.db import DBUnavailable
    if not is_available():
        raise DBUnavailable("DB 미연결 — 사용자 목록을 읽을 수 없다")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, email FROM users WHERE id <> %s ORDER BY id", (ANONYMIZED_UID,))
            return [(r[0], r[1]) for r in cur.fetchall()]


# ── 아이디(로그인 식별자) ─────────────────────────────────────────────────────

def username_taken(username: str) -> bool:
    """이미 쓰는 아이디인지. DB 미연결이면 '사용 중'으로 간주해 중복 생성을 막는다."""
    if not username:
        return True
    if not is_available():
        return True
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM users WHERE LOWER(username)=LOWER(%s) LIMIT 1", (username,))
            return cur.fetchone() is not None
    except Exception as e:
        logger.error(f"username_taken({username}) 실패: {e}")
        return True


def find_by_username(username: str) -> Optional[dict]:
    """아이디로 계정 조회. 로그인 시 이메일을 찾는 데만 쓴다.

    이 결과(특히 이메일)는 **절대 클라이언트로 내보내지 않는다** — 아이디만 알면
    가입 이메일을 알아낼 수 있게 되어 이메일 수집·표적 피싱에 쓰인다.
    """
    if not is_available() or not username:
        return None
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, email, username, disabled FROM users "
                "WHERE LOWER(username)=LOWER(%s) LIMIT 1", (username,),
            )
            r = cur.fetchone()
        if not r:
            return None
        return {"uid": r[0], "email": r[1], "username": r[2], "disabled": bool(r[3])}
    except Exception as e:
        logger.error(f"find_by_username({username}) 실패: {e}")
        return None


def find_by_email(email: str) -> Optional[dict]:
    """이메일로 계정 조회. 가입 공급자가 겹치는지 판단하는 데만 쓴다.

    find_by_username 과 마찬가지로 결과를 그대로 클라이언트에 내보내면 안 된다.

    **못 읽었으면 None 을 돌려주지 않고 올려보낸다.** 이 함수에서 None 은
    "그런 계정이 없다" 는 단정이고, 호출자가 그걸 근거로 되돌릴 수 없는 일을
    한다 — `routers/auth.py` 의 `_reconcile_account` 는 "DB 행은 없는데 인증
    계정은 있다" 를 잔해로 보고 **Firebase 인증 계정을 지운다.** DB 가 잠깐
    끊긴 동안 그 경로를 타면 실사용자가 로그인할 수 없게 되고 되돌릴 방법이
    없다. 이메일만 알면 인증 없이 `/signup` 으로 부를 수 있는 경로다.

    그래서 이 함수의 '닫힌 값' 은 None 이 아니라 예외다 (§1.3(c)). 다섯
    호출부가 전부 개선된다 — `main.py` 의 DBBusy 핸들러가 503 을 준다:
      · /email-available   "사용 가능" (틀림)      → 503
      · _reconcile_account 인증 계정 삭제 (영구)   → 503, 삭제 안 함
      · /login             401 "비밀번호 틀림"     → 503
      · 소셜 가입          중복 검사 통과 → 계정 갈라짐 → 503
      · 비밀번호 재설정     404 "가입되지 않은 이메일" → 503

    DBBusy 만 올리지 않고 모든 예외를 올린다. 가장 흔한 실패인 연결 끊김은
    psycopg2.OperationalError 이지 DBBusy 가 아니라서, 좁게 잡으면 정작
    주요 실패를 놓친다. 읽는 데 성공했는데 행이 없으면 아래 `if r else None`
    으로 나가므로, except 에 도달했다는 것 자체가 "판단 불가" 다.
    """
    if not email:
        return None          # 물어볼 것이 없다 — 이건 진짜 "없음" 이다
    if not is_available():
        raise DBBusy("DB 미연결 — 계정 조회 불가")
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, provider, disabled FROM users "
                "WHERE LOWER(email)=LOWER(%s) LIMIT 1", (email,),
            )
            r = cur.fetchone()
        return {"uid": r[0], "username": r[1], "provider": r[2],
                "disabled": bool(r[3])} if r else None
    except DBBusy:
        raise
    except Exception as e:
        logger.error(f"find_by_email 실패: {e}")
        raise DBBusy("계정 조회 실패") from e


def set_username(uid: str, username: str) -> bool:
    """아이디 등록. 유니크 인덱스 위반이면 False (경쟁 상황에서도 안전하다)."""
    if not is_available() or not uid or not username:
        return False
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("UPDATE users SET username=%s WHERE id=%s", (username, uid))
            return cur.rowcount > 0
    except Exception as e:
        logger.warning(f"set_username({uid}, {username}) 실패: {e}")
        return False


def is_admin(uid: str) -> bool:
    """관리자 계정인지. 권한은 DB 만을 근거로 판단한다 —
    토큰의 custom claim 은 갱신 전까지 옛 값을 들고 있어, 권한을 회수해도
    한동안 관리자로 통과할 수 있다."""
    if not is_available() or not uid:
        return False
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COALESCE(is_admin, FALSE) FROM users WHERE id = %s", (uid,))
                r = cur.fetchone()
        return bool(r and r[0])
    except Exception as e:
        logger.error(f"is_admin 조회 실패: {e}")
        return False


def set_admin(uid: str, value: bool = True) -> bool:
    """관리자 권한 부여/회수. 시드 스크립트에서만 호출한다 —
    HTTP 로 노출하면 권한 상승 경로가 된다."""
    if not is_available() or not uid:
        return False
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE users SET is_admin = %s WHERE id = %s", (value, uid))
                changed = cur.rowcount
            conn.commit()
        return changed > 0
    except Exception as e:
        logger.error(f"set_admin 실패: {e}")
        return False
