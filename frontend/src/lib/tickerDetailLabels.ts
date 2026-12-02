/**
 * lib/tickerDetailLabels.ts
 * ─────────────────────────
 * 종목 상세 창의 라벨 규칙 — 값이 **무엇인지** 를 글자로 정하는 자리.
 *
 * React·경로 별칭을 import 하지 않는다 — node 가 그대로 읽어 단위 검사한다
 * (e2e/unit/tickerDetailLabels.test.mjs).
 */

/**
 * 패닉 점수 구성 요소의 이름. **전부 0–100 점수**이고 높을수록 공포가 적다
 * (backend `quant_metrics.compute_panic_score`).
 *
 * 예전 라벨은 `RSI 68` `낙폭 87` `고점대비 85` `거래량 100` 이라 원래 지표로
 * 읽혔다 — 52주 고점 대비 −49% 인 삼성전자가 `고점대비 0`, 같은 창의 RSI(14) 는
 * 53.4 인데 패널은 `RSI 68` (ISSUES Q-11). 이름에 '점수' 를 붙이고, 무엇을 잰
 * 점수인지는 툴팁에 적는다. 툴팁은 무엇을 보는 점수이고 어느 쪽이 낮은지만 말한다 —
 * 구간·창 길이(−30%, 5일÷60일 등) 같은 계산 기준은 적지 않는다 (운영자 요청 2026-12-02).
 *
 * 키 이름이 바뀌어도(백엔드가 RSI 를 Wilder 식으로 바꾸며 `rsi14` 등) 같은 이름을
 * 쓰도록 별칭을 둔다. 모르는 키는 숨기지 않고 키 그대로 보여 준다 — 값을 조용히
 * 버리면 점수의 근거가 사라진다.
 */
const PANIC_PARTS: { keys: string[]; label: string; what: string }[] = [
  { keys: ['rsi', 'rsi14'], label: 'RSI 점수',
    what: 'RSI — 짧은 기간에 많이 빠져 과매도일수록 낮습니다' },
  { keys: ['drawdown'], label: '낙폭 점수',
    what: '고점에서 얼마나 떨어졌는지 — 많이 빠졌을수록 낮습니다' },
  { keys: ['vs_52w_high', 'high_52w'], label: '52주 고점 점수',
    what: '52주 최고가에서 얼마나 멀어졌는지 — 멀수록 낮습니다' },
  { keys: ['volume', 'volume_spike'], label: '거래량 점수',
    what: '거래량이 평소보다 늘었는지 — 급증할수록 낮습니다' },
  { keys: ['volatility'], label: '변동성 점수',
    what: '최근 가격 흔들림이 평소보다 큰지 — 커질수록 낮습니다' },
]

export const PANIC_SCALE_NOTE = '항목별 0–100 점수 · 높을수록 공포가 적음'

export interface PanicRow { key: string; label: string; value: number; title: string }

/** 패닉 구성 요소 → 화면 줄. 값이 없는(null·비숫자) 항목은 뺀다 — 0 으로 그리지 않는다. */
export function panicRows(components: Record<string, unknown> | null | undefined): PanicRow[] {
  if (!components) return []
  const rows: PanicRow[] = []
  const seen = new Set<string>()
  for (const part of PANIC_PARTS) {
    const key = part.keys.find(k => typeof components[k] === 'number' && Number.isFinite(components[k] as number))
    part.keys.forEach(k => seen.add(k))
    if (key == null) continue
    rows.push({ key, label: part.label, value: components[key] as number,
                title: `${part.what}. ${PANIC_SCALE_NOTE}.` })
  }
  for (const [k, v] of Object.entries(components)) {
    if (seen.has(k) || typeof v !== 'number' || !Number.isFinite(v)) continue
    rows.push({ key: k, label: `${k} 점수`, value: v, title: PANIC_SCALE_NOTE })
  }
  return rows
}

/**
 * 52주 고저 줄의 이름. 서버는 체결가 일봉의 고가·저가로 잰다 (캔들과 같은 값). 그 봉을 못 받아
 * 배당 반영 **종가**로 잰 응답(`s52w_basis: 'adjusted_close'`)이면 이름에 그 사실을 붙인다 —
 * 같은 창의 캔들 최고가와 다른 숫자가 설명 없이 나가지 않게 (삼성전자 355,930 vs 캔들 362,500).
 */
export function s52wLabels(basis: string | null | undefined): { high: string; low: string; title: string | null } {
  if (basis === 'adjusted_close') {
    return { high: '52W 고가(종가)', low: '52W 저가(종가)',
             title: '체결가 고가·저가를 받지 못해 배당 반영 종가로 잰 값입니다. 차트 캔들의 고가·저가와 다를 수 있습니다.' }
  }
  return { high: '52W 고가', low: '52W 저가', title: null }
}

/**
 * 차트 OHLC 가 수정주가인가 → 차트에 붙일 표지 (ISSUES D-2).
 *
 * 배당 반영 수정주가는 체결된 적 없는 값이다 (삼성전자 ₩286,041 — 호가 단위가
 * 아니다). 서버가 `ohlc_adjusted: true` 라고 **말할 때만** 표지를 붙인다. 필드가
 * 없으면(옛 응답) 붙이지 않는다 — 모르는 것을 단정하지 않는다.
 */
export function ohlcAdjustedBadge(adjusted: boolean | null | undefined): { text: string; title: string } | null {
  return adjusted === true
    ? { text: '수정주가',
        title: '배당·분할을 반영해 과거 가격을 고친 값입니다. 실제 체결가(호가 단위)와 다를 수 있습니다.' }
    : null
}

/**
 * VaR 경고 문구 — 화면 시장의 말로 (QA 2026-11-30: 한국 화면에 'Warning: 95% VaR = …% daily').
 * 값이 없으면 null (문구를 그리지 않는다 — 0% 로 적지 않는다).
 */
export function varWarning(var95: number | null | undefined, market: 'US' | 'KR'): string | null {
  if (var95 == null || !Number.isFinite(var95)) return null
  return market === 'KR'
    ? `주의: 95% VaR = 하루 ${var95.toFixed(2)}%`
    : `Warning: 95% VaR = ${var95.toFixed(2)}% daily`
}

/**
 * 종목 상세의 베타 두 줄 — **같은 종목의 베타를 다른 자료로 잰 두 값**이다.
 *
 *   리스크 지표의 베타   데이터 제공처(야후·FMP)가 공시하는 값 (대개 5년 월간 수익률 기준)
 *   '내 포트폴리오 내 위치' 의 베타   이 서버가 최근 1년 일간 종가로 직접 잰 값
 *                                      (quant_metrics.compute_optimizer_context, 기준 지수 대비)
 *
 * 예전 라벨은 'Beta' 와 'Beta 익스포저' 라, 0.63x 가 포트폴리오 가중 노출처럼 읽혔고 1.09 와
 * 왜 다른지 설명이 없었다 (QA 2026-11-30). 계산은 그대로 두고 이름과 툴팁으로 기준을 밝힌다.
 */
export function betaLabels(benchmark: string | null | undefined): {
  quoted: { label: string; title: string }
  own: { label: string; title: string }
} {
  const vs = benchmark ? `${benchmark} 대비` : '기준 지수 대비'
  return {
    quoted: {
      label: '베타 (공시)',
      title: '시장 지수가 움직일 때 이 종목이 얼마나 따라 움직이는지를 데이터 제공처가 공시한 값입니다. ' +
             "더 긴 기간으로 잰 값이라 '내 포트폴리오 내 위치' 의 1년 베타와 다를 수 있습니다.",
    },
    own: {
      label: '베타 (1년 일간)',
      title: `최근 1년 동안 이 종목이 ${vs} 얼마나 크게 움직였는지입니다. 1보다 크면 지수보다 크게 출렁입니다. ` +
             '포트폴리오 전체의 베타나 비중을 곱한 값이 아니라 이 종목 하나의 값입니다.',
    },
  }
}

/**
 * 종목 상세 창의 글자 크기(px) — 휴대폰과 넓은 화면을 한곳에서 정한다.
 *
 * 이 창은 인라인 style 이라 CSS 미디어 쿼리가 닿지 않는다. 휴대폰에서 본문이 9–11px 이라
 * 읽히지 않았다(모바일 점검 td-2). 휴대폰은 **본문 12px 이상**, 넓은 화면은 예전 값 그대로다.
 *
 *   row      키/값 줄 (종목 정보·성과·리스크·내 포트폴리오 내 위치)
 *   heading  칸 제목
 *   note     기준일·국면·경고 같은 보조 문장
 *   fine     팩터 이름·패닉 구성 칩·고지 — 넓은 화면에서 가장 작던 글자
 *   varTick  VaR 히스토그램 축 눈금 (본문이 아니라 축이라 12px 아래를 허용한다)
 */
export interface DetailTypeScale { row: number; heading: number; note: number; fine: number; varTick: number }

export function detailTypeScale(mobile: boolean): DetailTypeScale {
  return mobile
    ? { row: 13, heading: 13, note: 12, fine: 12, varTick: 11 }
    : { row: 11, heading: 10, note: 10, fine: 9, varTick: 8 }
}

/**
 * 휴대폰 차트 높이 — 창을 열었을 때 차트 아래로 종목 정보가 조금 보이게 화면 높이의 55% 로
 * 잡되, 너무 작은 화면에서도 캔들이 읽히게 아래 한계를, 큰 휴대폰에서 차트가 화면을 다
 * 덮지 않게 위 한계를 둔다 (td-1: 460px 고정이라 정보 칸이 첫 화면에 하나도 안 보였다).
 * TradingView 위젯은 자체 도구 막대·기간 막대·저작권 줄을 차트 안에 가지므로 조금 더 준다.
 */
export function mobileChartHeight(widget: boolean): string {
  return widget ? 'clamp(340px, 55dvh, 460px)' : 'clamp(320px, 55dvh, 440px)'
}
