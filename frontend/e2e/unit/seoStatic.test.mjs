/**
 * 검색 로봇이 읽는 정적 HTML — scripts/postbuild.mjs 의 결과물 (2026-12-04 검색 최적화).
 *
 * 앱 주소 7개(/terminal … /terms)의 HTML 은 본문이 `<div id="root"></div>` 하나뿐이라, 자바스크립트를
 * 나중에 실행하는 네이버의 첫 수집에서 빈 문서로 읽혔다. 없는 주소는 홈 canonical 을 단 빈 셸을
 * 200 으로 받았다(소프트 404). 여기서는
 *   · postbuild 를 **가짜 dist** 에 실제로 돌려 경로마다 h1 하나·자기 canonical·구조화 데이터·정적 본문·
 *     화면 링크가 들어가는지, app.html·404.html 이 noindex 인지 본다 (dist 를 빌드하지 않아도 돈다).
 *   · 정적 본문의 h1 이 앱 화면의 h1 과 같은지, 화면마다 h1 이 하나인지 소스로 본다.
 *   · firebase.json 이 없는 주소를 앱 셸로 돌리지 않는지, 앱의 모든 라우트가 여전히 열리는지 본다.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test, { before, after, describe } from 'node:test'
import { fileURLToPath } from 'node:url'

import { setMeta, setNoindex, injectRoot, addAssets, chunkAssets, pageReport } from '../../scripts/seoHtml.mjs'
import { postbuild, PAGE_SOURCE } from '../../scripts/postbuild.mjs'
import { ROUTE_META, SITE_URL, SITE_NAME, HOME_TITLE, APP_NAV } from '../../src/lib/seoRoutes.ts'
import { ROUTE_CONTENT } from '../../src/lib/seoContent.ts'

const FRONTEND = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const src = (f) => fs.readFileSync(path.join(FRONTEND, f), 'utf8')

describe('HTML 고치기 함수', () => {
  const shell = '<html><head>\n<meta name="viewport" content="x" />\n<title>t</title>\n<meta name="description" content="d" />\n'
    + '<link rel="canonical" href="https://a/" />\n<meta property="og:title" content="t" />\n<meta property="og:description" content="d" />\n'
    + '<meta property="og:url" content="https://a/" />\n<meta name="twitter:title" content="t" />\n<meta name="twitter:description" content="d" />\n'
    + '  </head><body>\n<div id="root"></div>\n</body></html>'

  test('url 이 null 이면 canonical·og:url 을 뺀다 (noindex 페이지가 대표 주소를 가리키지 않게)', () => {
    const h = setMeta(shell, { title: 'A & B', description: '"x"', url: null })
    assert.equal(pageReport(h).canonical, null)
    assert.ok(!h.includes('og:url'))
    assert.ok(h.includes('<title>A &amp; B</title>'))
  })
  test('noindex 를 넣는다', () => {
    assert.equal(pageReport(setNoindex(shell)).robots, 'noindex')
  })
  test('고칠 자리가 없으면 조용히 지나가지 않는다', () => {
    assert.throws(() => injectRoot('<div id="root">x</div>', 'y'))
    assert.throws(() => setMeta('<html></html>', { title: 'a', description: 'b', url: 'c' }))
  })
  test('본문의 $ 문자를 치환 패턴으로 읽지 않는다', () => {
    assert.ok(injectRoot(shell, '<p>$231.45 $&</p>').includes('<p>$231.45 $&</p>'))
  })
  test('화면 묶음은 정적 import 를 따라가고 셸이 이미 부르는 파일은 뺀다', () => {
    const m = {
      'src/pages/A.tsx': { file: 'assets/A-1.js', imports: ['_x.js', '_shared.js'], css: ['assets/A-1.css'] },
      '_x.js': { file: 'assets/x-1.js', imports: ['_shared.js'] },
      '_shared.js': { file: 'assets/shared-1.js' },
    }
    assert.deepEqual(chunkAssets(m, 'src/pages/A.tsx', new Set(['assets/shared-1.js'])),
      { js: ['assets/A-1.js', 'assets/x-1.js'], css: ['assets/A-1.css'] })
    const h = addAssets(shell, { js: ['assets/A-1.js'], css: [] })
    assert.ok(h.includes('<link rel="modulepreload" crossorigin href="/assets/A-1.js">\n  </head>'))
  })
})

describe('제목·설명·본문 원본', () => {
  test('제목은 사이트 이름 표기 하나로 끝난다', () => {
    assert.equal(SITE_NAME, 'ZOOPZOOP(줍줍)')
    for (const r of ROUTE_META) assert.ok(r.title.endsWith(` | ${SITE_NAME}`), r.path)
    assert.ok(HOME_TITLE.startsWith(SITE_NAME))
  })
  test('설명은 80자 안 (네이버 사이트 간단 체크의 권장치)', () => {
    for (const r of ROUTE_META) assert.ok([...r.description].length <= 80, `${r.path}: ${[...r.description].length}자`)
  })
  test('앱 화면마다 정적 본문이 있다', () => {
    for (const n of APP_NAV) assert.ok(ROUTE_CONTENT.some((c) => c.path === n.path), n.path)
    for (const p of Object.keys(PAGE_SOURCE)) assert.ok(APP_NAV.some((n) => n.path === p), p)
  })
  test('정적 본문의 h1 은 앱 화면의 h1 과 같고, 화면마다 h1 은 하나다', () => {
    for (const c of ROUTE_CONTENT) {
      const tsx = src(PAGE_SOURCE[c.path])
      // 마크다운을 HTML 로 바꾸는 문자열('<h1>$1</h1>')은 세지 않는다 — JSX 의 h1 만.
      const h1s = [...tsx.matchAll(/<h1 className="[^"]*">([^<{]+)<\/h1>/g)].map((m) => m[1].trim())
      assert.equal(h1s.length, 1, `${PAGE_SOURCE[c.path]} 의 h1: ${JSON.stringify(h1s)}`)
      assert.equal(h1s[0], c.h1, c.path)
    }
  })
})

describe('firebase.json — 없는 주소는 진짜 404', () => {
  const fb = JSON.parse(src('../firebase.json')).hosting
  test('모든 주소를 앱 셸로 돌리는 규칙이 없다', () => {
    assert.ok(!fb.rewrites.some((r) => r.source === '**'), JSON.stringify(fb.rewrites))
    assert.ok(fb.rewrites.some((r) => r.source === '/api/**' && r.run?.serviceId === 'pfp-backend'))
    assert.ok(fb.rewrites.some((r) => r.source === '/auth/**' && r.destination === '/app.html'))
    assert.equal(fb.cleanUrls, true)
    assert.equal(fb.trailingSlash, false)
  })
  test('1년 캐시는 해시가 붙은 파일 이름에만', () => {
    const imm = fb.headers.filter((h) => h.headers.some((x) => /immutable/.test(x.value)))
    assert.deepEqual(imm.map((h) => h.source), ['/assets/*-*'])
  })
  test('앱의 라우트는 전부 열린다 (정적 파일 · /auth 리라이트 · 404 화면)', () => {
    const app = src('src/App.tsx')
    const paths = [...app.matchAll(/<Route\s+(?:index\s+)?path="([^"]+)"/g)].map((m) => m[1])
    assert.ok(paths.length >= 8, JSON.stringify(paths))
    for (const p of paths) {
      if (p === '*' || p === '/') continue
      if (p.startsWith('/auth/')) continue // firebase.json 의 /auth/** → /app.html
      assert.ok(ROUTE_META.some((r) => r.path === `/${p}`), `App.tsx 의 ${p} 에 맞는 dist/${p}.html 이 없다 (seoRoutes.ts)`)
    }
    assert.ok(paths.includes('*'), '없는 주소 화면(path="*")이 없다')
  })
})

describe('postbuild 결과물 (가짜 dist)', () => {
  let dist
  const pages = {}
  before(async () => {
    dist = fs.mkdtempSync(path.join(os.tmpdir(), 'pfp-seo-test-'))
    fs.mkdirSync(path.join(dist, 'assets'))
    fs.mkdirSync(path.join(dist, '.vite'))
    // 앱 셸 = 소스 index.html 에 Vite 가 넣는 것처럼 진입 스크립트를 head 로
    const app = src('index.html')
      .replace(/\s*<script type="module" src="\/src\/main.tsx"><\/script>/, '')
      .replace('</head>', '  <script type="module" crossorigin src="/assets/app-AAAAAAAA.js"></script>\n    <link rel="modulepreload" crossorigin href="/assets/react-AAAAAAAA.js">\n  </head>')
    fs.writeFileSync(path.join(dist, 'index.html'), app)
    fs.writeFileSync(path.join(dist, 'landing.html'), src('landing.html'))
    const manifest = { 'index.html': { file: 'assets/app-AAAAAAAA.js', imports: ['_react.js'] }, '_react.js': { file: 'assets/react-AAAAAAAA.js' } }
    for (const [p, key] of Object.entries(PAGE_SOURCE)) {
      const name = path.basename(key, '.tsx')
      manifest[key] = { file: `assets/${name}-BBBBBBBB.js`, imports: ['_react.js'] }
    }
    fs.writeFileSync(path.join(dist, '.vite', 'manifest.json'), JSON.stringify(manifest))
    for (const c of Object.values(manifest)) fs.writeFileSync(path.join(dist, c.file), '')
    fs.copyFileSync(path.join(FRONTEND, 'public', 'sitemap.xml'), path.join(dist, 'sitemap.xml'))
    fs.copyFileSync(path.join(FRONTEND, 'public', 'favicon.ico'), path.join(dist, 'favicon.ico'))
    await postbuild(dist, { log: () => {} })
    for (const f of fs.readdirSync(dist)) if (f.endsWith('.html')) pages[f] = pageReport(fs.readFileSync(path.join(dist, f), 'utf8'))
  })
  after(() => { if (dist) fs.rmSync(dist, { recursive: true, force: true }) })

  test('경로마다 h1 하나 · 자기 canonical · 구조화 데이터 · 정적 본문 · 화면 링크', () => {
    for (const r of ROUTE_META) {
      const f = `${r.path.slice(1)}.html`
      const p = pages[f]
      assert.ok(p, `${f} 가 없다`)
      assert.equal(p.h1s.length, 1, `${f}: ${JSON.stringify(p.h1s)}`)
      assert.equal(p.canonical, `${SITE_URL}${r.path}`, f)
      assert.equal(p.title, r.title.replace(/&/g, '&amp;'), f)
      assert.equal(p.robots, null, f)
      assert.ok(p.jsonLd.some((j) => j['@type'] === 'WebApplication' && j.name === SITE_NAME), f)
      assert.ok(p.rootText.length >= 300, `${f} 본문 ${p.rootText.length}자`)
      for (const n of APP_NAV) assert.ok(p.rootLinks.includes(n.path), `${f} → ${n.path}`)
      assert.ok(p.rootLinks.includes('/'), `${f} → /`)
    }
  })
  test('화면 본문은 seoContent 의 문장 그대로 (사람이 보는 것과 같은 사실)', () => {
    for (const c of ROUTE_CONTENT) {
      const p = pages[`${c.path.slice(1)}.html`]
      assert.equal(p.h1s[0], c.h1)
      for (const para of c.intro) assert.ok(p.rootText.includes(para.replace(/\s+/g, ' ')), `${c.path}: ${para.slice(0, 20)}`)
    }
  })
  test('정책 문서는 앱과 같은 컴포넌트로 전문을 그린다', () => {
    assert.equal(pages['privacy.html'].h1s[0], '개인정보 처리방침')
    assert.equal(pages['terms.html'].h1s[0], '이용약관')
    assert.ok(pages['privacy.html'].rootText.length > 3000, `처리방침 ${pages['privacy.html'].rootText.length}자`)
    assert.ok(pages['terms.html'].rootText.length > 1500, `약관 ${pages['terms.html'].rootText.length}자`)
  })
  test('화면 HTML 은 그 화면 묶음만 미리 받는다', () => {
    const t = fs.readFileSync(path.join(dist, 'terminal.html'), 'utf8')
    assert.ok(t.includes('href="/assets/AlphaTerminal-BBBBBBBB.js"'))
    assert.ok(!t.includes('Optimizer-BBBBBBBB'))
    const pv = fs.readFileSync(path.join(dist, 'privacy.html'), 'utf8')
    assert.ok(!/BBBBBBBB/.test(pv), '처리방침이 화면 묶음을 받는다')
  })
  test('앱 셸(app.html)과 404.html 은 noindex, canonical 없음', () => {
    for (const f of ['app.html', '404.html']) {
      assert.equal(pages[f].robots, 'noindex', f)
      assert.equal(pages[f].canonical, null, f)
    }
    assert.equal(pages['404.html'].h1s[0], '페이지를 찾을 수 없어요')
    assert.equal(pages['app.html'].rootText, '', 'app.html 은 로그인 콜백용 — 본문을 넣지 않는다')
  })
  test('소개 페이지: 사이트 이름 구조화 데이터 · 기능 화면 링크', () => {
    const h = pages['index.html']
    assert.equal(h.title, HOME_TITLE)
    assert.equal(h.siteName, SITE_NAME)
    const site = h.jsonLd.find((j) => j['@type'] === 'WebSite')
    assert.equal(site.name, SITE_NAME)
    assert.equal(site.url, `${SITE_URL}/`)
    assert.ok(h.jsonLd.some((j) => j['@type'] === 'Organization'))
    assert.ok(!h.jsonLd.some((j) => j['@type'] === 'FAQPage'), 'FAQ 리치결과는 구글이 중단했다')
    for (const n of APP_NAV) assert.ok(h.links.includes(n.path), n.path)
    assert.ok(!fs.existsSync(path.join(dist, 'landing.html')))
    assert.ok(!fs.existsSync(path.join(dist, '.vite')))
  })
})

describe('postbuild 는 어긋나면 멈춘다', () => {
  test('소개 페이지에서 기능 화면 링크가 빠지면 실패', async () => {
    const dist = fs.mkdtempSync(path.join(os.tmpdir(), 'pfp-seo-test-'))
    try {
      fs.writeFileSync(path.join(dist, 'index.html'), src('index.html'))
      fs.writeFileSync(path.join(dist, 'landing.html'), src('landing.html').replaceAll('href="/optimizer"', 'href="#optimizer"'))
      await assert.rejects(postbuild(dist, { log: () => {} }), /\/optimizer 로 가는 링크가 없다/)
    } finally {
      fs.rmSync(dist, { recursive: true, force: true })
    }
  })
})
