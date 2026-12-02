/**
 * lib/optimizerRisk.ts
 * ────────────────────
 * 최적화 화면의 '리스크 지표 비교' 표 — 지표마다 **어느 잣대로 계산했는지**를 정한다.
 *
 * 예전 표는 한 칸 안에서 잣대가 섞였다. 샤프 줄은 카드의 `sharpe_ratio`(BL 사후 또는
 * 과거 평균 **기대수익** ÷ Ledoit-Wolf 변동성 — 사전 추정)였고, 바로 아래 소르티노·칼마는
 * 그 비중을 분석 기간 내내 들고 있었을 때의 **실현** 수익이었다. 같은 표의 샤프와
 * 소르티노를 나란히 읽으면 분자가 다른 수익률이라 비교가 성립하지 않았다.
 *
 * 이제 표의 위 묶음은 전부 실현(표본 내) 값이고 — 수익·변동성·샤프·소르티노·칼마·MDD·
 * 베타·일간 CVaR 가 같은 일별 수익 구간(`realized_window`)에서 나온다 — 기대 샤프는
 * 아래 묶음에 '기대' 로 따로 둔다. 값이 없으면 null → 화면은 '—' (CLAUDE §2.3).
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node --test 가 진짜 소스를 부른다).
 */

export type RiskGroup = 'realized' | 'expected'

export type RiskKey =
  | 'realized_return' | 'realized_volatility' | 'realized_sharpe_ratio'
  | 'sortino_ratio' | 'calmar_ratio' | 'max_drawdown' | 'beta' | 'cvar_95'
  | 'sharpe_ratio'

export interface RiskRow {
  key: RiskKey
  /** 지표 이름 — 용어 설명(GLOSSARY) 의 키이기도 하다. */
  term: string
  /** 이름 아래 작게 적는 기준 — 실현(지난 성과)인지 기대(예상치)인지와 단위만. 계산식은 적지 않는다. */
  basis: string
  group: RiskGroup
  good: 'high' | 'low'
  fmt: (v: number) => string
  /** 막대 길이 0..1 */
  norm: (v: number) => number
}

const clamp01 = (v: number) => Math.max(0, Math.min(1, v))
const pct1 = (v: number) => `${(v * 100).toFixed(1)}%`

export const RISK_ROWS: RiskRow[] = [
  { key: 'realized_return', term: '실현 수익률', basis: '실현 · 1년 기준', group: 'realized', good: 'high',
    fmt: pct1, norm: v => clamp01((v + 0.2) / 0.6) },
  { key: 'realized_volatility', term: '실현 변동성', basis: '실현 · 1년 기준', group: 'realized', good: 'low',
    fmt: pct1, norm: v => clamp01(v / 0.6) },
  { key: 'realized_sharpe_ratio', term: '실현 샤프', basis: '실현 · 1년 기준', group: 'realized', good: 'high',
    fmt: v => v.toFixed(2), norm: v => clamp01(v / 3) },
  { key: 'sortino_ratio', term: '소르티노', basis: '실현 · 1년 기준', group: 'realized', good: 'high',
    fmt: v => v.toFixed(2), norm: v => clamp01(v / 3) },
  { key: 'calmar_ratio', term: '칼마비율', basis: '실현 · 1년 기준', group: 'realized', good: 'high',
    fmt: v => v.toFixed(2), norm: v => clamp01(v / 2) },
  { key: 'max_drawdown', term: '최대낙폭', basis: '실현 · 분석 기간 중', group: 'realized', good: 'low',
    fmt: pct1, norm: v => clamp01(Math.abs(v) / 0.5) },
  { key: 'beta', term: '베타', basis: '실현', group: 'realized', good: 'low',
    fmt: v => v.toFixed(2), norm: v => clamp01(Math.abs(v) / 2) },
  // 1일 기준 값이다 (서버 `cvar_95`). 일간 꼬리 손실은 보통 −2%~−7% 라 소수 둘째 자리까지
  // 보이고, 막대는 하루 −8% 를 끝으로 잡는다.
  { key: 'cvar_95', term: '일간 CVaR 95%', basis: '실현 · 하루 기준', group: 'realized', good: 'low',
    fmt: v => `${(v * 100).toFixed(2)}%`, norm: v => clamp01(Math.abs(v) / 0.08) },
  { key: 'sharpe_ratio', term: '기대 샤프', basis: '기대 · 예상치', group: 'expected', good: 'high',
    fmt: v => v.toFixed(2), norm: v => clamp01(v / 3) },
]

/** 칸의 값. 숫자가 아니거나 유한하지 않으면 null — '—' 를 그린다 (0 으로 메우지 않는다). */
export function riskValue(mode: object | null | undefined, key: RiskKey): number | null {
  if (!mode) return null
  const raw = (mode as Record<string, unknown>)[key]
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null
}

export interface RealizedWindow {
  start: string | null
  end: string | null
  days: number
}

/** 실현 지표의 구간 문구. 모르면(옛 세션 결과) null — 기간을 단정하지 않는다. */
export function realizedWindowLabel(w: RealizedWindow | null | undefined): string | null {
  if (!w || typeof w.days !== 'number' || w.days <= 0) return null
  const days = `${w.days.toLocaleString('ko-KR')}거래일`
  return w.start && w.end ? `${w.start} ~ ${w.end} · ${days}` : days
}
