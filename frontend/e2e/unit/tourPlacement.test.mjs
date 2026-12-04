/**
 * 투어 말풍선 배치 — `components/onboarding/tourPlacement.ts`.
 *
 * 말풍선의 버튼(이전·건너뛰기·다음)은 언제나 화면 안에 있어야 한다. 투어 막이 모든 탭을
 * 막고 단계 번호가 저장되므로, 버튼이 화면 밖이면 사용자는 갇힌다 (모바일 검수 shell-01:
 * 키 큰 자산 그래프 아래로 밀려난 말풍선, 화면 밖 서랍을 가리켜 화면 위로 나간 말풍선).
 */
import assert from 'node:assert/strict'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const T = await import(pathToFileURL(join(here, '..', '..', 'src', 'components', 'onboarding', 'tourPlacement.ts')).href)

const CARD = { w: 320, h: 210 }
const inView = (p, vp, card = CARD) => {
  assert.equal(p.mode, 'anchored')
  assert.ok(p.top >= T.EDGE - 0.01, `top ${p.top}`)
  assert.ok(p.top + card.h <= vp.h - T.EDGE + 0.01, `bottom ${p.top + card.h} > ${vp.h}`)
  assert.ok(p.left >= T.EDGE - 0.01 && p.left + card.w <= vp.w - T.EDGE + 0.01, `left ${p.left}`)
}

test('휴대폰 폭은 언제나 하단 시트다 — 키 큰 대상(자산 그래프 517px)에도', () => {
  for (const vp of [{ w: 360, h: 740 }, { w: 390, h: 664 }, { w: 412, h: 839 }]) {
    const p = T.placeTourCard({ top: 130, left: 0, width: vp.w, height: 517 }, vp, CARD)
    assert.deepEqual(p, { mode: 'sheet', highlight: true })
  }
})

test('휴대폰: 화면 밖으로 옮겨 둔 서랍(x=390..780)은 테두리 없이 시트로', () => {
  const vp = { w: 390, h: 664 }
  const p = T.placeTourCard({ top: 0, left: 390, width: 390, height: 664 }, vp, CARD)
  assert.deepEqual(p, { mode: 'sheet', highlight: false })
})

test('대상이 없으면 휴대폰은 시트, 넓은 화면은 가운데', () => {
  assert.deepEqual(T.placeTourCard(null, { w: 390, h: 844 }, CARD), { mode: 'sheet', highlight: false })
  assert.deepEqual(T.placeTourCard(null, { w: 1440, h: 900 }, CARD), { mode: 'center', highlight: false })
})

test('넓은 화면: 아래 자리가 있으면 아래, 화살표는 대상 가운데를 가리킨다', () => {
  const vp = { w: 1440, h: 900 }
  const box = { top: 100, left: 300, width: 600, height: 80 }
  const p = T.placeTourCard(box, vp, CARD)
  inView(p, vp)
  assert.equal(p.arrow, 'up')
  assert.equal(p.top, box.top + box.height + T.GAP)
  assert.equal(p.left + p.arrowX, box.left + box.width / 2)
})

test('넓은 화면: 아래가 모자라면 위', () => {
  const vp = { w: 1440, h: 900 }
  const p = T.placeTourCard({ top: 600, left: 300, width: 600, height: 200 }, vp, CARD)
  inView(p, vp)
  assert.equal(p.arrow, 'down')
})

test('넓은 화면: 위·아래 모두 모자란 키 큰 오른쪽 패널(브리핑)은 왼쪽 옆, 화면 안', () => {
  // 1440 에서 6단계가 top=-52 로 화면 위로 나갔다.
  const vp = { w: 1440, h: 900 }
  const p = T.placeTourCard({ top: 60, left: 1000, width: 440, height: 840 }, vp, CARD)
  inView(p, vp)
  assert.ok(p.left + CARD.w <= 1000, '대상과 겹치지 않는다')
})

test('넓은 화면: 어디에도 안 들어가면 화면 안으로 끌어온다(화살표 없음)', () => {
  const vp = { w: 800, h: 600 }
  const p = T.placeTourCard({ top: 20, left: 20, width: 760, height: 570 }, vp, CARD)
  inView(p, vp)
  assert.equal(p.arrow, null)
})

test('화살표 위치는 말풍선 끝에서 16px 안쪽으로 묶인다', () => {
  const vp = { w: 1440, h: 900 }
  const p = T.placeTourCard({ top: 100, left: 0, width: 20, height: 40 }, vp, CARD)
  inView(p, vp)
  assert.ok(p.arrowX >= 16 && p.arrowX <= CARD.w - 16)
})

test('isOnScreen — 화면과 한 픽셀이라도 겹치면 보인다', () => {
  const vp = { w: 390, h: 844 }
  assert.equal(T.isOnScreen({ top: 0, left: 389, width: 10, height: 10 }, vp), true)
  assert.equal(T.isOnScreen({ top: 0, left: 390, width: 10, height: 10 }, vp), false)
  assert.equal(T.isOnScreen({ top: -50, left: 0, width: 10, height: 50 }, vp), false)
  assert.equal(T.isOnScreen({ top: 10, left: 10, width: 0, height: 0 }, vp), false)
})

test('스크롤 위치 — 휴대폰은 위쪽(시트가 아래를 덮는다), 넓은 화면은 가운데', () => {
  assert.equal(T.tourScrollBlock(390), 'start')
  assert.equal(T.tourScrollBlock(1440), 'center')
})

test('대상 고르기: 휴대폰은 화면 밖 서랍(brief) 대신 가장자리 탭(brief-mobile)', () => {
  assert.deepEqual(T.tourAnchorCandidates('brief'), ['brief-mobile', 'brief'])
  // [brief-mobile, brief] — 서랍은 x=390..780 (화면 밖), 탭은 오른쪽 끝 x=366..390 (BriefEdgeTab)
  const mobile = { top: 626, left: 366, width: 24, height: 116 }
  const drawer = { top: 0, left: 390, width: 390, height: 664 }
  assert.equal(T.pickTourTarget([mobile, drawer], 390), 0)
})

test('대상 고르기: 데스크탑은 -mobile 요소가 숨어(크기 0) 원래 대상', () => {
  const hidden = { top: 0, left: 0, width: 0, height: 0 }
  const panel = { top: 120, left: 1100, width: 340, height: 700 }
  assert.equal(T.pickTourTarget([hidden, panel], 1440), 1)
  assert.equal(T.pickTourTarget([null, panel], 1440), 1)
})

test('대상 고르기: 보이는 후보가 없으면 그려진 것(화면 밖 서랍), 그것도 없으면 -1', () => {
  const drawer = { top: 0, left: 390, width: 390, height: 664 }
  assert.equal(T.pickTourTarget([null, drawer], 390), 1)
  assert.equal(T.pickTourTarget([null, null], 390), -1)
  assert.equal(T.pickTourTarget([{ top: 0, left: 0, width: 0, height: 0 }, null], 390), -1)
})

// 휴대폰 6단계: 스크롤한 뒤 위쪽 그래프·보유 종목이 늦게 길어져 대상이 화면 아래로 밀렸다
// (top 962 / 화면 664~839 — 테두리 없이 시트만 떴다, 약 4번에 1번). 멈춘 자리가 좋은 자리
// 밖이면 다시 스크롤한다 (모바일 최종 점검).
test('다시 스크롤: 휴대폰에서 화면 아래로 밀려난 대상(top 962)은 다시 올린다', () => {
  const vp = { w: 412, h: 839 }
  assert.equal(T.tourNeedsScroll({ top: 962, left: 0, width: 412, height: 133 }, vp), true)
  // 시트에 가려질 아래쪽(화면 높이의 절반 아래)도 다시 올린다
  assert.equal(T.tourNeedsScroll({ top: 600, left: 0, width: 412, height: 133 }, vp), true)
  // 위로 나간 것도
  assert.equal(T.tourNeedsScroll({ top: -200, left: 0, width: 412, height: 133 }, vp), true)
})

test('다시 스크롤: 휴대폰에서 위쪽에 자리 잡은 대상(top 168)은 그대로', () => {
  assert.equal(T.tourNeedsScroll({ top: 168, left: 0, width: 390, height: 133 }, { w: 390, h: 664 }), false)
  assert.equal(T.tourNeedsScroll({ top: 48, left: 0, width: 360, height: 517 }, { w: 360, h: 740 }), false)
})

test('다시 스크롤: 가로로 화면 밖(서랍)·크기 0 은 스크롤로 못 고친다 → 하지 않는다', () => {
  const vp = { w: 390, h: 664 }
  assert.equal(T.tourNeedsScroll({ top: 900, left: 390, width: 390, height: 600 }, vp), false)
  assert.equal(T.tourNeedsScroll({ top: 900, left: 0, width: 0, height: 0 }, vp), false)
})

test('다시 스크롤: 넓은 화면은 세로로 화면에 전혀 안 걸칠 때만', () => {
  const vp = { w: 1440, h: 900 }
  assert.equal(T.tourNeedsScroll({ top: 600, left: 1000, width: 400, height: 500 }, vp), false)
  assert.equal(T.tourNeedsScroll({ top: 950, left: 100, width: 400, height: 200 }, vp), true)
  assert.equal(T.tourNeedsScroll({ top: -300, left: 100, width: 400, height: 200 }, vp), true)
})

// 휴대폰 '브리핑·뉴스' 가장자리 탭(BriefEdgeTab)은 화면에 고정돼 스크롤로 올릴 수 없다. 기본 자리가 아래쪽
// (구간의 95%, 하단 탭 바 바로 위)라 하단 시트가 그것을 덮었다 — 그때는 시트를 위로 올린다 (2026-12-04).
test('고정 대상(pinned): 화면 아래쪽 절반이면 시트를 위쪽에, 위쪽이면 그대로 아래', () => {
  const vp = { w: 390, h: 844 }
  const low = { top: 626, left: 366, width: 24, height: 116 }
  assert.deepEqual(T.placeTourCard(low, vp, CARD, { pinned: true }), { mode: 'sheet', highlight: true, edge: 'top' })
  const high = { top: 120, left: 366, width: 24, height: 116 }
  assert.deepEqual(T.placeTourCard(high, vp, CARD, { pinned: true }), { mode: 'sheet', highlight: true })
  // 고정이 아니면 예전 그대로 — 스크롤로 위에 올린 뒤 시트는 아래
  assert.deepEqual(T.placeTourCard(low, vp, CARD), { mode: 'sheet', highlight: true })
  // 숨어서 화면 밖이면(패널이 열려 오른쪽으로 비켜섬) 테두리 없이 아래 시트
  assert.deepEqual(T.placeTourCard({ ...low, left: 390 }, vp, CARD, { pinned: true }), { mode: 'sheet', highlight: false })
})

test('고정 대상(pinned)은 다시 스크롤하지 않는다 — 스크롤해도 안 움직인다', () => {
  const vp = { w: 390, h: 844 }
  assert.equal(T.tourNeedsScroll({ top: 700, left: 366, width: 24, height: 92 }, vp, true), false)
  assert.equal(T.tourNeedsScroll({ top: 700, left: 366, width: 24, height: 92 }, vp), true)
})

test('고정 대상(pinned): 넓은 화면(가로 휴대폰 844×390)은 대상 옆 자리 찾기 그대로', () => {
  const vp = { w: 844, h: 390 }
  const p = T.placeTourCard({ top: 200, left: 820, width: 24, height: 92 }, vp, CARD, { pinned: true })
  assert.equal(p.mode, 'anchored')
  assert.ok(p.left + CARD.w <= 820, 'card sits left of the tab')
})
