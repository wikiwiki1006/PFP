/**
 * lib/tickerNames.ts
 * ──────────────────
 * 종목을 화면에 부르는 이름 — **한 곳에서만** 정한다 (순수 함수, node 단위 검사 대상).
 *
 * 이름 사전은 `useTickerNames()` 가 `/api/market/ticker-names` 에서 받는다 (한국만 — 미국은 빈 사전).
 * 서버 사전은 상장 전체 + ETF·ETN + 시총 상위다 (backend `korea_universe.name_map`). 예전에는
 * 시총 상위 350종 + ETF 뿐이라 휴니드테크놀러지스·기가레인 같은 중소형주가 거래 내역·실적표·
 * 차트 툴팁·종목 상세에서 코드로 보였다 (보유 표만 행에 실린 이름으로 이름을 보였다 — 2026-11-30).
 *
 * 같은 코드가 자료마다 `.KS`/`.KQ` 로 다르게 적히기도 한다(서버 `korea_universe.lookup` 이 6자리
 * 코드로 맞추는 이유와 같다). 사전에 정확히 없으면 6자리 코드의 다른 접미사로 한 번 더 찾는다.
 */

/** 한국 종목 코드 — 6자리(최근 상장은 영문 섞임) + 접미사, 또는 접미사 없는 숫자 6자리. */
const KR_WITH_SUFFIX = /^([0-9A-Z]{6})\.(KS|KQ)$/
const KR_BARE = /^(\d{6})$/

/**
 * 사전에서 찾은 종목 이름. 없으면 `undefined` (코드를 이름으로 돌려주지 않는다 — 고정폭 글꼴
 * 여부처럼 '이름이 있는가' 를 따로 묻는 자리가 있다). 미국 티커는 사전이 비어 있어 언제나 `undefined`.
 */
export function tickerName(
  ticker: string | null | undefined,
  names: Record<string, string> | null | undefined,
): string | undefined {
  if (!ticker || !names) return undefined
  const raw = ticker.trim()
  const up = raw.toUpperCase()
  const pick = (k: string) => {
    const n = (names[k] ?? '').trim()
    return n && n.toUpperCase() !== up ? n : undefined
  }
  const direct = pick(raw) ?? pick(up)
  if (direct) return direct
  const m = KR_WITH_SUFFIX.exec(up) ?? KR_BARE.exec(up)
  if (!m) return undefined
  return pick(`${m[1]}.KS`) ?? pick(`${m[1]}.KQ`)
}

/**
 * 목록에서 종목을 부를 이름. 한국은 이름, 미국은 티커.
 * 이름을 못 찾으면 티커를 그대로 쓴다 — 빈 칸으로 두면 무슨 종목인지 알 수 없다.
 */
export function displayTicker(
  ticker: string | null | undefined,
  names: Record<string, string> | null | undefined,
): string {
  if (!ticker) return ''
  return tickerName(ticker, names) ?? ticker
}
