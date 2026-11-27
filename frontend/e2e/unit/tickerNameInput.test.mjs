/**
 * 한국 종목을 **이름으로** 고르는 입력 — 거래 바·검색칸 공통 규칙 (2026-11-27 운영 신고).
 *
 * ① 현재가 조회 실패 = '유효하지 않은 종목' 이 아니다 (`priceLookupFailure`).
 *    운영의 한국 상장목록이 비어 서버가 모든 한국 종목에 404 를 주자, 거래 바는 무슨 이유든
 *    "삼성전자은(는) 유효하지 않은 종목입니다" 와 함께 칸을 지웠다. 503·네트워크는 '확인 못 함'
 *    이라 종목을 그대로 두고, 404 도 서버의 사유를 그대로 보인다. 칸의 글자는 지우지 않는다.
 *    (서버 쪽: backend/tests/test_kr_listing_overseas.py)
 *
 * ② 같은 이름의 다른 종목이 둘이면 짐작하지 않는다 (`tickerByExactName` · `uniqueExactMatch` ·
 *    `resolveTickerInput`). 예전에는 목록 순서상 첫 번째를 조용히 골랐다.
 *
 * ③ 목록 줄은 마우스를 **뗄 때** 고른다 (`pickOnRelease`, components/SuggestionList).
 *    한국어 마지막 글자는 IME 조합 중인데, mousedown 에서 골라 칸을 바꾸면 뒤늦게 도착한 조합
 *    확정이 바뀐 칸에 글자를 다시 넣어 고른 종목이 풀렸다 ('삼성화재성' — CDP 재현). 그래서
 *    한국만 두 번 눌러야 했다. 브라우저 재현은 이 파일이 아니라 dev 서버 검사로 했다 (보고서).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let S, P
before(async () => {
  resolveExtensionlessTs()
  S = await import('../../src/lib/suggestions.ts')
  P = await import('../../src/lib/portfolioInput.ts')
})

const s = (ticker, name) => ({ ticker, name })

describe('priceLookupFailure — 현재가를 못 받은 이유대로', () => {
  test('503(목록을 못 불러옴)은 종목을 놓지 않고 서버의 사유를 보인다', () => {
    const r = P.priceLookupFailure('삼성전자', 503,
      '한국 종목 목록을 지금 불러올 수 없어 종목을 확인하지 못했습니다. 잠시 뒤 다시 시도해 주세요.')
    assert.equal(r.keepTicker, true)
    assert.match(r.message, /다시 시도/)
    assert.doesNotMatch(r.message, /유효하지 않은/)
  })
  test('네트워크 오류(상태 없음)도 확인 못 함이다 — 종목을 그대로 둔다', () => {
    const r = P.priceLookupFailure('SK하이닉스', undefined, null)
    assert.equal(r.keepTicker, true)
    assert.match(r.message, /SK하이닉스/)
    assert.doesNotMatch(r.message, /유효하지 않은/)
  })
  test('404 는 종목을 놓고, 서버가 말한 이유(같은 이름 여럿 등)를 그대로', () => {
    const r = P.priceLookupFailure('같은이름', 404, "'같은이름' 와(과) 같은 이름의 종목이 2개 있습니다. 목록에서 골라 주세요.")
    assert.equal(r.keepTicker, false)
    assert.match(r.message, /2개/)
  })
  test('404 에 사유가 없으면 입력한 글자로 말한다 (유효하지 않은 종목이 아니라)', () => {
    const r = P.priceLookupFailure('ZZZZ', 404, null)
    assert.equal(r.keepTicker, false)
    assert.match(r.message, /ZZZZ/)
    assert.doesNotMatch(r.message, /유효하지 않은/)
  })
})

describe('같은 이름의 다른 종목 — 짐작하지 않는다', () => {
  const NAMES = { '111111.KS': '같은이름', '222222.KQ': '같은이름', '005930.KS': '삼성전자' }

  test('tickerByExactName: 하나면 그 티커, 둘이면 null', () => {
    assert.equal(S.tickerByExactName('삼성전자', NAMES), '005930.KS')
    assert.equal(S.tickerByExactName('같은이름', NAMES), null)
  })
  test('같은 코드의 .KS/.KQ 두 표기는 한 종목이다', () => {
    assert.equal(S.tickerByExactName('한종목', { '123450.KS': '한종목', '123450.KQ': '한종목' }), '123450.KS')
  })
  test('uniqueExactMatch: 목록에 정확히 같은 이름이 둘이면 null, 하나면 그것', () => {
    const list = [s('111111.KS', '같은이름'), s('222222.KQ', '같은이름'), s('005930.KS', '삼성전자')]
    assert.equal(S.uniqueExactMatch('같은이름', list), null)
    assert.equal(S.uniqueExactMatch('삼성전자', list).ticker, '005930.KS')
    assert.equal(S.uniqueExactMatch('005930', list).ticker, '005930.KS')
    assert.equal(S.uniqueExactMatch('삼성', list), null)
  })
  test('resolveTickerInput: 검색이 같은 이름 둘을 주면 고르게 한다 (첫 줄을 고르지 않는다)', async () => {
    const both = [s('111111.KS', '같은이름'), s('222222.KQ', '같은이름')]
    const r = await S.resolveTickerInput('같은이름', {}, [], async () => both)
    assert.equal(r.kind, 'choose')
    assert.deepEqual(r.items.map(x => x.ticker), ['111111.KS', '222222.KQ'])
  })
  test('resolveTickerInput: 정확한 이름 하나는 바로 그 종목 (코스닥도)', async () => {
    const r = await S.resolveTickerInput('에코프로비엠', {}, [],
      async () => [s('247540.KQ', '에코프로비엠'), s('086520.KQ', '에코프로')])
    assert.deepEqual(r, { kind: 'ticker', ticker: '247540.KQ', name: '에코프로비엠' })
  })
})

describe('pickOnRelease — 목록 줄은 뗄 때 고른다', () => {
  test('목록 안에서 눌렀다 뗐으면 고른다', () => {
    assert.equal(S.pickOnRelease(true, 0), true)
  })
  test('누름을 못 봤어도(IME 가 첫 누름을 먹음) 뗀 자리를 고른다', () => {
    assert.equal(S.pickOnRelease(null, 0), true)
  })
  test('목록 밖에서 눌러 끌고 와서 뗀 것은 고르지 않는다', () => {
    assert.equal(S.pickOnRelease(false, 0), false)
  })
  test('주 버튼이 아니면 고르지 않는다', () => {
    assert.equal(S.pickOnRelease(true, 2), false)
  })
})
