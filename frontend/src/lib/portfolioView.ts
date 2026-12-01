/**
 * lib/portfolioView.ts
 * ────────────────────
 * 보유 표·거래 내역·확인 창에 쓰는 순수 규칙 (표기·정렬·서버 응답 해석).
 *
 * node 가 그대로 읽는다 — React·`@/` 별칭을 import 하지 않는다
 * (e2e/unit/portfolioView.test.mjs).
 */
import { formatMoney, type Market } from './market'
import { priceMarketOf } from './chartProvider'
import type { HoldingDeletePreview } from '../types'

// ── 통화 ─────────────────────────────────────────────────────────────────────

/** 이 티커의 금액을 어느 통화로 적을지. 통화는 화면 시장이 아니라 **티커**가
 *  정한다 (CLAUDE.md §2.4). 현금(CASH)은 티커에 시장이 없으니 그 포트폴리오의
 *  시장을 따른다 — 시장별로 갈린 포트폴리오라 현금 통화는 화면 시장과 같다. */
export const moneyMarketOf = (ticker: string, portfolioMarket: Market): Market =>
  ticker === 'CASH' ? portfolioMarket : priceMarketOf(ticker)

/** 부호를 통화기호 **앞**에 둔 금액 (`+$540.00`, `-₩3,000`). 0 은 부호 없이. */
export function signedMoney(v: number | null | undefined, market: Market): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const sign = v > 0 ? '+' : v < 0 ? '-' : ''
  return sign + formatMoney(Math.abs(v), market)
}

/** 수량 표기 — 부동소수 찌꺼기(0.30000000000000004)를 걷고 소수 6자리까지. */
export function fmtQty(q: number | null | undefined): string {
  if (q == null || !Number.isFinite(q)) return '—'
  return String(Number(q.toFixed(6)))
}

const signedQty = (q: number) => (q > 0 ? '+' : '') + fmtQty(q)

// ── 거래 유형 ─────────────────────────────────────────────────────────────────

/** 거래 내역의 유형 이름. 예전에는 원시 코드(ADD·SOLD·DEPOSIT)를 그대로 그렸다
 *  (ISSUES P-17). 모르는 코드는 지어내지 않고 받은 그대로 보인다. */
export const TRADE_TYPE_LABEL: Record<string, string> = {
  ADD: '매수', BUY: '매수',
  SOLD: '매도', SELL: '매도',
  DEPOSIT: '입금', WITHDRAW: '출금',
  // ✎ 보유 수정이 남기는 정정 거래 — q 는 수량 변화, price 는 원가 변화 (현금 영향 없음).
  ADJUST: '정정',
  // 옛 기록에 남은 수량 정정.
  UPDATE: '수량 정정',
}
export const tradeTypeLabel = (type: string) => TRADE_TYPE_LABEL[type] ?? type

export const isBuyType  = (type: string) => type === 'ADD' || type === 'BUY'
export const isSellType = (type: string) => type === 'SOLD' || type === 'SELL'

/** 거래 유형 색. 매수 초록 · 매도 빨강 · 입금 주황 · 출금 장미색 · 정정 보라 · 그 밖 회색.
 *
 *  예전에는 매수가 아니면 전부 빨강이라 **입금이 매도와 같은 색**이었다. 입출금 색은
 *  자산 곡선의 입금·출금 표식(◆)과 같다. 정정은 돈이 오가지 않는 기록이라 손익
 *  색(초록·빨강)을 쓰지 않는다. */
export function tradeTypeColor(type: string): string {
  if (isBuyType(type))  return '#10b981'
  if (isSellType(type)) return '#ef4444'
  if (type === 'DEPOSIT')  return '#f59e0b'
  if (type === 'WITHDRAW') return '#f43f5e'
  if (type === 'ADJUST' || type === 'UPDATE') return '#a78bfa'
  return '#94a3b8'
}

/** 정정(ADJUST) 거래 한 줄 요약: "수량 +3 · 원가 +$540.00".
 *  q 는 수량 변화, price 는 **총원가** 변화다 (단가가 아니다). 0 인 쪽은 뺀다. */
export function adjustSummary(t: { q: number | null; price: number | null }, market: Market): string {
  const parts: string[] = []
  const q = Number(t.q ?? 0)
  const c = Number(t.price ?? 0)
  if (Number.isFinite(q) && q !== 0) parts.push(`수량 ${signedQty(q)}`)
  if (Number.isFinite(c) && c !== 0) parts.push(`원가 ${signedMoney(c, market)}`)
  return parts.length ? parts.join(' · ') : '변동 없음'
}

// ── 보유 행의 가격 출처 ───────────────────────────────────────────────────────

export type PriceSource = 'live' | 'close' | 'last_close' | 'cost'

export interface PricedRow {
  current_price?: number | null
  pnl_pct?: number | null
  chg_pct?: number | null
  price_source?: PriceSource | string | null
}

/** 시세가 있는 행인가. 없으면 서버는 원가로 평가한다 (price_source 'cost').
 *
 *  옛 응답(price_source 없음)은 시세가 없을 때 현재가 0 을 보냈다 — 주식 현재가가
 *  0 인 일은 없으므로 그것도 '시세 없음' 으로 읽는다. 그러지 않으면 $0.00 ·
 *  **−100.00%** 가 '전액 손실' 처럼 보인다 (ISSUES P-7). */
export function hasMarketPrice(h: PricedRow): boolean {
  if (h.price_source === 'cost') return false
  return h.current_price != null && Number.isFinite(h.current_price) && h.current_price > 0
}

/** 화면에 보일 누적 수익률 — 시세가 없으면 null ('—'). */
export const shownPnlPct = (h: PricedRow): number | null =>
  hasMarketPrice(h) && h.pnl_pct != null && Number.isFinite(h.pnl_pct) ? h.pnl_pct : null

/** 화면에 보일 일변동률 — 시세가 없으면 null ('—'). */
export const shownChgPct = (h: PricedRow): number | null =>
  hasMarketPrice(h) && h.chg_pct != null && Number.isFinite(h.chg_pct) ? h.chg_pct : null

// ── 보유 표 정렬 ──────────────────────────────────────────────────────────────

export type HoldingSortKey = 'ticker' | 'weight' | 'market_value' | 'pnl_pct' | 'chg_pct'
export type SortDir = 'asc' | 'desc'

export interface SortableHolding extends PricedRow {
  ticker: string
  weight?: number | null
  market_value?: number | null
}

/** 보유 표 정렬. **값 없음(—)은 방향과 무관하게 맨 아래** — 오름차순에서 '모름' 이
 *  맨 위로 올라오면 가장 나쁜 종목처럼 보인다. 수익률·일변동은 화면에 보이는 값
 *  (`shownPnlPct`·`shownChgPct`)으로 정렬한다 — 시세 없는 종목의 옛 −100% 가
 *  꼴찌로 정렬되면 안 된다. 같은 값이면 원래 순서를 지킨다. */
export function sortHoldings<T extends SortableHolding>(
  rows: readonly T[],
  key: HoldingSortKey,
  dir: SortDir,
  labelOf: (h: T) => string = h => h.ticker,
): T[] {
  const val = (h: T): number | string | null => {
    switch (key) {
      case 'ticker':       return labelOf(h)
      case 'pnl_pct':      return shownPnlPct(h)
      case 'chg_pct':      return shownChgPct(h)
      case 'weight':       return h.weight != null && Number.isFinite(h.weight) ? h.weight : null
      case 'market_value': return h.market_value != null && Number.isFinite(h.market_value) ? h.market_value : null
    }
  }
  const sgn = dir === 'asc' ? 1 : -1
  return rows
    .map((h, i) => ({ h, i, v: val(h) }))
    .sort((a, b) => {
      if (a.v == null && b.v == null) return a.i - b.i
      if (a.v == null) return 1
      if (b.v == null) return -1
      const c = typeof a.v === 'string' || typeof b.v === 'string'
        ? String(a.v).localeCompare(String(b.v), 'ko')
        : (a.v as number) - (b.v as number)
      return c !== 0 ? sgn * c : a.i - b.i
    })
    .map(x => x.h)
}

/** 휴대폰 보유 카드의 정렬 고르기. 카드에는 누를 머리글이 없어 select 하나로 고른다.
 *  값은 `'key:dir'`, 정렬 해제는 `''`. 표 머리글과 **같은 상태**를 쓰므로 (화면 폭을
 *  바꿔도 순서가 그대로) 머리글로 만들 수 있는 조합은 전부 여기에도 있어야 한다 —
 *  없으면 select 가 '기본 순서' 를 가리키는데 목록은 정렬된 채로 보인다. */
export const HOLDING_SORT_CHOICES: readonly { value: string; label: string }[] = [
  { value: '',                  label: '기본 순서' },
  { value: 'market_value:desc', label: '평가액 큰 순' },
  { value: 'market_value:asc',  label: '평가액 작은 순' },
  { value: 'pnl_pct:desc',      label: '수익률 높은 순' },
  { value: 'pnl_pct:asc',       label: '수익률 낮은 순' },
  { value: 'chg_pct:desc',      label: '일변동 높은 순' },
  { value: 'chg_pct:asc',       label: '일변동 낮은 순' },
  { value: 'weight:desc',       label: '비중 큰 순' },
  { value: 'weight:asc',        label: '비중 작은 순' },
  { value: 'ticker:asc',        label: '이름 오름차순' },
  { value: 'ticker:desc',       label: '이름 내림차순' },
]

const SORT_KEYS: readonly HoldingSortKey[] = ['ticker', 'weight', 'market_value', 'pnl_pct', 'chg_pct']

export function sortChoiceValue(sort: { key: HoldingSortKey; dir: SortDir } | null): string {
  return sort ? `${sort.key}:${sort.dir}` : ''
}

/** select 값 → 정렬 상태. 모르는 값은 정렬 해제(null) — 지어낸 순서로 늘어놓지 않는다. */
export function sortFromChoice(value: string): { key: HoldingSortKey; dir: SortDir } | null {
  const [k, d] = String(value ?? '').split(':')
  if (!SORT_KEYS.includes(k as HoldingSortKey)) return null
  if (d !== 'asc' && d !== 'desc') return null
  return { key: k as HoldingSortKey, dir: d }
}

// ── 보유 '기록에서 지우기' 미리보기 ───────────────────────────────────────────

/** 확인 창 본문. 보유 삭제는 '팔았다' 가 아니라 **기록을 지운다** — 평가액이 아니라
 *  순원가가 현금으로 돌아오고, 그 종목의 과거 매도와 실현손익도 같이 사라진다
 *  (ISSUES P-16). 실제로 판 것이면 매도로 기록하라고 안내한다. */
export function deletePreviewMessage(p: HoldingDeletePreview | null, market: Market, failed = false): string {
  const tail =
    '실제로 판 것이라면 지우지 말고 \'매도\' 로 기록하세요. ' +
    '기록에서 지우면 이 종목을 산 적이 없던 것으로 수익률·그래프가 다시 계산됩니다.'
  if (!p) {
    return (failed
      ? '돌려받는 현금을 미리 계산하지 못했습니다. 지우면 이 종목의 거래 기록이 모두 사라지고 사용한 현금(순원가)이 되돌아옵니다.'
      : '이 종목의 거래 기록이 모두 사라지고 사용한 현금(순원가)이 되돌아옵니다.') + '\n\n' + tail
  }
  const cash = p.cash_restored
  const cashLine = cash != null && Number.isFinite(cash) && cash < 0
    ? `현금에서 빠지는 금액 ${formatMoney(Math.abs(cash), market)}`
    : `현금으로 돌려받는 금액 ${formatMoney(cash, market)}`
  const pnlLine = `함께 사라지는 실현손익 ${
    p.realized_pnl_removed == null ? '— (계산 불가)' : signedMoney(p.realized_pnl_removed, market)}`
  return `${cashLine}\n${pnlLine}\n지워지는 거래 ${p.trades_removed}건\n\n${tail}`
}

// ── 등록(/setup) 충돌 ─────────────────────────────────────────────────────────

type ErrLike = { response?: { status?: number; data?: unknown } } | null | undefined

/** 등록이 409 로 막힌 이유 코드. `{detail, code}` 와 `{detail: {detail, code}}` 를 다 읽는다
 *  (FastAPI 는 HTTPException 의 dict detail 을 한 겹 더 싼다). */
export function setupConflictCode(err: unknown): string | null {
  const r = (err as ErrLike)?.response
  if (r?.status !== 409) return null
  const d = r.data as { code?: unknown; detail?: { code?: unknown } | unknown } | undefined
  const code = d?.code ?? (d?.detail as { code?: unknown } | undefined)?.code
  return typeof code === 'string' ? code : null
}

/** 409 응답의 사용자용 문장 (없으면 null). */
export function conflictDetail(err: unknown): string | null {
  const d = (err as ErrLike)?.response?.data as { detail?: unknown } | undefined
  const det = d?.detail
  if (typeof det === 'string') return det.trim() || null
  const inner = (det as { detail?: unknown; message?: unknown } | undefined)
  const s = inner?.detail ?? inner?.message
  return typeof s === 'string' && s.trim() ? s.trim() : null
}

// ── 최초 입금 재계산 안내 (ISSUES N3) ─────────────────────────────────────────

/** 서버의 `initial_deposit_adjusted` — 모르는 서버(옛 버전·다른 경로)도 받도록 전부 선택. */
export interface DepositAdjusted {
  /** 서버가 쓴 안내 문장. **있으면 그대로 보인다** (routers/portfolio.py `_early_buy_message`). */
  message?: unknown
  date?: unknown
  q?: unknown
  previous_date?: unknown
  previous_q?: unknown
}

const isDay = (v: unknown): v is string => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}/.test(v)
const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/**
 * 최초 입금을 다시 계산했다는 안내 본문. 없으면(`null`·빈 응답) null — 안내를 띄우지 않는다.
 *
 * 사고(N3): 화면이 "최초 입금일(`previous_date`)보다 이른 매수라…" 를 **스스로 지어** 적었다.
 * `previous_date` 는 이번 쓰기 직전의 입금일이라 두 번째 이른 매수부터는 이미 당겨진
 * 날짜였고, 10-20 매수를 "10-05 보다 이른 매수" 라고 말했다. 어느 날짜가 '등록일' 인지,
 * 현금이 그대로인지는 서버만 안다. 그래서
 *   · 서버가 문장(`message`)을 주면 그것만 보인다.
 *   · 안 주면 서버가 준 **값**(입금 날짜·금액의 전→후)만 옮기고, 이유·날짜 비교·현금에
 *     대한 서술은 붙이지 않는다. 값이 모자라면 날짜 없는 한 줄만.
 */
export function depositNoticeText(adj: DepositAdjusted | null | undefined, market: Market): string | null {
  if (!adj || typeof adj !== 'object') return null
  if (typeof adj.message === 'string' && adj.message.trim()) return adj.message.trim()
  // 응답이 왔다는 것(= 서버가 최초 입금 기록을 고쳤다)만 말하고, 바뀐 값은 서버 값 그대로.
  if (isDay(adj.previous_date) && isDay(adj.date) && isNum(adj.previous_q) && isNum(adj.q)) {
    return '최초 입금 기록이 바뀌었습니다.\n' +
      `${adj.previous_date.slice(0, 10)} · ${formatMoney(adj.previous_q, market)} → ` +
      `${adj.date.slice(0, 10)} · ${formatMoney(adj.q, market)}`
  }
  return '거래 내역에서 바뀐 최초 입금 기록을 확인해 주세요.'
}

// ── 자산곡선 머리말 (운영자 결정 O-1 · O-3) ───────────────────────────────────

/** `/metrics` 의 곡선 시작 필드 (서버 `portfolio_calculator.history_window`). */
export interface HistoryWindow {
  history_truncated?: boolean
  history_start?: string | null
  history_reason?: 'retention' | 'no_prices' | null
  history_years?: number
}

/** 곡선이 첫 거래보다 늦게 시작할 때 차트 위에 붙일 문장. 안 잘렸으면 null.
 *  이유가 둘이다 — 첫 거래가 일봉 보관 범위(최근 N년)보다 이르거나('retention'), 보관 범위
 *  안인데 그 앞 일봉이 없거나('no_prices'). 이유를 모르는 옛 응답은 보관 범위 문장이다. */
export function historyNoteText(h: HistoryWindow | null | undefined): string | null {
  if (!h?.history_truncated || !h.history_start) return null
  const years = h.history_years ?? 5
  if (h.history_reason === 'no_prices') {
    return `총자산 수익률은 ${h.history_start}부터 계산합니다 — 첫 거래일부터 그날 전까지의 일봉이 없습니다`
  }
  return `총자산 수익률은 최근 ${years}년(${h.history_start}~) 기준입니다 — 일봉은 최근 ${years}년만 보관합니다`
}

/** 곡선 마지막 점의 '시간외 가격' 표시 — 서버가 그 점에 시간외 **체결**이 들어갔다고 할 때만
 *  ('pre'·'post', `last_point_session`). 정규장 종가·확정 종가('regular'·'closed')에는 없다. */
export function afterHoursLabel(session: string | null | undefined): { text: string; title: string } | null {
  if (session !== 'pre' && session !== 'post') return null
  return {
    text: '시간외 가격',
    title: `마지막 점은 ${session === 'pre' ? '장 시작 전' : '장 마감 뒤'} 시간외 체결 가격입니다 — 정규장 종가가 아닙니다`,
  }
}

/** 보유 행 일변동 칸의 '배당락' 표시 (운영자 결정 2026-11-30). 서버가 그 행의 `as_of` 세션이
 *  배당락일이라고 **측정했을 때만**(`ex_dividend === true`) — 모름(null)·아님(false)은 없다.
 *  행의 등락은 수정 종가(배당 포함 총수익)라 그날은 종목 상세의 체결가 등락과 배당만큼 다르다.
 *  배당 금액의 통화는 화면 시장이 아니라 티커가 정한다 (§2.4). */
export function exDividendLabel(h: {
  ticker: string
  as_of?: string | null
  ex_dividend?: boolean | null
  ex_dividend_amount?: number | null
}): { text: string; title: string } | null {
  if (h.ex_dividend !== true) return null
  const amt = h.ex_dividend_amount
  const per = amt != null && Number.isFinite(amt) && amt > 0
    ? ` · 주당 배당 ${formatMoney(amt, priceMarketOf(h.ticker))}`
    : ''
  return {
    text: '배당락',
    title: `${h.as_of ? `${h.as_of} ` : ''}배당락일 — 배당을 포함한 등락입니다 (종목 상세의 체결가 등락과 배당만큼 다를 수 있음)${per}`,
  }
}
