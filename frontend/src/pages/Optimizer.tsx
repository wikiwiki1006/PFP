import { useState, useEffect, useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import {
  BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Cell,
} from 'recharts'
import { Brain, Plus, X, Download, ChevronRight, TrendingUp, TrendingDown, Minus, Square, Info, Lock } from 'lucide-react'
import { useLoginPrompt } from '@/components/auth/LockedPreview'
import LoadingSpinner from '@/components/LoadingSpinner'
import { startAIOptimizeJob, getAIOptimizeJob, cancelAIOptimizeJob, getHoldings, checkTickerExists, searchTickers } from '@/api'
import { AiGeneratedNote, AI_LABEL_OPTIMIZER_VIEW } from '@/components/Disclaimer'
import type { AIOptimizationResult, OptimizationMode } from '@/types'
import { cn, colorForValue } from '@/lib/utils'
import { formatPrice, type Market } from '@/lib/market'
import { useMarket } from '@/lib/useMarket'
import { marketSession } from '@/lib/marketStorage'
import { useTickerNames, displayTicker, tickerName } from '@/lib/useTickerNames'
import TickerLabel from '@/components/TickerLabel'
import { priceMarketOf } from '@/lib/chartProvider'
import {
  addChip, settleChip, removeChip, pickCandidate, chipsFromTickers, confirmedTickers,
  runBlocker, resolveOptimizerInput, chipLabel, type TickerChip,
} from '@/lib/optimizerTickers'
import { priorSummary, posteriorNote, type BLPrior, type PosteriorSource } from '@/lib/optimizerPrior'
import { RISK_ROWS, riskValue, realizedWindowLabel, type RealizedWindow } from '@/lib/optimizerRisk'
import { placePopover, fitLabel, frontierLayout, circledIndex } from '@/lib/optimizerLayout'
import { useIsMobile } from '@/lib/useIsMobile'
import { orderedWeights, sameWeightPeers } from '@/lib/optimizerWeights'
import CountUp from '@/components/motion/CountUp'

// 서버 응답의 사전분포(ISSUES Q-24)·사후수익 출처. 공용 타입(types/index.ts)에는 아직
// 없어 이 화면에서만 넓힌다. 이 필드 전에 세션에 저장된 결과에는 없을 수 있다.
type OptimizerResult = AIOptimizationResult & {
  prior?: BLPrior | null
  posterior_source?: PosteriorSource
  /** 실제로 적용한 종목당 비중 [최소, 최대] — 상한 70% (운영자 결정 2026-11-23). */
  weight_bounds?: [number, number] | null
  /** 리스크 표 실현 지표를 계산한 일별 수익 구간. 옛 세션 결과에는 없다. */
  realized_window?: RealizedWindow | null
  /** 이 결과에 쓴 무위험이자율과 출처 (국채 3년). 옛 세션 결과에는 없다. */
  risk_free?: RiskFreeInfo | null
  /** 네 카드가 모두 같은 비중이고 최대 비중이 종목당 상한에 걸렸을 때만 서버가 주는 안내 문장.
      옛 세션 결과에는 없다 → 아무것도 그리지 않는다. */
  cap_notice?: string | null
}

interface RiskFreeInfo {
  rate: number
  /** 'y3' 국채 3년(미 국채 · 국고채) · 'base_rate' 한국 기준금리 · 'fallback' 대체값 · 'request' 요청 값 */
  source: 'request' | 'y3' | 'base_rate' | 'fallback'
  label: string
  as_of: string | null
}

// 요청에 실어 보내는 무위험이자율. 서버가 시장의 국채 3년 금리(미 국채 · 국고채)로 바꾸고
// 결과의 `risk_free.rate` 로 알려 준다 — 화면 계산(프론티어 색·안내 문구)은 그 값을 쓴다.
// 이 값은 출처를 못 받은 옛 결과의 대체값일 뿐이다.
const RISK_FREE = 0.04

/** 결과에 실린 무위험이자율. 필드가 없는 옛 결과는 요청 값(4%)이다. */
function resultRiskFree(r: { risk_free?: RiskFreeInfo | null } | null | undefined): number {
  const v = r?.risk_free?.rate
  return typeof v === 'number' && Number.isFinite(v) ? v : RISK_FREE
}

// ─── Module-level cache (SPA 내 페이지 이동 시에도 유지) ─────────────────────

let _cachedResult: OptimizerResult | null = null
try {
  const s = marketSession.get('opt_result')
  if (s) _cachedResult = JSON.parse(s)
} catch {}

// ─── Constants ────────────────────────────────────────────────────────────────

const TOOLTIP_STYLE = {
  backgroundColor: '#111827',
  border: '1px solid #1e2d40',
  borderRadius: '6px',
  color: '#e2e8f0',
  fontSize: '11px',
}

// basis: 이 카드의 '기대수익'이 어느 기대수익률 벡터(mu)로 계산됐는지.
// 2026-12-02 부터 서버가 네 카드 모두 같은 잣대(BL 사후 + 같은 공분산)로 잰다 —
// 비중이 같으면 기대수익·변동성도 같다. '위험대비 수익 최대' 는 비중만 과거 평균으로
// 정하고, 과거 평균으로 잰 값은 카드 안에 '과거 기준' 으로 따로 적는다.
const OPT_CARDS = [
  {
    key: 'black_litterman' as const,
    title: 'AI 뷰 반영 비중',
    subtitle: 'Black-Litterman + AI 뷰',
    color: '#8b5cf6',
    text: 'text-[#8b5cf6]',
    basis: 'BL 사후',
    // 출발점은 기준 지수 대비 CAPM 균형수익률이다 — 과거 수익률이 아니다 (ISSUES Q-24).
    desc: '기준 지수 대비 베타로 계산한 균형수익률에서 출발해, AI 전망을 신뢰도만큼 베이즈 방식으로 반영해 계산한 비중',
  },
  {
    key: 'max_sharpe_hist' as const,
    title: '위험대비 수익 최대',
    subtitle: '과거 데이터 기반 Max Sharpe',
    color: '#3b82f6',
    text: 'text-[#3b82f6]',
    // 비중은 과거 기하평균(mu_hist)으로 정하지만 기대수익은 다른 카드와 같은 BL 사후로 잰다.
    // 과거 평균으로 잰 값은 `expected_return_hist` 로 와서 카드 안에 따로 적는다.
    basis: 'BL 사후',
    desc: '과거 수익률 데이터로 샤프비율을 최대화하는 비중 (AI 뷰 미반영). 기대수익은 다른 카드와 같은 기준으로 표시합니다.',
  },
  {
    key: 'hrp' as const,
    title: '헤지 방어',
    subtitle: 'HRP · 계층적 리스크 패리티',
    color: '#10b981',
    text: 'text-[#10b981]',
    basis: 'BL 사후',
    desc: '상관관계로 자산을 군집화한 뒤 클러스터 간·내부로 리스크를 나눠 배분합니다. 비슷한 성격의 종목에 비중이 쏠리지 않아 자연스러운 헤지가 됩니다.',
  },
  {
    key: 'target_return' as const,
    title: '목표 수익률 달성',
    subtitle: 'Efficient Return (최소 위험)',
    color: '#f59e0b',
    text: 'text-[#f59e0b]',
    basis: 'BL 사후',
    desc: '목표 수익률에 대응하는 최소 위험 비중. 해당 비중일 때의 예상 변동성·샤프비율입니다.',
  },
]

// 방식 색 → 글자 클래스. 인라인 color 는 라이트 테마 재정의(light-theme.css)가 닿지 않아 흰 바탕에서
// 호박색 글자가 흐려진다 — 생성기가 진하게 바꿔 주는 임의값 클래스로 쓴다.
const METHOD_TEXT: Record<string, string> = {
  '#8b5cf6': 'text-[#8b5cf6]', '#3b82f6': 'text-[#3b82f6]', '#10b981': 'text-[#10b981]', '#f59e0b': 'text-[#f59e0b]',
}
function methodText(color: string): string {
  return METHOD_TEXT[color.toLowerCase()] ?? 'text-[#e2e8f0]'
}

// 입력 예시는 시장을 따라간다. RegimePanel 이 같은 형태를 이미 쓴다
// (MARKET_DEFAULTS 의 hint) — 한국 화면에서 미국 티커를 예시로 보여 주면
// 사용자는 그 형식으로 입력해야 하는 줄 안다.
const TICKER_HINT: Record<Market, string> = {
  US: 'AAPL MSFT NVDA... (Enter로 추가)',
  KR: '삼성전자 SK하이닉스... (Enter로 추가)',
}

const GLOSSARY: Record<string, string> = {
  '샤프비율': '(기대수익률 - 무위험이자율) / 변동성. 위험 한 단위당 초과수익입니다. 높을수록 효율적입니다.',
  '변동성': '수익률의 표준편차를 연간화한 수치입니다. 낮을수록 안정적이지만 기대수익도 제한됩니다.',
  '효율적 프론티어': '동일 위험에서 최대 수익, 동일 수익에서 최소 위험을 실현하는 포트폴리오 집합입니다. 이 선 위의 포트폴리오만 최적입니다.',
  'BL 사후수익률': '균형수익률(출발점)과 AI 전망을 Black-Litterman 방식으로 결합한 사후(posterior) 기대수익률입니다. 전망의 신뢰도가 높을수록 AI 예상수익 쪽으로, 낮을수록 균형수익률 쪽으로 갑니다.',
  '균형수익률': '시장 전체가 적정 가격이라고 볼 때 각 종목에 기대할 수 있는 수익률입니다. π = 무위험이자율(미 국채 3년 · 한국 국고채 3년) + 베타 × 장기 주식 위험프리미엄(미국 5.0% · 한국 5.5%). 베타는 기준 지수(S&P 500 · 코스피) 대비로 재고 1 쪽으로 조정합니다(0.67β + 0.33). Black-Litterman 의 출발점이며, 과거 수익률을 그대로 쓰지 않으므로 최근 많이 오른 종목에 비중이 쏠리지 않습니다.',
  // 리스크 표의 실현 지표 — 분석 기간 동안 그 비중을 그대로 들고 있었다면의 값 (lib/optimizerRisk.ts).
  '실현 수익률': '분석 기간 동안 이 비중을 그대로 들고 있었다면 얻었을 연환산 수익률(복리)입니다. 비중을 같은 기간 데이터로 정했으므로 표본 내 값이며, 미래 수익을 뜻하지 않습니다.',
  '실현 변동성': '분석 기간 동안 이 비중 포트폴리오의 일별 수익률 표준편차를 연환산한 값입니다.',
  '실현 샤프': '(실현 연환산 수익률 − 무위험이자율) / 실현 변동성. 소르티노·칼마와 같은 기간·같은 수익률로 계산합니다.',
  '기대 샤프': '(카드의 기대수익률 − 무위험이자율) / 예상 변동성(Ledoit-Wolf 공분산). 카드 위에 적힌 기대 샤프와 같은 사전 추정치이며, 위 실현 지표와는 잣대가 다릅니다.',
  '소르티노': '(실현 연환산 수익률 − 무위험이자율) / 하방편차. 샤프와 달리 손실 방향의 변동만 위험으로 봅니다. 1 이상이면 양호합니다.',
  '최대낙폭': 'MDD (Max Drawdown). 분석 기간 중 최고점 대비 최대 손실폭입니다. 과거 최악 시나리오의 하락 크기를 보여줍니다.',
  '칼마비율': '실현 연환산 수익률 / |MDD|. 같은 기간의 낙폭 위험 대비 수익입니다. 0.5 이상이면 양호, 1 이상이면 우수합니다.',
  // 벤치마크를 문구에 박지 않는다. 이 화면의 베타는 아직 SPY 고정이지만
  // (portfolio_optimizer:895 가 하드코딩), 포트폴리오 화면의 베타는 이미
  // 시장별 지수로 계산된다. 같은 단어가 화면마다 다른 기준을 가리키는
  // 상태라, 문구가 특정 지수를 단정하면 둘 중 하나는 거짓이 된다.
  '베타': '시장 지수 대비 민감도. 1이면 지수와 동일하게 움직이며, 1 초과면 더 크게 반응합니다.',
  'HRP': '계층적 리스크 패리티(Hierarchical Risk Parity). 상관계수 거리로 자산을 계층 군집화한 뒤, 클러스터 간에는 분산에 반비례하게, 클러스터 내부에서는 다시 같은 방식으로 비중을 나눕니다. 공분산 역행렬을 쓰지 않아 종목이 많아도 안정적이며, 상관 높은 자산군에 비중이 쏠리는 현상을 막습니다.',
  // 하루 기준이다 (backend portfolio_optimizer._compute_extended_metrics). 예전 설명은 '평균
  // 연손실' 이었고 서버도 일간 꼬리 평균에 √252 를 곱해 롱 온리에 −141.9% 같은 불가능한 값이
  // 떴다 (QA 2026-11-25). 단위를 이름과 설명 둘 다에 적는다.
  '일간 CVaR 95%': '조건부 VaR(기대 손실). 과거 일 수익률 중 가장 나빴던 5% 날들의 하루 평균 손실입니다. 하루 기준이라 −100% 아래로 내려가지 않으며, 절댓값이 클수록 극단적 하락일의 손실이 큽니다.',
}

// ─── Sub-components ───────────────────────────────────────────────────────────

// 풀이 상자는 body 에 고정 위치로 띄운다. 예전에는 낱말 안의 absolute 상자라 휴대폰에서
// 오른쪽이 100px 넘게 잘렸고(main 의 overflow-x-hidden), 표의 가로 스크롤 상자 안에서는
// 데스크탑에서도 위가 잘려 제목이 안 보였다 (모바일 QA OPT-5). 마우스는 올리면 열리고,
// 손가락은 눌러서 열고 닫는다 — 닫기 단추·바깥 누르기·Esc·스크롤로도 닫힌다.
const TIP_WIDTH = 256
function GlossaryTip({ term }: { term: string }) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{ left: number; top: number; width: number } | null>(null)
  const anchorRef = useRef<HTMLSpanElement>(null)
  const popRef = useRef<HTMLDivElement>(null)
  const lastPointer = useRef<string>('')
  const isMobile = useIsMobile()
  const def = GLOSSARY[term]

  useLayoutEffect(() => {
    if (!open) { setPos(null); return }
    const place = () => {
      const a = anchorRef.current?.getBoundingClientRect()
      const p = popRef.current
      if (!a || !p) return
      const vw = window.innerWidth
      // 휴대폰은 양옆 16px 을 남긴 화면 폭 상자, 데스크탑은 예전 폭(w-64).
      const want = isMobile ? vw - 32 : TIP_WIDTH
      setPos(placePopover(
        { left: a.left, top: a.top, bottom: a.bottom },
        { width: want, height: p.offsetHeight },
        { width: vw, height: window.innerHeight },
        { gutter: isMobile ? 16 : 8 },
      ))
    }
    place()
    const close = () => setOpen(false)
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node
      if (anchorRef.current?.contains(t) || popRef.current?.contains(t)) return
      setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    // 본문(main)이 스크롤 상자라 capture 로 받는다 — 상자가 낱말에서 떨어져 떠 있지 않게.
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, isMobile])

  if (!def) return <span>{term}</span>
  return (
    <span ref={anchorRef} className="relative inline-flex items-center gap-0.5">
      <span
        role="button"
        tabIndex={0}
        aria-expanded={open}
        // 휴대폰: 위아래 여백으로 누름 칸을 40px 가까이 늘리고 음수 여백으로 줄 높이는 그대로 둔다.
        className="underline decoration-dotted decoration-[#4a5568] cursor-help break-keep py-2.5 -my-2.5 md:py-0 md:my-0"
        onPointerDown={e => { lastPointer.current = e.pointerType }}
        onPointerEnter={e => { if (e.pointerType === 'mouse') setOpen(true) }}
        onPointerLeave={e => { if (e.pointerType === 'mouse') setOpen(false) }}
        // 마우스는 이미 열려 있으니 누르면 그대로 둔다. 손가락·키보드는 여닫는다.
        onClick={() => setOpen(o => lastPointer.current === 'mouse' ? true : !o)}
        onKeyDown={e => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); lastPointer.current = ''; setOpen(o => !o) }
        }}
      >
        {term}
      </span>
      <Info className="w-2.5 h-2.5 text-[#4a5568]" />
      {open && createPortal(
        <div ref={popRef} role="tooltip" data-glossary-tip=""
          className="fixed z-[1000] bg-[#1e293b] border border-[#334155] rounded-lg px-3 py-2.5 text-[10px] text-[#cbd5e1] shadow-xl leading-relaxed normal-case tracking-normal font-normal text-left break-keep"
          style={{
            left: pos?.left ?? 0, top: pos?.top ?? 0,
            width: pos?.width ?? (isMobile ? 'calc(100vw - 32px)' : TIP_WIDTH),
            // 자리를 재기 전 한 프레임은 숨긴다 — 0,0 에서 번쩍이지 않게.
            visibility: pos ? 'visible' : 'hidden',
          }}>
          <div className="flex items-center justify-between gap-2 mb-1 flex-nowrap">
            <strong className="text-[#94a3b8] block">{term}</strong>
            <button type="button" aria-label="설명 닫기" onClick={() => setOpen(false)}
              className="md:hidden -my-3 -mr-2 w-10 h-10 shrink-0 inline-flex items-center justify-center text-[#94a3b8] hover:text-[#e2e8f0]">
              <X className="w-4 h-4" />
            </button>
          </div>
          {def}
        </div>,
        document.body,
      )}
    </span>
  )
}

function SentimentBadge({ s }: { s: string }) {
  if (s === 'Bullish') return (
    <span className="flex items-center gap-0.5 text-[#10b981] text-xs font-medium">
      <TrendingUp className="w-3 h-3" /> Bullish
    </span>
  )
  if (s === 'Bearish') return (
    <span className="flex items-center gap-0.5 text-[#ef4444] text-xs font-medium">
      <TrendingDown className="w-3 h-3" /> Bearish
    </span>
  )
  return (
    <span className="flex items-center gap-0.5 text-[#64748b] text-xs font-medium">
      <Minus className="w-3 h-3" /> Neutral
    </span>
  )
}

function WeightsBar({ weights, order, color }: {
  weights: { [t: string]: number }
  /** 입력 종목 순서 — 네 카드의 같은 칸이 같은 종목이 되게 고정한다 (lib/optimizerWeights). */
  order: readonly string[]
  color?: string
}) {
  const names = useTickerNames()
  const data = orderedWeights(weights, order)
    .map(([ticker, w]) => ({ ticker, w: +(w * 100).toFixed(1) }))
  const COLORS = ['#8b5cf6', '#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#06b6d4', '#ec4899', '#a78bfa']
  return (
    <ResponsiveContainer width="100%" height={150}>
      <BarChart data={data} margin={{ top: 4, right: 8, left: -16, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#1e2d40" vertical={false} />
        {/* 축 이름은 전부 그린다(interval 0). 기본값은 겹칠 것 같은 이름을 **조용히 뺐다** —
            한국 종목 막대 4개에 이름 3개라 어느 막대가 어느 종목인지 알 수 없었다 (OPT-6).
            대신 칸 폭에 맞춰 말줄임하고, 전체 이름은 title 로 남긴다. */}
        <XAxis dataKey="ticker" tickLine={false} axisLine={false} interval={0}
               tick={(p: { x: number; y: number; width?: number; visibleTicksCount?: number; payload: { value: string } }) => {
                 const full = displayTicker(p.payload.value, names)
                 const per = p.width && p.visibleTicksCount ? p.width / p.visibleTicksCount : 60
                 return (
                   <text x={p.x} y={p.y} dy="0.71em" textAnchor="middle" fill="#94a3b8" fontSize={10}
                     className="recharts-cartesian-axis-tick-value">
                     <title>{full}</title>
                     {fitLabel(full, per - 4, 10)}
                   </text>
                 )
               }} />
        <YAxis tick={{ fill: '#64748b', fontSize: 10 }} tickLine={false} axisLine={false}
          tickFormatter={(v) => `${v}%`} />
        <Tooltip contentStyle={TOOLTIP_STYLE} formatter={(v: number) => [`${v.toFixed(1)}%`, '비중']}
          labelStyle={{ color: '#e2e8f0' }} />
        <Bar dataKey="w" radius={[2, 2, 0, 0]}>
          {data.map((_, i) => (
            <Cell key={i} fill={color ?? COLORS[i % COLORS.length]} fillOpacity={0.85} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  )
}

function OptCard({
  card, mode, targetReturn, effectiveTarget, order, samePeers, riskFree,
}: {
  /** 이 결과에 쓴 무위험이자율 (시장의 국채 3년). */
  riskFree: number
  card: typeof OPT_CARDS[number]
  mode: OptimizationMode | null
  targetReturn: number
  effectiveTarget?: number
  /** 입력 종목 순서 — 막대·목록을 이 순서로 고정한다. */
  order: readonly string[]
  /** 비중이 같은 다른 카드의 제목. */
  samePeers: string[]
}) {
  const names = useTickerNames()
  const isMobile = useIsMobile()
  const [expanded, setExpanded] = useState(false)
  // 휴대폰은 막대 차트 대신 종목별 목록을 펼쳐 둔다 — 이름·막대·% 가 한 줄씩이라
  // 좁은 폭에서 이름이 빠지지 않는다 (OPT-6).
  const showList = expanded || isMobile
  const showAdjusted = card.key === 'target_return' && effectiveTarget != null
    && Math.abs(effectiveTarget - targetReturn) > 0.002

  return (
    <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg overflow-hidden">
      {/* 카드 머리 위 2px 선과 제목 글자는 방식 색 — 차트·범례·비중 막대와 같은 색으로 카드를 잇는다.
          바탕칠은 쓰지 않는다 (2026-12 디자인 정리 → 운영자: 필요한 글자는 색을 넣어도 된다). */}
      <div className="px-4 pt-4 pb-3 border-b border-[#1e2d40]"
        style={{ borderTop: `2px solid ${card.color}` }}>
        <div className="flex items-start justify-between gap-2">
          <div className="flex-1">
            <p className="text-[10px] text-[#64748b]">
              {card.key === 'hrp' ? <><GlossaryTip term="HRP" /> · 계층적 리스크 패리티</> : card.subtitle}
            </p>
            <h3 className={cn('text-sm font-bold mt-0.5', card.text)}>{card.title}</h3>
          </div>
          {card.key === 'target_return' && (
            <div className="text-right shrink-0">
              <span className="badge badge-warn font-mono text-xs">
                목표 {(targetReturn * 100).toFixed(0)}%
              </span>
              {showAdjusted && effectiveTarget != null && (
                <p className="text-[9px] text-[#64748b] mt-0.5">
                  실제 적용 {(effectiveTarget * 100).toFixed(1)}%
                </p>
              )}
            </div>
          )}
        </div>
        <p className="text-[10px] text-[#4a5568] mt-1.5 leading-relaxed">{card.desc}</p>
      </div>

      {mode ? (
        <div className="p-4 space-y-3">
          {/* 핵심 지표 */}
          {/* 3칸 고정 — mobile.css 는 380px 이하에서 grid-cols-3 을 1열로 내리는데, 이 짧은
              숫자 세 개는 90px 칸에 충분히 들어가고 1열이면 카드 높이가 세 배가 된다 (OPT-10). */}
          <div className="grid grid-cols-[repeat(3,minmax(0,1fr))] gap-2">
            {[
              { label: `기대수익 · ${card.basis}`, value: `${(mode.expected_return * 100).toFixed(1)}%`,
                tone: mode.expected_return >= 0 ? 'text-[#10b981]' : 'text-[#ef4444]' },
              { label: '변동성',   value: `${(mode.volatility * 100).toFixed(1)}%`,      tone: 'text-[#ef4444]' },
              // 변동성이 0 이면 샤프는 정의되지 않는다. `?? 0` 으로 메우면
              // "위험조정수익 0" 이라는 판정이 되고 근거 있는 결론처럼 보인다. 값이 없으면 '—' 다.
              // 기대수익·변동성과 같은 사전 추정이다 — 리스크 표의 '실현 샤프' 와 구별한다.
              // 값 색: 기대수익 초록(음수 빨강) · 변동성(위험) 빨강 · 샤프는 카드(방식) 색. 값이 없으면 회색.
              { label: '기대 샤프',
                value: mode.sharpe_ratio != null ? mode.sharpe_ratio.toFixed(2) : '—',
                tone: mode.sharpe_ratio != null ? card.text : 'text-[#64748b]' },
            ].map(({ label, value, tone }) => (
              <div key={label} className="bg-[#0b0f1a] rounded p-2 text-center flex flex-col justify-between">
                {/* 줄바꿈 허용(낱말 단위) — nowrap 이면 '기대수익 · BL 사후' 가 칸 밖으로 넘쳤다. */}
                <p className="metric-label text-[9px] mb-0.5 break-keep leading-tight">{label}</p>
                <p className={cn('text-sm font-mono font-bold', tone)}><CountUp text={value} /></p>
              </div>
            ))}
          </div>
          {mode.expected_return_hist != null && (
            <p className="text-[10px] text-[#64748b] leading-snug" data-testid="opt-card-hist-basis">
              과거 평균 기준으로는 기대수익 {(mode.expected_return_hist * 100).toFixed(1)}%
              {mode.sharpe_ratio_hist != null && ` · 샤프 ${mode.sharpe_ratio_hist.toFixed(2)}`}
              <span className="text-[#4a5568]"> (지난 수익률이 이어진다고 가정한 값)</span>
            </p>
          )}
          {mode.solver_note === 'no_excess_return' && (
            <p className="note note-warn text-[10px] px-2 py-1 leading-snug" data-testid="opt-card-no-excess">
              무위험이자율({(riskFree * 100).toFixed(1)}%)보다 높은 기대수익을 내는 조합이 없어, 위험이 가장 낮은 비중으로 대신했습니다.
            </p>
          )}
          {/* 네 카드가 모두 같을 때는 띄우지 않는다 (운영자 요청 2026-12-02) — 일부만 같을 때만. */}
          {samePeers.length > 0 && samePeers.length < OPT_CARDS.length - 1 && (
            <p className="text-[10px] text-[#94a3b8] bg-[#0b0f1a] rounded px-2 py-1 leading-snug" data-testid="opt-card-same-weights">
              {samePeers.join(' · ')} 카드와 비중이 같습니다 — 같은 비중이라 기대수익·변동성도 같습니다.
            </p>
          )}
          {!isMobile && <WeightsBar weights={mode.weights} order={order} color={card.color} />}
          {!isMobile && (
            <button onClick={() => setExpanded(e => !e)}
              className="w-full flex items-center justify-between text-xs text-[#64748b] hover:text-[#94a3b8] transition-colors">
              <span>종목별 비중 상세</span>
              <ChevronRight className={cn('w-3 h-3 transition-transform', expanded && 'rotate-90')} />
            </button>
          )}
          {showList && (
            <div className="space-y-1.5" data-testid="opt-card-weights">
              {isMobile && <p className="text-xs text-[#64748b]">종목별 비중</p>}
              {orderedWeights(mode.weights, order).map(([ticker, w]) => (
                <div key={ticker} className="flex flex-nowrap items-center gap-2">
                  <span className="text-xs text-[#e2e8f0] w-28 md:w-20 truncate" title={ticker}>{displayTicker(ticker, names)}</span>
                  <div className="flex-1 h-1.5 bg-[#1e2d40] rounded-full overflow-hidden">
                    <div data-grow="x" className="h-full rounded-full" style={{ width: `${(w * 100).toFixed(1)}%`, backgroundColor: card.color }} />
                  </div>
                  <span className="text-xs font-mono text-[#94a3b8] w-10 text-right">{(w * 100).toFixed(1)}%</span>
                </div>
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="p-4 flex items-center justify-center h-28 text-xs text-[#4a5568]">
          {card.key === 'target_return'
            ? '목표 수익률이 달성 불가능하거나 최적화 실패'
            : '최적화 실패'}
        </div>
      )}
    </div>
  )
}

// ─── Risk Metrics Comparison Grid ─────────────────────────────────────────────

function RiskMetricsGrid({ modes }: { modes: AIOptimizationResult['optimizations'] }) {
  const cols = OPT_CARDS.map(c => ({ ...c, mode: modes[c.key] }))
  // 지표 정의·기준은 lib/optimizerRisk.ts 한 곳 — 위 묶음은 전부 실현(같은 기간), 아래는 기대.
  const realized = RISK_ROWS.filter(r => r.group === 'realized')
  const expected = RISK_ROWS.filter(r => r.group === 'expected')

  const barColor = (good: 'high' | 'low', norm: number) => {
    const t = good === 'high' ? norm : 1 - norm
    return t > 0.6 ? '#10b981' : t > 0.3 ? '#f59e0b' : '#ef4444'
  }

  const renderRow = (m: typeof RISK_ROWS[number]) => (
    <tr key={m.key} className="border-b border-[#1e2d40]/30 hover:bg-[#1a2540]">
      <td className="py-2 px-3 text-[#64748b]">
        <GlossaryTip term={m.term} />
        <span className="block text-[9px] text-[#4a5568] mt-0.5">{m.basis}</span>
      </td>
      {cols.map(c => {
        const val = riskValue(c.mode, m.key)
        // 기대 샤프는 카드마다 기대수익 벡터가 다르다 — 칸마다 출처를 적는다.
        const sub = m.group === 'expected' ? c.basis : null
        if (val == null) return (
          <td key={c.key} className="py-2 px-3 text-center text-[#4a5568]">
            —{sub && <span className="block text-[9px] mt-0.5">{sub}</span>}
          </td>
        )
        const n = m.norm(val)
        const color = barColor(m.good, n)
        return (
          <td key={c.key} className="py-2 px-3">
            <div className="flex flex-col items-center gap-1">
              <span className="font-mono font-bold" style={{ color }}><CountUp text={m.fmt(val)} /></span>
              <div className="w-full h-1 bg-[#1e2d40] rounded-full overflow-hidden">
                <div data-grow="x" className="h-full rounded-full" style={{ width: `${n * 100}%`, backgroundColor: color }} />
              </div>
              {sub && <span className="text-[9px] text-[#4a5568]">{sub}</span>}
            </div>
          </td>
        )
      })}
    </tr>
  )

  const groupHeader = (label: string) => (
    <tr className="bg-[#0b0f1a]">
      <td colSpan={cols.length + 1} className="py-1.5 px-3 text-[10px] font-semibold text-[#64748b]">{label}</td>
    </tr>
  )

  // 휴대폰: 지표 하나에 블록 하나, 그 안에 네 방식을 2×2 로 (OPT-2). 예전 표는 540px 이라
  // 293px 상자에서 네 방식 중 둘만 보였고, 나머지가 옆에 숨어 있다는 표시도 없었다.
  const renderBlock = (m: typeof RISK_ROWS[number]) => (
    <div key={m.key} className="rounded-lg border border-[#1e2d40] bg-[#0b0f1a] p-3">
      <div className="flex flex-nowrap items-baseline justify-between gap-2">
        <span className="text-xs text-[#94a3b8] font-semibold"><GlossaryTip term={m.term} /></span>
        <span className="text-[10px] text-[#4a5568] text-right break-keep">{m.basis}</span>
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-2.5 mt-2">
        {cols.map(c => {
          const val = riskValue(c.mode, m.key)
          const sub = m.group === 'expected' ? c.basis : null
          const n = val == null ? 0 : m.norm(val)
          const color = val == null ? '#4a5568' : barColor(m.good, n)
          return (
            <div key={c.key} className="min-w-0">
              <p className={cn('text-[10px] font-semibold break-keep leading-tight', c.text)}>{c.title}</p>
              <p className="text-sm font-mono font-bold mt-0.5" style={{ color }}>
                {val == null ? '—' : <CountUp text={m.fmt(val)} />}
                {sub && <span className="ml-1 text-[10px] font-sans font-normal text-[#4a5568]">{sub}</span>}
              </p>
              {val != null && (
                <div className="w-full h-1 bg-[#1e2d40] rounded-full overflow-hidden mt-1">
                  <div data-grow="x" className="h-full rounded-full" style={{ width: `${n * 100}%`, backgroundColor: color }} />
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )

  const groupLabel = (label: string) => (
    <p className="text-[10px] font-semibold text-[#64748b] pt-1">{label}</p>
  )

  return (
    <>
    <div className="md:hidden space-y-2" data-testid="risk-blocks">
      {groupLabel('실현 (표본 내) — 같은 기간 · 같은 일별 수익')}
      {realized.map(renderBlock)}
      {groupLabel('기대 (사전 추정) — 실현 값과 잣대가 다르다')}
      {expected.map(renderBlock)}
    </div>
    <div className="hidden md:block overflow-x-auto">
      <table className="w-full text-xs min-w-[540px]">
        <thead>
          <tr className="border-b border-[#1e2d40]">
            <th className="py-2 px-3 text-left text-[#64748b] w-28">지표</th>
            {cols.map(c => (
              <th key={c.key} className={cn('py-2 px-3 text-center font-semibold break-keep', c.text)}>
                {c.title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {groupHeader('실현 (표본 내) — 같은 기간 · 같은 일별 수익')}
          {realized.map(renderRow)}
          {groupHeader('기대 (사전 추정) — 실현 값과 잣대가 다르다')}
          {expected.map(renderRow)}
        </tbody>
      </table>
    </div>
    </>
  )
}

// ─── Frontier Chart (Custom SVG) ──────────────────────────────────────────────

function FrontierChart({
  frontier, modes, userTargetReturn, riskFree,
}: {
  riskFree: number
  frontier: AIOptimizationResult['frontier']
  modes: AIOptimizationResult['optimizations']
  userTargetReturn: number
}) {
  // 휴대폰은 그림 상자의 실제 폭을 재서 CSS 픽셀로 배치한다 (OPT-4). 예전 580×270 고정
  // viewBox 를 293px 에 줄이면 축 글씨가 실제 5~6px 이었고 전략 이름끼리 겹쳤다.
  // 데스크탑은 예전 배치(lib/optimizerLayout DESKTOP_FRONTIER) 그대로다.
  const isMobile = useIsMobile()
  const boxRef = useRef<HTMLDivElement>(null)
  const [boxW, setBoxW] = useState(0)
  useLayoutEffect(() => {
    const el = boxRef.current
    if (!el) return
    setBoxW(el.clientWidth)
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => setBoxW(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [frontier.length])
  if (!frontier.length) return null

  // 분모 하한. `> 0` 이면 **부동소수 잡음이 통과한다** — 운영에서 vol
  // 1.803e-15 가 `equal_weight_sharpe` 4.77e13 을 만들어 응답에 실렸다.
  // 여기서는 그 점이 색 정규화의 **최대값**이 되어 나머지 구간이 전부
  // 바닥으로 눌린다. null 로 떨어뜨리는 것보다 나쁘다.
  //
  // 값은 backend `portfolio_calculator.MIN_VOL_FOR_RATIO` 와 같다. 실측상
  // `> 0` 과 `> 1e-12` 가 갈리는 실제 입력은 없고(가격이 상수면 vol 이
  // 정확히 0.0, 300일 중 1틱이면 4.583e-05), 값의 우열이 아니라 **양쪽이
  // 같은 답을 하는 것**이 요점이라 맞춘다.
  const MIN_VOL_FOR_RATIO = 1e-12
  const L = frontierLayout(boxW, isMobile)
  const { W, H, M } = L
  const FS = L.fontSize
  const yTitleX = isMobile ? -(M.left - 10) : -36
  const iW = W - M.left - M.right
  const iH = H - M.top - M.bottom

  const curve = [...frontier]
    .sort((a, b) => a.volatility - b.volatility)
    .map(p => ({
      vol: p.volatility * 100,
      ret: p.return * 100,
      // 변동성이 0 이면 샤프는 **정의되지 않는다.** 0 으로 두면 이 점이
      // 최소값이 되어 색 정규화의 바닥을 끌어내리고(옆 점들이 실제보다 좋게
      // 보인다) 그 구간 자체는 빨강 — '최악' 으로 칠해진다. 서버 필드에서
      // 고친 것과 같은 형태가 여기 화면 계산에도 있었다.
      sharpe: p.volatility > MIN_VOL_FOR_RATIO
        ? (p.return - riskFree) / p.volatility
        : null,
    }))

  const strategies = ([
    { key: 'black_litterman', label: 'AI 뷰 반영',                                  color: '#8b5cf6' },
    { key: 'max_sharpe_hist', label: 'Max Sharpe',                                  color: '#3b82f6' },
    { key: 'hrp',             label: 'HRP 헤지',                                    color: '#10b981' },
    { key: 'target_return',   label: `목표 ${(userTargetReturn * 100).toFixed(0)}%`, color: '#f59e0b' },
  ] as const).flatMap(({ key, label, color }) => {
    const m = modes[key]
    if (!m) return []
    // 점은 vol·ret 으로 찍히므로 샤프가 없어도 **위치는 정확하다.** 점을
    // 빼면 그 전략이 프론티어 어디에 있는지를 잃는데, 그건 샤프와 무관하게
    // 잰 값이다. 그래서 점은 남기고 라벨만 '—' 로 간다.
    return [{ vol: m.volatility * 100, ret: m.expected_return * 100, sharpe: m.sharpe_ratio, label, color }]
  })

  const allVols = [...curve.map(p => p.vol), ...strategies.map(s => s.vol)]
  const allRets = [...curve.map(p => p.ret), ...strategies.map(s => s.ret)]
  const vSpan = Math.max(...allVols) - Math.min(...allVols)
  const rSpan = Math.max(...allRets) - Math.min(...allRets)
  const vMin = Math.min(...allVols) - vSpan * 0.12
  const vMax = Math.max(...allVols) + vSpan * 0.12
  const rMin = Math.min(...allRets) - rSpan * 0.15
  const rMax = Math.max(...allRets) + rSpan * 0.20

  const xS = (v: number) => ((v - vMin) / (vMax - vMin)) * iW
  const yS = (r: number) => iH - ((r - rMin) / (rMax - rMin)) * iH

  // 정규화 범위는 **잰 값들로만** 만든다. 정의되지 않은 점을 섞으면 그 점이
  // 최소값이 되어 나머지 구간이 실제보다 좋은 색을 받는다.
  const sharpes = curve.map(p => p.sharpe).filter((s): s is number => s != null)
  const sMin = Math.min(...sharpes), sMax = Math.max(...sharpes)
  const segColor = (s: number | null) => {
    // 못 구한 구간은 회색이다. 빨강은 '나쁘다' 는 판정이라 '모른다' 와 다르다.
    if (s == null || !sharpes.length) return '#64748b'
    const t = sMax > sMin ? (s - sMin) / (sMax - sMin) : 0.5
    if (t > 0.66) return '#10b981'
    if (t > 0.33) return '#3b82f6'
    return '#ef4444'
  }

  const xTicks = Array.from({ length: L.xTicks }, (_, i) => vMin + (i / (L.xTicks - 1)) * (vMax - vMin))
  const yTicks = Array.from({ length: L.yTicks }, (_, i) => rMin + (i / (L.yTicks - 1)) * (rMax - rMin))

  // Compute label offsets to avoid overlapping strategy labels
  const labeledPts = strategies.map(s => ({ ...s, cx: xS(s.vol), cy: yS(s.ret) }))

  return (
    <div>
      <div className="flex items-start justify-between mb-3 gap-4">
        <h3 className="text-xs font-semibold text-[#64748b] uppercase tracking-wider">
          <GlossaryTip term="효율적 프론티어" /> (BL 기반)
        </h3>
        <div className="flex items-center gap-3 text-[10px] text-[#64748b] shrink-0">
          <span className="flex items-center gap-1">
            <span className="w-4 h-0.5 rounded bg-[#ef4444] inline-block" /> 낮은 <GlossaryTip term="샤프비율" />
          </span>
          <span className="flex items-center gap-1">
            <span className="w-4 h-0.5 rounded bg-[#3b82f6] inline-block" /> 중간
          </span>
          <span className="flex items-center gap-1">
            <span className="w-4 h-0.5 rounded bg-[#10b981] inline-block" /> 높음
          </span>
        </div>
      </div>

      <div ref={boxRef}>
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ overflow: 'visible', display: 'block' }}>
        <g transform={`translate(${M.left},${M.top})`}>
          {/* Grid */}
          {xTicks.map((v, i) => (
            <line key={`gx${i}`} x1={xS(v)} y1={0} x2={xS(v)} y2={iH}
              stroke="#1e2d40" strokeDasharray="3 3" />
          ))}
          {yTicks.map((r, i) => (
            <line key={`gy${i}`} x1={0} y1={yS(r)} x2={iW} y2={yS(r)}
              stroke="#1e2d40" strokeDasharray="3 3" />
          ))}

          {/* Axis labels */}
          {xTicks.map((v, i) => (
            <text key={`lx${i}`} x={xS(v)} y={iH + 16} textAnchor="middle"
              fill="#64748b" fontSize={FS}>{v.toFixed(1)}%</text>
          ))}
          <text x={iW / 2} y={iH + 34} textAnchor="middle" fill="#64748b" fontSize={FS}>
            연간 변동성 (리스크) →
          </text>
          {yTicks.map((r, i) => (
            <text key={`ly${i}`} x={-8} y={yS(r) + FS * 0.37} textAnchor="end"
              fill="#64748b" fontSize={FS}>{r.toFixed(1)}%</text>
          ))}
          <text
            x={yTitleX} y={iH / 2} textAnchor="middle"
            fill="#64748b" fontSize={FS}
            transform={`rotate(-90,${yTitleX},${iH / 2})`}
          >기대수익률 ↑</text>

          {/* Frontier curve colored by sharpe */}
          {curve.slice(0, -1).map((p, i) => {
            const q = curve[i + 1]
            return (
              <line key={i}
                x1={xS(p.vol).toFixed(2)} y1={yS(p.ret).toFixed(2)}
                x2={xS(q.vol).toFixed(2)} y2={yS(q.ret).toFixed(2)}
                stroke={segColor(p.sharpe)} strokeWidth={3.5} strokeLinecap="round" />
            )
          })}

          {/* Strategy points */}
          {labeledPts.map(({ vol, ret, sharpe, label, color, cx, cy }) => (
            <g key={label}>
              <circle cx={cx} cy={cy} r={L.dot[0]} fill={color} fillOpacity={0.12} />
              <circle cx={cx} cy={cy} r={L.dot[1]}  fill={color} stroke="#0b0f1a" strokeWidth={2} />
              {L.inlineLabels && <>
                <text x={cx} y={cy - 14} textAnchor="middle"
                  fill={color} fontSize={10} fontWeight="700">{label}</text>
                <text x={cx} y={cy - 25} textAnchor="middle"
                  fill="#64748b" fontSize={8.5}>Sharpe {sharpe != null ? sharpe.toFixed(2) : '—'}</text>
              </>}
            </g>
          ))}
        </g>
      </svg>
      </div>

      {/* Strategy legend — 휴대폰은 그림 안 이름이 서로 겹쳐서 이름·샤프를 여기로 옮긴다. */}
      {L.inlineLabels ? (
        <div className="flex flex-wrap gap-4 mt-1 justify-center">
          {strategies.map(s => (
            <div key={s.label} className="flex items-center gap-1.5">
              <div className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: s.color }} />
              <span className="text-[10px] text-[#64748b]">{s.label}</span>
            </div>
          ))}
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-x-3 gap-y-1.5 mt-2" data-testid="frontier-legend">
          {strategies.map(s => (
            <div key={s.label} className="flex flex-nowrap items-start gap-1.5 min-w-0">
              <span className="w-2.5 h-2.5 rounded-full shrink-0 mt-1" style={{ backgroundColor: s.color }} />
              <span className="min-w-0 leading-tight">
                <span className={cn('block text-xs font-semibold break-keep', methodText(s.color))}>{s.label}</span>
                <span className="block text-[10px] text-[#64748b] font-mono">
                  Sharpe {s.sharpe != null ? s.sharpe.toFixed(2) : '—'}
                </span>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ─── Correlation Heatmap ──────────────────────────────────────────────────────

function CorrelationHeatmap({ corr }: { corr: AIOptimizationResult['correlation'] }) {
  const names = useTickerNames()
  // 휴대폰: 열 머리는 번호(①②…), 행은 번호+이름, 아래에 번호→이름 범례 (OPT-7).
  // 43px 칸에 한국 이름을 넣으면 'LG에 / 너지 / 솔루 / 션' 처럼 한두 글자씩 쌓였다.
  const compact = useIsMobile()
  const { tickers, matrix } = corr
  if (!tickers.length) return null

  // 대각선(자기상관)은 값이 아니라 자리표시라 중립 회색이다 — 보라 강조를 뺐다 (2026-12 디자인 정리).
  const cellBg = (v: number, diag: boolean) => {
    if (diag) return 'rgba(45, 63, 86, 0.6)'
    if (v >= 0) return `rgba(59, 130, 246, ${Math.min(v * 0.82, 0.82)})`
    return `rgba(239, 68, 68, ${Math.min(-v * 0.82, 0.82)})`
  }
  const cellFg = (v: number, diag: boolean) => {
    if (diag) return '#94a3b8'
    return Math.abs(v) > 0.5 ? '#f1f5f9' : '#94a3b8'
  }

  return (
    <div>
      <div className="flex items-center gap-2 mb-4">
        <h3 className="text-xs font-semibold text-[#64748b] uppercase tracking-wider flex-1">
          상관관계 매트릭스
        </h3>
      </div>

      {/* Color scale legend */}
      <div className="flex items-center gap-2 mb-4">
        <span className="text-[10px] font-mono text-[#ef4444]">-1</span>
        <div
          className="flex-1 h-2 rounded-full"
          style={{ background: 'linear-gradient(to right, rgba(239,68,68,0.82), rgba(30,45,64,0.4), rgba(59,130,246,0.82))' }}
        />
        <span className="text-[10px] font-mono text-[#3b82f6]">+1</span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-center border-separate" style={{ borderSpacing: '3px' }}>
          <thead>
            <tr>
              <th className="w-16" />
              {tickers.map((t, i) => (
                <th key={t} title={displayTicker(t, names)}
                  className="pb-1 px-1 text-[10px] text-[#64748b] font-semibold break-keep">
                  {compact ? circledIndex(i) : displayTicker(t, names)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {matrix.map((row, i) => (
              <tr key={tickers[i]}>
                {/* 열 머리글과 같은 이름을 쓴다 — 행만 코드면 한국 종목은 어느 줄이
                    어느 열인지 맞춰 볼 수 없다. */}
                <td className="pr-2 py-0.5 text-[11px] font-semibold text-[#94a3b8] text-right whitespace-nowrap">
                  {compact ? (
                    <span className="inline-flex flex-nowrap items-center justify-end gap-1 max-w-[6.5rem]">
                      <span className="truncate">{displayTicker(tickers[i], names)}</span>
                      <span className="text-[#64748b] shrink-0">{circledIndex(i)}</span>
                    </span>
                  ) : displayTicker(tickers[i], names)}
                </td>
                {row.map((v, j) => {
                  const diag = i === j
                  return (
                    <td key={j} title={diag ? '자기상관 = 1.00' : `상관계수: ${v.toFixed(3)}`}>
                      <div
                        className="rounded text-[11px] font-mono py-1.5 px-0.5 md:px-1 min-w-[42px] transition-all"
                        style={{
                          backgroundColor: cellBg(v, diag),
                          color: cellFg(v, diag),
                          fontWeight: diag ? 700 : 400,
                        }}>
                        {diag ? '1.00' : v.toFixed(2)}
                      </div>
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-[#64748b]">
        <span><span className="text-[#3b82f6] font-semibold">0.7 이상</span> 강한 양상관 (분산 효과 낮음)</span>
        <span><span className="text-[#ef4444] font-semibold">음수</span> 분산 효과 높음 (이상적)</span>
        <span><span className="text-[#94a3b8] font-semibold">■</span> 자기상관 (항상 1)</span>
      </div>
    </div>
  )
}

// ─── AI Views Table ───────────────────────────────────────────────────────────

function RetCell({ v }: { v: number | null | undefined }) {
  if (v == null) return <span className="text-[#374151]">—</span>
  return (
    <span className={cn('font-mono', v >= 0 ? 'text-[#10b981]' : 'text-[#ef4444]')}>
      {v >= 0 ? '+' : ''}{v.toFixed(1)}%
    </span>
  )
}

/** AI 가 답하지 않아 과거 수익률로 채운 행의 설명. 이 값들은 AI 판단이 아니다. */
const FALLBACK_NOTE = 'AI 분석 불가 — 과거 1년 수익률로 만든 대체 값입니다 (AI 판단이 아닙니다).'

/** 공용 캐시에서 꺼낸 뷰의 설명. 시각을 못 읽으면 시각을 지어내지 않는다. */
function reusedNote(cachedAt?: string): string {
  const d = cachedAt ? new Date(cachedAt) : null
  if (!d || Number.isNaN(d.getTime())) return '이미 분석해 둔 AI 결과를 재사용했습니다 (분석 시각을 알 수 없음).'
  const when = d.toLocaleString('ko-KR', {
    timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  })
  return `이미 분석해 둔 AI 결과를 재사용했습니다 (분석 시각 ${when} KST).`
}

function AIViewsTable({ result }: { result: OptimizerResult }) {
  const names = useTickerNames()
  const { tickers, ai_views, price_stats, posterior_returns } = result
  // 균형수익률(BL 사전분포). 없으면(옛 세션 결과) 그 칸은 '—' 다 — 무엇이 출발점이었는지
  // 모르는 채 과거 수익률로 채우지 않는다.
  const priorReturns = result.prior?.returns ?? {}
  // 종목별 뷰의 출처. 이 필드가 없는 결과(예전에 세션에 저장된 것)는 출처를 모른다 —
  // 그때는 아무 표시도 하지 않는다. 모르는 것을 'AI 분석' 이라고 단정하지 않는다.
  const source = result.ai_view_source ?? {}
  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-xs font-semibold text-[#64748b] uppercase tracking-wider">
          AI 분석 뷰 (<GlossaryTip term="균형수익률" /> + AI 전망 → <GlossaryTip term="BL 사후수익률" />)
        </h3>
        <p className="text-[10px] text-[#4a5568] mt-1 leading-relaxed">
          BL 사후수익은 균형수익률에서 출발해 AI 예상수익 쪽으로 <b className="text-[#64748b]">신뢰도만큼</b> 움직인
          값입니다. 아래 네 카드의 기대수익은 모두 이 BL 사후수익의 <b className="text-[#64748b]">비중가중평균</b>이므로
          개별 종목 최댓값을 넘을 수 없고, 비중이 같은 카드는 기대수익도 같습니다.
        </p>
      </div>
      {/* 휴대폰: 종목마다 카드 하나 (OPT-1). 9칸 표(최소 938px)를 293px 상자에 넣으면 종목·현재가·
          수익률만 보이고 핵심인 AI 예상수익·BL 사후수익은 옆에 숨었으며, 옆으로 밀면 종목 칸이
          같이 밀려 어느 줄이 어느 종목인지 알 수 없었다. 값·색·'—' 규칙은 아래 표와 같다. */}
      <div className="md:hidden space-y-2" data-testid="ai-view-cards">
        {tickers.map(t => {
          const view  = ai_views[t]
          const stats = price_stats[t]
          const post  = posterior_returns[t]
          const prior = priorReturns[t]
          const confPct = view ? Math.round(view.confidence * 100) : 0
          const isFallback = source[t] === 'fallback'
          const aiTitle = isFallback ? FALLBACK_NOTE
            : source[t] === 'reused' ? reusedNote(view?.cached_at) : undefined
          const kv = (k: string, v: React.ReactNode, title?: string, wide = false) => (
            <div className={cn('min-w-0', wide && 'col-span-2')} title={title}>
              <dt className="text-[10px] text-[#64748b] break-keep">{k}</dt>
              <dd className="mt-0.5">{v}</dd>
            </div>
          )
          return (
            <div key={t} className="rounded-lg border border-[#1e2d40] bg-[#0b0f1a] p-3">
              <div className="flex flex-nowrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <TickerLabel ticker={t} name={tickerName(t, names)} primaryClass="text-sm font-bold" />
                  <p className="text-xs font-mono text-[#94a3b8] mt-0.5">
                    {formatPrice(stats?.current_price, priceMarketOf(t))}
                  </p>
                </div>
                <div className="shrink-0" title={aiTitle}>
                  {view && !isFallback ? <SentimentBadge s={view.sentiment} /> : <span className="text-xs text-[#64748b]">AI 심리 —</span>}
                </div>
              </div>
              <dl className="grid grid-cols-2 gap-x-3 gap-y-2 mt-2.5 text-xs">
                {kv('1M / 3M / 1Y', stats ? (
                  <span className="flex flex-nowrap items-center gap-1 text-[10px]">
                    <RetCell v={stats.ret_1m} />
                    <span className="text-[#2d3748]">/</span>
                    <RetCell v={stats.ret_3m} />
                    <span className="text-[#2d3748]">/</span>
                    <RetCell v={stats.ret_1y} />
                  </span>
                ) : <span className="text-[#64748b]">—</span>, undefined, true)}
                {kv('변동성', <span className="font-mono text-[#94a3b8]">
                  {stats?.annual_vol_1y != null ? `${stats.annual_vol_1y.toFixed(1)}%` : '—'}
                </span>)}
                {kv('AI 예상수익', <span className={cn('font-mono font-semibold',
                  isFallback ? 'text-[#64748b]' : colorForValue(view?.expected_return))}>
                  {view ? `${view.expected_return >= 0 ? '+' : ''}${(view.expected_return * 100).toFixed(1)}%` : '—'}
                  {view && isFallback && (
                    <span className="badge badge-muted ml-1.5 text-[10px] font-sans">
                      과거 수익률
                    </span>
                  )}
                </span>, aiTitle)}
                {kv('신뢰도', view ? (
                  <span className="flex flex-nowrap items-center gap-1.5">
                    <span className="w-14 h-1.5 bg-[#1e2d40] rounded-full overflow-hidden">
                      <span data-grow="x" className="block h-full bg-[#10b981] rounded-full" style={{ width: `${confPct}%` }} />
                    </span>
                    <span className="font-mono text-[#94a3b8]">{confPct}%</span>
                  </span>
                ) : <span className="text-[#64748b]">—</span>, aiTitle)}
                {kv('균형수익률', <span className="font-mono text-[#94a3b8]">
                  {typeof prior === 'number' && Number.isFinite(prior)
                    ? `${prior >= 0 ? '+' : ''}${(prior * 100).toFixed(1)}%` : '—'}
                </span>, 'BL 의 출발점 — 시가총액 비중으로 역산한 균형수익률')}
                {kv('BL 사후수익', <span className={cn('font-mono font-semibold',
                  post == null ? 'text-[#64748b]' : post >= 0 ? 'text-[#10b981]' : 'text-[#ef4444]')}>
                  {post != null ? `${post >= 0 ? '+' : ''}${(post * 100).toFixed(1)}%` : '—'}
                </span>)}
              </dl>
              {/* 표에서는 마우스를 올려야 보이는 설명(title) — 손가락에는 hover 가 없어 글로 적는다. */}
              {isFallback && !view?.key_driver && (
                <p className="text-[10px] text-[#64748b] mt-2 leading-relaxed break-keep">{FALLBACK_NOTE}</p>
              )}
              {view?.key_driver && (
                <p className="text-[10px] text-[#64748b] mt-2 pt-2 border-t border-[#1e2d40] leading-relaxed break-keep">
                  <span className="text-[#94a3b8] font-medium mr-1">근거</span>{view.key_driver}
                </p>
              )}
            </div>
          )
        })}
      </div>
      <div className="hidden md:block overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-[#1e2d40]">
              {['종목', '현재가', '1M / 3M / 1Y', '변동성', 'AI 심리', 'AI 예상수익', '신뢰도', '균형수익률', 'BL 사후수익'].map(h => (
                <th key={h} className="py-2 px-3 text-left text-[#64748b] font-medium whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {tickers.flatMap(t => {
              const view  = ai_views[t]
              const stats = price_stats[t]
              const post  = posterior_returns[t]
              const prior = priorReturns[t]
              const confPct = view ? Math.round(view.confidence * 100) : 0
              // 대체 뷰는 'AI 심리'·'AI 예상수익' 칸에 AI 판단처럼 앉아 있었다 — 서버가
              // Neutral · 과거 1년 수익률로 채운 값이다 (§1.3). 심리는 판단이 없으므로
              // '—', 예상수익은 최적화에 실제로 쓰인 값이라 보여 주되 AI 가 아님을 붙인다.
              // 재사용은 강조하지 않고 제목(마우스를 올리면 보인다)으로만 알린다.
              const isFallback = source[t] === 'fallback'
              const aiTitle = isFallback ? FALLBACK_NOTE
                : source[t] === 'reused' ? reusedNote(view?.cached_at) : undefined
              const rows = [
                <tr key={t} className="border-b border-[#1e2d40]/20 hover:bg-[#1a2540] transition-colors">
                  <td className="py-2 px-3"><TickerLabel ticker={t} name={tickerName(t, names)} primaryClass="text-sm font-bold" /></td>
                  <td className="py-2 px-3 font-mono text-[#94a3b8]">
                    {/* 통화는 화면 시장이 아니라 티커로 정한다 (CLAUDE.md §2.4). */}
                    {formatPrice(stats?.current_price, priceMarketOf(t))}
                  </td>
                  <td className="py-2 px-3">
                    {stats ? (
                      <div className="flex items-center gap-1 text-[10px]">
                        <RetCell v={stats.ret_1m} />
                        <span className="text-[#2d3748]">/</span>
                        <RetCell v={stats.ret_3m} />
                        <span className="text-[#2d3748]">/</span>
                        <RetCell v={stats.ret_1y} />
                      </div>
                    ) : '—'}
                  </td>
                  <td className="py-2 px-3 font-mono text-[#64748b]">
                    {stats?.annual_vol_1y != null ? `${stats.annual_vol_1y.toFixed(1)}%` : '—'}
                  </td>
                  <td className="py-2 px-3" title={aiTitle}>
                    {view && !isFallback ? <SentimentBadge s={view.sentiment} /> : <span className="text-[#64748b]">—</span>}
                  </td>
                  {/* 색도 값과 같은 판단을 해야 한다. `?? 0` 이면 view 가 없을 때
                      0 >= 0 이 되어 '—' 가 초록으로 칠해진다 — 값은 모른다고 하면서
                      색은 긍정을 말하는 셈이다. colorForValue 는 null 을 회색으로 준다.
                      대체 뷰도 회색이다 — 초록·빨강은 AI 의 방향 판단으로 읽힌다. */}
                  <td className={cn('py-2 px-3 font-mono font-semibold',
                    isFallback ? 'text-[#64748b]' : colorForValue(view?.expected_return))}
                    title={aiTitle}>
                    {view ? `${view.expected_return >= 0 ? '+' : ''}${(view.expected_return * 100).toFixed(1)}%` : '—'}
                    {view && isFallback && (
                      <span className="badge badge-muted ml-1.5 text-[10px] font-sans">
                        과거 수익률
                      </span>
                    )}
                  </td>
                  <td className="py-2 px-3" title={aiTitle}>
                    {view ? (
                      <div className="flex items-center gap-1.5">
                        <div className="w-14 h-1.5 bg-[#1e2d40] rounded-full overflow-hidden">
                          <div data-grow="x" className="h-full bg-[#10b981] rounded-full" style={{ width: `${confPct}%` }} />
                        </div>
                        <span className="font-mono text-[#64748b]">{confPct}%</span>
                      </div>
                    ) : '—'}
                  </td>
                  <td className="py-2 px-3 font-mono text-[#94a3b8]"
                    title="BL 의 출발점 — 시가총액 비중으로 역산한 균형수익률">
                    {typeof prior === 'number' && Number.isFinite(prior)
                      ? `${prior >= 0 ? '+' : ''}${(prior * 100).toFixed(1)}%` : '—'}
                  </td>
                  {/* 위와 같다 — null 은 회색, 양수 초록, 음수 빨강 (보라 강조는 2026-12 디자인 정리로 뺐다). */}
                  <td className={cn('py-2 px-3 font-mono',
                    post == null ? 'text-[#64748b]' : post >= 0 ? 'text-[#10b981]' : 'text-[#ef4444]')}>
                    {post != null ? `${post >= 0 ? '+' : ''}${(post * 100).toFixed(1)}%` : '—'}
                  </td>
                </tr>,
              ]
              if (view?.key_driver) {
                rows.push(
                  <tr key={`${t}-d`} className="border-b border-[#1e2d40]/30">
                    <td colSpan={9} className="px-3 pb-2.5 pt-0">
                      <p className="text-[10px] text-[#4a5568] leading-relaxed">
                        <span className="text-[#374151] font-medium mr-1">근거</span>{view.key_driver}
                      </p>
                    </td>
                  </tr>
                )
              }
              return rows
            })}
          </tbody>
        </table>
      </div>
      {/* AI 뷰(기대수익률·신뢰도·근거)는 LLM 이 쓴다 — 산출물 끝에 표기한다
          (인공지능기본법 제31조 제2항). */}
      <AiGeneratedNote text={AI_LABEL_OPTIMIZER_VIEW} className="px-3 py-2 border-t border-[#1e2d40]" />
    </div>
  )
}

// ─── BL Prior ─────────────────────────────────────────────────────────────────

function PriorBanner({ prior, posteriorSource }: {
  prior: BLPrior | null | undefined
  posteriorSource: PosteriorSource | undefined
}) {
  const summary = priorSummary(prior)
  const postNote = posteriorNote(posteriorSource)
  if (!summary && !postNote) return null
  const notes = prior?.notes ?? []
  const warn = !!summary?.fallback || !!postNote
  return (
    <div data-testid="bl-prior"
      className={cn('note px-3 py-2 text-[10px] leading-relaxed', warn ? 'note-warn' : 'text-[#94a3b8]')}>
      {summary && (
        <p>
          <span className="text-[#94a3b8] font-medium">AI 뷰 반영(BL) 출발점:</span>{' '}
          <GlossaryTip term="균형수익률" /> — {summary.label}
          {summary.detail && <span className="font-mono ml-1">({summary.detail})</span>}
        </p>
      )}
      {notes.map((n, i) => <p key={i}>{n}</p>)}
      {postNote && <p>{postNote}</p>}
    </div>
  )
}

// ─── Progress Bar ─────────────────────────────────────────────────────────────

function ProgressBar({ stage, stageText, elapsed }: { stage: number; stageText: string; elapsed: number }) {
  const pct = stage === 0 ? 8 : stage === 1 ? 33 : stage === 2 ? 67 : 92
  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between text-xs">
        <span className="text-[#94a3b8]">{stageText}</span>
        <span className="text-[#4a5568] font-mono tabular-nums">{elapsed}s</span>
      </div>
      <div className="w-full h-2 bg-[#1e2d40] rounded-full overflow-hidden">
        <div
          className="h-full rounded-full bg-[#10b981] transition-all duration-700"
          style={{ width: `${pct}%` }}
        />
      </div>
      <div className="grid grid-cols-3 text-[10px] text-[#374151]">
        <span className={cn('text-left', stage >= 1 && 'text-[#64748b]')}>① 데이터 수집</span>
        <span className={cn('text-center', stage >= 2 && 'text-[#64748b]')}>② AI 분석</span>
        <span className={cn('text-right', stage >= 3 && 'text-[#64748b]')}>③ 최적화</span>
      </div>
    </div>
  )
}

// ─── Main Component ───────────────────────────────────────────────────────────

export default function Optimizer() {
  const market = useMarket()
  const names = useTickerNames()
  const { isAuthed, requireLogin, modalEl } = useLoginPrompt()
  // 종목 칩 — 칩마다 확인 상태를 든다 (ISSUES Q-25 · Q-14). 요청 본문은 확정(ok) 칩만이다.
  const [chips, setChipsState]            = useState<TickerChip[]>([])
  // 클릭 순간의 최신 칩. 핸들러가 렌더 시점의 `chips` 를 닫아 두면, 확인이 끝난 칩이
  // 요청에서 빠진다 — "칩은 AAPL·MSFT 인데 본문은 AAPL" 이 그 모양이었다.
  // 그래서 ref 가 원본이고 state 는 그 사본이다 — 갱신은 전부 `updateChips` 로, 동기적으로.
  // (setState 의 갱신 함수는 다음 렌더에 돌 수 있어 그 안에서 ref 를 고치면 클릭 순간에
  // 아직 옛 값일 수 있다.)
  const chipsRef                          = useRef<TickerChip[]>([])
  const chipSeq                           = useRef(0)
  const updateChips = (f: (prev: TickerChip[]) => TickerChip[]): TickerChip[] => {
    const next = f(chipsRef.current)
    chipsRef.current = next
    setChipsState(next)
    return next
  }
  const [tickerInput, setTickerInput]     = useState('')
  const [targetReturn, setTargetReturn]   = useState(10)
  const [holdingYears, setHoldingYears]   = useState(1.0)
  const [loadingPortfolio, setLoadingPortfolio] = useState(false)
  const [result, setResult]               = useState<OptimizerResult | null>(_cachedResult)
  // 결과에 쓴 무위험이자율 — 서버가 시장의 국채 3년 금리로 정한다.
  const resultRf = resultRiskFree(result)
  const [jobId, setJobId]                 = useState<string | null>(() => marketSession.get('opt_job_id'))
  const [jobError, setJobError]           = useState<string | null>(null)
  const [elapsed, setElapsed]             = useState(0)
  const startTimeRef                      = useRef<number>(0)
  const timerRef                          = useRef<ReturnType<typeof setInterval> | null>(null)
  const inputRef                          = useRef<HTMLInputElement>(null)

  // ── Job polling ──────────────────────────────────────────────────────────────
  const { data: jobData } = useQuery({
    queryKey: ['opt-job', jobId],
    queryFn: () => getAIOptimizeJob(jobId!),
    enabled: !!jobId,
    refetchInterval: 2000,
  })

  useEffect(() => {
    if (!jobData) return
    if (jobData.status === 'done' && jobData.result) {
      const r = jobData.result as OptimizerResult
      _cachedResult = r
      try { marketSession.set('opt_result', JSON.stringify(r)) } catch {}
      setResult(r)
      _clearJob()
    } else if (jobData.status === 'error') {
      setJobError(jobData.detail ?? '최적화 실패')
      _clearJob()
    } else if (jobData.status === 'cancelled') {
      _clearJob()
    }
  }, [jobData])

  // ── Elapsed timer ────────────────────────────────────────────────────────────
  useEffect(() => {
    if (jobId) {
      const saved = marketSession.get('opt_job_start')
      startTimeRef.current = saved ? parseInt(saved) : Date.now()
      setElapsed(Math.floor((Date.now() - startTimeRef.current) / 1000))
      timerRef.current = setInterval(() => {
        setElapsed(Math.floor((Date.now() - startTimeRef.current) / 1000))
      }, 1000)
    } else {
      if (timerRef.current) clearInterval(timerRef.current)
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current) }
  }, [jobId])

  const _clearJob = () => {
    marketSession.remove('opt_job_id')
    marketSession.remove('opt_job_start')
    setJobId(null)
  }

  // ── Start / Stop ─────────────────────────────────────────────────────────────
  const startOptimize = async () => {
    setJobError(null)
    // 버튼이 막혀 있어도 한 번 더 본다 — 확인이 끝나는 순간과 클릭이 겹칠 수 있다.
    const current = chipsRef.current
    const blocked = runBlocker(current)
    if (blocked) { setJobError(blocked); return }
    const body = confirmedTickers(current)
    try {
      const { job_id } = await startAIOptimizeJob({
        tickers: body,
        // period 는 보내지 않는다 — 백엔드가 holding_period_years 로부터 자동 결정한다
        target_return: targetReturn / 100,
        risk_free_rate: RISK_FREE,
        holding_period_years: holdingYears,
        weight_bounds: [0.0, 1.0],
      })
      marketSession.set('opt_job_id', job_id)
      marketSession.set('opt_job_start', Date.now().toString())
      setJobId(job_id)
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } } }
      setJobError(e?.response?.data?.detail ?? '최적화 시작 실패')
    }
  }

  const stopOptimize = async () => {
    if (!jobId) return
    try { await cancelAIOptimizeJob(jobId) } catch {}
    _clearJob()
  }

  // ── Ticker helpers ────────────────────────────────────────────────────────────
  //
  // 칩마다 자기 확인을 들고 있다. 예전에는 화면 전체에 '확인 중' 하나 · 오류 하나 ·
  // "가장 최근 요청만 반영" 카운터가 있어서, 빨리 두 개를 넣으면 앞의 확인 결과가
  // **버려져** 그 종목이 조용히 빠졌고, 오류도 마지막 것만 보였다.
  //
  // 한국 이름은 받아 둔 이름 사전으로 먼저 풀고, 못 풀면(사전이 아직 안 왔거나 별칭)
  // 상단 검색과 같은 검색 API 에 묻는다. 예전에는 사전이 비어 있는 첫 10초 동안
  // '삼성전자' 가 "종목을 찾을 수 없습니다" 였다 (ISSUES Q-14).
  const addTicker = (raw: string) => {
    const typed = raw.trim()
    setTickerInput('')
    if (!typed) return
    const id = ++chipSeq.current
    const before = chipsRef.current.length
    if (updateChips(prev => addChip(prev, typed, id)).length === before) return   // 이미 있는 종목
    void resolveOptimizerInput(typed, market, names, {
      search: searchTickers,
      exists: checkTickerExists,
    }).then(result => {
      if (result) updateChips(prev => settleChip(prev, id, result))
      else updateChips(prev => removeChip(prev, id))
    }).catch(() => {
      // 해석 함수는 던지지 않게 짰지만, 던지면 칩이 '확인 중' 에 영원히 묶여 실행
      // 버튼도 같이 묶인다 — 오류 칩으로 풀어 준다 (§2.3: 실패는 신호를 남긴다).
      updateChips(prev => settleChip(prev, id, {
        status: 'error', message: '종목을 확인하지 못했습니다. 다시 입력해 주세요.',
      }))
    })
  }
  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    // 한글 조합 중의 키는 IME 몫이다 — 받으면 아직 확정되지 않은 글자로 종목이 추가될
    // 수 있다. (headless 브라우저는 IME 를 거치지 않아 이 분기는 실측하지 못했다.)
    if (e.nativeEvent.isComposing) return
    if (e.key === 'Enter' || e.key === ' ' || e.key === ',') { e.preventDefault(); addTicker(tickerInput) }
    if (e.key === 'Backspace' && !tickerInput && chipsRef.current.length) {
      updateChips(prev => prev.slice(0, -1))
    }
  }
  const confirmed   = confirmedTickers(chips)
  const runBlocked  = runBlocker(chips)
  const checkingAny = chips.some(c => c.status === 'checking')
  const errorChips  = chips.filter(c => c.status === 'error')
  // 이 화면은 로그인 없이도 쓸 수 있다 — 종목을 직접 입력하면 공개 시세만으로
  // 최적화가 돌아간다. "포트폴리오에서 불러오기"만 개인 데이터가 필요하므로
  // 그 버튼에서만 로그인을 요구한다. (2026-10 에 없앴다가 사용자 요청으로 되살렸다.)
  const loadFromPortfolio = () => {
    if (!requireLogin()) return
    void (async () => {
      setLoadingPortfolio(true)
      try {
        const holdings = await getHoldings()
        const list = Object.keys(holdings).filter(t => t !== 'CASH')
        // 보유가 없으면 입력해 둔 종목을 지우지 않고 알린다.
        if (list.length) {
          const first = chipSeq.current + 1
          chipSeq.current += list.length
          updateChips(() => chipsFromTickers(list, first))
          setJobError(null)
        }
        else setJobError('불러올 보유 종목이 없습니다.')
      } catch (e: any) {
        // 실패를 삼키면 '보유 없음' 과 구별되지 않는다 (§1.3).
        setJobError(`보유 종목을 불러오지 못했습니다: ${e?.response?.data?.detail || e?.message || '알 수 없는 오류'}`)
      }
      finally { setLoadingPortfolio(false) }
    })()
  }

  const isRunning = !!jobId
  const stage     = jobData?.stage ?? 0
  const stageText = jobData?.stage_text ?? '준비 중...'

  // ── Render ────────────────────────────────────────────────────────────────────
  return (
    <div className="p-6 space-y-6 min-h-full bg-[#0b0f1a]">
      {modalEl}

      {/* Header */}
      <div className="flex items-center gap-3">
        <div>
          <h1 className="text-xl font-bold text-[#e2e8f0]">포트폴리오 최적화</h1>
          <p className="text-xs text-[#64748b] mt-0.5">
            분석할 종목을 2개 이상 직접 입력하면 지수 대비 균형수익률·AI 전망·과거 수익률·변동성으로 모델별 비중을 계산해 보여 줍니다.
            계산 결과이며 투자 권유가 아닙니다.
          </p>
        </div>
      </div>

      {/* Input Panel */}
      <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg p-5 space-y-5">

        {/* Ticker input */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <label className="text-xs text-[#64748b] uppercase tracking-wider">종목 입력</label>
            <button onClick={loadFromPortfolio} disabled={loadingPortfolio || isRunning}
              title={isAuthed ? '내 보유 종목을 불러옵니다' : '로그인 후 사용 가능합니다'}
              className="btn-secondary flex-nowrap gap-1 px-2.5 py-1 text-xs min-h-[40px] -my-2 -mr-2 md:min-h-0 md:my-0 md:mr-0">
              {loadingPortfolio
                ? <LoadingSpinner size="sm" />
                : isAuthed ? <Download className="w-3 h-3" /> : <Lock className="w-3 h-3" />}
              포트폴리오에서 불러오기
              {!isAuthed && <span className="text-[10px] text-[#4a5568]">· 로그인 필요</span>}
            </button>
          </div>
          <div
            className="min-h-[44px] bg-[#0b0f1a] border border-[#1e2d40] rounded-lg px-3 py-2 flex flex-wrap gap-1.5 items-center cursor-text focus-within:border-[#10b981] transition-colors"
            onClick={() => inputRef.current?.focus()}
          >
            {chips.map(c => (
              <span key={c.id} data-chip-status={c.status}
                title={c.message ?? (c.status === 'checking' ? '종목을 확인하는 중입니다' : undefined)}
                // 종목 칩은 공용 chip(테두리 + 중립 글자). 상태는 테두리·글자색으로만 — 연한 색 바탕은 쓰지 않는다.
                className={cn('chip flex-nowrap gap-1 text-xs px-2 py-0.5 min-h-[36px] md:min-h-0',
                  c.status === 'ok' && !c.unverified && 'text-[#f1f5f9]',
                  c.status === 'ok' && c.unverified && 'border-[#f59e0b] text-[#f1f5f9]',
                  c.status === 'checking' && 'text-[#94a3b8]',
                  c.status === 'error' && 'border-[#ef4444] text-[#ef4444] hover:border-[#ef4444] hover:text-[#ef4444] line-through decoration-[#ef4444]/60')}>
                {c.status === 'checking' && <LoadingSpinner size="sm" />}
                {chipLabel(c, names)}
                <button onClick={(e) => { e.stopPropagation(); updateChips(prev => removeChip(prev, c.id)) }}
                  disabled={isRunning} aria-label={`${c.input} 빼기`}
                  // 휴대폰: 40px 누름 칸 (12px 아이콘은 손가락으로 못 맞춘다, OPT-8). 음수 여백으로 칩 크기는 그대로.
                  className="text-[#64748b] hover:text-[#ef4444] transition-colors disabled:opacity-40 inline-flex items-center justify-center w-10 h-10 -my-2 -mr-2 md:w-auto md:h-auto md:m-0">
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            ))}
            <input
              ref={inputRef}
              value={tickerInput}
              onChange={e => setTickerInput(e.target.value)}
              onKeyDown={handleKeyDown}
              onBlur={() => { if (tickerInput) addTicker(tickerInput) }}
              disabled={isRunning}
              placeholder={chips.length ? '' : TICKER_HINT[market]}
              // 휴대폰 키보드가 'nvda' 를 'Nvda' 로 바꾸거나 낱말로 고치지 않게 한다 (OPT-11).
              autoCapitalize={market === 'US' ? 'characters' : 'off'}
              autoCorrect="off"
              autoComplete="off"
              spellCheck={false}
              enterKeyHint="enter"
              // 화면 키보드가 올라오면 입력칸이 가려지지 않게 가운데로 끌어온다.
              onFocus={e => {
                if (!window.matchMedia('(max-width: 767px)').matches) return
                const el = e.currentTarget
                setTimeout(() => el.scrollIntoView({ block: 'center', behavior: 'smooth' }), 300)
              }}
              className="flex-1 bg-transparent text-xs text-[#e2e8f0] outline-none placeholder-[#374151] min-w-[180px] disabled:opacity-50 h-9 md:h-auto"
            />
            {tickerInput && (
              <button onClick={() => addTicker(tickerInput)} aria-label="종목 추가"
                className="text-[#10b981] hover:text-[#34d399] inline-flex items-center justify-center w-10 h-10 -my-1 md:w-auto md:h-auto md:my-0">
                <Plus className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
          {/* 칩마다 자기 사유를 보인다 — 예전에는 마지막 오류 하나만 보였다. */}
          {errorChips.length > 0 && (
            <ul className="mt-1 space-y-1" data-testid="ticker-errors">
              {errorChips.map(c => (
                <li key={c.id} className="text-[10px] text-[#ef4444] leading-relaxed">
                  <span className="font-semibold">{c.input}</span>: {c.message}
                  {c.candidates && c.candidates.length > 0 && (
                    <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
                      {c.candidates.map(sg => (
                        <button key={sg.ticker} disabled={isRunning}
                          onClick={() => updateChips(prev => pickCandidate(prev, c.id, sg))}
                          className="chip px-1.5 py-0.5 text-[#e2e8f0]">
                          {sg.name && sg.name !== sg.ticker ? `${sg.name} (${sg.ticker})` : sg.ticker}
                        </button>
                      ))}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
          {chips.some(c => c.status === 'ok' && c.unverified) && (
            <p className="text-[10px] text-[#f59e0b] mt-1">
              노란 테두리 종목은 확인하지 못했습니다 — 실행할 때 서버가 다시 확인합니다.
            </p>
          )}
          <p className="text-[10px] text-[#374151] mt-1">
            Enter로 추가. 서로 다른 종목 2개 이상 — 지금 확정 {confirmed.length}개
            {checkingAny ? ' · 확인 중' : ''}. ‘포트폴리오에서 불러오기’로 보유 종목을 채울 수도 있습니다.
          </p>
        </div>

        {/* Options — 데이터 기간은 투자기간에 따라 백엔드가 자동 결정하므로 입력받지 않는다 */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {/* Target return */}
          <div>
            <label className="text-xs text-[#64748b] uppercase tracking-wider block mb-2">
              목표 수익률: <span className="text-[#10b981] font-mono font-bold">{targetReturn}%</span>
            </label>
            <input type="range" min={1} max={50} step={1} value={targetReturn}
              disabled={isRunning}
              onChange={e => setTargetReturn(+e.target.value)}
              // 휴대폰: 세로 스와이프는 페이지 스크롤로 넘긴다 — 슬라이더 위에서 스크롤을
              // 시작하면 목표수익률이 몰래 바뀌었다(10%→26%). 터치 높이도 16px 에서 늘린다.
              style={{ touchAction: 'pan-y' }}
              className="w-full h-10 md:h-8 accent-[#10b981] disabled:opacity-50" />
          </div>

          {/* Holding period — 이 값이 참조 데이터 기간까지 결정한다 */}
          <div>
            <label className="text-xs text-[#64748b] uppercase tracking-wider block mb-2">
              투자 기간:{' '}
              <span className="text-[#10b981] font-mono font-bold">
                {holdingYears === 0.25 ? '3개월' : holdingYears === 0.5 ? '6개월' : holdingYears === 1 ? '1년' : '2년'}
              </span>
            </label>
            <div className="flex gap-1">
              {[{ v: 0.25, l: '3M', d: '2y' }, { v: 0.5, l: '6M', d: '2y' },
                { v: 1, l: '1Y', d: '3y' }, { v: 2, l: '2Y', d: '5y' }].map(o => (
                <button key={o.v} onClick={() => setHoldingYears(o.v)} disabled={isRunning}
                  className={cn('chip flex-1 py-2.5 md:py-1.5 text-xs', holdingYears === o.v && 'chip-on')}>
                  {o.l}
                </button>
              ))}
            </div>
            <p className="text-[10px] text-[#4a5568] mt-1.5">
              참조 데이터 기간은 이 값에 따라 자동 결정됩니다
              <span className="text-[#64748b] font-mono ml-1">
                → {holdingYears <= 0.5 ? '2y' : holdingYears <= 1 ? '3y' : '5y'}
              </span>
            </p>
          </div>
        </div>

        {/* Run / Stop + Progress */}
        <div className="space-y-3">
          <div className="flex items-center gap-4">
            {!isRunning ? (
              // 확인 중인 칩이 있거나 확정 칩이 2개 미만이면 막는다 (ISSUES Q-25). 서버도
              // 400 으로 막지만, 여기서 막아야 화면의 칩과 요청 본문이 어긋나지 않는다.
              <button onClick={startOptimize} disabled={!!runBlocked}
                title={runBlocked ?? undefined}
                className="btn-primary gap-2 px-6 py-2.5 text-sm">
                <Brain className="w-4 h-4" /> AI 최적화 실행
              </button>
            ) : (
              <button onClick={stopOptimize}
                className="btn-danger gap-2 px-5 py-2.5 text-sm">
                <Square className="w-3.5 h-3.5 fill-current" /> 중단
              </button>
            )}
            {!isRunning && (
              <p className="text-[10px] text-[#4a5568] leading-relaxed" data-testid="run-hint">
                {runBlocked ?? '약 20–30초 소요'}
              </p>
            )}
          </div>

          {isRunning && (
            <ProgressBar stage={stage} stageText={stageText} elapsed={elapsed} />
          )}

          {jobError && (
            <p className="note note-err text-xs px-3 py-2">
              {jobError}
            </p>
          )}
        </div>
      </div>

      {/* Results */}
      {result && (
        <div className="space-y-6">
          {/* 분석 메타 */}
          {result.data_period && (
            <div className="flex flex-wrap items-center gap-2 text-[10px] text-[#4a5568]">
              <span className="badge badge-muted font-mono text-[10px]">
                데이터 기간: {result.data_period}
              </span>
              <span>· 투자기간 기반 자동 선택 · Ledoit-Wolf 공분산 · 네 카드의 기대수익은 모두 BL 사후수익 기준</span>
              <span data-testid="opt-risk-free" className={cn(result.risk_free?.source === 'fallback' && 'text-[#f59e0b]')}>
                · 무위험이자율 {(resultRf * 100).toFixed(2)}%
                {result.risk_free && result.risk_free.source !== 'request' && (
                  ` (${result.risk_free.label}${result.risk_free.as_of ? ` · ${result.risk_free.as_of} 기준` : ''})`
                )}
              </span>
              {result.weight_bounds?.[1] != null && result.weight_bounds[1] < 1 && (
                <span>· 종목당 최대 {Math.round(result.weight_bounds[1] * 100)}%</span>
              )}
            </div>
          )}
          {/* BL 의 출발점 — 무엇에서 출발했는지 말한다 (ISSUES Q-24). 옛 세션 결과처럼
              필드가 없으면 그리지 않는다 (모르는 것을 단정하지 않는다). */}
          <PriorBanner prior={result.prior} posteriorSource={result.posterior_source} />

          {/* AI Views */}
          <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg p-5">
            <AIViewsTable result={result} />
          </div>

          {/* 네 방식이 모두 같은 비중으로 종목당 상한(70%)에 걸렸다는 안내 — 서버 문장 그대로 (운영자 요청 2026-12-02).
              카드마다 붙는 '…카드와 비중이 같습니다' 표지는 넷이 다 같을 때 숨으므로 이 한 줄이 그 이유를 말한다. */}
          {result.cap_notice && (
            <p data-testid="opt-cap-notice" role="status"
              className="note note-warn px-3 py-2 text-xs leading-relaxed break-keep [overflow-wrap:anywhere]">
              {result.cap_notice}
            </p>
          )}

          {/* 4 Opt Cards */}
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
            {(() => {
              const peers = sameWeightPeers(result.optimizations, OPT_CARDS.map(c => c.key))
              const titleOf = (k: string) => OPT_CARDS.find(c => c.key === k)?.title ?? k
              return OPT_CARDS.map(card => (
                <OptCard
                  key={card.key}
                  card={card}
                  mode={result.optimizations[card.key]}
                  targetReturn={targetReturn / 100}
                  effectiveTarget={card.key === 'target_return' ? result.effective_target_return : undefined}
                  order={result.tickers}
                  samePeers={peers[card.key].map(titleOf)}
                  riskFree={resultRf}
                />
              ))
            })()}
          </div>

          {/* 리스크 지표 비교 */}
          <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg p-5">
            <h3 className="text-xs font-semibold text-[#64748b] uppercase tracking-wider mb-2">
              최적화 방식별 리스크 지표 비교
            </h3>
            {/* 무엇으로 계산했는지 표 위에 말한다 — 예전 표는 샤프만 기대수익, 소르티노·칼마는
                실현 수익이었는데 '역사 데이터 기반' 한 줄로 묶여 있었다. */}
            <p className="text-[10px] text-[#4a5568] leading-relaxed mb-4">
              실현 지표: 각 카드의 비중을 분석 기간
              {realizedWindowLabel(result.realized_window)
                ? ` (${realizedWindowLabel(result.realized_window)})`
                : ''} 내내 그대로 들고 있었다고 가정한 일별 수익으로 계산한 <b className="text-[#64748b]">표본 내</b> 값입니다.
              비중을 같은 기간 데이터로 정했으므로 미래 성과가 아니며, 특히 ‘위험대비 수익 최대’ 카드는 이 기간 수익률로 직접 최적화해 유리하게 나옵니다.
              기대 샤프는 카드 위의 기대 샤프와 같은 사전 추정치(카드의 기대수익 ÷ 예상 변동성)라 실현 지표와 나란히 비교하지 않습니다.
            </p>
            <RiskMetricsGrid modes={result.optimizations} />
          </div>

          {/* Frontier + Correlation */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg p-5">
              <FrontierChart
                frontier={result.frontier}
                modes={result.optimizations}
                userTargetReturn={targetReturn / 100}
                riskFree={resultRf}
              />
            </div>
            <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg p-5">
              <CorrelationHeatmap corr={result.correlation} />
            </div>
          </div>

          {/* Weights comparison table */}
          <div data-reveal className="bg-[#111827] border border-[#1e2d40] rounded-lg p-5">
            <h3 className="text-xs font-semibold text-[#64748b] uppercase tracking-wider mb-4">
              최적화 방식별 비중 비교
            </h3>
            {/* 휴대폰: 종목마다 카드 하나, 그 안에 네 방식을 2×2 로 (OPT-3). 5칸 표를 293px 에
                넣으면 방식 이름이 한두 글자씩 세로로 쌓이고 마지막 칸이 잘렸다. */}
            <div className="md:hidden space-y-2" data-testid="weights-cards">
              {result.tickers.map(t => (
                <div key={t} className="rounded-lg border border-[#1e2d40] bg-[#0b0f1a] p-3">
                  <TickerLabel ticker={t} name={tickerName(t, names)} primaryClass="text-sm font-bold" />
                  <div className="grid grid-cols-2 gap-x-3 gap-y-1.5 mt-2">
                    {OPT_CARDS.map(c => {
                      const w = result.optimizations[c.key]?.weights[t]
                      return (
                        <div key={c.key} className="min-w-0">
                          <p className="flex flex-nowrap items-center gap-1 min-w-0">
                            <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: c.color }} />
                            <span className="text-[10px] text-[#94a3b8] break-keep leading-tight">{c.title}</span>
                          </p>
                          <p className={cn('text-sm font-mono font-semibold mt-0.5', w != null ? 'text-[#e2e8f0]' : 'text-[#64748b]')}>
                            {w != null ? `${(w * 100).toFixed(1)}%` : '—'}
                          </p>
                        </div>
                      )
                    })}
                  </div>
                </div>
              ))}
              <div className="rounded-lg border border-[#1e2d40] bg-[#0b0f1a] p-3">
                <p className="text-xs text-[#64748b] mb-2">기대수익 / <GlossaryTip term="변동성" /></p>
                <div className="space-y-1.5">
                  {OPT_CARDS.map(c => {
                    const m = result.optimizations[c.key]
                    return (
                      <div key={c.key} className="flex flex-nowrap items-center justify-between gap-2">
                        <span className={cn('flex flex-nowrap items-center gap-1 text-xs font-semibold break-keep', c.text)}>
                          <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: c.color }} />
                          {c.title}
                        </span>
                        <span className="text-xs font-mono whitespace-nowrap text-[#e2e8f0]">
                          {m ? `${(m.expected_return * 100).toFixed(1)}% / ${(m.volatility * 100).toFixed(1)}%` : '—'}
                        </span>
                      </div>
                    )
                  })}
                </div>
              </div>
            </div>
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-[#1e2d40]">
                    <th className="py-2 px-3 text-left text-[#64748b]">종목</th>
                    {OPT_CARDS.map(c => (
                      <th key={c.key} className={cn('py-2 px-3 text-center font-semibold break-keep', c.text)}>
                        {c.title}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.tickers.map(t => (
                    <tr key={t} className="border-b border-[#1e2d40]/30 hover:bg-[#1a2540]">
                      <td className="py-2 px-3"><TickerLabel ticker={t} name={tickerName(t, names)} primaryClass="text-sm font-bold" /></td>
                      {OPT_CARDS.map(c => {
                        const w = result.optimizations[c.key]?.weights[t]
                        return (
                          <td key={c.key} className="py-2 px-3 text-center font-mono text-[#94a3b8]">
                            {w != null ? `${(w * 100).toFixed(1)}%` : '—'}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                  {/* 샤프·소르티노·최대낙폭은 위의 '리스크 지표 비교'가 단일 출처다.
                      여기서는 그 표에 없는 기대수익/변동성만 요약한다. */}
                  {([
                    { label: <><span>기대수익 / </span><GlossaryTip term="변동성" /></>, get: (m: OptimizationMode) => `${(m.expected_return * 100).toFixed(1)}% / ${(m.volatility * 100).toFixed(1)}%` },
                  ] as { label: React.ReactNode; get: (m: OptimizationMode) => string | undefined }[]).map((row, i) => (
                    <tr key={i} className={`${i === 0 ? 'border-t border-[#1e2d40]' : ''} bg-[#0b0f1a]`}>
                      <td className="py-2 px-3 text-[#64748b] text-xs">{row.label}</td>
                      {OPT_CARDS.map(c => {
                        const m = result.optimizations[c.key]
                        const val = m ? row.get(m) : undefined
                        return (
                          <td key={c.key} className="py-2 px-3 text-center font-mono text-[10px] text-[#cbd5e1]">
                            {val ?? '—'}
                          </td>
                        )
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <p className="text-[10px] text-[#374151] text-center">
            본 분석은 교육·참고 목적이며 투자 조언이 아닙니다. AI 예측 수익률과 실제 결과는 다를 수 있습니다.
          </p>
        </div>
      )}
    </div>
  )
}
