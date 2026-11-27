/**
 * 잡 취소 응답 → 화면 상태 — `lib/jobCancel.ts` (ISSUES Q-26).
 *
 * 예전 서버는 취소 응답에 취소 **전** 상태(`{"ok":true,"status":"pending"}`)를 실었고,
 * 고친 서버는 `cancelled` 를 싣는다. 둘 다 멈춘 것으로 읽는다. `done` 이면 취소가
 * 닿기 전에 끝난 것이라 결과를 받으러 간다. 요청이 실패하면 멈췄다고 말하지 않는다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { cancelOutcome, cancelErrorOutcome, cancelNote } from '../../src/lib/jobCancel.ts'

test('old and new server responses both mean cancelled', () => {
  assert.equal(cancelOutcome({ ok: true, status: 'pending' }), 'cancelled')
  assert.equal(cancelOutcome({ ok: true, status: 'cancelled' }), 'cancelled')
  assert.equal(cancelOutcome({ ok: true }), 'cancelled')
  assert.equal(cancelOutcome(undefined), 'cancelled')
})

test('a job that finished before the cancel landed keeps its result', () => {
  assert.equal(cancelOutcome({ ok: true, status: 'done' }), 'finished')
})

test('a failed cancel request is not reported as cancelled, except 404', () => {
  assert.equal(cancelErrorOutcome({ response: { status: 500 } }), 'unconfirmed')
  assert.equal(cancelErrorOutcome(new Error('Network Error')), 'unconfirmed')
  assert.equal(cancelErrorOutcome(null), 'unconfirmed')
  assert.equal(cancelErrorOutcome({ response: { status: 404 } }), 'cancelled')
})

test('notes', () => {
  assert.equal(cancelNote('cancelled', '리포트 생성'), '리포트 생성을 중단했습니다.')
  assert.equal(cancelNote('cancelled', '분석'), '분석을 중단했습니다.')
  assert.match(cancelNote('unconfirmed', '분석'), /확인하지 못했습니다/)
  assert.equal(cancelNote('finished', '분석'), null)
  assert.equal(cancelNote(null, '분석'), null)
})
