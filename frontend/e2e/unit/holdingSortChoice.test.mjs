/**
 * 휴대폰 보유 카드의 정렬 select — `lib/portfolioView.ts`
 * (HOLDING_SORT_CHOICES · sortChoiceValue · sortFromChoice).
 *
 * 표 머리글과 같은 정렬 상태를 쓰므로, 머리글로 만들 수 있는 상태는 전부 select 에
 * 있어야 한다 — 없으면 select 는 '기본 순서' 인데 목록은 정렬된 채로 보인다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let V
before(async () => {
  resolveExtensionlessTs()
  V = await import('../../src/lib/portfolioView.ts')
})

describe('보유 카드 정렬 고르기', () => {
  test('정렬 해제는 빈 값', () => {
    assert.equal(V.sortChoiceValue(null), '')
    assert.equal(V.sortFromChoice(''), null)
  })

  test('머리글로 만들 수 있는 모든 상태가 select 에 있다', () => {
    const values = new Set(V.HOLDING_SORT_CHOICES.map(c => c.value))
    for (const key of ['ticker', 'weight', 'market_value', 'pnl_pct', 'chg_pct']) {
      for (const dir of ['asc', 'desc']) {
        const v = V.sortChoiceValue({ key, dir })
        assert.ok(values.has(v), `select 에 ${v} 가 없다`)
        assert.deepEqual(V.sortFromChoice(v), { key, dir })
      }
    }
  })

  test('select 값은 겹치지 않고 라벨이 비어 있지 않다', () => {
    const values = V.HOLDING_SORT_CHOICES.map(c => c.value)
    assert.equal(new Set(values).size, values.length)
    for (const c of V.HOLDING_SORT_CHOICES) assert.ok(c.label.trim().length > 0)
  })

  test('모르는 값은 정렬 해제 — 지어낸 순서로 늘어놓지 않는다', () => {
    assert.equal(V.sortFromChoice('price:desc'), null)
    assert.equal(V.sortFromChoice('weight:up'), null)
    assert.equal(V.sortFromChoice('weight'), null)
    assert.equal(V.sortFromChoice(undefined), null)
  })
})
