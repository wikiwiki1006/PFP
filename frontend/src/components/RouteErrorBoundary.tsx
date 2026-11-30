/**
 * components/RouteErrorBoundary.tsx
 * ─────────────────────────────────
 * 화면(라우트) 하나가 렌더 중에 예외를 던져도 앱 골격은 살아 있게 한다.
 *
 * 경계가 없으면 React 는 트리 전체를 내린다 — 상단 바·하단 탭·면책 고지까지 사라져
 * 배경색만 남고, 휴대폰에서는 탭도 시장도 바꿀 수 없어 새로고침 말고는 빠져나갈 길이
 * 없었다 (모바일 검수 shell-12: 'tickerName is not defined' 로 앱 전체가 백지).
 *
 * Layout 이 `key={pathname}` 으로 감싸므로 다른 화면으로 옮기면 새로 시작한다.
 * 실패는 숨기지 않는다 — 콘솔에 원래 예외를 남기고 화면에 '열지 못했다' 고 말한다.
 */
import { Component, type ErrorInfo, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle } from 'lucide-react'

interface Props { children: ReactNode }
interface State { failed: boolean }

export default class RouteErrorBoundary extends Component<Props, State> {
  state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('[RouteErrorBoundary] 화면 렌더 실패', error, info.componentStack)
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <div role="alert" className="flex min-h-[60vh] items-center justify-center px-4 py-10">
        <div className="w-full max-w-sm rounded-2xl border border-[#1e2d40] bg-[#060b14] p-6 text-center">
          <AlertTriangle size={26} className="mx-auto mb-3 text-[#f59e0b]" />
          <h2 className="break-keep text-base font-semibold text-[#e2e8f0]">이 화면을 열지 못했습니다</h2>
          <p className="mt-2 break-keep text-sm leading-relaxed text-[#7d8ca3]">
            일시적인 문제일 수 있습니다. 다시 시도하거나 포트폴리오 화면으로 이동해 주세요.
          </p>
          <div className="mt-5 grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => this.setState({ failed: false })}
              className="h-11 rounded-lg border border-[#2d3f56] text-sm font-medium text-[#94a3b8] transition hover:bg-[#0d1526]"
            >
              다시 시도
            </button>
            <Link
              to="/terminal"
              onClick={() => this.setState({ failed: false })}
              className="flex h-11 items-center justify-center rounded-lg bg-[#10b981] text-sm font-semibold text-white transition hover:bg-[#059669]"
            >
              포트폴리오로
            </Link>
          </div>
        </div>
      </div>
    )
  }
}
