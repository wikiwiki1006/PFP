/**
 * 빌드 뒤 정리 — `npm run build` 의 마지막 단계.
 *
 *   dist/landing.html → dist/index.html   소개 페이지가 `/` 다 (검색 로봇이 글을 바로 읽는 정적 HTML)
 *   dist/index.html   → dist/app.html     앱 셸. firebase.json 이 나머지 경로를 여기로 돌린다
 *   dist/<경로>.html                      앱 셸에 경로별 제목·설명을 넣은 사본 (cleanUrls 로 /terminal 이 이 파일)
 *
 * 경로별 문장은 src/lib/seoRoutes.ts 한 곳이다 — 화면의 document.title 도 같은 파일을 읽는다.
 * 무엇이든 기대와 다르면 빌드를 실패시킨다 (조용히 옛 index.html 이 배포되면 `/` 가 앱이 된다).
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { ROUTE_META, SITE_URL } from '../src/lib/seoRoutes.ts'
import { OPERATOR, PRIVACY_PATH, TERMS_PATH } from '../src/lib/operator.ts'

const dist = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'dist')
const read = (f) => fs.readFileSync(path.join(dist, f), 'utf8')
const write = (f, s) => fs.writeFileSync(path.join(dist, f), s)
const fail = (msg) => { console.error(`postbuild: ${msg}`); process.exit(1) }

const app = read('index.html')
const landing = read('landing.html')
if (!app.includes('id="root"')) fail('index.html 이 앱 셸이 아니다 (id="root" 없음)')
if (!landing.includes('id="hero-title"')) fail('landing.html 이 소개 페이지가 아니다')
// 소개 페이지는 정적 HTML 이라 운영자 이메일을 손으로 적었다 — operator.ts 와 어긋나면 막는다.
// 처리방침 링크가 빠져도 막는다 (개인정보 보호법 시행령 제31조②: 홈페이지에 계속 게재).
if (!landing.includes(`mailto:${OPERATOR.email}`)) fail(`landing.html 푸터의 문의 이메일이 operator.ts(${OPERATOR.email})와 다르다`)
for (const p of [PRIVACY_PATH, TERMS_PATH]) {
  if (!landing.includes(`href="${p}"`)) fail(`landing.html 푸터에 ${p} 링크가 없다`)
  if (!ROUTE_META.some((r) => r.path === p)) fail(`seoRoutes.ts 에 ${p} 가 없다 — 직접 주소로 열 때의 제목·설명이 빠진다`)
}

write('app.html', app)
write('index.html', landing)
fs.rmSync(path.join(dist, 'landing.html'))

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

function setMeta(html, { title, description, url }) {
  const t = esc(title), d = esc(description), u = esc(url)
  const subs = [
    [/<title>[\s\S]*?<\/title>/, `<title>${t}</title>`],
    [/(<meta name="description" content=")[^"]*(")/, `$1${d}$2`],
    [/(<link rel="canonical" href=")[^"]*(")/, `$1${u}$2`],
    [/(<meta property="og:title" content=")[^"]*(")/, `$1${t}$2`],
    [/(<meta property="og:description" content=")[^"]*(")/, `$1${d}$2`],
    [/(<meta property="og:url" content=")[^"]*(")/, `$1${u}$2`],
    [/(<meta name="twitter:title" content=")[^"]*(")/, `$1${t}$2`],
    [/(<meta name="twitter:description" content=")[^"]*(")/, `$1${d}$2`],
  ]
  for (const [re, rep] of subs) {
    if (!re.test(html)) fail(`앱 셸에 ${re} 자리가 없다 — index.html 의 메타 태그를 확인하라`)
    html = html.replace(re, rep)
  }
  return html
}

for (const r of ROUTE_META) {
  const file = `${r.path.replace(/^\//, '')}.html`
  write(file, setMeta(app, { title: r.title, description: r.description, url: `${SITE_URL}${r.path}` }))
}
console.log(`postbuild: index.html(소개) · app.html · ${ROUTE_META.map((r) => r.path.slice(1) + '.html').join(' · ')}`)
