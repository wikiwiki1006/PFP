/**
 * components/auth/providerState.ts
 * ────────────────────────────────
 * 로그인 창의 소셜 버튼 상태 (ISSUES Q-26).
 *
 * `/api/auth/providers` 가 오기 전에는 **모른다.** 예전에는 그 '모름' 을
 * `providers === null` 하나로 들고 있다가 버튼마다 다르게 읽었다 — Google 은
 * `providers && !providers.google` 이라 모르면 '활성', 네이버·카카오는
 * `!!providers?.naver` 라 모르면 '준비중'. 그래서 창을 열 때마다 잠깐 틀린 상태가
 * 보였고, 요청이 실패하면 그 틀린 상태가 그대로 굳었다 (Google 은 눌리는데 실제로는
 * 꺼져 있고, 네이버·카카오는 켜져 있는데 '준비중').
 *
 * 그래서 세 경우를 값으로 가른다:
 *   loading — 아직 모른다. 누를 수 없고 '준비중' 도 아니다 (중립).
 *   error   — 물어봤는데 답을 못 받았다. 역시 누를 수 없고, 창이 이유와 재시도를 보인다.
 *   ready   — 서버가 말한 그대로 켜짐/꺼짐.
 */

export type ProvidersStatus = 'loading' | 'ready' | 'error'
export type SocialProvider = 'google' | 'naver' | 'kakao'

/**
 * 버튼 하나의 상태.
 *  · loading      — 확인 중 (중립, 비활성)
 *  · unknown      — 확인 실패 (중립, 비활성) — '준비중' 으로 위장하지 않는다
 *  · enabled      — 쓸 수 있다
 *  · unconfigured — 서버가 꺼져 있다고 답했다 ('준비중')
 */
export type SocialButtonState = 'loading' | 'unknown' | 'enabled' | 'unconfigured'

export function socialButtonState(
  status: ProvidersStatus,
  providers: Partial<Record<SocialProvider, boolean>> | null | undefined,
  key: SocialProvider,
): SocialButtonState {
  if (status === 'loading') return 'loading'
  if (status === 'error' || !providers) return 'unknown'
  return providers[key] ? 'enabled' : 'unconfigured'
}

/**
 * 아직 답이 없는 상태인가 (확인 중·확인 실패). 이때는 누를 수 없다 — 누르면
 * '설정되지 않았습니다' 처럼 사실이 아닌 안내가 나간다. 'unconfigured' 는 누를 수
 * 있다: 눌렀을 때 서버가 준 구체적 사유(kakao_error 등)를 보여 준다.
 */
export function isSocialPending(state: SocialButtonState): boolean {
  return state === 'loading' || state === 'unknown'
}

/** 확인에 실패했을 때 창에 띄우는 문장. 이메일 로그인은 이 목록과 무관하게 된다. */
export const PROVIDERS_ERROR_TEXT =
  '소셜 로그인 설정을 불러오지 못했습니다. 이메일 로그인은 그대로 쓸 수 있습니다.'
