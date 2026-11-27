/**
 * 종목 상세 계산값 칸의 기준일 — `components/timing/asOf.ts` 의 `detailLag` · `lagText`.
 *
 * 2026-11-25 적대적 검토(rules-ui:5): 11-24 봉이 없는 동안 헤더는 11-24 공식 종가였고 위험 지표
 * 칸만 '11/23 종가 기준' 이라고 적었다. 같은 11-23 종가로 잰 성과표(1W·1M·YTD·52주)와 하단 바
 * (퀀트·국면·패닉·VaR)는 아무 표시 없이 최신처럼 보였다. 서버가 주는 칸별 기준일
 * (stats_as_of · quant_as_of · perf_as_of)과 빠진 세션(missing_date)으로 칸마다 적는다.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import { asOfLabel, detailLag, lagText } from '../../src/components/timing/asOf.ts'

// 02:50 KST — 야후 일봉에 11-24 가 없다 (R-1). 헤더는 공식 종가, 나머지는 11-23 까지.
const behind = {
  behind: true, expected_date: '2026-11-24', missing_date: '2026-11-24',
  last_date: '2026-11-23', price_as_of: '2026-11-24',
  stats_as_of: '2026-11-23', quant_as_of: '2026-11-23', perf_as_of: '2026-11-23',
}

describe('뒤처진 상세 — 칸마다 그 앞 세션 기준이라고 적는다', () => {
  for (const key of ['stats_as_of', 'quant_as_of', 'perf_as_of']) {
    test(key, () => {
      const l = detailLag(behind, key)
      assert.equal(l.kind, 'lag')
      assert.equal(l.day, '2026-11-23')
      assert.match(l.title, /2026-11-24/)
    })
  }
  test('문장', () => {
    assert.equal(lagText('성과는', detailLag(behind, 'perf_as_of')), '성과는 11/23 종가 기준')
    assert.equal(lagText('퀀트·국면·패닉·VaR 는', detailLag(behind, 'quant_as_of')),
                 '퀀트·국면·패닉·VaR 는 11/23 종가 기준')
  })
})

describe('구멍 — 최신 봉은 있는데 확정 세션 하나가 빠졌다', () => {
  // 10:00 KST: 5일 일봉이 11-24 를 빼고 11-25 장중 행만 줬다 (검토 correctness:1)
  const hole = {
    behind: true, expected_date: '2026-11-24', missing_date: '2026-11-24',
    last_date: '2026-11-25', price_as_of: '2026-11-25',
    stats_as_of: '2026-11-25', quant_as_of: '2026-11-25', perf_as_of: '2026-11-25',
  }
  test('위험 지표·퀀트는 그 세션을 빼고 계산했다고 적는다', () => {
    const l = detailLag(hole, 'stats_as_of')
    assert.equal(l.kind, 'hole')
    assert.equal(l.day, '2026-11-24')
    assert.equal(lagText('변동성·RSI·평균 거래량은', l), '변동성·RSI·평균 거래량은 11/24 세션을 빼고 계산')
    assert.equal(detailLag(hole, 'quant_as_of').kind, 'hole')
  })
  test('성과표는 양 끝 종가만 쓰므로 구멍 표지를 달지 않는다 (hole: false)', () => {
    assert.equal(detailLag(hole, 'perf_as_of', { hole: false }), null)
  })
})

describe('최신·모름', () => {
  test('최신이면 어느 칸도 표지가 없다', () => {
    const fresh = { behind: false, expected_date: '2026-11-24', last_date: '2026-11-24',
                    stats_as_of: '2026-11-24', quant_as_of: '2026-11-24', perf_as_of: '2026-11-24' }
    for (const key of ['stats_as_of', 'quant_as_of', 'perf_as_of']) assert.equal(detailLag(fresh, key), null)
  })
  test('뒤처지지 않았어도 옛 본문의 퀀트(다시 못 잰 값)는 그 날짜를 적는다', () => {
    const l = detailLag({ behind: false, last_date: '2026-11-24', stats_as_of: '2026-11-24',
                          quant_as_of: '2026-11-23' }, 'quant_as_of')
    assert.equal(l.kind, 'lag')
    assert.equal(l.day, '2026-11-23')
  })
  test('옛 응답·빈 값', () => {
    assert.equal(detailLag(undefined, 'stats_as_of'), null)
    assert.equal(detailLag({ ok: true }, 'perf_as_of'), null)
  })
})

describe('패널 표지 — 확정 세션이 없는 자산', () => {
  test('behind=false 라도 expected_as_of 가 없으면 "마지막으로 끝난 세션" 이라고 하지 않는다', () => {
    // 암호화폐·환율: 서버는 behind=false · expected_as_of=null 을 준다 (market_data.data_freshness)
    const l = asOfLabel({ as_of: '2026-11-25', expected_as_of: null, behind: false })
    assert.equal(l.text, '11/25 종가 기준')
    assert.doesNotMatch(l.title, /마지막으로 끝난 세션/)
  })
})
