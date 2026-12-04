/**
 * lib/pct.ts
 * ──────────
 * 화면에 **보이는 숫자**로 부호와 색을 정하는 퍼센트 포맷터 (점검 2026-12-04).
 *
 * 예전에는 곳곳에서 `${v >= 0 ? '+' : ''}${v.toFixed(d)}%` 로 그렸다. 그러면 −0.03 을 소수 1자리로
 * 그릴 때 '-0.0%'(빨강), +0.02 는 '+0.0%'(초록)가 된다 — 한국 금융 섹터가 '-0.0%' 로 떴다.
 * 반올림해서 0 이 되는 값은 보합과 같게 '0.0%' · 무채색이다.
 *
 * 값이 없으면(null·NaN) '—' — 0 으로 위장하지 않는다 (CLAUDE.md §2.3).
 * 순수 함수라 node 로 잰다 (e2e/unit/pct.test.mjs). `@/` 별칭 import 를 쓰지 않는다.
 */

/** 값의 방향 — 'na' 는 모름, 'flat' 은 그 자릿수로 반올림해 0 인 값. */
export type PctTone = 'up' | 'down' | 'flat' | 'na'

const known = (v: number | null | undefined): v is number => v != null && Number.isFinite(v)

/** 그 자릿수로 반올림해 보이는 글자 ('-0.0' 은 '0.0' 으로). 값이 없으면 null. */
function shown(v: number | null | undefined, digits: number): string | null {
  if (!known(v)) return null
  const s = v.toFixed(digits)
  return Number(s) === 0 ? (0).toFixed(digits) : s
}

/** 반올림한 값의 방향 — 색은 이것으로 고른다 (보이는 숫자와 색이 어긋나지 않게). */
export function pctTone(v: number | null | undefined, digits = 2): PctTone {
  const s = shown(v, digits)
  if (s == null) return 'na'
  const n = Number(s)
  return n > 0 ? 'up' : n < 0 ? 'down' : 'flat'
}

/**
 * '+1.23%' · '-0.50%' · '0.00%' · '—'.
 * `sign: false` 면 양수에 '+' 를 붙이지 않는다 (변동성처럼 방향이 없는 값). 음수의 '-' 는 그대로.
 * `suffix` — 스프레드는 '%p'.
 */
export function signedPct(
  v: number | null | undefined,
  digits = 2,
  { sign = true, suffix = '%' }: { sign?: boolean; suffix?: string } = {},
): string {
  const s = shown(v, digits)
  if (s == null) return '—'
  return `${sign && Number(s) > 0 ? '+' : ''}${s}${suffix}`
}
