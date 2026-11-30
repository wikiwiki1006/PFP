/**
 * lib/tourGate.ts
 * ───────────────
 * 저장된 투어 단계를 언제 화면에 보여도 되는가 — TourContext 의 순수한 판단부.
 *
 * 투어 진행은 localStorage 에 남는데 localStorage 는 계정이 아니라 브라우저 것이다.
 * 예전에는 TourProvider 가 마운트되자마자 저장된 단계의 라우트로 navigate 했다.
 * Firebase 가 세션 상태를 알려 주기 **전**이라, 세션이 로그아웃 이벤트 없이 끝난
 * 브라우저(로그인 유지 해제 + 창 닫기)에서 비로그인 방문자가 /lens 를 열면 앞사람이
 * 하다 만 단계의 화면(/macro)으로 끌려갔다. 투어는 그 뒤에야 버려져 방문자는 원하지
 * 않은 화면에 남았다.
 *
 * 이제 저장값에서 이어 가는 투어는 주인이 확인될 때까지(`'unknown'`) 보이지도
 * 움직이지도 않는다. AuthContext 가 세션 계정이 마지막 계정(LAST_UID)과 같을 때만
 * 이어 가게(`'confirmed'`) 하고, 아니면 버린다.
 */

/** 저장된 투어의 주인 확인 상태. 새로 시작한 투어는 곧바로 'confirmed' 다. */
export type TourOwner = 'unknown' | 'confirmed'

/**
 * 저장값에서 진행 단계를 읽는다. 끝낸 표시가 있거나, 저장값이 없거나, 범위 밖이면 -1.
 * 저장값이 없을 때 Number(null) 은 0 이라서 그냥 변환하면 '저장 안 됨' 이 '0단계' 가
 * 되어 가입한 적도 없는 첫 방문자에게 투어가 떠 화면을 막는다.
 */
export function storedTourStep(raw: string | null, done: string | null, total: number): number {
  if (done) return -1
  if (raw === null) return -1
  const s = Number(raw)
  return Number.isInteger(s) && s >= 0 && s < total ? s : -1
}

/**
 * 지금 화면에 보일(그리고 그 라우트로 옮겨 갈) 단계. 주인이 확인되기 전에는 -1 —
 * 말풍선도 띄우지 않고 navigate 도 하지 않는다.
 */
export function visibleTourStep(step: number, total: number, owner: TourOwner): number {
  if (owner !== 'confirmed') return -1
  return step >= 0 && step < total ? step : -1
}
