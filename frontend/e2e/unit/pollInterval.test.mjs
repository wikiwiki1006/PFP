/**
 * 포트폴리오 화면의 주기 조회 간격 — `lib/pollInterval.ts` (2026-12-08).
 * 가격이 움직일 수 없을 때(서버 `prices_can_move === false`)만 5분, 그 밖(모름 포함)은 60초.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/pollInterval.ts')
})

describe('portfolioPollMs', () => {
  test('가격이 움직일 수 없으면 5분', () => {
    assert.equal(P.portfolioPollMs({ prices_can_move: false }), 300_000)
  })
  test('움직일 수 있으면 60초', () => {
    assert.equal(P.portfolioPollMs({ prices_can_move: true }), 60_000)
  })
  test('모르면 60초 — 예시 데이터·응답 전·옛 서버', () => {
    assert.equal(P.portfolioPollMs(undefined), 60_000)
    assert.equal(P.portfolioPollMs(null), 60_000)
    assert.equal(P.portfolioPollMs({}), 60_000)
    assert.equal(P.portfolioPollMs({ prices_can_move: null }), 60_000)
  })
})
