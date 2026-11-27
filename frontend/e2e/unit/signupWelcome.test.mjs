/**
 * 가입 완료 창·온보딩 투어가 페이지 재로딩에 사라지지 않는다 — `lib/signupWelcome.ts` (ISSUES Q-30).
 *
 * 점검 하나에서 가입 후 완료 창과 투어가 안 떴다. 둘 다 AuthModal 의 메모리 상태(signedUpAs)
 * 하나에 달려 있어서, 완료 창을 누르기 전에 페이지가 다시 열리면(새로고침, dev 서버의 전체
 * 리로드) 영영 뜨지 않았다. 브라우저 재현: 가입 → 완료 창 → 새로고침 → 창 없음·투어 없음.
 * 이제 가입 순간 표시를 남기고, 같은 계정이 서버 확인을 마치면 창을 다시 띄운다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test, { describe } from 'node:test'

import {
  markSignupWelcome, pendingSignupWelcome, clearSignupWelcome,
  SIGNUP_WELCOME_KEY, SIGNUP_WELCOME_TTL_MS,
} from '../../src/lib/signupWelcome.ts'

function mem() {
  const m = new Map()
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)) },
    removeItem: (k) => { m.delete(k) },
    _m: m,
  }
}

const T0 = 1_800_000_000_000

describe('표시 수명', () => {
  test('가입 직후 표시 → 같은 계정이면 이메일을 돌려준다 (재로딩 뒤 창을 다시 띄움)', () => {
    const s = mem()
    markSignupWelcome('uid-a', 'a@x.io', T0, s)
    assert.equal(pendingSignupWelcome('uid-a', T0 + 1000, s), 'a@x.io')
    // 읽기만으로 지우지 않는다 — 창을 확인해야 지운다
    assert.equal(pendingSignupWelcome('uid-a', T0 + 2000, s), 'a@x.io')
  })
  test('확인하면(clear) 다시 뜨지 않는다', () => {
    const s = mem()
    markSignupWelcome('uid-a', 'a@x.io', T0, s)
    clearSignupWelcome(s)
    assert.equal(pendingSignupWelcome('uid-a', T0 + 1, s), null)
  })
  test('다른 계정에는 뜨지 않는다', () => {
    const s = mem()
    markSignupWelcome('uid-a', 'a@x.io', T0, s)
    assert.equal(pendingSignupWelcome('uid-b', T0 + 1, s), null)
    assert.equal(pendingSignupWelcome(null, T0 + 1, s), null)
  })
  test('이메일 없는 소셜 가입(카카오)은 빈 문자열 — null(없음)과 구별된다', () => {
    const s = mem()
    markSignupWelcome('kakao:1', null, T0, s)
    assert.equal(pendingSignupWelcome('kakao:1', T0 + 1, s), '')
  })
  test('오래된 표시·깨진 값은 버린다', () => {
    const s = mem()
    markSignupWelcome('uid-a', 'a@x.io', T0, s)
    assert.equal(pendingSignupWelcome('uid-a', T0 + SIGNUP_WELCOME_TTL_MS + 1, s), null)
    assert.equal(s.getItem(SIGNUP_WELCOME_KEY), null)
    s.setItem(SIGNUP_WELCOME_KEY, '{not json')
    assert.equal(pendingSignupWelcome('uid-a', T0, s), null)
    assert.equal(s.getItem(SIGNUP_WELCOME_KEY), null)
  })
  test('저장소가 던져도 화면을 깨지 않는다', () => {
    const bad = { getItem() { throw new Error('blocked') }, setItem() { throw new Error('blocked') }, removeItem() { throw new Error('blocked') } }
    assert.doesNotThrow(() => markSignupWelcome('u', 'e', T0, bad))
    assert.equal(pendingSignupWelcome('u', T0, bad), null)
    assert.doesNotThrow(() => clearSignupWelcome(bad))
  })
})

describe('배선', () => {
  const modal = readFileSync(new URL('../../src/components/auth/AuthModal.tsx', import.meta.url), 'utf8')
  const ctx = readFileSync(new URL('../../src/lib/AuthContext.tsx', import.meta.url), 'utf8')
  const tour = readFileSync(new URL('../../src/lib/TourContext.tsx', import.meta.url), 'utf8')

  test('이메일 가입과 소셜 가입 둘 다 표시를 남긴다', () => {
    assert.equal((modal.match(/markSignupWelcome\(/g) || []).length, 2)
  })
  test('완료 창을 확인할 때 지운다', () => {
    const finish = modal.slice(modal.indexOf('const finish = async'), modal.indexOf('startTour()'))
    assert.match(finish, /clearSignupWelcome\(\)/)
  })
  test('서버 확인을 마친 계정(profile.uid)으로만 다시 띄운다', () => {
    assert.match(modal, /pendingSignupWelcome\(profileUid\)/)
  })
  test('계정이 바뀌거나 로그아웃하면 하다 만 투어를 버린다', () => {
    assert.match(tour, /abandon: \(\) => void/)
    assert.match(ctx, /if \(!u \|\| prevUid !== u\.uid\) abandonTour\(\)/)
  })
})
