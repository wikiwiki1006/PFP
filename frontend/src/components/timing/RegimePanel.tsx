import { useCallback, useMemo, useState, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ComposedChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Legend,
} from 'recharts'
import { Search, Star } from 'lucide-react'
import { getMarketRegime } from '@/api'
import { COLOR_UP, COLOR_DOWN, COLOR_NEUTRAL, regimeColor, regimeLabel } from './colors'
import AsOfBadge from './AsOfBadge'
import { regimeRangeLabel } from './regimeRange'
import { useTouchDismissTooltip } from '@/lib/useTouchDismissTooltip'
import { getMarket } from '@/lib/market'
import { useMarket } from '@/lib/useMarket'
import type { HoldingsMap } from '@/types'
import { useTickerNames, displayTicker, tickerName } from '@/lib/useTickerNames'
import { indexDisplayName } from '@/lib/indexNames'
import {
  axisTickFormatter, formatUnitPrice, priceDomain, priceUnitOf, roundTicks, type PriceUnit,
} from '@/lib/priceAxis'
import { useTickerSearch } from '@/lib/useTickerSearch'
import { retryUnlessClientError } from '@/lib/queryRetry'
import { stringDetail } from '@/components/serverError'
import SuggestionList from '@/components/SuggestionList'

const YEAR_OPTIONS = [1, 2, 3, 5] as const

// 국면 판단의 기준 지수와 입력 예시는 시장을 따라간다.
// 한국 화면에서 ^GSPC(S&P500) 를 기본으로 보여 주면 시장 구분이 무너진다.
const MARKET_DEFAULTS = {
  US: { index: '^GSPC', hint: '티커 입력 (예: AAPL)' },
  KR: { index: '^KS11', hint: '종목 입력 (예: 삼성전자)' },
} as const

interface RegimePanelProps {
  holdings?: HoldingsMap
}

// 지수(^KS11 · ^GSPC 등)는 **포인트**라 통화가 아니다. 이 패널의 기본 대상이 시장
// 지수라, 종목과 같은 포맷을 쓰면 코스피 2,500 이 '₩2,500' 으로 찍힌다 (§1.4).
// 종목의 통화는 화면 시장이 아니라 티커가 정한다 (§2.4) — lib/priceAxis priceUnitOf.

// 제목에 쓸 이름. 지수는 심볼 사전(^KS11 → 코스피), 종목은 시장별 이름 사전.
// 둘 다 모르면 티커 그대로 — 빈 칸으로 두면 무슨 종목인지 알 수 없다.
const labelFor = (t: string, names: Record<string, string>) => {
  const idx = indexDisplayName(t)
  return idx !== t ? idx : displayTicker(t, names)
}

// 세로축 도메인은 **그려지는 종가**에서 직접 잰다 (ISSUES B-6). recharts 의
// ['auto','auto'] 는 눈금을 둥글리느라 범위를 넓혀 코스피 1년 선이 2,000~10,000 축
// 가운데 눌렸다. 종가의 최소·최대에 3% 여유만 두고, 눈금은 둥근 값으로 직접 고른다
// (lib/priceAxis priceDomain · roundTicks — 페어 차트도 같은 규칙).

function ChartTooltip({ active, payload, label, unit }: any) {
  if (!active || !payload?.length) return null
  const p = payload.find((x: any) => x.value != null)
  if (!p) return null
  const regime = p.payload.regime
  const color = regimeColor(regime)
  return (
    <div className="bg-[#1a2035] border border-[#1e2d40] rounded-lg p-3 text-[11px] shadow-xl">
      <p className="text-[#64748b] mb-1">{label}</p>
      <p className="text-[#e2e8f0] font-mono">{formatUnitPrice(Number(p.payload.price), unit as PriceUnit)}</p>
      <p className="font-bold" style={{ color }}>{regimeLabel(regime)}</p>
    </div>
  )
}

export default function RegimePanel({ holdings = {} }: RegimePanelProps) {
  const market = useMarket()
  const names = useTickerNames()
  const [ticker, setTicker]             = useState<string>(() => MARKET_DEFAULTS[getMarket()].index)
  const [tickerInitialized, setTickerInitialized] = useState(false)
  const [years, setYears]   = useState<1 | 2 | 3 | 5>(1)
  // 입력칸 — 상단 검색과 같은 자동완성·코드 해석 (Q-12). 예전에는 사전 이름과 정확히
  // 같을 때만 풀고 나머지는 입력을 대문자로 보내 `000660`·`삼성` 이 "데이터를 불러올
  // 수 없습니다" 로 끝났다. 고르면 칸을 비운다 — 제목이 고른 종목을 보여 준다.
  const onChoose = useCallback((t: string) => setTicker(t), [])
  // 국면은 지수도 본다 ('코스피' → ^KS11). 다른 칸(페어·매매신호·포트폴리오·최적화)은 종목만 찾는다.
  const search = useTickerSearch({ onChoose, clearOnChoose: true, indices: true })
  const { tooltipActive, onPointerDown, onPointerUp } = useTouchDismissTooltip()

  const holdingTickers = Object.keys(holdings).filter(t => t !== 'CASH')

  // 시장을 바꾸면 이전 시장의 종목을 그대로 두지 않는다.
  // 보유 종목 기준 자동 선택도 다시 하도록 초기화 플래그를 푼다.
  useEffect(() => {
    setTicker(MARKET_DEFAULTS[market].index)
    setTickerInitialized(false)
  }, [market])

  // Set default ticker to the largest holding by cost basis (once, when holdings load)
  useEffect(() => {
    if (tickerInitialized) return
    const entries = Object.entries(holdings).filter(([t]) => t !== 'CASH')
    if (!entries.length) return
    const top = entries.sort(([, a], [, b]) => b.q * b.avg - a.q * a.avg)[0]?.[0]
    if (top) { setTicker(top); setTickerInitialized(true) }
  }, [holdings, tickerInitialized])

  const q = useQuery({
    // 시장을 키에 넣는다 (§2.1) — 요청에는 인터셉터가 market 을 싣지만 캐시는 키로만 갈린다.
    queryKey: ['timing-regime', market, ticker, years],
    queryFn: () => getMarketRegime(ticker, years),
    staleTime: 300_000,
    // 없는 종목(400)을 다시 불러 공급원 한도를 쓰지 않는다 (Q-12).
    retry: retryUnlessClientError,
  })
  const unit = priceUnitOf(q.data?.ticker ?? ticker)

  // Bridge regime transitions so the line is continuous at color-change boundaries.
  // Each point at a regime switch appears in BOTH the exiting and entering series.
  const chartData = useMemo(() => {
    if (!q.data) return []
    const raw = q.data.chart_data
    // 국면이 바뀌는 지점은 양쪽 시리즈에 모두 넣어 선이 끊기지 않게 한다
    return raw.map((p, i) => {
      const prev = i > 0 ? raw[i - 1] : null
      const up   = p.regime === 'Bull',     pUp   = prev?.regime === 'Bull'
      const side = p.regime === 'Sideways', pSide = prev?.regime === 'Sideways'
      const down = p.regime === 'Bear',     pDown = prev?.regime === 'Bear'
      return {
        date:     p.date,
        price:    p.price,
        regime:   p.regime,
        bull:     up   || pUp   ? p.price : null,
        sideways: side || pSide ? p.price : null,
        bear:     down || pDown ? p.price : null,
      }
    })
  }, [q.data])

  const yDomain = useMemo(() => priceDomain(chartData.map(p => p.price)), [chartData])
  const yTicks  = useMemo(() => (yDomain ? roundTicks(yDomain) : undefined), [yDomain])
  // 눈금 한 벌을 같은 표기로 (₩120만 밑에 ₩800,000 이 오지 않게 — Q-15).
  const yTickFmt = useMemo(() => axisTickFormatter(yTicks ?? [], unit), [yTicks, unit])

  const current = q.data?.current_regime
  const currentColor = regimeColor(current ?? '')

  // ER 판정 근거 — 현재 값과 임계값을 함께 보여준다.
  // 휴대폰에서는 차트 아래에 둔다: 위에 두면 설명 문단까지 차트를 한 화면 더 밀어낸다.
  const erBox = (className: string) => {
    const d = q.data
    if (!d || d.current_er == null) return null
    return (
      <div className={`bg-[#060b14] border border-[#1e2d40] rounded px-3 py-2.5 ${className}`}>
        <div className="flex items-center justify-between mb-1.5">
          <span className="text-[10px] text-[#64748b] font-bold tracking-wider uppercase">
            효율성 비율 (ER · {d.window ?? 20}일)
          </span>
          <span className="font-mono text-sm font-bold" style={{ color: currentColor }}>
            {d.current_er.toFixed(3)}
          </span>
        </div>
        {/* 0~1 게이지 + 임계값 마커 */}
        <div className="relative h-1.5 bg-[#1e2d40] rounded-full overflow-hidden">
          <div className="h-full rounded-full transition-all"
            style={{ width: `${Math.min(100, d.current_er * 100)}%`, backgroundColor: currentColor }} />
          {/* 임계값을 모르면 선을 긋지 않는다. 0.3 을 가정해 그리면
              실제로 쓰인 기준과 다른 위치를 보여주게 된다. */}
          {d.threshold != null && (
            <div className="absolute top-0 bottom-0 w-px bg-[#94a3b8]"
              style={{ left: `${d.threshold * 100}%` }} />
          )}
        </div>
        <p className="text-[10px] text-[#4a5568] mt-1.5 leading-relaxed">
          기간 순변동 ÷ 일별 절대변동 합. 1에 가까울수록 한 방향으로 직진, 0에 가까울수록 제자리 등락.
          {d.threshold != null
            ? `임계값 ${d.threshold.toFixed(2)} 미만이면 횡보로 판정합니다.`
            : '판정 임계값을 서버에서 받지 못했습니다.'}
        </p>
      </div>
    )
  }

  return (
    <div className="p-4 space-y-4">
      <div className="text-[11px] text-[#64748b] font-bold tracking-widest uppercase">종목별 시장 상황 — 카우프만 효율성 비율(ER) 추세 판단</div>

      {/* 검색 */}
      <div className="flex flex-nowrap items-center gap-2">
        <div className="relative flex-1 min-w-0">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-[#374151]" />
          <input
            {...search.inputProps}
            placeholder={MARKET_DEFAULTS[market].hint}
            className="w-full h-10 md:h-auto bg-[#060b14] border border-[#1e2d40] rounded pl-8 pr-3 py-2 text-sm text-[#e2e8f0] placeholder:text-[#374151] focus:outline-none focus:border-[#10b981]"
          />
          {/* 목록은 body 로 띄운다 (SuggestionList 주석). 한국은 이름만 보인다. */}
          <SuggestionList {...search.listProps} minWidth={240} />
        </div>
        {/* 누르는 순간 입력칸 포커스를 뺏지 않는다 — blur 가 목록을 닫는 타이머와 경쟁하면
            같은 입력이 Enter 와 다르게 처리된다 (상단 검색과 같은 처리). */}
        <button onMouseDown={e => e.preventDefault()} onClick={() => void search.submit()}
          disabled={search.resolving}
          className="h-10 md:h-auto px-4 md:px-3 py-2 bg-[#10b981]/10 border border-[#10b981]/25 text-[#10b981] text-sm rounded hover:bg-[#10b981]/18 font-bold whitespace-nowrap disabled:opacity-60">
          {search.resolving ? '확인 중…' : '조회'}
        </button>
      </div>

      {/* 보유 종목 즐겨찾기 */}
      {holdingTickers.length > 0 && (
        <div>
          <div className="flex items-center gap-1.5 mb-1.5">
            <Star className="w-3 h-3 text-[#f59e0b]" />
            <span className="text-[10px] text-[#64748b] font-bold tracking-widest uppercase">보유 종목</span>
          </div>
          {/* 휴대폰은 40px 높이·넓은 간격 (손가락). 고정폭 글꼴은 코드일 때만 — 한글 이름에
              쓰면 자간이 벌어진다 (모바일 검수 timing-16). */}
          <div className="flex flex-wrap gap-2 md:gap-1.5">
            {holdingTickers.map(t => (
              <button key={t} onClick={() => setTicker(t)} title={t}
                className={`h-10 md:h-auto px-3 md:px-2.5 py-1 text-[11px] whitespace-nowrap ${tickerName(t, names) ? '' : 'font-mono'} rounded border ${ticker === t ? 'border-[#f59e0b] text-[#f59e0b] bg-[#f59e0b]/10' : 'border-[#1e2d40] text-[#64748b] hover:text-[#94a3b8]'}`}>
                {displayTicker(t, names)}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* 기간 선택 */}
      {/* 휴대폰은 꽉 찬 4칸 버튼 (40px) — 42×36 짜리 작은 버튼이 붙어 있었다 (timing-11). */}
      <div className="flex flex-nowrap items-center gap-1.5">
        <span className="text-[10px] text-[#64748b] font-bold tracking-widest whitespace-nowrap">기간</span>
        {YEAR_OPTIONS.map(y => (
          <button key={y} onClick={() => setYears(y as 1 | 2 | 3 | 5)}
            className={`flex-1 md:flex-none h-10 md:h-auto px-2.5 py-1 text-[11px] font-mono rounded border transition-colors ${years === y ? 'border-[#10b981] text-[#10b981] bg-[#10b981]/10' : 'border-[#1e2d40] text-[#64748b] hover:text-[#94a3b8]'}`}>
            {y}Y
          </button>
        ))}
      </div>

      {q.isLoading && <div className="text-sm text-[#64748b]">로드 중…</div>}
      {/* 서버가 이유를 말하면 그 문장을 쓴다 (Q-12). 없을 때만 일반 문구. */}
      {q.isError && <div className="text-sm text-[#ef4444]">{stringDetail(q.error) ?? `${labelFor(ticker, names)} 데이터를 불러올 수 없습니다.`}</div>}

      {q.data && (
        <>
          <div className="flex flex-wrap items-center gap-3">
            {/* 지수는 이름(코스피)으로 부르고 심볼(^KS11)은 작게 곁들인다 — 야후
                심볼이 제목이면 한국 사용자에게 무슨 지수인지 전해지지 않는다. */}
            <span className="font-bold text-lg text-[#e2e8f0]">{labelFor(q.data.ticker, names)}</span>
            {indexDisplayName(q.data.ticker) !== q.data.ticker && (
              <span className="text-[11px] font-mono text-[#64748b] -ml-1.5">{q.data.ticker}</span>
            )}
            <span className="text-[11px] font-bold px-2 py-1 rounded uppercase tracking-wider" style={{ color: currentColor, backgroundColor: `${currentColor}1a` }}>
              현재 국면: {regimeLabel(current ?? '')}
            </span>
            {/* 국면·차트가 며칠 종가까지인가. 막 끝난 세션이 DB 에 아직 없으면 주황으로
                '세션 미반영' 을 밝힌다 — 예전에는 아무 표시 없이 전 세션에서 끝났다 (R-5). */}
            <span className="ml-auto flex items-center gap-2">
              <AsOfBadge data={q.data} />
              {/* 실제 시작일을 적는다 — '5년 기간 내 비율' 이 2년치 데이터였다 (QA 2026-11-30). */}
              {(() => {
                const r = regimeRangeLabel(years, q.data.period_start, q.data.period_short, q.data.as_of)
                return (
                  <span title={r.title} data-testid="regime-range"
                    className={`text-[10px] ${r.short ? 'text-[#f59e0b]' : 'text-[#374151]'}`}>
                    {r.text}
                  </span>
                )
              })()}
            </span>
          </div>

          {/* 세 칸은 어느 폭에서도 한 줄. `grid-cols-3` 를 쓰면 mobile.css 가 380px 이하에서 1열로
              내려 '21%' 같은 짧은 값 셋이 화면 하나를 세로로 차지했다 (timing-08). */}
          <div className="grid grid-cols-[repeat(3,minmax(0,1fr))] gap-2">
            {(['Bull', 'Sideways', 'Bear'] as const).map(r => {
              const pct = q.data!.regime_pct[r] ?? 0
              return (
                <div key={r} className="bg-[#060b14] border border-[#1e2d40] rounded p-2 md:p-2.5 text-center">
                  <div className="text-[10px] font-bold tracking-wider uppercase" style={{ color: regimeColor(r) }}>
                    {regimeLabel(r)}
                  </div>
                  <div className="text-base md:text-lg font-mono font-bold text-[#e2e8f0]">{pct.toFixed(0)}%</div>
                </div>
              )
            })}
          </div>

          {erBox('hidden md:block')}

          {/* 터치로 짚어 값을 보다가 손을 떼면 팝업이 안 사라지는 문제 — onPointerDown/Up 으로 강제 정리 */}
          {/* 휴대폰: 가로 끌기·두 손가락은 차트(값 읽기)로, 세로만 페이지 스크롤로 (max-md:touch-pan-y).
              지정하지 않으면 가로로 끄는 손가락을 브라우저가 '뒤로 가기' 스와이프로 읽어 화면을 떠났다
              (모바일 검수 2026-11-30, 페어 차트에서 실측). */}
          <div onPointerDown={onPointerDown} onPointerUp={onPointerUp} className="max-md:touch-pan-y">
          <ResponsiveContainer width="100%" height={320}>
            <ComposedChart data={chartData} margin={{ top: 5, right: 10, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#1e2d40" vertical={false} />
              <XAxis dataKey="date" tick={{ fill: '#64748b', fontSize: 10 }} tickLine={false} axisLine={false} minTickGap={50} />
              {/* 예전에는 포맷이 없어 한국 종목 축이 '150000' 처럼 ₩ 도 쉼표도 없이 찍혔다.
                  도메인은 종가 범위로 고정한다(priceDomain). 'auto' 는 눈금을 둥글리느라
                  범위를 넓혀 코스피 선이 축 가운데 띠에 눌렸다 (B-6). */}
              <YAxis tick={{ fill: '#64748b', fontSize: 10 }} tickLine={false} axisLine={false}
                     domain={yDomain ?? ['auto', 'auto']} ticks={yTicks} width={72}
                     tickFormatter={(v: number) => yTickFmt(Number(v))} />
              <Tooltip active={tooltipActive} content={<ChartTooltip unit={unit} />} />
              <Legend wrapperStyle={{ fontSize: '11px', color: '#64748b' }} />
              <Line type="monotone" dataKey="bull"     stroke={COLOR_UP}      strokeWidth={2.5} dot={false} connectNulls={false} name="상승" isAnimationActive={false} />
              <Line type="monotone" dataKey="sideways" stroke={COLOR_NEUTRAL} strokeWidth={2.5} dot={false} connectNulls={false} name="횡보" isAnimationActive={false} />
              <Line type="monotone" dataKey="bear"     stroke={COLOR_DOWN}    strokeWidth={2.5} dot={false} connectNulls={false} name="하락" isAnimationActive={false} />
            </ComposedChart>
          </ResponsiveContainer>
          </div>
          {erBox('md:hidden')}
        </>
      )}
    </div>
  )
}
