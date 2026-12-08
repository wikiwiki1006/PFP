/**
 * 시장 시나리오 — 매주 만든 프리셋 해석 (`lib/macroScenario.ts`, 운영자 요청 2026-12-01).
 * (분석 대상 칸·보유 종목 불러오기는 2026-12-08 에 직접 시나리오의 종목 입력과 함께 지웠다.)
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let M
before(async () => {
  resolveExtensionlessTs()
  M = await import('../../src/lib/macroScenario.ts')
})

const gen = (market, over = {}) => ({
  market, source: 'generated', week_of: '2026-11-30', week_label: '12월 1주차',
  generated_at: '2026-11-30T00:05+09:00', current: true,
  presets: Array.from({ length: 8 }, (_, i) => ({
    title: `제목 ${i}`, description: `설명 ${i}`, prompt: `시나리오 문장 ${i}`, basis: `근거 ${i}`, as_of: '2026-11-28',
  })),
  ...over,
})

describe('주간 프리셋 해석', () => {
  test('만든 세트는 제목·문장·설명·근거로, 기준 주를 적는다', () => {
    const r = M.resolvePresets(gen('KR'), 'KR')
    assert.equal(r.source, 'generated')
    assert.equal(r.presets.length, 8)
    assert.deepEqual(r.presets[0], { label: '제목 0', event: '시나리오 문장 0', description: '설명 0', basis: '근거 0' })
    assert.equal(r.weekNote, '12월 1주차 주요 예상 시나리오')
  })

  test('지난 세트면 갱신 전이라고 적는다', () => {
    assert.equal(M.resolvePresets(gen('US', { current: false, week_label: '11월 4주차' }), 'US').weekNote,
      '11월 4주차 주요 예상 시나리오 · 이번 주 갱신 전')
  })

  test('서버가 기본이라 하거나 응답이 없으면 기본 8개', () => {
    for (const resp of [undefined, null, { ...gen('KR'), source: 'default', presets: null }]) {
      const r = M.resolvePresets(resp, 'KR')
      assert.equal(r.source, 'default')
      assert.deepEqual(r.presets, M.scenarioPresets('KR'))
      assert.equal(r.weekNote, null)
    }
  })

  test('다른 시장의 응답은 쓰지 않는다 (§2.1)', () => {
    const r = M.resolvePresets(gen('US'), 'KR')
    assert.equal(r.source, 'default')
    assert.deepEqual(r.presets, M.scenarioPresets('KR'))
  })
})
