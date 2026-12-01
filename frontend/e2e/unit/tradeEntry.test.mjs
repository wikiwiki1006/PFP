/**
 * 단계식 거래 입력과 그날 종가 자동 채움 — `lib/tradeEntry.ts` (2026-12-02 운영자 요청).
 *
 * ① 한 번에 한 칸: 종목 → 거래일 → 단가 → 수량. 끝난 단계(유효 + 넘김)는 요약 줄로 남고,
 *    앞 단계가 무효가 되면(종목 404 등) 그 단계가 다시 열린다.
 * ② 요약 줄을 눌러 다시 연 단계 뒤의 끝난 단계는 요약으로 남는다 (값을 잃지 않는다).
 * ③ 종가 안내: '11/28 종가' · '11/28 종가 (직전 거래일)' · '현재가 (장중)'. 사용자가 고쳤으면 참고값을 금액으로.
 * ④ 실패·0·NaN 은 값이 아니다 — 칸에 넣지 않는다 (§2.3).
 * ⑤ 자동 채움 열쇠는 완전한 날짜만 — 날짜 칸을 키보드로 칠 때의 중간값('0002-11-25')·미래는 묻지 않는다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let T
before(async () => {
  resolveExtensionlessTs()
  T = await import('../../src/lib/tradeEntry.ts')
})

const allValid = { ticker: true, date: true, price: true, qty: true }

describe('단계 — 한 번에 한 칸', () => {
  test('처음에는 종목 칸만 열린다', () => {
    const s = { valid: { ...allValid, qty: false }, confirmed: {} }
    assert.equal(T.activeStep(s), 'ticker')
    assert.deepEqual(T.visibleSteps(s), [{ step: 'ticker', mode: 'field' }])
  })
  test('거래일은 기본값(오늘)이 유효해도 넘기기 전에는 끝난 단계가 아니다', () => {
    const s = { valid: allValid, confirmed: { ticker: true } }
    assert.equal(T.activeStep(s), 'date')
    assert.deepEqual(T.visibleSteps(s), [
      { step: 'ticker', mode: 'summary' }, { step: 'date', mode: 'field' },
    ])
  })
  test('셋을 넘기면 수량 칸 — 끝난 단계는 위에 요약으로', () => {
    const s = { valid: allValid, confirmed: { ticker: true, date: true, price: true } }
    assert.equal(T.activeStep(s), 'qty')
    assert.deepEqual(T.visibleSteps(s).map(v => v.mode), ['summary', 'summary', 'summary', 'field'])
    assert.equal(T.allStepsReady(s), true)
  })
  test('종목이 무효가 되면(서버 404 로 비워짐) 종목 칸이 다시 열린다 — 넘긴 기록이 있어도', () => {
    const s = { valid: { ...allValid, ticker: false }, confirmed: { ticker: true, date: true, price: true } }
    assert.equal(T.activeStep(s), 'ticker')
    assert.equal(T.allStepsReady(s), false)
    assert.deepEqual(T.visibleSteps(s), [{ step: 'ticker', mode: 'field' }])
  })
  test('단가가 비워지면(종목·날짜가 바뀜) 단가 칸으로 돌아간다', () => {
    const s = { valid: { ...allValid, price: false }, confirmed: { ticker: true, date: true, price: true } }
    assert.equal(T.activeStep(s), 'price')
  })
  test('요약 줄을 눌러 다시 연 단계 — 뒤의 끝난 단계는 요약으로 남는다', () => {
    const s = { valid: allValid, confirmed: { ticker: true, date: true, price: true }, editing: 'date' }
    assert.equal(T.activeStep(s), 'date')
    assert.deepEqual(T.visibleSteps(s), [
      { step: 'ticker', mode: 'summary' }, { step: 'date', mode: 'field' },
      { step: 'price', mode: 'summary' },
    ])
  })
  test('아직 안 온 단계는 다시 열 수 없다 (앞이 안 끝났으면 첫 미완료 단계)', () => {
    const s = { valid: allValid, confirmed: {}, editing: 'price' }
    assert.equal(T.activeStep(s), 'ticker')
  })
})

describe('거래일 — 물을 수 있는 날짜만', () => {
  test('완전한 날짜·오늘까지', () => {
    assert.equal(T.isAskableDate('2026-11-28', '2026-12-02'), true)
    assert.equal(T.isAskableDate('2026-12-02', '2026-12-02'), true)
    assert.equal(T.isAskableDate('2026-12-03', '2026-12-02'), false, '미래')
    assert.equal(T.isAskableDate('0002-11-25', '2026-12-02'), false, '키보드 입력 중간값')
    assert.equal(T.isAskableDate('2026-02-30', '2026-12-02'), false, '없는 날')
    assert.equal(T.isAskableDate('', '2026-12-02'), false)
  })
  test('열쇠 — 종목과 날짜가 다 있어야', () => {
    assert.equal(T.closeKey(' aapl ', '2026-11-28', '2026-12-02'), 'AAPL|2026-11-28')
    assert.equal(T.closeKey('', '2026-11-28', '2026-12-02'), '')
    assert.equal(T.closeKey('AAPL', '2027-01-01', '2026-12-02'), '')
  })
})

describe('종가 안내 — 무엇으로 채웠는지', () => {
  const base = { ticker: 'AAPL', currency: 'USD', close: 231.45, settled: true, source: 'close' }
  test('그날 종가', () => {
    const r = { ...base, date_requested: '2026-11-25', date_used: '2026-11-25' }
    assert.equal(T.closeSourceLabel(r, 2026), '11/25 종가')
    assert.equal(T.closeNote(r, false, 2026), '11/25 종가 자동 입력 · 고칠 수 있습니다')
  })
  test('휴장일 → 직전 거래일 종가, 날짜를 말한다', () => {
    const r = { ...base, date_requested: '2026-11-29', date_used: '2026-11-28' }
    assert.equal(T.closeSourceLabel(r, 2026), '11/28 종가 (직전 거래일)')
  })
  test('확정 전 오늘 → 현재가 (장중)', () => {
    const r = { ...base, date_requested: '2026-12-02', date_used: '2026-12-02', source: 'live', settled: false, session: 'open' }
    assert.equal(T.closeSourceLabel(r, 2026), '현재가 (장중)')
    assert.equal(T.closeSourceLabel({ ...r, session: 'pre' }, 2026), '현재가 (개장 전)')
    assert.equal(T.closeSourceLabel({ ...r, session: 'post' }, 2026), '현재가 (마감 직후)', '한국 15:30~16:00')
    assert.equal(T.closeSourceLabel({ ...r, settled: true, session: undefined }, 2026), '현재가 (마감 후)')
  })
  test('사용자가 고쳤으면 참고값을 그 종목의 통화로 — 원화는 원 단위', () => {
    const us = { ...base, date_requested: '2026-11-25', date_used: '2026-11-25' }
    assert.equal(T.closeNote(us, true, 2026), '11/25 종가 $231.45 · 직접 입력함')
    const kr = { ...us, ticker: '005930.KS', currency: 'KRW', close: 72350 }
    assert.equal(T.closeNote(kr, true, 2026), '11/25 종가 ₩72,350 · 직접 입력함')
  })
  test('실패 문장 — 칸을 비워 둔다고 말한다', () => {
    assert.match(T.closeFailNote(503), /직접 입력/)
    assert.match(T.closeFailNote(404), /종가가 없습니다/)
    assert.match(T.closeFailNote(undefined), /불러오지 못했습니다/)
  })
})

describe('날짜 표기', () => {
  test('올해는 월/일, 다른 해는 연도까지', () => {
    assert.equal(T.shortDate('2026-11-28', 2026), '11/28')
    assert.equal(T.shortDate('2019-01-02', 2026), '2019/1/2')
  })
})

describe('채울 값 — 0·NaN·음수는 값이 아니다', () => {
  test('양수만', () => {
    assert.equal(T.fillValue({ close: 231.45 }), 231.45)
    assert.equal(T.fillValue({ close: 0 }), null)
    assert.equal(T.fillValue({ close: Number.NaN }), null)
    assert.equal(T.fillValue({ close: -1 }), null)
    assert.equal(T.fillValue(null), null)
  })
})
