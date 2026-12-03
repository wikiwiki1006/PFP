/**
 * 거래 가격이 그날 종가와 10% 이상 다르면 기록 전에 묻는다 — `lib/priceDeviation.ts` (운영자 요청 2026-12-04).
 *
 * ① 경계(정확히 10%)는 포함한다 — 위·아래 모두. 부동소수로 재면 10% 가 0.0999… 로 떨어지는 값이 있다.
 * ② 종가를 모르면(null · 0 · NaN · 음수) 판정하지 않는다 — 0% 로 위장하지 않는다 (§2.3).
 * ③ 원화는 정수 — 문장의 금액은 ₩ 정수, 달러는 $ 소수 2자리 (lib/market.ts 포맷터, §2.4).
 * ④ 기준 값 이름: 그날 종가 · 휴장일이면 직전 거래일 종가와 그 날짜 · 확정 전 오늘이면 현재가.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let D
before(async () => {
  resolveExtensionlessTs()
  D = await import('../../src/lib/priceDeviation.ts')
})

const us = (close, extra = {}) => ({
  ticker: 'AAPL', date_requested: '2026-11-20', date_used: '2026-11-20', close,
  currency: 'USD', settled: true, source: 'close', ...extra,
})
const kr = (close, extra = {}) => ({
  ticker: '005930.KS', date_requested: '2026-11-20', date_used: '2026-11-20', close,
  currency: 'KRW', settled: true, source: 'close', ...extra,
})

describe('priceDeviation — 경계는 포함', () => {
  test('정확히 10% 높음·낮음은 넘은 것이다', () => {
    assert.deepEqual(D.priceDeviation(110, 100), { pct: 10, exceeds: true })
    assert.deepEqual(D.priceDeviation(90, 100), { pct: -10, exceeds: true })
    assert.deepEqual(D.priceDeviation(242, 220), { pct: 10, exceeds: true })
    assert.deepEqual(D.priceDeviation(198, 220), { pct: -10, exceeds: true })
  })
  test('부동소수로는 0.0999… 가 되는 정확한 10% 도 넘은 것이다', () => {
    // (11.11 − 10.10) / 10.10 = 0.09999999999999998 (실측) — 단순 비교면 확인창이 안 뜬다
    assert.ok(Math.abs(11.11 - 10.10) / 10.10 < 0.1, '전제: 부동소수 비교는 10% 미만으로 잰다')
    assert.equal(D.priceDeviation(11.11, 10.10).exceeds, true)
    assert.equal(D.priceDeviation(9.09, 10.10).exceeds, true)
    assert.equal(D.priceDeviation(0.11, 0.1).exceeds, true)
    assert.equal(D.priceDeviation(0.27, 0.3).exceeds, true)
  })
  test('10% 바로 아래는 넘지 않는다', () => {
    assert.deepEqual(D.priceDeviation(109.99, 100), { pct: 10, exceeds: false })   // 9.99% → 표시 10.0 이지만 안 넘음
    assert.equal(D.priceDeviation(90.01, 100).exceeds, false)
    assert.equal(D.priceDeviation(11.1, 10.10).exceeds, false)
  })
  test('같은 값은 0% · 넘지 않음 (−0 이 아니다)', () => {
    const d = D.priceDeviation(231.45, 231.45)
    assert.equal(d.exceeds, false)
    assert.ok(Object.is(d.pct, 0))
  })
  test('음수 방향 — 입력가가 낮으면 pct 가 음수', () => {
    const d = D.priceDeviation(190, 220)
    assert.equal(d.exceeds, true)
    assert.equal(d.pct, -13.6)
    assert.equal(D.priceDeviation(250, 220).pct, 13.6)
  })
})

describe('priceDeviation — 모르면 판정하지 않는다', () => {
  test('종가 0 · null · undefined · NaN · 음수', () => {
    for (const c of [0, null, undefined, Number.NaN, -5, Infinity]) {
      assert.equal(D.priceDeviation(100, c), null, `close=${c}`)
    }
  })
  test('입력가 0 · null · NaN', () => {
    for (const p of [0, null, undefined, Number.NaN, -1]) {
      assert.equal(D.priceDeviation(p, 100), null, `price=${p}`)
    }
  })
  test('응답이 없거나 종가가 0 이면 확인할 거래가 아니다', () => {
    assert.equal(D.checkTradePrice('BUY', 250, null), null)
    assert.equal(D.checkTradePrice('BUY', 250, us(0)), null)
    assert.equal(D.checkTradePrice('BUY', 250, us(null)), null)
  })
})

describe('원화는 정수', () => {
  test('₩77,000 vs ₩70,000 = 정확히 10%', () => {
    assert.deepEqual(D.priceDeviation(77000, 70000), { pct: 10, exceeds: true })
    assert.deepEqual(D.priceDeviation(63000, 70000), { pct: -10, exceeds: true })
    assert.equal(D.priceDeviation(63001, 70000).exceeds, false)
    assert.equal(D.priceDeviation(76999, 70000).exceeds, false)
  })
  test('큰 원화 금액도 정수 비교가 넘치지 않는다', () => {
    assert.equal(D.priceDeviation(3_300_000, 3_000_000).exceeds, true)
    assert.equal(D.priceDeviation(3_299_999, 3_000_000).exceeds, false)
  })
  test('문장 — 원화는 소수점 없이', () => {
    const w = D.checkTradePrice('BUY', 80000, kr(71900))
    assert.equal(D.priceWarnSentence(w), '입력한 매수가 ₩80,000 은 2026-11-20 종가 ₩71,900 보다 11.3% 높습니다.')
  })
})

describe('확인창 문장', () => {
  test('운영자 예시 — 매수, 그날 종가', () => {
    const w = D.checkTradePrice('BUY', 250, us(220))
    assert.equal(w.pct, 13.6)
    assert.equal(D.priceWarnSentence(w), '입력한 매수가 $250.00 은 2026-11-20 종가 $220.00 보다 13.6% 높습니다.')
    assert.equal(D.priceWarnMessage([w], '이대로 기록할까요?'),
      '입력한 매수가 $250.00 은 2026-11-20 종가 $220.00 보다 13.6% 높습니다.\n이대로 기록할까요?')
  })
  test('매도 · 낮음', () => {
    const w = D.checkTradePrice('SELL', 190, us(220))
    assert.equal(D.priceWarnSentence(w), '입력한 매도가 $190.00 은 2026-11-20 종가 $220.00 보다 13.6% 낮습니다.')
  })
  test('정확히 10% 는 10.0%', () => {
    const w = D.checkTradePrice('BUY', 242, us(220))
    assert.match(D.priceWarnSentence(w), /10\.0% 높습니다/)
  })
  test('휴장일 — 직전 거래일과 그 날짜를 보인다', () => {
    const w = D.checkTradePrice('BUY', 250, us(220, { date_requested: '2026-11-26', date_used: '2026-11-25' }))
    assert.equal(D.priceWarnSentence(w), '입력한 매수가 $250.00 은 직전 거래일 2026-11-25 종가 $220.00 보다 13.6% 높습니다.')
  })
  test('확정 전 오늘 — 현재가', () => {
    const w = D.checkTradePrice('BUY', 250, us(220, { source: 'live', settled: false, session: 'open' }))
    assert.match(D.priceWarnSentence(w), /은 현재가 \$220\.00 보다/)
  })
  test('통화는 화면 시장이 아니라 응답의 통화 — 한국 종목은 원화', () => {
    const w = D.checkTradePrice('BUY', 80000, kr(71900))
    assert.doesNotMatch(D.priceWarnSentence(w), /\$/)
  })
  test('등록 마법사 — 이름이 붙은 한 줄', () => {
    const w = D.checkTradePrice('BUY', 250, us(220), 'AAPL')
    assert.equal(D.priceWarnMessage([w], '이대로 등록할까요?'),
      'AAPL 매수가 $250.00 은 2026-11-20 종가 $220.00 보다 13.6% 높습니다.\n이대로 등록할까요?')
  })
  test('등록 마법사 — 여러 줄은 한 창에 목록으로', () => {
    const a = D.checkTradePrice('BUY', 250, us(220), 'AAPL')
    const b = D.checkTradePrice('BUY', 60000, kr(71900), '삼성전자')
    assert.equal(D.priceWarnMessage([a, b], '이대로 등록할까요?'),
      '매수가가 그날 종가와 10% 이상 다른 종목이 2개 있습니다.\n\n'
      + '· AAPL $250.00 — 2026-11-20 종가 $220.00 보다 13.6% 높음\n'
      + '· 삼성전자 ₩60,000 — 2026-11-20 종가 ₩71,900 보다 16.6% 낮음\n\n'
      + '이대로 등록할까요?')
  })
  test('등록 마법사 — 같은 종목을 다른 날 나눠 산 줄들은 줄마다 묻고, 거래 N건으로 센다', () => {
    const a = D.checkTradePrice('BUY', 250000, kr(196500, { date_requested: '2026-04-07', date_used: '2026-04-07' }), '삼성전자')
    const b = D.checkTradePrice('BUY', 200000, kr(260680, { date_requested: '2026-05-06', date_used: '2026-05-06' }), '삼성전자')
    assert.equal(D.priceWarnMessage([a, b], '이대로 등록할까요?'),
      '매수가가 그날 종가와 10% 이상 다른 거래가 2건 있습니다.\n\n'
      + '· 삼성전자 ₩250,000 — 2026-04-07 종가 ₩196,500 보다 27.2% 높음\n'
      + '· 삼성전자 ₩200,000 — 2026-05-06 종가 ₩260,680 보다 23.3% 낮음\n\n'
      + '이대로 등록할까요?')
  })
  test('넘지 않으면 확인할 거래가 없다', () => {
    assert.equal(D.checkTradePrice('BUY', 230, us(220)), null)
    assert.equal(D.priceWarnMessage([], '이대로 기록할까요?'), '')
  })
})
