/**
 * lib/useDemoQuery.ts
 * ───────────────────
 * 비로그인 상태에서 개인 데이터 쿼리를 예시 데이터로 대체하는 헬퍼.
 *
 * 로그인하지 않았으면 서버를 부르지 않고(어차피 401) 예시 값을 돌려준다.
 * 화면은 정상적으로 그려지고, LockedPreview 가 그 위에 흐림과 안내를 씌운다.
 *
 * 로그인 상태에서는 예시 데이터가 절대 섞이지 않는다 — enabled 로 실제 쿼리만
 * 돌고, 반환값도 쿼리 결과 그대로다.
 */
import { useQuery, type UseQueryOptions } from '@tanstack/react-query'
import { useAuth } from './AuthContext'
import { useMarket } from './useMarket'

export function useDemoQuery<T>(
  key: unknown[],
  queryFn: () => Promise<T>,
  demo: T,
  options?: Omit<UseQueryOptions<T, Error, T, readonly unknown[]>, 'queryKey' | 'queryFn'>,
) {
  const { isAuthed, loading, prefetch } = useAuth()
  // 키 끝에 **시장**을 붙인다 (§2.1). 이 훅의 쿼리는 전부 개인 포트폴리오 조회이고, axios
  // 인터셉터가 지금 시장을 요청에 싣는다 — 키에 시장이 없으면 시장이 메모리에서만 바뀌는
  // 경로(로그인 응답의 기본 시장, AuthContext)에서 다른 시장의 응답이 그대로 남는다
  // (검증 2026-11-30). 끝에 붙여 두면 `invalidateQueries({ queryKey: ['holdings-raw'] })`
  // 같은 접두사 무효화는 그대로 두 시장 모두에 걸린다.
  const market = useMarket()
  // 가입 확인이 끝나기 전이라도 같은 계정의 세션이 복원된 동안에는 미리 받는다 (AuthContext `prefetch`).
  // 받은 값은 아래처럼 로그인이 확인된 뒤에만 돌려준다 — 그 전에는 예전처럼 예시 데이터다.
  const enabled = ((isAuthed && !loading) || prefetch) && (options?.enabled ?? true)

  const q = useQuery<T, Error, T, readonly unknown[]>({
    ...options,
    queryKey: [...key, market],
    queryFn,
    enabled,
  })

  if (isAuthed) return q

  // 비로그인 — 예시 데이터를 성공 상태로 흉내 낸다. 로딩 스피너가 뜨면
  // 미리보기가 영영 비어 보이므로 isLoading 은 false 로 고정한다.
  return { ...q, data: demo, isLoading: false, isError: false, error: null } as typeof q
}
