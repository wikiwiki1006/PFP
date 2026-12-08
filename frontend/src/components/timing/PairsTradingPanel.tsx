import { useCallback, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ComposedChart, Line, Area, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Legend, ReferenceLine,
} from 'recharts'
import { Star } from 'lucide-react'
import { getPairsAuto } from '@/api'
import { COLOR_DOWN } from './colors'
import AsOfBadge from './AsOfBadge'
import { useTouchDismissTooltip } from '@/lib/useTouchDismissTooltip'
import { useIsMobile } from '@/lib/useIsMobile'
import { cn } from '@/lib/utils'
import type { HoldingsMap } from '@/types'
import { useMarket } from '@/lib/useMarket'
import {
  axisTickFormatter, formatUnitPrice, priceDomain, priceUnitOf, roundTicks, sharedAxisStyles,
  type PriceUnit,
} from '@/lib/priceAxis'
import { toKoSector } from '@/lib/sectors'
import { KR_DART_SOURCE } from '@/lib/dataSources'
import { matchSectorBadges, pairsSectorNote } from './pairsSector'
import { useTickerNames, displayTicker, tickerName } from '@/lib/useTickerNames'
import { useTickerSearch } from '@/lib/useTickerSearch'
import { retryUnlessClientError } from '@/lib/queryRetry'
import { stringDetail } from '@/components/serverError'
import SuggestionList from '@/components/SuggestionList'
import InfoTip from '@/components/InfoTip'

// 주가 비교 차트와 스프레드 차트가 syncId 로 커서를 공유한다(아래 참조) — 어느
// 쪽을 가리켜도 같은 날짜의 두 값을 한 번에 보여줘야 "동일 시점 비교"가 된다.
// 그래서 툴팁도 하나로 합쳐 a/b 가격과 스프레드를 항상 함께 보여준다.
// 가격의 통화는 화면 시장이 아니라 **각 종목의 티커**가 정한다 (§2.4).
function PairsTooltip({ active, payload, label, tickerA, tickerB, unitA, unitB }: any) {
  if (!active || !payload?.length) return null
  const p = payload[0]?.payload
  if (!p) return null
  return (
    <div className="bg-[#1a2035] border border-[#1e2d40] rounded-lg p-3 text-[11px] shadow-xl space-y-1 min-w-[160px]">
      <p className="text-[#64748b] mb-1">{label}</p>
      {p.a != null && <p style={{ color: '#3b82f6' }}>{tickerA}: {formatUnitPrice(Number(p.a), unitA)}</p>}
      {p.b != null && <p style={{ color: '#f59e0b' }}>{tickerB}: {formatUnitPrice(Number(p.b), unitB)}</p>}
      {p.spread != null && (
        <p className="font-mono font-bold" style={{ color: '#8b5cf6' }}>스프레드: {Number(p.spread).toFixed(2)}%p</p>
      )}
    </div>
  )
}

// 휴대폰: 떠 있는 툴팁 대신 가격 차트 바로 위에 고정된 읽기 줄. 스프레드 차트를 짚으면 syncId
// 툴팁이 **위** 가격 차트 안에 떠서, 위 차트가 스크롤로 반쯤 가려지면 날짜·첫 종목 값이 잘리고
// 손가락이 스프레드 값을 덮었다 (모바일 검수 timing-09). 짚은 곳이 없으면 마지막 날.
function PairsReadout({ row, tickerA, tickerB, unitA, unitB }: {
  row: { date: string; a?: number | null; b?: number | null; spread?: number | null } | undefined
  tickerA: string; tickerB: string; unitA: PriceUnit; unitB: PriceUnit
}) {
  if (!row) return null
  return (
    // 탭 줄 바로 아래에 붙는다 (TimingEngine 의 --timing-tabs-h) — 스프레드 차트까지 내려 짚어도 읽힌다.
    <div className="sticky top-[var(--timing-tabs-h,0px)] z-[5] bg-[#0b0f1a] px-1 py-1 text-[12px] leading-[18px] tabular-nums" aria-live="off">
      <div className="flex flex-nowrap items-baseline justify-between gap-2">
        <span className="text-[#64748b] whitespace-nowrap">{row.date}</span>
        <span className="font-mono font-bold whitespace-nowrap" style={{ color: '#8b5cf6' }}>
          스프레드 {row.spread != null ? `${Number(row.spread).toFixed(2)}%p` : '—'}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-3">
        <span className="min-w-0 [word-break:keep-all]" style={{ color: '#3b82f6' }}>
          {tickerA} {row.a != null ? formatUnitPrice(Number(row.a), unitA) : '—'}
        </span>
        <span className="min-w-0 [word-break:keep-all]" style={{ color: '#f59e0b' }}>
          {tickerB} {row.b != null ? formatUnitPrice(Number(row.b), unitB) : '—'}
        </span>
      </div>
    </div>
  )
}

interface PairsTradingPanelProps {
  holdings?: HoldingsMap
}

// 임계값 풀이 (ⓘ). 서버 계산식(롤링 창 길이 등)이 아니라 읽는 법만 쓴다.
// 스프레드 = 두 종목 가격 비율이 최근 평균에서 벌어진 정도(%) — services/trading_signals.pairs_auto_detail.
const THRESHOLD_HELP = (
  <>
    두 종목의 가격 비율이 최근 평균에서 몇 % 벌어졌는지(스프레드)를 보고, 그 차이가 이 값을 넘으면
    '평소보다 많이 벌어졌다'고 표시해요.
    <span className="block mt-1.5">
      아래 스프레드 차트의 빨간 점선이 이 기준이고, 빨간 점은 기준을 넘어선 날이에요. 값을 낮추면 더 자주,
      높이면 크게 벌어졌을 때만 표시돼요.
    </span>
  </>
)

export default function PairsTradingPanel({ holdings = {} }: PairsTradingPanelProps) {
  const market = useMarket()
  const names = useTickerNames()
  // 프리셋으로 채운 칸의 글자와 그 티커. 사용자가 글자를 고치면 더는 쓰지 않는다.
  const [picked, setPicked]                 = useState<{ text: string; ticker: string } | null>(null)
  const [thresholdInput, setThresholdInput] = useState('5')
  const [ticker, setTicker]                 = useState<string | null>(null)
  const [threshold, setThreshold]           = useState(5)
  const [selectedPair, setSelectedPair]     = useState<string | null>(null)
  const { tooltipActive, onPointerDown, onPointerUp } = useTouchDismissTooltip()
  const isMobile = useIsMobile()
  // 휴대폰 읽기 줄이 가리키는 차트 행 (null = 마지막 날)
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const onChartMove = useCallback((st: { activeTooltipIndex?: number } | undefined) => {
    const i = st?.activeTooltipIndex
    if (typeof i === 'number' && i >= 0) setHoverIdx(prev => (prev === i ? prev : i))
  }, [])

  const applyThreshold = () => {
    const th = parseFloat(thresholdInput)
    if (!isNaN(th) && th > 0) setThreshold(th)
  }
  // 기준 종목 입력 — 상단 검색과 같은 자동완성·코드 해석 (Q-12). 예전에는 사전 이름과
  // 정확히 같을 때만 풀고 나머지는 입력을 대문자로 보냈다 — `삼성` 이 그대로 서버에
  // 가서 "삼성 는 현재 선택한 시장의 종목이 아닙니다" 가 났다.
  const onChoose = useCallback((t: string) => {
    setTicker(t); setSelectedPair(null); setPicked(null)
  }, [])
  const search = useTickerSearch({ onChoose })

  const q = useQuery({
    // 시장을 키에 넣는다 (§2.1) — 서버도 pairs_auto::{market} 로 캐시를 가른다.
    queryKey: ['timing-pairs-auto', market, ticker, threshold],
    queryFn: () => getPairsAuto(ticker as string, threshold, 5),
    enabled: !!ticker,
    staleTime: 600_000,
    // 없는 종목·다른 시장 종목(400)을 다시 불러 공급원 한도를 쓰지 않는다 (Q-12).
    retry: retryUnlessClientError,
  })

  // 보유 종목 프리셋 — 평가금액(수량×평단) 큰 순으로 정렬해 자주 쓰는 종목이 앞에 오게 한다
  const holdingTickers = useMemo(
    () => Object.entries(holdings)
      .filter(([t]) => t !== 'CASH')
      .sort(([, a], [, b]) => b.q * b.avg - a.q * a.avg)
      .map(([t]) => t),
    [holdings],
  )

  function submit() {
    // 프리셋으로 채운 이름이 그대로면 그 티커, 아니면 입력칸이 푼다 (목록 · 6자리
    // 코드 · 정확한 이름 · 서버 검색 — lib/suggestions resolveTickerInput).
    // 한국은 코드를 화면에 안 보여 주므로 사용자는 이름으로 칠 수밖에 없다.
    applyThreshold()
    const typed = search.text.trim()
    if (picked && typed === picked.text) { setTicker(picked.ticker); setSelectedPair(null); return }
    void search.submit()
  }

  /** 프리셋 클릭 — 입력창도 함께 채워 현재 선택을 명확히 보여준다.
   *  칸에는 이름(한국)을 넣는다 — 티커를 넣으면 '005930.KS' 가 그대로 보인다. */
  function pickHolding(t: string) {
    const text = displayTicker(t, names)
    search.setText(text)
    setPicked({ text, ticker: t })
    setTicker(t)
    setSelectedPair(null)
    applyThreshold()
  }

  // activePair: user-selected or fallback to best
  const activePair = selectedPair ?? q.data?.best?.ticker ?? null

  // 두 가격축은 데이터 범위로 — recharts 기본값([0, 'auto'])이면 $0/₩0 에서 시작해
  // 두 선이 위쪽에 눌렸다 (Q-15). 눈금 한 벌은 같은 표기로, 통화는 각 종목의 티커로.
  const unitA = priceUnitOf(q.data?.ticker ?? ticker ?? '')
  const unitB = priceUnitOf(activePair ?? '')

  // Pick chart data for the active pair from the new `charts` map
  const activeChart = useMemo(() => {
    if (!q.data || !activePair) return []
    return q.data.charts?.[activePair] ?? q.data.chart ?? []
  }, [q.data, activePair])

  const activeBreaches = useMemo(() => {
    if (!q.data || !activePair) return []
    return q.data.all_breaches?.[activePair] ?? q.data.breaches ?? []
  }, [q.data, activePair])

  const breachDates = useMemo(
    () => new Set(activeBreaches.map(b => b.date)),
    [activeBreaches]
  )

  // 두 축은 **같은 표기**로 적는다 (sharedAxisStyles). 축마다 따로 정하면 한 차트에
  // 왼쪽 삼성전자 `₩100,000`, 오른쪽 SK하이닉스 `₩100만` 이 함께 나왔다.
  const [axisA, axisB] = useMemo(() => {
    const dA = priceDomain(activeChart.map(p => p.a))
    const dB = priceDomain(activeChart.map(p => p.b))
    const ticksA = dA ? roundTicks(dA, 5) : []
    const ticksB = dB ? roundTicks(dB, 5) : []
    const [styleA, styleB] = sharedAxisStyles([
      { values: ticksA, unit: unitA }, { values: ticksB, unit: unitB },
    ])
    return [
      { domain: dA, ticks: ticksA, fmt: axisTickFormatter(ticksA, unitA, styleA) },
      { domain: dB, ticks: ticksB, fmt: axisTickFormatter(ticksB, unitB, styleB) },
    ]
  }, [activeChart, unitA, unitB])

  // 두 차트의 축 폭은 같아야 같은 날짜가 같은 x 에 온다 (아래 syncId 주석). 원화 축은
  // 자리가 길어(₩1,200,000) 고정 폭 34/55 에서 잘렸다 — 가장 긴 눈금 글자로 잰다.
  const longest = Math.max(0, ...[...axisA.ticks.map(axisA.fmt), ...axisB.ticks.map(axisB.fmt)].map(l => l.length))
  const axisWidth = Math.min(isMobile ? 64 : 84, Math.max(isMobile ? 34 : 55, longest * 6.2 + 6))

  return (
    <div className="p-2 md:p-4 space-y-4">
      <div className="text-[11px] text-[#64748b] font-bold tracking-widest uppercase">페어 트레이딩 — 자동 유사종목 탐색</div>

      {/* 입력 */}
      {/* 휴대폰(sm 미만)은 두 줄: 기준 종목을 꽉 채우고, 아래에 임계값 + 탐색.
          한 줄이면 360px 에서 종목 칸이 128px 로 가장 좁았다 (timing-12). */}
      <div className="flex flex-wrap sm:flex-nowrap items-end gap-2">
        <div className="basis-full sm:basis-0 sm:flex-1 min-w-0">
          <label className="text-[11px] text-[#64748b] block mb-1">기준 종목</label>
          <input
            {...search.inputProps}
            onKeyDown={(e) => {
              // 프리셋 이름이 그대로인 칸의 Enter 는 그 티커로 — 나머지는 입력칸 규칙 (목록·코드 해석)
              if (e.key === 'Enter' && !e.nativeEvent.isComposing && picked && search.text.trim() === picked.text) {
                e.preventDefault(); submit(); return
              }
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) applyThreshold()
              search.inputProps.onKeyDown(e)
            }}
            placeholder={market === 'KR' ? "예: 삼성전자" : "예: KO"}
            className="w-full h-10 sm:h-auto bg-[#060b14] border border-[#1e2d40] rounded px-3 py-2 text-sm text-[#e2e8f0] placeholder:text-[#374151] focus:outline-none focus:border-[#10b981]"
          />
          {/* 목록은 body 로 띄운다 (SuggestionList 주석). 한국은 이름만 보인다. */}
          <SuggestionList {...search.listProps} minWidth={240} />
        </div>
        <div className="w-24 sm:w-[120px]">
          <div className="flex items-center gap-2 mb-1">
            <label htmlFor="pairs-threshold" className="text-[11px] text-[#64748b]">임계값 %</label>
            <InfoTip label="임계값 설명" title="임계값" testId="info-pairs-threshold">{THRESHOLD_HELP}</InfoTip>
          </div>
          <input
            id="pairs-threshold"
            type="number"
            inputMode="decimal"
            value={thresholdInput}
            onChange={(e) => setThresholdInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && submit()}
            className="w-full h-10 sm:h-auto bg-[#060b14] border border-[#1e2d40] rounded px-3 py-2 text-sm text-[#e2e8f0] focus:outline-none focus:border-[#10b981]"
          />
        </div>
        {/* 누르는 순간 입력칸 포커스를 뺏지 않는다 (상단 검색과 같은 처리). */}
        <button onMouseDown={e => e.preventDefault()} onClick={submit} disabled={search.resolving}
          className="btn-primary flex-1 sm:flex-none h-10 sm:h-auto px-4 py-2 text-sm whitespace-nowrap">
          {search.resolving ? '확인 중…' : '탐색'}
        </button>
      </div>

      {/* 보유 종목 프리셋 */}
      {holdingTickers.length > 0 && (
        <div>
          <div className="flex items-center gap-1.5 mb-1.5">
            <Star className="w-3 h-3 text-[#f59e0b]" />
            <span className="text-[10px] text-[#64748b] font-bold tracking-widest uppercase">보유 종목</span>
          </div>
          <div className="flex flex-wrap gap-2 md:gap-1.5">
            {holdingTickers.map(t => (
              <button key={t} onClick={() => pickHolding(t)}
                className={`chip h-10 md:h-auto px-3 md:px-2.5 py-1 text-[11px] ${ticker === t ? 'chip-on' : ''}`} title={t}>
                {displayTicker(t, names)}
              </button>
            ))}
          </div>
        </div>
      )}

      {q.isLoading && <div className="text-sm text-[#64748b]">{displayTicker(ticker as string, names)} 유사 종목 탐색 중… (최초 1회, 다소 소요)</div>}
      {/* 서버가 이유를 말하면 그 문장을 쓴다 — "다른 시장 종목" 과 "데이터 없음" 은
          다른 사실이다 (Q-12: 서버는 전자를 말했는데 화면은 후자를 띄웠다). */}
      {q.isError   && <div className="text-sm text-[#ef4444]">{stringDetail(q.error) ?? `${displayTicker(ticker as string, names)}에 대한 데이터를 찾을 수 없습니다.`}</div>}

      {q.data && q.data.best && (
        <>
          {/* 활성 페어 헤더 */}
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-sm text-[#94a3b8]">기준:</span>
            <span className="font-bold text-[#e2e8f0]">{displayTicker(q.data.ticker, names)}</span>
            {q.data.base_sector && q.data.base_sector !== 'Unknown' && (
              <span className="badge badge-muted text-[10px]">
                {toKoSector(q.data.base_sector)}
              </span>
            )}
            <span className="text-[#64748b]">↔</span>
            <span className="font-bold text-[#3b82f6]">{displayTicker(activePair, names)}</span>
            {(() => {
              const m = q.data.matches.find(x => x.ticker === activePair)
              const badge = m ? matchSectorBadges(m, q.data.base_sector) : null
              return m && badge ? (
                <>
                  {badge.sector && (
                    <span className={`badge text-[10px] ${!badge.other ? 'badge-up' : 'badge-muted'}`}>
                      {badge.sector}
                    </span>
                  )}
                  {/* 같은 섹터 후보가 모자라 채운 종목 (Q-13) */}
                  {badge.other && (
                    <span className="badge badge-warn text-[10px]">
                      {badge.other}
                    </span>
                  )}
                  <span className="text-[11px] text-[#64748b]">
                    변동성 유사도 {m.correlation.toFixed(3)}
                  </span>
                </>
              ) : null
            })()}
            {/* 차트가 며칠 종가까지인가 (R-5). 서버는 1위 페어 차트로 재 주므로, 다른 페어를
                고르면 그 차트의 마지막 날을 같은 기준(서버가 준 마지막 확정 세션)과 비교한다.
                서버는 차트 끝이 두 종목 모두의 실제 관측치인지 확인한다 (ffill 복사본이면 다시
                계산한다). 확인하지 못했으면 behind=null 이다 — 그때는 차트 끝이 세션에 닿아 보여도
                '최신' 이라고 하지 않는다. 세션보다 앞서 끝나면 확인 여부와 무관하게 뒤처진 것이다. */}
            {(() => {
              const pts = (activePair ? q.data.charts?.[activePair] : null) ?? q.data.chart
              const last = pts?.length ? pts[pts.length - 1].date : (q.data.as_of ?? null)
              const exp = q.data.expected_as_of ?? null
              const behind = last && exp
                ? (last < exp ? true : (q.data.behind === null ? null : false))
                : (last === q.data.as_of ? q.data.behind : null)
              return <AsOfBadge className="ml-auto" data={{ as_of: last, expected_as_of: exp, behind }} />
            })()}
          </div>

          {/* 상위 5개 유사 종목 클릭 버튼 */}
          <div>
            <div className="text-[10px] text-[#374151] font-bold tracking-widest uppercase mb-1.5">유사 종목 Top 5 · 같은 섹터 우선</div>
            {(() => {
              const note = pairsSectorNote(q.data)
              return note ? <div className="text-[10px] text-[#f59e0b] mb-1.5">{note}</div> : null
            })()}
            {/* 휴대폰은 한 줄에 하나씩 꽉 찬 44px 행 (이름 왼쪽, 유사도·섹터 오른쪽). 데스크탑은 칩. */}
            <div className="flex flex-col gap-1.5 md:flex-row md:flex-wrap">
              {q.data.matches.map(m => {
                const badge = matchSectorBadges(m, q.data.base_sector)
                return (
                <button
                  key={m.ticker}
                  onClick={() => setSelectedPair(m.ticker)}
                  className={`w-full md:w-auto h-11 md:h-auto flex md:block flex-nowrap items-center justify-between gap-2 text-left text-[11px] ${tickerName(m.ticker, names) ? 'md:font-mono' : 'font-mono'} px-3 md:px-2.5 py-1 chip ${activePair === m.ticker ? 'chip-on' : ''}`}
                >
                  <span className="min-w-0 truncate md:overflow-visible">{displayTicker(m.ticker, names)}</span>
                  <span className="ml-1 shrink-0 whitespace-nowrap">
                  <span className="text-[10px] opacity-60">{m.correlation.toFixed(2)}</span>
                  {badge.sector && (
                    <span className="ml-1 text-[9px] max-md:font-sans opacity-70">
                      {badge.sector}
                    </span>
                  )}
                  {badge.other && (
                    <span className="ml-1 text-[9px] font-sans opacity-70">{badge.other}</span>
                  )}
                  </span>
                </button>
                )
              })}
            </div>
            {/* 한국 섹터는 DART 업종(KSIC)을 GICS 로 접은 것 (출처 표시, 운영자 결정 2026-12-09).
                업종 코드가 두 섹터에 걸치는 종목은 서버가 야후 단건으로 채운다 — 그 사실도 같이 적는다. */}
            {market === 'KR' && (
              <div className="text-[10px] text-[#475569] mt-1.5">
                섹터 {KR_DART_SOURCE} 업종 · 업종으로 못 가르는 종목은 Yahoo
              </div>
            )}
          </div>

          {/* 주가 비교 + 스프레드 — 하나의 날짜 x축을 syncId 로 공유한다.
              두 패널을 시각적으로 하나처럼 붙이기 위해 위 차트는 x축 눈금을 숨기고
              (아래 차트가 대신 보여준다), 좌우 여백·축 폭을 동일하게 맞춰 두 차트의
              같은 날짜가 같은 x좌표에 오게 한다 — 그래야 커서를 어디에 올려도
              동일 시점의 주가와 스프레드를 함께 읽을 수 있다. */}
          {/* 모바일에서는 테두리를 없애고(item 5) 축 폭/여백도 줄여서(item 6) 좌우 최대폭을 확보한다.
              두 차트가 syncId 로 x좌표를 맞추려면 margin.right·YAxis width 를 반드시 서로 같게 유지해야 한다. */}
          <div data-reveal="wipe"
            onPointerDown={onPointerDown}
            onPointerUp={onPointerUp}
            className={cn(
              // 휴대폰은 overflow-hidden 을 걸지 않는다 — 걸면 안의 읽기 줄 sticky 가 이 상자에 갇힌다.
              // touch-pan-y: 가로로 끄는 손가락은 차트(읽기 줄)로, 세로만 페이지 스크롤로. 지정하지 않으면
              // 스프레드 차트를 가로로 끈 뒤 브라우저가 '뒤로 가기' 스와이프로 읽어 화면을 떠났다 (실측 2026-11-30).
              isMobile ? 'touch-pan-y' : 'overflow-hidden border border-[#1e2d40] rounded-lg',
            )}
          >
            <div className="flex items-center justify-between px-1 md:px-3 pt-3 pb-1">
              <span className="text-[11px] text-[#64748b] font-bold tracking-widest">
                주가 비교 (좌축 {displayTicker(q.data.ticker, names)} · 우축 {displayTicker(activePair, names)}) & 스프레드
              </span>
              <span className="text-[10px] text-[#374151]">임계값 초과 시점 {activeBreaches.length}건</span>
            </div>
            {isMobile && (
              <PairsReadout
                row={activeChart[hoverIdx != null && hoverIdx < activeChart.length ? hoverIdx : activeChart.length - 1]}
                tickerA={displayTicker(q.data.ticker, names)} tickerB={displayTicker(activePair, names)}
                unitA={unitA} unitB={unitB} />
            )}

            {/* 휴대폰은 두 차트가 한 화면에 들어오게 낮춘다 (240+200 → 200+150) */}
            <ResponsiveContainer width="100%" height={isMobile ? 200 : 240}>
              <ComposedChart data={activeChart} syncId="pairs-chart" margin={{ top: 5, right: isMobile ? 15 : 60, left: 0, bottom: 0 }}
                onMouseMove={isMobile ? onChartMove : undefined}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e2d40" vertical={false} />
                <XAxis dataKey="date" tick={false} tickLine={false} axisLine={false} height={4} />
                <YAxis
                  yAxisId="left"
                  tick={{ fill: '#3b82f6', fontSize: 10 }}
                  tickLine={false} axisLine={false}
                  width={axisWidth}
                  domain={axisA.domain ?? ['auto', 'auto']} ticks={axisA.ticks.length ? axisA.ticks : undefined}
                  tickFormatter={(v: number) => axisA.fmt(Number(v))}
                />
                <YAxis
                  yAxisId="right"
                  orientation="right"
                  tick={{ fill: '#f59e0b', fontSize: 10 }}
                  tickLine={false} axisLine={false}
                  width={axisWidth}
                  domain={axisB.domain ?? ['auto', 'auto']} ticks={axisB.ticks.length ? axisB.ticks : undefined}
                  tickFormatter={(v: number) => axisB.fmt(Number(v))}
                />
                <Tooltip active={tooltipActive} content={isMobile ? () => null : <PairsTooltip tickerA={displayTicker(q.data.ticker, names)} tickerB={displayTicker(activePair, names)} unitA={unitA} unitB={unitB} />} />
                <Legend wrapperStyle={{ fontSize: '11px', color: '#64748b' }} />
                <Line yAxisId="left"  type="monotone" dataKey="a" stroke="#3b82f6" strokeWidth={2} dot={false} name={displayTicker(q.data.ticker, names)}  isAnimationActive={false} />
                <Line yAxisId="right" type="monotone" dataKey="b" stroke="#f59e0b" strokeWidth={2} dot={false} name={displayTicker(activePair ?? q.data.best.ticker, names)} isAnimationActive={false} />
              </ComposedChart>
            </ResponsiveContainer>

            <ResponsiveContainer width="100%" height={isMobile ? 150 : 200}>
              <ComposedChart data={activeChart} syncId="pairs-chart" margin={{ top: 0, right: isMobile ? 15 : 60, left: 0, bottom: 0 }}
                onMouseMove={isMobile ? onChartMove : undefined}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e2d40" vertical={false} />
                <XAxis dataKey="date" tick={{ fill: '#64748b', fontSize: 10 }} tickLine={false} axisLine={false} minTickGap={50} />
                {/* 좌측 축 폭을 위 차트와 맞춰 두 패널의 x좌표를 정렬한다 */}
                <YAxis yAxisId="left"  tick={{ fill: '#64748b', fontSize: 10 }} tickLine={false} axisLine={false} width={axisWidth}
                  tickFormatter={(v: number) => `${v.toFixed(0)}%`} />
                <YAxis yAxisId="right" orientation="right" tick={false} tickLine={false} axisLine={false} width={axisWidth} />
                {/* 휴대폰: 보이지 않는 툴팁. recharts 는 Tooltip 이 있는 차트에만 터치 이동(touchmove)을 연결한다 —
                    없으면 스프레드 차트를 손가락으로 끌어도 onMouseMove 가 오지 않아 위 읽기 줄이 멈춰 있었다
                    (모바일 검수 timing-09-residual). 값은 읽기 줄(PairsReadout)에 나오고, 여기서는 세로 커서만 그린다.
                    데스크탑은 위 가격 차트의 툴팁 하나로 읽는다 (그대로). */}
                {isMobile && <Tooltip content={() => null} cursor={{ stroke: '#64748b', strokeDasharray: '3 3' }} isAnimationActive={false} />}
                <ReferenceLine yAxisId="left" y={threshold}  stroke={COLOR_DOWN} strokeDasharray="4 2" />
                <ReferenceLine yAxisId="left" y={-threshold} stroke={COLOR_DOWN} strokeDasharray="4 2" />
                <ReferenceLine yAxisId="left" y={0}          stroke="#374151" />
                <Area
                  yAxisId="left"
                  type="monotone"
                  dataKey="spread"
                  stroke="#8b5cf6"
                  fill="#8b5cf6"
                  fillOpacity={0.15}
                  strokeWidth={1.5}
                  name="스프레드"
                  isAnimationActive={false}
                  dot={(props: any) => {
                    if (!breachDates.has(props.payload.date)) return <g key={`d-${props.index}`} />
                    return (
                      <circle key={`b-${props.index}`} cx={props.cx} cy={props.cy} r={4}
                        fill={COLOR_DOWN} stroke="#0b0f1a" strokeWidth={1.5} />
                    )
                  }}
                />
              </ComposedChart>
            </ResponsiveContainer>
            {/* 빨간 점·점선 범례 — 점은 '넘어선 날'(넘어 있는 동안 매일이 아니라 넘어서는 첫날)만 찍힌다. */}
            <div data-testid="pairs-breach-legend"
              className="flex flex-wrap items-center gap-x-4 gap-y-1 px-1 md:px-3 pt-1 pb-2 text-[11px] text-[#64748b]">
              <span className="inline-flex items-center gap-1.5">
                <svg width="10" height="10" aria-hidden="true"><circle cx="5" cy="5" r="4" fill={COLOR_DOWN} /></svg>
                스프레드가 ±{threshold}%를 넘어선 날 (넘어선 첫날만 표시)
              </span>
              <span className="inline-flex items-center gap-1.5">
                <svg width="16" height="10" aria-hidden="true"><line x1="0" y1="5" x2="16" y2="5" stroke={COLOR_DOWN} strokeWidth="1.5" strokeDasharray="4 2" /></svg>
                임계값 ±{threshold}%
              </span>
            </div>
          </div>
        </>
      )}

      {q.data && !q.data.best && (
        <div className="text-sm text-[#f59e0b]">유사한 페어 종목을 찾지 못했습니다.</div>
      )}
    </div>
  )
}
