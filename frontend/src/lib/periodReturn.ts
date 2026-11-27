/**
 * 차트에 보이는 구간의 수익률 (%).
 *
 * 점들은 누적 수익률(%)이고 구간 시작으로 리베이스돼 있을 수도, 아닐 수도 있다.
 * 어느 쪽이든 구간 수익률은 `(100 + 끝) / (100 + 시작) - 1` 이다 (복리 연결).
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
  const denom = 100 + vals[0]
  if (Math.abs(denom) < 1e-9) return null
  return ((100 + vals[vals.length - 1]) / denom - 1) * 100
}
