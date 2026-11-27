/**
 * 목록을 거치지 않고 친 종목 글자 — 후보만 있을 때 서버에 넘길지 (`lib/portfolioInput.ts` serverChecksTyped).
 *
 * 사고(실측): 자리표시자 예시대로 '삼성전자' 를 끝까지 치고 칸을 떠나면 마법사는 "티커 삼성전자를
 * 찾을 수 없습니다", 거래 바는 + 가 켜진 채 서버가 "…종목 코드 6자리를 확인해 주세요". 이제 칸을
 * 떠날 때 `resolveTickerInput` 으로 정확히 같은 종목을 먼저 찾고, 후보만 있으면 이 규칙으로 가른다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P, S
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/portfolioInput.ts')
  S = await import('../../src/lib/suggestions.ts')
})

describe('serverChecksTyped', () => {
  test('한국은 덜 친 이름을 서버에 보내지 않는다 — 후보에서 고르게 한다', () => {
    assert.equal(P.serverChecksTyped('삼성', 'KR'), false)
    assert.equal(P.serverChecksTyped('posco', 'KR'), false)
  })
  test('미국 티커 모양은 검색 목록 밖 심볼일 수 있어 서버가 판정한다', () => {
    assert.equal(P.serverChecksTyped('BTC-USD', 'US'), true)
    assert.equal(P.serverChecksTyped('^GSPC', 'US'), true)
    assert.equal(P.serverChecksTyped('BRK.B', 'US'), true)
  })
  test('미국이라도 이름 모양(공백·한글)은 고르게 한다', () => {
    assert.equal(P.serverChecksTyped('apple inc', 'US'), false)
    assert.equal(P.serverChecksTyped('애플', 'US'), false)
  })
})

describe('끝까지 친 이름은 정확히 풀린다 (resolveTickerInput)', () => {
  const list = [
    { ticker: '005930.KS', name: '삼성전자' },
    { ticker: '009150.KS', name: '삼성전기' },
  ]
  test("'삼성전자' → 005930.KS (목록을 거치지 않아도)", async () => {
    const r = await S.resolveTickerInput('삼성전자', {}, [], async () => list)
    assert.deepEqual(r, { kind: 'ticker', ticker: '005930.KS', name: '삼성전자' })
  })
  test("'삼성' → 후보만 (첫 줄을 몰래 고르지 않는다)", async () => {
    const r = await S.resolveTickerInput('삼성', {}, [], async () => list)
    assert.equal(r.kind, 'choose')
    assert.equal(r.items.length, 2)
  })
})
