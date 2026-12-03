/**
 * 로그인 창의 소셜 버튼 상태 — `components/auth/providerState.ts` (ISSUES Q-26).
 *
 * 예전에는 `/api/auth/providers` 가 오기 전(그리고 실패한 뒤) 상태를 `providers === null`
 * 하나로 들고, 버튼마다 다르게 읽었다: Google 은 '활성', 네이버는 '준비중'. (카카오는 2026-12-04 에 없앴다)
 * 그래서 창을 열 때마다 틀린 상태가 깜빡였고, 요청이 실패하면 그대로 굳었다.
 * 브라우저 확인(요청 지연·503)은 이 리포의 scratch 스크립트로 했다 — 여기서는 규칙을 잰다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test, { describe } from 'node:test'

import {
  socialButtonState, isSocialPending, PROVIDERS_ERROR_TEXT,
} from '../../src/components/auth/providerState.ts'

const ALL_ON  = { google: true, naver: true }
const ALL_OFF = { google: false, naver: false }
const KEYS = ['google', 'naver']

describe('확인 전에는 켜짐도 준비중도 아니다', () => {
  test('loading 이면 두 버튼 모두 loading — 서버 값이 무엇이든', () => {
    for (const k of KEYS) {
      assert.equal(socialButtonState('loading', null, k), 'loading')
      // 다시 여는 중 받아 둔 값이 있어도 status 가 loading 이면 loading
      assert.equal(socialButtonState('loading', ALL_ON, k), 'loading')
    }
  })
  test('Google 과 네이버가 같은 규칙을 따른다 (예전엔 Google 만 활성으로 보였다)', () => {
    const states = new Set(KEYS.map(k => socialButtonState('loading', null, k)))
    assert.equal(states.size, 1)
  })
})

describe('확인 실패는 실패로 보인다', () => {
  test('error 면 unknown — 준비중(unconfigured)으로 위장하지 않는다', () => {
    for (const k of KEYS) {
      assert.equal(socialButtonState('error', null, k), 'unknown')
      assert.notEqual(socialButtonState('error', null, k), 'unconfigured')
      assert.notEqual(socialButtonState('error', null, k), 'enabled')
    }
  })
  test('ready 인데 값이 없으면(옛 응답·빈 본문) unknown', () => {
    assert.equal(socialButtonState('ready', null, 'google'), 'unknown')
    assert.equal(socialButtonState('ready', undefined, 'naver'), 'unknown')
  })
  test('loading·unknown 은 누를 수 없다, unconfigured 는 누를 수 있다(사유 안내)', () => {
    assert.equal(isSocialPending('loading'), true)
    assert.equal(isSocialPending('unknown'), true)
    assert.equal(isSocialPending('enabled'), false)
    assert.equal(isSocialPending('unconfigured'), false)
  })
  test('실패 문구는 이메일 로그인이 된다는 것을 말한다', () => {
    assert.match(PROVIDERS_ERROR_TEXT, /불러오지 못했습니다/)
    assert.match(PROVIDERS_ERROR_TEXT, /이메일/)
  })
})

describe('받은 뒤에는 서버 값 그대로', () => {
  test('켜짐/꺼짐', () => {
    for (const k of KEYS) {
      assert.equal(socialButtonState('ready', ALL_ON, k), 'enabled')
      assert.equal(socialButtonState('ready', ALL_OFF, k), 'unconfigured')
    }
    const mixed = { google: false, naver: true }
    assert.equal(socialButtonState('ready', mixed, 'google'), 'unconfigured')
    assert.equal(socialButtonState('ready', mixed, 'naver'), 'enabled')
  })
})

describe('AuthModal 이 이 규칙을 쓴다', () => {
  const src = readFileSync(new URL('../../src/components/auth/AuthModal.tsx', import.meta.url), 'utf8')
  test('버튼마다 따로 null 을 해석하던 옛 식이 없다', () => {
    assert.doesNotMatch(src, /enabled=\{!!providers\?\.naver\}/)
    assert.doesNotMatch(src, /providers && !providers\.google/)
  })
  test('실패를 null 로 덮지 않는다 (catch 에서 setProviders(null) 금지)', () => {
    assert.doesNotMatch(src, /\.catch\(\(\) => setProviders\(null\)\)/)
    assert.match(src, /setProvidersStatus\('error'\)/)
  })
  test('두 버튼 모두 socialButtonState 로 상태를 받는다', () => {
    const n = (src.match(/state=\{socialButtonState\(providersStatus, providers, '(google|naver)'\)\}/g) || []).length
    assert.equal(n, 2)
  })
  test('카카오 로그인 버튼·SDK 가 없다 (2026-12-04 삭제)', () => {
    assert.doesNotMatch(src, /kakao/i)
  })
})
