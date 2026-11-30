/**
 * 거래 바 현재가 조회 실패 — 후보 고르기('APPLE')는 서버가 '없는 종목'(404)이라고 했을 때뿐이다.
 *
 * 서버는 이제 상장 목록에 **있는** 종목의 시세 실패를 503 으로 답한다 (routers/portfolio
 * get_ticker_price, backend/tests/test_portfolio_misc_contracts ②). 예전 거래 바는 실패 이유와
 * 무관하게 검색 후보가 있으면 칸을 비우고 "정확히 같은 종목이 없습니다" 라고 했다 — AAPL 의
 * 시세가 잠깐 안 와도 AAPL 이 사라졌다.
 */
import assert from 'node:assert/strict'
import test, { before } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/portfolioInput.ts')
})

const CANDS = [{ ticker: 'AAPL', name: 'Apple Inc.' }, { ticker: 'APLE', name: 'Apple Hospitality' }]
const NO_QUOTE = 'AAPL 시세를 지금 받아오지 못했습니다 — 잠시 뒤 다시 시도해 주세요'

test('503 (listed, no quote) keeps the ticker and offers no choices even with candidates', () => {
  const r = P.priceLookupOutcome('AAPL', 503, NO_QUOTE, 'AAPL', CANDS)
  assert.equal(r.keepTicker, true)
  assert.equal(r.choices, null)
  assert.equal(r.message, NO_QUOTE)
})

test('a network error also keeps the ticker', () => {
  const r = P.priceLookupOutcome('AAPL', undefined, null, 'AAPL', CANDS)
  assert.equal(r.keepTicker, true)
  assert.equal(r.choices, null)
})

test('404 with candidates lets the user choose (the APPLE case)', () => {
  const r = P.priceLookupOutcome('APPLE', 404, "'APPLE' 종목을 찾을 수 없습니다", 'APPLE', CANDS)
  assert.equal(r.keepTicker, false)
  assert.deepEqual(r.choices, CANDS)
  assert.match(r.message, /정확히 같은 종목이 없습니다/)
})

test('404 without a typed value (picked from the list) uses the server reason', () => {
  const r = P.priceLookupOutcome('ZZZZ', 404, null)
  assert.equal(r.keepTicker, false)
  assert.equal(r.choices, null)
  assert.match(r.message, /ZZZZ/)
})
