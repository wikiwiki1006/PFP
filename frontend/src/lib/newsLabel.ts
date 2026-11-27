/**
 * lib/newsLabel.ts
 * ────────────────
 * 뉴스 목록의 꼬리표(태그) 글자.
 *
 * 서버(`services/market_data.get_news`)는 종목 기사에는 티커를, 시장 전반 기사에는
 * 고정값 `MACRO` 를 `ticker` 칸에 싣는다. 이 값은 **분류 키**라 서버에서 바꾸지 않는다 —
 * 화면이 시장에 맞는 말로 바꾼다. 한국 화면은 `시장상황`, 미국 화면은 그대로 `MACRO`
 * (운영자 요청 2026-11-27).
 *
 * React·`@/` 별칭을 import 하지 않는다 — node 가 진짜 소스를 바로 읽어 검사한다
 * (e2e/unit/newsLabel.test.mjs).
 */

/** 서버가 시장 전반 기사에 붙이는 분류 키. */
export const MACRO_NEWS_TAG = 'MACRO'

/** 시장 전반 기사인가 (대소문자·공백 무시). */
export function isMacroNews(tag: string | null | undefined): boolean {
  return (tag ?? '').trim().toUpperCase() === MACRO_NEWS_TAG
}

/** 시장 전반 기사 꼬리표 — 한국 `시장상황`, 그 밖은 `MACRO`. */
export function macroNewsLabel(market: string): string {
  return market === 'KR' ? '시장상황' : MACRO_NEWS_TAG
}

/**
 * 뉴스 꼬리표 글자. 시장 전반 기사면 시장별 말, 아니면 `tickerLabel`(종목 표시 이름)에 맡긴다.
 */
export function newsTagLabel(
  tag: string,
  market: string,
  tickerLabel: (t: string) => string = t => t,
): string {
  return isMacroNews(tag) ? macroNewsLabel(market) : tickerLabel(tag)
}
