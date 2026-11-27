/**
 * 티커 모양으로 친 글자를 서버도 못 찾았을 때 (`lib/portfolioInput.ts` typedTickerMiss).
 *
 * 사고(2026-11-25 검증): 미국 거래 바에 회사명 한 단어 `APPLE` 을 치고 칸을 떠나면 티커 모양이라
 * 서버 확인으로 넘어갔고, 서버가 못 찾자 "유효하지 않은 종목입니다" 와 함께 **칸이 지워졌다** —
 * 검색은 AAPL 을 후보로 내놓았는데. 한국의 덜 친 이름('삼성')처럼 칸을 두고 후보에서 고르게 한다.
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

const APPLE_HITS = [
  { ticker: 'AAPL', name: 'Apple Inc. - Common Stock' },
  { ticker: 'APLE', name: 'Apple Hospitality REIT, Inc. Common Shares' },
]

describe('typedTickerMiss', () => {
  test('검색 후보가 있었으면 그 후보에서 고르게 한다 (칸을 지우지 않는다)', () => {
    const m = P.typedTickerMiss('APPLE', APPLE_HITS)
    assert.ok(m)
    assert.deepEqual(m.choices, APPLE_HITS)
    assert.notEqual(m.choices, APPLE_HITS, '받은 배열을 그대로 내주지 않는다 (복사본)')
    assert.match(m.message, /"APPLE" .*정확히 같은 종목이 없습니다 — 목록에서 골라 주세요/)
  })
  test('후보가 없으면 null — 호출자가 없는 종목으로 처리한다', () => {
    assert.equal(P.typedTickerMiss('ZZZZQX', []), null)
    assert.equal(P.typedTickerMiss('ZZZZQX', undefined), null)
  })
})

describe('그 경로로 가는 입력 — 티커 모양이고 정확히 같은 종목이 없다', () => {
  test("'APPLE' 은 서버 확인으로 넘어가고, 해석 결과에 후보가 실려 있다", async () => {
    const r = await S.resolveTickerInput('APPLE', {}, [], async () => APPLE_HITS)
    assert.equal(r.kind, 'choose')
    assert.equal(P.serverChecksTyped('APPLE', 'US'), true)
    assert.ok(P.typedTickerMiss('APPLE', r.items), '서버가 못 찾을 때 보일 후보가 없다')
  })
})
