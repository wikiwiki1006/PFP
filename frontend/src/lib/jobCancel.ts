/**
 * lib/jobCancel.ts
 * ────────────────
 * 잡 취소(DELETE `/…/job/{id}`) 응답을 화면 상태로 읽는 규칙 — AI 리서치·매크로
 * 시나리오가 같이 쓴다.
 *
 * 서버는 취소한 뒤 `{ok, status}` 를 준다. 예전 서버는 `status` 에 **취소 전**
 * 상태(`pending`)를 실었고(ISSUES Q-26), 고친 서버는 `cancelled` 를 싣는다. 둘 다
 * "멈췄다" 로 읽는다. 단 `done` 이면 취소가 닿기 전에 이미 끝난 것이다 — 그 결과를
 * 버리지 않고 한 번 더 조회해 받는다.
 *
 * 요청 자체가 실패하면(네트워크·5xx) 서버의 잡은 계속 돌 수 있다. 그때 화면이
 * "중단됨" 이라고 말하면 거짓이다 — 확인하지 못했다고 말한다 (CLAUDE.md §2.3).
 * 404 는 잡이 이미 없다는 뜻이라 멈춘 것과 같다.
 */

export type CancelOutcome = 'cancelled' | 'finished' | 'unconfirmed'

/** 취소 요청이 성공했을 때의 응답 → 화면 상태. */
export function cancelOutcome(res: unknown): CancelOutcome {
  const status = res && typeof res === 'object' ? (res as { status?: unknown }).status : undefined
  return status === 'done' ? 'finished' : 'cancelled'
}

/** 취소 요청이 실패했을 때(axios 오류) → 화면 상태. */
export function cancelErrorOutcome(err: unknown): CancelOutcome {
  const status = (err as { response?: { status?: number } } | null)?.response?.status
  return status === 404 ? 'cancelled' : 'unconfirmed'
}

/** 화면에 남길 한 줄. `finished` 는 결과가 곧 그려지므로 문구가 없다.
 *  `what` 은 받침으로 끝나는 말만 받는다 (조사 을/이 를 고정으로 붙인다). */
export function cancelNote(outcome: CancelOutcome | null, what: '리포트 생성' | '분석'): string | null {
  if (outcome === 'cancelled') return `${what}을 중단했습니다.`
  if (outcome === 'unconfirmed') {
    return `중단 요청을 확인하지 못했습니다. ${what}이 끝까지 진행됐다면 과거 레포트에 남습니다.`
  }
  return null
}
