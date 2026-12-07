import axios from 'axios'
import { getIdToken } from '@/lib/firebase'
import { getMarket, type Market } from '@/lib/market'
import { mergeCrossMarket, type Suggestion } from '@/lib/suggestions'
import type {
  PortfolioMetrics, EquityCurve, PeriodReturns, PeriodInterval, HoldingsMap, HoldingDetail, HoldingDeletePreview,
  SectorWeights, Trade, TradeForm, MarketSnapshot, SectorData,
  MacroData, EarningsEvent,
  MarketRegime,
  MacroModes, MacroAnalysisResult, AnalystFeedback,
  ReportFile, Industry,
  SignalScanResult, SignalScoreResult, TechnicalChartResult, PairsAutoResult,
  TickerDetail, AIOptimizationResult,
} from '@/types'
import type { CloseOnAnswer } from '@/lib/tradeEntry'
import type { MacroNewsResponse, StockNewsResponse } from '@/lib/newsFeed'
import type { IntradayStatus } from '@/lib/intradayBrief'

// 개발(로컬+LAN): VITE_API_URL 미설정 → undefined → axios 상대경로 → Vite proxy가 /api/* 를 localhost:8000 으로 중계
// 배포(단일서버): VITE_API_URL 미설정 → FastAPI 가 /api/* 직접 처리, 정적파일도 FastAPI 서빙
// 배포(분리서버): VITE_API_URL=https://api.yourdomain.com 으로 빌드
const _apiBase: string | undefined = import.meta.env.VITE_API_URL || undefined

export const api = axios.create({
  baseURL: _apiBase,
  timeout: 300000,
  headers: { 'Content-Type': 'application/json' },
})

// ── 인증 ───────────────────────────────────────────────────────────────────────
// 모든 요청에 Firebase ID 토큰을 붙인다. 예전에는 X-User-Id 헤더로 신원을
// "주장"했는데, 서버가 그 말을 그대로 믿어 아무나 남의 데이터를 볼 수 있었다.
// 이제 서버는 이 토큰의 서명을 검증하고 그 안의 uid 만 신뢰한다.
api.interceptors.request.use(async (config) => {
  const token = await getIdToken()
  if (token) config.headers.Authorization = `Bearer ${token}`

  // 지금 보고 있는 시장을 모든 요청에 싣는다. 호출 지점이 60곳이 넘어
  // 하나씩 넘기면 빠뜨리는 곳이 생기고, 그 하나가 다른 시장 데이터를
  // 가져와 화면에 섞인다. 여기서 한 번에 붙이면 누락이 없다.
  // 이미 명시된 요청은 건드리지 않는다 (그 호출이 의도를 갖고 지정한 것이다).
  if (config.params?.market == null) {
    config.params = { ...(config.params ?? {}), market: getMarket() }
  }
  return config
})

// 401 이 한 번 나면 토큰이 만료됐을 수 있다. 강제 갱신 후 딱 한 번만 재시도한다
// (무한 재시도를 막기 위해 _retried 플래그를 단다).
api.interceptors.response.use(
  (r) => r,
  async (error) => {
    const cfg = error?.config
    if (error?.response?.status === 401 && cfg && !cfg._retried) {
      cfg._retried = true
      const fresh = await getIdToken(true).catch(() => null)
      if (fresh) {
        cfg.headers.Authorization = `Bearer ${fresh}`
        return api.request(cfg)
      }
    }
    return Promise.reject(error)
  },
)

/** 401 여부 — 화면에서 "로그인 필요" 안내를 띄울지 판단할 때 쓴다. */
export function isAuthError(err: unknown): boolean {
  return (err as { response?: { status?: number } })?.response?.status === 401
}

// isEmptyPortfolioError 는 지웠다. 서버가 빈 포트폴리오에 400 을 주던 시절의
// 헬퍼인데, 이제 200 + 빈 값 + `is_empty` 를 준다 (develop bd3461b).
//
// 남겨 두면 다음 사람이 **400 을 기준으로 빈 상태를 판단하는 분기를 다시**
// 만든다. 실제로 그랬다 — AlphaTerminal 의 보유 표 분기가 `isEmptyPortfolioError`
// 로 걸려 있었는데 `/holdings-detail` 은 처음부터 200 + [] 를 줘서, 보유가 없는
// 사용자는 안내 대신 **빈 표**를 보고 있었다. 한 번도 그려진 적이 없는 분기였다.
//
// 빈 상태는 오류가 아니라 **데이터**로 판단한다.

// ── Portfolio ──────────────────────────────────────────────────────────────────
export const getPortfolioMetrics = async (): Promise<PortfolioMetrics> =>
  (await api.get('/api/portfolio/metrics')).data

/** 종목 수익률 선 그래프 — 그날 보유 종목 평가손익률(%) 과 거래 목록 (포트폴리오 v2). */
export const getEquityCurve = async (): Promise<EquityCurve> =>
  (await api.get('/api/portfolio/equity-curve')).data

/** 기간별 수익 막대 — 기간마다 보유 종목 시간가중 수익률과 같은 기간 벤치마크 (포트폴리오 v2). */
export const getPeriodReturns = async (interval: PeriodInterval): Promise<PeriodReturns> =>
  (await api.get('/api/portfolio/period-returns', { params: { interval } })).data

export interface SetupHolding { ticker: string; q: number; price: number; date: string }
/** 포트폴리오 최초 등록 / 새로 등록. replace=true 면 기존 정보를 지운다.
 *  현금은 받지 않는다 (2026-12-03 현금 개념 삭제 — 서버 스키마에서도 뺐다). 화면은 응답 본문을 쓰지 않는다. */
export const setupPortfolio = async (
  holdings: SetupHolding[], replace = false,
): Promise<{ ok: boolean }> =>
  (await api.post('/api/portfolio/setup', { holdings, replace })).data

export const getHoldings = async (): Promise<HoldingsMap> =>
  (await api.get('/api/portfolio/holdings')).data

export const getHoldingsDetail = async (): Promise<HoldingDetail[]> =>
  (await api.get('/api/portfolio/holdings-detail')).data

export const getSectorWeights = async (): Promise<SectorWeights> =>
  (await api.get('/api/portfolio/sector-weights')).data

export const getTrades = async (): Promise<Trade[]> =>
  (await api.get('/api/portfolio/trades')).data

/** 매수·매도 기록. 현금이 없으므로 매수는 언제든 기록된다 — 서버는 '보유보다 많이 팔기' 만 막는다. */
export const postTrade = async (trade: TradeForm): Promise<{ ok: boolean; record: Trade }> =>
  (await api.post('/api/portfolio/trades', trade)).data

// 보유 ✎ 정정(PUT /holdings/{ticker})은 화면에서 뺐다 (운영자 결정 2026-11-30) — 고치는 자리는
// 거래 내역뿐이다 (updateTrade). 서버 엔드포인트는 남아 있다 (옛 클라이언트·스크립트 호환).

export const addHolding = async (ticker: string, body: { q: number; avg: number; sector: string; date?: string }): Promise<void> =>
  { await api.post(`/api/portfolio/holdings/${ticker}`, body) }

export const deleteHolding = async (ticker: string): Promise<void> =>
  { await api.delete(`/api/portfolio/holdings/${ticker}`) }

/** 보유를 '기록에서 지우기' 전에 사라지는 실현손익·지워지는 거래 수 (ISSUES P-16). */
export const getHoldingDeletePreview = async (ticker: string): Promise<HoldingDeletePreview> =>
  (await api.get(`/api/portfolio/holdings/${ticker}/delete-preview`)).data

export const updateTrade = async (id: number, body: {
  date: string; ticker: string; type: string; q: number; price?: number; memo?: string
}): Promise<void> =>
  { await api.put(`/api/portfolio/trades/${id}`, body) }

export const deleteTrade = async (id: number): Promise<void> =>
  { await api.delete(`/api/portfolio/trades/${id}`) }

export const getTickerPrice = async (ticker: string): Promise<{
  ticker: string; price: number; name: string; currency: string; sector?: string
}> =>
  (await api.get('/api/portfolio/ticker-price', { params: { ticker } })).data

/** 그 날의 종가 — 거래 입력의 단가 자동 채움 (lib/tradeEntry.ts). 확정 전 오늘은 실시간가(source='live'),
 *  휴장일은 그 앞 종가(date_used ≠ date_requested). 못 받으면 503/404 — 값을 지어내지 않는다. */
export const getCloseOn = async (ticker: string, date: string): Promise<CloseOnAnswer> =>
  (await api.get('/api/portfolio/close-on', { params: { ticker, date } })).data

/** `indices` — 지수(코스피 → ^KS11)도 찾는다. 국면·종목 상세 칸만 켠다 (포트폴리오·최적화 칸은 지수를 못 담는다).
 *  `crossMarket` — 다른 시장의 결과도 `market` 표시를 달아 섞는다 (lib/suggestions `mergeCrossMarket`).
 *  **보기만 하는 자리**(상단 검색·종목 상세)만 켠다 — 담는 칸에 켜면 한 포트폴리오에 두 시장이 섞인다 (§2.1). */
export const searchTickers = async (
  q: string, opts?: { indices?: boolean; crossMarket?: boolean },
): Promise<Suggestion[]> => {
  const one = async (market?: Market): Promise<Suggestion[]> =>
    (await api.get('/api/portfolio/ticker-search', {
      params: { q, limit: 5, ...(opts?.indices ? { indices: true } : {}), ...(market ? { market } : {}) },
    })).data
  if (!opts?.crossMarket) return one()
  const here = getMarket()
  const other: Market = here === 'KR' ? 'US' : 'KR'
  // 화면 시장의 실패는 그대로 올린다(예전과 같다). 다른 시장은 덤이라 실패하면 빈 목록 — 로그로 남긴다.
  const [mine, theirs] = await Promise.all([
    one(here),
    one(other).catch((e) => { console.warn('다른 시장 종목 검색 실패 — 화면 시장 결과만 보인다', e); return [] }),
  ])
  return mergeCrossMarket(q, mine, theirs, other, 5)
}

/** 티커가 실제 시장에 존재하는지 확인. 로그인 불필요. */
export const checkTickerExists = async (ticker: string): Promise<{ ticker: string; exists: boolean; name: string | null }> =>
  (await api.get('/api/portfolio/ticker-exists', { params: { ticker } })).data

export const autoDetectSectors = async (): Promise<{ updated: { ticker: string; sector: string }[]; count: number }> =>
  (await api.post('/api/portfolio/auto-sector')).data

// ── Market ─────────────────────────────────────────────────────────────────────
export const getMarketSnapshot = async (): Promise<MarketSnapshot> =>
  (await api.get('/api/market/snapshot')).data

export const getMarketSectors = async (): Promise<SectorData[]> =>
  (await api.get('/api/market/sectors')).data

export const getMacroData = async (): Promise<MacroData> =>
  (await api.get('/api/market/macro')).data

// 뉴스 탭 두 갈래 (services/news_feed.py, 모양은 lib/newsFeed.ts). 예전 섞인 목록(/api/market/news)은
// 화면에서 더 부르지 않는다 — 서버는 배포 직후 옛 화면을 위해 남겨 둔다.
export const getMacroNews = async (): Promise<MacroNewsResponse> =>
  (await api.get('/api/market/news/macro')).data

// 종목은 서버가 토큰의 보유에서 읽는다 (§2.2) — 티커를 보내지 않는다.
export const getStockNews = async (per = 8): Promise<StockNewsResponse> =>
  (await api.get('/api/market/news/stocks', { params: { per } })).data

export const getEarnings = async (tickers: string[]): Promise<EarningsEvent[]> =>
  (await api.get('/api/market/earnings', { params: { tickers: tickers.join(',') } })).data

export const getIndexPrices = async (ticker: string, period = '2y'): Promise<{ date: string; close: number }[]> => {
  const data = (await api.get('/api/market/prices', { params: { tickers: ticker, period } })).data
  return (data[0]?.series as { date: string; close: number }[]) || []
}

// ── Signals ────────────────────────────────────────────────────────────────────
export const getMarketRegime = async (ticker = '^GSPC', years = 1): Promise<MarketRegime> =>
  (await api.get('/api/signals/regime', { params: { ticker, years } })).data

// ── Timing Engine ──────────────────────────────────────────────────────────────
/** 매수·매도 점수 상위 `topN` 개 (섹터 무관). 보유 종목은 쓰지 않는다. */
export const getSignalScan = async (topN = 10): Promise<SignalScanResult> =>
  (await api.get('/api/signals/signal-scan', { params: { top_n: topN } })).data

/** 검색된 임의 종목의 매수/매도 참고 점수 — 상위 N개 리스트 밖이어도 조회 가능. */
export const getSignalScore = async (ticker: string): Promise<SignalScoreResult> =>
  (await api.get('/api/signals/signal-score', { params: { ticker } })).data

export const getTechnicalChart = async (
  ticker: string,
  period = '3y',
  bbPeriod = 20,
  bbStd = 2.0,
  resistanceLookback = 55,
): Promise<TechnicalChartResult> =>
  (await api.get('/api/signals/technical-chart', {
    params: { ticker, period, bb_period: bbPeriod, bb_std: bbStd, resistance_lookback: resistanceLookback },
  })).data

export const getPairsAuto = async (ticker: string, thresholdPct = 5, topN = 5): Promise<PairsAutoResult> =>
  (await api.get('/api/signals/pairs-auto', { params: { ticker, threshold_pct: thresholdPct, top_n: topN } })).data

// ── Optimizer ──────────────────────────────────────────────────────────────────
// 화면은 잡 경로(/ai-optimize-job)만 쓴다. 동기 /ai-optimize 는 서버에서도 지웠다.
export const startAIOptimizeJob = async (body: {
  tickers?: string[]
  period?: string
  target_return?: number
  risk_free_rate?: number
  holding_period_years?: number
  weight_bounds?: [number, number]
}): Promise<{ job_id: string }> =>
  (await api.post('/api/optimizer/ai-optimize-job', body)).data

export const getAIOptimizeJob = async (jobId: string): Promise<{
  status: 'running' | 'done' | 'error' | 'cancelled'
  stage: number
  stage_text: string
  result?: AIOptimizationResult
  detail?: string
}> => (await api.get(`/api/optimizer/ai-optimize-job/${jobId}`)).data

// 취소 응답의 status — 옛 서버는 취소 **전** 상태(pending), 고친 서버는 'cancelled', 이미
// 끝났으면 'done'. 읽는 규칙은 lib/jobCancel.ts (ISSUES Q-26).
export type CancelJobResult = { ok: boolean; status?: string }

export const cancelAIOptimizeJob = async (jobId: string): Promise<CancelJobResult> =>
  (await api.delete(`/api/optimizer/ai-optimize-job/${jobId}`)).data

// ── Macro AI ───────────────────────────────────────────────────────────────────
export const getMacroModes = async (): Promise<MacroModes> =>
  (await api.get('/api/macro/modes')).data

// 직접 시나리오 — 종목 입력이 없다 (2026-12-08, 산업·요인 설명만). 서버는 옛 `tickers` 를 받아도 버린다.
export const startMacroAnalysis = async (body: {
  event: string; model?: string; mode?: string
}): Promise<{ job_id: string }> =>
  (await api.post('/api/macro/analyze', body)).data

export const getMacroJob = async (jobId: string): Promise<{
  status: 'pending' | 'done' | 'error' | 'cancelled'
  result?: MacroAnalysisResult
  message?: string
}> => (await api.get(`/api/macro/job/${jobId}`)).data

export const cancelMacroJob = async (jobId: string): Promise<CancelJobResult> =>
  (await api.delete(`/api/macro/job/${jobId}`)).data

export const startEquityReport = async (body: {
  ticker: string; model_tier?: string
}): Promise<{ job_id: string }> =>
  (await api.post('/api/reports/equity-research/start', body)).data

export const startIndustryReport = async (body: {
  industry_id: string; model_tier?: string
}): Promise<{ job_id: string }> =>
  (await api.post('/api/reports/industry-research/start', body)).data

export const getReportJob = async (jobId: string): Promise<{
  status: 'pending' | 'done' | 'error' | 'cancelled'
  result?: Record<string, unknown>
  message?: string
  /** 진행 중 잡의 진행률(0~100)·단계 문구 — 전날 브리핑 잡이 싣는다. */
  pct?: number
  stage?: string
}> => (await api.get(`/api/reports/job/${jobId}`)).data

export const cancelReportJob = async (jobId: string): Promise<CancelJobResult> =>
  (await api.delete(`/api/reports/job/${jobId}`)).data

export const getMacroReportHistory = async (): Promise<{ name: string; event: string; mode: string; created_at: string }[]> =>
  (await api.get('/api/macro/reports')).data

export const getMacroReportFile = async (filename: string): Promise<MacroAnalysisResult> =>
  (await api.get(`/api/macro/reports/${filename}`)).data

// null 을 그대로 보낸다. 서버의 LiveMetrics 가 Optional[float] 이고,
// 프롬프트에서 '산출 불가'로 처리한다 — 여기서 값을 지어내 채우면 그 판단이
// 무너진다 (VIX 20 은 '변동성 정상'이라는 실측 주장이 된다).
export const getAnalystFeedback = async (metrics?: {
  vix?: number | null
  portfolio_beta?: number | null
  today_chg_pct?: number | null
}): Promise<AnalystFeedback> =>
  (await api.post('/api/macro/analyst-feedback/auto', metrics ?? {})).data

// ── Reports ────────────────────────────────────────────────────────────────────
// 전날 브리핑은 잡이다 — 시작하면 job_id 를 받고 getReportJob 으로 폴링한다.
// 한 요청으로 만들던 예전 방식은 운영 경로(Firebase Hosting → Cloud Run)의 60초
// 제한에 걸렸다 (backend/routers/reports.py `daily_brief_start`).
/** 보유 주식이 없으면 잡을 만들지 않고 `{job_id: null, is_empty: true, detail}` (200).
 *  같은 브리핑을 두 번 만들지 않는다 (2026-12-07): 만드는 중이면 그 잡(`joined`), 같은 세션·같은 보유로
 *  만든 것이 있으면 그 본문을 담은 완료 잡(`reused`, 결과에도 `reused`)을 돌려준다. 화면은 똑같이 폴링한다. */
export const startDailyBrief = async (): Promise<{ job_id: string | null; is_empty?: boolean; detail?: string; reused?: boolean; joined?: boolean }> =>
  (await api.post('/api/reports/daily-brief/start')).data

/** 장중 브리핑 버튼을 보일지 — 지금 시장의 정규장 여부 (로그인 불필요, 공개 달력 정보).
 *  서버는 판정에 실패하면 `open:false` 로 위장하지 않고 5xx 를 준다 — 화면은 숨기고 경고를 남긴다
 *  (lib/intradayBrief.ts). `closes_at` 은 열려 있을 때 오늘 정규장 마감 시각(시간대 포함). */
export const getIntradayBriefStatus = async (): Promise<IntradayStatus> =>
  (await api.get('/api/reports/intraday-brief/status')).data

/** 장중 브리핑 — 전날 브리핑과 같은 잡 흐름·같은 응답 모양 (`getReportJob` 으로 폴링).
 *  정규장이 아니면(휴일 포함) 400 + 사용자 문장. 만드는 중이면 그 잡(`joined`), 같은 세션·같은 보유로
 *  30분 안에 만든 것이 있으면 완료 잡(`reused`, 결과에 `reused_note`). */
export const startIntradayBrief = async (): Promise<{ job_id: string | null; is_empty?: boolean; detail?: string; reused?: boolean; joined?: boolean }> =>
  (await api.post('/api/reports/intraday-brief/start')).data

/** `title` — 서버가 붙이는 사람이 읽는 제목 (없으면 파일명에서 만든다, lib/reportHistory.ts).
 *  전날·장중 브리핑이 최신순으로 섞여 온다 — `kind` 로 가른다 (옛 서버는 없음 → 파일 이름 앞머리). */
export const getDailyBriefHistory = async (): Promise<{ name: string; path: string; size: number; title?: string | null; kind?: 'daily' | 'intraday' | null }[]> =>
  (await api.get('/api/reports/daily-brief/history')).data

export const getDailyBriefFile = async (filename: string): Promise<{ content: string; name: string }> =>
  (await api.get(`/api/reports/daily-brief/file/${filename}`)).data

export const listIndustries = async (): Promise<Industry[]> =>
  (await api.get('/api/reports/industries')).data

export const getReportHistory = async (): Promise<(ReportFile & { created_at?: string })[]> =>
  (await api.get('/api/reports/history')).data

export const getReportFile = async (filename: string): Promise<{ content: string; name: string }> =>
  (await api.get(`/api/reports/file/${filename}`)).data


// ── Ticker Detail ──────────────────────────────────────────────────────────────
export const getTickerDetail = async (ticker: string, period = '1y'): Promise<TickerDetail> =>
  (await api.get(`/api/ticker/${ticker.toUpperCase()}/detail`, { params: { period } })).data
