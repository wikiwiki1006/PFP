/**
 * 차트 헤더 수익률 — `lib/periodReturn.ts` (ISSUES P-13).
 * 예전 헤더는 마지막 날의 누적 %p 변화라 1M·3M·1Y·전체에서 같은 값이었다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { periodReturn } from '../../src/lib/periodReturn.ts'

const pts = (...vals) => vals.map((port, i) => ({ date: `d${i}`, port }))

test('the visible window decides the number', () => {
  // 누적 0% → 10% → 21%: 전체 구간 +21%, 뒤 두 점만 보이면 +10%
  assert.equal(periodReturn(pts(0, 10, 21), 'port').toFixed(6), '21.000000')
  assert.equal(periodReturn(pts(10, 21), 'port').toFixed(6), '10.000000')
})

test('returns compound, they do not subtract', () => {
  // 누적 +50% → +20% 는 -30%p 가 아니라 -20%
  assert.equal(periodReturn(pts(50, 20), 'port').toFixed(6), '-20.000000')
})

test('no value is null, not 0%', () => {
  assert.equal(periodReturn([], 'port'), null)
  assert.equal(periodReturn(pts(5), 'port'), null)
  assert.equal(periodReturn([{ port: undefined }, { port: undefined }], 'port'), null)
})

test('gaps are skipped', () => {
  assert.equal(periodReturn([{ port: 0 }, { port: undefined }, { port: 10 }], 'port').toFixed(6), '10.000000')
})

// 차트 머리 기준 문구 — 위 '보유 종목 수익'(평단가 대비)과 헷갈리지 않게 시작일·현금 포함을 적는다 (2026-12-02).
test('basis caption starts where the return starts', async () => {
  const { periodBasisText } = await import('../../src/lib/periodReturn.ts')
  const d = [{ date: '2026-01-02', port: undefined }, { date: '2026-01-05', port: 0 }, { date: '2026-03-02', port: 4 }]
  assert.equal(periodBasisText(d, 'port'), '2026-01-05부터 · 현금 포함 · 입출금 제외')
  assert.equal(periodBasisText(d, 'port', true), '2026-01-05~2026-03-02 · 현금 포함 · 입출금 제외')
  // 시작일을 모르면 날짜를 지어내지 않는다
  assert.equal(periodBasisText([], 'port'), '현금 포함 · 입출금 제외')
  assert.equal(periodBasisText([{ date: '2026-01-05', port: null }], 'port'), '현금 포함 · 입출금 제외')
})
