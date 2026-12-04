/**
 * lib/eventDate.ts
 * ────────────────
 * 실적발표일·배당락일 표기 — 서버의 ISO 날짜(`earn_date_iso`·`div_date_iso`) → 사이트 날짜 표기.
 *
 * 예전에는 서버가 `strftime("%b %d")` 로 만든 'Jan 27' · 'Nov 12' 를 그대로 그렸다.
 * 한국 화면에 영어 월이 나왔고, 연도가 없어 지난 배당락(11/12)인지 내년 실적(1/27)인지
 * 읽히지 않았다 (QA 2026-11-30).
 *
 * 두 시장 모두 '2027.01.27' 이다 (2026-12-04 점검: 미국 표만 'Feb 4, 2027' 영어 월이었다 —
 * 화면 글자는 전부 한국어라 미국 표도 사이트 날짜 표기를 따른다). `market` 인자는 호출부
 * 호환으로 남겨 둔다 — 시장마다 표기가 다시 갈라지면 여기서 가른다.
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
  _market?: Market,
): string {
  // 옛 문자열이 이미 ISO 모양이면(미리보기 예시 데이터) 그것도 같은 표기로 바꾼다.
  // 날짜만 있는 값이라 Date 로 읽지 않는다 — 브라우저 시간대에 따라 하루가 밀린다.
  const raw = (iso ?? '').trim() || (legacy ?? '').trim()
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw)
  if (m) return `${m[1]}.${m[2]}.${m[3]}`
  const s = (legacy ?? '').trim()
  return UNKNOWN.has(s) ? '—' : s
}
