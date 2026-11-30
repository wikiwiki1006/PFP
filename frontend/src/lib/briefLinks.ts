/**
 * lib/briefLinks.ts
 * ─────────────────
 * 전날 브리핑 본문의 링크 규칙 (운영자 요청 2026-11-30: 뉴스 제목을 눌러 기사를 연다).
 *
 * 링크 주소는 서버가 **수집한 기사 URL 로만** 건다 (`daily_report.link_cited_news`). 화면은
 * 그걸 믿지 않고 한 번 더 거른다 — 옛 브리핑이나 서버 검사를 빠져나온 본문이 있어도
 * 눌리는 것은 http(s) 절대 주소뿐이다. react-markdown 의 기본 검사는 mailto·tel·상대 경로도
 * 통과시킨다. 상대 경로(`/api/...`)는 앱 안 주소라 기사 링크가 될 이유가 없다.
 *
 * - 링크는 새 탭으로 연다 (`target=_blank`, `rel=noopener noreferrer`) — 같은 탭이면 브리핑을 잃고,
 *   noopener 가 없으면 열린 페이지가 `window.opener` 로 이 탭을 바꿀 수 있다.
 * - 이미지는 그리지 않는다 (대체 글자만) — 본문의 외부 이미지는 열람 추적에 쓰일 수 있다.
 *
 * JSX 없이 `createElement` 로 쓴다 — node 단위 검사(`e2e/unit/briefLinks.test.mjs`)가 이 파일을
 * 그대로 불러 react-markdown 으로 실제 렌더해 본다.
 */
import { createElement } from 'react'
import type { Components, UrlTransform } from 'react-markdown'

export const EXTERNAL_LINK_REL = 'noopener noreferrer'

/** 화면 링크로 쓸 수 있는 http(s) 절대 주소면 정규화한 주소, 아니면 null. */
export function safeExternalHref(href: unknown): string | null {
  if (typeof href !== 'string') return null
  const s = href.trim()
  // 공백·제어문자가 든 주소는 받지 않는다 — `java\nscript:` 같은 우회도 여기서 끝난다.
  // eslint-disable-next-line no-control-regex
  if (!s || /[\s\u0000-\u001f\u007f]/.test(s)) return null
  let u: URL
  try { u = new URL(s) } catch { return null }        // 상대 주소·`//host` 는 여기서 실패
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return null
  if (!u.hostname) return null
  return u.href
}

/** react-markdown `urlTransform` — 링크는 http(s) 만, 이미지 주소는 전부 버린다. */
export const briefUrlTransform: UrlTransform = (url, key) =>
  key === 'href' ? safeExternalHref(url) : null

/** 링크 글자 모양 — 본문과 구별되게 (밝은/어두운 테마 모두 `light-theme.css` 가 대응). */
export const BRIEF_LINK_CLASS =
  'text-[#3b82f6] underline underline-offset-2 hover:opacity-80 break-words'

/**
 * 링크로 시작하는 목록 항목(뉴스 목록 한 줄)에 붙이는 클래스. 휴대폰에서 이 줄만 누르는 자리를
 * 키운다 (AlphaTerminal 의 `.brief-md` 스타일). 본문 문장 속 인라인 링크는 그대로 둔다.
 */
export const BRIEF_LINK_ITEM_CLASS = 'brief-link-item'

// 링크 앞에 와도 '링크로 시작한다' 고 보는 글자 — 공백·따옴표·여는 괄호·글머리 기호.
const LEAD_PUNCT = /^[\s"'“”‘’「」『』([\-–—•·*]*$/

interface HastLike { type: string; tagName?: string; value?: string; children?: HastLike[] }

/**
 * 목록 항목이 링크로 시작하는가 — `- "[제목](url)" (출처 / 시각)` 꼴 (서버 `link_cited_news` 의 출력).
 * 앞의 따옴표·괄호·공백은 건너뛴다. 느슨한 목록(`<li><p>…`)은 첫 문단을 본다.
 */
export function leadsWithLink(node: HastLike | undefined): boolean {
  for (const k of node?.children ?? []) {
    if (k.type === 'text') {
      if (LEAD_PUNCT.test(k.value ?? '')) continue
      return false
    }
    if (k.type === 'element') {
      if (k.tagName === 'a') return true
      if (k.tagName === 'p') return leadsWithLink(k)
      return false
    }
  }
  return false
}

export const BRIEF_MD_COMPONENTS: Components = {
  li: ({ node, children, className }) => createElement('li', {
    className: leadsWithLink(node as HastLike | undefined)
      ? [className, BRIEF_LINK_ITEM_CLASS].filter(Boolean).join(' ')
      : className,
  }, children),
  a: ({ href, children }) => {
    const safe = safeExternalHref(href)
    // 안전하지 않은 링크는 글자만 남긴다 (눌리지 않게).
    if (!safe) return createElement('span', null, children)
    return createElement('a', {
      href: safe, target: '_blank', rel: EXTERNAL_LINK_REL, className: BRIEF_LINK_CLASS,
    }, children)
  },
  img: ({ alt }) => (alt ? createElement('span', null, alt) : null),
}
