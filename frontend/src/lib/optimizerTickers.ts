/**
 * lib/optimizerTickers.ts
 * ───────────────────────
 * 최적화 화면의 종목 칩 — 입력 해석 · 칩별 상태 · 실행 가능 판정 (ISSUES Q-25 · Q-14).
 *
 * 예전 화면의 결함 셋:
 *   1. 한국 이름 사전(`/api/market/ticker-names`, 첫 로드 약 10초)이 오기 전에 "삼성전자" 를
 *      치면 사전이 비어 있어 "종목을 찾을 수 없습니다" 로 끝났다 (Q-14). 사전이 없으면
 *      서버 검색에 묻는다 — "모른다" 를 "없다" 로 말하지 않는다.
 *   2. 확인 중인 칩이 요청에서 빠졌다 (Q-25 — 칩은 AAPL·MSFT 인데 본문은 `["AAPL"]`).
 *      입력칸의 blur 가 확인을 띄운 사이 실행 버튼이 눌려, 그 시점의 목록으로 요청이
 *      나갔다. 게다가 확인 응답은 '가장 최근 요청' 만 반영돼서, 빨리 두 개를 넣으면
 *      앞의 것이 조용히 버려졌다. 이제 칩마다 상태를 들고, 확인 중인 칩이 있거나
 *      확정 칩이 2개 미만이면 실행할 수 없다.
 *   3. 오류는 마지막 하나만 보였다. 칩마다 자기 상태·사유를 든다.
 *
 * 이 파일은 React·api·경로 별칭(`@/`)을 import 하지 않는다 — node 가 타입만 벗겨 바로
 * 읽어야 테스트가 진짜 소스를 부른다. 서버 호출은 인자(`deps`)로 받는다.
 */
import { isExactMatch, tickerByExactName, type Suggestion } from './suggestions'
import { tickerName } from './tickerNames.ts'

export type OptimizerMarket = 'US' | 'KR'
export type ChipStatus = 'checking' | 'ok' | 'error'

export interface TickerChip {
  id: number
  /** 사용자가 친 그대로 — 확인 중·오류 칩의 표시. */
  input: string
  /** 확정된 심볼 (status 'ok' 일 때만). */
  ticker: string | null
  /** 확인·검색이 알려 준 종목명. 이름 사전이 아직 안 왔어도 칩에 이름을 보이려고 든다. */
  name?: string | null
  status: ChipStatus
  /** 오류 사유, 또는 'ok' 인데 확인하지 못한 경우의 안내. */
  message: string | null
  /** 서버 확인이 실패해 입력을 그대로 받은 칩 (실행 단계에서 다시 걸러진다). */
  unverified?: boolean
  /** 정확히 같은 종목은 없고 비슷한 후보가 있을 때 — 사용자가 고른다. */
  candidates?: Suggestion[]
}

export type ChipResult =
  | { status: 'ok'; ticker: string; name?: string | null; unverified?: boolean; message?: string }
  | { status: 'error'; message: string; candidates?: Suggestion[] }

export interface ResolveDeps {
  /** `/api/portfolio/ticker-search` (시장은 api 인터셉터가 붙인다). */
  search: (q: string) => Promise<Suggestion[]>
  /** `/api/portfolio/ticker-exists` — 정식 심볼로 돌려준다 ('005930' → '005930.KS'). */
  exists: (ticker: string) => Promise<{ ticker: string; exists: boolean; name?: string | null }>
}

/** 서버 최소 요건과 같다 (`routers/optimizer._resolve_tickers`). */
export const MIN_TICKERS = 2

const KR_CODE = /^\d{6}(\.(KS|KQ))?$/i
const US_SYMBOL = /^[A-Za-z0-9.^=-]{1,15}$/

/**
 * 입력이 '코드' 인가 '이름' 인가. 한국은 6자리 코드(접미사 선택)만 코드다 —
 * `NAVER`·`LG` 는 영문이지만 **이름**이라 코드로 읽으면 없는 종목이 된다.
 */
export function looksLikeCode(typed: string, market: OptimizerMarket): boolean {
  const t = typed.trim()
  return market === 'KR' ? KR_CODE.test(t) : US_SYMBOL.test(t)
}

const sameKey = (s: string) => s.normalize('NFC').trim().toUpperCase()

function candidatesNote(typed: string, found: Suggestion[]): ChipResult {
  return {
    status: 'error',
    message: `'${typed}' 과(와) 정확히 같은 종목이 없습니다. 아래 후보에서 고르세요.`,
    candidates: found.slice(0, 5),
  }
}

/**
 * 입력 하나를 종목으로 푼다. 예외를 던지지 않는다 — 실패도 칩의 상태다.
 *
 *   1. 받아 둔 이름 사전과 정확히 같으면 그 티커 (확인 API 로 정식 심볼)
 *   2. 코드 모양이면 확인 API. 없으면 검색에 물어 정확히 같은 이름을 찾는다
 *      (`apple` → 코드 APPLE 은 없지만 검색이 Apple Inc. 후보를 준다)
 *   3. 이름이면 검색 API — 사전이 아직 안 왔어도 된다 (Q-14)
 *
 * 검색이 실패하면 이름을 그대로 티커로 보내지 않는다 — '삼성전자' 는 심볼이 아니다.
 * 코드 확인만 실패하면(네트워크) 예전처럼 받되 `unverified` 로 표시한다.
 */
/** 지수는 살 수 없다 — 최적화 칩으로 받지 않는다 (서버 `routers/optimizer._resolve_tickers` 와 같은 선). */
export const INDEX_NOT_ALLOWED = '지수는 최적화 종목으로 넣을 수 없습니다. 지수를 따르는 ETF(예: KODEX 200 · SPY)를 입력해 주세요.'

export async function resolveOptimizerInput(
  raw: string,
  market: OptimizerMarket,
  names: Readonly<Record<string, string>>,
  deps: ResolveDeps,
): Promise<ChipResult | null> {
  // 검색이 지수를 돌려줘도('코스피' → ^KS11, 2026-11-30 검증) 칩으로 확정하지 않는다.
  const r = await resolveOptimizerInputRaw(raw, market, names, deps)
  if (r?.status === 'ok' && r.ticker.startsWith('^')) return { status: 'error', message: INDEX_NOT_ALLOWED }
  if (r?.status === 'error' && r.candidates) {
    const candidates = r.candidates.filter(c => !c.ticker.startsWith('^'))
    return candidates.length ? { ...r, candidates }
      : { status: 'error', message: '종목을 찾을 수 없습니다. 종목명이나 코드를 확인해 주세요.' }
  }
  return r
}

async function resolveOptimizerInputRaw(
  raw: string,
  market: OptimizerMarket,
  names: Readonly<Record<string, string>>,
  deps: ResolveDeps,
): Promise<ChipResult | null> {
  const typed = raw.trim()
  if (!typed) return null

  const fromNames = tickerByExactName(typed, names)
  const code = fromNames ?? (looksLikeCode(typed, market) ? typed.toUpperCase() : null)

  if (code) {
    let res: { ticker: string; exists: boolean; name?: string | null }
    try {
      res = await deps.exists(code)
    } catch {
      return { status: 'ok', ticker: code, unverified: true,
               message: '종목을 확인하지 못했습니다 — 실행할 때 서버가 다시 확인합니다.' }
    }
    if (res.exists) return { status: 'ok', ticker: res.ticker || code, name: res.name || null }
    if (fromNames) {
      return { status: 'error', message: '시장에 존재하지 않는 종목입니다.' }
    }
  }

  let found: Suggestion[]
  try {
    found = await deps.search(typed)
  } catch {
    return {
      status: 'error',
      message: code
        ? '시장에 존재하지 않는 종목입니다.'
        : '종목 이름을 확인하지 못했습니다 (연결 문제). 잠시 후 다시 입력해 주세요.',
    }
  }
  const exact = found.find(s => isExactMatch(typed, s))
  if (exact) return { status: 'ok', ticker: exact.ticker, name: exact.name || null }
  if (found.length) return candidatesNote(typed, found)
  return {
    status: 'error',
    message: code ? '시장에 존재하지 않는 종목입니다.'
                  : '종목을 찾을 수 없습니다. 종목명이나 코드를 확인해 주세요.',
  }
}

// ── 칩 목록 — 전부 새 배열을 돌려준다 (React state) ─────────────────────────

/** 같은 입력의 칩이 이미 있으면(확인 중이거나 확정) 새로 만들지 않는다. */
export function addChip(chips: readonly TickerChip[], input: string, id: number): TickerChip[] {
  const key = sameKey(input)
  if (!key) return [...chips]
  if (chips.some(c => c.status !== 'error' && (sameKey(c.input) === key || (c.ticker && sameKey(c.ticker) === key)))) {
    return [...chips]
  }
  return [...chips, { id, input: input.trim(), ticker: null, status: 'checking', message: null }]
}

/**
 * 확인 결과를 **그 칩에만** 반영한다. 지워진 칩의 늦은 응답은 버린다.
 * 확정된 티커가 다른 확정 칩과 같으면(삼성전자 · 005930) 이 칩을 지운다 — 같은
 * 종목이 두 번 들어가면 서버는 하나로 센다 (`_resolve_tickers`).
 */
export function settleChip(chips: readonly TickerChip[], id: number, result: ChipResult): TickerChip[] {
  const me = chips.find(c => c.id === id)
  if (!me) return [...chips]
  if (result.status === 'ok') {
    const dup = chips.some(c => c.id !== id && c.status === 'ok' && c.ticker === result.ticker)
    if (dup) return chips.filter(c => c.id !== id)
    return chips.map(c => c.id === id
      ? { ...c, status: 'ok', ticker: result.ticker, name: result.name ?? null, message: result.message ?? null,
          unverified: !!result.unverified, candidates: undefined }
      : c)
  }
  return chips.map(c => c.id === id
    ? { ...c, status: 'error', ticker: null, message: result.message, candidates: result.candidates }
    : c)
}

/** 후보를 고르면 그 칩이 그 종목으로 확정된다. */
export function pickCandidate(chips: readonly TickerChip[], id: number, pick: Suggestion): TickerChip[] {
  return settleChip(chips, id, { status: 'ok', ticker: pick.ticker, name: pick.name || null })
}

/**
 * 칩에 보일 이름. 확인 전·오류 칩은 친 그대로. 한국 종목은 이름 사전 → 확인·검색이 준
 * 이름 → 코드 순 — 사전이 늦게 와도 '005930.KS' 대신 '삼성전자' 가 보인다. 그 밖(미국)은
 * 티커다: 화면 전체가 티커를 이름처럼 쓰고(`displayTicker`), 상장 목록의 정식명
 * ('Apple Inc. - Common Stock')은 칩에 너무 길다.
 */
export function chipLabel(chip: TickerChip, names: Readonly<Record<string, string>>): string {
  if (chip.status !== 'ok' || !chip.ticker) return chip.input
  if (!/\.(KS|KQ)$/i.test(chip.ticker)) return chip.ticker
  return tickerName(chip.ticker, names) || chip.name || chip.ticker
}

export function removeChip(chips: readonly TickerChip[], id: number): TickerChip[] {
  return chips.filter(c => c.id !== id)
}

/** 이미 확정된 티커 목록으로 칩을 만든다 (포트폴리오에서 불러오기). */
export function chipsFromTickers(tickers: readonly string[], firstId: number): TickerChip[] {
  const uniq = Array.from(new Set(tickers.map(t => t.trim().toUpperCase()).filter(Boolean)))
  return uniq.map((t, i) => ({ id: firstId + i, input: t, ticker: t, status: 'ok' as const, message: null }))
}

/** 요청 본문에 들어갈 티커 — 확정 칩만, 입력 순서, 중복 없이. */
export function confirmedTickers(chips: readonly TickerChip[]): string[] {
  const out: string[] = []
  for (const c of chips) {
    if (c.status === 'ok' && c.ticker && !out.includes(c.ticker)) out.push(c.ticker)
  }
  return out
}

/**
 * 실행할 수 없는 이유 — 실행 가능하면 null. 버튼의 disabled 와 클릭 시 재검사가 같이 쓴다.
 * 확인 중인 칩이 있으면 기다린다: 그 칩이 확정될지 모르는 채로 요청을 보내면 화면의
 * 칩과 요청 본문이 어긋난다 (Q-25).
 */
export function runBlocker(chips: readonly TickerChip[]): string | null {
  if (chips.some(c => c.status === 'checking')) return '종목을 확인하는 중입니다…'
  const n = confirmedTickers(chips).length
  if (n < MIN_TICKERS) {
    return n === 0 ? '서로 다른 종목을 2개 이상 추가해 주세요.'
                   : `서로 다른 종목을 2개 이상 추가해 주세요 (지금 ${n}개).`
  }
  return null
}
