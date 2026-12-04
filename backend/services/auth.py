"""
services/auth.py
────────────────
Firebase ID 토큰 검증 + 사용자 식별.

**이 모듈이 존재하는 이유**
예전에는 라우터가 `X-User-Id` 헤더를 그대로 믿었다. 즉 누구든
`X-User-Id: 남의_아이디` 를 보내면 그 사람의 보유 종목·거래 이력·리포트를
전부 읽을 수 있었다. 인증이 아니라 자기신고였다.

이제는 클라이언트가 Firebase ID 토큰(JWT)을 보내고, 서버가 Google 공개키로
서명을 검증한 뒤 토큰 안의 `uid` 만 신뢰한다. 헤더로 주장하는 신원은 무시한다.

검증 항목 (firebase_admin 이 수행)
  · 서명 — Google 공개키, 위조 불가
  · exp  — 만료된 토큰 거부
  · aud/iss — 우리 프로젝트가 발급한 토큰인지
  · revoked — 로그아웃·비밀번호 변경 시 무효화된 토큰 거부
             (같은 토큰은 최대 60초 직전 확인을 믿는다 — verify_id_token 위 주석)
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import os
from collections import OrderedDict
from pathlib import Path
from typing import Optional

from fastapi import Depends, Header, HTTPException, status

logger = logging.getLogger(__name__)

_initialized = False
_init_error: Optional[str] = None
# 초기화는 한 번만, 한 스레드만 한다. FastAPI 는 동기 의존성을 스레드풀에서
# 돌리므로 콜드 스타트 직후 페이지가 인증 요청 여럿을 동시에 쏘면 스레드들이
# `firebase_admin._apps` 검사를 동시에 통과해 initialize_app 을 여러 번 부른다.
# 진 쪽은 "The default Firebase app already exists" 를 받고, 아래 except 가 그걸
# 실패로 읽어 **그 요청을 503(인증 비활성)으로 돌려보냈다.** 실측: 동시 8개 중
# 7개가 False. 로컬에서 첫 로그인이 503 → 재시도 200 으로 드러났다.
_init_lock = threading.Lock()

# 운영 판별. Cloud Run 은 K_SERVICE 를, App Engine 은 GAE_ENV 를 자동으로
# 넣어주므로 이 변수들의 존재만으로 "여기는 운영"이라고 판단할 수 있다.
# 정리 로직(routers/auth.py)이 "DB 와 인증 저장소가 짝인가" 를 가르는 데 쓴다.
_IS_MANAGED_RUNTIME = bool(os.getenv("K_SERVICE") or os.getenv("GAE_ENV"))

# 인증 우회 스위치(ALLOW_INSECURE_DEV_AUTH)는 **없앴다.** 켜면 토큰 없이
# X-User-Id 헤더를 그대로 믿었다 — 헤더 한 줄로 아무 계정이나 사칭할 수 있어,
# 운영에 그 변수 하나만 새면 전 계정이 열리는 구조였다. 로컬 개발은 인증
# 에뮬레이터(§7.8)로 하면 되므로 우회 경로를 둘 이유가 없다. 되살리지 마라.
# main.py 의 기동 가드가 운영에서 이 변수가 참이면 기동 자체를 거부한다 —
# 코드가 더는 읽지 않아도, 배포 설정에 남아 있다는 것은 설정이 낡았다는 뜻이다.


# 에뮬레이터를 쓰면 인증도 로컬에만 있으므로, 운영 계정을 건드릴 위험이 없다.
# 그때는 로컬에서도 정리 동작을 그대로 돌린다 — 운영과 같은 흐름을 시험할 수 있다.
_USING_AUTH_EMULATOR = bool(os.getenv("FIREBASE_AUTH_EMULATOR_HOST"))

# 공유 Firebase 를 쓰면서도 로컬에서 정리를 허용하고 싶을 때의 탈출구.
# 실제 사용자 계정을 지울 수 있으므로 기본은 꺼 둔다.
_LOCAL_MAY_DELETE_AUTH = _USING_AUTH_EMULATOR or (
    os.getenv("LOCAL_ALLOW_AUTH_DELETE", "false").lower() in ("1", "true", "yes")
)


def _cred_path() -> Optional[Path]:
    env = os.getenv("FIREBASE_CREDENTIALS", "").strip()
    if env and Path(env).exists():
        return Path(env)
    local = Path(__file__).parent.parent.parent / "secrets" / "firebase-admin.json"
    return local if local.exists() else None


def init_firebase() -> bool:
    """Firebase Admin SDK 초기화. 성공 시 True.

    자격증명 경로 우선순위:
      1. FIREBASE_CREDENTIALS 환경변수 (파일 경로)
      2. FIREBASE_CREDENTIALS_JSON 환경변수 (JSON 원문 — Cloud Run Secret 용)
      3. secrets/firebase-admin.json (로컬 개발)
      4. Application Default Credentials (GCP 런타임)
    """
    global _initialized, _init_error
    if _initialized:
        return True
    with _init_lock:
        if _initialized:                               # 기다리는 동안 다른 스레드가 끝냈다
            return True
        return _init_firebase_locked()


def _init_firebase_locked() -> bool:
    """init_firebase 의 본체. `_init_lock` 을 쥔 채로만 부른다."""
    global _initialized, _init_error
    try:
        import firebase_admin
        from firebase_admin import credentials

        if firebase_admin._apps:                       # 이미 초기화됨
            _initialized = True
            return True

        raw = os.getenv("FIREBASE_CREDENTIALS_JSON", "").strip()
        if raw:
            import json
            cred = credentials.Certificate(json.loads(raw))
        else:
            path = _cred_path()
            cred = credentials.Certificate(str(path)) if path else credentials.ApplicationDefault()

        project = os.getenv("FIREBASE_PROJECT_ID", "personalfinancialplatform")
        firebase_admin.initialize_app(cred, {"projectId": project})
        _initialized = True
        logger.info(f"Firebase Admin 초기화 완료 (project={project})")
        return True
    except Exception as e:
        _init_error = str(e)
        logger.warning(f"Firebase Admin 초기화 실패 — 인증 비활성: {e}")
        return False


# 시계 오차 허용치(초).
# 서버 시계가 Google 보다 조금 느리면 방금 발급된 토큰의 iat 가 "미래"로 보여
# "Token used too early" 로 거부된다. 실제로 로컬에서 1~2초 뒤처져 재현됐다.
# 몇 초의 여유는 만료 판정을 그만큼만 늦출 뿐이라 안전하다 (SDK 상한은 60초).
_CLOCK_SKEW_SECONDS = 30


# ── 폐기(revocation) 확인 캐시 ───────────────────────────────────────────────────
# check_revoked=True 는 요청마다 Firebase 에 get_user 를 한 번 보낸다 (운영 실측 ~0.25초,
# 로그인한 사용자의 **모든** 요청). 운영자 결정 2026-12-04: 폐기 확인 성공을 토큰별로
# 최대 60초 기억한다. **대가: 다른 곳에서 로그아웃·비밀번호 변경·계정 비활성화로 폐기된
# 토큰이 이 인스턴스에서 최대 60초 더 통과할 수 있다.** (Cloud Run 인스턴스마다 따로 기억한다 —
# 우리 서버의 탈퇴 처리는 처리한 인스턴스에서만 즉시 지운다. 다른 인스턴스도 최대 60초이며,
# 그 창은 is_registered 의 60초 가입 캐시가 이미 갖고 있던 것과 같은 길이다.)
#
# 지키는 것
#   · 서명·exp·aud/iss 검증은 **매 요청** 로컬로 한다(check_revoked=False — 공개키는 SDK 가 캐시).
#     건너뛰는 것은 폐기 확인 왕복뿐이라 만료는 캐시와 무관하게 정확하다.
#   · 키는 토큰의 SHA-256. 원문 토큰은 키로도 값으로도 두지 않고, 로그에 남기지 않는다.
#   · 성공만 기억한다. 폐기·만료·위조·네트워크 실패는 기억하지 않는다 — 다음 요청이 다시 묻는다.
#   · 항목 수명 = min(60초, exp − 지금). 크기 상한(LRU). 스레드 안전(인증 의존성은 스레드풀, §2.8).
#   · 캐시 쪽에서 무엇이든 실패하면 예전 전체 경로(check_revoked=True)로 간다 — 실패 시 닫는다(§2.3).
#   · 우리 서버가 세션을 끝내는 일(탈퇴·인증 계정 정리)은 forget_verified_tokens(uid) 로 즉시 지운다.
_REVOCATION_CACHE_TTL_SECONDS = 60.0
_REVOCATION_CACHE_MAX = 4096
# 토큰 해시 → (유효 기한 epoch 초, uid). 삽입·조회 순서로 LRU.
_revocation_ok: "OrderedDict[str, tuple[float, str]]" = OrderedDict()
_revocation_lock = threading.Lock()
# uid → (지운 세대 번호, 지운 시각 monotonic). 지우기 **전에** 시작한 폐기 확인이 지운 **뒤에**
# 끝나 결과를 다시 넣는 경합을 막는다. 시각이 아니라 세대 번호로 가른다 — Windows 의
# monotonic 은 15ms 단위라 같은 틱 안의 '전/후' 를 못 가른다(실측: 동시 시험에서 저장이 대부분 버려졌다).
_revocation_generation = 0
_revocation_evicted_at: dict[str, tuple[int, float]] = {}
_EVICTION_MEMORY_SECONDS = 600.0


def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _revocation_cached(key: str) -> Optional[str]:
    """기억해 둔 폐기 확인이 아직 유효하면 그 uid, 아니면 None."""
    now = time.time()
    with _revocation_lock:
        hit = _revocation_ok.get(key)
        if hit is None:
            return None
        valid_until, uid = hit
        if now >= valid_until:
            del _revocation_ok[key]
            return None
        _revocation_ok.move_to_end(key)
        return uid


def _revocation_epoch() -> int:
    """폐기 확인을 시작할 때의 세대 번호 — _remember_revocation_ok 의 started 로 넘긴다."""
    with _revocation_lock:
        return _revocation_generation


def _remember_revocation_ok(key: str, uid: str, exp, started: int) -> None:
    """폐기 확인 성공을 기억한다. exp 를 모르거나 이미 지났으면 기억하지 않는다."""
    if not uid or not isinstance(exp, (int, float)):
        return
    now = time.time()
    valid_until = min(now + _REVOCATION_CACHE_TTL_SECONDS, float(exp))
    if valid_until <= now:
        return
    with _revocation_lock:
        evicted = _revocation_evicted_at.get(uid)
        if evicted is not None and evicted[0] > started:
            return                       # 확인하는 사이에 이 uid 의 세션이 끝났다
        _revocation_ok[key] = (valid_until, uid)
        _revocation_ok.move_to_end(key)
        while len(_revocation_ok) > _REVOCATION_CACHE_MAX:
            _revocation_ok.popitem(last=False)


def forget_verified_tokens(uid: str) -> None:
    """이 uid 의 폐기 확인 기억을 지운다 — 다음 요청은 Firebase 에 다시 묻는다.

    탈퇴·인증 계정 정리처럼 **우리 서버가** 세션을 끝낼 때 부른다. 이 프로세스의 캐시만
    지운다(다른 인스턴스는 최대 60초 — 모듈 주석 참고).
    """
    global _revocation_generation
    now = time.monotonic()
    with _revocation_lock:
        for k in [k for k, (_, u) in _revocation_ok.items() if u == uid]:
            del _revocation_ok[k]
        _revocation_generation += 1
        _revocation_evicted_at[uid] = (_revocation_generation, now)
        for u in [u for u, (_, t) in _revocation_evicted_at.items()
                  if now - t > _EVICTION_MEMORY_SECONDS]:
            del _revocation_evicted_at[u]


def verify_id_token(token: str) -> dict:
    """ID 토큰 검증 후 클레임 반환. 실패 시 예외.

    서명·만료·발급처는 매번 검증한다. 폐기 여부(로그아웃·비밀번호 변경·비활성화)는
    같은 토큰에 대해 최대 60초 동안 직전 확인을 믿는다 — 위 '폐기 확인 캐시' 주석.
    """
    from firebase_admin import auth as fb_auth

    key: Optional[str] = None
    try:
        key = _token_key(token)
        cached_uid = _revocation_cached(key)
    except Exception as e:
        logger.warning(f"폐기 확인 캐시 조회 실패 — 전체 확인으로 간다: {type(e).__name__}: {e}")
        key, cached_uid = None, None

    if cached_uid is not None:
        try:
            claims = fb_auth.verify_id_token(
                token, check_revoked=False, clock_skew_seconds=_CLOCK_SKEW_SECONDS,
            )
        except Exception:
            # 만료·위조 등 — 기억을 지우고 그대로 올린다 (실패는 기억하지 않는다).
            with _revocation_lock:
                _revocation_ok.pop(key, None)
            raise
        if (claims.get("uid") or claims.get("user_id")) == cached_uid:
            return claims
        # 해시가 같은데 uid 가 다르다 — 있을 수 없는 일. 믿지 않고 전체 확인으로 간다.
        logger.error("폐기 확인 캐시 uid 불일치 — 항목을 버리고 전체 확인으로 간다")
        with _revocation_lock:
            _revocation_ok.pop(key, None)

    started = _revocation_epoch()
    # check_revoked=True: 로그아웃·비밀번호 변경 후 남은 토큰을 막는다 (Firebase 왕복).
    claims = fb_auth.verify_id_token(
        token, check_revoked=True, clock_skew_seconds=_CLOCK_SKEW_SECONDS,
    )
    if key is not None:
        try:
            _remember_revocation_ok(key, claims.get("uid") or claims.get("user_id"),
                                    claims.get("exp"), started)
        except Exception as e:
            # 기억 못 해도 이번 요청은 전체 확인을 통과했다 — 다음 요청이 다시 물을 뿐이다.
            logger.warning(f"폐기 확인 캐시 저장 실패: {type(e).__name__}: {e}")
    return claims


def _bearer(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


# 가입이 확인된 uid → 확인한 시각. 매 요청마다 DB 를 읽지 않기 위한 캐시다.
# 탈퇴 시 비워야 하므로 forget_registration() 을 함께 둔다.
# 만료가 없으면 DB 와 어긋난 채 굳어버린다 (is_registered 주석 참고).
_registered: dict[str, float] = {}
_REGISTRATION_TTL_SECONDS = 60.0
# DB 를 확인할 수 없을 때 마지막 확인을 믿어 주는 상한. 무한정 믿으면 탈퇴한 계정이
# 장애 내내 통과한다 (실패 시 닫는다, §2.3). 짧은 순단만 넘기는 길이다.
_REGISTRATION_GRACE_SECONDS = 600.0
_grace_logged: dict[str, float] = {}


def forget_registration(uid: str) -> None:
    """가입 캐시에서 제거 (탈퇴·계정 정리 후 호출).

    부르는 곳은 전부 '이 uid 의 계정이 사라졌다' 는 자리라, 폐기 확인 캐시도 같이 지운다.
    """
    _registered.pop(uid, None)
    forget_verified_tokens(uid)


def is_registered(uid: str) -> bool:
    """우리 서비스에 **가입**한 계정인지.

    Firebase 인증에 성공했다고 가입한 것은 아니다. 구글 팝업 로그인은 처음
    누르는 순간 Firebase 계정을 자동으로 만들어 주기 때문에, 이것만 믿으면
    가입 절차 없이 아무나 들어오게 된다. 그래서 users 행의 존재를 가입의
    기준으로 삼는다 — 이 행은 명시적인 가입 경로에서만 만들어진다.

    캐시는 **반드시 만료돼야 한다.** 예전에는 한 번 True 가 되면 영원히
    True 였다. 그래서 users 행이 사라져도(다른 인스턴스에서 탈퇴, 로컬 DB
    초기화) 그 인스턴스는 계속 가입된 것으로 봤고, 서버가 재시작되면 같은
    계정이 갑자기 미가입으로 바뀌었다. 그 결과 "가입하면 이미 가입된 계정,
    로그인하면 가입되지 않은 계정" 이 번갈아 나왔다.

    DB 를 매번 읽지 않는 이유는 이 함수가 거의 모든 요청에서 불리기 때문이다.
    짧은 만료로 왕복을 줄이면서도 어긋남이 오래 가지 않게 한다.
    """
    now = time.time()
    seen_at = _registered.get(uid)
    if seen_at is not None and now - seen_at < _REGISTRATION_TTL_SECONDS:
        return True
    from backend.db import DBBusy, DBUnavailable
    from backend.db.users_repo import user_exists
    try:
        exists = user_exists(uid)
    except Exception as e:
        # **확인 불가는 미가입이 아니다.** 예전에는 둘을 같은 False 로 돌려줘, DB 가
        # 잠깐 흔들리는 동안 로그인한 사용자가 403 "가입되지 않은 계정입니다" 를 받고
        # 화면에서 로그아웃됐다 (ISSUES Q-41). 직전에 확인된 계정만 짧게 믿어 주고,
        # 그 밖은 503 계열(DBUnavailable)로 올린다 — 인증을 통과시키지는 않는다.
        if seen_at is not None and now - seen_at < _REGISTRATION_GRACE_SECONDS:
            if now - _grace_logged.get(uid, 0.0) >= _REGISTRATION_TTL_SECONDS:
                _grace_logged[uid] = now
                logger.warning(f"가입 확인 불가 (DB) — 직전 확인을 믿는다 uid={uid}: {e}")
            return True
        if isinstance(e, DBBusy):
            raise
        raise DBUnavailable("지금 계정을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.") from e
    if exists:
        _registered[uid] = now
        return True
    # DB 에 없다 — 캐시에 남아 있던 옛 판단을 지운다.
    _registered.pop(uid, None)
    return False


def verified_user(
    authorization: Optional[str] = Header(default=None),
) -> dict:
    """토큰만 검증한다 — **가입 여부는 보지 않는다**.

    **이 함수는 반드시 동기(def)여야 한다.**
    verify_id_token 은 폐기 확인 캐시가 비었으면 Firebase 에 네트워크 요청을 보낸다.
    async def 안에서 블로킹 호출을 하면 이벤트 루프가 그동안 멈추고, 같은
    인스턴스의 다른 사용자 요청까지 전부 대기한다. 실제로 그래서 동시 100명일 때
    처리량이 인스턴스당 2 req/s 로 주저앉았다. 동기로 두면 FastAPI 가
    스레드풀에서 실행해 여러 건이 동시에 처리된다.

    가입 절차 자체(소셜 가입 완료, 가입 여부 조회)에 쓴다. 그 외의 모든
    엔드포인트는 current_user 를 써서 가입까지 확인해야 한다.
    """
    token = _bearer(authorization)

    if not token:
        # 토큰이 없으면 끝이다. 헤더로 주장하는 신원을 믿는 경로는 없다
        # (모듈 상단의 ALLOW_INSECURE_DEV_AUTH 주석 참고).
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="로그인이 필요합니다.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not init_firebase():
        raise HTTPException(status_code=503, detail=f"인증 서버 초기화 실패: {_init_error}")

    try:
        claims = verify_id_token(token)
    except Exception as e:
        name = type(e).__name__
        if "Expired" in name:
            detail = "세션이 만료되었습니다. 다시 로그인해 주세요."
        elif "Revoked" in name:
            detail = "로그아웃된 세션입니다. 다시 로그인해 주세요."
        else:
            detail = "유효하지 않은 인증 정보입니다."
        raise HTTPException(status_code=401, detail=detail,
                            headers={"WWW-Authenticate": "Bearer"})

    uid = claims.get("uid") or claims.get("user_id")
    if not uid:
        raise HTTPException(status_code=401, detail="토큰에 사용자 식별자가 없습니다.")

    return {
        "uid":            uid,
        "email":          claims.get("email"),
        "name":           claims.get("name") or (claims.get("email") or "").split("@")[0],
        "provider":       (claims.get("firebase") or {}).get("sign_in_provider"),
        "email_verified": bool(claims.get("email_verified")),
        "picture":        claims.get("picture"),
        # 네이버 가입 때 서버가 custom token 에 실은 '네이버 화면에서 약관 동의' 확인 (routers/auth
        # ._naver_terms_claims). /social/register 만 쓰고, 네이버 세션인지·태그·시각을 거기서 다시 본다.
        "naver_terms":           claims.get("naver_terms"),
        "naver_terms_agreed_at": claims.get("naver_terms_agreed_at"),
    }


def current_user(user: dict = Depends(verified_user)) -> dict:
    """인증 + 가입 확인. 가입하지 않은 계정은 403.

    401 이 아니라 403 을 쓴다 — 토큰 자체는 유효하므로 재로그인해도 소용없고,
    프론트가 "가입이 필요합니다" 안내로 분기할 수 있어야 한다.
    """
    # DB 를 확인할 수 없으면 is_registered 가 DBUnavailable 을 올리고 main 의
    # 핸들러가 503 으로 바꾼다 (ISSUES Q-41).
    if not is_registered(user["uid"]):
        raise HTTPException(
            status_code=403,
            detail="가입되지 않은 계정입니다. 회원가입을 먼저 진행해 주세요.",
        )
    return user


def optional_user(
    authorization: Optional[str] = Header(default=None),
) -> Optional[dict]:
    """인증 선택 의존성 — 비로그인 접근이 허용된 엔드포인트용.

    토큰이 있고 가입까지 마친 계정이면 정보를 주고, 아니면 None
    (401·403 을 던지지 않는다).
    """
    try:
        user = verified_user(authorization)
    except HTTPException:
        return None
    from backend.db import DBBusy
    try:
        return user if is_registered(user["uid"]) else None
    except DBBusy:
        return None          # 비로그인 허용 경로 — 확인 못 하면 익명으로 처리한다


def require_uid(user: dict = Depends(current_user)) -> str:
    """검증된 UID 만 필요한 경우의 축약 의존성."""
    return user["uid"]


# ── 관리자 권한 · 기능 스위치 ────────────────────────────────────────────────────

def admin_user(user: dict = Depends(current_user)) -> dict:
    """관리자 전용 의존성. 관리자가 아니면 404 로 막는다.

    403 이 아니라 404 인 이유는, 403 은 "그 기능이 존재한다"를 알려주기 때문이다.
    관리 기능의 존재 자체를 숨기는 편이 낫다.
    """
    from backend.db.users_repo import is_admin as _is_admin

    if not _is_admin(user["uid"]):
        raise HTTPException(status_code=404, detail="찾을 수 없습니다.")
    return user


def _flag(key: str) -> bool:
    from backend.db.settings_repo import get_flag

    return bool(get_flag(key))


AI_DISABLED_DETAIL = "AI 분석 기능이 일시적으로 중지되었습니다. 잠시 후 다시 시도해 주세요."


def ai_enabled_for(user: Optional[dict]) -> bool:
    """이 호출자에게 AI 기능(리포트·시나리오·최적화)이 열려 있는가.

    관리자는 `ai_enabled` 스위치와 무관하게 True — 스위치를 내린 뒤 상태를 확인할
    방법이 있어야 한다. 그 밖(로그인 사용자·비로그인)은 스위치를 따른다.
    비로그인 경로(optimizer)도 이걸 거친다 — 예전에는 `ai_feature_user` 가
    `current_user` 에 묶여 있어 비로그인 엔드포인트는 관리자 스위치를 지나치지
    않았고, 비용을 멈추려고 스위치를 내려도 그 경로는 계속 돌았다 (ISSUES S-2).
    """
    if user:
        from backend.db.users_repo import is_admin as _is_admin

        if _is_admin(user["uid"]):
            return True
    return _flag("ai_enabled")


def ai_feature_user(user: dict = Depends(current_user)) -> dict:
    """AI 기능(리포트·시나리오 생성) 접근 의존성.

    관리자가 ai_enabled 를 내리면 일반 사용자는 막히고 관리자만 계속 쓸 수 있다.
    관리자까지 막으면 스위치를 내린 뒤 상태를 확인할 방법이 없어진다.
    """
    if not ai_enabled_for(user):
        raise HTTPException(status_code=503, detail=AI_DISABLED_DETAIL)
    return user


def enforce_deep_limit(user: dict, kind: str) -> None:
    """심층 분석 횟수 제한 검사. 초과하면 429 를 올린다.

    관리자와 제한이 꺼진 상태는 그냥 통과한다. 기록은 실제로 생성이 시작된 뒤에
    남긴다 — 검사 시점에 미리 남기면, 요청이 검증에서 막혀도 횟수가 깎인다.
    """
    from backend.db.users_repo import is_admin as _is_admin
    from backend.db import usage_repo

    if _is_admin(user["uid"]) or not _flag("deep_analysis_daily_limit"):
        return

    # count_recent 는 이제 실패를 삼키지 않고 올린다. 그대로 두면 500 이 나가는데,
    # 그건 사용자에게 "우리가 망가졌다" 로만 읽히고 다시 시도해도 되는지를
    # 알려주지 않는다. 실제 상황은 "지금은 확인할 수 없다" 이므로 503 이 맞다.
    #
    # 여기서 통과시키지 않는 이유: 조회가 안 되는 상황이면 잡 저장소도 리포트
    # 저장도 같이 못 돈다. 통과시켜 봐야 LLM 비용만 쓰고 결과를 못 남긴다.
    # 되는 기능을 막는 게 아니라 실패할 작업을 미리 거절하는 것이다.
    try:
        used = usage_repo.count_recent(user["uid"])
    except Exception as e:
        logger.warning(f"심층 분석 사용량 조회 실패 — 요청을 거절한다 (uid={user['uid']}): {e}")
        raise HTTPException(
            status_code=503,
            detail="사용량을 확인할 수 없어 심층 분석을 잠시 제한합니다. 잠시 후 다시 시도해 주세요.",
        )
    if used < 1:
        return

    when = usage_repo.next_available_at(user["uid"])
    detail = "심층 분석은 24시간에 한 번만 사용할 수 있습니다."
    if when:
        from datetime import datetime
        try:
            t = datetime.fromisoformat(when)
            detail += f" {t.strftime('%m월 %d일 %H:%M')} 이후 다시 사용할 수 있습니다."
        except Exception:
            pass
    raise HTTPException(status_code=429, detail=detail)


def resolve_model_tier(requested: str, user: dict) -> str:
    """요청한 분석 등급을 실제 허용 등급으로 바꾼다.

    deep_analysis_enabled 가 꺼져 있으면 일반 사용자의 'deep' 요청을 'basic' 으로
    낮춘다. 400 으로 거절하지 않는 이유는, 프론트가 심층 옵션을 이미 숨기고 있어
    여기까지 온 요청은 오래된 화면이나 캐시된 상태일 가능성이 크기 때문이다.
    기능을 실패시키는 것보다 기본 분석으로 처리하는 편이 낫다.
    """
    from backend.db.users_repo import is_admin as _is_admin

    tier = requested if requested in ("basic", "deep") else "basic"
    if tier == "deep" and not _is_admin(user["uid"]) and not _flag("deep_analysis_enabled"):
        return "basic"
    return tier
