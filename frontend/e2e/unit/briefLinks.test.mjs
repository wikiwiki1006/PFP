/**
 * 전날 브리핑의 뉴스 링크 — `lib/briefLinks.ts` · `lib/pdfLinks.ts` (운영자 요청 2026-11-30).
 *
 * 서버가 인용한 헤드라인을 수집한 기사 URL 로 링크한다 (`daily_report.link_cited_news`).
 * 화면은 그 본문을 한 번 더 거른다: 눌리는 것은 http(s) 절대 주소뿐이고 새 탭
 * (`rel=noopener noreferrer`)으로 연다. 렌더는 실제 react-markdown 으로 해 본다.
 *
 * PDF 는 이미지라 링크가 없다 — 캡처 직전 링크 상자를 재어 jsPDF 링크 주석으로 얹는다.
 * 그 좌표 변환(CSS px → 캔버스 → 페이지 mm, 페이지 경계 분할)을 여기서 검사한다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test, { describe } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import Markdown from 'react-markdown'

import {
  BRIEF_MD_COMPONENTS, EXTERNAL_LINK_REL, briefUrlTransform, safeExternalHref,
} from '../../src/lib/briefLinks.ts'
import { PDF_LINK_COLOR, inkBand, isLinkInk, pdfLinkBoxes } from '../../src/lib/pdfLinks.ts'

const render = md => renderToStaticMarkup(
  createElement(Markdown, { components: BRIEF_MD_COMPONENTS, urlTransform: briefUrlTransform }, md))

const hrefs = html => [...html.matchAll(/<a [^>]*href="([^"]*)"/g)].map(m => m[1])

describe('safeExternalHref', () => {
  test('http(s) 절대 주소만 통과', () => {
    assert.equal(safeExternalHref('https://www.reuters.com/a'), 'https://www.reuters.com/a')
    assert.equal(safeExternalHref('http://x.example/b?c=1'), 'http://x.example/b?c=1')
    assert.equal(safeExternalHref('https://a.example/2026%281125%29'), 'https://a.example/2026%281125%29')
  })

  for (const bad of [
    'javascript:alert(1)', 'JaVaScRiPt:alert(1)', '  javascript:alert(1)', 'java\nscript:alert(1)',
    'java\tscript:alert(1)', 'data:text/html,<script>alert(1)</script>', 'vbscript:x',
    'mailto:a@b.c', 'tel:123', 'file:///etc/passwd', '/api/portfolio', '//evil.example/x',
    'evil.example', '', null, undefined, 42, 'https://', 'https://a b.example/',
  ]) {
    test(`거부: ${JSON.stringify(bad)}`, () => assert.equal(safeExternalHref(bad), null))
  }
})

describe('브리핑 마크다운 렌더', () => {
  test('기사 링크는 새 탭 + noopener noreferrer', () => {
    const html = render('- "[Nvidia guides above estimates](https://www.reuters.com/nvda-q3)" (Reuters)')
    assert.match(html, /<a href="https:\/\/www\.reuters\.com\/nvda-q3" target="_blank" rel="noopener noreferrer"/)
    assert.equal(EXTERNAL_LINK_REL, 'noopener noreferrer')
    assert.match(html, />Nvidia guides above estimates<\/a>/)
  })

  test('위험한 링크는 눌리지 않는 글자로 남는다', () => {
    const html = render([
      '[a](javascript:alert(1))', '[b](JAVASCRIPT:alert(1))', '[c](data:text/html,x)',
      '[d](/api/portfolio)', '[e](mailto:x@y.z)', '<javascript:alert(1)>', '[f](vbscript:x)',
    ].join(' · '))
    assert.deepEqual(hrefs(html), [])
    assert.doesNotMatch(html, /href="(javascript|data|vbscript|mailto)/i)
    for (const t of ['a', 'b', 'c', 'd', 'e', 'f']) assert.match(html, new RegExp(`<span>${t}</span>`))
  })

  test('이미지는 그리지 않는다 (대체 글자만)', () => {
    const html = render('![추적](https://tracker.example/p.gif)')
    assert.doesNotMatch(html, /<img/)
    assert.match(html, /추적/)
  })

  test('서버가 만든 꼴 — [단독] 이스케이프·괄호 인코딩 주소가 링크 하나로 읽힌다', () => {
    // backend/tests/test_brief_news_links.py::test_brackets_in_title_and_parens_in_url_survive 의 출력
    const md = '  - "[\\[단독\\] 삼성 "HBM4 공급" 확대](https://www.hankyung.com/article/2026%281125%29?a=1&b=2)" (한국경제 / 11/25 11:00 KST)'
    const html = render(md)
    assert.deepEqual(hrefs(html), ['https://www.hankyung.com/article/2026%281125%29?a=1&amp;b=2'])
    assert.match(html, />\[단독\] 삼성 &quot;HBM4 공급&quot; 확대<\/a>/)
  })

  test('링크가 없는 옛 브리핑은 그대로 그린다', () => {
    const html = render('* **주요 관련 뉴스:**\n  - "Apple Stock Has 3 Things" (24/7 Wall Street / 11/24)')
    assert.deepEqual(hrefs(html), [])
    assert.match(html, /Apple Stock Has 3 Things/)
  })

  test('브리핑 패널이 이 규칙으로 렌더한다', () => {
    const src = readFileSync(new URL('../../src/pages/AlphaTerminal.tsx', import.meta.url), 'utf8')
    const brief = src.slice(src.indexOf('function DailyBriefPanel'))
    assert.match(brief, /<ReactMarkdown[^>]*components=\{BRIEF_MD_COMPONENTS\}[^>]*urlTransform=\{briefUrlTransform\}/)
  })
})

describe('PDF 링크 상자 (pdfLinkBoxes)', () => {
  // A4 210mm 폭 · 캡처 폭 800 CSS px · scale 2 → 캔버스 1600px, 1mm = 1600/210 px
  const pageW = 210, pageH = 297
  const cssToCanvas = 2
  const pxPerMm = 1600 / pageW
  const slicePx = pageH * pxPerMm
  const opts = { cssToCanvas, pxPerMm, slicePx, pageCount: 3 }
  const close = (a, b) => Math.abs(a - b) < 1e-6

  test('첫 페이지 상자는 CSS px × scale ÷ pxPerMm', () => {
    const [b] = pdfLinkBoxes([{ url: 'https://a.example/', rects: [{ left: 40, top: 100, width: 200, height: 20 }] }], opts)
    assert.equal(b.page, 0)
    assert.ok(close(b.x, 40 * 2 / pxPerMm) && close(b.y, 100 * 2 / pxPerMm))
    assert.ok(close(b.w, 200 * 2 / pxPerMm) && close(b.h, 20 * 2 / pxPerMm))
    assert.ok(close(b.x, 40 * pageW / 800))       // = 800px 폭이 210mm 에 맞는다
  })

  test('둘째 페이지 상자는 그 페이지 위에서부터 잰다', () => {
    const topCss = slicePx / 2 + 30                 // 캔버스 slicePx + 60
    const [b] = pdfLinkBoxes([{ url: 'u', rects: [{ left: 0, top: topCss, width: 10, height: 10 }] }], opts)
    assert.equal(b.page, 1)
    assert.ok(close(b.y, 60 / pxPerMm))
  })

  test('페이지 경계에 걸친 상자는 두 페이지로 나뉜다', () => {
    const topCss = slicePx / 2 - 5                  // 경계 위 10 캔버스 px 부터 20px 높이
    const got = pdfLinkBoxes([{ url: 'u', rects: [{ left: 0, top: topCss, width: 10, height: 10 }] }], opts)
    assert.deepEqual(got.map(b => b.page), [0, 1])
    assert.ok(close(got[0].y + got[0].h, pageH))
    assert.ok(close(got[1].y, 0) && close(got[0].h + got[1].h, 20 / pxPerMm))
  })

  test('만든 페이지 밖·크기 0 상자는 버린다', () => {
    const got = pdfLinkBoxes([{ url: 'u', rects: [
      { left: 0, top: slicePx * 3, width: 10, height: 10 },   // 4번째 페이지 — 없다
      { left: 0, top: 10, width: 0, height: 10 },
    ] }], opts)
    assert.deepEqual(got, [])
    assert.deepEqual(pdfLinkBoxes([], { ...opts, pxPerMm: 0 }), [])
  })
})

describe('PDF 링크 상자를 그려진 글자에 맞춘다 (inkBand)', () => {
  // 실측(2026-11-30): html2canvas 가 링크 글자를 DOM 상자보다 약 7 CSS px(캔버스 14px) 아래에
  // 그려 링크 상자가 글자 위 절반에 걸렸다. 상자는 그려진 링크색 띠로 옮긴다.
  const rowsWith = (len, bands) => Array.from({ length: len }, (_, y) =>
    bands.some(([a, b]) => y >= a && y < b) ? 30 : 0)

  test('아래로 밀려 그려진 글자 띠를 고른다', () => {
    // 검색 영역 0..90, 원래 상자 30..59, 글자는 44..73 에 그려졌다
    assert.deepEqual(inkBand(rowsWith(90, [[44, 74]]), { top: 30, bottom: 59 }), { top: 44, bottom: 74 })
  })

  test('줄바꿈된 링크의 이웃 줄 띠와 헷갈리지 않는다', () => {
    // 윗줄(같은 링크) 0..16, 이 줄 44..74, 아랫줄 92..120 — 원래 상자와 겹치는 것은 가운데뿐
    const rows = rowsWith(130, [[0, 16], [44, 74], [92, 120]])
    assert.deepEqual(inkBand(rows, { top: 30, bottom: 59 }), { top: 44, bottom: 74 })
  })

  test('겹치는 띠가 없으면 가장 가까운 띠, 글자가 없으면 null', () => {
    assert.deepEqual(inkBand(rowsWith(120, [[70, 90], [5, 10]]), { top: 30, bottom: 50 }), { top: 5, bottom: 10 })
    assert.equal(inkBand(rowsWith(50, []), { top: 10, bottom: 20 }), null)
  })

  test('띠 안의 작은 틈(글자 사이 빈 줄)은 하나로 잇는다', () => {
    assert.deepEqual(inkBand(rowsWith(60, [[20, 30], [32, 40]]), { top: 20, bottom: 40 }), { top: 20, bottom: 40 })
  })

  test('링크 색 판정 — 링크 색·옅은 안티앨리어싱은 잉크, 본문 검정·흰 바탕·머리글 남색은 아니다', () => {
    const hex = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16))
    assert.ok(isLinkInk(...hex(PDF_LINK_COLOR)))
    assert.ok(isLinkInk(120, 150, 235))           // 흰 바탕과 섞인 가장자리
    assert.ok(!isLinkInk(17, 24, 39))             // 본문 #111827
    assert.ok(!isLinkInk(255, 255, 255))
    assert.ok(!isLinkInk(15, 32, 68))             // 머리글 #0f2044
  })
})
