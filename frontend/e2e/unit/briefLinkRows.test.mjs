/**
 * 전날 브리핑 — 링크로 시작하는 목록 줄 표식 (`lib/briefLinks.ts` 의 `brief-link-item`).
 *
 * 휴대폰에서 '주요 관련 뉴스' 링크가 높이 16~34px 로 붙어 있어 옆 기사를 잘못 누르기 쉬웠다
 * (모바일 검증 2026-11-30). 그 줄에만 표식을 붙이고 AlphaTerminal 의 `.brief-md` 스타일이 줄 전체를
 * 누르는 자리로 만든다. 본문 문장 속 링크 줄에는 붙지 않아야 한다. 렌더는 실제 react-markdown 으로 한다.
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test, { describe } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import Markdown from 'react-markdown'

import { BRIEF_LINK_ITEM_CLASS, BRIEF_MD_COMPONENTS, briefUrlTransform } from '../../src/lib/briefLinks.ts'

const render = md => renderToStaticMarkup(
  createElement(Markdown, { components: BRIEF_MD_COMPONENTS, urlTransform: briefUrlTransform }, md))
const items = html => [...html.matchAll(/<li( class="([^"]*)")?>/g)].map(m => m[2] ?? '')

describe('brief-link-item', () => {
  test('서버가 만든 뉴스 줄 — 따옴표 뒤 링크로 시작하면 표식', () => {
    const html = render('* **주요 관련 뉴스:**\n  - "[삼성 HBM 확대](https://a.example/1)" (한국경제 / 11/25 11:00 KST)\n  - "[SK 하이닉스](https://a.example/2)" (매경 / 11/25)')
    assert.deepEqual(items(html), ['', BRIEF_LINK_ITEM_CLASS, BRIEF_LINK_ITEM_CLASS])
  })

  test('링크로 바로 시작하는 줄과 느슨한 목록(<li><p>)도', () => {
    assert.deepEqual(items(render('- [기사](https://a.example/1) (출처)')), [BRIEF_LINK_ITEM_CLASS])
    assert.deepEqual(items(render('- "[기사 1](https://a.example/1)"\n\n- "[기사 2](https://a.example/2)"')),
      [BRIEF_LINK_ITEM_CLASS, BRIEF_LINK_ITEM_CLASS])
  })

  test('문장 속 인라인 링크·링크 없는 줄에는 붙이지 않는다', () => {
    assert.deepEqual(items(render('- 외국인 순매수가 [기사](https://a.example/1) 에 따르면 늘었다')), [''])
    assert.deepEqual(items(render('- "Apple Stock Has 3 Things" (24/7 Wall Street / 11/24)')), [''])
    assert.deepEqual(items(render('- **핵심:** "[기사](https://a.example/1)"')), [''])
  })

  test('터미널 스타일이 휴대폰에서만 줄 전체를 누르는 자리로 만든다', () => {
    const src = readFileSync(new URL('../../src/pages/AlphaTerminal.tsx', import.meta.url), 'utf8')
    const css = src.slice(src.indexOf('@media (max-width: 767px)'))
    assert.match(css, /li\.brief-link-item \{[^}]*position:relative/)
    assert.match(css, /li\.brief-link-item > a:only-of-type::after[^{]*\{[^}]*position:absolute; inset:0/)
  })
})
