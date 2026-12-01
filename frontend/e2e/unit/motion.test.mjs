/**
 * 등장 동작의 순수 계산 (src/lib/motion.ts).
 *
 * 숫자 올라가기의 계약은 하나다: **끝 프레임은 화면이 원래 그리던 글자와 바이트 단위로 같다.**
 * 그래서 포맷터 전사본이 아니라 진짜 lib/market.ts 포맷터의 출력으로 잰다 (CLAUDE.md §2.4).
 * 중간 프레임은 NaN·undefined 를 그리지 않고 원래 글자의 모양(소수 자릿수·쉼표·앞뒤 글자)을 지킨다.
 */
import assert from 'node:assert/strict'
import test, { before } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let motion
let market

before(async () => {
  resolveExtensionlessTs()
  motion = await import('../../src/lib/motion.ts')
  market = await import('../../src/lib/market.ts')
})

function samples() {
  const { formatPrice, formatCompact, formatMoney } = market
  return [
    formatPrice(25772.15, 'US'),
    formatPrice(71900, 'KR'),
    formatCompact(4.2e12, 'US'),
    formatCompact(4.2e12, 'KR'),
    formatCompact(3.4e8, 'KR'),
    formatMoney(-217.38, 'US'),
    formatMoney(1234567, 'KR'),
    '+32.33%', '-0.18%', '−5.57%', '0.80', '19.28', '71', '1.2% / 3.4%', '+$217.38',
  ]
}

test('진행도 1 이상이면 입력 글자를 그대로 돌려준다 (끝 프레임 = 원래 글자)', () => {
  for (const s of samples()) {
    assert.equal(motion.tweenNumericText(s, 1), s)
    assert.equal(motion.tweenNumericText(s, 1.7), s)
  }
})

test('숫자 없는 글자(—, …)는 진행도와 무관하게 그대로 — 모름을 0 으로 그리지 않는다', () => {
  for (const s of ['—', '…', '계산 중', '']) {
    for (const p of [0, 0.3, 0.99]) assert.equal(motion.tweenNumericText(s, p), s)
    assert.equal(motion.hasCountableNumber(s), false)
  }
  assert.equal(motion.hasCountableNumber(null), false)
  assert.equal(motion.hasCountableNumber(undefined), false)
})

test('중간 프레임은 원래 글자의 모양을 지킨다 (자릿수·쉼표·앞뒤 글자)', () => {
  for (const s of samples()) {
    for (const p of [0, 0.01, 0.25, 0.5, 0.9, 0.999]) {
      const mid = motion.tweenNumericText(s, p)
      assert.ok(!/NaN|undefined|Infinity/.test(mid), `${s} @${p} → ${mid}`)
      // 숫자 아닌 글자 뼈대가 같다
      const skel = x => x.replace(/[\d,.]/g, '')
      assert.equal(skel(mid), skel(s), `${s} @${p} → ${mid}`)
      // 소수 자릿수가 같다
      const decs = x => (x.replace(/,/g, '').match(/\d+(?:\.\d+)?/g) ?? []).map(t => (t.split('.')[1] ?? '').length)
      assert.deepEqual(decs(mid), decs(s), `${s} @${p} → ${mid}`)
    }
  }
})

test('0 에서 출발해 목표로 단조 증가한다', () => {
  assert.equal(motion.tweenNumericText('$25,772.15', 0), '$0.00')
  assert.equal(motion.tweenNumericText('$25,772.15', 0.5), '$12,886.08')
  assert.equal(motion.tweenNumericText('₩4.20조', 0.5), '₩2.10조')
  assert.equal(motion.tweenNumericText('-5.57%', 0), '-0.00%')
  let prev = -1
  for (let i = 0; i <= 20; i++) {
    const v = Number(motion.tweenNumericText('1,234,567', i / 20).replace(/,/g, ''))
    assert.ok(v >= prev, `${v} < ${prev}`)
    prev = v
  }
})

test('from 을 주면 이전 값에서 출발한다 (토큰 수가 같을 때만)', () => {
  assert.equal(motion.tweenNumericText('20.0%', 0, '10.0%'), '10.0%')
  assert.equal(motion.tweenNumericText('20.0%', 0.5, '10.0%'), '15.0%')
  assert.equal(motion.tweenNumericText('1.0 / 2.0', 0, '5.0%'), '0.0 / 0.0')
})

test('감속 곡선은 0..1 을 0..1 로, 범위 밖은 잘라 낸다', () => {
  assert.equal(motion.easeOutCubic(0), 0)
  assert.equal(motion.easeOutCubic(1), 1)
  assert.equal(motion.easeOutCubic(-1), 0)
  assert.equal(motion.easeOutCubic(2), 1)
  assert.equal(motion.easeOutCubic(Number.NaN), 0)
  assert.ok(motion.easeOutCubic(0.5) > 0.5)
})

test('묶음 지연은 상한이 있다', () => {
  assert.equal(motion.staggerDelay(0), 0)
  assert.equal(motion.staggerDelay(2, 60, 360), 120)
  assert.equal(motion.staggerDelay(50, 60, 360), 360)
  assert.equal(motion.staggerDelay(-3), 0)
})

test('움직임 줄이기: matchMedia 결과를 따르고, 없거나 던지면 줄이지 않음', () => {
  assert.equal(motion.prefersReducedMotion(() => ({ matches: true })), true)
  assert.equal(motion.prefersReducedMotion(() => ({ matches: false })), false)
  assert.equal(motion.prefersReducedMotion(null), false)
  assert.equal(motion.prefersReducedMotion(() => { throw new Error('x') }), false)
  // node 에는 window 가 없다 — 기본값은 '줄이지 않음'
  assert.equal(motion.prefersReducedMotion(), false)
})
