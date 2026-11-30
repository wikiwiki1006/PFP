/**
 * 종목 상세 52주 고저 줄의 이름 — `lib/tickerDetailLabels.ts` `s52wLabels`.
 *
 * 서버는 52주 고저를 체결가 일봉의 고가·저가로 잰다 (캔들과 같은 값). 그 봉을 못 받아
 * 배당 반영 종가로 잰 응답(`s52w_basis: 'adjusted_close'`)이면 이름에 '(종가)' 를 붙이고
 * 툴팁에 이유를 적는다 — 캔들 최고가와 다른 숫자가 설명 없이 나가지 않게
 * (삼성전자 355,930 vs 캔들 고가 362,500).
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { s52wLabels } from '../../src/lib/tickerDetailLabels.ts'

test('traded high/low keeps the plain labels', () => {
  assert.deepEqual(s52wLabels('traded_high_low'), { high: '52W 고가', low: '52W 저가', title: null })
})

test('old responses without a basis keep the plain labels', () => {
  assert.equal(s52wLabels(undefined).high, '52W 고가')
  assert.equal(s52wLabels(null).title, null)
})

test('adjusted-close fallback says so in the label and the tooltip', () => {
  const l = s52wLabels('adjusted_close')
  assert.equal(l.high, '52W 고가(종가)')
  assert.equal(l.low, '52W 저가(종가)')
  assert.match(l.title, /배당 반영 종가/)
})
