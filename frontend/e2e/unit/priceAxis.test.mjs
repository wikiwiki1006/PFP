/**
 * 가격 차트 축·표기 — `lib/priceAxis.ts` (ISSUES Q-15).
 *
 *   · 한 축의 눈금은 한 가지 표기다 — `₩120만` 밑에 `₩800,000` 이 오지 않는다
 *   · 축약 때문에 이웃 눈금이 같은 글자가 되면 축약하지 않는다
 *   · 지수는 통화 기호가 없다 (`^KS11` 이 `₩4,870` 이었다)
 *   · 가격축 범위는 데이터에서 — 0 에서 시작하지 않고, 0 밑으로도 안 내려간다
 *   · lightweight-charts 아래 여백이 축 바닥을 0 밑으로 내리지 않는다 (PLTR `-$20`)
 *
 * `priceAxis.ts` 는 `./market`·`./chartProvider` 를 확장자 없이 import 한다 —
 * resolve 훅을 건 뒤 동적으로 부른다 (demoData.test.mjs 와 같은 방식).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let A
before(async () => {
  resolveExtensionlessTs()
  A = await import('../../src/lib/priceAxis.ts')
})

describe('formatAxisTicks — 한 축은 한 표기', () => {
  test('원화 축이 100만을 걸치면 전부 축약 없이', () => {
    // 실제 SK하이닉스 1년 축: ₩360만 … ₩120만 · ₩800,000 · ₩400,000 이 섞였다
    const ticks = [400_000, 800_000, 1_200_000, 1_600_000, 3_600_000]
    assert.deepEqual(A.formatAxisTicks(ticks, 'KR'),
      ['₩400,000', '₩800,000', '₩1,200,000', '₩1,600,000', '₩3,600,000'])
  })

  test('전부 100만 이상이면 formatAxisPrice 그대로 (만)', () => {
    assert.deepEqual(A.formatAxisTicks([1_200_000, 1_600_000, 3_600_000], 'KR'),
      ['₩120만', '₩160만', '₩360만'])
  })

  test('전부 100만 미만이면 formatAxisPrice 그대로', () => {
    assert.deepEqual(A.formatAxisTicks([60_000, 70_000, 80_000], 'KR'),
      ['₩60,000', '₩70,000', '₩80,000'])
  })

  test('축약하면 이웃이 같아지는 좁은 간격은 축약하지 않는다', () => {
    // 1,105,000 · 1,110,000 · 1,115,000 → ₩111만 두 번
    assert.deepEqual(A.formatAxisTicks([1_105_000, 1_110_000, 1_115_000], 'KR'),
      ['₩1,105,000', '₩1,110,000', '₩1,115,000'])
    // $11.5 · $12 · $12.5 → 정수 반올림하면 $12 두 번
    assert.deepEqual(A.formatAxisTicks([11.5, 12, 12.5], 'US'), ['$11.50', '$12.00', '$12.50'])
  })

  test('달러 정수 간격은 formatAxisPrice 그대로', () => {
    assert.deepEqual(A.formatAxisTicks([100, 120, 140], 'US'), ['$100', '$120', '$140'])
  })

  test('지수는 기호 없이, 간격에 맞는 소수 자리', () => {
    assert.deepEqual(A.formatAxisTicks([4800, 4850, 4900], 'INDEX'), ['4,800', '4,850', '4,900'])
    assert.deepEqual(A.formatAxisTicks([4.2, 4.25, 4.3], 'INDEX'), ['4.20', '4.25', '4.30'])
    for (const l of A.formatAxisTicks([2500, 3000], 'INDEX')) assert.doesNotMatch(l, /[₩$]/)
  })

  test('axisTickFormatter 는 축 전체 판정을 값 하나씩 돌려준다 (recharts)', () => {
    const ticks = [800_000, 1_200_000]
    const f = A.axisTickFormatter(ticks, 'KR')
    assert.equal(f(800_000), '₩800,000')
    assert.equal(f(1_200_000), '₩1,200,000')
  })
})

describe('priceUnitOf · formatUnitPrice — 통화는 티커가 정하고 지수는 통화가 아니다', () => {
  test('단위', () => {
    assert.equal(A.priceUnitOf('^KS11'), 'INDEX')
    assert.equal(A.priceUnitOf('^GSPC'), 'INDEX')
    assert.equal(A.priceUnitOf('005930.KS'), 'KR')
    assert.equal(A.priceUnitOf('247540.KQ'), 'KR')
    assert.equal(A.priceUnitOf('AAPL'), 'US')
  })
  test('표기', () => {
    assert.equal(A.formatUnitPrice(4870.123, 'INDEX'), '4,870.12')
    assert.equal(A.formatUnitPrice(183100, 'KR'), '₩183,100')
    assert.equal(A.formatUnitPrice(231.456, 'US'), '$231.46')
    assert.equal(A.formatUnitPrice(null, 'US'), '—')
    assert.equal(A.formatUnitPrice(Number.NaN, 'INDEX'), '—')
  })
})

describe('priceDomain · roundTicks — 가격축은 데이터 범위', () => {
  test('0 에서 시작하지 않는다 (페어 차트)', () => {
    const [lo, hi] = A.priceDomain([180, 190, 260])
    assert.ok(lo > 150 && lo < 180, `lo=${lo}`)
    assert.ok(hi > 260 && hi < 280, `hi=${hi}`)
  })
  test('양수 가격이면 0 밑으로 내려가지 않는다', () => {
    const [lo] = A.priceDomain([0.01, 5], 0.5)
    assert.ok(lo >= 0)
  })
  test('음수가 있으면 바깥쪽으로 여유', () => {
    const [lo, hi] = A.priceDomain([-3, 5])
    assert.ok(lo < -3 && hi > 5)
  })
  test('값이 없으면 undefined — 빈 축을 지어내지 않는다', () => {
    assert.equal(A.priceDomain([]), undefined)
    assert.equal(A.priceDomain([null, undefined, Number.NaN]), undefined)
  })
  test('평평한 시리즈도 높이가 있다', () => {
    const [lo, hi] = A.priceDomain([100, 100])
    assert.ok(hi > lo)
  })
  test('눈금은 둥근 값, 도메인 안', () => {
    const d = A.priceDomain([11.98, 207])
    const t = A.roundTicks(d)
    assert.ok(t.length >= 2 && t.length <= 6)
    for (const v of t) assert.ok(v >= d[0] && v <= d[1])
    assert.deepEqual(t, [50, 100, 150, 200])
  })
})

describe('positiveBottomMargin — 축 바닥이 0 밑으로 가지 않는다', () => {
  // 자동 맞춤: 데이터는 높이 (1-top-bottom) 에 펴지고 아래에 bottom 만큼 빈칸.
  const floor = (min, max, top, bottom) => min - bottom * (max - min) / (1 - top - bottom)

  test('PLTR 3년 ($11.98 → $207): 기본 10% 면 바닥이 음수, 고친 값이면 0 이상', () => {
    assert.ok(floor(11.98, 207, 0.1, 0.1) < 0, '기본 여백은 음수 축을 만든다 (재현)')
    const b = A.positiveBottomMargin(11.98, 207, 0.1, 0.1)
    assert.ok(b > 0 && b < 0.1)
    assert.ok(floor(11.98, 207, 0.1, b) >= -1e-9)
  })
  test('범위가 좁으면 원하는 여백 그대로', () => {
    assert.equal(A.positiveBottomMargin(150, 207, 0.1, 0.1), 0.1)
  })
  test('음수 값이 실제로 있으면 건드리지 않는다', () => {
    assert.equal(A.positiveBottomMargin(-5, 10, 0.1, 0.1), 0.1)
  })
  test('어느 확대 구간에서도 성립 (구간의 최소/최대 비율은 전체보다 작지 않다)', () => {
    const b = A.positiveBottomMargin(11.98, 207, 0.1, 0.1)
    for (const [mn, mx] of [[11.98, 40], [30, 207], [100, 150]]) {
      assert.ok(floor(mn, mx, 0.1, b) >= -1e-9, `${mn}~${mx}`)
    }
  })
})

describe('seriesExtent', () => {
  test('숫자 칸만, 없으면 null', () => {
    const rows = [{ low: 10, high: 12, ma: null }, { low: 9, high: 15, ma: 11 }]
    assert.deepEqual(A.seriesExtent(rows, ['low', 'high', 'ma']), { min: 9, max: 15 })
    assert.equal(A.seriesExtent([{ low: null }], ['low']), null)
  })
})

// 휴대폰 가격축 (2026-12 운영자 요청) — 오른쪽 축 글자가 화면 폭의 25%(360px 에서 86px)를 먹었다.
// 원화 10만 이상은 축 전체를 '만' 으로, 이웃 눈금이 겹치지 않을 만큼만 소수 자리.
describe('formatCompactTicks / formatCompactPrice — 휴대폰 축', () => {
  test('SK하이닉스 축 (75만~325만): 한 벌이 전부 만 단위', () => {
    assert.deepEqual(A.formatCompactTicks([750_000, 1_000_000, 2_500_000, 3_250_000], 'KR'),
      ['₩75만', '₩100만', '₩250만', '₩325만'])
  })
  test('만으로 줄여 겹치면 소수 자리를 늘린다 (같은 글자 두 번 금지)', () => {
    const l = A.formatCompactTicks([1_105_000, 1_110_000, 1_115_000], 'KR')
    assert.deepEqual(l, ['₩110.5만', '₩111.0만', '₩111.5만'])
    assert.equal(new Set(l).size, l.length)
  })
  test('10만 미만 원화 축과 달러·지수는 formatAxisTicks 그대로', () => {
    assert.deepEqual(A.formatCompactTicks([60_000, 70_000, 80_000], 'KR'), A.formatAxisTicks([60_000, 70_000, 80_000], 'KR'))
    assert.deepEqual(A.formatCompactTicks([100, 120, 140], 'US'), ['$100', '$120', '$140'])
    assert.deepEqual(A.formatCompactTicks([4800, 4850], 'INDEX'), ['4,800', '4,850'])
  })
  test('값 하나: 원화 10만 이상은 만, 그 밖은 정확한 값', () => {
    assert.equal(A.formatCompactPrice(1_237_000, 'KR'), '₩124만')      // 100만 이상은 정수 만
    assert.equal(A.formatCompactPrice(603_000, 'KR'), '₩60.3만')       // 10만~100만은 소수 한 자리
    assert.equal(A.formatCompactPrice(600_000, 'KR'), '₩60만')
    assert.equal(A.formatCompactPrice(71_900, 'KR'), '₩71,900')
    assert.equal(A.formatCompactPrice(413.73, 'US'), '$413.73')
    assert.equal(A.formatCompactPrice(null, 'KR'), '—')
    assert.equal(A.formatCompactPrice(-1_500_000, 'KR'), '-₩150만')
  })
})
