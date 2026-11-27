/**
 * lib/queryRetry.ts
 * ─────────────────
 * react-query `retry` — 요청이 **틀려서** 실패한 것(4xx)은 다시 보내지 않는다.
 *
 * 앱 기본값(App.tsx `retry: 1`)은 실패를 가리지 않고 한 번 더 부른다. 국면·페어에
 * 없는 종목을 넣으면 같은 400 을 두 번 받으면서 그때마다 공급원(FMP 분당 한도·
 * yfinance IP 한도)을 쓴다 (ISSUES Q-12, D-3). 입력이 그대로면 답도 그대로다.
 * 서버·네트워크 문제(5xx·응답 없음)만 기본값처럼 한 번 더 부른다.
 *
 * React·경로 별칭을 import 하지 않는다 — node 가 그대로 읽는다.
 */

/** axios 오류의 HTTP 상태. 응답이 없으면(네트워크) null. */
export function httpStatus(err: unknown): number | null {
  const s = (err as { response?: { status?: unknown } } | null)?.response?.status
  return typeof s === 'number' ? s : null
}

/** `useQuery({ retry: retryUnlessClientError })` */
export function retryUnlessClientError(failureCount: number, err: unknown): boolean {
  const s = httpStatus(err)
  if (s != null && s >= 400 && s < 500) return false
  return failureCount < 1
}
