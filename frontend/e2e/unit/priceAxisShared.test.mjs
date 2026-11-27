/**
 * 한 차트의 두 가격축은 같은 표기 — `lib/priceAxis.ts` sharedAxisStyles.
 *
 * 페어 차트(PairsTradingPanel) 한 장에 왼쪽 삼성전자 축은 `₩100,000`, 오른쪽 SK하이닉스
 * 축은 `₩100만` 으로 적혔다. 축마다 따로 판정(formatAxisTicks)하면 각 축은 맞아도 차트로는
 * 같은 원화가 두 가지로 읽힌다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let A
before(async () => {
  resolveExtensionlessTs()
  A = await import('../../src/lib/priceAxis.ts')
})

const fmtAll = (values, unit, style) => values.map(A.axisTickFormatter(values, unit, style))

describe('sharedAxisStyles — 같은 통화 축은 같은 표기', () => {
  test('원화: 한쪽이 만 단위, 한쪽이 그 아래면 둘 다 축약 없이', () => {
    const left = [150_000, 175_000, 200_000]          // 삼성전자
    const right = [1_000_000, 1_100_000, 1_200_000]   // SK하이닉스
    // 따로 적으면 섞인다 (고친 이유)
    assert.deepEqual(A.formatAxisTicks(left, 'KR'), ['₩150,000', '₩175,000', '₩200,000'])
    assert.deepEqual(A.formatAxisTicks(right, 'KR'), ['₩100만', '₩110만', '₩120만'])
    const [sl, sr] = A.sharedAxisStyles([{ values: left, unit: 'KR' }, { values: right, unit: 'KR' }])
    assert.equal(sl, 'full'); assert.equal(sr, 'full')
    assert.deepEqual(fmtAll(left, 'KR', sl), ['₩150,000', '₩175,000', '₩200,000'])
    assert.deepEqual(fmtAll(right, 'KR', sr), ['₩1,000,000', '₩1,100,000', '₩1,200,000'])
  })

  test('원화: 둘 다 만 단위면 둘 다 축약', () => {
    const a = [1_000_000, 1_200_000], b = [2_000_000, 3_000_000]
    assert.deepEqual(A.sharedAxisStyles([{ values: a, unit: 'KR' }, { values: b, unit: 'KR' }]), ['short', 'short'])
    assert.deepEqual(fmtAll(b, 'KR', 'short'), ['₩200만', '₩300만'])
  })

  test('원화: 둘 다 100만 아래면 그대로', () => {
    const a = [60_000, 70_000], b = [150_000, 200_000]
    assert.deepEqual(A.sharedAxisStyles([{ values: a, unit: 'KR' }, { values: b, unit: 'KR' }]), ['short', 'short'])
  })

  test('달러: 한 축이 소수 자리가 필요하면 다른 축도 소수 자리', () => {
    const a = [100, 120, 140], b = [11.5, 12, 12.5]
    const [sa, sb] = A.sharedAxisStyles([{ values: a, unit: 'US' }, { values: b, unit: 'US' }])
    assert.equal(sa, 'full'); assert.equal(sb, 'full')
    assert.deepEqual(fmtAll(a, 'US', sa), ['$100.00', '$120.00', '$140.00'])
  })

  test('통화가 다르거나 지수면 서로 묶지 않는다', () => {
    const krw = [150_000, 200_000], usd = [11.5, 12, 12.5], idx = [4800, 4900]
    assert.deepEqual(
      A.sharedAxisStyles([{ values: krw, unit: 'KR' }, { values: usd, unit: 'US' }, { values: idx, unit: 'INDEX' }]),
      ['short', 'full', undefined])
    // 지수 축은 style 과 무관하게 기호 없는 숫자
    assert.deepEqual(fmtAll(idx, 'INDEX', 'full'), ['4,800', '4,900'])
  })

  test('style 없이 부르면 예전과 같다 (축 하나의 판정)', () => {
    const ticks = [400_000, 800_000, 1_200_000]
    assert.deepEqual(A.formatAxisTicks(ticks, 'KR'), ['₩400,000', '₩800,000', '₩1,200,000'])
    const f = A.axisTickFormatter([1_200_000, 1_600_000], 'KR')
    assert.equal(f(1_200_000), '₩120만')
  })
})
