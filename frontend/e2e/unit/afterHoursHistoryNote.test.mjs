/**
 * 종목 수익률 그래프 머리말 — `lib/portfolioView.ts` 의 historyNoteText · afterHoursLabel (2026-11 검토).
 *
 *  · '시간외 가격' 은 서버가 그 점에 시간외 **체결**이 들어갔다고 할 때('pre'·'post')만이다.
 *    정규장 종가('closed')·정규장('regular')에는 없다 — 예전 화면은 시계만 보고 붙였다.
 *  · 곡선이 첫 거래보다 늦게 시작하는 이유가 둘이다 — 보관 범위 · 그 앞 일봉 없음.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let V
before(async () => {
  resolveExtensionlessTs()
  V = await import('../../src/lib/portfolioView.ts')
})

describe('시간외 가격 표시 (O-3)', () => {
  test('pre·post 에만', () => {
    assert.equal(V.afterHoursLabel('post').text, '시간외 가격')
    assert.match(V.afterHoursLabel('post').title, /장 마감 뒤/)
    assert.match(V.afterHoursLabel('pre').title, /장 시작 전/)
    for (const s of ['closed', 'regular', null, undefined, '']) assert.equal(V.afterHoursLabel(s), null)
  })
})

describe('곡선 시작 안내 (O-1)', () => {
  test('안 잘렸으면 없다', () => {
    assert.equal(V.historyNoteText(null), null)
    assert.equal(V.historyNoteText({ history_truncated: false, history_start: null }), null)
    assert.equal(V.historyNoteText({ history_truncated: true, history_start: null }), null)
  })
  test('보관 범위 — 옛 응답(이유 없음)도 같은 문장', () => {
    const want = '종목 수익률 그래프는 최근 5년(2021-11-29~)만 그립니다 — 일봉은 최근 5년만 보관합니다'
    assert.equal(V.historyNoteText({ history_truncated: true, history_start: '2021-11-29',
                                     history_reason: 'retention', history_years: 5 }), want)
    assert.equal(V.historyNoteText({ history_truncated: true, history_start: '2021-11-29' }), want)
  })
  test('그 앞 일봉 없음 — 보관 범위 탓이라고 말하지 않는다', () => {
    const s = V.historyNoteText({ history_truncated: true, history_start: '2024-03-04',
                                  history_reason: 'no_prices', history_years: 5 })
    assert.equal(s, '종목 수익률 그래프는 2024-03-04부터 그립니다 — 첫 거래일부터 그날 전까지의 일봉이 없습니다')
    assert.doesNotMatch(s, /보관/)
  })
})
