/**
 * lib/tradeEntry.ts
 * ─────────────────
 * 거래 입력(등록 마법사의 종목 한 줄 · 추가 매수/매도)의 **단계**와 **그날 종가 자동 채움** 규칙.
 *
 * 운영자 요청 (2026-12-02):
 *  ① 한 번에 한 칸씩 — 종목 → 거래일 → 단가 → 수량. 끝난 단계는 위에 짧은 요약 줄로 남고
 *     누르면 그 단계로 돌아간다.
 *  ② 종목과 거래일이 정해지면 단가를 **그날 종가**로 채운다 (GET /api/portfolio/close-on).
 *     · 오늘 확정 전 → 실시간가, '현재가 (장중)'
 *     · 휴장일 → 그 앞 종가, '11/28 종가 (직전 거래일)'
 *     · 못 받음 → 칸을 비워 두고 짧게 말한다 — 0 이나 지어낸 값을 넣지 않는다 (§2.3)
 *     · 사용자가 친 단가는 종목·거래일이 바뀔 때만 덮는다
 *
 * 컴포넌트 밖에 두어 node 가 그대로 읽는다 (e2e/unit/tradeEntry.test.mjs) — React·`@/` 별칭을
 * import 하지 않는다.
 */
import { formatPrice, type Market } from './market'

// ── 단계 ─────────────────────────────────────────────────────────────────────

export type TradeStep = 'ticker' | 'date' | 'price' | 'qty'
export const TRADE_STEPS: readonly TradeStep[] = ['ticker', 'date', 'price', 'qty']

/** 단계별로 '값이 유효한가' 와 '사용자가 넘어갔는가'. 마지막(수량)은 넘어감 대신 제출이다. */
export interface StepState {
  valid: Record<TradeStep, boolean>
  /** 사용자가 '다음'(또는 Enter·목록 선택)으로 넘긴 단계. 값이 무효가 되면 넘긴 것도 무효다. */
  confirmed: Partial<Record<TradeStep, boolean>>
  /** 요약 줄을 눌러 다시 연 단계. 없으면 첫 미완료 단계가 열린다. */
  editing?: TradeStep | null
}

/** 끝난 단계 = 유효하고 넘긴 단계. 앞 단계가 안 끝났으면 뒤 단계도 끝난 것이 아니다. */
export function doneSteps(s: StepState): Set<TradeStep> {
  const out = new Set<TradeStep>()
  for (const k of TRADE_STEPS) {
    if (k === 'qty') break
    if (!(s.valid[k] && s.confirmed[k])) break
    out.add(k)
  }
  return out
}

/** 지금 열려 있는 단계. 다시 연 단계가 있으면 그것 (단, 그 앞이 끝나 있어야 한다). */
export function activeStep(s: StepState): TradeStep {
  const done = doneSteps(s)
  const first = TRADE_STEPS.find(k => !done.has(k)) ?? 'qty'
  if (s.editing && TRADE_STEPS.indexOf(s.editing) <= TRADE_STEPS.indexOf(first)) return s.editing
  return first
}

/** 화면에 그릴 줄들 — 열린 단계는 'field', 끝난 단계는 'summary', 아직 안 온 단계는 빠진다.
 *  다시 연 단계 뒤의 끝난 단계는 요약 줄로 남는다 (값을 잃지 않았다는 것을 보인다). */
export function visibleSteps(s: StepState): { step: TradeStep; mode: 'field' | 'summary' }[] {
  const done = doneSteps(s)
  const active = activeStep(s)
  type Row = { step: TradeStep; mode: 'field' | 'summary' }
  return TRADE_STEPS.flatMap((step): Row[] =>
    step === active ? [{ step, mode: 'field' }]
      : done.has(step) ? [{ step, mode: 'summary' }]
      : [])
}

/** 모든 단계가 끝나 제출(또는 줄 완료)할 수 있는가 — 수량은 값만 본다. */
export const allStepsReady = (s: StepState) => doneSteps(s).size === 3 && s.valid.qty

// ── 거래일 ───────────────────────────────────────────────────────────────────

/** 종가를 물을 수 있는 거래일 — 완전한 YYYY-MM-DD, 미래가 아님, 너무 옛날이 아님.
 *  날짜 칸을 키보드로 치면 '0002-11-25' 같은 중간값이 지나간다 — 그걸 서버에 묻지 않는다. */
export function isAskableDate(d: string, today: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) return false
  if (d > today) return false
  if (d < '1980-01-01') return false
  const t = new Date(`${d}T00:00:00Z`)
  return !Number.isNaN(t.getTime()) && t.toISOString().slice(0, 10) === d
}

/** 자동 채움의 열쇠 — 이것이 바뀔 때만 단가를 다시 채운다 (사용자가 친 값도 덮는다). */
export function closeKey(ticker: string, date: string, today: string): string {
  const t = ticker.trim().toUpperCase()
  return t && isAskableDate(date, today) ? `${t}|${date}` : ''
}

// ── 그날 종가 응답 → 안내 ────────────────────────────────────────────────────

export interface CloseOnAnswer {
  ticker: string
  date_requested: string
  date_used: string
  close: number
  currency: string
  settled: boolean
  source: 'close' | 'live'
  /** source='live' 일 때 그 거래소의 세션 — 'pre' | 'open' | 'post' | 'closed' */
  session?: string
}

/** '11/28' — 앞자리 0 없이. 올해가 아니면 연도를 붙인다 ('2019/1/2') — 옛 매수의 '1/2' 는 어느 해인지 모른다. */
export function shortDate(iso: string, thisYear: number = new Date().getFullYear()): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
  if (!m) return iso
  const md = `${Number(m[2])}/${Number(m[3])}`
  return Number(m[1]) === thisYear ? md : `${m[1]}/${md}`
}

/** 응답의 통화로 화면 시장을 정한다 — 화면 시장이 아니라 종목의 통화다 (§2.4). */
export const answerMarket = (r: Pick<CloseOnAnswer, 'currency'>): Market =>
  (r.currency === 'KRW' ? 'KR' : 'US')

/** 채운 값이 무엇인지 — '11/28 종가' · '11/28 종가 (직전 거래일)' · '현재가 (장중)'. */
export function closeSourceLabel(r: CloseOnAnswer, thisYear?: number): string {
  if (r.source === 'live') {
    if (r.settled) return '현재가 (마감 후)'
    // 오늘인데 아직 확정 전 — 세션으로 가른다. 한국 15:30~16:00 은 정규장이 끝났지만 종가 확정 전이다.
    return r.session === 'pre' ? '현재가 (개장 전)'
      : r.session === 'post' ? '현재가 (마감 직후)'
      : r.session === 'closed' ? '현재가'
      : '현재가 (장중)'
  }
  const d = shortDate(r.date_used, thisYear)
  return r.date_used === r.date_requested ? `${d} 종가` : `${d} 종가 (직전 거래일)`
}

/** 단가 칸 아래 한 줄. 사용자가 고쳤으면 참고값(그날 종가)을 금액으로 같이 보인다. */
export function closeNote(r: CloseOnAnswer, edited: boolean, thisYear?: number): string {
  const what = closeSourceLabel(r, thisYear)
  if (!edited) return `${what} 자동 입력 · 고칠 수 있습니다`
  return `${what} ${formatPrice(r.close, answerMarket(r))} · 직접 입력함`
}

/** 못 받았을 때의 한 줄 — 칸은 비워 둔다. 404 는 '그 근처에 종가가 없다', 그 밖은 '지금 못 받음'. */
export function closeFailNote(status: number | undefined): string {
  if (status === 404) return '그날 종가가 없습니다 — 단가를 직접 입력해 주세요'
  if (status === 400) return '이 날짜로는 종가를 찾을 수 없습니다 — 단가를 직접 입력해 주세요'
  return '종가를 불러오지 못했습니다 — 단가를 직접 입력해 주세요'
}

/** 응답을 단가 칸에 넣을 값으로 — 유효한 양수만. 0·NaN·음수는 '값 없음'(null) 이다. */
export function fillValue(r: Pick<CloseOnAnswer, 'close'> | null | undefined): number | null {
  const v = Number(r?.close)
  return Number.isFinite(v) && v > 0 ? v : null
}
