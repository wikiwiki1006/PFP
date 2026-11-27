/**
 * lib/optimizerPrior.ts
 * ─────────────────────
 * Black-Litterman 사전분포 표시 (ISSUES Q-24).
 *
 * 'AI 뷰 반영' 카드의 출발점이 과거 평균에서 **시총 가중 균형수익률**로 바뀌었다
 * (운영자 결정 2026-11-23). 화면은 무엇에서 출발했는지 말해야 한다 — 시총을 못 구해
 * 동일 비중으로 바꿨거나 기준 지수로 위험회피계수를 못 구했으면 그 사실도.
 * 문장(`notes`)은 서버가 만든다. 여기서는 라벨과 경고 여부만 정한다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node --test 가 진짜 소스를 부른다).
 */

export interface BLPrior {
  method: 'market_implied' | 'historical_mean'
  weights_source: 'market_cap' | 'equal_weight' | null
  weights_reason: string | null
  market_weights: Record<string, number>
  missing_market_cap: string[]
  risk_aversion: number | null
  risk_aversion_source: 'benchmark' | 'default' | null
  risk_aversion_reason: string | null
  risk_free_rate: number
  /** 종목별 균형수익률 (연, 비율). */
  returns: Record<string, number>
  benchmark?: string
  benchmark_label?: string
  /** 표준에서 벗어난 이유 — 그대로 그린다. 표준이면 빈 배열. */
  notes?: string[]
}

export type PosteriorSource = 'black_litterman' | 'equilibrium_prior' | 'historical_mean'

export interface PriorSummary {
  label: string
  detail: string | null
  /** 표준(시총 비중 + 기준 지수의 δ)이 아니다 — 화면이 주의 색으로 그린다. */
  fallback: boolean
}

/**
 * 사전분포 한 줄 요약. 필드가 없는 결과(이 필드 전에 세션에 저장된 것)는 null —
 * 그때 무엇이 쓰였는지 모르므로 '시가총액 가중' 이라고 단정하지 않는다.
 */
export function priorSummary(prior: BLPrior | null | undefined): PriorSummary | null {
  if (!prior || typeof prior !== 'object') return null
  if (prior.method === 'historical_mean') {
    return { label: '과거 평균 수익률', detail: '균형수익률 계산 실패', fallback: true }
  }
  if (prior.method !== 'market_implied') return null
  const byCap = prior.weights_source === 'market_cap'
  const ra = prior.risk_aversion
  const raText = typeof ra === 'number' && Number.isFinite(ra)
    ? (prior.risk_aversion_source === 'benchmark'
        ? `δ ${ra.toFixed(2)} · ${prior.benchmark_label || prior.benchmark || '기준 지수'} 기준`
        : `δ ${ra.toFixed(1)} · 관례값`)
    : null
  return {
    label: byCap ? '시가총액 가중 균형수익률' : '동일 비중 균형수익률',
    detail: raText,
    fallback: !byCap || prior.risk_aversion_source !== 'benchmark',
  }
}

/** 사후수익이 BL 결합 결과가 아닐 때의 안내. 정상(BL)이거나 모르면 null. */
export function posteriorNote(source: string | null | undefined): string | null {
  if (source === 'equilibrium_prior') {
    return 'AI 뷰를 결합하지 못해 BL 사후수익 칸은 균형수익률 그대로입니다.'
  }
  if (source === 'historical_mean') {
    return 'AI 뷰를 결합하지 못해 BL 사후수익 칸은 과거 평균 수익률입니다.'
  }
  return null
}
