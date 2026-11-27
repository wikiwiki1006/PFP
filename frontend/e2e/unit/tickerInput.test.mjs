/**
 * 국면·페어·매매신호·종목 상세 입력칸의 해석 — `lib/suggestions.ts`
 * `resolveLocally` · `resolveTickerInput` (ISSUES Q-12), 4xx 재시도 금지 —
 * `lib/queryRetry.ts`, 섹터 한글 — `lib/sectors.ts`, 종목 상세 라벨 —
 * `lib/tickerDetailLabels.ts` (Q-11, D-2).
 *
 * 국면·페어 입력은 사전 이름과 정확히 같거나 접미사 붙은 티커만 받았다 —
 * `000660` 은 "데이터를 불러올 수 없습니다", `삼성` 은 페어에서 "삼성 는 현재 선택한
 * 시장의 종목이 아닙니다". 상단 검색은 둘 다 푼다. 같은 규칙을 여기서 잰다.
 *
 * 검색은 진짜 API 대신 기록하는 가짜를 넘긴다 — 몇 번 불렸는지가 곧 공급원 비용이다.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import { resolveLocally, resolveTickerInput } from '../../src/lib/suggestions.ts'
import { httpStatus, retryUnlessClientError } from '../../src/lib/queryRetry.ts'
import { toKoSector } from '../../src/lib/sectors.ts'
import { panicRows, ohlcAdjustedBadge, PANIC_SCALE_NOTE } from '../../src/lib/tickerDetailLabels.ts'

const s = (ticker, name) => ({ ticker, name })
const NAMES = {
  '005930.KS': '삼성전자', '000660.KS': 'SK하이닉스', '247540.KQ': '에코프로비엠', '035420.KS': 'NAVER',
}

function fakeSearch(table) {
  const calls = []
  const fn = async (q) => { calls.push(q); if (table instanceof Error) throw table; return table[q] ?? [] }
  fn.calls = calls
  return fn
}

describe('resolveLocally — 손에 있는 것으로 정확히', () => {
  test('6자리 코드는 사전에서 .KS/.KQ 를 찾아 붙인다', () => {
    assert.equal(resolveLocally('000660', NAMES)?.ticker, '000660.KS')
    assert.equal(resolveLocally('247540', NAMES)?.ticker, '247540.KQ')
  })
  test('사전에 없는 코드는 짐작하지 않는다 (코스닥에 .KS 를 붙이면 없는 종목)', () => {
    assert.equal(resolveLocally('123456', NAMES), null)
  })
  test('정확한 이름 · 대소문자 무시', () => {
    assert.equal(resolveLocally('삼성전자', NAMES)?.ticker, '005930.KS')
    assert.equal(resolveLocally('naver', NAMES)?.ticker, '035420.KS')
  })
  test('부분 이름은 풀지 않는다 — 삼성 은 사용자가 고른다', () => {
    assert.equal(resolveLocally('삼성', NAMES), null)
  })
  test('받아 둔 목록에 정확히 같은 항목이 있으면 그것', () => {
    assert.equal(resolveLocally('aapl', {}, [s('AAPL', 'Apple Inc.')])?.ticker, 'AAPL')
  })
  test('빈 입력은 null', () => {
    assert.equal(resolveLocally('   ', NAMES), null)
  })
})

describe('resolveTickerInput — 목록이 안 보일 때의 Enter', () => {
  test('코드는 서버를 부르지 않고 푼다', async () => {
    const search = fakeSearch({})
    assert.deepEqual(await resolveTickerInput('000660', NAMES, [], search),
      { kind: 'ticker', ticker: '000660.KS', name: 'SK하이닉스' })
    assert.equal(search.calls.length, 0)
  })

  test('사전에 없는 코드는 상단 검색과 같은 검색으로', async () => {
    const search = fakeSearch({ '000270': [s('000270.KS', '기아')] })
    const r = await resolveTickerInput('000270', NAMES, [], search)
    assert.deepEqual(r, { kind: 'ticker', ticker: '000270.KS', name: '기아' })
  })

  test('후보만 있으면 고르게 한다 — 첫 줄을 몰래 고르지 않는다', async () => {
    const items = [s('005930.KS', '삼성전자'), s('028260.KS', '삼성물산')]
    const r = await resolveTickerInput('삼성', NAMES, [], fakeSearch({ 삼성: items }))
    assert.deepEqual(r, { kind: 'choose', items })
  })

  test('미국 티커는 검색의 정확한 항목으로', async () => {
    const r = await resolveTickerInput('ko', {}, [], fakeSearch({ ko: [s('KO', 'Coca-Cola'), s('KOD', 'Kodiak')] }))
    assert.deepEqual(r, { kind: 'ticker', ticker: 'KO', name: 'Coca-Cola' })
  })

  test('후보가 없으면(지수·목록 밖 심볼) 입력을 대문자 티커로 — 서버가 이유를 말한다', async () => {
    assert.deepEqual(await resolveTickerInput('^ks11', {}, [], fakeSearch({})), { kind: 'ticker', ticker: '^KS11' })
  })

  test('검색이 실패해도 입력을 그대로 보낸다 (조용히 멈추지 않는다)', async () => {
    const r = await resolveTickerInput('BTC-USD', {}, [], fakeSearch(new Error('network')))
    assert.deepEqual(r, { kind: 'ticker', ticker: 'BTC-USD' })
  })

  test('빈 입력은 null — 요청도 없다', async () => {
    const search = fakeSearch({})
    assert.equal(await resolveTickerInput('  ', NAMES, [], search), null)
    assert.equal(search.calls.length, 0)
  })
})

describe('retryUnlessClientError — 틀린 요청은 다시 보내지 않는다', () => {
  const err = (status) => Object.assign(new Error('x'), { response: { status } })
  test('4xx 는 첫 실패에서 멈춘다 (공급원 한도를 쓰지 않는다)', () => {
    for (const st of [400, 404, 422, 429]) assert.equal(retryUnlessClientError(0, err(st)), false, String(st))
  })
  test('5xx · 응답 없음은 앱 기본값처럼 한 번만 더', () => {
    assert.equal(retryUnlessClientError(0, err(503)), true)
    assert.equal(retryUnlessClientError(1, err(503)), false)
    assert.equal(retryUnlessClientError(0, new Error('Network Error')), true)
  })
  test('httpStatus', () => {
    assert.equal(httpStatus(err(400)), 400)
    assert.equal(httpStatus(new Error('x')), null)
    assert.equal(httpStatus(null), null)
  })
})

describe('toKoSector — 두 시장 모두 한글', () => {
  test('야후 표기와 GICS 표기 둘 다', () => {
    assert.equal(toKoSector('Technology'), '기술')
    assert.equal(toKoSector('Information Technology'), '기술')
    assert.equal(toKoSector('Consumer Cyclical'), '경기소비재')
    assert.equal(toKoSector('Consumer Discretionary'), '경기소비재')
    assert.equal(toKoSector('Health Care'), '헬스케어')
  })
  test('모르는 값은 지어내지 않고 그대로, 빈 값은 빈 문자열', () => {
    assert.equal(toKoSector('미분류'), '미분류')
    assert.equal(toKoSector(''), '')
    assert.equal(toKoSector(null), '')
  })
})

describe('panicRows — 패닉 구성 요소는 점수다 (Q-11)', () => {
  test('라벨마다 "점수" 가 붙는다', () => {
    const rows = panicRows({ rsi: 68, drawdown: 87, vs_52w_high: 0, volume: 100, volatility: 55 })
    assert.deepEqual(rows.map(r => [r.label, r.value]), [
      ['RSI 점수', 68], ['낙폭 점수', 87], ['52주 고점 점수', 0], ['거래량 점수', 100], ['변동성 점수', 55],
    ])
    for (const r of rows) assert.match(r.title, /0–100/)
  })
  test('0 은 값이고, 없는 값은 줄을 빼지 0 으로 그리지 않는다', () => {
    const rows = panicRows({ rsi: null, drawdown: 0 })
    assert.deepEqual(rows.map(r => [r.key, r.value]), [['drawdown', 0]])
  })
  test('키 이름이 바뀌어도(rsi14) 같은 라벨, 모르는 키는 숨기지 않는다', () => {
    const rows = panicRows({ rsi14: 53, new_thing: 40 })
    assert.deepEqual(rows.map(r => r.label), ['RSI 점수', 'new_thing 점수'])
  })
  test('없으면 빈 목록', () => {
    assert.deepEqual(panicRows(undefined), [])
    assert.deepEqual(panicRows({}), [])
  })
  test('척도 안내 문구', () => {
    assert.match(PANIC_SCALE_NOTE, /높을수록 공포가 적음/)
  })
})

describe('ohlcAdjustedBadge — 수정주가 표지 (D-2)', () => {
  test('서버가 수정주가라고 말할 때만', () => {
    assert.equal(ohlcAdjustedBadge(true)?.text, '수정주가')
    assert.equal(ohlcAdjustedBadge(false), null)
  })
  test('필드가 없으면(옛 응답) 단정하지 않는다', () => {
    assert.equal(ohlcAdjustedBadge(undefined), null)
    assert.equal(ohlcAdjustedBadge(null), null)
  })
})
