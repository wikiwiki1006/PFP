/**
 * 종목 상세 창의 휴대폰 글자 크기·차트 높이 — `lib/tickerDetailLabels.ts`.
 *
 * 모바일 점검(td-1·td-2): 휴대폰에서 본문이 9–11px 였고, 차트가 460px 고정이라 창을 열면
 * 정보 칸이 하나도 안 보였다. 휴대폰은 본문 12px 이상, 넓은 화면은 예전 크기 그대로여야 한다.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import { detailTypeScale, mobileChartHeight } from '../../src/lib/tickerDetailLabels.ts'

describe('detailTypeScale', () => {
  test('휴대폰 본문은 전부 12px 이상', () => {
    const m = detailTypeScale(true)
    for (const k of ['row', 'heading', 'note', 'fine']) {
      assert.ok(m[k] >= 12, `${k} = ${m[k]}`)
    }
    // 축 눈금은 본문이 아니지만 8px 로는 '-7.4%' 의 부호가 안 보였다
    assert.ok(m.varTick >= 10)
  })
  test('넓은 화면은 예전 크기 그대로', () => {
    assert.deepEqual(detailTypeScale(false), { row: 11, heading: 10, note: 10, fine: 9, varTick: 8 })
  })
  test('휴대폰은 같은 칸에서 넓은 화면보다 작아지지 않는다', () => {
    const m = detailTypeScale(true), d = detailTypeScale(false)
    for (const k of Object.keys(d)) assert.ok(m[k] >= d[k], k)
  })
})

describe('mobileChartHeight', () => {
  const parse = (s) => {
    const m = /^clamp\((\d+)px, (\d+)dvh, (\d+)px\)$/.exec(s)
    assert.ok(m, s)
    return { min: +m[1], vh: +m[2], max: +m[3] }
  }
  for (const widget of [true, false]) {
    test(`widget=${widget}: 화면 높이에 비례하되 한계가 있다`, () => {
      const h = parse(mobileChartHeight(widget))
      assert.ok(h.min >= 300 && h.min < h.max)
      // 창을 열었을 때 차트 아래에 정보가 보이려면 화면의 2/3 를 넘지 않는다
      assert.ok(h.vh <= 66)
      // 예전 고정 높이(460px)보다 커지지 않는다
      assert.ok(h.max <= 460)
    })
  }
  test('TradingView 위젯은 자체 막대가 있어 같거나 더 크다', () => {
    const w = parse(mobileChartHeight(true)), l = parse(mobileChartHeight(false))
    assert.ok(w.min >= l.min && w.max >= l.max)
  })
})
