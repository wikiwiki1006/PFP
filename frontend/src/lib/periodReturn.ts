/**
 * 누적 수익률(%) 점들의 구간 계산 — 차트 헤더의 구간 수익률과 차트 선의 구간 재기준이
 * **같은 식 하나**를 쓴다 (`compoundBetween`). 예전에는 AlphaTerminal 의 차트 재기준(rebase)과
 * 이 파일의 헤더 수익률이 같은 식을 따로 들고 있었다.
 *
 * 점들은 누적 수익률(%)이고 구간 시작으로 리베이스돼 있을 수도, 아닐 수도 있다.
 * 어느 쪽이든 구간 수익률은 `(100 + 끝) / (100 + 시작) - 1` 이다 (복리 연결).
 * 단순 뺄셈(끝 − 시작)은 복리를 무시해 구간이 길수록 틀린다.
 */

/** 누적 `start`% 시점에서 누적 `end`% 시점까지의 수익률(%). 기준이 −100%(전액 손실)면 null. */
export function compoundBetween(start: number, end: number): number | null {
  const denom = 100 + start
  if (Math.abs(denom) < 1e-9) return null
  return ((100 + end) / denom - 1) * 100
}

/**
 * 차트에 보이는 구간의 수익률 (%).
 *
 * 예전 헤더는 **마지막 날의 누적 %p 변화**를 '포트폴리오 수익률' 로 보였다 —
 * 1M·3M·1Y·전체 어디서나 +1.49% 였고, 같은 순간 1DAY 는 −1.23% 였다 (ISSUES P-13).
 * 값을 만들 수 없으면(점이 둘 미만, 보유 없음) null — 화면은 `—` 를 그린다 (§2.3).
 */
export function periodReturn<T extends Record<string, unknown>>(
  points: readonly T[] | null | undefined,
  key: keyof T,
): number | null {
  const vals = (points ?? [])
    .map((p): unknown => p[key])
    .filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
  if (vals.length < 2) return null
  return compoundBetween(vals[0], vals[vals.length - 1])
}

/** 구간의 첫 유효값 — 차트를 다시 기준 잡을 때의 기준(0%) 점. 없으면 null.
 *  (서버 값을 그대로 받으므로 `isFinite` 는 전역 판정이다 — 예전 AlphaTerminal 과 같은 규칙.) */
export function firstFinite<T>(points: readonly T[], key: keyof T): number | null {
  for (const d of points) {
    const v = d[key] as unknown
    if (v != null && isFinite(v as number)) return v as number
  }
  return null
}

/**
 * 한 점을 구간 첫 점(`base`) 기준 누적 수익률로 — 차트 선용, 소수 둘째 자리.
 * 값이 없으면 undefined (선을 끊는다 — 0 으로 채우면 정체한 것처럼 그려진다).
 * 기준이 없거나 −100% 라 나눌 수 없으면 값 그대로.
 */
export function rebasePct(v: unknown, base: number | null): number | undefined {
  if (v == null || !isFinite(v as number)) return undefined
  const x = Number(v)
  const r = base == null ? null : compoundBetween(base, x)
  return +(r == null ? x : r).toFixed(2)
}
