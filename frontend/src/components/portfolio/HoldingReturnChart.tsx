/**
 * components/portfolio/HoldingReturnChart.tsx
 * ───────────────────────────────────────────
 * 포트폴리오 화면의 '종목 수익률' 선 그래프 — TradingView lightweight-charts (v5).
 * (포트폴리오 v2, 운영자 결정 2026-12-03 — 예전 '총자산 수익률' 그래프와 EquityLwcChart 를 대신한다.)
 *
 *   · 값 = 그날 **보유 종목 평가손익률**(%). 0% 위는 초록, 아래는 빨강 (사이트 색 규칙).
 *     매수·매도한 날 선이 점프하는 것이 정상이다 — 많이 오른 종목을 팔면 내려간다.
 *     보유가 0 인 날은 값이 없어 선이 끊긴다 (0 으로 채우지 않는다 — §2.3).
 *   · 거래가 있었던 날: 세로 점선 + 선 위 점(매수 초록 · 매도 빨강 · 둘 다 주황 — 색은 lib/portfolioCharts 의
 *     TRADE_DAY_COLOR 하나를 범례와 같이 쓴다).
 *   · 마우스를 올리면 툴팁에 그날 **보유 종목별** 평가손익률(색)·평가액·비중 — 평가액 큰 순, 길면 상위 N 줄 +
 *     '외 k종목' (`pointHoldingLines`, 2026-12-04). 시세가 없어 원가로 평가한 종목은 수익률 '—' + '원가'.
 *   · 점선 근처면 그 아래에 그날 거래 목록 — 종목·매수/매도·수량·단가·금액,
 *     매도는 실현 수익률·수익금을 색으로.
 *   · 휴대폰은 톡 치면 같은 내용을 **차트 바로 아래 칸**(`ChartDetailPanel`)에 — 보유 종목은 전부. 차트를 가리지
 *     않고 길면 아래 내용을 밀어낸다. 같은 날을 다시 톡 치거나 × 로 닫는다 (2026-12-04 — 예전에는 차트 위에
 *     겹쳐 띄워 거래가 겹친 날 아래 탭까지 덮었다).
 *     '근처' 는 봉 간격으로 정한다 (`snapTolerance` — 마우스는 반 칸, 톡은 1.5칸까지, 최대 6·16px).
 *   · 십자선은 선에 붙는다(Magnet) — 오른쪽 축의 값 글자가 마우스 높이가 아니라 그날 값이고, 툴팁과 같은
 *     글자(+13.00%)다. 값이 없는 날은 가로선을 숨긴다. 아래 날짜 글자도 툴팁과 같은 YYYY-MM-DD.
 *   · 가로축 첫 눈금에 달을 붙인다('6일' → '4월 6일', `firstDayTickLabel`).
 *   · 기준 지수 비교선은 없다 — 평가손익률과 지수 누적수익은 같은 잣대가 아니다 (계약서 3번).
 *     비교는 '기간별 수익' 막대에서 한다.
 *
 * 점선은 시리즈 프리미티브(캔버스)로 그린다 — 확대·이동·크기 변화에 차트가 스스로 다시 그린다.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import {
  createChart, createSeriesMarkers, BaselineSeries, LineStyle, ColorType, CrosshairMode, TickMarkType,
  type IChartApi, type IChartApiBase, type MouseEventParams, type Time, type SeriesMarker, type Logical,
  type ISeriesPrimitive, type IPrimitivePaneView, type IPrimitivePaneRenderer, type SeriesAttachedParameter,
} from 'lightweight-charts'
import type { Market } from '@/lib/market'
import ChartDetailPanel from './ChartDetailPanel'
import { afterHoursLabel } from '@/lib/portfolioView'
import {
  tradesByDate, tradeDayKind, nearestTradeDay, tradeLines, curvePointSummary, toneColor, pctText,
  TRADE_DAY_COLOR, snapTolerance, firstDayTickLabel, pointHoldingLines, TIP_HOLDINGS_LIMIT,
} from '@/lib/portfolioCharts'
import type { EquityCurve, EquityCurvePoint, EquityCurveTrade } from '@/types'

type Props = {
  /** 기간 칩으로 자른 점 (날짜 오름차순). */
  points: EquityCurvePoint[]
  /** 거래 전체 — 보이는 구간 밖은 여기서 거른다. */
  trades: EquityCurveTrade[]
  /** 점의 `holdings` 순번 → 종목 (응답 `holding_tickers`). 없으면 툴팁에 종목 줄이 없다. */
  holdingTickers?: EquityCurve['holding_tickers']
  /** 포트폴리오 시장 — 평가액 통화 · 종목 이름 규칙 (거래 단가 통화는 티커가 정한다). */
  market: Market
  /** 티커 → 화면 이름 (한국은 종목명) */
  nameOf: (ticker: string) => string
  theme: 'light' | 'dark'
  /** 좁은 화면(휴대폰): 축 글자를 줄이고, 마우스 툴팁 대신 톡 → 차트 아래 칸. */
  compact?: boolean
  height?: number
}

type DrawTarget = Parameters<IPrimitivePaneRenderer['draw']>[0]

/** 거래한 날의 세로 점선. 차트가 다시 그릴 때마다 날짜 → x 좌표를 새로 구한다. */
class TradeDayLines implements ISeriesPrimitive<Time> {
  private chart: IChartApiBase<Time> | null = null
  private xs: number[] = []
  private readonly days: readonly string[]
  private readonly color: string
  private readonly views: readonly IPrimitivePaneView[]

  constructor(days: readonly string[], color: string) {
    this.days = days
    this.color = color
    this.views = [{
      zOrder: () => 'bottom',
      renderer: () => ({
        draw: (target: DrawTarget) => {
          target.useBitmapCoordinateSpace(({ context: ctx, bitmapSize, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
            ctx.save()
            ctx.strokeStyle = this.color
            ctx.lineWidth = Math.max(1, Math.floor(hr))
            ctx.setLineDash([3 * vr, 3 * vr])
            for (const x of this.xs) {
              const px = Math.round(x * hr) + 0.5
              ctx.beginPath()
              ctx.moveTo(px, 0)
              ctx.lineTo(px, bitmapSize.height)
              ctx.stroke()
            }
            ctx.restore()
          })
        },
      }),
    }]
  }

  attached(p: SeriesAttachedParameter<Time>) { this.chart = p.chart }
  detached() { this.chart = null }
  updateAllViews() { this.xs = this.coordinates().flatMap(d => (d.x == null ? [] : [d.x])) }
  paneViews() { return this.views }

  /** 날짜별 지금 x 좌표 (화면 밖·모르는 날은 null). 툴팁의 '근처' 판정이 같은 값을 쓴다. */
  coordinates(): { date: string; x: number | null }[] {
    const ts = this.chart?.timeScale()
    return this.days.map(date => ({ date, x: ts ? ts.timeToCoordinate(date as Time) : null }))
  }
}

const esc = (s: string) => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!))

export default function HoldingReturnChart({
  points, trades, holdingTickers, market, nameOf, theme, compact = false, height = 300,
}: Props) {
  const hostRef = useRef<HTMLDivElement>(null)
  const tipRef = useRef<HTMLDivElement>(null)
  // 휴대폰: 톡 친 날 (아래 칸에 보인다). null = 닫힘. 차트 이벤트 처리기는 ref 로 지금 값을 읽는다.
  const [picked, setPicked] = useState<string | null>(null)
  const pickedRef = useRef<string | null>(null)
  pickedRef.current = picked
  const clearCrosshairRef = useRef<(() => void) | null>(null)
  const closePanel = () => { setPicked(null); clearCrosshairRef.current?.() }

  useEffect(() => {
    const host = hostRef.current
    if (!host || !points.length) return
    const light = theme === 'light'
    // 휴대폰: 축 폭은 가장 긴 글자로 정해진다. 10% 이상은 소수 없이 — 눈금도 십자선 글자도. 정확한 값은 툴팁에 있다.
    // 데스크탑: 눈금은 소수 한 자리, 십자선 글자는 툴팁과 같은 '+13.00%' (라이브러리는 십자선 글자에 시리즈
    // 형식을, 눈금에 tickmarksPriceFormatter 를 쓴다).
    const tick = (v: number) => `${v.toFixed(1)}%`
    const fmt = compact
      ? { type: 'custom' as const, minMove: 0.01, formatter: (v: number) => `${v.toFixed(Math.abs(v) >= 10 ? 0 : 1)}%` }
      : { type: 'custom' as const, minMove: 0.01, formatter: (v: number) => pctText(v, 2) }
    const firstDate = points[0].date
    const chart: IChartApi = createChart(host, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: light ? '#f6f8fb' : '#0b0f1a' }, textColor: '#64748b', fontSize: compact ? 10 : 11 },
      localization: {
        locale: 'ko-KR', dateFormat: 'yyyy-MM-dd',
        ...(compact ? {} : { tickmarksPriceFormatter: (vs: number[]) => vs.map(tick) }),
      },
      grid: { vertLines: { visible: false }, horzLines: { color: light ? '#e3e9f2' : '#111827', style: LineStyle.Dotted } },
      rightPriceScale: { borderVisible: false },
      timeScale: {
        borderVisible: false, fixLeftEdge: true, fixRightEdge: true,
        tickMarkFormatter: (t: Time, type: TickMarkType) =>
          (type === TickMarkType.DayOfMonth ? firstDayTickLabel(t, firstDate) : null),
      },
      crosshair: { mode: CrosshairMode.Magnet },
      // 세로 스와이프는 페이지 스크롤로 — 휴대폰에서 그래프 위에서도 화면이 내려가야 한다.
      handleScroll: { vertTouchDrag: false },
    })

    const up = toneColor('up', theme), down = toneColor('down', theme)
    const series = chart.addSeries(BaselineSeries, {
      baseValue: { type: 'price', price: 0 },
      topLineColor: up, topFillColor1: light ? 'rgba(5,150,105,0.18)' : 'rgba(16,185,129,0.22)', topFillColor2: 'rgba(0,0,0,0)',
      bottomLineColor: down, bottomFillColor1: 'rgba(0,0,0,0)', bottomFillColor2: light ? 'rgba(220,38,38,0.16)' : 'rgba(239,68,68,0.2)',
      lineWidth: 2, priceFormat: fmt, lastValueVisible: false, priceLineVisible: false,
    })
    series.setData(points.map(p => (p.return_pct != null && Number.isFinite(p.return_pct)
      ? { time: p.date as Time, value: p.return_pct }
      // 값이 없는 날(보유 0 · 계산 불가)은 빈 점 — 선을 끊는다.
      : { time: p.date as Time })))
    // 0% 기준선 — 산 값 그대로인 자리.
    series.createPriceLine({ price: 0, color: light ? '#cbd5e1' : '#334155', lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: '' })

    // 보이는 구간 안의 거래일만
    const first = points[0].date, last = points[points.length - 1].date
    const byDay = tradesByDate(trades)
    const days = [...byDay.keys()].filter(d => d >= first && d <= last).sort()
    const lines = new TradeDayLines(days, light ? 'rgba(100,116,139,0.55)' : 'rgba(148,163,184,0.42)')
    series.attachPrimitive(lines)

    const hasValue = new Set(points.filter(p => p.return_pct != null && Number.isFinite(p.return_pct)).map(p => p.date))
    const markers: SeriesMarker<Time>[] = days.filter(d => hasValue.has(d)).map(d => ({
      time: d as Time, position: 'inBar', shape: 'circle', size: 1, color: TRADE_DAY_COLOR[tradeDayKind(byDay.get(d)!)],
    }))
    // 마지막 점이 시간외 **체결가**면 그 점에 '시간외 가격' (운영자 결정 O-3). 서버가 값의 출처로 정한다.
    const lastPt = points[points.length - 1]
    const lastExt = afterHoursLabel(lastPt?.session)
    if (lastPt && lastExt && hasValue.has(lastPt.date)) {
      markers.push({ time: lastPt.date as Time, position: 'aboveBar', shape: 'circle', size: 0.5, color: '#f59e0b', text: lastExt.text })
      chart.timeScale().applyOptions({ fixRightEdge: false, rightOffset: 8 })
    }
    createSeriesMarkers(series, markers)
    chart.timeScale().fitContent()

    // ── 툴팁 ────────────────────────────────────────────────────────────
    const byDate = new Map(points.map(p => [p.date, p]))
    const tipTone = (t: Parameters<typeof toneColor>[0]) => toneColor(t, 'dark')   // 툴팁 바탕은 늘 어둡다
    const render = (day: string, holdLimit: number) => {
      const p = byDate.get(day)
      if (!p) return null
      const s = curvePointSummary(p, market)
      let h = `<div style="display:flex;justify-content:space-between;gap:12px;margin-bottom:4px">` +
        `<span style="color:#cbd5e1;font-size:11px">${esc(s.date)}</span>` +
        `<span style="font-family:monospace;font-weight:700;color:${tipTone(s.tone)}">${esc(s.pct)}</span></div>`
      const ext = afterHoursLabel(p.session)
      if (ext) h += `<div style="color:#f59e0b;font-size:10px;margin-bottom:4px">${esc(ext.text)} · ${p.session === 'pre' ? '장 시작 전' : '장 마감 뒤'} 체결 (정규장 종가 아님)</div>`
      if (!s.held) {
        h += `<div style="font-size:10px;color:#94a3b8">이날은 보유 종목이 없어요</div>`
      } else if (s.value || s.cost) {
        h += `<div style="display:flex;justify-content:space-between;gap:12px;font-size:10px;color:#94a3b8">` +
          `<span>평가액 <b style="font-family:monospace;color:#e2e8f0">${esc(s.value ?? '—')}</b></span>` +
          `<span>매입원가 <b style="font-family:monospace;color:#e2e8f0">${esc(s.cost ?? '—')}</b></span></div>`
      }
      // 그날 보유 종목별 — 이름 · 평가손익률 · 평가액 · 비중 (평가액 큰 순)
      const hold = pointHoldingLines(p, holdingTickers, market, nameOf, { limit: holdLimit })
      if (hold.lines.length) {
        h += `<div data-testid="tip-holdings" style="margin-top:6px;padding-top:6px;border-top:1px solid #1e2d40">` +
          `<div style="display:flex;justify-content:space-between;font-size:10px;color:#94a3b8;margin-bottom:2px">` +
          `<span>보유 종목 ${hold.total}</span><span>수익률 · 평가액 · 비중</span></div>` +
          `<div style="display:grid;grid-template-columns:minmax(0,1fr) auto auto auto;column-gap:8px;row-gap:1px;align-items:baseline">` +
          hold.lines.map(l =>
            `<span style="font-size:11px;color:#e2e8f0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(l.name)}</span>` +
            `<span style="font-family:monospace;font-size:11px;font-weight:700;text-align:right;color:${tipTone(l.tone)}">${esc(l.pct)}</span>` +
            `<span style="font-family:monospace;font-size:10px;text-align:right;color:#cbd5e1;white-space:nowrap">${esc(l.value)}${l.atCost ? '<span style="color:#64748b"> 원가</span>' : ''}</span>` +
            `<span style="font-family:monospace;font-size:10px;text-align:right;color:#94a3b8">${esc(l.weight)}</span>`,
          ).join('') + `</div>` +
          (hold.more ? `<div style="font-size:10px;color:#94a3b8;margin-top:2px">외 ${hold.more}종목</div>` : '') +
          `</div>`
      }
      const list = byDay.get(day)
      if (list?.length) {
        h += `<div style="margin-top:6px;padding-top:6px;border-top:1px solid #1e2d40">` +
          `<div style="font-size:10px;color:#94a3b8;margin-bottom:2px">이날 거래 ${list.length}건</div>` +
          tradeLines(list, market, nameOf).map(l => {
            const c = l.side === 'BUY' ? '#10b981' : '#ef4444'
            return `<div style="margin-top:4px">` +
              `<div style="display:flex;justify-content:space-between;gap:10px">` +
              `<span style="color:${c};white-space:nowrap"><span style="font-size:9px">${l.side === 'BUY' ? '▲' : '▼'}</span> ` +
              `<b style="font-size:11px;color:#e2e8f0">${esc(l.name)}</b> <span style="font-size:10px">${l.sideLabel}</span></span>` +
              `<span style="font-family:monospace;font-size:11px;color:#e2e8f0;white-space:nowrap">${esc(l.amount)}</span></div>` +
              `<div style="font-family:monospace;font-size:10px;color:#94a3b8">${esc(l.qtyPrice)}${l.when ? ` · ${esc(l.when)}` : ''}</div>` +
              (l.realized
                ? `<div style="font-size:10px;color:#94a3b8">실현 <b style="font-family:monospace;color:${tipTone(l.realized.tone)}">${esc(l.realized.text)}</b></div>`
                : '') +
              `</div>`
          }).join('') + `</div>`
      }
      return h
    }
    const hide = () => { const el = tipRef.current; if (el) el.style.display = 'none' }
    /** 지금 화면의 봉 간격(px) — 확대·이동·기간 칩에 따라 바뀐다. 옵션의 barSpacing 은 fitContent·확대를
     *  따라가지 않아(5.2.1) 좌표로 잰다. */
    const barPx = () => {
      const ts = chart.timeScale()
      const a = ts.logicalToCoordinate(0 as Logical), b = ts.logicalToCoordinate(1 as Logical)
      return a != null && b != null ? Math.abs(b - a) : null
    }
    /** 커서·손가락 x 근처(`snapTolerance`)의 거래일이 있으면 그날, 없으면 커서가 가리키는 날. */
    const pick = (time: Time | undefined, x: number, touch: boolean) =>
      nearestTradeDay(x, lines.coordinates(), snapTolerance(barPx(), touch)) ?? (time != null ? String(time) : null)
    // 값이 없는 날(보유 0)은 선에 붙을 점이 없어 가로선이 마우스 높이로 돌아간다 — 그날은 가로선·축 글자를 숨긴다.
    let horzOn = true
    const setHorz = (on: boolean) => {
      if (on === horzOn) return
      horzOn = on
      chart.applyOptions({ crosshair: { horzLine: { visible: on, labelVisible: on } } })
    }
    const place = (el: HTMLDivElement, x: number, y: number) => {
      const W = host.clientWidth, H = host.clientHeight
      const tw = el.offsetWidth, th = el.offsetHeight
      let left = x + 14, top = y + 14
      if (left + tw > W) left = Math.max(0, x - tw - 14)
      if (top + th > H) top = Math.max(0, H - th)
      el.style.left = `${left}px`; el.style.top = `${top}px`
    }
    const show = (day: string | null, x: number, y: number) => {
      const el = tipRef.current
      if (!el || !day) { hide(); return }
      // 보유 종목 줄은 툴팁이 차트 높이를 넘지 않을 만큼만 — 거래가 겹친 날 아래 표를 덮지 않게.
      // 최소 2줄은 남기고 나머지는 '외 k종목'. (휴대폰은 툴팁 대신 아래 칸 — 전부 보인다.)
      let limit: number = TIP_HOLDINGS_LIMIT.desktop
      let html = render(day, limit)
      if (!html) { hide(); return }
      el.innerHTML = html
      el.style.display = 'block'
      while (limit > 2 && el.offsetHeight > host.clientHeight - 8) {
        limit -= 1
        el.innerHTML = html = render(day, limit) ?? html
      }
      place(el, x, y)
    }

    const onMove = (p: MouseEventParams<Time>) => {
      if (compact) return   // 휴대폰은 톡(onTap)으로만 — 끌어서 옮기는 손가락이 툴팁을 흔들지 않게
      if (!p.point || p.time == null) { hide(); return }
      const day = pick(p.time, p.point.x, false)
      setHorz(day != null && hasValue.has(day))
      show(day, p.point.x, p.point.y)
    }
    chart.subscribeCrosshairMove(onMove)
    // 휴대폰: 한 번 톡 치면 그날(근처에 거래일이 있으면 그 거래일)에 십자선을 세우고 아래 칸을 연다.
    // 라이브러리 기본은 길게 눌러야 십자선이 나와 값을 읽는 법을 알 수 없다 (TechLwcChart 와 같은 처리).
    const mark = (day: string) => {
      const v = byDate.get(day)?.return_pct
      if (v != null && Number.isFinite(v)) chart.setCrosshairPosition(v, day as Time, series)
      else chart.clearCrosshairPosition()
    }
    clearCrosshairRef.current = () => chart.clearCrosshairPosition()
    const onTap = (p: MouseEventParams<Time>) => {
      if (!compact) return
      const day = p.point ? pick(p.time, p.point.x, true) : null
      if (!day || !byDate.has(day) || day === pickedRef.current) {
        setPicked(null); chart.clearCrosshairPosition(); return
      }
      setPicked(day)
      mark(day)
    }
    chart.subscribeClick(onTap)
    // 차트를 다시 만들면(테마·기간 칩) 열린 날을 이어 표시한다 — 그 날이 구간 밖이면 닫는다.
    const keep = pickedRef.current
    if (compact && keep && byDate.has(keep)) mark(keep)
    else if (keep) setPicked(null)
    const onLeave = () => { if (!compact) hide() }
    host.addEventListener('mouseleave', onLeave)
    const onDbl = () => chart.timeScale().fitContent()
    host.addEventListener('dblclick', onDbl)

    return () => {
      clearCrosshairRef.current = null
      host.removeEventListener('mouseleave', onLeave)
      host.removeEventListener('dblclick', onDbl)
      chart.unsubscribeClick(onTap)
      chart.unsubscribeCrosshairMove(onMove)
      chart.remove()
    }
  }, [points, trades, holdingTickers, market, nameOf, theme, compact])

  const pickedPoint = useMemo(
    () => (compact && picked ? points.find(p => p.date === picked) ?? null : null), [compact, picked, points])
  const pickedTrades = useMemo(
    () => (pickedPoint ? tradesByDate(trades).get(pickedPoint.date) ?? [] : []), [pickedPoint, trades])

  return (
    <>
      <div style={{ position: 'relative', width: '100%', height }}>
        <div ref={hostRef} data-testid="holding-return-chart" style={{ position: 'absolute', inset: 0 }} />
        <div ref={tipRef} data-testid="holding-return-tip" style={{
          position: 'absolute', display: 'none', zIndex: 5, pointerEvents: 'none',
          background: '#0b1220', border: '1px solid #1e2d40', borderRadius: 4,
          padding: '8px 10px', fontSize: 12, minWidth: 190, maxWidth: 320,
        }} />
      </div>
      {pickedPoint && (
        <HoldingDayPanel point={pickedPoint} trades={pickedTrades} holdingTickers={holdingTickers}
          market={market} nameOf={nameOf} theme={theme} onClose={closePanel} />
      )}
    </>
  )
}

/** 휴대폰 — 톡 친 날의 상세: 수익률 · 평가액/원가 · 보유 종목 전부 · 그날 거래. 데스크탑 툴팁과 같은 함수로 만든다. */
function HoldingDayPanel({ point, trades, holdingTickers, market, nameOf, theme, onClose }: {
  point: EquityCurvePoint
  trades: readonly EquityCurveTrade[]
  holdingTickers: EquityCurve['holding_tickers'] | undefined
  market: Market
  nameOf: (ticker: string) => string
  theme: 'light' | 'dark'
  onClose: () => void
}) {
  const s = curvePointSummary(point, market)
  const ext = afterHoursLabel(point.session)
  const hold = pointHoldingLines(point, holdingTickers, market, nameOf, { compactMoney: true })
  const amber = theme === 'light' ? '#b45309' : '#f59e0b'
  const tone = (t: Parameters<typeof toneColor>[0]) => toneColor(t, theme)
  return (
    <ChartDetailPanel testId="holding-day-panel" onClose={onClose} framed={false}
      title={<span className="text-[13px] font-bold text-[#e2e8f0] whitespace-nowrap">{s.date}</span>}
      aside={<span className="font-mono text-[14px] font-bold tabular-nums" style={{ color: tone(s.tone) }}>{s.pct}</span>}>
      {ext && (
        <div className="text-[11px]" style={{ color: amber }}>
          {ext.text} · {point.session === 'pre' ? '장 시작 전' : '장 마감 뒤'} 체결 (정규장 종가 아님)
        </div>
      )}
      {!s.held ? (
        <div className="text-[12px] text-[#94a3b8]">이날은 보유 종목이 없어요</div>
      ) : (s.value || s.cost) && (
        <div className="flex flex-nowrap justify-between gap-3 text-[11px] text-[#94a3b8]">
          <span>평가액 <b className="font-mono text-[#e2e8f0]">{s.value ?? '—'}</b></span>
          <span>매입원가 <b className="font-mono text-[#e2e8f0]">{s.cost ?? '—'}</b></span>
        </div>
      )}
      {hold.lines.length > 0 && (
        <div data-testid="day-holdings" className="mt-2 border-t border-[#1e2d40] pt-1.5">
          <div className="mb-0.5 flex justify-between text-[11px] text-[#94a3b8]">
            <span>보유 종목 {hold.total}</span><span>수익률 · 평가액 · 비중</span>
          </div>
          <div className="grid grid-cols-[minmax(0,1fr)_auto_auto_auto] items-baseline gap-x-2 gap-y-0.5">
            {hold.lines.map(l => [
              <span key={`${l.ticker}-n`} className="truncate text-[12px] text-[#e2e8f0]">{l.name}</span>,
              <span key={`${l.ticker}-p`} className="text-right font-mono text-[12px] font-bold tabular-nums" style={{ color: tone(l.tone) }}>{l.pct}</span>,
              <span key={`${l.ticker}-v`} className="whitespace-nowrap text-right font-mono text-[11px] tabular-nums text-[#cbd5e1]">
                {l.value}{l.atCost && <span className="text-[#64748b]"> 원가</span>}
              </span>,
              <span key={`${l.ticker}-w`} className="text-right font-mono text-[11px] tabular-nums text-[#94a3b8]">{l.weight}</span>,
            ])}
          </div>
        </div>
      )}
      {trades.length > 0 && (
        <div data-testid="day-trades" className="mt-2 border-t border-[#1e2d40] pt-1.5">
          <div className="text-[11px] text-[#94a3b8]">이날 거래 {trades.length}건</div>
          {tradeLines(trades, market, nameOf).map((l, i) => (
            <div key={i} className="mt-1.5">
              <div className="flex flex-nowrap justify-between gap-2.5">
                <span className="min-w-0 truncate" style={{ color: tone(l.side === 'BUY' ? 'up' : 'down') }}>
                  <span className="text-[9px]">{l.side === 'BUY' ? '▲' : '▼'}</span>{' '}
                  <b className="text-[12px] text-[#e2e8f0]">{l.name}</b> <span className="text-[11px]">{l.sideLabel}</span>
                </span>
                <span className="whitespace-nowrap font-mono text-[12px] tabular-nums text-[#e2e8f0]">{l.amount}</span>
              </div>
              <div className="font-mono text-[11px] text-[#94a3b8]">{l.qtyPrice}{l.when ? ` · ${l.when}` : ''}</div>
              {l.realized && (
                <div className="text-[11px] text-[#94a3b8]">
                  실현 <b className="font-mono" style={{ color: tone(l.realized.tone) }}>{l.realized.text}</b>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </ChartDetailPanel>
  )
}
