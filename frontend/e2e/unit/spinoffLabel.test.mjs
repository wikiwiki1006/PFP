/**
 * 보유 행 '스핀오프 반영' 표시 — `lib/portfolioView.ts` 의 spinoffLabel (2026-12-04).
 * 서버가 원가 배분한 스핀오프(`spinoffs`)를 줄 때만 붙는다. 없거나 이상한 값은 표시 없음.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let V
before(async () => {
  resolveExtensionlessTs()
  V = await import('../../src/lib/portfolioView.ts')
})

describe('스핀오프 반영 표시', () => {
  test('필드가 없거나 비었거나 이상하면 표시 없음', () => {
    assert.equal(V.spinoffLabel({}), null)
    assert.equal(V.spinoffLabel({ spinoffs: [] }), null)
    assert.equal(V.spinoffLabel({ spinoffs: [{ date: '2024-04-02', factor: 1 }] }), null)
    assert.equal(V.spinoffLabel({ spinoffs: [{ date: '2024-04-02', factor: Number.NaN }] }), null)
  })

  test('날짜와 남은 원가 비율을 말한다 (여럿이면 모두)', () => {
    const r = V.spinoffLabel({ spinoffs: [{ date: '2023-01-04', factor: 0.780640 }, { date: '2024-04-02', factor: 0.797575 }] })
    assert.equal(r.text, '스핀오프 반영')
    assert.match(r.title, /^스핀오프 반영 — 2023-01-04 원가의 78\.1% 유지 · 2024-04-02 원가의 79\.8% 유지\./)
    assert.match(r.title, /신설 회사 주식은 장부에 넣지 않습니다$/)
  })
})
