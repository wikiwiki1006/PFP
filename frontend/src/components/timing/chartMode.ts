/**
 * 기술 차트(BollingerChart)의 봉 단위(일봉/주봉) 판정 — 화면: `BollingerChart.tsx`,
 * 단위 검사: `e2e/unit/chartMode.test.mjs`.
 *
 * 데스크탑은 3년치를 그리므로 기간이 180일을 넘으면 주봉으로 묶는다.
 * 휴대폰은 보이는 기간(3개월·6개월·1년·3년 칩)으로 판정한다. 기본 6개월은
 * addMonths(last, -6) 로 181~184일이라 데스크탑 기준(180일)이면 늘 주봉으로 넘어갔다 —
 * 일봉 ~125개 대신 주봉 ~26개가 그려지고, 커서 범례가 그 주의 월요일 날짜를 보여 줘
 * 위 점수의 '종가 기준' 날짜와 어긋났다 (모바일 검수 2026-11-30, timing-03).
 * 그래서 휴대폰 기준은 200일이다: 3·6개월은 일봉, 1년·3년은 주봉 (1년 일봉 250개를
 * 300px 에 넣으면 캔들 하나가 1px 남짓이라 읽히지 않는다).
 */

import { addDays, weekMonday } from './calendarDays.ts'

export const AUTO_WEEKLY_SPAN_DAYS = 180
export const MOBILE_AUTO_WEEKLY_SPAN_DAYS = 200

/** 휴대폰 기간 칩. 개월 수 (3년 = 36개월 = 받은 데이터 전체). */
export const MOBILE_RANGES = [
  ['3M', '3개월', 3],
  ['6M', '6개월', 6],
  ['1Y', '1년', 12],
  ['3Y', '3년', 36],
] as const
export type MobileRange = typeof MOBILE_RANGES[number][0]
export const DEFAULT_MOBILE_RANGE: MobileRange = '6M'

export function rangeMonths(r: MobileRange): number {
  return MOBILE_RANGES.find(x => x[0] === r)?.[2] ?? 6
}

const YMD = /^(\d{4})-(\d{2})-(\d{2})/

function utcDay(ymd: string): number | null {
  const m = YMD.exec(ymd)
  return m ? Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])) / 86_400_000 : null
}

/** 처음 그릴 때(그리고 기간 칩·'맞춤' 때) 주봉으로 그릴지. 그 뒤로는 확대·축소가 정한다 (zoomInterval). `first`·`last` 는 보이는 기간의 처음·끝 날짜. */
export function autoWeekly(first: string | null | undefined, last: string | null | undefined, mobile: boolean): boolean {
  if (!first || !last) return false
  const a = utcDay(first), b = utcDay(last)
  if (a == null || b == null) return false
  return b - a > (mobile ? MOBILE_AUTO_WEEKLY_SPAN_DAYS : AUTO_WEEKLY_SPAN_DAYS)
}

/** 처음 화면에 보일 봉 개수 — `dates` 는 그려지는 봉 날짜(오름차순), `from` 은 기간 시작일.
 *  주봉이면 봉 날짜가 그 주 월요일이라 시작일이 든 주도 넣는다(`fromKey` 로 넘긴다). */
export function barsSince(dates: readonly string[], fromKey: string): number {
  let n = 0
  for (let i = dates.length - 1; i >= 0 && dates[i] >= fromKey; i--) n++
  return n
}

// ── 확대·축소로 봉 단위 바꾸기 ────────────────────────────────────────────────
// 예전 '자동' 은 처음 그릴 때 한 번(받은 기간 전체로) 정하고 끝이라, 주봉에서 아무리 확대해도
// 일봉으로 돌아오지 않았다 (운영자 보고 2026-12-02). 지금은 차트를 확대·축소할 때마다 봉 칸
// 폭으로 다시 정한다:
//   · 일봉에서 **축소**해 하루 칸이 ZOOM_TO_WEEKLY_PX 보다 좁아지면 → 주봉
//   · 주봉에서 **확대**해 하루 몫(주봉 칸 ÷ 5)이 ZOOM_TO_DAILY_PX 보다 넓어지면 → 일봉
// 두 기준 사이(1.5~3px)는 어느 쪽에서도 바뀌지 않는다(히스테리시스) — 바꾼 직후 같은 구간이
// 다시 반대로 넘어가 깜빡이지 않게. 끌어서 옮기기(폭 그대로)는 단위를 바꾸지 않는다 — 방향(확대/축소)을 본다.
// 봉 수가 아니라 칸 폭으로 보는 이유: 같은 6개월이 데스크탑(1,000px)에서는 넉넉하고 휴대폰(300px)에서는 뭉개진다.
// 기간 칩의 처음 판정(autoWeekly)과도 맞는다 — 휴대폰 6개월 일봉 ≈ 2.1px, 1년 주봉 ≈ 하루 몫 1.1px.

/** 일봉에서 축소: 하루 칸이 이보다 좁아지면 주봉 (px). */
export const ZOOM_TO_WEEKLY_PX = 1.5
/** 주봉에서 확대: 하루 몫(주봉 칸 ÷ 5)이 이보다 넓어지면 일봉 (px). */
export const ZOOM_TO_DAILY_PX = 3
/** 주봉 한 칸 = 거래일 5일. */
export const DAYS_PER_WEEK_BAR = 5

/** 확대·축소 뒤의 봉 단위 (true = 주봉). 바꿀 필요가 없으면 null.
 *  `baseSpacing` 은 직전 판정(또는 프로그램이 맞춘) 때의 봉 칸 폭, `spacing` 은 지금 폭 — 둘 다 지금 단위의 px. */
export function zoomInterval(weekly: boolean, baseSpacing: number, spacing: number): boolean | null {
  if (!(spacing > 0) || !(baseSpacing > 0)) return null
  const perDay = weekly ? spacing / DAYS_PER_WEEK_BAR : spacing
  if (weekly && spacing > baseSpacing * 1.01 && perDay > ZOOM_TO_DAILY_PX) return false
  if (!weekly && spacing < baseSpacing * 0.99 && perDay < ZOOM_TO_WEEKLY_PX) return true
  return null
}

/** 보이는 날짜 구간. `extraDays` 는 마지막 봉 오른쪽 빈 칸(거래일 수). */
export type DateSpan = { from: string; to: string; extraDays: number }

/** 보이는 논리 구간(봉 번호, 소수 가능) → 날짜 구간. `dates` 는 그려진 봉 날짜(오름차순) — 주봉이면 그 주 월요일. */
export function spanOfRange(dates: readonly string[], from: number, to: number, weekly: boolean): DateSpan | null {
  const n = dates.length
  if (!n || !Number.isFinite(from) || !Number.isFinite(to)) return null
  const last = n - 1
  const fi = Math.min(last, Math.max(0, Math.round(from)))
  const ti = Math.min(last, Math.max(fi, Math.round(to)))
  const extra = Math.max(0, to - last)
  return {
    from: dates[fi],
    // 주봉 칸은 그 주 금요일까지 — 일봉으로 바꿀 때 그 주를 통째로 넣는다.
    to: weekly ? addDays(dates[ti], 4) : dates[ti],
    extraDays: weekly ? extra * DAYS_PER_WEEK_BAR : extra,
  }
}

/** 날짜 구간 → 새 봉 단위의 논리 구간. 구간이 데이터 밖이면 가장 가까운 봉으로 붙인다. */
export function rangeOfSpan(dates: readonly string[], span: DateSpan, weekly: boolean): { from: number; to: number } | null {
  const n = dates.length
  if (!n) return null
  const fromKey = weekly ? weekMonday(span.from) : span.from
  const toKey = weekly ? weekMonday(span.to) : span.to
  let fi = dates.findIndex(d => d >= fromKey)
  if (fi < 0) fi = n - 1
  let ti = -1
  for (let i = n - 1; i >= 0; i--) if (dates[i] <= toKey) { ti = i; break }
  if (ti < fi) ti = fi
  const extra = weekly ? span.extraDays / DAYS_PER_WEEK_BAR : span.extraDays
  const to = ti === n - 1 && extra > 0 ? n - 1 + extra : ti + 0.5
  return { from: fi - 0.5, to }
}
