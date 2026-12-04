/**
 * components/LightweightDailyChart.tsx
 * ────────────────────────────────────
 * 일봉 차트 — TradingView lightweight-charts (v5).
 * https://github.com/tradingview/lightweight-charts
 *
 * 미국 종목은 TradingView 위젯(TradingViewChart.tsx)을 쓰지만 그 위젯은 KRX
 * 시세를 표시하지 않는다. 한국 종목은 **우리가 이미 받아 둔 일봉**
 * (`/api/ticker/{t}/detail` 의 ohlcv — 이평선·볼린저·스토캐스틱까지 서버가
 * 계산해 준다)을 같은 회사의 렌더링 엔진으로 그려 겉모습을 맞춘다.
 * 데이터는 그대로이고 그리는 쪽만 바뀐다.
 *
 * 위젯과 다른 점: 지표 메뉴·그리기 도구·분봉은 없다. lightweight-charts 는
 * 그리기 엔진이라 그런 UI 를 주지 않는다. 지표 켜고 끄기는 모달의 MA/BB 버튼이,
 * 기간은 모달의 기간 버튼이 맡는다.
 *
 * 라이선스(Apache-2.0)는 사용자에게 보이는 페이지에 https://www.tradingview.com/
 * 링크를 요구한다. `attributionLogo`(기본 true)가 차트 위에 그 링크를 그리므로
 * 끄지 않는다.
 */
import { useEffect, useRef } from 'react'
import {
  createChart, CandlestickSeries, HistogramSeries, LineSeries, LineStyle, ColorType,
  type IChartApi, type ISeriesApi, type MouseEventParams, type Time,
} from 'lightweight-charts'
import type { OHLCVPoint } from '@/types'
import { MA_PERIODS, type ChartOverlays } from '@/lib/chartProvider'
import { signedPct } from '@/lib/pct'
import {
  formatAxisTicks, formatUnitPrice, positiveBottomMargin, seriesExtent, type PriceUnit,
} from '@/lib/priceAxis'

export type DailyChartPalette = {
  bg: string; grid: string; text: string; muted: string; border: string
  up: string; down: string; volUp: string; volDn: string
  ma20: string; ma50: string; ma200: string; bb: string
  stochK: string; stochD: string
}

type Props = {
  ohlcv: OHLCVPoint[]
  /** 가격 표기 단위. 티커에서 정한다 — 화면의 시장 설정이 아니다 (lib/priceAxis
   *  `priceUnitOf`). 지수는 'INDEX' — 통화 기호 없이 적는다 (Q-15). */
  unit: PriceUnit
  palette: DailyChartPalette
  /** 겹쳐 그릴 지표 — 이평선은 기간마다 따로 켠다. 스토캐스틱은 항상 나온다. */
  overlays: ChartOverlays
  /** 마지막 봉이 장중 부분 봉이면 그 날짜 — 범례에 '장중' 을 붙인다. */
  liveDate?: string | null
  /** 최신 시세를 받지 못했으면 true — 범례에 그 사실을 적는다. */
  stale?: boolean
  /** stale 일 때 받지 못한 세션 날짜 — 있으면 범례가 "11-24 세션 일봉을 아직 받지 못해" 라고
   *  무엇이 빠졌는지까지 적는다 (ISSUES R-1: 막 끝난 한국 세션이 몇 시간씩 일봉에 없다). */
  missingDate?: string | null
  /** 범례 끝에 붙이는 작은 표지 (예: '수정주가' — ISSUES D-2). 마우스를 올리면 `badgeTitle`.
   *  문자열로 받는다 — 객체면 부모가 렌더할 때마다 새 값이라 차트가 매번 다시 만들어진다. */
  badgeText?: string | null
  badgeTitle?: string
  /** 범례 자리. 'overlay'(기본) 는 차트 왼쪽 위에 겹쳐 그린다. 'strip' 은 차트 **위의 띠**로
   *  뺀다 — 휴대폰 폭에서 겹친 범례가 두세 줄로 접혀 캔들과 고점을 덮었다 (모바일 점검 td-9). */
  legendMode?: 'overlay' | 'strip'
}

// 가격 패널 위 여백(높이 비율). 아래 여백은 0 밑의 눈금이 생기지 않는 만큼만 준다.
const TOP_MARGIN = 0.1
const BOTTOM_MARGIN = 0.1
const esc = (s: string) => s.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]!))

// 값이 없는 칸(이평선 초반 등)은 점을 찍지 않는다. 0 으로 채우면 선이
// 바닥으로 꺾여 '가격 0' 이라는 거짓 값이 그려진다 (CLAUDE.md §1.3(a)).
const line = (rows: OHLCVPoint[], key: keyof OHLCVPoint) =>
  rows.flatMap(r => {
    const v = r[key]
    return typeof v === 'number' && Number.isFinite(v) ? [{ time: r.date as Time, value: v }] : []
  })

export default function LightweightDailyChart({ ohlcv, unit, palette: P, overlays, liveDate, stale, missingDate, badgeText, badgeTitle = '', legendMode = 'overlay' }: Props) {
  const strip = legendMode === 'strip'
  const hostRef   = useRef<HTMLDivElement>(null)
  const legendRef = useRef<HTMLDivElement>(null)
  const chartRef  = useRef<IChartApi | null>(null)
  // MA/BB 를 켜고 끌 때 차트를 새로 만들지 않는다 — 새로 만들면 확대·이동해 둔
  // 범위가 처음으로 돌아간다. 선만 숨긴다 (아래 두 번째 effect).
  const maRef  = useRef<ISeriesApi<'Line'>[]>([])
  const bbRef  = useRef<ISeriesApi<'Line'>[]>([])
  const overlaysRef = useRef(overlays)
  const repaintRef = useRef<(() => void) | null>(null)
  const fitBottomRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    const host = hostRef.current
    if (!host) return

    // 원화는 소수점이 없다 (호가 단위 1원, §1.4).
    // 축 눈금은 **한 벌을 같은 규칙으로** 적는다 (tickmarksFormatter). 값마다 따로
    // formatAxisPrice 를 부르면 100만을 걸친 축에 `₩120만` 과 `₩800,000` 이 섞였다
    // (SK하이닉스 — Q-15). 십자선·현재가 표지는 값 하나라 정확한 가격으로 적는다.
    const priceFormat = {
      type: 'custom' as const,
      formatter: (v: number) => formatUnitPrice(v, unit),
      tickmarksFormatter: (vs: number[]) => formatAxisTicks(vs, unit),
      minMove: unit === 'KR' ? 1 : 0.01,
    }

    const chart = createChart(host, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: P.bg },
        textColor: P.muted,
        fontSize: 11,
        panes: { separatorColor: P.border, separatorHoverColor: P.border, enableResize: false },
      },
      localization: { locale: 'ko-KR' },
      grid: { vertLines: { color: P.grid }, horzLines: { color: P.grid } },
      rightPriceScale: { borderColor: P.border },
      timeScale: { borderColor: P.border, rightOffset: 3 },
      crosshair: { mode: 0 },   // Normal — 위젯처럼 십자선이 커서를 그대로 따라간다
      // 세로 터치 드래그는 페이지(모달) 스크롤로 넘긴다 — 기본값이면 휴대폰에서 차트 위
      // 세로 스와이프가 막혀 아래 패널로 내려갈 수 없다.
      handleScroll: { vertTouchDrag: false },
    })
    chartRef.current = chart

    // ── 0번 패널: 캔들 + 볼린저 + 이평선 ─────────────────────────────────
    const candle = chart.addSeries(CandlestickSeries, {
      upColor: P.up, downColor: P.down, borderUpColor: P.up, borderDownColor: P.down,
      wickUpColor: P.up, wickDownColor: P.down, priceFormat,
    })
    candle.setData(ohlcv.map(r => ({
      time: r.date as Time, open: r.open, high: r.high, low: r.low, close: r.close,
    })))

    const overlay = (color: string, width: 1 | 2, style: LineStyle = LineStyle.Solid) => ({
      color, lineWidth: width, lineStyle: style, priceFormat,
      lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false,
    })
    const add = (color: string, style: LineStyle, key: keyof OHLCVPoint) => {
      const sr = chart.addSeries(LineSeries, overlay(color, 1, style))
      sr.setData(line(ohlcv, key))
      return sr
    }
    bbRef.current = [
      add(P.bb, LineStyle.Dashed, 'bb_upper'),
      add(P.bb, LineStyle.Dotted, 'bb_mid'),
      add(P.bb, LineStyle.Dashed, 'bb_lower'),
    ]
    maRef.current = [
      add(P.ma20, LineStyle.Solid, 'ma20'),
      add(P.ma50, LineStyle.Solid, 'ma50'),
      add(P.ma200, LineStyle.Solid, 'ma200'),
    ]

    // ── 1번 패널: 거래량 ─────────────────────────────────────────────────
    const vol = chart.addSeries(HistogramSeries, {
      priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false,
    }, 1)
    // 거래량을 모르는 봉(null — 막 끝난 한국 세션을 메타·5분봉으로 만든 봉)은 막대를 그리지
    // 않는다(빈 칸). 0 으로 그리면 '거래 없음' 이라는 거짓 관측이 된다 (§2.3).
    vol.setData(ohlcv.map(r => (r.volume == null
      ? { time: r.date as Time }
      : { time: r.date as Time, value: r.volume, color: r.close >= r.open ? P.volUp : P.volDn })))

    // ── 2번 패널: 스토캐스틱(14,3,3) ──────────────────────────────────────
    const stochFmt = { type: 'price' as const, precision: 0, minMove: 1 }
    // 축을 0~100 으로 고정한다. 자동 맞춤에 맡기면 위아래 여백 때문에 120 까지 잡혀
    // 80/20 기준선의 위치가 종목마다 달라 보인다.
    const stochScale = () => ({ priceRange: { minValue: 0, maxValue: 100 } })
    const k = chart.addSeries(LineSeries, {
      color: P.stochK, lineWidth: 1, priceFormat: stochFmt, lastValueVisible: false, priceLineVisible: false,
      autoscaleInfoProvider: stochScale,
    }, 2)
    k.setData(line(ohlcv, 'stoch_k'))
    // 기본 여백(위 20%)이 남아 있으면 범위를 고정해도 120 눈금이 그려진다.
    k.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.05 } })
    chart.addSeries(LineSeries, {
      color: P.stochD, lineWidth: 1, lineStyle: LineStyle.Dashed, priceFormat: stochFmt,
      lastValueVisible: false, priceLineVisible: false, autoscaleInfoProvider: stochScale,
    }, 2).setData(line(ohlcv, 'stoch_d'))
    for (const [price, color] of [[80, P.down], [20, P.up]] as const) {
      k.createPriceLine({ price, color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false })
    }

    // ── 가격 패널 아래 여백 — 축 바닥이 0 밑으로 가지 않게 (Q-15) ─────────
    // 자동 맞춤의 아래 여백은 가격 범위에 비례한다. NVDA 5년($10 → $200)처럼 범위가
    // 최소값보다 훨씬 크면 축에 음수 가격 눈금이 생긴다. 보이는 지표까지 포함한
    // 최소·최대로 여백을 줄인다 (lib/priceAxis positiveBottomMargin).
    const fitBottom = () => {
      const on = overlaysRef.current
      const keys: (keyof OHLCVPoint)[] = ['low', 'high']
      if (on.bb) keys.push('bb_upper', 'bb_mid', 'bb_lower')
      if (on.ma[20]) keys.push('ma20')
      if (on.ma[50]) keys.push('ma50')
      if (on.ma[200]) keys.push('ma200')
      const ext = seriesExtent(ohlcv, keys)
      candle.priceScale().applyOptions({ scaleMargins: {
        top: TOP_MARGIN,
        bottom: ext ? positiveBottomMargin(ext.min, ext.max, TOP_MARGIN, BOTTOM_MARGIN) : BOTTOM_MARGIN,
      } })
    }

    const panes = chart.panes()
    panes[0]?.setStretchFactor(0.62)
    panes[1]?.setStretchFactor(0.16)
    panes[2]?.setStretchFactor(0.22)

    // ── 범례 (위젯처럼 커서 위치의 시가·고가·저가·종가) ──────────────────
    // React 상태로 두면 마우스 이동마다 모달 전체가 다시 그려진다. DOM 을 직접 고친다.
    const byDate = new Map(ohlcv.map((r, i) => [r.date, i]))
    const paint = (i: number) => {
      const el = legendRef.current
      const r = ohlcv[i]
      if (!el || !r) return
      // 바로 앞 봉과의 변동률 — 그 사이 세션이 빠졌으면(missingDate 가 두 봉 사이) 두 세션 변동이라
      // 하루 등락처럼 적지 않는다 (서버 `_day_change` 와 같은 규칙, 2026-11-25 검토 correctness:1).
      const gap = i > 0 && !!missingDate && ohlcv[i - 1].date < missingDate && missingDate < r.date
      const prev = i > 0 && !gap ? ohlcv[i - 1].close : null
      const chg = prev ? (r.close - prev) / prev * 100 : null
      const c = r.close >= r.open ? P.up : P.down
      const f = (v: number) => formatUnitPrice(v, unit)
      const ma = (label: string, v: number | null, color: string) =>
        v == null ? '' : `<span style="color:${color};margin-right:10px">${label} ${f(v)}</span>`
      const kv = (k: string, v: number) => ` <span style="color:${P.muted}${strip ? ';margin-right:3px' : ''}">${k}</span><span style="color:${c}">${f(v)}</span>`
      const head =
        `<span style="color:${P.muted}">${r.date}</span>` +
        (r.date === liveDate ? ` <span style="color:${P.ma20}">장중</span>` : '')
      const change = chg == null ? '' : ` <span style="color:${c}">(${signedPct(chg, 2)})</span>`
      const badge = badgeText ? ` <span title="${esc(badgeTitle)}" style="margin-left:6px;padding:0 4px;border:1px solid ${P.border};border-radius:3px;color:${P.muted};font-size:${strip ? 11 : 10}px;pointer-events:auto;cursor:help">${esc(badgeText)}</span>` : ''
      // 띠 모드는 마지막 봉에만 붙이던 '받지 못함' 문장을 늘 보여 준다 — 손가락으로 차트를
      // 훑을 때마다 문장이 나타났다 사라지면 띠 높이가 바뀌어 차트가 위아래로 흔들린다.
      // 문장은 데이터 전체(마지막 봉)에 관한 것이라 마지막 봉 날짜로 적는다.
      const lastDate = ohlcv[ohlcv.length - 1].date
      const staleDate = strip ? lastDate : r.date
      const staleMsg = stale && (strip || i === ohlcv.length - 1)
        ? `<div style="color:${P.ma20}">${missingDate && missingDate > staleDate
            ? `${esc(missingDate)} 세션 일봉을 아직 받지 못해 ${staleDate} 까지 표시합니다`
            : missingDate
              ? `${esc(missingDate)} 세션 일봉을 받지 못해 그 날 봉이 비어 있습니다`
              : `최신 시세를 받지 못해 ${staleDate} 까지 표시합니다`}</div>` : ''
      const maLine = (() => {
        const on = overlaysRef.current.ma
        const parts = (on[20] ? ma('MA20', r.ma20, P.ma20) : '') + (on[50] ? ma('MA50', r.ma50, P.ma50) : '')
                    + (on[200] ? ma('MA200', r.ma200, P.ma200) : '')
        return parts ? `<div>${parts}</div>` : ''
      })()
      if (strip) {
        // 띠: 1줄 날짜·종가·등락, 2줄 시가·고가·저가, 3줄 이평선. 줄 수가 고정이고 각 줄은
        // 한 줄로 고정(넘치면 말줄임)이라 커서를 옮겨도, MA 를 켜고 꺼도 띠 높이가 그대로다.
        // 예전에는 이평선 줄이 값이 있을 때만 생겨 초반 봉(MA 값 없음)으로 손가락을 끌면
        // 띠가 17px 줄며 차트가 손가락 밑에서 튀었다 (모바일 검증 td-9b).
        const one = 'white-space:nowrap;overflow:hidden;text-overflow:ellipsis'
        const on = overlaysRef.current.ma
        const cells = ([[20, r.ma20, P.ma20], [50, r.ma50, P.ma50], [200, r.ma200, P.ma200]] as const)
          .filter(([p]) => on[p])
        // 값이 없는 칸은 '—' (0 이 아니다 — §2.3). 칸마다 폭을 나눠 세 개를 켜도 한 줄이다.
        const maStrip = cells.length
          ? `<div style="display:flex;gap:8px;min-width:0">${cells.map(([p, v, color]) =>
              `<span style="flex:1 1 0;min-width:0;${one};color:${color}">MA${p} ${v == null ? '—' : f(v)}</span>`).join('')}</div>`
          : `<div style="${one};color:${P.muted}">이동평균선 꺼짐</div>`
        el.innerHTML =
          `<div style="${one}">${head}${kv('종', r.close)}${change}${badge}</div>` +
          `<div style="${one}">${kv('시', r.open).slice(1)}${kv('고', r.high)}${kv('저', r.low)}</div>` +
          maStrip + staleMsg
        return
      }
      el.innerHTML =
        `<div>${head}${kv('시', r.open)}${kv('고', r.high)}${kv('저', r.low)}${kv('종', r.close)}${change}${badge}</div>` +
        staleMsg + maLine
    }
    let lastIdx = ohlcv.length - 1
    const onMove = (p: MouseEventParams<Time>) => {
      const i = p.time != null ? byDate.get(String(p.time)) : undefined
      lastIdx = i ?? ohlcv.length - 1
      paint(lastIdx)
    }
    repaintRef.current = () => paint(lastIdx)
    paint(lastIdx)
    chart.subscribeCrosshairMove(onMove)
    chart.timeScale().fitContent()
    fitBottomRef.current = fitBottom
    fitBottom()

    return () => {
      chart.unsubscribeCrosshairMove(onMove)
      chart.remove()
      chartRef.current = null
      maRef.current = []; bbRef.current = []; repaintRef.current = null; fitBottomRef.current = null
    }
    // overlays 는 일부러 뺐다 — 아래 effect 가 선만 숨긴다.
  }, [ohlcv, unit, P, liveDate, stale, missingDate, badgeText, badgeTitle, strip])

  useEffect(() => {
    overlaysRef.current = overlays
    // maRef 는 MA_PERIODS 순서(20·50·200)로 만들어진다.
    maRef.current.forEach((s, i) => s.applyOptions({ visible: overlays.ma[MA_PERIODS[i]] }))
    bbRef.current.forEach(s => s.applyOptions({ visible: overlays.bb }))
    repaintRef.current?.()
    fitBottomRef.current?.()
  }, [overlays, ohlcv, unit, P, badgeText, badgeTitle])

  if (strip) {
    return (
      <div style={{ width: '100%', height: '100%', display: 'flex', flexDirection: 'column' }}>
        <div
          ref={legendRef}
          style={{
            // 세 줄(17px)+위아래 4px+테두리 1px — 첫 그리기 전에도 자리를 잡아 둬 차트가 밀려 내려오지 않는다.
            flexShrink: 0, padding: '4px 10px', minHeight: 3 * 17 + 8 + 1, borderBottom: `1px solid ${P.border}`,
            fontSize: 12, lineHeight: '17px', color: P.text, fontVariantNumeric: 'tabular-nums',
            wordBreak: 'keep-all', pointerEvents: 'none',
          }}
        />
        <div style={{ position: 'relative', flex: 1, minHeight: 0 }}>
          <div ref={hostRef} style={{ position: 'absolute', inset: 0 }} />
        </div>
      </div>
    )
  }

  return (
    <div style={{ position: 'relative', width: '100%', height: '100%' }}>
      <div ref={hostRef} style={{ position: 'absolute', inset: 0 }} />
      <div
        ref={legendRef}
        style={{
          // 오른쪽 가격 축(약 80px) 위로는 넘어가지 않게 — 좁은 화면에서 줄바꿈된다.
          position: 'absolute', top: 6, left: 10, right: 84, zIndex: 3, pointerEvents: 'none',
          fontSize: 11, lineHeight: '16px', color: P.text, fontVariantNumeric: 'tabular-nums',
        }}
      />
    </div>
  )
}
