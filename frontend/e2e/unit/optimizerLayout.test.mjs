/**
 * 최적화 화면 좁은 화면 배치 — `lib/optimizerLayout.ts` (모바일 QA 2026-11-30).
 *
 * 풀이 상자는 화면 밖으로 잘리지 않아야 하고, 비중 차트의 종목명은 빠지지 않고
 * 칸에 맞춰 줄어야 하며, 휴대폰 프론티어는 CSS 픽셀로 배치돼 글씨가 11px 이어야 한다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  placePopover, fitLabel, textWidth, frontierLayout, DESKTOP_FRONTIER, circledIndex,
} from '../../src/lib/optimizerLayout.ts'

const PHONE = { width: 360, height: 740 }

test('풀이 상자 — 줄 가운데 낱말이어도 오른쪽이 화면 안에 들어간다', () => {
  // 감사 실측: 균형수익률 x=155 에서 w 308 상자가 right=463 까지 나갔다.
  const p = placePopover({ left: 155, top: 400, bottom: 416 }, { width: 308, height: 120 }, PHONE)
  assert.ok(p.left >= 8)
  assert.ok(p.left + p.width <= PHONE.width - 8, `right edge ${p.left + p.width}`)
  assert.equal(p.width, 308)
  // 위에 자리가 있으면 위
  assert.equal(p.top, 400 - 6 - 120)
})

test('풀이 상자 — 화면보다 넓으면 폭을 화면에 맞춘다', () => {
  const p = placePopover({ left: 20, top: 400, bottom: 416 }, { width: 500, height: 100 }, PHONE)
  assert.equal(p.left, 8)
  assert.equal(p.width, 360 - 16)
})

test('풀이 상자 — 위에 자리가 없으면 아래로', () => {
  const p = placePopover({ left: 20, top: 40, bottom: 56 }, { width: 256, height: 120 }, PHONE)
  assert.equal(p.top, 56 + 6)
})

test('풀이 상자 — 위아래 다 모자라면 넓은 쪽, 위 끝은 넘지 않는다', () => {
  const p = placePopover({ left: 20, top: 500, bottom: 516 }, { width: 256, height: 600 }, PHONE)
  assert.ok(p.top >= 8)
})

test('fitLabel — 들어가면 그대로, 아니면 말줄임', () => {
  assert.equal(fitLabel('AAPL', 60, 10), 'AAPL')
  const cut = fitLabel('LG에너지솔루션', 50, 10)
  assert.ok(cut.endsWith('…'))
  assert.ok(textWidth(cut, 10) <= 50, cut)
  assert.ok(cut.startsWith('LG'))
})

test('fitLabel — 폭이 아주 좁아도 빈 문자열이 아니다', () => {
  assert.equal(fitLabel('삼성전자', 3, 10), '삼…')
})

test('textWidth — 한글은 글자 크기만큼, 영문은 더 좁게', () => {
  assert.equal(textWidth('삼성', 10), 20)
  assert.ok(textWidth('AB', 10) < 20)
})

test('프론티어 — 데스크탑은 예전 배치 그대로', () => {
  assert.deepEqual(frontierLayout(560, false), DESKTOP_FRONTIER)
  assert.equal(DESKTOP_FRONTIER.W, 580)
  assert.equal(DESKTOP_FRONTIER.H, 270)
  assert.equal(DESKTOP_FRONTIER.M.right, 110)
  assert.equal(DESKTOP_FRONTIER.inlineLabels, true)
})

test('프론티어 — 휴대폰은 실제 폭, 11px 글씨, 오른쪽 여백 작게, 눈금 3개', () => {
  const l = frontierLayout(293.4, true)
  assert.equal(l.W, 293)
  assert.ok(l.fontSize >= 11)
  assert.ok(l.M.right <= 16)
  assert.equal(l.xTicks, 3)
  assert.equal(l.inlineLabels, false)
  // 아직 못 잰 폭(0)이면 데스크탑 배치로 그린다 — 0 폭 SVG 를 그리지 않는다
  assert.deepEqual(frontierLayout(0, true), DESKTOP_FRONTIER)
})

test('circledIndex', () => {
  assert.equal(circledIndex(0), '①')
  assert.equal(circledIndex(3), '④')
  assert.equal(circledIndex(19), '⑳')
  assert.equal(circledIndex(20), '21')
})
