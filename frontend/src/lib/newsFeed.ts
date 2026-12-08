/**
 * lib/newsFeed.ts
 * ───────────────
 * 포트폴리오 뉴스 탭의 두 갈래 — [시장 | 종목] (운영자 요청 2026-12-04).
 *
 * 서버: `GET /api/market/news/macro` · `GET /api/market/news/stocks` (services/news_feed.py).
 * 여기에는 화면이 쓰는 순수 함수만 둔다 — React·`@/` 별칭을 import 하지 않는다. node 가 진짜
 * 소스를 바로 읽어 검사한다 (e2e/unit/newsFeed.test.mjs).
 */

export type NewsKind = 'macro' | 'stocks'

export interface MacroNewsItem {
  ticker: string               // 'MACRO'
  topic: string | null         // 한국: 코스피·코스닥·환율·금리·한국은행. 미국: null
  headline: string             // 미국은 한국어 번역일 수 있다 (title_original 이 있으면)
  title_original?: string | null  // 번역했으면 영문 원문, 아니면 null (미국만 — 한국 응답에는 없다)
  url: string
  source: string               // 매체 이름(모르면 도메인, 그래도 모르면 '')
  datetime: number             // 유닉스 초
}

export interface MacroNewsResponse {
  market: string
  items: MacroNewsItem[]
  failed_sources: string[]
  sources: number
  translated?: number          // 제목을 한국어로 옮긴 건수 (미국)
  translation_pending?: number // 서버가 지금 옮기는 중인 제목 수 — 0 보다 크면 화면이 잠시 뒤 다시 받는다
}

export interface StockNewsItem {
  ticker: string               // 처음 이 기사를 가져온 종목
  tickers: string[]            // 이 기사가 걸린 보유 종목 전부 (두 종목을 함께 다룬 기사)
  headline: string
  title_original?: string | null
  url: string
  source: string
  datetime: number
}

export type StockNewsStatus = 'ok' | 'empty' | 'failed'

export interface StockNewsTicker {
  ticker: string
  status: StockNewsStatus
  count: number
}

export interface StockNewsResponse {
  market: string
  per_ticker: number
  window_days: number
  items: StockNewsItem[]
  tickers: StockNewsTicker[]
  failed: string[]
  omitted: string[]
  translated?: number
  translation_pending?: number
}

/** 보이는 목록에 AI 가 옮긴 제목이 하나라도 있는가 — 있으면 '제목 번역: AI' 표지를 단다
 *  (서버 services/headline_ko, 2026-12-09). 원문과 같은 '번역' 은 번역으로 치지 않는다. */
/** 서버가 제목을 옮기는 중이면(`translation_pending` > 0) 잠시 뒤 다시 받는다 — 첫 조회는 서버가 1.5초만 기다려
 *  대개 원문이 온다(운영 2026-12-09: 종목 뉴스 31건 번역에 3~12초). 무한히 두드리지 않게 횟수를 묶는다. */
export const TRANSLATION_RETRY_MS = 4000
export const TRANSLATION_RETRY_MAX = 5
export function translationRetryMs(
  data: { translation_pending?: number } | undefined, updates: number,
): number | false {
  return data && (data.translation_pending ?? 0) > 0 && updates < TRANSLATION_RETRY_MAX ? TRANSLATION_RETRY_MS : false
}

export function hasTranslatedTitles(
  items: { headline?: string | null; title_original?: string | null }[] | undefined | null,
): boolean {
  return !!items && items.some(n => !!n.title_original && n.title_original !== n.headline)
}

/** 제목 위 툴팁 — 번역한 제목이면 영문 원문, 아니면 없음. */
export function originalTitleTip(n: { headline?: string | null; title_original?: string | null }): string | undefined {
  return n.title_original && n.title_original !== n.headline ? `원문: ${n.title_original}` : undefined
}

/** 선택을 기억하는 브라우저 저장 키 (시장과 무관 — 보는 방식의 취향이다). */
export const NEWS_KIND_STORAGE_KEY = 'pfp_news_kind'

/** 칩 순서와 글자. */
export const NEWS_KINDS: { key: NewsKind; label: string }[] = [
  { key: 'macro', label: '시장' },
  { key: 'stocks', label: '종목' },
]

export function isNewsKind(v: unknown): v is NewsKind {
  return v === 'macro' || v === 'stocks'
}

/**
 * 처음 보여 줄 갈래. 저장된 선택이 있으면 그것, 없으면 보유 종목이 있을 때 '종목', 없으면 '시장'.
 * (보유가 없으면 종목 칸은 빈 안내뿐이다.)
 */
export function defaultNewsKind(stored: string | null | undefined, hasHoldings: boolean): NewsKind {
  if (isNewsKind(stored)) return stored
  return hasHoldings ? 'stocks' : 'macro'
}

/** 종목 칩으로 거른 기사. `ticker` 가 null 이면 전체. */
export function filterStockNews(items: StockNewsItem[], ticker: string | null): StockNewsItem[] {
  if (!ticker) return items
  return items.filter(it => (it.tickers?.length ? it.tickers : [it.ticker]).includes(ticker))
}

/**
 * 종목 칩 목록 — 서버의 종목 순서(요청 순서 = 보유 순서). 선택된 종목이 목록에서 사라지면
 * (보유를 팔았다) `validTickerFilter` 가 '전체' 로 돌린다.
 */
export function validTickerFilter(selected: string | null, tickers: StockNewsTicker[]): string | null {
  if (!selected) return null
  return tickers.some(t => t.ticker === selected) ? selected : null
}

/**
 * 종목 하나를 골랐을 때 기사가 없으면 보여 줄 문장. '최근 7일' 처럼 기간을 적지 않는다 — 출처가 주는
 * 최신 몇백 건 안에서 찾으므로 기사가 아주 많은 날에는 7일을 다 훑지 못할 수 있다.
 */
export function stockEmptyMessage(t: StockNewsTicker | undefined): string {
  if (t?.status === 'failed') return '이 종목 뉴스를 불러오지 못했어요. 잠시 뒤 다시 시도해 주세요.'
  return '이 종목의 최근 뉴스가 없어요.'
}

/** 일부 종목을 못 받았을 때 목록 위에 붙일 안내. 없으면 null. */
export function stockFailNote(
  failed: string[], omitted: string[], label: (t: string) => string = t => t,
): string | null {
  const parts: string[] = []
  if (failed.length) {
    const head = failed.slice(0, 3).map(label).join(', ')
    const more = failed.length > 3 ? ` 외 ${failed.length - 3}종목` : ''
    parts.push(`${head}${more} 뉴스를 불러오지 못했어요.`)
  }
  if (omitted.length) parts.push(`종목이 많아 ${omitted.length}종목은 빠졌어요.`)
  return parts.length ? parts.join(' ') : null
}

/** 시장 기사 출처 일부가 실패했을 때의 안내. 없으면 null. */
export function macroFailNote(r: Pick<MacroNewsResponse, 'failed_sources'> | undefined | null): string | null {
  return r && r.failed_sources?.length ? '일부 출처의 뉴스를 불러오지 못했어요.' : null
}

/**
 * 기사 시각 — 1시간 안은 'n분 전', 24시간 안은 'n시간 전', 그 뒤는 '12.3' (월.일).
 * `timeZone` 을 주면 그 시간대의 날짜, 없으면 브라우저 시간대.
 */
export function newsTimeLabel(ts: number, nowSec: number, timeZone?: string): string {
  const d = nowSec - ts
  if (!Number.isFinite(ts) || ts <= 0) return ''
  if (d < 60) return '방금'
  if (d < 3600) return `${Math.floor(d / 60)}분 전`
  if (d < 86400) return `${Math.floor(d / 3600)}시간 전`
  const parts = new Intl.DateTimeFormat('en-US', { month: 'numeric', day: 'numeric', ...(timeZone ? { timeZone } : {}) })
    .formatToParts(new Date(ts * 1000))
  const m = parts.find(p => p.type === 'month')?.value ?? ''
  const day = parts.find(p => p.type === 'day')?.value ?? ''
  return `${m}.${day}`
}

/**
 * 비로그인 미리보기 — 예전 섞인 예시 목록(`demoNews()`, ticker 'MACRO' | 종목)을 두 갈래 모양으로.
 * 예시는 흐림 아래에서만 보인다.
 */
export function splitDemoNews(
  items: { ticker: string; headline: string; url: string; datetime: number }[],
): { macro: MacroNewsResponse; stocks: StockNewsResponse } {
  const isMacro = (t: string) => (t ?? '').trim().toUpperCase() === 'MACRO'
  const macroItems: MacroNewsItem[] = items.filter(i => isMacro(i.ticker))
    .map(i => ({ ...i, ticker: 'MACRO', topic: null, source: '' }))
  const stockItems: StockNewsItem[] = items.filter(i => !isMacro(i.ticker))
    .map(i => ({ ...i, tickers: [i.ticker], source: '' }))
  const tickers: StockNewsTicker[] = [...new Set(stockItems.map(i => i.ticker))]
    .map(t => ({ ticker: t, status: 'ok' as const, count: stockItems.filter(i => i.ticker === t).length }))
  return {
    macro: { market: '', items: macroItems, failed_sources: [], sources: 1 },
    stocks: { market: '', per_ticker: 8, window_days: 7, items: stockItems, tickers, failed: [], omitted: [] },
  }
}

/** 뉴스 목록 한 줄의 React key — 목록 안에서 늘 다르다 (점검 2026-12-04).
 *  예전 `url || headline` 은 비로그인 예시(주소가 전부 '#')에서 같은 key 경고를 냈고, 실제 응답도 같은
 *  기사가 두 번 실리면 겹칠 수 있다. 순번을 붙인다 — 목록은 응답 그대로 그리고 줄 안에 상태가 없다. */
export function newsRowKey(n: { url?: string | null; headline?: string | null }, i: number): string {
  const url = (n.url ?? '').trim()
  return `${i}:${url && url !== '#' ? url : (n.headline ?? '')}`
}
