/**
 * 리포트 표 → 휴대폰 카드 — `lib/tableCards.ts` (모바일 감사 LM-2·LM-3).
 *
 * 390px 에서 7열 관심 종목 표가 659px 로 칸 안에서 밀렸고, 첫 열은 31px 로 눌려
 * '매출총이익' 이 세로로 쌓였다. md 미만에서 3열 이상 표는 행마다 카드로 그린다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { CARD_MIN_COLUMNS, tableAsCards, tableCardRows } from '../../src/lib/tableCards.ts'

const blank = (v) => String(v).trim() === ''

test('3열 이상만 카드 — 2열 표는 이미 항목:값 모양이라 표로 둔다', () => {
  assert.equal(CARD_MIN_COLUMNS, 3)
  assert.equal(tableAsCards(2), false)
  assert.equal(tableAsCards(3), true)
  assert.equal(tableAsCards(4), true)
  assert.equal(tableAsCards(7), true)
  assert.equal(tableAsCards(Number.NaN), false)
})

test('첫 칸이 제목, 나머지는 머리글:값 줄', () => {
  const cards = tableCardRows(
    ['종목', '현재가', '시총', '투자 이유'],
    [['삼성전자', '₩71,900', '₩429.20조', '메모리 업황 회복']],
    blank,
  )
  assert.deepEqual(cards, [{
    title: '삼성전자',
    fields: [
      { label: '현재가', value: '₩71,900' },
      { label: '시총', value: '₩429.20조' },
      { label: '투자 이유', value: '메모리 업황 회복' },
    ],
  }])
})

test('빈 칸·모자란 칸은 null — 화면이 — 를 그린다 (지우지 않는다, §2.3)', () => {
  const [card] = tableCardRows(['항목', '2023', '2024', '2025E'], [['매출총이익', ' ', '₩66.19조']], blank)
  assert.equal(card.title, '매출총이익')
  assert.deepEqual(card.fields.map(f => f.label), ['2023', '2024', '2025E'])
  assert.deepEqual(card.fields.map(f => f.value), [null, '₩66.19조', null])
})

test('제목 칸이 비면 null, 머리글보다 긴 행의 남는 칸도 버리지 않는다', () => {
  const [card] = tableCardRows(['a', 'b', 'c', 'd'], [['', '1', '2', '3', '4']], blank)
  assert.equal(card.title, null)
  assert.deepEqual(card.fields, [
    { label: 'b', value: '1' }, { label: 'c', value: '2' },
    { label: 'd', value: '3' }, { label: '', value: '4' },
  ])
})

test('머리글의 줄바꿈·여러 칸 공백은 한 칸으로', () => {
  const [card] = tableCardRows(['종목', ' 목표가\n (Bull) ', 'x', 'y'], [['A', '1', '2', '3']], blank)
  assert.equal(card.fields[0].label, '목표가 (Bull)')
})

test('값은 모양을 모른다 — 객체(React 노드)도 그대로 옮긴다', () => {
  const strong = { type: 'strong', text: '₩5,334.48억' }
  const [card] = tableCardRows(['a', 'b', 'c', 'd'], [['x', strong, 'y', 'z']], v => v === '')
  assert.equal(card.fields[0].value, strong)
})
