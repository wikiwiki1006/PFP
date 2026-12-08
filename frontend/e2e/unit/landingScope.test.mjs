/**
 * 공개 소개 페이지(`landing.html` → 빌드 뒤 `/`)와 둘러보기 문구가 없앤 기능을 광고하지 않는다 (2026-12-08).
 *
 * 운영자 결정 2026-12-08 — 투자자문업 위험 제거: 직접 시나리오는 산업·요인 설명만 하고(종목 입력·
 * '포트폴리오에서 불러오기'·종목별 영향·최종 판정 없음), 최적화에서도 '포트폴리오에서 불러오기' 를 없앴다.
 * seoContent·seoRoutes 는 고쳤는데 landing.html 이 빠져, 네이버가 먼저 읽는 `/` 에 "내 보유 종목 불러오기 ·
 * 넣은 종목마다 긍정·부정 · 손절 기준 · 자산 배분 비율 제안" 이 남아 있었다 (반박 리뷰).
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test, { describe } from 'node:test'
import { fileURLToPath } from 'node:url'

const FRONTEND = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const read = (f) => fs.readFileSync(path.join(FRONTEND, f), 'utf8')

function section(html, id) {
  const i = html.indexOf(`<section id="${id}"`)
  assert.ok(i >= 0, `#${id} 장면이 없다`)
  return html.slice(i, html.indexOf('</section>', i))
}

const GONE = [
  '보유 종목 불러오기', '보유 종목을 불러와', '포트폴리오에서 불러', '내 종목 그대로', '내 종목 기준',
  '내 종목에 미치는', '넣은 종목마다', '종목별 영향', '최종 판정', '투자 전략', '손절', '자산 배분',
  '긍정·중립·부정', '대표 종목', '9개 분석 항목', 'd-scenario-final', 'm-scenario-agents',
]

describe('소개 페이지', () => {
  const html = read('landing.html')

  test('시나리오·최적화 장면에 없앤 기능·종목 판정 문구가 없다', () => {
    for (const id of ['scenario', 'optimizer']) {
      const s = section(html, id)
      const left = GONE.filter((w) => s.includes(w))
      assert.deepEqual(left, [], `#${id}: ${left.join(', ')}`)
    }
  })

  test('시나리오 항목 목록은 직접 시나리오의 여섯 항목이다', () => {
    const s = section(html, 'scenario')
    const items = [...s.matchAll(/<li>([^<]+)<\/li>/g)].map((m) => m[1])
    assert.deepEqual(items, ['이벤트 분석', '역사적 유사 사례', '시장 반응 전망', '섹터 영향 분석', '현재 vs 과거 비교', '리스크 요인'])
  })

  test('장면의 글·화면·점 개수가 맞고, 쓰는 그림이 실제로 있다', () => {
    for (const id of ['scenario', 'optimizer']) {
      const s = section(html, id)
      const panels = (s.match(/<article class="panel/g) || []).length
      const shots = (s.match(/data-shot="/g) || []).length
      const dots = (s.match(/<ol class="scene__dots"[^>]*>(.*?)<\/ol>/) || ['', ''])[1].match(/<li>/g)?.length ?? 0
      assert.equal(shots, panels, `#${id} 화면 ${shots} ≠ 글 ${panels}`)
      assert.equal(dots, panels, `#${id} 점 ${dots} ≠ 글 ${panels}`)
      for (const m of s.matchAll(/src="(\/landing\/[^"]+)"/g)) {
        assert.ok(fs.existsSync(path.join(FRONTEND, 'public', m[1])), `${m[1]} 이 없다`)
      }
    }
  })
})

test('둘러보기의 시나리오 안내가 종목 입력을 말하지 않는다', () => {
  const src = read('src/lib/TourContext.tsx')
  const i = src.indexOf("route: '/macro'")
  assert.ok(i >= 0)
  const body = src.slice(i, src.indexOf('}', i))
  assert.doesNotMatch(body, /입력한 종목|종목에 어떤 영향|불러오기/)
})

test('잡 결과도 sessionStorage 복원과 같은 형식 검사를 지난다', () => {
  const src = read('src/pages/MacroScenario.tsx')
  const i = src.indexOf("pollQ.data.status === 'done'")
  assert.ok(i >= 0)
  const block = src.slice(i, src.indexOf('marketSession.set(SK_RESULT', i))
  assert.match(block, /isShowableDirectResult\(r\)/, '폴링 결과를 검사 없이 그린다')
  assert.match(src, /STALE_RESULT_NOTICE/)
})
