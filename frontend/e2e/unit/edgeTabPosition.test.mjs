/**
 * 휴대폰 포트폴리오 오른쪽 가장자리 '브리핑·뉴스' 탭의 자리 계산 — `components/portfolio/edgeTabPosition.ts`.
 *
 * 탭은 본문(<main>) 안에서만 움직인다 — 위로 상단 바, 아래로 하단 탭 바·홈 인디케이터를 넘지 않는다.
 * 자리는 그 구간 안의 비율로 저장해 화면을 돌려도 같은 쯤에 남는다. 예전 가장자리 탭(모바일 감사 T-02)은
 * 옮긴 자리를 기억하지 못해 열 때마다 같은 버튼을 덮었다.
 */
import assert from 'node:assert/strict'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const E = await import(pathToFileURL(join(here, '..', '..', 'src', 'components', 'portfolio', 'edgeTabPosition.ts')).href)

// 390×844 실측: 본문 57.6..780 (상단 바 · 하단 탭 바 사이), 탭 높이 116
const BAND = { top: 57.6, bottom: 780 }
const TAB_H = 116

test('구간: 상단 바·하단 탭 바에서 여백만큼 띄운다', () => {
  const r = E.edgeTabRange(BAND, TAB_H)
  assert.equal(r.min, 57.6 + E.EDGE_TAB_MARGIN)
  assert.equal(r.max, 780 - E.EDGE_TAB_MARGIN - TAB_H)
  // 위·아래 끝 비율이면 탭이 구간 끝에 닿는다 — 탭 아랫변이 하단 탭 바를 넘지 않는다
  assert.ok(E.edgeTabTop(1, r) + TAB_H <= BAND.bottom - E.EDGE_TAB_MARGIN + 0.5)
  assert.ok(E.edgeTabTop(0, r) >= BAND.top + E.EDGE_TAB_MARGIN - 0.5)
})

test('구간: 본문이 탭보다 낮으면 위에 붙인다 (min = max, 비율은 0)', () => {
  const r = E.edgeTabRange({ top: 50, bottom: 120 }, TAB_H)
  assert.equal(r.min, r.max)
  assert.equal(E.edgeTabTop(0.9, r), Math.round(r.min))
  assert.equal(E.edgeTabFrac(500, r), 0)
})

test('끌어 놓은 자리는 구간 밖으로 못 나간다 — 위·아래로 붙는다', () => {
  const r = E.edgeTabRange(BAND, TAB_H)
  assert.equal(E.edgeTabFrac(-400, r), 0)
  assert.equal(E.edgeTabFrac(5000, r), 1)
  assert.equal(E.edgeTabTop(E.edgeTabFrac(-400, r), r), Math.round(r.min))
  assert.equal(E.edgeTabTop(E.edgeTabFrac(5000, r), r), Math.round(r.max))
})

test('비율 ↔ 윗변 왕복 — 화면이 바뀌어도 같은 쯤 (세로 → 가로)', () => {
  const portrait = E.edgeTabRange(BAND, TAB_H)
  const frac = E.edgeTabFrac(300, portrait)
  assert.ok(Math.abs(E.edgeTabTop(frac, portrait) - 300) <= 1)
  // 가로 844×390: 하단 탭 바가 없고 본문 48..390
  const landscape = E.edgeTabRange({ top: 48, bottom: 390 }, TAB_H)
  const t = E.edgeTabTop(frac, landscape)
  assert.ok(t >= landscape.min && t <= landscape.max)
})

test('저장값: 없음·빈값·숫자 아님 → null(처음 자리), 범위 밖 → 끝으로', () => {
  for (const raw of [null, undefined, '', '  ', 'abc', 'NaN', 'Infinity']) assert.equal(E.parseEdgeTabFrac(raw), null, String(raw))
  assert.equal(E.parseEdgeTabFrac('0.25'), 0.25)
  assert.equal(E.parseEdgeTabFrac('-3'), 0)
  assert.equal(E.parseEdgeTabFrac('7'), 1)
  assert.equal(E.parseEdgeTabFrac('0'), 0)
})

test('처음 자리: 세로 휴대폰은 하단 탭 바 바로 위(95%), 가로 휴대폰은 70%', () => {
  assert.equal(E.edgeTabDefault(false), E.EDGE_TAB_DEFAULT)
  assert.equal(E.edgeTabDefault(true), E.EDGE_TAB_DEFAULT_LANDSCAPE)
  // 390×844 세로: 탭이 하단 탭 바(780) 위에서 끝나고 아래 여백보다 위
  const r = E.edgeTabRange(BAND, TAB_H)
  const top = E.edgeTabTop(E.edgeTabDefault(false), r)
  assert.ok(top + TAB_H <= BAND.bottom - E.EDGE_TAB_MARGIN)
  assert.ok(top > (BAND.top + BAND.bottom) / 2, 'lower half (thumb reach)')
})

test('누름과 끌기: 문턱 아래 흔들림은 누름(패널을 연다)', () => {
  assert.equal(E.isEdgeTabDrag(0), false)
  assert.equal(E.isEdgeTabDrag(E.EDGE_TAB_DRAG_THRESHOLD - 1), false)
  assert.equal(E.isEdgeTabDrag(-(E.EDGE_TAB_DRAG_THRESHOLD - 1)), false)
  assert.equal(E.isEdgeTabDrag(E.EDGE_TAB_DRAG_THRESHOLD), true)
  assert.equal(E.isEdgeTabDrag(-40), true)
})
