/**
 * 저장된 투어 단계는 주인이 확인되기 전에는 화면을 옮기지 않는다 — `lib/tourGate.ts`.
 *
 * 브라우저 재현(고치기 전): pfp_tour_step=6 · pfp_last_uid=앞사람 · 세션 없음 상태로 /lens 를
 * 열면 TourProvider 가 마운트 즉시 6단계의 라우트(/macro)로 navigate 했다. Firebase 가
 * '세션 없음' 을 알려 준 뒤에야 투어가 버려져, 방문자는 원하지 않은 /macro 에 남았다
 * (urls: /lens → /lens → /macro). 로그인 유지를 끄고 투어 도중 창을 닫으면 생기는 상태다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test, { describe } from 'node:test'

import { storedTourStep, visibleTourStep } from '../../src/lib/tourGate.ts'

const TOTAL = 11

describe('저장값 읽기', () => {
  test('저장값이 없으면 투어가 없다 (Number(null) 이 0단계가 되지 않는다)', () => {
    assert.equal(storedTourStep(null, null, TOTAL), -1)
  })
  test('끝낸 표시가 있으면 저장값이 있어도 없다', () => {
    assert.equal(storedTourStep('3', '1', TOTAL), -1)
  })
  test('범위 안의 정수만 단계다', () => {
    assert.equal(storedTourStep('0', null, TOTAL), 0)
    assert.equal(storedTourStep('6', null, TOTAL), 6)
    for (const bad of ['-1', String(TOTAL), '2.5', 'abc']) {
      assert.equal(storedTourStep(bad, null, TOTAL), -1, `raw=${JSON.stringify(bad)}`)
    }
  })
})

describe('주인 확인 전에는 보이지 않는다', () => {
  test('저장된 단계가 있어도 주인 미확인이면 -1 — 말풍선도 navigate 도 없다', () => {
    assert.equal(visibleTourStep(6, TOTAL, 'unknown'), -1)
  })
  test('같은 계정이 확인되면 저장된 단계에서 이어 간다', () => {
    assert.equal(visibleTourStep(6, TOTAL, 'confirmed'), 6)
  })
  test('확인돼도 범위 밖이면 -1', () => {
    assert.equal(visibleTourStep(-1, TOTAL, 'confirmed'), -1)
    assert.equal(visibleTourStep(TOTAL, TOTAL, 'confirmed'), -1)
  })
})

describe('연결', () => {
  const tour = readFileSync(new URL('../../src/lib/TourContext.tsx', import.meta.url), 'utf8')
  const ctx = readFileSync(new URL('../../src/lib/AuthContext.tsx', import.meta.url), 'utf8')

  test('TourProvider 는 주인 상태를 \'unknown\' 으로 시작하고 보이는 단계로만 navigate 한다', () => {
    assert.match(tour, /useState<TourOwner>\('unknown'\)/)
    assert.match(tour, /visibleTourStep\(step, TOUR_STEPS\.length, owner\)/)
    assert.match(tour, /const current = active \? TOUR_STEPS\[shown\] : null/)
    // 예전: 저장값으로 곧바로 active/current 를 만들어 마운트 즉시 navigate 했다
    assert.doesNotMatch(tour, /const active\s*=\s*step >= 0 && step < TOUR_STEPS\.length/)
  })
  test('start 는 주인을 확인하고, abandon 은 확인을 되돌린다', () => {
    assert.match(tour, /const start = useCallback\(\(\) => \{[\s\S]*?setOwner\('confirmed'\)[\s\S]*?\}, \[\]\)/)
    assert.match(tour, /const abandon = useCallback\(\(\) => \{[\s\S]*?setOwner\('unknown'\)[\s\S]*?\}, \[\]\)/)
    assert.match(tour, /resume: \(\) => void/)
  })
  test('AuthContext 는 같은 계정이면 resume, 아니면 abandon', () => {
    assert.match(ctx, /if \(!u \|\| prevUid !== u\.uid\) abandonTour\(\)\s*(\/\/[^\n]*\n\s*)*else resumeTour\(\)/)
  })
  test('머리 주석이 실제 파일 위치와 계정 묶임을 말한다', () => {
    assert.match(tour, /^\/\*\*\r?\n \* lib\/TourContext\.tsx/)
    assert.doesNotMatch(tour, /components\/onboarding\/TourContext\.tsx/)
    assert.match(tour, /LAST_UID/)
  })
})
