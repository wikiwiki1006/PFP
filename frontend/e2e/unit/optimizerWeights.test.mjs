/**
 * 최적화 카드 비중 표시 — `lib/optimizerWeights.ts` (운영자 요청 2026-12-02).
 *
 * 큰 비중부터 정렬하면 MSFT 30/NVDA 70 과 MSFT 70/NVDA 30 이 같은 모양으로 보였다.
 * 순서는 입력 종목 순서로 고정하고, 비중이 같은 카드는 서로를 가리킨다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { orderedWeights, sameWeights, sameWeightPeers } from '../../src/lib/optimizerWeights.ts'

test('입력 종목 순서로 고정 — 비중 크기로 정렬하지 않는다', () => {
  const order = ['MSFT', 'NVDA']
  assert.deepEqual(orderedWeights({ NVDA: 0.7, MSFT: 0.3 }, order), [['MSFT', 0.3], ['NVDA', 0.7]])
  assert.deepEqual(orderedWeights({ MSFT: 0.7, NVDA: 0.3 }, order), [['MSFT', 0.7], ['NVDA', 0.3]])
})

test('비중 0 인 종목도 자리를 지킨다 — 카드끼리 같은 칸이 같은 종목', () => {
  assert.deepEqual(orderedWeights({ B: 1 }, ['A', 'B', 'C']), [['A', 0], ['B', 1], ['C', 0]])
})

test('순서 목록에 없는 종목은 뒤에 붙는다', () => {
  assert.deepEqual(orderedWeights({ X: 0.2, A: 0.8 }, ['A']), [['A', 0.8], ['X', 0.2]])
  assert.deepEqual(orderedWeights({ A: 1 }, undefined), [['A', 1]])
})

test('같은 비중 판정 — 0.5%p 안쪽이면 같다, 빠진 종목은 0', () => {
  assert.equal(sameWeights({ A: 0.7, B: 0.3 }, { A: 0.7, B: 0.3 }), true)
  assert.equal(sameWeights({ A: 0.702, B: 0.298 }, { A: 0.7, B: 0.3 }), true)
  assert.equal(sameWeights({ A: 0.7, B: 0.3 }, { A: 0.3, B: 0.7 }), false)
  assert.equal(sameWeights({ A: 1 }, { A: 0.996, B: 0.004 }), true)
  assert.equal(sameWeights({ A: 1 }, { A: 0.99, B: 0.01 }), false)
})

test('카드별로 비중이 같은 다른 카드를 가리킨다 — 실패한 카드는 빼고', () => {
  const keys = ['bl', 'hist', 'hrp', 'tgt']
  const peers = sameWeightPeers({
    bl: { weights: { A: 0.62, B: 0.38 } },
    hist: { weights: { A: 0.7, B: 0.3 } },
    hrp: { weights: { A: 0.7, B: 0.3 } },
    tgt: null,
  }, keys)
  assert.deepEqual(peers, { bl: [], hist: ['hrp'], hrp: ['hist'], tgt: [] })
})
