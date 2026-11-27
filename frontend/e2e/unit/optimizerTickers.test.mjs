/**
 * 최적화 화면의 종목 칩 — `lib/optimizerTickers.ts` (ISSUES Q-25 · Q-14).
 *
 * 재는 것:
 *   · 한국 이름 사전이 아직 안 왔을 때 '삼성전자' 가 "찾을 수 없음" 이 아니라 검색으로 풀린다 (Q-14)
 *   · 칩마다 상태를 들고, 늦게 온 응답이 다른 칩을 덮거나 버리지 않는다
 *   · 확인 중인 칩이 있거나 확정 칩이 2개 미만이면 실행할 수 없다 (Q-25)
 *   · 요청 본문 = 확정 칩 전부 (확인 중·오류 칩은 빠지고, 중복은 하나)
 *
 * `optimizerTickers.ts` 는 `./suggestions` 를 확장자 없이 import 한다 — resolveTs 훅으로
 * `.ts` 를 찾게 한 뒤 동적으로 부른다 (demoData.test.mjs 와 같다).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let m
before(async () => {
  resolveExtensionlessTs()
  m = await import('../../src/lib/optimizerTickers.ts')
})

const KR_LISTED = [
  { ticker: '005930.KS', name: '삼성전자' },
  { ticker: '005935.KS', name: '삼성전자우' },
  { ticker: '000660.KS', name: 'SK하이닉스' },
  { ticker: '035420.KS', name: 'NAVER' },
]

/** 서버 대역. 호출을 기록하고, `fail` 에 넣은 것은 던진다. */
function fakeDeps({ listed = KR_LISTED, fail = [] } = {}) {
  const calls = []
  return {
    calls,
    search: async q => {
      calls.push(['search', q])
      if (fail.includes('search')) throw new Error('network')
      const Q = q.trim().toUpperCase()
      return listed.filter(s => s.name.toUpperCase().includes(Q) || s.ticker.includes(Q))
    },
    exists: async t => {
      calls.push(['exists', t])
      if (fail.includes('exists')) throw new Error('network')
      const code = t.split('.')[0]
      const hit = listed.find(s => s.ticker === t || s.ticker.split('.')[0] === code)
      return hit ? { ticker: hit.ticker, exists: true } : { ticker: t, exists: false }
    },
  }
}

describe('입력 해석', () => {
  test('이름 사전이 비어 있어도(로딩 중) 한국 이름은 검색으로 풀린다 — Q-14', async () => {
    const deps = fakeDeps()
    const r = await m.resolveOptimizerInput('삼성전자', 'KR', {}, deps)
    assert.deepEqual(r, { status: 'ok', ticker: '005930.KS', name: '삼성전자' })
    assert.deepEqual(deps.calls, [['search', '삼성전자']])
  })

  test('사전에 있으면 검색하지 않고 확인 API 로 정식 심볼을 받는다', async () => {
    const deps = fakeDeps()
    const r = await m.resolveOptimizerInput('삼성전자', 'KR', { '005930.KS': '삼성전자' }, deps)
    assert.deepEqual(r, { status: 'ok', ticker: '005930.KS', name: null })
    assert.deepEqual(deps.calls, [['exists', '005930.KS']])
  })

  test('한국의 영문 이름(NAVER)은 코드가 아니라 이름으로 읽는다', async () => {
    assert.equal(m.looksLikeCode('NAVER', 'KR'), false)
    assert.equal(m.looksLikeCode('005930', 'KR'), true)
    assert.equal(m.looksLikeCode('000660.kq', 'KR'), true)
    assert.equal(m.looksLikeCode('BRK-B', 'US'), true)
    assert.equal(m.looksLikeCode('삼성전자', 'US'), false)
    const r = await m.resolveOptimizerInput('NAVER', 'KR', {}, fakeDeps())
    assert.deepEqual(r, { status: 'ok', ticker: '035420.KS', name: 'NAVER' })
  })

  test('6자리 코드는 서버가 접미사를 붙인다', async () => {
    const r = await m.resolveOptimizerInput('000660', 'KR', {}, fakeDeps())
    assert.deepEqual(r, { status: 'ok', ticker: '000660.KS', name: null })
  })

  test('정확히 같은 이름이 없으면 후보를 주고 몰래 고르지 않는다', async () => {
    const r = await m.resolveOptimizerInput('삼성', 'KR', {}, fakeDeps())
    assert.equal(r.status, 'error')
    assert.deepEqual(r.candidates.map(c => c.ticker), ['005930.KS', '005935.KS'])
  })

  test('검색이 실패하면 이름을 티커로 보내지 않는다 — 오류 칩이다', async () => {
    const r = await m.resolveOptimizerInput('삼성전자', 'KR', {}, fakeDeps({ fail: ['search'] }))
    assert.equal(r.status, 'error')
    assert.match(r.message, /확인하지 못했습니다/)
  })

  test('코드 확인만 실패하면(네트워크) 받되 확인 못 함으로 표시한다', async () => {
    const r = await m.resolveOptimizerInput('aapl', 'US', {}, fakeDeps({ listed: [], fail: ['exists'] }))
    assert.equal(r.status, 'ok')
    assert.equal(r.ticker, 'AAPL')
    assert.equal(r.unverified, true)
  })

  test('미국에서 없는 심볼은 "없음" — 검색 후보가 있으면 후보', async () => {
    const us = [{ ticker: 'AAPL', name: 'Apple Inc.' }]
    const none = await m.resolveOptimizerInput('ZZZZ', 'US', {}, fakeDeps({ listed: us }))
    assert.equal(none.status, 'error')
    assert.match(none.message, /존재하지 않는/)
    const cand = await m.resolveOptimizerInput('apple', 'US', {}, fakeDeps({ listed: us }))
    assert.equal(cand.status, 'error')
    assert.deepEqual(cand.candidates.map(c => c.ticker), ['AAPL'])
  })

  test('빈 입력은 null', async () => {
    assert.equal(await m.resolveOptimizerInput('  ', 'KR', {}, fakeDeps()), null)
  })
})

describe('칩 상태', () => {
  test('늦게 온 응답은 자기 칩만 고친다 — 앞의 확인이 버려지지 않는다', () => {
    let chips = m.addChip([], 'AAPL', 1)
    chips = m.addChip(chips, 'MSFT', 2)
    // MSFT 확인이 먼저 끝나고 AAPL 이 나중에 끝난다 (예전: 최신 요청만 반영 → AAPL 이 버려졌다)
    chips = m.settleChip(chips, 2, { status: 'ok', ticker: 'MSFT' })
    chips = m.settleChip(chips, 1, { status: 'ok', ticker: 'AAPL' })
    assert.deepEqual(m.confirmedTickers(chips), ['AAPL', 'MSFT'])
  })

  test('확인 중인 칩이 있으면 실행할 수 없다 — 칩과 요청이 어긋나지 않는다 (Q-25)', () => {
    let chips = m.addChip([], 'AAPL', 1)
    chips = m.settleChip(chips, 1, { status: 'ok', ticker: 'AAPL' })
    chips = m.addChip(chips, 'MSFT', 2)                       // blur 로 막 추가된 칩
    assert.deepEqual(m.confirmedTickers(chips), ['AAPL'])
    assert.match(m.runBlocker(chips), /확인하는 중/)
    chips = m.settleChip(chips, 2, { status: 'ok', ticker: 'MSFT' })
    assert.equal(m.runBlocker(chips), null)
    assert.deepEqual(m.confirmedTickers(chips), ['AAPL', 'MSFT'])
  })

  test('확정 칩이 2개 미만이면 실행할 수 없다', () => {
    assert.match(m.runBlocker([]), /2개 이상/)
    let chips = m.addChip([], 'AAPL', 1)
    chips = m.settleChip(chips, 1, { status: 'ok', ticker: 'AAPL' })
    chips = m.addChip(chips, 'XXXX', 2)
    chips = m.settleChip(chips, 2, { status: 'error', message: '시장에 존재하지 않는 종목입니다.' })
    assert.match(m.runBlocker(chips), /지금 1개/)
    // 오류 칩은 요청에 들어가지 않는다
    assert.deepEqual(m.confirmedTickers(chips), ['AAPL'])
  })

  test('오류는 칩마다 남는다 — 마지막 것만 보이지 않는다', () => {
    let chips = m.addChip([], '삼성전쟈', 1)
    chips = m.addChip(chips, 'QQQQQ', 2)
    chips = m.settleChip(chips, 1, { status: 'error', message: 'a' })
    chips = m.settleChip(chips, 2, { status: 'error', message: 'b' })
    assert.deepEqual(chips.filter(c => c.status === 'error').map(c => c.message), ['a', 'b'])
  })

  test('같은 종목으로 풀린 칩(삼성전자 · 005930)은 하나만 남는다', () => {
    let chips = m.addChip([], '삼성전자', 1)
    chips = m.settleChip(chips, 1, { status: 'ok', ticker: '005930.KS' })
    chips = m.addChip(chips, '005930', 2)
    chips = m.settleChip(chips, 2, { status: 'ok', ticker: '005930.KS' })
    assert.equal(chips.length, 1)
    // 같은 입력을 다시 넣으면 칩을 만들지 않는다
    assert.equal(m.addChip(chips, ' 005930.ks ', 3).length, 1)
  })

  test('지운 칩의 늦은 응답은 버린다', () => {
    let chips = m.addChip([], 'AAPL', 1)
    chips = m.removeChip(chips, 1)
    assert.deepEqual(m.settleChip(chips, 1, { status: 'ok', ticker: 'AAPL' }), [])
  })

  test('후보를 고르면 그 칩이 확정된다', () => {
    let chips = m.addChip([], '삼성', 1)
    chips = m.settleChip(chips, 1, { status: 'error', message: 'x', candidates: KR_LISTED.slice(0, 2) })
    chips = m.pickCandidate(chips, 1, KR_LISTED[0])
    assert.deepEqual(m.confirmedTickers(chips), ['005930.KS'])
    assert.equal(chips[0].candidates, undefined)
    // 고른 칩은 친 글자('삼성')가 아니라 고른 종목의 이름으로 보인다
    assert.equal(m.chipLabel(chips[0], {}), '삼성전자')
  })

  test('칩 이름 — 사전이 안 와도 검색이 준 이름, 사전이 오면 사전', () => {
    let chips = m.addChip([], '삼성전자', 1)
    assert.equal(m.chipLabel(chips[0], {}), '삼성전자')               // 확인 중: 친 그대로
    chips = m.settleChip(chips, 1, { status: 'ok', ticker: '005930.KS', name: '삼성전자' })
    assert.equal(m.chipLabel(chips[0], {}), '삼성전자')
    assert.equal(m.chipLabel(chips[0], { '005930.KS': '삼성전자(사전)' }), '삼성전자(사전)')
    chips = m.settleChip(m.addChip([], 'aapl', 2), 2, { status: 'ok', ticker: 'AAPL', name: 'Apple Inc. - Common Stock' })
    assert.equal(m.chipLabel(chips[0], {}), 'AAPL', 'US chips show the ticker, not the long listing name')
  })

  test('불러온 보유는 확정 칩이고 중복이 없다', () => {
    const chips = m.chipsFromTickers(['AAPL', 'msft', 'AAPL'], 10)
    assert.deepEqual(chips.map(c => [c.id, c.ticker, c.status]), [[10, 'AAPL', 'ok'], [11, 'MSFT', 'ok']])
  })
})
