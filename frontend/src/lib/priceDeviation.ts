/**
 * lib/priceDeviation.ts
 * ─────────────────────
 * 거래 가격이 **그날 종가**와 10% 이상 다른가 — 기록 전 확인창의 판정과 문장 (운영자 요청 2026-12-04).
 *
 * 쓰는 곳: 등록 마법사(여러 줄은 한 창에 모아서) · 추가 매수/매도(데스크탑 단계 입력 · 휴대폰 전체 화면) ·
 * 보유 행 '매도' · 거래 내역 ✎ 수정(가격이나 날짜를 바꿨을 때만). 서버는 막지 않는다 — 시간외 체결처럼
 * 실제로 그 가격일 수 있다. 확인만 받는다.
 *
 * 기준 값은 GET /api/portfolio/close-on 의 답 그대로다 — 휴장일이면 직전 거래일 종가와 **그 날짜**,
 * 확정 전 오늘이면 현재가. 종가를 모르면(조회 실패 · null · 0) 판정하지 않는다: `priceDeviation` 이
 * null 을 준다 — '모름' 을 0% 로 위장하지 않는다 (CLAUDE.md §2.3).
 *
 * 경계(정확히 10%)는 **포함**한다. 부동소수로 |p−c|/c 를 재면 정확히 10% 인 값이 0.0999… 로
 * 떨어진다 (실측: $11.11 vs $10.10 → 0.09999999999999998). 그래서 1/10000 단위 정수로 바꿔
 * |P−C|×10 ≥ C 로 비교한다 — 입력칸이 받는 가장 잘은 단위가 $1 미만의 소수 4자리다.
 *
 * node 가 그대로 읽는다 (e2e/unit/priceDeviation.test.mjs) — React·`@/` 별칭을 import 하지 않는다.
 */
import { formatPrice } from './market'
import { answerMarket, type CloseOnAnswer } from './tradeEntry'

/** 확인창을 띄우는 차이(%, 정수) — |입력가 − 종가| ÷ 종가 가 이 값 **이상**이면. */
export const PRICE_WARN_PCT = 10

/** 1/10000 단위 정수 — 비교를 부동소수 오차 밖으로 꺼낸다. */
const SCALE = 10_000
const units = (x: number) => Math.round(x * SCALE)

export interface PriceDeviation {
  /** 종가 대비 차이(%) — 입력가가 높으면 양수. 소수 1자리로 반올림한 값 (화면에 그대로 쓴다) */
  pct: number
  /** |차이| ÷ 종가 ≥ 10% */
  exceeds: boolean
}

/** 입력가가 종가와 얼마나 다른가. 종가·입력가가 유효한 양수가 아니면 null (판정하지 않는다). */
export function priceDeviation(
  price: number | null | undefined,
  close: number | null | undefined,
): PriceDeviation | null {
  const p = Number(price)
  const c = Number(close)
  if (price == null || close == null || !Number.isFinite(p) || !Number.isFinite(c) || p <= 0 || c <= 0) return null
  const P = units(p)
  const C = units(c)
  if (C <= 0) return null
  const diff = Math.abs(P - C)
  // 정수끼리: |P−C| / C ≥ 10/100  ⇔  |P−C| × 100 ≥ C × 10
  const exceeds = diff * 100 >= C * PRICE_WARN_PCT
  // 표시는 0.1% 단위 — 경계를 넘었는데 '9.9%' 로 보이는 일은 없다(넘었으면 반올림해도 10.0 이상).
  const tenths = Math.round((diff * 1000) / C)
  const pct = tenths === 0 ? 0 : (P > C ? tenths : -tenths) / 10
  return { pct, exceeds }
}

// ── 확인창 문장 ──────────────────────────────────────────────────────────────

export type TradeSide = 'BUY' | 'SELL'

/** 확인이 필요한 거래 하나. `label` 은 여러 줄을 한 창에 모을 때의 종목 이름. */
export interface PriceWarn {
  side: TradeSide
  price: number
  answer: CloseOnAnswer
  pct: number
  label?: string
}

/** 10% 이상 다르면 확인할 거래를, 아니면(또는 종가를 모르면) null. */
export function checkTradePrice(
  side: string,
  price: number | null | undefined,
  answer: CloseOnAnswer | null | undefined,
  label?: string,
): PriceWarn | null {
  if (!answer) return null
  const d = priceDeviation(price, answer.close)
  if (!d || !d.exceeds) return null
  return { side: side === 'SELL' ? 'SELL' : 'BUY', price: Number(price), answer, pct: d.pct, ...(label ? { label } : {}) }
}

/** 기준 값의 이름 — '2026-11-20 종가' · '직전 거래일 2026-11-25 종가' · '현재가'.
 *  날짜는 입력칸과 같은 YYYY-MM-DD (휴장일이면 실제로 쓴 날짜를 보인다). */
export function closeRefLabel(a: Pick<CloseOnAnswer, 'source' | 'date_used' | 'date_requested'>): string {
  if (a.source === 'live') return '현재가'
  return a.date_used === a.date_requested ? `${a.date_used} 종가` : `직전 거래일 ${a.date_used} 종가`
}

const sideWord = (s: TradeSide) => (s === 'SELL' ? '매도가' : '매수가')
const pctText = (pct: number) => `${Math.abs(pct).toFixed(1)}%`
const way = (pct: number) => (pct > 0 ? '높' : '낮')

/** 한 거래의 문장 — '입력한 매수가 $250.00 은 2026-11-20 종가 $220.00 보다 13.6% 높습니다.'
 *  통화는 화면 시장이 아니라 종목(응답의 currency)으로 정한다 (§2.4). */
export function priceWarnSentence(w: PriceWarn): string {
  const mk = answerMarket(w.answer)
  const who = w.label ? `${w.label} ` : '입력한 '
  return `${who}${sideWord(w.side)} ${formatPrice(w.price, mk)} 은 ${closeRefLabel(w.answer)} `
    + `${formatPrice(w.answer.close, mk)} 보다 ${pctText(w.pct)} ${way(w.pct)}습니다.`
}

/** 여러 줄을 모은 창의 한 줄 — '· AAPL $250.00 — 2026-11-20 종가 $220.00 보다 13.6% 높음' */
export function priceWarnItem(w: PriceWarn): string {
  const mk = answerMarket(w.answer)
  return `· ${w.label ?? ''} ${formatPrice(w.price, mk)} — ${closeRefLabel(w.answer)} `
    + `${formatPrice(w.answer.close, mk)} 보다 ${pctText(w.pct)} ${way(w.pct)}음`
}

/** 확인창 본문. 하나면 문장 하나, 여럿이면 목록. 끝에 묻는 말(`ask`)을 붙인다.
 *  같은 종목이 여러 줄이면(등록 마법사 — 다른 날 나눠 산 매수) '종목이 N개' 가 아니라 '거래가 N건' 이다. */
export function priceWarnMessage(warns: PriceWarn[], ask: string): string {
  if (warns.length === 0) return ''
  if (warns.length === 1) return `${priceWarnSentence(warns[0])}\n${ask}`
  const side = warns.every(w => w.side === 'SELL') ? '매도가' : '매수가'
  const distinct = new Set(warns.map(w => w.label ?? '')).size === warns.length
  const what = distinct ? `종목이 ${warns.length}개` : `거래가 ${warns.length}건`
  return `${side}가 그날 종가와 ${PRICE_WARN_PCT}% 이상 다른 ${what} 있습니다.\n\n`
    + `${warns.map(priceWarnItem).join('\n')}\n\n${ask}`
}

/** 확인창 제목 — 모든 경로가 같은 말을 쓴다. */
export const PRICE_WARN_TITLE = '가격을 확인해 주세요'
