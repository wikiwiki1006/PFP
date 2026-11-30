/**
 * 기술 차트(BollingerChart)의 '자동' 봉 판정 — 화면: `BollingerChart.tsx`,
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

/** '자동' 모드에서 주봉으로 그릴지. `first`·`last` 는 보이는 기간의 처음·끝 날짜. */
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
