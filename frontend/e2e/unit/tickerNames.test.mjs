/**
 * 종목 표시 이름 — `lib/tickerNames.ts` 한 곳 (운영 신고 2026-11-30).
 *
 * 한국 화면에서 휴니드테크놀러지스(005870.KS)·기가레인(049080.KQ)이 보유 표에는 이름으로,
 * 거래 내역·실적/배당 표·종목 상세·차트 툴팁에는 코드로 보였다. 서버 사전이 시총 상위
 * 350종 + ETF 뿐이었던 것이 원인이고(backend/tests/test_kr_name_map_full_listing.py),
 * 화면 쪽은 사전을 자리마다 `names[t]` 로 직접 인덱싱해 접미사가 어긋난 코드(.KS ↔ .KQ)를
 * 못 찾았다. 이제 모든 자리가 `tickerName` / `displayTicker` 를 지난다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let N
before(async () => {
  resolveExtensionlessTs()
  N = await import('../../src/lib/tickerNames.ts')
})

const NAMES = {
  '005930.KS': '삼성전자',
  '005870.KS': '휴니드테크놀러지스',
  '049080.KQ': '기가레인',
  '069500.KS': 'KODEX 200',
  '0091C0.KQ': '영문 섞인 신규 코드',
  '123450.KQ': '   ',
}

describe('tickerName', () => {
  test('small caps, KOSDAQ and ETFs resolve to their Korean names', () => {
    assert.equal(N.tickerName('005870.KS', NAMES), '휴니드테크놀러지스')
    assert.equal(N.tickerName('049080.KQ', NAMES), '기가레인')
    assert.equal(N.tickerName('069500.KS', NAMES), 'KODEX 200')
  })

  test('a suffix that disagrees with the dictionary still finds the same 6-digit code', () => {
    // 자료에 따라 같은 종목이 .KS/.KQ 로 다르게 적힌다 — 직접 인덱싱(names[t])은 여기서 코드를 그렸다.
    assert.equal(N.tickerName('049080.KS', NAMES), '기가레인')
    assert.equal(N.tickerName('005870.kq', NAMES), '휴니드테크놀러지스')
    assert.equal(N.tickerName('005870', NAMES), '휴니드테크놀러지스')
    assert.equal(N.tickerName('0091C0.KS', NAMES), '영문 섞인 신규 코드')
  })

  test('unknown, blank or US tickers have no name (callers fall back to the code)', () => {
    assert.equal(N.tickerName('999990.KS', NAMES), undefined)
    assert.equal(N.tickerName('123450.KQ', NAMES), undefined, '빈 이름은 이름이 아니다')
    assert.equal(N.tickerName('AAPL', NAMES), undefined)
    assert.equal(N.tickerName('AAPL', {}), undefined)
    assert.equal(N.tickerName('', NAMES), undefined)
    assert.equal(N.tickerName(null, NAMES), undefined)
    assert.equal(N.tickerName('005870.KS', undefined), undefined)
  })

  test('a bare 6-letter US-looking symbol is not read as a Korean code', () => {
    assert.equal(N.tickerName('ABCDEF', { 'ABCDEF.KS': '엉뚱한 이름' }), undefined)
  })
})

describe('displayTicker', () => {
  test('never blank: name when known, otherwise the ticker as given', () => {
    assert.equal(N.displayTicker('049080.KQ', NAMES), '기가레인')
    assert.equal(N.displayTicker('999990.KS', NAMES), '999990.KS')
    assert.equal(N.displayTicker('MSFT', {}), 'MSFT')
    assert.equal(N.displayTicker('', NAMES), '')
    assert.equal(N.displayTicker(undefined, NAMES), '')
  })
})
