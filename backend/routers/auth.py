"""
routers/auth.py
───────────────
인증 API.

Google·이메일은 Firebase Auth 가 프론트에서 직접 처리하므로 서버가 할 일은
① 토큰 검증(services/auth.py) ② 사용자 레코드 동기화 뿐이다.

Naver·Kakao 는 Firebase 가 기본 지원하지 않는다. 그래서 Custom Token 흐름을 쓴다:
  ① 프론트가 Naver/Kakao 로 로그인해 액세스 토큰을 받는다
  ② 그 토큰을 이 서버로 보낸다
  ③ 서버가 Naver/Kakao API 로 토큰을 **검증**하고 프로필을 받는다
  ④ 서버가 Firebase Custom Token 을 발급한다
  ⑤ 프론트가 그 토큰으로 Firebase 에 로그인한다 → 이후는 Google 과 동일

③이 핵심이다. 클라이언트가 보낸 프로필을 그대로 믿으면 남의 계정을 사칭할 수
있으므로, 반드시 공급자 API 에 직접 물어 확인한다.
"""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Optional

import requests
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.db import users_repo
from backend.routers._errors import hidden_http_error
from backend.services.auth import (
    current_user, verified_user, init_firebase, is_registered, forget_registration,
    _IS_MANAGED_RUNTIME, _LOCAL_MAY_DELETE_AUTH, _USING_AUTH_EMULATOR,
)
from backend.services.credentials import (
    normalize_username, validate_username, validate_password, validate_email,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])

# 소셜 로그인 서버(카카오·네이버)와 통신 자체가 실패했을 때 사용자에게 보내는 문장.
# 예전에는 requests 예외 문구(접속 주소·재시도 횟수·JSON 파싱 오류)를 detail 에
# 붙여 보냈고, 로그인 창이 그대로 보여 줬다. 원인은 로그로만 남긴다.
_NAVER_UNREACHABLE = "네이버 로그인 서버와 통신하지 못했습니다. 잠시 후 다시 시도해 주세요."
_KAKAO_UNREACHABLE = "카카오 로그인 서버와 통신하지 못했습니다. 잠시 후 다시 시도해 주세요."

# Firebase 웹 API 키 — 비밀이 아니다(프론트 번들에 그대로 들어간다).
# 아이디 로그인에서 비밀번호를 대조할 때 Identity Toolkit 호출에 쓴다.
FIREBASE_WEB_API_KEY = os.getenv(
    "FIREBASE_WEB_API_KEY", "AIzaSyCSjie4HV_Z8zEnlowZDW33qTRdpstTIVE")
# 인증 에뮬레이터를 쓰면 이 주소도 함께 옮겨야 한다.
# 가입은 Admin SDK 가 처리해 에뮬레이터를 자동으로 따라가지만, 로그인·비밀번호
# 재설정은 이 REST 주소를 직접 부르기 때문이다. 한쪽만 옮기면 "가입은 되는데
# 로그인은 안 되는" 상태가 된다.
_AUTH_EMU = os.getenv("FIREBASE_AUTH_EMULATOR_HOST", "").strip()
IDENTITY_TOOLKIT = (
    f"http://{_AUTH_EMU}/identitytoolkit.googleapis.com/v1"
    if _AUTH_EMU else
    "https://identitytoolkit.googleapis.com/v1"
)

NAVER_CLIENT_ID     = os.getenv("NAVER_CLIENT_ID", "")
NAVER_CLIENT_SECRET = os.getenv("NAVER_CLIENT_SECRET", "")
KAKAO_REST_API_KEY  = os.getenv("KAKAO_REST_API_KEY", "")
# 카카오 JS SDK 초기화용 키. 미설정이면 REST 키를 쓴다 —
# 카카오는 두 키가 다르지만, 앱에 따라 REST 키로도 JS 초기화가 동작한다.
KAKAO_JS_KEY        = os.getenv("KAKAO_JS_KEY", "")
# 요청할 카카오 동의항목. 콘솔에서 "사용함"으로 켠 것만 넣을 수 있고,
# 권한이 없는 항목을 요청하면 인가 단계에서 거부된다.
#
# account_email 은 기본으로 넣지 않는다 — 개인 개발자 앱에서는 "권한 없음"이라
# 요청 자체가 막힌다(비즈 앱 전환이 필요하다). 이메일이 없어도 카카오 고유 ID로
# 계정을 구분할 수 있으므로 로그인에는 지장이 없다.
# 비즈 앱 전환 후에는 KAKAO_SCOPE=account_email 처럼 넣어 주면 된다.
KAKAO_SCOPE         = os.getenv("KAKAO_SCOPE", "").strip()
# 카카오 개발자 콘솔 → 보안 → Client Secret 을 "사용함"으로 켠 경우에만 필요하다.
KAKAO_CLIENT_SECRET = os.getenv("KAKAO_CLIENT_SECRET", "")


# ── 현재 사용자 ────────────────────────────────────────────────────────────────

@router.get("/status")
def signup_status(user: dict = Depends(verified_user)):
    """이 토큰의 계정이 **가입**돼 있는지.

    구글 팝업은 처음 누르는 순간 Firebase 계정을 만들어 버리므로, 로그인 성공
    여부만으로는 가입 여부를 알 수 없다. 프론트는 소셜 로그인 직후 이걸 물어
    가입 화면으로 보낼지 그대로 들여보낼지 정한다.
    """
    # 가입 여부는 user_exists 로 판정한다 — DB 를 못 읽으면 503 이다. get_user 의 None 은
    # '없음' 과 '못 읽음' 이 같아, 장애 중 소셜 로그인이 가입한 사람을 미가입으로
    # 돌려보냈다 (ISSUES Q-41).
    registered = users_repo.user_exists(user["uid"])
    row = users_repo.get_user(user["uid"]) if registered else None
    return {
        "registered": registered,
        "username":   (row or {}).get("username"),
        # 아이디 자동 제안 — 가입 화면의 기본값으로 쓴다.
        "suggested_username": None if registered else _auto_username(
            user.get("name") or "", user["uid"], (user.get("email") or "").split("@")[0]),
        "email":      user.get("email"),
        "provider":   user.get("provider"),
    }


def _adopt_default_nickname(user: dict, row: dict) -> dict:
    """예전에 가입한 구글·네이버 회원의 닉네임을 계정 이름으로 바꾼다 (2026-12-02 이전 가입분).

    그때는 닉네임에 영문 아이디를 넣었다. 사용자가 닉네임을 **바꾼 적이 없을 때만**
    (닉네임이 비었거나 아이디와 같을 때) 바꾼다 — 직접 정한 닉네임은 건드리지 않는다.
    """
    nickname = _default_nickname(user)
    current = (row.get("name") or "").strip()
    if not nickname or (current and current != (row.get("username") or "")):
        return row
    if current == nickname:
        return row
    if users_repo.update_profile(user["uid"], nickname):
        return {**row, "name": nickname}
    logger.warning(f"기본 닉네임 반영 실패 {user['uid']}")
    return row


@router.get("/me")
def get_me(user: dict = Depends(current_user)):
    """로그인한 사용자 정보. 가입하지 않은 계정은 current_user 가 403 을 낸다.

    예전에는 여기서 users 행을 자동으로 만들었다. 그 탓에 가입한 적 없는
    구글 계정도 처음 로그인하는 순간 계정이 생겨 그냥 들어와졌다.
    이제 행 생성은 가입 경로에서만 한다.
    """
    users_repo.touch_login(user["uid"])
    row = users_repo.get_user(user["uid"]) or {}
    if row.get("disabled"):
        raise HTTPException(status_code=403, detail="비활성화된 계정입니다.")
    row = _adopt_default_nickname(user, row)
    return {
        "uid":            user["uid"],
        "username":       row.get("username"),
        "email":          row.get("email") or user.get("email"),
        "name":           row.get("name") or user.get("name"),
        "provider":       row.get("provider") or user.get("provider"),
        "email_verified": user.get("email_verified", False),
        "photo_url":      row.get("photo_url"),
        "created_at":     row.get("created_at"),
    }


# 표시 이름 상한. 프론트(AccountSettings)의 maxLength 와 같은 값이어야 한다 —
# 한쪽만 바꾸면 저장이 조용히 잘리거나 영문 원시 오류가 나간다.
DISPLAY_NAME_MAX = 20

# 가입할 때 공급자가 알려 준 이름을 기본 닉네임으로 쓰는 공급자 (운영자 결정 2026-12-02).
# 카카오는 실명이 아니라 카카오 닉네임을 주므로 여기에 넣지 않았다.
NAME_AS_NICKNAME_PROVIDERS = ("google.com", "naver")


def _clean_display_name(raw: Optional[str]) -> Optional[str]:
    """공급자가 준 이름을 표시 이름으로 다듬는다. 쓸 수 없으면 None.

    공백을 하나로 접고 앞뒤를 자른 뒤, 닉네임 한도(DISPLAY_NAME_MAX)에 맞춰 자른다.
    """
    name = " ".join(str(raw or "").split())
    return name[:DISPLAY_NAME_MAX].strip() or None


def _social_provider(user: dict) -> Optional[str]:
    """토큰의 실제 가입 공급자. 카카오·네이버는 Custom Token 이라 sign_in_provider 가
    "custom" 이므로 uid 접두어에서 되살린다."""
    for prefix in ("kakao", "naver"):
        if str(user.get("uid") or "").startswith(f"{prefix}:"):
            return prefix
    return user.get("provider")


def _default_nickname(user: dict) -> Optional[str]:
    """이름을 기본 닉네임으로 쓰는 공급자면 그 이름, 아니면 None."""
    if _social_provider(user) not in NAME_AS_NICKNAME_PROVIDERS:
        return None
    return _clean_display_name(user.get("name"))


class ProfileUpdate(BaseModel):
    # 길이 검사는 아래에서 한국어 문구로 처리한다. 여기서 막으면 Pydantic 이
    # 영어 원시 오류를 그대로 내보낸다.
    name: Optional[str] = Field(default=None, max_length=200)
    # 로그인 후 처음 열릴 시장 ('US' | 'KR')
    default_market: Optional[str] = None
    # 나이(age · clear_age)는 2026-12-02 에 뺐다 — 쓰는 곳이 없는 개인정보였다(schema.py).
    # 옛 화면이 보내도 Pydantic 이 모르는 필드로 버린다(저장하지 않는다).


@router.patch("/me")
def patch_me(body: ProfileUpdate, user: dict = Depends(current_user)):
    """닉네임·기본 시장 변경. 이메일은 로그인 식별자라 여기서 바꾸지 않는다."""
    name = body.name.strip() if body.name is not None else None
    if name is not None:
        if not name:
            raise HTTPException(status_code=400, detail="표시 이름을 입력해 주세요.")
        if len(name) > DISPLAY_NAME_MAX:
            raise HTTPException(status_code=400,
                                detail=f"표시 이름은 {DISPLAY_NAME_MAX}자 이하로 입력해 주세요.")
    if body.default_market is not None and body.default_market not in ("US", "KR"):
        raise HTTPException(status_code=400, detail="시장 값이 올바르지 않습니다.")
    if name is None and body.default_market is None:
        raise HTTPException(status_code=400, detail="변경할 내용이 없습니다.")
    if not users_repo.update_profile(user["uid"], name, default_market=body.default_market):
        raise HTTPException(status_code=400, detail="저장하지 못했습니다.")
    return users_repo.get_user(user["uid"])


# 탈퇴 중 DB 삭제를 다시 시도하기 전 기다리는 시간(초). 시도는 이 길이 + 1 번이다 —
# 풀의 순간 고갈·연결 재수립처럼 1~2초면 풀리는 실패를 넘긴다. 요청 스레드에서 자므로 짧게.
_WITHDRAW_DB_RETRY_DELAYS = (0.5, 1.5)

_WITHDRAW_FAILED = "탈퇴 처리에 실패했습니다. 잠시 후 다시 시도해 주세요."
# 인증 계정은 지웠는데 DB 행을 못 지운 경우. 로그인은 이미 불가능하다 — 사용자가 다시 시도할
# 방법은 없으므로(토큰이 더는 검증되지 않는다) 무엇이 일어나는지만 알린다.
_WITHDRAW_DATA_PENDING = (
    "로그인 계정은 삭제했지만, 일시적인 오류로 저장된 데이터를 아직 지우지 못했습니다. "
    "남은 데이터는 자동으로 다시 삭제하며, 그래도 남으면 운영자가 확인해 삭제합니다."
)


@router.delete("/me")
def delete_me(user: dict = Depends(current_user)):
    """회원 탈퇴 — DB 개인 데이터 + Firebase 계정 모두 삭제.

    **인증 계정을 먼저 지운다.** 로그인 가능 여부를 가르는 것은 그쪽이라,
    거기부터 없애야 중간에 실패해도 "탈퇴했는데 로그인은 되는" 상태가 생기지 않는다.
    인증 계정을 못 지우면 아무것도 지우지 않고 실패로 끝낸다 — 개인 데이터만
    날아가고 계정 껍데기가 남는 것이 가장 나쁜 결과이기 때문이다.

    그 순서의 대가는 '인증 계정은 지웠는데 DB 삭제가 실패' 하는 반대쪽 틈이다. 예전에는 그때도
    200 을 줬고 화면은 로그아웃만 했다 — 사용자는 다 지워졌다고 믿는데 보유·거래 기록이 남았다(§2.3).
    이제 틈을 세 겹으로 좁힌다.
      ① 인증 계정을 지우기 **전에** DB 를 읽어 본다. 지금 DB 가 죽어 있으면 아무것도 지우지 않고 503.
      ② 인증 계정을 지운 뒤 DB 삭제가 실패하면 짧게 다시 시도한다(`_WITHDRAW_DB_RETRY_DELAYS`).
      ③ 그래도 실패하면 logger.error + 503(`account_deleted: true`) 으로 사실대로 알린다. 남은 행은
         수집기 주기의 `purge_orphan_user_rows` 가 '인증 저장소에 없는 uid' 로 찾아 지운다 —
         이메일이 없는 카카오 계정은 재가입 정리(_reconcile_account, 이메일 기준)로는 못 찾는다.
    """
    uid = user["uid"]

    # ① 인증 계정을 지운 뒤에야 DB 가 죽어 있다는 걸 알면 되돌릴 수 없다. 먼저 본다.
    try:
        users_repo.user_exists(uid)
    except Exception as e:
        raise hidden_http_error(logger, f"탈퇴 전 DB 확인 uid={uid}", e,
                                status_code=503, message=_WITHDRAW_FAILED)

    if not init_firebase():
        raise HTTPException(status_code=503, detail="인증 서버를 사용할 수 없습니다.")
    from firebase_admin import auth as fb_auth

    try:
        fb_auth.delete_user(uid)
    except fb_auth.UserNotFoundError:
        # 이미 없는 계정이면 지울 것이 없으니 계속 진행한다.
        pass
    except Exception as e:
        # 예외 **종류**로 판정한다. 예전에는 문자열에 "NOT_FOUND" 가 있으면 '이미
        # 없음' 으로 봤는데, CONFIGURATION_NOT_FOUND(프로젝트·에뮬레이터 설정
        # 오류)·PROJECT_NOT_FOUND 도 그 문자열을 품는다. 그 경우 인증 계정은 그대로
        # 둔 채 아래에서 개인 데이터만 지웠다 — 이 함수 docstring 이 '가장 나쁜
        # 결과' 라고 부르는 바로 그 상태다.
        logger.error(f"Firebase 계정 삭제 실패 {uid}: {e}")
        raise HTTPException(status_code=503, detail=_WITHDRAW_FAILED)

    # ② 짧게 다시 시도한다. 'error' 가 없는 deleted=False 는 행이 원래 없었다는 뜻(성공)이다.
    result = users_repo.delete_user(uid)
    for delay in _WITHDRAW_DB_RETRY_DELAYS:
        if "error" not in result:
            break
        logger.warning(f"탈퇴: DB 삭제 실패, {delay}초 뒤 다시 시도 uid={uid}")
        time.sleep(delay)
        result = users_repo.delete_user(uid)
    forget_registration(uid)

    if "error" in result:
        # ③ 실패 사유(DB 예외 문자열)는 delete_user 가 로그로 남겼다 — 응답에는 싣지 않는다 (§2.3).
        logger.error(f"탈퇴: 인증 계정은 삭제됐으나 DB 행 삭제 실패 — 정리 작업이 다시 지운다 uid={uid}")
        return JSONResponse(status_code=503, content={
            "detail": _WITHDRAW_DATA_PENDING, "account_deleted": True,
        })

    result["firebase_deleted"] = True
    return result


# 인증 저장소에 없는 users 행 정리 — 프로세스당 이 간격에 한 번만 실제로 돈다(수집기는 20분마다,
# 시장별로 부른다). 한 번에 지울 수 있는 상한을 넘으면 아무것도 지우지 않는다(아래 docstring).
_ORPHAN_SWEEP_INTERVAL_SEC = 3600
_ORPHAN_SWEEP_MAX_DELETE = 5
_orphan_sweep_last = -float("inf")


def purge_orphan_user_rows(*, force: bool = False) -> Optional[int]:
    """Firebase 인증 계정이 없는 users 행을 지운다. 지운 수, 건너뛰었거나 실패면 None.

    탈퇴(`delete_me`)는 인증 계정을 먼저 지운다. 그 뒤 DB 삭제가 실패하면 행(과 CASCADE 로 보유·
    거래·리포트, 그리고 AI 피드백·잡)이 남는데, 로그인할 수 없으니 사용자가 다시 지울 방법이 없다.
    이메일이 있는 계정은 같은 이메일로 재가입할 때 `_reconcile_account` 가 치우지만 이메일이 없는
    카카오 계정은 그 길도 없다. 그래서 수집기(routers/internal.collect_prices)가 주기적으로 찾는다.

    지우는 일이라 **닫힌 쪽**으로 둔다.
      · `_may_delete_orphan_db_row` 와 같은 조건 — 운영(인증과 DB 가 짝)에서만, 예약 주소는 제외.
        로컬·에뮬레이터의 '없음' 은 근거가 못 된다(그 함수 docstring).
      · '없음' 은 Firebase 가 `get_users` 의 not_found 로 **답한** uid 만. 조회가 실패하면 아무것도
        지우지 않는다.
      · 한 번에 `_ORPHAN_SWEEP_MAX_DELETE` 를 넘게 '없음' 이 나오면 설정 오류(다른 프로젝트를 보고
        있다 등)일 수 있다 — 하나도 지우지 않고 logger.error 로 운영자를 부른다.
    """
    global _orphan_sweep_last
    if not _may_delete_orphan_db_row(""):
        return None                                  # 로컬 — 조용히 건너뛴다 (정상)
    now = time.monotonic()
    if not force and now - _orphan_sweep_last < _ORPHAN_SWEEP_INTERVAL_SEC:
        return None
    _orphan_sweep_last = now

    try:
        rows = users_repo.list_account_refs()
    except Exception as e:
        logger.warning(f"고아 users 행 정리 건너뜀: 사용자 목록을 읽지 못했다 (다음 주기에 다시): {e}")
        return None
    candidates = sorted(uid for uid, email in rows if not _is_reserved(email or ""))
    if not candidates:
        return 0
    if not init_firebase():
        logger.warning("고아 users 행 정리 건너뜀: Firebase Admin 초기화 실패")
        return None
    from firebase_admin import auth as fb_auth

    missing: list[str] = []
    try:
        for i in range(0, len(candidates), 100):                 # get_users 한 번에 100개까지
            res = fb_auth.get_users([fb_auth.UidIdentifier(u) for u in candidates[i:i + 100]])
            missing += [ident.uid for ident in res.not_found]
    except Exception as e:
        logger.warning(f"고아 users 행 정리 건너뜀: 인증 계정 조회 실패 — '없음' 으로 읽지 않는다: {e}")
        return None
    if not missing:
        return 0
    if len(missing) > _ORPHAN_SWEEP_MAX_DELETE:
        logger.error(
            f"고아 users 행 정리 중단: 인증 계정이 없는 행이 {len(missing)}개 — 상한 "
            f"{_ORPHAN_SWEEP_MAX_DELETE} 을 넘어 설정 오류일 수 있어 지우지 않는다. 직접 확인이 필요하다.")
        return None

    n = 0
    for uid in missing:
        out = users_repo.delete_user(uid)
        forget_registration(uid)
        if "error" in out:
            logger.warning(f"고아 users 행 삭제 실패 (다음 주기에 다시) uid={uid}")
            continue
        if out.get("deleted"):
            n += 1
            logger.warning(f"인증 계정 없는 users 행 정리(탈퇴 잔해): uid={uid}")
    return n


# ── Naver / Kakao — Custom Token 발급 ─────────────────────────────────────────

class OAuthTokenIn(BaseModel):
    access_token: str = Field(min_length=10)
    # 가입 화면에서 눌렀는지 여부. 로그인 화면에서는 가입한 적 없는 계정을 막는다.
    # (BaseModel.register 와 이름이 겹치지 않도록 signup 으로 둔다)
    signup: bool = False


# ── 가입 동의 (2026-12-02) ─────────────────────────────────────────────────────
# 가입 화면의 필수 확인 두 개 — '만 14세 이상입니다' · '이용약관에 동의합니다'. 화면에서만 막으면
# 우회할 수 있으므로 가입을 끝내는 두 경로(/signup · /social/register)가 다시 검사한다.
# 카카오·네이버·구글은 공급자 인증(custom token 발급) 뒤 /social/register 를 거쳐야 users 행이
# 생기므로 거기서 막히면 가입이 안 된다 — 프론트는 실패하면 방금 만든 인증 계정을 지운다
# (AuthModal.afterSocialAuth → discardSignIn). 기존 가입자의 로그인은 이 검사를 지나지 않는다.
#
# 약관 버전은 프론트 `components/auth/signupConsent.ts` 의 TERMS_VERSION 과 같아야 한다
# (backend/tests/test_signup_consent.py 가 대조한다). 약관을 고치면 둘을 같이 올린다 —
# 옛 화면이 옛 버전을 보내면 새로 고침을 안내한다.
# '개인정보 수집 동의' 체크박스는 두지 않는다: 계정 운영에 필요한 정보는 계약 이행 근거로
# 처리하고(개인정보 보호법 제15조①4호) 가입 화면 고지·처리방침으로 알린다.
TERMS_VERSION = "2026-12-02"


class ConsentIn(BaseModel):
    """가입 동의. 값 검사는 `_require_consent` 가 한국어로 한다 — Field 제약은 영문 원시 오류를 낸다."""
    age14: bool = False
    terms_version: Optional[str] = None


# 동의 필드가 **아예 없는** 요청 — 동의 화면이 생기기 전에 열어 둔 옛 화면(배포 전 탭)이 보낸다.
# 그 화면에는 체크박스가 없으므로 '확인란에 체크' 를 안내하면 사용자는 없는 칸을 찾는다.
_OLD_SCREEN = "가입 화면이 바뀌었습니다. 페이지를 새로 고친 뒤 필수 항목에 체크해 주세요."


def _require_consent(age14: bool, terms_version: Optional[str], *, fields_sent: bool = True) -> None:
    """필수 확인이 빠졌으면 400. 통과하면 아무것도 돌려주지 않는다.

    `fields_sent=False` 는 요청에 동의 필드가 하나도 없었다는 뜻이다(옛 화면) — 새로 고침을 안내한다.
    새 화면은 체크하지 않았어도 `age14` 키를 늘 보낸다(signupConsent.consentPayload).
    """
    if not fields_sent:
        raise HTTPException(status_code=400, detail=_OLD_SCREEN)
    if not age14:
        raise HTTPException(status_code=400,
                            detail="만 14세 이상만 가입할 수 있습니다. 확인란에 체크해 주세요.")
    version = (terms_version or "").strip()
    if not version:
        raise HTTPException(status_code=400, detail="이용약관에 동의해야 가입할 수 있습니다.")
    if version != TERMS_VERSION:
        raise HTTPException(
            status_code=400,
            detail="이용약관이 바뀌었습니다. 페이지를 새로 고친 뒤 다시 동의해 주세요.",
        )


def _mask_email(email: Optional[str]) -> str:
    """로그용 이메일 가림 — 'kimzz@example.com' → 'k***@e***.com'.

    로그(Cloud Logging)에는 이메일 원문을 남기지 않는다 — 보관 기간 동안 그대로 남는 개인정보다.
    uid 가 있는 자리는 uid 를 쓰고, 이메일밖에 없는 자리(가입 전 조회)만 이 가림을 쓴다.
    """
    e = (email or "").strip()
    if not e:
        return "(없음)"
    local, at, domain = e.rpartition("@")
    if not at:
        return f"{e[:1]}***"
    host, dot, tld = domain.rpartition(".")
    if not dot:
        host, tld = domain, ""
    return f"{local[:1]}***@{host[:1]}***{dot}{tld}"


def _provider_label(p: Optional[str]) -> str:
    """가입 공급자를 사용자에게 보여줄 이름으로."""
    return {
        "google.com": "Google", "password": "이메일·비밀번호",
        "naver": "네이버", "kakao": "카카오",
    }.get(p or "", "다른 방법")


def _auto_username(seed: str, uid: str, *fallback_seeds: str) -> Optional[str]:
    """SNS 가입자에게 아이디를 자동으로 부여한다.

    구글·카카오로 가입하면 아이디를 입력할 기회가 없다. 그런데 아이디가 없으면
    화면에 표시할 이름도 없고, 나중에 아이디 로그인으로 전환할 수도 없다.
    닉네임·이메일 앞부분을 규칙에 맞게 다듬어 쓰고, 겹치면 뒤에 숫자를 붙인다.
    씨앗을 차례로 보고 영문 4자 이상이 남는 첫 것을 쓴다 — 한글 이름(구글·네이버)은
    다듬으면 비므로 그다음 씨앗(이메일 앞부분)으로 넘어간다.
    """
    import re
    base = ""
    for s in (seed, *fallback_seeds):
        base = re.sub(r"[^a-z0-9_-]", "", (s or "").lower())
        base = re.sub(r"^[^a-z]+", "", base)[:14]
        if len(base) >= 4:
            break
    if len(base) < 4:
        base = f"user{uid[:6].lower()}"
        base = re.sub(r"[^a-z0-9]", "", base)[:14]
    for suffix in ("", *(str(i) for i in range(1, 50))):
        cand = f"{base}{suffix}"[:20]
        if len(cand) >= 4 and not users_repo.username_taken(cand):
            return cand
    return None


def _issue_custom_token(uid: str, email: Optional[str], name: Optional[str],
                        provider: str, photo: Optional[str],
                        register: bool = False) -> dict:
    """검증된 프로필로 Firebase Custom Token 발급.

    register=False (로그인) 이면 가입한 적 없는 계정은 거부한다. 가입 절차를
    거치지 않고 소셜 버튼만으로 계정이 생기면 "가입"이라는 단계가 무의미해진다.

    register=True (가입) 여도 여기서 users 행을 만들지는 **않는다**. 아이디를
    정해야 가입이 끝나며, 그 처리는 /auth/social/register 가 맡는다. 공급자마다
    가입 흐름이 달라지지 않도록 한 곳으로 모았다.
    """
    if not init_firebase():
        raise HTTPException(status_code=503, detail="인증 서버를 사용할 수 없습니다.")
    from firebase_admin import auth as fb_auth

    if not register and not is_registered(uid):
        raise HTTPException(
            status_code=404,
            detail="가입되지 않은 계정입니다. 회원가입을 먼저 진행해 주세요.",
        )
    if register and is_registered(uid):
        raise HTTPException(status_code=409, detail="이미 가입된 계정입니다. 로그인해 주세요.")

    try:
        existing = fb_auth.get_user(uid)
    except Exception:
        existing = None
    if existing is not None:
        # 이미 있는 Firebase 계정에 표시 이름이 비어 있으면 채운다 — ID 토큰의 name 은
        # 이 값에서 나오고, 가입·로그인 때 기본 닉네임을 정하는 근거다.
        if name and not getattr(existing, "display_name", None):
            try:
                fb_auth.update_user(uid, display_name=name)
            except Exception as e:
                logger.warning(f"표시 이름 채우기 실패 {uid}: {e}")
    else:
        try:
            fb_auth.create_user(
                uid=uid, email=email or None, display_name=name or None,
                photo_url=photo or None,
            )
        except Exception as e:
            # 같은 이메일이 다른 공급자로 이미 있으면 계정 연결이 필요하다.
            if "EMAIL_EXISTS" in str(e).upper():
                raise HTTPException(
                    status_code=409,
                    detail="이미 다른 방법으로 가입된 이메일입니다. 기존 방식으로 로그인해 주세요.",
                )
            logger.warning(f"create_user 실패 {uid}: {e}")
            fb_auth.create_user(uid=uid)      # 이메일 없이라도 생성

    if not register:
        users_repo.touch_login(uid)
    token = fb_auth.create_custom_token(uid, {"provider": provider})
    return {"custom_token": token.decode() if isinstance(token, bytes) else token,
            "uid": uid, "provider": provider}


_PROVIDER_CACHE: dict = {"at": 0.0, "value": None}
_PROVIDER_TTL = 300      # 초


def _firebase_signin_config() -> dict:
    """Firebase 에 실제로 켜져 있는 로그인 수단을 조회한다.

    하드코딩하면 콘솔에서 껐다 켰을 때 프론트 버튼과 어긋난다. Admin 자격증명으로
    Identity Toolkit 설정을 읽어 실제 상태를 쓰되, 매 요청 조회는 낭비이므로
    5분 캐시한다. 조회에 실패하면 빈 dict 를 돌려 호출부가 기본값을 쓰게 한다.
    """
    now = time.time()
    if _PROVIDER_CACHE["value"] is not None and now - _PROVIDER_CACHE["at"] < _PROVIDER_TTL:
        return _PROVIDER_CACHE["value"]

    result: dict = {}
    try:
        if init_firebase():
            import google.auth.transport.requests as greq
            import firebase_admin
            app = firebase_admin.get_app()
            creds = app.credential.get_credential()
            creds.refresh(greq.Request())
            project = os.getenv("FIREBASE_PROJECT_ID", "personalfinancialplatform")
            headers = {"Authorization": f"Bearer {creds.token}"}
            cfg = requests.get(
                f"https://identitytoolkit.googleapis.com/v2/projects/{project}/config",
                headers=headers, timeout=8,
            ).json()
            result["password"] = bool((cfg.get("signIn") or {}).get("email", {}).get("enabled"))

            idps = requests.get(
                f"https://identitytoolkit.googleapis.com/v2/projects/{project}"
                "/defaultSupportedIdpConfigs",
                headers=headers, timeout=8,
            ).json()
            enabled = {
                c.get("name", "").rsplit("/", 1)[-1]
                for c in (idps.get("defaultSupportedIdpConfigs") or [])
                if c.get("enabled")
            }
            result["google"] = "google.com" in enabled
            result["apple"] = "apple.com" in enabled
    except Exception as e:
        logger.debug(f"로그인 수단 조회 실패 — 기본값 사용: {e}")

    _PROVIDER_CACHE.update(at=now, value=result)
    return result


# 카카오가 토큰 교환 단계에서 돌려주는 '설정 문제' 오류들.
# 실제 로그인이 실패했을 때 원인을 사용자에게 그대로 보여주기 위해 쓴다.
KAKAO_SETUP_ERRORS = {
    "KOE101": "카카오 REST API 키가 유효하지 않습니다. 개발자 콘솔 → 앱 키 → "
              "'REST API 키'(소문자+숫자 32자)를 넣어 주세요.",
    "KOE010": "Client Secret 이 일치하지 않습니다. 개발자 콘솔 → 보안에서 Client Secret 을 "
              "'사용함'으로 켰다면 .env 의 KAKAO_CLIENT_SECRET 에 그 값을 넣어야 합니다.",
    "KOE004": "카카오 로그인이 활성화되지 않았습니다. 개발자 콘솔 → 제품 설정 → "
              "카카오 로그인 → 활성화 설정을 켜 주세요.",
    "KOE006": "Redirect URI 가 등록되지 않았습니다. 개발자 콘솔 → 제품 설정 → "
              "카카오 로그인 → Redirect URI 에 "
              "http://localhost:3000/auth/kakao/callback 을 추가해 주세요.",
    "KOE003": "Redirect URI 가 일치하지 않습니다. 콘솔에 등록한 주소와 정확히 같아야 합니다.",
    "KOE205": "요청한 동의항목이 설정되지 않았습니다. 개발자 콘솔 → 카카오 로그인 → "
              "동의항목에서 해당 항목을 '사용함'으로 바꾸거나, KAKAO_SCOPE 를 비워 주세요.",
    "KOE207": "요청한 동의항목에 접근 권한이 없습니다. 이메일(account_email)은 "
              "비즈 앱 전환이 필요합니다. KAKAO_SCOPE 를 비워 두면 이메일 없이 로그인됩니다.",
}


def _kakao_config_error() -> str:
    """카카오 설정이 명백히 잘못됐는지 **로컬에서만** 판정한다. 문제없으면 빈 문자열.

    예전에는 카카오 토큰 엔드포인트에 일부러 실패하는 요청을 보내 확인했다.
    그 방식은 상대 서버의 오류 로그를 쌓아 KOE010 경고 메일까지 발송되게 만들었다.
    남의 시스템에 의도적으로 실패 트래픽을 보내는 건 헬스체크로 쓸 방법이 아니다.

    그래서 네트워크 호출 없이 형식만 본다. 실수의 대부분은 키 자리를 바꿔 넣는
    것이고(REST 키 ↔ Client Secret ↔ JavaScript 키), 이건 형식으로 잡힌다.
    나머지 설정 문제(로그인 미활성화, Redirect URI 등)는 실제 로그인이 실패하는
    시점에 KAKAO_SETUP_ERRORS 로 정확한 원인을 알려준다.
    """
    if not KAKAO_REST_API_KEY:
        return "KAKAO_REST_API_KEY 가 설정되지 않았습니다."

    # 카카오 앱 키(네이티브/REST/JavaScript/Admin)는 모두 소문자 16진수 32자다.
    # Client Secret 은 대소문자가 섞인 32자라 여기서 걸러진다.
    if not re.fullmatch(r"[0-9a-f]{32}", KAKAO_REST_API_KEY):
        return ("KAKAO_REST_API_KEY 형식이 올바르지 않습니다. 개발자 콘솔 → 앱 키 → "
                "'REST API 키'(소문자+숫자 32자)를 넣어 주세요. "
                "Client Secret(대소문자 혼합)이나 JavaScript 키가 아닙니다.")

    if KAKAO_CLIENT_SECRET and KAKAO_CLIENT_SECRET == KAKAO_REST_API_KEY:
        return "KAKAO_CLIENT_SECRET 에 REST API 키와 같은 값이 들어 있습니다."

    return ""


@router.get("/providers")
def list_providers():
    """활성화된 로그인 수단 — 프론트가 버튼 노출 여부를 판단한다."""
    live = _firebase_signin_config()
    kakao_reason = _kakao_config_error()
    return {
        "google":   live.get("google", False),
        "password": live.get("password", True),
        "apple":    live.get("apple", False),
        # Naver·Kakao 는 Firebase 가 아니라 우리 서버가 처리하므로 키 유무로 판단한다.
        "naver": bool(NAVER_CLIENT_ID and NAVER_CLIENT_SECRET),
        "kakao": not kakao_reason,
        "kakao_error": kakao_reason,
        # 프론트가 SDK 를 초기화하는 데 필요한 공개 키. 비밀키는 내려보내지 않는다.
        # 비어 있으면 프론트는 REST OAuth(팝업) 경로를 쓴다.
        "kakao_js_key":     KAKAO_JS_KEY if KAKAO_REST_API_KEY else "",
        "naver_client_id":  NAVER_CLIENT_ID if (NAVER_CLIENT_ID and NAVER_CLIENT_SECRET) else "",
    }


class NaverCodeIn(BaseModel):
    code: str = Field(min_length=5)
    state: str = Field(min_length=1)
    redirect_uri: str = Field(min_length=5)
    # 가입 화면에서 눌렀는지 여부. 로그인 화면에서는 가입한 적 없는 계정을 막는다.
    signup: bool = False


@router.get("/naver/authorize-url")
def naver_authorize_url(redirect_uri: str, state: str = ""):
    """네이버 인가 페이지 URL. 프론트가 이 주소를 팝업으로 연다."""
    if not (NAVER_CLIENT_ID and NAVER_CLIENT_SECRET):
        raise HTTPException(status_code=503, detail="네이버 로그인이 설정되지 않았습니다.")
    from urllib.parse import urlencode
    q = urlencode({
        "client_id": NAVER_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        # 네이버는 state 를 필수로 요구한다(CSRF 방지). 프론트가 만들어 보낸 값을
        # 그대로 싣고, 콜백에서 되돌아온 값과 대조한다.
        "state": state,
        # 네이버에 이미 로그인돼 있으면 계정 선택 화면 없이 통과한다.
        # reauthenticate 는 매번 로그인 화면을 띄워 다른 계정으로 들어갈 수 있게 한다
        # (네이버에는 카카오의 select_account 에 해당하는 값이 없다).
        "auth_type": "reauthenticate",
    })
    return {"url": f"https://nid.naver.com/oauth2.0/authorize?{q}"}


@router.post("/naver/callback")
def naver_callback(body: NaverCodeIn):
    """인가 코드 → 액세스 토큰 교환 → 프로필 검증 → Custom Token."""
    if not (NAVER_CLIENT_ID and NAVER_CLIENT_SECRET):
        raise HTTPException(status_code=503, detail="네이버 로그인이 설정되지 않았습니다.")

    try:
        r = requests.post(
            "https://nid.naver.com/oauth2.0/token",
            data={
                "grant_type": "authorization_code",
                "client_id": NAVER_CLIENT_ID,
                "client_secret": NAVER_CLIENT_SECRET,
                "code": body.code,
                "state": body.state,
                "redirect_uri": body.redirect_uri,
            },
            timeout=10,
        )
        data = r.json()
    except Exception as e:
        raise hidden_http_error(logger, "네이버 토큰 교환", e, status_code=502,
                                message=_NAVER_UNREACHABLE)

    token = data.get("access_token")
    if r.status_code != 200 or not token:
        logger.warning(f"네이버 토큰 교환 실패: {data}")
        raise HTTPException(status_code=401, detail="네이버 로그인에 실패했습니다. 다시 시도해 주세요.")

    return _naver_profile_to_token(token, register=body.signup)


def _naver_profile_to_token(access_token: str, register: bool):
    """네이버 프로필 조회 → Custom Token 발급. 토큰 방식과 코드 방식이 함께 쓴다."""
    try:
        r = requests.get(
            "https://openapi.naver.com/v1/nid/me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        data = r.json()
    except Exception as e:
        raise hidden_http_error(logger, "네이버 프로필 조회", e, status_code=502,
                                message=_NAVER_UNREACHABLE)

    if r.status_code != 200 or data.get("resultcode") != "00":
        raise HTTPException(status_code=401, detail="네이버 토큰이 유효하지 않습니다.")

    p = data.get("response") or {}
    if not p.get("id"):
        raise HTTPException(status_code=401, detail="네이버 프로필을 가져올 수 없습니다.")
    # 네이버 개발자센터의 제공 항목(이름 등)이 실제로 오는지 확인하는 근거 — 값은 남기지 않고
    # 항목 이름만. 기존 동의자는 항목을 새로 켜도 다시 동의하기 전까지 그 항목이 안 올 수 있다.
    logger.info(f"네이버 프로필 제공 항목: {sorted(k for k, v in p.items() if v not in (None, ''))}")

    email = (p.get("email") or "").strip().lower() or None
    if not email:
        # 이메일은 계정을 식별하고 중복 가입을 막는 근거다. 없으면 진행할 수 없다.
        raise HTTPException(
            status_code=400,
            detail="네이버 계정의 이메일 제공에 동의해야 가입할 수 있습니다.",
        )
    if _is_reserved(email):
        raise HTTPException(status_code=400, detail="사용할 수 없는 이메일입니다.")

    # 네이버가 알려 준 이름을 기본 닉네임으로 쓴다 (운영자 결정 2026-12-02 — 예전에는
    # 실명 노출을 피하려고 넘기지 않았다). 이름 제공은 네이버 개발자센터의 '이름'
    # 동의 항목이 켜져 있고 사용자가 동의해야 오므로, 없으면 네이버 별명, 그것도
    # 없으면 아이디로 내려간다. 가입 완료 창과 계정 설정에서 바꿀 수 있다.
    return _issue_custom_token(
        uid=f"naver:{p['id']}", email=email,
        name=_clean_display_name(p.get("name")) or _clean_display_name(p.get("nickname")),
        provider="naver", photo=p.get("profile_image"), register=register,
    )


@router.post("/naver")
def naver_login(body: OAuthTokenIn):
    """Naver 액세스 토큰 → 검증 → Firebase Custom Token.

    앱이 직접 토큰을 얻은 경우용. 웹 팝업 흐름은 /naver/callback 을 쓴다.
    프로필 처리는 두 경로가 같아야 하므로 한 함수에 모아 두었다.
    """
    if not (NAVER_CLIENT_ID and NAVER_CLIENT_SECRET):
        raise HTTPException(status_code=503, detail="네이버 로그인이 설정되지 않았습니다.")
    return _naver_profile_to_token(body.access_token, register=body.signup)


def _kakao_profile_to_token(access_token: str, register: bool = False) -> dict:
    """카카오 액세스 토큰을 검증하고 Firebase Custom Token 을 발급한다.

    클라이언트가 보낸 프로필을 그대로 믿으면 남의 계정을 사칭할 수 있으므로,
    반드시 카카오 API 에 직접 물어 확인한다.
    """
    try:
        r = requests.get(
            "https://kapi.kakao.com/v2/user/me",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        data = r.json()
    except Exception as e:
        raise hidden_http_error(logger, "카카오 프로필 조회", e, status_code=502,
                                message=_KAKAO_UNREACHABLE)

    if r.status_code != 200 or not data.get("id"):
        raise HTTPException(status_code=401, detail="카카오 토큰이 유효하지 않습니다.")

    acc = data.get("kakao_account") or {}
    prof = acc.get("profile") or {}
    # 이메일은 없을 수 있다 — 개인 개발자 앱은 account_email 권한 자체가 없고,
    # 권한이 있어도 사용자가 동의하지 않을 수 있다. 카카오 고유 ID 만으로도
    # 계정을 구분할 수 있으므로 이메일을 필수로 두지 않는다.
    email = acc.get("email")
    if acc.get("is_email_valid") is False or acc.get("is_email_verified") is False:
        email = None
    return _issue_custom_token(
        uid=f"kakao:{data['id']}",
        email=email,
        name=prof.get("nickname"), provider="kakao",
        photo=prof.get("profile_image_url"), register=register,
    )


@router.post("/kakao")
def kakao_login(body: OAuthTokenIn):
    """Kakao 액세스 토큰 → 검증 → Firebase Custom Token (JS SDK 경로)."""
    if not KAKAO_REST_API_KEY:
        raise HTTPException(status_code=503, detail="카카오 로그인이 설정되지 않았습니다.")
    return _kakao_profile_to_token(body.access_token, register=body.signup)


# ── 카카오 REST OAuth (JavaScript 키 없이 REST 키만으로 동작) ────────────────
#
# JS SDK 의 Kakao.init() 은 "JavaScript 키"를 요구한다. REST API 키만 있는 경우를
# 위해 표준 OAuth 인가 코드 흐름을 쓴다:
#   ① 프론트가 팝업으로 카카오 인가 페이지를 연다
#   ② 사용자가 동의하면 redirect_uri 로 code 가 돌아온다
#   ③ 프론트가 그 code 를 서버로 보낸다
#   ④ 서버가 code 를 액세스 토큰으로 교환한다 (REST 키 사용)
#   ⑤ 서버가 프로필을 확인하고 Custom Token 을 발급한다
#
# ④를 서버에서 하는 편이 안전하다 — 클라이언트 시크릿이 브라우저에 노출되지 않는다.

class KakaoCodeIn(BaseModel):
    code:         str = Field(min_length=10)
    redirect_uri: str = Field(min_length=5)
    signup:       bool = False


@router.get("/kakao/authorize-url")
def kakao_authorize_url(redirect_uri: str, state: str = ""):
    """카카오 인가 페이지 URL. 프론트가 이 주소를 팝업으로 연다."""
    if not KAKAO_REST_API_KEY:
        raise HTTPException(status_code=503, detail="카카오 로그인이 설정되지 않았습니다.")
    from urllib.parse import urlencode
    params = {
        "client_id": KAKAO_REST_API_KEY,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "state": state,
    }
    # 빈 scope 를 보내면 카카오가 거부하므로 값이 있을 때만 넣는다.
    # 생략하면 콘솔에 설정된 동의항목이 그대로 적용된다.
    if KAKAO_SCOPE:
        params["scope"] = KAKAO_SCOPE
    # 카카오에 이미 로그인돼 있으면 계정 선택 없이 그 계정으로 바로 넘어간다.
    # 한 기기를 여러 사람이 쓰거나 계정이 둘 이상이면 원하는 계정으로 못 들어간다.
    # select_account 를 주면 매번 어떤 계정으로 진행할지 고르게 한다.
    params["prompt"] = "select_account"
    q = urlencode(params)
    return {"url": f"https://kauth.kakao.com/oauth/authorize?{q}"}


@router.post("/kakao/callback")
def kakao_callback(body: KakaoCodeIn):
    """인가 코드 → 액세스 토큰 교환 → 프로필 검증 → Custom Token."""
    if not KAKAO_REST_API_KEY:
        raise HTTPException(status_code=503, detail="카카오 로그인이 설정되지 않았습니다.")

    payload = {
        "grant_type": "authorization_code",
        "client_id": KAKAO_REST_API_KEY,
        "redirect_uri": body.redirect_uri,
        "code": body.code,
    }
    if KAKAO_CLIENT_SECRET:
        payload["client_secret"] = KAKAO_CLIENT_SECRET

    try:
        r = requests.post("https://kauth.kakao.com/oauth/token", data=payload, timeout=10)
        data = r.json()
    except Exception as e:
        raise hidden_http_error(logger, "카카오 토큰 교환", e, status_code=502,
                                message=_KAKAO_UNREACHABLE)

    if r.status_code != 200 or not data.get("access_token"):
        logger.warning(f"카카오 토큰 교환 실패: {data}")
        if data.get("error_code") in KAKAO_SETUP_ERRORS:
            # 설정 실수다. 사용자 탓처럼 보이는 문구 대신 원인을 알려준다.
            raise HTTPException(status_code=503,
                                detail=KAKAO_SETUP_ERRORS[data["error_code"]])
        raise HTTPException(
            status_code=401,
            detail=data.get("error_description") or "카카오 인증에 실패했습니다.",
        )

    return _kakao_profile_to_token(data["access_token"], register=body.signup)


# ══════════════════════════════════════════════════════════════════════════════
# 아이디 · 비밀번호 가입 / 로그인
# ══════════════════════════════════════════════════════════════════════════════
#
# Firebase Auth 는 이메일로만 로그인한다. 사용자에게는 아이디를 받고 싶으므로
# 서버가 중간에서 아이디 → 이메일을 풀어 준다.
#
#   ① 프론트가 {아이디, 비밀번호} 를 서버로 보낸다
#   ② 서버가 아이디로 계정을 찾아 이메일을 얻는다 (이메일은 밖으로 내보내지 않는다)
#   ③ 서버가 Identity Toolkit 에 이메일+비밀번호로 로그인을 시도해 대조한다
#   ④ 성공하면 Admin SDK 로 Custom Token 을 만들어 돌려준다
#   ⑤ 프론트가 그 토큰으로 Firebase 에 로그인한다 → 이후 흐름은 구글 로그인과 같다
#
# ②의 이메일을 프론트로 돌려주면 아이디만으로 가입 이메일을 수집할 수 있게 되므로,
# 조회 결과는 서버 안에서만 쓰고 응답에는 담지 않는다.


class SignupRequest(BaseModel):
    # 길이 제약을 여기서 강하게 걸면 Pydantic 이 영어 원시 오류를 그대로 내보낸다.
    # 형식 검사는 credentials 모듈이 맡고, 여기서는 과도한 입력만 막는다.
    email:    str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=200)
    # 가입 동의 — 검사는 _require_consent (ConsentIn 과 같은 두 값)
    age14:         bool = False
    terms_version: Optional[str] = None


# ── 관리자 예약 계정 ────────────────────────────────────────────────────────────
# 관리자는 'admin' 이라는 아이디로 로그인한다. 인증 자체는 이메일 기반이므로
# 내부적으로는 아래 주소를 쓰고, 로그인 입력만 여기서 바꿔준다.
# 도메인이 .local 이라 실제로 메일이 오갈 수 없다 — 비밀번호 재설정 메일 같은
# 외부 경로가 이 계정을 건드릴 수 없다는 뜻이라, 오히려 안전하다.
ADMIN_LOGIN_ID = "admin"
ADMIN_EMAIL    = "admin@pfp.local"


def _resolve_login_id(raw: str) -> str:
    """로그인 입력을 실제 이메일로 바꾼다. 'admin' 만 특별 취급한다."""
    v = raw.strip().lower()
    return ADMIN_EMAIL if v == ADMIN_LOGIN_ID else v


# 로컬 개발용 고정 테스트 계정.
#
# Firebase 프로젝트는 로컬과 운영이 같아서, 로컬에서 아무 이메일로나 가입하면
# 실서비스 계정과 같은 공간에 쌓인다. 대신 이 계정 하나만 미리 만들어 두고
# 로컬 테스트는 항상 이걸로 한다 (backend/scripts/seed_test_user.py).
#
# 이 계정은 **인증 에뮬레이터에만** 있다 — 시드 스크립트가 에뮬레이터 없이는
# 돌지 않는다. 예전 주소(test@gmail.com)는 비밀번호가 dev.sh 머리에 평문으로
# 적혀 있었고, Firebase 프로젝트가 로컬·운영 공용이라 그 계정이 운영에 생기는
# 순간 공개 리포의 비밀번호로 운영 계정에 들어갈 수 있었다 (ISSUES S-1).
# 비밀번호는 Secret Manager(TEST_USER_PASSWORD)에만 있다. 도메인이 .local 이라
# 메일이 오갈 수 없는 것도 관리자 계정과 같은 이유로 안전하다.
#
# 예약어로 둬서 아무도 이 주소로 가입하지 못하게 한다. 그래야 운영에서
# 누가 같은 주소로 가입을 시도해도 _reconcile_account 가 이 인증 계정을
# 지워버리지 않는다 — 지워지면 로컬 로그인이 조용히 망가진다.
LOCAL_TEST_EMAIL = "dev@pfp.local"


def _is_reserved(email: str) -> bool:
    """일반 가입이 쓸 수 없는 주소인지. 관리자 계정과 로컬 테스트 계정을
    회원가입으로 만들거나 가로채지 못하게 막는다."""
    return email.strip().lower() in (ADMIN_EMAIL, ADMIN_LOGIN_ID, LOCAL_TEST_EMAIL)


class LoginRequest(BaseModel):
    email:    str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=200)


def _custom_token_for(uid: str, provider: str) -> str:
    """로그인 세션용 Custom Token. 만들지 못하면 503 — 사실대로 알린다.

    서명에는 서비스 계정 자격증명이 필요하다. 로컬에 그게 없으면(secrets/
    firebase-admin.json · FIREBASE_CREDENTIALS · ADC 전부 없음) `init_firebase()`
    는 지연 검증이라 True 를 돌려주고(CLAUDE.md §7.8) 여기서 처음 터진다.
    예전에는 잡지 않아 평문 500 이 나갔고, 화면(AuthModal.apiError)은 detail 이
    없는 응답을 "이메일 또는 비밀번호가 올바르지 않습니다" 로 보여 줬다 —
    비밀번호가 **맞았는데** 틀렸다고 말한 것이다 (§1.3(a)).
    """
    from firebase_admin import auth as fb_auth
    try:
        token = fb_auth.create_custom_token(uid, {"provider": provider})
    except Exception as e:
        logger.error("로그인 토큰 발급 실패 uid=%s: %s", uid, e, exc_info=True)
        if not _IS_MANAGED_RUNTIME and not _USING_AUTH_EMULATOR:
            # 로컬에서 이 실패의 원인은 거의 항상 자격증명 부재다. 재시도로는
            # 절대 풀리지 않으므로 "잠시 후 다시" 라고 쓰지 않는다.
            raise HTTPException(
                status_code=503,
                detail="로컬 인증 설정이 없습니다 (Firebase Admin 자격증명 없음). "
                       "./dev.sh --auth-emulator 로 실행하세요.",
            )
        raise HTTPException(
            status_code=503,
            detail="인증 서버를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        )
    return token.decode() if isinstance(token, bytes) else token


def _may_delete_orphan_db_row(email: str) -> bool:
    """'인증 계정 없는 DB 행' 을 지워도 되는 환경인가.

    인증 저장소가 '그 계정 없다' 고 **제대로** 답했더라도, 그 답이 DB 행을 지울
    근거가 되려면 두 저장소가 짝이어야 한다. 그건 운영(Cloud Run + 실제
    Firebase)뿐이다. 로컬은 짝이 아니다:
      · 인증 에뮬레이터는 재시작할 때마다 **비어서** 뜬다(§7.8). 그 사이 DB 는
        그대로라, 재시작 직후의 '없음' 은 모든 계정에 대해 거짓이다.
      · 에뮬레이터 없이 공유 Firebase 에 붙으면, 각 창 DB 는 개발 데이터 사본이라
        운영 Firebase 와 계정 집합이 다르다.
    행을 지우면 holdings · trade_log · reports 가 FK CASCADE 로 함께 사라진다.
    되돌릴 방법이 없으므로 확실한 환경에서만 한다.

    `_LOCAL_MAY_DELETE_AUTH` 와 방향이 **반대**인 점에 주의한다. 그 플래그는
    에뮬레이터에서 True 다 — 에뮬레이터의 **인증 계정**은 일회용이라 지워도
    되기 때문이다. DB 행은 그 반대로, 에뮬레이터에서 지우면 안 된다.

    예약 주소(관리자·로컬 테스트 계정)는 어디서든 지우지 않는다. _is_reserved 에
    올린 이유가 '정리 로직이 지우지 않게' 였는데, 로그인 정리는 그걸 보지 않았다.
    """
    if _is_reserved(email):
        return False
    return _IS_MANAGED_RUNTIME


class EmailCheckIn(BaseModel):
    email: str = Field(default="", max_length=320)


@router.post("/email-available")
def email_available(body: EmailCheckIn):
    """이메일 사용 가능 여부 — 가입 폼의 중복 확인용.

    **본문(POST)으로 받는다.** GET 쿼리(`?email=`)였을 때는 입력한 이메일이 요청 주소째로 Cloud Run
    요청 로그(30일 보관)에 남았다 — 가입을 끝내지 않은 사람의 주소까지. 요청 로그는 본문을 남기지 않는다.

    가입 여부를 알려주는 것은 이메일 존재 여부를 노출하는 일이기도 하다.
    다만 가입 폼에서는 어차피 시도하면 알 수 있고, 안내가 없으면 사용자가
    원인을 모른 채 막히므로 여기서는 알려준다.
    """
    email = body.email
    if _is_reserved(email):
        return {"available": False, "reason": "사용할 수 없는 이메일입니다."}
    ok, reason = validate_email(email)
    if not ok:
        return {"available": False, "reason": reason}
    owner = users_repo.find_by_email(email.strip().lower())
    if owner:
        return {"available": False,
                "reason": f"이미 {_provider_label(owner.get('provider'))}(으)로 가입된 이메일입니다."}
    return {"available": True, "reason": ""}


class _AuthLookupUnavailable(Exception):
    """인증 저장소에 계정이 있는지 **확인하지 못했다.** '없다' 가 아니다."""


def _fb_user_by_email(email: str):
    """Firebase 에 그 이메일 계정이 있으면 반환, **확실히 없으면** None.

    확인 자체를 못 했으면 `_AuthLookupUnavailable` 을 올린다. None 으로 돌려주지
    않는다 — 그 값을 받은 호출부(로그인 · `_reconcile_account`)가 "계정이 없다"
    로 읽고 **DB 사용자 행을 지우기** 때문이다. 행이 지워지면 holdings ·
    trade_log 가 FK CASCADE 로 함께 사라진다.

    실제로 그렇게 났다. 로컬에 Admin 자격증명이 하나도 없는 상태(secrets/
    firebase-admin.json · FIREBASE_CREDENTIALS · ADC 전부 없음)에서
    `init_firebase()` 는 지연 검증이라 True 를 돌려주고(CLAUDE.md §7.8),
    `get_user_by_email` 은 DefaultCredentialsError 로 실패했다. 예전 코드는 그
    실패를 `except Exception: return None` 으로 삼켰고, 로그인은 test@gmail.com
    을 "인증 계정 없는 DB 행" 으로 판정해 지웠다 — 보유 8건이 함께 사라졌다.
    사용자에게는 "가입되지 않은 계정입니다" 가 떴다 (§1.3(b)·(c)).

    '없음' 으로 인정하는 것은 Firebase 가 **그 계정이 없다고 답한** 경우
    (`UserNotFoundError`) 하나뿐이다. 나머지는 전부 '모름' 이다.
    """
    if not init_firebase():
        raise _AuthLookupUnavailable("Firebase Admin 초기화 실패")
    from firebase_admin import auth as fb_auth
    try:
        return fb_auth.get_user_by_email(email)
    except fb_auth.UserNotFoundError:
        return None
    except Exception as e:
        logger.error("인증 계정 조회 실패 (%s) — '없음' 으로 취급하지 않는다: %s",
                     _mask_email(email), e, exc_info=True)
        raise _AuthLookupUnavailable(str(e)) from e


def _reconcile_account(email: str) -> Optional[dict]:
    """가입 상태가 어긋나 있으면 정리하고, 진짜로 쓰이는 계정이면 그걸 돌려준다.

    계정은 두 곳에 나뉘어 있다 — 인증은 Firebase, 가입 사실은 우리 DB.
    탈퇴는 두 곳을 모두 지워야 하는데, 한쪽만 지워지면 사용자는 이도 저도
    못 하는 상태에 빠진다:

      · DB 행만 남음  → 가입하면 "이미 가입된 이메일", 로그인하면 인증 실패
      · Firebase 만 남음 → 가입하면 "이미 존재", 로그인하면 "가입되지 않은 계정"

    둘 중 한쪽만 있는 계정은 아무도 쓸 수 없는 잔해다. 그대로 두면 그 이메일은
    영영 막히므로, 여기서 지우고 새로 가입할 수 있게 열어 준다.
    양쪽 다 있으면 정상적으로 쓰이는 계정이므로 손대지 않고 그대로 알린다.
    """
    row = users_repo.find_by_email(email)
    try:
        fb_user = _fb_user_by_email(email)
    except _AuthLookupUnavailable:
        # 인증 쪽을 확인하지 못했다. 아래 분기는 전부 "한쪽에만 있다" 는 판단에
        # 기대어 무언가를 **지운다** — 확인 못 한 채로 들어가면 정상 계정의 DB
        # 행(과 CASCADE 로 그 사람의 보유·거래)을 지우게 된다. 닫는다 (§1.3(c)).
        raise HTTPException(
            status_code=503,
            detail="인증 서버를 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        )

    if row and fb_user:
        return row                      # 정상 — 진짜 가입된 계정

    if row and not fb_user:
        if not _may_delete_orphan_db_row(email):
            # 로컬(에뮬레이터 포함)에서는 인증 저장소의 '없음' 이 DB 행을 지울
            # 근거가 못 된다 — _may_delete_orphan_db_row 참고. 지우지 않고 막는다.
            logger.warning(
                "인증 저장소에 없는 DB 행이지만 지우지 않는다 (uid=%s, 로컬이거나 예약 주소). "
                "에뮬레이터를 다시 띄웠다면 ./seed-test-user.sh 를 실행하세요.", row["uid"])
            raise HTTPException(
                status_code=409,
                detail="이미 가입된 이메일입니다. 기존 계정으로 로그인해 주세요.",
            )
        logger.warning(f"인증 계정 없는 DB 행 정리: uid={row['uid']}")
        users_repo.delete_user(row["uid"])
        forget_registration(row["uid"])
        return None

    if fb_user and not row:
        # 로컬 개발에서는 인증 계정을 지우지 않는다.
        #
        # Firebase 프로젝트는 로컬과 운영이 같은데 DB 는 다르다. 그래서 운영에
        # 가입한 이메일이 로컬 DB 에는 없고, 여기서 '고아'로 보인다. 그대로
        # 지우면 **실제 사용자의 인증 계정이 로컬 작업 때문에 사라진다.**
        # 정리는 DB 와 인증이 짝을 이루는 운영에서만 한다.
        if not _IS_MANAGED_RUNTIME and not _LOCAL_MAY_DELETE_AUTH:
            logger.warning(
                f"로컬 실행이라 인증 계정을 지우지 않는다: uid={fb_user.uid} (운영 계정일 수 있음). "
                f"이 계정을 정말 지우려면 LOCAL_ALLOW_AUTH_DELETE=true 로 실행하거나, "
                f"에뮬레이터(FIREBASE_AUTH_EMULATOR_HOST)를 쓰세요."
            )
            raise HTTPException(
                status_code=409,
                detail="이미 다른 환경에서 사용 중인 이메일입니다. "
                       "로컬 개발에서는 다른 이메일로 가입하거나 인증 에뮬레이터를 사용해 주세요.",
            )

        logger.warning(f"가입 기록 없는 인증 계정 정리: uid={fb_user.uid}")
        try:
            from firebase_admin import auth as fb_auth
            fb_auth.delete_user(fb_user.uid)
        except Exception as e:
            logger.error(f"고아 인증 계정 삭제 실패 uid={fb_user.uid}: {e}")
            # 지우지 못했으면 가입도 못 한다 — 조용히 넘어가면 원인 모를 실패가 된다.
            raise HTTPException(
                status_code=503,
                detail="이전 계정 정리에 실패했습니다. 잠시 후 다시 시도해 주세요.",
            )
        forget_registration(fb_user.uid)
    return None


@router.post("/signup")
def signup(body: SignupRequest):
    """이메일 + 비밀번호로 가입하고 곧바로 로그인시킨다.

    규칙 검사를 서버에서 다시 하는 이유는, 프론트 검증은 우회할 수 있기 때문이다.
    아이디는 따로 받지 않고 이메일에서 표시용 이름을 만들어 둔다.
    """
    for ok, reason in (validate_email(body.email), validate_password(body.password)):
        if not ok:
            raise HTTPException(status_code=400, detail=reason)
    # 무엇이든 만들거나 지우기(_reconcile_account) 전에 필수 확인부터 본다.
    _require_consent(body.age14, body.terms_version,
                     fields_sent=bool({"age14", "terms_version"} & body.model_fields_set))

    email = body.email.strip().lower()
    # 관리자 계정은 회원가입으로 만들 수 없다 — 시드 스크립트로만 생성된다.
    if _is_reserved(email):
        raise HTTPException(status_code=400, detail="사용할 수 없는 이메일입니다.")

    # 한쪽에만 남은 잔해는 여기서 정리된다 — 탈퇴 후 같은 이메일로 다시 가입할 수 있다.
    owner = _reconcile_account(email)
    if owner:
        raise HTTPException(
            status_code=409,
            detail=f"이미 {_provider_label(owner.get('provider'))}(으)로 가입된 이메일입니다. "
                   f"기존 방식으로 로그인해 주세요.",
        )

    if not init_firebase():
        raise HTTPException(status_code=503, detail="인증 서버를 사용할 수 없습니다.")
    from firebase_admin import auth as fb_auth

    try:
        user = fb_auth.create_user(email=email, password=body.password)
    except Exception as e:
        if "EMAIL_EXISTS" in str(e).upper() or "ALREADY_EXISTS" in str(e).upper():
            raise HTTPException(status_code=409, detail="이미 가입된 이메일입니다.")
        logger.error(f"가입 실패 ({_mask_email(email)}): {e}")
        raise HTTPException(status_code=400, detail="가입에 실패했습니다. 입력값을 확인해 주세요.")

    display = _auto_username(email.split("@")[0], user.uid)
    users_repo.upsert_user(uid=user.uid, email=email, name=display,
                           provider="password", email_verified=False, username=display,
                           terms_version=TERMS_VERSION, age14_confirmed=True)
    if not users_repo.get_user(user.uid):
        # 저장이 실패하면 로그인할 수 없는 반쪽 계정이 남는다 — 되돌린다.
        try:
            fb_auth.delete_user(user.uid)
        except Exception:
            pass
        raise HTTPException(status_code=409, detail="이미 가입된 이메일입니다.")

    return {"uid": user.uid, "email": email, "username": display,
            "custom_token": _custom_token_for(user.uid, "password")}


@router.post("/login")
def login(body: LoginRequest):
    """이메일 + 비밀번호 로그인. 관리자는 이메일 대신 'admin' 을 쓴다."""
    email = _resolve_login_id(body.email)

    # 이메일이 없을 때와 비밀번호가 틀렸을 때를 같은 문구로 돌려준다 —
    # 구분해 주면 어떤 이메일이 가입돼 있는지 하나씩 확인할 수 있다.
    INVALID = "이메일 또는 비밀번호가 올바르지 않습니다."
    account = users_repo.find_by_email(email)
    if not account:
        raise HTTPException(status_code=401, detail=INVALID)
    if account.get("provider") and account["provider"] != "password":
        raise HTTPException(
            status_code=409,
            detail=f"{_provider_label(account['provider'])}(으)로 가입된 계정입니다. "
                   f"해당 방법으로 로그인해 주세요.",
        )

    try:
        r = requests.post(
            f"{IDENTITY_TOOLKIT}/accounts:signInWithPassword?key={FIREBASE_WEB_API_KEY}",
            json={"email": email, "password": body.password, "returnSecureToken": False},
            timeout=10,
        )
    except Exception as e:
        logger.error(f"Identity Toolkit 호출 실패: {e}")
        raise HTTPException(status_code=502, detail="인증 서버에 연결할 수 없습니다.")

    if r.status_code != 200:
        msg = ((r.json().get("error") or {}).get("message") or "").upper()
        if "TOO_MANY_ATTEMPTS" in msg:
            raise HTTPException(status_code=429,
                                detail="시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.")
        # DB 에는 가입 기록이 있는데 인증 계정이 없으면, 탈퇴가 반만 처리된 잔해다.
        # 그 이메일은 로그인도 가입도 안 되는 상태로 영영 막히므로 여기서 치운다.
        #
        # EMAIL_NOT_FOUND 로 판별할 수 없다 — 이 프로젝트는 이메일 열거 방지가
        # 켜져 있어 Firebase 가 일부러 뭉뚱그린 오류를 준다. 그래서 DB 행이 있는
        # 경우에 한해 인증 쪽에 실제로 계정이 있는지 직접 확인한다.
        try:
            fb_user = _fb_user_by_email(email)
        except _AuthLookupUnavailable:
            # 확인하지 못했으면 지우지 않는다. 예전에는 여기서 조회 실패가 '없음'
            # 으로 읽혀 정상 계정이 삭제됐다 (_fb_user_by_email docstring 참고).
            # 사용자에게도 "가입되지 않은 계정" 이 아니라 사실대로 알린다 —
            # 그 문구를 보면 사용자는 재가입을 시도하고, 그건 문제를 덮는다.
            raise HTTPException(
                status_code=503,
                detail="인증 서버를 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
            )
        if fb_user is None and not _may_delete_orphan_db_row(email):
            # 인증 저장소는 '없다' 고 답했지만 이 환경에서는 그 답으로 DB 행을
            # 지우지 않는다 (_may_delete_orphan_db_row). 실제로 났던 경로다 —
            # 에뮬레이터가 재시작돼 비어 있는 동안 로그인하면 행과 보유가 지워진다.
            # 사용자에게는 '가입되지 않은 계정' 이 아니라 사실을 알린다.
            logger.warning(
                "인증 저장소에 계정이 없어 로그인 불가, DB 행은 보존 (uid=%s). "
                "로컬이라면 인증 에뮬레이터가 비어 있는지 확인하고 "
                "./seed-test-user.sh 를 실행하세요.", account["uid"])
            raise HTTPException(
                status_code=503,
                detail="인증 저장소에서 이 계정을 찾을 수 없습니다. "
                       "로컬 개발 중이라면 ./seed-test-user.sh 로 계정을 다시 등록하세요.",
            )
        if fb_user is None:
            logger.warning(f"인증 계정 없는 DB 행 정리(로그인 시도): uid={account['uid']}")
            users_repo.delete_user(account["uid"])
            forget_registration(account["uid"])
            raise HTTPException(
                status_code=404,
                detail="가입되지 않은 계정입니다. 회원가입을 진행해 주세요.",
            )
        raise HTTPException(status_code=401, detail=INVALID)

    if not init_firebase():
        raise HTTPException(status_code=503, detail="인증 서버를 사용할 수 없습니다.")
    users_repo.touch_login(account["uid"])
    return {"uid": account["uid"], "email": email, "username": account.get("username"),
            "custom_token": _custom_token_for(account["uid"], "password")}


@router.post("/social/register")
def social_register(user: dict = Depends(verified_user), body: Optional[ConsentIn] = None):
    """구글·카카오·네이버 인증을 마친 계정의 가입 완료 처리.

    Firebase 인증만으로는 가입이 아니다. 여기서 users 행을 만들어야 비로소
    서비스에 접근할 수 있다. 표시용 이름은 이메일에서 자동으로 만든다 —
    가입 단계를 늘리지 않기 위해서다.

    본문에 가입 동의(`{"age14": true, "terms_version": "<버전>"}`)가 있어야 한다. 본문이 없거나 동의
    필드가 없으면(옛 화면) 새로 고침을 안내하는 400 — 한국어 문구를 위해 본문을 선택으로 받고 직접 검사한다.
    """
    if is_registered(user["uid"]):
        raise HTTPException(status_code=409, detail="이미 가입된 계정입니다. 로그인해 주세요.")
    consent = body or ConsentIn()
    _require_consent(consent.age14, consent.terms_version,
                     fields_sent=bool(body is not None and
                                      {"age14", "terms_version"} & body.model_fields_set))

    email = (user.get("email") or "").strip().lower() or None

    # 소셜 제공자가 예약 주소를 발급할 일은 없지만, 값이 어디서 오든
    # 관리자 계정으로 통하는 길은 한 군데도 열어두지 않는다.
    if email and _is_reserved(email):
        raise HTTPException(status_code=400, detail="사용할 수 없는 이메일입니다.")

    # 같은 이메일을 다른 방법으로 이미 쓰고 있으면 계정이 갈라진다 — 막는다.
    if email:
        owner = users_repo.find_by_email(email)
        if owner and owner["uid"] != user["uid"]:
            raise HTTPException(
                status_code=409,
                detail=f"이미 {_provider_label(owner.get('provider'))}(으)로 가입된 "
                       f"이메일입니다. 기존 방식으로 로그인해 주세요.",
            )

    # 카카오·네이버는 Custom Token 으로 들어오므로 sign_in_provider 가 "custom" 이다.
    # 그대로 저장하면 나중에 "다른 방법으로 가입됨"이라는 모호한 안내가 나가므로,
    # uid 접두어에서 실제 공급자를 되살린다.
    provider = _social_provider(user)

    display = _auto_username(user.get("name") or "", user["uid"], (email or "").split("@")[0])
    # 구글·네이버는 계정 이름을 기본 닉네임으로 (운영자 결정 2026-12-02). 아이디(username)는
    # 영문 규칙이라 한글 이름을 그대로 못 쓰므로 둘을 따로 둔다. 이름이 없으면 아이디.
    nickname = _default_nickname(user) or display
    users_repo.upsert_user(
        uid=user["uid"], email=email, name=nickname,
        provider=provider, email_verified=user.get("email_verified", False),
        photo_url=user.get("picture"), username=display,
        terms_version=TERMS_VERSION, age14_confirmed=True,
    )
    if not users_repo.get_user(user["uid"]):
        raise HTTPException(status_code=409, detail="이미 가입된 이메일입니다.")

    return {"uid": user["uid"], "email": email, "username": display,
            "name": nickname, "registered": True}


class PasswordResetIn(BaseModel):
    email: str = Field(min_length=1, max_length=320)


@router.post("/password-reset")
def password_reset(body: PasswordResetIn):
    """비밀번호 재설정 메일 발송.

    Firebase 클라이언트 SDK 로 바로 보내면 안 되는 이유가 있다. 이 프로젝트는
    이메일 열거 보호가 켜져 있어, 가입한 적 없는 주소든 구글로만 가입한 계정이든
    **전부 성공(200)** 을 돌려준다. 그래서 사용자는 "메일을 보냈습니다" 를 보고
    받은 편지함만 하염없이 확인하게 된다.

    여기서 먼저 우리 DB 를 확인해 실제로 메일이 갈 수 있는 경우인지 판정하고,
    안 되는 경우에는 이유를 알려준다.
    """
    ok, reason = validate_email(body.email)
    if not ok:
        raise HTTPException(status_code=400, detail=reason)

    email = body.email.strip().lower()
    account = users_repo.find_by_email(email)
    if not account:
        raise HTTPException(status_code=404, detail="가입되지 않은 이메일입니다.")

    provider = account.get("provider")
    if provider and provider != "password":
        raise HTTPException(
            status_code=409,
            detail=f"{_provider_label(provider)}(으)로 가입된 계정입니다. "
                   f"비밀번호가 없으므로 해당 방법으로 로그인해 주세요.",
        )

    try:
        r = requests.post(
            f"{IDENTITY_TOOLKIT}/accounts:sendOobCode?key={FIREBASE_WEB_API_KEY}",
            json={"requestType": "PASSWORD_RESET", "email": email},
            # Firebase 기본 템플릿의 한국어 번역본으로 보내달라는 표시.
            headers={"X-Firebase-Locale": "ko"},
            timeout=10,
        )
    except Exception as e:
        logger.error(f"재설정 메일 발송 실패: {e}")
        raise HTTPException(status_code=502, detail="메일 발송 서버에 연결할 수 없습니다.")

    if r.status_code != 200:
        msg = ((r.json().get("error") or {}).get("message") or "").upper()
        if "TOO_MANY_ATTEMPTS" in msg:
            raise HTTPException(status_code=429,
                                detail="요청이 너무 많습니다. 잠시 후 다시 시도해 주세요.")
        logger.warning(f"재설정 메일 발송 거부: {r.text[:200]}")
        raise HTTPException(status_code=502, detail="메일을 보내지 못했습니다. 잠시 후 다시 시도해 주세요.")

    return {"sent": True, "email": email}
