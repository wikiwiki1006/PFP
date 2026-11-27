/**
 * lib/chartProvider.ts
 * ────────────────────
 * 종목 상세 차트를 무엇으로 그릴지. 규칙은 하나다:
 *
 *   · 미국 보통주 모양(`AAPL`, `BRK-B`)  → TradingView 위젯 (components/TradingViewChart.tsx)
 *   · 그 밖의 전부(한국·지수·암호화폐·선물) → 우리가 받은 일봉을 lightweight-charts 로
 *                                           (components/LightweightDailyChart.tsx)
 *
 * `tradingViewSymbol()` 이 null 이면 lightweight-charts 다. 세 번째 경로는 없다.
 *
 * 예전에는 recharts 자체 차트가 `VITE_TICKER_CHART=legacy` / `VITE_KR_TICKER_CHART=legacy`
 * 스위치 뒤에 "임시 전환, 되돌릴 수 있게 남겨 둠" 으로 두 달을 살아 있었다.
 * 2026-11 에 스위치와 함께 지웠다 — 차트 세 벌을 같은 상태로 맞춰 유지하는 비용이
 * 되돌릴 가능성보다 컸다. 되돌려야 하면 git 이력에서 꺼낸다.
 *
 * 한국 종목은 TradingView **위젯**으로 그릴 수 없다. 무료 위젯은 KRX 시세를
 * 표시하지 않는다 — `KRX:005930` 을 넣으면 "TradingView 에서만 제공되는
 * 심볼입니다" 가 뜨고 차트가 빈다 (2026-10-02 실제 위젯으로 확인, 접두사 없는
 * `005930` 도 같다). 거래소 라이선스 문제라 설정으로 풀 수 없다.
 * 그래서 한국은 lightweight-charts(같은 회사의 렌더링 엔진)로 그린다.
 */

import type { Market } from './market'

/** 차트 위에 겹쳐 그릴 지표. 스토캐스틱은 항상 나오고(기본 화면), 이것들은
 *  사용자가 골라 더한다. 두 차트(위젯·lightweight)가 같은 상태를 쓴다. */
export const MA_PERIODS = [20, 50, 200] as const
export type MaPeriod = typeof MA_PERIODS[number]
export type ChartOverlays = { bb: boolean; ma: Record<MaPeriod, boolean> }
export const NO_OVERLAYS: ChartOverlays = { bb: false, ma: { 20: false, 50: false, 200: false } }

/** 차트 가격 표기에 쓸 통화(시장). 화면의 시장 설정이 아니라 **티커**로 정한다 —
 *  미국 화면에서 한국 종목을 열어도 원화로 그려야 한다 (CLAUDE.md §1.4).
 *
 *  지수(`^KS11`)도 시장은 갖지만 값은 통화가 아니다 — 금액으로 찍을지는
 *  `isIndexTicker` 로 따로 가른다 (lib/priceAxis.ts `priceUnitOf`). */
export function priceMarketOf(ticker: string): Market {
  return /\.(KS|KQ)$/i.test(ticker) || /^\^KQ11$|^\^KS11$/i.test(ticker) ? 'KR' : 'US'
}

/** 야후 지수 심볼(`^GSPC` `^KS11` `^TNX`)인가. 지수는 포인트(또는 금리)라
 *  `₩4,870` · `$4.25` 처럼 통화 기호를 붙이면 틀린 말이 된다 (ISSUES Q-15). */
export function isIndexTicker(ticker: string | null | undefined): boolean {
  return !!ticker && ticker.trim().startsWith('^')
}

/** 야후 티커 → TradingView 심볼. 위젯으로 그릴 수 없으면 null (→ lightweight-charts).
 *
 *  미국 보통주 모양(`AAPL`, `BRK-B`)만 넘긴다. 거래소 접두사는 붙이지 않는다 —
 *  응답에 거래소 정보가 없고, 접두사 없이 넣어도 위젯이 미국 상장을 찾는다
 *  (`AAPL` 과 `NASDAQ:AAPL` 이 같은 차트를 냈다).
 *  지수(`^GSPC`)·한국(`.KS`/`.KQ`)·암호화폐(`BTC-USD`)·선물(`CL=F`)은 표기
 *  규칙이 달라 잘못된 종목이 뜰 수 있으므로 넘기지 않는다. */
export function tradingViewSymbol(ticker: string | null | undefined): string | null {
  if (!ticker) return null
  const t = ticker.trim().toUpperCase()
  if (!/^[A-Z]{1,5}(-[A-Z])?$/.test(t)) return null
  return t.replace('-', '.')            // 야후 BRK-B → TradingView BRK.B
}
