import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import RegimePanel from './RegimePanel'
import TradeSignalsPanel from './TradeSignalsPanel'
import PairsTradingPanel from './PairsTradingPanel'
import { isCompactTimingNow, useShortWideTouch } from './compactLayout'
import type { HoldingsMap } from '@/types'

interface TimingEngineProps {
  holdings: HoldingsMap
}

// `short` 는 휴대폰 탭 이름. 영문 제목 + 한글 부제를 그대로 두면 360px 에서 세 탭이 370px 이
// 되어 탭 줄이 옆으로 밀리고 'Pairs Trading' 끝이 잘렸다. 휴대폰은 한글 짧은 이름 하나만.
const TABS = [
  { label: 'Market Regime', sub: '종목별 시장 상황', short: '시장 상황' },
  { label: 'Signal Scan', sub: '매매신호', short: '매매신호' },
  { label: 'Pairs Trading', sub: '페어 트레이딩', short: '페어' },
]

export default function TimingEngine({ holdings }: TimingEngineProps) {
  const [tab, setTab] = useState(0)
  // 가로로 눕힌 휴대폰(폭 768 이상·키 낮은 터치)은 `md:` 대신 휴대폰 배치 클래스를 쓴다 (compactLayout.ts).
  const shortWide = useShortWideTouch()
  // 위에 붙은 탭 줄의 높이 → `--timing-tabs-h`. 안쪽에서 sticky 로 붙이는 줄(페어 읽기 줄)이
  // 탭 줄 바로 아래에 멈추게 한다 — 높이는 글자 크기(mobile.css)에 따라 달라서 재서 쓴다.
  const rootRef = useRef<HTMLDivElement>(null)
  const tabsRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const root = rootRef.current, tabs = tabsRef.current
    if (!root || !tabs || typeof ResizeObserver === 'undefined') return
    const set = () => root.style.setProperty('--timing-tabs-h', `${tabs.offsetHeight}px`)
    set()
    const ro = new ResizeObserver(set)
    ro.observe(tabs)
    return () => ro.disconnect()
  }, [])

  // 탭을 바꾸면 새 탭의 맨 위(붙어 있는 탭 줄 바로 아래)에서 시작한다 — 휴대폰만.
  // 휴대폰은 페이지(main) 전체가 스크롤되므로 페어 아래까지 내려간 채 '시장 상황' 을 누르면
  // 새 탭이 그 스크롤 위치(500~700px)에서 열려 검색칸·기간 단추가 화면 위로 숨어 있었다
  // (모바일 검수 timing-new-01). 페이지가 탭 줄 위쪽에 있으면(아직 안 내렸으면) 건드리지 않는다.
  // 데스크탑은 탭 내용이 안쪽 칸에서 스크롤되어 예전 그대로 둔다.
  const firstTab = useRef(true)
  useLayoutEffect(() => {
    if (firstTab.current) { firstTab.current = false; return }
    const root = rootRef.current
    if (!root || !isCompactTimingNow()) return
    let sc: HTMLElement | null = root.parentElement
    while (sc && !(/(auto|scroll)/.test(getComputedStyle(sc).overflowY) && sc.scrollHeight > sc.clientHeight)) sc = sc.parentElement
    const scroller = sc ?? (document.scrollingElement as HTMLElement | null)
    if (!scroller) return
    const viewTop = sc ? sc.getBoundingClientRect().top : 0
    const target = scroller.scrollTop + root.getBoundingClientRect().top - viewTop
    if (scroller.scrollTop > target + 1) scroller.scrollTo({ top: Math.max(0, target) })
  }, [tab])

  return (
    // 높이 고정과 안쪽 스크롤은 md: 이상만. 휴대폰은 페이지(main) 전체가 스크롤되고
    // 탭 줄만 위에 붙어 있다 (sticky) — 좁은 안쪽 칸으로 긴 목록·차트를 읽지 않게.
    // 전역 .tab-row(mobile.css)는 쓰지 않는다: 그 규칙은 탭을 내용 폭으로 두고 옆으로 밀게 한다.
    <div ref={rootRef} className={shortWide ? 'flex flex-col' : 'md:h-full flex flex-col md:min-h-0'}>
      <div ref={tabsRef} className={shortWide
        ? 'sticky top-0 z-10 bg-[#0b0f1a] flex flex-nowrap items-center gap-1 px-2 pt-2 border-b border-[#1e2d40] flex-shrink-0 overflow-x-auto'
        : 'sticky top-0 z-10 bg-[#0b0f1a] md:static md:z-auto md:bg-transparent flex flex-nowrap items-center gap-1 px-2 pt-2 border-b border-[#1e2d40] flex-shrink-0 md:overflow-x-auto'}>
        {TABS.map((t, i) => (
          <button
            key={t.label}
            onClick={() => setTab(i)}
            className={`flex-1 min-w-0 md:flex-none px-1 md:px-3 py-2.5 md:py-2 text-center md:text-left rounded-t border-b-2 transition-colors ${
              tab === i
                ? 'border-[#10b981] text-[#e2e8f0] bg-[#0a1525]'
                : 'border-transparent text-[#64748b] hover:text-[#94a3b8]'
            }`}
          >
            <div className="md:hidden text-[13px] font-bold leading-tight whitespace-nowrap [word-break:keep-all]">{t.short}</div>
            <div className="hidden md:block text-[12px] font-bold leading-tight">{t.label}</div>
            <div className="hidden md:block text-[10px] leading-tight">{t.sub}</div>
          </button>
        ))}
      </div>
      <div className={shortWide ? undefined : 'md:flex-1 md:min-h-0 md:overflow-y-auto'}>
        {tab === 0 && <RegimePanel holdings={holdings} />}
        {/* 매매신호는 개인 데이터를 쓰지 않는다 — holdings 를 넘기지 않는다. */}
        {tab === 1 && <TradeSignalsPanel />}
        {tab === 2 && <PairsTradingPanel holdings={holdings} />}
      </div>
    </div>
  )
}
