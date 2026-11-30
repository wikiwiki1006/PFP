/**
 * 종목 제안 목록 배치 — `components/suggestionPlacement.ts`.
 *
 * 휴대폰에서 화상 키보드가 올라오면 목록이 위로 뒤집혀 입력칸 자신과 마법사 제목을
 * 덮었고, iOS 에서는 innerHeight 가 줄지 않아 키보드 뒤로 펼쳐졌다 (모바일 검수 shell-06).
 * 핵심 약속: **목록은 입력칸을 덮지 않고, 보이는 범위(bounds) 밖으로 나가지 않는다.**
 */
import assert from 'node:assert/strict'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const P = await import(pathToFileURL(join(here, '..', '..', 'src', 'components', 'suggestionPlacement.ts')).href)

const input = (top, h = 40, left = 24, width = 300) => ({ top, bottom: top + h, left, width })

/** fixed 좌표(top 또는 bottom)를 화면 좌표 범위로 바꾼다. */
const span = (p, layoutH) => p.top != null
  ? { from: p.top, to: p.top + p.maxHeight }
  : { from: layoutH - p.bottom - p.maxHeight, to: layoutH - p.bottom }

function assertSafe(r, bounds, layoutH, p) {
  const s = span(p, layoutH)
  // 입력칸과 겹치지 않는다
  assert.ok(s.to <= r.top || s.from >= r.bottom, `list ${s.from}..${s.to} overlaps input ${r.top}..${r.bottom}`)
  // 보이는 범위 안
  assert.ok(s.from >= bounds.top - 0.01 && s.to <= bounds.bottom + 0.01, `list ${s.from}..${s.to} outside ${bounds.top}..${bounds.bottom}`)
}

test('좁은 화면: 아래에 세 줄이 들어가면 아래로 편다', () => {
  const b = { top: 0, bottom: 844, width: 390 }
  const r = input(200)
  const { place, wantScroll } = P.placeSuggestions(r, b, 844, 288, false)
  assert.equal(wantScroll, false)
  assert.ok(place.top != null)
  assertSafe(r, b, 844, place)
})

test('좁은 화면 + 키보드(visualViewport 385): 아래가 모자라면 먼저 입력칸을 올려 달라고 한다', () => {
  // iOS: innerHeight 는 844 그대로, 보이는 높이만 385.
  const b = { top: 0, bottom: 385, width: 390 }
  const r = input(246)
  const first = P.placeSuggestions(r, b, 844, 288, false)
  assert.equal(first.wantScroll, true)
  // 올린 뒤(입력칸이 스크롤 영역 맨 위 근처) 다시 재면 아래로, 범위 안에서.
  const r2 = input(60)
  const second = P.placeSuggestions(r2, b, 844, 288, true)
  assert.equal(second.wantScroll, false)
  assert.ok(second.place.top != null)
  assertSafe(r2, b, 844, second.place)
  assert.ok(second.place.maxHeight >= P.MIN_ROWS_H)
})

test('좁은 화면: 이미 올렸는데도 아래가 모자라면 넓은 쪽 — 그래도 입력칸·범위를 넘지 않는다', () => {
  const b = { top: 0, bottom: 385, width: 390 }
  for (const top of [250, 300, 330]) {
    const r = input(top)
    const { place, wantScroll } = P.placeSuggestions(r, b, 844, 288, true)
    assert.equal(wantScroll, false)
    assertSafe(r, b, 844, place)
  }
})

test('넓은 화면은 예전 규칙 그대로: 아래 150px 미만이고 위가 넓을 때만 위로', () => {
  const b = { top: 0, bottom: 900, width: 1440 }
  const low = input(800)
  const a = P.placeSuggestions(low, b, 900, 220, false)
  assert.ok(a.place.bottom != null)
  assert.equal(a.wantScroll, false)
  const high = input(300)
  const c = P.placeSuggestions(high, b, 900, 220, false)
  assert.ok(c.place.top != null)
  assert.equal(c.place.maxHeight, P.MAX_H)
})

test('입력칸이 보이는 범위 밖이면 그리지 않는다', () => {
  const b = { top: 0, bottom: 385, width: 390 }
  assert.equal(P.placeSuggestions(input(400), b, 844, 288, false).place, null)
  assert.equal(P.placeSuggestions(input(-100), b, 844, 288, false).place, null)
})

test('폭: 최소 폭을 지키되 화면 양옆 8px 안', () => {
  const b = { top: 0, bottom: 740, width: 360 }
  const { place } = P.placeSuggestions(input(100, 40, 200, 120), b, 740, 288, false)
  assert.equal(place.width, 288)
  assert.ok(place.left >= P.EDGE && place.left + place.width <= 360 - P.EDGE)
})

test('intersectBounds — 스크롤 영역과 화면의 교집합, 겹침이 너무 작으면 화면', () => {
  const view = { top: 0, bottom: 385, width: 390 }
  assert.deepEqual(P.intersectBounds(view, { top: 120, bottom: 700 }), { top: 120, bottom: 385, width: 390 })
  assert.deepEqual(P.intersectBounds(view, null), view)
  assert.deepEqual(P.intersectBounds(view, { top: 380, bottom: 900 }), view)
})
