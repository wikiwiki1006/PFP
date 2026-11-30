/**
 * lib/eventDate.ts
 * ────────────────
 * 실적발표일·배당락일 표기 — 서버의 ISO 날짜(`earn_date_iso`·`div_date_iso`) → 시장 표기.
 *
 * 예전에는 서버가 `strftime("%b %d")` 로 만든 'Jan 27' · 'Nov 12' 를 그대로 그렸다.
 * 한국 화면에 영어 월이 나왔고, 연도가 없어 지난 배당락(11/12)인지 내년 실적(1/27)인지
 * 읽히지 않았다 (QA 2026-11-30).
 *
 *   KR  '2027.01.27'
 *   US  'Jan 27, 2027'
 *
 * ISO 가 없으면(옛 응답·캐시) 옛 문자열을 그대로 쓰되, 'N/A'·'-' 같은 '모름' 표식은 '—' 로
 * 모은다 (§2.3 — 모르는 것은 한 모양으로).
 *
 * React·경로 별칭을 import 하지 않는다 — node 가 그대로 읽는다 (e2e/unit/eventDate).
 */
import type { Market } from './market'

const UNKNOWN = new Set(['', 'N/A', 'n/a', '-', '—', 'None', 'null'])

export function formatEventDate(
  iso: string | null | undefined,
  legacy: string | null | undefined,
  market: Market,
): string {
  // 옛 문자열이 이미 ISO 모양이면(미리보기 예시 데이터) 그것도 시장 표기로 바꾼다.
  const raw = (iso ?? '').trim() || (legacy ?? '').trim()
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw)
  if (m) {
    if (market === 'KR') return `${m[1]}.${m[2]}.${m[3]}`
    // 날짜만 있는 값이다 — 브라우저 시간대로 읽으면 미국 서부에서 하루 앞당겨진다. UTC 로 고정.
    const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]))
    return d.toLocaleDateString('en-US', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' })
  }
  const s = (legacy ?? '').trim()
  return UNKNOWN.has(s) ? '—' : s
}
