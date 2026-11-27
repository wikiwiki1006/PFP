/**
 * 최적화 '리스크 지표 비교' 표 — `lib/optimizerRisk.ts`.
 *
 * 예전 표의 샤프 줄은 기대수익(사전 추정), 소르티노·칼마는 실현 수익이었다 — 한 표 안에서
 * 잣대가 섞였다. 이제 위 묶음은 전부 실현(같은 기간), 기대 샤프는 아래 묶음에 따로.
 * 값이 없으면 '—' 를 그릴 null 이다 (0 으로 메우지 않는다, CLAUDE §2.3).
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { RISK_ROWS, riskValue, realizedWindowLabel } from '../../src/lib/optimizerRisk.ts'

test('표의 샤프 줄은 실현 샤프 — 소르티노·칼마와 같은 실현 묶음', () => {
  const realized = RISK_ROWS.filter(r => r.group === 'realized').map(r => r.key)
  assert.ok(realized.includes('realized_sharpe_ratio'))
  assert.ok(realized.includes('sortino_ratio'))
  assert.ok(realized.includes('calmar_ratio'))
  // 기대수익으로 만든 카드 샤프는 실현 묶음에 없다
  assert.ok(!realized.includes('sharpe_ratio'))
  for (const r of RISK_ROWS.filter(r => r.group === 'realized')) {
    assert.match(r.basis, /^실현/, `${r.key} basis must say 실현`)
  }
})

test('기대 샤프는 따로, 기대라고 적힌다', () => {
  const expected = RISK_ROWS.filter(r => r.group === 'expected')
  assert.deepEqual(expected.map(r => r.key), ['sharpe_ratio'])
  assert.equal(expected[0].term, '기대 샤프')
  assert.match(expected[0].basis, /^기대/)
})

test('모르는 값은 null — 0 이 아니다', () => {
  assert.equal(riskValue(null, 'sortino_ratio'), null)
  assert.equal(riskValue({}, 'realized_sharpe_ratio'), null)
  assert.equal(riskValue({ realized_sharpe_ratio: null }, 'realized_sharpe_ratio'), null)
  assert.equal(riskValue({ calmar_ratio: Number.NaN }, 'calmar_ratio'), null)
  assert.equal(riskValue({ calmar_ratio: '1.2' }, 'calmar_ratio'), null)
  // 진짜 0 은 0 이다 (보합)
  assert.equal(riskValue({ realized_return: 0 }, 'realized_return'), 0)
})

test('형식 — 수익·변동성·MDD 는 %, 일간 CVaR 은 소수 둘째, 비율은 둘째 자리', () => {
  const row = k => RISK_ROWS.find(r => r.key === k)
  assert.equal(row('realized_return').fmt(0.1234), '12.3%')
  assert.equal(row('realized_volatility').fmt(0.2), '20.0%')
  assert.equal(row('max_drawdown').fmt(-0.315), '-31.5%')
  assert.equal(row('cvar_95').fmt(-0.0321), '-3.21%')
  assert.equal(row('realized_sharpe_ratio').fmt(1.234), '1.23')
  for (const r of RISK_ROWS) {
    for (const v of [-5, -0.5, 0, 0.5, 5]) {
      const n = r.norm(v)
      assert.ok(n >= 0 && n <= 1, `${r.key} norm(${v}) = ${n}`)
    }
  }
})

test('구간 문구 — 날짜와 거래일, 모르면 null', () => {
  assert.equal(realizedWindowLabel({ start: '2021-11-29', end: '2026-11-26', days: 1254 }),
    '2021-11-29 ~ 2026-11-26 · 1,254거래일')
  assert.equal(realizedWindowLabel({ start: null, end: null, days: 300 }), '300거래일')
  assert.equal(realizedWindowLabel(undefined), null)
  assert.equal(realizedWindowLabel({ start: null, end: null, days: 0 }), null)
})
