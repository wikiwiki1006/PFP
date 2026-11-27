/**
 * 이력 제목·모드·캐시 표시·PDF 파일 이름 — `lib/reportHistory.ts` (ISSUES Q-26).
 *
 * 2026-11-22 화면: 산업 리포트 이력이 `lens_industry_Shipbuilding_&_Machinery_20261122_2357.md`,
 * 브리핑이 `daily_brief_….md`, 매크로 모드가 `fast`/`standard` 로 보였고, 공유 캐시를
 * 재사용한 AMD 리포트(9초)에 아무 표시가 없었다. 미·한 브리핑 PDF 는 둘 다
 * `daily_brief_20261122_2352.pdf` 였다.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import {
  reportStamp, reportStampRaw, prettyReportName, historyRowTitle,
  macroModeLabel, ageLabel, sharedCacheNote, fileSafe, localDateStamp, pdfFileName,
} from '../../src/lib/reportHistory.ts'

const NAMES = { '005930.KS': '삼성전자', '000660.KS': 'SK하이닉스', '035420.KS': 'NAVER' }
const INDUSTRIES = [
  { id: 'shipbuilding', name_kr: '조선·기계', name_en: 'Shipbuilding & Machinery' },
  { id: 'semis', name_kr: '반도체', name_en: 'Semiconductors' },
]

describe('파일명 해석', () => {
  test('시각 조각', () => {
    assert.equal(reportStamp('daily_brief_20261122_2352.md'), '2026.11.22 23:52')
    assert.equal(reportStampRaw('lens_AAPL_20261122_2357.md'), '20261122_2357')
    assert.equal(reportStamp('macro_20261122_2352_금리_인상.json'), '2026.11.22 23:52')
    assert.equal(reportStamp('notes.md'), null)
  })

  test('브리핑은 날짜가 제목이다', () => {
    assert.equal(prettyReportName('daily_brief_20261122_2352.md'), '전날 브리핑 · 2026.11.22 23:52')
  })

  test('산업 리포트는 산업 목록의 한글 이름, 없으면 영문을 띄어 쓴다', () => {
    const f = 'lens_industry_Shipbuilding_&_Machinery_20261122_2357.md'
    assert.equal(prettyReportName(f, { industries: INDUSTRIES }), '조선·기계')
    assert.equal(prettyReportName(f), 'Shipbuilding & Machinery')
  })

  test('한국 종목 리포트는 종목명, 미국은 티커', () => {
    assert.equal(prettyReportName('lens_005930KS_20261122_2357.md', { names: NAMES }), '삼성전자')
    assert.equal(prettyReportName('lens_AAPL_20261122_2357.md'), 'AAPL')
    assert.equal(prettyReportName('lens_brkb_20261122_2357.md'), 'BRKB')
  })

  test('매크로는 이벤트 조각', () => {
    assert.equal(prettyReportName('macro_20261122_2352_한국은행_금리_인상.json'), '한국은행 금리 인상')
    assert.equal(prettyReportName('macro_20261122_2352_.json'), '매크로 시나리오')
  })

  test('파일명 모양이 아니면 확장자만 뗀다', () => {
    assert.equal(prettyReportName('something.md'), 'something')
  })
})

describe('이력 행 제목', () => {
  test('서버 title 이 먼저다', () => {
    assert.equal(
      historyRowTitle({ name: 'lens_005930KS_20261122_2357.md', title: '삼성전자 종목 리포트', ticker: '005930.KS' }, { names: NAMES }),
      '삼성전자 종목 리포트',
    )
  })

  test('title 이 비면 티커의 이름 → 파일명 해석', () => {
    assert.equal(historyRowTitle({ name: 'x.md', title: '  ', ticker: '000660.KS' }, { names: NAMES }), 'SK하이닉스')
    assert.equal(historyRowTitle({ name: 'lens_MSFT_20261122_2357.md', ticker: 'MSFT' }), 'MSFT')
    assert.equal(
      historyRowTitle({ name: 'lens_industry_Semiconductors_20261122_2357.md', ticker: null }, { industries: INDUSTRIES }),
      '반도체',
    )
  })
})

describe('매크로 모드', () => {
  test('한글로', () => {
    assert.equal(macroModeLabel('fast'), '빠름')
    assert.equal(macroModeLabel('standard'), '표준')
    assert.equal(macroModeLabel('full'), '전체')
  })
  test('비었으면 그리지 않고, 모르는 값은 그대로', () => {
    assert.equal(macroModeLabel(''), null)
    assert.equal(macroModeLabel(undefined), null)
    assert.equal(macroModeLabel('turbo'), 'turbo')
  })
})

describe('공유 캐시 표시', () => {
  const NOW = Date.parse('2026-11-23T08:00:00+09:00')

  test('경과 시간 문구', () => {
    assert.equal(ageLabel(0), '방금')
    assert.equal(ageLabel(0.5), '30분 전')
    assert.equal(ageLabel(3.9), '3시간 전')
    assert.equal(ageLabel(49), '2일 전')
    assert.equal(ageLabel(-1), '방금')
  })

  test('캐시가 아니면 null', () => {
    assert.equal(sharedCacheNote(null, NOW), null)
    assert.equal(sharedCacheNote({ from_cache: false, cached_at: '2026-11-22T14:53:00+09:00' }, NOW), null)
  })

  test('cached_at 에서 지금 다시 잰다 (cache_age_hours 는 잡 끝난 순간의 값)', () => {
    const r = { from_cache: true, cached_at: '2026-11-23T05:00:00+09:00', cache_age_hours: 0.1 }
    assert.equal(sharedCacheNote(r, NOW), '공유 캐시 · 3시간 전 생성')
  })

  test('cached_at 을 못 읽으면 cache_age_hours, 둘 다 없으면 사실만', () => {
    assert.equal(sharedCacheNote({ from_cache: true, cached_at: 'nope', cache_age_hours: 5.2 }, NOW), '공유 캐시 · 5시간 전 생성')
    assert.equal(sharedCacheNote({ from_cache: true }, NOW), '공유 캐시 · 이전에 생성된 리포트')
  })
})

describe('PDF 파일 이름', () => {
  test('시장이 들어간다 — 미·한 브리핑이 같은 이름이었다', () => {
    const us = pdfFileName('daily_brief', 'US', '20261122_2352')
    const kr = pdfFileName('daily_brief', 'KR', '20261122_2352')
    assert.equal(us, 'daily_brief_US_20261122_2352.pdf')
    assert.equal(kr, 'daily_brief_KR_20261122_2352.pdf')
    assert.notEqual(us, kr)
  })

  test('파일 이름에 못 쓰는 글자와 빈 조각을 뺀다', () => {
    assert.equal(pdfFileName('lens_industry', 'US', 'Shipbuilding & Machinery', '2026-11-22'),
      'lens_industry_US_Shipbuilding_Machinery_2026-11-22.pdf')
    assert.equal(pdfFileName('lens', 'KR', 'KT&G', null, ''), 'lens_KR_KT_G.pdf')
    assert.equal(fileSafe(' a/b:c '), 'a_b_c')
  })

  test('날짜는 로컬 날짜다 (toISOString 은 UTC)', () => {
    const d = new Date(2026, 10, 23, 0, 30)   // 로컬 2026-11-23 00:30
    assert.equal(localDateStamp(d), '2026-11-23')
  })
})
