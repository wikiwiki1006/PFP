/**
 * lib/priceAxis.ts
 * ────────────────
 * 가격 차트의 **축과 값 표기** 규칙 — 종목 상세(LightweightDailyChart)·매매신호
 * (TechLwcChart)·국면(RegimePanel)·페어(PairsTradingPanel)가 같이 쓴다.
 *
 * 한 화면 안의 차트 넷이 축을 각자 정하다가 이런 것들이 나왔다 (ISSUES Q-15):
 *   · 한국 축 한 줄에 `₩360만 … ₩120만 · ₩800,000 · ₩400,000` 이 섞였다 —
 *     formatAxisPrice 가 값마다 100만 기준으로 따로 줄이기 때문이다.
 *   · PLTR 매매신호 차트의 세로축이 `-$20` 까지 내려갔다 (최저 $11.98) — 자동
 *     맞춤의 아래 여백이 가격 범위에 비례해, 범위가 넓으면 0 밑으로 나간다.
 *   · 페어 가격축이 $0/₩0 에서 시작해 두 선이 위쪽에 눌렸다.
 *   · 코스피(`^KS11`)가 `₩4,870` 으로 — 지수는 통화가 아니다.
 *
 * 통화 문자열은 여기서 만들지 않는다. 금액은 전부 lib/market.ts 의 포맷터를
 * 거치고(§2.4), 여기는 **어느 포맷터를 축 전체에 쓸지** 만 정한다. 기호가 없는
 * 지수만 직접 숫자로 적는다.
 *
 * React·경로 별칭을 import 하지 않는다 — node 가 그대로 읽어 단위 검사한다
 * (e2e/unit/priceAxis.test.mjs).
 */
import { formatAxisPrice, formatManwon, formatPrice, marketSymbol, type Market } from './market'
import { isIndexTicker, priceMarketOf } from './chartProvider'

/** 가격의 단위. 지수는 통화가 아니라 포인트라 `'INDEX'` (기호 없이 적는다). */
export type PriceUnit = Market | 'INDEX'

export function priceUnitOf(ticker: string): PriceUnit {
  return isIndexTicker(ticker) ? 'INDEX' : priceMarketOf(ticker)
}

const plain = (v: number, digits: number) =>
  v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })

/** 값 하나 (헤더·범례·툴팁). 지수는 기호 없이 소수 둘째 자리, 그 밖은 formatPrice. */
export function formatUnitPrice(v: number | null | undefined, unit: PriceUnit): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return unit === 'INDEX' ? plain(v, 2) : formatPrice(v, unit)
}

/** 눈금 간격에 맞는 소수 자리 — 간격이 1 미만인데 정수로 적으면 이웃 눈금이 같은 글자가 된다. */
function stepDigits(values: readonly number[]): number {
  const s = [...values].filter(Number.isFinite).sort((a, b) => a - b)
  let step = Infinity
  for (let i = 1; i < s.length; i++) {
    const d = s[i] - s[i - 1]
    if (d > 0 && d < step) step = d
  }
  if (!Number.isFinite(step) || step >= 1) return 0
  return step >= 0.1 ? 1 : step >= 0.01 ? 2 : 4
}

/** 기호·부호·숫자·구분자 말고 다른 글자(만·억 같은 단위)가 붙었는가. */
function isAbbreviated(label: string, unit: Market): boolean {
  const body = label.replace(marketSymbol(unit), '')
  return /[^\d.,\-\s]/.test(body)
}

/** 통화 축의 표기. `'short'` = formatAxisPrice (원화 100만 이상 '만', 달러 정수),
 *  `'full'` = formatPrice (축약 없이 — 원화 정수, 달러 소수 둘째 자리). */
export type AxisStyle = 'short' | 'full'

/** 축 하나가 혼자일 때 고르는 표기와, 축약 글자(만)를 단 눈금이 있는지. 지수는 null. */
function ownStyle(values: readonly number[], unit: PriceUnit): { style: AxisStyle; abbreviates: boolean } | null {
  if (unit === 'INDEX') return null
  const short = values.map(v => formatAxisPrice(v, unit))
  const abbreviated = short.filter(l => l && isAbbreviated(l, unit)).length
  const mixed = abbreviated > 0 && abbreviated < short.filter(Boolean).length
  const collide = new Set(short).size < short.length
  // 달러는 formatPrice 가 소수 둘째 자리라 간격이 0.01 보다 좁지 않으면 겹치지 않는다.
  return { style: mixed || collide ? 'full' : 'short', abbreviates: abbreviated > 0 }
}

/**
 * 축 눈금 **한 벌**을 같은 규칙으로 적는다.
 *
 * 기본은 formatAxisPrice (원화 100만 이상은 '만'). 그런데 그 판정은 값마다라,
 * 한 축이 100만을 걸치면 `₩120만` 아래에 `₩800,000` 이 온다. 그러면 축 전체를
 * 축약 없이(formatPrice) 적는다. 축약해서 이웃 눈금이 같은 글자가 되는 경우
 * (`$11.5`·`$12`·`$12.5` → `$12` 두 번)도 축약 없이 적는다.
 * 지수는 기호 없이, 눈금 간격에 맞는 소수 자리로.
 *
 * `style` 을 주면 그 표기로 적는다 — 한 차트의 여러 축을 맞출 때 `sharedAxisStyles`
 * 의 결과를 넘긴다. 지수 축에는 영향이 없다.
 */
export function formatAxisTicks(values: readonly number[], unit: PriceUnit, style?: AxisStyle): string[] {
  if (unit === 'INDEX') {
    const digits = stepDigits(values)
    return values.map(v => (Number.isFinite(v) ? plain(v, digits) : ''))
  }
  const use = style ?? ownStyle(values, unit)?.style ?? 'short'
  return use === 'short'
    ? values.map(v => formatAxisPrice(v, unit))
    : values.map(v => (Number.isFinite(v) ? formatPrice(v, unit) : ''))
}

/**
 * 한 차트 안의 가격축들이 쓸 표기 — 축마다 하나씩, 같은 순서로 (지수 축은 `undefined`).
 *
 * **같은 통화의 축끼리는 같은 표기**다. 페어 차트 한 장에 왼쪽 축(삼성전자)은
 * `₩100,000`, 오른쪽 축(SK하이닉스)은 `₩100만` 으로 적혀 같은 원화가 두 가지로 읽혔다 —
 * 축마다 따로 판정하면(`formatAxisTicks`) 각 축은 맞아도 차트로는 틀린다.
 * 같은 통화 축 가운데 하나라도 축약 없이 적어야 하거나(`'full'`), 축약 글자를 다는
 * 축과 안 다는 축이 섞이면 그 통화의 축은 전부 `'full'`. 그 밖에는 `'short'`.
 * 통화가 다른 축(달러·원)은 서로 묶지 않는다 — 기호가 이미 다르다.
 */
export function sharedAxisStyles(
  axes: readonly { values: readonly number[]; unit: PriceUnit }[],
): (AxisStyle | undefined)[] {
  const own = axes.map(a => ownStyle(a.values, a.unit))
  const byUnit = new Map<PriceUnit, AxisStyle>()
  for (const unit of new Set(axes.map(a => a.unit))) {
    const mine = own.filter((o, i) => o && axes[i].unit === unit) as { style: AxisStyle; abbreviates: boolean }[]
    if (!mine.length) continue
    const anyFull = mine.some(o => o.style === 'full')
    const abbrevMixed = new Set(mine.map(o => o.abbreviates)).size > 1
    byUnit.set(unit, anyFull || abbrevMixed ? 'full' : 'short')
  }
  return axes.map(a => byUnit.get(a.unit))
}

/** 축 눈금 하나 (recharts tickFormatter 처럼 한 값씩 부르는 자리). 축 전체를 보고
 *  정해야 하므로 `values` 는 그 축의 눈금 목록이다 (`roundTicks` 의 결과).
 *  `style` 은 `formatAxisTicks` 와 같다 (여러 축을 맞출 때 `sharedAxisStyles`). */
export function axisTickFormatter(values: readonly number[], unit: PriceUnit, style?: AxisStyle): (v: number) => string {
  const use = style ?? (unit === 'INDEX' ? undefined : ownStyle(values, unit)?.style)
  const labels = formatAxisTicks(values, unit, use)
  const byValue = new Map(values.map((v, i) => [v, labels[i]]))
  return (v: number) => byValue.get(v) ?? formatAxisTicks([v], unit, use)[0]
}

/** 휴대폰 축에서 원화를 '만' 으로 줄이기 시작하는 값. */
const KR_MAN_FROM = 100_000

/**
 * 휴대폰 가격축 눈금 (2026-12 운영자 요청). lightweight-charts 는 가장 긴 글자에 맞춰 축 폭을
 * 잡아, 360px 화면에서 SK하이닉스 축(`₩3,250,000`)이 차트 폭의 25%(86px)를 먹었다.
 *
 * 원화 축에 10만 이상 값이 있으면 **한 벌 전체**를 '만' 으로 적는다 (`₩75만 … ₩325만`) —
 * 한 축에 만과 원 단위가 섞이지 않는다 (Q-15 와 같은 규칙). 줄여서 이웃 눈금이 같은 글자가 되면
 * 소수 자리를 늘린다(최대 둘째 자리). 그래도 겹치면 formatAxisTicks 로 돌아간다.
 * 그 밖(10만 미만 원화·달러·지수)은 formatAxisTicks 그대로.
 */
export function formatCompactTicks(values: readonly number[], unit: PriceUnit): string[] {
  if (unit === 'KR' && values.some(v => Number.isFinite(v) && Math.abs(v) >= KR_MAN_FROM)) {
    for (const digits of [0, 1, 2]) {
      const labels = values.map(v => (Number.isFinite(v) ? formatManwon(v, digits, true) : ''))
      if (new Set(labels).size === labels.length) return labels
    }
  }
  return formatAxisTicks(values, unit)
}

/** 휴대폰 가격축의 값 하나 (현재가 표지·십자선·TP/SL). 원화 10만 이상은 만 단위 — 100만 미만은
 *  소수 한 자리까지(`₩60.3만`), 100만 이상은 정수(`₩124만`, 유효 숫자 셋 이상). 그 밖은 formatUnitPrice.
 *  축 폭은 이 글자로도 정해진다(라이브러리가 십자선 자리를 이 함수로 재 둔다) — 정확한 값은 차트 위
 *  읽기 칸(범례)이 따로 보여 준다. */
export function formatCompactPrice(v: number | null | undefined, unit: PriceUnit): string {
  if (v == null || !Number.isFinite(v)) return '—'
  if (unit === 'KR' && Math.abs(v) >= KR_MAN_FROM) return formatManwon(v, Math.abs(v) >= 1_000_000 ? 0 : 1, false)
  return formatUnitPrice(v, unit)
}

/**
 * 값 목록의 최소·최대에 여유를 둔 축 범위. 값이 없으면 undefined.
 *
 * recharts 의 기본 도메인은 `[0, 'auto']` 라 가격축이 0 에서 시작해 선이 위쪽
 * 띠에 눌렸다 (페어 차트 — Q-15). 'auto' 는 눈금을 둥글리느라 범위를 넓혀 코스피
 * 1년 선이 2,000~10,000 축 가운데 눌렸다 (국면 차트 — B-6). 그래서 데이터 범위에
 * 여유(`pad` 비율)만 둔다. 값이 전부 0 이상(가격)이면 아래 끝도 0 밑으로 내리지
 * 않는다. 평평한 시리즈(최소=최대)는 높이 0 이 되지 않게 값의 `pad`(0 이면 1)를 준다.
 */
export function priceDomain(values: readonly (number | null | undefined)[], pad = 0.03): [number, number] | undefined {
  let lo = Infinity, hi = -Infinity
  for (const v of values) {
    if (v == null || !Number.isFinite(v)) continue
    if (v < lo) lo = v
    if (v > hi) hi = v
  }
  if (lo === Infinity) return undefined
  const padLo = Math.abs(lo) * pad || 1
  const padHi = Math.abs(hi) * pad || 1
  const bottom = lo - padLo
  return [lo >= 0 ? Math.max(0, bottom) : bottom, hi + padHi]
}

/**
 * 고정 도메인 안의 둥근 눈금. recharts 는 도메인을 주면 최소값에서 같은 간격으로
 * 찍다가 마지막에 최대값을 붙여 끝 칸만 간격이 다르다 (3,783 · 4,183 · 4,583 · 5,281).
 * 1·2·2.5·5 ×10ⁿ 간격 가운데 도메인 안에 `maxTicks` 개 이하로 들어가는 가장 촘촘한
 * 것을 쓴다 — 4,000 · 4,250 … 처럼 둥근 값이 된다.
 */
export function roundTicks([lo, hi]: [number, number], maxTicks = 6): number[] {
  const span = hi - lo
  if (!(span > 0)) return [lo]
  const base = 10 ** Math.floor(Math.log10(span / maxTicks))
  for (const mult of [1, 2, 2.5, 5, 10, 20, 25, 50, 100]) {
    const step = mult * base
    const first = Math.ceil(lo / step) * step
    const n = Math.floor((hi - first) / step) + 1
    if (n <= maxTicks) {
      return Array.from({ length: Math.max(n, 0) }, (_, i) => Number((first + i * step).toPrecision(12)))
    }
  }
  return [lo, hi]
}

/** 행 목록에서 숫자 칸들의 최소·최대. 값이 하나도 없으면 null. */
export function seriesExtent<T>(rows: readonly T[], keys: readonly (keyof T)[]): { min: number; max: number } | null {
  let min = Infinity, max = -Infinity
  for (const r of rows) {
    for (const k of keys) {
      const v = r[k] as unknown
      if (typeof v !== 'number' || !Number.isFinite(v)) continue
      if (v < min) min = v
      if (v > max) max = v
    }
  }
  return min === Infinity ? null : { min, max }
}

/**
 * lightweight-charts 가격축의 아래 여백(높이 비율) — 0 밑의 눈금이 생기지 않는 만큼만.
 *
 * 자동 맞춤은 데이터를 `1 - top - bottom` 높이에 펴고 아래에 `bottom` 만큼 빈칸을
 * 둔다. 그 빈칸의 가격 폭은 범위(최대−최소)에 비례해서, $11.98 → $207 처럼 범위가
 * 최소값보다 훨씬 크면 축 바닥이 `-$20` 이 된다 (PLTR 매매신호 차트, Q-15).
 *
 * 바닥 = 최소 − bottom·(최대−최소)/(1−top−bottom) ≥ 0 을 풀면
 *   bottom ≤ 최소·(1−top)/최대.
 * 전체 기간의 최소·최대로 재면 확대해서 보이는 어느 구간에서도 성립한다 (구간의
 * 최소/최대 비율은 전체보다 작아지지 않는다). 음수 값이 실제로 있으면(지표 등)
 * 그대로 `wanted` 를 준다 — 그건 그려야 할 값이다.
 */
export function positiveBottomMargin(min: number, max: number, top: number, wanted: number): number {
  if (!(Number.isFinite(min) && Number.isFinite(max)) || min < 0 || max <= 0 || max <= min) return wanted
  return Math.max(0, Math.min(wanted, (min * (1 - top)) / max))
}
