/**
 * 'YYYY-MM-DD' 달력 날짜 계산 — **시간대와 무관하다** (화면: `BollingerChart.tsx`,
 * 단위 검사: `e2e/unit/calendarDays.test.mjs` — TZ 를 바꿔 가며 돌린다).
 *
 * 예전에는 `new Date('2026-11-23')`(= UTC 자정)으로 읽고 `getDay()`·`setDate()`(= 브라우저 시간대)
 * 로 셈했다. 한국(UTC+9)에서는 맞지만, 미국처럼 UTC 보다 늦은 시간대에서는 UTC 자정이 전날
 * 저녁이라 월요일이 일요일로 읽혔다 — 주봉의 주 경계가 하루 밀려 월요일 봉이 전 주에 들어가고
 * (weekMonday('2026-11-23') → '2026-11-17'), 금요일 뒤 빈칸에 토요일이 끼었다 (검토 2026-11-27).
 * 여기서는 전부 UTC 로 읽고 UTC 로 셈한다 — 날짜 문자열은 시각이 없는 달력 날짜다.
 */

const YMD = /^(\d{4})-(\d{2})-(\d{2})/

/** 'YYYY-MM-DD' → 그 날 UTC 자정의 ms. 모양이 다르면 null. */
function utcMs(ymd: string): number | null {
  const m = YMD.exec(ymd)
  if (!m) return null
  return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
}

function ymdOf(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10)
}

/** 요일 (0 = 일요일 … 6 = 토요일). 모양이 다르면 null. */
export function dayOfWeek(ymd: string): number | null {
  const t = utcMs(ymd)
  return t == null ? null : new Date(t).getUTCDay()
}

/** n 일 뒤(음수면 앞)의 날짜. 모양이 다르면 그대로. */
export function addDays(ymd: string, n: number): string {
  const t = utcMs(ymd)
  return t == null ? ymd : ymdOf(t + n * 86_400_000)
}

/** n 달 뒤(음수면 앞)의 날짜. 없는 날은 `Date#setMonth` 처럼 넘친다 (08-31 − 6달 → 03-03). */
export function addMonths(ymd: string, n: number): string {
  const m = YMD.exec(ymd)
  if (!m) return ymd
  return ymdOf(Date.UTC(Number(m[1]), Number(m[2]) - 1 + n, Number(m[3])))
}

/** 그 날이 속한 주의 월요일 (일요일은 앞 주). 모양이 다르면 그대로. */
export function weekMonday(ymd: string): string {
  const dow = dayOfWeek(ymd)
  if (dow == null) return ymd
  return addDays(ymd, dow === 0 ? -6 : 1 - dow)
}

/** 마지막 날 뒤의 빈 칸 날짜 n 개 — 일봉은 평일만, 주봉은 7일 간격. */
export function paddingDates(last: string, n: number, weekly: boolean): string[] {
  const out: string[] = []
  if (utcMs(last) == null) return out
  let cur = last
  while (out.length < n) {
    cur = addDays(cur, weekly ? 7 : 1)
    const dow = dayOfWeek(cur)
    if (!weekly && (dow === 0 || dow === 6)) continue
    out.push(cur)
  }
  return out
}
