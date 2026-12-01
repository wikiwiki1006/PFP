/**
 * lib/optimizerPrior.ts
 * ─────────────────────
 * Black-Litterman 사전분포 표시 (ISSUES Q-24).
 *
 * 'AI 뷰 반영' 카드의 출발점은 **기준 지수 대비 CAPM 균형수익률**이다 (2026-12-02 —
 * 그 전에는 입력 종목을 시장으로 본 시총 가중 균형수익률, 그 전에는 과거 평균).
 * 화면은 무엇에서 출발했는지 말해야 한다 — 베타를 지수 대비로 못 쟀으면 그 사실도.
 * 문장(`notes`)은 서버가 만든다. 여기서는 라벨과 경고 여부만 정한다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node --test 가 진짜 소스를 부른다).
 */

export interface BLPrior {
  /**
   * 'capm'          — 기준 지수 대비 베타로 만든 균형수익률 π = rf + β(조정)·ERP (2026-12-02~)
   * 'flat_premium'  — 베타를 못 재 모든 종목 β=1
   * 'market_implied'·'historical_mean' — 그 전 방식. 세션에 저장된 옛 결과에만 있다.
   */
  method: 'capm' | 'flat_premium' | 'market_implied' | 'historical_mean'
  /** 'benchmark' = 기준 지수 대비 · 'basket' = 입력 종목 동일 비중 묶음 대비 */
  beta_source?: 'benchmark' | 'basket' | null
  beta_reason?: string | null
  betas?: Record<string, number>
  adjusted_betas?: Record<string, number>
  /** 장기 주식 위험프리미엄 (연, 비율) */
  equity_risk_premium?: number
  // ── 옛 방식(market_implied) 필드 ──
  weights_source?: 'market_cap' | 'equal_weight' | null
  risk_aversion?: number | null
  risk_aversion_source?: 'benchmark' | 'default' | null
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
  /** 표준(기준 지수 대비 베타)이 아니다 — 화면이 주의 색으로 그린다. */
  fallback: boolean
}

const pct = (v: number) => `${(v * 100).toFixed(1)}%`

/**
 * 사전분포 한 줄 요약. 필드가 없는 결과(이 필드 전에 세션에 저장된 것)는 null —
 * 그때 무엇이 쓰였는지 모르므로 단정하지 않는다.
 */
export function priorSummary(prior: BLPrior | null | undefined): PriorSummary | null {
  if (!prior || typeof prior !== 'object') return null
  const rf = prior.risk_free_rate
  const erp = prior.equity_risk_premium
  const formula = typeof rf === 'number' && Number.isFinite(rf) && typeof erp === 'number' && Number.isFinite(erp)
    ? `무위험 ${pct(rf)} + 베타 × 위험프리미엄 ${pct(erp)}`
    : null
  if (prior.method === 'capm') {
    const onIndex = prior.beta_source === 'benchmark'
    const vs = onIndex ? `${prior.benchmark_label || prior.benchmark || '기준 지수'} 대비 베타` : '입력 종목 묶음 대비 베타'
    return {
      label: 'CAPM 균형수익률',
      detail: [formula, vs].filter(Boolean).join(' · ') || null,
      fallback: !onIndex,
    }
  }
  if (prior.method === 'flat_premium') {
    return { label: '모든 종목 같은 균형수익률', detail: formula ? `${formula} (베타 1)` : '베타 계산 실패', fallback: true }
  }
  // ── 옛 결과(세션에 저장된 것) ──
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
