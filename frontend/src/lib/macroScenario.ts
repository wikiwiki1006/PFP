/**
 * lib/macroScenario.ts
 * ────────────────────
 * 매크로 시나리오·AI 리서치 화면의 **시장별 내용** — 프리셋 이벤트, 매크로 링크,
 * 분석 대상 종목 입력 해석.
 *
 * 2026-11-22 첫 사용자 점검(ISSUES Q-26 · Q-15): 한국 화면이 미국 전용 내용을
 * 그대로 보였다 — 프리셋에 "Fed 긴축 충격" "부채 한도 위기", 렌즈 '매크로 링크' 에
 * Fed·FRED·BLS·FedWatch, 종목 입력 예시는 코드 `005930.KS`. 두 시장은 완전히
 * 분리한다 (CLAUDE.md §2.1).
 *
 * React·`@/` 별칭을 import 하지 않는다 (e2e/unit/macroScenario.test.mjs 가 진짜 소스를 부른다).
 */
import { tickerByExactName } from './suggestions'

// ── 프리셋 이벤트 ─────────────────────────────────────────────────────────────

export interface ScenarioPreset {
  label: string
  event: string
  /** 한 줄 설명 — 매주 만든 프리셋에만 있다 (기본 8개에는 없다). */
  description?: string
  /** 근거가 된 실제 사건 (날짜 포함) — 매주 만든 프리셋에만. */
  basis?: string
}

/** 미국 시장 프리셋 — 예전 목록 그대로. */
export const US_PRESETS: readonly ScenarioPreset[] = [
  { label: 'Fed 긴축 충격',   event: '인플레이션이 잡히지 않아 중앙은행이 기준금리를 큰 폭으로 올리고 추가 인상까지 시사했습니다. 시장 금리가 전반적으로 뛰면서 차입 비용이 오르고, 대출과 주택 시장이 함께 식고 있습니다.' },
  { label: '대만 해협 봉쇄',   event: '대만 해협의 해상 통행이 막혀 아시아 물류가 광범위하게 지연되고 있습니다. 첨단 반도체 조달이 어려워지면서 이를 쓰는 산업 전반으로 생산 차질이 번지고 있습니다.' },
  { label: '은행 위기',       event: '부동산 대출 손실이 불거지며 일부 은행이 잇달아 무너지고 예금 이탈이 번지고 있습니다. 금융권이 대출을 조이면서 기업과 가계가 돈을 구하기 어려워졌습니다.' },
  { label: 'OPEC+ 감산',     event: '주요 산유국이 원유 생산을 크게 줄이면서 유가가 지속적으로 오르고 있습니다. 에너지 비용 상승이 물가 전반으로 번져, 성장은 둔한데 물가만 오르는 국면이 우려됩니다.' },
  { label: '무역 전쟁',       event: '주요국이 서로 높은 관세와 수출 제한을 주고받으며 갈등이 확산되고 있습니다. 국가 간 교역이 위축되고 기업들이 공급망을 급하게 재편하면서 비용이 늘고 있습니다.' },
  { label: 'AI 버블 붕괴',    event: 'AI 주요 기업들의 매출 증가세가 꺾이고 감소가 이어지면서 투자 축소가 잇따르고 있습니다. AI 관련 종목과 반도체·데이터센터 등 연관 섹터 주가가 전반적으로 하락하고 있습니다.' },
  { label: '부채 한도 위기', event: '정부 부채 한도 협상이 교착되면서 국채 상환 능력에 의문이 제기되고 있습니다. 국가 신용에 대한 불안으로 달러 자산에서 자금이 빠지고 안전자산 선호가 강해지고 있습니다.' },
  { label: '연착륙',         event: '물가가 목표 수준으로 안정되고 고용도 크게 나빠지지 않은 채 중앙은행이 금리 인하로 돌아섰습니다. 경기 침체 없이 성장세가 유지되면서 위험자산에 대한 투자 심리가 개선되고 있습니다.' },
]

/**
 * 한국 시장 프리셋. 가정한 사건을 서술할 뿐 지금 일어난 일이라고 쓰지 않는다 —
 * 미국 목록과 같은 어조다. 수치(금리 폭·환율 수준)는 넣지 않는다: 프리셋이
 * 오래 남으면 그 숫자가 현재와 어긋난 '사실' 로 읽힌다.
 */
export const KR_PRESETS: readonly ScenarioPreset[] = [
  { label: '한국은행 금리 인상', event: '가계부채 증가와 원화 약세로 물가 압력이 커지자 한국은행이 기준금리를 예상보다 큰 폭으로 올렸습니다. 대출 금리가 뛰면서 가계의 이자 부담이 늘고 부동산과 내수 소비가 함께 위축되고 있습니다.' },
  { label: '한국은행 금리 인하', event: '수출과 내수가 함께 부진해지자 한국은행이 기준금리를 연속으로 내리고 추가 인하를 시사했습니다. 시장 금리가 떨어지면서 대출 부담이 줄고 있지만 원화 약세와 자본 유출에 대한 우려도 커지고 있습니다.' },
  { label: '원화 급락',         event: '미국과의 금리 차가 벌어지고 외국인 투자자금이 빠져나가면서 원/달러 환율이 급등하고 있습니다. 수입 물가가 오르고 외화 부채가 많은 기업의 부담이 커지는 반면 수출 기업의 원화 환산 이익은 늘고 있습니다.' },
  { label: '반도체 수출 급감',   event: '글로벌 IT 수요가 꺾이고 메모리 가격이 급락하면서 한국의 반도체 수출이 크게 줄고 있습니다. 반도체 기업의 실적 전망이 낮아지고 소재·장비 협력사와 경상수지까지 영향이 번지고 있습니다.' },
  { label: '중국 경기 둔화',     event: '중국의 부동산 침체와 소비 부진이 길어지면서 성장률이 크게 낮아지고 있습니다. 최대 교역국인 중국으로의 수출이 줄고 화학·철강·화장품 등 중국 매출 비중이 큰 업종의 실적이 흔들리고 있습니다.' },
  { label: '부동산 PF 위기',     event: '분양 경기가 얼어붙으면서 부동산 프로젝트파이낸싱(PF) 대출의 부실이 커지고 일부 건설사가 유동성 위기에 몰렸습니다. 증권사·저축은행·캐피탈사의 손실 우려가 번지면서 단기자금 시장이 경색되고 있습니다.' },
  { label: '미국 관세 인상',     event: '미국이 한국산 자동차·반도체·철강 등에 높은 관세를 매기기로 하면서 대미 수출이 줄어들 것이라는 우려가 커지고 있습니다. 수출 기업들이 현지 생산을 늘리느라 투자 부담이 커지고 국내 생산과 고용이 위축되고 있습니다.' },
  { label: '외국인 자금 유입',   event: '기업 밸류업 정책으로 주주환원이 늘고 한국 증시의 선진국 지수 편입 기대가 커지면서 외국인 투자자금이 대규모로 들어오고 있습니다. 원화가 강세를 보이고 저평가됐던 금융·지주사 등으로 매수세가 번지고 있습니다.' },
]

export function scenarioPresets(market: string): readonly ScenarioPreset[] {
  return market === 'KR' ? KR_PRESETS : US_PRESETS
}

/** GET /api/macro/presets 응답 (backend/services/scenario_presets.current_presets). */
export interface WeeklyPresetsResponse {
  market: string
  source: 'generated' | 'default'
  presets: Array<{ title: string; description: string; prompt: string; basis: string; as_of: string }> | null
  week_of: string | null
  week_label: string | null
  generated_at: string | null
  /** 이번 주에 만든 세트인가 — false 면 이번 주 생성이 실패해 지난 세트를 보이는 중. */
  current: boolean
}

export interface ResolvedPresets {
  presets: readonly ScenarioPreset[]
  /** 'generated' = 매주 만든 세트 · 'default' = 위 기본 8개 (서버가 기본이라고 했거나 아직/못 받았다) */
  source: 'generated' | 'default'
  /** 프리셋 칸 머리글 — '12월 1주차 주요 예상 시나리오'. 기본 8개면 null (화면은 '주요 예상 시나리오'). */
  weekNote: string | null
}

/**
 * 서버 응답 → 화면 프리셋. 기본 8개는 **여기 한 벌**뿐이다 — 서버는 `source: 'default'` 로
 * 알리기만 하고 사본을 두지 않는다. 응답이 시장과 다르면(늦게 온 이전 시장 응답) 쓰지 않는다 (§2.1).
 */
export function resolvePresets(
  resp: WeeklyPresetsResponse | null | undefined,
  market: string,
): ResolvedPresets {
  const fallback: ResolvedPresets = { presets: scenarioPresets(market), source: 'default', weekNote: null }
  if (!resp || resp.market !== market || resp.source !== 'generated' || !Array.isArray(resp.presets)
      || resp.presets.length === 0) {
    return fallback
  }
  const presets = resp.presets
    .filter(p => p && typeof p.title === 'string' && typeof p.prompt === 'string' && p.title.trim() && p.prompt.trim())
    .map(p => ({ label: p.title, event: p.prompt, description: p.description || undefined, basis: p.basis || undefined }))
  if (presets.length === 0) return fallback
  const weekNote = resp.week_label
    ? `${resp.week_label} 주요 예상 시나리오${resp.current ? '' : ' · 이번 주 갱신 전'}`
    : null
  return { presets, source: 'generated', weekNote }
}

// ── AI PICK (미리 만든 리포트) ────────────────────────────────────────────────
//
// 매주 만든 프리셋 8개마다 서버가 '전체' · '심층 분석' 리포트를 미리 만들어 둔다
// (backend/services/scenario_picks.py). 화면은 GET /api/macro/picks 로 준비 상태를 읽고,
// 준비된 것만 GET /api/macro/picks/{번호}/report 로 바로 연다. 준비 안 된 것은 '준비 중' —
// 결과를 지어 보이지 않는다.

export type PickMode = 'full' | 'deep'
export type PickStatus = 'ready' | 'pending' | 'failed'

export const PICK_MODES: ReadonlyArray<{ key: PickMode; label: string }> = [
  { key: 'full', label: '전체' },
  { key: 'deep', label: '심층 분석' },
]

/** GET /api/macro/picks 응답 — 프리셋 응답에 세트 id 와 준비 상태를 더한 것. */
export interface PicksResponse extends WeeklyPresetsResponse {
  set_id: string | null
  /** 프리셋 순서대로 모드별 상태. 기본 프리셋(미리 만든 리포트 없음)이거나 상태를 못 읽었으면 null. */
  reports: Array<Partial<Record<PickMode, PickStatus>>> | null
  /** 준비 상태를 확인하지 못했다 (서버 DB). '준비 중' 과 다르다. */
  status_error: boolean
  /** 분석 대상 — 시장 대표 종목. */
  tickers?: string[]
}

export interface ResolvedPicks extends ResolvedPresets {
  setId: string | null
  /** 모드별 상태. null = 미리 만든 리포트가 없는 세트(기본 프리셋) 또는 상태를 못 읽음. */
  statuses: Array<Record<PickMode, PickStatus>> | null
  statusError: boolean
  tickers: string[]
}

/**
 * 서버 응답 → AI PICK 화면. 프리셋 고르기는 `resolvePresets` 와 같다.
 * 상태는 만든 세트일 때만 — 기본 8개에는 미리 만든 리포트가 없다. 모르는 값은 '준비 중' 으로
 * 읽지 않고 버린다(응답 전체가 이상하면 statuses=null).
 */
export function resolvePicks(resp: PicksResponse | null | undefined, market: string): ResolvedPicks {
  const base = resolvePresets(resp, market)
  const none: ResolvedPicks = {
    ...base, setId: null, statuses: null,
    statusError: !!(resp && resp.market === market && resp.status_error), tickers: [],
  }
  if (!resp || base.source !== 'generated' || !resp.set_id) return none
  const tickers = Array.isArray(resp.tickers) ? resp.tickers.filter(t => typeof t === 'string') : []
  if (!Array.isArray(resp.reports) || resp.reports.length !== base.presets.length) {
    return { ...none, setId: resp.set_id, tickers }
  }
  const ok = (v: unknown): v is PickStatus => v === 'ready' || v === 'pending' || v === 'failed'
  const statuses: Array<Record<PickMode, PickStatus>> = []
  for (const r of resp.reports) {
    if (!r || !ok(r.full) || !ok(r.deep)) return { ...none, setId: resp.set_id, tickers }
    statuses.push({ full: r.full, deep: r.deep })
  }
  return { ...base, setId: resp.set_id, statuses, statusError: false, tickers }
}

/** 모드 칩 아래 한 줄. */
export function pickStatusLabel(s: PickStatus | null | undefined): string {
  if (s === 'ready') return '바로 보기'
  if (s === 'failed') return '이번 주는 준비하지 못했습니다'
  if (s === 'pending') return '준비 중'
  return '확인하지 못했습니다'
}

/** 8개 중 준비된 수 — 'AI PICK 리포트 12/16 준비됨' 같은 요약용. */
export function readyCount(statuses: ResolvedPicks['statuses']): { ready: number; total: number } | null {
  if (!statuses) return null
  let ready = 0
  for (const s of statuses) for (const m of PICK_MODES) if (s[m.key] === 'ready') ready++
  return { ready, total: statuses.length * PICK_MODES.length }
}

// ── 매크로 링크 ──────────────────────────────────────────────────────────────

export interface MacroLink {
  label: string
  desc: string
  href: string
}
export interface MacroLinkGroup {
  category: string
  items: readonly MacroLink[]
}

/** 미국 시장 — 예전 목록 그대로. */
export const US_MACRO_LINKS: readonly MacroLinkGroup[] = [
  { category: '중앙은행', items: [
    { label: 'Federal Reserve', desc: 'FOMC, 금리 결정, 경제 전망', href: 'https://www.federalreserve.gov' },
    { label: 'ECB', desc: '유럽중앙은행 정책 결정', href: 'https://www.ecb.europa.eu' },
    { label: 'Bank of Japan', desc: 'YCC 정책, 엔화', href: 'https://www.boj.or.jp/en' },
  ]},
  { category: '경제 데이터', items: [
    { label: 'FRED Economic Data', desc: '미국 매크로 경제 데이터베이스', href: 'https://fred.stlouisfed.org' },
    { label: 'BLS', desc: '미국 노동통계 (CPI, 고용)', href: 'https://www.bls.gov' },
    { label: 'BEA', desc: '미국 GDP, PCE 데이터', href: 'https://www.bea.gov' },
  ]},
  { category: '시장 & 리서치', items: [
    { label: 'CME FedWatch', desc: 'Fed 금리 확률 시장', href: 'https://www.cmegroup.com/trading/interest-rates/countdown-to-fomc.html' },
    { label: 'CBOE VIX', desc: '변동성 지수 현황', href: 'https://www.cboe.com/tradable_products/vix' },
    { label: 'US Treasury Yields', desc: '국채 수익률 커브', href: 'https://home.treasury.gov/resource-center/data-chart-center/interest-rates' },
  ]},
  { category: '리서치 & 분석', items: [
    { label: 'IMF World Economic Outlook', desc: '글로벌 경제 전망', href: 'https://www.imf.org/en/Publications/WEO' },
    { label: 'BIS', desc: '국제결제은행 연구', href: 'https://www.bis.org' },
    { label: 'Research Affiliates', desc: '자산배분, 요인투자 연구', href: 'https://www.researchaffiliates.com' },
  ]},
]

/**
 * 한국 시장. 주소는 2026-11-23 에 전부 열어 제목을 확인했다 (200 + 해당 기관 페이지).
 * 한국은행 두 페이지는 메뉴 번호가 바뀌면 오류 페이지가 되므로(200 으로 온다)
 * 바꿀 때 제목까지 확인한다.
 */
export const KR_MACRO_LINKS: readonly MacroLinkGroup[] = [
  { category: '중앙은행·정책', items: [
    { label: '한국은행 통화정책방향', desc: '금융통화위원회 결정회의 일정·의결문', href: 'https://www.bok.or.kr/portal/singl/crncyPolicyDrcMtg/listYear.do?mtgSe=A&menuNo=200755' },
    { label: '한국은행 기준금리 추이', desc: '기준금리 변경 이력', href: 'https://www.bok.or.kr/portal/singl/baseRate/list.do?dataSeCd=01&menuNo=200643' },
    { label: '금융위원회', desc: '금융정책·시장안정 조치 발표', href: 'https://www.fsc.go.kr' },
  ]},
  { category: '경제 데이터', items: [
    { label: '한국은행 ECOS', desc: '금리·환율·통화량·국제수지 통계', href: 'https://ecos.bok.or.kr' },
    { label: 'KOSIS 국가통계포털', desc: '소비자물가·고용·산업활동 동향', href: 'https://kosis.kr' },
    { label: '관세청 수출입무역통계', desc: '품목·국가별 수출입 (반도체 수출 등)', href: 'https://tradedata.go.kr' },
  ]},
  { category: '시장 & 채권', items: [
    { label: 'KRX 정보데이터시스템', desc: '지수·투자자별 매매동향·공매도 통계', href: 'https://data.krx.co.kr' },
    { label: '금융투자협회 채권정보센터', desc: '국고채·회사채 금리, 수익률 곡선', href: 'https://www.kofiabond.or.kr' },
    { label: '금융투자협회 종합통계', desc: '투자자예탁금·신용융자·펀드 동향', href: 'https://freesis.kofia.or.kr' },
  ]},
  { category: '리서치 & 공시', items: [
    { label: 'DART 전자공시', desc: '사업보고서·주요사항 공시', href: 'https://dart.fss.or.kr' },
    { label: 'KDI 한국개발연구원', desc: '경제전망·월간 경제동향', href: 'https://www.kdi.re.kr' },
    { label: '자본시장연구원', desc: '자본시장 정책·시장 분석 보고서', href: 'https://www.kcmi.re.kr' },
  ]},
]

export function macroLinks(market: string): readonly MacroLinkGroup[] {
  return market === 'KR' ? KR_MACRO_LINKS : US_MACRO_LINKS
}

// ── 분석 대상 종목 입력 ───────────────────────────────────────────────────────

export interface ParsedTickers {
  /** 서버로 보낼 티커 (중복 없음, 입력 순서) */
  tickers: string[]
  /** 이름 사전에서 찾지 못해 **입력한 그대로** 보내는 조각 (한국만) */
  unresolved: string[]
}

/** 한국 입력 한 조각 → 티커. 정확한 이름 · 6자리 코드 · 접미사 붙은 코드만 받는다. */
function resolveKr(token: string, names: Readonly<Record<string, string>>): string | null {
  const byName = tickerByExactName(token, names)
  if (byName) return byName
  const q = token.trim().toUpperCase()
  if (Object.prototype.hasOwnProperty.call(names, q)) return q
  if (/^\d{6}$/.test(q)) {
    return Object.keys(names).find(t => t.startsWith(`${q}.`)) ?? null
  }
  return null
}

/**
 * 분석 대상 입력칸 → 티커 목록.
 *
 * 미국: 예전 규칙 그대로 — 쉼표·공백·줄바꿈으로 나누고 대문자.
 *
 * 한국: 예시가 이름이다(`삼성전자, SK하이닉스`). 서버는 받은 문자열을 그대로 티커로
 * 쓰므로(routers/macro.py) 이름을 여기서 코드로 바꾼다. 쉼표·줄바꿈으로 먼저 나누고,
 * 조각 전체가 이름이 아니면 공백으로 한 번 더 나눈다 ("삼성전자 SK하이닉스").
 * 부분 일치로 고르지 않는다 — 목록을 보여 주지 않는 칸에서 "삼성" 을 아무 삼성
 * 계열사로 바꾸면 사용자는 무엇이 분석됐는지 모른다. 못 찾은 조각은 버리지 않고
 * 그대로 보내며 `unresolved` 로 알려 화면이 표시한다 (조용히 빠지면 왜 결과에
 * 없는지 알 수 없다).
 */
export function parseScenarioTickers(
  raw: string,
  market: string,
  names: Readonly<Record<string, string>>,
): ParsedTickers {
  const tickers: string[] = []
  const unresolved: string[] = []
  const add = (t: string) => { if (!tickers.includes(t)) tickers.push(t) }

  if (market !== 'KR') {
    for (const t of raw.split(/[,\s]+/)) {
      const u = t.trim().toUpperCase()
      if (u) add(u)
    }
    return { tickers, unresolved }
  }

  for (const part of raw.split(/[,，、\n]+/)) {
    const p = part.trim()
    if (!p) continue
    const whole = resolveKr(p, names)
    if (whole) { add(whole); continue }
    for (const tok of p.split(/\s+/)) {
      if (!tok) continue
      const t = resolveKr(tok, names)
      if (t) { add(t); continue }
      const u = tok.toUpperCase()
      add(u)
      if (!unresolved.includes(tok)) unresolved.push(tok)
    }
  }
  return { tickers, unresolved }
}

// ── 입력칸의 '지금 치는 조각' ─────────────────────────────────────────────────
//
// 분석 대상 칸은 쉼표 목록 한 줄이다 (`삼성전자, SK하이닉스`). 자동완성은 **마지막 쉼표 뒤**
// 조각만 찾고, 고르면 그 조각만 바꾼다 — 앞에 적어 둔 종목은 건드리지 않는다.

// 구분자는 `parseScenarioTickers` 와 같다 — 미국은 공백도 구분자, 한국은 아니다
// ('KODEX 200' 처럼 이름에 공백이 있다).
function isSep(ch: string, market: string): boolean {
  return market === 'KR' ? /[,，、\n]/.test(ch) : /[,\s]/.test(ch)
}

/** 마지막 구분자 뒤의 조각 (앞뒤 공백 제외). */
export function currentToken(raw: string, market: string): string {
  let cut = -1
  for (let i = raw.length - 1; i >= 0; i--) {
    if (isSep(raw[i], market)) { cut = i; break }
  }
  return raw.slice(cut + 1).trim()
}

/** 마지막 조각을 `label` 로 바꾸고 다음 입력을 위해 `, ` 를 붙인다. */
export function replaceCurrentToken(raw: string, label: string, market: string): string {
  let cut = -1
  for (let i = raw.length - 1; i >= 0; i--) {
    if (isSep(raw[i], market)) { cut = i; break }
  }
  const kept = cut < 0 ? '' : raw.slice(0, cut + 1).replace(/[\s,，、]*$/, '')
  return `${kept ? `${kept}, ` : ''}${label}, `
}

/**
 * 보유 종목 → 입력칸 글자. 한국은 이름(입력 예시와 같다), 미국은 티커. 이름을 모르면 티커.
 * `CASH` 는 종목이 아니다. 함께 돌려주는 `names` 는 그 이름을 다시 티커로 풀 때 쓴다
 * (종목명 사전에 아직 없는 이름도 정확히 되돌아가게).
 */
export function holdingsToInput(
  holdings: Readonly<Record<string, { name?: string } | undefined>>,
  market: string,
  names: Readonly<Record<string, string>>,
): { text: string; names: Record<string, string>; count: number } {
  const out: string[] = []
  const extra: Record<string, string> = {}
  for (const t of Object.keys(holdings)) {
    if (t === 'CASH') continue
    if (market === 'KR') {
      const n = (holdings[t]?.name || names[t] || '').trim()
      if (n && n !== t) { out.push(n); extra[t] = n } else out.push(t)
    } else {
      out.push(t.toUpperCase())
    }
  }
  return { text: out.join(', '), names: extra, count: out.length }
}
