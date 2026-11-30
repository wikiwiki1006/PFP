/**
 * lib/authHint.ts
 * ───────────────
 * "이 브라우저에 로그인 세션이 남아 있을 것 같은가" — 첫 API 요청이 Firebase 세션 복원을 기다릴지 정한다.
 *
 * 로그인한 사용자의 첫 요청은 토큰을 실어야 한다 (2026-11-30 QA — 토큰 없이 나간 첫 `/api/signals/regime`
 * 이 비로그인 IP 한도를 썼다). 그래서 `getIdToken` 이 세션 복원(`authStateReady`)을 기다리게 했더니,
 * 비로그인 방문자도 매번 기다렸다 — 모바일·Safari 는 Firebase 가 인증 iframe 으로 미리 초기화해 평소
 * 260~290ms, 인증 도메인이 막히면 상한(4초)까지 첫 요청이 늦었다 (2026-11-30 검증). 기다릴 이유는 **세션이
 * 남아 있을 때뿐**이다:
 *   · Firebase 가 저장한 사용자 — `firebase:authUser:<apiKey>:<app>` (localStorage · sessionStorage —
 *     lib/firebase 가 `browserLocalPersistence`/`browserSessionPersistence` 를 쓴다)
 *   · 이 앱이 남기는 표식 `pfp:signedIn` — 로그인 상태가 바뀔 때 lib/firebase 가 쓰고 지운다
 * 둘 다 없으면 기다리지 않는다.
 *
 * 이 파일은 firebase 를 import 하지 않는다 — node 가 바로 읽어 시험한다 (e2e/unit).
 */

export const SIGNED_IN_HINT_KEY = 'pfp:signedIn'
const FIREBASE_USER_PREFIX = 'firebase:authUser:'

/** 읽기만 하는 저장소 모양 (window.localStorage · sessionStorage · 시험용 대역). */
export interface ReadableStore {
  readonly length: number
  key(index: number): string | null
  getItem(key: string): string | null
}

export function likelySignedIn(stores: ReadonlyArray<ReadableStore | null | undefined>): boolean {
  for (const st of stores) {
    if (!st) continue
    try {
      if (st.getItem(SIGNED_IN_HINT_KEY) === '1') return true
      for (let i = 0; i < st.length; i++) {
        const k = st.key(i)
        if (k && k.startsWith(FIREBASE_USER_PREFIX) && st.getItem(k)) return true
      }
    } catch {
      // 저장소를 못 읽는다(사생활 보호 모드 등) — 이 저장소는 표식이 없는 것으로 본다.
    }
  }
  return false
}
