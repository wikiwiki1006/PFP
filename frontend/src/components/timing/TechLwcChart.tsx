/**
 * components/timing/TechLwcChart.tsx
 * ──────────────────────────────────
 * 트레이딩 신호 › 매매신호 창의 종목 차트 — TradingView lightweight-charts (v5).
 *
 * 예전에는 recharts 로 그렸다(캔들을 Bar 의 shape 로 직접 그리는 방식). 컨트롤과
 * 상태(볼린저밴드·중앙선·저항선·이평선 켜고 끄기, 일봉/주봉)는 BollingerChart.tsx 에 있고,
 * 여기는 그리는 일과 확대·축소 알림(onZoomInterval)만 한다.
 *
 *   · 볼린저밴드 채움은 없다 — lightweight-charts 에 두 선 사이 채우기가 없다.
 *     상·하단을 같은 색 선으로 그린다.
 *   · '우측 여백' 은 빈 날짜 행을 만드는 대신 timeScale 의 rightOffset(봉 수)로 준다.
 *   · 크로스는 캔들 위 원 표시(series markers)다. (익절/손절 TP/SL 선은 2026-12 에 뺐다 — 운영자 요청)
 *   · 확대·이동은 차트가 스스로 한다(휠·드래그·핀치). 예전 모바일의 가로 스크롤
 *     래퍼(chart-hscroll)는 필요 없다.
 *
 * 라이선스(Apache-2.0)의 TradingView 링크 요건은 attributionLogo(기본 true)로 채운다.
 */
import { useEffect, useRef, useState } from 'react'
import {
  createChart, createSeriesMarkers, CandlestickSeries, LineSeries, LineStyle, ColorType,
  type IChartApi, type ISeriesApi, type ISeriesMarkersPluginApi,
  type LogicalRange, type MouseEventParams, type Time,
} from 'lightweight-charts'
import type { TechnicalChartPoint } from '@/types'
import { zoomInterval } from './chartMode'
import {
  formatAxisTicks, formatCompactPrice, formatCompactTicks, formatUnitPrice, positiveBottomMargin,
  seriesExtent, type PriceUnit,
} from '@/lib/priceAxis'

export type TechOverlays = {
  bands: boolean
  mid: boolean
  resist: boolean
  mas: Record<'ma5' | 'ma30' | 'ma60' | 'ma120', boolean>
}

type Cross = { date: string; price: number; type: 'golden' | 'dead' }

type Props = {
  data: TechnicalChartPoint[]           // 실제 캔들만 (price != null)
  unit: PriceUnit                       // 티커가 정한다 (lib/priceAxis priceUnitOf) — 지수는 기호 없이
  height: number
  rightOffset: number                   // 우측 여백 (봉 수)
  overlays: TechOverlays
  maColors: Record<string, string>
  maLabels: Record<string, string>
  crosses: Cross[]
  /** 지금 그리는 봉이 주봉인가 — 확대·축소 판정(zoomInterval)의 기준 단위. */
  weekly: boolean
  /** 사용자가 확대·축소해 봉 단위를 바꿔야 할 때 부른다. `range` 는 그 순간 보이던 논리 구간(지금 data 의 봉 번호). */
  onZoomInterval?: (toWeekly: boolean, range: { from: number; to: number }) => void
  /** 지금 보이는 논리 구간을 적어 둘 곳 — 부모가 일봉/주봉 단추를 누를 때 같은 기간을 이어 보이려고 읽는다. */
  viewRef?: { current: { from: number; to: number } | null }
  /** 있으면 처음(그리고 맞출 때) 이 논리 구간을 보인다 — 봉 단위를 바꾼 뒤 보던 기간을 그대로 잇는다.
      initialBars·fitContent 보다 앞선다. */
  targetRange?: { from: number; to: number } | null
  colors: { bg: string; text: string; grid: string; border: string; up: string; down: string }
  /** 좁은 화면(휴대폰). 커서 범례를 차트 위에 겹치지 않고 차트 **위 칸**에 12px 로 쓴다 —
      겹쳐 두면 360~412px 에서 세 줄로 접혀 가격 칸 위쪽(저항선·최고 캔들)을 덮었다 (모바일 검수 timing-06). */
  compact?: boolean
  /** 처음(그리고 '맞춤' 때) 화면에 보일 마지막 봉 개수. 없으면 전체를 맞춘다(fitContent).
      휴대폰은 3년치를 다 넘기고 기간 칩만큼만 보여 준다 — 손가락으로 밀면 그 앞 이력이 나온다. */
  initialBars?: number | null
  /** 값이 바뀌면 확대·이동을 처음 상태로 되돌린다 ('맞춤' 단추). */
  resetSignal?: number
  /** 부모 높이를 꽉 채운다 (전체 화면). 이때 `height` 는 쓰지 않는다. */
  fill?: boolean
  /** compact 범례를 한 줄로 (가로로 눕힌 휴대폰 — 서랍과 전체 화면). 넘치는 값은 범례 줄을 옆으로 밀어 본다 —
      네 줄(68px)이면 키 360px 화면에서 캔들 칸이 그만큼 줄었다. */
  legendOneLine?: boolean
}

const MA_KEYS = ['ma5', 'ma30', 'ma60', 'ma120'] as const

// 가격축 위 여백(높이 비율). 아래 여백은 축 바닥이 0 밑으로 가지 않는 만큼만 준다 —
// 기본 여백이면 PLTR 3년($11.98 → $207)의 축이 `-$20` 까지 내려갔다 (ISSUES Q-15).
const TOP_MARGIN = 0.1
const BOTTOM_MARGIN = 0.1

/** 지금 보이는 선(캔들 고저 + 켜진 지표)으로 아래 여백을 잰다. */
function bottomMargin(data: TechnicalChartPoint[], o: TechOverlays): number {
  const keys: (keyof TechnicalChartPoint)[] = ['low', 'high', 'price']
  if (o.bands) keys.push('upper', 'lower')
  if (o.mid) keys.push('mid')
  if (o.resist) keys.push('resistance')
  for (const k of MA_KEYS) if (o.mas[k]) keys.push(k)
  const ext = seriesExtent(data, keys)
  return ext ? positiveBottomMargin(ext.min, ext.max, TOP_MARGIN, BOTTOM_MARGIN) : BOTTOM_MARGIN
}

const pts = (rows: TechnicalChartPoint[], key: keyof TechnicalChartPoint, gaps = false) =>
  rows.flatMap(r => {
    const v = r[key]
    if (typeof v === 'number' && Number.isFinite(v)) return [{ time: r.date as Time, value: v }]
    // 저항선은 값이 없는 구간을 끊어 그린다 (예전 connectNulls={false}). 빈 점(whitespace)이 선을 끊는다.
    return gaps ? [{ time: r.date as Time }] : []
  })

export default function TechLwcChart({
  data, unit, height, rightOffset, overlays, maColors, maLabels, crosses, weekly, onZoomInterval, viewRef,
  targetRange = null, colors: K, compact = false, initialBars = null, resetSignal = 0, fill = false,
  legendOneLine = false,
}: Props) {
  const hostRef   = useRef<HTMLDivElement>(null)
  const legendRef = useRef<HTMLDivElement>(null)
  const chartRef  = useRef<IChartApi | null>(null)
  const candleRef = useRef<ISeriesApi<'Candlestick'> | null>(null)
  const lineRef   = useRef<Record<string, ISeriesApi<'Line'>>>({})
  const markerRef = useRef<ISeriesMarkersPluginApi<Time> | null>(null)
  // 확대·축소 판정에 쓰는 최신 값 (차트 생성 effect 가 다시 돌지 않게 ref 로)
  const weeklyRef = useRef(weekly)
  weeklyRef.current = weekly
  const onZoomRef = useRef(onZoomInterval)
  onZoomRef.current = onZoomInterval
  // 프로그램이 보이는 구간을 바꾸기 직전에 부른다 — 그 구간 변화는 확대·축소 판정에 넣지 않는다 (아래 생성 effect).
  const programmatic = useRef<(() => void) | null>(null)
  const overlaysRef = useRef(overlays)
  const repaint = useRef<(() => void) | null>(null)
  const clearCross = useRef<(() => void) | null>(null)
  const oneLineRef = useRef(legendOneLine)
  // 보이는 구간을 기간 칩대로 다시 맞춘다 — 아래 effect 가 최신 initialBars·rightOffset 으로 채운다.
  const applyRange = useRef<(() => void) | null>(null)
  // 차트를 새로 만들 때마다 오른다. 테마 전환처럼 데이터는 그대로인데 차트만 다시 만들어질
  // 때, 지표 표시·크로스 마커 effect 가 이 값으로 다시 돈다 — 안 그러면 끈 이평선이 다시
  // 보이고 크로스가 사라졌다.
  const [gen, setGen] = useState(0)

  // ── 차트 생성 (데이터·여백·색이 바뀔 때만) ─────────────────────────────
  useEffect(() => {
    const host = hostRef.current
    if (!host || !data.length) return
    // 축 눈금은 한 벌을 같은 규칙으로 (₩120만 밑에 ₩800,000 이 오지 않게 — Q-15).
    // 십자선·현재가 표지는 값 하나라 정확한 가격으로.
    // 휴대폰은 축 글자를 줄인다 (원화 10만 이상은 '만', 글자 11px) — 축 폭은 가장 긴 글자(현재가 표지·
    // 십자선 자리 포함)로 정해져 360px 에서 SK하이닉스 축이 86px(차트의 25%)를 먹었다. 정확한 값은
    // 차트 위 읽기 칸(legendRef)이 보여 준다. 데스크탑은 예전 그대로.
    const priceFormat = {
      type: 'custom' as const,
      formatter: compact ? (v: number) => formatCompactPrice(v, unit) : (v: number) => formatUnitPrice(v, unit),
      tickmarksFormatter: compact
        ? (vs: number[]) => formatCompactTicks(vs, unit)
        : (vs: number[]) => formatAxisTicks(vs, unit),
      minMove: unit === 'KR' ? 1 : 0.01,
    }
    const chart = createChart(host, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: K.bg }, textColor: K.text, fontSize: compact ? 11 : 10 },
      localization: { locale: 'ko-KR' },
      grid: { vertLines: { visible: false }, horzLines: { color: K.grid } },
      rightPriceScale: { borderColor: K.border },
      timeScale: { borderColor: K.border, rightOffset },
      crosshair: { mode: 0 },
      // 세로 터치 드래그는 페이지 스크롤로 넘긴다. 기본값(true)이면 차트가 세로 스와이프를
      // 가로채(preventDefault) 휴대폰에서 차트가 화면을 채우는 순간 페이지가 안 내려갔다.
      handleScroll: { vertTouchDrag: false },
    })
    chartRef.current = chart

    const line = (color: string, style: LineStyle, width: 1 | 2 = 1) =>
      chart.addSeries(LineSeries, {
        color, lineWidth: width, lineStyle: style, priceFormat,
        lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false,
      })
    const L: Record<string, ISeriesApi<'Line'>> = {}
    L.upper = line('#3b82f6', LineStyle.Solid); L.upper.setData(pts(data, 'upper'))
    L.lower = line('#3b82f6', LineStyle.Solid); L.lower.setData(pts(data, 'lower'))
    L.mid   = line('#64748b', LineStyle.Dashed); L.mid.setData(pts(data, 'mid'))
    L.resistance = line('#ef4444', LineStyle.Dotted); L.resistance.setData(pts(data, 'resistance', true))
    for (const k of MA_KEYS) { L[k] = line(maColors[k], LineStyle.Solid, 2); L[k].setData(pts(data, k)) }
    lineRef.current = L
    setGen(g => g + 1)   // 아래 effect 들이 새 차트에 지표·마커를 다시 적용하게

    const candle = chart.addSeries(CandlestickSeries, {
      upColor: K.up, downColor: K.down, borderUpColor: K.up, borderDownColor: K.down,
      wickUpColor: K.up, wickDownColor: K.down, priceFormat,
    })
    candle.setData(data.map(r => {
      const close = r.price
      const open = r.open ?? close
      return { time: r.date as Time, open, high: r.high ?? Math.max(open, close),
               low: r.low ?? Math.min(open, close), close }
    }))
    candleRef.current = candle
    markerRef.current = createSeriesMarkers(candle, [])
    chart.timeScale().fitContent()

    // ── 범례: 커서 위치 값 (React 상태로 두면 마우스 이동마다 패널 전체가 다시 그려진다) ──
    const byDate = new Map(data.map((r, i) => [r.date, i]))
    const paint = (i: number) => {
      const el = legendRef.current, r = data[i]
      if (!el || !r) return
      const f = (v: number | null) => formatUnitPrice(v, unit)
      const c = r.price >= (r.open ?? r.price) ? K.up : K.down
      const o = overlaysRef.current
      if (compact && oneLineRef.current) {
        // 한 줄: 날짜·종가·시고저·BB·저항·MA·Z 를 이어 쓴다. 줄바꿈 없이 범례 칸 안에서 옆으로 민다.
        const parts = [
          `<span style="color:${K.text}">${r.date}</span>`,
          `<span style="color:${c};font-weight:700">종 ${f(r.price)}</span>`,
          `<span style="color:${c}">시 ${f(r.open)} 고 ${f(r.high)} 저 ${f(r.low)}</span>`,
        ]
        if (o.bands) parts.push(`<span style="color:#3b82f6">BB ${r.upper != null ? f(r.upper) : '—'} / ${r.lower != null ? f(r.lower) : '—'}</span>`)
        if (o.resist) parts.push(`<span style="color:#ef4444">저항 ${r.resistance != null ? f(r.resistance) : '—'}</span>`)
        for (const k of MA_KEYS) if (o.mas[k]) parts.push(`<span style="color:${maColors[k]}">MA${maLabels[k].replace('일', '')} ${r[k] != null ? f(r[k] as number) : '—'}</span>`)
        if (r.zscore != null) parts.push(`<span style="color:${K.text}">Z ${r.zscore.toFixed(2)}</span>`)
        el.innerHTML = `<div style="white-space:nowrap">${parts.join(' &nbsp;')}</div>`
        return
      }
      if (compact) {
        // 줄 수는 켜 둔 지표로만 정한다(값이 없으면 '—') — 커서를 움직이는 동안 범례 높이가
        // 바뀌면 그 아래 차트가 손가락 밑에서 위아래로 밀린다. 줄마다 접지 않고 말줄임.
        const line = (html: string) =>
          `<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${html}</div>`
        const lines = [
          line(`<span style="color:${K.text}">${r.date}</span> &nbsp;<span style="color:${c};font-weight:700">종 ${f(r.price)}</span>`
            + (r.zscore != null ? ` &nbsp;<span style="color:${K.text}">Z ${r.zscore.toFixed(2)}</span>` : '')),
          line(`<span style="color:${c}">시 ${f(r.open)} &nbsp;고 ${f(r.high)} &nbsp;저 ${f(r.low)}</span>`),
        ]
        const band: string[] = []
        if (o.bands) band.push(`<span style="color:#3b82f6">BB ${r.upper != null ? f(r.upper) : '—'} / ${r.lower != null ? f(r.lower) : '—'}</span>`)
        if (o.resist) band.push(`<span style="color:#ef4444">저항 ${r.resistance != null ? f(r.resistance) : '—'}</span>`)
        if (band.length) lines.push(line(band.join(' &nbsp;')))
        const mas = MA_KEYS.filter(k => o.mas[k]).map(k =>
          `<span style="color:${maColors[k]}">MA${maLabels[k].replace('일', '')} ${r[k] != null ? f(r[k] as number) : '—'}</span>`)
        // 이평선은 한 줄에 둘씩 — 넷을 한 줄에 두면 360px 에서 7자리 원화(₩1,852,750)가
        // 말줄임에 잘려 MA120 값을 읽을 수 없었다 (모바일 검수 timing-new-02).
        for (let i = 0; i < mas.length; i += 2) lines.push(line(mas.slice(i, i + 2).join(' &nbsp;')))
        el.innerHTML = lines.join('')
        return
      }
      const parts = [
        `<span style="color:${K.text}">${r.date}</span>`,
        `<span style="color:${c}">시 ${f(r.open)} 고 ${f(r.high)} 저 ${f(r.low)} 종 ${f(r.price)}</span>`,
      ]
      if (o.bands && r.upper != null) parts.push(`<span style="color:#3b82f6">BB ${f(r.upper)} / ${f(r.lower)}</span>`)
      if (o.resist && r.resistance != null) parts.push(`<span style="color:#ef4444">저항 ${f(r.resistance)}</span>`)
      for (const k of MA_KEYS) {
        if (o.mas[k] && r[k] != null) parts.push(`<span style="color:${maColors[k]}">MA${maLabels[k].replace('일', '')} ${f(r[k] as number)}</span>`)
      }
      if (r.zscore != null) parts.push(`<span style="color:${K.text}">Z ${r.zscore.toFixed(2)}</span>`)
      el.innerHTML = parts.join(' &nbsp;')
    }
    let last = data.length - 1
    const onMove = (p: MouseEventParams<Time>) => {
      const i = p.time != null ? byDate.get(String(p.time)) : undefined
      last = i ?? data.length - 1
      paint(last)
    }
    repaint.current = () => paint(last)
    paint(last)
    chart.subscribeCrosshairMove(onMove)
    // 휴대폰: 한 번 톡 치면 그 봉에 십자선을 세우고 위 읽기 칸에 그 날 값을 쓴다.
    // 라이브러리 기본은 길게 눌러야 십자선이 나와(짧은 탭은 이동으로 읽힌다) 값을 읽는 법을 알 수 없었다.
    // 값은 손가락 밑 툴팁이 아니라 차트 위 고정 칸(legendRef)에 나온다.
    const onTap = (p: MouseEventParams<Time>) => {
      if (!compact || p.time == null) return
      const i = byDate.get(String(p.time))
      if (i == null) return
      last = i
      chart.setCrosshairPosition(data[i].price, p.time, candle)
      paint(i)
    }
    chart.subscribeClick(onTap)
    clearCross.current = () => { chart.clearCrosshairPosition(); last = data.length - 1; paint(last) }

    // ── 확대·축소 → 일봉/주봉 ─────────────────────────────────────────────
    // 사용자가 휠·끌기·두 손가락으로 구간을 바꾼 뒤 잠잠해지면(200ms) 봉 칸 폭으로 단위를 다시 정한다
    // (chartMode.zoomInterval — 확대/축소 방향과 두 기준 사이 여유로 경계에서 깜빡이지 않는다).
    // 프로그램이 바꾼 구간(처음 맞춤·기간 칩·단위를 바꾼 뒤 이어 보이기)은 판정하지 않고 기준 폭만 새로 잡는다 —
    // 그러지 않으면 데스크탑 3년 일봉(하루 1.4px)이 단추를 누르자마자 주봉으로 되돌아간다.
    const ts = chart.timeScale()
    let user = false
    let baseSpacing = 0
    let zoomTimer: number | undefined
    const spacingOf = (r: LogicalRange | null) => {
      const w = ts.width()
      return r && w > 0 && r.to > r.from ? w / (r.to - r.from) : 0
    }
    const onRange = (r: LogicalRange | null) => {
      if (viewRef) viewRef.current = r ? { from: r.from, to: r.to } : null
      if (!user) { const sp = spacingOf(r); if (sp > 0) baseSpacing = sp; return }
      window.clearTimeout(zoomTimer)
      zoomTimer = window.setTimeout(() => {
        const cur = ts.getVisibleLogicalRange()
        const sp = spacingOf(cur)
        if (!cur || !(sp > 0)) return
        const next = zoomInterval(weeklyRef.current, baseSpacing, sp)
        baseSpacing = sp
        if (next != null) onZoomRef.current?.(next, { from: cur.from, to: cur.to })
      }, 200)
    }
    ts.subscribeVisibleLogicalRangeChange(onRange)
    const onUser = () => { user = true }
    host.addEventListener('wheel', onUser, { capture: true, passive: true })
    host.addEventListener('pointerdown', onUser, { capture: true })
    host.addEventListener('touchstart', onUser, { capture: true, passive: true })
    programmatic.current = () => { user = false; window.clearTimeout(zoomTimer) }

    // 휴대폰: 폭이 바뀌면(회전·전체 화면 서랍 폭) 기간 칩의 구간을 다시 맞춘다. 라이브러리는 크기가
    // 바뀌어도 봉 간격을 유지해서, 세로→가로로 돌리면 '6개월' 칩이 켜진 채 약 12개월이 보였다
    // (모바일 검증 trading-signals r2). 키만 바뀌는 것(주소창 접힘)은 보이는 기간과 상관없어 건너뛴다.
    // 데스크탑은 예전처럼 창 크기를 바꿔도 확대 상태를 그대로 둔다.
    // 차트의 timeScale 크기 변화(subscribeSizeChange)는 쓰지 않는다 — 손가락으로 밀어 가격축 글자 폭이
    // 바뀌어도 불려 사용자가 옮긴 구간을 되돌린다. 차트를 담은 칸의 폭만 본다. 회전은 resize 가 여러 번
    // 오고 차트도 자기 크기를 따로 맞추므로, 잠잠해진 뒤(120ms) 한 번 맞춘다.
    let hostW = host.clientWidth
    let fitTimer: number | undefined
    const ro = compact && typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => {
      const w = host.clientWidth
      if (w <= 0 || Math.abs(w - hostW) < 1) return
      hostW = w
      window.clearTimeout(fitTimer)
      fitTimer = window.setTimeout(() => applyRange.current?.(), 120)
    }) : null
    ro?.observe(host)

    return () => {
      ro?.disconnect()
      window.clearTimeout(fitTimer)
      window.clearTimeout(zoomTimer)
      ts.unsubscribeVisibleLogicalRangeChange(onRange)
      host.removeEventListener('wheel', onUser, { capture: true })
      host.removeEventListener('pointerdown', onUser, { capture: true })
      host.removeEventListener('touchstart', onUser, { capture: true })
      programmatic.current = null
      chart.unsubscribeClick(onTap)
      clearCross.current = null
      chart.unsubscribeCrosshairMove(onMove)
      chart.remove()
      chartRef.current = null; candleRef.current = null; markerRef.current = null
      lineRef.current = {}; repaint.current = null
    }
    // overlays·crosses 는 아래 effect 들이 다룬다 — 차트를 새로 만들면 확대가 풀린다.
    // viewRef 는 부모의 ref 객체라 바뀌지 않는다.
  }, [data, unit, rightOffset, K, maColors, maLabels, compact])

  // ── 범례 한 줄/여러 줄 ─────────────────────────────────────────────────
  useEffect(() => {
    oneLineRef.current = legendOneLine
    repaint.current?.()
  }, [legendOneLine, gen])

  // ── 지표 켜고 끄기 ──────────────────────────────────────────────────────
  useEffect(() => {
    overlaysRef.current = overlays
    const L = lineRef.current
    L.upper?.applyOptions({ visible: overlays.bands })
    L.lower?.applyOptions({ visible: overlays.bands })
    L.mid?.applyOptions({ visible: overlays.mid })
    L.resistance?.applyOptions({ visible: overlays.resist })
    for (const k of MA_KEYS) L[k]?.applyOptions({ visible: overlays.mas[k] })
    // 아래 여백은 처음 보이는 구간으로 잰다 (휴대폰은 3년치 중 기간 칩만큼만 보인다).
    const seen = initialBars && initialBars > 0 && initialBars < data.length ? data.slice(-initialBars) : data
    candleRef.current?.priceScale().applyOptions({
      scaleMargins: { top: TOP_MARGIN, bottom: bottomMargin(seen, overlays) },
    })
    repaint.current?.()
  }, [overlays, data, gen, initialBars])

  // ── 보이는 구간: 기간 칩 · '맞춤' · 봉 단위를 바꾼 뒤 이어 보기 ─────────
  // 차트를 새로 만들지 않고 보이는 범위만 바꾼다. '맞춤' 은 손가락으로 당긴 가격축도 자동으로 돌린다.
  // 같은 맞추기를 폭이 바뀔 때도 쓴다 (위 ResizeObserver).
  const tFrom = targetRange?.from, tTo = targetRange?.to
  useEffect(() => {
    const fit = () => {
      const chart = chartRef.current
      if (!chart || !data.length) return
      programmatic.current?.()
      const n = data.length
      if (tFrom != null && tTo != null) {
        chart.timeScale().setVisibleLogicalRange({ from: tFrom, to: tTo })
      } else if (initialBars && initialBars > 0 && initialBars < n) {
        chart.timeScale().setVisibleLogicalRange({ from: n - initialBars - 0.5, to: n - 1 + rightOffset + 0.5 })
      } else {
        chart.timeScale().fitContent()
      }
      chart.priceScale('right').applyOptions({ autoScale: true })
    }
    applyRange.current = fit
    fit()
    clearCross.current?.()
  }, [initialBars, resetSignal, gen, data, rightOffset, tFrom, tTo])

  // ── 골든·데드크로스 표시 ────────────────────────────────────────────────
  useEffect(() => {
    // 시간순이어야 한다 — 라이브러리가 보이는 범위를 이분 탐색으로 고른다.
    markerRef.current?.setMarkers([...crosses].sort((a, b) => a.date.localeCompare(b.date)).map(c => ({
      time: c.date as Time, position: 'inBar' as const, shape: 'circle' as const,
      color: c.type === 'golden' ? '#fbbf24' : '#a855f7', size: 1,
    })))
  }, [crosses, data, gen])

  if (compact) {
    return (
      <div style={fill ? { display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 } : undefined}>
        <div ref={legendRef} aria-live="off" style={{
          fontSize: 12, lineHeight: '17px', fontVariantNumeric: 'tabular-nums', padding: '0 4px 4px', flexShrink: 0,
          ...(legendOneLine ? { overflowX: 'auto', overflowY: 'hidden', scrollbarWidth: 'none' as const } : null),
        }} />
        {/* 서랍·전체 화면의 좌우 여백(8px)을 6px 씩 차트 폭으로 돌려준다 — 그림 칸이 곧 읽기 쉬움이다.
            폭은 auto 로 둔다 (100% 에 음수 여백을 주면 오른쪽이 그만큼 모자란다). */}
        <div style={fill
          ? { position: 'relative', marginInline: -6, flex: '1 1 0', minHeight: 0 }
          : { position: 'relative', marginInline: -6, height }}>
          {/* 손가락 동작을 브라우저와 나눈다: 세로 끌기만 브라우저(서랍 스크롤), 가로 끌기·두 손가락은 차트.
              지정하지 않으면(auto) 두 손가락 벌리기가 차트가 아니라 **페이지 전체**를 확대했고(실측 5배),
              가로 끌기도 브라우저와 경합해 가끔 차트가 안 밀렸다. 전체 화면은 스크롤할 것이 없어 none. */}
          <div ref={hostRef} style={{ position: 'absolute', inset: 0, touchAction: fill ? 'none' : 'pan-y' }} />
        </div>
      </div>
    )
  }

  return (
    <div style={{ position: 'relative', width: '100%', height }}>
      <div ref={hostRef} style={{ position: 'absolute', inset: 0 }} />
      <div ref={legendRef} style={{
        position: 'absolute', top: 4, left: 8, right: 70, zIndex: 3, pointerEvents: 'none',
        fontSize: 10, lineHeight: '15px', fontVariantNumeric: 'tabular-nums',
      }} />
    </div>
  )
}
