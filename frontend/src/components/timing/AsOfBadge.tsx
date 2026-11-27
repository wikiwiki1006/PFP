/**
 * 일봉으로 그린 패널의 기준일 표지 — "11/23 종가 기준" (문구 규칙은 `asOf.ts`).
 *
 * 막 끝난 세션의 일봉이 아직 없어 데이터가 뒤처졌으면(behind=true) 주황으로
 * "11/23 종가 기준 · 11/24 세션 미반영" 을 적는다. 그 밖에는 흐린 글씨로 기준일만.
 * 예전에는 국면·기술 차트·페어가 아무 표시 없이 전 세션에서 끝났다 (ISSUES R-5).
 */
import type { DataFreshness } from '@/types'
import { asOfLabel } from './asOf'

export default function AsOfBadge({ data, className = '' }: { data: DataFreshness | null | undefined; className?: string }) {
  const l = asOfLabel(data)
  if (!l) return null
  return (
    <span title={l.title}
      className={`text-[10px] whitespace-nowrap px-1.5 py-0.5 rounded border ${l.behind
        ? 'text-[#f59e0b] border-[#f59e0b]/40 bg-[#f59e0b]/10 font-bold'
        : 'text-[#64748b] border-[#1e2d40]'} ${className}`}>
      {l.text}
    </span>
  )
}
