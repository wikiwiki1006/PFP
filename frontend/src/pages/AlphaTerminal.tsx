import React, { useState, useMemo, useRef, useEffect, useCallback, useLayoutEffect } from 'react'
import { useQuery, useMutation, useQueryClient, useIsMutating, type UseQueryOptions } from '@tanstack/react-query'
import { PieChart, Pie, Cell, Sector } from 'recharts'
import ReactMarkdown from 'react-markdown'
import {
  MessageSquare, RefreshCw,
  Plus, Trash2, Edit3, Check, X, Play, FileText, ChevronRight, ChevronLeft, ChevronDown,
  Download, History, Search, Briefcase, Loader2,
} from 'lucide-react'
import {
  getPortfolioMetrics, getEquityCurve, getPeriodReturns, getHoldingsDetail, getSectorWeights,
  getMarketSnapshot, getMacroData, getEarnings,
  getAnalystFeedback, getMarketSectors,
  postTrade, deleteHolding, getHoldings, getHoldingDeletePreview,
  startDailyBrief, startIntradayBrief, getIntradayBriefStatus,
  getReportJob, cancelReportJob, getDailyBriefHistory, getDailyBriefFile,
  getTrades, updateTrade, deleteTrade, getTickerPrice, searchTickers,
  autoDetectSectors,
} from '@/api'
import { cn } from '@/lib/utils'
import TickerDetailModal from '@/components/TickerDetailModal'
import InfoTip from '@/components/InfoTip'
import CountUp from '@/components/motion/CountUp'
import { motionEnabled, whenVisible } from '@/lib/revealObserver'
import { FinancialTips } from '@/components/FinancialTips'
import LockedPreview, { AuthOverlay } from '@/components/auth/LockedPreview'
import SetupWizard from '@/components/portfolio/SetupWizard'
import BriefEdgeTab from '@/components/portfolio/BriefEdgeTab'
import { dailyChangeHeader, movingNow } from '@/components/portfolio/dailyChangeHeader'
import { useTour } from '@/lib/TourContext'
import ConfirmDialog from '@/components/auth/ConfirmDialog'
import { useDemoQuery } from '@/lib/useDemoQuery'
import { portfolioPollMs } from '@/lib/pollInterval'
import { useAuth } from '@/lib/AuthContext'
import { likelySignedIn, type ReadableStore } from '@/lib/authHint'
import { useIsMobile } from '@/lib/useIsMobile'
import { useShortWideTouch } from '@/components/timing/compactLayout'
// 예시 데이터는 **전부 시장별 접근자(함수)로** 받고, 렌더할 때 부른다. 상수로 받으면
// 모듈 최상위에서 한 번 고른 값이 박히고, 그건 시장 전환이 전체 새로고침을 유지하는
// 동안만 맞다.
// 예전에는 곡선·실적·뉴스·AI 피드백 넷을 "시장 중립" 이라 보고 미국 상수를 그대로
// 넘겼다 — 실적·뉴스에는 AAPL·NVDA 가, AI 피드백에는 미국 VIX 문장이 들어 있어
// 한국 미리보기에 그대로 나갔다 (곡선도 총자산이 달러 규모였다).
import {
  demoMetrics, demoHoldingsDetail, demoHoldingsRaw, demoSectorWeights,
  demoEquityCurve, demoPeriodReturns, demoAnalystFeedback, demoEarnings,
} from '@/lib/demoData'
import { formatPrice, formatIndex, formatCompact,
         MARKETS, marketSymbol, type Market } from '@/lib/market'
import { macroRows, macroMissingNote, macroSourceLabel, macroMatchesMarket } from '@/lib/macroRows'
import { formatEventDate } from '@/lib/eventDate'
import { pctTone, signedPct } from '@/lib/pct'
import { briefToRestore, createLoadGuard } from '@/lib/briefRestore'
import {
  intradayButtonVisible, msUntilIntradayClose, intradayPollMs, briefKindOf, briefKindLabel, briefPdfKind,
  parseBriefKind, intradayFallbackTitle, reusedNoteText, type BriefKind,
} from '@/lib/intradayBrief'
import { BRIEF_MD_COMPONENTS, briefUrlTransform } from '@/lib/briefLinks'
import { collectLinkRects, pdfLinkBoxes, snapLinkRectsToInk, PDF_LINK_COLOR } from '@/lib/pdfLinks'
import { useMarket } from '@/lib/useMarket'
import { useTickerNames, displayTicker, tickerName } from '@/lib/useTickerNames'
import TickerLabel from '@/components/TickerLabel'
import HoldingReturnChart from '@/components/portfolio/HoldingReturnChart'
import PeriodReturnsChart from '@/components/portfolio/PeriodReturnsChart'
import {
  CURVE_RANGES, PERIOD_INTERVALS, sliceByRange, curveHead, hasCurveValue, type CurveRange,
  TRADE_DAY_COLOR, TRADE_DAY_LEGEND,
} from '@/lib/portfolioCharts'
import { useTheme } from '@/lib/ThemeContext'
import SuggestionList from '@/components/SuggestionList'
import { errorText, stringDetail } from '@/components/serverError'
import Disclaimer, {
  AiGeneratedNote, AI_LABEL_BRIEF, AI_LABEL_FEEDBACK, endsWithAiLabel,
} from '@/components/Disclaimer'
import {
  pickOnEnter, moveHighlight, selectionLabel, uniqueExactMatch, resolveTickerInput, type Suggestion,
} from '@/lib/suggestions'
import { marketSession } from '@/lib/marketStorage'
import { useTickerSearch } from '@/lib/useTickerSearch'
import { toKoSector } from '@/lib/sectors'
import {
  marketToday, amountInputProps, serverChecksTyped,
  blurShouldAskPrice, isCurrentPriceAnswer, isLatestPriceAsk, type PriceAsk,
  priceLookupOutcome,
} from '@/lib/portfolioInput'
import { historyRowTitle, reportStamp, reportStampRaw, pdfFileName, localDateStamp } from '@/lib/reportHistory'
import NewsPanel from '@/components/portfolio/NewsPanel'
import { cancelOutcome, cancelErrorOutcome } from '@/lib/jobCancel'
import {
  tradeTypeLabel, tradeTypeColor, adjustSummary, fmtQty,
  moneyMarketOf, hasMarketPrice, shownPnlPct, shownChgPct, sortHoldings,
  deletePreviewMessage, historyNoteText, afterHoursLabel, exDividendLabel, spinoffLabel,
  HOLDING_SORT_CHOICES, sortChoiceValue, sortFromChoice,
  type HoldingSortKey, type SortDir,
} from '@/lib/portfolioView'
import type {
  EquityCurve, EquityCurveTrade, HoldingDeletePreview, PeriodInterval, PortfolioMetrics,
} from '@/types'
import { activeStep, visibleSteps, allStepsReady, isAskableDate, closeSourceLabel, closeKey, type TradeStep } from '@/lib/tradeEntry'
import { useCloseFill, useCloseRef } from '@/lib/useCloseFill'
import { checkTradePrice, priceWarnMessage, PRICE_WARN_TITLE, type PriceWarn } from '@/lib/priceDeviation'
import { StepSummary, CloseNote, NextButton, STEP_LABEL } from '@/components/portfolio/TradeSteps'

// 표시용 포맷터는 계산 불가를 '—'로 그린다. 0으로 위장하지 않는다.
//
// 예전에는 fn/fp 가 null 을 0 으로 바꿔 '0.00' / '+0.00%' 를 그렸다. 그러면
// '진짜 보합'과 '데이터 없음'이 화면에서 구분되지 않는다. 더 나쁜 것은 색이다 —
// 0 은 `>= 0` 을 통과하므로 계산 불가가 초록(이익)으로 칠해졌다. 보유 테이블에서
// 일변동률 칸은 '—' 인데 바로 옆 손익 칸은 초록 +0.00% 인 상태가 실제로 있었다.
//
// 필드마다 안전한 포맷터를 따로 두면 다음 필드에서 같은 일이 반복된다. 그래서
// 기본값을 안전한 쪽으로 뒤집었다.
const NA = '—'
const isNA = (v: number | null | undefined): boolean => v == null || isNaN(v as number)

const fn = (v: number | null | undefined, d = 2) => isNA(v) ? NA : (v as number).toFixed(d)
// 반올림해 0 이면 부호 없는 '0.00%' — '-0.00%'·'+0.00%' 를 내지 않는다 (lib/pct, 점검 2026-12-04).
const fp = (v: number | null | undefined, d = 2, sign = true) => signedPct(v, d, { sign })

/** 실적/배당 탭의 배당수익률 칸. 배당을 안 주는 것이 확인된 종목은 '배당 없음',
 *  모르면 '—'. 둘 다 0.00% 로 적지 않는다 (운영 실측 2026-12-02: 대한전선 0.00%). */
const divYieldText = (e: { div_yield: string | null; no_dividend?: boolean }) =>
  e.div_yield ?? (e.no_dividend ? '배당 없음' : NA)

// 계산에만 쓴다 (곱셈·비교·합계). **표시나 색 결정에 쓰지 말 것** — null 이 0 이
// 되므로, 색에 쓰면 계산 불가가 초록으로 칠해진다. 색은 chgColor 를 쓴다.
const fv = (v: number | null | undefined) => isNA(v) ? 0 : (v as number)

// 실현손익을 계산하지 못한 이유. 서버는 **코드**로 싣는다 — 문구는 표시
// 계층의 결정이다 (portfolio_calculator:422-426).
//
// 이 사전이 있어야 '—' 가 두 가지를 뜻하지 않는다. 매도가 없어서 0 인 것과
// 매도는 했는데 원가를 몰라 계산 못 한 것은 사용자가 할 수 있는 일이 다르다
// — 후자는 거래 이력을 고치면 풀린다 (§1.3).
const RPNL_REASON: Record<string, string> = {
  no_trade_log:       '거래 이력을 불러오지 못해 계산할 수 없습니다.',
  no_cost_basis:      '매수 기록 없는 매도가 있어 취득원가를 알 수 없습니다. 거래 이력에 해당 매수를 추가하면 계산됩니다.',
  missing_sale_price: '매도 단가가 비어 있는 거래가 있습니다.',
  missing_buy_price:  '매수 단가가 비어 있어 평단을 만들 수 없습니다.',
}

/** 실현손익 금액. 부호를 **통화기호 앞**에 둔다.
 *
 *  `formatPrice` 는 `기호 + 값` 이라 음수를 그대로 넘기면 `$-300.00` 이
 *  나온다 (실측). 부호가 숫자 안쪽에 묻혀 손실이 즉시 안 읽힌다. 절댓값을
 *  포맷하고 부호를 앞에 붙여 `-$300.00` / `-₩300` 으로 만든다.
 *
 *  양수에도 `+` 를 붙인다 — 손익은 부호가 값의 일부고, 옆 칸들이 이미
 *  `+1.06%` 처럼 부호를 달고 있어 여기만 빠지면 기준이 달라 보인다. */
const fmtRealized = (v: number | null | undefined) => {
  if (isNA(v)) return NA
  const n = v as number
  const sign = n > 0 ? '+' : n < 0 ? '-' : ''
  return sign + formatPrice(Math.abs(n))
}
/** 휴대폰 한 줄 지표 칸에 안 들어갈 때만 쓰는 축약 (+₩1,235만 / +$1.23M). 부호 규칙은 위와 같다. */
const fmtRealizedCompact = (v: number | null | undefined) => {
  if (isNA(v)) return NA
  const n = v as number
  const sign = n > 0 ? '+' : n < 0 ? '-' : ''
  return sign + formatCompact(Math.abs(n))
}

/** 실현손익 칸의 툴팁. **'—' 가 왜 '—' 인지** 를 여기서 말한다. */
function realizedTitle(m: PortfolioMetrics): string {
  if (m.realized_pnl == null) {
    return RPNL_REASON[m.realized_pnl_reason ?? ''] ?? '실현손익을 계산할 수 없습니다.'
  }
  if (!m.realized_sales) {
    return '매도 이력이 없습니다. 0 은 "아직 확정한 손익이 없다" 는 뜻입니다.'
  }
  const pct = m.realized_pnl_pct == null
    ? '수익률은 취득원가가 0 이라 계산할 수 없습니다.'
    : `수익률 ${fp(m.realized_pnl_pct)} (매도된 주식의 취득원가 ${formatPrice(m.realized_cost)} 기준 — 총 투자원가가 아니다).`
  return `매도 ${m.realized_sales}건으로 확정한 손익. ${pct}`
}


type PortfolioQueryOptions<T> =Omit<UseQueryOptions<T, Error, T, readonly unknown[]>, 'queryKey' | 'queryFn'>

/** 이 화면의 개인 데이터 쿼리 — `useDemoQuery` 에 **로그인 확인 중** 상태를 더한다.
 *
 *  `useDemoQuery` 는 로그인이 아니면 예시 데이터를 준다. 그런데 세션 복원·가입 확인 중
 *  (`loading`)에도 로그인이 아니라서 예시가 나갔고, 그동안 `LockedPreview` 는 깜빡임을
 *  막으려고 흐림을 걸지 않는다 — 가입 직후 `총 자산 $128,450.00` · AAPL $214.60 이
 *  **흐림 없이 내 것처럼** 보였다가 "등록된 포트폴리오가 없습니다" 로 바뀌었다
 *  (ISSUES Q-30). 확인이 끝날 때까지는 예시도 실제 값도 아닌 '불러오는 중' 이다.
 *  확인 결과 비로그인이면 그때부터 예시(흐림)다. */
function usePortfolioQuery<T>(
  key: unknown[], fn: () => Promise<T>, demo: T, options?: PortfolioQueryOptions<T>,
) {
  const { loading, isAuthed } = useAuth()
  const q = useDemoQuery<T>(key, fn, demo, options)
  if (loading && !isAuthed) {
    return { ...q, data: undefined, isLoading: true, isError: false, error: null } as unknown as typeof q
  }
  return q
}

// 거래 유형 이름·색은 lib/portfolioView.ts (tradeTypeLabel · tradeTypeColor) — 정정(ADJUST)이
// 생기면서 규칙이 늘어 node 로 재는 자리로 옮겼다.

// 상승 녹색 / 하락 빨강 / 0 또는 없음 → 회색 (0%를 녹색으로 칠하지 않는다).
// '0' 은 **보이는 자릿수로 반올림한 값**이다 (기본 소수 2자리 — fp 와 같다). −0.001 이 '0.00%' 로 보이는데
// 빨강이면 글자와 색이 어긋난다 (lib/pct).
const chgColor = (v: number | null | undefined, digits = 2) => {
  if (isNA(v)) return '#64748b'                 // 모름 — 값으로 만들지 않는다 (§2.3)
  const t = pctTone(v, digits)
  return t === 'up' ? '#10b981' : t === 'down' ? '#ef4444' : '#64748b'
}


const SECTORS = [
  'Technology','Healthcare','Financials','Consumer Discretionary',
  'Consumer Staples','Energy','Industrials','Materials',
  'Real Estate','Utilities','Communication Services','Other',
]

// 섹터 표기는 lib/sectors.ts 한 곳의 규칙(두 시장 모두 한글, 현금·기타 포함)을 쓴다
// (ISSUES Q-15·L-2 — 페어 "기술" · 상세 "Technology" · 데모 "Consumer Cyclical" 로 화면마다
// 달랐다). 이 파일에 따로 있던 표는 'Consumer Cyclical' 같은 야후 이름을 몰라 데모 도넛에
// 영문이 나갔다.
const sectorLabel = (s: string): string => toKoSector(s)

// 섹터 대표 ETF 의 표시 이름. 미국은 티커(XLK)가 널리 통용되지만 한국은
// '091160.KS' 를 알아보는 사람이 없다 — 어느 ETF 로 잰 수치인지 알려면
// 상품명이 필요하다.
const SECTOR_ETF_LABEL: Record<string, string> = {
  '091160.KS': 'KODEX 반도체',
  '091170.KS': 'KODEX 은행',
  '266390.KS': 'KODEX 경기소비재',
  '266420.KS': 'KODEX 헬스케어',
  '102960.KS': 'KODEX 조선',
  '266410.KS': 'KODEX 필수소비재',
  '117460.KS': 'KODEX 에너지화학',
  '117680.KS': 'KODEX 철강',
  '266370.KS': 'KODEX IT하드웨어',
}
const sectorEtfLabel = (etf: string) => SECTOR_ETF_LABEL[etf] ?? etf

// 섹터 테이블 API 레이블 (대문자) → 한글
const SECTOR_LABEL_KO: Record<string, string> = {
  'TECHNOLOGY':       '기술',
  'FINANCIALS':       '금융',
  'COMMUNICATION':    '커뮤니케이션',
  'CONSUMER_DISC':    '소비재',
  'HEALTHCARE':       '헬스케어',
  'INDUSTRIALS':      '산업재',
  'CONSUMER_STAPLES': '필수소비',
  'ENERGY':           '에너지',
  'UTILITIES':        '유틸리티',
  'MATERIALS':        '소재',
  'REAL_ESTATE':      '부동산',
  // 한국 전용 — KODEX 업종 ETF 가 미국 GICS 와 1:1 로 대응되지 않아
  // 실제 ETF 가 담는 업종 이름을 그대로 쓴다.
  'SHIPBUILDING':     '조선',
  'ENERGY_CHEM':      '에너지화학',
  'STEEL':            '철강',
  'IT_HARDWARE':      'IT하드웨어',
}

const SECTOR_COLORS = [
  '#3b82f6','#10b981','#f59e0b','#ef4444','#8b5cf6',
  '#06b6d4','#84cc16','#f97316','#ec4899','#94a3b8',
  '#a78bfa','#34d399','#fbbf24','#f87171',
]

// ── Marquee ───────────────────────────────────────────────────────────────────
const MARQUEE_CONFIG: { ticker: string; label: string; fmt: 'usd' | 'krw' | 'krw100' | 'plain' }[] = [
  { ticker: '^GSPC',    label: 'S&P500',   fmt: 'plain' },
  { ticker: '^IXIC',    label: 'NASDAQ',   fmt: 'plain' },
  { ticker: '^KS11',    label: 'KOSPI',    fmt: 'plain' },
  { ticker: '^KQ11',    label: 'KOSDAQ',   fmt: 'plain' },
  { ticker: '^N225',    label: 'NIKKEI',fmt: 'plain' },
  { ticker: 'BTC-USD',  label: 'BTC',      fmt: 'usd'   },
  { ticker: 'USDKRW=X', label: 'USD/KRW', fmt: 'krw'   },
  // 시세는 1엔당 원(약 8.5)이다. 원 단위로 반올림하면 '₩8' 이 되어 정보가 사라졌다.
  // 국내 표기 관행대로 100엔당(₩846.70)으로 보인다.
  { ticker: 'JPYKRW=X', label: 'JPY/KRW(100엔)', fmt: 'krw100' },
  { ticker: 'CL=F',     label: 'WTI',      fmt: 'usd'   },
]

function Marquee({ snapshot, exclude = [] }: { snapshot: any; exclude?: string[] }) {
  // 시세가 오기 전에도 줄 높이를 잡아 둔다 — 비워 두면(null) 휴대폰에서 시세가 도착하는 순간 이 줄이
  // 생기며 아래 전체가 44px 밀렸다 (모바일 CLS 측정 2026-12-04). 값은 그리지 않는다(빈 칸).
  if (!snapshot?.prices) {
    return (
      <div className="overflow-hidden bg-[#070d18] py-1.5 select-none" aria-hidden="true">
        <span className="inline-flex items-center mr-6 font-mono text-[14px]">&nbsp;</span>
      </div>
    )
  }
  const prices = snapshot.prices as Record<string, any>

  // 통화 기호는 market.ts 의 포맷터가 붙인다 (§2.4). BTC·WTI 는 글로벌 지표라 어느 화면에서나
  // 달러다. 예전에는 `$${toFixed}` 라 BTC 가 `$60583.94` 로 자리구분 없이 나왔다 (ISSUES Q-15).
  const fmtPrice = (price: number, fmt: 'usd' | 'krw' | 'krw100' | 'plain') => {
    if (fmt === 'krw100') return marketSymbol('KR') + (price * 100).toLocaleString('ko-KR', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    if (fmt === 'krw') return formatPrice(price, 'KR')
    if (fmt === 'usd') return formatPrice(price, 'US')
    // 지수는 소수 둘째 자리 **고정** — maximumFractionDigits 만 주면 끝자리 0 이 빠져
    // '24,129.5' 와 옆 고정 칸의 '24,129.50' 이 섞였다 (QA 2026-11-30).
    return formatIndex(price)
  }

  const renderItems = (suffix = '') =>
    MARQUEE_CONFIG.filter(c => !exclude.includes(c.ticker)).map(({ ticker, label, fmt }) => {
      const v = prices[ticker]
      if (!v) return null
      // 변동률이 없으면 0%로 위장하지 않고 '—' 로 표시.
      // 색은 앱 전체와 같은 **상승 초록 · 하락 빨강** (chgColor). 예전 마퀴만 한국식(상승 적색 ·
      // 하락 청색)이라 바로 아래 표·차트와 빨강의 뜻이 반대였다 (ISSUES Q-15).
      const p: number | null =
        v?.change_1d_pct == null || !Number.isFinite(v.change_1d_pct)
          ? null : Number(v.change_1d_pct)
      const col = chgColor(p)
      const price = fv(v?.price)
      if (!price) return null
      return (
        <span key={ticker + suffix} className="inline-flex items-center gap-1 mr-6 font-mono text-[14px]">
          <span className="font-bold text-[#e2e8f0]">{label}</span>
          <span className="text-[#cbd5e1]">{fmtPrice(price, fmt)}</span>
          <span style={{ color: col }}>{signedPct(p, 2)}</span>
        </span>
      )
    })

  return (
    <div className="overflow-hidden bg-[#070d18] py-1.5 select-none">
      <div className="whitespace-nowrap animate-marquee inline-block">
        {renderItems('')}
        <span className="text-[#1e2d40] mr-6">·</span>
        {renderItems('_2')}
        <span className="text-[#1e2d40] mr-6">·</span>
      </div>
    </div>
  )
}

// ── 지수 바 (시장별 고정 2개 + 직접 만든 마퀴) ──────────────────────────────
// 지금 보고 있는 시장의 대표 지수 둘은 왼쪽에 고정하고, 나머지는 마퀴로 흘린다.
//
// 2026-10 에 마퀴를 TradingView 티커 테이프로 바꿨다가 되돌렸다. 위젯 아래의
// 'TradingView 제공' 줄을 없애고 싶었는데, TradingView 약관(Policies §4)이 위젯
// 출처 표기를 "원래 설계대로 유지" 하라고 하고, 그 줄은 닫힌 섀도 DOM 안이라
// 기술적으로도 숨길 수 없다(hide-logo·no-links 속성도 그 줄은 남긴다).
// 위젯은 KOSPI·KOSDAQ·S&P500·NASDAQ 원 지수도 표시하지 못했다.
const FIXED_INDICES: Record<Market, { ticker: string; label: string }[]> = {
  KR: [{ ticker: '^KS11', label: 'KOSPI' }, { ticker: '^KQ11', label: 'KOSDAQ' }],
  US: [{ ticker: '^GSPC', label: 'S&P500' }, { ticker: '^IXIC', label: 'NASDAQ' }],
}

function IndexBar({ snapshot }: { snapshot: any }) {
  const market = useMarket()
  const prices = (snapshot?.prices ?? {}) as Record<string, any>

  const fixed = FIXED_INDICES[market].map(({ ticker, label }) => {
    const v = prices[ticker]
    const price = fv(v?.price)
    // 값이 없으면 0 으로 위장하지 않고 '—' (§1.3a). 스냅샷이 아직 안 왔을 때도 같다.
    const p: number | null =
      v?.change_1d_pct == null || !Number.isFinite(v.change_1d_pct) ? null : Number(v.change_1d_pct)
    // 마퀴·앱 전체와 같은 색 (상승 초록 · 하락 빨강) — 한 화면 안에서 색의 뜻이 같아야 한다.
    const col = chgColor(p)
    return (
      <div key={ticker} className="flex flex-col justify-center px-3 border-r border-[#1e2d40] font-mono min-w-0">
        <span className="text-[11px] font-bold text-[#94a3b8] tracking-wider">{label}</span>
        <span className="text-[13px] text-[#e2e8f0] tabular-nums whitespace-nowrap">
          {price ? formatIndex(price) : '—'}
          <span className="ml-1.5 text-[12px]" style={{ color: col }}>
            {signedPct(p, 2)}
          </span>
        </span>
      </div>
    )
  })

  return (
    // 좁은 화면에서는 고정 지수 줄과 마퀴 줄을 나눈다 — 한 줄에 두면 고정 둘이 폭을
    // 거의 다 써서 마퀴가 40px 남짓만 남았다.
    // 바깥은 flex-shrink-0 — 위아래(지표 바·검색 바)와 같다. 세로 flex 안에서 이
    // 줄만 줄어들 수 있으면 두 줄이 서로 위로 겹친다 (B-7). 마퀴 줄은 overflow-hidden
    // 으로 제 칸 밖으로 나가지 않게 한다.
    <div className="flex-shrink-0 bg-[#070d18] border-b border-[#1e2d40] select-none flex flex-col md:flex-row md:items-stretch">
      <div className="flex-shrink-0 flex py-1 border-b border-[#1e2d40] md:border-b-0">
        {fixed}
      </div>
      <div className="flex-1 min-w-0 min-h-0 overflow-hidden flex items-center">
        <Marquee snapshot={snapshot} exclude={FIXED_INDICES[market].map(f => f.ticker)} />
      </div>
    </div>
  )
}

// 자동 섹터 분류 — 등록 직후 서버의 백그라운드 조회와 경주한다 (아래 TradeBar 의 효과 주석).
// 첫 시도는 바로, 그 뒤는 간격을 두고 최대 이 횟수까지.
const AUTO_SECTOR_TRIES = 3
const AUTO_SECTOR_RETRY_MS = 4_000

// ── Metric Pill ───────────────────────────────────────────────────────────────
// md 이상은 가로 띠의 알약, 휴대폰은 격자의 칸 (모바일 감사 T-09 — 8개 알약 띠가 711px 이라
// 보유 종목 수익·실현 손익·베타·변동성이 옆으로 밀어야만 보였다). 휴대폰 크기는 여기 클래스가 정한다 —
// mobile.css 의 `.metric-pill*` 규칙(띠용 여백·11px 라벨)이 걸리지 않게 그 클래스 이름은 쓰지 않는다.
// phone: 가로로 눕힌 휴대폰(폭 768 이상)의 카드 모양 — `md:` 클래스를 빼고 4열 격자에 한 칸씩
// (휴대폰 6열 격자의 col-span 도 뺀다). 순서(order-first)는 휴대폰과 같다: 보유 평가액·실현 손익이 맨 앞.
const phoneCls = (c?: string) => c?.split(/\s+/).filter(t => !t.startsWith('md:') && !t.startsWith('col-span-')).join(' ')
// 지표의 쉬운 말 풀이 — (i) 단추가 연다 (운영자 결정 2026-12-02).
// 계산 방식(시간가중·평가액 ÷ 원가 같은 식)은 쓰지 않는다 — 무슨 뜻이고 어떻게 읽는지만 (운영자 지시 2026-12-02).
// 포트폴리오 v2(2026-12-03): 현금 개념이 없어져 모든 지표가 보유 종목 기준이다.
const HOLDING_RETURN_HELP =
  '지금 들고 있는 종목이 산 값(평단가)보다 얼마나 올랐는지예요. ' +
  "이미 팔아서 확정한 손익은 '실현 손익'에 따로 보여 드려요."
const HOLDINGS_VALUE_HELP =
  '지금 들고 있는 종목을 현재 가격으로 쳤을 때의 금액이에요. 시세를 못 받은 종목은 산 값으로 쳐요.'
// 띠 여백: 1440×900 에서 8칸 합(약 1,250px)이 띠 폭(1,042px)을 넘어 베타·변동성이 띠 안 가로 스크롤
// 뒤로 잘렸다. 1800px 미만은 좌우 여백 12px · 라벨 자간 wider 로 줄여 1440 에서 다 들어가게 하고,
// 그보다 넓은 화면은 예전(24px · widest) 그대로 (2026-12-02).
// 그래도 한국 금액(₩17,227,350 · +₩1,475,065)이면 1440 에서 29px, 1366 에서 103px 넘쳐 마지막 칸 '변동성' 이
// 시계 뒤로 잘렸다 (시나리오 검증 KR F4). 1600px 미만은 여백 8px · 라벨 15px · 값 20px 로 한 단계 더 줄인다 —
// 1366 에서 한국 계좌(₩1억대 금액 포함)까지 한 줄에 들어간다. 1600 이상은 그대로.
// info: 라벨 옆 (i) 설명 단추(components/InfoTip) — 기준이 헷갈리는 칸만. title 툴팁은 휴대폰에서
// 안 보인다. 단추는 음수 여백으로 누름 칸만 넓히고 라벨 줄의 폭·높이는 아이콘 크기만큼만 쓴다.
// fit: 휴대폰 첫 줄(보유 평가액 · 실현 손익 · 1DAY 세 칸, 칸당 약 98px)에서 값이 칸보다 길면 글자를
// 줄인다(15px → 최소 11px). 그래도 안 들어가면 `compact`(축약 금액)로 바꾼다. 말줄임·줄바꿈은 하지 않는다.
const FIT_MAX_PX = 15
const FIT_MIN_PX = 11
let fitCanvas: HTMLCanvasElement | null = null
function useFitText(text: string, compact: string | undefined, enabled: boolean) {
  const ref = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState<{ px: number; useCompact: boolean } | null>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!enabled || !el) { setFit(null); return }
    const measure = () => {
      const avail = el.clientWidth
      if (!avail) return
      const cs = getComputedStyle(el)
      fitCanvas ??= document.createElement('canvas')
      const ctx = fitCanvas.getContext('2d')
      if (!ctx) return
      const widthAt = (t: string, px: number) => {
        ctx.font = `${cs.fontWeight} ${px}px ${cs.fontFamily}`
        return ctx.measureText(t).width
      }
      const fitPx = (t: string) => {
        const w = widthAt(t, FIT_MAX_PX)
        return w <= avail ? FIT_MAX_PX : Math.floor((FIT_MAX_PX * avail / w) * 2) / 2
      }
      let px = fitPx(text)
      let useCompact = false
      if (px < FIT_MIN_PX && compact && compact !== text) {
        useCompact = true
        px = fitPx(compact)
      }
      setFit({ px: Math.max(FIT_MIN_PX, px), useCompact })
    }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    document.fonts?.ready.then(measure).catch(() => { /* 글꼴 대기 실패 — 처음 잰 값 그대로 */ })
    return () => ro.disconnect()
  }, [text, compact, enabled])
  return { ref, fit: enabled ? fit : null }
}

function Pill({ label, value, compactValue, color, title, info, className, phone = false, fit = false }: {
  label: string; value: string; compactValue?: string; color?: string; title?: string; info?: React.ReactNode
  className?: string; phone?: boolean; fit?: boolean
}) {
  const { ref: valueRef, fit: fitted } = useFitText(value, compactValue, fit)
  const shown = fitted?.useCompact && compactValue ? compactValue : value
  return (
    <div data-reveal className={cn(
      'min-w-0 rounded-md border border-[#1e2d40] bg-[#0b1220] px-2.5 py-1.5 text-left',
      !phone && 'md:rounded-none md:border-0 md:border-r md:bg-transparent md:text-center md:px-2 min-[1600px]:px-3 min-[1800px]:px-6 md:py-3 md:last:border-r-0 md:flex-shrink-0',
      phone ? phoneCls(className) : className,
    )}
         title={title}>
      {/* (i) 가 붙은 라벨은 휴대폰 칸(약 98px)에 한 줄로 안 들어간다('보유 종목 수익' + 아이콘) — 그 칸만
          낱말 단위로 줄을 넘기고(아이콘은 마지막 낱말에 붙는다), md 이상은 한 줄. */}
      <div className={cn('text-[0.75rem] text-[#cbd5e1] font-bold tracking-normal uppercase',
        info ? 'whitespace-normal break-keep' : 'whitespace-nowrap',
        !phone && 'md:whitespace-nowrap md:text-[15px] min-[1600px]:text-[17px] md:tracking-wide min-[1600px]:tracking-wider min-[1800px]:tracking-widest')}>
        {label}{info && <>{' '}{info}</>}
      </div>
      {/* 색 미지정(중립) 값은 인라인 style 대신 클래스로 — 라이트모드에서 light-theme.css 가
          text-[#e2e8f0] 를 검정으로 재정의해야 흰 배경에서 읽힌다. 인라인 style 은 그 재정의가 닿지 않는다. */}
      <div ref={valueRef}
        className={`text-[15px]${phone ? '' : ' md:text-[20px] min-[1600px]:text-[22px]'} font-mono font-bold mt-0.5 tabular-nums whitespace-nowrap${fit ? ' overflow-hidden' : ''}${color ? '' : ' text-[#e2e8f0]'}`}
        style={{ ...(color ? { color } : {}), ...(fitted ? { fontSize: `${fitted.px}px` } : {}) }}
        title={shown !== value ? value : undefined}
      ><CountUp text={shown} /></div>
    </div>
  )
}

const TRADE_OPEN_LABEL = '종목 추가 매수/매도'
/** 직접 친 가격(보유 행 매도 · 거래 수정)의 그날 종가를 못 받았을 때 — 기록 전 가격 확인 없이 기록된다. */
const CLOSE_REF_FAIL_NOTE = '그날 종가를 불러오지 못했습니다 — 가격을 한 번 더 확인해 주세요'

// ── 휴대폰 입력 화면 ─────────────────────────────────────────────────────────
// 매수/매도·매도·거래 수정을 휴대폰에서는 **화면 전체**로 연다 (md 이상은 각자 인라인).
//
// 예전에는 아래에서 올라오는 시트(items-end)였다. 두 가지가 깨졌다 (모바일 감사 T-01·T-08):
//  - 화상 키보드는 보이는 영역만 줄인다(iOS·안드로이드 크롬 기본). 바닥에 붙은 시트의 입력칸·
//    확인 버튼이 키보드 뒤로 갔고, 종목 제안 목록은 위로 펴져 제목과 ✕ 를 덮었다.
//  - 배경을 누르면 닫혔는데, 시트를 연 손가락의 합성 click 이 막 생긴 배경에 떨어져 열리자마자
//    닫혔다 (매도 버튼이 pointerdown 으로 열던 때). 전체 화면에는 '배경' 이 없다.
// 입력칸이 화면 위쪽에 있으니 키보드가 올라와도 가리지 않고, 닫기는 머리글의 ✕ 하나다.
function MobileSheet({ label, title, titleClass, onClose, children }: {
  label: string
  title: React.ReactNode
  titleClass?: string
  onClose: () => void
  children: React.ReactNode
}) {
  return (
    <div role="dialog" aria-modal="true" aria-label={label}
      className="md:hidden fixed inset-0 z-[110] flex flex-col bg-[#0b0f1a]">
      <div className="flex-shrink-0 flex flex-nowrap items-center justify-between gap-2 border-b border-[#1e2d40] bg-[#060b14] pl-4 pr-1.5 py-1.5 pt-[max(0.375rem,env(safe-area-inset-top))]">
        <h3 className={cn('min-w-0 text-[15px] font-bold text-[#e2e8f0] break-keep', titleClass)}>{title}</h3>
        <button type="button" onClick={onClose} aria-label="닫기"
          className="flex h-11 w-11 flex-shrink-0 [align-items:center] justify-center rounded-lg text-[#94a3b8] hover:bg-[#0d1526] hover:text-[#e2e8f0]">
          <X className="w-5 h-5" />
        </button>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain px-4 pt-4 pb-[calc(1.5rem+env(safe-area-inset-bottom))] space-y-4">
        {children}
      </div>
    </div>
  )
}

/** 휴대폰 입력 화면의 칸 하나 — 자리표시자만으로는 무슨 칸인지 입력하는 동안 사라진다. */
function SheetField({ label, children, className }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <label className={cn('block min-w-0', className)}>
      <span className="mb-1 block text-[12px] font-semibold text-[#94a3b8] break-keep">{label}</span>
      {children}
    </label>
  )
}

// 휴대폰 입력 화면의 입력칸 — 높이 44px, 폭은 칸을 꽉 채운다. 글씨 16px 은 iOS 확대 방지.
const SHEET_INPUT = 'block w-full min-w-0 h-11 rounded-md border border-[#1e2d40] bg-[#0b1220] px-3 text-[16px] text-[#e2e8f0] placeholder-[#334155] focus:outline-none focus:border-[#10b981]'

// ── Clock ─────────────────────────────────────────────────────────────────────
function Clock() {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000)
    return () => clearInterval(id)
  }, [])
  const kr = now.toLocaleTimeString('ko-KR', { timeZone: 'Asia/Seoul', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
  const ny = now.toLocaleTimeString('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
  // 모바일에서는 오른쪽에 세로로 세우면 폭을 40% 넘게 먹는다.
  // 아래쪽에 가로 한 줄로 눕혀 본문 폭을 돌려준다.
  return (
    <div className="hidden md:flex w-full md:w-auto flex-shrink-0 border-t md:border-t-0 md:border-l border-[#1e2d40]
                    flex-row md:flex-col justify-end items-center md:items-end
                    gap-3 md:gap-2 px-3 min-[1600px]:px-5 py-1 md:py-3">
      <div className="flex items-center gap-1.5 md:gap-3">
        <span className="text-[9px] md:text-[11px] text-[#64748b] md:text-[#94a3b8] font-bold tracking-wide">서울</span>
        <span className="text-[11px] md:text-[13px] font-mono font-semibold md:font-bold text-[#94a3b8] md:text-[#e2e8f0] tabular-nums">{kr}</span>
      </div>
      <div className="flex items-center gap-1.5 md:gap-3">
        <span className="text-[9px] md:text-[11px] text-[#64748b] md:text-[#94a3b8] font-bold tracking-wide">뉴욕</span>
        <span className="text-[11px] md:text-[13px] font-mono font-semibold md:font-bold text-[#94a3b8] md:text-[#cbd5e1] tabular-nums">{ny}</span>
      </div>
    </div>
  )
}

/**
 * "보유 종목 없음" 안내.
 * 조회 실패와 구분해서 쓴다 — 방금 가입한 사용자에게 "불러오지 못했습니다"가
 * 뜨면 뭔가 고장난 것처럼 보인다.
 */
function EmptyHoldings({ compact, label = '보유 종목 없음' }: { compact?: boolean; label?: string }) {
  return compact ? (
    <div className="flex items-center gap-2 px-4 py-2 text-xs text-[#64748b]">
      <Briefcase className="w-3.5 h-3.5" />
      <span>{label}</span>
      <span className="text-[#374151]">· 종목을 추가하면 지표가 계산됩니다</span>
    </div>
  ) : (
    <div className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center">
      <Briefcase className="w-8 h-8 text-[#1e2d40]" />
      <p className="text-sm text-[#64748b]">{label}</p>
      <p className="text-[11px] text-[#374151]">보유 종목을 추가하면 여기에 표시됩니다</p>
    </div>
  )
}

// ── 포트폴리오 그래프: 종목 수익률(선) · 기간별 수익(막대) ─────────────────────
// 포트폴리오 v2 (운영자 결정 2026-12-03). 예전 '총자산 수익률' 그래프(현금 포함 시간가중 + 기준 지수
// 비교선)를 대신한다. 현금 개념이 없어졌고, 평가손익률과 지수 누적수익은 같은 잣대가 아니라서
// 지수 비교는 기간별 막대로 옮겼다.
type ChartTab = 'curve' | 'period'
const CHART_TABS: { key: ChartTab; label: string }[] = [
  { key: 'curve', label: '종목 수익률' },
  { key: 'period', label: '기간별 수익' },
]
// (i) 풀이 — 무슨 뜻이고 어떻게 읽는지만. 계산 방식은 쓰지 않는다 (운영자 지시 2026-12-02).
// 운영자 지시(2026-12-04): 무엇을 보여 주는지만 짧게 — 조작법(마우스·톡)은 쓰지 않는다.
const CURVE_HELP =
  '날마다 그날 보유한 종목들이 산 가격보다 얼마나 올랐는지 보여 줘요. 점선은 사고판 날이에요.'
const PERIOD_HELP =
  '기간별로 내 보유 종목의 수익률을 같은 기간 벤치마크 지수와 나란히 비교해요.'
const NO_TRADES: EquityCurveTrade[] = []

// ── 거래 쓰기 뒤 '갱신 중' (점검 2026-12-04) ─────────────────────────────────
// 보유 패널의 쓰기 mutation(거래 기록·매도·수정·삭제·기록에서 지우기)은 모두 이 키를 단다. onSuccess 가
// 다시 받기를 기다리므로(HoldingsPanel `_invalidateAll`), 이 키의 mutation 이 도는 동안 = 서버 쓰기 +
// 새 값 도착 전. 그동안 영향받는 카드(지표 · 수익률 그래프 · 보유 · 섹터)에 작게 '갱신 중' 을 띄운다.
// 옛 값을 지우거나 미리 고친 값을 그리지 않는다 — 진짜 값이 오면 바뀐다.
const PORTFOLIO_WRITE_KEY = ['portfolio-write']
/** 다시 받기를 기다리는 상한 — 서버가 멈춰도 단추·표지가 영영 '처리 중' 에 갇히지 않게. */
const REFRESH_WAIT_MAX_MS = 15_000

function WriteRefreshing({ className }: { className?: string }) {
  const n = useIsMutating({ mutationKey: PORTFOLIO_WRITE_KEY })
  if (!n) return null
  return (
    <span data-testid="write-refreshing" role="status" aria-live="polite"
      className={cn('inline-flex flex-nowrap items-center gap-1 whitespace-nowrap text-[11px] text-[#94a3b8]', className)}>
      <Loader2 className="h-3 w-3 animate-spin" aria-hidden />갱신 중
    </span>
  )
}

/** 휴대폰 입력 화면의 서버 거절 사유 — 기록·저장 단추 바로 위. role=alert 로 읽기 도구에도 알린다. */
function SheetError({ text, testId }: { text: string; testId?: string }) {
  if (!text) return null
  return (
    <div role="alert" data-testid={testId}
      // 격자 — mobile.css 가 휴대폰의 flex 줄을 모두 wrap 으로 바꿔 ✕ 가 문장 위 줄로 떨어졌다.
      className="grid grid-cols-[auto_minmax(0,1fr)] items-start gap-1.5 rounded-md border border-[#ef4444]/40 bg-[#ef4444]/10 px-3 py-2 text-[13px] leading-snug text-[#ef4444] break-keep [overflow-wrap:anywhere]">
      <X className="mt-0.5 h-4 w-4" aria-hidden /><span>{text}</span>
    </div>
  )
}
const CHIP_GROUP = 'flex flex-nowrap w-full md:w-auto gap-0.5 bg-[#070d18] border border-[#1e2d40] rounded p-0.5'
const chipCls = (on: boolean) => cn(
  'flex-1 md:flex-none min-h-10 md:min-h-0 whitespace-nowrap text-[11px] px-2.5 py-1 rounded font-bold transition-colors duration-100',
  on ? 'bg-[#10b981] text-[#0b0f1a]' : 'text-[#94a3b8] hover:text-[#cbd5e1]')

function PortfolioCharts({ curveQ, metrics }: {
  curveQ: { data?: EquityCurve; isLoading: boolean; isError: boolean; refetch: () => unknown }
  metrics?: PortfolioMetrics
}) {
  const names = useTickerNames()
  const market = useMarket()
  const { theme } = useTheme()
  const isMobile = useIsMobile()
  const [tab, setTab] = useState<ChartTab>('curve')
  const [range, setRange] = useState<CurveRange>('ALL')
  const [interval, setPeriodInterval] = useState<PeriodInterval>('1m')
  // 기간별 수익은 그 탭을 열 때만 묻는다. 키에 간격을 넣는다 (시장은 useDemoQuery 가 붙인다).
  const periodQ = usePortfolioQuery(['period-returns', interval], () => getPeriodReturns(interval),
    demoPeriodReturns(interval), { staleTime: 300_000, enabled: tab === 'period' })

  // 툴팁의 종목 이름 — 이름 사전이 바뀔 때만 새 함수 (그래프가 매 렌더 다시 만들어지지 않게)
  const nameOf = useCallback((t: string) => displayTicker(t, names), [names])
  // 모양이 다른 응답(예: 배포가 어긋나 옛 서버가 배열을 준 경우)은 그리지 않고 실패로 말한다 —
  // 그대로 읽으면 화면 전체가 오류 경계로 떨어진다 (§2.3: 실패는 신호를 남긴다).
  const curveBad = curveQ.data != null && !Array.isArray(curveQ.data.points)
  const curve = curveBad ? undefined : curveQ.data
  const today = marketToday(market)
  // 마지막 점의 세션(시간외 체결가인가)은 서버가 응답 꼭대기에 한 번 싣는다 — 마지막 점에 붙여 그래프와
  // 머리가 같은 값을 읽게 한다. 점 안에 실려 와도 그대로 쓴다.
  const points = useMemo(() => {
    if (!curve) return []
    const all = curve.points
    const withSession = curve.session && all.length
      ? [...all.slice(0, -1), { ...all[all.length - 1], session: curve.session }]
      : all
    return sliceByRange(withSession, range, today)
  }, [curve, range, today])
  const trades = curve?.trades ?? NO_TRADES
  // 머리의 '기준일 · 값' 은 보이는 구간의 마지막 점 그대로 — 전량 매도 뒤 며칠 전 값으로 거슬러
  // 올라가지 않는다 (lib/portfolioCharts.curveHead).
  const head = curveHead(points)
  const lastAfterHours = afterHoursLabel(points[points.length - 1]?.session)
  // 곡선이 첫 거래보다 늦게 시작하면(보관 범위 · 그 앞 일봉 없음) 그 사실을 적는다 (O-1).
  const historyNote = historyNoteText(metrics)
  const curveEmpty = !curveQ.isLoading && !curveQ.isError && curve?.is_empty === true
  const hasAnyValue = !!curve && hasCurveValue(curve.points)

  const periodBad = periodQ.data != null && !Array.isArray(periodQ.data.periods)
  const period = periodBad ? undefined : periodQ.data
  const periodEmpty = !periodQ.isLoading && !periodQ.isError && period?.is_empty === true

  const emptyNote = (
    <div className="flex items-center justify-center gap-2 px-4 pb-4 pt-1 text-center text-[11px] text-[#64748b]">
      <Briefcase className="h-3.5 w-3.5 flex-shrink-0" />
      <span>포트폴리오를 등록하면 여기에 수익률 그래프가 그려집니다</span>
    </div>
  )
  const boxStyle = { margin: isMobile ? '0 0 8px' : '0 12px 8px', border: '1px solid rgba(255,255,255,0.12)', borderRadius: 4 }
  const failed = (message: string, retry: () => unknown) => (
    <div className="flex flex-col items-center justify-center gap-2" style={{ height: 260 }}>
      <span className="text-[13px] text-[#ef4444]">{message}</span>
      <button type="button" onClick={() => { void retry() }} className="btn-secondary px-3 py-1 text-[12px]">재시도</button>
    </div>
  )
  const loading = (
    <div className="flex items-center justify-center" style={{ height: 260 }}>
      <span className="text-[13px] text-[#94a3b8] font-mono">불러오는 중…</span>
    </div>
  )

  return (
    <div className="px-4 pt-2 pb-3 border-b border-[#1e2d40]">
      {/* 머리: 그래프 종류 탭(+ 풀이) · 기간 칩 / 간격 칩. 휴대폰은 두 줄 — 탭 줄, 칩 줄(화면 폭). */}
      <div className="flex flex-col gap-2 mb-2 md:flex-row md:items-center md:justify-between">
        <div className="flex flex-nowrap items-center gap-1 min-w-0">
          <div role="tablist" aria-label="그래프 종류" className="flex flex-1 md:flex-none flex-nowrap">
            {CHART_TABS.map(t => (
              <button key={t.key} type="button" role="tab" aria-selected={tab === t.key}
                data-testid={`chart-tab-${t.key}`}
                onClick={() => setTab(t.key)}
                className={cn('tab flex-1 md:flex-none min-h-10 md:min-h-0 px-3 py-2 text-[12px] tracking-normal md:tracking-[2px]',
                  tab === t.key && 'tab-on')}>
                {t.label}
              </button>
            ))}
          </div>
          <InfoTip label={`${tab === 'curve' ? '종목 수익률' : '기간별 수익'} 설명`}
            title={tab === 'curve' ? '종목 수익률' : '기간별 수익'} testId="info-chart">
            {tab === 'curve' ? CURVE_HELP : PERIOD_HELP}
          </InfoTip>
          <WriteRefreshing className="ml-1" />
        </div>
        {tab === 'curve' ? (
          <div className={CHIP_GROUP} role="group" aria-label="기간">
            {CURVE_RANGES.map(r => (
              <button key={r.key} type="button" onClick={() => setRange(r.key)} title={r.title}
                aria-pressed={range === r.key} className={chipCls(range === r.key)}>
                {r.label}
              </button>
            ))}
          </div>
        ) : (
          <div className={CHIP_GROUP} role="group" aria-label="간격">
            {PERIOD_INTERVALS.map(r => (
              <button key={r.key} type="button" onClick={() => setPeriodInterval(r.key)}
                aria-pressed={interval === r.key} className={chipCls(interval === r.key)}>
                {r.label}
              </button>
            ))}
          </div>
        )}
      </div>

      {tab === 'curve' && (
        <>
          {curveQ.isLoading && loading}
          {(curveQ.isError || curveBad) && failed('종목 수익률을 불러오지 못했습니다', curveQ.refetch)}
          {/* 등록한 것이 하나도 없다고 서버가 말한 경우는 낮게 — 빈 그래프 자리가 보유 패널의
              '포트폴리오 등록하기' 를 화면 밖으로 밀었다 (실측). */}
          {curveEmpty && emptyNote}
          {!curveQ.isLoading && !curveQ.isError && !curveEmpty && curve && !hasAnyValue && (
            <div className="flex flex-col items-center justify-center gap-1 text-center" style={{ height: 200 }}>
              <span className="text-sm text-[#64748b]">아직 그래프를 그릴 종가가 없습니다</span>
              <span className="text-[11px] text-[#374151]">첫 거래일 이후 장 마감 종가가 쌓이면 표시됩니다</span>
            </div>
          )}
          {hasAnyValue && !curveQ.isError && (
            <>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 mb-2 md:px-3">
                <span className="inline-flex flex-nowrap items-center gap-2 whitespace-nowrap">
                  <span className="text-[12px] text-[#94a3b8]">{head ? `${head.date.slice(5).replace('-', '/')} 기준` : '보유 종목 수익률'}</span>
                  {head?.noHoldings ? (
                    <span data-testid="curve-last-pct" data-state="no-holdings" className="text-[12px] text-[#94a3b8]">보유 종목 없음</span>
                  ) : (
                    <span data-testid="curve-last-pct" className="text-sm font-mono font-bold tabular-nums"
                      style={{ color: chgColor(head?.pct) }}>
                      {fp(head?.pct, 2)}
                    </span>
                  )}
                  {lastAfterHours && (
                    <span data-testid="equity-after-hours" title={lastAfterHours.title} className="badge badge-warn text-[10px]">
                      {lastAfterHours.text}
                    </span>
                  )}
                </span>
                {/* 범례 — 점선 = 거래한 날, 점 색 = 매수 · 매도 · 같은 날 둘 다. 색은 그래프의 점과 같은 상수
                    (TRADE_DAY_COLOR) — 예전에는 주황(같은 날 매수·매도) 설명이 없었다 (US3-4). */}
                <span data-testid="curve-legend" className="inline-flex flex-nowrap items-center gap-1.5 text-[11px] text-[#94a3b8] whitespace-nowrap">
                  <svg width="8" height="14" aria-hidden className="flex-shrink-0">
                    <line x1="4" y1="0" x2="4" y2="14" stroke="#94a3b8" strokeWidth="1" strokeDasharray="3 3" />
                  </svg>
                  거래한 날
                  {TRADE_DAY_LEGEND.map((it, k) => (
                    <span key={it.kind} title={it.title} className={cn('inline-flex items-center gap-1', k === 0 ? 'ml-1.5' : 'ml-1')}>
                      <span aria-hidden style={{ color: TRADE_DAY_COLOR[it.kind] }}>●</span>{it.label}
                    </span>
                  ))}
                </span>
              </div>
              {historyNote && range === 'ALL' && (
                <div data-testid="equity-history-note" className="mb-1 text-[11px] text-[#94a3b8] md:mx-3">{historyNote}</div>
              )}
              {points.some(p => p.return_pct != null) ? (
                <div data-reveal="wipe" style={boxStyle}>
                  <HoldingReturnChart points={points} trades={trades} holdingTickers={curve?.holding_tickers} market={market} nameOf={nameOf}
                    theme={theme} compact={isMobile} height={isMobile ? 260 : 300} />
                </div>
              ) : (
                <div className="flex items-center justify-center text-center text-[12px] text-[#64748b]" style={{ height: 160 }}>
                  이 기간에는 보유 종목이 없었어요 — 기간을 넓혀 보세요
                </div>
              )}
            </>
          )}
        </>
      )}

      {tab === 'period' && (
        <>
          {periodQ.isLoading && loading}
          {(periodQ.isError || periodBad) && failed('기간별 수익을 불러오지 못했습니다', periodQ.refetch)}
          {periodEmpty && emptyNote}
          {!periodQ.isLoading && !periodQ.isError && !periodEmpty && period && period.periods.length === 0 && (
            <div className="flex items-center justify-center text-center text-[12px] text-[#64748b]" style={{ height: 160 }}>
              아직 기간 수익을 계산할 거래가 없습니다
            </div>
          )}
          {!periodQ.isError && !periodEmpty && period && period.periods.length > 0 && (
            <div data-reveal style={{ margin: isMobile ? '0 0 4px' : '0 12px 4px' }}>
              {/* key — 간격·시장이 바뀌면 쪽 넘김을 처음(최근 쪽)부터 */}
              <PeriodReturnsChart key={`${market}-${interval}`} data={period} market={market} nameOf={nameOf} theme={theme} compact={isMobile} height={isMobile ? 240 : 260} />
            </div>
          )}
        </>
      )}
    </div>
  )
}

// ── Holdings + History Panel ──────────────────────────────────────────────────
// 보유 표 열. key 가 있는 열은 머리글을 눌러 정렬한다 (ISSUES P-17).
// 평가액은 좁은 화면에서 숨긴다 — 390px 에서 열 열 개는 넘친다.
const HOLDING_COLS: { label: string; key?: HoldingSortKey; cls?: string }[] = [
  { label: '티커', key: 'ticker' },
  { label: '평단가' },
  { label: '수량' },
  { label: '현재가' },
  { label: '평가액', key: 'market_value', cls: 'hidden sm:table-cell' },
  { label: '__chg__', key: 'chg_pct' },          // 머리글은 dailyChangeHeader 가 정한다
  { label: '누적수익률', key: 'pnl_pct' },
  { label: '비중', key: 'weight' },
  { label: '' },                                  // 매도 · 기록에서 지우기 (한 칸)
]

function HoldingsPanel({ holdQ, rawHoldings, rawLoading = false, rawFetching = false, rawError = false, onTickerClick }: {
  holdQ: any
  rawHoldings: Record<string, any>
  /** 원시 보유를 아직 받는 중. 그동안은 '비었다' 고 판단하지 않는다 — 판단하면
   *  로그인 직후 "등록된 포트폴리오가 없습니다" 가 잠깐 떴다가 표로 바뀐다. */
  rawLoading?: boolean
  /** 원시 보유를 다시 받는 중 (무효화 뒤). */
  rawFetching?: boolean
  /** 원시 보유 조회가 실패했고 손에 든 값도 없다 — 보유가 있는지 모른다. */
  rawError?: boolean
  onTickerClick?: (ticker: string) => void
}) {
  const names = useTickerNames()
  // 통화 표기는 시장을 따른다. 한국 화면에 (USD) 라고 적혀 있으면
  // 사용자가 원화를 달러로 잘못 입력한다.
  const tradeMarket = useMarket()

  // 종목을 무엇으로 부를지는 시장마다 다르다.
  // 미국은 티커(AAPL)가 이미 이름 노릇을 하므로 그대로 쓴다. 한국은 코드
  // (034020.KS)만 봐서는 어느 회사인지 알 수 없어 **이름만** 쓴다 — 코드를 밑에
  // 작게 붙이던 것도 뺐다 (사용자 요청). 행에 이름이 없으면 사전에서, 거기도
  // 없으면 티커로 떨어진다.
  const holdingLabel = (h: { ticker: string; name?: string | null }) =>
    tradeMarket === 'KR'
      ? (h.name && h.name !== h.ticker ? h.name : displayTicker(h.ticker, names))
      : h.ticker
  const labelOf = (ticker: string) =>
    holdingLabel((holdQ.data || []).find((h: any) => h.ticker === ticker) ?? { ticker })

  const qc = useQueryClient()
  const { isAuthed } = useAuth()
  // 거래 입력·수정을 어느 쪽(인라인 / 휴대폰 입력 화면)에 **하나만** 그릴지. 둘 다 그려 CSS 로
  // 숨기면 autoFocus·같은 값의 입력칸이 두 벌 생긴다.
  const isMobile = useIsMobile()
  const [view, setView] = useState<'holdings' | 'history'>('holdings')
  // 등록 마법사 — 'new' 는 기존 포트폴리오를 지우고 새로 만드는 경우다.
  const [wizard, setWizard] = useState<null | 'first' | 'new'>(null)

  // '아직 아무것도 없음' 판정 — 보유 종목이 하나도 없을 때 최초 등록으로 본다.
  // (현금 개념은 2026-12-03 에 없앴다 — 예전에는 '종목이 없고 현금도 0' 이었다.)
  const heldTickers = Object.keys(rawHoldings || {})
  // 등록 직후처럼 원시 보유를 **다시 받는 중**인데 손에 든 값이 비어 있으면 아직 판단하지 않는다.
  // 판단하면 거래 내역이 먼저 도착해 "보유 종목이 없습니다 · 이전 거래 기록 3건" 이
  // 방금 등록한 사람에게 떴다 (실측). 보유가 있는 상태의 재조회는 표를 그대로 둔다.
  const rawPending = rawLoading || (rawFetching && heldTickers.length === 0)
  // 조회 실패는 '비었다' 가 아니다 (§2.3) — 실패한 계정에 '포트폴리오 등록하기' 를 띄우지 않는다.
  const isEmptyPortfolio = isAuthed && !rawPending && !rawError && heldTickers.length === 0

  // 거래 내역. 내역 탭에서 쓰고, **보유가 비었을 때도** 묻는다 — 비었는데 옛 거래가
  // 남아 있으면 '처음 등록' 이 아니라 '새로 등록(옛 기록 삭제)' 이어야 한다 (ISSUES P-6:
  // 전량 매도 뒤 처음 등록 마법사가 떠, 옛 거래 28건 위에 새 등록이 얹혔다).
  const tradesQ = useQuery({
    queryKey: ['trades', tradeMarket], queryFn: getTrades,
    enabled: isAuthed && (view === 'history' || isEmptyPortfolio), staleTime: 30_000,
  })
  const leftoverTrades = isEmptyPortfolio ? (tradesQ.data?.length ?? 0) : 0

  // 투어 마지막 단계에서 '등록 시작'을 누르면 곧바로 등록 마법사를 연다.
  // 기존 포트폴리오가 없으면(가입 직후가 대부분) 'first' 로 열어 삭제 경고를
  // 건너뛴다 — 지울 것이 없는데 "기존 포트폴리오가 삭제됩니다"를 보여주면 안 된다.
  // 옛 거래만 남은 경우는 'new' 다 (지울 것이 있다). 거래 조회가 늦어 'first' 로 열려도
  // 서버가 409 history_exists 로 막고 마법사가 지울지 묻는다.
  const { wantsSetup, clearWantsSetup } = useTour()
  useEffect(() => {
    if (wantsSetup) { setWizard(isEmptyPortfolio && !leftoverTrades ? 'first' : 'new'); clearWantsSetup() }
  }, [wantsSetup, clearWantsSetup, isEmptyPortfolio, leftoverTrades])

  // 알림·확인 팝업. 브라우저 기본 alert/confirm 은 앱과 생김새가 따로 놀고
  // 라이트 모드에서 특히 이질적이라 쓰지 않는다.
  const [alertMsg, setAlertMsg] = useState('')
  const [confirmDlg, setConfirmDlg] = useState<
    { title: string; message?: string; confirmText?: string; onOk: () => void } | null
  >(null)

  // ── 기록 전 가격 확인 (lib/priceDeviation, 운영자 요청 2026-12-04) ─────────────
  // 입력한 가격이 그날 종가와 10% 이상 다르면 기록 전에 묻는다. 서버는 막지 않는다 — 확인만.
  // onOk 는 그 순간의 입력을 그대로 기록하고, onFix 는 가격 칸으로 돌아가 포커스를 준다.
  type PriceCheck = { warns: PriceWarn[]; ask: string; okText: string; onOk: () => void; onFix: () => void }
  const [priceCheck, setPriceCheck] = useState<PriceCheck | null>(null)
  // 답은 한 번만 — Enter(창의 키 처리)와 버튼 click 이 겹쳐도 거래가 두 번 기록되지 않게.
  const priceCheckLive = useRef<PriceCheck | null>(null)
  const askPriceCheck = (a: PriceCheck) => { priceCheckLive.current = a; setPriceCheck(a) }
  const answerPriceCheck = (ok: boolean) => {
    const a = priceCheckLive.current
    priceCheckLive.current = null
    setPriceCheck(null)
    if (a) (ok ? a.onOk : a.onFix)()
  }
  // 가격 칸 — '가격 고치기' 가 포커스를 줄 곳. 인라인(데스크탑)과 휴대폰 입력 화면이 따로 있다.
  const sellPriceRef = useRef<HTMLInputElement>(null)
  const sellPriceRefMobile = useRef<HTMLInputElement>(null)
  const editPriceRef = useRef<HTMLInputElement>(null)
  const editPriceRefMobile = useRef<HTMLInputElement>(null)
  /** 확인창을 닫은 뒤 가격 칸에 포커스 — 닫히는 창의 버튼이 포커스를 가져가지 않게 한 박자 뒤에. */
  const focusLater = (r: React.RefObject<HTMLInputElement>) =>
    setTimeout(() => { r.current?.focus(); r.current?.select?.() }, 0)

  // ── 보유 표 정렬 (ISSUES P-17) ─────────────────────────────────────────
  const [sort, setSort] = useState<{ key: HoldingSortKey; dir: SortDir } | null>(null)
  // 이름은 오름차순, 숫자는 큰 것부터가 첫 클릭. 같은 열을 다시 누르면 뒤집고, 한 번 더 누르면 해제.
  const clickSort = (key: HoldingSortKey) => setSort(s => {
    const first: SortDir = key === 'ticker' ? 'asc' : 'desc'
    if (!s || s.key !== key) return { key, dir: first }
    if (s.dir === first) return { key, dir: first === 'asc' ? 'desc' : 'asc' }
    return null
  })

  const afterSetup = () => {
    setWizard(null)
    // 보유·거래·지표·그래프가 전부 바뀌므로 관련 캐시를 통째로 무효화한다.
    for (const k of ['holdings-detail', 'holdings-raw', 'trades', 'portfolio-metrics',
                     'equity-curve', 'period-returns', 'sector-weights', 'earnings', 'news-stocks']) {
      qc.invalidateQueries({ queryKey: [k] })
    }
  }

  // 일변동률 컬럼 헤더: 실시간인지 / 어느 거래일 종가 기준인지 표시.
  // 각 행이 as_of·is_live 를 갖고 있으므로 여기서 파생한다 (metrics 를 prop 으로 받지 않음).
  const chgHeader = dailyChangeHeader(holdQ.data)

  // 보유 표에는 ✎ 정정이 없다 (운영자 결정 2026-11-30). 보유는 거래 내역을 재생한 결과라
  // (CLAUDE.md §2.9) 고치는 자리도 거래 내역 하나다 — 거래 ✎ 수정·삭제가 보유를 다시 계산한다.

  // ── SELL 인라인 폼 state ───────────────────────────────────────────────
  const [sellTicker,       setSellTicker]       = useState<string | null>(null)
  const [sellVals,         setSellVals]         = useState({ q: 0, price: 0, date: '' })
  const sellValsRef = useRef({ q: 0, price: 0, date: '' })
  const [sellPriceLoading, setSellPriceLoading] = useState(false)
  // 현재가는 참고용 표시 전용 — sellVals.price(실제 매도가)에는 자동으로 채우지 않는다.
  const [sellCurrentPrice, setSellCurrentPrice] = useState<number | null>(null)
  // sellValsRef: stale closure 방지 — 입력값 최신 상태 추적
  useEffect(() => { sellValsRef.current = sellVals }, [sellVals])

  // ── 자동 섹터 분류: 페이지 최초 로드 시 Other 섹터 종목 자동 분류 ────────
  //
  // 등록 직후가 경주다 (QA 2026-11-30 — MSFT 가 새로고침 전까지 도넛에서 '기타'): 등록 응답
  // 뒤에 서버가 **백그라운드로** 섹터를 채운다(routers/portfolio `_start_sector_lookup`). 보유
  // 상세를 받은 시점엔 Other 였는데, 이 요청이 도착할 때는 이미 채워져 있어 count=0 이 오고,
  // 예전에는 count>0 일 때만 다시 받아 화면이 Other 로 남았다. 그래서 **Other 를 본 이상
  // 결과와 무관하게** 다시 받고, 다시 받은 뒤에도 Other 면 몇 번(AUTO_SECTOR_TRIES) 간격을 두고
  // 더 묻는다 — 백그라운드 조회가 아직 안 끝났을 수 있다. 횟수를 묶는 것은 섹터가 원래 없는
  // 종목(일부 ETF)이 영원히 묻지 않게 하려는 것이다.
  const autoSectorTries = useRef(0)
  const autoSectorBusy = useRef(false)
  const autoSectorKey = useRef<string | null>(null)
  const autoSectorMounted = useRef(true)
  // 몸통에서 true 로 되돌린다 — 개발 StrictMode 는 마운트→정리→마운트를 한 번 더 돌려, 정리만
  // 두면 영원히 '언마운트됨' 으로 남아 자동 분류가 한 번도 나가지 않았다 (실측).
  useEffect(() => {
    autoSectorMounted.current = true
    return () => { autoSectorMounted.current = false }
  }, [])
  useEffect(() => {
    // 비로그인은 예시 데이터라 물을 대상이 없다 (물으면 401 만 쌓인다).
    if (!isAuthed || autoSectorBusy.current || holdQ.isLoading || holdQ.isFetching) return
    const holdings: any[] = holdQ.data || []
    // 종목 구성이 바뀌면(등록·매수) 횟수를 새로 센다 — 새 종목도 같은 경주를 한다.
    const tickerKey = holdings.map((h: any) => h.ticker).sort().join(',')
    const composition = autoSectorKey.current !== tickerKey
    const firstLook = autoSectorKey.current === null
    if (composition) {
      autoSectorKey.current = tickerKey
      autoSectorTries.current = 0
    }
    const hasOther = holdings.some((h: any) => !h.sector || h.sector === 'Other')
    if (!hasOther) {
      // 보유 표에는 섹터가 이미 있는데 도넛(sector-weights)은 그 전에 받은 것일 수 있다 —
      // 등록 직후 도넛이 먼저 받고(Other), 표는 서버가 섹터를 채운 뒤에 받았다 (실측
      // 2026-11-30: 표 Technology · 도넛 '기타'). 구성이 바뀐 직후 한 번 도넛을 다시 받는다.
      // 첫 화면은 둘을 같이 받으므로 건너뛴다 (중복 요청).
      if (composition && !firstLook && holdings.length > 0) {
        qc.invalidateQueries({ queryKey: ['sector-weights'] })
        qc.invalidateQueries({ queryKey: ['holdings-raw'] })
      }
      if (holdings.length > 0) autoSectorTries.current = AUTO_SECTOR_TRIES  // 이미 모두 분류됨
      return
    }
    if (autoSectorTries.current >= AUTO_SECTOR_TRIES) return
    const attempt = autoSectorTries.current++
    autoSectorBusy.current = true
    // 정리 함수를 두지 않는다: 60초 재조회로 isFetching 이 바뀔 때마다 대기 중인 시도를
    // 지우면 busy 가 풀리지 않는다. 언마운트만 따로 본다.
    setTimeout(() => {
      if (!autoSectorMounted.current) { autoSectorBusy.current = false; return }
      autoDetectSectors().catch(() => null).finally(() => {
        autoSectorBusy.current = false
        if (!autoSectorMounted.current) return
        qc.invalidateQueries({ queryKey: ['holdings-detail'] })
        qc.invalidateQueries({ queryKey: ['sector-weights'] })
        // holdings-raw 도 무효화 — staleTime 5분 + placeholderData 때문에
        // 무효화하지 않으면 도넛의 섹터 범례와 종목 인덱스가 5분간 어긋난다
        qc.invalidateQueries({ queryKey: ['holdings-raw'] })
      })
    }, attempt === 0 ? 0 : AUTO_SECTOR_RETRY_MS)
  }, [isAuthed, holdQ.data, holdQ.isLoading, holdQ.isFetching, qc])

  // 날짜 기본값·최대값은 **그 시장의 현지 오늘** (ISSUES P-12). 예전 UTC 날짜는 한국
  // 00:02 에 최대값이 어제라 오늘 거래를 넣을 수 없었다. 렌더마다 다시 구한다 —
  // 화면을 띄워 둔 채 자정을 넘겨도 맞다.
  const todayStr = marketToday(tradeMarket)

  // ── Trade form state ───────────────────────────────────────────────────
  const [form,        setForm]        = useState(() => ({ ticker: '', type: 'BUY', q: 0, price: 0, date: marketToday(tradeMarket) }))
  // 입력칸에 **보이는** 글자. form.ticker 는 거래·시세 조회에 보내는 티커다.
  // 둘을 한 값으로 두면 한국 종목을 고른 뒤 칸에 '005930.KS' 가 남는다 —
  // 목록에서 고르면 칸에는 이름을, form.ticker 에는 티커를 넣는다.
  const [tickerText,  setTickerText]  = useState('')
  const [suggestions, setSuggestions] = useState<Suggestion[]>([])
  const [showSug,     setShowSug]     = useState(false)
  const [sugIdx,      setSugIdx]      = useState(-1)
  const [tickerError, setTickerError] = useState('')
  const [priceLoading,setPriceLoading]= useState(false)
  // 종목 확인 때 받은 현재가 — 종목 요약 줄의 참고 표시. 단가 칸은 아래 '그날 종가' 가 채운다.
  const [currentPrice, setCurrentPrice] = useState<number | null>(null)
  // ── 단계식 입력 (종목 → 거래일 → 단가 → 수량, lib/tradeEntry.ts) ─────────────
  // 넘긴 단계와 요약 줄을 눌러 다시 연 단계. 값이 무효가 되면(종목 404 등) 그 단계가 다시 열린다.
  const [tradeConfirmed, setTradeConfirmed] = useState<Partial<Record<TradeStep, boolean>>>({})
  const [tradeEditing,   setTradeEditing]   = useState<TradeStep | null>(null)
  // 단계가 바뀌어 새로 그려진 칸에만 포커스를 준다 — 처음 화면을 열 때 종목 칸이 포커스를 훔치지 않게.
  const [tradeStepMoved, setTradeStepMoved] = useState(false)
  // 종목·거래일이 정해지면 단가를 그날 종가로 채운다. 사용자가 친 단가는 종목·날짜가 바뀔 때만 덮는다.
  const closeFill = useCloseFill(form.ticker, form.date, marketToday(tradeMarket), form.price,
    price => setForm(f => ({ ...f, price })))
  const tradeSteps = {
    valid: {
      ticker: !!form.ticker,
      date: isAskableDate(form.date, marketToday(tradeMarket)),
      price: form.price > 0,
      qty: form.q > 0,
    },
    confirmed: tradeConfirmed,
    editing: tradeEditing,
  }
  const tradeActive = activeStep(tradeSteps)
  /** 이 단계를 넘긴다 — 다음 미완료 단계가 열리고 포커스를 받는다. */
  const confirmTradeStep = (k: TradeStep) => {
    setTradeConfirmed(c => ({ ...c, [k]: true }))
    setTradeEditing(null)
    setTradeStepMoved(true)
  }
  const editTradeStep = (k: TradeStep) => { setTradeEditing(k); setTradeStepMoved(true) }
  const resetTradeSteps = () => { setTradeConfirmed({}); setTradeEditing(null); setTradeStepMoved(false) }
  // 종목·거래일이 바뀌면 단가는 새로 채워진다 — 넘겼던 단가 단계를 다시 열어 새 값을 보게 한다.
  useEffect(() => {
    setTradeConfirmed(c => (c.price ? { ...c, price: false } : c))
  }, [closeFill.key])
  // 입력칸이 두 번 그려진다(데스크탑 하단 바 · 모바일 팝업). 한 ref 를 같이 쓰면
  // 팝업이 닫힐 때 React 가 ref 를 null 로 비워, 남아 있는 데스크탑 칸의 제안
  // 목록이 기준 요소를 잃는다. 그래서 칸마다 따로 둔다.
  const tickerInputRef = useRef<HTMLInputElement>(null)
  const tickerInputRefMobile = useRef<HTMLInputElement>(null)
  // '종목 추가 매수/매도' 입력 열림 — 데스크탑은 패널 아래 입력 바, 휴대폰은 전체 화면 입력.
  // 예전에는 데스크탑 입력 바가 늘 펼쳐져 있었다. 이제 두 화면 모두 버튼을 눌러야 단계 입력이
  // 시작되고, 취소·기록 완료 뒤에는 버튼으로 돌아간다 (운영자 요청 2026-12-02).
  const [showTradeModal, setShowTradeModal] = useState(false)

  // ── History edit state ─────────────────────────────────────────────────
  const [editTradeId,   setEditTradeId]   = useState<number | null>(null)
  const [editTradeVals, setEditTradeVals] = useState({ date: '', q: 0, price: 0, memo: '' })

  /** 거래로 바뀌는 조회를 전부 무효화하고, **다시 받은 값이 도착할 때까지** 기다리는 약속을 준다.
   *  쓰기 mutation 의 onSuccess 가 이 약속을 돌려주면 react-query 는 그동안 mutation 을 pending 으로 둔다 —
   *  버튼의 '처리 중…' 과 카드의 '갱신 중' 이 옛 값이 바뀔 때까지 남는다 (점검 2026-12-04: 지우기·수정 뒤
   *  2~3초 옛 값이 아무 표시 없이 남아 다시 누르게 됐다). 다시 받기가 실패해도 쓰기는 이미 성공했으므로
   *  약속은 거절하지 않는다(실패는 각 카드의 조회 오류가 말한다). 서버가 멈춰도 화면이 영영 '갱신 중' 에
   *  갇히지 않게 상한을 둔다. */
  const _invalidateAll = (): Promise<void> => {
    const keys = ['holdings-detail', 'holdings-raw', 'trades', 'sector-weights',
                  'equity-curve', 'period-returns', 'portfolio-metrics']
    const all = Promise.all(keys.map(k => qc.invalidateQueries({ queryKey: [k] })))
      .then(() => undefined, e => { console.warn('[portfolio] 거래 뒤 다시 받기 실패', e) })
    return Promise.race([all, new Promise<void>(r => setTimeout(r, REFRESH_WAIT_MAX_MS))])
  }

  const deleteMut = useMutation({
    mutationKey: PORTFOLIO_WRITE_KEY,
    mutationFn: (ticker: string) => deleteHolding(ticker),
    onSuccess: () => _invalidateAll(),
    onError: (e: any) => setAlertMsg(`기록에서 지우지 못했습니다: ${errorText(e)}`),
  })
  // 서버가 거절한 거래(보유보다 많이 팔기 등)의 사유. 종목 칸 오류(tickerError)와 따로 둔다 — 휴대폰 입력
  // 화면은 종목 단계가 접혀 있어 그 자리에 쓰면 보이지 않았다 (점검 2026-12-04, 400 인데 화면은 조용했다).
  // 기록 단추 바로 위에 보인다. 입력이 바뀌면 지운다 (아래 effect).
  const [tradeError, setTradeError] = useState('')
  const tradeMut = useMutation({
    mutationKey: PORTFOLIO_WRITE_KEY,
    mutationFn: (f: typeof form) => postTrade({ ticker: f.ticker, type: f.type as any, q: f.q, price: f.price, date: f.date }),
    onSuccess: async (_data, vars) => {
      // 새 값이 도착한 뒤에 입력을 닫는다 — 닫힌 뒤 옛 보유가 1~2초 남아 있지 않게.
      await _invalidateAll()
      setForm(f => ({ ...f, ticker: '', q: 0, price: 0, date: marketToday(tradeMarket) }))
      setTickerText('')
      setSuggestions([]); setShowSug(false)   // 다음 입력에 옛 후보가 다시 펴지지 않게
      setCurrentPrice(null)
      setTickerError('')
      resetTradeSteps()
      setShowTradeModal(false)
      // BUY 후 섹터 자동 분류 (백그라운드 스레드 완료 대기 후 재조회)
      if (vars.type === 'BUY') {
        setTimeout(() => {
          autoDetectSectors().then(res => {
            if (res.count > 0) _invalidateAll()
          }).catch(() => {})
        }, 3000)
      }
    },
    // 현금이 없으므로 '현금 부족' 은 없다 — 서버가 막는 것은 입력 오류(보유보다 많이 팔기 등)뿐이다.
    onError: (e: any) => setTradeError(`거래 실패: ${errorText(e)}`),
  })
  useEffect(() => { setTradeError('') }, [form.ticker, form.type, form.q, form.price, form.date, showTradeModal])
  /** 단계 입력을 처음 상태로 — 취소·기록 완료 뒤 다시 열면 종목 단계부터. */
  const clearTradeForm = () => {
    setForm(f => ({ ...f, ticker: '', q: 0, price: 0, date: marketToday(tradeMarket) }))
    setTickerText('')
    setSuggestions([]); setShowSug(false)
    setCurrentPrice(null)
    setTickerError('')
    resetTradeSteps()
  }
  const openTrade = () => { clearTradeForm(); setTradeStepMoved(true); setShowTradeModal(true) }
  const closeTrade = () => { setShowTradeModal(false); clearTradeForm() }
  // 보유 행 매도·거래 수정의 서버 거절 사유 — 휴대폰은 입력 화면(MobileSheet) 안, 저장 단추 위에 쓴다.
  // 확인 창(alertMsg)은 같은 z 의 입력 화면 **뒤에** 그려져 휴대폰에서 보이지 않았다 (점검 2026-12-04).
  // 데스크탑(인라인 입력)은 예전처럼 확인 창.
  const [sellError, setSellError] = useState('')
  const [editError, setEditError] = useState('')
  const sellMut = useMutation({
    mutationKey: PORTFOLIO_WRITE_KEY,
    mutationFn: ({ ticker, q, price, date }: any) => postTrade({ ticker, type: 'SELL', q, price, date }),
    onSuccess: async () => { await _invalidateAll(); setSellTicker(null) },
    onError: (e: any) => { if (isMobile) setSellError(`매도 실패: ${errorText(e)}`); else setAlertMsg(errorText(e)) },
  })
  useEffect(() => { setSellError('') }, [sellTicker, sellVals])
  // 보유 행 '매도' — 매도가는 직접 친다(자동 입력 없음). 그날 종가는 기록 전 가격 확인에만 쓴다.
  const sellClose = useCloseRef(sellTicker ?? '', sellVals.date, todayStr)
  /** 보유 행 매도 기록 — 데스크탑 인라인과 휴대폰 화면이 같이 쓴다. 종가와 10% 이상 다르면 먼저 묻는다. */
  const submitSell = () => {
    const v = sellValsRef.current
    const t = sellTicker
    if (!(t && v.q > 0 && v.price > 0) || sellMut.isPending || sellClose.loading) return
    const go = () => sellMut.mutate({ ticker: t, q: v.q, price: v.price, date: v.date })
    const w = sellClose.key === closeKey(t, v.date, todayStr)
      ? checkTradePrice('SELL', v.price, sellClose.answer) : null
    if (!w) { go(); return }
    askPriceCheck({
      warns: [w], ask: '이대로 기록할까요?', okText: '이대로 기록', onOk: go,
      onFix: () => focusLater(isMobile ? sellPriceRefMobile : sellPriceRef),
    })
  }
  const updateTradeMut = useMutation({
    mutationKey: PORTFOLIO_WRITE_KEY,
    mutationFn: ({ id, ticker, type, vals }: any) => updateTrade(id, {
      date: vals.date, ticker, type, q: vals.q, price: vals.price, memo: vals.memo,
    }),
    // 거래 수정 → holdings도 재계산됨 (백엔드 _recalculate_holding_from_trades).
    // 고친 값이 내역에 도착한 뒤 편집을 닫는다 — 닫힌 행에 옛 값이 잠깐 보이지 않게.
    onSuccess: async () => { await _invalidateAll(); setEditTradeId(null) },
    onError: (e: any) => {
      const msg = `거래 수정 실패: ${errorText(e)}`
      if (isMobile) setEditError(msg); else setAlertMsg(msg)
    },
  })
  useEffect(() => { setEditError('') }, [editTradeId, editTradeVals])
  const deleteTradeMut = useMutation({
    mutationKey: PORTFOLIO_WRITE_KEY,
    mutationFn: (id: number) => deleteTrade(id),
    // 거래 삭제 → holdings도 재계산됨 (백엔드 _recalculate_holding_from_trades).
    // 다시 받은 내역이 올 때까지 그 행은 '지우는 중' (아래 표·카드).
    onSuccess: () => _invalidateAll(),
    onError: (e: any) => setAlertMsg(`거래 삭제 실패: ${errorText(e)}`),
  })
  // 지금 쓰는 중인 거래가 있는가 — 쓰기·다시 받기가 끝날 때까지 다른 ✎·🗑·매도를 막는다 (두 번 누르기 방지).
  const writing = tradeMut.isPending || sellMut.isPending || updateTradeMut.isPending
    || deleteTradeMut.isPending || deleteMut.isPending
  const deletingTradeId = deleteTradeMut.isPending ? deleteTradeMut.variables : null
  const deletingTicker = deleteMut.isPending ? deleteMut.variables : null
  // SELL 인라인 폼 열기 — 현재 보유수량은 채우지만, 매도가는 사용자가 직접 입력한다.
  // 현재가는 참고용으로만 별도 표시한다(오늘 시세를 그대로 매도가로 등록해버리는
  // 걸 막기 위해 — 실제 체결가는 오늘 시세와 다를 수 있다).
  // 보유 수량의 **원값**. 표의 qty 는 서버가 소수 4자리로 반올림한 표시값이라(0.123456 →
  // 0.1235) 그대로 매도 칸에 채우면 "보유 수량보다 많이 매도할 수 없습니다" 로 막혔다
  // (ISSUES P-11). 원시 보유(/holdings)의 q 를 쓴다.
  const heldQty = (h: { ticker: string; qty?: number }): number => {
    const raw = Number(rawHoldings?.[h.ticker]?.q)
    return Number.isFinite(raw) && raw > 0 ? raw : fv(h.qty)
  }
  const openSell = async (h: any) => {
    setSellTicker(h.ticker)
    setSellVals({ q: heldQty(h), price: 0, date: marketToday(tradeMarket) })
    // 시세가 없는 행(원가 평가)의 current_price 는 원가다 — 그걸 '현재가' 로 보이지 않는다.
    const live = hasMarketPrice(h) ? h.current_price : null
    setSellCurrentPrice(live)
    if (!live) {
      setSellPriceLoading(true)
      try {
        const r = await getTickerPrice(h.ticker)
        setSellCurrentPrice(r.price)
      } catch {} finally { setSellPriceLoading(false) }
    }
  }

  // ── 보유 '기록에서 지우기' (ISSUES P-16) ─────────────────────────────────
  // 삭제는 '팔았다' 가 아니라 **이 종목의 거래 기록을 지운다** — 과거 매도·실현손익도 같이
  // 사라진다. 그래서 확인 전에 서버에 무엇이 바뀌는지 물어 숫자로 보여 주고, 실제로 판 것이면
  // 매도로 기록하라고 안내한다.
  const [deletePreviewing, setDeletePreviewing] = useState<string | null>(null)
  const askDelete = async (h: any) => {
    if (deletePreviewing) return
    setDeletePreviewing(h.ticker)
    let preview: HoldingDeletePreview | null = null
    let failed = false
    try {
      preview = await getHoldingDeletePreview(h.ticker)
    } catch (e) {
      // 미리보기를 못 받아도 지우기는 할 수 있게 둔다 — 대신 숫자를 못 구했다고 말한다.
      console.warn('[delete-preview]', h.ticker, e)
      failed = true
    } finally {
      setDeletePreviewing(null)
    }
    // 지우면 남은 거래가 깨지는 경우 서버가 거부한다 —
    // 확인을 받고 나서 실패시키지 않고, 처음부터 이유를 말한다.
    if (preview?.blocked_reason) {
      setAlertMsg(`${holdingLabel(h)} 기록을 지울 수 없습니다.\n${preview.blocked_reason}`)
      return
    }
    setConfirmDlg({
      title: `${holdingLabel(h)} 기록에서 지울까요?`,
      message: deletePreviewMessage(preview, moneyMarketOf(h.ticker, tradeMarket), failed),
      // 휴대폰 확인 창의 반쪽 버튼에서는 '기록에서 지우/기' 로 꺾였다 — 제목이 이미 '기록에서 지울까요?' 다.
      confirmText: isMobile ? '지우기' : '기록에서 지우기',
      onOk: () => deleteMut.mutate(h.ticker),
    })
  }

  // ── Ticker 검색 (시장별 상장 목록) ───────────────────────────────────
  // 입력 중 200ms debounce 후 API 검색
  //
  // form.ticker 는 **종목으로 정해진 뒤에만** 채운다 — 비어 있으면 + 가 꺼진다.
  // 예전에는 친 글자를 그대로 티커로 넣어, 자리표시자 예시대로 '삼성전자' 를 끝까지 치고
  // 목록을 안 거치면 + 가 켜진 채 서버가 "…종목 코드 6자리를 확인해 주세요" 로 거절했다 (실측).
  // 정해지는 길: 목록에서 고름 · 검색 결과에 친 글자와 **정확히** 같은 종목이 있음 ·
  // 칸을 떠나거나 Enter 때 `resolveTickerInput` 이 정확히 품.
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  // 검색·해석 요청 번호 — 다시 치면 늦게 온 옛 응답은 버린다 (옛 응답이 새 글자의 종목을 정하지 않게).
  const tickerSeq = useRef(0)

  const handleTickerChange = (val: string) => {
    const upper = val.toUpperCase()
    setTickerText(upper)
    setForm(f => ({ ...f, ticker: '' }))   // 아직 종목으로 정해지지 않았다
    setTickerError('')
    setSugIdx(-1)
    setCurrentPrice(null)   // 티커가 바뀌면 이전 현재가 표시는 더 이상 유효하지 않다
    const my = ++tickerSeq.current
    if (debounceRef.current) clearTimeout(debounceRef.current)
    if (upper.trim().length === 0) { setSuggestions([]); setShowSug(false); return }
    debounceRef.current = setTimeout(async () => {
      try {
        const res = await searchTickers(upper)
        if (my !== tickerSeq.current) return
        setSuggestions(res)
        setShowSug(res.length > 0)
        // 친 글자와 정확히 같은 종목(티커·6자리 코드·이름)이면 고르지 않아도 정해진 것이다 —
        // 미국 티커를 끝까지 치고 바로 + 를 누르던 흐름이 그대로 된다.
        const exact = uniqueExactMatch(upper, res)
        if (exact) setForm(f => ({ ...f, ticker: exact.ticker }))
      } catch {
        if (my === tickerSeq.current) { setSuggestions([]); setShowSug(false) }
      }
    }, 200)
  }

  /** `miss` — 친 글자를 서버에 확인하는 경우(티커 모양), 서버도 못 찾으면 보일 후보.
   *  목록에서 고른 종목·정확히 풀린 종목은 넘기지 않는다. */
  const selectSuggestion = async (
    s: Suggestion,
    miss?: { typed: string; items: Suggestion[]; fromEnter: boolean },
  ) => {
    const my = ++tickerSeq.current       // 오는 중인 검색·해석은 버린다
    if (debounceRef.current) clearTimeout(debounceRef.current)
    const label = selectionLabel(tradeMarket, s.ticker, s.name || tickerName(s.ticker, names))
    setForm(f => ({ ...f, ticker: s.ticker }))
    setTickerText(label)
    setSuggestions([]); setShowSug(false); setSugIdx(-1); setTickerError('')
    // 종목이 정해졌다 — 거래일 단계로. 서버가 '없는 종목'(404)이라 하면 form.ticker 가 비어 종목 단계가 다시 열린다.
    confirmTradeStep('ticker')
    await fetchCurrentPrice(s.ticker, label, my, miss)
  }

  /** 칸을 떠나거나 목록 없이 Enter — 친 글자를 종목으로 푼다 (상단 검색과 같은 해석).
   *  정확히 같은 종목이면 고른 것과 같게, 후보만 있으면(`삼성`) 목록에서 고르라고 말한다 —
   *  첫 줄을 몰래 고르지 않는다. 미국 티커 모양은 검색 목록 밖 심볼일 수 있어 서버가 판정한다. */
  const resolveTyped = async (fromEnter: boolean) => {
    const typed = tickerText.trim()
    if (!typed) return
    if (debounceRef.current) clearTimeout(debounceRef.current)
    const my = ++tickerSeq.current
    const r = await resolveTickerInput(typed, names, suggestions, searchTickers)
    if (my !== tickerSeq.current || !r) return
    if (r.kind === 'ticker') {
      void selectSuggestion({ ticker: r.ticker, name: r.name ?? '' })
    } else if (serverChecksTyped(typed, tradeMarket)) {
      // 티커 모양은 검색 목록 밖 심볼(BTC-USD 등)일 수 있어 서버가 판정한다. 회사명 한
      // 단어(APPLE)도 같은 모양이라, 서버가 못 찾으면 칸을 지우지 않고 이 후보에서 고르게 한다.
      void selectSuggestion({ ticker: typed.toUpperCase(), name: '' },
                            { typed, items: r.items, fromEnter })
    } else {
      setSuggestions(r.items)
      // Enter 면 칸에 포커스가 있으니 목록을 바로 편다. 칸을 떠난 뒤면 다시 누를 때 편다(onFocus).
      setShowSug(fromEnter)
      setTickerError(`"${typed}" 와(과) 정확히 같은 종목이 없습니다 — 목록에서 골라 주세요`)
    }
  }

  /** 현재가를 조회해 참고용으로만 표시한다 — form.price(직접 입력하는 거래 단가)는
      건드리지 않는다. 자동으로 채우면 사용자가 알아채지 못하고 오늘 시세를
      그대로 평단가로 등록해버릴 수 있다. */
  // 마지막으로 현재가를 물은 선택 (순번·종목) — 칸을 떠날 때 같은 선택을 다시 묻지 않게.
  const priceAsked = useRef<PriceAsk | null>(null)
  /** `seq` 는 **필수**다 — 모든 경로가 그 선택의 순번을 넘긴다 (lib/portfolioInput 의 가드 주석).
   *  예전에는 칸을 떠날 때 순번 없이 물어, 늦게 온 404 가 'APPLE' 을 지웠다. */
  const fetchCurrentPrice = async (
    ticker: string,
    label: string,
    seq: number,
    miss?: { typed: string; items: Suggestion[]; fromEnter: boolean },
  ) => {
    if (!ticker) return
    const ask: PriceAsk = { seq, ticker }
    priceAsked.current = ask
    setPriceLoading(true)
    try {
      const result = await getTickerPrice(ticker)
      if (!isCurrentPriceAnswer(seq, tickerSeq.current)) return   // 그 사이 다시 쳤다 — 옛 응답
      setCurrentPrice(result.price)
      setTickerError('')
    } catch (e) {
      // 그 사이 다시 친 글자를 옛 실패가 지우지 않게.
      if (!isCurrentPriceAnswer(seq, tickerSeq.current)) return
      setCurrentPrice(null)
      // 404(없는 종목·같은 이름 여럿)만 종목을 놓는다. 503(상장은 돼 있는데 시세를 못 받음·
      // 목록을 못 불러옴)·네트워크는 '확인 못 함' 이라 종목을 그대로 둔다 — 등록할 때 서버가
      // 다시 확인한다. 칸의 글자는 지우지 않는다. 회사명 한 단어(APPLE)의 후보 고르기도 404 일
      // 때만이다 (lib/portfolioInput.priceLookupOutcome).
      const status = (e as { response?: { status?: number } } | null)?.response?.status
      const out = priceLookupOutcome(label, status, stringDetail(e), miss?.typed, miss?.items)
      if (!out.keepTicker) setForm(f => ({ ...f, ticker: '' }))
      if (out.choices && miss) {
        setSuggestions(out.choices)
        setShowSug(miss.fromEnter)
      }
      setTickerError(out.message)
    } finally {
      // 마지막으로 시작한 조회만 '…' 표시를 끈다 — 옛 응답이 끄면 새 조회가 오는 중인데
      // 현재가 칸이 '—' 로 보인다. 순번이 아니라 **조회 자체**로 가른다: 다시 치기만 하고
      // 새로 묻지 않았으면(순번만 올라감) 이 조회가 마지막이라 꺼야 한다 (안 그러면 '…' 가 남는다).
      if (isLatestPriceAsk(ask, priceAsked.current)) setPriceLoading(false)
    }
  }

  const handleTickerKeyDown =(e: React.KeyboardEvent) => {
    // 한글 조합 중(isComposing)의 키는 IME 가 조합을 확정하는 입력이다. 여기서
    // 받으면 확정용 Enter 가 선택으로도 처리될 수 있어 넘긴다. (headless 브라우저는
    // IME 를 거치지 않아 이 분기는 실측하지 못했다.)
    if (e.nativeEvent.isComposing) return
    if (!showSug || suggestions.length === 0) {
      // 목록 없이 Enter — 친 글자를 푼다 (칸을 떠날 때와 같다).
      if (e.key === 'Enter' && !form.ticker) { e.preventDefault(); void resolveTyped(true) }
      // 이미 정해진 종목(친 글자와 정확히 같은 종목) — Enter 는 '다음' 이다.
      else if (e.key === 'Enter' && form.ticker) { e.preventDefault(); confirmTicker() }
      return
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      setSugIdx(i => moveHighlight(i, e.key === 'ArrowDown' ? 1 : -1, suggestions.length))
    } else if (e.key === 'Enter') {
      // 목록이 보이면 Enter 는 목록에서 고른다 (lib/suggestions.ts 의 규칙).
      // 예전에는 화살표로 고른 경우만 받아서 "삼성" + Enter 가 아무 일도 안 했다.
      const pick = pickOnEnter(tickerText, suggestions, sugIdx)
      if (pick) { e.preventDefault(); selectSuggestion(pick) }
    } else if (e.key === 'Escape') {
      setShowSug(false); setSugIdx(-1)
    }
  }

  /** 종목 단계의 '다음'·Enter. 친 글자와 정확히 같은 종목으로 정해졌으면(목록을 안 거침) 존재를
   *  확인하는 현재가 조회를 여기서 건다 — 칸이 사라지면 blur 의 조회가 안 돈다. 아직 안 정해졌으면 푼다. */
  const confirmTicker = () => {
    const t = form.ticker.trim()
    if (!t) { void resolveTyped(true); return }
    const seq = tickerSeq.current
    if (blurShouldAskPrice(t, seq, seq, priceAsked.current)) void fetchCurrentPrice(t, tickerText.trim() || t, seq)
    confirmTradeStep('ticker')
  }

  const handleTickerBlur = () => {
    // 떠나는 순간의 순번. 아래는 180ms 뒤에 이 렌더의 값(form.ticker·tickerText)으로 돈다 —
    // 그 사이 다시 치거나 골랐으면(순번이 바뀌었으면) 그쪽이 맡고 여기서는 아무것도 안 한다.
    const seqAtBlur = tickerSeq.current
    setTimeout(() => {
      setShowSug(false); setSugIdx(-1)
      if (tickerSeq.current !== seqAtBlur) return
      const t = form.ticker.trim()
      // 정해진 종목 — 참고용 현재가만 받는다 (평단가엔 영향 없음). 고를 때 이미 물었으면
      // (오는 중이든 끝났든) 다시 묻지 않는다 — Enter 직후 Tab 의 두 번째 404 가 칸을 지웠다.
      if (t) {
        if (blurShouldAskPrice(t, seqAtBlur, tickerSeq.current, priceAsked.current)) {
          void fetchCurrentPrice(t, tickerText.trim() || t, seqAtBlur)
        }
      }
      // 아직 안 정해진 글자 — 종목으로 푼다.
      else if (tickerText.trim()) void resolveTyped(false)
    }, 180)
  }

  // 칸을 떠난 뒤 "목록에서 골라 주세요" 를 본 사용자가 칸을 다시 누르면 받아 둔 후보를 다시 편다.
  const handleTickerFocus = () => {
    if (!form.ticker && suggestions.length > 0) setShowSug(true)
  }

  // QTY 마우스 스크롤
  const handleQtyWheel = (e: React.WheelEvent) => {
    e.preventDefault()
    setForm(f => ({ ...f, q: Math.max(0, f.q + (e.deltaY < 0 ? 1 : -1)) }))
  }

  // History 최신순
  const trades = (tradesQ.data || []).slice().reverse()
  // 거래 ✎·🗑 — 데스크탑 표와 휴대폰 카드가 같이 쓴다.
  const startTradeEdit = (t: any) => {
    setEditTradeId(t.id)
    setEditTradeVals({ date: t.date, q: t.q, price: t.price || 0, memo: t.memo || '' })
  }
  const askTradeDelete = (t: any) => setConfirmDlg(t.type === 'ADJUST' ? {
    title: '이 정정을 지울까요?',
    message: '지우면 보유 수량·평단이 정정 전으로 다시 계산됩니다.',
    onOk: () => deleteTradeMut.mutate(t.id),
  } : {
    title: '이 거래를 삭제할까요?',
    message: '삭제하면 보유 수량·평단과 수익률이 다시 계산됩니다.',
    onOk: () => deleteTradeMut.mutate(t.id),
  })
  const editingTrade = editTradeId == null ? null : trades.find((t: any) => t.id === editTradeId) ?? null
  // 거래 ✎ 수정도 같은 가격 확인을 받는다 — 단, 가격이나 날짜를 바꿨을 때만 (메모만 고치는데
  // 원래부터 종가와 먼 거래라고 묻지 않는다). 매수·매도 거래만 (정정 ADJUST 는 고치지 않는다).
  const editSide = (type: string) => (type === 'SELL' || type === 'SOLD' ? 'SELL' : 'BUY')
  const editPriced = !!editingTrade && ['BUY', 'SELL', 'ADD', 'SOLD'].includes(editingTrade.type)
  const editMoved = !!editingTrade && editPriced
    && (Number(editTradeVals.price) !== Number(editingTrade.price || 0) || editTradeVals.date !== editingTrade.date)
  const editClose = useCloseRef(editMoved ? editingTrade.ticker : '', editTradeVals.date, todayStr)
  /** 거래 수정 저장 — 데스크탑 표 행과 휴대폰 화면이 같이 쓴다. 종가와 10% 이상 다르면 먼저 묻는다. */
  const saveTradeEdit = (t: any) => {
    if (updateTradeMut.isPending || editClose.loading) return
    const vals = editTradeVals
    const go = () => updateTradeMut.mutate({ id: t.id, ticker: t.ticker, type: t.type, vals })
    const w = editMoved && editClose.key === closeKey(t.ticker, vals.date, todayStr)
      ? checkTradePrice(editSide(t.type), vals.price, editClose.answer) : null
    if (!w) { go(); return }
    askPriceCheck({
      warns: [w], ask: '이대로 저장할까요?', okText: '이대로 저장', onOk: go,
      onFix: () => focusLater(isMobile ? editPriceRefMobile : editPriceRef),
    })
  }

  // 보유 표의 행 — 머리글을 눌렀으면 그 순서로 (값 없음은 늘 맨 아래).
  const stockRows: any[] = holdQ.data || []
  const shownRows = sort ? sortHoldings(stockRows, sort.key, sort.dir, holdingLabel) : stockRows

  // 매수/매도 입력 필드 — 데스크탑 하단 바와 모바일 팝업이 이 하나를 공유한다.
  // (똑같은 마크업을 두 곳에 따로 두면 나중에 한쪽만 고쳐 어긋나기 쉽다.)
  // 거래 기록 — 데스크탑 '+' 와 휴대폰 '매수 기록' 이 같이 쓴다.
  // 예전에는 onPointerDown 으로 보냈다(종목 칸 blur 보다 먼저 발화하려고). 터치에서는 스크롤하려고
  // 버튼 위에서 시작한 손가락이 그대로 거래를 보냈다 (모바일 감사 T-06). 이제 onClick 으로 보내고,
  // blur 경주는 onMouseDown 의 preventDefault 로 막는다 — 누르는 동안 종목 칸이 포커스를 잃지 않는다.
  // 그날 종가를 받는 중에는 기다린다 — 받기 전에 기록하면 가격 확인(아래)이 조용히 빠진다.
  const canSubmitTrade = !!form.ticker && !!form.q && !!form.price && !tradeMut.isPending && !closeFill.loading
  /** 기록 전에 가격이 그날 종가와 10% 이상 다르면 묻는다 (lib/priceDeviation). 종가를 모르면(조회 실패)
   *  묻지 않고 기록한다 — 그 사실은 단가 단계의 안내 줄(closeFailNote)이 이미 말했다. */
  const submitTrade = () => {
    if (!canSubmitTrade) return
    const f = form
    const w = checkTradePrice(f.type, f.price, closeFill.answer)
    if (!w) { tradeMut.mutate(f); return }
    askPriceCheck({
      warns: [w], ask: '이대로 기록할까요?', okText: '이대로 기록',
      onOk: () => tradeMut.mutate(f),
      // 단가 단계를 다시 연다 — 새로 그린 칸이 포커스를 받고(autoFocus) 값이 선택된다.
      onFix: () => editTradeStep('price'),
    })
  }
  const tradeSubmitLabel = tradeMut.isPending ? '기록 중…'
    : closeFill.loading && !!form.q ? '종가 확인 중…'
    : form.type === 'SELL' ? '매도 기록' : '매수 기록'

  const renderTickerInput = (inMobilePopup: boolean) => (
        <div className={cn('relative', inMobilePopup && 'w-full')}>
          <input
            ref={inMobilePopup ? tickerInputRefMobile : tickerInputRef}
            autoFocus={inMobilePopup || (tradeStepMoved && tradeActive === 'ticker')}
            value={tickerText}
            onChange={e => handleTickerChange(e.target.value)}
            onBlur={handleTickerBlur}
            onFocus={handleTickerFocus}
            onKeyDown={handleTickerKeyDown}
            placeholder={MARKETS[tradeMarket].tickerExample}
            autoComplete="off"
            aria-label="종목"
            className={cn(
              inMobilePopup
                ? SHEET_INPUT
                : 'w-32 bg-[#0b1220] border border-[#1e2d40] text-sm text-[#e2e8f0] rounded px-2 py-1.5 placeholder-[#334155] focus:outline-none focus:border-[#10b981]',
              // 이름(한글)에는 고정폭을 쓰지 않는다 — 글자 사이가 벌어진다.
              tradeMarket !== 'KR' && 'font-mono',
            )}
          />
          {/* 목록은 입력칸 **아래**로 편다 (아래가 모자랄 때만 위로). 보유 패널이
              overflow-hidden 이라 칸 옆에 absolute 로 붙이면 패널 경계에서 잘려
              첫 줄만 보였다 — 그래서 body 로 띄운다 (SuggestionList 주석). 휴대폰 입력 화면은
              이 칸이 맨 위라 아래로 펴지고, 머리글(제목·✕)을 덮지 않는다. */}
          <SuggestionList
            anchorRef={inMobilePopup ? tickerInputRefMobile : tickerInputRef}
            open={showSug}
            items={suggestions}
            highlighted={sugIdx}
            onPick={selectSuggestion}
            minWidth={180}
          />
        </div>
  )

  // ── 단계식 거래 입력 (종목 → 거래일 → 단가 → 수량, lib/tradeEntry.ts) ─────────────────────
  // 한 번에 한 칸만 연다. 끝난 단계는 휴대폰에서는 폭 전체 요약 줄, 데스크탑 하단 바에서는 작은 알약으로
  // 남고 누르면 그 단계로 돌아간다. 휴대폰 입력 화면은 칸마다 라벨을 붙인다 (모바일 감사 T-08).
  // 단가는 종목·거래일이 정해지면 그날 종가로 채워진다 (useCloseFill) — 사용자가 고칠 수 있다.
  const tradeMoneyMk = form.ticker ? moneyMarketOf(form.ticker, tradeMarket) : tradeMarket
  const tradeCurLabel = tradeMoneyMk === 'KR' ? 'KRW' : 'USD'
  const priceWord = form.type === 'SELL' ? '매도가' : '매수가'

  const tradeSummary = (step: TradeStep, chip: boolean) => {
    const onEdit = () => editTradeStep(step)
    if (step === 'ticker') {
      return <StepSummary key={step} step={step} chip={chip} onEdit={onEdit}
        value={tickerText || form.ticker} mono={tradeMarket !== 'KR'}
        sub={!chip && currentPrice != null ? `현재가 ${formatPrice(currentPrice, tradeMoneyMk)}` : undefined} />
    }
    if (step === 'date') {
      return <StepSummary key={step} step={step} chip={chip} onEdit={onEdit} value={form.date} mono />
    }
    if (step === 'price') {
      return <StepSummary key={step} step={step} chip={chip} onEdit={onEdit} label={priceWord}
        value={formatPrice(form.price, tradeMoneyMk)} mono
        sub={!chip && closeFill.answer ? (closeFill.edited ? '직접 입력' : closeSourceLabel(closeFill.answer)) : undefined} />
    }
    return null
  }

  /** 열린 단계의 칸. `mobile` — 휴대폰 입력 화면(라벨·폭 전체), 아니면 데스크탑 하단 바(한 줄). */
  const renderStepField = (step: TradeStep, mobile: boolean) => {
    // 단계가 바뀌어 새로 그린 칸만 포커스 — 처음 화면을 열 때 칸이 포커스를 훔치지 않게.
    const focusNew = tradeStepMoved
    const deskLabel = (text: string) => !mobile && <span className="text-[10px] text-[#64748b] flex-shrink-0">{text}</span>
    if (step === 'ticker') {
      return mobile ? (
        <>
          <SheetField label="종목">{renderTickerInput(true)}</SheetField>
          {tickerError && (
            <div className="flex items-start gap-1 text-[12px] text-[#ef4444] break-keep [overflow-wrap:anywhere]">
              <X className="mt-0.5 w-3.5 h-3.5 flex-shrink-0" /><span>{tickerError}</span>
            </div>
          )}
          <NextButton onClick={confirmTicker} disabled={!tickerText.trim() || priceLoading} />
        </>
      ) : (
        <>
          {renderTickerInput(false)}
          <NextButton compact onClick={confirmTicker} disabled={!tickerText.trim() || priceLoading} />
        </>
      )
    }
    if (step === 'date') {
      const input = (
        <input type="date" value={form.date} aria-label="거래일"
          autoFocus={focusNew}
          onChange={e => setForm(f => ({ ...f, date: e.target.value }))}
          onKeyDown={e => { if (e.key === 'Enter' && tradeSteps.valid.date) { e.preventDefault(); confirmTradeStep('date') } }}
          max={todayStr}
          className={mobile
            ? cn(SHEET_INPUT, 'font-mono [color-scheme:dark]')
            : 'bg-[#0b1220] border border-[#1e2d40] text-sm font-mono text-[#cbd5e1] rounded px-2 py-1.5 focus:outline-none focus:border-[#10b981] [color-scheme:dark]'} />
      )
      return mobile ? (
        <>
          <SheetField label="거래일">{input}</SheetField>
          <NextButton onClick={() => confirmTradeStep('date')} disabled={!tradeSteps.valid.date} />
        </>
      ) : (
        <>
          {deskLabel('거래일')}{input}
          <NextButton compact onClick={() => confirmTradeStep('date')} disabled={!tradeSteps.valid.date} />
        </>
      )
    }
    if (step === 'price') {
      // 사용자가 친 값은 '직접 입력' — 같은 종목·날짜의 늦은 종가 응답이 덮지 않는다.
      const p = amountInputProps(form.price || '', price => { closeFill.markEdited(); setForm(f => ({ ...f, price })) }, tradeMoneyMk)
      const keyDown = (p as { onKeyDown?: (e: React.KeyboardEvent<HTMLInputElement>) => void }).onKeyDown
      const input = (
        <input {...p} aria-label={priceWord}
          autoFocus={focusNew}
          onFocus={e => e.currentTarget.select()}
          onKeyDown={e => {
            keyDown?.(e)
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && tradeSteps.valid.price) { e.preventDefault(); confirmTradeStep('price') }
          }}
          placeholder={closeFill.loading ? '…' : '0'}
          className={mobile ? cn(SHEET_INPUT, 'font-mono')
            : 'w-32 bg-[#0b1220] border border-[#1e2d40] text-sm font-mono text-[#e2e8f0] rounded px-2 py-1.5 placeholder-[#334155] focus:outline-none focus:border-[#10b981]'} />
      )
      return mobile ? (
        <>
          <SheetField label={`${priceWord} (${tradeCurLabel})`}>{input}</SheetField>
          <CloseNote note={closeFill.note} loading={closeFill.loading} failed={closeFill.failed} className="-mt-1" />
          <NextButton onClick={() => confirmTradeStep('price')} disabled={!tradeSteps.valid.price} />
        </>
      ) : (
        <>
          {deskLabel(`${priceWord} (${tradeCurLabel})`)}{input}
          <NextButton compact onClick={() => confirmTradeStep('price')} disabled={!tradeSteps.valid.price} />
        </>
      )
    }
    // 수량 — 마지막 단계. Enter·버튼이 거래를 기록한다.
    const qtyInput = (
      <input type="number" inputMode="decimal" value={form.q || ''} aria-label="수량"
        autoFocus={focusNew}
        onChange={e => setForm(f => ({ ...f, q: +e.target.value }))}
        onWheel={mobile ? undefined : handleQtyWheel}
        onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); submitTrade() } }}
        placeholder={mobile ? '0' : '수량'} min={0} step="any"
        className={mobile ? cn(SHEET_INPUT, 'font-mono')
          : 'w-14 bg-[#0b1220] border border-[#1e2d40] text-sm font-mono text-[#e2e8f0] rounded px-2 py-1.5 placeholder-[#334155] focus:outline-none focus:border-[#10b981]'} />
    )
    return mobile ? (
      <>
        <SheetField label="수량">{qtyInput}</SheetField>
        <SheetError text={tradeError} testId="trade-error-mobile" />
        <button type="button" data-testid="trade-submit-mobile"
          onMouseDown={e => e.preventDefault()}
          onClick={submitTrade}
          disabled={!canSubmitTrade}
          aria-busy={tradeMut.isPending || undefined}
          className="btn-primary h-11 w-full text-[15px]">
          {tradeMut.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
          {tradeSubmitLabel}
        </button>
      </>
    ) : (
      // 수량 라벨·입력·기록 단추를 한 덩어리로 — 줄이 넘어가도 라벨과 입력칸이 갈라지지 않는다.
      <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
        {deskLabel('수량')}{qtyInput}
        {/* Submit — 누르는 동안 입력칸 포커스를 지킨다(onMouseDown). 보내기는 onClick (submitTrade 주석). */}
        {/* 글자 단추 — '+' 아이콘만으로는 무엇을 하는지 몰랐고, 단계 입력 옆에서 줄이 넘어가 혼자 떨어졌다. */}
        <button type="button" data-testid="trade-submit"
          onMouseDown={e => e.preventDefault()}
          onClick={submitTrade}
          disabled={!canSubmitTrade}
          aria-busy={tradeMut.isPending || undefined}
          className="btn-primary whitespace-nowrap px-3 py-1.5 text-sm">
          {tradeMut.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
          {tradeSubmitLabel}
        </button>
      </span>
    )
  }

  const renderMobileTradeFields = () => (
    <>
      {/* 매수/매도는 맨 위에 늘 — 단가 라벨(매수가/매도가)과 기록 버튼이 이 값을 따른다. */}
      <div role="radiogroup" aria-label="거래 유형"
        className="grid grid-cols-[repeat(2,minmax(0,1fr))] gap-1 rounded-md border border-[#1e2d40] bg-[#070d18] p-1">
        {([['BUY', '매수'], ['SELL', '매도']] as const).map(([v, l]) => (
          <button key={v} type="button" role="radio" aria-checked={form.type === v}
            onClick={() => setForm(f => ({ ...f, type: v }))}
            // 고른 쪽은 연한 색 바탕 대신 단색 반전
            className={cn('h-10 rounded text-[14px] font-bold transition-colors',
              form.type === v ? 'bg-[#10b981] text-[#0b0f1a]' : 'text-[#94a3b8]')}>
            {l}
          </button>
        ))}
      </div>
      {visibleSteps(tradeSteps).map(({ step, mode }) => mode === 'summary'
        ? tradeSummary(step, false)
        : <div key={step} data-testid={`step-field-${step}`} className="space-y-3">{renderStepField(step, true)}</div>)}
      {/* 거절 사유는 보통 수량 단계의 기록 단추 위에 있다. 다른 단계를 다시 열었으면 맨 아래에 남긴다. */}
      {tradeActive !== 'qty' && <SheetError text={tradeError} testId="trade-error-mobile" />}
    </>
  )

  // trailing: 데스크탑 단계 줄 끝에 붙일 단추('취소'). 따로 기둥으로 두면 그만큼 줄이 좁아져
  // 마지막 단계의 기록 단추가 혼자 다음 줄로 떨어졌다.
  const renderTradeFields = (inMobilePopup = false, trailing?: React.ReactNode) => inMobilePopup ? renderMobileTradeFields() : (
    <>
      {(tradeError || tickerError) && (
        <div role={tradeError ? 'alert' : undefined} data-testid={tradeError ? 'trade-error' : undefined}
          className="text-[11px] text-[#ef4444] flex items-center gap-1">
          <X className="w-3 h-3" />{tradeError || tickerError}
        </div>
      )}
      <div className="flex items-center gap-1.5 flex-wrap" data-testid="trade-steps">
        {/* BUY / SELL — 단계 밖, 늘 맨 앞 */}
        <select value={form.type} onChange={e => setForm(f => ({ ...f, type: e.target.value }))}
          aria-label="거래 유형"
          className="bg-[#0b1220] border border-[#1e2d40] text-sm text-[#cbd5e1] rounded px-2 py-1.5 focus:outline-none focus:border-[#10b981]">
          <option value="BUY">매수</option>
          <option value="SELL">매도</option>
        </select>
        {visibleSteps(tradeSteps).map(({ step, mode }) => mode === 'summary'
          ? tradeSummary(step, true)
          : <React.Fragment key={step}>{renderStepField(step, false)}</React.Fragment>)}
        {trailing && <div className="ml-auto">{trailing}</div>}
      </div>
      {tradeActive === 'price' && (
        <CloseNote note={closeFill.note} loading={closeFill.loading} failed={closeFill.failed} />
      )}
    </>
  )

  return (
    <div className="flex flex-col h-full overflow-hidden">
      {/* 탭 헤더 — 휴대폰: 1줄 두 탭(반반) · 2줄 '추가 매수/매도' 화면 폭 버튼 (모바일 감사 T-11).
          예전에는 한 줄에 넷을 흘려 '포트폴리오 새로 등록' 만 둘째 줄 오른쪽에 홀로 떨어졌다.
          그 버튼(기존 기록을 지우는 드문 동작)은 휴대폰에서 패널 맨 아래 작은 줄로 옮겼다. */}
      <div className="flex-shrink-0 border-b border-[#1e2d40] bg-[#070d18]">
      <div className="flex flex-nowrap items-center">
        <button onClick={() => setView('holdings')}
          className={cn('tab flex-1 md:flex-none min-h-10 md:min-h-0 text-[11px] tracking-normal md:tracking-[3px] uppercase px-3 py-2.5',
            view === 'holdings' && 'tab-on')}>
          보유 종목
        </button>
        <button onClick={() => setView('history')}
          className={cn('tab flex-1 md:flex-none min-h-10 md:min-h-0 flex [align-items:center] justify-center md:justify-start gap-1.5 text-[11px] tracking-normal md:tracking-[3px] uppercase px-3 py-2.5',
            view === 'history' && 'tab-on')}>
          <History className="w-3 h-3 flex-shrink-0" />거래 내역
        </button>
        {/* 거래를 쓰고 새 값을 받는 동안 — 옛 표가 바뀔 때까지 (WriteRefreshing) */}
        <WriteRefreshing className="flex-shrink-0 px-2" />

        {/* 이미 등록된 상태에서만 노출 — 비어 있으면 가운데 큰 버튼으로 유도한다 */}
        {/* 숨김은 감싼 div 에 건다 — mobile.css 의 '아이콘 버튼' 규칙(display:inline-flex)이
            버튼 자신의 hidden 을 이긴다. */}
        {isAuthed && !isEmptyPortfolio && (
          <div className="hidden md:block ml-auto mr-2">
          <button
            onClick={() => setWizard('new')}
            title="기존 포트폴리오를 지우고 새로 등록합니다"
            className="btn-secondary gap-1 px-2 py-1 text-[10px]">
            <Plus className="w-2.5 h-2.5" />포트폴리오 새로 등록
          </button>
          </div>
        )}
      </div>

        {/* 휴대폰 전용 — 버튼 + 전체 화면 입력. 등록된 포트폴리오가 있을 때만 (비어 있으면 가운데
            '등록하기' 로 유도한다). 데스크탑 버튼은 보유 표 아래 입력 바 자리에 있다. */}
        {isAuthed && !isEmptyPortfolio && (
          <div className="md:hidden px-3 pb-2.5 pt-2">
            <button
              data-testid="trade-open-mobile"
              onClick={openTrade}
              className="btn-primary h-10 w-full [align-items:center] text-[13px]">
              <Plus className="w-4 h-4" />{TRADE_OPEN_LABEL}
            </button>
          </div>
        )}
      </div>

      <ConfirmDialog
        open={!!confirmDlg}
        tone="danger"
        title={confirmDlg?.title ?? ''}
        message={confirmDlg?.message}
        confirmText={confirmDlg?.confirmText ?? '삭제'}
        onConfirm={() => { confirmDlg?.onOk(); setConfirmDlg(null) }}
        onCancel={() => setConfirmDlg(null)}
      />

      {wizard && (
        <SetupWizard
          open
          replace={wizard === 'new'}
          onClose={() => setWizard(null)}
          onDone={afterSetup}
        />
      )}

      {/* 빈 상태 안내는 **한 곳에 하나만** 그린다 (ISSUES P-17). 예전에는 "보유 종목 없음" 과
          "등록된 포트폴리오가 없습니다" 가 같이 떠 등록 버튼이 화면 밖으로 밀렸다.
          조회 실패를 '보유 없음'으로 보여주지 않는다 (그 반대도 마찬가지다).
          빈 상태는 **데이터**로 판단한다 — /holdings-detail 은 보유가 없으면 200 + `[]` 다. */}
      {view === 'holdings' && holdQ.isError && (
        <div className="flex-1 flex flex-col items-center justify-center gap-2 text-xs text-[#ef4444]">
          <span>보유 종목을 불러오지 못했습니다</span>
          <button onClick={() => holdQ.refetch()}
            className="btn-secondary px-3 py-1">
            재시도
          </button>
        </div>
      )}
      {view === 'holdings' && !holdQ.isError && (holdQ.isLoading || rawPending) && (
        <div className="flex-1 flex items-center justify-center text-xs text-[#64748b]">불러오는 중…</div>
      )}

      {/* 아직 아무것도 등록하지 않은 상태 — 등록으로 유도한다.
          보유는 없는데 **옛 거래 기록이 남아 있으면** 처음 등록이 아니다 (ISSUES P-6) —
          새로 등록(옛 기록 삭제)을 권하고, 이어서 쓰는 길(거래 내역)도 같이 보인다. */}
      {view === 'holdings' && !holdQ.isError && !holdQ.isLoading && isEmptyPortfolio && (
        <div className="flex-1 flex flex-col items-center justify-center gap-3 p-6 text-center">
          <Briefcase className="w-9 h-9 text-[#1e2d40]" />
          {leftoverTrades > 0 ? (
            <>
              <div>
                <p className="text-sm text-[#cbd5e1]">보유 종목이 없습니다</p>
                <p className="mt-1 text-[11px] leading-relaxed text-[#4a5568]">
                  이전 거래 기록 {leftoverTrades}건이 남아 있습니다. 새로 등록하면 그 기록은 지워집니다.
                </p>
              </div>
              <div className="mt-1 flex flex-wrap items-center justify-center gap-2">
                <button
                  onClick={() => setWizard('new')}
                  className="btn-primary px-5 py-2.5 text-sm">
                  <Plus className="w-4 h-4" />새로 등록
                </button>
                <button
                  onClick={() => setView('history')}
                  className="btn-secondary px-4 py-2.5 text-sm">
                  거래 내역 보기
                </button>
              </div>
            </>
          ) : (
            <>
              <div>
                <p className="text-sm text-[#cbd5e1]">등록된 포트폴리오가 없습니다</p>
                <p className="mt-1 text-[11px] text-[#4a5568]">
                  보유 종목을 등록하면 수익률과 그래프가 계산됩니다
                </p>
              </div>
              <button
                onClick={() => setWizard('first')}
                className="btn-primary mt-1 px-5 py-2.5 text-sm">
                <Plus className="w-4 h-4" />포트폴리오 등록하기
              </button>
            </>
          )}
        </div>
      )}

      {/* ── Holdings 뷰 ─────────────────────────────────────────────────── */}
      {view === 'holdings' && !holdQ.isError && !holdQ.isLoading && !rawPending && !isEmptyPortfolio && (
        <>
          <div className="flex-1 overflow-y-auto min-h-0">
            {/* 원시 보유에는 종목이 있는데 상세 표가 아직 옛 값이면 '보유 종목 없음' 이 아니라
                불러오는 중이다 (등록 직후 실측 — 두 조회가 따로 도착한다). */}
            {stockRows.length === 0 && heldTickers.length > 0 && holdQ.isFetching ? (
              <div className="flex h-full items-center justify-center text-xs text-[#64748b]">불러오는 중…</div>
            ) : stockRows.length === 0 ? (
              <EmptyHoldings />
            ) : (
            <>
            {/* 휴대폰 — 종목 하나를 카드 하나로 (모바일 감사 T-05). 9열 표는 390px 에서 724px(한국
                857px)이라 일변동·수익률·비중·매도가 옆으로 밀어야만 보였고, 현재가가 숫자 중간에서
                잘렸다. 표의 정렬 머리글 대신 select 하나 (같은 정렬 상태를 쓴다). */}
            <div className="md:hidden">
              <div className="flex flex-nowrap items-center justify-between gap-2 border-b border-[#0f172a] px-3 py-1.5">
                {/* 카드의 '일변동' 기준(어느 종가 · 실시간)은 여기 한 번 — 카드마다 쓰면 좁은 칸에서 잘렸다. */}
                <span data-testid="holding-chg-basis" className="min-w-0 text-[12px] text-[#94a3b8] break-keep">{chgHeader}</span>
                <span className="flex flex-nowrap items-center gap-2 flex-shrink-0">
                <label htmlFor="holding-sort-m" className="text-[12px] text-[#64748b]">정렬</label>
                <select id="holding-sort-m"
                  value={sortChoiceValue(sort)}
                  onChange={e => setSort(sortFromChoice(e.target.value))}
                  className="h-10 rounded-lg border border-[#1e2d40] bg-[#0b1220] px-2 text-[#cbd5e1] focus:outline-none focus:border-[#10b981]">
                  {HOLDING_SORT_CHOICES.map(c => <option key={c.value} value={c.value}>{c.label}</option>)}
                </select>
                </span>
              </div>
              <ul className="divide-y divide-[#0f172a]">
                {shownRows.map((h: any) => {
                  const mk = moneyMarketOf(h.ticker, tradeMarket)
                  const priced = hasMarketPrice(h)
                  const pnlShown = shownPnlPct(h)
                  const chgShown = shownChgPct(h)
                  const exDiv = chgShown != null ? exDividendLabel(h) : null
                  const spin = spinoffLabel(h)
                  const label = holdingLabel(h)
                  const valueShown = priced || h.price_source === 'cost' ? formatPrice(h.market_value, mk) : NA
                  return (
                    <li key={h.ticker} data-testid="holding-card" aria-busy={deletingTicker === h.ticker || undefined}
                      className={cn('px-3 py-2.5 transition-opacity', deletingTicker === h.ticker && 'opacity-50')}>
                      {/* 1줄: 이름(누르면 종목 상세) · 평가액 | 매도 · 기록에서 지우기 */}
                      <div className="flex flex-nowrap items-start gap-2">
                        <button type="button"
                          onClick={() => onTickerClick?.(h.ticker)}
                          disabled={!onTickerClick}
                          className="flex-1 min-w-0 min-h-10 text-left">
                          <span className="block text-[15px] font-bold leading-snug text-[#e2e8f0] break-keep [overflow-wrap:anywhere]">{label}</span>
                          {spin && (
                            <span title={spin.title} className="badge badge-info mt-0.5 px-1 text-[12px]">{spin.text}</span>
                          )}
                          <span className="block text-[12px] text-[#94a3b8]"
                            title={h.price_source === 'cost' ? '원가 기준 평가액 (시세 없음)' : undefined}>
                            평가액 <span className="font-mono text-[#cbd5e1]">{valueShown}</span>
                          </span>
                        </button>
                        <button type="button"
                          onClick={() => { void openSell(h) }}
                          disabled={writing}
                          className="btn-secondary h-10 flex-shrink-0 px-3.5 text-[13px] font-bold">
                          매도
                        </button>
                        <button type="button" title={deletingTicker === h.ticker ? '지우는 중…' : '기록에서 지우기'} aria-label={`${label} 기록에서 지우기`}
                          disabled={deletePreviewing === h.ticker || writing}
                          onClick={() => { void askDelete(h) }}
                          className="btn-danger h-10 w-10 flex-shrink-0 [align-items:center]">
                          {deletingTicker === h.ticker ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />}
                        </button>
                      </div>
                      {/* 2·3줄: 3열 격자 — 라벨 위 값 아래 */}
                      <dl className="mt-1.5 grid grid-cols-[repeat(3,minmax(0,1fr))] gap-x-2 gap-y-2">
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b]">현재가</dt>
                          <dd className="font-mono text-[13px] text-[#e2e8f0] whitespace-nowrap">{priced ? formatPrice(h.current_price, mk) : NA}</dd>
                          {!priced && (
                            <dd title="시세를 받지 못했습니다. 평가액·비중은 원가로 계산합니다."
                              className="badge badge-warn mt-0.5 px-1 text-[12px]">시세 없음</dd>
                          )}
                          {priced && h.is_live && h.extended_hours === true && (
                            <dd title="정규장 밖 체결 가격입니다 (프리·애프터마켓 / 시간외). 정규장 종가가 아닙니다."
                              className="badge badge-accent mt-0.5 px-1 text-[12px]">시간외 가격</dd>
                          )}
                          {priced && h.price_source === 'last_close' && (
                            <dd title={`${h.as_of ? `${h.as_of} ` : ''}마지막 종가 — 최근 시세를 받지 못했습니다`}
                              className="badge badge-muted mt-0.5 px-1 text-[12px]">지난 종가</dd>
                          )}
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b]" title={chgHeader}>일변동</dt>
                          <dd className="font-mono text-[14px] font-bold whitespace-nowrap" style={{ color: chgColor(chgShown) }}>{fp(chgShown, 2)}</dd>
                          {exDiv && (
                            <dd title={exDiv.title}
                              className="badge badge-info mt-0.5 px-1 text-[12px]">{exDiv.text}</dd>
                          )}
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b]">누적수익률</dt>
                          <dd className="font-mono text-[14px] font-bold whitespace-nowrap" style={{ color: chgColor(pnlShown) }}>{fp(pnlShown, 2)}</dd>
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b]">평단가</dt>
                          <dd className="font-mono text-[13px] text-[#cbd5e1] whitespace-nowrap">{formatPrice(h.avg_cost, mk)}</dd>
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b]">수량</dt>
                          <dd className="font-mono text-[13px] text-[#cbd5e1] whitespace-nowrap">{fmtQty(h.qty)}</dd>
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b]">비중</dt>
                          <dd className="font-mono text-[13px] text-[#cbd5e1] whitespace-nowrap">
                            {isNA(h.weight) ? NA : `${fn((h.weight as number) * 100, (h.weight as number) * 100 < 1 ? 2 : 1)}%`}
                          </dd>
                        </div>
                      </dl>
                    </li>
                  )
                })}
              </ul>
            </div>
            <table className="hidden md:table w-full">
              <thead className="sticky top-0 bg-[#07101c] z-10">
                <tr className="text-[#94a3b8] border-b border-[#1e2d40]">
                  {HOLDING_COLS.map((c, i) => {
                    const label = c.label === '__chg__' ? chgHeader : c.label
                    const active = !!(sort && c.key && sort.key === c.key)
                    return (
                      <th key={i}
                        aria-sort={active ? (sort!.dir === 'asc' ? 'ascending' : 'descending') : undefined}
                        className={cn('text-left py-2.5 px-2.5 font-semibold text-[11px] tracking-wider whitespace-nowrap', c.cls)}>
                        {c.key ? (
                          <button type="button" onClick={() => clickSort(c.key!)} title="눌러서 정렬"
                            className={cn('inline-flex items-center gap-0.5 transition-colors hover:text-[#e2e8f0]',
                              active && 'text-[#e2e8f0]')}>
                            {label}
                            <span className="inline-block w-2 text-[9px]">{active ? (sort!.dir === 'asc' ? '▲' : '▼') : ''}</span>
                          </button>
                        ) : label}
                      </th>
                    )
                  })}
                </tr>
              </thead>
              <tbody>
                {shownRows.map((h: any) => {
                  // 통화는 티커가 정한다 (§2.4). 시세가 없으면(원가 평가) 현재가·수익률·일변동은
                  // '—' 와 '시세 없음' 표지 — $0.00 · −100.00% 로 '전액 손실' 처럼 보이지 않게 (P-7).
                  const mk = moneyMarketOf(h.ticker, tradeMarket)
                  const priced = hasMarketPrice(h)
                  const pnlShown = shownPnlPct(h)
                  const chgShown = shownChgPct(h)
                  // 배당락일 표시 — 일변동은 수정 종가(배당 포함)라 종목 상세의 체결가 등락과 다를 수 있다.
                  const exDiv = chgShown != null ? exDividendLabel(h) : null
                  const spin = spinoffLabel(h)
                  return (
                  <React.Fragment key={h.ticker}>
                  <tr aria-busy={deletingTicker === h.ticker || undefined}
                    className={cn('border-b border-[#0f172a] hover:bg-[#0a1525] group transition-colors', deletingTicker === h.ticker && 'opacity-50')}>
                      <>
                        <td className="py-2 px-2.5">
                          {/* 한국 종목은 코드(034020.KS)만으로 회사를 알 수 없다 —
                              이름만 쓴다. 미국은 티커가 곧 이름 역할을 한다. */}
                          <span
                            onClick={() => onTickerClick?.(h.ticker)}
                            className={cn('block', onTickerClick ? 'cursor-pointer hover:text-[#10b981] transition-colors' : '')}
                          >
                            {/* 한글 이름이 음절 단위로 끊기지 않게 (1400px 에서 "삼성전 / 자"). */}
                            <span className="font-bold text-[14px] text-[#e2e8f0] whitespace-nowrap break-keep">
                              {holdingLabel(h)}
                            </span>
                          </span>
                        </td>
                        <td className="py-2 px-2.5 font-mono text-[12px] text-[#cbd5e1] whitespace-nowrap">
                          {formatPrice(h.avg_cost, mk)}
                          {spin && (
                            <span title={spin.title} className="badge badge-info ml-1.5 px-1 py-px font-sans text-[9px]">{spin.text}</span>
                          )}
                        </td>
                        <td className="py-2 px-2.5 font-mono text-[12px] text-[#cbd5e1]">{fmtQty(h.qty)}</td>
                        <td className="py-2 px-2.5 font-mono text-[12px] text-[#cbd5e1] whitespace-nowrap">
                          {priced ? formatPrice(h.current_price, mk) : NA}
                          {!priced && (
                            <span title="시세를 받지 못했습니다. 평가액·비중은 원가로 계산합니다."
                              className="badge badge-warn ml-1.5 px-1 py-px font-sans text-[9px]">
                              시세 없음
                            </span>
                          )}
                          {priced && h.is_live && h.extended_hours === true && (
                            <span title="정규장 밖 체결 가격입니다 (프리·애프터마켓 / 시간외). 정규장 종가가 아닙니다."
                              className="badge badge-accent ml-1.5 px-1 py-px font-sans text-[9px]">
                              시간외 가격
                            </span>
                          )}
                          {priced && h.price_source === 'last_close' && (
                            <span title={`${h.as_of ? `${h.as_of} ` : ''}마지막 종가 — 최근 시세를 받지 못했습니다`}
                              className="badge badge-muted ml-1.5 px-1 py-px font-sans text-[9px]">
                              지난 종가
                            </span>
                          )}
                        </td>
                        <td className="hidden sm:table-cell py-2 px-2.5 font-mono text-[12px] text-[#cbd5e1]"
                          title={h.price_source === 'cost' ? '원가 기준 평가액 (시세 없음)' : undefined}>
                          {priced || h.price_source === 'cost' ? formatPrice(h.market_value, mk) : NA}
                        </td>
                        <td className="py-2 px-2.5 font-mono text-[13px] font-bold" style={{ color: chgColor(chgShown) }}
                          title={!priced ? '시세가 없어 계산할 수 없습니다'
                            : h.as_of ? `${h.as_of} 기준${movingNow(h) ? ' (실시간)' : h.is_live ? ' (장 마감 뒤 시세)' : ' 종가'}` : '데이터 부족'}>
                          {fp(chgShown, 2)}
                          {exDiv && (
                            <span title={exDiv.title}
                              className="badge badge-info ml-1.5 px-1 py-px font-sans text-[9px]">
                              {exDiv.text}
                            </span>
                          )}
                        </td>
                        <td className="py-2 px-2.5 font-mono text-[13px] font-bold" style={{ color: chgColor(pnlShown) }}
                          title={!priced ? '시세가 없어 수익률을 계산할 수 없습니다' : undefined}>
                          {fp(pnlShown, 2)}
                        </td>
                        {/* 소수점 0자리로 반올림하면 1% 미만 포지션이 전부 "0%"가 되어
                            실제 0과 구분되지 않는다 → 1% 미만은 소수 2자리로 표시 */}
                        <td className="py-2 px-2.5 font-mono text-[12px] text-[#cbd5e1]">
                          {isNA(h.weight)
                            ? NA
                            : `${fn((h.weight as number) * 100, (h.weight as number) * 100 < 1 ? 2 : 1)}%`}
                        </td>
                        {/* 매도 · 기록에서 지우기 — 데스크탑은 hover 시에만, 모바일은 hover 가 없어
                            항상 보인다. 한 칸에 둔다 — 평가액 열이 생기면서 두 칸이면 '매/도' 로 꺾이고
                            휴지통이 패널 밖으로 밀렸다 (1440px 실측). */}
                        <td className={cn('py-2 px-1 transition-opacity', deletingTicker === h.ticker ? 'opacity-100' : 'opacity-100 md:opacity-0 md:group-hover:opacity-100')}>
                          <div className="flex items-center gap-1.5 whitespace-nowrap">
                            {/* onClick — 예전 onPointerDown 은 터치에서 연 시트를 같은 손가락의 합성
                                click 이 곧바로 닫았고, 표를 밀려고 댄 손가락도 시트를 열었다 (T-01·T-06). */}
                            <button type="button"
                              onClick={() => { void openSell(h) }}
                              disabled={writing}
                              className="btn-secondary px-1.5 py-0.5 text-[10px] font-bold whitespace-nowrap">
                              매도
                            </button>
                            <button type="button" title={deletingTicker === h.ticker ? '지우는 중…' : '기록에서 지우기'} aria-label="기록에서 지우기"
                              disabled={deletePreviewing === h.ticker || writing}
                              onClick={() => { void askDelete(h) }}
                              className="text-[#94a3b8] hover:text-[#ef4444] transition-colors disabled:opacity-40">
                              {deletingTicker === h.ticker ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
                            </button>
                          </div>
                        </td>
                      </>
                  </tr>
                  {/* 인라인 SELL 폼 — 데스크탑 전용. 모바일은 아래 팝업(모달)으로 대신한다. */}
                  {sellTicker === h.ticker && (
                    <tr className="hidden md:table-row border-b border-[#1e2d40] bg-[#0a0e18]">
                      <td colSpan={9} className="px-3 py-2">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-[#f59e0b] font-bold text-[12px] flex-shrink-0">매도 {holdingLabel(h)}</span>
                          {/* 현재가 — 참고용 표시 전용. 매도가 입력에 자동으로 들어가지 않는다. */}
                          <span className="text-[11px] text-[#64748b] font-mono flex-shrink-0"
                            title="현재 시장가 — 참고용입니다. 자동으로 입력되지 않습니다.">
                            현재가 {sellPriceLoading ? '…' : formatPrice(sellCurrentPrice, mk)}
                          </span>
                          {/* 수량은 **원값**으로 채운다 (P-11). step="any" — 0.001 단위면 0.123456 이 무효 값이 된다. */}
                          <input type="number" value={sellVals.q || ''}
                            onChange={e => setSellVals(v => ({ ...v, q: +e.target.value }))}
                            placeholder="수량" min={0} step="any" aria-label="매도 수량"
                            className="w-24 bg-[#1e2d40] border border-[#334155] text-sm text-[#e2e8f0] rounded px-2 py-1" />
                          <button type="button"
                            onClick={() => setSellVals(v => ({ ...v, q: heldQty(h) }))}
                            title={`보유 수량 전부 (${fmtQty(heldQty(h))})`}
                            className="btn-secondary px-1.5 py-1 text-[10px] font-bold">
                            전량
                          </button>
                          <input ref={sellPriceRef} {...amountInputProps(sellVals.price || '', price => setSellVals(v => ({ ...v, price })), mk)}
                            placeholder="매도가" aria-label="매도가"
                            className="w-28 bg-[#1e2d40] border border-[#334155] text-sm text-[#e2e8f0] rounded px-2 py-1" />
                          <input type="date" value={sellVals.date}
                            onChange={e => setSellVals(v => ({ ...v, date: e.target.value }))}
                            max={todayStr}
                            className="bg-[#1e2d40] border border-[#334155] text-sm text-[#cbd5e1] rounded px-2 py-1 [color-scheme:dark]" />
                          {/* 그날 종가를 받는 동안은 기다린다 — 기록 전 가격 확인(submitSell)이 그 값을 쓴다. */}
                          <button type="button" data-testid="sell-submit"
                            onClick={() => submitSell()}
                            disabled={sellMut.isPending || sellClose.loading}
                            className="btn-primary px-3 py-1 text-[12px]">
                            {sellMut.isPending || sellClose.loading ? '…' : '확인'}
                          </button>
                          <button type="button" onClick={() => setSellTicker(null)}
                            className="text-[#94a3b8] hover:text-[#cbd5e1] text-[12px]">취소</button>
                          {sellClose.failed && <CloseNote failed note={CLOSE_REF_FAIL_NOTE} />}
                        </div>
                      </td>
                    </tr>
                  )}
                  </React.Fragment>
                  )
                })}
              </tbody>
            </table>
            </>
            )}
          </div>


          {/* 거래 입력 — 데스크탑. 버튼을 누르면 그 자리에 단계 입력(종목 → 거래일 → 단가 → 수량)이 열린다.
              휴대폰은 위쪽 버튼 + 전체 화면 입력(아래 MobileSheet). */}
          <div className="hidden md:block flex-shrink-0 border-t border-[#1e2d40] px-3 py-2 bg-[#060b14]">
            {/* 입력칸은 한 화면에만 그린다 — 숨은 쪽 입력칸의 종목 제안 목록이 기준 요소(0×0)를 잃는다. */}
            {showTradeModal && !isMobile ? (
              <div className="space-y-2">
                {renderTradeFields(false,
                  <button type="button" data-testid="trade-cancel" onClick={closeTrade}
                    aria-label="입력 취소" title="입력 취소"
                    className="btn-secondary px-1.5 py-1.5"><X className="w-4 h-4" /></button>)}
              </div>
            ) : (
              <button type="button" data-testid="trade-open" onClick={openTrade}
                className="btn-primary gap-1 px-3 py-1.5 text-[12px]">
                <Plus className="w-3.5 h-3.5" />{TRADE_OPEN_LABEL}
              </button>
            )}
          </div>
        </>
      )}

      {/* 휴대폰 전용 매수/매도 화면 — 상단 '종목 추가 매수/매도' 버튼으로 연다 */}
      {showTradeModal && isMobile && (
        <MobileSheet label={TRADE_OPEN_LABEL} title={TRADE_OPEN_LABEL} onClose={closeTrade}>
          {renderTradeFields(true)}
        </MobileSheet>
      )}

      {/* 휴대폰 전용 매도 화면 — 보유 카드의 "매도" 버튼으로 연다 */}
      {sellTicker && (() => {
        const sellMk = moneyMarketOf(sellTicker, tradeMarket)
        const sellCur = sellMk === 'KR' ? 'KRW' : 'USD'
        return (
        <MobileSheet label={`${labelOf(sellTicker)} 매도`}
          // 이름(한글)에는 고정폭을 쓰지 않는다 — 글자 사이가 벌어진다.
          title={`매도 · ${labelOf(sellTicker)}`}
          titleClass={cn('text-[#f59e0b]', tradeMarket !== 'KR' && 'font-mono')}
          onClose={() => setSellTicker(null)}>
          {/* 현재가 — 참고용 표시 전용. 매도가 입력에 자동으로 들어가지 않는다. */}
          <div className="text-[13px] text-[#94a3b8]"
            title="현재 시장가 — 참고용입니다. 자동으로 입력되지 않습니다.">
            현재가 <span className="font-mono text-[#e2e8f0]">{sellPriceLoading ? '…' : formatPrice(sellCurrentPrice, sellMk)}</span>
            <span className="text-[12px] text-[#64748b]"> · 참고용 (자동 입력 안 됨)</span>
          </div>
          {/* 데스크탑 매도 행과 같다 — 수량 원값 · 전량 버튼 (P-11). */}
          <SheetField label="매도 수량">
            <div className="flex flex-nowrap gap-2">
              <input type="number" inputMode="decimal" value={sellVals.q || ''}
                onChange={e => setSellVals(v => ({ ...v, q: +e.target.value }))}
                placeholder="0" min={0} step="any" aria-label="매도 수량"
                className={cn(SHEET_INPUT, 'flex-1 font-mono')} />
              <button type="button"
                onClick={() => setSellVals(v => ({ ...v, q: heldQty({ ticker: sellTicker }) }))}
                title={`보유 수량 전부 (${fmtQty(heldQty({ ticker: sellTicker }))})`}
                className="btn-secondary h-11 flex-shrink-0 px-4 text-[14px] font-bold">
                전량
              </button>
            </div>
          </SheetField>
          <SheetField label={`매도가 (${sellCur})`}>
            <input ref={sellPriceRefMobile} {...amountInputProps(sellVals.price || '', price => setSellVals(v => ({ ...v, price })), sellMk)}
              placeholder="0"
              className={cn(SHEET_INPUT, 'font-mono')} />
          </SheetField>
          <SheetField label="매도일">
            <input type="date" value={sellVals.date}
              onChange={e => setSellVals(v => ({ ...v, date: e.target.value }))}
              max={todayStr}
              className={cn(SHEET_INPUT, 'font-mono [color-scheme:dark]')} />
          </SheetField>
          {sellClose.failed && <CloseNote failed note={CLOSE_REF_FAIL_NOTE} className="-mt-1" />}
          <SheetError text={sellError} testId="sell-error-mobile" />
          <div className="grid grid-cols-[repeat(2,minmax(0,1fr))] gap-2 pt-1">
            <button type="button" onClick={() => setSellTicker(null)}
              className="btn-secondary h-11 text-[14px]">취소</button>
            <button type="button" data-testid="sell-submit-mobile"
              onClick={() => submitSell()}
              disabled={sellMut.isPending || sellClose.loading || !(sellVals.q > 0) || !(sellVals.price > 0)}
              aria-busy={sellMut.isPending || undefined}
              className="btn-primary h-11 text-[14px]">
              {sellMut.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
              {sellMut.isPending ? '처리 중…' : sellClose.loading ? '종가 확인 중…' : '매도 기록'}
            </button>
          </div>
        </MobileSheet>
        )
      })()}

      {/* ── History 뷰 ──────────────────────────────────────────────────── */}
      {view === 'history' && (
        <div className="flex-1 overflow-y-auto min-h-0">
          {tradesQ.isLoading && <div className="text-center py-4 text-sm text-[#94a3b8]">로드 중…</div>}
          {!tradesQ.isLoading && trades.length === 0 && (
            <div className="flex items-center justify-center h-full py-6 text-sm text-[#94a3b8]">거래 기록 없음</div>
          )}
          {/* 휴대폰 — 거래 하나를 카드 하나로 (모바일 감사 T-07). 7열 표는 ✎·🗑 가 옆으로 밀어야만
              보였고 날짜가 '2026- / 11-29' 로 꺾였다. 수정은 칸 안이 아니라 입력 화면에서 한다. */}
          {trades.length > 0 && (
          <ul className="md:hidden divide-y divide-[#0f172a]">
            {trades.map((t: any) => {
              const tmk = moneyMarketOf(t.ticker, tradeMarket)
              return (
                <li key={t.id} data-testid="trade-card" aria-busy={deletingTradeId === t.id || undefined}
                  className={cn('flex flex-nowrap items-start gap-2 px-3 py-2.5 transition-opacity', deletingTradeId === t.id && 'opacity-50')}>
                  <div className="flex-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                      <span className="font-mono text-[12px] text-[#94a3b8] whitespace-nowrap">{t.date}</span>
                      <span className="rounded border px-1.5 text-[12px] font-bold whitespace-nowrap"
                        style={{ color: tradeTypeColor(t.type), borderColor: tradeTypeColor(t.type) + '66' }}>
                        {tradeTypeLabel(t.type)}
                      </span>
                    </div>
                    <div className="mt-0.5 text-[14px] font-bold text-[#e2e8f0] break-keep [overflow-wrap:anywhere]">
                      {tradeMarket === 'KR' ? displayTicker(t.ticker, names) : t.ticker}
                      {tradeMarket !== 'KR' && tickerName(t.ticker, names) && (
                        <span className="ml-1.5 text-[12px] font-normal text-[#94a3b8]">{tickerName(t.ticker, names)}</span>
                      )}
                    </div>
                    <div className="mt-0.5 font-mono text-[13px] text-[#cbd5e1] [overflow-wrap:anywhere]">
                      {t.type === 'ADJUST'
                        ? adjustSummary(t, tmk)
                        : <>{fmtQty(t.q)}주 × {formatPrice(t.price, tmk)}</>}
                    </div>
                    {t.memo && (
                      <div className="mt-0.5 text-[12px] text-[#94a3b8] break-keep [overflow-wrap:anywhere] whitespace-pre-wrap">{t.memo}</div>
                    )}
                  </div>
                  <div className="flex flex-nowrap flex-shrink-0 gap-1">
                    {/* 정정 거래는 고치지 않는다 — 표의 같은 자리 주석. */}
                    {t.type !== 'ADJUST' && (
                      <button type="button" title="거래 수정" aria-label="거래 수정" onClick={() => startTradeEdit(t)}
                        disabled={writing}
                        className="btn-secondary h-10 w-10 [align-items:center]">
                        <Edit3 className="w-4 h-4" />
                      </button>
                    )}
                    <button type="button" title={deletingTradeId === t.id ? '지우는 중…' : '거래 삭제'} aria-label="거래 삭제"
                      onClick={() => askTradeDelete(t)}
                      disabled={writing}
                      className="flex h-10 w-10 [align-items:center] justify-center rounded-lg border border-[#1e2d40] text-[#94a3b8] hover:text-[#ef4444] disabled:opacity-40">
                      {deletingTradeId === t.id ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />}
                    </button>
                  </div>
                </li>
              )
            })}
          </ul>
          )}
          {/* 휴대폰 거래 수정 화면 — 데스크탑은 표 행 안에서 고친다. */}
          {isMobile && editingTrade && (() => {
            const t = editingTrade
            const tmk = moneyMarketOf(t.ticker, tradeMarket)
            return (
              <MobileSheet label="거래 수정" onClose={() => setEditTradeId(null)}
                title={<>거래 수정 · <span style={{ color: tradeTypeColor(t.type) }}>{tradeTypeLabel(t.type)}</span> · {tradeMarket === 'KR' ? displayTicker(t.ticker, names) : t.ticker}</>}>
                <SheetField label="거래일">
                  <input type="date" value={editTradeVals.date} max={todayStr}
                    onChange={e => setEditTradeVals(v => ({ ...v, date: e.target.value }))}
                    className={cn(SHEET_INPUT, 'font-mono [color-scheme:dark]')} />
                </SheetField>
                <div className="grid grid-cols-[repeat(2,minmax(0,1fr))] gap-3">
                  <SheetField label="수량">
                    <input type="number" inputMode="decimal" step="any" value={editTradeVals.q}
                      onChange={e => setEditTradeVals(v => ({ ...v, q: +e.target.value }))}
                      className={cn(SHEET_INPUT, 'font-mono')} />
                  </SheetField>
                  <SheetField label={`가격 (${tmk === 'KR' ? 'KRW' : 'USD'})`}>
                    <input ref={editPriceRefMobile} {...amountInputProps(editTradeVals.price, price => setEditTradeVals(v => ({ ...v, price })), tmk)}
                      className={cn(SHEET_INPUT, 'font-mono')} />
                  </SheetField>
                </div>
                {editClose.failed && <CloseNote failed note={CLOSE_REF_FAIL_NOTE} className="-mt-1" />}
                <SheetField label="메모">
                  <input value={editTradeVals.memo}
                    onChange={e => setEditTradeVals(v => ({ ...v, memo: e.target.value }))}
                    className={SHEET_INPUT} />
                </SheetField>
                <p className="text-[12px] leading-relaxed text-[#64748b] break-keep">
                  저장하면 보유 수량·평단이 거래 내역 전체로 다시 계산됩니다.
                </p>
                <SheetError text={editError} testId="trade-edit-error-mobile" />
                <div className="grid grid-cols-[repeat(2,minmax(0,1fr))] gap-2 pt-1">
                  <button type="button" onClick={() => setEditTradeId(null)}
                    className="btn-secondary h-11 text-[14px]">취소</button>
                  <button type="button" data-testid="trade-edit-save-mobile"
                    onClick={() => saveTradeEdit(t)}
                    disabled={updateTradeMut.isPending || editClose.loading}
                    aria-busy={updateTradeMut.isPending || undefined}
                    className="btn-primary h-11 text-[14px]">
                    {updateTradeMut.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
                    {updateTradeMut.isPending ? '저장 중…' : editClose.loading ? '종가 확인 중…' : '저장'}
                  </button>
                </div>
              </MobileSheet>
            )
          })()}
          {trades.length > 0 && (
          <table className="hidden md:table w-full">
            <thead className="sticky top-0 bg-[#07101c] z-10">
              <tr className="text-[#94a3b8] border-b border-[#1e2d40]">
                {['날짜', 'Ticker', '유형', '수량', '가격', '메모', ''].map(h => (
                  <th key={h} className="text-left py-2.5 px-2 font-semibold text-[11px] tracking-wider whitespace-nowrap">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {trades.map((t: any) => (
                <tr key={t.id} aria-busy={deletingTradeId === t.id || undefined}
                  className={cn('border-b border-[#0f172a] hover:bg-[#0a1525] group transition-colors', deletingTradeId === t.id && 'opacity-50')}>
                  {editTradeId === t.id ? (
                    <>
                      <td className="py-1.5 px-2">
                        {/* 다른 날짜칸과 같이 그 시장의 현지 오늘까지만 (P-12) — 예전에는 max 가 없어
                            미래 날짜를 고를 수 있었고 서버가 거절했다. */}
                        <input type="date" value={editTradeVals.date} max={todayStr}
                          onChange={e => setEditTradeVals(v => ({ ...v, date: e.target.value }))}
                          className="w-28 bg-[#1e2d40] border border-[#334155] text-[12px] text-[#e2e8f0] rounded px-1 py-1 [color-scheme:dark]" />
                      </td>
                      <td className="py-1.5 px-2"><TickerLabel ticker={t.ticker} name={tickerName(t.ticker, names)} primaryClass="text-sm font-bold" /></td>
                      <td className="py-1.5 px-2 text-[12px]"
                        style={{ color: tradeTypeColor(t.type) }}>
                        {tradeTypeLabel(t.type)}
                      </td>
                      <td className="py-1.5 px-2">
                        <input type="number" value={editTradeVals.q}
                          onChange={e => setEditTradeVals(v => ({ ...v, q: +e.target.value }))}
                          className="w-14 bg-[#1e2d40] border border-[#334155] text-[12px] text-[#e2e8f0] rounded px-1 py-1" />
                      </td>
                      <td className="py-1.5 px-2">
                        <input ref={editPriceRef} {...amountInputProps(editTradeVals.price, price => setEditTradeVals(v => ({ ...v, price })), moneyMarketOf(t.ticker, tradeMarket))}
                          aria-label="가격"
                          className="w-18 bg-[#1e2d40] border border-[#334155] text-[12px] text-[#e2e8f0] rounded px-1 py-1" />
                        {/* 좁은 칸이라 짧게 — 전체 문장은 title 로 */}
                        {editClose.failed && (
                          <p className="mt-0.5 whitespace-nowrap text-[10px] text-[#f59e0b]" title={CLOSE_REF_FAIL_NOTE}>종가 확인 못 함</p>
                        )}
                      </td>
                      <td className="py-1.5 px-2">
                        <input value={editTradeVals.memo}
                          onChange={e => setEditTradeVals(v => ({ ...v, memo: e.target.value }))}
                          className="w-24 bg-[#1e2d40] border border-[#334155] text-[12px] text-[#e2e8f0] rounded px-1 py-1" />
                      </td>
                      <td className="py-1.5 px-2">
                        <div className="flex gap-1.5">
                          <button data-testid="trade-edit-save"
                            onMouseDown={e => e.preventDefault()}
                            onClick={() => saveTradeEdit(t)}
                            disabled={updateTradeMut.isPending || editClose.loading}
                            title={updateTradeMut.isPending ? '저장 중…' : editClose.loading ? '그날 종가 확인 중…' : '저장'} aria-label="저장"
                            aria-busy={updateTradeMut.isPending || undefined}
                            className="text-[#10b981] hover:text-[#34d399] disabled:opacity-40">
                            {editClose.loading || updateTradeMut.isPending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
                          </button>
                          <button
                            onMouseDown={e => e.preventDefault()}
                            onClick={() => setEditTradeId(null)}
                            disabled={updateTradeMut.isPending}
                            className="text-[#ef4444] hover:text-[#f87171] disabled:opacity-40">
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </>
                  ) : (
                    <>
                      <td className="py-2 px-2 font-mono text-[11px] text-[#94a3b8]">{t.date}</td>
                      <td className="py-2 px-2"><TickerLabel ticker={t.ticker} name={tickerName(t.ticker, names)} primaryClass="text-[13px] font-bold" stacked /></td>
                      {/* 유형은 한글로 (P-17 — 예전에는 ADD·SOLD·DEPOSIT 원시 코드). */}
                      <td className="py-2 px-2 text-[11px] font-bold whitespace-nowrap"
                        style={{ color: tradeTypeColor(t.type) }}>
                        {tradeTypeLabel(t.type)}
                      </td>
                      {t.type === 'ADJUST' ? (
                        // 정정 거래는 수량·**총원가**의 변화다 (q ±, price ±) — 단가가 아니므로
                        // '수량 · 가격' 칸에 나눠 그리지 않고 한 줄로 읽히게 한다 (P-2).
                        <td colSpan={2} className="py-2 px-2 font-mono text-[12px] text-[#cbd5e1] whitespace-nowrap">
                          {adjustSummary(t, moneyMarketOf(t.ticker, tradeMarket))}
                        </td>
                      ) : (
                        <>
                          <td className="py-2 px-2 font-mono text-[12px] text-[#cbd5e1]">{fmtQty(t.q)}</td>
                          <td className="py-2 px-2 font-mono text-[12px] text-[#cbd5e1]">
                            {formatPrice(t.price, moneyMarketOf(t.ticker, tradeMarket))}
                          </td>
                        </>
                      )}
                      <td className="py-2 px-2 text-[11px] text-[#94a3b8] max-w-[80px] truncate" title={t.memo || undefined}>{t.memo || ''}</td>
                      <td className={cn('py-2 px-2 transition-opacity', deletingTradeId === t.id ? 'opacity-100' : 'opacity-100 md:opacity-0 md:group-hover:opacity-100')}>
                        <div className="flex gap-1">
                          {/* 정정 거래는 고치지 않는다 — 변화량(±)을 직접 고치면 무엇이 바뀌는지
                              읽기 어렵다. 지우고 원래 거래를 ✎ 로 고친다 (보유 표에는 ✎ 가 없다). */}
                          {t.type !== 'ADJUST' && (
                            <button title="거래 수정" disabled={writing} onClick={() => {
                              setEditTradeId(t.id)
                              setEditTradeVals({ date: t.date, q: t.q, price: t.price || 0, memo: t.memo || '' })
                            }} className="text-[#94a3b8] hover:text-[#10b981] disabled:opacity-40"><Edit3 className="w-3 h-3" /></button>
                          )}
                          <button title={deletingTradeId === t.id ? '지우는 중…' : '거래 삭제'} aria-label="거래 삭제"
                            disabled={writing}
                            onClick={() => askTradeDelete(t)}
                            className="text-[#94a3b8] hover:text-[#ef4444] disabled:opacity-40">
                            {deletingTradeId === t.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <Trash2 className="w-3 h-3" />}
                          </button>
                        </div>
                      </td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          )}
        </div>
      )}

      {/* 휴대폰 — '포트폴리오 새로 등록'(기존 기록을 지운다)은 드문 동작이라 맨 아래 작은 줄로.
          데스크탑은 탭 머리글 오른쪽 그대로. */}
      {isAuthed && !isEmptyPortfolio && (
        <div className="md:hidden flex-shrink-0 border-t border-[#1e2d40] px-3 py-1 text-right">
          <button
            onClick={() => setWizard('new')}
            className="min-h-10 px-1 text-[12px] text-[#64748b] underline underline-offset-2 hover:text-[#94a3b8]">
            포트폴리오 새로 등록 (기존 기록 삭제)
          </button>
        </div>
      )}

      {/* 알림(서버 거절 등)도 휴대폰 입력 화면(MobileSheet, 같은 z) **뒤에** 그린다 — 앞에 그리면 열린 입력 화면에
          가려 휴대폰에서 아무것도 안 보였다 (점검 2026-12-04). */}
      <ConfirmDialog
        open={!!alertMsg}
        alert
        tone="danger"
        title="확인해 주세요"
        message={alertMsg}
        confirmText="확인"
        onConfirm={() => setAlertMsg('')}
        onCancel={() => setAlertMsg('')}
      />

      {/* 기록 전 가격 확인 — 휴대폰 입력 화면(MobileSheet, 같은 z) 위에 떠야 해서 그것들 **뒤에** 그린다.
          Esc·바깥 누름도 '가격 고치기' 와 같다 (기록하지 않는다). */}
      <ConfirmDialog
        open={!!priceCheck}
        tone="warn"
        title={PRICE_WARN_TITLE}
        message={priceCheck ? priceWarnMessage(priceCheck.warns, priceCheck.ask) : ''}
        confirmText={priceCheck?.okText ?? '이대로 기록'}
        cancelText="가격 고치기"
        onConfirm={() => answerPriceCheck(true)}
        onCancel={() => answerPriceCheck(false)}
      />
    </div>
  )
}

// ── Sectors (donut + hover ticker tooltip) ────────────────────────────────────
function SectorsPanel({
  sectorData,
  rawHoldings,
}: {
  sectorData: Record<string, number>
  rawHoldings: Record<string, any>
}) {
  const names = useTickerNames()
  const [active, setActive] = useState(0)
  const [mousePos, setMousePos] = useState({ x: 0, y: 0 })
  const [hoveredSector, setHoveredSector] = useState<string | null>(null)
  // 도넛은 처음 보일 때 한 바퀴 그려진다 (recharts 기본 애니메이션). 보이기 전에는 조각을 비워 두고,
  // 한 번 그린 뒤에는 애니메이션을 꺼 실시간 갱신마다 다시 돌지 않게 한다. 움직임을 못 쓰면 처음부터 다 그린다.
  const donutRef = useRef<HTMLDivElement>(null)
  const [sweep, setSweep] = useState<'wait' | 'run' | 'done'>(() => (motionEnabled() ? 'wait' : 'done'))
  useEffect(() => {
    if (sweep !== 'wait' || !donutRef.current) return
    return whenVisible(donutRef.current, () => setSweep('run'))
  }, [sweep])
  const hasSectors = Object.keys(sectorData).length > 0
  useEffect(() => {
    // onAnimationEnd 를 놓쳐도(조각 0개 등) 다음 갱신에서 다시 돌지 않게 시간으로도 끝낸다.
    if (sweep !== 'run' || !hasSectors) return
    const t = window.setTimeout(() => setSweep('done'), 1300)
    return () => window.clearTimeout(t)
  }, [sweep, hasSectors])

  // 도넛 가운데와 범례는 **같은 글자**(`pct`)를 쓴다. 예전에는 범례가 소수 한 자리로 반올림한 값을, 가운데가
  // recharts 의 percent(반올림한 값들의 합 100.1 로 다시 나눈 값)를 써서 '72.2%' 와 '72.1%' 가 나란히 떴다
  // (US3-2 · KR F5). 조각 각도는 반올림 전 값(`value`)으로 그린다.
  const data = Object.entries(sectorData)
    .sort(([, a], [, b]) => b - a)
    .map(([name, v], i) => ({
      name,
      value: v * 100,
      pct: `${(v * 100).toFixed(1)}%`,
      fill: SECTOR_COLORS[i % SECTOR_COLORS.length],
    }))

  // 섹터별 티커 목록
  const sectorTickers: Record<string, string[]> = {}
  Object.entries(rawHoldings || {}).forEach(([ticker, info]) => {
    const sec = (info as any).sector || 'Other'
    if (!sectorTickers[sec]) sectorTickers[sec] = []
    sectorTickers[sec].push(ticker)
  })

  const renderActiveShape = (props: any) => {
    const { cx, cy, innerRadius, outerRadius, startAngle, endAngle, fill, payload } = props
    return (
      <g>
        <Sector cx={cx} cy={cy} innerRadius={outerRadius + 6} outerRadius={outerRadius + 11}
          startAngle={startAngle} endAngle={endAngle} fill={fill} opacity={0.4} />
        <Sector cx={cx} cy={cy} innerRadius={innerRadius} outerRadius={outerRadius + 5}
          startAngle={startAngle} endAngle={endAngle} fill={fill} />
        <text x={cx} y={cy - 12} textAnchor="middle" fill="#94a3b8" fontSize={12} fontFamily="ui-monospace,monospace">
          {sectorLabel(payload.name)}
        </text>
        <text x={cx} y={cy + 12} textAnchor="middle" fill={fill} fontSize={20} fontWeight="700" fontFamily="ui-monospace,monospace">
          {payload.pct}
        </text>
      </g>
    )
  }

  const activeSectorName = data[active]?.name ?? null
  const tooltipTickers = hoveredSector ? (sectorTickers[hoveredSector] || []) : []

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <div className="flex flex-nowrap items-center justify-between gap-2 px-3 py-2.5 border-b border-[#1e2d40] flex-shrink-0 bg-[#070d18]">
        <span className="text-[11px] text-[#10b981] font-bold tracking-normal md:tracking-[3px] uppercase">섹터 비중</span>
        <WriteRefreshing />
      </div>
      {/* 휴대폰: 도넛 위 · 범례 아래 2열. 나란히 두면 210px 도넛이 반쪽 칸(180px)을 넘어 잘렸고
          범례의 비율이 오른쪽 끝에서 잘렸다 (모바일 감사 T-02 관찰). */}
      <div className="flex flex-col md:flex-row flex-1 min-h-0 md:overflow-hidden">
        {/* 원형 그래프 — 40% 증가: 150→210 */}
        <div ref={donutRef}
          className="flex items-center justify-center relative w-full md:w-1/2 flex-shrink-0"
          onMouseMove={e => setMousePos({ x: e.clientX, y: e.clientY })}
        >
          <PieChart width={210} height={210}>
            <Pie
              activeIndex={active}
              activeShape={renderActiveShape}
              data={sweep === 'wait' ? [] : data}
              cx={105} cy={105}
              innerRadius={50} outerRadius={78}
              dataKey="value"
              onMouseEnter={(entry: any, i: number) => {
                setActive(i)
                setHoveredSector(entry.name)
              }}
              onMouseLeave={() => setHoveredSector(null)}
              strokeWidth={0}
              isAnimationActive={sweep === 'run'}
              animationBegin={120}
              animationDuration={900}
              animationEasing="ease-out"
              onAnimationEnd={() => setSweep('done')}
            >
              {data.map((e, i) => (
                <Cell key={i} fill={e.fill} opacity={active === i ? 1 : 0.6} />
              ))}
            </Pie>
          </PieChart>

          {/* 마우스 옆 섹터 종목 툴팁 */}
          {hoveredSector && tooltipTickers.length > 0 && (
            <div
              className="fixed z-50 bg-[#0b1220] border border-[#1e2d40] rounded shadow-lg px-3 py-2 pointer-events-none max-w-[calc(100vw-16px)]"
              // 손가락 옆에 띄우면 좁은 화면에서 오른쪽으로 넘어간다 — 화면 안으로 당긴다.
              style={{ left: Math.max(8, Math.min(mousePos.x + 16, (typeof window !== 'undefined' ? window.innerWidth : 9999) - 200)), top: mousePos.y - 10 }}>
              <div className="text-[10px] text-[#94a3b8] font-bold tracking-wider mb-1.5 uppercase">
                {sectorLabel(hoveredSector!)}
              </div>
              {/* 한국은 이름으로 (사전에 없으면 티커). 이름에는 고정폭을 쓰지 않는다. */}
              {tooltipTickers.map(t => (
                <div key={t} className={cn('text-[12px] text-[#cbd5e1]', !tickerName(t, names) && 'font-mono')}>
                  {displayTicker(t, names)}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* 휴대폰 범례: 400px 미만은 1열, 그 이상은 2열. 360·390px 의 2열은 이름 칸이 58·73px 라
            '커뮤니케이션'이 '커뮤니…'로 잘려 어느 섹터인지 읽을 수 없었다 (모바일 검증 2026-11-30).
            데스크탑: 범례 칸이 좁으면(1366~1600 · 오른쪽 패널을 넓힌 경우) 막대를 뺀다 — 막대·값 칸이 이름 칸을 먹어
            1440 에서 '기…'·'필…', 1366 에서 한 글자도 안 남았다 (US3-3). 막대는 옆의 퍼센트·도넛과 같은 정보다.
            화면 폭이 아니라 **범례 칸의 폭**으로 가른다(container query) — 오른쪽 패널 폭을 끌어 바꿔도 맞는다.
            13rem = 막대를 둬도 이름 칸이 약 95px('커뮤니케이션' 84px)인 폭. */}
        <div className="grid grid-cols-1 min-[400px]:grid-cols-[repeat(2,minmax(0,1fr))] gap-x-2 gap-y-0.5 px-3 pb-3 md:block md:flex-1 md:overflow-y-auto md:py-2 md:pl-0 md:pr-3 md:pb-2 md:space-y-1.5 [container-type:inline-size]">
          {data.map((s, i) => (
            <div key={s.name} onMouseEnter={() => { setActive(i); setHoveredSector(s.name) }}
              onMouseLeave={() => setHoveredSector(null)}
              onClick={() => setActive(i)}
              className={cn('flex flex-nowrap items-center gap-2 px-1.5 py-1 min-h-9 md:min-h-0 rounded cursor-pointer transition-all',
                active === i ? 'bg-[#0f172a]' : 'hover:bg-[#0a1020]'
              )}>
              <div className="w-2.5 h-2.5 rounded-full flex-shrink-0"
                style={{ backgroundColor: s.fill, opacity: active === i ? 1 : 0.65 }} />
              {/* 글자색은 클래스로 — 인라인 색은 light-theme.css 치환을 받지 못해, 밝은 테마에서
                  선택된 항목(#cbd5e1)이 하이라이트 배경 위에서 가장 흐리게 보였다. */}
              <span className={cn('text-[12px] truncate flex-1 min-w-0 break-keep transition-colors',
                active === i ? 'text-[#e2e8f0] font-semibold' : 'text-[#94a3b8]')}>
                {sectorLabel(s.name)}
              </span>
              <div className="sector-legend-bar hidden [@container(min-width:13rem)]:block w-12 h-2 bg-[#1e2d40] rounded-full overflow-hidden flex-shrink-0">
                <div data-grow="x" className="h-full rounded-full transition-all duration-300"
                  style={{
                    width: `${Math.min(100, (s.value / (data[0]?.value || 1)) * 100)}%`,
                    backgroundColor: s.fill,
                    opacity: active === i ? 1 : 0.5,
                  }} />
              </div>
              <span className={cn('text-[12px] font-mono font-bold min-w-[5ch] text-right flex-shrink-0 tabular-nums whitespace-nowrap',
                active !== i && 'text-[#94a3b8]')}
                style={active === i ? { color: s.fill } : undefined}>
                {s.pct}
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

// ── Sector Performance Panel ──────────────────────────────────────────────────
type PerfPeriod = '1d' | '1w' | '1m' | '3m' | '6m'

const PERF_PERIODS: { key: PerfPeriod; label: string; field: string }[] = [
  { key: '1d', label: '1D', field: 'change_1d_pct' },
  { key: '1w', label: '1W', field: 'change_1w_pct' },
  { key: '1m', label: '1M', field: 'change_1m_pct' },
  { key: '3m', label: '3M', field: 'change_3m_pct' },
  { key: '6m', label: '6M', field: 'change_6m_pct' },
]

function SectorPerfPanel({ sectorTableQ }: { sectorTableQ: any }) {
  const [period, setPeriod] = useState<PerfPeriod>('1d')

  const pDef = PERF_PERIODS.find(p => p.key === period)!
  const rows: any[] = (sectorTableQ.data || [])
  // 값이 없는 기간은 0% 로 바꾸지 않는다. 0으로 채우면 '변동 없음'인 섹터와
  // '아직 계산할 수 없는' 섹터가 화면에서 구분되지 않고, 정렬에도 섞여 든다.
  const sorted = [...rows]
    .map(r => {
      const raw = r[pDef.field]
      return {
        name: SECTOR_LABEL_KO[r.sector] ?? r.sector,
        etf:  r.etf as string,
        val:  (raw == null || !Number.isFinite(raw) ? null : raw) as number | null,
      }
    })
    .sort((a, b) => {
      if (a.val == null) return 1        // 값 없는 항목은 항상 아래로
      if (b.val == null) return -1
      return b.val - a.val
    })

  const maxAbs = Math.max(...sorted.map(s => Math.abs(s.val ?? 0)), 0.01)

  return (
    <div className="flex flex-col h-full overflow-hidden">
      {/* Header */}
      {/* 휴대폰: 제목 한 줄 · 기간 버튼은 화면 폭을 나눠 갖는 한 줄 (누르기 40px). */}
      <div className="flex flex-col gap-1.5 md:flex-row md:items-center md:justify-between px-3 py-2 md:py-2.5 border-b border-[#1e2d40] flex-shrink-0 bg-[#070d18]">
        <span className="text-[11px] text-[#10b981] font-bold tracking-normal md:tracking-[3px] uppercase">섹터 변동율</span>
        <div className="flex flex-nowrap gap-0.5">
          {PERF_PERIODS.map(p => (
            <button key={p.key} onClick={() => setPeriod(p.key)}
              className={cn(
                'flex-1 md:flex-none min-h-10 md:min-h-0 px-2 py-0.5 rounded text-[10px] font-mono font-bold transition-colors',
                period === p.key
                  ? 'bg-[#10b981] text-[#0b0f1a]'
                  : 'text-[#94a3b8] hover:text-[#cbd5e1]'
              )}>
              {p.label}
            </button>
          ))}
        </div>
      </div>

      {/* Bars */}
      <div className="flex-1 min-h-0 px-3 py-2 pb-3 md:pb-2 md:overflow-hidden">
        {sectorTableQ.isLoading ? (
          <div className="flex h-full items-center justify-center text-[11px] text-[#94a3b8]">로딩 중...</div>
        ) : sorted.length === 0 ? (
          <div className="flex h-full items-center justify-center text-[11px] text-[#94a3b8]">데이터 없음</div>
        ) : (
          <div className="flex flex-col gap-2 md:gap-0 md:h-full md:justify-around">
            {sorted.map(s => {
              // 글자·색은 **보이는 값**(소수 1자리)으로 — −0.03 이 '-0.0%' 빨강으로 보였다 (lib/pct).
              const tone = pctTone(s.val, 1)
              const barW = s.val != null ? (Math.abs(s.val) / maxAbs) * 100 : 0
              return (
                <div key={s.etf} className="flex flex-nowrap items-center gap-2">
                  {/* 휴대폰은 이름 칸을 넓히고 자르지 않는다 ('커뮤니케…' 였다, T-12). */}
                  <span className="text-[10px] text-[#94a3b8] w-[84px] md:w-[60px] text-right flex-shrink-0 font-medium whitespace-nowrap break-keep md:truncate"
                    title={s.name}>
                    {s.name}
                  </span>
                  <div className="flex-1 h-[14px] bg-[#0a1422] rounded-sm overflow-hidden">
                    <div data-grow="x"
                      className="h-full rounded-sm transition-all duration-300"
                      style={{
                        width: `${barW}%`,
                        backgroundColor: tone === 'up' ? '#10b981' : tone === 'down' ? '#ef4444' : '#64748b',
                        opacity: 0.9,
                      }}
                    />
                  </div>
                  <span className={cn(
                    'text-[10px] font-mono font-bold w-[56px] md:w-[50px] text-right flex-shrink-0 tabular-nums whitespace-nowrap',
                    tone === 'up' ? 'text-[#10b981]' : tone === 'down' ? 'text-[#ef4444]' : 'text-[#64748b]'
                  )}>
                    {signedPct(s.val, 1)}
                  </span>
                  {/* ETF 이름은 데스크탑만 — 휴대폰 34px 칸에서는 'KOD…' 로만 보여 정보가 없었다 (T-12). */}
                  <span className="hidden md:inline text-[9px] text-[#1e3a5f] w-[34px] flex-shrink-0 truncate" title={s.etf}>{sectorEtfLabel(s.etf)}</span>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

// sessionStorage keys
const SK_CONTENT  = 'pfp_brief_content'
const SK_METRICS_MORE = 'pfp_metrics_more'
const SK_FILE     = 'pfp_brief_file'
const SK_LOGS     = 'pfp_brief_logs'

/** 재사용 안내 문장. 작성 시각을 모르면 시각 없이. */
function reusedBriefText(createdAt?: string | null): string {
  const d = createdAt ? new Date(createdAt) : null
  const when = d && !Number.isNaN(d.getTime())
    ? d.toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) + '에 '
    : ''
  return `같은 세션·같은 보유로 ${when}만든 브리핑이 있어 새로 만들지 않고 그것을 보여 드립니다. ` +
         '그 세션까지의 거래가 바뀌거나 다음 세션이 마감되면 새로 만듭니다.'
}
const SK_PENDING  = 'pfp_brief_pending'
const SK_START    = 'pfp_brief_start'
const SK_JOB      = 'pfp_brief_job'
// 진행 중인 생성이 전날·장중 중 어느 것인지 ('daily' | 'intraday'). 새로 고침 뒤에도 '생성 중…' 이
// 맞는 버튼에 붙어야 한다 — 이게 없으면 장중 브리핑을 만들던 중에 새로 고치면 전날 버튼이 돈다.
const SK_KIND     = 'pfp_brief_kind'

// 이 시각을 넘기면 '진행 중' 표시를 스스로 접는다.
//
// 생성은 서버 잡이라(시작 → 폴링) 새로고침해도 SK_JOB 으로 이어서 기다린다. 그래도
// 상한은 둔다 — 서버 인스턴스가 도중에 내려가면 잡은 DB 에 pending 으로 영영 남고,
// 화면은 그걸 기다리며 멈춘다. 보유 종목 전부의 뉴스를 찾으므로 종목이 많으면 몇 분
// 걸린다(종목당 수 초, 동시 4개).
const BRIEF_TIMEOUT_MS = 600_000

// ── Daily Brief (right panel) ─────────────────────────────────────────────────
function DailyBriefPanel() {
  const { isAuthed, prefetch } = useAuth()
  // PDF 제목·파일 이름에 시장을 넣는다 — 미·한 브리핑이 같은 이름으로 내려왔다 (ISSUES Q-26).
  const market = useMarket()
  const [file, setFile]         = useState<string | null>(() => marketSession.get(SK_FILE))
  const [content, setContent]   = useState<string | null>(() => marketSession.get(SK_CONTENT))
  const [logs, setLogs]         = useState<string[]>(() => {
    try { return JSON.parse(marketSession.get(SK_LOGS) || '[]') } catch { return [] }
  })
  const [wasPending,  setWasPending]  = useState(() => marketSession.get(SK_PENDING) === '1')
  // 진행 중인 서버 잡. 새로고침 뒤에도 이어서 폴링한다.
  const [jobId,       setJobId]       = useState<string | null>(() => marketSession.get(SK_JOB))
  const [generating,  setGenerating]  = useState(false)
  const [showHist,    setShowHist]    = useState(false)
  const [pdfBusy,     setPdfBusy]     = useState(false)
  const [pdfError,    setPdfError]    = useState('')
  const [progress,    setProgress]    = useState(0)
  const [elapsedMs,   setElapsedMs]   = useState(0)
  const contentRef                    = useRef<HTMLDivElement>(null)
  // 마지막으로 끝난 시도가 결과 없이 끝난 이유. 진행 로그는 **생성 중에만** 그려져서,
  // 실패하면 그 줄이 상태에만 남고 화면은 처음 안내("브리핑 생성 버튼을 눌러…")로
  // 돌아갔다 — 실패가 아무 흔적 없이 사라졌다 (§1.3). 결과가 없을 때 이걸 보여 준다.
  const [failNote,    setFailNote]    = useState<string | null>(() => {
    try {
      const saved: unknown = JSON.parse(marketSession.get(SK_LOGS) || '[]')
      const last = Array.isArray(saved) ? saved[saved.length - 1] : null
      return typeof last === 'string' && last.startsWith('오류:') ? last : null
    } catch { return null }
  })
  // 보유 종목이 없어 서버가 잡을 만들지 않았다는 안내 (200 + is_empty). **실패가 아니다** —
  // 예전에는 이 응답도 failBrief 로 보내 빨간 '브리핑을 만들지 못했습니다' 아래에 그렸다
  // (§2.3 빈 값은 실패가 아니다, QA 2026-11-25). failNote 와 따로 두고 중립색으로 그린다.
  // 시장을 같이 적는다: 이 패널은 시장을 바꿔도 다시 마운트되지 않아, 미국 화면에서 받은
  // 안내가 한국 화면에 그대로 남는다. 진행 로그(SK_LOGS)에도 넣지 않는다 — 생성 시도의
  // 기록이 아니라 지금 상태의 안내라, 새로고침 뒤 '오류' 로 복원되면 안 된다.
  const [emptyNote,   setEmptyNote]   = useState<{ market: string; text: string } | null>(null)
  const shownEmptyNote = emptyNote && emptyNote.market === market ? emptyNote.text : null
  // 같은 세션·같은 보유의 브리핑이 이미 있어 서버가 새로 만들지 않고 그것을 돌려줬다는 안내
  // (`result.reused`, 운영자 요청 2026-12-07). 그 파일을 보고 있을 때만 보인다 — 기록에서 다른
  // 브리핑을 열면 사라진다. PDF 에 들어가지 않게 본문 캡처 영역(contentRef) 밖에 그린다.
  const [reuseNote,   setReuseNote]   = useState<{ market: string; file: string | null; text: string } | null>(null)
  // 지금(또는 마지막으로) 생성한 브리핑의 종류. 한 번에 하나만 돈다 — 도는 동안 두 버튼 모두 잠긴다.
  const [genKind,     setGenKind]     = useState<BriefKind>(() => parseBriefKind(marketSession.get(SK_KIND)))

  // ── 장중 브리핑 버튼 노출 (운영자 요청 2026-12-07) ──
  // 지금 시장의 정규장일 때만 보인다. 판정은 서버(`/intraday-brief/status`, 공개 달력 정보 — 로그인
  // 불필요)가 하고, 화면은 마감 시각이 지나면 다음 조회를 기다리지 않고 숨긴다 (lib/intradayBrief).
  // 키에 시장을 넣는다 (§2.1) — 시장을 바꾸면 그 시장 상태를 새로 묻는다. 열려 있으면 1분마다,
  // 닫혀 있으면 5분마다 다시 묻는다 (화면을 띄워 둔 채 개장을 맞으면 버튼이 나타나야 한다).
  const statusQ = useQuery({
    queryKey: ['intraday-brief-status', market],
    queryFn:  getIntradayBriefStatus,
    staleTime: 30_000,
    refetchInterval: q => intradayPollMs(q.state.data, market),
    retry: 1,
  })
  // 마감 시각에 다시 그리고 다시 묻는다 — 1분 주기 사이에 장이 닫히면 버튼이 최대 1분 남아, 누르면 400 이다.
  const [, setCloseTick] = useState(0)
  const { refetch: refetchStatus } = statusQ
  useEffect(() => {
    const ms = msUntilIntradayClose(statusQ.data, market)
    if (ms == null) return
    const id = setTimeout(() => { setCloseTick(t => t + 1); void refetchStatus() }, ms + 250)
    return () => clearTimeout(id)
  }, [statusQ.data, market, refetchStatus])
  // 상태를 모르면 숨긴다. '모름' 을 '닫힘' 으로 조용히 바꾸지 않고 흔적을 남긴다 (§2.3).
  useEffect(() => {
    if (statusQ.isError) console.warn('[intraday-brief] 장중 여부를 확인하지 못해 장중 브리핑 버튼을 숨깁니다', statusQ.error)
  }, [statusQ.isError, statusQ.error])
  const intradayOpen = !statusQ.isError && intradayButtonVisible(statusQ.data, market)

  // 과거 브리프는 개인 이력이다. 로그인 전에는 목록을 비운다 — 가입 확인과 함께 미리 받되
  // (AuthContext `prefetch`) 값은 로그인이 확인된 뒤에만 쓴다 (`histData`).
  const histQ   = useQuery({
    queryKey: ['daily-brief-history', market],
    queryFn:  getDailyBriefHistory,
    staleTime: 60_000,
    enabled:  isAuthed || prefetch,
  })
  const histData = isAuthed ? histQ.data : undefined
  // 예시 리포트는 만들지 않는다 — 로그인 전에는 생성 결과가 없다.
  const shownContent = isAuthed ? content : null
  // 지난 브리핑 불러오기 (자동 복원·기록에서 고르기). 결과는 **가장 나중에 시작한 것만** 쓴다
  // (lib/briefRestore `createLoadGuard`) — 예전 fileMut.onSuccess 는 무조건 본문을 덮어서, 복원
  // 응답이 오는 사이 시작한 생성이 실패하면 그 실패 안내를 옛 브리핑이 덮었다 (검증 2026-11-30).
  const [briefLoad] = useState(createLoadGuard)
  const [loadingFile, setLoadingFile] = useState(false)
  function loadBriefFile(name: string, { userPicked }: { userPicked: boolean }) {
    const token = briefLoad.begin()
    setLoadingFile(true)
    getDailyBriefFile(name)
      .then(d => {
        if (!briefLoad.isCurrent(token)) return     // 그 사이 생성을 시작했거나 다른 것을 골랐다
        setFile(name); marketSession.set(SK_FILE, name)
        setContent(d.content)
        marketSession.set(SK_CONTENT, d.content)
      })
      .catch((e: unknown) => {
        if (!briefLoad.isCurrent(token)) return
        // 사용자가 고른 것이 안 열리면 말한다. 자동 복원 실패는 처음 화면(생성 안내)으로 둔다 —
        // 사용자가 아무것도 요청하지 않았는데 빨간 실패를 띄우지 않는다. 로그는 남긴다.
        if (userPicked) setFailNote(`오류: 지난 브리핑을 불러오지 못했습니다 — ${errorText(e)}`)
        else console.warn('지난 브리핑 자동 불러오기 실패', e)
      })
      .finally(() => { if (briefLoad.isCurrent(token)) setLoadingFile(false) })
  }
  // 전날·장중 두 버튼이 같은 잡 흐름(시작 → 폴링 → 본문, 취소·복원·빈 안내·실패·재사용/합류)을 쓴다.
  // 다른 것은 시작 경로뿐이다.
  const genMut = useMutation({
    mutationFn: (kind: BriefKind) => (kind === 'intraday' ? startIntradayBrief() : startDailyBrief()),
    onMutate: (kind: BriefKind) => {
      setGenKind(kind)
      marketSession.set(SK_KIND, kind)
      // 진행 중인 불러오기 응답은 이제 버린다 — 이 생성의 결과(성공·실패·빈 안내)가 이긴다.
      briefLoad.invalidate()
      setLoadingFile(false)
      setGenerating(true)
      setContent(null)
      setLogs([])
      setFailNote(null)
      setEmptyNote(null)
      setReuseNote(null)
      setWasPending(false)
      setProgress(0)
      setElapsedMs(0)
      marketSession.remove(SK_CONTENT)
      marketSession.set(SK_PENDING, '1')
      marketSession.set(SK_START, String(Date.now()))
      marketSession.set(SK_LOGS, JSON.stringify([]))
    },
    onSuccess: ({ job_id, is_empty, detail }) => {
      // 보유 주식이 없으면 서버가 잡을 만들지 않는다 (200 + is_empty). 오류가 아니라 안내다 —
      // failBrief(빨간 실패)로 보내지 않는다 (QA 2026-11-25).
      if (is_empty) {
        showEmptyBrief(detail || '보유 종목이 없어 브리핑할 내용이 없습니다.')
        return
      }
      // 빈 포트폴리오도 아닌데 잡 번호가 없다 — 이건 진짜 이상 응답이다. 기다릴 대상이 없으니
      // 실패로 접는다 (§2.3: 성공처럼 보이게 두지 않는다).
      if (!job_id) {
        failBrief(`오류: ${detail || '브리핑 작업을 시작하지 못했습니다. 다시 시도해 주세요.'}`)
        return
      }
      // 결과는 폴링이 받는다 (아래 jobQ). 여기서는 잡 번호만 기억한다.
      marketSession.set(SK_JOB, job_id)
      setJobId(job_id)
    },
    // 서버가 준 사유(detail)를 먼저 쓴다. e.message 는 "Request failed with status
    // code 500" 이라 무엇을 기다려야 하는지 알려 주지 않는다 — 브리핑은 기준일
    // 종가가 아직 수집되지 않았으면 그 사실을 detail 로 말한다 (main e0545d3).
    onError: (e: unknown, kind: BriefKind) => {
      failBrief(`오류: ${errorText(e)}`)
      // 장중이 아니라고 거절됐을 수 있다(휴일·마감 직후) — 버튼 노출을 서버 판정으로 바로 맞춘다.
      if (kind === 'intraday') void refetchStatus()
    },
  })

  // 잡 폴링. 진행 중이면 서버가 pct·stage 를 싣는다.
  const jobQ = useQuery({
    queryKey: ['daily-brief-job', jobId],
    queryFn:  () => getReportJob(jobId!),
    // 로그인 복원이 끝난 뒤에만 묻는다. 새로고침 직후에는 Firebase 가 세션을 되살리기
    // 전이라 토큰 없이 나가 401 을 받는다 — 그걸 '상태 확인 실패' 로 읽어 진행 중인
    // 브리핑을 접어 버리면 안 된다.
    enabled:  !!jobId && isAuthed,
    refetchInterval: 2_000,
    refetchIntervalInBackground: true,
    staleTime: 0,
    retry: 1,
  })

  function finishBrief(report: string, newLogs: string[], fileName: string | null) {
    setGenerating(false)
    setWasPending(false)
    setJobId(null)
    setContent(report)
    setLogs(newLogs)
    setFailNote(null)
    setEmptyNote(null)
    setProgress(100)
    if (fileName) { setFile(fileName); marketSession.set(SK_FILE, fileName) }
    marketSession.set(SK_CONTENT, report)
    marketSession.set(SK_LOGS, JSON.stringify(newLogs))
    marketSession.remove(SK_PENDING)
    marketSession.remove(SK_START)
    marketSession.remove(SK_JOB)
    marketSession.remove(SK_KIND)
    histQ.refetch()
  }

  function failBrief(line: string) {
    setGenerating(false)
    setWasPending(false)
    setJobId(null)
    setProgress(0)
    setFailNote(line)
    setEmptyNote(null)
    setLogs(prev => {
      const next = [...prev, line]
      marketSession.set(SK_LOGS, JSON.stringify(next))
      return next
    })
    marketSession.remove(SK_PENDING)
    marketSession.remove(SK_START)
    marketSession.remove(SK_JOB)
    marketSession.remove(SK_KIND)
  }

  /** 보유 종목이 없어 만들 것이 없다 — 생성 상태를 풀고 중립 안내만 남긴다 (실패 아님). */
  function showEmptyBrief(text: string) {
    setGenerating(false)
    setWasPending(false)
    setJobId(null)
    setProgress(0)
    setFailNote(null)
    setEmptyNote({ market, text })
    marketSession.remove(SK_PENDING)
    marketSession.remove(SK_START)
    marketSession.remove(SK_JOB)
    marketSession.remove(SK_KIND)
  }

  useEffect(() => {
    const d = jobQ.data
    if (!d) return
    if (d.status === 'done' && d.result) {
      const r = d.result as {
        report?: string; logs?: string[]; file_path?: string; reused?: boolean; created_at?: string | null
        reused_note?: string | null
      }
      if (typeof r.report === 'string' && r.report) {
        finishBrief(r.report, r.logs?.length ? r.logs : ['완료'], r.file_path ?? null)
        // 장중 브리핑은 재사용 규칙(30분 안)이 달라 서버가 문장을 준다 — 있으면 그것, 없으면 전날 브리핑 문장.
        if (r.reused) {
          setReuseNote({ market, file: r.file_path ?? null, text: reusedNoteText(r.reused_note, reusedBriefText(r.created_at)) })
        }
      } else {
        // 완료라는데 본문이 없다 — 성공으로 보이게 두지 않는다 (§1.3).
        failBrief('오류: 브리핑 결과를 받지 못했습니다. 다시 생성해 주세요.')
      }
    } else if (d.status === 'error') {
      failBrief(`오류: ${d.message || '브리핑을 만들지 못했습니다.'}`)
    } else if (d.status === 'cancelled') {
      failBrief('사용자가 중단했습니다.')
    }
  }, [jobQ.data]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!jobQ.isError) return
    // 잡을 못 찾음(404 — 서버 재시작 등)·네트워크 오류. 기다릴 대상이 없으니 접는다.
    // 서버가 끝까지 만들었다면 기록(문서 아이콘)에 남아 있다.
    failBrief(`오류: 생성 상태를 확인하지 못했습니다 — ${errorText(jobQ.error)}. ` +
              '기록에서 확인하거나 다시 생성해 주세요.')
  }, [jobQ.isError]) // eslint-disable-line react-hooks/exhaustive-deps

  // 본문이 없으면 이 시장의 **최신 브리핑**을 이력에서 불러온다 (lib/briefRestore.ts).
  // 본문은 탭의 sessionStorage 에만 있어, 새 탭·다시 로그인 뒤에는 이력에 있는 브리핑이
  // 패널에서 사라진 것처럼 보였다 (QA 2026-11-30).
  const restoreTried = useRef(false)
  useEffect(() => {
    const name = briefToRestore({
      isAuthed,
      hasContent: !!content,
      busy: generating || !!jobId || wasPending || genMut.isPending || loadingFile,
      hasNotice: !!failNote || !!shownEmptyNote,
      attempted: restoreTried.current,
      history: histData,
    })
    if (!name) return
    restoreTried.current = true
    loadBriefFile(name, { userPicked: false })
  }, [isAuthed, content, generating, jobId, wasPending, failNote, shownEmptyNote, histData]) // eslint-disable-line react-hooks/exhaustive-deps

  const downloadPDF = async () => {
    if (!content) return
    setPdfBusy(true)
    try {
      const [jspdfMod, h2cMod] = await Promise.all([import('jspdf'), import('html2canvas')])
      const JsPDF       = (jspdfMod as any).jsPDF ?? (jspdfMod as any).default
      const html2canvas = (h2cMod as any).default ?? h2cMod

      const dateStr  = new Date().toLocaleDateString('ko-KR', { year: 'numeric', month: 'long', day: 'numeric' })
      // 제목은 사람의 말로 — 예전에는 파일명(daily_brief_20261122_2352)이 그대로 찍혔다 (Q-26).
      // 종류(전날·장중)는 보고 있는 파일 이름에서 — 장중 브리핑 PDF 가 '전날 브리핑' 으로 찍히면 안 된다.
      const shownKind = briefKindOf(file)
      const titleStr = [briefKindLabel(shownKind), MARKETS[market].label, (file && reportStamp(file)) || dateStr].join(' · ')

      const wrap = document.createElement('div')
      wrap.style.cssText = 'position:fixed;top:0;left:0;width:800px;background:#fff;z-index:-9999;pointer-events:none'
      wrap.innerHTML = `
        <div style="background:#0f2044;padding:24px 40px 20px;">
          <div style="font-size:9px;letter-spacing:4px;color:#93c5fd;font-weight:700;margin-bottom:6px">ZOOPZOOP</div>
          <div style="font-size:22px;font-weight:900;color:#ffffff;line-height:1.2">${titleStr}</div>
          <div style="font-size:11px;color:#bfdbfe;margin-top:6px">${dateStr} · ZOOPZOOP Alpha Terminal</div>
        </div>
        <div id="pfp-pdf-body" style="padding:32px 40px 48px;color:#111827;font-family:'Helvetica Neue',Arial,sans-serif;font-size:13.5px;line-height:1.75;"></div>
      `
      document.body.appendChild(wrap)
      const body = wrap.querySelector('#pfp-pdf-body')!
      body.innerHTML = contentRef.current?.innerHTML ?? content.replace(/\n/g, '<br/>')

      const overrideStyle = document.createElement('style')
      overrideStyle.id = 'pfp-pdf-override'
      overrideStyle.textContent = `
        #pfp-pdf-body *          { color:#111827!important; background:transparent!important; border-color:#d1d5db!important; }
        #pfp-pdf-body h1         { font-size:20px!important; font-weight:900!important; color:#0f2044!important; border-bottom:2px solid #0f2044!important; padding-bottom:8px!important; margin:0 0 16px!important; }
        #pfp-pdf-body h2         { font-size:16px!important; font-weight:700!important; color:#1e3a5f!important; margin:20px 0 8px!important; }
        #pfp-pdf-body h3         { font-size:14px!important; font-weight:700!important; color:#374151!important; margin:14px 0 6px!important; }
        #pfp-pdf-body p          { margin:0 0 10px!important; }
        #pfp-pdf-body ul,#pfp-pdf-body ol { padding-left:20px!important; margin:0 0 10px!important; }
        #pfp-pdf-body li         { margin-bottom:3px!important; }
        #pfp-pdf-body strong     { color:#111827!important; font-weight:700!important; }
        #pfp-pdf-body code       { background:#f3f4f6!important; color:#1d4ed8!important; padding:1px 5px!important; border-radius:3px!important; font-size:12px!important; }
        #pfp-pdf-body blockquote { border-left:3px solid #1e3a5f!important; padding-left:12px!important; color:#6b7280!important; margin:8px 0!important; }
        #pfp-pdf-body hr         { border:none!important; border-top:1px solid #d1d5db!important; margin:12px 0!important; }
        #pfp-pdf-body table      { width:100%!important; border-collapse:collapse!important; font-size:12px!important; }
        #pfp-pdf-body th         { background:#f9fafb!important; color:#374151!important; border:1px solid #e5e7eb!important; padding:6px 8px!important; font-weight:600!important; }
        #pfp-pdf-body td         { color:#4b5563!important; border:1px solid #e5e7eb!important; padding:6px 8px!important; }
        #pfp-pdf-body a          { color:${PDF_LINK_COLOR}!important; text-decoration:underline!important; }
      `
      document.head.appendChild(overrideStyle)
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))
      // 뉴스 링크 위치 — 캡처 직전 레이아웃에서 잰다. 이미지 PDF 위에 링크 주석으로 얹는다 (lib/pdfLinks).
      const wrapRect  = wrap.getBoundingClientRect()
      const linkRects = collectLinkRects(body, wrapRect)

      const canvas = await html2canvas(wrap, { scale: 2, backgroundColor: '#ffffff', useCORS: true, logging: false, windowWidth: 800 })
      document.body.removeChild(wrap)
      document.head.removeChild(overrideStyle)

      const pdf     = new JsPDF('p', 'mm', 'a4')
      const pageW   = pdf.internal.pageSize.getWidth()
      const pageH   = pdf.internal.pageSize.getHeight()
      const pxPerMm = canvas.width / pageW
      const slicePx = pageH * pxPerMm

      let srcY = 0, page = 0
      while (srcY < canvas.height) {
        const rowH  = Math.min(slicePx, canvas.height - srcY)
        const slice = document.createElement('canvas')
        slice.width = canvas.width; slice.height = rowH
        const ctx = slice.getContext('2d')!
        ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, slice.width, slice.height)
        ctx.drawImage(canvas, 0, -srcY, canvas.width, canvas.height)
        if (page > 0) pdf.addPage()
        pdf.addImage(slice.toDataURL('image/jpeg', 0.92), 'JPEG', 0, 0, pageW, rowH / pxPerMm)
        srcY += slicePx; page++
      }
      // html2canvas 는 글자를 DOM 보다 아래에 그린다 — 링크 상자를 그려진 링크 글자에 맞춘 뒤 얹는다.
      const cssToCanvas = canvas.width / wrapRect.width
      const inkRects = snapLinkRectsToInk(linkRects, canvas, cssToCanvas)
      for (const b of pdfLinkBoxes(inkRects, { cssToCanvas, pxPerMm, slicePx, pageCount: page })) {
        pdf.setPage(b.page + 1)
        pdf.link(b.x, b.y, b.w, b.h, { url: b.url })
      }
      // 파일 이름에 시장을 넣는다 — 미·한 브리핑이 둘 다 daily_brief_20261122_2352.pdf 였다 (Q-26).
      // 날짜는 브리핑 파일의 시각, 없으면 로컬 날짜 (toISOString 은 UTC 라 한국 오전에 어제가 된다).
      pdf.save(pdfFileName(briefPdfKind(shownKind), market, (file && reportStampRaw(file)) || localDateStamp()))
    } catch (err) {
      console.error('[PDF]', err)
      setPdfError('PDF 생성 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.')
    } finally {
      setPdfBusy(false)
    }
  }

  const isActivelyGenerating = generating || !!jobId || (wasPending && !content)
  const showIntradayBtn = intradayOpen || (isActivelyGenerating && genKind === 'intraday')
  // 서버가 알려 준 실제 진행 — 없으면(잡 시작 전·옛 세션) 경과 시간 기반 표시.
  const serverPct   = jobQ.data?.status === 'pending' ? jobQ.data.pct : undefined
  const serverStage = jobQ.data?.status === 'pending' ? jobQ.data.stage : undefined

  /** 진행 표시를 접고 '생성 중' 상태를 완전히 푼다. */
  const clearPending = (note?: string) => {
    const id = jobId
    setGenerating(false)
    setWasPending(false)
    setJobId(null)
    setProgress(0)
    setElapsedMs(0)
    marketSession.remove(SK_PENDING)
    marketSession.remove(SK_START)
    marketSession.remove(SK_JOB)
    marketSession.remove(SK_KIND)
    // 시간 초과·사용자 중단도 결과 없이 끝난 이유다 — 같은 자리에 보여 준다.
    const noteFail = (line: string) => {
      setFailNote(line)
      setLogs(prev => {
        const next = [...prev, line]
        marketSession.set(SK_LOGS, JSON.stringify(next))
        return next
      })
    }
    if (note) noteFail(note)
    // 서버 잡도 멈춘다 — 화면만 접으면 서버는 끝까지 만들어 기록에 저장한다.
    // 응답은 lib/jobCancel.ts 의 규칙으로 읽는다: 'cancelled'(고친 서버)와 'pending'(옛 서버)은
    // 멈춘 것, 'done' 은 취소가 닿기 전에 이미 다 만든 것이라 결과를 버리지 않고 받는다.
    // 요청 자체가 실패하면 멈췄다고 말하지 않는다 — 서버는 계속 만들 수 있다 (§2.3).
    // 예전에는 `.catch(() => {})` 라 실패가 아무 흔적 없이 '중단됨' 으로 보였다.
    if (id) {
      cancelReportJob(id).then(res => {
        if (cancelOutcome(res) !== 'finished') return
        getReportJob(id).then(d => {
          const r = d.result as { report?: string; logs?: string[]; file_path?: string } | undefined
          if (d.status === 'done' && typeof r?.report === 'string' && r.report) {
            finishBrief(r.report, r.logs?.length ? r.logs : ['완료'], r.file_path ?? null)
          }
        }).catch(e => console.warn('[brief] 끝난 잡의 결과를 받지 못했습니다', e))
      }).catch(e => {
        if (cancelErrorOutcome(e) === 'unconfirmed') {
          noteFail('중단 요청을 확인하지 못했습니다. 브리핑이 끝까지 만들어지면 기록(문서 아이콘)에 남습니다.')
        }
      })
    }
  }

  useEffect(() => {
    if (!isActivelyGenerating) return
    const startMs = parseInt(marketSession.get(SK_START) || String(Date.now()), 10)
    // 서버 진행률이 오기 전(잡 시작 요청 중)에만 쓰는 대략값.
    const MAX_MS  = 60_000
    const tick = () => {
      const ms = Date.now() - startMs
      // 상한을 넘겼으면 응답이 오지 않은 것이다. 95% 에 붙박이로 두지 않는다.
      if (ms > BRIEF_TIMEOUT_MS) {
        clearPending('오래 걸려 중단했습니다. 기록에서 확인하거나 다시 시도해 주세요.')
        return
      }
      setElapsedMs(ms)
      setProgress(Math.min(95, (ms / MAX_MS) * 100))
    }
    tick()
    const id = setInterval(tick, 500)
    return () => clearInterval(id)
  }, [isActivelyGenerating])

  // 단계 표시는 서버가 알려 준 실제 단계다. 예전에는 경과 시간으로 흉내 냈는데
  // (10초·30초에 다음 단계), 종목 수에 따라 걸리는 시간이 달라 맞지 않았다.
  const displayLogs = isActivelyGenerating
    ? [serverStage ?? (jobId ? '서버 응답 기다리는 중...' : `${briefKindLabel(genKind)} 생성 요청 중...`)]
    : logs
  const shownProgress = isActivelyGenerating && serverPct != null ? serverPct : progress

  return (
    <div className="flex flex-col h-full overflow-hidden">
      <ConfirmDialog
        open={!!pdfError}
        alert
        tone="danger"
        title="PDF를 만들지 못했습니다"
        message={pdfError}
        confirmText="확인"
        onConfirm={() => setPdfError('')}
        onCancel={() => setPdfError('')}
      />
      <div className="flex-shrink-0 flex gap-2 p-3 border-b border-[#1e2d40]">
        {/* 두 버튼 글자는 서로 달라야 한다 — 예전 '브리핑 생성' 은 장중 브리핑 옆에서 어느 것인지
            알 수 없다. 한 번에 하나만 돈다: 도는 동안 둘 다 잠기고, 도는 쪽에만 '생성 중…'.
            패널 폭이 데스크톱에서도 약 340px 라(휴대폰 390px) 두 버튼이 나란히 있으면 PDF 는 아이콘만
            두고, '중단' 은 아래 진행 표시로 옮겼다 — 이 줄에 다섯 개를 넣으면 두 버튼 글자가 잘렸다. */}
        <button onClick={() => genMut.mutate('daily')} disabled={isActivelyGenerating}
          data-testid="brief-gen-daily"
          className="btn-primary flex-1 min-w-0 gap-1.5 px-2 py-2 text-[11px] whitespace-nowrap">
          {/* 두 버튼이 나란히 있으면 아이콘을 뺀다 — 데스크톱 패널(약 340px)에서 아이콘까지 넣으면 '전날 …' 로 잘렸다. */}
          {!showIntradayBtn && <Play className="w-3.5 h-3.5 flex-shrink-0" />}
          <span className="truncate">{isActivelyGenerating && genKind === 'daily' ? '생성 중…' : '전날 브리핑'}</span>
        </button>
        {/* 장중 브리핑 — 지금 시장의 정규장일 때만 (위 statusQ). 장중 브리핑을 만드는 중이면 그 사이
            장이 닫혀도 '생성 중…' 이 사라지지 않게 남긴다. */}
        {showIntradayBtn && (
          <button onClick={() => genMut.mutate('intraday')} disabled={isActivelyGenerating}
            data-testid="brief-gen-intraday"
            title="지금 장중의 보유 종목 등락·뉴스와 그 이유를 정리합니다 (정규장 시간에만)"
            className="btn-primary flex-1 min-w-0 gap-1.5 px-2 py-2 text-[11px] whitespace-nowrap">
            <span className="truncate">{isActivelyGenerating && genKind === 'intraday' ? '생성 중…' : '장중 브리핑'}</span>
          </button>
        )}
        <button onClick={downloadPDF} disabled={!shownContent || pdfBusy} title="PDF로 다운로드" aria-label="PDF로 다운로드"
          className={cn('btn-secondary py-2 text-[11px] font-bold flex-shrink-0', showIntradayBtn ? 'px-2.5' : 'px-3')}>
          {pdfBusy
            ? <span className="w-3.5 h-3.5 border-2 border-current border-t-transparent rounded-full animate-spin" />
            : <Download className="w-3.5 h-3.5" />}
          {!showIntradayBtn && <span>PDF</span>}
        </button>
        <button onClick={() => setShowHist(h => !h)} aria-label="지난 브리핑 기록" title="지난 브리핑 기록"
          className={cn('btn-secondary py-2 flex-shrink-0', showIntradayBtn ? 'px-2.5' : 'px-3', showHist && 'bg-[#1e2d40]')}>
          <FileText className="w-4 h-4" />
        </button>
      </div>

      {showHist && (
        <div className="flex-shrink-0 max-h-40 overflow-y-auto border-b border-[#1e2d40] bg-[#060b14]">
          {(histData || []).map(f => (
            <button key={f.name}
              onClick={() => {
                setFailNote(null)
                loadBriefFile(f.name, { userPicked: true }); setShowHist(false)
                setWasPending(false); marketSession.remove(SK_PENDING)
              }}
              title={f.name}
              className={cn('w-full text-left px-3 py-2 text-[12px] border-b border-[#0f172a] truncate transition-colors',
                file === f.name ? 'text-[#10b981] font-bold bg-[#0f172a]' : 'text-[#94a3b8] hover:text-[#cbd5e1] hover:bg-[#0a1020]'
              )}>
              {/* 서버 제목 → 없으면 파일명 해석 ("전날 브리핑 · 2026.11.22 23:52"). 예전에는
                  daily_brief_….md 원시 파일명이 그대로 보였다 (ISSUES Q-26). 원래 이름은 툴팁에. */}
              {/* 전날·장중이 최신순으로 섞여 온다. 서버 제목에도 종류가 들어 있지만 줄이 잘리면 안 보여
                  장중에만 앞에 작은 표지를 붙인다. */}
              {briefKindOf(f) === 'intraday' && (
                <span data-testid="brief-hist-intraday" className="badge mr-1.5 px-1 py-0 text-[9px] align-[1px]">장중</span>
              )}
              {intradayFallbackTitle(f) ?? historyRowTitle({ name: f.name, title: f.title })}
            </button>
          ))}
        </div>
      )}

      {isActivelyGenerating && (
        <div className="flex-shrink-0 border-b border-[#1e2d40] px-3 py-2.5 space-y-1.5 bg-[#060b14]">
          <div className="flex items-start gap-2">
            <div className="flex-1 min-w-0 space-y-1.5">
              {displayLogs.map((l, i) => (
                <div key={i} className="text-[12px] text-[#10b981] font-mono flex items-center gap-2">
                  <ChevronRight className="w-3.5 h-3.5 flex-shrink-0" />{l}
                </div>
              ))}
            </div>
            {/* 생성 중에는 언제든 접을 수 있어야 한다. 진행 표시가 응답을 기다리는
                동안 화면이 잠기면, 요청이 유실됐을 때 사용자가 할 수 있는 일이 없다. */}
            <button onClick={() => clearPending('사용자가 중단했습니다.')}
              title="진행 표시 중단"
              className="btn-danger flex-shrink-0 px-3 py-1 text-[11px]">
              중단
            </button>
          </div>
          <div className="flex items-center gap-2 pt-0.5">
            <span className="w-2 h-2 rounded-full bg-[#10b981] animate-pulse flex-shrink-0" />
            <span className="text-[11px] text-[#94a3b8]">
              {wasPending && !generating && !jobId
                ? '백그라운드 생성 중… (잠시 후 자동 완료)'
                : '보유 종목 수에 따라 1~3분 걸릴 수 있습니다'}
            </span>
          </div>
          {/* 진행률 막대 */}
          <div className="pt-1 space-y-1">
            <div className="h-1.5 bg-[#1e2d40] rounded-full overflow-hidden">
              <div
                className="h-full bg-[#10b981] rounded-full transition-all duration-500"
                style={{ width: `${shownProgress}%` }}
              />
            </div>
            <div className="flex justify-between">
              <span className="text-[10px] text-[#94a3b8]">분석 진행 중</span>
              <span className="text-[10px] text-[#10b981] font-mono tabular-nums">{Math.round(shownProgress)}%</span>
            </div>
          </div>
          {/* 금융 용어 캐러셀 */}
          <FinancialTips />
        </div>
      )}

      <div className="flex-1 overflow-y-auto">
        {!shownContent && !isActivelyGenerating && (
          <div className="flex flex-col items-center justify-center h-full gap-3 p-5 text-center">
            {isAuthed && loadingFile ? (
              // 지난 브리핑을 받는 중 — 그동안 '생성 버튼을 눌러…' 를 띄우면 없는 것처럼 보인다.
              <div data-testid="brief-loading" className="flex flex-col items-center gap-2">
                <span className="w-5 h-5 border-2 border-[#10b981] border-t-transparent rounded-full animate-spin" />
                <p className="text-[12px] text-[#94a3b8]">지난 브리핑을 불러오는 중…</p>
              </div>
            ) : isAuthed && shownEmptyNote ? (
              // 빈 포트폴리오 — 실패 색(빨강)·'만들지 못했습니다' 를 쓰지 않는다 (QA 2026-11-25).
              // 모양은 같은 화면의 EmptyHoldings 와 맞춘다 (중립 회색 + 무엇을 하면 되는지).
              <div data-testid="brief-empty" className="flex flex-col items-center gap-2">
                <Briefcase className="w-12 h-12 text-[#64748b]/40" />
                <p className="text-sm text-[#94a3b8] leading-relaxed">브리핑할 보유 종목이 없습니다</p>
                <p className="text-[12px] text-[#64748b] leading-relaxed whitespace-pre-wrap break-words">
                  {shownEmptyNote}
                </p>
                <p className="text-[11px] text-[#64748b] leading-relaxed">
                  포트폴리오 패널에서 종목을 등록하거나 매수 기록을 넣으면 브리핑을 만들 수 있습니다.
                </p>
              </div>
            ) : (
            <>
            <FileText className="w-12 h-12 text-[#64748b]/40" />
            {isAuthed && failNote ? (
              <>
                <p className="text-sm text-[#ef4444] leading-relaxed">브리핑을 만들지 못했습니다</p>
                <p className="text-[12px] text-[#cbd5e1] leading-relaxed whitespace-pre-wrap break-words">
                  {failNote.replace(/^오류:\s*/, '')}
                </p>
              </>
            ) : (
              <p className="text-sm text-[#94a3b8] leading-relaxed">
                {showIntradayBtn
                  ? <>전날·장중 브리핑 버튼을 눌러<br/>AI 브리핑을 생성하세요</>
                  : <>전날 브리핑 버튼을 눌러<br/>AI 데일리 브리핑을 생성하세요</>}
              </p>
            )}
            </>
            )}
          </div>
        )}
        {shownContent && !isActivelyGenerating && reuseNote && reuseNote.market === market && reuseNote.file === file && (
          <div data-testid="brief-reused" className="mx-4 mt-3 px-3 py-2 rounded border border-[#1e2d40] bg-[#060b14] text-[11px] text-[#94a3b8] leading-relaxed">
            {reuseNote.text}
          </div>
        )}
        {shownContent && !isActivelyGenerating && (
          <div ref={contentRef} className="p-4 brief-md">
            {/* 뉴스 제목 링크(서버가 수집한 기사 URL 로만 건다)는 새 탭으로 연다 — 같은 탭이면
                브리핑을 잃는다. http(s) 가 아닌 링크·이미지는 그리지 않는다 (lib/briefLinks). */}
            <ReactMarkdown components={BRIEF_MD_COMPONENTS} urlTransform={briefUrlTransform}>{shownContent}</ReactMarkdown>
            {/* 2026-10 이전에 만든 브리핑에는 AI 생성물 표기가 없다. 기록에서 열어도
                끝에 표기가 나오게 보충한다 (PDF 는 이 영역을 그대로 캡처한다).
                판정은 **마지막 줄**로 한다 — 본문(LLM 이 쓴 시장 상황·뉴스 요약)에
                같은 단어가 있다고 표기를 생략하면 안 된다. */}
            {!endsWithAiLabel(shownContent) && (
              <AiGeneratedNote text={AI_LABEL_BRIEF} className="mt-3" />
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// ── Main ──────────────────────────────────────────────────────────────────────
const BOT_TABS   = ['실적/배당', '시장지표']
const RIGHT_TABS = ['브리핑', 'AI 피드백', '뉴스']   // '브리핑' 탭 안에 전날·장중 두 버튼 (2026-12-07)

export default function AlphaTerminal() {
  const names = useTickerNames()
  const market = useMarket()
  const qc = useQueryClient()
  const [botTab,       setBotTab]       = useState(0)
  const [rightTab,     setRightTab]     = useState(0)
  // 모바일 전용 — 브리핑·피드백·뉴스 패널을 기본은 접어 두고(배너만), 배너를
  // 누르면 전체화면으로 연다. 데스크탑은 이 값과 무관하게 항상 인라인으로 보인다.
  const [rightPanelOpen, setRightPanelOpen] = useState(false)
  // 휴대폰 로그인 안내 카드를 본문 흐름 맨 앞에 둘지 (AuthOverlay 가 카드를 숨기는 조건과 같다).
  const { isAuthed: authed, loading: authLoading } = useAuth()
  const showMobileAuthCard = !authLoading && !authed
  // 카드 자리는 로그인 확인 전에도 잡아 둔다 — 이 브라우저에 로그인 흔적(lib/authHint)이 없으면 비로그인일
  // 가능성이 높다. 확인이 끝난 뒤 152px 카드가 끼어들면 아래 전체가 밀렸다 (모바일 CLS 측정 2026-12-04).
  // 카드 자체는 AuthOverlay 가 확인이 끝난 뒤에만 그린다 — 여기서는 빈 자리만.
  const [guessAnon] = useState(() => {
    const stores: ReadableStore[] = []
    try { stores.push(window.localStorage) } catch { /* 저장소 접근 불가 */ }
    try { stores.push(window.sessionStorage) } catch { /* 저장소 접근 불가 */ }
    return !likelySignedIn(stores)
  })
  const reserveMobileAuthCard = showMobileAuthCard || (authLoading && guessAnon)
  // 휴대폰에서 패널을 여는 자리는 오른쪽 가장자리의 탭이다 (BriefEdgeTab — 아래 RIGHT PANEL 앞).
  // 가로로 눕힌 휴대폰(폭 768 이상·키 500 이하·터치 — 아이폰 13 844×390)은 `md:` 가 켜져 데스크탑의
  // 높이 고정 배치가 됐다. 차트·보유 표가 높이 134px 짜리 안쪽 스크롤 칸에 갇혀 첫 화면에 안 보였고
  // 지표 줄은 '1MON…' 에서 잘렸다 (모바일 최종 점검). 이 화면에서는 휴대폰 흐름 배치(페이지 전체 스크롤,
  // 높이 고정·안쪽 스크롤 없음)를 쓴다. 배치를 가르는 클래스만 고른다 — 마우스 화면은 예전 그대로다.
  // 본문 구역 순서(m-order-*)는 styles/mobile.css 의 같은 조건 블록이 맞춘다.
  const shortWide = useShortWideTouch()
  // 휴대폰 지표 칸 '상세보기' — 펼침 여부는 이 탭(세션) 동안만 기억한다. 저장소를 못 쓰면 접힌 채로 시작.
  const narrow = useIsMobile()
  const [metricsMore, setMetricsMore] = useState<boolean>(() => {
    try { return sessionStorage.getItem(SK_METRICS_MORE) === '1' } catch { return false }
  })
  const toggleMetricsMore = useCallback(() => {
    setMetricsMore(v => {
      const next = !v
      try { sessionStorage.setItem(SK_METRICS_MORE, next ? '1' : '0') } catch { /* 저장 못 해도 화면은 동작 */ }
      return next
    })
  }, [])

  // ── 우측 패널(브리핑·피드백·뉴스) 폭 — 드래그로 조절, 값은 기억해 둔다.
  // 인라인 style 로 CSS 변수만 세팅하고 실제 width 는 Tailwind 클래스
  // (md:w-[var(--right-panel-w)])가 md 이상에서만 적용하므로, 모바일에서는
  // 이 값과 무관하게 항상 w-full 이다 — JS 로 화면폭을 따로 판별할 필요가 없다.
  const [rightPanelW, setRightPanelW] = useState<number>(() => {
    try {
      const s = Number(localStorage.getItem('pfp_right_panel_w'))
      return Number.isFinite(s) && s > 0 ? Math.min(720, Math.max(260, s)) : 340
    } catch { return 340 }
  })
  const rightPanelWRef = useRef(rightPanelW)
  useEffect(() => { rightPanelWRef.current = rightPanelW }, [rightPanelW])
  const resizingRef = useRef(false)
  const resizeStartRef = useRef({ x: 0, w: 0 })

  const handlePanelResizeStart = (e: React.PointerEvent) => {
    resizingRef.current = true
    resizeStartRef.current = { x: e.clientX, w: rightPanelW }
  }
  useEffect(() => {
    function onMove(e: PointerEvent) {
      if (!resizingRef.current) return
      // 오른쪽 패널 기준 — 마우스가 왼쪽으로 갈수록(dx<0) 패널이 넓어진다
      const dx = e.clientX - resizeStartRef.current.x
      const next = Math.min(720, Math.max(260, resizeStartRef.current.w - dx))
      setRightPanelW(next)
    }
    function onUp() {
      if (!resizingRef.current) return
      resizingRef.current = false
      try { localStorage.setItem('pfp_right_panel_w', String(rightPanelWRef.current)) } catch {}
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    return () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
  }, [])
  const [tickerModal,  setTickerModal]  = useState<string | null>(null)
  // 상단 종목 검색 — 트레이딩 신호의 입력칸과 같은 훅(lib/useTickerSearch.ts)을 쓴다.
  // 목록이 보이면 Enter 는 목록에서 고르고(pickOnEnter), 목록이 아직 안 왔으면
  // `resolveTickerInput` 이 6자리 코드(→ .KS/.KQ)·정확한 이름을 풀고, 후보만 있으면 목록을
  // 펼쳐 고르게 한다. 예전에는 한국 목록이 오기 전에 Enter 를 치면 친 글자("삼성",
  // "000660")를 그대로 티커로 열어 모달이 "데이터 없음" 을 띄웠다.
  const openTickerModal = useCallback((ticker: string) => setTickerModal(ticker), [])
  const topSearch = useTickerSearch({ onChoose: openTickerModal, clearOnChoose: true, crossMarket: true })

  // 핵심 지표: 60초 주기 (30초는 너무 자주 백엔드 호출). 가격이 움직일 수 없는 시간(장외·주말·휴장)에는
  // 5분 — 판정은 서버의 `prices_can_move`(티커별 게이트, §2.7)를 그대로 쓴다 (`lib/pollInterval.ts`).
  // 아래 보유 상세도 같은 간격을 따른다. 시장 스냅샷은 따르지 않는다 (그 자리 주석).
  // 개인 데이터 쿼리 — 비로그인이면 서버를 부르지 않고(어차피 401) 예시 데이터를
  // 돌려준다. 화면은 정상적으로 그려지고 LockedPreview 가 그 위에 흐림을 씌운다.
  const metricsQ  = usePortfolioQuery(['portfolio-metrics'], getPortfolioMetrics, demoMetrics(),        { refetchInterval: (q) => portfolioPollMs(q.state.data), staleTime: 55_000 })
  const pollMs    = portfolioPollMs(metricsQ.data)
  // 에쿼티 커브/섹터: 5분 캐시 (자주 변하지 않음)
  const curveQ    = usePortfolioQuery(['equity-curve'],      getEquityCurve,      demoEquityCurve(),  { staleTime: 300_000 })
  // 보유 종목 상세: 60초 (현재가 업데이트용) — 가격이 움직일 수 없으면 5분 (pollMs)
  const holdQ     = usePortfolioQuery(['holdings-detail'],   getHoldingsDetail,   demoHoldingsDetail(), { refetchInterval: pollMs, staleTime: 55_000 })
  // 직전 값을 잠깐 보여 주는 것은 **같은 시장일 때만** — 키에 시장이 들어가 시장이 바뀌면
  // 직전 값은 다른 시장의 보유다.
  const rawHoldQ  = usePortfolioQuery(['holdings-raw'],      getHoldings,         demoHoldingsRaw(),  { staleTime: 300_000,
    placeholderData: (prev: any, prevQuery: any) => (prevQuery?.queryKey?.includes(market) ? prev : undefined) })
  const sectorQ   = usePortfolioQuery(['sector-weights'],    getSectorWeights,    demoSectorWeights(), { staleTime: 300_000 })
  // 시장 단위 조회는 키에 시장을 넣는다 (§2.1) — 시장이 메모리에서만 바뀌는 경로(로그인 응답의
  // 기본 시장)에서 키가 같으면 다른 시장의 응답이 그대로 그려진다 (검증 2026-11-30: 한국 탭에
  // 미국 10년물이 '국고채 10Y 4.850%' 로). 개인 조회는 usePortfolioQuery(→ useDemoQuery)가 붙인다.
  const sectorTableQ = useQuery({ queryKey: ['sector-table', market], queryFn: getMarketSectors,   staleTime: 300_000, refetchInterval: 300_000 })
  // 시장 스냅샷: 60초 주기 (마커 바 업데이트). 보유 종목의 `prices_can_move` 를 따르지 않는다 — 마퀴는 시장과
  // 무관한 전역 목록(미국·한국·일본 지수 · BTC · 환율 · WTI)이라, 한국 화면의 밤(미국 정규장)이나 주말(BTC)에도
  // 움직인다 (§2.7). 서버도 공용 60초 실시간가 캐시에서 주므로 늦춰도 아낄 것이 거의 없다.
  const snapQ     = useQuery({ queryKey: ['market-snapshot', market], queryFn: getMarketSnapshot,      refetchInterval: 60_000,  staleTime: 55_000 })
  const macroQ    = useQuery({ queryKey: ['macro-data', market], queryFn: getMacroData,           staleTime: 600_000 })
  const holdTickers = Object.keys(rawHoldQ.data || {}).join(',')
  // analyst-feedback(LLM): AI Feed 탭 활성 시에만 요청 (느린 LLM 호출 — 페이지 로드에서 제외)
  const feedbackQ = usePortfolioQuery(
    ['analyst-feedback'],
    () => getAnalystFeedback(m ? {
      vix: m.vix,
      portfolio_beta: m.portfolio_beta,
      today_chg_pct: m.today_change_pct,
    } : undefined),
    demoAnalystFeedback(),
    { staleTime: 300_000, enabled: rightTab === 1 && !!holdTickers },
  )

  // 뉴스: 탭 안의 NewsPanel 이 갈래(시장·매크로 / 종목)별로, 그 탭이 열렸을 때만 요청한다
  // 실적/배당: Earnings 탭 활성 시에만 요청 (병렬화했지만 여전히 yfinance N개 호출)
  const earningsQ = usePortfolioQuery(
    ['earnings', holdTickers],
    () => getEarnings(holdTickers.split(',').filter(Boolean)),
    demoEarnings(),
    { enabled: !!holdTickers && botTab === 0, staleTime: 3600_000 },
  )

  const m = metricsQ.data

  // 모바일에서는 화면 높이에 가두지 않는다. h-full + overflow-hidden 이면
  // 내용이 잘려 나가고, 잘린 만큼은 스크롤할 대상 자체가 사라져 페이지가
  // 아예 안 내려간다 — 실제로 그렇게 막혀 있었다.
  // 데스크탑은 기존대로 화면에 맞추고 패널별로 스크롤한다.
  return (
    <div className={cn('flex flex-col bg-[#0b0f1a]', !shortWide && 'md:h-full md:overflow-hidden')}>
      {/* 화면 이름 — 보이는 제목 줄이 없는 화면이라 읽기 도구·검색 로봇용으로만 둔다(하단 탭의 이름과 같다).
          정적 본문(dist/terminal.html, lib/seoContent.ts)의 h1 도 같은 말이다. */}
      <h1 className="sr-only">포트폴리오</h1>

      {/* ── Ticker Detail Modal ── */}
      {tickerModal && (
        <TickerDetailModal
          initialTicker={tickerModal}
          onClose={() => setTickerModal(null)}
        />
      )}

      {/* ── Metrics bar ── */}
      {/* 모바일: 지표 줄과 시계를 세로로 쌓되 각자 제 높이만 쓴다.
          items-stretch 를 그대로 두면 한 줄이 통째로 늘어나 헤더만 193px 을 먹었다. */}
      <div data-tour="metrics" className={cn('flex-shrink-0 bg-[#060b14] border-b border-[#1e2d40] flex flex-col', !shortWide && 'md:flex-row md:items-stretch')}>
        {/* 휴대폰은 옆으로 밀지 않는다 (아래 격자) — overflow-x-auto 를 md 에만 둔다. 그대로 두면
            mobile.css 의 지표 띠 규칙(오른쪽 끝 흐림)이 격자의 오른쪽 열을 지운다. */}
        <div className={cn('flex flex-1 min-w-0', !shortWide && 'md:overflow-x-auto')}>
          {/* 실패를 '0원 포트폴리오'로 위장하지 않는다 — 조회 실패와 빈 포트폴리오는 다르다.
              빈 포트폴리오는 **응답**에서 읽는다(`is_empty`). 예전에는 400 을 보고
              판단했는데, 그건 서버가 정상 상태를 오류라고 부르는 동안만 맞았다. */}
          {!metricsQ.isError && metricsQ.data?.is_empty && <EmptyHoldings compact />}
          {metricsQ.isError && (
            <div className="flex items-center gap-2 px-4 py-2 text-xs text-[#ef4444]">
              <span>지표를 불러오지 못했습니다</span>
              <button onClick={() => metricsQ.refetch()}
                className="btn-secondary px-2 py-0.5">
                재시도
              </button>
            </div>
          )}
          {/* 높이는 값이 들어온 지표 줄과 맞춘다 (휴대폰 세 칸 + '상세보기' 142.6px, 데스크탑 84.7px 실측) —
              한 줄짜리 안내였을 때는 값이 도착하는 순간 아래 전체가 100px 넘게 밀렸다 (모바일 CLS 0.4~1.0). */}
          {!metricsQ.isError && metricsQ.isLoading && (
            <div className="px-4 py-2 text-xs text-[#64748b] min-h-[142.6px] md:min-h-[84.7px]" aria-busy="true">지표 불러오는 중...</div>
          )}
          {/* `!m.is_empty` 가 필요하다. 빈 포트폴리오의 holdings_value 는 **0 이고
              그건 참이라서** `typeof === 'number'` 를 그대로 통과한다 — 빼면
              EmptyHoldings 와 0원 지표 바가 함께 뜬다. */}
          {!metricsQ.isError && m && !m.is_empty && typeof m.holdings_value === 'number' && (
            <LockedPreview silent>
            {/* 휴대폰은 6열 격자 — 옆으로 밀지 않는다. grid-cols-[…] 로 쓴다 — mobile.css 가 grid-cols-6 을
                2열(380px 이하 1열)로 바꾼다. 가로 휴대폰은 4열 두 줄 — 6열 세 줄은 키 390px 화면의 절반(210px)을 먹었다. */}
            {/* 휴대폰(767px 이하): 처음에는 보유 평가액 · 실현 손익 · 1DAY 세 칸만, **한 줄에** (운영자 요청 2026-12-02 —
                예전 두 줄). 칸이 약 98px 이라 긴 금액은 글자를 줄이고, 그래도 안 들어가면 축약 금액으로 (Pill fit).
                나머지 다섯 칸(1WEEK · 1MONTH ·
                보유 종목 수익 · 베타 · 변동성)은 아래 '상세보기' 로 펼친다 (운영자 요청 2026-12-02: 지표 칸이 첫 화면을
                너무 많이 먹었다). 펼침은 grid-template-rows 0fr↔1fr 전환(높이)과 불투명도로 움직인다.
                데스크탑(md 이상)과 가로 휴대폰(shortWide)은 예전 그대로 한 줄 — 감싼 상자들이 display:contents 가 되고
                칸 순서는 md:order-N 이 예전 순서(보유 평가액·1DAY·1WEEK·1MONTH·보유 종목 수익·실현 손익·베타·변동성)로 놓는다.
                포트폴리오 v2(2026-12-03): 현금이 없어져 '총 자산' 이 '보유 평가액' 이 됐고, 나머지도 전부 보유 종목 기준이다. */}
            <div className={cn('w-full px-3 py-2.5', shortWide ? 'grid grid-cols-[repeat(4,minmax(0,1fr))] gap-1.5'
              : 'flex flex-col gap-1.5 md:flex-row md:w-auto md:items-stretch md:gap-0 md:p-0')}>
              {/* 보유 평가액은 되도록 축약하지 않는다. formatCompact 는 ₩1,235만 / $1.23M 처럼
                  끊어 원·센트 단위가 사라지는데, 내 평가액은 반올림된 값이
                  아니라 실제 금액으로 보여야 한다. 휴대폰 한 줄 세 칸에서 글자를 최소(11px)로
                  줄여도 안 들어갈 때만 축약하고, 원래 금액은 값의 title 로 남긴다. */}
              <div className={shortWide ? 'contents' : 'grid grid-cols-[repeat(3,minmax(0,1fr))] gap-1.5 md:contents'}>
              <Pill phone={shortWide} fit={narrow && !shortWide} label="보유 평가액" value={formatPrice(m.holdings_value)}
                    compactValue={formatCompact(m.holdings_value)} className="md:order-1"
                    title={HOLDINGS_VALUE_HELP} />
              {/* 값은 **금액**이다. 옆 칸들이 전부 보유 종목 기준 비율인데
                  realized_pnl_pct 의 분모는 '매도된 주식의 취득원가' 라, 나란히
                  놓으면 읽는 사람이 같은 기준으로 비교한다. 금액에는 그 혼동이
                  없다. 비율은 툴팁에서 분모와 함께 밝힌다.

                  0 과 '—' 를 색으로도 가른다: chgColor 가 0 을 회색으로 주므로
                  "안 팔았다" 가 초록으로 칠해지지 않는다. */}
              <Pill phone={shortWide} fit={narrow && !shortWide} label="실현 손익" className="md:order-6"
                    value={fmtRealized(m.realized_pnl)} compactValue={fmtRealizedCompact(m.realized_pnl)}
                    color={chgColor(m.realized_pnl)}
                    title={realizedTitle(m)} />
              <Pill phone={shortWide} fit={narrow && !shortWide} className="md:order-2"
                label={m.market_open ? '1Day · LIVE' : m.as_of ? `1Day (${m.as_of.slice(5).replace('-', '/')})` : '1Day'}
                value={fp(m.today_change_pct)}
                color={chgColor(m.today_change_pct)}
                title="오늘(또는 마지막 거래일) 보유 종목 가격이 움직인 만큼의 수익률이에요. 사고판 영향은 빼요." />
              </div>
              <div id="metrics-more" data-testid="metrics-more" data-open={metricsMore ? 'true' : 'false'}
                {...(narrow && !metricsMore ? { inert: '' } : {})}
                className={shortWide ? 'contents' : cn(
                  'grid md:contents transition-[grid-template-rows,opacity] duration-300 ease-out motion-reduce:transition-none',
                  metricsMore ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0 md:opacity-100')}>
                <div className={shortWide ? 'contents' : 'min-h-0 overflow-hidden md:contents'}>
                <div className={shortWide ? 'contents' : 'grid grid-cols-[repeat(6,minmax(0,1fr))] gap-1.5 md:contents'}>
              {/* 기간은 **거래일 수**다 (portfolio_calculator `_perf(5)`·`_perf(21)`). 차트의 '1M' 은
                  달력 한 달이라 둘이 다른 값을 낸다 — 기준을 마우스를 올리면 밝힌다 (QA 2026-11-30). */}
              <Pill phone={shortWide} label="1Week"        value={fp(m.perf_1w)}   color={chgColor(m.perf_1w)} className="col-span-2 md:order-3"
                    title="최근 1주(5거래일) 동안 보유 종목 가격이 움직인 만큼의 수익률이에요. 사고판 영향은 빼요." />
              <Pill phone={shortWide} label="1Month"       value={fp(m.perf_1m)}   color={chgColor(m.perf_1m)} className="col-span-2 md:order-4"
                    title="최근 한 달(21거래일) 동안 보유 종목 가격이 움직인 만큼의 수익률이에요. 사고판 영향은 빼요." />
              {/* 이 칸은 **지금 보유한 종목의 평단가 대비** 수익률이다 (= 종목 수익률 그래프의 마지막 점).
                  실현 손익은 빼고, 언제 샀는지와 무관하다. 기준은 (i) 풀이로 밝힌다 — 휴대폰에는
                  마우스 올림(title)이 없다. */}
              <Pill phone={shortWide} label="보유 종목 수익"  value={fp(m.total_return_pct)}  color={chgColor(m.total_return_pct)} className="col-span-2 md:order-5"
                    info={<InfoTip label="보유 종목 수익 설명" title="보유 종목 수익" testId="info-holding-return">{HOLDING_RETURN_HELP}</InfoTip>}
                    title="지금 들고 있는 종목이 산 값보다 얼마나 올랐는지예요. 팔아서 확정한 손익은 '실현 손익'에 있어요." />
              {/* 라벨은 '베타' 만 쓴다 — 괄호 출처는 사용자 요청으로 뺐다. 서버가
                  시장별 벤치마크로 계산한다는 사실(^GSPC / ^KS11)은 사라지면 안
                  되므로 마우스를 올렸을 때 제목으로 밝힌다. */}
              <Pill phone={shortWide} label="베타" className="col-span-3 md:order-7"
                    title={`보유 종목이 ${m.benchmark_label ?? '기준 지수'}보다 얼마나 크게 움직였는지예요. 1보다 크면 지수보다 크게, 작으면 덜 움직여요.`}
                    value={fn(m.portfolio_beta)} />
              {/* 포트폴리오 v2(2026-12-03, 계약서 5번): 칸의 값은 **보유 종목 변동성**(`volatility_pct`, 보유 종목
                  일별 수익률의 연율 표준편차 %)이다 — 예전에는 그 시장의 변동성 지수(VIX·VKOSPI, `m.vix`)를
                  구간 색(20·30)으로 칠해 보였다. 시장 지수는 이제 AI 피드백 입력만 쓴다. 보유 종목 변동성에는
                  좋고 나쁨의 경계가 없어 색을 칠하지 않는다 (null 은 '—'). */}
              <Pill phone={shortWide} label="변동성" value={fp(m.volatility_pct, 1, false)} className="col-span-3 md:order-8"
                    title="보유 종목 값이 하루하루 얼마나 출렁였는지를 1년 기준으로 나타낸 값이에요. 클수록 오르내림이 커요." />
                </div>
                </div>
              </div>
              {!shortWide && (
                <button type="button" data-testid="metrics-more-toggle"
                  aria-expanded={metricsMore} aria-controls="metrics-more"
                  onClick={toggleMetricsMore}
                  className="btn-secondary md:hidden w-full min-h-[40px] gap-1 py-1.5 text-[13px]">
                  {metricsMore ? '접기' : '상세보기'}
                  <ChevronDown className={cn('w-4 h-4 transition-transform duration-300 motion-reduce:transition-none', metricsMore && 'rotate-180')} aria-hidden />
                </button>
              )}
            </div>
            </LockedPreview>
          )}
          {/* 거래를 쓰고 새 값을 받는 동안 (WriteRefreshing). 휴대폰은 보유·그래프 머리의 표지로 충분하다. */}
          <WriteRefreshing className="hidden md:inline-flex self-center flex-shrink-0 px-3" />
        </div>
        {/* 시계는 휴대폰처럼 뺀다 — 가로 휴대폰에서 지표 줄 폭을 먹어 '1MONTH' 값이 잘렸다. */}
        {!shortWide && <Clock />}
      </div>

      {/* ── Marquee ── */}
      <IndexBar snapshot={snapQ.data} />

      {/* ── 종목 검색 바 (Marquee 아래) ── */}
      <div data-tour="search" className="flex-shrink-0 bg-[#060b14] border-b border-[#1e2d40] px-4 py-2" style={{ position: 'relative' }}>
        {/* 좁은 화면(390px)에서는 입력칸이 남은 폭을 받고 버튼은 줄지 않는다(B-7).
            예전에는 inline-flex + 입력 280px 고정이라 버튼이 눌려 '검 / 색' 두 줄로
            꺾였다. sm 이상은 예전 그대로 — inline-flex 에 입력 280px. */}
        <div className="relative flex sm:inline-flex flex-nowrap items-center w-full sm:w-auto">
          <input
            {...topSearch.inputProps}
            placeholder="종목 검색 (티커·이름)…"
            className="flex-1 sm:flex-none min-w-0 h-10 md:h-auto bg-[#0b1220] border border-[#1e2d40] text-[#e2e8f0] rounded-l text-[12px] focus:outline-none focus:border-[#10b981]"
            style={{ padding: '5px 10px', width: 280 }}
          />
          <button
            // 누르는 순간 입력칸 포커스를 뺏지 않는다 — 뺏으면 blur 가 목록을 닫는
            // 타이머와 클릭이 경쟁해, 같은 입력이 Enter 와 다르게 처리될 수 있다.
            onMouseDown={e => e.preventDefault()}
            onClick={() => { void topSearch.submit() }}
            disabled={topSearch.resolving}
            className="btn-primary rounded-l-none flex-nowrap shrink-0 whitespace-nowrap"
            style={{ padding: '5px 12px' }}>
            <Search size={13} />
            <span className="text-[11px] font-bold whitespace-nowrap">{topSearch.resolving ? '확인 중…' : '검색'}</span>
          </button>
          <SuggestionList {...topSearch.listProps} minWidth={300} />
        </div>
      </div>

      {/* ── Main layout ── */}
      {/* 모바일에서는 좌우로 나눌 폭이 없다. 세로로 쌓고 바깥(main)에서 스크롤한다 —
          좁은 화면에서 스크롤 영역을 안쪽에 또 만들면 어디를 밀어야 할지 헷갈린다. */}
      <div className={cn('relative flex flex-col', !shortWide && 'md:flex-row md:flex-1 md:min-h-0')}>
        {/* 휴대폰: 잠긴 영역이 2,700~3,400px 라 한가운데에 띄우면 카드가 세 화면쯤 아래에 있었고,
            첫 화면들에는 흐린 예시만 보였다 (모바일 검증 2026-11-30). 본문 흐름 맨 앞(order 0 —
            나머지 구역은 m-order-1 부터)에 둔다. 카드는 AuthOverlay 그대로 — 이 상자를 채워 가운데에 놓인다.
            카드가 절대 위치라 상자 높이를 직접 준다 (휴대폰 카드 실측 128px + 위아래 12px). */}
        {reserveMobileAuthCard && (
          <div data-testid="mobile-auth-card" className={cn('relative h-[152px] flex-shrink-0 border-b border-[#1e2d40]', !shortWide && 'md:hidden')}>
            <AuthOverlay />
          </div>
        )}

        {/* ═══ LEFT PANEL ═══ */}
        <div className={cn('mobile-flatten border-b border-[#1e2d40] flex-1 min-w-0', !shortWide && 'md:overflow-y-auto md:border-b-0 md:border-r')}>

          {/* 잠긴 개인 구역(그래프 · 보유 · 섹터) — 데스크탑은 세 구역을 한 격자 칸에 쌓고 그 위에 로그인 안내를
              겹친다. 안내는 이 구역 안에서만 스크롤을 따라다닌다 (AuthOverlay sticky). 예전에는 본문 영역 가운데에
              고정돼 스크롤한 뒤 공개 패널 '시장지표' 의 셋째 카드(미국 CPI · 한국 국고채)를 덮었다 (점검 2026-12-04).
              휴대폰·가로 휴대폰은 mobile-flatten(display:contents)이라 세 구역이 예전처럼 바깥 흐름의 항목이고
              (m-order-*), 안내 카드는 본문 맨 앞(mobile-auth-card)에 있다. */}
          <div className={cn('mobile-flatten', !shortWide && 'md:grid md:grid-cols-[minmax(0,1fr)] md:grid-rows-[auto_auto_auto]')}>
          {!shortWide && (
            <div className="hidden md:block md:col-start-1 md:row-start-1 md:row-end-4 z-20 pointer-events-none">
              <AuthOverlay sticky />
            </div>
          )}
          {/* A: Equity Curve — 개인 자산 추이 (모바일 1번째) */}
          <div data-tour="equity" data-reveal className={cn('m-order-1', !shortWide && 'md:col-start-1 md:row-start-1')}>
          <LockedPreview silent>
            <PortfolioCharts curveQ={curveQ} metrics={metricsQ.data} />
          </LockedPreview>
          </div>

          {/* B: Holdings (모바일 2번째) */}
          <div data-tour="holdings" data-reveal className={cn('m-order-2 border-b border-[#1e2d40]', !shortWide && 'md:h-[460px] md:col-start-1 md:row-start-2')}>
            <LockedPreview silent>
              <HoldingsPanel holdQ={holdQ} rawHoldings={rawHoldQ.data || {}}
                             rawLoading={rawHoldQ.isLoading} rawFetching={rawHoldQ.isFetching}
                             rawError={rawHoldQ.isError && !rawHoldQ.data}
                             onTickerClick={t => setTickerModal(t)} />
            </LockedPreview>
          </div>

          {/* B2: 섹터 비중 + 섹터 변동율 (모바일 4·5번째) */}
          {/* 가로 휴대폰은 두 칸을 위아래로 — 반씩(약 390px) 나누면 보유 비중 범례의 섹터 이름이 한 글자만 남았다. */}
          <div className={cn('m-order-4 border-b border-[#1e2d40] flex flex-col', !shortWide && 'md:flex-row md:h-[300px] md:col-start-1 md:row-start-3')}>
            {/* 휴대폰은 높이를 내용에 맡긴다 — 도넛 위·범례 아래로 쌓으면서 고정 260px 로는 범례가 잘린다. */}
            <div data-reveal className={cn('border-b border-[#1e2d40] w-full', !shortWide && 'md:border-b-0 md:border-r md:w-1/2 md:h-auto')}>
              <LockedPreview silent>
                <SectorsPanel
                  sectorData={sectorQ.data || {}}
                  rawHoldings={rawHoldQ.data || {}}
                />
              </LockedPreview>
            </div>
            <div data-reveal className={cn('w-full', !shortWide && 'md:w-1/2 md:h-auto')}>
              {/* 공개 데이터지만, 옆 칸(보유 비중)과 한 행이라 함께 흐리게 처리한다 */}
              <LockedPreview silent>
                <SectorPerfPanel sectorTableQ={sectorTableQ} />
              </LockedPreview>
            </div>
          </div>
          </div>

          {/* C: 실적/배당·시장지표 (모바일 6번째) */}
          <div data-reveal className="m-order-6" style={{ minHeight: '300px' }}>
            <div className="tab-row flex bg-[#060b14] border-b border-[#1e2d40] sticky top-0 z-10">
              {BOT_TABS.map((t, i) => (
                <button key={t} onClick={() => setBotTab(i)}
                  className={cn('tab px-5 py-2.5 text-[11px] tracking-normal md:tracking-widest uppercase',
                    botTab === i && 'tab-on')}>
                  {t}
                </button>
              ))}
            </div>
            <div className="p-4">
              {/* 보유를 받는 중에는 '보유 종목 없음' 이라고 하지 않는다 (로그인 직후 깜빡임). */}
              {botTab === 0 && !holdTickers && rawHoldQ.isLoading && (
                <div className="py-6 text-center text-xs text-[#64748b]">불러오는 중…</div>
              )}
              {botTab === 0 && !holdTickers && !rawHoldQ.isLoading && (
                <div className="py-6"><EmptyHoldings label="보유 종목 없음" /></div>
              )}
              {botTab === 0 && !!holdTickers && earningsQ.data && (
                <LockedPreview silent>
                {/* 휴대폰 — 종목 하나를 카드 하나로, 세 날짜·수익률은 3열 (모바일 감사 T-03). 4열 표는
                    스크롤 상자 없이 화면 밖으로 잘려 배당수익률을 볼 방법이 없었다. */}
                <ul className="md:hidden space-y-2">
                  {earningsQ.data.map(e => (
                    <li key={e.ticker} data-testid="earnings-card" className="rounded-lg border border-[#1e2d40] bg-[#060b14] px-3 py-2.5">
                      <TickerLabel ticker={e.ticker} name={tickerName(e.ticker, names)} primaryClass="text-[15px] font-bold" />
                      <dl className="mt-2 grid grid-cols-[repeat(3,minmax(0,1fr))] gap-2">
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b] whitespace-nowrap">실적발표일</dt>
                          <dd className="text-[13px] text-[#cbd5e1] whitespace-nowrap">{formatEventDate(e.earn_date_iso, e.earn_date, market)}</dd>
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b] whitespace-nowrap">배당락일</dt>
                          <dd className="text-[13px] text-[#cbd5e1] whitespace-nowrap">{formatEventDate(e.div_date_iso, e.div_date, market)}</dd>
                        </div>
                        <div className="min-w-0">
                          <dt className="text-[12px] text-[#64748b] whitespace-nowrap">배당수익률</dt>
                          {/* 배당 없음은 글로, 모름은 '—' — 둘 다 0.00% 로 적지 않는다 (표의 같은 자리 주석). */}
                          <dd className={cn('text-[13px] whitespace-nowrap', e.div_yield != null && 'font-mono font-bold')}
                            style={{ color: e.div_yield == null ? '#64748b' : '#10b981' }}>{divYieldText(e)}</dd>
                        </div>
                      </dl>
                    </li>
                  ))}
                </ul>
                <table className="hidden md:table w-full">
                  <thead>
                    <tr className="text-[#94a3b8] border-b border-[#1e2d40]">
                      {['Ticker', '실적발표일', '배당락일', '배당수익률'].map(h => (
                        <th key={h} className="text-left py-2.5 px-3 font-semibold text-[12px]">{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {earningsQ.data.map(e => (
                      <tr key={e.ticker} className="border-b border-[#0f172a] hover:bg-[#0a1020]">
                        <td className="py-2.5 px-3"><TickerLabel ticker={e.ticker} name={tickerName(e.ticker, names)} primaryClass="text-base font-bold" /></td>
                        {/* 날짜는 ISO 를 시장 표기로 — 'Jan 27' 은 연도가 없고 한국 화면에 영어 월이었다 */}
                        <td className="py-2.5 px-3 text-sm text-[#cbd5e1] whitespace-nowrap">{formatEventDate(e.earn_date_iso, e.earn_date, market)}</td>
                        <td className="py-2.5 px-3 text-sm text-[#cbd5e1] whitespace-nowrap">{formatEventDate(e.div_date_iso, e.div_date, market)}</td>
                        {/* null 이면 React 가 아무것도 안 그려 칸이 빈다 —
                            '배당 없음'인지 '조회 실패'인지 구분되지 않는다.
                            그리고 초록은 값이 있을 때만 의미가 있다. */}
                        <td className={cn('py-2.5 px-3 text-sm', e.div_yield != null && 'font-mono font-bold')}
                            style={{ color: e.div_yield == null ? '#64748b' : '#10b981' }}>
                          {divYieldText(e)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </LockedPreview>
              )}
              {/* 다른 시장의 응답이면(키가 같던 시절의 캐시·시장 전환 직후) 그리지 않고 기다린다. */}
              {botTab === 1 && macroQ.data && !macroMatchesMarket(macroQ.data, market) && (
                <div className="py-6 text-center text-xs text-[#64748b]">불러오는 중…</div>
              )}
              {botTab === 1 && macroQ.data && macroMatchesMarket(macroQ.data, market) && (
                <div>
                {/* 행·단위·출처는 시장마다 다르다 (lib/macroRows.ts). 한국 탭이 미국 키를
                    읽어 전부 '—' 였고 '—p' · '— bps' 처럼 단위만 남았다 (QA 2026-11-30).
                    '—' 만 뜨면 조회 실패인지 원래 없는 값인지 구분되지 않으므로 빠진 지표를 밝힌다. */}
                {(() => {
                  const note = macroMissingNote(macroQ.data, market)
                  return note && <div className="mb-2 text-[11px] text-[#f59e0b]">{note}</div>
                })()}
                {/* 휴대폰 2열 · md 이상 3열. 390px 에서 3열 + text-2xl 은 숫자를 가운데서 끊었다
                    ('₩1,3 / 28', '3.84 / 1%' — 모바일 감사 T-04). 2열은 grid-cols-[…] 로 쓴다 —
                    mobile.css 가 380px 이하에서 grid-cols-2·3 을 1열로 내리지 않게. 값은 줄바꿈하지 않는다. */}
                <div className="grid grid-cols-[repeat(2,minmax(0,1fr))] md:grid-cols-3 gap-2 md:gap-3">
                  {macroRows(macroQ.data, market).map(item => (
                    <div key={item.key} data-reveal className="min-w-0 bg-[#060b14] border border-[#1e2d40] rounded p-2.5 md:p-3">
                      <div className="text-[11px] text-[#94a3b8] font-bold tracking-normal md:tracking-wider uppercase mb-1 break-keep">{item.label}</div>
                      <div
                        className={`text-lg md:text-2xl font-mono font-bold whitespace-nowrap tabular-nums${item.color ? '' : ' text-[#e2e8f0]'}`}
                        style={item.color ? { color: item.color } : undefined}
                      ><CountUp text={item.value} /></div>
                      {/* 지표마다 발표 주기가 달라 같은 칸에 한 달 묵은 CPI 와 어제 금리가 같이 있다 */}
                      {item.asOf && (
                        <div className="mt-1 text-[10px] text-[#64748b] font-mono whitespace-nowrap">기준 {item.asOf}</div>
                      )}
                    </div>
                  ))}
                </div>
                <div className="mt-2 text-[10px] text-[#64748b]">출처: {macroSourceLabel(market)}</div>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* 리사이즈 핸들 — 데스크탑에서만 (모바일은 세로로 쌓이므로 폭 조절이 의미 없다) */}
        {!shortWide && <div
          onPointerDown={handlePanelResizeStart}
          title="드래그해서 패널 폭 조절"
          className="hidden md:block w-1.5 flex-shrink-0 cursor-col-resize hover:bg-[#2d3f56] active:bg-[#3d5270] transition-colors"
        />}

        {/* 휴대폰 전용 — 브리핑·AI 피드백·뉴스로 들어가는 자리는 오른쪽 가장자리에 붙은 탭이다(BriefEdgeTab,
            document.body 로 포털). 예전에는 본문 흐름 안(보유 종목 다음)의 카드였는데 스크롤해야 보여 눈에 띄지
            않았다 (운영자 요청 2026-12-04). 더 예전의 가장자리 탭이 아래 버튼을 덮던 일(T-02)은 좁은 폭·끌어서
            옮기기·자리 기억으로 막는다 — 그 파일 머리말. 누르면 마지막으로 본 탭으로 패널이 열린다.
            데스크탑에서는 패널이 항상 인라인으로 보이므로 없다. 투어의 '전날 브리핑' 단계가 이 탭을 가리킨다
            (data-tour="brief-mobile" — data-tour="brief" 는 화면 밖 서랍이라 휴대폰에서는 아무것도 안 가리켰다). */}
        <BriefEdgeTab onOpen={() => setRightPanelOpen(true)} hidden={rightPanelOpen || tickerModal != null} shortWide={shortWide} />

        {/* ═══ RIGHT PANEL — 데스크탑엔 항상 보임, 모바일에선 배너를 눌러야 오른쪽에서
            왼쪽으로 슬라이드해 열리고, 닫기를 누르면 왼쪽에서 오른쪽으로 슬라이드해 닫힌다.
            display:none 으로는 트랜지션이 안 걸려서, 항상 마운트해 두고 translate-x 로만
            보이고/안 보이고를 조절한다(닫혀 있을 땐 pointer-events 도 꺼서 안 눌리게 한다). */}
        <div
          data-tour="brief"
          style={{ ['--right-panel-w' as any]: `${rightPanelW}px` }}
          className={cn(
            'm-order-3 flex-shrink-0 min-h-0 flex-col fixed inset-0 z-40 flex bg-[#0b0f1a]',
            'transition-transform duration-300 ease-out',
            rightPanelOpen ? 'translate-x-0' : 'translate-x-full pointer-events-none',
            !shortWide && 'md:flex md:flex-row md:static md:inset-auto md:z-auto md:bg-transparent md:translate-x-0 md:pointer-events-auto md:transition-none',
            // 휴대폰에서는 fixed inset-0 이 높이를 정한다. 예전 min-h-[420px] 는 키 360~390px 가로 화면에서
            // 패널을 화면보다 30~60px 길게 만들어 안쪽 스크롤의 끝(브리핑 마지막 줄)이 화면 밖에 남았다.
            'w-full', !shortWide && 'md:w-[var(--right-panel-w)] md:min-w-[260px] md:min-h-0',
          )}>
          <div data-reveal className="flex flex-col min-h-0 flex-1 overflow-hidden">
            {/* 모바일 전용 닫기 헤더 — 데스크탑엔 없음 */}
            {/* 닫기는 왼쪽에 둔 '오른쪽 화살표'다. 배너를 왼쪽으로 당겨 열었으니
                오른쪽으로 밀어 닫는 것이 손의 방향과 맞는다. X 는 어느 쪽으로
                사라지는지 알려주지 않는다. */}
            <div className={cn('flex-shrink-0 flex items-center gap-2 px-3 py-3 border-b border-[#1e2d40] bg-[#060b14]', !shortWide && 'md:hidden')}>
              <button
                onClick={() => setRightPanelOpen(false)}
                aria-label="브리핑 패널 닫기"
                className="flex items-center gap-1 rounded-lg px-2 py-1.5 text-[#94a3b8] transition hover:bg-[#0d1526] hover:text-[#e2e8f0]"
              >
                <ChevronRight className="w-5 h-5" />
              </button>
              <span className="text-sm font-bold text-[#e2e8f0]">브리핑 · 피드백 · 뉴스</span>
            </div>
            <div className="tab-row flex-shrink-0 bg-[#060b14] border-b border-[#1e2d40] flex">
              {RIGHT_TABS.map((t, i) => (
                <button key={t} onClick={() => setRightTab(i)}
                  className={cn('tab flex-1 py-2.5 text-[10px] tracking-normal md:tracking-widest uppercase',
                    rightTab === i && 'tab-on')}>
                  {t}
                </button>
              ))}
            </div>

            <div className="relative flex-1 min-h-0 overflow-hidden">
            {/* 휴대폰 비로그인 — 패널이 화면 전체를 덮으므로 본문의 로그인 안내 카드가 그 뒤에 가려진다. 세 탭이
                흐린 예시만 보이고 무엇을 하면 되는지 말이 없었다 (운영 감사 2026-12-04). 패널 안에도 같은 카드를
                띄운다. 데스크탑은 왼쪽 잠긴 구역의 안내(AuthOverlay sticky) 하나로 둔다 — 화면당 한 번. */}
            <div className={cn('contents', !shortWide && 'md:hidden')}><AuthOverlay /></div>
            {rightTab === 0 && (
              <LockedPreview silent>
                <DailyBriefPanel />
              </LockedPreview>
            )}

            {rightTab === 1 && (
              <LockedPreview silent>
              <div className="h-full flex flex-col overflow-hidden">
                <div className="flex-shrink-0 flex items-center justify-between px-4 py-2.5 border-b border-[#1e2d40] bg-[#060b14]">
                  <div className="flex items-center gap-2">
                    <MessageSquare className="w-4 h-4 text-[#10b981]" />
                    <span className="text-[11px] text-[#10b981] font-bold tracking-widest">AI 분석</span>
                  </div>
                  <button
                    onClick={() => {
                      qc.invalidateQueries({ queryKey: ['analyst-feedback'] })
                      feedbackQ.refetch()
                    }}
                    disabled={feedbackQ.isFetching}
                    className="flex items-center gap-1.5 text-[11px] text-[#94a3b8] hover:text-[#e2e8f0] disabled:opacity-40 transition-colors">
                    <RefreshCw className={cn('w-3 h-3', feedbackQ.isFetching && 'animate-spin')} />
                    다시 불러오기
                  </button>
                </div>
                <div className="flex-1 overflow-y-auto p-4">
                  {feedbackQ.isFetching && (
                    <div className="flex items-center gap-2 py-4 justify-center">
                      <span className="w-2 h-2 rounded-full bg-[#10b981] animate-pulse" />
                      <span className="text-sm text-[#94a3b8]">AI 분석 중…</span>
                    </div>
                  )}
                  {/* 실패하면 아무것도 안 그려 '분석 중' 도 결과도 없는 빈 패널이 남았다.
                      브리핑과 같은 방식으로 사유를 보여 준다 (서버 detail → 예외 메시지). */}
                  {feedbackQ.isError && !feedbackQ.isFetching && (
                    <div className="py-4 text-center">
                      <p className="text-sm text-[#ef4444]">AI 분석을 불러오지 못했습니다</p>
                      <p className="mt-1 text-[12px] text-[#cbd5e1] leading-relaxed whitespace-pre-wrap break-words">
                        {errorText(feedbackQ.error)}
                      </p>
                    </div>
                  )}
                  {/* 보유가 없으면 묻지 않는다 — 서버는 400 "보유 종목 없음" 을 주고, 그게 '불러오지
                      못했습니다' 로 보였다. 빈 것은 실패가 아니다 (§2.3). */}
                  {!holdTickers && !rawHoldQ.isLoading && !feedbackQ.isFetching && (
                    <EmptyHoldings label="보유 종목 없음" />
                  )}
                  {feedbackQ.data && !feedbackQ.isFetching && (
                    <>
                      {/* 한글은 어절 단위로 꺾는다 — 기본(음절)이면 '포트폴/리오' 로 끊겼다 (모바일 감사 T-10). */}
                      <p className="text-sm text-[#cbd5e1] leading-relaxed whitespace-pre-wrap break-keep [overflow-wrap:anywhere]">{feedbackQ.data.feedback}</p>
                      {/* 한 장에 한 번 만들고 다음 장이 열리기 전까지 재사용한다 — 같은 장에서
                          '다시 불러오기' 는 저장본을 다시 보여 줄 뿐 새로 만들지 않는다. */}
                      {feedbackQ.data.generated_at && (
                        <p className="mt-3 text-[11px] text-[#64748b] leading-relaxed">
                          {feedbackQ.data.session ? `${feedbackQ.data.session} 장 기준 · ` : ''}
                          {new Date(feedbackQ.data.generated_at).toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })} 생성.
                          {' '}다음 장이 시작되면 새로 생성됩니다.
                        </p>
                      )}
                      {/* 법정 고지와 AI 생성물 표기 — 전날 브리핑·렌즈·매크로에는 있고 이 카드에만
                          없었다 (ISSUES L-2. 운영자 결정: 보유 기반 기능은 유지하고 고지를 붙인다).
                          문구는 Disclaimer.tsx 한 곳의 것을 쓴다. AI 표기는 산출물 맨 끝. */}
                      <Disclaimer className="mt-4 border-t border-[#1e2d40] pt-3" />
                      <AiGeneratedNote text={AI_LABEL_FEEDBACK} className="mt-2" />
                    </>
                  )}
                </div>
              </div>
              </LockedPreview>
            )}

            {/* 뉴스 — [시장 | 종목] 두 갈래 (components/portfolio/NewsPanel, 운영자 요청 2026-12-04).
                2026-10 에 TradingView Top Stories 위젯으로 바꿨다가 되돌렸다(영어 기사뿐이고 한국 종목 기사가 거의 없었다). */}
            {rightTab === 2 && (
              <LockedPreview silent>
                <NewsPanel holdTickers={holdTickers} holdingsLoading={rawHoldQ.isLoading} names={names} />
              </LockedPreview>
            )}
          </div>
          </div>
        </div>
      </div>

      <style>{`
        @keyframes marquee { 0%{transform:translateX(0)} 100%{transform:translateX(-50%)} }
        .animate-marquee { animation: marquee 60s linear infinite; }

        .brief-md { word-break:keep-all; overflow-wrap:anywhere; }
        .brief-md h1,.brief-md h2,.brief-md h3 { font-size:13px; color:#cbd5e1; font-weight:700; margin-top:12px; margin-bottom:4px; }
        .brief-md h1 { font-size:14px; color:#e2e8f0; border-bottom:1px solid #1e2d40; padding-bottom:5px; }
        .brief-md p  { font-size:13px; color:#cbd5e1; line-height:1.65; margin-bottom:6px; }
        .brief-md strong { color:#e2e8f0; }
        .brief-md ul,.brief-md ol { font-size:12px; color:#cbd5e1; padding-left:16px; margin-bottom:6px; }
        .brief-md li { margin-bottom:3px; }
        .brief-md hr { border-color:#1e2d40; margin:8px 0; }
        .brief-md code { background:#0f172a; color:#10b981; padding:2px 5px; border-radius:3px; font-size:12px; }
        .brief-md blockquote { border-left:2px solid #1d4ed8; padding-left:10px; color:#94a3b8; margin:6px 0; }
        .brief-md table { font-size:12px; width:100%; }
        .brief-md th { color:#94a3b8; border-bottom:1px solid #1e2d40; padding:4px 6px; text-align:left; font-weight:600; }
        .brief-md td { color:#cbd5e1; padding:4px 6px; border-bottom:1px solid #0f172a; }
        /* 휴대폰: '주요 관련 뉴스' 처럼 링크로 시작하는 목록 줄(lib/briefLinks 의 brief-link-item)은
           줄 전체(위아래 12px 여백 포함, 40px 이상)를 그 기사의 누르는 자리로 만든다. 예전에는
           높이 16~34px 링크가 붙어 있어 옆 기사를 잘못 누르기 쉬웠다 (모바일 검증 2026-11-30).
           링크에 인라인 padding 을 주는 방법은 같은 줄의 '(출처 / 시각)' 줄과 겹쳐 아래쪽이 안 눌렸다.
           링크가 하나인 줄만 — 둘 이상이면 어느 기사인지 정할 수 없다. 본문 문장 속 링크는 그대로 둔다. */
        @media (max-width: 767px) {
          .brief-md li.brief-link-item { position:relative; padding:12px 0; margin-bottom:0; line-height:1.6; }
          .brief-md li.brief-link-item > p { margin-bottom:0; }
          .brief-md li.brief-link-item > a:only-of-type::after,
          .brief-md li.brief-link-item > p:only-of-type > a:only-of-type::after { content:''; position:absolute; inset:0; }
          .brief-md li.brief-link-item:active { background:rgba(59,130,246,.08); }
        }
      `}</style>
    </div>
  )
}
