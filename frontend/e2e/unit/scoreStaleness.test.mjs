/**
 * 신호 점수 카드가 왼쪽 목록과 다른 스캔에서 왔는가 — `components/timing/asOf.ts` scoreStaleness.
 *
 * 2026-11-25 부터 스캔 점수의 `as_of` 는 **그 종목의 마지막 관측일**이다 (서버 `_scan_score_as_of`).
 * 카드는 그 값을 목록의 스캔 날짜와 비교했다 (검토 2026-11-27, TradeSignalsPanel:125):
 *   · 막 끝난 세션의 일봉이 그 종목만 없으면(as_of 11-20 < 목록 11-24) 카드를 열 때마다 점수를 다시 받았다
 *   · 목록을 받은 뒤 스캔이 새로 돌았는데 그 종목이 여전히 뒤처져 있으면 목록을 다시 받지 않았다
 * 이제 서버가 주는 `scan_as_of`(그 점수가 나온 스캔 날짜)끼리 비교한다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import test, { describe } from 'node:test'

import { scoreStaleness } from '../../src/components/timing/asOf.ts'

const LIST = '2026-11-24'

describe('스캔끼리 비교한다', () => {
  test('같은 스캔이면 종목이 뒤처져 있어도 아무것도 다시 받지 않는다', () => {
    const s = { basis: 'scan', as_of: '2026-11-20', scan_as_of: LIST, behind: true }
    assert.equal(scoreStaleness(s, LIST), null)
  })
  test('점수 쪽 스캔이 더 새로우면 목록을 다시 받는다 (그 종목이 뒤처져 있어도)', () => {
    const s = { basis: 'scan', as_of: '2026-11-20', scan_as_of: '2026-11-25', behind: true }
    assert.equal(scoreStaleness(s, LIST), 'list')
  })
  test('목록 쪽 스캔이 더 새로우면 점수를 다시 받는다', () => {
    const s = { basis: 'scan', as_of: '2026-11-21', scan_as_of: '2026-11-21', behind: true }
    assert.equal(scoreStaleness(s, LIST), 'score')
  })
  test('스캔 스냅샷이 아니면(즉석 계산) 비교하지 않는다', () => {
    assert.equal(scoreStaleness({ basis: 'on_demand', as_of: '2026-11-20' }, LIST), null)
    assert.equal(scoreStaleness({ basis: 'scan', scan_as_of: '2026-11-25' }, null), null)
    assert.equal(scoreStaleness(null, LIST), null)
  })
})

describe('scan_as_of 가 없는 옛 응답 — 종목 자신의 세션으로', () => {
  test('자기 마지막 확정 세션까지 와 있으면 그 날을 스캔 날짜로 본다', () => {
    assert.equal(scoreStaleness({ basis: 'scan', as_of: '2026-11-25', behind: false }, LIST), 'list')
    assert.equal(scoreStaleness({ basis: 'scan', as_of: LIST, behind: false }, LIST), null)
  })
  test('뒤처졌거나 모르면 날짜 차이가 종목 자신의 지연일 수 있어 판단하지 않는다', () => {
    assert.equal(scoreStaleness({ basis: 'scan', as_of: '2026-11-20', behind: true }, LIST), null)
    assert.equal(scoreStaleness({ basis: 'scan', as_of: '2026-11-20', behind: null }, LIST), null)
  })
})

test('TradeSignalsPanel 은 이 판정을 쓴다 (종목 as_of 와 목록 날짜를 직접 비교하지 않는다)', () => {
  const here = dirname(fileURLToPath(import.meta.url))
  const panel = readFileSync(join(here, '..', '..', 'src', 'components', 'timing', 'TradeSignalsPanel.tsx'), 'utf8')
  assert.match(panel, /scoreStaleness\(q\.data, listAsOf\)/)
  assert.doesNotMatch(panel, /scoreAsOf\s*[<>]=?\s*listAsOf/)
})
