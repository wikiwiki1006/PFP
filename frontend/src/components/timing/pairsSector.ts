/**
 * 페어 결과의 섹터 표시 — 순수 함수 (화면: `PairsTradingPanel.tsx`,
 * 단위 검사: `e2e/unit/pairsSector.test.mjs`).
 *
 * 서버는 같은 섹터 후보를 먼저 고르고, 모자라면 다른 섹터 후보로 채운다 (ISSUES Q-13, 운영자 결정
 * 2026-11-27 — `trading_signals.pairs_auto_detail`). 채운 것은 매치마다 `same_sector: false` 다.
 * 화면은 그 종목에 **'다른 섹터'**(섹터를 모르면 **'섹터 미확인'**)를 붙이고, 왜 섞였는지 한 줄로 말한다.
 *
 * '모름' 과 '다른 섹터' 는 다른 사실이다. 섹터 표가 덜 찬 동안(한국) 후보 대부분이 '모름' 이었는데
 * 예전 문구는 '같은 섹터에서 조건을 만족하는 종목이 없어' 라고 단정했다. 서버가 모르는 후보 수
 * (`sector_basis.unknown_available`)를 주면 그것을 말하고, 단정하지 않는다.
 *
 * 섹터 문구는 서버 표기를 `toKoSector` 로 한글로 바꾼 것이다. 같은 섹터인지는 서버의
 * `same_sector` 를 믿는다 — 표기끼리 비교하면 야후 'Consumer Cyclical' 과 GICS
 * 'Consumer Discretionary' 가 다른 섹터가 된다. 옛 응답(그 칸이 없다)만 한글 표기로 비교한다.
 */
import { toKoSector } from '../../lib/sectors'

interface MatchLike { ticker: string; sector?: string | null; same_sector?: boolean }
interface BasisLike {
  base: string | null
  same_available: number
  other_filled: number
  /** 조건을 통과했는데 섹터를 모르는 후보 수 (결과 판 v3 부터) */
  unknown_available?: number
  /** 고른 것 중 섹터를 모르는 수 */
  unknown_filled?: number
}

const known = (s?: string | null): boolean => !!s && s.trim() !== '' && s !== 'Unknown'

/** 이 매치가 기준 종목과 같은 섹터인가. 모르면 false — '같다' 고 할 근거가 없다. */
export function isSameSector(m: MatchLike, baseSector?: string | null): boolean {
  if (typeof m.same_sector === 'boolean') return m.same_sector
  return known(m.sector) && known(baseSector) && toKoSector(m.sector) === toKoSector(baseSector)
}

/** 매치 배지 두 개: 섹터 이름(알면) · 같은 섹터가 아닐 때의 문구(같은 섹터면 null).
 *  섹터를 모르는 종목은 '다른 섹터' 라고 하지 않는다 — 같은 섹터일 수도 있다. '섹터 미확인' 이다. */
export function matchSectorBadges(m: MatchLike, baseSector?: string | null):
    { sector: string | null; other: string | null } {
  const sector = known(m.sector) ? toKoSector(m.sector) : null
  const other = isSameSector(m, baseSector) ? null : (sector ? '다른 섹터' : '섹터 미확인')
  return { sector, other }
}

/** 목록 위 한 줄 설명. 전부 같은 섹터면 null. */
export function pairsSectorNote(
  data: { base_sector?: string | null; sector_basis?: BasisLike | null; matches: MatchLike[] },
): string | null {
  const others = data.matches.filter(m => !isSameSector(m, data.base_sector)).length
  if (!others) return null
  const basis = data.sector_basis
  const base = basis ? basis.base : (known(data.base_sector) ? data.base_sector! : null)
  if (!base) {
    return '기준 종목의 섹터를 확인하지 못해 섹터와 무관하게 골랐습니다 — 전부 다른 섹터로 표시합니다.'
  }
  const ko = toKoSector(base)
  // 섹터를 모르는 후보가 있으면 '같은 섹터 종목이 없다 · N개뿐' 이라고 단정하지 않는다.
  // 옛 응답(그 칸이 없다)은 고른 것 중 섹터를 모르는 것으로 가늠한다.
  const unknownPicked = data.matches.filter(m => !isSameSector(m, data.base_sector) && !known(m.sector)).length
  const u = basis?.unknown_available ?? unknownPicked
  const uf = basis?.unknown_filled ?? unknownPicked
  if (u > 0 && uf === 0) {
    // 모르는 후보는 있지만 하나도 고르지 않았다 — 채운 이유는 '모름' 이 아니라 확인된 같은 섹터가 모자란 것.
    // 고른 다른 섹터 종목들은 모르는 후보보다 상관이 높다 (같은 섹터 다음은 상관 순).
    const n = basis ? basis.same_available : data.matches.length - others
    const tail = `(섹터 정보가 아직 없는 후보 ${u}개는 상관이 더 낮았습니다.)`
    return n > 0
      ? `같은 섹터(${ko})로 확인된 종목이 ${n}개뿐이라 ${others}개를 다른 섹터 종목으로 채웠습니다. ${tail}`
      : `같은 섹터(${ko})로 확인된 종목이 없어 다른 섹터 종목으로 채웠습니다. ${tail}`
  }
  if (u > 0) {
    const what = uf >= others ? '섹터 미확인 종목' : (uf > 0 ? '다른 섹터·섹터 미확인 종목' : '다른 섹터 종목')
    const n = basis ? basis.same_available : data.matches.length - others
    return n > 0
      ? `같은 섹터(${ko}) ${n}개를 먼저 골랐습니다. 섹터 정보가 아직 없는 후보가 ${u}개라 나머지 ${others}개는 ${what}으로 채웠습니다.`
      : `섹터 정보가 아직 없는 후보가 ${u}개라 같은 섹터(${ko}) 종목을 가려내지 못해 ${what}으로 채웠습니다.`
  }
  if (basis && basis.same_available === 0) {
    return `같은 섹터(${ko})에서 조건을 만족하는 종목이 없어 다른 섹터 종목으로 채웠습니다.`
  }
  const n = basis ? basis.same_available : data.matches.length - others
  return `같은 섹터(${ko})에서 조건을 만족하는 종목이 ${n}개뿐이라 ${others}개를 다른 섹터 종목으로 채웠습니다.`
}
