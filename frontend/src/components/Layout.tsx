import { Link, NavLink, Outlet, useLocation } from 'react-router-dom'
import { Monitor, Globe, TrendingUp, Zap, BookOpen } from 'lucide-react'
import { cn } from '@/lib/utils'
import UserMenu from './auth/UserMenu'
import Disclaimer from './Disclaimer'
import ThemeToggle from './ThemeToggle'
import MarketSwitch from './MarketSwitch'
// 화면에는 28~36px 로 그린다 — 원본(1337×1176, 546KB)은 앱 첫 방문 전송량의 절반 가까이를 먹었다.
// 136×120 webp(약 4KB)면 3배 화면에서도 충분하다. 원본은 src/assets/image_logo.png 에 남겨 둔다.
import logo from '@/assets/logo-mark.webp'
// 다크 모드용 — 같은 그림의 몸통만 밝게(#cbd5e1). 남색 도토리가 다크 바탕에 묻혔다 (점검 2026-12-04).
import logoDark from '@/assets/logo-mark-dark.webp'
import { useAuth } from '@/lib/AuthContext'
import RouteErrorBoundary from './RouteErrorBoundary'
import { Suspense, useEffect, useLayoutEffect, useRef } from 'react'
import { startMotionObserver } from '@/lib/revealObserver'
import { HOME_TITLE, NOT_FOUND_TITLE, titleForPath } from '@/lib/seoRoutes'
import { OPERATOR, PRIVACY_PATH, TERMS_PATH } from '@/lib/operator'
import { AI_NOTICE } from './auth/signupConsent'

const DEFAULT_TITLE = HOME_TITLE

/** 앱 하단 공통 AI 사전고지 한 문장. */
// AI 사전고지 문구는 가입 화면과 같은 상수 하나를 쓴다 (두 곳이 어긋나지 않게).

// short 는 모바일 하단 탭에서 쓴다. 긴 이름은 탭 다섯 개가 나란히 놓이면
// 줄바꿈되거나 잘려서 오히려 못 읽게 된다.
const navItems = [
  { to: '/terminal',    icon: Monitor,    label: '포트폴리오',       short: '포트폴리오' },
  { to: '/macro',       icon: Globe,      label: '시장 시나리오',     short: '시나리오' },
  { to: '/optimizer',   icon: TrendingUp, label: '포트폴리오 최적화', short: '최적화' },
  { to: '/timing',      icon: Zap,        label: '트레이딩 신호',     short: '신호' },
  { to: '/lens',        icon: BookOpen,   label: 'AI 리서치',        short: '리서치' },
]

/** 로고 그림 — 테마마다 한 장만 보인다 (index.css `.logo-mark-light/-dark`, 테마는 <html data-theme>). */
function LogoMark({ size, className }: { size: number; className: string }) {
  return (
    <>
      <img src={logo} alt="ZOOPZOOP" width={size} height={size} className={cn('logo-mark-light', className)} />
      <img src={logoDark} alt="ZOOPZOOP" width={size} height={size} className={cn('logo-mark-dark', className)} />
    </>
  )
}

export default function Layout() {
  const { user, serverUnreachable } = useAuth()
  const { pathname } = useLocation()
  // 탭 제목을 경로마다 — 빌드 때 만든 경로별 HTML(scripts/postbuild.mjs)과 같은 문장이다.
  // 모르는 경로는 NotFound 화면이다 (App.tsx 의 path="*") — `/` 는 /terminal 로 넘어가는 중이라 기본 제목.
  useEffect(() => { document.title = titleForPath(pathname) ?? (pathname === '/' ? DEFAULT_TITLE : NOT_FOUND_TITLE) }, [pathname])
  // 등장 동작(data-reveal·data-grow) 관찰자 하나 — 본문 아래 요소를 지금·나중(경로 이동·데이터 도착) 모두 지켜본다.
  // 그리기 전에 켠다(layout effect): 첫 화면의 카드가 한 번 보였다가 숨는 깜빡임이 없게.
  const mainRef = useRef<HTMLElement>(null)
  useLayoutEffect(() => (mainRef.current ? startMotionObserver(mainRef.current) : undefined), [])
  return (
    // 모바일 브라우저는 주소창이 접히고 펴지면서 100vh 가 실제 보이는 높이와
    // 어긋난다. dvh 는 그 변화를 따라가므로 하단 탭이 화면 밖으로 밀리지 않는다.
    // viewport-fit=cover(index.html) 라 가로 모드에서는 노치 쪽 좌우가 화면 끝까지 온다.
    // 바깥 틀이 safe-area 만큼 띄워 상단 바·본문·하단 탭이 노치 밑에 깔리지 않게 한다.
    // 데스크탑·세로 모드는 이 값이 0 이라 아무것도 바뀌지 않는다.
    <div className="flex h-[100dvh] bg-[#0b0f1a] overflow-hidden pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)]">
      {/* 사이드바 — 태블릿 이상에서만. 모바일에서는 아래 탭 바가 대신한다. */}
      <aside className="hidden md:flex w-14 lg:w-52 flex-shrink-0 bg-[#060b14] border-r border-[#1e2d40] flex-col">
        <div className="h-12 flex items-center px-3 border-b border-[#1e2d40]">
          {/* 로고는 홈(포트폴리오)으로 가는 링크다. 대부분의 서비스가 그렇게
              동작해서 사용자가 먼저 눌러 본다. */}
          <Link to="/terminal" aria-label="포트폴리오로 이동"
                className="flex items-center gap-2 min-w-0 rounded transition-opacity hover:opacity-80">
            <LogoMark size={36} className="w-9 h-9 object-contain flex-shrink-0" />
            <div className="hidden lg:block min-w-0">
              <div className="text-xs font-bold text-[#e2e8f0] tracking-widest">ZOOPZOOP</div>
              <div className="text-[9px] font-bold text-[#10b981] tracking-widest -mt-0.5">투자의 기회를 줍다</div>
            </div>
          </Link>
        </div>

        <nav className="flex-1 py-3 space-y-0.5 px-1.5 overflow-y-auto">
          {navItems.map(({ to, icon: Icon, label }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                cn(
                  'flex items-center gap-2.5 px-2 py-2 rounded-md text-xs transition-all duration-150 group border-l-2',
                  // 활성 항목은 연한 초록 바탕 대신 왼쪽 2px 선 + 에메랄드 글씨
                  isActive
                    ? 'bg-[#111827] text-[#10b981] border-[#10b981]'
                    : 'text-[#4a5568] border-transparent hover:text-[#94a3b8] hover:bg-[#111827]/60'
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon className={cn('w-4 h-4 flex-shrink-0', isActive ? 'text-[#10b981]' : '')} />
                  <div className="hidden lg:block min-w-0 flex-1">
                    <div className={cn('font-bold tracking-wider text-[10px]', isActive ? 'text-[#10b981]' : 'text-[#94a3b8]')}>
                      {label}
                    </div>
                  </div>
                </>
              )}
            </NavLink>
          ))}
        </nav>

        <div className="px-2 py-2 border-t border-[#1e2d40]">
          <div className="hidden lg:block text-[9px] text-[#1f2937] text-center tracking-widest">v2.0 · ZOOPZOOP SYSTEM</div>
        </div>
      </aside>

      {/* 본문 */}
      <div className="flex-1 flex flex-col min-w-0 min-h-0">
        {/* 상단 바는 좌·중·우 세 자리로 고정한다.
            휴대폰은 3열 그리드다: 양옆 칸은 `minmax(max-content, 1fr)` 이라 자리가 남으면
            같은 폭(로고가 정가운데)이고, 한쪽이 넓으면 그쪽이 내용만큼 커지고 로고가
            비켜선다. 예전에는 로고를 절대 위치로 가운데 두어, 비로그인(테마·로그인·회원가입)
            일 때 테마 버튼이 로고 **밑에** 깔려 누르면 포트폴리오로 이동했다 (모바일 검수
            shell-03). 넓은 화면(md+)은 예전처럼 flex 한 줄이다. */}
        {/* 위쪽 safe-area(홈 화면에 추가해 전체 화면으로 열었을 때의 상태 표시줄)만큼 키우고 그만큼 띄운다.
            일반 브라우저와 데스크탑은 0 이라 예전 h-12 그대로다. */}
        {/* 380px 미만은 여백·간격을 줄인다. 비로그인 줄(시장·로고·테마·로그인·회원가입)이 360 에서
            2px, 320 에서 34px 넘쳐 '회원가입' 이 잘렸다 (모바일 최종 점검). 340 미만은 로고까지 뺀다 —
            포트폴리오로 가는 길은 하단 탭에도 있다. 오른쪽 묶음은 col-start-3 으로 자리를 고정해
            로고가 빠져도 가운데 칸으로 밀려오지 않는다. */}
        <header className="relative h-[calc(3rem+env(safe-area-inset-top))] pt-[env(safe-area-inset-top)] flex-shrink-0 grid grid-cols-[minmax(max-content,1fr)_auto_minmax(max-content,1fr)] items-center gap-1.5 px-3 max-[379px]:gap-1 max-[379px]:px-2 sm:gap-3 sm:px-4 md:flex border-b border-[#1e2d40] bg-[#060b14]">
          <div className="flex-shrink-0 justify-self-start">
            <MarketSwitch />
          </div>

          {/* 모바일에는 사이드바가 없으므로 로고를 상단 바 가운데 둔다.
              로고 그림만 둔다 — 그 아래 'ZOOPZOOP' 8px 글씨는 읽히지 않았다 (shell-10).
              이름은 aria-label · alt 로 남긴다. 누르는 자리는 40px. */}
          <div className="justify-self-center md:hidden max-[339px]:hidden">
            <Link to="/terminal" aria-label="ZOOPZOOP 포트폴리오로 이동"
                  className="flex h-[40px] w-[40px] items-center justify-center rounded-lg active:opacity-70">
              <LogoMark size={28} className="h-[28px] w-[28px] flex-shrink-0 object-contain" />
            </Link>
          </div>

          <div className="col-start-3 ml-auto flex flex-shrink-0 items-center gap-1.5 justify-self-end max-[379px]:gap-1 sm:gap-3">
            <ThemeToggle />
            <UserMenu />
          </div>
        </header>

        {/* 서버가 계정을 확인하지 못하는 동안(503·네트워크)의 안내. 이게 없으면
            로그인한 사람이 이유 없이 로그아웃된 화면을 본다 (ISSUES Q-41). */}
        {user && serverUnreachable && (
          <div role="status"
               className="note note-warn flex-shrink-0 rounded-none border-x-0 border-t-0 px-3 py-1.5 text-center text-[11px]">
            서버에 일시적으로 연결할 수 없습니다. 자동으로 다시 시도합니다.
          </div>
        )}

        {/* 아래쪽 safe-area 는 휴대폰에서는 하단 탭 바가 띄운다(본문은 그 위에서 끝난다 — 여기서도
            띄우면 두 겹이 된다). 탭 바가 없는 넓은 화면(가로로 돌린 휴대폰은 md 이상)에서는 본문이
            화면 아래 끝에 닿으므로 본문이 띄운다. */}
        <main ref={mainRef} className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden md:pb-[env(safe-area-inset-bottom)]">
          {/* 화면 하나가 렌더 중에 죽어도 상단 바·하단 탭·고지는 남는다. 경계가 없으면
              앱 전체가 빈 화면이 되어 탭도 시장도 못 바꿨다 (shell-12). 주소가 바뀌면 새로 시작한다. */}
          <RouteErrorBoundary key={pathname}>
            {/* 화면은 따로 받는다 (App.tsx · lib/lazyPage). 첫 화면은 받은 뒤에 그리므로 이 대기는
                다른 화면으로 옮길 때만 잠깐 보인다 — 높이를 잡아 고지 줄이 위로 튀지 않게 한다. */}
            <Suspense fallback={<div className="min-h-[60vh]" aria-busy="true" />}>
              <Outlet />
            </Suspense>
          </RouteErrorBoundary>

          {/* 면책 고지 — 라우팅되는 다섯 화면 전부가 이 레이아웃 안에 있으므로
              여기 한 번만 두면 모든 화면에 나온다. 화면마다 따로 적으면 하나가
              빠지고, 빠진 사실은 아무 데도 안 남는다.
              화면 하단에 고정하지 않고 **본문 스크롤의 맨 끝**에 둔다 (사용자 요청,
              2026-10) — 고정 줄이 휴대폰에서 화면을 80px 넘게 가렸다. 화면 높이를
              꽉 채우는 페이지(h-full)도 그 아래에 이어 붙으므로 끝까지 내리면 보인다.
              모바일도 같은 문구다 — 예전 모바일용 한 문장에는 법정 사항이 빠져 있었다
              (Disclaimer.tsx 참고). */}
          <div className="border-t border-[#1e2d40] bg-[#060b14] px-3 py-3">
            <Disclaimer />
            {/* AI 사전고지 (AI 기본법 제31조①, 시행령 제23조①2호: 화면 표시). DISCLAIMER_TEXT 는
                백엔드 사본(disclaimer.py)과 글자 단위로 같아야 해서 거기에 붙이지 않고 따로 한 줄로 둔다. */}
            <p className="mt-1 text-[10px] leading-relaxed text-[#475569]">{AI_NOTICE}</p>
            {/* 정책 링크 — '개인정보 처리방침' 은 굵게·밝게 다른 링크와 구별한다 (표준 개인정보 보호지침 제20조①). */}
            <nav aria-label="정책·문의" className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
              <Link to={PRIVACY_PATH} className="font-bold text-[#e2e8f0] hover:text-[#10b981]">개인정보 처리방침</Link>
              <Link to={TERMS_PATH} className="text-[#94a3b8] hover:text-[#10b981]">이용약관</Link>
              <a href={`mailto:${OPERATOR.email}`} className="text-[#94a3b8] hover:text-[#10b981]">
                문의 {OPERATOR.email}
              </a>
            </nav>
          </div>
        </main>

        {/* 모바일 하단 탭 바.
            화면 아래에 두는 이유는 한 손으로 잡았을 때 엄지가 닿는 곳이라서다.
            홈 인디케이터가 있는 기기에서 가려지지 않도록 safe-area 만큼 띄운다. */}
        <nav className="md:hidden flex-shrink-0 flex items-stretch border-t border-[#1e2d40] bg-[#060b14] pb-[env(safe-area-inset-bottom)]">
          {navItems.map(({ to, icon: Icon, short }) => (
            <NavLink
              key={to}
              to={to}
              end={to === '/'}
              className={({ isActive }) =>
                cn(
                  // 탭 하나가 최소 48px 높이 — 손가락으로 정확히 누를 수 있는 크기다.
                  'flex-1 min-w-0 flex flex-col items-center justify-center gap-0.5 py-2 min-h-[52px] transition-colors',
                  isActive ? 'text-[#10b981]' : 'text-[#64748b]'
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon className={cn('w-5 h-5 flex-shrink-0', isActive ? 'text-[#10b981]' : '')} />
                  <span className="text-[10px] font-bold leading-none truncate max-w-full px-0.5">
                    {short}
                  </span>
                </>
              )}
            </NavLink>
          ))}
        </nav>
      </div>
    </div>
  )
}
