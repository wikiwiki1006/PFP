/**
 * 시장별 프리셋·매크로 링크·분석 대상 입력 — `lib/macroScenario.ts` (ISSUES Q-26 · Q-15).
 *
 * 2026-11-22 화면: 한국 매크로 프리셋이 미국과 같은 목록("Fed 긴축 충격" "부채 한도 위기"),
 * 렌즈 '매크로 링크' 가 Fed·FRED·BLS·FedWatch, 한국 종목 입력 예시가 `005930.KS`.
 *
 * `lib/macroScenario.ts` 는 `./suggestions` 를 확장자 없이 부른다 → resolve 훅 뒤 동적 import.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let M
before(async () => {
  resolveExtensionlessTs()
  M = await import('../../src/lib/macroScenario.ts')
})

const NAMES = {
  '005930.KS': '삼성전자', '000660.KS': 'SK하이닉스', '035420.KS': 'NAVER', '247540.KQ': '에코프로비엠',
}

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

describe('분석 대상 종목 입력', () => {
  test('미국: 쉼표·공백 구분, 대문자, 중복 제거', () => {
    assert.deepEqual(M.parseScenarioTickers('aapl, msft  nvda,AAPL', 'US', {}), { tickers: ['AAPL', 'MSFT', 'NVDA'], unresolved: [] })
  })

  test('한국: 이름을 코드로 — 예시 그대로 치면 그대로 풀린다', () => {
    assert.deepEqual(M.parseScenarioTickers('삼성전자, SK하이닉스', 'KR', NAMES), { tickers: ['005930.KS', '000660.KS'], unresolved: [] })
  })

  test('한국: 공백 구분 · 6자리 코드 · 접미사 코드 · 대소문자', () => {
    assert.deepEqual(
      M.parseScenarioTickers('삼성전자 sk하이닉스\n247540, 035420.ks', 'KR', NAMES),
      { tickers: ['005930.KS', '000660.KS', '247540.KQ', '035420.KS'], unresolved: [] },
    )
  })

  test('한국: 못 찾은 조각은 버리지 않고 그대로 보내며 알린다 (부분 일치로 고르지 않는다)', () => {
    assert.deepEqual(M.parseScenarioTickers('삼성, NAVER', 'KR', NAMES), { tickers: ['삼성', '035420.KS'], unresolved: ['삼성'] })
  })

  test('빈 입력', () => {
    assert.deepEqual(M.parseScenarioTickers('  ,  ', 'KR', NAMES), { tickers: [], unresolved: [] })
    assert.deepEqual(M.parseScenarioTickers('', 'US', {}), { tickers: [], unresolved: [] })
  })
})
