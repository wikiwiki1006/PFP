/**
 * 최초 입금 재계산 안내 — 서버가 준 것만 보인다 (ISSUES N3, `lib/portfolioView.ts` depositNoticeText).
 *
 * 사고: 화면이 "최초 입금일(previous_date)보다 이른 매수라…" 를 스스로 지었다. previous_date 는
 * 이번 쓰기 직전 입금일이라, 두 번째 이른 매수부터 틀린 날짜(이미 당겨진 날)를 '최초 입금일' 로 불렀다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let V
before(async () => {
  resolveExtensionlessTs()
  V = await import('../../src/lib/portfolioView.ts')
})

describe('depositNoticeText', () => {
  test('서버 문장(message)이 있으면 그대로 — 화면이 날짜를 덧붙이지 않는다', () => {
    const message = '2026-10-20 매수는 포트폴리오 등록일(2026-11-01)보다 이르고 …\n현금 잔고는 그대로입니다.'
    const out = V.depositNoticeText({
      message, date: '2026-10-05', q: 3_000_000, previous_date: '2026-10-05', previous_q: 2_000_000,
    }, 'KR')
    assert.equal(out, message)
  })
  test('문장이 없으면 값의 전→후만 — "보다 이른" 같은 날짜 비교를 지어내지 않는다', () => {
    const out = V.depositNoticeText({
      date: '2026-10-05', q: 3_000_000, previous_date: '2026-10-05', previous_q: 2_000_000,
    }, 'KR')
    assert.equal(out, '최초 입금 기록이 바뀌었습니다.\n2026-10-05 · ₩2,000,000 → 2026-10-05 · ₩3,000,000')
    assert.doesNotMatch(out, /보다 이른/)
    assert.doesNotMatch(out, /현금 잔고는 그대로/)    // 현금은 서버만 안다
  })
  test('달러는 달러로', () => {
    const out = V.depositNoticeText({ date: '2026-01-02', q: 1500.5, previous_date: '2026-02-01', previous_q: 1000 }, 'US')
    assert.match(out, /\$1,000\.00 → 2026-01-02 · \$1,500\.50/)
  })
  test('날짜·금액이 빠졌으면 날짜 없는 한 줄', () => {
    const out = V.depositNoticeText({ date: '2026-10-05' }, 'KR')
    assert.equal(out, '거래 내역에서 바뀐 최초 입금 기록을 확인해 주세요.')
    assert.doesNotMatch(out, /\d{4}-\d{2}-\d{2}/)
  })
  test('null · 빈 응답은 안내 없음, 빈 문장은 무시', () => {
    assert.equal(V.depositNoticeText(null, 'KR'), null)
    assert.equal(V.depositNoticeText(undefined, 'KR'), null)
    assert.equal(V.depositNoticeText({ message: '   ' }, 'KR'), '거래 내역에서 바뀐 최초 입금 기록을 확인해 주세요.')
  })
})
