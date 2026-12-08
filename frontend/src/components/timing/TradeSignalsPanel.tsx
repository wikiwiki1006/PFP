import { useCallback, useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Search, ChevronLeft, ChevronRight, X } from 'lucide-react'
import { LANDSCAPE_PHONE_QUERY, useCompactTiming, useMediaQuery, useShortWideTouch } from './compactLayout'
import { getSignalScan, getSignalScore } from '@/api'
import { getMarket } from '@/lib/market'
import { KR_PRICE_SOURCE } from '@/lib/dataSources'
import BollingerChart from './BollingerChart'
import { COLOR_UP, COLOR_DOWN } from './colors'
import { scoreStaleness, shortDay } from './asOf'
import type { SignalScanPick, SignalScanResult } from '@/types'
import TickerLabel from '@/components/TickerLabel'
import SuggestionList from '@/components/SuggestionList'
import { useTickerNames, displayTicker, tickerName } from '@/lib/useTickerNames'
import { useTickerSearch } from '@/lib/useTickerSearch'
import CountUp from '@/components/motion/CountUp'

/** 서버가 준 실패 사유. 없으면 null (호출부가 기본 문구를 쓴다).
 *
 *  FastAPI 는 HTTPException 의 detail 을 `{ "detail": "..." }` 로 보낸다.
 *  그 문장이 "무엇을 기다려야 하는지" 를 담고 있으므로 버리지 않는다. */
function scanErrorMessage(err: unknown): string | null {
  const d = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  return typeof d === 'string' && d.trim() ? d : null
}

/** 방향별 화면 문구. 예전에는 사고팔기 신호 이름과 '사기 72/100' 꼴 점수였다 — 매매 권유로
 *  읽혀(투자자문·유사투자자문 오해, 플랫폼 검수) 지표가 **무엇을 충족했는지** 로 바꿨다
 *  (운영자 결정 2026-12-08). 계산은 그대로다: long = 이동평균 정배열·현재가 > 100일선 쪽,
 *  short = 역배열·현재가 < 200일선 쪽 (backend trading_signals.sma_macd_rsi_scan). */
const SIDE_TEXT = {
  long:  { title: '상승 모멘텀 조건 충족', tab: '상승 모멘텀', score: '상승 지표 점수',
           empty: '이 기준일에 상승 모멘텀 조건을 충족한 종목이 없습니다.' },
  short: { title: '하락 모멘텀 조건 충족', tab: '하락 모멘텀', score: '하락 지표 점수',
           empty: '이 기준일에 하락 모멘텀 조건을 충족한 종목이 없습니다.' },
} as const

const UNMET_TITLE = '오늘 이 방향의 이동평균 조건(1차 필터)을 충족하지 않았습니다 — 점수는 같은 공식으로 계산한 값입니다.'

function ScoreBar({ label, value, max, color }: { label: string; value: number; max: number; color: string }) {
  const pct = Math.max(0, Math.min(100, (value / max) * 100))
  // 9px 그대로 둔다 — 휴대폰은 mobile.css 가 12px 로 올린다. `text-xs md:text-[9px]` 는 줄 높이(1rem)가
  // 데스크탑에 남아 카드가 18px 커졌고, `text-[12px]` 는 index.css 가 모든 폭에서 14px !important 로 올린다.
  return (
    <div className="flex items-center gap-1.5">
      <span className="text-[9px] text-[#64748b] w-11 md:w-8 shrink-0">{label}</span>
      <div className="flex-1 h-1 rounded bg-[#1e2d40] overflow-hidden">
        <div data-grow="x" className="h-full rounded" style={{ width: `${pct}%`, background: color }} />
      </div>
    </div>
  )
}

function PickRow({
  p, kind, selected, onClick,
}: { p: SignalScanPick; kind: 'long' | 'short'; selected: boolean; onClick: () => void }) {
  const color = kind === 'long' ? COLOR_UP : COLOR_DOWN
  const macdUp = p.macd_hist >= p.macd_hist_prev
  return (
    <button data-reveal
      onClick={onClick}
      className={`w-full text-left px-3 py-2.5 md:py-2 rounded-md border transition-colors ${selected ? 'border-[#10b981] bg-[#111827]' : 'border-[#1e2d40] hover:bg-[#0a1525]'}`}
    >
      <div className="flex flex-nowrap justify-between items-center gap-2">
        {/* 한국은 종목명이 주, 코드가 보조. 미국은 반대 (TickerLabel 참고) */}
        <TickerLabel ticker={p.ticker} name={p.name} />
        {/* 이 숫자는 상세 화면의 같은 방향 점수와 **같은 값**이다 — 둘 다 스캔이 같은
            프레임에서 계산한다 (routers/signals.py signal_score, basis="scan").
            예전에는 상세가 다른 날짜의 데이터로 다시 계산해 숫자가 자주 달랐다. */}
        <span className="font-mono font-bold tabular-nums" style={{ color }}>
          <span className="text-[9px] font-sans font-normal text-[#64748b] mr-1">{SIDE_TEXT[kind].score}</span>
          <span className="text-[15px]"><CountUp text={String(p.score)} /></span><span className="text-[10px] text-[#64748b]">/100</span>
        </span>
      </div>
      <div className="text-[10px] text-[#64748b] mt-0.5 flex items-center gap-2">
        <span>RSI {p.rsi.toFixed(0)}</span>
        <span>Vol×{p.volume_ratio.toFixed(1)}</span>
        <span style={{ color: macdUp ? COLOR_UP : COLOR_DOWN }}>MACD {macdUp ? '▲' : '▼'}</span>
      </div>
      {/* 휴대폰은 두 줄(이름·점수 / RSI·Vol·MACD)만 — 막대 셋까지 넣으면 한 칸이 134px 이라
          상승 목록 10개를 지나야 하락 목록이 나왔다. 막대는 상세 서랍에 같은 값이 있다. */}
      <div className="hidden md:block mt-1.5 space-y-1">
        <ScoreBar label="수급"   value={p.components.volume}   max={40} color={color} />
        <ScoreBar label="모멘텀" value={p.components.momentum} max={30} color={color} />
        <ScoreBar label="RSI"    value={p.components.rsi}      max={30} color={color} />
      </div>
    </button>
  )
}

/** 상승 또는 하락 목록 한 칸. 렌더 안에서 컴포넌트를 정의하면 렌더마다 새 타입이
    되어 React 가 목록 전체를 다시 마운트한다 — 모듈 수준에 둔다. */
function SideList({ title, color, picks, level, note, kind, selected, onSelect, hideTitle = false }: {
  title: string; color: string; picks: SignalScanPick[]
  level?: number; note?: string; kind: 'long' | 'short'
  selected: string | null; onSelect: (t: string) => void
  /** 휴대폰은 위 상승/하락 전환 버튼이 제목 역할을 한다 */
  hideTitle?: boolean
}) {
  return (
    <div>
      <div className="text-[11px] font-bold tracking-widest mb-1.5 flex items-center gap-1.5 flex-wrap" style={{ color }}>
        {!hideTitle && <>{title} <span className="text-[#374151]">{picks.length}</span></>}
        {!!level && (
          <span className="text-[9px] font-normal text-[#f59e0b] normal-case tracking-normal"
            title="원래 기준(거래량 포함)을 충족한 종목이 10개에 못 미쳐 거래량 조건을 완화했습니다. 이동평균 조건은 완화하지 않습니다.">
            ⚠ 완화됨: {note}
          </span>
        )}
      </div>
      <div className="space-y-1.5">
        {picks.map(p => (
          <PickRow key={p.ticker} p={p} kind={kind}
            selected={selected === p.ticker} onClick={() => onSelect(p.ticker)} />
        ))}
        {picks.length === 0 && (
          // 조건을 충족한 종목이 없으면 빈 목록이 맞다 — 서버는 조건 밖 종목으로 채우지 않는다
          // (trading_signals._RELAX_LEVELS, 운영자 결정 2026-12-08). 실패가 아니라 사실이다.
          <div className="text-[11px] text-[#64748b]">{SIDE_TEXT[kind].empty}</div>
        )}
      </div>
    </div>
  )
}

/** 종목 하나의 상승·하락 지표 점수 — Signal Scan 상위 10개 리스트에 없어도(순위 밖,
    검색한 임의 티커 등) 볼 수 있게 한다. 상세 차트(BollingerChart) 위에 표시.

    `listAsOf` 는 왼쪽 목록의 기준일(스캔 날짜)이다. 상세가 스캔 스냅샷(basis=scan)인데 그 점수가
    나온 스캔의 날짜(`scan_as_of`)가 목록과 다르면 — 목록을 받은 뒤 스캔이 새로 돌았다 — `onStale` 로 목록을 다시
    받는다. 그러지 않으면 같은 종목이 목록과 상세에서 다른 날의 점수로 나온다. */
function TickerScoreCard({ ticker, listAsOf, onStale, compact = false }: {
  ticker: string; listAsOf?: string | null; onStale?: () => void
  /** 휴대폰 서랍: 점수 두 개를 한 줄 알약으로, 막대는 '자세히' 안에 — 카드 둘(각 240px)이
      서랍 첫 화면을 다 차지해 차트가 안 보였다 (모바일 검수 timing-02). */
  compact?: boolean
}) {
  const q = useQuery({
    // 시장을 키에 넣는다 (§1.1) — 같은 문자열 티커가 시장마다 다른 응답일 수 있다.
    queryKey: ['signal-score', getMarket(), ticker],
    queryFn:  () => getSignalScore(ticker),
    staleTime: 300_000,
    retry: false,
  })
  // 목록과 같은 스캔에서 왔는지는 스캔 날짜끼리 본다 — 점수의 as_of 는 그 종목의 마지막 관측일이라
  // 스캔 날짜보다 앞설 수 있다 (asOf.scoreStaleness). 낡은 쪽을 다시 받는다.
  const stale = scoreStaleness(q.data, listAsOf)
  const { refetch: refetchScore } = q
  useEffect(() => {
    if (stale === 'list') onStale?.()
    else if (stale === 'score') void refetchScore()
  }, [stale, onStale, refetchScore])

  if (q.isLoading) return <div className="text-xs text-[#64748b] mb-3">지표 점수 계산 중…</div>
  if (q.isError || !q.data) return null

  const { long, long_filter_pass, short, short_filter_pass, as_of, basis, behind, expected_as_of } = q.data
  if (!long && !short) {
    return (
      <div className="text-xs text-[#64748b] mb-3">
        거래량 데이터가 부족해 지표 점수를 계산할 수 없습니다.
      </div>
    )
  }

  const sides: { key: string; side: SignalScanPick | null; pass: boolean; label: string; color: string }[] = [
    { key: 'long',  side: long,  pass: long_filter_pass,  label: SIDE_TEXT.long.score,  color: COLOR_UP },
    { key: 'short', side: short, pass: short_filter_pass, label: SIDE_TEXT.short.score, color: COLOR_DOWN },
  ]

  return (
    <div className="mb-3">
    {/* 점수의 기준일. 스캔 유니버스 종목은 왼쪽 목록과 같은 스냅샷(basis=scan)이라
        숫자가 같고, 유니버스 밖 종목은 같은 공식으로 따로 계산한다. */}
    <div className="text-[10px] text-[#475569] mb-1.5">
      {as_of ? `${as_of} 종가 기준` : '기준일 정보 없음'}
      {basis === 'on_demand' && ' · 스캔 대상 밖 종목이라 따로 계산'}
      {basis === 'scan_unavailable' && ' · 스캔 결과를 아직 만들 수 없어 따로 계산'}
      {/* 마지막으로 끝난 세션이 아직 반영되지 않았으면 밝힌다 (R-5) — 날짜만으로는
          '최신' 인지 알 수 없다. */}
      {behind === true && (
        <span className="text-[#f59e0b] font-bold"
          title="마지막으로 끝난 세션의 일봉을 아직 받지 못했습니다 — 받는 대로 반영됩니다.">
          {` · ${expected_as_of ? `${shortDay(expected_as_of)} 세션 ` : '최신 세션 '}미반영`}
        </span>
      )}
    </div>
    {compact ? (
      <details className="group">
        <summary className="list-none [&::-webkit-details-marker]:hidden cursor-pointer select-none flex flex-nowrap items-center gap-2 min-h-[44px]">
          {sides.map(({ key, side, pass, label, color }) => (
            <span key={key} className="flex-1 min-w-0 h-10 px-1 flex flex-nowrap items-center justify-center gap-1 rounded-md border border-[#2d3f56] whitespace-nowrap overflow-hidden">
              <span className="text-[12px]" style={{ color: side ? color : '#64748b' }}>{label}</span>
              {side ? (
                // 1차 필터(추세·가격)를 통과하지 못한 쪽 — 점수는 계산되지만 그 방향의 이동평균 조건은 충족하지 않았다.
                // 예전 문구(점수를 믿기 어렵다는 표시)는 판단으로 읽혀 사실(조건 미충족)로 바꿨다 (운영자 결정 2026-12-08).
                // 점수 **아래 줄**에 — 옆에 두면 360px 에서 알약 폭(약 140px)을 넘어 앞 글자가 잘렸다.
                <span className="flex flex-col items-center leading-none">
                  <span className="font-mono font-bold" style={{ color }}>
                    <span className="text-[17px]"><CountUp text={String(side.score)} /></span><span className="text-[11px] text-[#64748b]">/100</span>
                  </span>
                  {!pass && <span className="mt-0.5 text-[10px] text-[#64748b]" title={UNMET_TITLE}>조건 미충족</span>}
                </span>
              ) : (
                <span className="text-[12px] text-[#64748b]">계산 불가</span>
              )}
            </span>
          ))}
          <span className="shrink-0 text-[12px] text-[#94a3b8] flex flex-nowrap items-center gap-0.5">
            자세히<span className="transition-transform group-open:rotate-180" aria-hidden>▾</span>
          </span>
        </summary>
        <div className="grid grid-cols-1 gap-2 mt-2">
          {renderSides()}
        </div>
      </details>
    ) : (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
      {renderSides()}
    </div>
    )}
    </div>
  )

  function renderSides() {
    return sides.map(({ key, side, pass, label, color }) => {
        if (!side) {
          return (
            <div key={key} className="border border-[#1e2d40] rounded p-2.5 flex items-center justify-center text-[11px] text-[#374151]">
              {label} 계산 불가
            </div>
          )
        }
        const macdUp = side.macd_hist >= side.macd_hist_prev
        return (
          <div key={key} data-reveal className="border border-[#1e2d40] rounded p-2.5">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[11px] font-bold" style={{ color }}>{label}</span>
              {!pass && <span className="text-[9px] text-[#64748b]" title={UNMET_TITLE}>조건 미충족</span>}
            </div>
            <div className="font-mono font-bold" style={{ color }}>
              <span className="text-[18px]"><CountUp text={String(side.score)} /></span><span className="text-[10px] text-[#64748b]">/100</span>
            </div>
            <div className="text-[10px] text-[#64748b] mt-0.5 mb-1.5">
              RSI {side.rsi.toFixed(0)} · Vol×{side.volume_ratio.toFixed(1)} · MACD {macdUp ? '▲' : '▼'}
            </div>
            <div className="space-y-1">
              <ScoreBar label="수급"   value={side.components.volume}   max={40} color={color} />
              <ScoreBar label="모멘텀" value={side.components.momentum} max={30} color={color} />
              <ScoreBar label="RSI"    value={side.components.rsi}      max={30} color={color} />
            </div>
          </div>
        )
      })
  }
}

export default function TradeSignalsPanel() {
  const names = useTickerNames()
  const [selected,     setSelected]     = useState<string | null>(null)
  const [sidebarOpen,  setSidebarOpen]  = useState(true)
  // 모바일: 종목을 고르면 오른쪽에서 상세 서랍이 나온다. 예전에는 목록 아래에 상세가
  // 쌓여 차트를 보려면 목록을 끝까지 내려야 했고, 다른 종목을 보려면 다시 올라와야 했다.
  // 휴대폰 = 좁은 화면 또는 가로로 눕힌 휴대폰(키 낮은 터치). 폭만 보면 아이폰 13 을 눕히는 순간
  // 데스크탑 배치로 바뀌어 서랍·전체 화면 차트가 닫혔다 (compactLayout.ts).
  const isMobile = useCompactTiming()
  const shortWide = useShortWideTouch()
  // 가로로 눕힌 휴대폰은 서랍에서 차트를 점수 카드보다 먼저 둔다 — 키 360~412px 에 점수 카드(약 100px)가
  // 위에 있으면 처음 열었을 때 캔들이 화면 아래로 밀렸다 (모바일 최종 점검).
  const landscape = useMediaQuery(LANDSCAPE_PHONE_QUERY)
  const [drawerOpen, setDrawerOpen] = useState(false)
  // 휴대폰은 상승·하락 목록을 한 번에 하나만 (위 전환 버튼). 데스크탑은 둘 다 쌓아 보인다.
  const [mobileSide, setMobileSide] = useState<'long' | 'short'>('long')
  const pick = useCallback((t: string) => { setSelected(t); setDrawerOpen(true) }, [])
  // 검색칸 — 상단 검색과 같은 자동완성·코드 해석 (Q-12). 한국은 이름으로 찾는다 — 코드를
  // 화면 어디에도 안 보여 주므로 사용자가 코드를 알 방법이 없다. 고르면 칸을 비운다.
  const search = useTickerSearch({ onChoose: pick, clearOnChoose: true })

  // 보유 종목 목록을 없앴다. 예전에는 왼쪽에 '보유종목' 칸이 있어 내 종목만
  // 따로 신호를 보여 줬는데, 그러면 같은 화면이 사용자마다 다른 목록을 낸다.
  // 스캔 결과는 이제 누구에게나 같다 — 검색으로는 어떤 종목이든 볼 수 있다.

  // 키에 시장이 들어가야 한다 (§1.1). 요청 자체는 axios 인터셉터가 market 을
  // 붙여 주지만, **캐시는 키로만 갈린다** — 키가 같으면 한 시장의 스캔 결과가
  // 다른 시장에 그대로 나간다.
  //
  // 지금 사고가 안 나는 이유는 시장 전환이 전체 새로고침이라 캐시가 통째로
  // 비워지기 때문이다. 그건 **다른 컴포넌트의 동작에 기댄 안전**이고, 실제로
  // 새로고침 없이 setMarket 을 부르는 경로가 둘 있다 (AuthContext 의
  // syncProfile, SetupWizard 의 시장 선택). 지금은 그 전환 시점에 이 패널이
  // 마운트돼 있지 않아 닿지 않을 뿐이다 — 마운트 순서는 아무도 고정하고 있지
  // 않다.
  const scanQ = useQuery({
    queryKey: ['timing-signal-scan', getMarket()],
    queryFn:  () => getSignalScan(10),
    staleTime: 1800_000,
  })
  // 서버가 스캔 대상 이름을 함께 준다 (routers/signals.py `_UNIVERSE_LABEL`).
  // 공용 타입(types/index.ts)에는 아직 없는 필드라 여기서만 넓혀 읽는다.
  const universeLabel = (scanQ.data as (SignalScanResult & { universe_label?: string | null }) | undefined)
    ?.universe_label ?? null
  // 상세 점수가 더 새 스냅샷이면 목록을 다시 받는다 (TickerScoreCard 참고).
  const { refetch: refetchScanQuery } = scanQ
  const refetchScan = useCallback(() => { void refetchScanQuery() }, [refetchScanQuery])

  // 모바일에서는 목록과 차트를 좌우로 나눌 폭이 없다.
  // 위아래로 쌓아 차트가 화면 폭을 온전히 쓰게 한다.
  return (
    <div className={shortWide ? 'flex flex-col relative' : 'md:h-full flex flex-col md:flex-row relative'}>
      {/* sidebar toggle tab — 데스크탑 전용. 휴대폰에는 접을 옆 칸이 없다: 그려 두면 목록 위에 떠
          점수를 가리고, 누르면 목록이 통째로 사라졌다 (모바일 검수 timing-01). `hidden md:flex` 만으로는
          전역 mobile.css 의 아이콘 버튼 규칙(display:inline-flex)에 져서 렌더 자체를 막는다. */}
      {!isMobile && (
      <button
        onClick={() => setSidebarOpen(v => !v)}
        title={sidebarOpen ? '패널 닫기' : '패널 열기'}
        className="hidden md:flex absolute z-20 top-1/2 -translate-y-1/2 items-center justify-center w-5 h-12 bg-[#111827] border border-[#2d3f56] rounded-r text-[#94a3b8] hover:text-[#e2e8f0] transition-colors"
        style={{ left: sidebarOpen ? '300px' : '0px' }}
      >
        {sidebarOpen ? <ChevronLeft className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
      </button>
      )}

      {/* left list panel — 휴대폰은 늘 연다 (접는 단추가 없다) */}
      {(sidebarOpen || isMobile) && (
        <div className={shortWide
          ? 'w-full flex-shrink-0 border-b border-[#1e2d40] p-3 space-y-3'
          : 'w-full md:w-[300px] flex-shrink-0 md:overflow-y-auto border-b md:border-b-0 md:border-r border-[#1e2d40] p-3 space-y-3'}>
          {/* search */}
          <div className="relative">
            <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-[#374151]" />
            <input
              {...search.inputProps}
              placeholder={getMarket() === 'KR' ? '종목명 검색…' : '티커 검색…'}
              className="w-full bg-[#060b14] border border-[#1e2d40] rounded pl-8 pr-3 py-2 text-sm text-[#e2e8f0] placeholder:text-[#374151] focus:outline-none focus:border-[#10b981]"
            />
            {/* 목록은 body 로 띄운다 (SuggestionList 주석) — 이 목록 칸은 overflow-y-auto 라 잘린다. */}
            <SuggestionList {...search.listProps} minWidth={260} />
            {search.resolving && <div className="text-[10px] text-[#64748b] mt-1">종목 확인 중…</div>}
          </div>

          {/* 시장별 스캔 결과 (미국 S&P500 · 한국 KOSPI200·KOSDAQ150) */}
          {scanQ.isLoading && <div className="text-sm text-[#64748b]">스캔 중… (최초 1회)</div>}
          {/* 서버가 왜 안 되는지 말해 주면 그대로 보여 준다.
              "불러올 수 없습니다" 로 뭉개면 **"데이터가 아직 없다" 와 "신호가
              없다" 가 같은 문장**이 된다 — 둘은 다른 사실이고, 사용자가 기다려야
              하는지 아닌지가 갈린다. 실제로 서버는 503 에 "종목 목록을 준비하는
              중입니다. 잠시 후 다시 시도하세요." 를 담아 보내는데 화면이 그걸
              버리고 있었다. */}
          {scanQ.isError && (
            <div className="text-sm text-[#ef4444]">
              {scanErrorMessage(scanQ.error) ?? '스캔 데이터를 불러올 수 없습니다.'}
            </div>
          )}

          {scanQ.data && (() => {
            const d = scanQ.data
            const showLong  = !isMobile || mobileSide === 'long'
            const showShort = !isMobile || mobileSide === 'short'
            return (
              <>
                {/* 휴대폰: 상승/하락 전환. 둘을 쌓으면 하락 목록이 상승 10칸(~1,400px) 아래에 있었다. */}
                {isMobile && (
                  <div className="flex flex-nowrap gap-1.5" role="tablist" aria-label="지표 방향">
                    {([['long', SIDE_TEXT.long.tab, COLOR_UP, d.long_picks.length], ['short', SIDE_TEXT.short.tab, COLOR_DOWN, d.short_picks.length]] as const)
                      .map(([k, label, color, n]) => (
                        <button key={k} type="button" role="tab" aria-selected={mobileSide === k}
                          onClick={() => setMobileSide(k)}
                          className={`chip flex-1 min-w-0 h-10 text-[13px] ${mobileSide === k ? 'chip-on' : ''}`}>
                          {label} <span className="font-normal opacity-80">{n}</span>
                        </button>
                      ))}
                  </div>
                )}
                {showLong && (
                <SideList title={SIDE_TEXT.long.title} color={COLOR_UP} kind="long" picks={d.long_picks}
                  level={d.long_filter_level} note={d.long_filter_note}
                  selected={selected} onSelect={pick} hideTitle={isMobile} />
                )}
                {showShort && (
                <SideList title={SIDE_TEXT.short.title} color={COLOR_DOWN} kind="short" picks={d.short_picks}
                  level={d.short_filter_level} note={d.short_filter_note}
                  selected={selected} onSelect={pick} hideTitle={isMobile} />
                )}
                {/* 스캔 대상 이름은 서버가 유니버스를 고르는 자리에서 같이 준다
                    (`universe_label`). 화면이 "S&P500" 을 박아 두면 한국 화면이 미국
                    유니버스를 스캔했다고 말한다(§1.1). 이름이 없으면 지어내지 않는다. */}
                <div className="text-[10px] text-[#374151] pt-1">
                  {universeLabel ? `${universeLabel} ` : ''}
                  {d.scanned}개 종목 · 이동평균·MACD·RSI·거래량 기준
                  {d.as_of ? ` · ${d.as_of} 종가 기준` : ''}
                  {/* 스캔이 마지막으로 끝난 세션보다 뒤처졌으면 밝힌다 (R-5). */}
                  {d.behind === true && (
                    <span className="text-[#f59e0b] font-bold"
                      title="마지막으로 끝난 세션의 일봉이 아직 반영되지 않은 스캔입니다 — 다음 수집 뒤 갱신됩니다.">
                      {` · ${d.expected_as_of ? `${shortDay(d.expected_as_of)} 세션 ` : '최신 세션 '}미반영`}
                    </span>
                  )}
                </div>
                {/* 한국 스캔 대상(시가총액 상위 종목)은 금융위원회 시세로 고른다 — 출처 표시
                    (운영자 결정 2026-12-09). 지표 계산에 쓰는 일봉은 그 출처가 아니다. */}
                {getMarket() === 'KR' && (
                  <div className="text-[10px] text-[#374151]">종목 선정(시가총액) {KR_PRICE_SOURCE}</div>
                )}
                <div className="text-[10px] text-[#475569] leading-relaxed border-t border-[#1e2d40] pt-2 mt-1">
                  기술적 지표로 계산한 참고 정보입니다. 특정 종목의 매매를 권유하지 않으며,
                  투자 결과에 대한 책임은 투자자 본인에게 있습니다.
                </div>
              </>
            )
          })()}
        </div>
      )}

      {/* right chart panel — 데스크톱 */}
      {!isMobile && (
      <div className="flex-1 md:overflow-y-auto p-2 md:p-4 min-w-0">
        {!selected ? (
          <div className="text-sm text-[#64748b] flex items-center justify-center h-full">
            왼쪽에서 티커를 선택하거나 검색하세요.
          </div>
        ) : (
          <>
            {/* 한국은 종목명 (사전에 없으면 티커). 이름에는 고정폭을 쓰지 않는다. */}
            <div className={`text-lg font-bold text-[#e2e8f0] mb-3${tickerName(selected, names) ? '' : ' font-mono'}`}>
              {displayTicker(selected, names)}
            </div>
            <TickerScoreCard key={`score-${selected}`} ticker={selected}
              listAsOf={scanQ.data?.as_of ?? null} onStale={refetchScan} />
            <BollingerChart key={selected} ticker={selected} height={460} />
          </>
        )}
      </div>
      )}

      {/* 모바일 상세 서랍 — 오른쪽에서 밀려 나온다. 휴대폰 폭에서는 화면을 꽉 채운다(차트 폭이 곧 읽기 쉬움 —
          예전 94vw 는 차트에서 22px 를 깎았다). 닫기(✕)를 누르면 접힌다. 차트 높이는 BollingerChart 가 화면 높이로 정한다. */}
      {isMobile && selected && (
        <>
          <div
            onClick={() => setDrawerOpen(false)}
            className={`fixed inset-0 z-[60] bg-black/50 transition-opacity ${drawerOpen ? 'opacity-100' : 'opacity-0 pointer-events-none'}`}
          />
          {/* 전역 mobile.css 의 `[role=dialog] > div` (max-height:88vh · 자체 스크롤) 이 머리줄과 본문에
              걸려 서랍 아래가 비고 머리줄이 따로 스크롤됐다 (timing-14). 직계 자식을 section 으로 감싼다. */}
          <div
            role="dialog" aria-modal="true" aria-label={`${displayTicker(selected, names)} 상세`}
            className={`fixed top-0 bottom-0 right-0 z-[61] w-full max-w-[520px] bg-[#0b0f1a] border-l border-[#1e2d40] shadow-2xl transition-transform duration-200 ${drawerOpen ? 'translate-x-0' : 'translate-x-full'}`}
          >
            <section className="h-full flex flex-col">
            <div className="flex-shrink-0 flex flex-nowrap items-center gap-2 pl-3 pr-1 py-1.5 border-b border-[#1e2d40] bg-[#060b14] pt-[max(0.375rem,env(safe-area-inset-top))]">
              <div className={`flex-1 min-w-0 truncate text-base font-bold text-[#e2e8f0]${tickerName(selected, names) ? '' : ' font-mono'}`}>
                {displayTicker(selected, names)}
              </div>
              {/* 44px 고정 크기 — min-w-[..] 는 mobile.css 가 0 으로 지운다 (timing-05) */}
              <button onClick={() => setDrawerOpen(false)} aria-label="닫기"
                className="w-11 h-11 shrink-0 flex items-center justify-center text-[#94a3b8] active:text-[#e2e8f0]">
                <X className="w-5 h-5" />
              </button>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain p-2 pb-[max(1rem,env(safe-area-inset-bottom))]">
              {drawerOpen && (
                <div className={landscape ? 'flex flex-col' : undefined}>
                  <div className={landscape ? 'order-2 mt-2' : undefined}>
                    <TickerScoreCard key={`score-${selected}`} ticker={selected} compact
                      listAsOf={scanQ.data?.as_of ?? null} onStale={refetchScan} />
                  </div>
                  <BollingerChart key={selected} ticker={selected} height={340} />
                </div>
              )}
            </div>
            </section>
          </div>
        </>
      )}
    </div>
  )
}
