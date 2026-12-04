/**
 * components/onboarding/TourOverlay.tsx
 * ─────────────────────────────────────
 * 투어 말풍선. 가리킬 요소를 찾아 그 옆에 붙이고 화살표로 연결한다.
 *
 * 요소를 못 찾으면(아직 안 그려졌거나, 그 화면에 없거나) 화면 가운데에 띄운다 —
 * 안내가 사라지는 것보다 위치가 덜 정확한 편이 낫다.
 *
 * 대상 주변만 밝게 남기는 대신 화면 전체에 옅은 막을 덮고 대상에 테두리를 준다.
 * 구멍을 뚫는 방식(clip-path)은 스크롤·리사이즈마다 좌표를 다시 계산해야 하고
 * 조금만 어긋나도 엉뚱한 곳이 뚫려 더 어수선해진다.
 *
 * 자리 잡기는 tourPlacement.ts 가 한다 — 휴대폰은 하단 시트, 넓은 화면은 대상 옆이고
 * 어느 쪽이든 버튼은 화면 안에 있다 (모바일 검수 shell-01).
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronLeft, ChevronRight, X } from 'lucide-react'
import { useTour, tourBody } from '@/lib/TourContext'
import { useMarket } from '@/lib/useMarket'
import {
  placeTourCard, tourScrollBlock, tourNeedsScroll, tourAnchorCandidates, pickTourTarget, EDGE, SHEET_MAX_W,
  type TourRect,
} from './tourPlacement'

/**
 * 이 단계가 가리킬 요소. `<anchor>-mobile` · `<anchor>` 중 지금 보이는 것을 고른다
 * (tourAnchorCandidates · pickTourTarget). 휴대폰의 전날 브리핑처럼 데스크탑용 요소가
 * 화면 밖 서랍이면, 본문 안에 실제로 보이는 쪽을 가리킨다.
 */
function findTourTarget(anchor: string): HTMLElement | null {
  const els = tourAnchorCandidates(anchor)
    .map(name => document.querySelector<HTMLElement>(`[data-tour="${name}"]`))
  const rects = els.map(el => {
    if (!el) return null
    const r = el.getBoundingClientRect()
    return { top: r.top, left: r.left, width: r.width, height: r.height }
  })
  const i = pickTourTarget(rects, window.innerWidth)
  return i >= 0 ? els[i] : null
}

// 말풍선 폭 (좁은 화면에서는 아래에서 줄어든다). 300 이면 '이전·건너뛰기·다음' 세 버튼(약 266px)이
// 테두리 안쪽 폭(266px)에 딱 걸려 '다음' 이 다음 줄로 밀렸다 (QA 2026-11-30). 한 줄에 들어가게 넓힌다.
const CARD_W = 320
// 첫 그림에서는 말풍선 높이를 아직 모른다. 잰 뒤 다시 놓는다.
const CARD_H_GUESS = 220
// 대상이 이만큼 같은 자리에 멈춰 있어야 '자리 잡았다' 고 보고 다시 스크롤한다 (부드러운 스크롤과 싸우지 않게).
const STILL_MS = 300

export default function TourOverlay() {
  const { active, current, step, total, next, prev, skip } = useTour()
  const market = useMarket()
  const [box, setBox] = useState<TourRect | null>(null)
  // 대상이 화면에 고정된 요소인가 (휴대폰 '브리핑·뉴스' 가장자리 탭) — 스크롤하지 않고 시트가 비켜선다.
  const [pinned, setPinned] = useState(false)
  const [vp, setVp] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }))
  const [cardH, setCardH] = useState(CARD_H_GUESS)
  const cardRef = useRef<HTMLDivElement>(null)

  // 대상 위치를 따라간다. 스크롤·리사이즈·레이아웃 변화에 모두 반응해야 해서
  // 이벤트와 함께 짧은 주기 폴링도 둔다 — 차트가 늦게 그려지며 위치가 밀린다.
  //
  // 스크롤은 단계 시작에 한 번으로 끝나지 않는다. 휴대폰 6단계(전날 브리핑)는 스크롤한 뒤
  // 위쪽의 자산 그래프·보유 종목이 늦게 그려지며 길어져, 대상이 화면 아래(top 962 / 화면 664~839)로
  // 밀려나 테두리 없이 시트만 뜨는 일이 약 4번에 1번 있었다 (모바일 최종 점검). 그래서 매번 잰
  // 자리가 **멈춰 있는데(STILL_MS 동안 같은 자리) 화면의 좋은 자리 밖이면** 다시 옮긴다
  // (tourNeedsScroll). 움직이는 중(부드러운 스크롤·레이아웃 변화)에는 건드리지 않아 스크롤과
  // 싸우지 않고, 옮겨도 그 자리에서 더 움직이지 않으면(페이지 끝 등) 같은 자리로는 다시 옮기지 않는다.
  useLayoutEffect(() => {
    if (!active || !current) { setBox(null); setPinned(false); return }
    if (!current.anchor) { setBox(null); setPinned(false); return }
    const anchor = current.anchor

    let timer = 0
    let last: TourRect | null = null
    let stableSince = 0
    let lastFixTop: number | null = null
    let fixes = 0
    const started = Date.now()

    const isPinned = (el: HTMLElement) => getComputedStyle(el).position === 'fixed'
    const scrollTo = (el: HTMLElement, behavior: ScrollBehavior) => {
      if (isPinned(el)) return
      el.scrollIntoView({ block: tourScrollBlock(window.innerWidth), behavior })
    }

    const measure = () => {
      const el = findTourTarget(anchor)
      if (!el) { last = null; setBox(null); return }
      const r = el.getBoundingClientRect()
      if (r.width === 0 && r.height === 0) { last = null; setBox(null); return }
      const rect = { top: r.top, left: r.left, width: r.width, height: r.height }
      const pin = isPinned(el)
      setPinned(pin)
      // 같은 자리면 다시 그리지 않는다 — 처음 6초는 120ms 마다 잰다.
      setBox(prev => (prev && prev.top === rect.top && prev.left === rect.left
        && prev.width === rect.width && prev.height === rect.height) ? prev : rect)

      const now = Date.now()
      const same = last != null && Math.abs(last.top - rect.top) < 1 && Math.abs(last.height - rect.height) < 1
      if (!same) stableSince = now
      last = rect
      const vpNow = { w: window.innerWidth, h: window.innerHeight }
      // 좋은 자리에 한 번 들어오면 '같은 자리로는 다시 안 옮김' 기억을 지운다 — 나중에 또 밀려나면 또 옮긴다.
      if (!tourNeedsScroll(rect, vpNow, pin)) lastFixTop = null
      if (now - stableSince >= STILL_MS && fixes < 20 && tourNeedsScroll(rect, vpNow, pin)
          && (lastFixTop == null || Math.abs(lastFixTop - rect.top) >= 1)) {
        fixes += 1
        lastFixTop = rect.top
        scrollTo(el, 'auto')
      }
    }
    // 처음 몇 초는 레이아웃이 계속 바뀌므로 촘촘히, 그다음은 느슨하게 잰다.
    const loop = () => {
      measure()
      timer = window.setTimeout(loop, Date.now() - started < 6000 ? 120 : 300)
    }

    // 대상이 화면 밖이면 먼저 보이게 옮긴다. 휴대폰은 하단 시트가 아래를 덮으므로
    // 대상을 위쪽에 둔다 (tourScrollBlock). 아직 안 그려졌으면 위 measure 가 자리를 잡은 뒤 옮긴다.
    const el = findTourTarget(anchor)
    if (el) scrollTo(el, 'smooth')

    loop()
    const onResize = () => { setVp({ w: window.innerWidth, h: window.innerHeight }); measure() }
    window.addEventListener('resize', onResize)
    window.addEventListener('scroll', measure, true)
    // 위쪽 내용이 자라며 대상이 밀리는 것을 폴링보다 먼저 알아챈다.
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => measure()) : null
    const main = document.querySelector('main')
    if (ro && main) {
      ro.observe(main)
      if (main.firstElementChild) ro.observe(main.firstElementChild)
    }
    return () => {
      window.clearTimeout(timer)
      ro?.disconnect()
      window.removeEventListener('resize', onResize)
      window.removeEventListener('scroll', measure, true)
    }
  }, [active, current])

  // 말풍선 높이를 잰다 — 화면 안으로 끌어오려면 높이를 알아야 한다.
  useLayoutEffect(() => {
    const h = cardRef.current?.offsetHeight
    if (h && Math.abs(h - cardH) > 1) setCardH(h)
  })

  // 투어 중 Esc 로 건너뛰기
  useEffect(() => {
    if (!active) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') skip() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [active, skip])

  if (!active || !current) return null

  const sheet = vp.w < SHEET_MAX_W
  const cardW = sheet ? vp.w - EDGE * 2 : Math.min(vp.w - EDGE * 2, CARD_W)
  const place = placeTourCard(box, vp, { w: cardW, h: cardH }, { pinned })

  // 말풍선 위치 — 휴대폰은 하단 시트(하단 탭 바 위), 넓은 화면은 대상 옆.
  // 어느 쪽이든 버튼이 화면 밖으로 나가지 않는다 (tourPlacement.ts).
  let cardStyle: React.CSSProperties
  let arrow: 'up' | 'down' | null = null
  let arrowX = 0
  if (place.mode === 'sheet') {
    cardStyle = place.edge === 'top'
      // 화면 아래쪽에 고정된 대상(가장자리 탭)을 덮지 않게 위쪽 — 상단 바(48px) 아래에 띄운다.
      ? { left: EDGE, right: EDGE, top: 'calc(env(safe-area-inset-top, 0px) + 60px)',
          maxHeight: 'calc(100dvh - 140px)', overflowY: 'auto' }
      : {
          left: EDGE, right: EDGE,
          // 하단 탭 바(52px) + 홈 인디케이터 위에 띄운다.
          bottom: 'calc(env(safe-area-inset-bottom, 0px) + 64px)',
          maxHeight: 'calc(100dvh - 140px)',
          overflowY: 'auto',
        }
  } else if (place.mode === 'anchored') {
    cardStyle = { top: place.top, left: place.left, width: cardW }
    arrow = place.arrow
    arrowX = place.arrowX
  } else {
    cardStyle = {
      top: '50%', left: '50%', width: cardW,
      transform: 'translate(-50%, -50%)',
    }
  }

  const isLast = step === total - 1

  return createPortal(
    <div data-tour-overlay className="fixed inset-0 z-[200]" role="dialog" aria-modal="true" aria-label="기능 안내">
      {/* 배경 막 — 클릭해도 넘어가지 않게 한다. 실수로 눌러 안내가 사라지면
          어디까지 봤는지 알 수 없다. 넘기려면 버튼을 쓰게 한다. */}
      <div className="absolute inset-0 bg-black/55" />

      {/* 가리키는 대상 테두리 — 화면 밖(가로로 옮겨 둔 서랍 등)에 있으면 그리지 않는다.
          data-tour-overlay: 휴대폰 '브리핑·뉴스' 가장자리 탭은 덮는 창이 열리면 숨는데, 이 막만은 세지 않는다 —
          투어가 그 탭을 가리킨다 (BriefEdgeTab). */}
      {box && place.highlight && (
        <div
          className="absolute rounded-lg ring-2 ring-[#10b981] pointer-events-none transition-all duration-200"
          style={{
            top: box.top - 4, left: box.left - 4,
            width: box.width + 8, height: box.height + 8,
            boxShadow: '0 0 0 9999px rgba(0,0,0,0.55)',
          }}
        />
      )}

      {/* 말풍선 */}
      <div
        ref={cardRef}
        data-tour-card={place.mode}
        className="absolute rounded-lg border border-[#2d3f56] bg-[#0b1220] p-4 shadow-2xl"
        style={cardStyle}
      >
        {/* 화살표 */}
        {arrow && (
          <div
            style={{ left: arrowX }}
            className={
              'absolute -translate-x-1/2 h-3 w-3 rotate-45 border-[#2d3f56] bg-[#0b1220] ' +
              (arrow === 'up'
                ? '-top-[7px] border-l border-t'
                : '-bottom-[7px] border-b border-r')
            }
          />
        )}

        <div className="mb-1 flex items-start justify-between gap-2">
          <div className="text-[11px] font-bold tracking-wider text-[#10b981]">
            {step + 1} / {total}
          </div>
          <button onClick={skip} aria-label="안내 건너뛰기"
                  className="-mt-1 rounded p-1 text-[#64748b] transition hover:bg-[#111827] hover:text-[#cbd5e1]">
            <X size={15} />
          </button>
        </div>

        {/* 한국어는 단어(어절) 단위로 줄을 바꾼다 — 기본값은 음절마다 끊을 수 있어 좁은
            말풍선에서 '이\n전' · '건너뛰\n기' 처럼 쪼개졌다 (QA 2026-11-30, 1440px). */}
        <h3 className="text-sm font-bold text-[#e2e8f0] break-keep">{current.title}</h3>
        <p className="mt-1.5 text-[12px] leading-relaxed text-[#94a3b8] break-keep">{tourBody(current, market)}</p>

        {/* 버튼은 줄바꿈하지 않고 줄지도 않는다. 자리가 모자라면 버튼째 다음 줄로 (flex-wrap). */}
        <div className="mt-4 flex flex-wrap items-center gap-2">
          {step > 0 && (
            <button onClick={prev}
                    className="btn-secondary shrink-0 gap-1 whitespace-nowrap px-3 py-2 text-xs">
              <ChevronLeft size={14} /> 이전
            </button>
          )}
          <button onClick={skip}
                  className="shrink-0 whitespace-nowrap rounded-md px-3 py-2 text-xs font-semibold text-[#64748b] transition hover:text-[#94a3b8]">
            건너뛰기
          </button>
          <button onClick={next}
                  className="btn-primary ml-auto shrink-0 gap-1 whitespace-nowrap px-4 py-2 text-xs">
            {isLast ? '등록 시작' : '다음'}
            {!isLast && <ChevronRight size={14} />}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
