/**
 * lib/motion.ts — 등장 동작(숫자 올라가기·막대 자라기·카드 떠오르기)의 순수 계산.
 *
 * DOM·React 를 모른다 — 단위 검사(e2e/unit/motion.test.mjs)가 이 파일을 그대로 읽는다.
 * 화면 쪽은 lib/revealObserver.ts(관찰자 하나) 와 components/motion/CountUp.tsx 가 쓴다.
 *
 * 규칙 (2026-12 등장 동작):
 *   · **끝 프레임은 원래 글자 그대로다.** 숫자 올라가기는 화면이 이미 만든 문자열(formatPrice·
 *     fp() 등 기존 포맷터의 결과)을 받아 그 안의 숫자만 0 에서 키운다. 진행도 1 이면 입력 문자열을
 *     그대로 돌려준다 — 포맷 규칙을 다시 구현하지 않으므로 마지막 글자가 바이트 단위로 같다.
 *   · 숫자가 없는 글자('—', '…', '계산 중')는 언제나 그대로다 — '모름' 을 0 으로 그리지 않는다 (§2.3).
 *   · 중간 프레임도 원래 글자의 소수 자릿수·천 단위 쉼표·앞뒤 글자(₩ $ % 조 억 +/−)를 지킨다.
 */

/** 숫자 토큰: 천 단위 쉼표가 있는 수 또는 그냥 수 (소수 포함). 부호는 토큰 밖 글자로 남긴다. */
const NUM_TOKEN = /\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?/g

/** 감속 곡선 — 처음에 빠르고 끝에서 부드럽게 멈춘다. 0..1 밖은 잘라 낸다. */
export function easeOutCubic(t: number): number {
  if (!(t > 0)) return 0
  if (t >= 1) return 1
  const u = 1 - t
  return 1 - u * u * u
}

/** 글자에 셀 숫자가 있는가 (없으면 움직이지 않는다). */
export function hasCountableNumber(text: string | null | undefined): boolean {
  if (text == null) return false
  NUM_TOKEN.lastIndex = 0
  return NUM_TOKEN.test(text)
}

function groupThousands(intPart: string): string {
  return intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
}

/** 숫자 토큰 하나를 같은 모양(소수 자릿수·쉼표)으로 value 에 맞춰 다시 쓴다. */
function formatLike(token: string, value: number): string {
  const dot = token.indexOf('.')
  const decimals = dot >= 0 ? token.length - dot - 1 : 0
  const fixed = Math.max(0, value).toFixed(decimals)
  if (!token.includes(',')) return fixed
  const [i, f] = fixed.split('.')
  return f != null ? `${groupThousands(i)}.${f}` : groupThousands(i)
}

/**
 * 진행도 progress(0..1, 이미 감속 곡선을 거친 값)에서 보일 글자.
 *
 * - progress ≥ 1 → final 그대로 (끝 프레임 보장).
 * - 숫자가 없으면 final 그대로.
 * - 그 밖에는 final 안의 숫자 토큰마다 0 → 목표값 사이를 선형으로 잇고 같은 모양으로 쓴다.
 *   `from` 을 주면(이전 값 문자열) 토큰 개수가 같을 때 그 값에서 출발한다.
 */
export function tweenNumericText(final: string, progress: number, from?: string | null): string {
  if (!(progress < 1)) return final
  if (!hasCountableNumber(final)) return final
  const p = progress > 0 ? progress : 0
  const targets = final.match(NUM_TOKEN) ?? []
  const starts = from != null && hasCountableNumber(from) ? (from.match(NUM_TOKEN) ?? []) : []
  const useFrom = starts.length === targets.length
  let k = 0
  return final.replace(NUM_TOKEN, (tok) => {
    const target = Number(tok.replace(/,/g, ''))
    const start = useFrom ? Number(starts[k].replace(/,/g, '')) : 0
    k += 1
    if (!Number.isFinite(target) || !Number.isFinite(start)) return tok
    return formatLike(tok, start + (target - start) * p)
  })
}

/** 같은 묶음 안 i 번째 요소의 지연(ms). 묶음이 길어도 전체가 늘어지지 않게 상한을 둔다. */
export function staggerDelay(index: number, step = 60, max = 360): number {
  if (!(index > 0)) return 0
  return Math.min(Math.round(index) * step, max)
}

/** 움직임 줄이기 설정을 읽는다. matchMedia 가 없는 환경(SSR·node)은 '줄이지 않음'. */
export function prefersReducedMotion(
  matchMedia: ((q: string) => { matches: boolean }) | null | undefined =
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia.bind(window) : null,
): boolean {
  if (!matchMedia) return false
  try {
    return matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

/** 숫자 올라가기 길이(ms). */
export const COUNT_UP_MS = 900
