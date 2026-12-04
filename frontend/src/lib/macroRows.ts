/**
 * lib/macroRows.ts
 * ────────────────
 * '시장지표' 탭의 행 — `/api/market/macro` 응답 → 시장별 라벨·값·기준 시점.
 *
 * 응답 키가 시장마다 다르다 (미국 FRED: fed_rate·cpi·gdp·t10y2y·bamlh0a0hym2 /
 * 한국 ECOS: base_rate·cpi_yoy·y3·y10·spread_10y3y·usdkrw). 화면이 미국 키만 읽어서
 * 한국 탭은 전부 '—' 였고, 단위만 남아 '—p' · '— bps' 가 찍혔다. 빠진 지표 안내도
 * 'FRED' 로 고정이었다 (QA 2026-11-30).
 *
 * 값이 없으면 단위 없이 '—' 다 (§2.3) — 단위를 템플릿에 붙이지 않고 포맷 함수가
 * 값이 있을 때만 붙인다. 색도 같은 판단을 한다: 모르는 스프레드를 초록(정상)으로
 * 칠하지 않는다.
 *
 * React·경로 별칭을 import 하지 않는다 — node 가 그대로 읽는다 (e2e/unit/macroRows).
 */
import { formatPrice, type Market } from './market'
import { signedPct } from './pct'
import type { MacroData } from '../types'

export interface MacroRow {
  key: string
  label: string
  value: string
  /** 기준 시점 문구 ('2026.10' · '2026.11.27' · '2026 3분기'). 모르면 null. */
  asOf: string | null
  /** 지정하지 않으면 중립색 */
  color?: string
  /** 값이 없는가 — 빠진 지표 안내에 쓴다 */
  missing: boolean
}

const NA = '—'
const MUTED = '#64748b'
const RED = '#ef4444'
const GREEN = '#10b981'
const AMBER = '#f59e0b'

const num = (v: unknown): number | null =>
  typeof v === 'number' && Number.isFinite(v) ? v : null

const pct = (v: number | null, d = 2) => (v == null ? NA : `${v.toFixed(d)}%`)
/** 스프레드(%p) — 부호를 붙인다 (역전이 음수라 부호가 정보다). */
const pp = (v: number | null, d = 2) => (v == null ? NA : signedPct(v, d, { suffix: '%p' }))
const bps = (v: number | null) => (v == null ? NA : `${v.toFixed(0)} bps`)
const spreadColor = (v: number | null) => (v == null ? MUTED : v < 0 ? RED : GREEN)

/**
 * 기준 시점 → 화면 문구. 서버가 주기를 문자열 모양으로 알려 준다:
 *   '2026-11-27' 일간 → '2026.11.27'
 *   '2026-10'    월간 → '2026.10'   (월간 값을 '10월 1일' 로 적지 않는다)
 *   '2026-Q3'    분기 → '2026 3분기'
 * 모르는 모양은 지어내지 않고 null.
 */
export function formatMacroAsOf(s: string | null | undefined): string | null {
  if (!s) return null
  let m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s)
  if (m) return `${m[1]}.${m[2]}.${m[3]}`
  m = /^(\d{4})-(\d{2})$/.exec(s)
  if (m) return `${m[1]}.${m[2]}`
  m = /^(\d{4})-Q([1-4])$/.exec(s)
  if (m) return `${m[1]} ${m[2]}분기`
  return null
}

interface Spec {
  key: string
  label: string
  fmt: (v: number | null) => string
  color?: (v: number | null) => string
}

const US_ROWS: Spec[] = [
  { key: 'fed_rate',     label: '기준금리',        fmt: v => pct(v) },
  { key: 'unemployment', label: '실업률',          fmt: v => pct(v) },
  { key: 'cpi',          label: 'CPI (전년비)',    fmt: v => pct(v) },
  { key: 'gdp',          label: 'GDP 성장률',      fmt: v => pct(v) },
  { key: 't10y2y',       label: '10Y-2Y 스프레드', fmt: v => pp(v), color: spreadColor },
  { key: 'bamlh0a0hym2', label: 'HY 스프레드',     fmt: bps,
    color: v => (v == null ? MUTED : v > 500 ? RED : AMBER) },
]

const KR_ROWS: Spec[] = [
  { key: 'base_rate',    label: '기준금리',          fmt: v => pct(v) },
  { key: 'cpi_yoy',      label: 'CPI (전년비)',      fmt: v => pct(v) },
  // 국고채는 ECOS 가 소수 셋째 자리까지 준다 — 두 자리로 줄이면 3Y·10Y 와 스프레드가
  // 서로 안 맞아 보인다 (3.685·3.832 → 3.69·3.83 인데 스프레드 0.147).
  { key: 'y3',           label: '국고채 3Y',         fmt: v => pct(v, 3) },
  { key: 'y10',          label: '국고채 10Y',        fmt: v => pct(v, 3) },
  { key: 'spread_10y3y', label: '10Y-3Y 스프레드',   fmt: v => pp(v, 3), color: spreadColor },
  { key: 'unemployment', label: '실업률',            fmt: v => pct(v) },
  // 환율은 원화 금액 표기 (§2.4 — lib/market.ts 포맷터). 마퀴의 USD/KRW 와 같은 모양.
  { key: 'usdkrw',       label: '원/달러',           fmt: v => formatPrice(v, 'KR') },
]

/** 출처 표식 → 시장. 서버가 `market` 을 싣기 전의 응답은 `source` 로 가른다. */
const SOURCE_MARKET: Record<string, Market> = {
  'FRED': 'US', 'fallback': 'US', 'ECOS': 'KR', 'ECOS+FRED': 'KR', 'unavailable': 'KR',
}

/**
 * 이 응답이 **이 시장의** 것인가. 시장마다 키가 다르므로 다른 시장의 응답을 그리면 값이 엉뚱한
 * 라벨에 붙는다 — 미국 10년물 4.85 가 '국고채 10Y 4.850%', 미국 실업률이 한국 실업률로, 그리고
 * 한국 키가 하나도 없으니 'ECOS 에서 읽지 못했습니다' 라는 거짓 실패 안내까지 (검증 2026-11-30,
 * 시장이 메모리에서만 바뀌는 첫 로그인 경로). 시장을 알 수 없는 응답(옛 서버·빈 값)은 막지 않는다.
 */
export function macroMatchesMarket(data: MacroData | null | undefined, market: Market): boolean {
  if (!data) return true
  const m = (data as { market?: string }).market
  if (m === 'US' || m === 'KR') return m === market
  const bySource = data.source ? SOURCE_MARKET[data.source] : undefined
  return bySource ? bySource === market : true
}

export function macroRows(data: MacroData | null | undefined, market: Market): MacroRow[] {
  const specs = market === 'KR' ? KR_ROWS : US_ROWS
  // 다른 시장의 응답은 값으로 쓰지 않는다 (macroMatchesMarket) — 그리는 쪽도 막지만 여기서도.
  const src = (macroMatchesMarket(data, market) ? (data ?? {}) : {}) as Record<string, unknown>
  const asOf = (macroMatchesMarket(data, market) ? (data?.as_of ?? {}) : {}) as Record<string, string | null | undefined>
  return specs.map(s => {
    const v = num(src[s.key])
    return {
      key: s.key,
      label: s.label,
      value: s.fmt(v),
      // 값이 없으면 기준일도 없다 — 서버가 이미 그렇게 주지만 화면도 같은 판단을 한다.
      asOf: v == null ? null : formatMacroAsOf(asOf[s.key]),
      ...(s.color ? { color: s.color(v) } : {}),
      missing: v == null,
    }
  })
}

/** 출처 표기 — 시장마다 다르다. 한국 환율은 야후에서 온다 (services/korea_macro.py). */
export function macroSourceLabel(market: Market): string {
  return market === 'KR' ? '한국은행 ECOS · Yahoo(환율)' : 'FRED'
}

/** 빠진 지표 안내. 다 있으면 null. 라벨로 적는다 — 서버 키('bamlh0a0hym2')는 사람이 못 읽는다. */
export function macroMissingNote(data: MacroData | null | undefined, market: Market): string | null {
  // 다른 시장의 응답이면 '읽지 못했다' 가 아니다 — 아직 이 시장 것을 받지 않았다.
  if (!macroMatchesMarket(data, market)) return null
  const missing = macroRows(data, market).filter(r => r.missing).map(r => r.label)
  if (!missing.length) return null
  return `일부 지표를 ${macroSourceLabel(market)} 에서 읽지 못했습니다 (${missing.join(', ')}). ` +
         `해당 항목은 '—' 로 표시됩니다.`
}
