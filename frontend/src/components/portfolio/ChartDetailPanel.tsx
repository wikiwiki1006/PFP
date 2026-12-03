/**
 * components/portfolio/ChartDetailPanel.tsx
 * ─────────────────────────────────────────
 * 휴대폰에서 포트폴리오 그래프('종목 수익률' · '기간별 수익')를 톡 치면 **차트 바로 아래** 열리는 상세 칸의 틀.
 * (2026-12-04 — 예전에는 차트 위에 겹쳐 띄워 차트를 가리고, 길면 아래 탭까지 덮었다.)
 *
 *   · 페이지 흐름 안에 있다 — 길면 아래 내용을 밀어낸다(겹치지 않는다). 톡 했을 때만 열린다.
 *   · 머리줄 오른쪽 × 로 닫는다 (같은 날·같은 막대를 다시 톡 쳐도 닫힌다 — 부르는 쪽이 처리).
 *   · 처음 열릴 때 칸의 윗부분이 화면 밖(아래 탭 막대 뒤)이면 그만큼만 살짝 올린다 — 톡 친 차트가
 *     화면 위로 사라지지 않게 위쪽 여유를 남긴다.
 *   · 바탕은 페이지 그대로(테두리만) — 글자 색은 라이트 테마가 바꾸는 클래스 색을 쓴다.
 */
import { useEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'
import { motionEnabled } from '@/lib/revealObserver'

/** 세로로 스크롤되는 가장 가까운 조상 (이 앱은 `<main>` 이 스크롤한다). 없으면 null = 창. */
function scrollParent(el: HTMLElement): HTMLElement | null {
  for (let p = el.parentElement; p; p = p.parentElement) {
    const oy = getComputedStyle(p).overflowY
    if ((oy === 'auto' || oy === 'scroll') && p.scrollHeight > p.clientHeight) return p
  }
  return null
}

export default function ChartDetailPanel({ testId, title, aside, onClose, children, framed = true }: {
  testId: string
  /** false = 이미 테두리 안(차트 틀)에 있다 — 윗선 하나로 차트와 가른다. */
  framed?: boolean
  /** 머리줄 왼쪽 (날짜 · 기간 이름) */
  title: ReactNode
  /** 머리줄 오른쪽, × 앞 (그날 수익률 등) */
  aside?: ReactNode
  onClose: () => void
  children: ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  // 처음 열릴 때만 — 다른 날로 바꿀 때마다 화면이 움직이면 산만하다.
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const box = scrollParent(el)
    const r = el.getBoundingClientRect()
    const top = box ? box.getBoundingClientRect().top : 0
    const bottom = box ? box.getBoundingClientRect().bottom : window.innerHeight
    const want = Math.min(r.height, 180)          // 칸 윗부분 이만큼은 보이게
    const over = r.top + want - (bottom - 8)
    const room = r.top - top - 160                // 차트가 위로 다 사라지지는 않게
    const by = Math.min(over, room)
    if (by <= 0) return
    const behavior: ScrollBehavior = motionEnabled() ? 'smooth' : 'auto'
    if (box) box.scrollBy({ top: by, behavior })
    else window.scrollBy({ top: by, behavior })
  }, [])

  return (
    <div ref={ref} data-testid={testId} className={framed
      ? 'mx-1 mt-2 mb-1 rounded border border-[#1e2d40] px-2.5 pt-1.5 pb-2'
      : 'border-t border-[#1e2d40] px-2.5 pt-1.5 pb-2'}>
      <div className="flex flex-nowrap items-center justify-between gap-2">
        <div className="min-w-0 flex flex-nowrap items-baseline gap-2">{title}</div>
        <div className="flex flex-shrink-0 flex-nowrap items-center gap-1">
          {aside}
          <button type="button" onClick={onClose} aria-label="닫기" data-testid={`${testId}-close`}
            className="-mr-2 flex h-9 w-9 items-center justify-center text-[#64748b] hover:text-[#e2e8f0]">
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>
      {children}
    </div>
  )
}
