/**
 * TickerDetailModal
 * 종목 검색 후 표시되는 전체화면 상세 분석 모달
 * 차트: 캔들스틱 + 이평선(MA) + 볼린저밴드(BB) + 거래량 + 스토케스틱
 *   — 미국 보통주는 TradingView 위젯, 그 밖은 lightweight-charts (lib/chartProvider.ts).
 *   확대·이동은 둘 다 차트가 스스로 한다. 예전의 recharts 자체 차트와 그 줌·팬
 *   코드는 2026-11 에 지웠다 — 되돌려야 하면 git 이력에서 꺼낸다.
 * 우측: 종목 정보 / 성과 / 리스크·기술적 지표
 * 하단: 퀀트 스코어보드 / 시장 국면·포트폴리오 내 위치 / 패닉 / VaR 히스토그램
 */

import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import {
  BarChart, Bar, XAxis, YAxis, ResponsiveContainer, ReferenceLine, Cell,
} from 'recharts'
import { X, Search, TrendingUp, TrendingDown } from 'lucide-react'
import { getTickerDetail, searchTickers } from '@/api'
import type { TickerDetail, TickerDetailQuant } from '@/types'
import { useTheme } from '@/lib/ThemeContext'
import { useIsMobile } from '@/lib/useIsMobile'
import { useMarket } from '@/lib/useMarket'
import { useTickerNames } from '@/lib/useTickerNames'
import {
  pickOnEnter, moveHighlight, selectionLabel, resolveTickerInput, type Suggestion,
} from '@/lib/suggestions'
import SuggestionList from './SuggestionList'
import TradingViewChart from './TradingViewChart'
import { tradingViewSymbol,
         MA_PERIODS, NO_OVERLAYS, type ChartOverlays, type MaPeriod } from '@/lib/chartProvider'
import { formatUnitPrice, priceUnitOf } from '@/lib/priceAxis'
import { toKoSector, toKoIndustry } from '@/lib/sectors'
import { indexDisplayName } from '@/lib/indexNames'
import { panicRows, PANIC_SCALE_NOTE, ohlcAdjustedBadge, s52wLabels, varWarning, betaLabels } from '@/lib/tickerDetailLabels'
import LightweightDailyChart, { type DailyChartPalette } from './LightweightDailyChart'
import { detailLag, headerStaleness, lagText } from './timing/asOf'

// ── 색상 팔레트 ──────────────────────────────────────────────────────────────
/**
 * 이 파일은 색을 전부 인라인 style 로 넣는다. 인라인 style 은 CSS 클래스
 * 재정의가 닿지 않으므로, light-theme.css 로는 라이트 모드를 만들 수 없다.
 * 그래서 팔레트 자체를 테마별로 나눈다.
 *
 * 라이트 값은 light-theme.css 가 같은 다크 색에 매기는 값과 일치시켰다.
 * 어긋나면 이 모달만 사이트의 나머지와 다른 톤으로 보인다.
 */
const DARK = {
  up:     '#10b981',
  down:   '#ef4444',
  flat:   '#94a3b8',
  warn:   '#f59e0b',
  accent: '#10b981',
  ma20:   '#f59e0b',
  ma50:   '#3b82f6',
  ma200:  '#a855f7',
  bbUpper:'#64748b',
  bbLower:'#64748b',
  stochK: '#f59e0b',
  stochD: '#3b82f6',
  vol:    '#1e3a5f',
  volUp:  '#10b981',
  volDn:  '#ef4444',
  var:    '#3b82f6',
  varFill:'rgba(239,68,68,0.25)',
  grid:   '#1e2d40',
  bg:     '#060b14',
  panel:  '#0b0f1a',
  border: '#1e2d40',
  text:   '#e2e8f0',
  muted:  '#94a3b8',
  dim:    '#64748b',
  inputBg:'#0b1220',
  track:  '#1e2d40',
  hover:  '#1e2d40',
  chipBg: '#0f3d2e',
  chipText:'#6ee7b7',
  btn:    '#10b981',
  backdrop:'rgba(0,0,0,0.85)',
}

// 흰 배경에서는 형광에 가까운 색이 글자로 읽히지 않는다. 상승/하락/경고는
// 한 톤 어둡게 잡아 큰 면적(차트 채움)과 작은 글자 모두에서 버티게 했다.
const LIGHT: typeof DARK = {
  up:     '#059669',
  down:   '#dc2626',
  flat:   '#4b5563',
  warn:   '#d97706',
  accent: '#059669',
  ma20:   '#d97706',
  ma50:   '#2563eb',
  ma200:  '#9333ea',
  bbUpper:'#94a3b8',
  bbLower:'#94a3b8',
  stochK: '#d97706',
  stochD: '#2563eb',
  vol:    '#c7d7ea',
  volUp:  '#059669',
  volDn:  '#dc2626',
  var:    '#2563eb',
  varFill:'rgba(220,38,38,0.22)',
  grid:   '#e3e9f2',
  bg:     '#ffffff',
  panel:  '#f6f8fb',
  border: '#dfe5ee',
  text:   '#111827',
  muted:  '#4b5563',
  dim:    '#5b6a80',
  inputBg:'#f1f4f9',
  track:  '#dfe5ee',
  hover:  '#e6ebf3',
  chipBg: '#d1fae5',
  chipText:'#047857',
  btn:    '#059669',
  backdrop:'rgba(15,23,42,0.45)',
}

// 좁은 화면 판별은 lib/useIsMobile 공용 훅을 쓴다(아래 import). 이 파일은
// 색과 크기를 전부 인라인 style 로 넣기 때문에 CSS 미디어 쿼리가 닿지 않아
// 분기를 JS 에서 해야 하는데, AlphaTerminal.tsx 도 같은 이유로 이 훅을 쓴다.

type Palette = typeof DARK

/** 현재 테마의 팔레트. 컴포넌트 안에서만 쓸 수 있다. */
function usePalette(): Palette {
  const { theme } = useTheme()
  return theme === 'light' ? LIGHT : DARK
}

const PERIODS = ['1m', '3m', '6m', '1y', '2y', '5y'] as const
type Period = typeof PERIODS[number]

// ── 숫자 포맷 헬퍼 ────────────────────────────────────────────────────────────
/** 가격 표기. 통화는 화면 시장이 아니라 **티커**로 정한다 (CLAUDE.md §2.4) —
 *  미국 화면에서 삼성전자가 `$183,100.00`, 한국 화면에서 AAPL 이 `₩343` 으로
 *  나왔다 (ISSUES Q-10). 지수(`^GSPC`, `^KS11`)는 통화가 아니므로 기호 없이 적는다.
 *  규칙은 차트 축·범례와 같은 것을 쓴다 (lib/priceAxis — 차트가 지수를 원화로
 *  그리던 것도 같은 원인이었다, Q-15). */
function priceFor(ticker: string, v: number | null | undefined): string {
  return formatUnitPrice(v, priceUnitOf(ticker))
}

const fp = (v: number | null | undefined, d = 2) =>
  v == null ? 'N/A' : `${v >= 0 ? '+' : ''}${v.toFixed(d)}%`
const fn = (v: number | null | undefined, d = 2) =>
  v == null ? 'N/A' : v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d })
// 거래량이 없는 계열(국채 금리 등)은 서버가 null 을 준다 — 0 으로 그리지 않는다.
const fvol = (v: number | null | undefined) => {
  if (v == null || !Number.isFinite(v)) return 'N/A'
  if (v >= 1e9) return `${(v / 1e9).toFixed(1)}B`
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M`
  if (v >= 1e3) return `${(v / 1e3).toFixed(0)}K`
  return `${v}`
}
/** 한 줄 — 넘치면 말줄임. 한글은 글자 사이 어디서나 줄이 바뀌어 '삼성 / 전자' 가 됐다. */
const oneLine: React.CSSProperties = {
  whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0, wordBreak: 'keep-all',
}
const perfColor = (v: number | null | undefined, C: Palette) =>
  v == null ? C.muted : v >= 0 ? C.up : C.down

// 기준일 표지 (ISSUES R-1) — 서버(`routers/ticker._with_freshness`)가 bars_refresh 에
// behind·expected_date·missing_date·price_as_of·stats_as_of·quant_as_of·perf_as_of 를 준다.
// 확정 세션의 봉이 빠지면 behind=true 다. 그때도 헤더는 공식 종가(아는 경우)라 최신일 수 있고,
// 위험 지표·성과표·하단 바(퀀트·국면·패닉·VaR)는 봉이 있는 날까지다 — 칸마다 그 날짜를 적는다.
// 문구 규칙은 timing/asOf.ts (`detailLag` — 단위 검사가 있다).

/** 계산값 칸의 기준일 한 줄 (detailLag 가 null 이면 그리지 않는다). */
function LagNote({ lag, subject, color }: { lag: ReturnType<typeof detailLag>; subject: string; color: string }) {
  if (!lag) return null
  return (
    <div style={{ fontSize: 10, color, marginBottom: 4 }} title={lag.title}>
      {lagText(subject, lag)}
    </div>
  )
}

// ── Quant 게이지 (반원 SVG) ───────────────────────────────────────────────────
// score 가 null 이면 바늘을 그리지 않는다. 예전에는 호출부가 `?? 0` 으로
// 채워서 계산 불가가 **0점(최악)** 으로 그려졌다 — 바로 옆 텍스트는 '—/100'
// 인데 바늘만 바닥을 가리키는 상태였다. 0 은 이 척도에서 실제 판단값이다.
const FACTOR_KO: Record<string, string> = {
  momentum: '모멘텀', trend: '추세', quality: '퀄리티', value: '밸류',
}
const FACTOR_KEYS = ['momentum', 'trend', 'quality', 'value'] as const

/**
 * 퀀트 라벨을 **점수의 근거만큼만** 말하게 만든다.
 *
 * 서버 라벨은 `"BEARISH / 팩터 약세"` 처럼 두 부분이다. 뒷부분은 방향이
 * 아니라 **팩터 집합에 대한 주장**이다 — '전 팩터 열위' · '다중 팩터 우위'.
 * 그런데 점수는 못 구한 팩터를 빼고 남은 것만으로 재정규화해서 나온다.
 * ETF 는 펀더멘털이 없어 quality·value 가 통째로 빠진다 (실측: SPY·JEPQ 가
 * 2/4, AAPL·NVDA·삼성전자는 4/4). 드문 경우가 아니라 자산군 하나다.
 *
 * 그대로 두면 둘 중 하나도 재지 않고 "전 팩터 열위" 라고 단정한다. 그래서
 * 부분 측정일 때는 **뒷부분을 버리고 무엇으로 쟀는지로 바꾼다.** 방향
 * (BEARISH 등)은 남긴다 — 그건 실제로 잰 값에서 나온 판단이다.
 *
 * 라벨 문자열을 다시 만들지는 않는다. 그 사전은 백엔드에 있고, 여기서
 * 베껴 두면 두 곳이 갈린다. ' / ' 가 없으면 통째로 방향으로 취급한다.
 */
function quantBasis(q: TickerDetailQuant) {
  const f = q.factors ?? {}
  const used = FACTOR_KEYS.filter(k => f[k] != null)
  const total = FACTOR_KEYS.length
  // factors 가 아예 안 왔으면(계산 불가) 부분 측정이라고 말하지 않는다 —
  // '0개로 쟀다' 와 '못 쟀다' 는 다르고, 점수도 null 이라 이미 그렇게 보인다.
  const partial = q.score != null && used.length > 0 && used.length < total
  const head = (q.score_label ?? '').split(' / ')[0]

  if (!partial) {
    return { label: q.score_label, partial: false, note: '', title: undefined as string | undefined }
  }
  const names = used.map(k => FACTOR_KO[k]).join('·')
  const missing = FACTOR_KEYS.filter(k => f[k] == null).map(k => FACTOR_KO[k]).join('·')
  return {
    label: head,
    partial: true,
    // 구분자를 '·' 로 하면 괄호 안의 팩터 구분자와 겹쳐 한 덩어리로 읽힌다.
    note: `— ${used.length}/${total} 팩터 (${names})`,
    // 버린 뒷부분을 툴팁에 남기지 않는다. 틀린 주장이라서 뺀 것이지 자리가
    // 없어서 뺀 것이 아니다. 대신 왜 빠졌는지를 적는다.
    title: `${missing} 는 이 종목에서 구할 수 없어 점수에서 제외했습니다`
         + ` (남은 팩터로 가중치를 다시 맞춤).`
         + ` 팩터 집합이 다른 종목끼리는 점수를 직접 비교할 수 없습니다.`,
  }
}

const QuantGauge = ({ score }: { score: number | null }) => {
  const C = usePalette()
  const r = 52, sw = 12
  const cx = 70, cy = 70
  const startAngle = Math.PI
  const endAngle   = 0
  const totalArc   = Math.PI

  const toXY = (angle: number) => ({
    x: cx + r * Math.cos(Math.PI - angle),
    y: cy - r * Math.sin(Math.PI - angle),
  })

  const segments = [
    { from: 0,   to: 0.33, color: C.down },
    { from: 0.33,to: 0.67, color: C.warn },
    { from: 0.67,to: 1.0,  color: C.up },
  ]

  const arcPath = (fromPct: number, toPct: number) => {
    const a1 = startAngle - fromPct * totalArc
    const a2 = startAngle - toPct   * totalArc
    const p1 = toXY(fromPct * totalArc)
    const p2 = toXY(toPct   * totalArc)
    return `M ${p1.x} ${p1.y} A ${r} ${r} 0 0 1 ${p2.x} ${p2.y}`
  }

  const needleAngle = Math.PI - (score ?? 0) / 100 * Math.PI
  const nx = cx + (r - 10) * Math.cos(needleAngle)
  const ny = cy - (r - 10) * Math.sin(needleAngle)
  const needleColor = score == null ? C.muted
    : score >= 67 ? C.up : score >= 33 ? C.warn : C.down

  return (
    <svg width={140} height={80} viewBox="0 0 140 80">
      {/* Background track */}
      <path d={arcPath(0, 1)} fill="none" stroke={C.track} strokeWidth={sw} strokeLinecap="round" />
      {/* Colored segments */}
      {segments.map((s, i) => (
        <path key={i} d={arcPath(s.from, s.to)} fill="none"
          stroke={s.color} strokeWidth={sw - 2} strokeLinecap="butt" opacity={0.6} />
      ))}
      {/* Needle — 점수가 없으면 그리지 않는다 (바닥을 가리키는 것도 판단이다) */}
      {score != null && (
        <>
          <line x1={cx} y1={cy} x2={nx} y2={ny} stroke={needleColor} strokeWidth={2.5} strokeLinecap="round" />
          <circle cx={cx} cy={cy} r={4} fill={needleColor} />
        </>
      )}
      {/* Score text */}
      <text x={cx} y={cy - 18} textAnchor="middle" fill={needleColor}
        fontSize={22} fontWeight="bold" fontFamily="monospace">{score ?? '—'}</text>
    </svg>
  )
}

// ── Panic 점수 바 ─────────────────────────────────────────────────────────────
// score 가 null 이면 채우지 않는다. 호출부가 `?? 0` 으로 채우면 이 척도에서
// 0 은 'Extreme Fear' — 계산 불가가 가장 강한 신호로 그려졌다.
const PanicBar = ({ score }: { score: number | null }) => {
  const C = usePalette()
  const color = score == null ? C.muted
    : score <= 25 ? C.down : score <= 50 ? C.warn : C.up
  return (
    <div>
      <div className="flex justify-between mb-1">
        <span style={{ fontSize: 10, color: C.muted }}>0</span>
        <span style={{ fontSize: 10, color: C.muted }}>50</span>
        <span style={{ fontSize: 10, color: C.muted }}>100</span>
      </div>
      <div style={{ height: 8, background: C.track, borderRadius: 4, overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${score ?? 0}%`, background: color, borderRadius: 4, transition: 'width 0.5s' }} />
      </div>
    </div>
  )
}

// ── VaR 히스토그램 ─────────────────────────────────────────────────────────────
const VarChart = ({ dist, var95 }: { dist: { x: number; count: number }[]; var95: number | null }) => {
  const C = usePalette()
  if (!dist.length) return <div style={{ color: C.muted, fontSize: 11 }}>데이터 없음</div>

  // 백엔드가 이미 퍼센트 단위(-3.78 = -3.78%)로 내려준다.
  // 여기서 또 100을 곱하면 축이 -378% 로 표시된다.
  const data = dist.map(d => ({
    ...d,
    fill: var95 != null && d.x <= var95 ? C.down : C.vol,
    displayX: d.x.toFixed(1),
  }))

  // 라벨은 부모가 'Warning: 95% VaR = …' 로 이미 보여준다. 여기서 또 그리면
  // 같은 값이 두 번 나올 뿐 아니라, 높이 100px 짜리 상자 안에 차트(100%)와
  // 라벨을 함께 넣은 탓에 라벨이 상자 밖으로 밀려 아래 문구와 겹쳤다.
  return (
    <div style={{ height: 100 }}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 4, right: 6, left: 6, bottom: 0 }}>
          <XAxis dataKey="displayX" tick={{ fill: C.muted, fontSize: 8 }} interval={9}
            tickFormatter={v => `${v}%`} />
          <YAxis hide />
          {var95 != null && (
            <ReferenceLine x={var95.toFixed(1)} stroke={C.down} strokeDasharray="3 2" />
          )}
          <Bar dataKey="count" isAnimationActive={false}>
            {data.map((d, i) => <Cell key={i} fill={d.fill} />)}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

// ── 메인 모달 ─────────────────────────────────────────────────────────────────
interface Props {
  initialTicker?: string
  onClose: () => void
}

export default function TickerDetailModal({ initialTicker, onClose }: Props) {
  const C = usePalette()
  const { theme } = useTheme()
  const isMobile = useIsMobile()
  const market = useMarket()
  const names = useTickerNames()
  const [ticker,   setTicker]   = useState(initialTicker || '')
  // 검색칸에 사용자가 **친** 글자. null 이면 아직 안 쳤다는 뜻이고, 칸에는 지금
  // 보고 있는 종목을 보여 준다(한국은 이름). 칸에 티커 문자열을 넣어 두면
  // 한국 종목을 열었을 때 '005930.KS' 가 그대로 보인다 — 이름 사전은 비동기로
  // 오므로, 값으로 복사해 두지 않고 그릴 때마다 사전에서 읽는다.
  const [query,    setQuery]    = useState<string | null>(null)
  const [period,   setPeriod]   = useState<Period>('1y')
  // 기본 화면은 캔들·거래량·스토캐스틱뿐이다. 이평선(기간별)·볼린저는 사용자가 골라 더한다.
  const [overlays, setOverlays] = useState<ChartOverlays>(NO_OVERLAYS)
  const showBB = overlays.bb
  const toggleMa = (n: MaPeriod) =>
    setOverlays(o => ({ ...o, ma: { ...o.ma, [n]: !o.ma[n] } }))
  const [data,     setData]     = useState<TickerDetail | null>(null)
  const [loading,  setLoading]  = useState(false)
  const [error,    setError]    = useState<string | null>(null)
  const [suggests, setSuggests] = useState<Suggestion[]>([])
  const [showSug,  setShowSug]  = useState(false)
  const [sugIdx,   setSugIdx]   = useState(-1)
  const searchRef = useRef<HTMLInputElement>(null)
  const sugTimer  = useRef<ReturnType<typeof setTimeout> | null>(null)   // 자동완성 디바운스
  const shownQuery = query ?? selectionLabel(market, ticker, names[ticker])
  // 한국 화면의 이름: 이름 사전(한글) → 지수 사전(^KS11 → 코스피) → 야후 이름 → 티커.
  // 지수는 이름 사전에 없어 야후 영문명 "KOSPI Composite Index" 가 제목이 됐다.
  const krName = (t: string, infoName?: string | null) => {
    const idx = indexDisplayName(t)
    return names[t] || (idx !== t ? idx : '') || infoName || t
  }
  // null 이면 lightweight-charts (한국 종목·지수·암호화폐 등). 세 번째 경로는 없다 — lib/chartProvider.ts.
  const tvSymbol = data ? tradingViewSymbol(data.ticker) : null
  // 차트가 매 렌더마다 새로 만들어지지 않게 팔레트 객체를 고정한다.
  const lwcPalette = useMemo<DailyChartPalette>(() => ({
    bg: C.bg, grid: C.grid, text: C.text, muted: C.muted, border: C.border,
    up: C.up, down: C.down, volUp: C.volUp, volDn: C.volDn,
    ma20: C.ma20, ma50: C.ma50, ma200: C.ma200, bb: C.bbUpper,
    stochK: C.stochK, stochD: C.stochD,
  }), [C])
  // 하단 분석 바의 칸 구분선 — 넓은 화면은 세로선, 좁은 화면(세로 쌓기)은 가로선.
  const cellBorder = isMobile ? { borderBottom: `1px solid ${C.border}` } : { borderRight: `1px solid ${C.border}` }
  // 넓은 화면: 칸마다 최소 320px 폭(모자라면 줄바꿈). 좁은 화면은 세로로 쌓이므로
  // flex-basis 가 **높이**로 읽힌다 — 320px 을 그대로 두면 칸마다 아래가 텅 비었다.
  const cellFlex = isMobile ? '0 0 auto' : '1 1 320px'

  // ── 데이터 로드 ──────────────────────────────────────────────────────────
  // 늦게 온 응답이 새 요청의 결과를 덮지 않게 — 기간 버튼을 빠르게 누르면 순서가 뒤집힌다.
  const reqSeq = useRef(0)
  const load = useCallback(async (sym: string, p: Period) => {
    if (!sym.trim()) return
    const my = ++reqSeq.current
    setLoading(true); setError(null)
    try {
      const d = await getTickerDetail(sym, p)
      if (my === reqSeq.current) setData(d)
    } catch (e: any) {
      if (my === reqSeq.current) setError(e?.response?.data?.detail || '데이터 로드 실패')
    } finally {
      if (my === reqSeq.current) setLoading(false)
    }
  }, [])

  // 기간 버튼은 **두 경로 모두** 보인다. 기간은 차트 범위만이 아니라 아래·오른쪽의
  // 변동성·RSI·VaR·퀀트·패닉 계산 범위다. 예전에는 TradingView 위젯 종목(미국 보통주)
  // 에서 버튼을 숨기고 1Y 로 고정해, 미국 종목만 그 통계 기간을 바꿀 수 없었다 (Q-15).
  // 버튼을 숨겼던 이유(보이지 않는 1M 이 남아 YTD·52주가 1개월치로 계산됨, §1.3b)는
  // 성과표가 차트 기간과 따로 5년치로 계산되면서(routers/ticker.py `_performance`)
  // 사라졌고, 버튼이 보이면 지금 어느 기간인지도 보인다.
  useEffect(() => { if (ticker) load(ticker, period) }, [ticker, period, load])
  // 같은 종목의 기간만 바꾸는 중이면 화면을 비우지 않는다 — 비우면 TradingView 위젯이
  // 통째로 다시 뜬다. 다른 종목을 여는 중일 때만 로딩 화면.
  const switching = loading && (!data || data.ticker.toUpperCase() !== ticker.trim().toUpperCase())

  // ── 자동완성 ─────────────────────────────────────────────────────────────
  const onQueryChange = (v: string) => {
    resolveSeq.current++          // 해석 중이던 옛 입력은 버린다
    setQuery(v)
    setSugIdx(-1)
    if (sugTimer.current) clearTimeout(sugTimer.current)
    if (!v.trim()) { setSuggests([]); return }
    sugTimer.current = setTimeout(async () => {
      // 종목 상세는 지수도 연다 ('코스피' → ^KS11).
      try { setSuggests(await searchTickers(v, { indices: true })) } catch { setSuggests([]) }
    }, 250)
  }

  const selectSuggest = (s: Suggestion) => {
    // 칸은 비워 두지 않고 고른 종목을 보여 준다 — query 를 null 로 돌리면
    // shownQuery 가 그 종목의 이름(한국)/티커(미국)를 그린다.
    setQuery(null); setTicker(s.ticker); setSuggests([]); setShowSug(false); setSugIdx(-1)
  }

  /** Enter 와 검색 버튼이 같이 쓴다. 목록이 보이면 목록에서 고른다 —
   *  예전에는 "하이닉스" 를 그대로 티커로 불러 "데이터 없음" 이 떴다.
   *  목록이 아직 안 왔거나 닫혔으면 입력을 푼다 (6자리 코드·정확한 이름·검색 —
   *  lib/suggestions resolveTickerInput, Q-12). 한국 검색은 3~6초라(Q-14) 목록이
   *  뜨기 전에 Enter 를 치면 "삼성전자 데이터 없음" 이 떴다. 후보만 있으면 목록을
   *  펼쳐 고르게 한다 — 첫 줄을 몰래 고르지 않는다. */
  const resolveSeq = useRef(0)
  const onSearch = async () => {
    const typed = query ?? ''
    const pick = showSug && suggests.length > 0 ? pickOnEnter(typed, suggests, sugIdx) : null
    if (pick) { selectSuggest(pick); return }
    if (!typed.trim()) return
    const my = ++resolveSeq.current
    if (sugTimer.current) clearTimeout(sugTimer.current)
    const r = await resolveTickerInput(typed, names, suggests, q => searchTickers(q, { indices: true }))
    if (my !== resolveSeq.current || !r) return
    if (r.kind === 'ticker') selectSuggest({ ticker: r.ticker, name: r.name ?? '' })
    else { setSuggests(r.items); setShowSug(true); setSugIdx(-1); searchRef.current?.focus() }
  }

  // ── 렌더 ─────────────────────────────────────────────────────────────────
  return (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 9999,
        background: C.backdrop,
        display: 'flex', alignItems: 'center', justifyContent: 'center',
      }}
      onClick={e => { if (e.target === e.currentTarget) onClose() }}
    >
      <div style={{
        // 좁은 화면에서 95vw×92vh 는 내용을 우겨넣기만 하고 읽히지 않는다.
        // 전체화면으로 열고 본문을 세로로 흘려 스크롤하게 한다.
        width: isMobile ? '100vw' : '95vw',
        height: isMobile ? '100dvh' : '92vh',
        background: C.bg,
        border: isMobile ? 'none' : `1px solid ${C.border}`,
        borderRadius: isMobile ? 0 : 10,
        display: 'flex', flexDirection: 'column',
        overflow: 'hidden',
      }}>

        {/* ── 헤더 바 ────────────────────────────────────────────────────── */}
        <div style={{
          flexShrink: 0, padding: '8px 14px',
          borderBottom: `1px solid ${C.border}`,
          background: C.panel,
          display: 'flex', alignItems: 'center', gap: 10,
          // 좁은 화면에서는 검색창+기간 버튼이 한 줄에 안 들어간다.
          // 옆으로 미는 대신 줄바꿈한다 — 모달 안에서는 세로 스크롤 하나로 통일한다.
          flexWrap: isMobile ? 'wrap' : 'nowrap',
          rowGap: isMobile ? 6 : undefined,
          overflowX: 'visible',
        }}>
          {/* 휴대폰: 제목·닫기를 첫 줄에 두고(order) 검색·기간·지표를 그 아래에 쌓는다.
              예전에는 제목이 지표 버튼 뒤에 끼어 남은 폭이 좁아 '삼성 / 전자' 처럼 글자
              중간에서 꺾였다 (Q-15). 데스크탑은 예전 순서 그대로다. */}
          {/* 검색창 */}
          <div style={{ position: 'relative', display: 'flex', alignItems: 'center', gap: 0, order: isMobile ? 2 : undefined }}>
            <input
              ref={searchRef}
              value={shownQuery}
              onChange={e => { onQueryChange(e.target.value); setShowSug(true) }}
              onKeyDown={e => {
                // 한글 조합 중의 키는 IME 몫이다 — 받으면 확정용 Enter 가 검색으로도 처리될 수 있다.
                if (e.nativeEvent.isComposing) return
                const listOpen = showSug && suggests.length > 0
                if (listOpen && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
                  e.preventDefault()
                  setSugIdx(i => moveHighlight(i, e.key === 'ArrowDown' ? 1 : -1, suggests.length))
                } else if (listOpen && e.key === 'Escape') {
                  setShowSug(false); setSugIdx(-1)
                } else if (e.key === 'Enter') {
                  e.preventDefault()
                  void onSearch()
                }
              }}
              onFocus={() => setShowSug(true)}
              onBlur={() => setTimeout(() => { setShowSug(false); setSugIdx(-1) }, 150)}
              placeholder={market === 'KR' ? '종목 검색 (예: 삼성전자)' : '티커 검색 (예: AAPL)'}
              autoComplete="off"
              style={{
                background: C.inputBg, border: `1px solid ${C.border}`,
                borderRadius: '6px 0 0 6px', color: C.text, padding: '5px 10px',
                fontSize: 12, width: 160, outline: 'none',
              }}
            />
            <button
              // 포커스를 입력칸에 남긴다 — blur 가 목록을 닫는 타이머와 클릭이
              // 경쟁하면 같은 입력이 Enter 와 다르게 처리될 수 있다.
              onMouseDown={e => e.preventDefault()}
              onClick={() => void onSearch()}
              style={{
                background: C.btn, border: 'none', borderRadius: '0 6px 6px 0',
                color: '#fff', padding: '5px 10px', cursor: 'pointer', display: 'flex',
              }}>
              <Search size={13} />
            </button>
            {/* 목록은 body 로 띄운다 — 이 모달(z 9999) 위에 와야 하고, 모달 본문이
                overflow 로 자르는 경계에 걸리지 않게. 한국은 이름만 보인다. */}
            <SuggestionList
              anchorRef={searchRef}
              open={showSug}
              items={suggests}
              highlighted={sugIdx}
              onPick={selectSuggest}
              minWidth={220}
              palette={{ bg: C.inputBg, border: C.border, text: C.text, muted: C.muted, hover: C.hover }}
            />
          </div>

          {/* 기간 버튼 — 차트와 통계(변동성·RSI·VaR·퀀트·패닉)의 데이터 기간.
              TradingView 위젯은 차트 기간을 자체 막대로 바꾸므로, 거기서는 이 버튼이
              통계 기간만 바꾼다는 것을 라벨로 밝힌다. */}
          <div style={{ display: 'flex', gap: 4, flexShrink: 0, alignItems: 'center', order: isMobile ? 3 : undefined }}
               title={tvSymbol ? '차트 기간은 차트 위의 기간 막대로 바꿉니다. 이 버튼은 아래·오른쪽 통계(변동성·RSI·VaR·퀀트·패닉)를 계산하는 데이터 기간입니다. VaR 가 실제로 쓴 거래일 수는 VaR 제목에 있습니다.' : undefined}>
            {tvSymbol && (
              <span style={{ fontSize: 10, color: C.muted, whiteSpace: 'nowrap', marginRight: 2 }}>통계 기간</span>
            )}
            {PERIODS.map(p => (
              <button key={p} onClick={() => setPeriod(p)}
                style={{
                  padding: '3px 9px', borderRadius: 4, fontSize: 11,
                  border: `1px solid ${period === p ? C.accent : C.border}`,
                  background: period === p ? C.chipBg : 'transparent',
                  color: period === p ? C.chipText : C.muted,
                  cursor: 'pointer', fontWeight: period === p ? 700 : 400,
                }}>
                {p.toUpperCase()}
              </button>
            ))}
            {loading && !switching && (
              <span style={{ fontSize: 10, color: C.accent, whiteSpace: 'nowrap', marginLeft: 4 }}>계산 중…</span>
            )}
          </div>

          {/* 지표 토글 — 기본은 스토캐스틱만. 이평선은 기간마다, 볼린저는 따로 더한다.
              버튼 색은 선 색과 같다. TradingView 위젯은 선 색을 바꿀 수 없어(세 이평선이
              같은 색) 위젯일 때는 버튼을 중립색으로 두고 툴팁으로 알린다. */}
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', order: isMobile ? 4 : undefined }}>
            {MA_PERIODS.map(n => {
              const on = overlays.ma[n]
              const col = tvSymbol ? C.accent : ({ 20: C.ma20, 50: C.ma50, 200: C.ma200 } as const)[n]
              return (
                <button key={n} onClick={() => toggleMa(n)} aria-pressed={on}
                  title={tvSymbol ? '이 차트(TradingView 위젯)는 이평선 색을 바꿀 수 없어 같은 색으로 그려집니다. 차트 범례의 이름으로 구분하세요.' : undefined}
                  style={{
                    padding: '3px 9px', borderRadius: 4, fontSize: 11,
                    border: `1px solid ${on ? col : C.border}`,
                    background: on ? C.chipBg : 'transparent',
                    color: on ? col : C.muted, cursor: 'pointer', fontWeight: on ? 700 : 400,
                  }}>MA{n}</button>
              )
            })}
            <button onClick={() => setOverlays(o => ({ ...o, bb: !o.bb }))} aria-pressed={showBB}
              style={{
                padding: '3px 9px', borderRadius: 4, fontSize: 11,
                border: `1px solid ${showBB ? C.dim : C.border}`,
                background: showBB ? 'rgba(100,116,139,0.15)' : 'transparent',
                color: showBB ? C.text : C.muted, cursor: 'pointer', fontWeight: showBB ? 700 : 400,
              }}>BB</button>
          </div>

          {/* 타이틀 — 이름은 한 줄. 넘치면 말줄임(…)이고 글자 중간에서 꺾지 않는다.
              가격·등락률은 줄지 않는다. 휴대폰은 데이터가 오기 전에도 자리를 잡아
              닫기 버튼이 첫 줄 오른쪽에 머문다. */}
          {(data || isMobile) && (
            // 휴대폰은 첫 줄을 통째로 쓴다 (닫기 버튼 자리만 남기고) — 검색칸이 같은 줄로
            // 올라오면 이름이 폭 0 으로 눌린다.
            <div style={{ flex: isMobile ? '1 1 calc(100% - 44px)' : 1, minWidth: 0, display: 'flex', alignItems: 'baseline', gap: 10,
                          overflow: 'hidden', order: isMobile ? 0 : undefined }}>
              {data && (<>
              {/* 한국은 **종목명만** — 코드는 붙이지 않는다. 이름은 사전(한글)을 먼저
                  본다: data.info.name 은 야후가 준 영문명("Samsung Electronics Co.,
                  Ltd.")이라 화면의 다른 곳과 이름이 달라진다. 둘 다 없으면 티커.
                  미국은 티커가 곧 이름이라 티커가 주, 회사명이 보조. */}
              {market === 'KR' ? (
                <span style={{ ...oneLine, color: C.text, fontSize: 15, fontWeight: 700 }}
                      title={krName(data.ticker, data.info.name)}>
                  {krName(data.ticker, data.info.name)}
                </span>
              ) : (
                <>
                  <span style={{ ...oneLine, flexShrink: 0, color: C.text, fontSize: 15, fontWeight: 700, fontFamily: 'monospace' }}>
                    {data.ticker}
                  </span>
                  <span style={{ ...oneLine, color: C.muted, fontSize: 12 }} title={data.info.name}>{data.info.name}</span>
                </>
              )}
              <span style={{ flexShrink: 0, whiteSpace: 'nowrap', color: perfColor(data.risk.change_pct, C), fontSize: 13, fontWeight: 700, fontFamily: 'monospace' }}>
                {priceFor(data.ticker, data.risk.current_price)}
              </span>
              <span style={{ flexShrink: 0, whiteSpace: 'nowrap', color: perfColor(data.risk.change_pct, C), fontSize: 12 }}>
                {fp(data.risk.change_pct)}
              </span>
              {/* 헤더 가격이 마지막으로 끝난 세션의 것이 아니면 며칠 종가인지 밝힌다 (ISSUES R-1).
                  예전에는 11-23 종가가 아무 표시 없이 현재가로 보였고, 같은 화면의 보유 행·상단
                  띠는 11-24 공식 종가였다. 서버가 공식 종가를 알면 헤더는 그 값이라 표지가 없다. */}
              {(() => {
                const s = headerStaleness(data.bars_refresh)
                return s && (
                  <span title={s.title}
                    style={{ flexShrink: 0, whiteSpace: 'nowrap', color: C.warn, fontSize: 10, fontWeight: 700,
                             border: `1px solid ${C.warn}`, borderRadius: 3, padding: '0 4px' }}>
                    {s.text}
                  </span>
                )
              })()}
              </>)}
            </div>
          )}

          {/* 닫기 */}
          <button onClick={onClose} aria-label="닫기"
            style={{ background: 'none', border: 'none', color: C.muted, cursor: 'pointer', padding: 4,
                     flexShrink: 0, order: isMobile ? 1 : undefined }}>
            <X size={18} />
          </button>
        </div>

        {/* ── 로딩/에러 ────────────────────────────────────────────────────── */}
        {switching && (
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.muted }}>
            <div style={{ textAlign: 'center' }}>
              <div style={{ width: 36, height: 36, border: `3px solid ${C.track}`, borderTopColor: C.accent, borderRadius: '50%', animation: 'spin 0.8s linear infinite', margin: '0 auto 12px' }} />
              데이터 로드 중…
            </div>
          </div>
        )}
        {!switching && error && (
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.down }}>
            {error}
          </div>
        )}
        {!switching && !error && !data && (
          <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', color: C.muted, flexDirection: 'column', gap: 12 }}>
            <Search size={36} opacity={0.3} />
            <div style={{ fontSize: 13 }}>티커를 검색하세요</div>
          </div>
        )}

        {/* ── 메인 콘텐츠 ─────────────────────────────────────────────────── */}
        {!switching && !error && data && (
          <div style={{
            flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column',
            // 모바일에서는 내용이 화면보다 길다 — 잘라내지 말고 세로로 스크롤시킨다.
            // 가로 스크롤은 만들지 않는다: 한 화면에서 두 방향으로 밀어야 하면
            // 어느 쪽으로 움직여야 할지 헷갈리고 오조작이 잦다.
            overflowY: isMobile ? 'auto' : 'visible',
            overflowX: isMobile ? 'hidden' : 'visible',
            WebkitOverflowScrolling: 'touch',
          }}>

            {/* 차트 + 우측 패널 */}
            <div style={{
              flex: isMobile ? '0 0 auto' : 1,
              minHeight: isMobile ? undefined : 0,
              display: 'flex', flexDirection: isMobile ? 'column' : 'row',
            }}>

              {/* ─── 차트 컬럼 (70%) ──────────────────────────────────────── */}
              <div style={{
                flex: isMobile ? '0 0 auto' : '0 0 70%',
                width: isMobile ? '100%' : undefined,
                display: 'flex', flexDirection: 'column',
                borderRight: isMobile ? 'none' : `1px solid ${C.border}`,
                borderBottom: isMobile ? `1px solid ${C.border}` : 'none',
                // 세로 스크롤은 브라우저에 맡기고 가로 드래그는 차트(위젯·lightweight-charts)가 받는다.
                touchAction: 'pan-y',
              }}>

                {tvSymbol ? (
                  // TradingView 위젯 (미국 보통주). 규칙은 lib/chartProvider.ts 에 있다.
                  <div style={{ flex: isMobile ? '0 0 auto' : 1, height: isMobile ? 460 : undefined, minHeight: 0 }}>
                    <TradingViewChart
                      symbol={tvSymbol}
                      theme={theme === 'light' ? 'light' : 'dark'}
                      background={C.bg}
                      grid={C.grid}
                      overlays={overlays}
                    />
                  </div>
                ) : (
                  // 그 밖의 전부(한국 종목·지수 등) — 우리가 받은 일봉을 lightweight-charts 로.
                  <div style={{ flex: isMobile ? '0 0 auto' : 1, height: isMobile ? 460 : undefined, minHeight: 0 }}>
                    <LightweightDailyChart
                      ohlcv={data.ohlcv}
                      unit={priceUnitOf(data.ticker)}
                      palette={lwcPalette}
                      badgeText={ohlcAdjustedBadge(data.ohlc_adjusted)?.text ?? null}
                      badgeTitle={ohlcAdjustedBadge(data.ohlc_adjusted)?.title}
                      overlays={overlays}
                      liveDate={data.bars_refresh?.live ? data.bars_refresh.last_date : null}
                      stale={data.bars_refresh?.ok === false}
                      missingDate={data.bars_refresh?.behind === true
                        ? (data.bars_refresh.missing_date ?? data.bars_refresh.expected_date ?? null) : null}
                    />
                  </div>
                )}
              </div>

              {/* ─── 우측 패널 (30%) — 종목 정보 · 성과 · 리스크/기술적 지표 ─────
                  예전에는 이 자리에 퀀트·시장 국면·패닉·VaR 가 있었고 이 셋이
                  아래 바에 있었다. 사용자 요청으로 자리를 맞바꿨다 (2026-10). */}
              <div style={{
                flex: isMobile ? '0 0 auto' : '0 0 30%',
                width: isMobile ? '100%' : undefined,
                display: 'flex', flexDirection: 'column',
                overflowY: isMobile ? 'visible' : 'auto',
              }}>

                {/* 종목 정보 */}
                <div style={{ padding: '10px 14px', borderBottom: `1px solid ${C.border}` }}>
                  <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 6, display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span>ℹ</span> 종목 정보
                  </div>
                  {[
                    // 한국은 코드 줄을 빼고 이름만 둔다 (제목과 같은 사전 이름).
                    ...(market === 'KR' ? [] : [['티커', data.ticker]]),
                    ['종목명',      market === 'KR' ? krName(data.ticker, data.info.name) : data.info.name],
                    // 섹터는 두 시장 모두 한글 — 페어는 "기술", 여기는 "Technology" 였다 (Q-15).
                    ['섹터',        toKoSector(data.info.sector) || data.info.sector],
                    // 한국 화면은 한글 산업명이 있으면 그것을 (QA 2026-11-30 — 'Consumer Electronics').
                    ['산업',        market === 'KR' ? (toKoIndustry(data.info.industry) || data.info.industry) : data.info.industry],
                    ['시가총액',    data.info.market_cap],
                    ['P/E',         data.info.pe != null ? fn(data.info.pe, 1) : 'N/A'],
                    ['배당수익률',  data.info.div_yield == null ? 'N/A' : `${fn(data.info.div_yield, 2)}%`],
                  ].map(([k, v]) => (
                    <div key={k} style={{ display: 'flex', justifyContent: 'space-between', gap: 8, marginBottom: 3, fontSize: 11 }}>
                      {/* 라벨은 짧다. 줄바꿈을 허용하면 '산업'이 '산/업'으로 쪼개진다. */}
                      <span style={{ color: C.muted, whiteSpace: 'nowrap', flexShrink: 0 }}>{k}</span>
                      <span style={{ color: C.text, textAlign: 'right', minWidth: 0,
                                     fontWeight: k === '티커' ? 700 : 400,
                                     fontFamily: k === '티커' ? 'monospace' : undefined }}>
                        {v}
                      </span>
                    </div>
                  ))}
                </div>

                {/* 성과 */}
                <div style={{ padding: '10px 14px', borderBottom: `1px solid ${C.border}` }}>
                  <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 6, display: 'flex', alignItems: 'center', gap: 6 }}>
                    <TrendingUp size={11} /> 성과
                  </div>
                  {/* 성과표가 헤더와 다른 날 종가 기준이면 밝힌다 — 막 끝난 세션의 봉이 없으면 1W·1M·
                      YTD·52주가 그 앞 세션 종가를 '현재' 로 쟀다 (검토 rules-ui:5). 성과는 양 끝 종가만
                      쓰므로 중간 구멍(hole)은 표시하지 않는다. */}
                  <LagNote lag={detailLag(data.bars_refresh, 'perf_as_of', { hole: false })}
                           subject="성과는" color={C.warn} />
                  {[
                    ['1W',   data.performance['1w']],
                    ['1M',   data.performance['1m']],
                    ['6M',   data.performance['6m']],
                    ['YTD',  data.performance.ytd],
                    ['1Y',   data.performance['1y']],
                    ['5Y',   data.performance['5y']],
                  ].map(([k, v]) => (
                    <div key={k as string} style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 3, fontSize: 11 }}>
                      <span style={{ color: C.muted }}>{k}</span>
                      <span style={{ color: perfColor(v as number | null, C), fontFamily: 'monospace', fontWeight: 600 }}>
                        {fp(v as number | null)}
                      </span>
                    </div>
                  ))}
                  <div style={{ borderTop: `1px solid ${C.border}`, marginTop: 4, paddingTop: 4 }}>
                    {(() => {
                      const s52 = s52wLabels(data.performance.s52w_basis)
                      return [
                        [s52.high, priceFor(data.ticker, data.performance.s52w_high)],
                        [s52.low, priceFor(data.ticker, data.performance.s52w_low)],
                      ].map(([k, v]) => (
                      <div key={k} title={s52.title ?? undefined} style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 2, fontSize: 11 }}>
                        <span style={{ color: C.muted }}>{k}</span>
                        <span style={{ color: C.text }}>{v}</span>
                      </div>
                      ))
                    })()}
                  </div>
                </div>

                {/* 리스크/기술적 지표 */}
                <div style={{ padding: '10px 14px' }}>
                  <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 6, display: 'flex', alignItems: 'center', gap: 6 }}>
                    <TrendingDown size={11} /> 리스크/기술적 지표
                  </div>
                  {/* 막 끝난 세션의 봉이 없어 RSI·변동성·평균 거래량이 그 앞 세션까지로 잰 값이면
                      밝힌다 — 헤더·현재가는 공식 종가일 수 있어 두 날짜가 다르다 (ISSUES R-1). */}
                  <LagNote lag={detailLag(data.bars_refresh, 'stats_as_of')}
                           subject="변동성·RSI·평균 거래량은" color={C.warn} />
                  {[
                    // 이름에 기준을 붙인다 — 아래 '내 포트폴리오 내 위치' 의 베타와 자료가 다르다 (betaLabels).
                    [betaLabels(null).quoted.label, fn(data.risk.beta)],
                    ['변동성',        data.risk.volatility != null ? `${fn(data.risk.volatility, 1)}%` : 'N/A'],
                    ['평균 거래량',   fvol(data.risk.avg_volume)],
                    ['RSI(14)',       data.risk.rsi14 != null ? fn(data.risk.rsi14, 1) : 'N/A'],
                    ['현재가',        priceFor(data.ticker, data.risk.current_price)],
                    ['등락률',        null],
                  ].map(([k, v]) => (
                    <div key={k as string} style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 3, fontSize: 11 }}>
                      <span style={{ color: C.muted, cursor: k === betaLabels(null).quoted.label ? 'help' : undefined }}
                            title={k === betaLabels(null).quoted.label ? betaLabels(null).quoted.title : undefined}>{k}</span>
                      {k === '등락률' ? (
                        <span style={{ color: perfColor(data.risk.change_pct, C), fontFamily: 'monospace', fontWeight: 600 }}>
                          {fp(data.risk.change_pct)}
                        </span>
                      ) : (
                        <span style={{ color: C.text }}>{v as string}</span>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            </div>

            {/* ─── 하단 분석 바 — 퀀트 · 시장 국면 · 패닉 헌팅 · VaR ───────────────
                좁은 화면에서는 세로로 쌓는다 — 네 칸을 390px 에 나란히 두면
                칸마다 100px 남짓이라 글자가 접힌다. */}
            <div style={{
              flexShrink: 0, display: 'flex',
              flexDirection: isMobile ? 'column' : 'row',
              // 칸마다 최소 320px — 768~1000px 에서 네 칸을 억지로 나란히 두면
              // 게이지(140px) 옆 글자가 '모/멘/텀' 처럼 한 자씩 접혔다. 모자라면 두 줄로.
              flexWrap: isMobile ? 'nowrap' : 'wrap',
              alignItems: isMobile ? 'stretch' : 'flex-start',
              borderTop: `1px solid ${C.border}`, background: C.panel,
            }}>

              {/* 하단 바의 기준일 — 퀀트·국면·패닉은 quant_as_of, VaR 는 위험 지표와 같은 stats_as_of.
                  막 끝난 세션의 봉이 없으면 이 칸들이 그 앞 세션 종가로 잰 값인데 아무 표시가 없었다
                  (헤더는 공식 종가라 최신이었다 — 검토 rules-ui:5). 둘이 같은 말이면 한 번만 적는다. */}
              {(() => {
                const q = detailLag(data.bars_refresh, 'quant_as_of')
                const v = detailLag(data.bars_refresh, 'stats_as_of')
                if (!q && !v) return null
                const same = q && v && q.kind === v.kind && q.day === v.day
                const parts = same
                  ? [{ l: q!, s: '퀀트·국면·패닉·VaR 는' }]
                  : [q && { l: q, s: '퀀트·국면·패닉 점수는' }, v && { l: v, s: 'VaR 는' }]
                      .filter((p): p is { l: NonNullable<typeof q>; s: string } => !!p)
                return (
                  <div style={{ flex: '0 0 100%', width: '100%', padding: '6px 14px 0', fontSize: 10, color: C.warn }}
                       title={parts.map(p => p.l.title).join(' ')}>
                    {parts.map(p => lagText(p.s, p.l)).join(' · ')}
                  </div>
                )
              })()}

              {/* 퀀트 스코어보드 */}
              <div style={{ flex: cellFlex, minWidth: 0, padding: '10px 14px', ...cellBorder }}>
                <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 4 }}>
                  퀀트 스코어보드
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <QuantGauge score={data.quant.score ?? null} />
                  <div style={{ flex: 1 }}>
                    {/* 점수가 없으면 라벨도 '계산 불가' 다. 그걸 초록으로 칠하면
                        긍정 판단처럼 읽힌다 — 값과 색이 같은 말을 해야 한다. */}
                    <div style={{ fontSize: 10, color: C.muted }}>퀀트 점수: <span style={{ color: data.quant.score == null ? C.muted : C.up, fontWeight: 700 }}>{data.quant.score ?? '—'}/100</span></div>
                    {(() => {
                      const q = quantBasis(data.quant)
                      return (
                        <div style={{ fontSize: 11, color: data.quant.score == null ? C.muted : C.up, fontWeight: 700, marginTop: 2 }}
                             title={q.title}>
                          {q.label}
                          {q.partial && (
                            <span style={{ color: C.muted, fontWeight: 400, marginLeft: 5 }}>{q.note}</span>
                          )}
                        </div>
                      )
                    })()}
                    {/* 합성 점수만 보여주면 실제보다 정밀해 보인다 — 팩터별 근거를 함께 표시 */}
                    {data.quant.factors && (
                      <div style={{ display: 'flex', gap: 8, marginTop: 5 }}>
                        {([['모멘텀','momentum'],['추세','trend'],['퀄리티','quality'],['밸류','value']] as const).map(([ko,k]) => {
                          const v = (data.quant.factors as any)?.[k]
                          if (v == null) return null
                          const col = v >= 67 ? C.up : v >= 34 ? C.warn : C.down
                          return (
                            <div key={k} style={{ textAlign: 'center' }}>
                              <div style={{ fontSize: 9, color: C.muted, whiteSpace: 'nowrap' }}>{ko}</div>
                              <div style={{ fontSize: 11, fontWeight: 700, color: col, fontFamily: 'monospace' }}>{v}</div>
                            </div>
                          )
                        })}
                      </div>
                    )}
                  </div>
                </div>
              </div>

              {/* 시장 국면 + 옵티마이저 */}
              <div style={{ flex: cellFlex, minWidth: 0, padding: '10px 14px', ...cellBorder }}>
                <div style={{ fontSize: 10, color: C.warn, fontWeight: 700, marginBottom: 6 }}>
                  시장 국면: <span style={{ color: C.text }}>{data.quant.regime}</span>
                  {data.quant.regime_er != null && (
                    <span style={{ color: C.muted, fontWeight: 400, marginLeft: 6 }}>
                      (효율성비율 {data.quant.regime_er.toFixed(2)})
                    </span>
                  )}
                </div>
                {/* 예전 제목은 '옵티마이저 인사이트' 였고, 첫 줄이
                    '목표 최적 비중(HRP) · 현재 N% · 과다 편중' 이었다.
                    그건 이 사람의 보유 비중에 대한 권고라 투자자문 쪽이다.
                    지금은 계산된 사실만 적는다 — 무엇이어야 하는지는 말하지 않는다. */}
                <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 6 }}>
                  내 포트폴리오 내 위치
                </div>
                {(() => {
                  const o = data.quant.optimizer
                  const n = (v: number | null | undefined, suffix = '%') =>
                    v == null ? '—' : `${v}${suffix}`
                  return (
                    <>
                      <div style={{ fontSize: 10, color: C.muted, marginBottom: 3 }}>
                        현재 비중: <span style={{ color: C.text }}>{n(o.current_weight)}</span>
                      </div>
                      <div style={{ fontSize: 10, color: C.muted, marginBottom: 3 }}>
                        리스크 기여도: <span style={{ color: C.text }}>{n(o.risk_contribution)}</span>
                      </div>
                      <div style={{ fontSize: 10, color: C.muted, marginBottom: 3 }}>
                        포트 상관관계: <span style={{ color: C.text }}>{o.correlation ?? '—'}</span>
                        {o.correlation_label && ` (${o.correlation_label})`}
                      </div>
                      {/* 'Beta 익스포저 0.63x' 는 포트폴리오 가중 노출처럼 읽혔다. 이 종목 하나의 1년 일간
                          베타다 — 위 리스크 지표의 공시 베타와 자료가 달라 값이 다르다 (QA 2026-11-30). */}
                      <div style={{ fontSize: 10, color: C.muted, marginBottom: 3, cursor: 'help' }}
                           title={betaLabels(o.beta_benchmark ? indexDisplayName(o.beta_benchmark) : null).own.title}>
                        {betaLabels(o.beta_benchmark ? indexDisplayName(o.beta_benchmark) : null).own.label}: <span style={{ color: C.text }}>{o.beta_exposure == null ? '—' : o.beta_exposure}</span>
                      </div>
                      {/* note 는 위 네 값이 '—' 인 이유다 — 비로그인 안내 · 보유 없음 · 가격 이력
                          없음(note_level 'info'), 그리고 드물게 진짜 실패('error'). 예전에는 전부
                          경고색으로 칠해 비로그인 안내가 장애처럼 보였다 (ISSUES B-1). 색은 서버가
                          주는 note_level 로 고른다 — 문장을 대조하면 문구가 바뀔 때 조용히 틀린다.
                          level 이 없는 옛 응답은 안내로 본다. */}
                      {o.note && (
                        <div style={{ fontSize: 9, color: o.note_level === 'error' ? C.warn : C.muted, marginTop: 4 }}>{o.note}</div>
                      )}
                    </>
                  )
                })()}
                <div style={{ fontSize: 9, color: C.dim, marginTop: 4, fontStyle: 'italic' }}>
                  (주) 보유 내역으로 계산한 통계 지표입니다. 매매 권유가 아닙니다.
                </div>
              </div>

              {/* 패닉 헌팅 점수 */}
              <div style={{ flex: cellFlex, minWidth: 0, padding: '10px 14px', background: 'rgba(239,68,68,0.05)', border: `1px solid rgba(239,68,68,0.2)`, margin: '8px', borderRadius: 6 }}>
                <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 6 }}>
                  패닉 헌팅 점수
                </div>
                <div style={{ display: 'flex', alignItems: 'baseline', gap: 6, marginBottom: 8 }}>
                  <span style={{ fontSize: 10, color: C.muted }}>패닉 상태 점수:</span>
                  <span style={{ fontSize: 22, fontWeight: 700, color: C.down, fontFamily: 'monospace' }}>
                    {data.quant.panic_score ?? '—'}
                  </span>
                  <span style={{ fontSize: 11, color: C.muted }}>/100</span>
                </div>
                <PanicBar score={data.quant.panic_score ?? null} />
                {/* 구성 요소는 원래 지표가 아니라 **0–100 점수**다 (높을수록 공포가 적음).
                    `RSI 68` `고점대비 0` 으로 적으면 원 지표로 읽혀, 같은 창의 RSI(14)
                    53.4 와 어긋나 보이고 52주 고점 −49% 종목이 '고점대비 0' 이 됐다 (Q-11).
                    무엇을 잰 점수인지는 마우스를 올리면 나온다. */}
                {(() => {
                  const rows = panicRows(data.quant.panic_components as Record<string, unknown> | undefined)
                  return rows.length > 0 && (
                    <>
                      <div style={{ display: 'flex', gap: 8, marginTop: 6, flexWrap: 'wrap' }}>
                        {rows.map(r => (
                          <span key={r.key} title={r.title} style={{ fontSize: 9, color: C.muted, whiteSpace: 'nowrap', cursor: 'help' }}>
                            {r.label} <span style={{ color: C.text, fontFamily: 'monospace' }}>{r.value}</span>
                          </span>
                        ))}
                      </div>
                      <div style={{ fontSize: 9, color: C.dim, marginTop: 3 }}>{PANIC_SCALE_NOTE}</div>
                    </>
                  )
                })()}
                <div style={{ fontSize: 10, color: C.down, marginTop: 6, fontWeight: 600 }}>
                  시그널 상태: {data.quant.panic_status}
                </div>
              </div>

              {/* VaR */}
              <div style={{ flex: cellFlex, minWidth: 0, padding: '10px 14px' }}>
                <div style={{ fontSize: 10, color: C.muted, fontWeight: 700, letterSpacing: 1, textTransform: 'uppercase', marginBottom: 4 }}>
                  {/* 실제로 쓴 거래일 수를 같이 적는다 — 기간 버튼이 바꾸지만 기간과 같지는
                      않다(서버가 최근 1년까지만 쓴다). 그래서 기간 이름이 아니라 히스토그램의
                      표본 수(응답 그대로)를 적는다 — 규칙을 여기서 베끼면 서버와 갈린다. */}
                  95% VaR (Historical{(() => {
                    const n = data.var.return_dist.reduce((a, d) => a + d.count, 0)
                    return n > 0 ? ` · 최근 ${n}거래일` : ''
                  })()})
                </div>
                <VarChart dist={data.var.return_dist} var95={data.var.var95} />
                {/* 화면 시장의 말로 — 한국 화면에 영어 경고가 나왔다 (QA 2026-11-30) */}
                {varWarning(data.var.var95, market) && (
                  <div style={{ fontSize: 10, color: C.down, marginTop: 4 }}>
                    {varWarning(data.var.var95, market)}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 스핀 애니메이션 */}
      <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
    </div>
  )
}
