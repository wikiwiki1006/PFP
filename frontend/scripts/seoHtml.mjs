/**
 * scripts/seoHtml.mjs — 빌드 뒤 HTML 을 고치고 검사하는 작은 함수들 (postbuild.mjs · e2e/unit 이 같이 쓴다)
 *
 * 정규식으로 고친다 — 고칠 자리가 없으면 예외를 던진다. 조용히 지나가면 옛 메타가 그대로 배포된다.
 */

export const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

function must(html, re, what) {
  if (!re.test(html)) throw new Error(`${what} 자리가 없다 (${re})`)
}

/**
 * 제목·설명·주소 메타를 바꾼다. url 이 null 이면 canonical·og:url 을 뺀다 (noindex 페이지 —
 * 색인하지 말라면서 대표 주소를 가리키면 서로 어긋난다).
 */
export function setMeta(html, { title, description, url }) {
  const t = esc(title), d = esc(description)
  const subs = [
    [/<title>[\s\S]*?<\/title>/, `<title>${t}</title>`],
    [/(<meta name="description" content=")[^"]*(")/, `$1${d}$2`],
    [/(<meta property="og:title" content=")[^"]*(")/, `$1${t}$2`],
    [/(<meta property="og:description" content=")[^"]*(")/, `$1${d}$2`],
    [/(<meta name="twitter:title" content=")[^"]*(")/, `$1${t}$2`],
    [/(<meta name="twitter:description" content=")[^"]*(")/, `$1${d}$2`],
  ]
  if (url != null) {
    const u = esc(url)
    subs.push([/(<link rel="canonical" href=")[^"]*(")/, `$1${u}$2`])
    subs.push([/(<meta property="og:url" content=")[^"]*(")/, `$1${u}$2`])
  }
  for (const [re, rep] of subs) {
    must(html, re, '메타')
    html = html.replace(re, rep)
  }
  if (url == null) {
    must(html, /\s*<link rel="canonical" href="[^"]*" \/>/, 'canonical')
    html = html.replace(/\s*<link rel="canonical" href="[^"]*" \/>/, '').replace(/\s*<meta property="og:url" content="[^"]*" \/>/, '')
  }
  return html
}

/** `<meta name="robots" content="noindex">` 를 넣는다 (head 의 viewport 다음). */
export function setNoindex(html) {
  const re = /(<meta name="viewport"[^>]*>)/
  must(html, re, 'viewport 메타')
  return html.replace(re, `$1\n    <meta name="robots" content="noindex" />`)
}

/** 빈 `<div id="root"></div>` 안에 정적 본문을 넣는다. */
export function injectRoot(html, body) {
  const re = /<div id="root"><\/div>/
  must(html, re, '빈 #root')
  return html.replace(re, () => `<div id="root">${body}</div>`)
}

/** head 끝에 modulepreload·stylesheet 를 더한다 (Vite 가 넣은 것 뒤). */
export function addAssets(html, { js = [], css = [] }) {
  if (!js.length && !css.length) return html
  const tags = [
    ...js.map((f) => `    <link rel="modulepreload" crossorigin href="/${f}">`),
    ...css.map((f) => `    <link rel="stylesheet" crossorigin href="/${f}">`),
  ].join('\n')
  must(html, /\n[ \t]*<\/head>/, '</head>')
  return html.replace(/\n[ \t]*<\/head>/, () => `\n${tags}\n  </head>`)
}

/** HTML 이 이미 부르는 /assets 파일들 (script src · modulepreload · stylesheet). */
export function referencedAssets(html) {
  return new Set([...html.matchAll(/(?:src|href)="\/(assets\/[^"]+)"/g)].map((m) => m[1]))
}

/**
 * Vite manifest 에서 한 청크와 그 정적 import 들이 쓰는 js·css 를 모은다.
 * 이미 HTML 이 부르는 것(`have`)은 뺀다.
 */
export function chunkAssets(manifest, key, have = new Set()) {
  const js = [], css = [], seen = new Set()
  const walk = (k) => {
    if (seen.has(k)) return
    seen.add(k)
    const c = manifest[k]
    if (!c) throw new Error(`manifest 에 ${k} 가 없다`)
    if (!have.has(c.file) && !js.includes(c.file)) js.push(c.file)
    for (const f of c.css ?? []) if (!have.has(f) && !css.includes(f)) css.push(f)
    for (const i of c.imports ?? []) walk(i)
  }
  walk(key)
  return { js, css }
}

/** 검사용 요약 — h1·canonical·robots·JSON-LD·#root 안 글자 수·링크. */
export function pageReport(html) {
  const root = html.match(/<div id="root">([\s\S]*)<\/div>\s*<\/body>/)?.[1] ?? ''
  const ent = { amp: '&', lt: '<', gt: '>', quot: '"', '#x27': "'", '#39': "'", nbsp: ' ' }
  const text = root.replace(/<[^>]+>/g, ' ').replace(/&([a-z]+|#x?[0-9a-f]+);/gi, (m, k) => ent[k.toLowerCase()] ?? ' ')
    .replace(/\s+/g, ' ').trim()
  const h1s = [...html.matchAll(/<h1[^>]*>([\s\S]*?)<\/h1>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').trim())
  // @graph 묶음은 펼친다 — 항목마다 @type 으로 찾는다.
  const jsonLd = [...html.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/g)]
    .map((m) => JSON.parse(m[1])).flatMap((j) => j['@graph'] ?? [j])
  return {
    title: html.match(/<title>([\s\S]*?)<\/title>/)?.[1] ?? null,
    canonical: html.match(/<link rel="canonical" href="([^"]*)"/)?.[1] ?? null,
    robots: html.match(/<meta name="robots" content="([^"]*)"/)?.[1] ?? null,
    siteName: html.match(/<meta property="og:site_name" content="([^"]*)"/)?.[1] ?? null,
    h1s,
    jsonLd,
    rootText: text,
    rootLinks: [...root.matchAll(/<a [^>]*href="([^"]+)"/g)].map((m) => m[1]),
    links: [...html.matchAll(/<a [^>]*href="([^"]+)"/g)].map((m) => m[1]),
  }
}
