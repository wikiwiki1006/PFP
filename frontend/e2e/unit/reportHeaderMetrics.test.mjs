/**
 * '종목/산업 핵심 지표' 카드의 입력 — `lib/reportSections.ts` 의 `headerMetrics` (ISSUES Q-21).
 *
 * 산업 리포트 프롬프트는 `## HEADER` 에 `의견 · 12M수익률 · Bull · Bear` 를, 종목은
 * `투자의견 · 현재주가 · 시가총액 · Bull/Bear 목표주가` 를 `라벨: 값` 줄로 요구한다
 * (services/report_writer.py). 모델이 목록이나 표로 쓰면 카드가 통째로 비었다.
 * 섹션 순서·HEADER 복구 자체는 reportSections.test.mjs 가 잰다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { parseSectionList, headerMetrics } from '../../src/lib/reportSections.ts'

const INDUSTRY_RAW = [
  '# 조선·기계 — LENS CAPITAL RESEARCH',
  '**2026년 11월 23일 기준**',
  '',
  '## HEADER',
  '의견: OVERWEIGHT',
  '12M수익률: +14.2% [E]',
  'Bull: +28%',
  'Bear: −9%',
  '슬로건: 수주 잔고가 3년치를 넘었다',
  '벤치마크: KOSPI',
  '커버리지: 6개 기업',
  'KEY_HIGHLIGHT_1: 신조선가 지수 190pt',
  '',
  '## II. Executive Summary (투자요약)',
  '수주 호황이 이어지고 있다. 이 문단은 사십 자를 넘는 충분히 긴 본문이다.',
].join('\n')

test('industry HEADER from section_list feeds the card', () => {
  const header = parseSectionList(INDUSTRY_RAW).find(([k]) => k === 'header')?.[1]
  assert.ok(header, 'HEADER 섹션이 없다')
  const m = Object.fromEntries(headerMetrics(header))
  assert.equal(m['의견'], 'OVERWEIGHT')
  assert.equal(m['12M수익률'], '+14.2%')
  assert.equal(m['Bull'], '+28%')
  assert.equal(m['Bear'], '−9%')
})

test('bulleted bold labels', () => {
  assert.deepEqual(headerMetrics('- **투자의견**: BUY\n* **현재주가**: ₩71,900 [A]\n• 시가총액: ₩429.20조'), [
    ['투자의견', 'BUY'], ['현재주가', '₩71,900'], ['시가총액', '₩429.20조'],
  ])
})

test('a markdown table, skipping its head and separator rows', () => {
  const t = [
    '| 항목 | 값 |',
    '| --- | :---: |',
    '| **의견** | OVERWEIGHT |',
    '| 12M수익률 | +14.2% [E] |',
  ].join('\n')
  assert.deepEqual(headerMetrics(t), [['의견', 'OVERWEIGHT'], ['12M수익률', '+14.2%']])
})

test('a sentence with a colon is not a metric', () => {
  assert.deepEqual(headerMetrics('참고 사항으로 아래 수치는 모두 추정치이며 확정되지 않았습니다: 주의'), [])
})
