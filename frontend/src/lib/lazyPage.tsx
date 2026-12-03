/**
 * lib/lazyPage.tsx — 화면을 따로 받되, 첫 화면은 받은 뒤에 그린다
 * ─────────────────────────────────────────────────────────────
 * 화면 다섯 개를 한 묶음에 넣으면 /privacy 를 여는 사람도 차트 라이브러리(recharts)까지 받았다.
 * React.lazy 로 나누면 그 문제는 없어지지만, 첫 렌더가 한 번 'Suspense 대기' 로 커밋되면서
 * 정적 본문(dist/<경로>.html 의 #root 안, scripts/postbuild.mjs)이 빈 화면으로 바뀌었다가 화면이 뜬다.
 *
 * 그래서 main.tsx 가 지금 주소의 화면을 먼저 받고(`preloadPath`) 나서 render 한다. 받은 화면은
 * Suspense 없이 바로 그린다 — 정적 본문이 실제 화면으로 한 번에 바뀐다. 다른 화면으로 옮길 때는
 * 평범한 lazy 처럼 Suspense(Layout) 를 거친다.
 *
 * 받은 모듈을 쓸지는 **마운트할 때 한 번** 정한다. 렌더마다 고르면 lazy 로 그려진 화면이 부모의
 * 다시 그리기 때 다른 컴포넌트로 바뀌어 상태를 잃는다.
 */
import { lazy, useState, type ComponentType } from 'react'

type Loader = () => Promise<{ default: ComponentType }>

export interface LazyPage {
  (): JSX.Element
  preload: () => Promise<unknown>
}

export function lazyPage(load: Loader): LazyPage {
  let loaded: ComponentType | null = null
  let pending: Promise<{ default: ComponentType }> | null = null
  // 실패(배포 직후 옛 청크 등)는 기억하지 않는다 — 다음 시도가 다시 받는다.
  const get = () => (pending ??= load().then(
    (m) => { loaded = m.default; return m },
    (e) => { pending = null; throw e },
  ))
  const Lazy = lazy(get)
  const Page = (() => {
    const [Ready] = useState(() => loaded)
    return Ready ? <Ready /> : <Lazy />
  }) as LazyPage
  Page.preload = get
  return Page
}
