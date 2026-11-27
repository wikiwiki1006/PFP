/**
 * 거래 바의 두 가드 — `lib/portfolioInput.ts` (2026-11-25 적대적 검토 → 검증자 재현).
 *
 * ① 현금 입출금은 **금액**을 보낸다 (`cashFlowTrade`). 예전에는 '화면 잔고 ± 금액' 을 새 잔고로
 *    `PUT /holdings/CASH` 에 보냈고, 화면 잔고가 낡았으면(다른 기기에서 매도) $500 입금이
 *    $3,000 출금으로 남았다. 서버 쪽은 backend/tests/test_cash_flow_by_amount.py 가 잰다.
 *
 * ② 종목칸 현재가 조회는 모든 경로가 순번을 넘긴다 (`blurShouldAskPrice` · `isCurrentPriceAnswer`).
 *    예전에는 칸을 떠날 때 순번·'APPLE' 처리 없이 다시 물어, Enter 직후 Tab 이면 두 번째 404 가
 *    칸을 지웠다 — "APPLE" 이 사라지고 "유효하지 않은 종목입니다" (브라우저 실측: 요청 2건).
 *    아래 '거래 바 모형' 은 AlphaTerminal 의 selectSuggestion · handleTickerBlur · fetchCurrentPrice
 *    가 이 함수들을 부르는 순서 그대로다.
 *
 * ③ (재검토) 옛 조회의 `finally` 가 '…'(조회 중) 표시를 끄면 새 조회가 오는 중인데 '—' 로
 *    보였다 — 마지막으로 시작한 조회만 끈다 (`isLatestPriceAsk`).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/portfolioInput.ts')
})

describe('cashFlowTrade — 금액 그대로 거래 한 건', () => {
  test('입금·출금 유형과 친 금액·날짜를 그대로 싣는다 (잔고를 만들지 않는다)', () => {
    assert.deepEqual(P.cashFlowTrade('deposit', 500, '2026-11-24'),
      { ticker: 'CASH', type: 'DEPOSIT', q: 500, date: '2026-11-24' })
    assert.deepEqual(P.cashFlowTrade('withdraw', 2_000, '2026-11-24'),
      { ticker: 'CASH', type: 'WITHDRAW', q: 2_000, date: '2026-11-24' })
  })
  test('몸체에 화면 잔고가 들어갈 자리가 없다 — 낡은 잔고가 기록을 바꿀 수 없다', () => {
    const body = P.cashFlowTrade('deposit', 500, '2026-11-24')
    assert.deepEqual(Object.keys(body).sort(), ['date', 'q', 'ticker', 'type'])
  })
  test('원화도 금액 그대로 (1원 단위 검사는 서버 · 입력칸)', () => {
    assert.equal(P.cashFlowTrade('deposit', 1_000_000, '2026-11-25').q, 1_000_000)
  })
})

describe('isCurrentPriceAnswer · blurShouldAskPrice', () => {
  test('순번이 바뀐 뒤 온 응답은 버린다', () => {
    assert.equal(P.isCurrentPriceAnswer(3, 3), true)
    assert.equal(P.isCurrentPriceAnswer(3, 4), false)
  })
  test('같은 선택(순번·종목)을 이미 물었으면 떠날 때 다시 묻지 않는다 — 오는 중이든 끝났든', () => {
    assert.equal(P.blurShouldAskPrice('APPLE', 5, 5, { seq: 5, ticker: 'APPLE' }), false)
  })
  test('검색이 정확히 풀어 준 종목(아직 안 물음)은 떠날 때 묻는다', () => {
    assert.equal(P.blurShouldAskPrice('AAPL', 7, 7, null), true)
    assert.equal(P.blurShouldAskPrice('AAPL', 7, 7, { seq: 6, ticker: 'MSFT' }), true)
  })
  test('떠난 뒤 지연 사이에 다시 치거나 골랐으면 묻지 않는다 (그쪽이 맡는다)', () => {
    assert.equal(P.blurShouldAskPrice('A', 3, 4, null), false)
  })
  test('정해진 종목이 없으면 묻지 않는다', () => {
    assert.equal(P.blurShouldAskPrice('  ', 1, 1, null), false)
  })
})

/** AlphaTerminal 거래 바의 순서 모형 — 상태와 서버 응답만 남겼다. */
function tradeBar() {
  const s = { seq: 0, asked: null, ticker: '', text: '', error: '', requests: [], loading: false }
  const fetchPrice = (ticker, seq, miss) => {
    const ask = { seq, ticker }
    s.asked = ask
    s.loading = true
    s.requests.push({ ticker, seq, miss, ask })
  }
  /** fetchCurrentPrice 의 finally — 마지막으로 시작한 조회만 '…' 를 끈다. */
  const settle = (req) => { if (P.isLatestPriceAsk(req.ask, s.asked)) s.loading = false }
  return {
    s,
    type(text) { s.text = text; s.ticker = ''; s.seq++ },
    /** selectSuggestion — 순번을 올리고 묻는다. 'APPLE' 처럼 서버에 넘긴 글자면 miss 가 있다. */
    select(ticker, label, miss) { const my = ++s.seq; s.ticker = ticker; s.text = label; fetchPrice(ticker, my, miss) },
    /** handleTickerBlur — 떠나는 순간의 순번과 그 렌더의 종목으로 180ms 뒤에 돈다. */
    blur() {
      const seqAtBlur = s.seq, t = s.ticker
      return () => {
        if (s.seq !== seqAtBlur) return
        if (t && P.blurShouldAskPrice(t, seqAtBlur, s.seq, s.asked)) fetchPrice(t, seqAtBlur)
      }
    },
    /** 서버 응답 — fetchCurrentPrice 의 catch 와 같은 처리. */
    answer404(req) {
      try { this._fail(req) } finally { settle(req) }
    },
    _fail(req) {
      if (!P.isCurrentPriceAnswer(req.seq, s.seq)) return
      s.ticker = ''
      const choose = req.miss ? P.typedTickerMiss(req.miss.typed, req.miss.items) : null
      if (choose) { s.error = choose.message; return }
      s.error = `"${s.text}"은(는) 유효하지 않은 종목입니다. 다시 시도해주세요.`
      s.text = ''
    },
    answerPrice(req) { try { return P.isCurrentPriceAnswer(req.seq, s.seq) } finally { settle(req) } },
  }
}

describe('거래 바 모형 — 검증자가 재현한 두 경우', () => {
  const miss = { typed: 'APPLE', items: [{ ticker: 'AAPL', name: 'Apple Inc.' }], fromEnter: true }

  test('APPLE + Enter 직후 Tab: 요청은 한 번, 칸은 그대로, 후보에서 고르라는 말', () => {
    const bar = tradeBar()
    bar.type('APPLE')
    bar.select('APPLE', 'APPLE', miss)          // Enter → 서버 확인 (요청이 오는 중)
    const later = bar.blur()                    // 그 사이 Tab
    later()                                     // 180ms 뒤
    assert.equal(bar.s.requests.length, 1, '떠날 때 같은 글자를 다시 물었다')
    bar.answer404(bar.s.requests[0])
    assert.equal(bar.s.text, 'APPLE', '칸이 지워졌다')
    assert.match(bar.s.error, /목록에서 골라 주세요/)
  })

  test('A 를 고르고 떠났다가 B 를 고르면 A 의 늦은 응답은 B 를 건드리지 않는다', () => {
    const bar = tradeBar()
    bar.select('A', 'A')
    const later = bar.blur()
    bar.select('B', 'B')                        // 지연 안에 다시 골랐다
    later()
    assert.deepEqual(bar.s.requests.map(r => r.ticker), ['A', 'B'])
    assert.equal(bar.answerPrice(bar.s.requests[0]), false, "A 의 시세가 B 의 현재가로 뜬다")
    bar.answer404(bar.s.requests[0])
    assert.equal(bar.s.ticker, 'B', "A 의 실패가 B 를 지웠다")
    assert.equal(bar.answerPrice(bar.s.requests[1]), true)
  })

  test('검색이 정확히 푼 종목은 떠날 때 한 번 묻고, 다시 떠나도 또 묻지 않는다', () => {
    const bar = tradeBar()
    bar.type('AAPL'); bar.s.ticker = 'AAPL'     // debounce 검색이 정확히 같은 종목을 정함
    bar.blur()()
    bar.blur()()
    assert.deepEqual(bar.s.requests.map(r => [r.ticker, r.seq]), [['AAPL', 1]])
  })
})

describe("isLatestPriceAsk — '…' 표시는 마지막 조회만 끈다", () => {
  test('같은 객체일 때만 (순번·종목이 같아도 다른 조회는 다르다)', () => {
    const a = { seq: 1, ticker: 'A' }
    assert.equal(P.isLatestPriceAsk(a, a), true)
    assert.equal(P.isLatestPriceAsk(a, { seq: 1, ticker: 'A' }), false)
    assert.equal(P.isLatestPriceAsk(a, null), false)
  })
  test('A 를 고르고 B 를 고른 뒤 A 가 먼저 끝나도 B 의 조회 중 표시는 남는다', () => {
    const bar = tradeBar()
    bar.select('A', 'A')
    bar.select('B', 'B')
    bar.answerPrice(bar.s.requests[0])           // 옛 조회가 끝남
    assert.equal(bar.s.loading, true, "B 가 오는 중인데 '…' 가 꺼졌다")
    bar.answerPrice(bar.s.requests[1])
    assert.equal(bar.s.loading, false)
  })
  test('조회 중에 다시 치기만 했으면(새 조회 없음) 그 조회가 끝날 때 꺼진다 — 남지 않는다', () => {
    const bar = tradeBar()
    bar.select('A', 'A')
    bar.type('AB')                               // 순번만 올라간다
    bar.answer404(bar.s.requests[0])
    assert.equal(bar.s.loading, false, "'…' 가 영영 남았다")
    assert.equal(bar.s.text, 'AB', '옛 실패가 새로 친 글자를 지웠다')
  })
})
