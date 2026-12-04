/**
 * components/onboarding/tourPlacement.ts
 * ──────────────────────────────────────
 * 투어 말풍선을 어디에 둘지 정하는 순수 함수. 화면 좌표만 받고 DOM 은 모른다
 * (node --test 로 바로 검사한다 — e2e/unit/tourPlacement.test.mjs).
 *
 * 규칙은 하나다: **말풍선의 버튼(이전·건너뛰기·다음)은 언제나 화면 안에 있다.**
 * 투어 막이 화면 전체의 탭을 막고 단계 번호가 저장되므로, 버튼이 화면 밖에 나가면
 * 사용자는 저장소를 지우기 전까지 갇힌다 (모바일 검수 shell-01 — 키 큰 자산 그래프
 * 아래로 밀린 말풍선, 화면 밖 서랍을 가리켜 화면 위로 나간 말풍선).
 *
 * · 휴대폰(< 768px): 하단 시트. 대상 옆에 붙일 자리가 없다 — 대상이 화면 높이의
 *   절반을 넘는 경우가 흔하다. 대상은 위로 스크롤해 두고 시트가 아래를 덮는다.
 * · 넓은 화면: 대상 아래 → 위 → 왼쪽 → 오른쪽 순으로 들어가는 자리를 찾고,
 *   어디에도 안 들어가면 화면 안으로 끌어온다(화살표 없음).
 * · 대상이 화면 밖(가로로 옮겨 둔 서랍 등)이면 가리킬 수 없다 — 테두리를 그리지
 *   않고 가운데(휴대폰은 시트)에 띄운다.
 */

export interface TourRect { top: number; left: number; width: number; height: number }
export interface TourViewport { w: number; h: number }

/** 이 폭부터 말풍선을 대상 옆에 붙인다. 그 아래는 하단 시트. Tailwind md 와 같다. */
export const SHEET_MAX_W = 768
/** 화면 가장자리와 말풍선 사이 최소 여백. */
export const EDGE = 12
/** 대상과 말풍선 사이 간격. */
export const GAP = 12

export type TourPlacement =
  /** edge: 'top' 이면 시트를 화면 위쪽(상단 바 아래)에 띄운다 — 없으면 아래쪽. */
  | { mode: 'sheet'; highlight: boolean; edge?: 'top' }
  | { mode: 'center'; highlight: false }
  | {
      mode: 'anchored'
      highlight: true
      top: number
      left: number
      /** 화살표 방향. 끌어와서 대상과 떨어졌으면 null. */
      arrow: 'up' | 'down' | null
      /** 말풍선 왼쪽 끝에서 화살표 중심까지 (px). */
      arrowX: number
    }

/** 대상이 지금 화면에 조금이라도 보이는가. 화면 밖 서랍은 가리킬 수 없다. */
export function isOnScreen(box: TourRect, vp: TourViewport): boolean {
  if (box.width <= 0 || box.height <= 0) return false
  const right = box.left + box.width
  const bottom = box.top + box.height
  return box.left < vp.w && right > 0 && box.top < vp.h && bottom > 0
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(v, Math.max(lo, hi)))

/**
 * `pinned` — 대상이 화면에 고정된 요소(position: fixed)다. 휴대폰 포트폴리오 오른쪽 가장자리의 '브리핑·뉴스'
 * 탭(BriefEdgeTab)처럼 스크롤로 위로 올릴 수 없으므로, 화면 아래쪽 절반에 있으면 하단 시트가 그것을 덮는다.
 * 그때는 시트를 위쪽에 띄운다.
 */
export function placeTourCard(
  box: TourRect | null,
  vp: TourViewport,
  card: { w: number; h: number },
  opts: { pinned?: boolean } = {},
): TourPlacement {
  const onScreen = box != null && isOnScreen(box, vp)

  if (vp.w < SHEET_MAX_W) {
    if (opts.pinned && onScreen && box!.top + box!.height / 2 > vp.h / 2) {
      return { mode: 'sheet', highlight: true, edge: 'top' }
    }
    return { mode: 'sheet', highlight: onScreen }
  }
  if (!box || !onScreen) return { mode: 'center', highlight: false }

  const bottom = box.top + box.height
  const right = box.left + box.width
  const cx = box.left + box.width / 2
  const maxLeft = vp.w - card.w - EDGE
  const maxTop = vp.h - card.h - EDGE
  const leftUnder = clamp(cx - card.w / 2, EDGE, maxLeft)
  const arrowX = clamp(cx - leftUnder, 16, card.w - 16)

  // 1) 아래 2) 위 — 화살표가 대상을 가리킨다.
  if (vp.h - bottom - GAP - EDGE >= card.h) {
    return { mode: 'anchored', highlight: true, top: bottom + GAP, left: leftUnder, arrow: 'up', arrowX }
  }
  if (box.top - GAP - EDGE >= card.h) {
    return { mode: 'anchored', highlight: true, top: box.top - GAP - card.h, left: leftUnder, arrow: 'down', arrowX }
  }

  // 3) 왼쪽 4) 오른쪽 — 대상의 보이는 부분 가운데 높이에 맞춘다.
  const visTop = Math.max(box.top, 0)
  const visBottom = Math.min(bottom, vp.h)
  const sideTop = clamp((visTop + visBottom) / 2 - card.h / 2, EDGE, maxTop)
  if (box.left - GAP - EDGE >= card.w) {
    return { mode: 'anchored', highlight: true, top: sideTop, left: box.left - GAP - card.w, arrow: null, arrowX }
  }
  if (vp.w - right - GAP - EDGE >= card.w) {
    return { mode: 'anchored', highlight: true, top: sideTop, left: right + GAP, arrow: null, arrowX }
  }

  // 5) 들어갈 자리가 없다 — 대상 위에 겹쳐서라도 화면 안 아래쪽에 둔다.
  return { mode: 'anchored', highlight: true, top: clamp(maxTop, EDGE, maxTop), left: leftUnder, arrow: null, arrowX }
}

/**
 * 휴대폰에서 대상을 어디로 스크롤할지. 하단 시트가 아래를 덮으므로 대상은 위쪽에
 * 둔다. 넓은 화면은 가운데.
 */
export function tourScrollBlock(vpW: number): ScrollLogicalPosition {
  return vpW < SHEET_MAX_W ? 'start' : 'center'
}

/** 휴대폰에서 대상 윗변이 이보다 아래(화면 높이 비율)면 시트에 가려질 수 있어 다시 올린다. */
export const SHEET_TARGET_MAX_TOP = 0.45

/**
 * 자리를 잡은(멈춘) 대상을 다시 스크롤해야 하는가.
 *
 * 단계 시작에 한 번 스크롤한 뒤에도 위쪽 내용(자산 그래프·보유 종목)이 늦게 그려지며 길어져
 * 대상을 화면 아래로 밀어낸다 — 휴대폰 6단계가 약 4번에 1번 아무것도 안 가리켰다 (모바일 최종 점검).
 * · 가로로 화면 밖(옮겨 둔 서랍)이면 스크롤로는 못 고친다 → false. 서랍을 scrollIntoView 하면
 *   overflow-x:hidden 조상이 옆으로 밀릴 수 있다.
 * · 휴대폰: 윗변이 화면 위로 나갔거나, 화면 높이의 SHEET_TARGET_MAX_TOP 보다 아래면 true —
 *   하단 시트가 아래쪽을 덮는다.
 * · 넓은 화면: 세로로 화면에 전혀 안 걸쳐 있으면 true.
 * · 화면에 고정된 대상(pinned)은 언제나 false.
 */
export function tourNeedsScroll(box: TourRect, vp: TourViewport, pinned = false): boolean {
  // 화면에 고정된 대상은 스크롤로 옮겨지지 않는다 — 시트 쪽이 비켜선다 (placeTourCard 의 pinned).
  if (pinned) return false
  if (box.width <= 0 || box.height <= 0) return false
  if (box.left >= vp.w || box.left + box.width <= 0) return false
  if (vp.w < SHEET_MAX_W) return box.top < -1 || box.top > vp.h * SHEET_TARGET_MAX_TOP
  return box.top >= vp.h || box.top + box.height <= 0
}

/**
 * 한 단계가 가리킬 요소의 후보 이름들. `<anchor>-mobile` 이 먼저, 그다음 `<anchor>`.
 *
 * 같은 기능이 휴대폰과 데스크탑에서 다른 요소로 그려지는 경우가 있다. 전날 브리핑은
 * 데스크탑에서는 늘 보이는 오른쪽 패널(data-tour="brief")이지만, 휴대폰에서는 그 패널이
 * 화면 밖(오른쪽)으로 옮겨 둔 서랍이고 실제로 보이는 것은 오른쪽 가장자리의 '브리핑·뉴스' 탭이다
 * (BriefEdgeTab — 화면에 고정, 아래 pinned). 그 탭에 data-tour="brief-mobile" 을 달면 휴대폰은 그쪽을 가리킨다. 데스크탑에서 '-mobile'
 * 요소는 md:hidden 이라 크기가 0 이고, 아래 pickTourTarget 이 건너뛴다.
 */
export function tourAnchorCandidates(anchor: string): string[] {
  return [`${anchor}-mobile`, anchor]
}

/**
 * 후보 중 가리킬 것을 고른다 (후보 순서 = 우선순위).
 * 1) 그려져 있고(크기 > 0) 가로로 화면 안에 걸친 첫 후보 — 세로로 화면 밖이면 스크롤해 오면 된다.
 * 2) 없으면 그려져 있기만 한 첫 후보 (화면 밖 서랍 — placeTourCard 가 테두리 없이 시트로 띄운다).
 * 3) 없으면 null (가운데/시트).
 */
export function pickTourTarget(rects: ReadonlyArray<TourRect | null>, vpW: number): number {
  const drawn = (r: TourRect | null): r is TourRect => r != null && r.width > 0 && r.height > 0
  const i = rects.findIndex(r => drawn(r) && r.left < vpW && r.left + r.width > 0)
  if (i >= 0) return i
  return rects.findIndex(drawn)
}
