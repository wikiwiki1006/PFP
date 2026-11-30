import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { Maximize2, RotateCcw, SlidersHorizontal, X } from 'lucide-react'
import { getTechnicalChart } from '@/api'
import type { TechnicalChartPoint } from '@/types'
import { COLOR_UP, COLOR_DOWN } from './colors'
import { useTheme } from '@/lib/ThemeContext'
import { isCompactTimingNow, LANDSCAPE_PHONE_QUERY, useCompactTiming, useMediaQuery } from './compactLayout'
import { useTickerNames, displayTicker, tickerName } from '@/lib/useTickerNames'
import { priceUnitOf } from '@/lib/priceAxis'
import { retryUnlessClientError } from '@/lib/queryRetry'
import { stringDetail } from '@/components/serverError'
import TechLwcChart, { type TechOverlays } from './TechLwcChart'
import AsOfBadge from './AsOfBadge'
import { useMarket } from '@/lib/useMarket'
import { addMonths, paddingDates, weekMonday } from './calendarDays'
import {
  autoWeekly, barsSince, DEFAULT_MOBILE_RANGE, MOBILE_RANGES, rangeMonths, type MobileRange,
} from './chartMode'

// 휴대폰 차트 높이 — 화면 높이의 52% (300~560px). 고정 340px 은 412×839 에서 화면의 40% 라
// 캔들이 납작했고, 운영자 지적("차트가 보기 어렵다")의 첫 원인이었다. 회전·주소창 접힘에 따라 다시 잰다.
//
// 가로로 눕힌 휴대폰(키 360~412px)은 52% 하한 300px 이 화면에 다 들어오지 않는다. 서랍 머리줄(약 68px)·
// 기간 줄(48)·한 줄 범례(21)·여백을 뺀 높이를 차트가 쓴다 — 시간축까지 첫 화면에 들어온다 (740×360 에서
// 차트 200px = 화면의 56%). 예전에는 범례가 네 줄이고 점수 카드가 위에 있어 차트가 y=294 에서 시작했고,
// 처음 열었을 때 보이는 캔들이 66~117px 였다 (모바일 최종 점검).
const LANDSCAPE_CHROME = 160
function useViewportChartHeight(enabled: boolean, landscape: boolean): number {
  const calc = () => typeof window === 'undefined' ? 340
    : landscape ? Math.round(Math.max(180, window.innerHeight - LANDSCAPE_CHROME))
    : Math.round(Math.min(560, Math.max(300, window.innerHeight * 0.52)))
  const [h, setH] = useState(calc)
  useEffect(() => {
    if (!enabled) return
    const on = () => setH(calc())
    on()
    window.addEventListener('resize', on)
    return () => window.removeEventListener('resize', on)
  }, [enabled, landscape])
  return h
}

// 휴대폰 분절 단추 (기간 · 봉 단위). 40px 높이, 한 줄을 나눠 쓴다.
function Seg<T extends string>({ items, value, onChange, label }: {
  items: readonly (readonly [T, string])[]; value: T; onChange: (v: T) => void; label: string
}) {
  return (
    <div className="flex flex-nowrap flex-1 min-w-0" role="group" aria-label={label}>
      {items.map(([v, text]) => (
        <button key={v} type="button" onClick={() => onChange(v)} aria-pressed={value === v}
          className={`h-10 flex-1 min-w-0 px-1 text-[13px] whitespace-nowrap border transition-colors first:rounded-l last:rounded-r -ml-px first:ml-0 ${
            value === v
              ? 'relative z-[1] border-[#10b981] text-[#10b981] bg-[#10b981]/10 font-bold'
              : 'border-[#1e2d40] text-[#64748b]'
          }`}>
          {text}
        </button>
      ))}
    </div>
  )
}

// ── debounce hook ─────────────────────────────────────────────────────────────
function useDebounced<T>(value: T, ms = 700): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

// ── weekly aggregation ────────────────────────────────────────────────────────
// 날짜 계산은 달력 날짜로 (calendarDays) — UTC 로 읽고 브라우저 시간대로 요일을 세면 미국
// 시간대에서 월요일이 일요일로 읽혀 주 경계가 하루 밀렸다.
function aggregateWeekly(data: TechnicalChartPoint[]): TechnicalChartPoint[] {
  if (!data.length) return []
  const weeks = new Map<string, TechnicalChartPoint[]>()
  for (const d of data) {
    const k = weekMonday(d.date)
    if (!weeks.has(k)) weeks.set(k, [])
    weeks.get(k)!.push(d)
  }
  return Array.from(weeks.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([wk, pts]) => {
      const real = pts.filter(p => p.price != null)
      const last = real[real.length - 1] ?? pts[pts.length - 1]
      const closes = real.map(p => p.price)
      return {
        date:       wk,
        open:       real[0]?.open  ?? real[0]?.price   ?? null,
        high:       real.length ? Math.max(...real.map(p => p.high ?? p.price)) : null,
        low:        real.length ? Math.min(...real.map(p => p.low  ?? p.price)) : null,
        price:      closes[closes.length - 1] ?? null,
        mid:        last?.mid        ?? null,
        upper:      last?.upper      ?? null,
        lower:      last?.lower      ?? null,
        zscore:     last?.zscore     ?? null,
        ma5:        last?.ma5        ?? null,
        ma30:       last?.ma30       ?? null,
        ma60:       last?.ma60       ?? null,
        ma120:      last?.ma120      ?? null,
        resistance: last?.resistance ?? null,
      } as TechnicalChartPoint
    })
}

// ── right-padding (future dates — completely blank, no lines) ─────────────────
function addPadding(data: TechnicalChartPoint[], n: number, weekly: boolean): TechnicalChartPoint[] {
  if (!data.length || n <= 0) return data
  const last   = data[data.length - 1]
  const result = [...data]
  for (const date of paddingDates(last.date, n, weekly)) {
    result.push({
      date,
      open:       null,
      high:       null,
      low:        null,
      price:      null as any,
      mid:        null,
      upper:      null,
      lower:      null,
      zscore:     null,
      ma5:        null,
      ma30:       null,
      ma60:       null,
      ma120:      null,
      resistance: null,
    })
  }
  return result
}

// ── MA config ─────────────────────────────────────────────────────────────────
const MA_COLORS: Record<string, string> = { ma5: '#f59e0b', ma30: '#a78bfa', ma60: '#34d399', ma120: '#fb923c' }
const MA_LABELS: Record<string, string> = { ma5: '5일', ma30: '30일', ma60: '60일', ma120: '120일' }
const MA_ORDER  = ['ma5', 'ma30', 'ma60', 'ma120'] as const

// ── small numeric input ────────────────────────────────────────────────────────
function NumInput({ label, value, min, max, step, onChange }: {
  label: string; value: number; min: number; max: number; step: number
  onChange: (v: number) => void
}) {
  return (
    <label className="flex items-center gap-1 text-[11px] text-[#64748b] select-none">
      <span className="whitespace-nowrap">{label}</span>
      <input
        type="number" min={min} max={max} step={step} value={value}
        onChange={e => {
          const v = Number(e.target.value)
          if (!isNaN(v) && v >= min && v <= max) onChange(v)
        }}
        className="w-14 bg-[#060b14] border border-[#1e2d40] rounded px-1.5 py-0.5 text-[11px] font-mono text-[#e2e8f0] focus:outline-none focus:border-[#10b981]"
      />
    </label>
  )
}

// ── checkbox label ─────────────────────────────────────────────────────────────
function CB({ label, checked, onChange, color }: {
  label: string; checked: boolean; onChange: () => void; color?: string
}) {
  return (
    <label className="flex items-center gap-1 text-[11px] cursor-pointer select-none">
      <input type="checkbox" checked={checked} onChange={onChange} className="w-3 h-3 accent-[#10b981]" />
      <span style={{ color: color ?? (checked ? '#94a3b8' : '#374151') }}>{label}</span>
    </label>
  )
}

// ── price input with toggle ───────────────────────────────────────────────────
function PriceLine({ label, enabled, price, onToggle, onChange, color }: {
  label: string; enabled: boolean; price: number; onToggle: () => void
  onChange: (v: number) => void; color: string
}) {
  return (
    <div className="flex items-center gap-1.5">
      <CB label={label} checked={enabled} onChange={onToggle} color={enabled ? color : undefined} />
      {enabled && (
        <input
          type="number" step="0.01" min={0} value={price || ''}
          onChange={e => onChange(Number(e.target.value))}
          placeholder="0.00"
          className="w-20 bg-[#060b14] border rounded px-1.5 py-0.5 text-[11px] font-mono text-[#e2e8f0] focus:outline-none"
          style={{ borderColor: color + '66' }}
        />
      )}
    </div>
  )
}

// ── 휴대폰용 컨트롤 ───────────────────────────────────────────────────────────
// 데스크탑의 12px 체크박스·26px 숫자칸은 손가락으로 누르기 어렵다(옆 이평선이 눌린다).
// 휴대폰은 40px 짜리 켜고 끄는 칩, 위에 이름을 단 꽉 찬 숫자칸으로 그린다.
function Chip({ label, checked, onChange, color }: {
  label: string; checked: boolean; onChange: () => void; color: string
}) {
  return (
    <button type="button" onClick={onChange} aria-pressed={checked}
      // 꺼진 상태는 클래스로 — 라이트 테마(light-theme.css)가 클래스 색만 바꾼다. 켜진 색은 지표 색 그대로.
      // 켜짐은 색만으로 가르지 않는다: ✓ · 굵은 글씨 · 진한 테두리. '중앙선'(회색)은 색만으로는
      // 꺼진 칩과 구별되지 않았다 (모바일 검수 timing-new-03).
      className={`h-10 px-3 rounded-full border text-[13px] whitespace-nowrap transition-colors ${checked ? 'font-bold' : 'border-[#1e2d40] text-[#64748b]'}`}
      style={checked ? { color, borderColor: color, background: `${color}26` } : undefined}>
      {checked && <span aria-hidden className="mr-1">✓</span>}{label}
    </button>
  )
}

function NumField({ label, value, min, max, step, onChange }: {
  label: string; value: number; min: number; max: number; step: number
  onChange: (v: number) => void
}) {
  return (
    <label className="block text-[12px] text-[#64748b] select-none">
      <span className="block mb-1 whitespace-nowrap">{label}</span>
      <input
        type="number" inputMode="decimal" min={min} max={max} step={step} value={value}
        onChange={e => {
          const v = Number(e.target.value)
          if (!isNaN(v) && v >= min && v <= max) onChange(v)
        }}
        // 차트 아래 접힌 칸이라 화면 키보드가 가린다 — 포커스되면 가운데로 올린다.
        onFocus={e => e.currentTarget.scrollIntoView({ block: 'center', behavior: 'smooth' })}
        className="w-full h-10 bg-[#060b14] border border-[#1e2d40] rounded px-2 font-mono text-[#e2e8f0] focus:outline-none focus:border-[#10b981]"
      />
    </label>
  )
}

// ─────────────────────────────────────────────────────────────────────────────
// Main component
// ─────────────────────────────────────────────────────────────────────────────
interface BollingerChartProps {
  ticker: string
  height?: number
}

export default function BollingerChart({ ticker, height = 420 }: BollingerChartProps) {

  // 차트 위에 '배경색으로 덧칠'하는 요소들이 있다(아래 밴드 마스킹, 마커 테두리).
  // 이 색이 패널 배경과 어긋나면 그 부분만 다른 색 판으로 보인다 —
  // 라이트 모드에서 검은 영역이 남던 원인이 이것이다.
  // 값은 light-theme.css 가 bg-[#0b0f1a] 에 적용하는 색과 반드시 같아야 한다.
  const { theme } = useTheme()
  const panelBg = theme === 'light' ? '#f6f8fb' : '#0b0f1a'

  // ── BB params (trigger API refetch when debounced) ────────────────────────
  const [bbPeriod,       setBBPeriod]       = useState(20)
  const [bbStd,          setBBStd]          = useState(2.0)
  const [resistLookback, setResistLookback] = useState(55)
  const bbPeriodD  = useDebounced(bbPeriod)
  const bbStdD     = useDebounced(bbStd)
  const resistD    = useDebounced(resistLookback)

  // ── display params ────────────────────────────────────────────────────────
  // 휴대폰은 10봉 — 30봉이면 6개월(~125봉) 화면의 1/5 이 빈 칸이었다. 데스크탑은 그대로 30.
  const [rightPad,    setRightPad]    = useState(() =>
    isCompactTimingNow() ? 10 : 30)
  const [weeklyMode,  setWeeklyMode]  = useState<'auto' | 'weekly' | 'daily'>('auto')

  // ── overlay toggles ───────────────────────────────────────────────────────
  const [showBands,   setShowBands]   = useState(true)
  const [showMid,     setShowMid]     = useState(true)
  const [showResist,  setShowResist]  = useState(true)
  const [activeMAs,   setActiveMAs]   = useState({ ma5: false, ma30: true, ma60: true, ma120: false })
  const [tpEnabled,   setTpEnabled]   = useState(false)
  const [slEnabled,   setSlEnabled]   = useState(false)
  const [tpPrice,     setTpPrice]     = useState(0)
  const [slPrice,     setSlPrice]     = useState(0)

  // ── API call ──────────────────────────────────────────────────────────────
  // 키에 시장 (§2.1) — 요청에는 인터셉터가 지금 시장을 싣는다.
  const market = useMarket()
  const q = useQuery({
    queryKey: ['timing-technical-chart', market, ticker, bbPeriodD, bbStdD, resistD],
    queryFn:  () => getTechnicalChart(ticker, '3y', bbPeriodD, bbStdD, resistD),
    staleTime: 600_000,
    enabled:  !!ticker,
    // 없는 종목(400)을 다시 불러 공급원 한도를 쓰지 않는다 (Q-12).
    retry: retryUnlessClientError,
  })

  const series    = q.data?.series     ?? []
  const keyPoints = q.data?.key_points ?? []

  // 휴대폰은 처음에 기간 칩(기본 6개월)만큼만 보여 준다.
  //
  // 3년치를 폰 폭에 다 맞추면 하루가 1px 도 안 돼 캔들이 뭉개진다. 예전에는 6개월로
  // **잘라** 그려서 손가락으로 밀어도 그 앞이 없었다. 지금은 3년치를 다 넘기고 보이는
  // 범위만 기간 칩으로 정한다 — 밀면 이력이 이어지고, '맞춤' 이 칩의 기간으로 돌린다.
  // 데스크탑은 폭이 넉넉하니 3년 전체를 맞춘다.
  // 휴대폰 = 좁은 화면 또는 가로로 눕힌 휴대폰(compactLayout.ts) — 아이폰 13 을 눕혀도(844×390)
  // 이 컴포넌트가 데스크탑으로 바뀌지 않아 열어 둔 전체 화면 차트가 그대로 남는다.
  const isMobile = useCompactTiming()
  // 가로로 눕힌 휴대폰: 범례를 한 줄로(서랍·전체 화면 둘 다), 전체 화면에서는 지표 칩을 차트 옆 칸으로 (캔들 높이를 먼저).
  const landscape = useMediaQuery(LANDSCAPE_PHONE_QUERY)
  const names = useTickerNames()
  const [mobileRange, setMobileRange] = useState<MobileRange>(DEFAULT_MOBILE_RANGE)
  const [resetN,      setResetN]      = useState(0)
  // 기간 칩을 누르면 늘 그 기간으로 맞춘다 — 이미 켜진 칩을 다시 눌러도 (손가락으로 옮긴 뒤 돌아오기).
  const pickRange = (v: MobileRange) => { setMobileRange(v); setResetN(n => n + 1) }
  const [full,        setFull]        = useState(false)    // 휴대폰 전체 화면 차트
  const [fullChips,   setFullChips]   = useState(false)    // 전체 화면의 지표 칩 펼침
  const mobileChartH = useViewportChartHeight(isMobile, landscape)
  const visible = series
  const lastDate = series.length ? series[series.length - 1].date : null
  const rangeFrom = isMobile && lastDate ? addMonths(lastDate, -rangeMonths(mobileRange)) : null

  // 전체 화면은 Esc 로도 닫는다 (블루투스 키보드·데스크탑 창을 좁힌 경우).
  useEffect(() => {
    if (!full) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setFull(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [full])

  // ── weekly / daily mode ───────────────────────────────────────────────────
  const isWeekly = useMemo(() => {
    if (weeklyMode === 'weekly') return true
    if (weeklyMode === 'daily')  return false
    // auto: 데스크탑은 180일 넘으면 주봉, 휴대폰은 보이는 기간으로 — 3·6개월 일봉, 1·3년 주봉 (chartMode.ts)
    const real = visible.filter(p => p.price != null)
    if (real.length < 2) return false
    if (isMobile && rangeFrom) return autoWeekly(rangeFrom, real[real.length - 1].date, true)
    return autoWeekly(real[0].date, real[real.length - 1].date, false)
  }, [visible, weeklyMode, isMobile, rangeFrom])

  // ── final display data (aggregate + right pad) ────────────────────────────
  const displayData = useMemo((): TechnicalChartPoint[] => {
    const real = visible.filter(p => p.price != null)
    if (isWeekly) {
      const weekly = aggregateWeekly(real)
      return addPadding(weekly, Math.max(1, Math.ceil(rightPad / 5)), true)
    }
    return addPadding(real, rightPad, false)
  }, [visible, isWeekly, rightPad])

  // ── lightweight-charts 입력 ───────────────────────────────────────────────
  // 빈 미래 날짜 행(addPadding)은 넘기지 않는다 — 여백은 rightOffset(봉 수)로 준다.
  const chartData = useMemo(() => displayData.filter(p => p.price != null), [displayData])
  const rightOffset = isWeekly ? Math.max(1, Math.ceil(rightPad / 5)) : rightPad
  // 휴대폰: 처음(그리고 '맞춤' 때) 보일 봉 수. 주봉의 날짜는 그 주 월요일이라 시작일이 든 주부터 센다.
  const initialBars = useMemo(() => {
    if (!rangeFrom) return null
    return barsSince(chartData.map(p => p.date), isWeekly ? weekMonday(rangeFrom) : rangeFrom) || null
  }, [chartData, rangeFrom, isWeekly])
  const lwcOverlays = useMemo<TechOverlays>(() => ({
    bands: showBands, mid: showMid, resist: showResist, mas: activeMAs,
  }), [showBands, showMid, showResist, activeMAs])
  const lwcColors = useMemo(() => ({
    bg: panelBg, text: '#64748b', grid: theme === 'light' ? '#e3e9f2' : '#1e2d40',
    border: theme === 'light' ? '#dfe5ee' : '#1e2d40', up: COLOR_UP, down: COLOR_DOWN,
  }), [panelBg, theme])

  // ── key points within visible range ──────────────────────────────────────
  const visibleKPs = useMemo(() => {
    if (!visible.length) return keyPoints
    // 휴대폰은 기간 칩의 시작일부터 센다 (아래 범례의 '저항돌파 n' 이 보이는 기간과 맞게)
    const [a, b] = [rangeFrom ?? visible[0].date, visible[visible.length - 1].date]
    return keyPoints.filter(k => k.date >= a && k.date <= b)
  }, [keyPoints, visible, rangeFrom])

  // ── MA cross detection (displayData 기준 — 차트 날짜와 정확히 일치) ────────
  const maCrosses = useMemo(() => {
    const active = MA_ORDER.filter(k => activeMAs[k])
    if (active.length < 2) return []
    // displayData에서 실제 캔들(price != null)만 사용해 날짜 불일치(off-by-one) 방지
    const chartBars = displayData.filter(p => p.price != null)
    if (chartBars.length < 2) return []
    const crosses: { date: string; price: number; type: 'golden' | 'dead' }[] = []
    for (let i = 0; i < active.length - 1; i++) {
      for (let j = i + 1; j < active.length; j++) {
        const [fast, slow] = [active[i], active[j]]
        for (let k = 1; k < chartBars.length; k++) {
          const c = chartBars[k]
          const p = chartBars[k - 1]
          const pf = p[fast] as number | null
          const ps = p[slow] as number | null
          const cf = c[fast] as number | null
          const cs = c[slow] as number | null
          if (!pf || !ps || !cf || !cs) continue
          if (pf <= ps && cf > cs) crosses.push({ date: c.date, price: c.price, type: 'golden' })
          else if (pf >= ps && cf < cs) crosses.push({ date: c.date, price: c.price, type: 'dead' })
        }
      }
    }
    return crosses
  }, [displayData, activeMAs])

  // ── handlers ─────────────────────────────────────────────────────────────
  function toggleMA(k: string) { setActiveMAs(p => ({ ...p, [k]: !p[k as keyof typeof p] })) }

  const zColor = !q.data ? '#64748b' : q.data.current_z <= -1 ? COLOR_UP : q.data.current_z >= 1 ? COLOR_DOWN : '#94a3b8'
  const resistBreaks = visibleKPs.filter(k => k.type === 'RESISTANCE_BREAK').length

  // 로딩·오류·차트·아래 범례 — 데스크탑과 휴대폰이 같이 쓴다 (컨트롤 배치만 다르다).
  const chartH = isMobile ? mobileChartH : height
  // 아래 범례의 크로스 개수는 보이는 기간으로 센다 (휴대폰은 기간 칩 시작일부터).
  const shownCrosses = rangeFrom ? maCrosses.filter(c => c.date >= rangeFrom) : maCrosses
  const renderChart = (fill: boolean) => (
    <TechLwcChart
      data={chartData}
      unit={priceUnitOf(ticker)}
      height={chartH}
      rightOffset={rightOffset}
      overlays={lwcOverlays}
      maColors={MA_COLORS}
      maLabels={MA_LABELS}
      crosses={maCrosses}
      tp={tpEnabled && tpPrice > 0 ? tpPrice : null}
      sl={slEnabled && slPrice > 0 ? slPrice : null}
      colors={lwcColors}
      compact={isMobile}
      initialBars={initialBars}
      resetSignal={resetN}
      fill={fill}
      legendOneLine={landscape}
    />
  )
  const chartBody = (
    <>
      {/* ── loading / error ─────────────────────────────────────────────── */}
      {q.isLoading && (
        <div className="flex items-center justify-center" style={{ height: chartH }}>
          <span className="text-sm text-[#64748b]">{displayTicker(ticker, names)} 데이터 로딩 중…</span>
        </div>
      )}
      {q.isError && (
        <div className="flex items-center justify-center" style={{ height: chartH }}>
          {/* 서버가 이유를 말하면 그 문장을 쓴다 — 지어낸 일반 문구로 바꾸지 않는다 (Q-12). */}
          <span className="text-sm text-[#ef4444]">{stringDetail(q.error) ?? `${displayTicker(ticker, names)} 데이터를 찾을 수 없습니다.`}</span>
        </div>
      )}

      {/* ── chart ───────────────────────────────────────────────────────── */}
      {/* 그리기는 lightweight-charts (TechLwcChart.tsx). 2026-10 에 recharts 에서 바꿨다 —
          확대·이동은 차트가 스스로 하므로 예전 모바일 가로 스크롤 래퍼는 없다.
          휴대폰 전체 화면 중에는 아래 전체 화면 칸에만 그린다 (한 차트를 두 번 만들지 않게). */}
      {q.data && chartData.length > 0 && !(isMobile && full) && renderChart(false)}
      {q.data && chartData.length > 0 && isMobile && full && (
        <div className="flex items-center justify-center text-[13px] text-[#64748b]" style={{ height: 80 }}>
          전체 화면으로 보는 중
        </div>
      )}

      {/* ── bottom legend ───────────────────────────────────────────────── */}
      {q.data && (
        <div className="flex flex-wrap items-center gap-3 justify-center mt-1.5 text-[10px] text-[#374151]">
          {shownCrosses.filter(c => c.type === 'golden').length > 0 && (
            <span style={{ color: '#fbbf24' }}>● 골든크로스 {shownCrosses.filter(c => c.type === 'golden').length}</span>
          )}
          {shownCrosses.filter(c => c.type === 'dead').length > 0 && (
            <span style={{ color: '#a855f7' }}>● 데드크로스 {shownCrosses.filter(c => c.type === 'dead').length}</span>
          )}
          {resistBreaks > 0 && (
            <span style={{ color: '#3b82f6' }}>● 저항돌파 {resistBreaks}</span>
          )}
        </div>
      )}
    </>
  )

  // ── 휴대폰: 차트가 먼저, 크게 ─────────────────────────────────────────
  // 데스크탑 컨트롤 세 줄을 그대로 쌓으면 서랍 첫 화면이 입력칸·체크박스로 차고 캔들은
  // 600px 아래에 있었다 (모바일 검수 timing-02). 운영자 지적(2026-11-30): "휴대폰에서 매매신호
  // 차트가 보기 어렵고 조작하기 어렵다". 그래서
  //   · 차트 위 한 줄: 기간 칩(3개월·6개월·1년·3년) · 되돌리기(↺, 확대·이동을 처음으로) · 전체 화면
  //   · 차트: 화면 높이의 52%(아이폰 13 에서 첫 화면에 다 들어온다), 값은 손가락 밑 툴팁이 아니라 차트 위 고정 칸에 (톡 치면 그 봉)
  //   · 차트 아래: 봉 단위 · 기준일 · 지표 켜고 끄기 칩, 그 아래 접힌 '차트 설정'(BB·저항선·여백·TP/SL)
  //   · 전체 화면: 화면을 꽉 채운 차트, 닫기(✕)·Esc 로 돌아온다
  // 한 손가락 가로 끌기 = 차트 이동, 세로 끌기 = 서랍 스크롤, 두 손가락 = 확대 (TechLwcChart).
  if (isMobile) {
    const MODES = [['daily', '일봉'], ['auto', `자동·${isWeekly ? '주' : '일'}`], ['weekly', '주봉']] as const
    const RANGES = MOBILE_RANGES.map(([k, label]) => [k, label] as const)
    const resetBtn = (
      <button type="button" onClick={() => setResetN(n => n + 1)} aria-label="확대·이동 되돌리기"
        className="h-10 shrink-0 px-2.5 flex flex-nowrap items-center gap-1 rounded border border-[#1e2d40] text-[13px] text-[#94a3b8] active:text-[#e2e8f0]">
        <RotateCcw className="w-4 h-4" aria-hidden /><span>맞춤</span>
      </button>
    )
    const chips = (
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="지표 표시">
        <Chip label="볼린저밴드" checked={showBands}  onChange={() => setShowBands(v => !v)}  color="#3b82f6" />
        <Chip label="중앙선"     checked={showMid}    onChange={() => setShowMid(v => !v)}    color="#94a3b8" />
        <Chip label="저항선"     checked={showResist} onChange={() => setShowResist(v => !v)} color="#ef4444" />
        {MA_ORDER.map(k => (
          <Chip key={k} label={`MA${MA_LABELS[k].replace('일', '')}`}
            checked={activeMAs[k as keyof typeof activeMAs]}
            onChange={() => toggleMA(k)} color={MA_COLORS[k]} />
        ))}
      </div>
    )
    return (
      <div>
        {/* 차트 위에는 한 줄만: 기간 · 되돌리기 · 전체 화면. 봉 단위·기준일·지표는 차트 아래 —
            위에 쌓으면 아이폰 13(664px)에서 차트 아래쪽이 첫 화면 밖으로 밀렸다. */}
        <div className="flex flex-nowrap items-center gap-2 mb-2">
          <Seg label="기간" items={RANGES} value={mobileRange} onChange={pickRange} />
          <button type="button" onClick={() => setResetN(n => n + 1)} aria-label="확대·이동 되돌리기" title="처음 보기로 되돌리기"
            className="w-11 h-10 shrink-0 flex items-center justify-center rounded border border-[#1e2d40] text-[#94a3b8] active:text-[#e2e8f0]">
            <RotateCcw className="w-4 h-4" />
          </button>
          <button type="button" onClick={() => { setFull(true); setFullChips(false) }} aria-label="차트 전체 화면" title="전체 화면"
            disabled={!q.data || chartData.length === 0}
            className="w-11 h-10 shrink-0 flex items-center justify-center rounded border border-[#10b981]/40 text-[#10b981] bg-[#10b981]/10 disabled:opacity-40">
            <Maximize2 className="w-4 h-4" />
          </button>
        </div>

        {chartBody}

        <div className="mt-2 space-y-2">
          <Seg label="봉 단위" items={MODES} value={weeklyMode} onChange={setWeeklyMode} />
          {/* 기준일·Z 는 따로 한 줄 — 봉 단위 줄에 같이 두면 360px 에서 '자동·일' 이 옆 '주봉' 을 덮었다. */}
          <div className="flex flex-nowrap items-center justify-end gap-2 text-[12px] leading-tight">
            <AsOfBadge data={q.data} />
            {q.isFetching
              ? <span className="text-[#10b981]">계산 중…</span>
              : q.data && <span className="font-mono font-bold" style={{ color: zColor }}>Z {q.data.current_z.toFixed(2)}</span>}
          </div>
          {chips}
        </div>

        {full && q.data && chartData.length > 0 && createPortal(
          // 전체 화면. 직계 자식은 section — 전역 mobile.css 의 `[role=dialog] > div` 규칙을 피한다.
          <div role="dialog" aria-modal="true" aria-label={`${displayTicker(ticker, names)} 차트 전체 화면`}
            className="fixed inset-0 z-[90] bg-[#0b0f1a] h-[100dvh] overscroll-contain">
            <section className="h-full flex flex-col px-2 pt-[max(0.25rem,env(safe-area-inset-top))] pb-[max(0.25rem,env(safe-area-inset-bottom))]">
              <div className="flex-shrink-0 flex flex-wrap items-center gap-x-2 gap-y-1.5 py-1">
                <div className={`order-1 flex-1 min-w-[6rem] truncate text-base font-bold text-[#e2e8f0]${tickerName(ticker, names) ? '' : ' font-mono'}`}>
                  {displayTicker(ticker, names)}
                </div>
                <div className="order-2 sm:order-3 flex flex-nowrap items-center gap-1.5">
                  {resetBtn}
                  <button type="button" onClick={() => setFullChips(v => !v)} aria-pressed={fullChips} aria-label="지표·봉 단위 펼치기"
                    className={`h-10 shrink-0 px-2.5 flex flex-nowrap items-center gap-1 rounded border text-[13px] ${fullChips ? 'border-[#10b981] text-[#10b981] bg-[#10b981]/10' : 'border-[#1e2d40] text-[#94a3b8]'}`}>
                    <SlidersHorizontal className="w-4 h-4" aria-hidden /><span>지표</span>
                  </button>
                  <button type="button" onClick={() => setFull(false)} aria-label="전체 화면 닫기"
                    className="w-11 h-11 shrink-0 flex items-center justify-center rounded text-[#e2e8f0] bg-[#1e2d40]/60">
                    <X className="w-5 h-5" />
                  </button>
                </div>
                {/* 기간만 머리에 둔다 — 봉 단위까지 한 줄에 넣으면 360px 에서 단추 글자가 서로 겹쳤다.
                    봉 단위와 지표 칩은 '지표' 를 눌러 펼친다 (차트 높이를 먼저). */}
                <div className="order-3 sm:order-2 basis-full sm:basis-auto sm:flex-1 flex flex-nowrap min-w-0">
                  <Seg label="기간" items={RANGES} value={mobileRange} onChange={pickRange} />
                </div>
              </div>
              {fullChips && !landscape && (
                <div className="flex-shrink-0 pb-1.5 space-y-1.5">
                  <div className="flex flex-nowrap"><Seg label="봉 단위" items={MODES} value={weeklyMode} onChange={setWeeklyMode} /></div>
                  {chips}
                </div>
              )}
              {/* 가로 화면은 키가 360~390px 라 칩 네 줄을 차트 위에 쌓으면 캔들 칸이 75px 남짓이었다
                  (모바일 검증 trading-signals r2). 칩은 차트 오른쪽 칸(따로 스크롤)에 두고 차트는 키를 다 쓴다.
                  칸은 '지표' 단추나 칸의 ✕ 로 닫는다. */}
              <div className="flex-1 min-h-0 flex flex-row gap-2">
                <div className="relative flex-1 min-w-0 min-h-0">
                  <div className="absolute inset-0">{renderChart(true)}</div>
                </div>
                {fullChips && landscape && (
                  <aside aria-label="지표·봉 단위" className="w-[13.5rem] max-w-[42%] flex-shrink-0 min-h-0 overflow-y-auto overscroll-contain border-l border-[#1e2d40] pl-2 pb-1 space-y-1.5">
                    <div className="flex flex-nowrap items-center justify-between">
                      <span className="text-[13px] font-bold text-[#94a3b8]">지표</span>
                      <button type="button" onClick={() => setFullChips(false)} aria-label="지표 칸 닫기"
                        className="w-10 h-10 shrink-0 flex items-center justify-center rounded text-[#94a3b8] active:text-[#e2e8f0]">
                        <X className="w-4 h-4" />
                      </button>
                    </div>
                    <div className="flex flex-nowrap"><Seg label="봉 단위" items={MODES} value={weeklyMode} onChange={setWeeklyMode} /></div>
                    {chips}
                  </aside>
                )}
              </div>
            </section>
          </div>,
          document.body,
        )}

        <details className="mt-3 border-t border-[#1e2d40] group">
          <summary className="h-11 flex items-center justify-between cursor-pointer select-none text-[13px] text-[#94a3b8] list-none [&::-webkit-details-marker]:hidden">
            <span>차트 설정 <span className="text-[12px] text-[#64748b]">BB · 저항선 · 여백 · 익절/손절</span></span>
            <span className="text-[#64748b] transition-transform group-open:rotate-180" aria-hidden>▾</span>
          </summary>
          <div className="pb-2 space-y-3">
            <div className="grid grid-cols-2 gap-2">
              <NumField label="BB 기간"     value={bbPeriod}       min={5}   max={100} step={1}   onChange={setBBPeriod} />
              <NumField label="σ 배수"      value={bbStd}          min={0.5} max={5}   step={0.1} onChange={setBBStd} />
              <NumField label="저항선 기간" value={resistLookback} min={10}  max={200} step={5}   onChange={setResistLookback} />
              <NumField label="우측 여백"   value={rightPad}       min={0}   max={90}  step={5}   onChange={setRightPad} />
            </div>
            {([
              ['익절선 TP', tpEnabled, tpPrice, () => setTpEnabled(v => !v), setTpPrice, COLOR_UP],
              ['손절선 SL', slEnabled, slPrice, () => setSlEnabled(v => !v), setSlPrice, COLOR_DOWN],
            ] as const).map(([label, on, price, toggle, set, color]) => (
              <div key={label} className="flex flex-nowrap items-center gap-2">
                <Chip label={label} checked={on} onChange={toggle} color={color} />
                {on && (
                  <input
                    type="number" inputMode="decimal" step="0.01" min={0} value={price || ''}
                    onChange={e => set(Number(e.target.value))}
                    onFocus={e => e.currentTarget.scrollIntoView({ block: 'center', behavior: 'smooth' })}
                    placeholder="가격" aria-label={`${label} 가격`}
                    className="flex-1 min-w-0 h-10 bg-[#060b14] border rounded px-2 font-mono text-[#e2e8f0] focus:outline-none"
                    style={{ borderColor: color + '66' }}
                  />
                )}
              </div>
            ))}
          </div>
        </details>
      </div>
    )
  }

  return (
    <div>
      {/* ── controls ───────────────────────────────────────────────────── */}
      <div className="px-1 pb-2 space-y-2 border-b border-[#1e2d40] mb-3 text-[11px]">

        {/* Row 1 — BB params */}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
          <NumInput label="BB 기간"    value={bbPeriod}       min={5}  max={100} step={1}   onChange={setBBPeriod} />
          <NumInput label="σ 배수"     value={bbStd}          min={0.5} max={5}  step={0.1} onChange={setBBStd} />
          <NumInput label="저항선 기간" value={resistLookback} min={10} max={200} step={5}   onChange={setResistLookback} />
          <NumInput label="우측 여백"  value={rightPad}       min={0}  max={90}  step={5}   onChange={setRightPad} />
          <div className="flex items-center gap-0">
            {(['daily', 'auto', 'weekly'] as const).map(m => (
              <button key={m} onClick={() => setWeeklyMode(m)}
                className={`px-1.5 py-0.5 text-[10px] border transition-colors first:rounded-l last:rounded-r ${
                  weeklyMode === m
                    ? 'border-[#10b981] text-[#10b981] bg-[#10b981]/10'
                    : 'border-[#1e2d40] text-[#374151] hover:text-[#64748b] hover:border-[#374151]'
                }`}>
                {m === 'daily' ? '일봉' : m === 'weekly' ? '주봉' : '자동'}
              </button>
            ))}
          </div>
          {weeklyMode === 'auto' && (
            <span className="text-[10px] text-[#374151]">({isWeekly ? '주봉' : '일봉'})</span>
          )}
          {q.isFetching && <span className="text-[10px] text-[#10b981]">계산 중…</span>}
          {/* 차트가 며칠 종가까지인가 — 막 끝난 세션의 일봉이 아직 없으면 주황 (R-5). */}
          <span className="ml-auto flex items-center gap-2">
            <AsOfBadge data={q.data} />
            <span className="font-mono font-bold" style={{ color: zColor }}>
              {q.data && `Z ${q.data.current_z.toFixed(2)}`}
            </span>
          </span>
        </div>

        {/* Row 2 — overlays */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <CB label="볼린저밴드" checked={showBands}  onChange={() => setShowBands(v => !v)}  color={showBands  ? '#3b82f6' : undefined} />
          <CB label="중앙선"     checked={showMid}    onChange={() => setShowMid(v => !v)}    color={showMid    ? '#64748b' : undefined} />
          <CB label="저항선"     checked={showResist} onChange={() => setShowResist(v => !v)} color={showResist ? '#ef4444' : undefined} />
          <span className="text-[#1e2d40]">|</span>
          <span className="text-[10px] text-[#374151] font-bold">MA</span>
          {MA_ORDER.map(k => (
            <CB key={k} label={MA_LABELS[k]}
              checked={activeMAs[k as keyof typeof activeMAs]}
              onChange={() => toggleMA(k)}
              color={activeMAs[k as keyof typeof activeMAs] ? MA_COLORS[k] : undefined} />
          ))}
        </div>

        {/* Row 3 — TP / SL */}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
          <PriceLine label="익절선 TP" enabled={tpEnabled} price={tpPrice}
            onToggle={() => setTpEnabled(v => !v)} onChange={setTpPrice} color={COLOR_UP} />
          <PriceLine label="손절선 SL" enabled={slEnabled} price={slPrice}
            onToggle={() => setSlEnabled(v => !v)} onChange={setSlPrice} color={COLOR_DOWN} />
        </div>
      </div>

      {chartBody}
    </div>
  )
}
