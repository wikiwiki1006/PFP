/**
 * lib/optimizerWeights.ts
 * ───────────────────────
 * 최적화 카드의 비중 표시 규칙 (운영자 요청 2026-12-02).
 *
 * - 막대·목록은 **입력 종목 순서로 고정**한다. 예전에는 큰 비중부터 정렬해서
 *   MSFT 30/NVDA 70 과 MSFT 70/NVDA 30 이 둘 다 '70·30' 모양으로 보였다 — 이름만
 *   바뀐 같은 그림이라 비중이 같은데 기대수익·변동성이 다른 것처럼 읽혔다.
 * - 비중이 같은 카드끼리는 그렇다고 말한다. 서버가 모든 카드를 같은 잣대로 재므로
 *   비중이 같으면 기대수익·변동성도 같다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node --test 가 진짜 소스를 부른다).
 */

/** 표시 순서: `order` 의 종목 먼저(비중 0 인 종목도 0 으로), 그 뒤 order 에 없는 종목. */
export function orderedWeights(
  weights: Record<string, number>,
  order: readonly string[] | null | undefined,
): Array<[string, number]> {
  const seen = new Set<string>()
  const out: Array<[string, number]> = []
  for (const t of order ?? []) {
    if (seen.has(t)) continue
    seen.add(t)
    out.push([t, weights[t] ?? 0])
  }
  for (const [t, w] of Object.entries(weights)) {
    if (!seen.has(t)) out.push([t, w])
  }
  return out
}

/** 두 비중이 같은가 — 종목마다 차이가 `tol`(기본 0.5%p) 이하. 빠진 종목은 0 이다. */
export function sameWeights(
  a: Record<string, number>,
  b: Record<string, number>,
  tol = 0.005,
): boolean {
  const keys = new Set([...Object.keys(a), ...Object.keys(b)])
  for (const k of keys) {
    if (Math.abs((a[k] ?? 0) - (b[k] ?? 0)) > tol) return false
  }
  return true
}

/** 카드별로 비중이 같은 **다른** 카드의 키 목록. 결과가 없는 카드(null)는 비교하지 않는다. */
export function sameWeightPeers<K extends string>(
  modes: Partial<Record<K, { weights: Record<string, number> } | null | undefined>>,
  keys: readonly K[],
): Record<K, K[]> {
  const out = {} as Record<K, K[]>
  for (const k of keys) {
    out[k] = []
    const m = modes[k]
    if (!m) continue
    for (const j of keys) {
      const n = modes[j]
      if (j !== k && n && sameWeights(m.weights, n.weights)) out[k].push(j)
    }
  }
  return out
}
