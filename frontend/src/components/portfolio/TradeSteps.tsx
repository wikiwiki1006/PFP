/**
 * components/portfolio/TradeSteps.tsx
 * ───────────────────────────────────
 * 단계식 거래 입력(종목 → 거래일 → 단가 → 수량)의 작은 조각들 — 등록 마법사와 추가 매수/매도가
 * 같이 쓴다. 단계 규칙은 lib/tradeEntry.ts, 그날 종가 채움은 lib/useCloseFill.ts.
 *
 * 색은 기존 임의값 클래스만 쓴다 — 밝은 테마는 쓰인 클래스를 스캔해 만든다 (styles/light-theme.css).
 */
import { ArrowRight, Check, Pencil, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { TradeStep } from '@/lib/tradeEntry'

export const STEP_LABEL: Record<TradeStep, string> = {
  ticker: '종목', date: '거래일', price: '단가', qty: '수량',
}

/** 끝난 단계의 요약 줄 — 누르면 그 단계로 돌아간다.
 *  `chip` 은 데스크탑 하단 바(한 줄)용 작은 알약, 아니면 폭 전체 줄. */
export function StepSummary({
  step, label, value, sub, onEdit, chip = false, mono = false,
}: {
  step: TradeStep
  label?: string
  value: React.ReactNode
  sub?: React.ReactNode
  onEdit: () => void
  chip?: boolean
  mono?: boolean
}) {
  const name = label ?? STEP_LABEL[step]
  if (chip) {
    return (
      <button type="button" onClick={onEdit} data-testid={`step-summary-${step}`}
        title={`${name} 바꾸기`} aria-label={`${name} 바꾸기`}
        className="inline-flex max-w-[16rem] flex-shrink-0 items-center gap-1.5 rounded border border-[#1e2d40] bg-[#0b1220] px-2 py-1.5 text-sm transition-colors hover:border-[#10b981]/50">
        <span className="text-[10px] text-[#64748b]">{name}</span>
        <span className={cn('min-w-0 truncate text-[#e2e8f0]', mono && 'font-mono')}>{value}</span>
        <Pencil className="h-3 w-3 flex-shrink-0 text-[#64748b]" />
      </button>
    )
  }
  return (
    <button type="button" onClick={onEdit} data-testid={`step-summary-${step}`}
      aria-label={`${name} 바꾸기`}
      className="flex w-full min-w-0 items-center gap-2 rounded-lg border border-[#1e2d40] bg-[#0b1220] px-3 py-2 text-left transition-colors hover:border-[#10b981]/50">
      <span className="w-12 flex-shrink-0 text-[11px] font-semibold text-[#7d8ca3]">{name}</span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className={cn('truncate text-[13px] text-[#e2e8f0]', mono && 'font-mono')}>{value}</span>
        {sub && <span className="truncate text-[11px] text-[#64748b]">{sub}</span>}
      </span>
      <Pencil className="h-3.5 w-3.5 flex-shrink-0 text-[#64748b]" />
    </button>
  )
}

/** 단가 칸 아래 한 줄 — 무엇으로 채웠는지(또는 왜 비었는지). */
export function CloseNote({ note, loading, failed, className }: {
  note: string; loading?: boolean; failed?: boolean; className?: string
}) {
  if (!note) return null
  return (
    <p data-testid="close-note" aria-live="polite"
      className={cn('flex items-center gap-1 text-[11px] leading-snug break-keep',
        failed ? 'text-[#f59e0b]' : 'text-[#7d8ca3]', className)}>
      {loading && <Loader2 className="h-3 w-3 flex-shrink-0 animate-spin text-[#10b981]" />}
      <span>{note}</span>
    </p>
  )
}

/** '다음' — 누르는 동안 입력칸의 포커스를 지킨다(onMouseDown) — 종목 칸의 blur 해석과 경주하지 않게. */
export function NextButton({ onClick, disabled, compact = false, label = '다음', finish = false }: {
  onClick: () => void; disabled?: boolean; compact?: boolean; label?: string
  /** 마지막 단계(줄 완료) — 화살표 대신 체크 */
  finish?: boolean
}) {
  const Icon = finish ? Check : ArrowRight
  return (
    <button type="button" data-testid="step-next"
      onMouseDown={e => e.preventDefault()}
      onClick={onClick} disabled={disabled}
      className={cn(
        'flex flex-shrink-0 items-center justify-center gap-1 font-semibold transition-colors disabled:opacity-40',
        compact
          ? 'rounded border border-[#10b981]/50 bg-[#10b981]/15 px-2.5 py-1.5 text-sm text-[#10b981] hover:bg-[#10b981]/20'
          : 'h-11 w-full rounded-lg border border-[#10b981]/50 bg-[#10b981]/15 text-[14px] text-[#10b981] hover:bg-[#10b981]/20',
      )}>
      {label} <Icon className={compact ? 'h-3.5 w-3.5' : 'h-4 w-4'} />
    </button>
  )
}
