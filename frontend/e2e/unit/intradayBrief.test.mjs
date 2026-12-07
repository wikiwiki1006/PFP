/**
 * 장중 브리핑 버튼 노출·브리핑 종류 — `lib/intradayBrief.ts` (운영자 요청 2026-12-07).
 *
 * 버튼은 지금 시장의 정규장일 때만 보인다. 판정은 서버(`/api/reports/intraday-brief/status`)가
 * 하고, 화면은 ① 상태를 모르면 숨기고 ② 다른 시장의 답이면 숨기고 ③ 마감 시각이 지나면 다음
 * 조회를 기다리지 않고 숨긴다. 이력은 전날·장중이 섞여 오므로 종류를 `kind` → 파일 이름 순으로 가른다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  intradayButtonVisible, msUntilIntradayClose, intradayPollMs, parseCloseTime, isIntradayStatus,
  briefKindOf, briefKindLabel, briefPdfKind, parseBriefKind, intradayFallbackTitle, reusedNoteText,
  INTRADAY_POLL_OPEN_MS, INTRADAY_POLL_CLOSED_MS,
} from '../../src/lib/intradayBrief.ts'

// 2026-12-07(월) 미국 정규장 마감 16:00 ET = 21:00Z. 한국 15:30 KST = 06:30Z.
const US_CLOSE = '2026-12-07T16:00:00-05:00'
const KR_CLOSE = '2026-12-07T15:30:00+09:00'
const US_OPEN = { market: 'US', open: true, status: 'open', closes_at: US_CLOSE }
const KR_OPEN = { market: 'KR', open: true, status: 'open', closes_at: KR_CLOSE }
const at = iso => Date.parse(iso)

test('열려 있으면 보이고, 닫혀 있으면 숨긴다', () => {
  assert.equal(intradayButtonVisible(US_OPEN, 'US', at('2026-12-07T15:00:00Z')), true)
  assert.equal(intradayButtonVisible(KR_OPEN, 'KR', at('2026-12-07T01:00:00Z')), true)
  for (const status of ['pre', 'post', 'closed']) {
    assert.equal(intradayButtonVisible({ market: 'US', open: false, status, closes_at: null }, 'US'), false, status)
  }
})

test('마감 시각이 지나면 다음 조회 전이라도 숨긴다 (경계 포함)', () => {
  assert.equal(intradayButtonVisible(US_OPEN, 'US', at('2026-12-07T20:59:59Z')), true)
  assert.equal(intradayButtonVisible(US_OPEN, 'US', at('2026-12-07T21:00:00Z')), false)
  assert.equal(intradayButtonVisible(US_OPEN, 'US', at('2026-12-07T21:00:30Z')), false)
  assert.equal(intradayButtonVisible(KR_OPEN, 'KR', at('2026-12-07T06:30:00Z')), false)
  // 조기 폐장일 13:00 ET — 서버가 준 마감 시각을 그대로 믿는다
  const early = { market: 'US', open: true, status: 'open', closes_at: '2026-11-27T13:00:00-05:00' }
  assert.equal(intradayButtonVisible(early, 'US', at('2026-11-27T17:59:00Z')), true)
  assert.equal(intradayButtonVisible(early, 'US', at('2026-11-27T18:00:00Z')), false)
})

test('상태를 모르면 숨긴다 — 실패·빈 답·모양이 틀린 답', () => {
  assert.equal(intradayButtonVisible(undefined, 'US'), false)
  assert.equal(intradayButtonVisible(null, 'US'), false)
  assert.equal(intradayButtonVisible('open', 'US'), false)
  assert.equal(intradayButtonVisible({ market: 'US', open: 'true', closes_at: US_CLOSE }, 'US'), false)
  assert.equal(intradayButtonVisible({ open: true, closes_at: US_CLOSE }, 'US'), false)
  assert.equal(isIntradayStatus({ detail: '서버 오류' }), false)
})

test('다른 시장의 답이면 숨긴다 (시장을 바꾼 직후 남은 응답)', () => {
  const now = at('2026-12-07T15:00:00Z')
  assert.equal(intradayButtonVisible(US_OPEN, 'KR', now), false)
  assert.equal(intradayButtonVisible(US_OPEN, 'us', now), true)
})

test('열림인데 마감 시각을 모르면 서버 판정을 믿고 보인다', () => {
  assert.equal(intradayButtonVisible({ market: 'US', open: true, status: 'open', closes_at: null }, 'US'), true)
  assert.equal(intradayButtonVisible({ market: 'US', open: true, status: 'open', closes_at: 'not-a-date' }, 'US'), true)
  assert.equal(msUntilIntradayClose({ market: 'US', open: true, status: 'open', closes_at: null }, 'US'), null)
})

test('마감까지 남은 시간 — 숨길 타이머', () => {
  assert.equal(msUntilIntradayClose(US_OPEN, 'US', at('2026-12-07T20:59:00Z')), 60_000)
  assert.equal(msUntilIntradayClose(US_OPEN, 'US', at('2026-12-07T21:00:00Z')), null)
  assert.equal(msUntilIntradayClose({ market: 'US', open: false, closes_at: null }, 'US'), null)
  assert.equal(msUntilIntradayClose(undefined, 'US'), null)
})

test('재조회 간격 — 열려 있으면 1분, 닫힘·모름은 5분', () => {
  assert.equal(INTRADAY_POLL_OPEN_MS, 60_000)
  assert.equal(intradayPollMs(US_OPEN, 'US', at('2026-12-07T15:00:00Z')), INTRADAY_POLL_OPEN_MS)
  assert.equal(intradayPollMs(US_OPEN, 'US', at('2026-12-07T21:00:00Z')), INTRADAY_POLL_CLOSED_MS)
  assert.equal(intradayPollMs(undefined, 'US'), INTRADAY_POLL_CLOSED_MS)
  assert.ok(INTRADAY_POLL_CLOSED_MS > INTRADAY_POLL_OPEN_MS)
})

test('시간대 없는 마감 시각은 UTC 로 읽는다', () => {
  assert.equal(parseCloseTime('2026-12-07T21:00:00'), at('2026-12-07T21:00:00Z'))
  assert.equal(parseCloseTime('2026-12-07T21:00:00Z'), at('2026-12-07T21:00:00Z'))
  assert.ok(Number.isNaN(parseCloseTime(null)))
  assert.ok(Number.isNaN(parseCloseTime('')))
})

test('브리핑 종류 — 서버 kind 가 먼저, 없으면 파일 이름', () => {
  assert.equal(briefKindOf({ name: 'intraday_brief_US_20261207_1532.md' }), 'intraday')
  assert.equal(briefKindOf({ name: 'daily_brief_US_20261207_0702.md' }), 'daily')
  assert.equal(briefKindOf({ name: 'daily_brief_20261122_2352.md' }), 'daily')
  assert.equal(briefKindOf({ name: 'x.md', kind: 'intraday' }), 'intraday')
  assert.equal(briefKindOf({ name: 'intraday_brief_US_20261207_1532.md', kind: 'daily' }), 'daily')
  assert.equal(briefKindOf('intraday_brief_KR_20261207_0130.md'), 'intraday')
  assert.equal(briefKindOf(null), 'daily')
  assert.equal(briefKindOf(undefined), 'daily')
})

test('두 버튼·PDF 의 이름은 서로 다르다', () => {
  assert.notEqual(briefKindLabel('daily'), briefKindLabel('intraday'))
  assert.equal(briefKindLabel('daily'), '전날 브리핑')
  assert.equal(briefKindLabel('intraday'), '장중 브리핑')
  assert.equal(briefPdfKind('intraday'), 'intraday_brief')
  assert.equal(briefPdfKind('daily'), 'daily_brief')
})

test('저장된 진행 종류 — 모르는 값은 전날', () => {
  assert.equal(parseBriefKind('intraday'), 'intraday')
  assert.equal(parseBriefKind('daily'), 'daily')
  assert.equal(parseBriefKind(null), 'daily')
  assert.equal(parseBriefKind('weird'), 'daily')
})

test('이력 제목 — 서버 title 이 있으면 손대지 않고, 없는 장중 행만 파일 이름으로', () => {
  assert.equal(intradayFallbackTitle({ name: 'intraday_brief_US_20261207_1532.md', title: '장중 브리핑 (미국) — 2026년 12월 07일 (월) 10:32 ET' }), null)
  assert.equal(intradayFallbackTitle({ name: 'intraday_brief_US_20261207_1532.md' }), '장중 브리핑 · 2026.12.07 15:32')
  assert.equal(intradayFallbackTitle({ name: 'intraday_brief_US.md' }), '장중 브리핑')
  assert.equal(intradayFallbackTitle({ name: 'daily_brief_US_20261207_1532.md' }), null)
})

test('재사용 안내 — 서버 문장이 먼저, 없으면 기본 문장', () => {
  assert.equal(reusedNoteText('30분 안에 만든 장중 브리핑을 보여 드립니다.', '기본'), '30분 안에 만든 장중 브리핑을 보여 드립니다.')
  assert.equal(reusedNoteText(null, '기본'), '기본')
  assert.equal(reusedNoteText('  ', '기본'), '기본')
  assert.equal(reusedNoteText(undefined, '기본'), '기본')
})
