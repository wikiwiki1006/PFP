/**
 * BL 사전분포 표시 — `lib/optimizerPrior.ts` (ISSUES Q-24).
 *
 * 화면은 'AI 뷰 반영' 의 출발점이 표준(기준 지수 대비 베타)과 달랐을 때만 주의 색으로
 * 말하고, 모르면 아무것도 단정하지 않는다. 세션에 남은 옛 결과(시총 가중 · 과거 평균)도
 * 계속 읽힌다. 계산식(무위험 + 베타 × 위험프리미엄 · δ)은 라벨에 싣지 않는다 (운영자 요청 2026-12-02).
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { priorSummary, posteriorNote } from '../../src/lib/optimizerPrior.ts'

const base = {
  method: 'market_implied', weights_source: 'market_cap', weights_reason: null,
  market_weights: { A: 0.6, B: 0.4 }, missing_market_cap: [],
  risk_aversion: 2.1623, risk_aversion_source: 'benchmark', risk_aversion_reason: null,
  risk_free_rate: 0.04, returns: { A: 0.3, B: 0.2 }, benchmark: '^KS11', benchmark_label: '코스피',
  notes: [],
}

const capm = {
  method: 'capm', beta_source: 'benchmark', beta_reason: null, beta_days: 726,
  betas: { A: 1.2, B: 0.8 }, adjusted_betas: { A: 1.134, B: 0.866 }, equity_risk_premium: 0.055,
  risk_free_rate: 0.04, returns: { A: 0.1024, B: 0.0876 }, benchmark: '^KS11', benchmark_label: '코스피',
  notes: [],
}

test('표준 사전분포 — 기준 지수 대비 균형수익률, 계산식은 싣지 않는다', () => {
  assert.deepEqual(priorSummary(capm), { label: '균형수익률', fallback: false })
})

test('지수 대비 베타를 못 쟀으면 입력 종목끼리 비교했다고 말하고 주의 표시', () => {
  const s = priorSummary({ ...capm, beta_source: 'basket', beta_reason: 'no_benchmark' })
  assert.match(s.label, /입력한 종목끼리/)
  assert.equal(s.fallback, true)
})

test('베타 계산이 실패했으면 모든 종목 같은 값이라고 말한다', () => {
  const s = priorSummary({ ...capm, method: 'flat_premium', beta_source: null })
  assert.equal(s.label, '모든 종목 같은 균형수익률')
  assert.equal(s.fallback, true)
})

test('옛 결과(시가총액 가중) — 표준이면 주의 표시 없음', () => {
  assert.deepEqual(priorSummary(base), { label: '시가총액 가중 균형수익률', fallback: false })
})

test('옛 결과: 시총을 못 구하면 동일 비중이고 주의 표시', () => {
  const s = priorSummary({ ...base, weights_source: 'equal_weight', weights_reason: 'missing_market_cap' })
  assert.equal(s.label, '동일 비중 균형수익률')
  assert.equal(s.fallback, true)
})

test('옛 결과: δ 가 관례값이면 주의 표시', () => {
  const s = priorSummary({ ...base, risk_aversion: 2.5, risk_aversion_source: 'default' })
  assert.equal(s.fallback, true)
})

test('옛 결과: 균형수익률 계산이 실패했으면 과거 평균이라고 말한다', () => {
  const s = priorSummary({ ...base, method: 'historical_mean' })
  assert.match(s.label, /^과거 평균 수익률/)
  assert.equal(s.fallback, true)
})

test('필드가 없는 옛 결과는 단정하지 않는다', () => {
  assert.equal(priorSummary(undefined), null)
  assert.equal(priorSummary(null), null)
  assert.equal(priorSummary({ ...base, method: 'something-new' }), null)
})

test('사후수익이 BL 결합이 아니면 안내한다', () => {
  assert.equal(posteriorNote('black_litterman'), null)
  assert.equal(posteriorNote(undefined), null)
  assert.match(posteriorNote('equilibrium_prior'), /균형수익률 그대로/)
  assert.match(posteriorNote('historical_mean'), /과거 평균/)
})
