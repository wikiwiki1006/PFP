/**
 * 리포트 섹션 파서 — `lib/reportSections.ts` (ISSUES Q-20 · Q-21).
 *
 * 2026-11-22 화면: 섹션이 viii, vi, vii, ix … 순으로 나왔고(JSONB 가 객체 키를
 * 재정렬), '종목 핵심 지표' 카드는 `**기준일` 타일 하나였다(제목 블록이 header 를
 * 차지해 진짜 `## HEADER` 가 버려짐). 심층 리포트 두 번째 묶음의 제목
 * `## 기업분석 보고서 (섹션 VI–X)` 도 섹션이 됐다.
 *
 * 같은 규칙이 백엔드 `report_writer.section_list` 에 있다
 * (backend/tests/test_report_sections.py).
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { parseSectionList, headerMetrics } from '../../src/lib/reportSections.ts'

const RAW = [
  '# THE COCA-COLA COMPANY (KO) — LENS CAPITAL RESEARCH',
  '**2026년 11월 23일 기준 | NYSE: KO**',
  '',
  '---',
  '',
  '## HEADER',
  '',
  '```',
  '투자의견:     BUY',
  '현재주가:     $96.99 [A]',
  'Bull 목표주가: $112.00',
  '```',
  '',
  '## II. 투자의견 요약 (Executive Summary)',
  'Bull 과 Bear 의 근거를 비교한다. 이 문단은 사십 자를 넘는 본문이다.',
  '## III. 기업 개요 (Company Overview)',
  '코카콜라는 1886년 애틀랜타에서 창업했다. 이 문단도 충분히 길다.',
  '# THE COCA-COLA COMPANY (KO) — LENS CAPITAL RESEARCH',
  '## 기업분석 보고서 (섹션 VI–X)',
  '---',
  '## VI. 재무제표 & KPI 분석 (Financials)',
  '매출과 영업이익의 추이를 표로 정리한다. 이 문단도 충분히 길다.',
  '## X. 종합 결론 (Conclusion)',
  '결론.',
].join('\n')

test('sections come out in the order they were written', () => {
  const keys = parseSectionList(RAW).map(([k]) => k)
  assert.deepEqual(keys, [
    'header',
    'II._투자의견_요약_(Executive_Summary)',
    'III._기업_개요_(Company_Overview)',
    'VI._재무제표_&_KPI_분석_(Financials)',
    'X._종합_결론_(Conclusion)',
  ])
})

test('the title block does not steal the HEADER section', () => {
  const header = parseSectionList(RAW).find(([k]) => k === 'header')?.[1] ?? ''
  assert.match(header, /투자의견:\s+BUY/)
  assert.doesNotMatch(header, /기준/)
})

test('a short numbered section is kept even if its body is short', () => {
  const x = parseSectionList(RAW).find(([k]) => k.startsWith('X.'))
  assert.ok(x, 'X. 종합 결론 was dropped as a fragment')
})

test('header metrics skip fences and evidence tags', () => {
  const header = parseSectionList(RAW).find(([k]) => k === 'header')[1]
  assert.deepEqual(headerMetrics(header), [
    ['투자의견', 'BUY'], ['현재주가', '$96.99'], ['Bull 목표주가', '$112.00'],
  ])
})
