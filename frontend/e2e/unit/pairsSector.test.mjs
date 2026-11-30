/**
 * 페어 결과의 섹터 표시 — `components/timing/pairsSector.ts` (ISSUES Q-13, 운영자 결정 2026-11-27).
 *
 * 서버는 같은 섹터 후보를 먼저 고르고, 모자라면 다른 섹터로 채워 `same_sector: false` 를 단다.
 * 화면은 그 종목에 '다른 섹터' 를 붙이고, 왜 섞였는지 한 줄로 말한다. 같은 섹터인지는 서버 값을
 * 믿는다 — 표기끼리 비교하면 야후 'Consumer Cyclical' 과 GICS 'Consumer Discretionary' 가 갈린다.
 *
 * `pairsSector.ts` 는 `../../lib/sectors` 를 확장자 없이 import 한다 — resolve 훅을 건 뒤 부른다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/components/timing/pairsSector.ts')
})

const mixed = {
  base_sector: 'Technology',
  sector_basis: { base: 'Technology', same_available: 2, other_filled: 2 },
  matches: [
    { ticker: '000660.KS', sector: 'Technology', same_sector: true },
    { ticker: 'X', sector: 'Information Technology', same_sector: true },
    { ticker: 'Y', sector: 'Financial Services', same_sector: false },
    { ticker: 'Z', sector: 'Unknown', same_sector: false },
  ],
}

describe('매치 배지', () => {
  test('같은 섹터는 다른 섹터 표시가 없다', () => {
    assert.deepEqual(P.matchSectorBadges(mixed.matches[0], 'Technology'), { sector: '기술', other: null })
  })
  test('채운 종목은 다른 섹터 — 섹터를 모르면 다른 섹터라고 하지 않고 미확인', () => {
    assert.deepEqual(P.matchSectorBadges(mixed.matches[2], 'Technology'), { sector: '금융', other: '다른 섹터' })
    // 섹터를 모르는 종목은 같은 섹터일 수도 있다 — '다른 섹터' 는 확인하지 않은 단정이다 (batch2c)
    assert.deepEqual(P.matchSectorBadges(mixed.matches[3], 'Technology'),
      { sector: null, other: '섹터 미확인' })
  })
  test('서버의 same_sector 를 믿는다 — 야후·GICS 표기가 달라도 같은 섹터', () => {
    const m = { ticker: 'AMZN', sector: 'Consumer Discretionary', same_sector: true }
    assert.equal(P.matchSectorBadges(m, 'Consumer Cyclical').other, null)
  })
  test('옛 응답(same_sector 없음)은 한글 표기로 비교한다 · 모르면 같다고 하지 않는다', () => {
    assert.equal(P.isSameSector({ ticker: 'A', sector: 'Consumer Discretionary' }, 'Consumer Cyclical'), true)
    assert.equal(P.isSameSector({ ticker: 'A', sector: 'Unknown' }, 'Unknown'), false)
    assert.equal(P.isSameSector({ ticker: 'A' }, undefined), false)
  })
})

describe('목록 위 설명', () => {
  test('전부 같은 섹터면 아무 말도 하지 않는다', () => {
    assert.equal(P.pairsSectorNote({ ...mixed, matches: mixed.matches.slice(0, 2) }), null)
  })
  // 아래 둘은 후보의 섹터를 **전부 알 때**(unknown_available 0)만 하는 말이다.
  const allKnown = { ...mixed, sector_basis: { base: 'Technology', same_available: 2, other_filled: 1,
    unknown_available: 0, unknown_filled: 0 }, matches: mixed.matches.slice(0, 3) }
  test('모자라 채웠으면 몇 개를 채웠는지', () => {
    assert.equal(P.pairsSectorNote(allKnown),
      '같은 섹터(기술)에서 조건을 만족하는 종목이 2개뿐이라 1개를 다른 섹터 종목으로 채웠습니다.')
  })
  test('같은 섹터 후보가 하나도 없을 때', () => {
    const d = { ...mixed, sector_basis: { base: 'Energy', same_available: 0, other_filled: 1,
      unknown_available: 0, unknown_filled: 0 }, matches: [mixed.matches[2]] }
    assert.equal(P.pairsSectorNote(d), '같은 섹터(에너지)에서 조건을 만족하는 종목이 없어 다른 섹터 종목으로 채웠습니다.')
  })
  // 검토 재현(batch2a review-pairs): 한국 섹터 표가 20종목/회씩 차는 동안 후보 대부분이 '모름' 인데
  // '같은 섹터에서 조건을 만족하는 종목이 없어' · '2개뿐이라' 라고 단정했다.
  test('섹터를 모르는 후보가 있으면 없다고 단정하지 않는다 — 같은 섹터 0개', () => {
    const d = { base_sector: 'Technology',
      sector_basis: { base: 'Technology', same_available: 0, other_filled: 5, unknown_available: 10, unknown_filled: 5 },
      matches: ['A', 'B', 'C', 'D', 'E'].map(t => ({ ticker: t, sector: 'Unknown', same_sector: false })) }
    const note = P.pairsSectorNote(d)
    assert.equal(note, '섹터 정보가 아직 없는 후보가 10개라 같은 섹터(기술) 종목을 가려내지 못해 섹터 미확인 종목으로 채웠습니다.')
    assert.doesNotMatch(note, /없어 다른 섹터|뿐이라/)
  })
  test('섹터를 모르는 후보가 있으면 없다고 단정하지 않는다 — 같은 섹터 일부', () => {
    const d = { base_sector: 'Technology',
      sector_basis: { base: 'Technology', same_available: 2, other_filled: 3, unknown_available: 8, unknown_filled: 2 },
      matches: [
        { ticker: 'S1', sector: 'Technology', same_sector: true },
        { ticker: 'S2', sector: 'Technology', same_sector: true },
        { ticker: 'F', sector: 'Financials', same_sector: false },
        { ticker: 'U1', sector: 'Unknown', same_sector: false },
        { ticker: 'U2', sector: 'Unknown', same_sector: false },
      ] }
    assert.equal(P.pairsSectorNote(d),
      '같은 섹터(기술) 2개를 먼저 골랐습니다. 섹터 정보가 아직 없는 후보가 8개라 나머지 3개는 다른 섹터·섹터 미확인 종목으로 채웠습니다.')
  })
  test('모르는 후보를 하나도 고르지 않았으면 모름 탓을 하지 않는다 · 옛 응답은 고른 것으로 가늠한다', () => {
    // 검토 2026-11-30: unknown_filled 0 인데 '모르는 후보가 4개라 … 채웠습니다' 라고 이유를 잘못 댔다.
    const d = { ...allKnown, sector_basis: { ...allKnown.sector_basis, unknown_available: 4 } }
    assert.equal(P.pairsSectorNote(d),
      '같은 섹터(기술)로 확인된 종목이 2개뿐이라 1개를 다른 섹터 종목으로 채웠습니다. (섹터 정보가 아직 없는 후보 4개는 상관이 더 낮았습니다.)')
    const none = { ...d, sector_basis: { ...d.sector_basis, same_available: 0 }, matches: [mixed.matches[2]] }
    assert.match(P.pairsSectorNote(none), /^같은 섹터\(기술\)로 확인된 종목이 없어 다른 섹터 종목으로 채웠습니다/)
    const old = { ...mixed, sector_basis: { base: 'Technology', same_available: 2, other_filled: 2 } }
    assert.match(P.pairsSectorNote(old), /섹터 정보가 아직 없는 후보가 1개라/)
  })
  test('기준 종목 섹터를 모르면 그렇다고 말한다', () => {
    const d = { base_sector: 'Unknown', sector_basis: { base: null, same_available: 0, other_filled: 1 },
      matches: [{ ticker: 'Y', sector: 'Energy', same_sector: false }] }
    assert.match(P.pairsSectorNote(d), /기준 종목의 섹터를 확인하지 못해/)
  })
})

test('PairsTradingPanel 은 이 표시를 쓴다', () => {
  const here = dirname(fileURLToPath(import.meta.url))
  const panel = readFileSync(join(here, '..', '..', 'src', 'components', 'timing', 'PairsTradingPanel.tsx'), 'utf8')
  assert.match(panel, /matchSectorBadges\(m, q\.data\.base_sector\)/)
  assert.match(panel, /pairsSectorNote\(q\.data\)/)
  assert.doesNotMatch(panel, /m\.sector === q\.data\.base_sector/, '표기끼리 비교하면 야후·GICS 표기가 갈린다')
})
