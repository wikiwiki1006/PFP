/**
 * components/portfolio/BriefEdgeTab.tsx
 * ─────────────────────────────────────
 * 휴대폰 포트폴리오 화면 — 오른쪽 가장자리에 붙은 '브리핑·뉴스' 탭. 누르면 전날 브리핑·AI 피드백·뉴스
 * 패널이 오른쪽에서 밀려 들어온다(마지막으로 본 탭으로). 위아래로 끌어 자리를 옮기고, 그 자리는 기억한다.
 *
 * 운영자 요청 2026-12-04: 본문 중간(보유 종목 다음)의 카드는 스크롤해야 보여 눈에 띄지 않았다.
 *
 * 예전 가장자리 세로 탭(모바일 감사 T-02)이 검색 버튼·휴지통·도넛 비율을 덮고 그 누름을 가로챘던 일을 되풀이하지
 * 않도록:
 *  · 폭 24px — 본문 오른쪽 여백(12~16px)을 조금 넘는 만큼만 덮는다.
 *  · 끌어서 옮길 수 있고(문턱 6px — 그 아래는 누름), 옮긴 자리는 이 브라우저에 남는다 (edgeTabPosition.ts).
 *  · 위로는 상단 바, 아래로는 하단 탭 바·홈 인디케이터를 넘지 않는다 — 화면 크기·방향이 바뀌면 다시 잰다.
 *  · 패널·입력 시트(MobileSheet)·확인 창·종목 상세처럼 화면을 덮는 창이 열리면 오른쪽으로 숨는다.
 *    기능 안내(투어)만은 예외다 — 투어의 '전날 브리핑' 단계가 이 탭을 가리킨다(data-tour="brief-mobile").
 *    투어 막이 화면 전체를 덮으므로 탭이 눌릴 일은 없다.
 *
 * document.body 로 포털한다 — 본문의 등장 동작(data-reveal)이 조상에 transform 을 걸면 fixed 가 그 조상에 묶인다.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronLeft } from 'lucide-react'
import { cn } from '@/lib/utils'
import {
  EDGE_TAB_KEY, EDGE_TAB_KEY_STEP, edgeTabDefault, edgeTabFrac, edgeTabRange, edgeTabTop, isEdgeTabDrag, parseEdgeTabFrac,
  type EdgeTabRange,
} from './edgeTabPosition'

interface Props {
  onOpen: () => void
  /** 이 화면이 아는 '덮는 창' — 브리핑 패널·종목 상세. 그 밖의 창은 아래 useOtherModalOpen 이 찾는다. */
  hidden: boolean
  /** 가로로 눕힌 휴대폰(폭 768 이상 · 키 낮은 터치) — `md:` 로 숨기지 않는다. */
  shortWide: boolean
}

/** 옮겨 둔 자리 — 없으면 null (처음 자리는 화면 방향에 따라 edgeTabDefault). */
function readFrac(): number | null {
  try { return parseEdgeTabFrac(localStorage.getItem(EDGE_TAB_KEY)) } catch { return null }
}
function writeFrac(frac: number) {
  try { localStorage.setItem(EDGE_TAB_KEY, frac.toFixed(4)) } catch { /* 저장 못 해도 이번 화면에서는 그 자리에 있다 */ }
}

/**
 * 화면을 덮는 다른 창(aria-modal)이 열려 있는가. 입력 시트·확인 창·로그인 창은 이 화면 밖(HoldingsPanel·
 * 앱 루트)의 상태라, 그 상태를 끌어오는 대신 문서에서 찾는다. 투어(data-tour-overlay)와 그려지지 않은 창
 * (가로 휴대폰에서 md:hidden 인 MobileSheet 등)은 세지 않는다.
 */
function anyBlockingModal(): boolean {
  for (const el of document.querySelectorAll<HTMLElement>('[aria-modal="true"]')) {
    if (el.closest('[data-tour-overlay]')) continue
    if (el.getClientRects().length > 0) return true
  }
  return false
}
function useOtherModalOpen(): boolean {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    let raf = 0
    const check = () => { raf = 0; setOpen(anyBlockingModal()) }
    const schedule = () => { if (!raf) raf = requestAnimationFrame(check) }
    check()
    const mo = new MutationObserver(schedule)
    mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'aria-modal'] })
    window.addEventListener('resize', schedule)
    return () => {
      mo.disconnect()
      window.removeEventListener('resize', schedule)
      if (raf) cancelAnimationFrame(raf)
    }
  }, [])
  return open
}

/** 아래쪽 safe-area(홈 인디케이터) — CSS env() 를 JS 에서 읽는 방법은 그 값을 쓴 요소를 재는 것뿐이다. */
function safeAreaBottom(): number {
  const probe = document.createElement('div')
  probe.style.cssText = 'position:fixed;visibility:hidden;pointer-events:none;height:0;padding-bottom:env(safe-area-inset-bottom,0px)'
  document.body.appendChild(probe)
  const v = parseFloat(getComputedStyle(probe).paddingBottom) || 0
  probe.remove()
  return v
}

/** 움직일 수 있는 구간 — 본문(<main>)의 위·아래 끝. 본문이 없으면 화면 전체. */
function measureRange(tabH: number): EdgeTabRange {
  const vh = window.innerHeight
  const main = document.querySelector('main')
  const r = main?.getBoundingClientRect()
  // 하단 탭 바가 있으면 본문이 그 위에서 끝난다(탭 바가 safe-area 를 띄운다). 탭 바가 없는 가로 화면은
  // 본문이 화면 끝까지 오므로 홈 인디케이터만큼 뺀다.
  const bottom = Math.min(r ? r.bottom : vh, vh - safeAreaBottom())
  return edgeTabRange({ top: r ? Math.max(0, r.top) : 0, bottom }, tabH)
}

export default function BriefEdgeTab({ onOpen, hidden, shortWide }: Props) {
  const btnRef = useRef<HTMLButtonElement>(null)
  // 사용자가 옮긴 자리(비율). null 이면 아직 안 옮겼다 — 화면을 돌리면 그 방향의 처음 자리로.
  const fracRef = useRef<number | null>(readFrac())
  const shortWideRef = useRef(shortWide)
  shortWideRef.current = shortWide
  const rangeRef = useRef<EdgeTabRange | null>(null)
  const [top, setTop] = useState<number | null>(null)
  const [dragging, setDragging] = useState(false)
  const drag = useRef<{ id: number; y0: number; top0: number; moved: boolean } | null>(null)
  // 끌기를 마친 손을 떼면 브라우저가 click 을 한 번 더 보낼 수 있다 — 그건 여는 누름이 아니다. 보낼지는
  // 브라우저마다 달라(터치는 대개 안 보낸다) 깃발로 두면 다음 진짜 누름을 삼킨다. 끝낸 시각으로 가른다.
  const dragEndedAt = useRef(0)
  const otherModal = useOtherModalOpen()
  const isHidden = hidden || otherModal

  const place = useCallback(() => {
    const el = btnRef.current
    if (!el) return
    const range = measureRange(el.offsetHeight)
    rangeRef.current = range
    setTop(edgeTabTop(fracRef.current ?? edgeTabDefault(shortWideRef.current), range))
  }, [])

  // 그리기 전에 자리를 잡는다 (첫 프레임에 엉뚱한 자리에서 튀지 않게). 화면 크기·방향·주소창이 바뀌면 다시.
  useLayoutEffect(() => {
    place()
    const onResize = () => place()
    window.addEventListener('resize', onResize)
    window.addEventListener('orientationchange', onResize)
    window.visualViewport?.addEventListener('resize', onResize)
    // 상단의 '서버에 연결할 수 없습니다' 줄처럼 본문 윗변이 화면 크기와 상관없이 움직일 때도 따라간다.
    const main = document.querySelector('main')
    const ro = typeof ResizeObserver !== 'undefined' && main ? new ResizeObserver(onResize) : null
    if (ro && main) ro.observe(main)
    return () => {
      window.removeEventListener('resize', onResize)
      window.removeEventListener('orientationchange', onResize)
      window.visualViewport?.removeEventListener('resize', onResize)
      ro?.disconnect()
    }
  }, [place])
  // 세로 ↔ 가로 전환(shortWide 가 바뀜)은 resize 보다 늦게 올 수 있다 — 그때 한 번 더.
  useLayoutEffect(() => { place() }, [shortWide, place])

  const moveTo = (nextTop: number, persist: boolean) => {
    const range = rangeRef.current
    if (!range) return
    const frac = edgeTabFrac(nextTop, range)
    fracRef.current = frac
    setTop(edgeTabTop(frac, range))
    if (persist) writeFrac(frac)
  }

  const onPointerDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return
    // 끌기 시작 전에 구간을 다시 잰다 — 마지막으로 잰 뒤 본문이 바뀌었을 수 있다.
    place()
    drag.current = { id: e.pointerId, y0: e.clientY, top0: top ?? 0, moved: false }
    try { e.currentTarget.setPointerCapture(e.pointerId) } catch { /* 포인터가 이미 사라졌다 */ }
  }
  const onPointerMove = (e: React.PointerEvent<HTMLButtonElement>) => {
    const d = drag.current
    if (!d || d.id !== e.pointerId) return
    const dy = e.clientY - d.y0
    if (!d.moved && !isEdgeTabDrag(dy)) return
    if (!d.moved) { d.moved = true; setDragging(true) }
    moveTo(d.top0 + dy, false)
  }
  const endDrag = (e: React.PointerEvent<HTMLButtonElement>) => {
    const d = drag.current
    if (!d || d.id !== e.pointerId) return
    drag.current = null
    if (d.moved) {
      setDragging(false)
      if (fracRef.current != null) writeFrac(fracRef.current)
      dragEndedAt.current = performance.now()
    }
  }

  const onClick = () => {
    if (performance.now() - dragEndedAt.current < 400) return
    onOpen()
  }

  // 키보드: Enter·Space 는 button 기본 동작(열기). 위·아래 화살표로 자리를 옮긴다.
  const onKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>) => {
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
    e.preventDefault()
    place()
    moveTo((top ?? 0) + (e.key === 'ArrowUp' ? -EDGE_TAB_KEY_STEP : EDGE_TAB_KEY_STEP), true)
  }

  return createPortal(
    <button
      ref={btnRef}
      type="button"
      data-tour="brief-mobile"
      data-testid="brief-edge-tab"
      aria-label="전날 브리핑 · AI 피드백 · 뉴스 열기 (위아래로 끌거나 화살표 키로 자리 이동)"
      aria-hidden={isHidden || undefined}
      tabIndex={isHidden ? -1 : 0}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onClick={onClick}
      onKeyDown={onKeyDown}
      onContextMenu={e => e.preventDefault()}
      style={{
        top: top ?? 0,
        right: 'env(safe-area-inset-right, 0px)',
        visibility: top == null ? 'hidden' : undefined,
        touchAction: 'none',
        WebkitTouchCallout: 'none',
      }}
      className={cn(
        'brief-edge-tab fixed z-30 flex w-6 flex-col [align-items:center] gap-1 rounded-l-lg border border-r-0 py-2.5',
        'font-bold select-none',
        'transition-[transform,opacity] duration-200 ease-out',
        !shortWide && 'md:hidden',
        isHidden ? 'translate-x-full opacity-0 pointer-events-none' : 'translate-x-0 opacity-100',
        dragging && 'brief-edge-tab--drag',
      )}
    >
      <ChevronLeft aria-hidden="true" className="h-3.5 w-3.5 flex-shrink-0" strokeWidth={2.5} />
      {/* 세로쓰기도 높이가 모자라면 두 번째 열로 접힌다 — nowrap 으로 한 줄. */}
      <span aria-hidden="true" style={{ writingMode: 'vertical-rl', whiteSpace: 'nowrap', letterSpacing: '0.02em' }}>브리핑·뉴스</span>
    </button>,
    document.body,
  )
}
