import { clsx, type ClassValue } from 'clsx'

export function cn(...inputs: ClassValue[]) {
  return clsx(inputs)
}

// 통화 포맷은 여기 두지 않는다.
//
// formatCurrency 는 currency:'USD' 고정, formatLargeNumber 는 '$' 리터럴
// 고정이었다. 시장을 받는 lib/market.ts 의 formatMoney·formatPrice·
// formatCompact·formatAxisPrice 와 나란히 있으면, 다음 사람이 둘 중 아무거나
// 고른다 — 오늘 BollingerChart 툴팁·SectorBarChart·현금 부족 메시지가 전부
// 그렇게 원화를 달러로 표시했다. 같은 일을 하는 함수를 둘 두지 않는다.
// 통화가 붙는 값은 항상 lib/market.ts 를 쓴다.

export function colorForValue(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'text-[#64748b]'
  if (value > 0) return 'text-[#10b981]'
  if (value < 0) return 'text-[#ef4444]'
  return 'text-[#64748b]'
}
