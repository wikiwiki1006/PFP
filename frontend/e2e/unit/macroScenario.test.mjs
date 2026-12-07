/**
 * 시장별 프리셋·매크로 링크·직접 시나리오 결과 형식 — `lib/macroScenario.ts` (ISSUES Q-26 · Q-15).
 *
 * 2026-11-22 화면: 한국 매크로 프리셋이 미국과 같은 목록("Fed 긴축 충격" "부채 한도 위기"),
 * 렌즈 '매크로 링크' 가 Fed·FRED·BLS·FedWatch, 한국 종목 입력 예시가 `005930.KS`.
 *
 * (예전에는 `lib/macroScenario.ts` 가 `./suggestions` 를 확장자 없이 불러 resolve 훅이 필요했다 — 남겨 둬도 무해하다.)
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let M
before(async () => {
  resolveExtensionlessTs()
  M = await import('../../src/lib/macroScenario.ts')
})

const US_ONLY = /\bFed\b|FOMC|부채 한도|FRED|BLS|BEA|FedWatch|Treasury/i
const US_HOSTS = /federalreserve\.gov|stlouisfed\.org|bls\.gov|bea\.gov|cmegroup\.com|treasury\.gov|cboe\.com/

describe('프리셋', () => {
  test('한국 프리셋에 미국 전용 사건이 없다', () => {
    const kr = M.scenarioPresets('KR')
    assert.ok(kr.length >= 6)
    for (const p of kr) {
      assert.doesNotMatch(p.label, US_ONLY, p.label)
      assert.ok(p.event.length > 40, `${p.label} 설명이 비었다`)
    }
    const labels = kr.map(p => p.label)
    for (const want of ['한국은행 금리 인상', '한국은행 금리 인하', '원화 급락', '반도체 수출 급감', '중국 경기 둔화', '부동산 PF 위기']) {
      assert.ok(labels.includes(want), `빠짐: ${want}`)
    }
  })

  test('미국 프리셋은 예전 목록 그대로', () => {
    const us = M.scenarioPresets('US').map(p => p.label)
    assert.ok(us.includes('Fed 긴축 충격'))
    assert.ok(us.includes('부채 한도 위기'))
  })

  test('라벨·이벤트가 시장 안에서 겹치지 않는다 (선택 표시가 이벤트 문장으로 갈린다)', () => {
    for (const m of ['US', 'KR']) {
      const ps = M.scenarioPresets(m)
      assert.equal(new Set(ps.map(p => p.label)).size, ps.length)
      assert.equal(new Set(ps.map(p => p.event)).size, ps.length)
    }
  })
})

describe('매크로 링크', () => {
  test('한국 링크는 한국 기관, 미국 전용 주소가 없다', () => {
    const items = M.macroLinks('KR').flatMap(g => g.items)
    assert.ok(items.length >= 9)
    for (const it of items) {
      assert.match(it.href, /^https:\/\//, it.label)
      assert.doesNotMatch(it.href, US_HOSTS, it.label)
      assert.doesNotMatch(it.label, US_ONLY, it.label)
    }
    const hrefs = items.map(i => i.href).join(' ')
    for (const host of ['ecos.bok.or.kr', 'bok.or.kr/portal/singl/crncyPolicyDrcMtg', 'kosis.kr', 'data.krx.co.kr', 'kofia']) {
      assert.ok(hrefs.includes(host), `빠짐: ${host}`)
    }
  })

  test('미국 링크는 예전 그대로', () => {
    const hrefs = M.macroLinks('US').flatMap(g => g.items).map(i => i.href).join(' ')
    assert.match(hrefs, /federalreserve\.gov/)
    assert.match(hrefs, /fred\.stlouisfed\.org/)
  })
})

describe('직접 시나리오 결과 형식 (2026-12-08 — 산업·요인 설명만)', () => {
  test('지금 형식 · 서버가 걸러 낸 옛 기록만 그린다', () => {
    assert.equal(M.DIRECT_SCENARIO_KIND, 'direct')
    assert.ok(M.isShowableDirectResult({ event: 'e', agents: [], scenario_kind: 'direct' }))
    assert.ok(M.isShowableDirectResult({ event: 'e', agents: [{ id: 1 }], legacy_trimmed: true }))
  })

  test('표지 없는 옛 결과(투자 전략·종목별 영향·최종 판정 포함)는 되살리지 않는다', () => {
    const old = { event: 'e', agents: [{ id: 6 }, { id: 8 }, { id: 9 }], verdict_cards: [{}], ticker_impacts: [{}] }
    assert.equal(M.isShowableDirectResult(old), false)
    assert.equal(M.isShowableDirectResult({ ...old, portfolio_actions: [] }), false)
    assert.equal(M.isShowableDirectResult({ scenario_kind: 'direct' }), false, 'agents 없는 값')
    assert.equal(M.isShowableDirectResult(null), false)
    assert.equal(M.isShowableDirectResult('direct'), false)
  })

  test('종목 입력 도우미는 없다 (화면·API 에서 종목 입력을 없앴다)', () => {
    for (const k of ['parseScenarioTickers', 'currentToken', 'replaceCurrentToken', 'holdingsToInput']) {
      assert.equal(M[k], undefined, k)
    }
  })

  test('옛 기록 안내는 무엇이 빠졌는지 말한다', () => {
    for (const w of ['투자 전략', '종목별 영향', '최종 판정']) assert.ok(M.LEGACY_TRIMMED_NOTICE.includes(w), w)
  })
})
