/**
 * lib/suggestions.ts
 * ──────────────────
 * 종목 제안 목록을 키보드로 다루는 규칙. **판정은 여기 한 곳에서만 한다.**
 *
 * 종목을 고르는 입력칸이 다섯 곳이다(종목 추가 · 상단 검색 · 종목 상세 모달 ·
 * 설정 마법사 · AI 리서치). 각자 Enter 를 따로 판정하면 한 곳만 고쳐지고
 * 나머지는 옛 규칙으로 남는다 — 실제로 화살표 선택은 종목 추가에만 있었고,
 * 상단 검색은 미완성 입력("삼성")을 그대로 티커로 열어 "데이터 없음" 을 띄웠다.
 *
 * 이 파일은 React·경로 별칭(`@/`)을 import 하지 않는다. node 가 타입만 벗겨
 * 바로 읽을 수 있어야 테스트가 **진짜 소스**를 부른다 (CLAUDE.md §6).
 */

import { tickerName } from './tickerNames.ts'

export interface Suggestion {
  ticker: string
  name: string
  /** 화면과 **다른** 시장의 종목일 때만 붙는다 (`mergeCrossMarket`) — 목록이 시장 표시를 단다. */
  market?: 'US' | 'KR'
}

/** 한글이 들어 있는가 — 한국 종목명 검색어. */
const HANGUL = /[ㄱ-ㆎ가-힣]/

/**
 * 조회용 검색(상단 검색 · 종목 상세)에서 두 시장의 결과를 한 목록으로 (점검 2026-12-04).
 *
 * 미국 화면에서 '삼성전자' 를 치면 미국 목록만 찾아 제안이 0개였고, Enter 는 '삼성전자' 를 티커로
 * 열어 빈 모달("삼성전자 데이터 없음")이었다. 종목을 **보는** 자리는 시장을 가를 이유가 없다 —
 * 가격도 화면이 아니라 티커의 통화로 그린다 (§2.4). 그래서 다른 시장의 결과를 `market` 표시를 달아
 * 뒤에 붙이고, 한글 검색어면 한국 결과를 앞에 둔다(한글 이름은 한국 종목의 이름이다).
 *
 * **담는 자리(거래 입력·설정 마법사·최적화)는 이 함수를 쓰지 않는다** — 한 포트폴리오에 두 시장이
 * 섞이면 평가액이 단위 없이 더해진다 (§2.1). 같은 티커는 한 줄로 접는다(먼저 온 것).
 */
export function mergeCrossMarket(
  query: string,
  mine: readonly Suggestion[],
  theirs: readonly Suggestion[],
  otherMarket: 'US' | 'KR',
  limit: number = 5,
): Suggestion[] {
  const tagged = theirs.map(s => ({ ...s, market: otherMarket }))
  const ordered = otherMarket === 'KR' && HANGUL.test(query) ? [...tagged, ...mine] : [...mine, ...tagged]
  const seen = new Set<string>()
  const out: Suggestion[] = []
  for (const s of ordered) {
    const k = norm(s.ticker)
    if (!k || seen.has(k)) continue
    seen.add(k)
    out.push(s)
    if (out.length >= limit) break
  }
  return out
}

/**
 * 티커 모양인가 — 영문·숫자와 `. - = ^` 만 (`AAPL` `BRK-B` `005930.KS` `^KS11` `CL=F`).
 *
 * `resolveTickerInput` 은 아무것도 못 찾으면 친 글자를 대문자 티커로 돌려준다(목록 밖 심볼·지수를
 * 열 수 있게). 한글 이름이나 띄어쓴 말은 티커일 수 없다 — 그걸 그대로 열면 빈 모달("삼성전자 데이터
 * 없음")이다. 조회 자리는 이 함수로 거르고 '찾지 못했다' 안내를 보인다.
 */
export function looksLikeTicker(s: string): boolean {
  const t = (s ?? '').trim()
  return t.length > 0 && t.length <= 20 && /^\^?[A-Z0-9][A-Z0-9.\-=]*$/i.test(t)
}

/** 조회 검색이 아무 종목도 찾지 못했을 때의 안내 (상단 검색 · 종목 상세). */
export function notFoundMessage(typed: string): string {
  return `'${typed.trim()}' 에 맞는 종목을 찾지 못했습니다 — 티커(예: AAPL)나 종목명(예: 삼성전자)으로 검색하세요`
}

/** 비교용 정규화 — 앞뒤 공백·대소문자·유니코드 조합형 차이를 지운다. */
function norm(s: string | null | undefined): string {
  return (s ?? '').normalize('NFC').trim().toUpperCase()
}

/**
 * 한국 종목코드 6자리 — 숫자로 시작하고 영문 대문자가 섞일 수 있다. 2024년부터 새 코드는 영숫자다
 * (`0043B0` 같은 ETF). 숫자만 보면 그 종목은 코드로 쳐도 풀리지 않았다 (2026-11-30 검증).
 */
const KR_CODE = /^\d[0-9A-Z]{5}$/i

/** 한국 종목코드(`005930.KS` · `0043B0.KS`)의 6자리 부분 (대문자). 한국 코드가 아니면 null. */
function krCode(ticker: string): string | null {
  const m = /^(\d[0-9A-Z]{5})\.K[SQ]$/i.exec(ticker.trim())
  return m ? m[1].toUpperCase() : null
}

/**
 * 입력과 **정확히 같은** 항목인가 — 티커, 한국 코드 6자리, 또는 이름.
 *
 * 6자리를 따로 보는 이유: 사용자는 '.KS' 를 모른다. `005930` 을 친 사람은
 * `005930.KS` 를 정확히 입력한 것이다. 반대로 미국 `BRK.B` 에서 점 앞만
 * 떼어 `BRK` 와 같다고 보면 안 되므로, 한국 코드 모양일 때만 적용한다.
 */
export function isExactMatch(input: string, s: Suggestion): boolean {
  const q = norm(input)
  if (!q) return false
  if (norm(s.ticker) === q) return true
  const code = krCode(s.ticker)
  if (code != null && code === q) return true
  return norm(s.name) === q
}

/**
 * 제안 목록이 **보이는 상태**에서 Enter 를 눌렀을 때 고를 항목.
 *
 *   1. 화살표로 고른 항목이 있으면 그것
 *   2. 입력과 정확히 같은 티커/이름이 목록에 있으면 그것 (목록 순서상 첫 번째)
 *   3. 없으면 목록의 첫 번째
 *
 * 목록이 비었으면 `null` — 호출자는 기존 Enter 동작을 한다. 목록이 안 보이는
 * 상태를 여기에 넘기지 않는다: 보이지 않는 목록에서 고르면 사용자가 본 적
 * 없는 종목이 선택된다.
 *
 * 2 가 3 보다 앞서는 이유: 서버 정렬은 관련도지 일치가 아니다. `LG` 를 쳤는데
 * 시총이 큰 `LG화학` 이 첫 줄이면, 첫 줄을 고르는 규칙은 사용자가 정확히
 * 입력한 종목을 버린다.
 */
export function pickOnEnter<T extends Suggestion>(
  input: string,
  list: readonly T[],
  highlighted: number = -1,
): T | null {
  if (!list.length) return null
  if (Number.isInteger(highlighted) && highlighted >= 0 && highlighted < list.length) {
    return list[highlighted]
  }
  return list.find(s => isExactMatch(input, s)) ?? list[0]
}

/**
 * 화살표 키로 옮긴 강조 위치. 목록 밖으로 나가지 않는다.
 *
 * 아직 아무것도 강조하지 않은 상태(-1)에서 ↓ 는 첫 줄, ↑ 도 첫 줄이다 —
 * ↑ 로 마지막 줄에 가면 긴 목록에서 사용자가 위치를 잃는다.
 */
export function moveHighlight(current: number, delta: 1 | -1, length: number): number {
  if (length <= 0) return -1
  if (current < 0) return 0
  return Math.max(0, Math.min(length - 1, current + delta))
}

/**
 * 종목을 고른 뒤 **입력칸에 남길 글자.** 한국은 이름, 미국은 티커.
 *
 * 입력칸에 보이는 글자와 서버로 보내는 티커는 다른 값이다 — 한국 종목을 고르면
 * 칸에는 '삼성전자' 가 남고, 거래·조회에는 '005930.KS' 가 간다. 이름을 못
 * 받았으면 티커를 남긴다 — 빈 칸은 무엇을 골랐는지 알려 주지 못한다.
 */
export function selectionLabel(
  market: string,
  ticker: string,
  name?: string | null,
): string {
  if (market !== 'KR') return ticker
  const n = (name ?? '').trim()
  return n || ticker
}

/**
 * 제안 목록 없이 받는 입력칸에서 쓰는 이름 해석 — 입력이 사전의 이름과
 * **정확히** 같을 때만 그 티커를 준다. 없으면 null (호출자는 입력을 그대로 쓴다).
 *
 * 부분 일치로 고르지 않는다. 목록을 보여 주지 않는 자리에서 "삼성" 을
 * 삼성제약으로 바꾸면 사용자는 무엇이 골라졌는지 모른다.
 */
export function tickerByExactName(
  input: string,
  names: Readonly<Record<string, string>>,
): string | null {
  const q = norm(input)
  if (!q) return null
  let hit: string | null = null
  for (const [ticker, name] of Object.entries(names)) {
    if (norm(name) !== q) continue
    // 같은 이름의 다른 종목(코드가 다름)이 또 있으면 고르지 않는다 — 사용자 몫이다.
    // 같은 코드의 .KS/.KQ 두 표기는 한 종목이다 (서버 `_kr_tickers_by_exact_name` 과 같다).
    if (hit && codeOf(hit) !== codeOf(ticker)) return null
    hit = hit ?? ticker
  }
  return hit
}

/** 같은 종목인지 볼 열쇠 — 한국은 6자리 코드, 그 밖은 티커. */
function codeOf(ticker: string): string {
  return krCode(ticker) ?? norm(ticker)
}

/**
 * 목록에서 입력과 정확히 같은 항목 — **하나로 정해질 때만.** 같은 이름의 다른 종목이
 * 둘 이상이면 null (사용자가 골라야 한다, 짐작하지 않는다). 없어도 null.
 */
export function uniqueExactMatch<T extends Suggestion>(input: string, list: readonly T[]): T | null {
  const hits = list.filter(s => isExactMatch(input, s))
  if (!hits.length) return null
  const first = hits[0]
  return hits.every(s => codeOf(s.ticker) === codeOf(first.ticker)) ? first : null
}

/**
 * 손에 있는 것(받아 둔 제안 목록 · 이름 사전)만으로 입력을 **정확히** 푼다.
 * 못 풀면 null — 서버에 물어야 한다 (`resolveTickerInput`).
 *
 * 6자리 코드는 사전에서 `.KS`·`.KQ` 를 붙여 찾는다. 사용자는 접미사를 모른다
 * (`000660` → `000660.KS`). 사전에 없으면 짐작하지 않는다 — 코스닥 종목에
 * `.KS` 를 붙이면 없는 종목을 조회한다.
 */
export function resolveLocally(
  input: string,
  names: Readonly<Record<string, string>>,
  known: readonly Suggestion[] = [],
): Suggestion | null {
  const typed = input.trim()
  if (!typed) return null
  const hit = uniqueExactMatch(typed, known)
  if (hit) return hit
  const byName = tickerByExactName(typed, names)
  if (byName) return { ticker: byName, name: names[byName] ?? '' }
  if (KR_CODE.test(typed)) {
    const code = typed.toUpperCase()
    for (const t of [`${code}.KS`, `${code}.KQ`]) {
      if (names[t] != null) return { ticker: t, name: names[t] }
    }
  }
  return null
}

/** 입력 해석 결과 — 종목 하나로 정해졌거나, 사용자가 목록에서 골라야 한다. */
export type TickerResolution =
  | { kind: 'ticker'; ticker: string; name?: string }
  | { kind: 'choose'; items: Suggestion[] }

/**
 * 목록이 **안 보이는** 상태의 Enter — 입력을 종목으로 푼다 (ISSUES Q-12).
 *
 * 국면·페어 입력칸은 사전 이름과 정확히 같거나 접미사까지 붙은 티커만 받았다.
 * `000660` 은 "데이터를 불러올 수 없습니다", `삼성` 은 페어에서 "삼성 는 현재
 * 선택한 시장의 종목이 아닙니다" 로 끝났다 — 상단 검색은 둘 다 푸는데.
 *
 *   1. 손에 있는 것으로 정확히 풀리면 그것 (`resolveLocally`)
 *   2. 아니면 상단 검색과 같은 검색(`search` = api `searchTickers`)에 묻는다
 *      — 정확히 같은 항목이 있으면 그것
 *      — 없고 후보가 있으면 `choose`: 호출자는 목록을 펼쳐 고르게 한다.
 *        첫 줄을 몰래 고르지 않는다 (`삼성` → 삼성전자인지 삼성물산인지 사용자 몫)
 *      — 후보가 없는 6자리 코드는 서버의 종목 확인(`exists` = api `checkTickerExists`)에 묻는다 —
 *        서버가 .KS/.KQ 를 붙여 준다. 예전에는 `069500` 을 그대로 보내 "069500 데이터 없음" 이었다
 *        (QA 2026-11-30). 확인이 실패하거나 없다고 하면 아래로 (서버가 '찾지 못했다' 고 말한다)
 *      — 후보도 없으면(지수 `^KS11`, 목록 밖 심볼, 검색 실패) 입력을 대문자 티커로
 *   빈 입력은 null.
 *
 * `search`·`exists` 를 인자로 받는다 — 이 파일은 api 를 import 하지 않는다 (node 검사).
 */
export async function resolveTickerInput(
  input: string,
  names: Readonly<Record<string, string>>,
  known: readonly Suggestion[],
  search: (q: string) => Promise<Suggestion[]>,
  exists?: (code: string) => Promise<{ ticker: string; exists: boolean; name?: string | null }>,
): Promise<TickerResolution | null> {
  const typed = input.trim()
  if (!typed) return null
  const local = resolveLocally(typed, names, known)
  if (local) return { kind: 'ticker', ticker: local.ticker, name: local.name }
  let found: Suggestion[] = []
  try {
    found = await search(typed)
  } catch {
    // 검색이 안 되면 입력을 그대로 보낸다 — 서버가 이유(detail)를 말해 준다.
    found = []
  }
  const exact = uniqueExactMatch(typed, found)
  if (exact) return { kind: 'ticker', ticker: exact.ticker, name: exact.name }
  // 정확히 같은 이름이 둘 이상이어도 여기로 온다 — 그중 하나를 짐작하지 않고 고르게 한다.
  if (found.length > 0) return { kind: 'choose', items: found }
  if (exists && KR_CODE.test(typed)) {
    try {
      const r = await exists(typed.toUpperCase())
      if (r?.exists && r.ticker && krCode(r.ticker) === typed.toUpperCase()) {
        return { kind: 'ticker', ticker: r.ticker, name: r.name || tickerName(r.ticker, names) || undefined }
      }
    } catch {
      // 확인이 안 되면 입력을 그대로 보낸다 — 서버가 이유(detail)를 말해 준다.
    }
  }
  return { kind: 'ticker', ticker: typed.toUpperCase() }
}

/**
 * 제안 목록의 한 줄 위에서 마우스를 **뗐을 때** 그 줄을 고를지 (components/SuggestionList).
 *
 * 고르기는 mousedown 이 아니라 mouseup 이다 — 한국어 IME 의 조합 확정이 mousedown 뒤에
 * 도착하면, mousedown 에서 바꾼 칸에 조합 글자가 다시 들어가 고른 것이 풀렸다 ('삼성화재성').
 *
 * @param pressedInside 목록이 열린 뒤 마지막 mousedown 이 목록 안이었나. `null` 은 누름을
 *   못 봤다는 뜻(IME 가 첫 누름을 먹는 환경) — 뗀 자리를 고른다. `false`(목록 밖에서 눌러
 *   끌고 온 것 — 칸의 글자를 드래그로 고르다 내려옴)는 고르지 않는다.
 * @param button 뗀 버튼 (0 = 주 버튼).
 */
export function pickOnRelease(pressedInside: boolean | null, button: number): boolean {
  return button === 0 && pressedInside !== false
}
