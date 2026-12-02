/**
 * 시장 시나리오 — AI PICK (미리 만든 리포트) 응답 해석 (`lib/macroScenario.ts`, 운영자 요청 2026-12-02).
 * 준비 안 된 것은 '준비 중', 상태를 못 읽었으면 '준비 중' 으로 꾸미지 않는다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let M
before(async () => {
  resolveExtensionlessTs()
  M = await import('../../src/lib/macroScenario.ts')
})

const picks = (market, over = {}) => ({
  market, source: 'generated', week_of: '2026-11-30', week_label: '12월 1주차',
  generated_at: '2026-11-30T00:05+09:00', current: true,
  presets: Array.from({ length: 8 }, (_, i) => ({
    title: `제목 ${i}`, description: `설명 ${i}`, prompt: `문장 ${i}`, basis: `근거 ${i}`, as_of: '2026-11-28',
  })),
  set_id: '2026-11-30-abcd1234',
  reports: Array.from({ length: 8 }, (_, i) => ({ full: i < 3 ? 'ready' : 'pending', deep: i === 0 ? 'ready' : i === 7 ? 'failed' : 'pending' })),
  status_error: false,
  tickers: market === 'KR' ? ['005930.KS'] : ['AAPL'],
  ...over,
})

describe('AI PICK 응답 해석', () => {
  test('만든 세트는 프리셋 + 모드별 상태', () => {
    const r = M.resolvePicks(picks('KR'), 'KR')
    assert.equal(r.source, 'generated')
    assert.equal(r.setId, '2026-11-30-abcd1234')
    assert.equal(r.presets.length, 8)
    assert.deepEqual(r.statuses[0], { full: 'ready', deep: 'ready' })
    assert.deepEqual(r.statuses[7], { full: 'pending', deep: 'failed' })
    assert.deepEqual(r.tickers, ['005930.KS'])
    assert.deepEqual(M.readyCount(r.statuses), { ready: 4, total: 16 })
  })

  test('다른 시장 응답은 쓰지 않는다 (늦게 온 이전 시장 응답)', () => {
    const r = M.resolvePicks(picks('US'), 'KR')
    assert.equal(r.source, 'default')
    assert.equal(r.statuses, null)
    assert.equal(r.setId, null)
  })

  test('기본 프리셋이면 미리 만든 리포트가 없다', () => {
    const r = M.resolvePicks({ ...picks('US'), source: 'default', presets: null, set_id: null, reports: null }, 'US')
    assert.equal(r.source, 'default')
    assert.equal(r.statuses, null)
    assert.equal(M.readyCount(r.statuses), null)
  })

  test('상태를 못 읽었으면 준비 중이 아니라 확인 실패', () => {
    const r = M.resolvePicks(picks('US', { reports: null, status_error: true }), 'US')
    assert.equal(r.statuses, null)
    assert.equal(r.statusError, true)
  })

  test('모르는 상태 값이 섞이면 상태 전체를 버린다', () => {
    const bad = picks('US')
    bad.reports[2] = { full: 'ready', deep: 'maybe' }
    assert.equal(M.resolvePicks(bad, 'US').statuses, null)
    const short = picks('US', { reports: [{ full: 'ready', deep: 'ready' }] })
    assert.equal(M.resolvePicks(short, 'US').statuses, null)
  })

  test('모드와 상태 문구', () => {
    assert.deepEqual(M.PICK_MODES.map(m => m.label), ['전체', '심층 분석'])
    assert.equal(M.pickStatusLabel('ready'), '바로 보기')
    assert.equal(M.pickStatusLabel('pending'), '준비 중')
    assert.match(M.pickStatusLabel('failed'), /준비하지 못했/)
    assert.match(M.pickStatusLabel(undefined), /확인하지 못했/)
  })
})
