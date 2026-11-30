/**
 * 시장 국면 패널의 '기간 내 비율' 라벨 — 실제로 그린 구간을 밝힌다.
 *
 * 예전 라벨은 고른 기간 그대로 "5년 기간 내 비율" 이었다. 한국 종목은 DB 에 2년 남짓만 있어
 * 실제 비율은 2024-10-08 부터의 것이었다 (QA 2026-11-30 — 521점). 서버가 실제 첫날(`period_start`)과
 * 요청보다 짧은지(`period_short`)를 준다. 짧으면 실제 길이를 적고, 짧지 않아도 시작일은 적는다.
 *
 * 이 파일은 React·경로 별칭을 import 하지 않는다 — node 가 타입만 벗겨 읽는다 (e2e/unit).
 */

export interface RegimeRange {
  /** 패널에 적는 짧은 글 */
  text: string
  /** 마우스를 올리면 보이는 설명 */
  title: string
  /** 요청한 기간보다 짧은가 (강조 색) */
  short: boolean
}

const DAY = 86_400_000

function dot(d: string): string {
  return d.slice(0, 10).replace(/-/g, '.')
}

/** 시작일~기준일 길이 — '약 2.1년' · 1년 미만은 '약 N개월'. 날짜가 이상하면 null. */
export function spanText(start: string, end: string | null | undefined): string | null {
  if (!end) return null
  const a = Date.parse(start.slice(0, 10))
  const b = Date.parse(end.slice(0, 10))
  if (!Number.isFinite(a) || !Number.isFinite(b) || b < a) return null
  const days = (b - a) / DAY
  if (days < 365) return `약 ${Math.max(1, Math.round(days / 30.44))}개월`
  return `약 ${(days / 365.25).toFixed(1)}년`
}

export function regimeRangeLabel(
  years: number,
  periodStart: string | null | undefined,
  periodShort: boolean | null | undefined,
  asOf: string | null | undefined,
): RegimeRange {
  if (!periodStart) {
    return { text: `${years}년 기간 내 비율`, title: '실제 시작일을 받지 못했습니다.', short: false }
  }
  const start = dot(periodStart)
  if (periodShort) {
    const span = spanText(periodStart, asOf)
    return {
      text: `${start}부터 비율${span ? ` (${span})` : ''} · ${years}년치 데이터 없음`,
      title: `${years}년을 골랐지만 이 종목의 저장된 시세는 ${start}부터입니다. 비율은 그 구간으로 계산했습니다.`,
      short: true,
    }
  }
  return {
    text: `${start}부터 ${years}년 비율`,
    title: `${start} ~ ${asOf ? dot(asOf) : '기준일'} 구간의 국면 비율입니다.`,
    short: false,
  }
}
