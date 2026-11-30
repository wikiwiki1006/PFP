/**
 * 자산곡선의 구간 재기준과 헤더 구간 수익률은 **같은 식 하나**다 (`lib/periodReturn`).
 *
 * 예전에는 AlphaTerminal 의 `firstOf`·`rebase` 와 `periodReturn` 이 같은 복리 식을 따로 들고
 * 있었다. AlphaTerminal 이 이제 `firstFinite`·`rebasePct` 를 쓴다 — 화면의 숫자가 하나도
 * 바뀌지 않았는지를 **옛 구현(아래에 그대로 옮김)과 대조**해 고정한다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { periodReturn, firstFinite, rebasePct, compoundBetween } from '../../src/lib/periodReturn.ts'

// ── 옛 AlphaTerminal 구현 (2026-11-27 이전, 글자 그대로) ─────────────────────
function oldFirstOf(sliced, key) {
  for (const d of sliced) {
    const v = d[key]
    if (v != null && isFinite(v)) return v
  }
  return null
}
function oldRebase(v, base) {
  if (v == null || !isFinite(v)) return undefined
  if (base == null) return +Number(v).toFixed(2)
  const denom = 100 + base
  if (Math.abs(denom) < 1e-9) return +Number(v).toFixed(2)
  return +(((100 + Number(v)) / denom - 1) * 100).toFixed(2)
}
function oldPeriodReturn(points, key) {
  const vals = (points ?? []).map(p => p[key]).filter(v => typeof v === 'number' && Number.isFinite(v))
  if (vals.length < 2) return null
  const denom = 100 + vals[0]
  if (Math.abs(denom) < 1e-9) return null
  return ((100 + vals[vals.length - 1]) / denom - 1) * 100
}

const pipeline = (sliced, first, rebase) => {
  const bp = first(sliced, 'port'), bb = first(sliced, 'benchmark_pct')
  return sliced.map(d => ({ date: d.date, port: rebase(d.port, bp), benchmark_pct: rebase(d.benchmark_pct, bb) }))
}

// 고정 무작위 (재현 가능) + 가장자리 값
let seed = 7
const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31)
const FIXTURES = [
  [0, 10, 21, -5.5, 33.333],
  [null, null, 12.5, 13.004999, 14.005, -2.675],
  [NaN, 1.005, 2.675, Infinity, -99.99, 0],
  [-100, 5, 10],                                   // 기준 −100% — 나눌 수 없다
  ['3.5', '7.25', null, '10'],                     // 문자열로 온 숫자
  [undefined, 0, 0, 0],
  [45.678, 45.679, 1e-9, -0.004999],
  Array.from({ length: 400 }, () => +(rnd() * 300 - 80).toFixed(4)),
  Array.from({ length: 50 }, (_, i) => (i % 7 === 0 ? null : rnd() * 1e4 - 50)),
]
const rows = vals => vals.map((v, i) => ({ date: `2026-01-${String(i + 1).padStart(2, '0')}`, port: v,
                                          benchmark_pct: typeof v === 'number' ? v / 2 : v }))

test('rebased chart points equal the old AlphaTerminal rebase on every fixture', () => {
  for (const f of FIXTURES) {
    const sliced = rows(f)
    assert.deepEqual(pipeline(sliced, firstFinite, rebasePct), pipeline(sliced, oldFirstOf, oldRebase))
  }
})

test('header numbers (periodReturn of the rebased points) are unchanged', () => {
  for (const f of FIXTURES) {
    const sliced = rows(f)
    const shownNew = pipeline(sliced, firstFinite, rebasePct)
    const shownOld = pipeline(sliced, oldFirstOf, oldRebase)
    for (const key of ['port', 'benchmark_pct']) {
      assert.equal(periodReturn(shownNew, key), oldPeriodReturn(shownOld, key))
      assert.equal(periodReturn(sliced, key), oldPeriodReturn(sliced, key))
    }
  }
})

test('one formula: rebasePct is compoundBetween rounded, and periodReturn uses it', () => {
  assert.equal(rebasePct(21, 10), +compoundBetween(10, 21).toFixed(2))
  assert.equal(compoundBetween(-100, 5), null)
  assert.equal(rebasePct(5, -100), 5)
  assert.equal(rebasePct(null, 3), undefined)
  assert.equal(firstFinite([{ p: null }, { p: NaN }, { p: 4 }], 'p'), 4)
})
