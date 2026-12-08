/**
 * components/SuggestionList.tsx
 * ─────────────────────────────
 * 종목 입력칸 아래에 뜨는 제안 목록. **`document.body` 에 포털로 띄운다.**
 *
 * 예전에는 각 입력칸 옆에 `absolute` 로 붙였다. z-index 를 아무리 올려도
 * 조상 중 하나가 `overflow: hidden/auto` 면 그 경계에서 잘린다 — 포트폴리오의
 * 종목 추가 칸은 보유 패널(`overflow-hidden`) 안에 있어서 다섯 줄 중 첫 줄만
 * 보이고 나머지는 '섹터 비중' 패널 뒤로 사라졌다 (실측: elementFromPoint 가
 * 2~5번째 줄 자리에서 '섹터 비중' 머리글과 도넛을 돌려줬다). 설정 마법사도
 * 마지막 줄이 하단 '취소' 버튼 밑에 깔렸다. z-index 는 같은 쌓임 맥락 안에서만
 * 순서를 정할 뿐, 잘림은 못 푼다.
 *
 * 그래서 목록을 잘라낼 수 있는 조상에서 아예 빼내고, 입력칸의 화면 좌표로
 * `position: fixed` 배치한다. 열려 있는 동안 스크롤(어느 조상이든 — capture)과
 * 창 크기 변화에 따라 다시 잰다.
 *
 * z-index 는 종목 상세 모달(9999) 보다 위다. 그 모달 안의 검색칸도 이 목록을
 * 쓰고, 모바일 매수/매도 팝업(110)·설정 마법사(100) 도 그보다 아래다.
 *
 * 키보드 판정(↑↓·Enter)은 여기서 하지 않는다 — 입력칸을 가진 쪽이
 * `lib/suggestions.ts` 의 순수 함수로 한다. 이 컴포넌트는 그리기만 한다.
 */
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { cn } from '@/lib/utils'
import { KR_PRICE_SOURCE } from '@/lib/dataSources'
import { useMarket } from '@/lib/useMarket'
import { pickOnRelease, type Suggestion } from '@/lib/suggestions'
import { placeSuggestions, intersectBounds, NARROW_W, type SugPlacement } from './suggestionPlacement'

/** 인라인 색을 쓰는 화면(종목 상세 모달)용. 주면 클래스 대신 이 색으로 그린다. */
export interface SuggestionPalette {
  bg: string
  border: string
  text: string
  muted: string
  hover: string
}

interface Props<T extends Suggestion> {
  /** 목록을 붙일 기준 요소 — 보통 입력칸. */
  anchorRef: React.RefObject<HTMLElement | null>
  open: boolean
  items: readonly T[]
  /** 키보드로 강조한 줄. 없으면 -1. */
  highlighted: number
  onPick: (item: T) => void
  minWidth?: number
  palette?: SuggestionPalette
  /** 항목이 없을 때 목록 자리에 보일 안내 (조회 검색이 아무것도 못 찾음). 없으면 빈 목록은 안 그린다. */
  emptyText?: string | null
}

export const SUGGESTION_Z = 10050

/** 입력칸을 감싼 세로 스크롤 영역 — 좁은 화면에서 목록을 그 안에 가둔다.
 *  가로 스크롤 줄(overflow-x:auto 면 y 도 auto 로 계산된다)은 높이가 낮아 제외한다. */
function scrollParentRect(el: HTMLElement): { top: number; bottom: number } | null {
  let a = el.parentElement
  while (a && a !== document.body && a !== document.documentElement) {
    const oy = getComputedStyle(a).overflowY
    if (oy === 'auto' || oy === 'scroll') {
      const r = a.getBoundingClientRect()
      // 120px: 가로 스크롤 줄(40~60px)은 거르고, 키보드에 눌린 마법사 본문(약 160px)은
      // 잡는다 — 거기서 벗어나면 목록이 하단 '취소/다음' 을 덮었다.
      if (r.height >= 120) return { top: r.top, bottom: r.bottom }
    }
    a = a.parentElement
  }
  return null
}

/**
 * 한 줄에 무엇을 쓸지 — 한국은 **이름만**, 미국은 티커 + 이름.
 *
 * 한국 코드는 아무것도 알려 주지 않는다. 이름을 못 받았으면(수집 실패 등)
 * 티커를 쓴다 — 빈 줄은 무슨 종목인지 전혀 알 수 없다.
 */
export function SuggestionRow({ item, market, palette }: {
  item: Suggestion
  market: string
  palette?: SuggestionPalette
}) {
  // 다른 시장의 종목(조회 검색 — lib/suggestions mergeCrossMarket)은 **그 종목의 시장** 모양으로
  // 그리고 끝에 시장 표시를 단다: 미국 화면의 삼성전자는 '삼성전자 · 한국'.
  const rowMarket = item.market ?? market
  const badge = item.market && item.market !== market ? (
    palette
      ? <span style={{ marginLeft: 'auto', flexShrink: 0, fontSize: 10, color: palette.muted, border: `1px solid ${palette.border}`, borderRadius: 4, padding: '0 4px' }}>{MARKET_BADGE[item.market]}</span>
      : <span className="ml-auto flex-shrink-0 rounded border border-[#1e2d40] px-1 text-[10px] text-[#94a3b8]">{MARKET_BADGE[item.market]}</span>
  ) : null
  if (rowMarket === 'KR') {
    const label = item.name?.trim() || item.ticker
    return palette
      ? <><span style={{ color: palette.text, fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{label}</span>{badge}</>
      : <><span className="font-bold text-[13px] truncate">{label}</span>{badge}</>
  }
  return palette ? (
    <>
      <span style={{ color: palette.text, fontFamily: 'monospace', fontWeight: 700, flexShrink: 0 }}>{item.ticker}</span>
      <span style={{ color: palette.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{item.name}</span>
      {badge}
    </>
  ) : (
    <>
      <span className="font-mono font-bold text-[13px] flex-shrink-0">{item.ticker}</span>
      <span className="text-[11px] text-[#94a3b8] truncate">{item.name}</span>
      {badge}
    </>
  )
}

const MARKET_BADGE: Record<'US' | 'KR', string> = { US: '미국', KR: '한국' }

export default function SuggestionList<T extends Suggestion>({
  anchorRef, open, items, highlighted, onPick, minWidth = 220, palette, emptyText,
}: Props<T>) {
  const market = useMarket()
  const [place, setPlace] = useState<SugPlacement | null>(null)
  const [hover, setHover] = useState(-1)
  const listRef = useRef<HTMLDivElement>(null)
  const notice = items.length === 0 && emptyText ? emptyText : null
  const visible = open && (items.length > 0 || !!notice)

  // 이번에 열린 뒤 입력칸을 위로 올려 봤는가 — 한 번만 올린다(계속 올리면 화면이 튄다).
  const scrolledRef = useRef(false)
  useEffect(() => { if (!visible) scrolledRef.current = false }, [visible])

  const measure = useCallback(() => {
    const el = anchorRef.current
    if (!el) { setPlace(null); return }
    const r = el.getBoundingClientRect()
    const vw = window.innerWidth
    // 보이는 영역은 visualViewport 로 잰다. iOS 는 화상 키보드가 떠도 innerHeight 가
    // 그대로라, innerHeight 로 재면 목록이 키보드 뒤로 펼쳐진다 (모바일 검수 shell-06).
    const vv = window.visualViewport
    const view = vv
      ? { top: vv.offsetTop, bottom: vv.offsetTop + vv.height, width: vw }
      : { top: 0, bottom: window.innerHeight, width: vw }
    const narrow = vw < NARROW_W
    const bounds = narrow ? intersectBounds(view, scrollParentRect(el)) : view
    const { place: p, wantScroll } = placeSuggestions(
      { top: r.top, bottom: r.bottom, left: r.left, width: r.width },
      bounds, window.innerHeight, minWidth, scrolledRef.current,
    )
    setPlace(p)
    if (wantScroll) {
      // 아래에 세 줄도 안 들어간다 — 입력칸을 스크롤 영역 위쪽으로 올려 자리를 만든다.
      // 스크롤 이벤트가 다시 measure 를 부른다.
      scrolledRef.current = true
      el.scrollIntoView({ block: 'start', behavior: 'auto' })
    }
  }, [anchorRef, minWidth])

  useLayoutEffect(() => {
    if (!visible) return
    measure()
  }, [visible, items.length, measure])

  useEffect(() => {
    if (!visible) return
    let frame = 0
    const onChange = () => {
      if (frame) return
      frame = requestAnimationFrame(() => { frame = 0; measure() })
    }
    // capture: 스크롤은 버블링하지 않는다. 입력칸을 감싼 어느 조상이 스크롤해도
    // 받으려면 capture 로 창에서 받아야 한다.
    window.addEventListener('scroll', onChange, true)
    window.addEventListener('resize', onChange)
    // 화상 키보드는 visualViewport 만 바꾼다 (iOS). 그 변화도 따라간다.
    const vv = window.visualViewport
    vv?.addEventListener('resize', onChange)
    vv?.addEventListener('scroll', onChange)
    return () => {
      window.removeEventListener('scroll', onChange, true)
      window.removeEventListener('resize', onChange)
      vv?.removeEventListener('resize', onChange)
      vv?.removeEventListener('scroll', onChange)
      if (frame) cancelAnimationFrame(frame)
    }
  }, [visible, measure])

  useEffect(() => { setHover(-1) }, [items])

  // ── 고르기는 **마우스를 뗄 때** (mouseup) 한다 — 누를 때(mousedown)가 아니라.
  //
  // 한국어는 마지막 글자가 IME 조합 중이다 ('삼성' 의 '성'). 브라우저는 마우스를 누르는
  // 순간 그 조합을 확정하는데, 확정이 mousedown 처리 **뒤에** 도착하는 경우가 있다 (Windows
  // TSF 등 — CDP 로 같은 순서를 재현했다). mousedown 에서 골라 칸의 글자를 바꾸면, 뒤늦은
  // 확정이 바뀐 칸에 조합 글자를 다시 넣는다: 거래 바는 '삼성화재성' 이 되어 고른 종목이
  // 풀렸고, 상단 검색은 비운 칸에 '성' 이 남아 목록이 모달 위에 다시 떴다 — 그래서 한 번 더
  // 눌러야 했다. 미국 티커는 조합이 없어 한 번에 됐다. mouseup 은 확정이 끝난 뒤라 칸을
  // 안전하게 바꿀 수 있다. mousedown 은 기본 동작만 막는다 — 입력칸 포커스가 유지되어
  // blur 가 먼저 목록을 닫지 않는다.
  //
  // 목록 **밖에서** 누르고 끌어와 목록 위에서 뗀 것(칸의 글자를 드래그로 고르다 내려온 것)은
  // 고르지 않는다. 누름이 아예 안 보였으면(IME 가 첫 mousedown 을 먹는 환경) 뗀 자리를 고른다.
  // click 은 마우스 없이 오는 활성화(보조기술의 click 등)를 위해 남기되, 방금 mouseup 으로
  // 고른 같은 동작이면 두 번 고르지 않는다.
  const downInside = useRef<boolean | null>(null)
  const pickedAt = useRef(0)
  useEffect(() => {
    if (!visible) return
    downInside.current = null
    const onDown = (e: MouseEvent) => {
      downInside.current = !!listRef.current?.contains(e.target as Node)
    }
    document.addEventListener('mousedown', onDown, true)
    return () => document.removeEventListener('mousedown', onDown, true)
  }, [visible])
  const pick = (s: T) => { pickedAt.current = Date.now(); onPick(s) }
  const onRowMouseUp = (e: React.MouseEvent, s: T) => {
    const inside = downInside.current
    downInside.current = null
    if (pickOnRelease(inside, e.button)) pick(s)
  }
  const onRowClick = (s: T) => {
    if (Date.now() - pickedAt.current < 700) return
    pick(s)
  }

  // 키보드로 옮긴 줄이 목록 밖에 있으면 보이게 한다.
  useEffect(() => {
    if (!visible || highlighted < 0) return
    const row = listRef.current?.children[highlighted] as HTMLElement | undefined
    row?.scrollIntoView({ block: 'nearest' })
  }, [visible, highlighted])

  if (!visible || !place || typeof document === 'undefined') return null

  const style: React.CSSProperties = {
    position: 'fixed',
    left: place.left,
    width: place.width,
    top: place.top,
    bottom: place.bottom,
    maxHeight: place.maxHeight,
    zIndex: SUGGESTION_Z,
    overflowY: 'auto',
    ...(palette ? {
      background: palette.bg, border: `1px solid ${palette.border}`, borderRadius: 6,
      boxShadow: '0 10px 25px rgba(0,0,0,0.35)',
    } : {}),
  }

  return createPortal(
    <div
      ref={listRef}
      role="listbox"
      data-suggestion-list=""
      style={style}
      className={palette ? undefined : 'bg-[#0b1220] border border-[#1e2d40] rounded shadow-xl'}
    >
      {notice && (
        // 고를 것이 없는 안내 줄 — option 이 아니다(키보드·클릭 대상 아님). 화면 낭독기는 status 로 읽는다.
        <div role="status"
             className={palette ? undefined : 'px-3 py-2.5 text-[12px] leading-snug text-[#94a3b8]'}
             style={palette ? { padding: '8px 12px', fontSize: 12, lineHeight: 1.4, color: palette.muted } : undefined}>
          {notice}
        </div>
      )}
      {items.map((s, idx) => {
        const active = idx === highlighted
        return (
          <div
            key={s.ticker}
            role="option"
            aria-selected={active}
            // mousedown 은 기본 동작만 막는다(포커스 유지). 고르기는 mouseup — 위 주석.
            onMouseDown={e => e.preventDefault()}
            onMouseUp={e => onRowMouseUp(e, s)}
            onClick={() => onRowClick(s)}
            onMouseEnter={() => setHover(idx)}
            onMouseLeave={() => setHover(h => (h === idx ? -1 : h))}
            // 휴대폰(< md)은 한 줄 최소 40px — 손가락 최소선. 종목 상세 모달(palette)의 줄은
            // 7px 여백이라 32px 였다 (모바일 최종 점검). 넓은 화면은 예전 높이 그대로다.
            className={palette ? 'max-md:min-h-[40px]' : cn(
              'flex items-center gap-2 w-full text-left px-3 py-2.5 sm:py-2 cursor-pointer transition-colors max-md:min-h-[40px]',
              active ? 'bg-[#1e2d40] text-[#e2e8f0]' : 'text-[#cbd5e1] hover:bg-[#0f1e30] hover:text-[#e2e8f0]',
            )}
            style={palette ? {
              display: 'flex', alignItems: 'center', gap: 8, padding: '7px 12px', fontSize: 12,
              cursor: 'pointer',
              background: active || hover === idx ? palette.hover : 'transparent',
            } : undefined}
          >
            <SuggestionRow item={s} market={market} palette={palette} />
          </div>
        )
      })}
      {items.some(s => (s.market ?? market) === 'KR') && (
        // 한국 종목 목록·이름의 출처 (공공누리 4유형 출처 표시, 운영자 결정 2026-12-09).
        // option 뒤에 둔다 — listRef.children[highlighted] 로 줄을 찾는 스크롤이 어긋나지 않게.
        <div aria-hidden="true"
             onMouseDown={e => e.preventDefault()}
             className={palette ? undefined : 'px-3 py-1.5 text-[10px] text-[#64748b] border-t border-[#1e2d40]'}
             style={palette ? { padding: '4px 12px', fontSize: 10, color: palette.muted, borderTop: `1px solid ${palette.border}` } : undefined}>
          {KR_PRICE_SOURCE}
        </div>
      )}
    </div>,
    document.body,
  )
}
