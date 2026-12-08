/**
 * components/portfolio/NewsPanel.tsx
 * ──────────────────────────────────
 * 포트폴리오(/terminal) 오른쪽 패널의 '뉴스' 탭 — [시장 | 종목] 두 갈래 (운영자 요청 2026-12-04).
 *
 * 예전에는 보유 종목 기사(종목당 2건)와 시장 기사를 한 목록에 섞어 18건으로 잘랐다. 이제
 *   · 시장·매크로: 금리·환율·지수·정책 같은 시장 전반 기사 (`GET /api/market/news/macro`)
 *   · 종목: 보유 종목별 기사, 종목당 최대 8건·최근 7일 (`GET /api/market/news/stocks`) — 종목 칩으로 거른다.
 * 고른 갈래는 브라우저에 기억한다 (없으면 보유가 있을 때 '종목').
 * 순수 규칙은 lib/newsFeed.ts (node 단위 검사).
 */
import { useEffect, useMemo, useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useDemoQuery } from '@/lib/useDemoQuery'
import { useAuth } from '@/lib/AuthContext'
import { useMarket } from '@/lib/useMarket'
import { displayTicker } from '@/lib/useTickerNames'
import { demoNews } from '@/lib/demoData'
import { errorText } from '@/components/serverError'
import { getMacroNews, getStockNews } from '@/api'
import {
  NEWS_KINDS, NEWS_KIND_STORAGE_KEY, defaultNewsKind, isNewsKind, filterStockNews, validTickerFilter,
  stockEmptyMessage, stockFailNote, macroFailNote, newsTimeLabel, splitDemoNews, newsRowKey,
  hasTranslatedTitles, originalTitleTip, translationRetryMs,
  type NewsKind,
} from '@/lib/newsFeed'
import { AI_LABEL_TITLE } from '@/components/Disclaimer'

const PER_TICKER = 8
// 미국 기사 제목은 서버가 한국어로 옮겨 준다 (services/headline_ko) — 옮긴 제목이 있으면 목록 위에 표지.
const TRANSLATED_NOTE = `${AI_LABEL_TITLE} · 원문은 제목에 마우스를 올리면 보여요.`

function readStoredKind(): NewsKind | null {
  try {
    const v = window.localStorage.getItem(NEWS_KIND_STORAGE_KEY)
    return isNewsKind(v) ? v : null
  } catch {
    return null           // 저장소를 못 쓰는 브라우저(사생활 보호 모드 등) — 기본값으로
  }
}

function storeKind(k: NewsKind) {
  try { window.localStorage.setItem(NEWS_KIND_STORAGE_KEY, k) } catch { /* 기억만 못 할 뿐이다 */ }
}

interface Props {
  /** 보유 종목 티커 (콤마 구분 — 화면의 보유 조회 키와 같다). 빈 문자열이면 보유 없음. */
  holdTickers: string
  /** 보유 조회가 아직 끝나지 않았다 — 그동안 '보유 종목이 없어요' 를 띄우지 않는다. */
  holdingsLoading: boolean
  names: Record<string, string>
}

export default function NewsPanel({ holdTickers, holdingsLoading, names }: Props) {
  const market = useMarket()
  const { loading: authLoading, isAuthed } = useAuth()
  const checking = authLoading && !isAuthed
  const hasHoldings = !!holdTickers
  const [chosen, setChosen] = useState<NewsKind | null>(readStoredKind)
  const kind = defaultNewsKind(chosen, hasHoldings)
  const [tickerSel, setTickerSel] = useState<string | null>(null)
  useEffect(() => { setTickerSel(null) }, [market])

  const demo = useMemo(() => splitDemoNews(demoNews()), [market])   // eslint-disable-line react-hooks/exhaustive-deps

  const macroQ = useDemoQuery(['news-macro'], getMacroNews, demo.macro,
    { enabled: kind === 'macro', staleTime: 300_000,
      refetchInterval: (query) => translationRetryMs(query.state.data, query.state.dataUpdateCount) })
  // 서버가 보유를 직접 읽는다. 키의 holdTickers 는 보유가 바뀌면 다시 받으라는 표시일 뿐이다.
  const stocksQ = useDemoQuery(['news-stocks', holdTickers, PER_TICKER],
    () => getStockNews(PER_TICKER), demo.stocks,
    { enabled: kind === 'stocks' && hasHoldings, staleTime: 300_000,
      refetchInterval: (query) => translationRetryMs(query.state.data, query.state.dataUpdateCount) })

  const label = (t: string) => displayTicker(t, names)
  const now = Math.floor(Date.now() / 1000)
  const q = kind === 'macro' ? macroQ : stocksQ
  // 실패는 쿼리마다 이름으로 읽는다 — '없음' 과 '못 받음' 을 가르는 판정기(test_empty_is_not_failed)가 컴포넌트 안의
  // `macroQ.isError`·`stocksQ.isError` 를 찾는다. 별칭 q 만 읽으면 가드가 있어도 없는 것으로 본다.
  const failed = kind === 'macro' ? macroQ.isError : stocksQ.isError
  const loading = checking || q.isLoading || (q.isFetching && !q.data)

  const pick = (k: NewsKind) => { setChosen(k); storeKind(k) }

  const stockTickers = stocksQ.data?.tickers ?? []
  const sel = validTickerFilter(tickerSel, stockTickers)
  const stockItems = filterStockNews(stocksQ.data?.items ?? [], sel)
  const selTicker = stockTickers.find(t => t.ticker === sel)

  return (
    <div className="h-full flex flex-col overflow-hidden">
      <div className="flex-shrink-0 space-y-2 border-b border-[#1e2d40] bg-[#060b14] px-3 py-2.5">
        <div className="flex items-center gap-1.5" role="group" aria-label="뉴스 종류">
          {NEWS_KINDS.map(k => (
            <button key={k.key} type="button" onClick={() => pick(k.key)} aria-pressed={kind === k.key}
              className={cn('chip flex-1 md:flex-none px-3 py-1.5 text-[12px] max-md:min-h-[40px] max-md:text-[13px]',
                kind === k.key && 'chip-on')}>
              {k.label}
            </button>
          ))}
          <button type="button" onClick={() => q.refetch()} disabled={q.isFetching || checking}
            aria-label="뉴스 다시 불러오기" title="다시 불러오기"
            className="ml-auto flex-shrink-0 p-2 text-[#94a3b8] hover:text-[#e2e8f0] disabled:opacity-40 transition-colors">
            <RefreshCw className={cn('w-3.5 h-3.5', q.isFetching && 'animate-spin')} />
          </button>
        </div>
        {kind === 'stocks' && stockTickers.length > 0 && (
          // 줄을 바꿔 다 보이게 한다 — 옆으로 숨기면 마우스로는 뒤쪽 종목을 찾기 어렵다. 종목이 많으면 세 줄까지만 보이고 안에서 내린다.
          <div className="flex max-h-[108px] flex-wrap gap-1.5 overflow-y-auto max-md:max-h-[136px]" role="group" aria-label="종목 거르기">
            <button type="button" onClick={() => setTickerSel(null)} aria-pressed={!sel}
              className={cn('chip flex-shrink-0 px-2.5 py-1 text-[11px] max-md:min-h-[36px] max-md:text-[12px]', !sel && 'chip-on')}>
              전체
            </button>
            {stockTickers.map(t => (
              <button key={t.ticker} type="button" onClick={() => setTickerSel(t.ticker)} aria-pressed={sel === t.ticker}
                title={t.status === 'failed' ? '불러오지 못했어요' : `${t.count}건`}
                className={cn('chip flex-shrink-0 px-2.5 py-1 text-[11px] max-md:min-h-[36px] max-md:text-[12px]',
                  sel === t.ticker && 'chip-on', t.status === 'failed' && sel !== t.ticker && 'opacity-60')}>
                {label(t.ticker)}
                <span className="tabular-nums opacity-70">{t.status === 'failed' ? '!' : t.count}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto">
        {kind === 'stocks' && !hasHoldings && !holdingsLoading && !checking ? (
          <Empty text="보유 종목이 없어요" sub="종목을 추가하면 종목별 뉴스를 모아 보여 줘요." />
        ) : loading || (kind === 'stocks' && holdingsLoading) ? (
          <Skeleton />
        ) : failed ? (
          <div className="p-6 text-center">
            <p className="text-sm text-[#ef4444]">뉴스를 불러오지 못했어요</p>
            <p className="mt-1 text-[12px] text-[#94a3b8] break-keep">{errorText(q.error)}</p>
          </div>
        ) : kind === 'macro' ? (
          <>
            {macroFailNote(macroQ.data) && <Note text={macroFailNote(macroQ.data)!} />}
            {hasTranslatedTitles(macroQ.data?.items) && <Note text={TRANSLATED_NOTE} />}
            {(macroQ.data?.items ?? []).length === 0
              ? <Empty text="최근 시장 뉴스가 없어요" />
              : <ul className="divide-y divide-[#0f172a]">
                  {macroQ.data!.items.map((n, i) => (
                    <NewsRow key={newsRowKey(n, i)} url={n.url} headline={n.headline} tip={originalTitleTip(n)}
                      source={n.source} time={newsTimeLabel(n.datetime, now)}
                      tags={n.topic ? [{ text: n.topic, accent: true }] : []} />
                  ))}
                </ul>}
          </>
        ) : (
          <>
            {!sel && stockFailNote(stocksQ.data?.failed ?? [], stocksQ.data?.omitted ?? [], label)
              && <Note text={stockFailNote(stocksQ.data?.failed ?? [], stocksQ.data?.omitted ?? [], label)!} />}
            {hasTranslatedTitles(stockItems) && <Note text={TRANSLATED_NOTE} />}
            {stockItems.length === 0
              ? <Empty text={sel ? stockEmptyMessage(selTicker) : '보유 종목의 최근 뉴스가 없어요.'} />
              : <ul className="divide-y divide-[#0f172a]">
                  {stockItems.map((n, i) => (
                    <NewsRow key={newsRowKey(n, i)} url={n.url} headline={n.headline} tip={originalTitleTip(n)}
                      source={n.source} time={newsTimeLabel(n.datetime, now)}
                      // 한 종목만 볼 때는 그 종목 표지가 군더더기다 — 함께 걸린 다른 종목만 적는다.
                      tags={(n.tickers?.length ? n.tickers : [n.ticker])
                        .filter(t => !sel || t !== sel).map(t => ({ text: label(t), accent: false }))} />
                  ))}
                </ul>}
          </>
        )}
      </div>
    </div>
  )
}

function NewsRow({ url, headline, tip, source, time, tags }: {
  url: string; headline: string; tip?: string; source: string; time: string; tags: { text: string; accent: boolean }[]
}) {
  return (
    <li>
      <a href={url || undefined} target="_blank" rel="noopener noreferrer"
        className="block px-3.5 py-3 hover:bg-[#0a1525] transition-colors">
        <div className="mb-1.5 flex min-w-0 items-center gap-1.5">
          {tags.map(t => (
            <span key={t.text} className={cn('badge flex-shrink-0 text-[10px]', t.accent ? 'badge-accent' : 'badge-info')}>
              {t.text}
            </span>
          ))}
          <span className="min-w-0 truncate text-[11px] text-[#94a3b8]">
            {[source, time].filter(Boolean).join(' · ')}
          </span>
        </div>
        <p className="text-sm text-[#cbd5e1] leading-relaxed line-clamp-2 break-keep [overflow-wrap:anywhere]" title={tip}>{headline}</p>
      </a>
    </li>
  )
}

function Empty({ text, sub }: { text: string; sub?: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1.5 p-8 text-center">
      <p className="text-sm text-[#94a3b8] break-keep">{text}</p>
      {sub && <p className="text-[12px] text-[#64748b] break-keep">{sub}</p>}
    </div>
  )
}

function Note({ text }: { text: string }) {
  return <p className="border-b border-[#1e2d40] px-3.5 py-2 text-[11px] text-[#94a3b8] break-keep">{text}</p>
}

function Skeleton() {
  return (
    <div aria-busy="true" aria-label="뉴스 불러오는 중" className="divide-y divide-[#0f172a]">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="px-3.5 py-3">
          <div className="mb-2 h-3 w-28 animate-pulse rounded bg-[#0d1526]" />
          <div className="mb-1.5 h-3.5 w-full animate-pulse rounded bg-[#0d1526]" />
          <div className="h-3.5 w-2/3 animate-pulse rounded bg-[#0d1526]" />
        </div>
      ))}
    </div>
  )
}
