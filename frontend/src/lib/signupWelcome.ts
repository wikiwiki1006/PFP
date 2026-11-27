/**
 * lib/signupWelcome.ts
 * ────────────────────
 * '가입 완료' 창을 아직 확인하지 않았다는 표시 (ISSUES Q-30).
 *
 * 가입 완료 창(닉네임·나이)과 온보딩 투어는 그 창의 '건너뛰기/시작하기' 에서만
 * 시작된다. 예전에는 '창을 띄워야 한다' 가 AuthModal 의 메모리 상태(signedUpAs)
 * 하나뿐이라, 가입 직후 그 창을 누르기 전에 페이지가 한 번 다시 열리면
 * (새로고침·탭 복원·다른 주소로 이동, 개발 중에는 Vite 의 전체 리로드) 창도 투어도
 * **영영** 뜨지 않았다. 점검 하나에서만 안 뜬 이유가 이것이다 — 병렬 창들이 같은
 * 워킹트리를 고치는 동안 dev 서버가 페이지를 다시 읽었다. 브라우저로 재현:
 * 가입 → 완료 창이 뜬 상태에서 새로고침 → 창 없음, 투어 없음.
 *
 * 그래서 가입이 끝나는 순간 이 표시를 남기고, 창에서 확인했을 때 지운다. 페이지가
 * 다시 열려도 **같은 계정이 서버 확인까지 마친 상태**면 창을 다시 띄운다.
 *
 * 저장소를 인자로 받는 것은 단위 검사 때문이다 (node 에는 localStorage 가 없다).
 */

export const SIGNUP_WELCOME_KEY = 'pfp_signup_welcome'

/** 이보다 오래된 표시는 버린다 — 확인하지 않고 떠난 계정에 몇 주 뒤 갑자기 뜨지 않게. */
export const SIGNUP_WELCOME_TTL_MS = 7 * 24 * 60 * 60 * 1000

export interface KV {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem(key: string): void
}

interface Mark { uid: string; email: string; at: number }

function safe(storage: KV | null | undefined): KV | null {
  if (storage) return storage
  try { return typeof localStorage !== 'undefined' ? localStorage : null } catch { return null }
}

/** 가입이 끝났다 — 완료 창을 아직 확인하지 않은 상태로 남긴다. */
export function markSignupWelcome(
  uid: string, email: string | null | undefined, now = Date.now(), storage?: KV | null,
): void {
  const s = safe(storage)
  if (!s || !uid) return
  const mark: Mark = { uid, email: email ?? '', at: now }
  try {
    s.setItem(SIGNUP_WELCOME_KEY, JSON.stringify(mark))
  } catch { /* 저장 못 해도 이번 화면의 완료 창은 메모리 상태로 뜬다 */ }
}

/**
 * 이 계정이 확인하지 않은 완료 창이 있으면 그 이메일(없으면 '')을, 없으면 null.
 * 다른 계정의 표시·오래된 표시·깨진 값은 null 이다.
 */
export function pendingSignupWelcome(
  uid: string | null | undefined, now = Date.now(), storage?: KV | null,
): string | null {
  const s = safe(storage)
  if (!s || !uid) return null
  let raw: string | null = null
  try { raw = s.getItem(SIGNUP_WELCOME_KEY) } catch { return null }
  if (!raw) return null
  let m: Partial<Mark> | null = null
  try { m = JSON.parse(raw) } catch { m = null }
  if (!m || typeof m.uid !== 'string' || typeof m.at !== 'number') {
    try { s.removeItem(SIGNUP_WELCOME_KEY) } catch { /* 무시 */ }
    return null
  }
  if (now - m.at > SIGNUP_WELCOME_TTL_MS) {
    try { s.removeItem(SIGNUP_WELCOME_KEY) } catch { /* 무시 */ }
    return null
  }
  if (m.uid !== uid) return null
  return typeof m.email === 'string' ? m.email : ''
}

/** 완료 창을 확인했다 (건너뛰기·시작하기). */
export function clearSignupWelcome(storage?: KV | null): void {
  const s = safe(storage)
  if (!s) return
  try { s.removeItem(SIGNUP_WELCOME_KEY) } catch { /* 무시 */ }
}
