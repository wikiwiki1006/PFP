/**
 * 회원 탈퇴 글자 입력 확인 — `lib/confirmPhrase.ts` (운영자 결정 2026-12-04).
 *
 *  · '탈퇴' 를 그대로 쳐야 '탈퇴하기' 가 열린다. 앞뒤 공백만 봐준다(휴대폰 키보드).
 *  · Enter 는 글자가 맞고 한글 조합 중이 아닐 때만 확인한다.
 *  · 요구 글자가 없는 일반 확인창은 그대로 열려 있다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let C
before(async () => {
  resolveExtensionlessTs()
  C = await import('../../src/lib/confirmPhrase.ts')
})

describe('글자 일치', () => {
  test('정확히 탈퇴일 때만', () => {
    assert.equal(C.confirmPhraseMatches('탈퇴', '탈퇴'), true)
    for (const s of ['', '탈', '탈퇴하기', '탈 퇴', '퇴탈', '탈퇴.', 'ㅌㅏㄹㅌㅚ', 'withdraw']) {
      assert.equal(C.confirmPhraseMatches(s, '탈퇴'), false, s)
    }
  })
  test('앞뒤 공백은 봐준다', () => {
    assert.equal(C.confirmPhraseMatches(' 탈퇴 ', '탈퇴'), true)
    assert.equal(C.confirmPhraseMatches('탈퇴 ', '탈퇴'), true)
  })
  test('자모로 풀린(NFD) 한글도 같은 글자', () => {
    const nfd = '탈퇴'.normalize('NFD')
    assert.notEqual(nfd, '탈퇴')
    assert.equal(C.confirmPhraseMatches(nfd, '탈퇴'), true)
  })
  test('요구 글자가 없으면 늘 열림', () => {
    assert.equal(C.confirmPhraseMatches('', undefined), true)
    assert.equal(C.confirmPhraseMatches('', null), true)
    assert.equal(C.confirmPhraseMatches('', ''), true)
  })
})

describe('Enter', () => {
  test('맞고 조합 중이 아닐 때만 확인', () => {
    assert.equal(C.enterMayConfirm('탈퇴', '탈퇴', false), true)
    assert.equal(C.enterMayConfirm('탈퇴', '탈퇴', true), false)
    assert.equal(C.enterMayConfirm('탈', '탈퇴', false), false)
    assert.equal(C.enterMayConfirm('', undefined, false), true)
    assert.equal(C.enterMayConfirm('', undefined, true), false)
  })
})

describe('조사', () => {
  test('받침 있으면 을, 없으면 를', () => {
    assert.equal(C.objectParticle('탈퇴'), '를')
    assert.equal(C.objectParticle('삭제'), '를')
    assert.equal(C.objectParticle('확인'), '을')
    assert.equal(C.objectParticle('DELETE'), '를')
  })
})
