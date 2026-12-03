/**
 * 빌드 뒤 정리 — `npm run build` 의 마지막 단계.
 *
 *   dist/landing.html → dist/index.html   소개 페이지가 `/` 다 (검색 로봇이 글을 바로 읽는 정적 HTML)
 *   dist/index.html   → dist/app.html     앱 셸 (noindex). firebase.json 이 /auth/** (로그인 콜백)를 여기로 돌린다
 *   dist/<경로>.html                      앱 셸 + 경로별 제목·설명 + **정적 본문**(#root 안) + 그 화면 묶음 미리 받기
 *                                         (cleanUrls 로 /terminal 이 이 파일)
 *   dist/404.html                         없는 주소 — Hosting 이 404 상태로 준다 (noindex, 앱이 NotFound 를 그린다)
 *
 * 경로별 문장은 src/lib/seoRoutes.ts, 본문은 src/lib/seoContent.ts 와 src/seo/prerender.tsx(정책 문서는
 * 앱과 같은 컴포넌트를 서버 렌더) 이다. 화면의 document.title 도 seoRoutes.ts 를 읽는다.
 *
 * 무엇이든 기대와 다르면 빌드를 실패시킨다 (조용히 옛 index.html 이 배포되면 `/` 가 앱이 된다).
 * e2e/unit/seoStatic.test.mjs 가 이 함수를 가짜 dist 에 돌려 결과를 검사한다.
 */
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { ROUTE_META, SITE_URL, SITE_NAME, HOME_TITLE, NOT_FOUND_TITLE, NOT_FOUND_TEXT, APP_NAV } from '../src/lib/seoRoutes.ts'
import { ROUTE_CONTENT } from '../src/lib/seoContent.ts'
import { OPERATOR, PRIVACY_PATH, TERMS_PATH } from '../src/lib/operator.ts'
import { setMeta, setNoindex, injectRoot, addAssets, referencedAssets, chunkAssets, pageReport } from './seoHtml.mjs'

const FRONTEND = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

/** 경로 → 그 화면의 소스 (App.tsx 의 lazyPage 와 같아야 한다 — 없으면 manifest 검사에서 멈춘다). */
export const PAGE_SOURCE = {
  '/terminal': 'src/pages/AlphaTerminal.tsx',
  '/macro': 'src/pages/MacroScenario.tsx',
  '/optimizer': 'src/pages/Optimizer.tsx',
  '/timing': 'src/pages/TimingEngine.tsx',
  '/lens': 'src/pages/LensReport.tsx',
}

/** 정적 본문의 글자 수 하한 — 이보다 짧으면 본문이 빠졌다고 본다. */
const MIN_ROOT_TEXT = 300

/** 정적 본문 렌더러를 SSR 로 묶어 불러온다 (임시 폴더, 끝나면 지운다). */
async function loadRenderer() {
  const { build } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const out = fs.mkdtempSync(path.join(os.tmpdir(), 'pfp-seo-ssr-'))
  try {
    await build({
      configFile: false,
      root: FRONTEND,
      logLevel: 'warn',
      plugins: [react()],
      resolve: { alias: { '@': path.join(FRONTEND, 'src') } },
      // 의존성까지 한 파일로 묶는다 — 임시 폴더에서는 node_modules 를 찾을 수 없다.
      ssr: { noExternal: true },
      build: {
        ssr: path.join(FRONTEND, 'src/seo/prerender.tsx'),
        outDir: out,
        emptyOutDir: true,
        copyPublicDir: false,
        rollupOptions: { output: { entryFileNames: 'prerender.mjs' } },
      },
    })
    return await import(pathToFileURL(path.join(out, 'prerender.mjs')).href)
  } finally {
    fs.rmSync(out, { recursive: true, force: true })
  }
}

export async function postbuild(dist, { log = console.log } = {}) {
  const file = (f) => path.join(dist, f)
  const read = (f) => fs.readFileSync(file(f), 'utf8')
  const write = (f, s) => fs.writeFileSync(file(f), s)
  const fail = (msg) => { throw new Error(`postbuild: ${msg}`) }

  const app = read('index.html')
  const landing = read('landing.html')
  if (!app.includes('<div id="root"></div>')) fail('index.html 이 앱 셸이 아니다 (빈 id="root" 없음)')
  if (!landing.includes('id="hero-title"')) fail('landing.html 이 소개 페이지가 아니다')

  // ── 소개 페이지 검사 ──────────────────────────────────────────────────────
  // 정적 HTML 이라 운영자 이메일을 손으로 적었다 — operator.ts 와 어긋나면 막는다.
  // 처리방침 링크가 빠져도 막는다 (개인정보 보호법 시행령 제31조②: 홈페이지에 계속 게재).
  if (!landing.includes(`mailto:${OPERATOR.email}`)) fail(`landing.html 푸터의 문의 이메일이 operator.ts(${OPERATOR.email})와 다르다`)
  for (const p of [PRIVACY_PATH, TERMS_PATH]) {
    if (!landing.includes(`href="${p}"`)) fail(`landing.html 푸터에 ${p} 링크가 없다`)
    if (!ROUTE_META.some((r) => r.path === p)) fail(`seoRoutes.ts 에 ${p} 가 없다 — 직접 주소로 열 때의 제목·설명이 빠진다`)
  }
  // 네이버는 주소의 # 뒤를 버리고 수집한다 — 소개 페이지에서 기능 화면으로 가는 진짜 링크가 있어야 한다.
  for (const n of APP_NAV) {
    if (!landing.includes(`href="${n.path}"`)) fail(`landing.html 에 ${n.path} 로 가는 링크가 없다`)
  }
  const home = pageReport(landing)
  if (home.title !== HOME_TITLE) fail(`landing.html 의 제목이 seoRoutes.ts 의 HOME_TITLE 과 다르다: ${home.title}`)
  if (home.siteName !== SITE_NAME) fail(`landing.html 의 og:site_name 이 ${SITE_NAME} 가 아니다`)
  if (home.h1s.length !== 1) fail(`landing.html 의 h1 이 ${home.h1s.length}개다`)
  const site = home.jsonLd.find((j) => j['@type'] === 'WebSite')
  if (!site || site.name !== SITE_NAME || site.url !== `${SITE_URL}/`) fail(`landing.html 의 WebSite 구조화 데이터(name=${SITE_NAME}, url=${SITE_URL}/)가 없다`)
  const webapp = home.jsonLd.find((j) => j['@type'] === 'WebApplication')
  if (!webapp || webapp.name !== SITE_NAME) fail('landing.html 의 WebApplication 이름이 사이트 이름과 다르다')

  // ── 화면 묶음 미리 받기 (Vite manifest) ──────────────────────────────────
  const manifestPath = file('.vite/manifest.json')
  if (!fs.existsSync(manifestPath)) fail('dist/.vite/manifest.json 이 없다 — vite.config.ts 의 build.manifest 를 확인하라')
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'))
  const shellAssets = referencedAssets(app)
  for (const a of shellAssets) {
    if (/charts-/.test(a)) fail(`앱 셸이 차트 묶음(${a})을 부른다 — 화면을 lazy 로 나눈 뜻이 없어진다`)
  }

  // ── 정적 본문 ─────────────────────────────────────────────────────────────
  const { renderPath } = await loadRenderer()

  write('app.html', setNoindex(setMeta(app, { title: HOME_TITLE, description: '로그인 처리 중이에요.', url: null })))
  write('index.html', landing)
  fs.rmSync(file('landing.html'))

  const made = []
  for (const r of ROUTE_META) {
    const name = `${r.path.replace(/^\//, '')}.html`
    let html = setMeta(app, { title: r.title, description: r.description, url: `${SITE_URL}${r.path}` })
    html = injectRoot(html, renderPath(r.path))
    if (PAGE_SOURCE[r.path]) html = addAssets(html, chunkAssets(manifest, PAGE_SOURCE[r.path], shellAssets))
    const rep = pageReport(html)
    if (rep.h1s.length !== 1) fail(`${name} 의 h1 이 ${rep.h1s.length}개다`)
    const content = ROUTE_CONTENT.find((c) => c.path === r.path)
    if (content && rep.h1s[0] !== content.h1) fail(`${name} 의 h1 이 seoContent.ts 와 다르다`)
    if (rep.canonical !== `${SITE_URL}${r.path}`) fail(`${name} 의 canonical 이 자기 주소가 아니다`)
    if (rep.robots) fail(`${name} 에 robots(${rep.robots})가 있다 — 색인할 페이지다`)
    if (rep.rootText.length < MIN_ROOT_TEXT) fail(`${name} 의 정적 본문이 ${rep.rootText.length}자뿐이다`)
    for (const n of APP_NAV) if (!rep.rootLinks.includes(n.path)) fail(`${name} 본문에 ${n.path} 링크가 없다`)
    if (!rep.jsonLd.length) fail(`${name} 에 구조화 데이터가 없다`)
    write(name, html)
    made.push(name)
  }
  for (const p of Object.keys(PAGE_SOURCE)) {
    if (!ROUTE_META.some((r) => r.path === p)) fail(`seoRoutes.ts 에 ${p} 가 없다`)
  }

  let notFound = setMeta(app, { title: NOT_FOUND_TITLE, description: NOT_FOUND_TEXT.body, url: null })
  notFound = setNoindex(injectRoot(notFound, renderPath('/404')))
  write('404.html', notFound)

  // ── 사이트맵 · 파일 ───────────────────────────────────────────────────────
  // 사이트맵의 주소마다 실제 파일이 있어야 한다 — 없으면 운영에서 404 가 된다 (rewrite 를 좁혔다).
  const sitemap = read('sitemap.xml')
  const locs = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1])
  for (const loc of locs) {
    if (!loc.startsWith(`${SITE_URL}/`)) fail(`sitemap.xml 의 ${loc} 가 ${SITE_URL} 주소가 아니다`)
    const p = loc.slice(SITE_URL.length)
    const f = p === '/' ? 'index.html' : `${p.slice(1)}.html`
    if (!fs.existsSync(file(f))) fail(`sitemap.xml 의 ${loc} 에 맞는 dist/${f} 가 없다`)
  }
  for (const r of ROUTE_META) {
    if (!locs.includes(`${SITE_URL}${r.path}`)) fail(`sitemap.xml 에 ${r.path} 가 없다`)
  }
  if (!fs.existsSync(file('favicon.ico'))) fail('dist/favicon.ico 가 없다 — public/favicon.ico')
  // firebase.json 은 이름에 해시가 붙은 /assets 파일에만 1년 캐시를 준다 ("/assets/**/*-*").
  for (const a of fs.readdirSync(file('assets'))) {
    if (!/-[A-Za-z0-9_-]{6,}\.[a-z0-9]+$/.test(a)) fail(`assets/${a} 에 해시가 없다 — 1년 캐시 규칙(firebase.json)에 걸리지 않는다`)
  }
  fs.rmSync(file('.vite'), { recursive: true, force: true })

  log(`postbuild: index.html(소개) · app.html(noindex) · 404.html(noindex) · ${made.join(' · ')}`)
  return made
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  postbuild(path.join(FRONTEND, 'dist')).catch((e) => {
    console.error(e.message ?? e)
    process.exit(1)
  })
}
