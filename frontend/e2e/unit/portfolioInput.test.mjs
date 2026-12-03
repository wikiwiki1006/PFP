/**
 * 포트폴리오 입력 규칙 — `lib/portfolioInput.ts` (ISSUES P-8 · P-12 · P-15 · 같은 종목 여러 줄).
 *
 * 반올림은 파이썬 `Decimal(str(x)) … .quantize(…, ROUND_HALF_UP)` 과 같아야 한다
 * (서버가 기록하는 금액과 미리보기가 같은 숫자를 말하도록 — 그때는 '최초 입금액' 이었다). 무작위 4,001건을 node 와
 * 실제 파이썬(3.12, venv)에 같이 물어 0건 불일치를 확인했다 (2026-11-23). 여기
 * 고정 사례는 그때 파이썬이 낸 값이다 — 손으로 옮긴 값이 아니다.
 *
 * `portfolioInput.ts` 는 `./market` 을 확장자 없이 import 해서 resolveTs 훅으로 부른다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/portfolioInput.ts')
})

describe('marketToday — 시장 현지 날짜 (P-12)', () => {
  test('KST 자정 직후: 한국은 오늘, 미국은 아직 어제', () => {
    const now = new Date('2026-11-22T15:02:00Z')     // 11-23 00:02 KST = 11-22 10:02 ET
    assert.equal(P.marketToday('KR', now), '2026-11-23')
    assert.equal(P.marketToday('US', now), '2026-11-22')
    // 예전 기본값(UTC)은 한국에서 하루 늦었다
    assert.equal(now.toISOString().slice(0, 10), '2026-11-22')
  })
  test('ET 밤 11시: UTC 는 이미 다음 날이지만 미국 날짜는 그날', () => {
    const now = new Date('2026-11-24T04:30:00Z')     // 11-23 23:30 EST
    assert.equal(P.marketToday('US', now), '2026-11-23')
    assert.equal(now.toISOString().slice(0, 10), '2026-11-24')
  })
  test('서머타임(EDT) 구간도 시장 시간대를 따른다', () => {
    const now = new Date('2026-07-01T03:30:00Z')     // 06-30 23:30 EDT
    assert.equal(P.marketToday('US', now), '2026-06-30')
    assert.equal(P.marketToday('KR', now), '2026-07-01')
  })
})

describe('roundMoney / moneyTotal — 서버와 같은 사사오입 (P-15)', () => {
  test('15,075.625 는 $15,075.63 — 옛 서버 round() 는 .62 였다', () => {
    assert.equal(P.moneyTotal([{ q: 12.5, price: 1206.05 }], 'US'), 15075.63)
  })
  test('십진 표기 기준 — 부동소수 오차로 경계를 넘지 않는다', () => {
    // 1.005 의 이진값은 1.00499999… 라 toFixed(2) 는 "1.00" 이다. 사용자가 친 수는 1.005.
    assert.equal((1.005).toFixed(2), '1.00')
    assert.equal(P.roundMoney(1.005, 'US'), 1.01)
    assert.equal(P.roundMoney(2.675, 'US'), 2.68)
    assert.equal(P.roundMoney(0.045, 'US'), 0.05)
  })
  test('원화는 1원 단위, 음수는 0 에서 먼 쪽', () => {
    assert.equal(P.roundMoney(15075.625, 'KR'), 15076)
    assert.equal(P.roundMoney(-2.5, 'KR'), -3)
    assert.equal(P.roundMoney(123456789.995, 'US'), 123456790)
  })
  test('합은 곱한 뒤 더하고 마지막에 한 번 반올림', () => {
    // 0.1 × 3 + 0.2 × 3 = 0.9 정확히 (부동소수면 0.9000000000000001)
    assert.equal(P.moneyTotal([{ q: 3, price: 0.1 }, { q: 3, price: 0.2 }], 'US'), 0.9)
    assert.equal(P.moneyTotal([{ q: 3, price: 71917 }], 'KR'), 215751)
    assert.equal(P.moneyTotal([], 'US'), 0)
  })
  test('exactSum — 수량 합에 부동소수 찌꺼기가 없다', () => {
    assert.equal(0.1 + 0.2, 0.30000000000000004)
    assert.equal(P.exactSum([0.1, 0.2]), 0.3)
    assert.equal(P.exactSum([20, 5]), 25)
  })
})

describe('원화 입력은 정수만 (P-15)', () => {
  test('소수점 뒤는 버린다', () => {
    assert.equal(P.parseWholeWon('245000.5'), 245000)
    assert.equal(P.parseWholeWon('500,000.5'), 500000)
    assert.equal(P.parseWholeWon('1,234'), 1234)
    assert.equal(P.parseWholeWon(''), 0)
    assert.equal(P.parseWholeWon('.'), 0)
  })
  test('입력칸: 원화는 numeric 텍스트, 이미 소수인 값은 보이기만 반올림', () => {
    let got = null
    const kr = P.amountInputProps(71916.6667, n => { got = n }, 'KR')
    assert.equal(kr.type, 'text')
    assert.equal(kr.inputMode, 'numeric')
    assert.equal(kr.value, '71,917')
    kr.onChange({ target: { value: '245,000.5' } })
    assert.equal(got, 245000)
    assert.equal(P.amountInputProps('', () => {}, 'KR').value, '')
  })
  test('원화 칸은 소수점 키를 막는다 — 지우기만 하면 뒤 숫자가 정수부에 붙어 열 배가 된다', () => {
    const kr = P.amountInputProps(245000, () => {}, 'KR')
    let blocked = 0
    kr.onKeyDown({ key: '.', preventDefault: () => { blocked++ } })
    kr.onKeyDown({ key: '5', preventDefault: () => { blocked += 10 } })
    assert.equal(blocked, 1)
  })
  test('달러는 소수를 그대로 받는다 (moneyInputProps 와 같다)', () => {
    let got = null
    const us = P.amountInputProps(12.5, n => { got = n }, 'US')
    assert.equal(us.type, 'number')
    assert.equal(us.value, '12.5')
    us.onChange({ target: { value: '231.45' } })
    assert.equal(got, 231.45)
  })
})

const row = (o) => ({ ticker: '', q: 0, price: 0, date: '2026-11-20', ...o })

describe('setupBlockers — 확인 안 된 행은 보내지 않는다 (P-8)', () => {
  test('빈 행은 무시, 확인된 행은 통과', () => {
    assert.deepEqual(P.setupBlockers([row({}), row({ ticker: 'AAPL', verified: 'AAPL', q: 1, price: 200 })]), [])
  })
  test('"확인할 수 없는 종목" 행은 막는다', () => {
    const r = P.setupBlockers([row({ ticker: '없는종목테스트', label: '없는종목테스트', q: 1, price: 1000, error: '확인할 수 없는 종목입니다' })])
    assert.equal(r.length, 1)
    assert.match(r[0], /없는종목테스트/)
  })
  test('접미사 없는 6자리 코드는 확인 전까지 막는다', () => {
    const r = P.setupBlockers([row({ ticker: '035420', q: 1, price: 161800 })])
    assert.equal(r.length, 1)
    assert.match(r[0], /코드만으로는/)
    // 서버가 035420.KS 로 확인해 주면 통과
    assert.deepEqual(P.setupBlockers([row({ ticker: '035420.KS', label: '035420', verified: '035420.KS', q: 1, price: 161800 })]), [])
  })
  test('확인 중·수량/단가 빠짐도 조용히 빼지 않고 막는다', () => {
    assert.match(P.setupBlockers([row({ ticker: 'AAPL', loading: true, q: 1, price: 1 })])[0], /확인 중/)
    assert.match(P.setupBlockers([row({ ticker: 'AAPL', verified: 'AAPL', q: 1 })])[0], /단가/)
    assert.match(P.setupBlockers([row({ ticker: 'AAPL', verified: 'AAPL', price: 10 })])[0], /수량/)
    assert.match(P.setupBlockers([row({ q: 5 })])[0], /종목을 입력/)
  })
  test('isBareKrCode', () => {
    assert.equal(P.isBareKrCode('035420'), true)
    assert.equal(P.isBareKrCode('035420.KS'), false)
    assert.equal(P.isBareKrCode('AAPL'), false)
  })
})

describe('같은 종목 여러 줄 — 막지 않고 줄마다 매수 한 건 (2026-12-04, KR F2)', () => {
  // 다른 날 나눠 산 같은 종목. 서버(/setup)는 줄마다 그 매수일의 매수 한 건을 기록한다.
  // 예전에는 두 줄을 막고 '합치기'(가장 이른 매수일)를 강제해, 나중에 산 수량이 첫 매수일로 옮겨갔다.
  const rows = [
    row({ ticker: 'AAPL', verified: 'AAPL', q: 20, price: 180, date: '2025-03-01' }),
    row({ ticker: 'MSFT', verified: 'MSFT', q: 1, price: 400 }),
    row({ ticker: 'aapl', verified: 'AAPL', q: 5, price: 220, date: '2025-01-02' }),
  ]
  test('같은 종목 두 줄은 등록을 막지 않는다', () => {
    assert.deepEqual(P.setupBlockers(rows.map(r => ({ ...r, ticker: r.ticker.toUpperCase() }))), [])
  })
  test('duplicateTickers 가 찾고, 매수일이 같은지 알려 준다', () => {
    assert.deepEqual(P.duplicateTickers(rows).map(d => [d.ticker, d.rows, d.sameDate]), [['AAPL', [0, 2], false]])
    assert.deepEqual(P.duplicateTickers([rows[0], rows[1]]), [])
    const sameDay = [rows[0], { ...rows[2], date: '2025-03-01' }]
    assert.equal(P.duplicateTickers(sameDay)[0].sameDate, true)
  })
  test('안내 문장 — N줄 → 매수 N건', () => {
    const kr = [
      row({ ticker: '005930.KS', label: '삼성전자', verified: '005930.KS', q: 20, price: 196500, date: '2026-04-07' }),
      row({ ticker: '005930.KS', label: '삼성전자', verified: '005930.KS', q: 10, price: 260680, date: '2026-05-06' }),
    ]
    assert.equal(P.duplicateRowsNote(P.duplicateTickers(kr)[0]), '삼성전자 2줄 → 매수 2건으로 기록됩니다')
  })
  test('매수일이 다르면 합치지 않는다 — 나중에 산 수량을 첫 매수일로 옮기지 않는다', () => {
    const { rows: out, note } = P.mergeDuplicateRows(rows, 'AAPL', 'US')
    assert.equal(out.length, 3)
    assert.deepEqual(out.map(r => [r.q, r.date]), [[20, '2025-03-01'], [1, '2026-11-20'], [5, '2025-01-02']])
    assert.equal(note, '')
  })
  test('매수일이 같으면 합친다 — 수량 합 · 가중평균', () => {
    const sameDay = [rows[0], rows[1], { ...rows[2], date: '2025-03-01' }]
    const { rows: out, note } = P.mergeDuplicateRows(sameDay, 'AAPL', 'US')
    assert.equal(out.length, 2)
    assert.equal(out[0].q, 25)
    assert.equal(out[0].price, 188)               // (20×180 + 5×220) / 25
    assert.equal(out[0].date, '2025-03-01')
    assert.equal(out[1].ticker, 'MSFT')
    assert.match(note, /2줄을 한 줄로/)
    assert.doesNotMatch(note, /가장 이른 날/)
  })
  test('원화 평단은 1원 단위로 사사오입', () => {
    const kr = [
      row({ ticker: '005930.KS', verified: '005930.KS', q: 2, price: 71900 }),
      row({ ticker: '005930.KS', verified: '005930.KS', q: 1, price: 71950 }),
    ]
    const { rows: out } = P.mergeDuplicateRows(kr, '005930.KS', 'KR')
    assert.equal(out.length, 1)
    assert.equal(out[0].q, 3)
    assert.equal(out[0].price, 71917)             // 215,750 / 3 = 71,916.67
  })
})
