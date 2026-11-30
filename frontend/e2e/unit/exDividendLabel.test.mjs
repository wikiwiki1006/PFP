/**
 * 보유 행 '배당락' 표시 — `lib/portfolioView.ts` 의 exDividendLabel (운영자 결정 2026-11-30).
 * 서버가 그 행 as_of 세션이 배당락일이라고 측정했을 때만(true) 붙는다. 모름(null)·아님(false)은 없다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let V
before(async () => {
  resolveExtensionlessTs()
  V = await import('../../src/lib/portfolioView.ts')
})

const TIP = '배당락일 — 배당을 포함한 등락입니다 (종목 상세의 체결가 등락과 배당만큼 다를 수 있음)'

describe('배당락 표시', () => {
  test('true 일 때만 — null(모름)·false(아님)·필드 없음(옛 응답)은 표시 없음', () => {
    assert.equal(V.exDividendLabel({ ticker: 'AAPL', ex_dividend: null }), null)
    assert.equal(V.exDividendLabel({ ticker: 'AAPL', ex_dividend: false }), null)
    assert.equal(V.exDividendLabel({ ticker: 'AAPL' }), null)
  })

  test('문구 · 날짜 · 금액 통화는 티커가 정한다', () => {
    const us = V.exDividendLabel({ ticker: 'AAPL', as_of: '2026-11-10', ex_dividend: true, ex_dividend_amount: 0.26 })
    assert.equal(us.text, '배당락')
    assert.equal(us.title, `2026-11-10 ${TIP} · 주당 배당 $0.26`)
    // 미국 화면에서 열어도 한국 종목 금액은 원화다 (§2.4)
    const kr = V.exDividendLabel({ ticker: '005930.KS', as_of: '2026-12-29', ex_dividend: true, ex_dividend_amount: 361 })
    assert.equal(kr.title, `2026-12-29 ${TIP} · 주당 배당 ₩361`)
  })

  test('금액을 모르면 금액 없이 — 0 으로 적지 않는다', () => {
    const r = V.exDividendLabel({ ticker: 'AAPL', as_of: '2026-11-10', ex_dividend: true, ex_dividend_amount: null })
    assert.equal(r.title, `2026-11-10 ${TIP}`)
    const z = V.exDividendLabel({ ticker: 'AAPL', ex_dividend: true, ex_dividend_amount: 0 })
    assert.equal(z.title, TIP)
  })
})
