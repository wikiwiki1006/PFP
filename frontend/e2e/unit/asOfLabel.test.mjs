/**
 * 기준일 표지 문구 — `components/timing/asOf.ts` (ISSUES R-1·R-5).
 *
 * 2026-11-25: 한국 국면·기술 차트·페어·신호 점수·종목 상세가 아무 표시 없이 11-23 에서
 * 끝났고, 같은 화면의 상단 띠는 11-24 공식 종가였다. 서버가 `behind` 를 주면 화면은
 * "11/23 종가 기준 · 11/24 세션 미반영" 이라고 적는다. behind 가 null 이면 '모름' 이라
 * 최신이라고 말하지 않는다.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import { asOfLabel, headerStaleness, shortDay, statsLagDay } from '../../src/components/timing/asOf.ts'

describe('패널 표지', () => {
  test('뒤처졌으면 빠진 세션까지 적는다', () => {
    const l = asOfLabel({ as_of: '2026-11-23', expected_as_of: '2026-11-24', behind: true })
    assert.equal(l.text, '11/23 종가 기준 · 11/24 세션 미반영')
    assert.equal(l.behind, true)
    assert.match(l.title, /2026-11-24/)
  })
  test('최신이면 기준일만', () => {
    const l = asOfLabel({ as_of: '2026-11-24', expected_as_of: '2026-11-24', behind: false })
    assert.equal(l.text, '11/24 종가 기준')
    assert.equal(l.behind, false)
  })
  test('모르면(null) 최신이라고 말하지 않는다', () => {
    const l = asOfLabel({ as_of: '2026-11-24', expected_as_of: null, behind: null })
    assert.equal(l.text, '11/24 종가 기준')
    assert.equal(l.behind, false)
    assert.doesNotMatch(l.title, /마지막으로 끝난 세션/)
  })
  test('기준일이 없으면 그리지 않는다 (옛 응답 포함)', () => {
    assert.equal(asOfLabel({ as_of: null, behind: null }), null)
    assert.equal(asOfLabel({}), null)
    assert.equal(asOfLabel(undefined), null)
  })
  test('shortDay', () => {
    assert.equal(shortDay('2026-11-23'), '11/23')
    assert.equal(shortDay('2026-11-23T00:00:00'), '11/23')
    assert.equal(shortDay(null), '')
  })
})

describe('종목 상세 헤더', () => {
  test('헤더가 마지막 봉(11-23)이면 그 날짜를 붙인다', () => {
    const s = headerStaleness({ behind: true, expected_date: '2026-11-24',
                                price_as_of: '2026-11-23', stats_as_of: '2026-11-23' })
    assert.equal(s.text, '11/23 종가')
    assert.match(s.title, /2026-11-24/)
  })
  test('헤더가 공식 종가(11-24)면 헤더 표지는 없고 지표만 11/23 기준', () => {
    const br = { behind: true, expected_date: '2026-11-24',
                 price_as_of: '2026-11-24', stats_as_of: '2026-11-23' }
    assert.equal(headerStaleness(br), null)
    assert.equal(statsLagDay(br), '2026-11-23')
  })
  test('최신·모름·옛 응답이면 표지가 없다', () => {
    const fresh = { behind: false, expected_date: '2026-11-24', price_as_of: '2026-11-24', stats_as_of: '2026-11-24' }
    assert.equal(headerStaleness(fresh), null)
    assert.equal(statsLagDay(fresh), null)
    assert.equal(headerStaleness({ behind: null, price_as_of: '2026-11-23' }), null)
    assert.equal(headerStaleness(undefined), null)
    assert.equal(statsLagDay({ ok: true }), null)
  })
})
