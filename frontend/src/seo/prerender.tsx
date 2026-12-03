/**
 * seo/prerender.tsx — 빌드 때만 쓰는 서버 렌더 진입점 (앱 번들에 들어가지 않는다)
 * ────────────────────────────────────────────────────────────────────────────
 * scripts/postbuild.mjs 가 vite 의 SSR 빌드로 이 파일을 묶어 node 에서 부르고, 나온 HTML 을
 * dist/<경로>.html 의 `<div id="root">` 안에 넣는다.
 *
 * 왜: 앱 주소(/terminal …)의 HTML 은 본문이 `<div id="root"></div>` 하나뿐이라 자바스크립트를
 * 실행하지 않는 첫 수집(네이버는 JS 를 나중에, 순서가 돌아올 때 렌더링한다)에서 빈 문서로 읽혔다.
 * 여기서 그린 본문은 사람에게도 보인다 — 자바스크립트가 뜨기 전 잠깐. 앱이 마운트되면 React 가
 * root 안을 실제 화면으로 바꾼다 (createRoot 는 첫 커밋 때 컨테이너를 비운다).
 *
 *   · 앱 화면 다섯 개: lib/seoContent.ts 의 h1·소개·기능·용어 풀이
 *   · /privacy · /terms: 앱이 그리는 것과 **같은 컴포넌트**(pages/policies)를 그대로 그린다 —
 *     정책 문서의 사본이 둘이 되지 않게.
 *   · 404: lib/seoContent.ts 의 NOT_FOUND_TEXT
 *
 * 모양은 index.html 의 `.seo-*` 인라인 스타일과 policy.css(앱 CSS 에 들어 있다)가 정한다.
 * 브라우저 API 를 쓰지 않는다 — 효과(useEffect)는 서버 렌더에서 돌지 않는다.
 */
import { renderToStaticMarkup } from 'react-dom/server'
import { StaticRouter } from 'react-router-dom/server'
import type { ReactNode } from 'react'
import Privacy from '@/pages/policies/Privacy'
import Terms from '@/pages/policies/Terms'
import { DISCLAIMER_TEXT } from '@/components/Disclaimer'
import { AI_NOTICE } from '@/components/auth/signupConsent'
import { OPERATOR, PRIVACY_PATH, TERMS_PATH } from '@/lib/operator'
import { APP_NAV, NOT_FOUND_TEXT, ROUTE_CONTENT, type RouteContent } from '@/lib/seoContent'

/** 앱 머리글의 로고와 같은 그림 (소개 페이지가 이미 쓰는 192px 사본 — 브라우저 캐시를 같이 쓴다). */
const LOGO = '/landing/logo-192.png'

function Shell({ current, children }: { current: string | null; children: ReactNode }) {
  return (
    <div className="seo-static">
      <header className="seo-head">
        <a className="seo-brand" href="/" aria-label="ZOOPZOOP(줍줍) 소개">
          <img src={LOGO} alt="" width={28} height={28} />
          <span>ZOOPZOOP</span>
        </a>
      </header>
      <nav className="seo-nav" aria-label="화면">
        {APP_NAV.map((n) => (
          <a key={n.path} href={n.path} aria-current={n.path === current ? 'page' : undefined}>{n.label}</a>
        ))}
      </nav>
      <main className="seo-main">{children}</main>
      <footer className="seo-foot">
        <p>{DISCLAIMER_TEXT}</p>
        <p>{AI_NOTICE}</p>
        <nav aria-label="정책·문의">
          <a href="/">ZOOPZOOP(줍줍) 소개</a>
          <a href={PRIVACY_PATH}><strong>개인정보 처리방침</strong></a>
          <a href={TERMS_PATH}>이용약관</a>
          <a href={`mailto:${OPERATOR.email}`}>문의 {OPERATOR.email}</a>
        </nav>
      </footer>
    </div>
  )
}

function TermList({ items }: { items: { term: string; desc: string }[] }) {
  return (
    <ul>
      {items.map((t) => (
        <li key={t.term}><strong>{t.term}</strong> — {t.desc}</li>
      ))}
    </ul>
  )
}

function RouteDoc({ c }: { c: RouteContent }) {
  return (
    <article className="policy">
      <h1>{c.h1}</h1>
      {/* 문단을 한 겹 감싼다 — styles/mobile.css 의 `main h1 + p`(화면 제목 밑 한 줄 설명, 12px)가
          소개 첫 문단에 걸리지 않게. */}
      <div>{c.intro.map((p) => <p key={p}>{p}</p>)}</div>
      <section>
        <h2>이 화면에서 할 수 있는 일</h2>
        <TermList items={c.features} />
        {c.note && <p className="policy-note">{c.note}</p>}
      </section>
      <section>
        <h2>용어 풀이</h2>
        <TermList items={c.glossary} />
      </section>
    </article>
  )
}

/** 경로의 정적 본문 HTML. 모르는 경로면 예외 — postbuild 가 빌드를 멈춘다. */
export function renderPath(path: string): string {
  let body: ReactNode
  let current: string | null = path
  if (path === PRIVACY_PATH || path === TERMS_PATH) {
    current = null
    body = (
      <StaticRouter location={path}>
        {path === PRIVACY_PATH ? <Privacy /> : <Terms />}
      </StaticRouter>
    )
  } else if (path === '/404') {
    current = null
    body = (
      <article className="policy">
        <h1>{NOT_FOUND_TEXT.h1}</h1>
        <p>{NOT_FOUND_TEXT.body}</p>
        <ul>
          <li><a href="/">ZOOPZOOP(줍줍) 소개</a></li>
          {APP_NAV.map((n) => <li key={n.path}><a href={n.path}>{n.label}</a></li>)}
        </ul>
      </article>
    )
  } else {
    const c = ROUTE_CONTENT.find((r) => r.path === path)
    if (!c) throw new Error(`seoContent.ts 에 ${path} 본문이 없다`)
    body = <RouteDoc c={c} />
  }
  return renderToStaticMarkup(<Shell current={current}>{body}</Shell>)
}
