/**
 * pages/NotFound.tsx — 없는 주소 (App.tsx 의 `path="*"`)
 * ─────────────────────────────────────────────────────
 * 예전에는 일치하는 라우트가 없어 빈 화면이었다 — 오타 주소·옛 주소가 홈 canonical 을 단
 * 빈 문서로 열렸다(소프트 404). 지금은 Firebase Hosting 이 없는 주소에 404 상태와 dist/404.html
 * (noindex)을 주고, 그 HTML 이 띄운 앱이 이 화면을 그린다. 문장은 404.html 의 정적 본문과 같다
 * (lib/seoRoutes.ts 의 NOT_FOUND_TEXT).
 */
import { Link } from 'react-router-dom'
import { APP_NAV, NOT_FOUND_TEXT } from '@/lib/seoRoutes'

export default function NotFound() {
  return (
    <div className="flex min-h-[60vh] items-center justify-center px-4 py-10">
      <div className="w-full max-w-sm rounded-lg border border-[#1e2d40] bg-[#060b14] p-6 text-center">
        <h1 className="break-keep text-base font-semibold text-[#e2e8f0]">{NOT_FOUND_TEXT.h1}</h1>
        <p className="mt-2 break-keep text-sm leading-relaxed text-[#7d8ca3]">{NOT_FOUND_TEXT.body}</p>
        <nav aria-label="화면" className="mt-5 grid grid-cols-2 gap-2">
          {APP_NAV.map((n) => (
            <Link key={n.path} to={n.path} className="btn-secondary h-11 text-sm">{n.label}</Link>
          ))}
          <a href="/" className="btn-secondary h-11 text-sm">소개</a>
        </nav>
      </div>
    </div>
  )
}
