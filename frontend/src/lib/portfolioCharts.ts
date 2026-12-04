/**
 * lib/portfolioCharts.ts
 * ──────────────────────
 * 포트폴리오 화면의 두 그래프(종목 수익률 선 · 기간별 수익 막대)가 쓰는 순수 규칙
 * (포트폴리오 v2, 운영자 결정 2026-12-03 — 현금 개념 삭제).
 *
 *   종목 수익률   그날 보유 종목의 평가손익률(%). 거래한 날에 세로 점선, 그 근처에 마우스를
 *                 올리면(휴대폰은 톡) 그날 거래 목록 — 매도는 실현 수익률·수익금까지.
 *   기간별 수익   기간마다 내 보유 종목 수익률 막대 + 같은 기간 벤치마크 막대 둘.
 *
 * 화면(React·차트 라이브러리)과 떼어 둔 이유: 거래 묶기·툴팁 줄·막대 행·페이지 같은 규칙을
 * node 로 잰다 (e2e/unit/portfolioCharts.test.mjs). 여기서는 `@/` 별칭 값 import 를 쓰지 않는다.
 *
 * 값이 없으면 null 그대로 둔다 — 0 은 '보합' 이라는 단정이다 (CLAUDE.md §2.3). 화면은 '—'.
 */
import { formatCompact, formatMoney, formatPrice, type Market } from './market'
import { fmtQty, moneyMarketOf } from './portfolioView'
import { pctTone, signedPct } from './pct'
import type {
  EquityCurve, EquityCurvePoint, EquityCurveTrade, PeriodInterval, PeriodReturns, PeriodTicker,
} from '../types'

// ── 공통: 부호 · 퍼센트 ──────────────────────────────────────────────────────

/** 값의 방향 — 색을 고르는 근거. 'na' 는 모름(null·NaN)이고 'flat' 은 정확히 0 이다.
 *  `digits` 를 주면 그 자릿수로 **반올림해 보이는 값**으로 판정한다 — 퍼센트 글자(pctText)와 같이 쓰는
 *  색은 `toneOf(v, 2)` 로, '0.00%' 가 빨강·초록으로 칠해지지 않게 (lib/pct). */
export type Tone = 'up' | 'down' | 'flat' | 'na'

export function toneOf(v: number | null | undefined, digits?: number): Tone {
  if (v == null || !Number.isFinite(v)) return 'na'
  if (digits != null) return pctTone(v, digits)
  return v > 0 ? 'up' : v < 0 ? 'down' : 'flat'
}

/** '+1.23%' · '-0.50%' · '0.00%' · '—'. 반올림해 0 이면 부호 없는 '0.00%' (lib/pct — '-0.00%' 를 내지 않는다). */
export function pctText(v: number | null | undefined, digits = 2): string {
  return signedPct(v, digits)
}

/** 부호를 통화기호 **앞**에 둔 금액 (`+$160.00` · `-₩3,000`). 0 은 부호 없이. */
export function signedPrice(v: number | null | undefined, market: Market): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const sign = v > 0 ? '+' : v < 0 ? '-' : ''
  return sign + formatPrice(Math.abs(v), market)
}

/** 색 — 사이트 규칙 (상승 초록 · 하락 빨강 · 0·모름 회색). 라이트 테마는 한 단계 진하게
 *  (light-theme.css 가 #10b981 → #059669 · #ef4444 → #dc2626 로 바꾸는 것과 같다).
 *  SVG·캔버스 색은 그 CSS 치환을 받지 못해 여기서 직접 고른다. */
export function toneColor(t: Tone, theme: 'light' | 'dark'): string {
  if (t === 'up') return theme === 'light' ? '#059669' : '#10b981'
  if (t === 'down') return theme === 'light' ? '#dc2626' : '#ef4444'
  return theme === 'light' ? '#64748b' : '#94a3b8'
}

/** 벤치마크 막대 색 — 내 막대(초록·빨강)보다 덜 눈에 띄는 무채색 두 단계. 첫 지수(S&P 500·코스피)는
 *  진한 회색, 두 번째(NASDAQ·코스닥)는 옅은 회색. 막대·범례·툴팁 점이 같은 값을 쓴다.
 *  (예전 선 그래프의 비교 지수 선과 같은 생각 — 2026-12 운영자 요청 '시장은 무채색'.) */
export function benchBarColors(theme: 'light' | 'dark'): { b0: string; b1: string } {
  return theme === 'light'
    ? { b0: '#64748b', b1: '#b6c2d2' }
    : { b0: '#94a3b8', b1: '#475569' }
}

// ── 종목 수익률: 기간 칩 ─────────────────────────────────────────────────────

export type CurveRange = '1M' | '3M' | '1Y' | 'ALL'

export const CURVE_RANGES: { key: CurveRange; label: string; title: string }[] = [
  { key: '1M', label: '1달', title: '최근 1개월' },
  { key: '3M', label: '3달', title: '최근 3개월' },
  { key: '1Y', label: '1년', title: '최근 1년' },
  { key: 'ALL', label: '전체', title: '첫 거래일부터' },
]

/** 'YYYY-MM-DD' 에서 달력으로 n 달 / n 년 앞. 말일 넘침은 그 달 말일로 (3/31 의 1달 앞 = 2/28).
 *  날짜는 **시장 현지 날짜 문자열**로 받는다 — UTC 로 자르면 경계가 하루 어긋난다 (P-12). */
export function shiftDate(day: string, months: number): string {
  const [y, m, d] = day.slice(0, 10).split('-').map(Number)
  const total = y * 12 + (m - 1) - months
  const ny = Math.floor(total / 12), nm = total % 12
  const last = new Date(Date.UTC(ny, nm + 1, 0)).getUTCDate()
  const dd = Math.min(d, last)
  return `${String(ny).padStart(4, '0')}-${String(nm + 1).padStart(2, '0')}-${String(dd).padStart(2, '0')}`
}

/** 기간 칩의 시작일. 전체는 null. */
export function rangeStart(range: CurveRange, today: string): string | null {
  if (range === '1M') return shiftDate(today, 1)
  if (range === '3M') return shiftDate(today, 3)
  if (range === '1Y') return shiftDate(today, 12)
  return null
}

export function sliceByRange<T extends { date: string }>(points: readonly T[], range: CurveRange, today: string): T[] {
  const from = rangeStart(range, today)
  return from == null ? points.slice() : points.filter(p => p.date >= from)
}

/** 그릴 값이 있는 점이 하나라도 있는가 — 없으면 그래프 대신 안내. */
export const hasCurveValue = (points: readonly EquityCurvePoint[]): boolean =>
  points.some(p => p.return_pct != null && Number.isFinite(p.return_pct))

/** 곡선 머리의 '기준일 · 값' — 보이는 구간의 **마지막 점** 그대로 (점검 2026-12-04).
 *
 * 예전(`lastValuePoint`)에는 값이 있는 마지막 점으로 거슬러 올라가, 전량 매도 뒤에도 머리가 며칠 전
 * '11/28 기준 +3.20%' 를 지금 값처럼 보였다. 이제 마지막 점의 값이 없으면 머리도 값이 없다:
 *   · 보유 0 (평가액·원가 0 · 종목 줄 없음) → `noHoldings` — 화면은 '보유 종목 없음'
 *   · 보유는 있는데 계산 불가(시세 없음 등) → `pct: null` — 화면은 '—'
 * 0 으로 채우지 않는다 (§2.3). 점이 하나도 없으면 null. */
export type CurveHead = { date: string; pct: number | null; noHoldings: boolean }

export function curveHead(points: readonly EquityCurvePoint[]): CurveHead | null {
  const p = points[points.length - 1]
  if (!p) return null
  const v = p.return_pct
  if (v != null && Number.isFinite(v)) return { date: p.date, pct: v, noHoldings: false }
  return { date: p.date, pct: null, noHoldings: pointHasNoHoldings(p) }
}

/** 그날 보유가 0 인가 — 서버는 보유 0 인 날 평가액·원가를 0, 종목 줄을 빈 배열로 싣는다
 *  (holdings_returns.curve_points). 시세만 없는 날은 원가로 평가해 평가액이 0 이 아니다. */
export function pointHasNoHoldings(p: Pick<EquityCurvePoint, 'market_value' | 'cost_basis' | 'holdings'>): boolean {
  if (Array.isArray(p.holdings)) return p.holdings.length === 0
  return p.market_value === 0 && p.cost_basis === 0
}

/** 툴팁 자리 — 커서 오른쪽 아래에 두고, 넘치면 왼쪽 · 위로. **그림 영역**(가로축 날짜 글자와 오른쪽 값 축을
 *  뺀 칸) 안에 가둔다 (점검 2026-12-04: 차트 전체 높이로 가둬 아래 날짜 글자를 덮었다).
 *  툴팁이 그림 영역보다 크면 위·왼쪽에 붙인다. */
export function placeTooltip(
  x: number, y: number, tw: number, th: number, plotW: number, plotH: number, gap = 14,
): { left: number; top: number } {
  let left = x + gap, top = y + gap
  if (left + tw > plotW) left = x - tw - gap
  if (left < 0) left = 0
  if (top + th > plotH) top = plotH - th
  if (top < 0) top = 0
  return { left, top }
}

// ── 종목 수익률: 거래한 날 ───────────────────────────────────────────────────

/** 거래가 곡선에 붙는 날 — 서버의 `point_date`(주말·휴장일 거래는 다음 세션), 없으면 거래일. */
export const tradeDay = (t: Pick<EquityCurveTrade, 'date' | 'point_date'>): string =>
  (t.point_date || t.date).slice(0, 10)

/** 곡선 날짜 → 그날 붙는 거래 (서버 순서 그대로). */
export function tradesByDate(trades: readonly EquityCurveTrade[]): Map<string, EquityCurveTrade[]> {
  const m = new Map<string, EquityCurveTrade[]>()
  for (const t of trades) {
    const day = tradeDay(t)
    const list = m.get(day)
    if (list) list.push(t)
    else m.set(day, [t])
  }
  return m
}

/** 그날 표식의 종류 — 매수만 · 매도만 · 둘 다. */
export function tradeDayKind(list: readonly EquityCurveTrade[]): 'buy' | 'sell' | 'both' {
  const b = list.some(t => t.side === 'BUY'), s = list.some(t => t.side === 'SELL')
  return b && s ? 'both' : s ? 'sell' : 'buy'
}

/** 거래한 날 점의 색 — 매수만 초록 · 매도만 빨강 · 같은 날 둘 다 주황. 그래프의 점과 범례가 **이 값 하나**를 쓴다
 *  (예전에는 그래프에만 주황이 있고 범례는 매수·매도 둘뿐이었다 — 시나리오 검증 US3-4). */
export const TRADE_DAY_COLOR: Record<ReturnType<typeof tradeDayKind>, string> = {
  buy: '#10b981', sell: '#ef4444', both: '#f59e0b',
}

/** 범례 항목 — `tradeDayKind` 가 낼 수 있는 종류 전부, 이 순서로. */
export const TRADE_DAY_LEGEND: { kind: ReturnType<typeof tradeDayKind>; label: string; title: string }[] = [
  { kind: 'buy', label: '매수', title: '매수만 있었던 날' },
  { kind: 'sell', label: '매도', title: '매도만 있었던 날' },
  { kind: 'both', label: '매수·매도', title: '같은 날 매수와 매도가 함께 있었던 날' },
]

/**
 * 거래일 흡착 허용치(px) — 커서·손가락이 점선에서 이만큼 안이면 그 거래일의 툴팁을 보인다.
 *
 * 예전에는 고정 ±6px(마우스)·±16px(톡)이었다. 전체 기간처럼 봉이 촘촘하면(1440 에서 봉 4.3px · 휴대폰 1.8px)
 * 6px 은 한 봉을 넘어, 십자선의 날짜는 06-18 인데 툴팁은 06-22 였다. 휴대폰 16px 은 9봉이라 전체 기간에서
 * 거래가 없는 날은 톡으로 볼 수 없었다 (시나리오 검증 US3-5).
 *  · 마우스: 봉 간격의 **절반**을 넘지 않는다 — 흡착은 그 거래일 자기 칸 안에서만 일어나므로 십자선의 날짜와
 *    툴팁의 날짜가 언제나 같다.
 *  · 톡: 봉 1.5칸까지 — 손가락은 커서보다 무디다. 톡은 십자선을 고른 날로 옮기므로(setCrosshairPosition)
 *    십자선과 툴팁이 어긋나지 않고, 두 칸 이상 떨어진 날은 그날 값을 볼 수 있다.
 * `barPx` 는 지금 화면의 봉 간격(px) — 모르면(null·0·NaN) 예전 고정값.
 */
export function snapTolerance(barPx: number | null | undefined, touch: boolean): number {
  const cap = touch ? 16 : 6
  if (barPx == null || !Number.isFinite(barPx) || barPx <= 0) return cap
  return Math.min(cap, touch ? barPx * 1.5 : barPx / 2)
}

/**
 * 가로축 첫 눈금 — 그래프 첫 날이 '날' 눈금(라이브러리 기본 '6일')으로 찍히면 '4월 6일' 처럼 달을 붙인다.
 * 첫 날이 달 중간이면 그 달 이름이 축에 한 번도 나오지 않아 '6일 · 5월 · 6월 …' 로 읽혔다 (US3-6 · KR F6).
 * 첫 날이 아니면 null — 라이브러리 기본 글자를 그대로 쓴다. `time` 은 setData 에 넘긴 'YYYY-MM-DD' 문자열이
 * 오지만, 영업일 객체({year, month, day})로 와도 같은 날로 읽는다.
 */
export function firstDayTickLabel(time: unknown, firstDate: string): string | null {
  let s: string | null = null
  if (typeof time === 'string') s = time.slice(0, 10)
  else if (time && typeof time === 'object' && 'year' in time && 'month' in time && 'day' in time) {
    const t = time as { year: number; month: number; day: number }
    s = `${t.year}-${String(t.month).padStart(2, '0')}-${String(t.day).padStart(2, '0')}`
  }
  if (!s || s !== firstDate.slice(0, 10)) return null
  const [, m, d] = s.split('-').map(Number)
  return `${m}월 ${d}일`
}

/** 커서 x 에서 가장 가까운 거래일 — `tolerance` 픽셀 안에 있을 때만. 점선 '근처' 의 판정.
 *  같은 거리면 앞(이른) 날을 고른다. 좌표를 모르는 날(화면 밖)은 null 로 들어온다. */
export function nearestTradeDay(
  cursorX: number,
  days: readonly { date: string; x: number | null }[],
  tolerance: number,
): string | null {
  let best: string | null = null
  let bestD = Infinity
  for (const d of days) {
    if (d.x == null || !Number.isFinite(d.x)) continue
    const dist = Math.abs(d.x - cursorX)
    if (dist <= tolerance && dist < bestD) { best = d.date; bestD = dist }
  }
  return best
}

/** 툴팁의 거래 한 줄. 통화는 **티커**가 정한다 (§2.4) — 한국 화면에서 미국 종목도 달러. */
export interface TradeLine {
  side: 'BUY' | 'SELL'
  /** '매수' · '매도' · '보유 등록'(등록 마법사로 넣은 보유 — 체결이 아니다) */
  sideLabel: string
  name: string
  /** '3주 × $231.40' */
  qtyPrice: string
  /** '$694.20' */
  amount: string
  /** 매도만 — '+20.00% · +$160.00'. 계산 불가면 '실현 손익 —'. 매수는 null. */
  realized: { text: string; tone: Tone } | null
  /** 거래를 적은 날이 곡선의 날과 다르면(주말·휴장일 거래) 그 날 — '11/29 거래'. 같으면 null. */
  when: string | null
}

/** 종목 이름 규칙 — 보유 표와 같다: 한국은 이름(코드만으로는 회사를 알 수 없다), 미국은 티커. */
export function tradeName(t: EquityCurveTrade, market: Market, nameOf: (ticker: string) => string): string {
  if (market === 'KR') return t.name && t.name !== t.ticker ? t.name : nameOf(t.ticker)
  return t.ticker
}

export function tradeLines(
  list: readonly EquityCurveTrade[],
  market: Market,
  nameOf: (ticker: string) => string,
): TradeLine[] {
  return list.map(t => {
    const mk = moneyMarketOf(t.ticker, market)
    const sell = t.side === 'SELL'
    let realized: TradeLine['realized'] = null
    if (sell) {
      const hasPct = t.realized_pct != null && Number.isFinite(t.realized_pct)
      const hasPnl = t.realized_pnl != null && Number.isFinite(t.realized_pnl)
      realized = hasPct || hasPnl
        ? {
            text: [hasPct ? pctText(t.realized_pct) : null, hasPnl ? signedPrice(t.realized_pnl, mk) : null]
              .filter(Boolean).join(' · '),
            tone: toneOf(hasPnl ? t.realized_pnl : t.realized_pct),
          }
        : { text: '실현 손익 —', tone: 'na' }
    }
    const day = t.date.slice(0, 10)
    return {
      side: t.side,
      sideLabel: sell ? '매도' : t.registration ? '보유 등록' : '매수',
      name: tradeName(t, market, nameOf),
      qtyPrice: `${fmtQty(t.qty)}주 × ${formatPrice(t.price, mk)}`,
      amount: formatPrice(t.amount, mk),
      realized,
      when: day !== tradeDay(t) ? `${day.slice(5).replace('-', '/')} 거래` : null,
    }
  })
}

/** 툴팁 머리 — 그날의 보유 종목 수익률과 평가액·매입원가 (포트폴리오 시장 통화).
 *  `held` = 그날 보유가 있었는가. 서버는 보유 0 인 날 수익률 null · 금액 0 을 준다 — 그날
 *  '평가액 $0.00' 을 적지 않고 '보유 없음' 으로 말한다. */
export function curvePointSummary(p: EquityCurvePoint, market: Market): {
  date: string; pct: string; tone: Tone; value: string | null; cost: string | null; held: boolean
} {
  const held = p.return_pct != null && Number.isFinite(p.return_pct)
  const money = (v: number | null) => (held && v != null && Number.isFinite(v) ? formatMoney(v, market) : null)
  return {
    date: p.date,
    pct: pctText(p.return_pct),
    tone: toneOf(p.return_pct, 2),
    value: money(p.market_value),
    cost: money(p.cost_basis),
    held,
  }
}

// ── 종목 수익률: 그날 보유 종목 (툴팁, 2026-12-04) ───────────────────────────

/** 데스크탑 툴팁 목록의 길이 — 넘치면 상위 N 줄 + '외 k종목'. 휴대폰은 톡 → 차트 아래 칸이라 전부 보인다. */
export const TIP_HOLDINGS_LIMIT = { desktop: 8 } as const
export const TIP_PERIOD_TICKERS_LIMIT = { desktop: 8 } as const

/** 종목 이름 규칙 (`tradeName` 과 같다) — 한국은 이름, 미국은 티커. */
function holdingName(ticker: string, name: string | null | undefined, market: Market,
                     nameOf: (ticker: string) => string): string {
  if (market === 'KR') return name && name !== ticker ? name : nameOf(ticker)
  return ticker
}

/** 툴팁의 보유 종목 한 줄. */
export interface HoldingLine {
  ticker: string
  name: string
  /** 그날 평가손익률 '+3.00%' — 시세가 없어 원가로 평가한 종목은 '—'. */
  pct: string
  tone: Tone
  /** 그날 평가액 — 통화는 티커가 정한다 (§2.4). `compactMoney` 면 짧은 표기(₩3.40억 · $12.3K). */
  value: string
  /** 그날 보유 평가액 대비 비중 '42.1%'. */
  weight: string
  /** 시세가 없어 원가로 평가했다 (평가손익률 모름). */
  atCost: boolean
}

/**
 * 곡선 점 하나의 보유 종목 — 평가액 큰 순, 상위 `limit` 줄과 나머지 개수.
 * 서버의 압축 모양(`[k, 평가액, 원가, 평가손익률]` + `holding_tickers`)을 펼친다. 순번이 목록 밖이면
 * 그 칸은 버린다(옛 응답과 섞일 때). 비중의 분모는 그날 종목 평가액 합(원가 평가 종목 포함 — 점의
 * `market_value` 와 같은 값)이다.
 */
export function pointHoldingLines(
  p: Pick<EquityCurvePoint, 'holdings'>,
  holdingTickers: EquityCurve['holding_tickers'],
  market: Market,
  nameOf: (ticker: string) => string,
  opts: { limit?: number; compactMoney?: boolean } = {},
): { lines: HoldingLine[]; more: number; total: number } {
  const list = holdingTickers ?? []
  const rows = (p.holdings ?? []).flatMap(h => {
    const meta = Array.isArray(h) ? list[h[0]] : undefined
    if (!meta) return []
    return [{ meta, mv: finiteOrNull(h[1]), pct: finiteOrNull(h[3]) }]
  })
  rows.sort((a, b) => (b.mv ?? -Infinity) - (a.mv ?? -Infinity) || a.meta.ticker.localeCompare(b.meta.ticker))
  const total = rows.reduce((s, r) => s + (r.mv ?? 0), 0)
  const limit = opts.limit ?? Infinity
  const lines = rows.slice(0, limit).map(r => {
    const mk = moneyMarketOf(r.meta.ticker, market)
    return {
      ticker: r.meta.ticker,
      name: holdingName(r.meta.ticker, r.meta.name, market, nameOf),
      pct: pctText(r.pct),
      tone: toneOf(r.pct, 2),
      value: opts.compactMoney ? formatCompact(r.mv, mk) : formatMoney(r.mv, mk),
      weight: r.mv != null && total > 0 ? `${(r.mv / total * 100).toFixed(1)}%` : '—',
      atCost: r.pct == null,
    }
  })
  return { lines, more: Math.max(0, rows.length - lines.length), total: rows.length }
}

// ── 기간별 수익 ──────────────────────────────────────────────────────────────

export const PERIOD_INTERVALS: { key: PeriodInterval; label: string }[] = [
  { key: '1w', label: '1주' },
  { key: '1m', label: '1달' },
  { key: '3m', label: '3달' },
  { key: '6m', label: '6달' },
]

/** 막대 묶음 한 칸. `b0`·`b1` 은 응답 `benchmarks` 의 순서 — 이름은 그 배열에서 읽는다
 *  (시장마다 다르다: 미국 S&P 500·NASDAQ, 한국 코스피·코스닥 — 화면이 지어내지 않는다). */
export interface PeriodBarRow {
  key: string
  label: string
  start: string
  end: string
  partial: boolean
  mine: number | null
  b0: number | null
  b1: number | null
  /** 그 기간 종목별 몫 (서버 순서 — 수익률 큰 순). 옛 응답은 빈 배열. */
  tickers: PeriodTicker[]
}

const finiteOrNull = (v: unknown): number | null =>
  typeof v === 'number' && Number.isFinite(v) ? v : null

export function periodBarRows(resp: PeriodReturns | null | undefined): PeriodBarRow[] {
  if (!resp) return []
  const [s0, s1] = resp.benchmarks.map(b => b.symbol)
  // 열쇠에 순번을 넣는다 — 가로축 칸·막대 색 칸을 이 값으로 찾는데, 날짜가 겹치는 응답이 와도
  // 칸이 섞이지 않게 (같은 열쇠면 축 글자가 전부 첫 칸의 이름이 된다).
  return resp.periods.map((p, i) => ({
    key: `${i}|${p.start}~${p.end}`,
    label: p.label,
    start: p.start,
    end: p.end,
    partial: !!p.partial,
    mine: finiteOrNull(p.portfolio_pct),
    b0: s0 == null ? null : finiteOrNull(p.benchmarks?.[s0]),
    b1: s1 == null ? null : finiteOrNull(p.benchmarks?.[s1]),
    tickers: Array.isArray(p.tickers) ? p.tickers : [],
  }))
}

/** 한 화면에 보일 막대 묶음 — 맨 끝(최근)이 0쪽. 묶음이 많으면 '이전' 으로 넘긴다.
 *  마지막(가장 오래된) 쪽은 덜 차더라도 맨 앞에서 끊는다 — 같은 기간이 두 쪽에 겹치지 않게. */
export function periodPage(total: number, pageSize: number, page: number): {
  from: number; to: number; pages: number; page: number
} {
  const size = Math.max(1, Math.floor(pageSize))
  const pages = Math.max(1, Math.ceil(total / size))
  const p = Math.min(Math.max(0, Math.floor(page)), pages - 1)
  const to = Math.max(0, total - p * size)
  const from = Math.max(0, to - size)
  return { from, to, pages, page: p }
}

/** 세로축 — 범위와 눈금. 0 을 반드시 넣고(막대는 0 에서 자란다) 눈금은 0 을 지나는 고른 간격
 *  (1·2·2.5·5 × 10ⁿ %p). 위아래로 한 칸 이하의 여유. 값이 없으면 ±1%. */
export function barScale(rows: readonly Pick<PeriodBarRow, 'mine' | 'b0' | 'b1'>[]): {
  domain: [number, number]; ticks: number[]
} {
  const vals = rows.flatMap(r => [r.mine, r.b0, r.b1]).filter((v): v is number => v != null && Number.isFinite(v))
  const lo0 = Math.min(0, ...vals), hi0 = Math.max(0, ...vals)
  const span = hi0 - lo0
  if (!vals.length || span === 0) return { domain: [-1, 1], ticks: [-1, -0.5, 0, 0.5, 1] }
  const raw = span / 4
  const mag = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].map(k => k * mag).find(s => s >= raw) ?? 10 * mag
  // 막대 끝이 축 끝에 붙지 않게 — 끝값이 눈금에 딱 맞으면 한 칸 더.
  const lo = lo0 < 0 ? Math.floor(lo0 / step - 0.15) * step : 0
  const hi = hi0 > 0 ? Math.ceil(hi0 / step + 0.15) * step : 0
  const ticks: number[] = []
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(+v.toFixed(6))
  return { domain: [+lo.toFixed(6), +hi.toFixed(6)], ticks }
}

/** 세로축 범위만 (`barScale().domain`). */
export const barDomain = (rows: readonly Pick<PeriodBarRow, 'mine' | 'b0' | 'b1'>[]): [number, number] =>
  barScale(rows).domain

/** 진행 중인 기간의 이름 — 막대 축·툴팁에 '진행 중' 대신 쓴다 (운영자 지시 2026-12-04). */
export function currentPeriodLabel(interval: string | undefined): string {
  return ({ '1w': '이번 주', '1m': '이번 달', '3m': '이번 분기', '6m': '이번 반기' } as Record<string, string>)[interval ?? ''] ?? '진행 중'
}

/** 기간 표기 — '2026-10-01 ~ 2026-10-31', 진행 중이면 '2026-12-01 ~ 오늘 (진행 중)'. */
export function periodRangeText(row: Pick<PeriodBarRow, 'start' | 'end' | 'partial'>): string {
  return row.partial ? `${row.start} ~ 오늘 (진행 중)` : `${row.start} ~ ${row.end}`
}

/** 툴팁의 세 줄 — 내 보유 종목 · 벤치마크 둘. 이름은 응답에서. */
export function periodTooltipLines(
  row: PeriodBarRow,
  benchmarks: readonly { symbol: string; label: string }[],
): { key: 'mine' | 'b0' | 'b1'; name: string; text: string; tone: Tone }[] {
  const out: { key: 'mine' | 'b0' | 'b1'; name: string; text: string; tone: Tone }[] = [
    { key: 'mine', name: '내 보유 종목', text: pctText(row.mine), tone: toneOf(row.mine, 2) },
  ]
  if (benchmarks[0]) out.push({ key: 'b0', name: benchmarks[0].label, text: pctText(row.b0), tone: toneOf(row.b0, 2) })
  if (benchmarks[1]) out.push({ key: 'b1', name: benchmarks[1].label, text: pctText(row.b1), tone: toneOf(row.b1, 2) })
  return out
}

/** 기간 툴팁의 종목 한 줄. */
export interface PeriodTickerLine {
  ticker: string
  name: string
  /** 그 종목의 기간 수익률 '+6.00%' · 모르면 '—'. */
  text: string
  tone: Tone
  /** 막대 값 중 이 종목 몫 '+1.20%p' — 모르면 null (줄에서 뺀다). */
  contrib: string | null
  /** 기간 일부만 보유 — 화면은 '일부 기간'. */
  partial: boolean
}

/** 기간 하나의 종목 줄 — 서버 순서(수익률 큰 순) 그대로, 상위 `limit` 줄과 나머지 개수. */
export function periodTickerLines(
  tickers: readonly PeriodTicker[] | null | undefined,
  market: Market,
  nameOf: (ticker: string) => string,
  limit = Infinity,
): { lines: PeriodTickerLine[]; more: number } {
  const all = (tickers ?? []).filter(t => t && typeof t.ticker === 'string')
  const lines = all.slice(0, limit).map(t => {
    const pct = finiteOrNull(t.pct)
    const c = finiteOrNull(t.contribution_pct)
    return {
      ticker: t.ticker,
      name: holdingName(t.ticker, t.name, market, nameOf),
      text: pctText(pct),
      tone: toneOf(pct, 2),
      contrib: c == null ? null : `${c > 0 ? '+' : ''}${c.toFixed(2)}%p`,
      partial: !!t.partial_hold,
    }
  })
  return { lines, more: Math.max(0, all.length - lines.length) }
}
