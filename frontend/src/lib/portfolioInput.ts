/**
 * lib/portfolioInput.ts
 * ─────────────────────
 * 포트폴리오 입력칸(날짜·금액·등록 마법사 행)의 순수 규칙.
 *
 * 컴포넌트 안에 두면 브라우저를 띄워 글자를 읽는 것 말고는 잴 방법이 없다
 * (dailyChangeHeader.ts 와 같은 이유). 여기 함수는 node 가 그대로 읽는다 —
 * React·`@/` 별칭을 import 하지 않는다 (e2e/unit/portfolioInput.test.mjs).
 */
import {
  getMarket, moneyInputProps, formatNumberInput, parseNumberInput, formatPrice,
  type Market,
} from './market'

// ── 날짜 ─────────────────────────────────────────────────────────────────────

const MARKET_TZ: Record<Market, string> = {
  US: 'America/New_York',
  KR: 'Asia/Seoul',
}

/** 그 시장의 **현지** 오늘 (YYYY-MM-DD). 거래일 입력의 기본값·최대값.
 *
 *  예전에는 `new Date().toISOString().slice(0, 10)` — UTC 날짜였다. 한국 00:02 에
 *  최대값이 어제라 오늘 거래를 입력할 수 없었다 (ISSUES P-12). 미국 화면은 반대로
 *  ET 저녁 8시 이후에 내일 날짜를 고를 수 있었다. 브라우저 시간대가 아니라
 *  **시장** 시간대다 — 서울에서 미국 포트폴리오를 보면 날짜는 뉴욕 기준이다. */
export function marketToday(market: Market, now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: MARKET_TZ[market], year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now)
  const get = (t: string) => parts.find(p => p.type === t)?.value ?? ''
  return `${get('year')}-${get('month')}-${get('day')}`
}

// ── 금액 반올림 ───────────────────────────────────────────────────────────────
//
// 등록 마법사의 금액 미리보기가 $15,075.63 인데 서버는 $15,075.62 로
// 기록했다 (ISSUES P-15 — 그때는 '최초 입금액' 이었다. 현금은 2026-12-03 에 없앴다).
// 15,075.625 를 브라우저(`toLocaleString`)는 올리고
// 파이썬 `round` 는 짝수로 내린다. 둘을 맞추려면 **같은 규칙을 같은 값에** 써야
// 한다 — 규칙은 사사오입(ROUND_HALF_UP, 0 에서 먼 쪽), 값은 사용자가 친 십진수다.
//
// 부동소수로 곱하고 더하면 값 자체가 십진수에서 벗어난다 (0.1 + 0.2). 그래서
// 각 수를 **가장 짧은 십진 표기**(JS `String(x)` = 파이썬 `str(x)`)로 읽어 정수
// 연산으로 곱하고 더한 뒤 반올림한다. 파이썬으로는
//     sum(Decimal(str(q)) * Decimal(str(p)) …)
//     .quantize(Decimal('0.01'), ROUND_HALF_UP)
// 과 같은 값이다 (node·파이썬 대조는 e2e/unit/portfolioInput.test.mjs 주석).

/** x = n / 10^s */
type Dec = { n: bigint; s: number }

function dec(x: number): Dec {
  if (!Number.isFinite(x)) throw new RangeError(`not a finite number: ${x}`)
  const m = /^(-?)(\d+)(?:\.(\d+))?(?:e([+-]?\d+))?$/.exec(String(x))
  if (!m) throw new RangeError(`unparsable number: ${x}`)
  const frac = m[3] ?? ''
  let n = BigInt(m[2] + frac)
  let s = frac.length - Number(m[4] ?? 0)
  if (s < 0) { n *= 10n ** BigInt(-s); s = 0 }
  return { n: m[1] ? -n : n, s }
}

function align(a: Dec, s: number): bigint {
  return a.n * 10n ** BigInt(s - a.s)
}

function add(a: Dec, b: Dec): Dec {
  const s = Math.max(a.s, b.s)
  return { n: align(a, s) + align(b, s), s }
}

function mul(a: Dec, b: Dec): Dec {
  return { n: a.n * b.n, s: a.s + b.s }
}

/** 소수 `digits` 자리로 사사오입 (0 에서 먼 쪽). 결과는 number. */
function roundDec(a: Dec, digits: number): number {
  if (a.s <= digits) return Number(align(a, digits)) / 10 ** digits
  const div = 10n ** BigInt(a.s - digits)
  const neg = a.n < 0n
  const abs = neg ? -a.n : a.n
  let q = abs / div
  if ((abs % div) * 2n >= div) q += 1n
  return Number(neg ? -q : q) / 10 ** digits
}

/** 시장의 금액 소수 자리 — 원화 0, 달러 2 (market.ts 의 fractionDigits 와 같다). */
export const moneyDigits = (market: Market): number => (market === 'KR' ? 0 : 2)

/** 금액 하나를 그 시장 자리로 사사오입. */
export function roundMoney(x: number, market: Market): number {
  return roundDec(dec(x), moneyDigits(market))
}

/** Σ(수량 × 단가) 를 십진수로 계산해 그 시장 자리로 사사오입 — 등록 마법사의 '매수금 합계'. */
export function moneyTotal(
  rows: readonly { q: number; price: number }[],
  market: Market,
): number {
  let acc: Dec = { n: 0n, s: 0 }
  for (const r of rows) acc = add(acc, mul(dec(r.q), dec(r.price)))
  return roundDec(acc, moneyDigits(market))
}

/** 여러 수량의 합 — 부동소수 덧셈(0.1 + 0.2 = 0.30000000000000004)을 피한다. */
export function exactSum(values: readonly number[]): number {
  let acc: Dec = { n: 0n, s: 0 }
  for (const v of values) acc = add(acc, dec(v || 0))
  return Number(acc.n) / 10 ** acc.s
}

// ── 금액 입력칸 ───────────────────────────────────────────────────────────────

/** 원화 입력 문자열 → 정수 원. 소수점 뒤는 버린다 ("245000.5" → 245000). */
export function parseWholeWon(raw: string): number {
  const head = String(raw ?? '').split('.')[0]
  return Math.trunc(parseNumberInput(head.replace(/[^\d-]/g, '')))
}

// ── 원화 입력: 소수점 뒤는 버린다 (ISSUES P-15) ──────────────────────────────
//
// 사고: 원화 칸에 "245000.5" 를 치면 ₩2,450,005 — 열 배 — 가 경고 없이 들어갔다 (실측,
// 마법사 단가·현금 · 거래 단가 · 입출금 · ✎ 평단가 전부 — 현금 칸들은 2026-12-03 에 없앴다).
// 점을 막거나(onKeyDown) 지우기만
// 하면 **점이 사라진 칸에** 뒤의 '5' 가 정수부 끝에 붙는다. 키를 막는 것만으로는 부족하다:
// 모바일 가상 키보드와 한글 IME 는 keydown 의 key 를 'Unidentified'/'Process' 로 주므로
// 점이 그대로 input 이벤트로 들어온다.
//
// 그래서 점이 한 번 들어오면(키·붙여넣기·IME 어느 길이든) **그 뒤에 이어 친 글자는 소수부로
// 보고 버린다** — 잠금. 잠금은 지우기·화살표·클릭·포커스 이탈 같은 '다른 편집' 에서 풀린다.
// 판정은 input 이벤트의 **글자**로 한다 (키 이름은 믿을 수 없다). 순수 함수 `wonEdit` 이
// 규칙이고, node 가 타자 순서를 그대로 흉내 내 잰다 (e2e/unit/wonInput.test.mjs).

/** 원화 칸에 소수점을 쳤을 때 보이는 안내. */
export const WON_ONLY_HINT = '원화는 원 단위로만 입력합니다'

/** 소수점 — 반각 '.', 전각 '．'(NFKC 로 '.' 이 된다), 마침표 '。'. */
const DOT_RE = /[.。]/

/** 비교용 숫자열 — 쉼표·기호를 빼고 앞의 0 을 지운다 (''·'0'·'0,000' 은 모두 ''). */
const digitsOf = (s: string) => s.replace(/\D/g, '').replace(/^0+/, '')

/** `next` 가 `prev` 에 글자를 **끼워 넣기만** 한 결과인가 (지우거나 바꾼 글자 없음). */
function isPureInsertion(prev: string, next: string): boolean {
  if (next.length <= prev.length) return false
  let p = 0
  while (p < prev.length && prev[p] === next[p]) p++
  let s = 0
  while (s < prev.length - p && prev[prev.length - 1 - s] === next[next.length - 1 - s]) s++
  return p + s === prev.length
}

export interface WonEdit {
  /** 부모에게 넘길 정수 원. `null` 이면 이번 입력은 버린다 (값 그대로). */
  value: number | null
  /** 소수점 잠금 — 잠근 순간의 숫자열. 다음 입력에 그대로 넘긴다. `null` 이면 잠금 없음. */
  lock: string | null
  /** `WON_ONLY_HINT` 를 보일지. */
  hint: boolean
}

/**
 * 원화 칸의 input 이벤트 한 번을 해석한다.
 *
 * @param prevText 지금 칸에 보이는 글자 (렌더된 value)
 * @param rawText  브라우저가 바꾼 칸의 글자 (e.target.value)
 * @param lock     이전 호출이 돌려준 잠금 (없으면 null)
 *
 *  1. 잠금 중이고 칸이 잠근 그 값을 보이고 있으며 글자를 끼워 넣기만 했다 → 버린다.
 *     점 뒤에 친 숫자다. 받으면 정수부 끝에 붙어 열 배가 된다.
 *  2. 글자에 소수점이 있다 → 점 앞까지만 정수로 받고 잠근다 ("245,000.5" → 245000).
 *     점 뒤는 무엇이든 버린다 — 칸 중간에 점을 찍은 "245.000" 은 245 원이다 (점을
 *     찍은 자리가 사용자가 말한 소수점이다). 줄어든 값은 칸에 그대로 보인다.
 *  3. 그 밖 → 평소처럼 정수로 받고 잠금을 푼다. 칸이 잠근 값과 다른 값을 보이면
 *     (부모가 비웠다 등) 그 잠금은 지난 것이라 무시한다.
 */
export function wonEdit(prevText: string, rawText: string, lock: string | null): WonEdit {
  // 전각 숫자·전각 점(IME 전각 모드)을 반각으로 — '２４５．５' 도 같은 규칙을 탄다.
  const raw = String(rawText ?? '').normalize('NFKC')
  const prev = String(prevText ?? '')
  if (lock != null && digitsOf(prev) === lock && isPureInsertion(prev, raw)) {
    return { value: null, lock, hint: true }
  }
  const dot = DOT_RE.exec(raw)
  if (dot) {
    const value = parseWholeWon(raw.slice(0, dot.index))
    return { value, lock: digitsOf(String(value)), hint: true }
  }
  return { value: parseWholeWon(raw), lock: null, hint: false }
}

/** 잠금은 칸 하나에만 걸린다 — 포커스는 한 번에 한 칸이므로 한 자리면 된다.
 *  칸(DOM 요소)으로 구분해, 다른 칸의 잠금이 이 칸의 입력을 버리지 않게 한다. */
let wonLock: { el: unknown; digits: string } | null = null

const lockOf = (el: unknown): string | null => (wonLock && wonLock.el === el ? wonLock.digits : null)

function unlockWon(el: unknown) {
  if (wonLock && wonLock.el === el) wonLock = null
  hideWonHint(el)
}

/** 잠금을 푸는 키 — 글자를 끼워 넣지 않는 편집·이동. 이 뒤에 친 숫자는 소수부가 아니다.
 *  Backspace 는 빈 칸에서는 input 이벤트가 없어 키로도 푼다 ('.' → ⌫ → '5' 가 버려지지 않게). */
const UNLOCK_KEYS = new Set([
  'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown',
  'Home', 'End', 'PageUp', 'PageDown', 'Escape', 'Enter', 'Tab',
])

// ── 원화 안내 말풍선 ─────────────────────────────────────────────────────────
//
// 이 함수는 입력칸 8곳(표 셀 · 한 줄 입력 바 · 마법사 카드)에 속성으로 펼쳐진다. 칸마다
// 안내 줄을 끼우면 표·바의 배치가 흔들리고 한 곳을 빠뜨리기 쉽다. 그래서 칸 아래에
// `position: fixed` 말풍선을 body 에 하나 띄운다 (SuggestionList 와 같은 이유 — 보유
// 패널이 overflow-hidden 이라 칸 옆 absolute 는 잘린다). React 밖의 DOM 이지만 이
// 파일 안에서 만들고 지우는 것이 전부다. node 에는 document 가 없어 아무것도 하지 않는다.

let hintBox: HTMLDivElement | null = null
let hintFor: HTMLElement | null = null
let hintTimer: ReturnType<typeof setInterval> | null = null

function placeWonHint() {
  if (!hintBox || !hintFor) return
  // 칸이 사라졌거나(폼이 닫힘) 포커스를 잃었으면 말풍선도 치운다 — blur 가 안 오는 경로가 있다.
  if (!hintFor.isConnected || document.activeElement !== hintFor) { hideWonHint(hintFor); return }
  const r = hintFor.getBoundingClientRect()
  const h = hintBox.offsetHeight || 24
  // 아래가 모자라면(하단 거래 바) 칸 위로 띄운다.
  const below = r.bottom + 4 + h <= window.innerHeight
  hintBox.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - hintBox.offsetWidth - 4))}px`
  hintBox.style.top = `${below ? r.bottom + 4 : Math.max(4, r.top - h - 4)}px`
}

function showWonHint(el: unknown) {
  if (typeof document === 'undefined' || typeof HTMLElement === 'undefined') return
  if (!(el instanceof HTMLElement)) return
  if (!hintBox) {
    hintBox = document.createElement('div')
    hintBox.setAttribute('role', 'status')
    hintBox.setAttribute('data-won-hint', '')
    // 색은 앱의 경고 색 클래스 — 라이트 테마(light-theme.css)가 같은 클래스를 바꿔 준다.
    hintBox.className =
      'pointer-events-none rounded border border-[#f59e0b]/40 bg-[#0b1220] px-2 py-1 ' +
      'text-[11px] font-medium text-[#f59e0b] shadow-lg whitespace-nowrap'
    hintBox.style.position = 'fixed'
    hintBox.style.zIndex = '10060'   // SuggestionList(10050)·종목 상세 모달(9999) 위
    hintBox.textContent = WON_ONLY_HINT
  }
  hintFor = el
  if (!hintBox.isConnected) document.body.appendChild(hintBox)
  placeWonHint()
  // 스크롤·크기 변화에 따라 다시 재고, 칸이 사라지면 치운다.
  if (!hintTimer) hintTimer = setInterval(placeWonHint, 200)
}

function hideWonHint(el?: unknown) {
  if (el !== undefined && hintFor !== el) return
  if (hintTimer) { clearInterval(hintTimer); hintTimer = null }
  hintBox?.remove()
  hintFor = null
}

/** 칸 요소에서 읽는 것만 — node 검사는 이 모양의 객체를 넘긴다. */
interface WonField { value?: unknown; selectionStart?: number | null; selectionEnd?: number | null }

/** 금액 입력칸 속성. `moneyInputProps` 와 같은데 **원화는 정수만** 받는다.
 *
 *  원화는 1원 단위다. 예전에는 245000.5 를 받아 저장하고 화면은 ₩245,001 로
 *  반올림해 보였다 — 장부와 화면이 다른 값을 말했다 (ISSUES P-15). 이미 소수가 있는
 *  값(옛 평단 71,916.67)은 `formatPrice` 와 같게 반올림해 **보이기만** 한다 — 사용자가
 *  고치지 않으면 원래 값이 그대로 남는다.
 *
 *  소수점은 위 `wonEdit` 규칙을 탄다: 점 앞까지만 받고, 이어 친 숫자는 버리고, 칸 아래에
 *  "원화는 원 단위로만 입력합니다" 를 띄운다. 점 키는 그대로 막는다(onKeyDown) — 다만
 *  막은 뒤에도 **잠그므로** 다음 숫자가 정수부에 붙지 않는다. 키로 못 잡는 점(모바일·IME·
 *  붙여넣기)은 onChange 가 글자로 잡는다. */
export function amountInputProps(
  value: number | string | null | undefined,
  onValue: (n: number) => void,
  market?: Market,
) {
  const m = market ?? getMarket()
  if (m !== 'KR') return moneyInputProps(value, onValue, m)
  const raw = value == null || value === '' ? '' : String(value)
  const n = Number(raw)
  const shown = raw === '' || !Number.isFinite(n) ? '' : formatNumberInput(String(Math.round(n)))

  const apply = (el: unknown, text: string) => {
    const r = wonEdit(shown, text, lockOf(el))
    if (r.lock != null) wonLock = { el, digits: r.lock }
    else if (wonLock && wonLock.el === el) wonLock = null
    if (r.hint) showWonHint(el)
    else hideWonHint(el)
    if (r.value != null) onValue(r.value)
  }

  return {
    type: 'text' as const,
    inputMode: 'numeric' as const,
    value: shown,
    onKeyDown: (e: {
      key: string
      preventDefault: () => void
      currentTarget?: unknown
      target?: unknown
      nativeEvent?: { isComposing?: boolean }
    }) => {
      // 한글 조합 중의 키는 IME 몫이다 — 점이 들어오면 onChange 가 글자로 잡는다.
      if (e.nativeEvent?.isComposing) return
      const el = e.currentTarget ?? e.target
      if (e.key === '.' || e.key === 'Decimal') {
        e.preventDefault()
        // 막은 점을 '커서 자리에 점을 찍었다' 로 처리한다 — onChange 와 같은 규칙.
        const f = (el ?? {}) as WonField
        const v = typeof f.value === 'string' ? f.value : shown
        const s = typeof f.selectionStart === 'number' ? f.selectionStart : v.length
        const t = typeof f.selectionEnd === 'number' ? f.selectionEnd : s
        apply(el, v.slice(0, s) + '.' + v.slice(t))
      } else if (UNLOCK_KEYS.has(e.key)) {
        unlockWon(el)
      }
    },
    onChange: (e: { target: { value: string } }) => apply(e.target, e.target.value),
    // 칸을 떠나거나 클릭으로 커서를 옮기면 잠금을 푼다 — 그 뒤에 친 숫자는 소수부가 아니다.
    onBlur: (e: { target?: unknown; currentTarget?: unknown }) => unlockWon(e.currentTarget ?? e.target),
    onPointerDown: (e: { currentTarget?: unknown; target?: unknown }) => unlockWon(e.currentTarget ?? e.target),
  }
}

// ── 등록 마법사 행 ────────────────────────────────────────────────────────────

export interface SetupRowLike {
  ticker: string
  q: number
  price: number
  date: string
  /** 입력칸에 보이는 글자 (한국은 이름). */
  label?: string
  loading?: boolean
  error?: string
  /** 서버가 존재를 확인하고 정식 심볼로 돌려준 티커. `ticker` 와 같아야 확인된 행이다. */
  verified?: string
}

const rowLabel = (r: SetupRowLike) => (r.label && r.label.trim()) || r.ticker.trim()

/** 아무것도 입력하지 않은 행 — 등록에서 빼도 되는 유일한 행. */
export const isBlankRow = (r: SetupRowLike) => !r.ticker.trim() && !(r.q > 0) && !(r.price > 0)

/** 한국 종목 코드만 친 것 (예: 035420). 접미사(.KS/.KQ)가 없으면 서버·시세가 못 찾는다. */
export const isBareKrCode = (t: string) => /^\d{6}$/.test(t.trim())

/**
 * 목록을 거치지 않고 친 글자를 `resolveTickerInput` 이 'choose'(정확히 같은 종목은 없고
 * 후보만 있음)로 돌려줬을 때 — 서버 확인으로 넘길지, 사용자에게 고르게 할지.
 *
 * 미국은 검색 목록(NASDAQ Trader 상장 목록)에 없는 정식 심볼이 있다(BTC-USD · ^GSPC 등).
 * 티커 모양이면 예전처럼 서버가 판정한다. 한국은 이름 아니면 6자리 코드인데 둘 다 검색이
 * 정확히 푼다 — 후보만 있다는 것은 '삼성' 처럼 덜 친 이름이다. 서버에 보내면
 * "티커 삼성을 찾을 수 없습니다" 로 끝나므로 후보에서 고르게 한다.
 */
export function serverChecksTyped(typed: string, market: Market): boolean {
  return market !== 'KR' && /^[A-Za-z0-9.^=-]{1,20}$/.test(typed.trim())
}

/**
 * `serverChecksTyped` 로 서버에 넘긴 글자를 서버도 종목으로 확인하지 못했을 때.
 *
 * 티커 모양이라고 다 티커는 아니다 — 회사명 한 단어(`APPLE`·`NVIDIA`)도 같은 모양이다.
 * 예전 거래 바는 그걸 "유효하지 않은 종목입니다" 와 함께 **칸을 지웠다** — 검색은 AAPL 을
 * 후보로 내놓았는데 (2026-11-25 검증). 검색 후보가 있었으면 칸을 그대로 두고 후보에서
 * 고르게 한다 — 한국의 덜 친 이름('삼성')과 같은 처리. 후보가 없으면 null — 호출자는
 * 원래대로 '없는 종목' 으로 처리한다 (첫 후보를 몰래 고르지 않는다).
 */
export function typedTickerMiss<T>(
  typed: string,
  candidates: readonly T[] | null | undefined,
): { choices: T[]; message: string } | null {
  if (!candidates || candidates.length === 0) return null
  return {
    choices: [...candidates],
    message: `"${typed.trim()}" 와(과) 정확히 같은 종목이 없습니다 — 목록에서 골라 주세요`,
  }
}

// ── 거래 바 종목칸: 현재가 조회의 순번 가드 ─────────────────────────────────────
//
// 종목칸의 현재가 조회는 경로가 둘이다 — 고를 때(selectSuggestion)와 칸을 떠날 때
// (handleTickerBlur). 예전에는 고를 때만 순번(`tickerSeq`)과 'APPLE' 처리(`miss`)를
// 넘겼고, 떠날 때는 둘 다 없이 다시 물었다. Enter 직후 Tab 이면 고를 때의 요청이 아직
// 오는 중인데 떠날 때가 같은 글자를 한 번 더 묻고, 그 404 가 순번 검사 없이 칸을 지웠다 —
// 'APPLE' 이 사라지고 "유효하지 않은 종목입니다" (2026-11-25 브라우저 실측: 요청 2건).
// 다른 종목을 고른 뒤 늦게 온 옛 응답이 새 종목의 현재가로 뜰 수도 있었다.
// 이제 **모든 경로가 순번을 넘기고**, 같은 선택(순번·종목)에 대해서는 한 번만 묻는다.

/** 한 번 물은 현재가 조회 — 어느 선택(순번)의 어느 종목이었나. */
export interface PriceAsk { seq: number; ticker: string }

/** 응답이 지금 칸의 것인가 — 그 사이 다시 치거나 골랐으면(순번이 바뀌었으면) 버린다. */
export const isCurrentPriceAnswer = (askedSeq: number, seqNow: number): boolean =>
  askedSeq === seqNow

/** 끝난 조회가 '…'(조회 중) 표시를 꺼도 되는가 — **마지막으로 시작한 조회**일 때만.
 *  옛 조회의 `finally` 가 끄면 새 조회가 오는 중인데 현재가 칸이 '—' 로 보인다. 순번으로
 *  가르지 않는다 — 다시 치기만 하고(순번만 올라감) 새로 묻지 않았으면 이 조회가 마지막이라
 *  꺼야 한다. 같은 객체인지로 본다 (순번·종목이 같은 두 조회도 서로 다른 조회다). */
export const isLatestPriceAsk = (ask: PriceAsk, latest: PriceAsk | null): boolean =>
  ask === latest

/** 칸을 떠난 뒤(180ms 지연) 현재가를 물을지.
 *  · `seqAtBlur` — 떠나는 순간의 순번. 지연 사이에 다시 치거나 골랐으면 그쪽이 맡는다.
 *  · 같은 선택(순번·종목)을 이미 물었으면 다시 묻지 않는다 — 오는 중이든 끝났든.
 *    끝났으면 그 응답이 이미 처리했다 (실패면 칸을 그대로 두고 후보를 보였을 수 있다).
 *  · 종목이 정해지지 않았으면 묻지 않는다 (그건 `resolveTyped` 가 한다). */
export function blurShouldAskPrice(
  ticker: string, seqAtBlur: number, seqNow: number, asked: PriceAsk | null,
): boolean {
  if (!ticker.trim() || seqNow !== seqAtBlur) return false
  return !(asked && asked.seq === seqAtBlur && asked.ticker === ticker.trim())
}

/**
 * 거래 바 종목칸의 현재가 조회(`/ticker-price`)가 실패했을 때 — 보일 문장과 종목을 놓을지.
 *
 * 예전에는 실패를 하나로 봤다: 무슨 이유든 "○○은(는) 유효하지 않은 종목입니다" 와 함께
 * 종목을 놓고 **칸을 지웠다.** 운영에서 한국 상장목록이 비어 서버가 모든 한국 종목에
 * 404 를 주자, 사용자가 '삼성전자'·'SK하이닉스' 를 칠 때마다 '유효하지 않은 종목' 이
 * 됐다 (2026-11-27). 현재가는 **참고용**이다 — 못 받았다고 종목이 없는 것은 아니다.
 *
 *  · 404 (서버가 '그런 종목 없음'·'같은 이름 여럿' 이라고 답함) → 종목을 놓는다. 문장은
 *    서버의 사유 그대로 (`같은 이름의 종목이 2개 있습니다. 목록에서 골라 주세요.`).
 *  · 503·네트워크·그 밖의 서버 오류 → **확인을 못 한 것**이다. 종목은 그대로 두고(등록할 때
 *    서버가 다시 확인한다) 사유를 보인다.
 * 어느 쪽이든 칸의 글자는 지우지 않는다 — 고쳐 칠 수 있게.
 */
export function priceLookupFailure(
  label: string,
  status: number | null | undefined,
  detail: string | null | undefined,
): { message: string; keepTicker: boolean } {
  const said = (detail ?? '').trim()
  if (status === 404) {
    return { message: said || `"${label}" 종목을 찾을 수 없습니다 — 목록에서 골라 주세요`, keepTicker: false }
  }
  if (status != null && status >= 400 && status < 500) {
    return { message: said || `"${label}" 종목을 확인하지 못했습니다`, keepTicker: false }
  }
  return {
    message: said || `"${label}" 의 현재가를 지금 받지 못했습니다 — 잠시 뒤 다시 시도해 주세요`,
    keepTicker: true,
  }
}

/**
 * 거래 바 현재가 조회 실패의 처리 전부 — `priceLookupFailure` 와 'APPLE' 후보(`typedTickerMiss`).
 *
 * 후보에서 고르게 하는 것은 서버가 **'그런 종목 없음'(404 류)** 이라고 답했을 때뿐이다. 서버가
 * 503(상장 목록엔 있는데 시세를 못 받음 · 목록을 못 불러옴)이나 네트워크 오류면 종목을 그대로
 * 두고 사유를 보인다. 예전 거래 바는 실패 이유와 무관하게 후보가 있으면 칸을 비우고 "정확히
 * 같은 종목이 없습니다" 라고 했다 — 있는 AAPL 의 시세가 잠깐 안 와도 AAPL 이 사라졌다.
 * `typed` 가 없으면(목록에서 고른 경우) 후보 처리는 하지 않는다.
 */
export function priceLookupOutcome<T>(
  label: string,
  status: number | null | undefined,
  detail: string | null | undefined,
  typed?: string | null,
  candidates?: readonly T[] | null,
): { message: string; keepTicker: boolean; choices: T[] | null } {
  const fail = priceLookupFailure(label, status, detail)
  if (!fail.keepTicker && typed != null) {
    const miss = typedTickerMiss(typed, candidates)
    if (miss) return { message: miss.message, keepTicker: false, choices: miss.choices }
  }
  return { ...fail, choices: null }
}

/** 등록을 막는 이유 목록. 비어 있으면 보낼 수 있다.
 *
 *  예전에는 `filled`(티커·수량·단가가 다 있는 행)만 보내고 나머지는 **조용히 뺐다.**
 *  · "확인할 수 없는 종목입니다" 가 떠 있는 행도, 접미사 없는 `035420` 도 그대로
 *    저장됐다 (ISSUES P-8) — 확인에 실패했다는 표시가 등록을 막지 않았다.
 *  · 단가를 빠뜨린 행은 등록에서 사라졌는데 아무도 말해 주지 않았다 (§2.3).
 *
 *  같은 종목 여러 줄은 막지 않는다 — 줄마다 그 매수일·단가의 매수 한 건이다 (`duplicateTickers`). */
export function setupBlockers(rows: readonly SetupRowLike[]): string[] {
  const out: string[] = []
  for (const r of rows) {
    if (isBlankRow(r)) continue
    const name = rowLabel(r) || '종목 칸'
    if (!r.ticker.trim()) { out.push(`${name}: 종목을 입력해 주세요`); continue }
    if (r.loading) { out.push(`${name}: 종목 확인 중입니다`); continue }
    if (r.error) { out.push(`${name}: ${r.error} — 목록에서 다시 고르거나 행을 지워 주세요`); continue }
    if (r.verified !== r.ticker.trim().toUpperCase()) {
      out.push(isBareKrCode(r.ticker)
        ? `${name}: 종목 코드만으로는 등록할 수 없습니다 — 목록에서 종목을 골라 주세요`
        : `${name}: 확인되지 않은 종목입니다 — 목록에서 종목을 골라 주세요`)
      continue
    }
    if (!(r.q > 0)) { out.push(`${name}: 수량을 입력해 주세요`); continue }
    if (!(r.price > 0)) { out.push(`${name}: 매수 단가를 입력해 주세요`); continue }
  }
  return out
}

// ── 같은 종목 여러 줄 ─────────────────────────────────────────────────────────
//
// 같은 종목을 다른 날 나눠 샀으면 줄마다 따로 넣는다 — 서버(/setup)는 줄마다 그 매수일·단가의
// 매수 한 건을 기록한다 (routers/portfolio.py setup_portfolio).
//
// 예전에는 두 줄을 막고 '한 줄로 합치기'(수량 합 · 가중평균 단가 · **가장 이른 매수일**)를 강제했다.
// 막은 이유는 옛 서버가 보유를 티커 키로 덮어써 앞 줄이 사라진 것이었는데 (ISSUES P-3), 원장 재생
// 뒤로는 그 일이 없다. 합치기는 나중에 산 주식을 첫 매수일부터 들고 있던 것으로 바꾼다 — 그 사이
// 종목 수익률 곡선에 없던 수량이 잡히고, 첫날 (종가 − 가중평균 단가) 만큼 가짜 점프가 생겨 기간 수익·
// 변동성·베타까지 틀어졌다 (2026-12-04 시나리오 검증 KR F2: 04-07 하루 −1.88% 가 −7.53% 로).
// 그래서 이제 막지 않고 "N줄 → 매수 N건" 으로 알리기만 한다. 합치기는 **모든 줄의 매수일이 같을 때만**
// 고를 수 있다 — 그때는 매수 N건과 가중평균 한 건이 같은 날 같은 수량이라, 평단 반올림 차이 말고는 같은 기록이다.

/** 같은 티커가 두 줄 이상인 것. `rows` 는 행 번호, `sameDate` 는 그 줄들의 매수일이 모두 같은가. */
export function duplicateTickers(rows: readonly SetupRowLike[]): {
  ticker: string; label: string; rows: number[]; sameDate: boolean
}[] {
  const seen = new Map<string, number[]>()
  rows.forEach((r, i) => {
    const t = r.ticker.trim().toUpperCase()
    if (!t || isBlankRow(r)) return
    seen.set(t, [...(seen.get(t) ?? []), i])
  })
  return [...seen.entries()]
    .filter(([, idx]) => idx.length > 1)
    .map(([ticker, idx]) => ({
      ticker, label: rowLabel(rows[idx[0]]), rows: idx,
      sameDate: new Set(idx.map(i => rows[i].date)).size === 1,
    }))
}

/** 같은 종목 여러 줄의 안내 — '삼성전자 2줄 → 매수 2건으로 기록됩니다'. */
export const duplicateRowsNote = (d: { label: string; rows: readonly number[] }): string =>
  `${d.label} ${d.rows.length}줄 → 매수 ${d.rows.length}건으로 기록됩니다`

/** 시장의 단가 자리 — 원화 0 (호가 1원), 달러 4 (평단을 2자리로 자르면 원가가 어긋난다). */
const priceDigits = (market: Market) => (market === 'KR' ? 0 : 4)

/** 매수일이 같은 같은 티커의 줄들을 하나로 합친다. 수량은 합, 단가는 가중평균.
 *  매수일이 다른 줄은 합치지 않는다 — `{ rows: 그대로, note: '' }` (위 설명: 수량이 다른 날로 옮겨간다).
 *
 *  자리를 맞춘 평단 × 합계 수량은 원래 매수금과 최대 반 자리만큼 다를 수 있다
 *  (원화 평단은 1원 단위라야 한다). 그래서 **합친 결과를 줄에 그대로 보여 주고**
 *  사용자가 고칠 수 있게 한다 — 등록 직전에 조용히 합치지 않는다. */
export function mergeDuplicateRows<R extends SetupRowLike>(
  rows: readonly R[],
  ticker: string,
  market: Market,
): { rows: R[]; note: string } {
  const t = ticker.trim().toUpperCase()
  const idx = rows.map((r, i) => (r.ticker.trim().toUpperCase() === t && !isBlankRow(r) ? i : -1)).filter(i => i >= 0)
  if (idx.length < 2) return { rows: [...rows], note: '' }
  const group = idx.map(i => rows[i])
  if (new Set(group.map(r => r.date)).size !== 1) return { rows: [...rows], note: '' }
  const q = exactSum(group.map(r => r.q || 0))
  const cost = group.reduce((s, r) => s + (r.q || 0) * (r.price || 0), 0)
  const price = q > 0 ? roundDec(dec(cost / q), priceDigits(market)) : 0
  const merged: R = { ...group[0], q, price }
  const out = rows.filter((_, i) => !idx.slice(1).includes(i)).map((r, i) => (i === idx[0] ? merged : r))
  const note =
    `${rowLabel(group[0])} ${idx.length}줄을 한 줄로 합쳤습니다 — 수량 ${q} · ` +
    `평단 ${formatPrice(price, market)} (가중평균) · 매수일 ${group[0].date}. 맞는지 확인해 주세요.`
  return { rows: out, note }
}
