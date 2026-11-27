/**
 * 보유 표·거래 내역 표기 — `lib/portfolioView.ts`
 * (ISSUES P-2 정정 거래 · P-6 등록 충돌 · P-7 시세 없음 · P-16 기록에서 지우기 · P-17 정렬·유형).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let V
before(async () => {
  resolveExtensionlessTs()
  V = await import('../../src/lib/portfolioView.ts')
})

describe('거래 유형 한글 (P-17)', () => {
  test('코드 → 이름', () => {
    assert.equal(V.tradeTypeLabel('ADD'), '매수')
    assert.equal(V.tradeTypeLabel('SOLD'), '매도')
    assert.equal(V.tradeTypeLabel('DEPOSIT'), '입금')
    assert.equal(V.tradeTypeLabel('WITHDRAW'), '출금')
    assert.equal(V.tradeTypeLabel('ADJUST'), '정정')
    assert.equal(V.tradeTypeLabel('UPDATE'), '수량 정정')
    // 모르는 코드는 지어내지 않는다
    assert.equal(V.tradeTypeLabel('FOO'), 'FOO')
  })
  test('정정은 손익 색(초록·빨강)이 아니다', () => {
    assert.notEqual(V.tradeTypeColor('ADJUST'), '#10b981')
    assert.notEqual(V.tradeTypeColor('ADJUST'), '#ef4444')
    assert.notEqual(V.tradeTypeColor('DEPOSIT'), V.tradeTypeColor('SOLD'))
  })
})

describe('정정 거래 요약 (P-2)', () => {
  test('수량·원가 변화, 부호는 통화기호 앞', () => {
    assert.equal(V.adjustSummary({ q: 3, price: 540 }, 'US'), '수량 +3 · 원가 +$540.00')
    assert.equal(V.adjustSummary({ q: -19, price: -3416.06 }, 'US'), '수량 -19 · 원가 -$3,416.06')
    assert.equal(V.adjustSummary({ q: 2, price: 143800 }, 'KR'), '수량 +2 · 원가 +₩143,800')
  })
  test('0 인 쪽은 뺀다', () => {
    assert.equal(V.adjustSummary({ q: 0, price: 100 }, 'US'), '원가 +$100.00')
    assert.equal(V.adjustSummary({ q: 1.5, price: 0 }, 'US'), '수량 +1.5')
    assert.equal(V.adjustSummary({ q: 0, price: 0 }, 'US'), '변동 없음')
  })
  test('수량 표기에 부동소수 찌꺼기가 없다', () => {
    assert.equal(V.fmtQty(0.1 + 0.2), '0.3')
    assert.equal(V.fmtQty(0.123456), '0.123456')
  })
})

describe('시세 없는 보유 (P-7)', () => {
  test("price_source 'cost' 면 수익률·일변동은 null", () => {
    const h = { current_price: 245000, pnl_pct: null, chg_pct: null, price_source: 'cost' }
    assert.equal(V.hasMarketPrice(h), false)
    assert.equal(V.shownPnlPct(h), null)
    assert.equal(V.shownChgPct(h), null)
  })
  test('옛 응답: 현재가 0 · −100% 도 시세 없음으로 읽는다', () => {
    const h = { current_price: 0, pnl_pct: -100, chg_pct: null }
    assert.equal(V.hasMarketPrice(h), false)
    assert.equal(V.shownPnlPct(h), null)
  })
  test('시세가 있으면 그대로', () => {
    const h = { current_price: 231.45, pnl_pct: 12.3, chg_pct: -0.5, price_source: 'live' }
    assert.equal(V.shownPnlPct(h), 12.3)
    assert.equal(V.shownChgPct(h), -0.5)
    assert.equal(V.shownPnlPct({ ...h, price_source: 'last_close' }), 12.3)
  })
})

describe('보유 표 정렬 (P-17)', () => {
  const rows = [
    { ticker: 'AAPL', weight: 0.2, market_value: 2000, current_price: 200, pnl_pct: 10, chg_pct: 1 },
    { ticker: 'ZZZZ', weight: 0.1, market_value: 1000, current_price: 0, pnl_pct: -100, chg_pct: null },
    { ticker: 'MSFT', weight: 0.5, market_value: 5000, current_price: 400, pnl_pct: -5, chg_pct: -2 },
    { ticker: 'NVDA', weight: null, market_value: 3000, current_price: 150, pnl_pct: 30, chg_pct: 0 },
  ]
  const order = (key, dir) => V.sortHoldings(rows, key, dir).map(h => h.ticker)
  test('값 없음은 방향과 무관하게 맨 아래', () => {
    assert.deepEqual(order('weight', 'desc'), ['MSFT', 'AAPL', 'ZZZZ', 'NVDA'])
    assert.deepEqual(order('weight', 'asc'),  ['ZZZZ', 'AAPL', 'MSFT', 'NVDA'])
  })
  test('수익률은 보이는 값으로 — 시세 없는 −100% 가 꼴찌가 아니라 맨 아래', () => {
    assert.deepEqual(order('pnl_pct', 'asc'),  ['MSFT', 'AAPL', 'NVDA', 'ZZZZ'])
    assert.deepEqual(order('pnl_pct', 'desc'), ['NVDA', 'AAPL', 'MSFT', 'ZZZZ'])
  })
  test('평가액·일변동·이름', () => {
    assert.deepEqual(order('market_value', 'desc'), ['MSFT', 'NVDA', 'AAPL', 'ZZZZ'])
    assert.deepEqual(order('chg_pct', 'desc'), ['AAPL', 'NVDA', 'MSFT', 'ZZZZ'])
    assert.deepEqual(order('ticker', 'asc'), ['AAPL', 'MSFT', 'NVDA', 'ZZZZ'])
    const names = { AAPL: '애플', MSFT: '마이크로소프트', NVDA: '엔비디아', ZZZZ: '가나다' }
    assert.deepEqual(V.sortHoldings(rows, 'ticker', 'asc', h => names[h.ticker]).map(h => h.ticker),
                     ['ZZZZ', 'MSFT', 'AAPL', 'NVDA'])
  })
  test('원본 배열을 바꾸지 않는다', () => {
    V.sortHoldings(rows, 'weight', 'desc')
    assert.equal(rows[0].ticker, 'AAPL')
  })
})

describe("'기록에서 지우기' 확인 문구 (P-16)", () => {
  test('돌려받는 현금 · 사라지는 실현손익 · 거래 건수 · 매도 안내', () => {
    const m = V.deletePreviewMessage(
      { ticker: 'SPY', cash_restored: 3480, realized_pnl_removed: 653.33, trades_removed: 3 }, 'US')
    assert.match(m, /현금으로 돌려받는 금액 \$3,480\.00/)
    assert.match(m, /함께 사라지는 실현손익 \+\$653\.33/)
    assert.match(m, /지워지는 거래 3건/)
    assert.match(m, /매도/)
  })
  test('실현손익 계산 불가는 — , 음수 현금은 "빠지는 금액"', () => {
    const m = V.deletePreviewMessage(
      { ticker: '005930.KS', cash_restored: -200000, realized_pnl_removed: null, trades_removed: 2 }, 'KR')
    assert.match(m, /현금에서 빠지는 금액 ₩200,000/)
    assert.match(m, /실현손익 — \(계산 불가\)/)
  })
  test('미리보기를 못 받았으면 그 사실을 말한다', () => {
    assert.match(V.deletePreviewMessage(null, 'US', true), /미리 계산하지 못했습니다/)
  })
})

describe('등록 409 충돌 (P-6)', () => {
  const err = (data, status = 409) => ({ response: { status, data } })
  test('code 를 두 모양 모두에서 읽는다', () => {
    assert.equal(V.setupConflictCode(err({ detail: '옛 거래가 있습니다', code: 'history_exists' })), 'history_exists')
    assert.equal(V.setupConflictCode(err({ detail: { detail: '옛 거래가 있습니다', code: 'history_exists' } })), 'history_exists')
    assert.equal(V.conflictDetail(err({ detail: { detail: '옛 거래가 있습니다', code: 'history_exists' } })), '옛 거래가 있습니다')
  })
  test('코드 없는 409 (이미 등록됨) 와 다른 상태는 null', () => {
    assert.equal(V.setupConflictCode(err({ detail: '이미 등록된 포트폴리오가 있습니다.' })), null)
    assert.equal(V.setupConflictCode(err({ detail: 'x', code: 'history_exists' }, 400)), null)
    assert.equal(V.setupConflictCode(new Error('network')), null)
  })
})

test('통화는 티커가 정한다 — 현금은 포트폴리오 시장', () => {
  assert.equal(V.moneyMarketOf('005930.KS', 'US'), 'KR')
  assert.equal(V.moneyMarketOf('AAPL', 'KR'), 'US')
  assert.equal(V.moneyMarketOf('CASH', 'KR'), 'KR')
})
