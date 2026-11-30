/**
 * components/suggestionPlacement.ts
 * ─────────────────────────────────
 * 종목 제안 목록(SuggestionList)을 입력칸 위/아래 어디에 펼지 정하는 순수 함수.
 * DOM 을 모르므로 node --test 로 바로 검사한다 (e2e/unit/suggestionPlacement.test.mjs).
 *
 * 휴대폰에서 생긴 일 (모바일 검수 shell-06):
 *  · 화상 키보드가 올라오면 보이는 높이가 절반 가까이 준다. 아래 자리가 모자라 목록이
 *    위로 뒤집히면서 설정 마법사의 제목·단계 표시와 **입력칸 자신**까지 덮었다.
 *  · iOS 는 키보드가 떠도 window.innerHeight 가 줄지 않는다(visualViewport 만 준다).
 *    innerHeight 로 재면 목록이 키보드 **뒤**로 펼쳐진다.
 *  · 키보드 없이도 마법사 목록이 하단 '취소/다음' 위로 흘러넘쳤다.
 *
 * 그래서 좁은 화면은
 *  1) 보이는 영역(visualViewport ∩ 입력칸을 감싼 스크롤 영역) 안에서만 잰다.
 *  2) 아래에 최소 세 줄이 들어가면 아래로 편다.
 *  3) 안 들어가면 입력칸을 스크롤 영역의 위쪽으로 올려 아래 자리를 만든다(wantScroll).
 *  4) 그래도 모자라면(이미 올렸는데) 위·아래 중 넓은 쪽. 어느 쪽이든 입력칸과는 겹치지 않는다.
 * 넓은 화면은 예전 규칙 그대로다 (아래가 150px 보다 좁고 위가 더 넓을 때만 위로).
 */

export interface SugRect { top: number; bottom: number; left: number; width: number }
/** 목록이 들어가도 되는 세로 범위와 화면 폭. */
export interface SugBounds { top: number; bottom: number; width: number }

export interface SugPlacement {
  left: number
  width: number
  top?: number
  bottom?: number
  maxHeight: number
}

export const GAP = 4
export const MAX_H = 264
/** 넓은 화면: 아래 공간이 이보다 좁고 위가 더 넓으면 위로 편다. */
export const MIN_BELOW = 150
export const EDGE = 8
/** 좁은 화면 기준 폭 — Tailwind sm. */
export const NARROW_W = 640
/** 좁은 화면에서 아래로 펴려면 최소 이만큼(약 세 줄)은 보여야 한다. */
export const MIN_ROWS_H = 132
/** 한 줄 높이. 이보다 좁게는 그리지 않는다. */
const ONE_ROW = 44

/**
 * @param r       입력칸의 화면 좌표 (getBoundingClientRect)
 * @param bounds  목록이 들어가도 되는 범위. 좁은 화면이면 visualViewport ∩ 스크롤 영역.
 * @param layoutH position:fixed 의 기준 높이 (window.innerHeight). bottom 좌표 계산용.
 * @param scrolled 이번에 열린 뒤 이미 입력칸을 위로 올려 봤는가.
 * @returns 배치, 또는 null(입력칸이 보이는 범위 밖). wantScroll 이면 호출자가 입력칸을 올린다.
 */
export function placeSuggestions(
  r: SugRect,
  bounds: SugBounds,
  layoutH: number,
  minWidth: number,
  scrolled: boolean,
): { place: SugPlacement | null; wantScroll: boolean } {
  // 입력칸이 보이는 범위 밖으로 완전히 나갔으면 목록도 숨긴다 — 떠다니는 목록이
  // 머리글 같은 엉뚱한 자리를 덮는다.
  if (r.bottom < bounds.top || r.top > bounds.bottom || r.width === 0) {
    return { place: null, wantScroll: false }
  }
  const vw = bounds.width
  const width = Math.min(Math.max(r.width, minWidth), vw - EDGE * 2)
  const left = Math.max(EDGE, Math.min(r.left, vw - width - EDGE))
  const below = bounds.bottom - r.bottom - GAP - EDGE
  const above = r.top - bounds.top - GAP - EDGE

  const down = (h: number): SugPlacement => ({ left, width, top: r.bottom + GAP, maxHeight: h })
  // 위로 펼 때는 목록 바닥을 입력칸 윗변에 붙인다 — 입력칸을 덮지 않는다.
  const up = (h: number): SugPlacement => ({ left, width, bottom: layoutH - r.top + GAP, maxHeight: h })

  if (vw >= NARROW_W) {
    if (below < Math.min(MAX_H, MIN_BELOW) && above > below) {
      return { place: up(Math.min(MAX_H, above)), wantScroll: false }
    }
    return { place: down(Math.max(80, Math.min(MAX_H, below))), wantScroll: false }
  }

  if (below >= MIN_ROWS_H) return { place: down(Math.min(MAX_H, below)), wantScroll: false }
  if (!scrolled) {
    // 일단 그릴 수 있는 쪽에 그려 두고, 입력칸을 올린 뒤 다시 잰다.
    return { place: below >= above ? down(Math.max(ONE_ROW, below)) : up(Math.min(MAX_H, above)), wantScroll: true }
  }
  if (above > below) return { place: up(Math.min(MAX_H, above)), wantScroll: false }
  return { place: down(Math.max(ONE_ROW, Math.min(MAX_H, below))), wantScroll: false }
}

/** 두 세로 범위의 교집합. 스크롤 영역이 없으면 화면 범위 그대로. */
export function intersectBounds(
  view: SugBounds,
  scroller: { top: number; bottom: number } | null,
): SugBounds {
  if (!scroller) return view
  const top = Math.max(view.top, scroller.top)
  const bottom = Math.min(view.bottom, scroller.bottom)
  // 스크롤 영역이 화면 밖으로 밀려 교집합이 없으면 화면 범위를 쓴다.
  if (bottom - top < ONE_ROW) return view
  return { top, bottom, width: view.width }
}
