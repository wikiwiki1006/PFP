import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App, { preloadPath } from './App'

// 지금 주소의 화면을 받은 뒤에 그린다 — 그동안은 HTML 에 든 정적 본문이 보인다 (lib/lazyPage).
// 받기에 실패해도 그린다: 화면 자리의 오류 경계(RouteErrorBoundary)가 실패를 보여 준다.
preloadPath(window.location.pathname)
  .catch((e) => console.error('[main] 화면 미리 받기 실패', e))
  .finally(() => {
    createRoot(document.getElementById('root')!).render(
      <StrictMode>
        <App />
      </StrictMode>,
    )
  })
