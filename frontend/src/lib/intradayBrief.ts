/**
 * lib/intradayBrief.ts
 * ────────────────────
 * '장중 브리핑' 버튼을 언제 보일지, 브리핑 두 종류(전날·장중)를 화면에서 어떻게 가를지.
 *
 * 운영자 요청 2026-12-07: 전날 브리핑 옆에 장중 브리핑 버튼을 두고, 미국·한국 **각각 정규장
 * 중에만** 보이게 한다. '장중' 판정은 서버가 한다 (`GET /api/reports/intraday-brief/status`,
 * 미국 09:30~16:00 ET·조기 폐장 13:00 / 한국 09:00~15:30 KST, 프리·애프터·시간외 제외).
 * 화면은 서버 답을 그대로 따르되 두 가지만 더 본다:
 *
 *   · 마감 시각(`closes_at`)이 지났으면 다음 조회를 기다리지 않고 바로 숨긴다 — 1분 주기
 *     조회 사이에 장이 닫히면 최대 1분 동안 버튼이 남아, 누르면 400 이 난다.
 *   · 상태를 모르면(요청 실패·다른 시장의 답·모양이 틀린 답) 숨긴다. 서버는 실패를
 *     `open:false` 로 위장하지 않고 5xx 를 준다 (§2.3) — 화면은 숨기되 console.warn 을 남긴다
 *     (호출자 몫). '모름' 을 '열림' 으로 읽어 버튼을 보이면 누를 때마다 실패한다.
 *
 * React·`@/` 별칭을 import 하지 않는다 — node 가 진짜 소스를 바로 읽어 검사한다
 * (e2e/unit/intradayBrief.test.mjs).
 */

export type BriefKind = 'daily' | 'intraday'

/** `GET /api/reports/intraday-brief/status` 응답. */
export interface IntradayStatus {
  market: string
  open: boolean
  status: 'pre' | 'open' | 'post' | 'closed' | string
  /** open 일 때 오늘 정규장 마감 시각 (ISO8601, 시간대 포함). 아니면 null. */
  closes_at: string | null
}

/** 장이 열려 있는 동안의 재조회 간격 (운영자 요청: 1분마다). */
export const INTRADAY_POLL_OPEN_MS = 60_000
/**
 * 장이 닫혀 있는 동안의 재조회 간격. 화면을 띄워 둔 채로 개장을 맞으면 버튼이 나타나야
 * 한다 — 닫혀 있을 때 아예 묻지 않으면 새로 고침 전까지 버튼이 안 보인다. 공개 달력
 * 정보라 비싸지 않지만 1분까지 당길 이유는 없다.
 */
export const INTRADAY_POLL_CLOSED_MS = 5 * 60_000

/** ISO 시각 → epoch ms. 못 읽으면 NaN. 시간대가 없으면 UTC 로 읽는다 (서버 시각은 UTC 다). */
export function parseCloseTime(iso: string | null | undefined): number {
  if (!iso) return NaN
  const s = String(iso).trim()
  if (!s) return NaN
  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s)
  return Date.parse(hasZone || !/T\d/.test(s) ? s : `${s}Z`)
}

/** 응답이 약속한 모양인가. 아니면 '모름' 이다. */
export function isIntradayStatus(x: unknown): x is IntradayStatus {
  if (!x || typeof x !== 'object') return false
  const o = x as Record<string, unknown>
  return typeof o.market === 'string' && typeof o.open === 'boolean'
}

/**
 * 장중 브리핑 버튼을 보일지.
 *
 * - 상태를 모르면(undefined·null·모양이 틀림) 숨긴다.
 * - 다른 시장의 답이면 숨긴다 — 시장을 바꾼 직전의 응답이 남아 있을 수 있다 (§2.1).
 * - `open:false` 면 숨긴다.
 * - `open:true` 라도 `closes_at` 이 지났으면 숨긴다 (다음 조회 전).
 * - `open:true` 인데 `closes_at` 이 없거나 못 읽으면 서버 판정을 믿고 보인다 — 1분 뒤
 *   다시 묻는다. 마감 시각을 몰라 숨기면 장중 내내 버튼이 사라진다.
 */
export function intradayButtonVisible(
  status: unknown,
  market: string,
  now: number = Date.now(),
): boolean {
  if (!isIntradayStatus(status)) return false
  if (status.market.toUpperCase() !== String(market || '').toUpperCase()) return false
  if (!status.open) return false
  const close = parseCloseTime(status.closes_at)
  if (Number.isFinite(close) && now >= close) return false
  return true
}

/**
 * 버튼을 숨길 때까지 남은 시간(ms). 보이는 상태가 아니거나 마감 시각을 모르면 null —
 * 그때는 주기 조회에 맡긴다. 화면은 이 시간 뒤에 다시 그리고 상태를 다시 묻는다.
 */
export function msUntilIntradayClose(
  status: unknown,
  market: string,
  now: number = Date.now(),
): number | null {
  if (!intradayButtonVisible(status, market, now)) return null
  const close = parseCloseTime((status as IntradayStatus).closes_at)
  return Number.isFinite(close) ? Math.max(0, close - now) : null
}

/** 상태 재조회 간격 — 열려 있으면 1분, 아니면(닫힘·모름) 5분. */
export function intradayPollMs(status: unknown, market: string, now: number = Date.now()): number {
  return intradayButtonVisible(status, market, now) ? INTRADAY_POLL_OPEN_MS : INTRADAY_POLL_CLOSED_MS
}

// ── 브리핑 종류 ────────────────────────────────────────────────────────────────

/**
 * 이력 행·파일 이름의 종류. 서버 `kind` 가 먼저, 없으면(옛 서버) 파일 이름 앞머리
 * (`intraday_brief_` / `daily_brief_`). 둘 다 모르면 전날 — 장중 브리핑이 생기기 전의
 * 이력은 전부 전날 브리핑이다.
 */
export function briefKindOf(row: { name?: string | null; kind?: string | null } | string | null | undefined): BriefKind {
  if (row == null) return 'daily'
  const name = typeof row === 'string' ? row : (row.name ?? '')
  const kind = typeof row === 'string' ? null : row.kind
  if (kind === 'intraday' || kind === 'daily') return kind
  return /^intraday_brief_/.test(name) ? 'intraday' : 'daily'
}

/** 종류 → 버튼·PDF 제목에 쓰는 이름. 두 버튼 글자가 서로 달라야 한다. */
export function briefKindLabel(kind: BriefKind): string {
  return kind === 'intraday' ? '장중 브리핑' : '전날 브리핑'
}

/** PDF 파일 이름 앞머리 (`pdfFileName` 의 kind). 서버 파일 이름의 앞머리와 같다. */
export function briefPdfKind(kind: BriefKind): string {
  return kind === 'intraday' ? 'intraday_brief' : 'daily_brief'
}

/** sessionStorage 에 남긴 값 → 종류. 모르는 값이면 전날 (장중 브리핑 전의 진행 상태). */
export function parseBriefKind(v: string | null | undefined): BriefKind {
  return v === 'intraday' ? 'intraday' : 'daily'
}

/**
 * 이력 행의 제목. 서버 `title` 이 있으면 그대로(전날·장중 둘 다 서버가 붙인다), 없으면
 * 장중 파일 이름만 여기서 해석한다 (`장중 브리핑 · 2026.12.07 10:32`). 그 밖은 null —
 * 호출자가 기존 `historyRowTitle` 로 넘긴다.
 */
export function intradayFallbackTitle(row: { name: string; title?: string | null; kind?: string | null }): string | null {
  if ((row.title ?? '').trim()) return null
  if (briefKindOf(row) !== 'intraday') return null
  const m = /_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(?=\.\w+$|_)/.exec(row.name)
  return m ? `장중 브리핑 · ${m[1]}.${m[2]}.${m[3]} ${m[4]}:${m[5]}` : '장중 브리핑'
}

/**
 * 재사용 안내 문장 — 서버가 준 `reused_note` 가 먼저(장중은 '30분 안' 같은 규칙이 다르다),
 * 없으면 호출자가 넘긴 기본 문장(전날 브리핑의 `reusedBriefText`).
 */
export function reusedNoteText(serverNote: unknown, fallback: string): string {
  return typeof serverNote === 'string' && serverNote.trim() ? serverNote.trim() : fallback
}
