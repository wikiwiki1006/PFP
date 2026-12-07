/**
 * 포트폴리오 화면의 주기 조회 간격 (2026-12-08, 하루 이용자 1,000명 대비 점검).
 *
 * 60초마다 /metrics · /holdings-detail 을 다시 부르던 것을, 보유 종목 가격이 **움직일 수 없는 시간**
 * (장외·주말·휴장)에는 5분으로 늦춘다. /market/snapshot(상단 마퀴)은 늦추지 않는다 — 시장과 무관한 전역
 * 목록(BTC 같은 24시간 자산 포함)이라 보유 종목 판정과 맞지 않는다. 그 판정은 화면이 시계로 하지 않고 서버가 준 값(`/metrics` 의
 * `prices_can_move` — 보유 종목·기준 지수별 `market_calendar.price_can_move`, CLAUDE.md §2.7)을 쓴다:
 * 미국 프리·애프터마켓(04:00–20:00 ET)과 한국 시간외(08:30–18:00 KST)도 '움직일 수 있는 시간' 이고,
 * 24시간 자산을 들고 있으면 늘 그렇다. 규칙을 프런트에 따로 옮기면 두 사본이 갈라진다.
 *
 * 값을 모르면(예시 데이터 · 아직 응답 전 · 옛 서버) 예전처럼 60초다 — 느리게 가는 쪽으로 추측하지 않는다.
 * 장이 열리는 순간에는 다음 조회(최대 5분 뒤)에 60초로 돌아온다. 창을 다시 볼 때(포커스)는 react-query 가
 * 묵은 값을 바로 다시 받는다.
 */
export const LIVE_POLL_MS = 60_000
export const IDLE_POLL_MS = 300_000

export function portfolioPollMs(metrics: { prices_can_move?: boolean | null } | null | undefined): number {
  return metrics?.prices_can_move === false ? IDLE_POLL_MS : LIVE_POLL_MS
}
