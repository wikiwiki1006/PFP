/**
 * 회원가입 고지와 필수 확인 두 개 — `components/auth/signupConsent.ts` (2026-12-02).
 *
 * 가입은 '만 14세 이상' 과 '이용약관 동의' 가 둘 다 있어야 끝난다. 받는 자리는 방법마다 다르다
 * (2026-12-04): 이메일은 폼에서, Google 은 인증 뒤 가입 창의 동의 단계에서, 네이버는 네이버 화면에서
 * (확인 못 하면 consent_required → 같은 동의 단계). 서버로 가는 본문은 체크하지 않은 항목을 '동의' 로
 * 보내면 안 된다 — 서버는 age14=true 와 현재 약관 버전을 요구한다(backend/tests/test_signup_consent.py).
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test, { describe } from 'node:test'

import {
  consentReady, consentPayload, TERMS_VERSION, AI_NOTICE, NOTICE_DETAILS, NOTICE_SUMMARY,
  PRIVACY_PATH, TERMS_PATH, CONSENT_REQUIRED_CODE, isConsentRequired,
} from '../../src/components/auth/signupConsent.ts'

describe('필수 확인', () => {
  test('둘 다 체크해야 가입할 수 있다', () => {
    assert.equal(consentReady({ age14: false, terms: false }), false)
    assert.equal(consentReady({ age14: true, terms: false }), false)
    assert.equal(consentReady({ age14: false, terms: true }), false)
    assert.equal(consentReady({ age14: true, terms: true }), true)
  })
  test('서버 본문 — 체크한 것만 동의로 보낸다', () => {
    assert.deepEqual(consentPayload({ age14: true, terms: true }),
      { age14: true, terms_version: TERMS_VERSION })
    assert.deepEqual(consentPayload({ age14: false, terms: false }),
      { age14: false, terms_version: null })
  })
  test('약관 버전은 날짜 형식', () => {
    assert.match(TERMS_VERSION, /^\d{4}-\d{2}-\d{2}$/)
  })
})

describe('고지 문구', () => {
  const all = [NOTICE_SUMMARY, AI_NOTICE, ...NOTICE_DETAILS.flat()].join('\n')
  test('AI 사전고지 한 문장이 있다', () => {
    assert.equal(AI_NOTICE,
      '이 서비스는 생성형 AI 를 활용해 분석·리포트를 만들며, AI 결과물에는 그 사실을 표시합니다.')
  })
  test('목적·보유기간·국외 처리를 적는다', () => {
    for (const k of ['목적', '보유 기간', '국외 처리']) {
      assert.ok(NOTICE_DETAILS.some(([t]) => t === k), `${k} 항목이 없다`)
    }
    assert.match(all, /탈퇴/)
    assert.match(all, /미국/)
    assert.match(all, /싱가포르/)
  })
  test('비밀번호를 "운영자가 볼 수 없다" 고 과장하지 않는다 — 서버를 거친다는 사실대로', () => {
    assert.match(all, /서버를 거쳐/)
    assert.doesNotMatch(all, /볼 수 없/)
  })
  test('나이는 받지 않는다', () => {
    assert.doesNotMatch(all, /나이/)
  })
  test('카카오 가입은 없다 (2026-12-04 삭제)', () => {
    assert.doesNotMatch(all, /카카오/)
  })
  test('정책 링크 경로', () => {
    assert.equal(PRIVACY_PATH, '/privacy')
    assert.equal(TERMS_PATH, '/terms')
  })
})

describe('네이버 동의를 확인하지 못했다는 서버 신호', () => {
  test('400 + code 일 때만 동의 단계로 간다', () => {
    const err = (status, code) => ({ response: { status, data: { detail: 'x', code } } })
    assert.equal(CONSENT_REQUIRED_CODE, 'consent_required')
    assert.equal(isConsentRequired(err(400, 'consent_required')), true)
    assert.equal(isConsentRequired(err(400, undefined)), false)   // 다른 400(이메일 중복 등)
    assert.equal(isConsentRequired(err(409, 'consent_required')), false)
    assert.equal(isConsentRequired(new Error('network')), false)
    assert.equal(isConsentRequired(undefined), false)
  })
})

describe('가입 화면에 걸려 있다', () => {
  const src = readFileSync(new URL('../../src/components/auth/AuthModal.tsx', import.meta.url), 'utf8')
  test('이메일 가입과 소셜 가입 본문에 동의를 싣는다', () => {
    assert.match(src, /'\/api\/auth\/signup', \{ email: email\.trim\(\), password, \.\.\.consentPayload\(consent\) \}/)
    assert.match(src, /'\/api\/auth\/social\/register', consentPayload\(consent\)/)
  })
  test('소셜 가입 버튼은 체크를 기다리지 않는다 — 동의는 인증 뒤 동의 단계(또는 네이버 화면)에서', () => {
    assert.doesNotMatch(src, /signupLocked/)
    assert.match(src, /setConsentStep\('google'\)/)
    assert.match(src, /isConsentRequired\(e\)/)
    // 동의 단계를 그만두면 가입하지 않은 세션을 닫는다
    assert.match(src, /const cancelConsentStep = \(\) => \{[^}]*discardSignIn\(\)/)
  })
  test('가입 완료 창에 나이 입력이 없다', () => {
    assert.doesNotMatch(src, /setAge|payload\.age|Cake/)
    assert.doesNotMatch(src, />\s*나이\s*</)
  })
  test('정책 링크는 새 탭으로 연다', () => {
    assert.match(src, /href=\{PRIVACY_PATH\} target="_blank" rel="noopener noreferrer"/)
  })
})
