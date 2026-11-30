/**
 * components/portfolio/dailyChangeHeader.ts
 * ─────────────────────────────────────────
 * 보유 표의 일변동률 컬럼 헤더 문자열.
 *
 * `AlphaTerminal` 안에 인라인으로 있던 것을 뽑았다. 응답 → 문자열인 순수
 * 함수인데 컴포넌트 안에 있으면 **브라우저를 띄워 화면의 글자를 읽는 것
 * 말고는 검증할 방법이 없다.** 실제로 `some`/`every` 를 틀린 채로 나간 적이
 * 있고 그건 사람이 화면을 보고서야 잡혔다. 여기서는 행 배열을 직접 넣어
 * 잰다.
 */

/** 이 함수가 실제로 읽는 필드만 받는다. `HoldingDetail` 전체를 요구하면
 *  테스트가 읽지도 않는 열 개 남짓한 필드를 매번 지어내야 하고, 그러다
 *  보면 지어낸 값이 판단에 영향을 준다고 착각하게 된다. */
export interface DailyChangeRow {
  ticker: string
  as_of?: string | null
  is_live?: boolean
  /** 그 종목 거래소의 **지금** 세션 (pre/open/post/closed) — routers/portfolio `market_session`.
   *  옛 응답에는 없다(그때는 is_live 만 본다). */
  session?: string | null
  /** 실시간가가 **시간외 체결**인가 (live_prices `_is_extended_trade`) */
  extended_hours?: boolean | null
}

const KRX_SETTLE_MIN = 16 * 60   // 16:00 KST — 같은 날 일봉을 공식 종가로 믿는 시각 (CLAUDE.md §2.6)

const isKrTicker = (t: string) => /\.(KS|KQ)$/i.test(t)

/** 지금 한국 시각(분) — 브라우저 시간대와 무관하게 UTC+9. */
const kstMinutes = (now: Date) => ((now.getUTCHours() + 9) % 24) * 60 + now.getUTCMinutes()

/**
 * 이 행의 값이 **지금 움직이는 가격**인가.
 *
 * `is_live` 는 "실시간 경로에서 받았다" 일 뿐이다. 장 마감 뒤(post)에 받은 실시간가는
 * 대개 그날 정규장 종가이고(live_prices `_is_extended_trade` docstring), 그걸 'LIVE' 라고
 * 하면 바로 위 1Day 카드('1Day (11/30)' — 장 마감)와 어긋난다 (QA 2026-11-30, 15:33 KST).
 * 정규장(open)이거나 실제 시간외 체결(extended_hours)일 때만 움직이는 가격이다.
 * 세션을 모르는 옛 응답은 예전 규칙(is_live)대로 본다.
 */
export function movingNow(r: DailyChangeRow): boolean {
  if (!r.is_live) return false
  if (r.extended_hours) return true
  return r.session == null || r.session === 'open'
}

export function dailyChangeHeader(
  holdings: readonly DailyChangeRow[] | null | undefined,
  now: Date = new Date(),
): string {
  // `?? []` 가 아니라 이 형태인 이유: 호출부가 react-query 의 `data` 를 그대로
  // 넘기므로 로딩 중에는 undefined 다. 로딩과 "보유 없음" 은 둘 다 기준일을
  // 말할 수 없어 같은 중립 문자열로 간다.
  const rows = (holdings ?? []).filter(h => h.ticker !== 'CASH')
  if (!rows.length) return '일변동률'

  // `some` 이 아니라 `every` 다. 한 종목만 실시간이어도 헤더가 'LIVE' 라고
  // 하면 **표 전체가 실시간이라는 주장**이 된다. fallback_df 로 채운 행은
  // 마지막 확정 종가이고(is_live=false, chg_pct=null), 현재가 칸은 실시간
  // 행과 똑같이 보인다 — 구별할 근거가 툴팁뿐이라 헤더가 유일하게 눈에
  // 띄는 신호다. 섞여 있으면 섞였다고 말한다.
  if (rows.every(movingNow)) return '일변동률 · LIVE'
  if (rows.some(movingNow)) return '일변동률 · 일부 실시간'

  const asOf = rows.find(r => r.as_of)?.as_of
  const md = asOf ? asOf.slice(5).replace('-', '/') : null

  // 한국은 15:30 에 장이 끝나도 16:00 까지는 그날 종가를 공식 종가로 믿지 않는다 (§2.6 —
  // 동시호가·일봉 확정). 그 30분 동안의 값은 '종가' 라고 단정하지 않는다.
  const krUnsettled = rows.some(r =>
    r.is_live && r.session === 'post' && isKrTicker(r.ticker) && kstMinutes(now) < KRX_SETTLE_MIN)
  if (krUnsettled) return md ? `일변동률 (${md} 장 마감 · 종가 확정 전)` : '일변동률 (장 마감 · 종가 확정 전)'

  return md ? `일변동률 (${md} 종가)` : '일변동률'
}
