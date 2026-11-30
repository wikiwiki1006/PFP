/**
 * 기술 차트의 '자동' 봉 판정 — `components/timing/chartMode.ts`.
 *
 * 휴대폰 기본 6개월(181~184일)이 데스크탑 기준(180일 초과 → 주봉)에 걸려 휴대폰의 '자동' 이
 * 늘 주봉이 되어 캔들이 26개로 뭉쳤다 (모바일 검수 timing-03). 휴대폰은 기간 칩으로
 * 판정한다: 3·6개월은 일봉, 1년·3년은 주봉.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const src = join(here, '..', '..', 'src', 'components', 'timing')
const M = await import(pathToFileURL(join(src, 'chartMode.ts')).href)
const C = await import(pathToFileURL(join(src, 'calendarDays.ts')).href)

test('휴대폰의 3·6개월 창은 자동에서 일봉이다', () => {
  for (const last of ['2026-11-27', '2026-08-31', '2026-03-31', '2024-02-29']) {
    for (const months of [3, 6]) {
      const first = C.addMonths(last, -months)
      assert.equal(M.autoWeekly(first, last, true), false, `${first}~${last}`)
    }
  }
  // 같은 6개월 창을 데스크탑 기준으로 보면 180일을 넘는다 — 그래서 휴대폰을 따로 본다.
  assert.equal(M.autoWeekly(C.addMonths('2026-11-27', -6), '2026-11-27', false), true)
})

test('휴대폰의 1년·3년 창은 자동에서 주봉이다 (캔들이 1px 로 뭉개지지 않게)', () => {
  for (const r of ['1Y', '3Y']) {
    const first = C.addMonths('2026-11-27', -M.rangeMonths(r))
    assert.equal(M.autoWeekly(first, '2026-11-27', true), true, r)
  }
})

test('기간 칩: 기본 6개월, 개월 수', () => {
  assert.equal(M.DEFAULT_MOBILE_RANGE, '6M')
  assert.deepEqual(M.MOBILE_RANGES.map(x => M.rangeMonths(x[0])), [3, 6, 12, 36])
})

test('데스크탑은 180일 초과면 주봉, 이하면 일봉', () => {
  assert.equal(M.autoWeekly('2023-11-27', '2026-11-27', false), true)
  assert.equal(M.autoWeekly('2026-06-01', '2026-11-28', false), false)   // 180일
  assert.equal(M.autoWeekly('2026-06-01', '2026-11-29', false), true)    // 181일
})

test('날짜를 모르면 일봉 (봉을 묶을 근거가 없다)', () => {
  for (const mobile of [false, true]) {
    assert.equal(M.autoWeekly(null, '2026-11-27', mobile), false)
    assert.equal(M.autoWeekly('2026-01-01', undefined, mobile), false)
    assert.equal(M.autoWeekly('bad', '2026-11-27', mobile), false)
  }
})

test('처음 보일 봉 개수는 기간 시작일 이후 봉만 센다', () => {
  const d = ['2026-05-01', '2026-05-29', '2026-06-01', '2026-11-27']
  assert.equal(M.barsSince(d, '2026-05-29'), 3)
  assert.equal(M.barsSince(d, '2027-01-01'), 0)
  assert.equal(M.barsSince(d, '2000-01-01'), 4)
  assert.equal(M.barsSince([], '2026-01-01'), 0)
})

test('BollingerChart 는 이 판정을 쓴다', () => {
  const chart = readFileSync(join(src, 'BollingerChart.tsx'), 'utf8')
  assert.match(chart, /autoWeekly\(/)
  assert.doesNotMatch(chart, /span > 180/)
})
