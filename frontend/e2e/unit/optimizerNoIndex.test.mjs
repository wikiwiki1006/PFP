/**
 * 최적화 칸은 지수를 받지 않는다 (2026-11-30 검증 — 한국 검색이 '코스피' 로 ^KS11 을 찾게 된 뒤 최적화
 * 칩이 ^KS11 로 확정됐다). 서버 `routers/optimizer._resolve_tickers` 도 400 으로 닫는다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let m
before(async () => {
  resolveExtensionlessTs()
  m = await import('../../src/lib/optimizerTickers.ts')
})

const deps = {
  search: async () => [{ ticker: '^KS11', name: '코스피' }, { ticker: '226490.KS', name: 'KODEX 코스피' }],
  exists: async t => ({ ticker: t, exists: false }),
}

describe('최적화 칸은 지수를 받지 않는다', () => {
  test("'코스피' 가 ^KS11 로 풀려도 칩이 되지 않는다", async () => {
    assert.deepEqual(await m.resolveOptimizerInput('코스피', 'KR', {}, deps),
      { status: 'error', message: m.INDEX_NOT_ALLOWED })
  })
  test('후보 목록에서도 지수는 뺀다', async () => {
    const r = await m.resolveOptimizerInput('코스', 'KR', {}, deps)
    assert.equal(r.status, 'error')
    assert.deepEqual(r.candidates.map(c => c.ticker), ['226490.KS'])
  })
  test('지수만 후보면 후보 없이 못 찾았다고 한다', async () => {
    const only = { ...deps, search: async () => [{ ticker: '^KQ11', name: '코스닥' }] }
    const r = await m.resolveOptimizerInput('코스', 'KR', {}, only)
    assert.equal(r.status, 'error')
    assert.equal(r.candidates, undefined)
  })
})
