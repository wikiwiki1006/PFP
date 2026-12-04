/**
 * lib/useTickerNames.ts
 * ─────────────────────
 * 티커 → 표시용 이름 사전.
 *
 * 한국 종목은 코드(005930.KS)만 봐서는 어느 회사인지 알 수 없다. 화면 곳곳
 * (거래이력·수익률 목록·실적표·최적화 결과)에서 이름이 필요한데, 종목마다
 * 따로 물으면 목록 하나에 수십 번 왕복이 생긴다. 시장당 한 번만 받아 캐시한다.
 *
 * 미국은 빈 사전이 온다 — 티커가 곧 이름 역할을 해서 바꿀 필요가 없다.
 * 한국 사전은 상장 전체 + ETF·ETN 이다 (중소형주 포함). 화면은 이 사전을 직접 인덱싱하지 말고
 * `tickerName` / `displayTicker` 로 읽는다 — 접미사(.KS/.KQ) 어긋남까지 그쪽이 맞춘다.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '@/api'
import type { Market } from './market'
import { useMarket } from './useMarket'

/** `forMarket` — 화면 시장이 아닌 **종목의 시장** 사전이 필요할 때 (종목 상세: 미국 화면에서 연 삼성전자).
 *  주지 않으면 화면 시장. 키가 시장별이라 한국 화면의 사전과 같은 캐시를 쓴다. */
export function useTickerNames(forMarket?: Market): Record<string, string> {
  const screen = useMarket()
  const market = forMarket ?? screen
  const q = useQuery({
    queryKey: ['ticker-names', market],
    queryFn: async () =>
      (await api.get('/api/market/ticker-names', { params: { market } })).data as Record<string, string>,
    // 상장사 이름은 거의 변하지 않는다. 하루 캐시로 충분하다.
    staleTime: 86_400_000,
    gcTime: 86_400_000,
    enabled: market === 'KR',
  })
  return q.data ?? {}
}

// 이름을 고르는 규칙은 lib/tickerNames.ts 한 곳에 있다 (순수 함수 — e2e/unit/tickerNames.test.mjs).
export { tickerName, displayTicker } from './tickerNames'
