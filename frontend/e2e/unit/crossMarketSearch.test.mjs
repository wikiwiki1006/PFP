/**
 * 조회 검색의 두 시장 — `lib/suggestions.ts` mergeCrossMarket · looksLikeTicker (점검 2026-12-04).
 *
 * 미국 화면 상단 검색에 '삼성전자' 를 치면 제안이 0개였고(`ticker-search?market=US` → []),
 * Enter 는 '삼성전자' 를 티커로 열어 빈 모달 "삼성전자 데이터 없음" 이었다. `005930.KS` 는 열렸다.
 *
 * 조회 자리(상단 검색 · 종목 상세)는 다른 시장의 결과도 시장 표시를 달아 섞고, 아무것도 못 찾은
 * 이름은 티커로 열지 않는다. 담는 자리는 섞지 않는다(§2.1) — api `searchTickers` 의 `crossMarket`.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import {
  mergeCrossMarket, looksLikeTicker, notFoundMessage, resolveTickerInput, pickOnEnter,
} from '../../src/lib/suggestions.ts'

const s = (ticker, name) => ({ ticker, name })
const KR_SAMSUNG = [s('005930.KS', '삼성전자'), s('005935.KS', '삼성전자우')]

describe('mergeCrossMarket', () => {
  test('미국 화면 + 한글 이름 → 한국 종목이 시장 표시를 달고 나온다 (이게 0개였다)', () => {
    const got = mergeCrossMarket('삼성전자', [], KR_SAMSUNG, 'KR')
    assert.deepEqual(got, [
      { ticker: '005930.KS', name: '삼성전자', market: 'KR' },
      { ticker: '005935.KS', name: '삼성전자우', market: 'KR' },
    ])
    // Enter 는 정확히 같은 이름 — 삼성전자
    assert.equal(pickOnEnter('삼성전자', got).ticker, '005930.KS')
  })

  test('한글 검색어면 한국 결과가 앞 — 화면 시장 결과가 있어도', () => {
    const got = mergeCrossMarket('삼성', [s('SSNLF', 'Samsung Electronics')], KR_SAMSUNG, 'KR')
    assert.deepEqual(got.map(r => r.ticker), ['005930.KS', '005935.KS', 'SSNLF'])
    assert.equal(got[2].market, undefined, '화면 시장의 결과에는 표시를 달지 않는다')
  })

  test('영문 검색어는 화면 시장이 앞, 다른 시장은 빈자리만 채운다', () => {
    const mine = [s('LGIH', 'LGI Homes'), s('LGL', 'LGL Group')]
    const theirs = [s('003550.KS', 'LG'), s('066570.KS', 'LG전자'), s('051910.KS', 'LG화학'), s('373220.KS', 'LG에너지솔루션')]
    const got = mergeCrossMarket('LG', mine, theirs, 'KR', 5)
    assert.deepEqual(got.map(r => r.ticker), ['LGIH', 'LGL', '003550.KS', '066570.KS', '051910.KS'])
  })

  test('한국 화면 + 미국 티커 → 미국 종목이 시장 표시를 달고 나온다', () => {
    const got = mergeCrossMarket('AAPL', [], [s('AAPL', 'Apple Inc.')], 'US')
    assert.deepEqual(got, [{ ticker: 'AAPL', name: 'Apple Inc.', market: 'US' }])
  })

  test('같은 티커는 한 줄', () => {
    const got = mergeCrossMarket('x', [s('AAPL', 'Apple')], [s('aapl', 'Apple Inc.')], 'US')
    assert.equal(got.length, 1)
  })
})

describe('looksLikeTicker — 못 찾은 입력을 티커로 열지 않는다', () => {
  for (const t of ['AAPL', 'brk-b', '005930.KS', '0043B0', '^KS11', 'CL=F', 'BTC-USD']) {
    test(`티커 모양: ${t}`, () => assert.equal(looksLikeTicker(t), true))
  }
  for (const t of ['삼성전자', '삼성전자ㅁ', 'Apple Inc', '', '  ', '$AAPL']) {
    test(`티커 아님: '${t}'`, () => assert.equal(looksLikeTicker(t), false))
  }
})

describe('Enter 흐름 (목록이 오기 전)', () => {
  test('미국 화면에서 삼성전자 → 두 시장 검색이 005930.KS 로 푼다', async () => {
    const search = async q => mergeCrossMarket(q, [], q === '삼성전자' ? KR_SAMSUNG : [], 'KR')
    const r = await resolveTickerInput('삼성전자', {}, [], search)
    assert.deepEqual(r, { kind: 'ticker', ticker: '005930.KS', name: '삼성전자' })
  })

  test('아무것도 못 찾은 이름은 티커 모양이 아니다 → 호출부가 안내를 보인다', async () => {
    const r = await resolveTickerInput('없는회사', {}, [], async () => [])
    assert.equal(r.kind, 'ticker')
    assert.equal(looksLikeTicker(r.ticker), false)
    assert.match(notFoundMessage(' 없는회사 '), /^'없는회사' 에 맞는 종목을 찾지 못했습니다/)
  })
})
