/**
 * 시장 시나리오 — 매주 만든 프리셋 해석 · 분석 대상 칸의 '지금 치는 조각' · 보유 종목 불러오기
 * (`lib/macroScenario.ts`, 운영자 요청 2026-12-01).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let M
before(async () => {
  resolveExtensionlessTs()
  M = await import('../../src/lib/macroScenario.ts')
})

const gen = (market, over = {}) => ({
  market, source: 'generated', week_of: '2026-11-30', week_label: '12월 1주차',
  generated_at: '2026-11-30T00:05+09:00', current: true,
  presets: Array.from({ length: 8 }, (_, i) => ({
    title: `제목 ${i}`, description: `설명 ${i}`, prompt: `시나리오 문장 ${i}`, basis: `근거 ${i}`, as_of: '2026-11-28',
  })),
  ...over,
})

describe('주간 프리셋 해석', () => {
  test('만든 세트는 제목·문장·설명·근거로, 기준 주를 적는다', () => {
    const r = M.resolvePresets(gen('KR'), 'KR')
    assert.equal(r.source, 'generated')
    assert.equal(r.presets.length, 8)
    assert.deepEqual(r.presets[0], { label: '제목 0', event: '시나리오 문장 0', description: '설명 0', basis: '근거 0' })
    assert.equal(r.weekNote, '12월 1주차 주요 예상 시나리오')
  })

  test('지난 세트면 갱신 전이라고 적는다', () => {
    assert.equal(M.resolvePresets(gen('US', { current: false, week_label: '11월 4주차' }), 'US').weekNote,
      '11월 4주차 주요 예상 시나리오 · 이번 주 갱신 전')
  })

  test('서버가 기본이라 하거나 응답이 없으면 기본 8개', () => {
    for (const resp of [undefined, null, { ...gen('KR'), source: 'default', presets: null }]) {
      const r = M.resolvePresets(resp, 'KR')
      assert.equal(r.source, 'default')
      assert.deepEqual(r.presets, M.scenarioPresets('KR'))
      assert.equal(r.weekNote, null)
    }
  })

  test('다른 시장의 응답은 쓰지 않는다 (§2.1)', () => {
    const r = M.resolvePresets(gen('US'), 'KR')
    assert.equal(r.source, 'default')
    assert.deepEqual(r.presets, M.scenarioPresets('KR'))
  })
})

describe('분석 대상 칸의 마지막 조각', () => {
  test('한국: 쉼표 뒤만, 공백은 이름의 일부', () => {
    assert.equal(M.currentToken('삼성전자, SK하', 'KR'), 'SK하')
    assert.equal(M.currentToken('KODEX 2', 'KR'), 'KODEX 2')
    assert.equal(M.currentToken('삼성전자, ', 'KR'), '')
  })
  test('미국: 공백도 구분자', () => {
    assert.equal(M.currentToken('AAPL ms', 'US'), 'ms')
    assert.equal(M.currentToken('aapl,nv', 'US'), 'nv')
  })
  test('고르면 마지막 조각만 바꾸고 쉼표를 붙인다', () => {
    assert.equal(M.replaceCurrentToken('삼성전자, SK하', 'SK하이닉스', 'KR'), '삼성전자, SK하이닉스, ')
    assert.equal(M.replaceCurrentToken('삼성', '삼성전자', 'KR'), '삼성전자, ')
    assert.equal(M.replaceCurrentToken('AAPL ms', 'MSFT', 'US'), 'AAPL, MSFT, ')
    assert.equal(M.replaceCurrentToken(' ms', 'MSFT', 'US'), 'MSFT, ')
  })
  test('고른 결과는 파서가 그대로 티커로 푼다', () => {
    const names = { '005930.KS': '삼성전자', '000660.KS': 'SK하이닉스' }
    const raw = M.replaceCurrentToken('삼성전자, SK하', 'SK하이닉스', 'KR')
    assert.deepEqual(M.parseScenarioTickers(raw, 'KR', names), { tickers: ['005930.KS', '000660.KS'], unresolved: [] })
    assert.deepEqual(M.parseScenarioTickers(M.replaceCurrentToken('AAPL ms', 'MSFT', 'US'), 'US', {}),
      { tickers: ['AAPL', 'MSFT'], unresolved: [] })
  })
})

describe('보유 종목 불러오기', () => {
  test('한국은 이름, 현금 제외, 사전에 없는 이름도 되돌아간다', () => {
    const h = { '005930.KS': { name: '삼성전자' }, '373220.KS': { name: 'LG에너지솔루션' }, CASH: {} }
    const r = M.holdingsToInput(h, 'KR', { '005930.KS': '삼성전자' })
    assert.equal(r.text, '삼성전자, LG에너지솔루션')
    assert.equal(r.count, 2)
    const parsed = M.parseScenarioTickers(r.text, 'KR', { '005930.KS': '삼성전자', ...r.names })
    assert.deepEqual(parsed, { tickers: ['005930.KS', '373220.KS'], unresolved: [] })
  })
  test('미국은 티커', () => {
    const r = M.holdingsToInput({ AAPL: { name: 'Apple' }, nvda: {}, CASH: {} }, 'US', {})
    assert.equal(r.text, 'AAPL, NVDA')
    assert.equal(r.count, 2)
  })
  test('보유가 없으면 0개', () => {
    assert.equal(M.holdingsToInput({ CASH: {} }, 'KR', {}).count, 0)
  })
})
