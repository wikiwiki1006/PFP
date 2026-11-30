/**
 * 기술 차트(BollingerChart)의 날짜 계산은 달력 날짜로 — `components/timing/calendarDays.ts`.
 *
 * 2026-11-27 검토: 'YYYY-MM-DD' 를 `new Date()`(UTC 자정)로 읽고 `getDay()`(브라우저 시간대)로
 * 요일을 셌다. 미국 시간대에서는 월요일이 일요일로 읽혀 weekMonday('2026-11-23') 이 '2026-11-17'
 * 이 됐고(주봉 경계가 하루 밀린다), 금요일 11-27 뒤 빈칸에 토요일 11-28 이 끼었다. 한국(UTC+9)
 * 에서는 맞아 보였다 — 그래서 시간대를 바꿔 가며 **별도 프로세스**로 돌린다.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import test, { describe } from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const src = join(here, '..', '..', 'src', 'components', 'timing')
const modUrl = pathToFileURL(join(src, 'calendarDays.ts')).href

const PROBE = `
const m = await import(${JSON.stringify(modUrl)})
const out = {
  tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
  mon: ['2026-11-23', '2026-11-24', '2026-11-27', '2026-11-29', '2026-11-30', '2026-03-09', '2026-11-02']
    .map(d => m.weekMonday(d)),
  dow: ['2026-11-23', '2026-11-28', '2026-11-29'].map(d => m.dayOfWeek(d)),
  padDaily: m.paddingDates('2026-11-27', 3, false),
  padWeekly: m.paddingDates('2026-11-23', 2, true),
  // 미국 서머타임 해제(11-01)·시작(03-08) 을 건너는 셈
  dst: [m.addDays('2026-10-31', 2), m.addDays('2026-03-07', 2), m.addMonths('2026-11-27', -6),
        m.addMonths('2026-08-31', -6)],
  bad: [m.weekMonday('nope'), m.addDays('nope', 1), m.paddingDates('nope', 2, false).length],
}
console.log(JSON.stringify(out))
`

function probe(tz) {
  const r = spawnSync(process.execPath, ['--input-type=module', '-e', PROBE], {
    env: { ...process.env, TZ: tz }, encoding: 'utf8',
  })
  assert.equal(r.status, 0, r.stderr)
  return JSON.parse(r.stdout.trim().split('\n').pop())
}

const EXPECTED = {
  mon: ['2026-11-23', '2026-11-23', '2026-11-23', '2026-11-23', '2026-11-30', '2026-03-09', '2026-11-02'],
  dow: [1, 6, 0],
  padDaily: ['2026-11-30', '2026-12-01', '2026-12-02'],
  padWeekly: ['2026-11-30', '2026-12-07'],
  dst: ['2026-11-02', '2026-03-09', '2026-05-27', '2026-03-03'],
  bad: ['nope', 'nope', 0],
}

describe('시간대와 무관한 달력 날짜', () => {
  for (const tz of ['America/Los_Angeles', 'America/New_York', 'Asia/Seoul', 'UTC', 'Pacific/Kiritimati']) {
    test(tz, () => {
      const got = probe(tz)
      // 시간대가 실제로 바뀌었는지 먼저 본다 — 안 바뀌면 이 검사는 한 시간대만 잰 것이다.
      assert.equal(got.tz, tz === 'UTC' ? got.tz : tz)
      const { tz: _t, ...rest } = got
      assert.deepEqual(rest, EXPECTED)
    })
  }
})

test('BollingerChart 는 날짜를 calendarDays 로만 셈한다 (브라우저 시간대 요일을 쓰지 않는다)', () => {
  const chart = readFileSync(join(src, 'BollingerChart.tsx'), 'utf8')
  assert.match(chart, /from '\.\/calendarDays'/)
  assert.doesNotMatch(chart, /\.getDay\(\)|\.setDate\(|\.setMonth\(/,
    'YYYY-MM-DD 를 UTC 로 읽고 로컬 요일·날짜로 셈하면 미국 시간대에서 하루 밀린다')
})
