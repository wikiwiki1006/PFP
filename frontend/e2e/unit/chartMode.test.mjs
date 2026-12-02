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

// ── 확대·축소로 봉 단위 바꾸기 (운영자 보고 2026-12-02: '자동' 에서 확대해도 일봉으로 안 바뀐다) ──

test('주봉에서 충분히 확대하면 일봉, 일봉에서 많이 축소하면 주봉', () => {
  // 주봉 칸 7px(하루 1.4px) → 20px(하루 4px) 로 확대: 일봉
  assert.equal(M.zoomInterval(true, 7, 20), false)
  // 일봉 칸 2.5px → 1.2px 로 축소: 주봉
  assert.equal(M.zoomInterval(false, 2.5, 1.2), true)
})

test('두 기준 사이에서는 바뀌지 않는다 — 바꾼 직후 반대로 넘어가 깜빡이지 않게', () => {
  // 주봉 → 일봉 은 하루 몫 3px 초과에서. 일봉으로 바꾼 뒤 그 폭(3.2px)에서 조금 축소해도(2px) 일봉 그대로
  assert.equal(M.zoomInterval(true, 10, 16), false)          // 하루 3.2px → 일봉
  assert.equal(M.zoomInterval(false, 3.2, 2.0), null)        // 1.5px 위라 그대로
  // 일봉 → 주봉 은 1.4px 에서. 주봉 칸 7px(하루 1.4) 에서 조금 확대(12px, 하루 2.4)해도 주봉 그대로
  assert.equal(M.zoomInterval(false, 2, 1.4), true)
  assert.equal(M.zoomInterval(true, 7, 12), null)
  assert.ok(M.ZOOM_TO_DAILY_PX > M.ZOOM_TO_WEEKLY_PX)
})

test('끌어서 옮기기(칸 폭 그대로)나 반대 방향은 단위를 바꾸지 않는다', () => {
  assert.equal(M.zoomInterval(false, 1.2, 1.2), null)        // 일봉 1.2px 그대로 옮김 — 주봉으로 안 감
  assert.equal(M.zoomInterval(true, 30, 30), null)           // 주봉 30px 그대로 옮김 — 일봉으로 안 감
  assert.equal(M.zoomInterval(false, 1.0, 1.3), null)        // 일봉에서 확대 — 주봉으로 안 감
  assert.equal(M.zoomInterval(true, 30, 25), null)           // 주봉에서 축소 — 일봉으로 안 감
  assert.equal(M.zoomInterval(true, 0, 25), null)
  assert.equal(M.zoomInterval(false, 2, NaN), null)
})

test('봉 단위를 바꿔도 보던 날짜 구간이 이어진다', () => {
  // 일봉 2주(평일 10일) + 오른쪽 빈 칸 5일
  const daily = ['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20',
                 '2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-27']
  const weekly = ['2026-11-09', '2026-11-16', '2026-11-23']
  // 주봉 [1, 2] 와 빈 칸 1주 → 일봉 11-16 ~ 11-27, 빈 칸 5일
  const span = M.spanOfRange(weekly, 1, 3, true)
  assert.deepEqual(span, { from: '2026-11-16', to: '2026-11-27', extraDays: 5 })
  assert.deepEqual(M.rangeOfSpan(daily, span, false), { from: -0.5, to: 14 })
  // 일봉 11-18 ~ 11-25 → 주봉 11-16 주 ~ 11-23 주
  const s2 = M.spanOfRange(daily, 2, 7, false)
  assert.deepEqual(s2, { from: '2026-11-18', to: '2026-11-25', extraDays: 0 })
  assert.deepEqual(M.rangeOfSpan(weekly, s2, true), { from: 0.5, to: 2.5 })
  // 데이터 밖은 가장 가까운 봉으로
  assert.deepEqual(M.rangeOfSpan(daily, { from: '2020-01-01', to: '2020-02-01', extraDays: 0 }, false), { from: -0.5, to: 0.5 })
  assert.equal(M.spanOfRange([], 0, 1, false), null)
})

test('BollingerChart 는 확대·축소 판정을 차트에 연결한다 (자동 단추 없이 일봉/주봉 둘)', () => {
  const chart = readFileSync(join(src, 'BollingerChart.tsx'), 'utf8')
  const lwc = readFileSync(join(src, 'TechLwcChart.tsx'), 'utf8')
  assert.match(chart, /onZoomInterval=\{switchInterval\}/)
  assert.match(lwc, /zoomInterval\(/)
  assert.match(lwc, /subscribeVisibleLogicalRangeChange/)
  assert.doesNotMatch(chart, /'auto'/)
  assert.doesNotMatch(chart, /익절선|손절선|label="우측 여백"|label="저항선 기간"/)
})
