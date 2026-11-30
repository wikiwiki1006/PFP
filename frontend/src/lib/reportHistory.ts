/**
 * lib/reportHistory.ts
 * ────────────────────
 * 리포트·브리핑·시나리오 **이력 목록과 내려받기 파일**에 보일 사람의 말.
 *
 * 2026-11-22 첫 사용자 점검(ISSUES Q-26): 이력 목록이 원시값을 그대로 보였다 —
 * 산업 리포트는 `lens_industry_Shipbuilding_&_Machinery_20261122_2357.md`,
 * 브리핑은 `daily_brief_….md`, 매크로 모드는 `fast`/`standard`. 공유 캐시를
 * 재사용해도 아무 표시가 없었고, 미·한 브리핑 PDF 가 둘 다
 * `daily_brief_20261122_2352.pdf` 로 내려와 어느 시장 것인지 알 수 없었다.
 *
 * 서버가 이력 행에 `title` 을 실으면(routers/reports.py) 그것이 먼저다. 이 파일의
 * 파일명 해석은 `title` 이 없는 옛 행·옛 서버를 위한 대비다.
 *
 * React·`@/` 별칭을 import 하지 않는다 — node 가 진짜 소스를 바로 읽어 검사한다
 * (e2e/unit/reportHistory.test.mjs).
 */

/** 이력 행 중 제목을 정하는 데 쓰는 필드. */
export interface HistoryRowLike {
  name: string
  type?: string | null
  /** 서버가 붙이는 사람이 읽는 제목 (있으면 그대로 쓴다). */
  title?: string | null
  /** 종목 리포트의 티커 (저장 때 metadata) */
  ticker?: string | null
}

/** 산업 목록(`/api/reports/industries`)에서 이름을 찾는 데 필요한 필드. */
export interface IndustryLike {
  id: string
  name_kr: string
  name_en: string
}

const STAMP_RE = /_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(?=\.\w+$|_)/

/** 파일명 속 `YYYYMMDD_HHMM` → `2026.11.22 23:52`. 없으면 null. */
export function reportStamp(name: string): string | null {
  const m = STAMP_RE.exec(name)
  return m ? `${m[1]}.${m[2]}.${m[3]} ${m[4]}:${m[5]}` : null
}

/** 파일명 속 `YYYYMMDD_HHMM` 원문 (PDF 파일명에 다시 쓴다). 없으면 null. */
export function reportStampRaw(name: string): string | null {
  const m = STAMP_RE.exec(name)
  return m ? `${m[1]}${m[2]}${m[3]}_${m[4]}${m[5]}` : null
}

/**
 * 종목 리포트 파일명의 티커 조각(`lens_005930KS_…` → `005930KS`)을 이름 사전의
 * 키와 맞춘다. 저장할 때 티커의 점을 뺐다 (routers/reports.py `re.sub(r"[^\w]", "", ticker)`).
 */
function tickerFromSlug(slug: string, names: Readonly<Record<string, string>>): string | null {
  const s = slug.toUpperCase()
  return Object.keys(names).find(t => t.replace(/[^\w]/g, '').toUpperCase() === s) ?? null
}

/**
 * 산업 리포트 파일명(`lens_industry_<영문명 공백→_>_<시각>.md`, routers/reports.py)
 * → 산업 목록의 항목. 못 찾으면 null.
 */
export function industryFromReportName(
  name: string,
  industries: readonly IndustryLike[] | null | undefined,
): IndustryLike | null {
  if (!/^lens_industry_/.test(name)) return null
  const slug = name.replace(/\.(md|json)$/i, '').replace(/^lens_industry_/, '').replace(/_\d{8}_\d{4}$/, '')
  return (industries ?? []).find(i => i.name_en.replace(/ /g, '_') === slug || i.id === slug) ?? null
}

/**
 * 파일명 → 목록에 보일 제목. 날짜·시각은 목록의 다른 줄에 따로 보이므로 종목·산업
 * 리포트 제목에는 넣지 않는다. 브리핑은 날짜가 곧 정체라 넣는다.
 *
 *   daily_brief_20261122_2352.md                      → 전날 브리핑 · 2026.11.22 23:52
 *   lens_industry_Shipbuilding_&_Machinery_….md       → 조선·기계 (산업 목록에 있으면) / Shipbuilding & Machinery
 *   lens_005930KS_….md                                → 삼성전자 (이름 사전에 있으면) / 005930KS
 *   lens_AAPL_….md                                    → AAPL
 *   macro_20261122_2352_금리_인상….json                → 금리 인상…
 */
export function prettyReportName(
  name: string,
  opts: {
    names?: Readonly<Record<string, string>>
    industries?: readonly IndustryLike[]
  } = {},
): string {
  const names = opts.names ?? {}
  const base = name.replace(/\.(md|json)$/i, '')

  if (/^daily_brief_/.test(name)) {
    const stamp = reportStamp(name)
    return stamp ? `전날 브리핑 · ${stamp}` : '전날 브리핑'
  }

  if (/^lens_industry_/.test(name)) {
    const hit = industryFromReportName(name, opts.industries)
    if (hit) return hit.name_kr || hit.name_en
    const slug = base.replace(/^lens_industry_/, '').replace(/_\d{8}_\d{4}$/, '')
    return slug.replace(/_/g, ' ').trim() || '산업 리포트'
  }

  if (/^lens_/.test(name)) {
    const slug = base.replace(/^lens_/, '').replace(/_\d{8}_\d{4}$/, '')
    const t = tickerFromSlug(slug, names)
    if (t) return names[t] && names[t] !== t ? names[t] : t
    return slug.toUpperCase() || '종목 리포트'
  }

  if (/^macro_/.test(name)) {
    const ev = base.replace(/^macro_/, '').replace(/^\d{8}_\d{4}_?/, '').replace(/_+/g, ' ').trim()
    return ev || '매크로 시나리오'
  }

  return base
}

/**
 * 이력 행의 제목. 서버의 `title` → (종목 리포트) 티커의 이름 → 파일명 해석 순.
 * 한국 종목은 이름이다 — 파일명에는 코드(`lens_005930KS_…`)가 들어 있다.
 */
export function historyRowTitle(
  row: HistoryRowLike,
  opts: {
    names?: Readonly<Record<string, string>>
    industries?: readonly IndustryLike[]
  } = {},
): string {
  const t = (row.title ?? '').trim()
  if (t) return t
  const names = opts.names ?? {}
  if (row.ticker) {
    const n = names[row.ticker] || names[row.ticker.toUpperCase()]
    return n && n !== row.ticker ? n : row.ticker
  }
  return prettyReportName(row.name, opts)
}

// ── 매크로 모드 ────────────────────────────────────────────────────────────────

export const MACRO_MODE_LABELS: Readonly<Record<string, string>> = {
  fast: '빠름', standard: '표준', full: '전체',
}

/** 매크로 시나리오 모드 → 한글. 비었으면 null(그리지 않는다), 모르는 값은 받은 그대로. */
export function macroModeLabel(mode: string | null | undefined): string | null {
  const m = (mode ?? '').trim()
  if (!m) return null
  return MACRO_MODE_LABELS[m] ?? m
}

// ── 공유 캐시 표시 ────────────────────────────────────────────────────────────

export interface CacheInfo {
  from_cache?: boolean | null
  cached_at?: string | null
  cache_age_hours?: number | null
}

/** 경과 시간(시) → `방금` / `N분 전` / `N시간 전` / `N일 전`. */
export function ageLabel(hours: number): string {
  if (!Number.isFinite(hours) || hours < 0) hours = 0
  const minutes = Math.floor(hours * 60)
  if (minutes < 1) return '방금'
  if (hours < 1) return `${minutes}분 전`
  if (hours < 24) return `${Math.floor(hours)}시간 전`
  return `${Math.floor(hours / 24)}일 전`
}

/**
 * 공유 캐시를 재사용한 결과면 `공유 캐시 · N시간 전 생성`, 아니면 null.
 *
 * 경과 시간은 **`cached_at`(절대 시각)에서 지금 다시 잰다.** `cache_age_hours` 는
 * 잡이 끝난 순간의 값이라, sessionStorage 에서 되살린 결과에서는 그만큼 낡는다.
 * `cached_at` 을 못 읽을 때만 그 값을 쓰고, 둘 다 없으면 시간 없이 캐시라는 사실만.
 */
export function sharedCacheNote(r: CacheInfo | null | undefined, now: number = Date.now()): string | null {
  if (!r?.from_cache) return null
  let hours: number | null = null
  if (r.cached_at) {
    const t = Date.parse(r.cached_at)
    if (Number.isFinite(t)) hours = Math.max(0, (now - t) / 3_600_000)
  }
  if (hours == null && typeof r.cache_age_hours === 'number' && Number.isFinite(r.cache_age_hours)) {
    hours = r.cache_age_hours
  }
  return hours == null ? '공유 캐시 · 이전에 생성된 리포트' : `공유 캐시 · ${ageLabel(hours)} 생성`
}

// ── 내려받는 파일 이름 ─────────────────────────────────────────────────────────

/** 파일 이름에 넣어도 되는 글자만 (종목명의 공백·& 등은 `_`). */
export function fileSafe(s: string): string {
  return s.replace(/[\\/:*?"<>|&\s]+/g, '_').replace(/^_+|_+$/g, '')
}

/** 로컬 날짜 `YYYY-MM-DD`. `toISOString()` 은 UTC 라 한국 오전 9시 전에는 어제가 된다. */
export function localDateStamp(d: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/** 시장의 현지 시간대와 표시 이름 — 리포트 '기준일' 과 같은 달력 (backend routers/reports 의 브리핑 제목과 같다). */
const MARKET_TZ: Readonly<Record<string, { tz: string; label: string }>> = {
  KR: { tz: 'Asia/Seoul', label: 'KST' },
  US: { tz: 'America/New_York', label: 'ET' },
}

/** ISO 시각 → epoch ms. 시간대 표기가 없으면 UTC 로 읽는다 (서버 시각은 UTC 다 —
 *  `Date.parse` 는 표기 없는 날짜+시각을 브라우저 시간으로 읽어 시차만큼 어긋난다). */
function parseServerTime(iso: string | null | undefined): number {
  if (!iso) return NaN
  const s = String(iso).trim()
  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(s)
  return Date.parse(hasZone || !/T\d/.test(s) ? s : `${s}Z`)
}

function marketParts(iso: string | null | undefined, market: string) {
  const m = MARKET_TZ[String(market || '').toUpperCase()]
  const t = parseServerTime(iso)
  if (!m || !Number.isFinite(t)) return null
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: m.tz, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(new Date(t))
  const get = (type: string) => parts.find(p => p.type === type)?.value ?? ''
  const out = { y: get('year'), mo: get('month'), d: get('day'), h: get('hour'), mi: get('minute'), label: m.label }
  return /^\d{4}$/.test(out.y) && [out.mo, out.d, out.h, out.mi].every(x => /^\d{2}$/.test(x)) ? out : null
}

/**
 * 이력 행의 `created_at` → 그 시장 현지 시각 `YYYYMMDD_HHMM`. 과거 리포트 PDF 파일 이름에 쓴다.
 * 이력 목록의 시각(`marketLocalTime`)과 **같은 시간대**다 — 둘이 어긋나면 어느 파일이 어느 행인지
 * 알 수 없다.
 *
 * 서버 파일명의 `YYYYMMDD_HHMM` 은 서버 시계(Cloud Run = UTC)라, 목록이 `오후 2:37` 인 리포트가
 * `…_20261130_0537.pdf` 로 내려왔고 한국 오전 9시 전이면 날짜가 전날이었다 (QA 2026-11-30).
 * 시각을 못 읽거나 모르는 시장이면 null — 호출자가 파일명 시각으로 물러선다.
 */
export function marketLocalStamp(iso: string | null | undefined, market: string): string | null {
  const p = marketParts(iso, market)
  return p ? `${p.y}${p.mo}${p.d}_${p.h}${p.mi}` : null
}

/**
 * 이력 목록에 보일 생성 시각 — 그 시장 현지 시각과 시간대 표시 (`2026.11.30 14:37 KST`,
 * 미국 `2026.11.30 00:37 ET`). 예전 목록은 브라우저 시간이라 미국 리포트의 PDF 파일 이름(ET)과
 * 달랐다. 못 읽으면 빈 문자열.
 */
export function marketLocalTime(iso: string | null | undefined, market: string): string {
  const p = marketParts(iso, market)
  return p ? `${p.y}.${p.mo}.${p.d} ${p.h}:${p.mi} ${p.label}` : ''
}

/**
 * PDF 파일 이름: `<종류>_<시장>_<조각…>.pdf`. 시장을 꼭 넣는다 — 미·한 브리핑이
 * 같은 이름으로 내려와 덮어쓰거나 `(1)` 이 붙었다 (ISSUES Q-26).
 * 빈 조각은 뺀다.
 */
export function pdfFileName(kind: string, market: string, ...parts: Array<string | null | undefined>): string {
  const pieces = [kind, market, ...parts]
    .map(p => fileSafe(String(p ?? '')))
    .filter(Boolean)
  return `${pieces.join('_')}.pdf`
}

/**
 * 산업 리포트의 사람이 읽는 이름 — 한글 → 영문 → id 순. PDF 파일 이름에 쓴다.
 * 예전에는 내부 id 를 넣어 `lens_industry_KR_kr_shipbuilding_2026-11-25.pdf` 로 내려왔다
 * (QA 2026-11-25). 종목 리포트는 이미 종목명(`lens_KR_SK하이닉스_…`)이다.
 */
export function industryLabel(r: {
  industry_name_kr?: string | null
  industry_name_en?: string | null
  industry_id?: string | null
} | null | undefined): string {
  return (r?.industry_name_kr || '').trim()
    || (r?.industry_name_en || '').trim()
    || (r?.industry_id || '').trim()
    || '산업'
}

// ── 자동 검사 경고 ─────────────────────────────────────────────────────────────
//
// 리포트는 생성 뒤 규칙 검사(report_writer.check_report)를 거치고, 고쳐 쓴 뒤에도 남은
// 문제는 결과의 `quality_warnings` 와 **본문 끝 경고 블록**으로 내보낸다:
//
//   > **[자동 검사 경고]** 자동 검사에서 아래 문제가 남았습니다. 해당 수치·서술은 …
//   > - 'X. 종합 결론' 의 Bull 목표주가(₩3,500,000)가 HEADER(₩2,800,000)와 다릅니다.
//
// 화면은 이 값을 **읽지 않았다** — 경고는 접힌 마지막 섹션(X) 끝의 인용문으로만 있어,
// 목표주가가 서로 다른 리포트가 아무 표시 없이 정상처럼 보였다 (§2.3, QA 2026-11-25).
// 이력에서 연 리포트는 본문(원문 마크다운)만 받으므로 블록을 원문에서 찾는다.

/** 본문 끝 경고 블록의 표지 — backend `report_writer.QUALITY_WARNING_MARKER` 와 같은 문자열. */
export const QUALITY_WARNING_MARKER = '[자동 검사 경고]'

/** 원문 마크다운의 경고 블록에서 경고 문장을 꺼낸다. 블록이 없으면 빈 목록. */
export function qualityWarningsFromRaw(raw: string | null | undefined): string[] {
  if (!raw || !raw.includes(QUALITY_WARNING_MARKER)) return []
  const out: string[] = []
  let inBlock = false
  for (const line of raw.split(/\r?\n/)) {
    const t = line.trim()
    if (t.startsWith('>') && t.includes(QUALITY_WARNING_MARKER)) { inBlock = true; continue }
    if (!inBlock) continue
    if (!t.startsWith('>')) { inBlock = false; continue }
    // `> - 문장` (또는 `> * 문장`). 머리 줄 뒤의 빈 인용 줄(`>`)은 건너뛴다.
    const m = /^>\s*[-*]\s+(.+)$/.exec(t)
    if (m) {
      const w = m[1].trim()
      if (w && !out.includes(w)) out.push(w)
    }
  }
  return out
}

/** 경고를 읽을 결과·이력 행의 모양. */
export interface QualityInfo {
  quality_warnings?: unknown
  raw?: string | null
}

/**
 * 화면에 띄울 자동 검사 경고. 서버가 준 `quality_warnings`(목록)가 먼저다 — 빈 목록이면
 * 서버가 '경고 없음' 이라고 답한 것이다. 필드가 없거나(이력에서 연 본문·옛 결과) null 이면
 * (규칙 검사 전 저장본) 원문의 경고 블록을 찾는다.
 */
export function reportQualityWarnings(r: QualityInfo | null | undefined): string[] {
  if (!r) return []
  if (Array.isArray(r.quality_warnings)) {
    const ws = r.quality_warnings
      .filter((w): w is string => typeof w === 'string')
      .map(w => w.trim())
      .filter(Boolean)
    // 서버 목록이 비었는데 본문에 블록이 있으면(이론상 없다) 본문을 믿는다 — 경고를 숨기는
    // 쪽으로 틀리지 않는다.
    return ws.length ? ws : qualityWarningsFromRaw(r.raw)
  }
  return qualityWarningsFromRaw(r.raw)
}
