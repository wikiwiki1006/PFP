/**
 * components/portfolio/PeriodReturnsChart.tsx
 * ───────────────────────────────────────────
 * 포트폴리오 화면의 '기간별 수익' 막대 그래프 — recharts (이 화면의 섹터 도넛과 같은 라이브러리).
 * (포트폴리오 v2, 운영자 결정 2026-12-03.)
 *
 *   · 기간 하나 = 막대 묶음 하나: 내 보유 종목 수익률(초록/빨강) + 같은 기간 벤치마크 둘(무채색).
 *     벤치마크 이름·심볼은 응답에서 읽는다 (미국 S&P 500·NASDAQ / 한국 코스피·코스닥 — 지어내지 않는다).
 *   · 값이 없는 칸은 막대 없이 '—' (0 은 보합이라는 단정이다 — §2.3).
 *   · 진행 중인 기간(partial)은 옅게 + 축 글자 아래 '이번 주·이번 달·이번 분기·이번 반기' (currentPeriodLabel).
 *   · 묶음이 많으면 최근 N개(데스크탑 12 · 휴대폰 6)만 보이고 '이전'·'다음' 으로 넘긴다 —
 *     가로 스크롤로 두면 세로축이 같이 밀려 값을 읽을 기준이 사라진다.
 *   · 마우스를 올리면 그 기간의 세 값(툴팁) + 그 기간 **종목별** 수익률(그 종목만 떼어 잰 시간가중)·기여도·
 *     '일부 기간'(기간 중에 사거나 다 판 종목) — `periodTickerLines`, 길면 상위 N 줄 + '외 k종목' (2026-12-04).
 *     휴대폰은 막대 묶음을 톡 치면 **차트 아래 칸**(`ChartDetailPanel`)에 같은 내용 — 종목은 전부. 같은 막대를 다시
 *     톡 치거나 × 로 닫는다. 톡 하기 전에는 칸이 없다 (2026-12-04 — 예전에는 차트 위에 늘 떠 있는 고정 칸이었다).
 *     손가락 밑 툴팁은 손에 가리고, 터치 뒤 따라오는 mouseleave 에 바로 닫혔다 (실측, 크롬 터치 에뮬레이션).
 *   · 처음 보일 때 한 번 막대가 0 에서 자란다 (도넛과 같은 규칙 — 움직임 줄이기면 처음부터 다 그린다).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  BarChart, Bar, Cell, LabelList, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine, ReferenceArea, ResponsiveContainer,
} from 'recharts'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { cn } from '@/lib/utils'
import { motionEnabled, whenVisible } from '@/lib/revealObserver'
import {
  periodBarRows, periodPage, barScale, periodRangeText, periodTooltipLines,
  toneOf, toneColor, benchBarColors, periodTickerLines, TIP_PERIOD_TICKERS_LIMIT, currentPeriodLabel, type PeriodBarRow,
} from '@/lib/portfolioCharts'
import type { Market } from '@/lib/market'
import type { PeriodReturns } from '@/types'
import ChartDetailPanel from './ChartDetailPanel'

type Props = {
  data: PeriodReturns
  /** 포트폴리오 시장 — 종목 이름 규칙 (한국은 이름, 미국은 티커). */
  market: Market
  /** 티커 → 화면 이름 */
  nameOf: (ticker: string) => string
  theme: 'light' | 'dark'
  compact?: boolean
  height?: number
}

/** 데스크탑 툴팁 글자색. 라이트 테마는 light-theme-manual.css 가 recharts 툴팁 래퍼 바탕을 흰색으로 강제하므로
 *  어두운 바탕용 옅은 글자를 그대로 두면 거의 안 보였다 (2026-12-04 — 소개 페이지 캡처에서 발견). */
function tipPalette(theme: 'light' | 'dark') {
  return theme === 'light'
    ? { fg: '#0f172a', mid: '#334155', sub: '#64748b', line: '#dfe5ee', bg: '#ffffff', border: '#dfe5ee' }
    : { fg: '#e2e8f0', mid: '#cbd5e1', sub: '#94a3b8', line: '#1e2d40', bg: '#0b1220', border: '#1e2d40' }
}

/** 그 기간 종목별 줄 — 툴팁(데스크탑, 테마별 팔레트 tipPalette 로 색을 직접)과 아래 칸(휴대폰, 페이지 바탕 → 테마가
 *  바꾸는 클래스 색)이 같이 쓴다. */
function TickerRows({ row, market, nameOf, limit, theme, panel = false }: {
  row: PeriodBarRow; market: Market; nameOf: (t: string) => string; limit?: number; theme: 'light' | 'dark'
  panel?: boolean
}) {
  const { lines, more } = periodTickerLines(row.tickers, market, nameOf, limit)
  if (!lines.length) return null
  const tone = (t: Parameters<typeof toneColor>[0]) => toneColor(t, theme)
  const P = tipPalette(theme)
  const fg = panel ? 'text-[#e2e8f0]' : '', sub = panel ? 'text-[#94a3b8]' : ''
  const fgS = panel ? {} : { color: P.fg }, subS = panel ? {} : { color: P.sub }
  return (
    <div data-testid="period-tickers" className={panel ? 'border-t border-[#1e2d40]' : ''}
      style={{ marginTop: 6, paddingTop: 6, ...(panel ? {} : { borderTop: `1px solid ${P.line}` }) }}>
      <div className={sub} style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 12, marginBottom: 3, ...subS }}>
        <span>종목별</span><span>수익률 · 기여</span>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) auto auto', columnGap: 8, rowGap: 3, alignItems: 'baseline' }}>
        {lines.map(l => [
          <span key={`${l.ticker}-n`} className={fg} style={{ fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', ...fgS }}>
            {l.name}
            {l.partial && <span title="기간 중에 사거나 모두 판 종목이에요" style={{ marginLeft: 4, fontSize: 11, color: theme === 'light' ? '#b45309' : '#f59e0b' }}>일부 기간</span>}
          </span>,
          <span key={`${l.ticker}-p`} style={{ fontFamily: 'monospace', fontSize: 13, fontWeight: 700, textAlign: 'right', color: tone(l.tone) }}>{l.text}</span>,
          <span key={`${l.ticker}-c`} className={sub} style={{ fontFamily: 'monospace', fontSize: 12, textAlign: 'right', ...subS }}>{l.contrib ?? '—'}</span>,
        ])}
      </div>
      {more > 0 && <div className={sub} style={{ fontSize: 10, marginTop: 2, ...subS }}>외 {more}종목</div>}
    </div>
  )
}

export default function PeriodReturnsChart({ data, market, nameOf, theme, compact = false, height = 260 }: Props) {
  const rows = useMemo(() => periodBarRows(data), [data])
  const pageSize = compact ? 6 : 12
  // 0 = 최근 쪽. 간격·시장이 바뀌면 부모가 key 로 새로 만들어 0 부터 (같은 간격의 재조회는 쪽을 지킨다).
  const [page, setPage] = useState(0)
  // 휴대폰: 톡 친 막대 묶음 (보이는 쪽 안의 순번). null = 아래 칸 닫힘.
  const [tapIdx, setTapIdx] = useState<number | null>(null)
  const turn = (d: number) => { setPage(p => Math.max(0, p + d)); setTapIdx(null) }
  const win = periodPage(rows.length, pageSize, page)
  const shown = rows.slice(win.from, win.to)
  const { domain, ticks } = barScale(shown)
  const bench = data.benchmarks.slice(0, 2)
  const bc = benchBarColors(theme)
  const light = theme === 'light'
  const axis = light ? '#64748b' : '#64748b'
  const grid = light ? '#e3e9f2' : '#111827'

  // 처음 보일 때 한 번만 자란다. 그 뒤(간격·쪽 넘김)에는 바로 그린다 — 넘길 때마다 다시 자라면 산만하다.
  const boxRef = useRef<HTMLDivElement>(null)
  const [grow, setGrow] = useState<'wait' | 'run' | 'done'>(() => (motionEnabled() ? 'wait' : 'done'))
  useEffect(() => {
    if (grow !== 'wait' || !boxRef.current) return
    return whenVisible(boxRef.current, () => setGrow('run'))
  }, [grow])
  useEffect(() => {
    if (grow !== 'run') return
    const t = window.setTimeout(() => setGrow('done'), 900)
    return () => window.clearTimeout(t)
  }, [grow])

  const firstLabel = shown[0]?.label, lastLabel = shown[shown.length - 1]?.label
  const picked = compact && tapIdx != null ? shown[tapIdx] : undefined

  // 축 글자 — 기간 이름, 진행 중이면 그 아래 한 줄.
  const Tick = ({ x, y, payload }: { x?: number; y?: number; payload?: { value: string } }) => {
    const r = shown.find(s => s.key === payload?.value)
    if (!r || x == null || y == null) return <g />
    return (
      <g transform={`translate(${x},${y})`}>
        <text dy={12} textAnchor="middle" fill={axis} fontSize={compact ? 10 : 11}>{r.label}</text>
        {r.partial && <text dy={25} textAnchor="middle" fill={light ? '#b45309' : '#f59e0b'} fontSize={10}>{currentPeriodLabel(data.interval)}</text>}
      </g>
    )
  }

  // 값이 없는 칸 — 막대 자리(0 선)에 '—'.
  const naLabel = (props: { x?: number | string; y?: number | string; width?: number | string; value?: unknown }) => {
    const { x, y, width, value } = props
    if (value != null) return null
    const cx = Number(x) + Number(width) / 2
    return <text x={cx} y={Number(y) - 4} textAnchor="middle" fill={axis} fontSize={10}>—</text>
  }

  const renderTip = ({ active, payload }: { active?: boolean; payload?: { payload?: PeriodBarRow }[] }) => {
    const r = active ? payload?.[0]?.payload : undefined
    if (!r) return null
    const P = tipPalette(theme)
    const dot = { mine: toneColor(toneOf(r.mine), theme), b0: benchBarColors(theme).b0, b1: benchBarColors(theme).b1 }
    return (
      <div style={{ background: P.bg, border: `1px solid ${P.border}`, borderRadius: 4, padding: '10px 12px', fontSize: 13, minWidth: 220, maxWidth: 320 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, marginBottom: 2 }}>
          <span style={{ color: P.fg, fontWeight: 700, fontSize: 14 }}>{r.label}</span>
          {r.partial && <span style={{ color: theme === 'light' ? '#b45309' : '#f59e0b', fontSize: 12 }}>{currentPeriodLabel(data.interval)}</span>}
        </div>
        <div style={{ color: P.sub, fontSize: 12, marginBottom: 6 }}>{periodRangeText(r)}</div>
        {periodTooltipLines(r, bench).map(l => (
          <div key={l.key} style={{ display: 'flex', justifyContent: 'space-between', gap: 12, marginTop: 2 }}>
            <span style={{ color: P.mid, fontSize: 13 }}>
              <span style={{ color: dot[l.key], marginRight: 4 }}>■</span>{l.name}
            </span>
            <span style={{ fontFamily: 'monospace', fontSize: 13, fontWeight: 700, color: toneColor(l.tone, theme) }}>{l.text}</span>
          </div>
        ))}
        <TickerRows row={r} market={market} nameOf={nameOf} limit={TIP_PERIOD_TICKERS_LIMIT.desktop} theme={theme} />
      </div>
    )
  }

  const animate = grow === 'run'
  return (
    <div ref={boxRef} data-testid="period-returns-chart">
      {/* 범례 — 내 막대는 부호에 따라 초록·빨강이라 표본도 둘을 반씩 */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-1 pb-2 text-[12px] text-[#94a3b8]">
        <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
          <span aria-hidden className="inline-flex h-2.5 w-2.5 overflow-hidden">
            <span className="h-full w-1/2" style={{ background: toneColor('up', theme) }} />
            <span className="h-full w-1/2" style={{ background: toneColor('down', theme) }} />
          </span>
          <span className="text-[#e2e8f0] font-semibold">내 보유 종목</span>
        </span>
        <span className="text-[#64748b]">벤치마크</span>
        {bench.map((b, i) => (
          <span key={b.symbol} className="inline-flex items-center gap-1.5 whitespace-nowrap">
            <span aria-hidden className="inline-block h-2.5 w-2.5" style={{ background: i === 0 ? bc.b0 : bc.b1 }} />
            {b.label}
          </span>
        ))}
      </div>
      <div style={{ width: '100%', height }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={shown} margin={{ top: 14, right: 8, left: 0, bottom: 4 }}
            onClick={(st: { activeTooltipIndex?: number } | null) => {
              // 같은 막대를 다시 톡 치면 닫는다.
              const i = st?.activeTooltipIndex
              if (compact && i != null) setTapIdx(prev => (prev === i ? null : i))
            }}
            barCategoryGap={compact ? '18%' : '24%'} barGap={2}>
            <CartesianGrid strokeDasharray="1 6" stroke={grid} vertical={false} />
            <XAxis dataKey="key" tick={Tick} tickLine={false} axisLine={false} interval={0} height={34} />
            <YAxis domain={domain} ticks={ticks} interval={0} tick={{ fill: axis, fontSize: compact ? 10 : 11 }} tickLine={false} axisLine={false}
              width={compact ? 40 : 48}
              tickFormatter={(v: number) => `${Number.isInteger(v) ? v : +v.toFixed(2)}%`} />
            <ReferenceLine y={0} stroke={light ? '#94a3b8' : '#334155'} />
            {!compact && (
              <Tooltip content={renderTip} cursor={{ fill: light ? 'rgba(100,116,139,0.10)' : 'rgba(148,163,184,0.08)' }}
                position={{ y: 0 }} allowEscapeViewBox={{ x: false, y: true }} isAnimationActive={false} />
            )}
            {picked && (
              <ReferenceArea x1={picked.key} x2={picked.key} ifOverflow="visible"
                fill={light ? 'rgba(100,116,139,0.10)' : 'rgba(148,163,184,0.08)'} />
            )}
            <Bar dataKey="mine" name="내 보유 종목" isAnimationActive={animate} animationDuration={750}
              onAnimationEnd={() => setGrow('done')}>
              {shown.map(r => (
                <Cell key={r.key} fill={toneColor(toneOf(r.mine), theme)} fillOpacity={r.partial ? 0.55 : 1} />
              ))}
              <LabelList dataKey="mine" content={naLabel} />
            </Bar>
            {bench[0] && (
              <Bar dataKey="b0" name={bench[0].label} fill={bc.b0} isAnimationActive={animate} animationDuration={750}>
                {shown.map(r => <Cell key={r.key} fillOpacity={r.partial ? 0.55 : 1} />)}
                <LabelList dataKey="b0" content={naLabel} />
              </Bar>
            )}
            {bench[1] && (
              <Bar dataKey="b1" name={bench[1].label} fill={bc.b1} isAnimationActive={animate} animationDuration={750}>
                {shown.map(r => <Cell key={r.key} fillOpacity={r.partial ? 0.55 : 1} />)}
                <LabelList dataKey="b1" content={naLabel} />
              </Bar>
            )}
          </BarChart>
        </ResponsiveContainer>
      </div>
      {win.pages > 1 && (
        <div className="flex flex-nowrap items-center justify-between gap-2 px-1 pt-1">
          <button type="button" onClick={() => turn(1)} disabled={win.page >= win.pages - 1}
            className="btn-secondary min-h-10 md:min-h-0 gap-0.5 px-2.5 py-1 text-[11px]">
            <ChevronLeft className="h-3.5 w-3.5" />이전
          </button>
          <span className={cn('min-w-0 truncate text-[11px] text-[#94a3b8] font-mono')}>
            {firstLabel}{firstLabel !== lastLabel ? ` ~ ${lastLabel}` : ''}
          </span>
          <button type="button" onClick={() => turn(-1)} disabled={win.page === 0}
            className="btn-secondary min-h-10 md:min-h-0 gap-0.5 px-2.5 py-1 text-[11px]">
            다음<ChevronRight className="h-3.5 w-3.5" />
          </button>
        </div>
      )}
      {/* 휴대폰: 톡 친 기간의 세 값 + 종목별 — 차트(와 쪽 넘김) 아래에 펼친다. 쪽 넘김 단추는 차트 바로 밑에 둔다
          — 칸이 길어도 넘김 단추가 밀려 내려가지 않게. */}
      {picked && (
        <ChartDetailPanel testId="period-picked" onClose={() => setTapIdx(null)}
          title={<>
            <span className="text-[13px] font-bold text-[#e2e8f0] whitespace-nowrap">{picked.label}</span>
            <span className="min-w-0 truncate text-[11px] text-[#94a3b8]">{periodRangeText(picked)}</span>
          </>}>
          <div className="grid grid-cols-[repeat(3,minmax(0,1fr))] gap-1">
            {periodTooltipLines(picked, bench).map(l => (
              <div key={l.key} className="min-w-0">
                <div className="truncate text-[11px] text-[#94a3b8]">{l.name}</div>
                <div className="font-mono text-[13px] font-bold tabular-nums" style={{ color: toneColor(l.tone, theme) }}>{l.text}</div>
              </div>
            ))}
          </div>
          <TickerRows row={picked} market={market} nameOf={nameOf} theme={theme} panel />
        </ChartDetailPanel>
      )}
    </div>
  )
}
