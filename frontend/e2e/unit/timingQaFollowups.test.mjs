/**
 * 매매 타이밍 운영 QA (2026-11-30) 후속 — 화면 쪽 순수 함수.
 *
 *  · 6자리 코드는 검색에 없어도 서버의 종목 확인으로 .KS/.KQ 를 붙인다 — 예전에는 '069500' 을
 *    그대로 보내 "069500 데이터 없음" 이었다 (`resolveTickerInput` 의 `exists`)
 *  · 국면 패널은 고른 기간이 아니라 **실제 시작일**을 적는다 — '5년 기간 내 비율' 이 2년치였다
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import { resolveTickerInput } from '../../src/lib/suggestions.ts'
import { regimeRangeLabel, spanText } from '../../src/components/timing/regimeRange.ts'

const noSearch = async () => []

describe('6자리 코드 — 서버 종목 확인', () => {
  test('검색이 비어도 확인이 접미사를 붙인다', async () => {
    const asked = []
    const exists = async c => { asked.push(c); return { ticker: '069500.KS', exists: true, name: 'KODEX 200' } }
    const r = await resolveTickerInput('069500', {}, [], noSearch, exists)
    assert.deepEqual(r, { kind: 'ticker', ticker: '069500.KS', name: 'KODEX 200' })
    assert.deepEqual(asked, ['069500'])
  })
  test('없다고 하거나 실패하면 입력 그대로 (서버가 이유를 말한다)', async () => {
    const no = async () => ({ ticker: '999999', exists: false, name: null })
    assert.deepEqual(await resolveTickerInput('999999', {}, [], noSearch, no), { kind: 'ticker', ticker: '999999' })
    const boom = async () => { throw new Error('503') }
    assert.deepEqual(await resolveTickerInput('999999', {}, [], noSearch, boom), { kind: 'ticker', ticker: '999999' })
  })
  test('다른 코드로 답하면 쓰지 않는다', async () => {
    const other = async () => ({ ticker: '005930.KS', exists: true, name: '삼성전자' })
    assert.deepEqual(await resolveTickerInput('069500', {}, [], noSearch, other), { kind: 'ticker', ticker: '069500' })
  })
  test('코드 모양이 아니면 확인을 부르지 않는다', async () => {
    const exists = async () => { throw new Error('불렸다') }
    assert.deepEqual(await resolveTickerInput('aapl', {}, [], noSearch, exists), { kind: 'ticker', ticker: 'AAPL' })
  })
  test('검색이 찾으면 확인까지 가지 않는다', async () => {
    const exists = async () => { throw new Error('불렸다') }
    const search = async () => [{ ticker: '069500.KS', name: 'KODEX 200' }]
    assert.deepEqual(await resolveTickerInput('069500', {}, [], search, exists),
      { kind: 'ticker', ticker: '069500.KS', name: 'KODEX 200' })
  })
})

describe('국면 기간 라벨', () => {
  test('데이터가 요청보다 짧으면 실제 시작일과 길이를 적는다', () => {
    const r = regimeRangeLabel(5, '2024-10-08', true, '2026-11-27')
    assert.equal(r.short, true)
    assert.match(r.text, /^2024\.10\.08부터 비율 \(약 2\.1년\)/)
    assert.doesNotMatch(r.text, /5년 기간 내 비율/)
  })
  test('짧지 않아도 시작일은 적는다', () => {
    const r = regimeRangeLabel(1, '2025-11-28', false, '2026-11-27')
    assert.equal(r.text, '2025.11.28부터 1년 비율')
    assert.equal(r.short, false)
  })
  test('시작일을 모르면 예전 문구', () => {
    assert.equal(regimeRangeLabel(3, null, null, null).text, '3년 기간 내 비율')
  })
  test('길이 표기', () => {
    assert.equal(spanText('2026-05-01', '2026-11-27'), '약 7개월')
    assert.equal(spanText('2024-10-08', '2026-11-27'), '약 2.1년')
    assert.equal(spanText('2026-11-27', '2026-01-01'), null)
  })
})

// ── 2026-11-30 검증 후속 ─────────────────────────────────────────────────────
import { likelySignedIn, SIGNED_IN_HINT_KEY } from '../../src/lib/authHint.ts'

function store(entries) {
  const keys = Object.keys(entries)
  return { length: keys.length, key: i => keys[i] ?? null, getItem: k => (k in entries ? entries[k] : null) }
}

describe('첫 요청이 세션 복원을 기다릴지 (lib/authHint)', () => {
  test('비로그인 방문자는 기다리지 않는다', () => {
    assert.equal(likelySignedIn([store({}), store({ 'pfp:market': 'KR' })]), false)
  })
  test('Firebase 가 저장한 사용자가 있으면 기다린다 (local · session 어느 쪽이든)', () => {
    assert.equal(likelySignedIn([store({}), store({ 'firebase:authUser:AIza:[DEFAULT]': '{"uid":"u"}' })]), true)
  })
  test('앱 표식만 있어도 기다린다', () => {
    assert.equal(likelySignedIn([store({ [SIGNED_IN_HINT_KEY]: '1' })]), true)
  })
  test('저장소를 못 읽으면 표식 없음', () => {
    const broken = { get length() { throw new Error('denied') }, key: () => null, getItem: () => { throw new Error('denied') } }
    assert.equal(likelySignedIn([broken, null, undefined]), false)
  })
})

describe('영숫자 새 코드 (0043B0)', () => {
  test('검색 결과의 코드와 정확히 같으면 고른다 (대소문자 무관)', async () => {
    const search = async () => [{ ticker: '0043B0.KS', name: 'TIGER 테스트' }, { ticker: '004370.KS', name: '농심' }]
    assert.deepEqual(await resolveTickerInput('0043b0', {}, [], search),
      { kind: 'ticker', ticker: '0043B0.KS', name: 'TIGER 테스트' })
  })
  test('사전에 있으면 접미사를 붙인다', async () => {
    assert.deepEqual(await resolveTickerInput('0043B0', { '0043B0.KS': 'TIGER 테스트' }, [], noSearch),
      { kind: 'ticker', ticker: '0043B0.KS', name: 'TIGER 테스트' })
  })
  test('검색에 없으면 서버 확인으로 푼다', async () => {
    const exists = async c => ({ ticker: `${c}.KS`, exists: true, name: 'TIGER 테스트' })
    assert.deepEqual(await resolveTickerInput('0043b0', {}, [], noSearch, exists),
      { kind: 'ticker', ticker: '0043B0.KS', name: 'TIGER 테스트' })
  })
})

