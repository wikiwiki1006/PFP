/**
 * components/auth/signupConsent.ts
 * ────────────────────────────────
 * 회원가입 화면의 수집 고지 문구와 필수 확인 두 개 (2026-12-02).
 *
 * 고지 문구는 **실제 코드 동작**과 같아야 한다. 바뀌면 같이 고칠 곳:
 *   · 저장 항목  — backend/db/schema.py 의 users 주석 · db/users_repo.py 머리말
 *   · 국외 처리  — firebase.json(Cloud Run asia-southeast1) · Neon(ap-southeast-1) ·
 *                  Firebase Auth(미국) · AI 호출(services/daily_report·routers/macro 등)
 *   · 개인정보 처리방침(/privacy) 본문
 *
 * '개인정보 수집 동의' 체크박스는 두지 않는다 — 계정 운영에 필요한 정보는 계약 이행 근거로
 * 처리하고(개인정보 보호법 제15조①4호) 이 고지와 처리방침으로 알린다. 필수 체크는 만 14세 확인과
 * 이용약관 동의 두 개뿐이다. 서버(/api/auth/signup · /api/auth/social/register)도 같은 두 값을 검사한다.
 * 받는 자리는 가입 방법마다 다르다 (운영자 결정 2026-12-04): 이메일은 가입 폼에서, Google 은 구글 인증을
 * 마친 뒤 가입 창의 동의 단계에서, 네이버는 네이버 로그인 화면(로그인 플러스)에서. 카카오 가입은 없앴다.
 *
 * 순수 모듈이다 — 단위 검사(e2e/unit/signupConsent.test.mjs)가 node 로 직접 읽는다.
 */

/**
 * 이용약관 버전. backend/routers/auth.py 의 TERMS_VERSION 과 **같아야 한다**
 * (backend/tests/test_signup_consent.py 가 두 값을 대조한다). 약관을 고치면 둘을 같이 올린다.
 */
export const TERMS_VERSION = '2026-12-07'

/** 정책 페이지 주소 — 페이지 자체는 다른 화면(docs)이 만든다. 가입 창에서는 새 탭으로 연다. */
export const PRIVACY_PATH = '/privacy'
export const TERMS_PATH = '/terms'

/** AI 사전고지 (AI 기본법 제31조①). 접힌 상태에서도 보인다. */
export const AI_NOTICE =
  '이 서비스는 생성형 AI 를 활용해 분석·리포트를 만들며, AI 결과물에는 그 사실을 표시합니다.'

/** 접힌 상태의 첫 줄. */
export const NOTICE_SUMMARY =
  '가입하면 계정 정보와 서비스 이용 기록을 처리하고, 탈퇴하면 지체 없이 삭제합니다.'

/** '자세히' 를 펼치면 보이는 항목. [제목, 내용] */
export const NOTICE_DETAILS: ReadonlyArray<readonly [string, string]> = [
  ['이메일 가입',
    '이메일, 비밀번호(가입·로그인 때 서버를 거쳐 Google Firebase 로 전달되며 운영자 DB 에는 저장하지 않음), '
    + '아이디·닉네임(이메일에서 자동으로 만들며 닉네임은 바꿀 수 있음)'],
  ['구글·네이버 가입',
    '각 사업자가 주는 고유 ID, 이메일, 이름 또는 별명, 프로필 사진 주소'],
  ['서비스 이용 정보',
    '보유 종목·거래 기록, 만든 리포트와 AI 피드백, AI 기능 이용 기록, 마지막 로그인 시각'],
  ['목적', '회원 식별과 로그인, 포트폴리오 관리와 분석 기능 제공'],
  ['보유 기간',
    '회원 탈퇴 시까지 (탈퇴하면 지체 없이 삭제). 다만 AI 기능 이용 기록(기능 종류·시각)은 '
    + '부정 이용 방지를 위해 탈퇴 후 최대 24시간 보관한 뒤 삭제'],
  ['국외 처리',
    '계정 정보는 미국(Google Firebase)에서, 서버와 DB 는 싱가포르(Google Cloud, Neon)에서 처리합니다. '
    + 'AI 기능을 쓰면 보유 종목 정보와 입력한 시나리오 문구(이름·이메일 제외)가 '
    + '미국의 AI 사업자(Anthropic, Perplexity)로 전송됩니다.'],
]

export const AGE14_LABEL = '(필수) 만 14세 이상입니다'
export const TERMS_LABEL = '(필수) 이용약관에 동의합니다'
/** 필수 확인이 덜 됐을 때 가입 버튼 아래에 보이는 안내. */
export const CONSENT_REQUIRED_HINT = '필수 항목 두 개에 체크하면 가입할 수 있습니다.'

/** 가입 화면의 소셜 버튼 아래 안내 — 소셜 가입은 버튼을 누르기 전에 체크하지 않는다. */
export const SOCIAL_SIGNUP_NOTE =
  'Google은 인증을 마친 뒤 이 창에서, 네이버는 네이버 화면에서 약관에 동의합니다.'
/** 구글 인증을 마친 뒤 보이는 동의 단계의 안내. */
export const GOOGLE_CONSENT_STEP =
  'Google 인증을 마쳤습니다. 아래 필수 항목 두 개에 체크하면 가입이 끝납니다.'
/**
 * 서버가 네이버 화면의 동의를 확인하지 못했을 때(로그인 플러스 검수 전·조회 실패 등) 400 + 이 code 를 준다.
 * 화면은 방금 연 세션을 그대로 두고 구글과 같은 동의 단계로 받는다.
 * 서버(backend/routers/auth.py CONSENT_REQUIRED_CODE)와 같은 값 — test_naver_terms.py 가 대조한다.
 */
export const CONSENT_REQUIRED_CODE = 'consent_required'
export const NAVER_CONSENT_FALLBACK =
  '네이버에서 약관 동의를 확인하지 못했습니다. 아래 필수 항목 두 개에 체크한 뒤 가입을 마쳐 주세요.'

export type SignupMethod = 'email' | 'google' | 'naver'

export interface SignupConsent {
  age14: boolean
  terms: boolean
}

/** 필수 확인 두 개가 다 됐는가 — 이메일 '가입하기' 와 소셜 동의 단계의 '가입 마치기' 가 이 값을 본다. */
export function consentReady(c: SignupConsent): boolean {
  return c.age14 === true && c.terms === true
}

/** 서버가 '네이버 동의를 확인하지 못했으니 체크박스로 받아 달라' 고 답했는가 (400 + code). */
export function isConsentRequired(e: unknown): boolean {
  const r = (e as { response?: { status?: number; data?: { code?: unknown } } })?.response
  return r?.status === 400 && r.data?.code === CONSENT_REQUIRED_CODE
}

/** 서버로 보내는 본문 조각 — /api/auth/signup 과 /api/auth/social/register 가 같은 두 값을 받는다. */
export function consentPayload(c: SignupConsent): { age14: boolean; terms_version: string | null } {
  return { age14: c.age14 === true, terms_version: c.terms === true ? TERMS_VERSION : null }
}
