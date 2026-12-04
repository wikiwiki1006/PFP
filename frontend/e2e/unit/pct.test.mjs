/**
 * 퍼센트 포맷터 — `lib/pct.ts` (점검 2026-12-04).
 *
 * 반올림해서 0 이 되는 값은 부호 없는 '0.0%' · 무채색이다. 예전에는 한국 금융 섹터(−0.03)가 소수 1자리로
 * '-0.0%' 빨강, 미국 섹터(+0.02)가 '+0.0%' 초록으로 보였다. 값이 없으면 '—' (0 으로 위장하지 않는다).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P, C
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/pct.ts')
  C = await import('../../src/lib/portfolioCharts.ts')
})

describe('signedPct — 보이는 숫자로 부호', () => {
  test('반올림해 0 이면 부호 없는 0 (소수 1자리 — 섹터 변동율)', () => {
    assert.equal(P.signedPct(-0.03, 1), '0.0%')
    assert.equal(P.signedPct(0.02, 1), '0.0%')
    assert.equal(P.signedPct(-0.0, 1), '0.0%')
    assert.equal(P.signedPct(0, 1), '0.0%')
    assert.equal(P.signedPct(-0.004, 2), '0.00%')
  })
  test('0 이 아닌 값은 그대로 부호', () => {
    assert.equal(P.signedPct(-0.06, 1), '-0.1%')
    assert.equal(P.signedPct(0.06, 1), '+0.1%')
    assert.equal(P.signedPct(1.234), '+1.23%')
    assert.equal(P.signedPct(-12.5, 1), '-12.5%')
  })
  test('값이 없으면 —', () => {
    assert.equal(P.signedPct(null), '—')
    assert.equal(P.signedPct(undefined, 1), '—')
    assert.equal(P.signedPct(NaN), '—')
    assert.equal(P.signedPct(Infinity), '—')
  })
  test('sign:false 는 + 를 빼고 - 는 남긴다 · suffix', () => {
    assert.equal(P.signedPct(18.04, 1, { sign: false }), '18.0%')
    assert.equal(P.signedPct(-0.01, 1, { sign: false }), '0.0%')
    assert.equal(P.signedPct(-1.5, 1, { sign: false }), '-1.5%')
    assert.equal(P.signedPct(-0.004, 2, { suffix: '%p' }), '0.00%p')
    assert.equal(P.signedPct(0.123, 2, { suffix: '%p' }), '+0.12%p')
  })
  test('반올림은 toFixed 와 같다 (화면 글자 그대로)', () => {
    for (const v of [0.05, -0.05, 0.049, -0.051, 1.005, -2.675]) {
      const t = v.toFixed(1)
      const want = Number(t) === 0 ? '0.0%' : `${Number(t) > 0 ? '+' : ''}${t}%`
      assert.equal(P.signedPct(v, 1), want, String(v))
    }
  })
})

describe('pctTone — 색은 보이는 값으로', () => {
  test('반올림해 0 이면 flat, 없으면 na', () => {
    assert.equal(P.pctTone(-0.03, 1), 'flat')
    assert.equal(P.pctTone(0.02, 1), 'flat')
    assert.equal(P.pctTone(-0.03, 2), 'down')
    assert.equal(P.pctTone(0.06, 1), 'up')
    assert.equal(P.pctTone(-0.06, 1), 'down')
    assert.equal(P.pctTone(null, 1), 'na')
    assert.equal(P.pctTone(NaN), 'na')
  })
  test('그래프 툴팁·막대의 pctText·toneOf 도 같은 규칙', () => {
    assert.equal(C.pctText(-0.004), '0.00%')
    assert.equal(C.toneOf(-0.004, 2), 'flat')
    assert.equal(C.toneOf(-0.004), 'down')   // 자릿수를 주지 않으면 예전 그대로 (금액 등)
  })
})
