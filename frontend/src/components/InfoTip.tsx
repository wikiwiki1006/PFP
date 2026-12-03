/**
 * (i) 설명 단추 — 누르면 쉬운 말 풀이 상자를 열고, 다시 누르기·바깥 누르기·Esc·스크롤로 닫는다.
 *
 * 포트폴리오 화면의 두 수익률('보유 종목 수익' · 예전 '총자산 수익률')이 같은 것으로 읽혔다
 * (+48.75% 대 +4.35%, 운영자 보고 2026-12-02). title 툴팁은 휴대폰에서 안 보이므로 눌러서
 * 여는 풀이를 단다. (지금은 '보유 종목 수익' 과 그래프 탭 '종목 수익률'·'기간별 수익' 옆.)
 *
 * 상자는 body 에 고정 위치로 띄우고 자리는 `placePopover`(lib/optimizerLayout — 최적화 화면의
 * 용어 풀이와 같은 계산)가 화면 안으로 민다. 지표 띠는 md 이상에서 가로 스크롤 상자라
 * 안에 absolute 로 두면 잘린다.
 */
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Info, X } from 'lucide-react'

import { placePopover } from '@/lib/optimizerLayout'
import { cn } from '@/lib/utils'
import { useIsMobile } from '@/lib/useIsMobile'

const TIP_WIDTH = 280

export default function InfoTip({ label, title, children, testId }: {
  /** 단추의 aria-label — 예: '보유 종목 수익 설명'. */
  label: string
  /** 상자 머리 제목 — 예: '보유 종목 수익'. */
  title: string
  children: ReactNode
  testId?: string
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState<{ left: number; top: number; width: number } | null>(null)
  const btnRef = useRef<HTMLButtonElement>(null)
  const popRef = useRef<HTMLDivElement>(null)
  const isMobile = useIsMobile()

  useLayoutEffect(() => {
    if (!open) { setPos(null); return }
    const place = () => {
      const a = btnRef.current?.getBoundingClientRect()
      const p = popRef.current
      if (!a || !p) return
      const vw = window.innerWidth
      // 휴대폰은 양옆 16px 을 남긴 화면 폭 상자, 데스크탑은 고정 폭.
      setPos(placePopover(
        { left: a.left, top: a.top, bottom: a.bottom },
        { width: isMobile ? vw - 32 : TIP_WIDTH, height: p.offsetHeight },
        { width: vw, height: window.innerHeight },
        { gutter: isMobile ? 16 : 8 },
      ))
    }
    place()
    const close = () => setOpen(false)
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node
      if (btnRef.current?.contains(t) || popRef.current?.contains(t)) return
      setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setOpen(false); btnRef.current?.focus() }
    }
    // 본문이 스크롤 상자라 capture 로 받는다 — 상자가 단추에서 떨어져 떠 있지 않게.
    window.addEventListener('scroll', close, true)
    window.addEventListener('resize', close)
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('scroll', close, true)
      window.removeEventListener('resize', close)
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, isMobile])

  return (
    <>
      {/* 누름 칸 40px(휴대폰 최소선 — styles/mobile.css 의 button min-height 40px 과 같은 값) —
          음수 여백 13px 로 줄 높이·폭은 아이콘(14px) 만큼만 쓴다. rem 이 아니라 px 로 적는다:
          이 앱의 1rem 은 16px 이 아니라 h-8 이 38px 로 나왔다. */}
      <button ref={btnRef} type="button" aria-label={label} aria-expanded={open}
        aria-haspopup="dialog" data-testid={testId}
        onClick={e => { e.stopPropagation(); setOpen(o => !o) }}
        className={cn(
          'relative inline-flex h-[40px] w-[40px] -m-[13px] flex-shrink-0 items-center justify-center rounded-full align-middle',
          'text-[#64748b] hover:text-[#cbd5e1] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[#94a3b8]',
          open && 'text-[#cbd5e1]',
        )}>
        <Info className="h-[14px] w-[14px]" aria-hidden="true" />
      </button>
      {open && createPortal(
        <div ref={popRef} role="dialog" aria-label={title} data-info-tip=""
          className="fixed z-[1000] rounded-lg border border-[#2d3f56] bg-[#111827] px-3 py-2.5 text-left text-[12px] font-normal normal-case leading-relaxed tracking-normal text-[#cbd5e1] shadow-xl break-keep whitespace-normal"
          style={{
            left: pos?.left ?? 0, top: pos?.top ?? 0,
            width: pos?.width ?? (isMobile ? 'calc(100vw - 32px)' : TIP_WIDTH),
            // 자리를 재기 전 한 프레임은 숨긴다 — 0,0 에서 번쩍이지 않게.
            visibility: pos ? 'visible' : 'hidden',
          }}>
          <div className="mb-1 flex flex-nowrap items-center justify-between gap-2">
            <strong className="block text-[12px] text-[#e2e8f0]">{title}</strong>
            <button type="button" aria-label="설명 닫기" onClick={() => setOpen(false)}
              className="-my-2 -mr-2 inline-flex h-8 w-8 shrink-0 items-center justify-center text-[#94a3b8] hover:text-[#e2e8f0]">
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
          {children}
        </div>,
        document.body,
      )}
    </>
  )
}
