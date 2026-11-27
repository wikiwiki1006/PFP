/**
 * 리포트 자동 검사 경고 · 산업 PDF 이름 — `lib/reportHistory.ts` (QA 2026-11-25).
 *
 * 2026-11-25 화면: 서버는 고쳐 쓴 뒤에도 남은 규칙 위반(`quality_warnings`)과 본문 끝
 * 경고 블록을 보냈는데, 화면이 그 값을 읽지 않아 경고가 기본으로 접힌 마지막 섹션(X)
 * 끝의 인용문으로만 있었다 — SK하이닉스 리포트의 결론 목표주가가 HEADER 와 달랐는데도
 * 정상 리포트처럼 보였다. 이력에서 연 리포트는 본문만 받으므로 블록을 원문에서 찾는다.
 *
 * 산업 리포트 PDF 는 내부 id 로 `lens_industry_KR_kr_shipbuilding_2026-11-25.pdf` 였다.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import {
  QUALITY_WARNING_MARKER, qualityWarningsFromRaw, reportQualityWarnings,
  industryLabel, pdfFileName,
} from '../../src/lib/reportHistory.ts'

// backend `report_writer._quality_warning_block` 이 붙이는 모양 그대로 (본문 끝, 고지 앞)
const W1 = "'X. 종합 결론' 의 Bull 목표주가(₩3,500,000)가 HEADER(₩2,800,000)와 다릅니다."
const W2 = "'X. 종합 결론' 의 Bear 목표주가(₩1,050,000)가 HEADER(₩900,000)와 다릅니다."
const BLOCK = [
  `> **${QUALITY_WARNING_MARKER}** 자동 검사에서 아래 문제가 남았습니다. 해당 수치·서술은 그대로 믿지 마세요.`,
  `> - ${W1}`,
  `> - ${W2}`,
].join('\n')
const RAW = [
  '## HEADER', '현재주가: ₩1,500,000', '',
  '## X. 종합 결론 (Conclusion)', '결론 본문', '',
  BLOCK, '',
  '---', '본 서비스 운영자는 금융투자업자가 아니며 …',
].join('\n')

describe('본문의 경고 블록', () => {
  test('표지는 백엔드와 같은 문자열', () => {
    assert.equal(QUALITY_WARNING_MARKER, '[자동 검사 경고]')
  })

  test('블록의 경고 문장을 순서대로 꺼낸다 — 고지 줄은 섞이지 않는다', () => {
    assert.deepEqual(qualityWarningsFromRaw(RAW), [W1, W2])
  })

  test('CRLF 본문 · 들여쓴 인용 · `*` 목록도 읽는다', () => {
    const crlf = RAW.replace(/\n/g, '\r\n')
    assert.deepEqual(qualityWarningsFromRaw(crlf), [W1, W2])
    const alt = `본문\n\n  > **${QUALITY_WARNING_MARKER}** 머리\n  >\n  > * ${W1}\n`
    assert.deepEqual(qualityWarningsFromRaw(alt), [W1])
  })

  test('블록이 없으면 빈 목록 — 본문의 일반 인용문은 경고가 아니다', () => {
    assert.deepEqual(qualityWarningsFromRaw('## X. 결론\n> - 인용된 애널리스트 의견\n'), [])
    assert.deepEqual(qualityWarningsFromRaw(''), [])
    assert.deepEqual(qualityWarningsFromRaw(null), [])
    assert.deepEqual(qualityWarningsFromRaw(undefined), [])
  })

  test('블록이 끝난 뒤의 인용 목록은 경고가 아니다', () => {
    const raw = `${BLOCK}\n\n다음 문단\n> - 다른 인용\n`
    assert.deepEqual(qualityWarningsFromRaw(raw), [W1, W2])
  })
})

describe('화면에 띄울 경고', () => {
  test('서버의 quality_warnings 가 먼저다 (새로 만든 결과·공용 캐시)', () => {
    assert.deepEqual(reportQualityWarnings({ quality_warnings: ['A', ' B '], raw: RAW }), ['A', 'B'])
  })

  test('서버가 빈 목록이고 본문에도 블록이 없으면 경고 없음', () => {
    assert.deepEqual(reportQualityWarnings({ quality_warnings: [], raw: '## X\n결론' }), [])
  })

  test('필드가 없거나 null(이력 본문·검사 전 저장본)이면 본문의 블록을 읽는다', () => {
    assert.deepEqual(reportQualityWarnings({ raw: RAW }), [W1, W2])
    assert.deepEqual(reportQualityWarnings({ quality_warnings: null, raw: RAW }), [W1, W2])
  })

  test('경고를 숨기는 쪽으로 틀리지 않는다 — 빈 목록이어도 본문에 블록이 있으면 보인다', () => {
    assert.deepEqual(reportQualityWarnings({ quality_warnings: [], raw: RAW }), [W1, W2])
  })

  test('문자열이 아닌 항목·빈 문자열은 버린다', () => {
    assert.deepEqual(reportQualityWarnings({ quality_warnings: ['A', 3, null, '', '  '] }), ['A'])
  })

  test('결과가 없으면 빈 목록', () => {
    assert.deepEqual(reportQualityWarnings(null), [])
    assert.deepEqual(reportQualityWarnings(undefined), [])
  })
})

describe('산업 리포트 이름', () => {
  test('한글 → 영문 → id 순', () => {
    assert.equal(industryLabel({ industry_id: 'kr_shipbuilding', industry_name_kr: '조선', industry_name_en: 'Shipbuilding' }), '조선')
    assert.equal(industryLabel({ industry_id: 'kr_shipbuilding', industry_name_kr: '', industry_name_en: 'Shipbuilding' }), 'Shipbuilding')
    assert.equal(industryLabel({ industry_id: 'kr_shipbuilding' }), 'kr_shipbuilding')
    assert.equal(industryLabel(null), '산업')
  })

  test('PDF 파일 이름에 내부 id 가 아니라 산업 이름이 들어간다', () => {
    const r = { industry_id: 'kr_shipbuilding', industry_name_kr: '조선', industry_name_en: 'Shipbuilding' }
    assert.equal(pdfFileName('lens_industry', 'KR', industryLabel(r), '2026-11-25'),
      'lens_industry_KR_조선_2026-11-25.pdf')
    const us = { industry_id: 'semis', industry_name_kr: '반도체 & 장비', industry_name_en: 'Semiconductors' }
    assert.equal(pdfFileName('lens_industry', 'US', industryLabel(us), '2026-11-25'),
      'lens_industry_US_반도체_장비_2026-11-25.pdf')
  })
})
