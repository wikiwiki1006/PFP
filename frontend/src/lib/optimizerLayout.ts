/**
 * lib/optimizerLayout.ts
 * ──────────────────────
 * 최적화 화면(`pages/Optimizer.tsx`)의 좁은 화면 배치 계산.
 *
 * 휴대폰에서 이 화면은 세 가지로 깨졌다 (모바일 QA, 2026-11-30).
 *  - 효율적 프론티어가 580×270 고정 viewBox 를 293px 에 줄여 그려 축 글씨가 실제
 *    5~6px 이었다 → `frontierLayout` 이 **CSS 픽셀**로 배치한다 (휴대폰만).
 *  - 용어 풀이 상자가 낱말의 왼쪽 끝에 붙어 화면 오른쪽 밖으로 100px 넘게 잘렸고,
 *    표의 가로 스크롤 상자 안에서는 위가 잘렸다 → `placePopover` 가 화면 안에 넣는다.
 *  - 비중 막대 차트가 한국 종목명이 길면 축 이름을 조용히 빼먹었다 (막대 4개에
 *    이름 3개) → `fitLabel` 로 칸 폭에 맞춰 줄이고 전부 그린다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node --test 가 진짜 소스를 부른다).
 */

export interface Rect { left: number; top: number; bottom: number }
export interface Size { width: number; height: number }

/**
 * 고정 위치 풀이 상자의 자리. 낱말 **위**가 기본이고, 위에 자리가 없으면 아래로 간다.
 * 가로는 낱말 왼쪽 끝에서 시작하되 화면 양옆 `gutter` 안으로 민다. 상자가 화면보다
 * 넓으면 폭을 화면에 맞춘다 (`width` 로 돌려준다).
 */
export function placePopover(
  anchor: Rect, pop: Size, viewport: Size,
  { gutter = 8, gap = 6 }: { gutter?: number; gap?: number } = {},
): { left: number; top: number; width: number } {
  const width = Math.max(0, Math.min(pop.width, viewport.width - gutter * 2))
  const maxLeft = viewport.width - gutter - width
  const left = Math.max(gutter, Math.min(anchor.left, maxLeft))
  const above = anchor.top - gap - pop.height
  const below = anchor.bottom + gap
  let top: number
  if (above >= gutter) top = above
  else if (below + pop.height <= viewport.height - gutter) top = below
  // 위아래 어느 쪽도 다 안 들어가면 더 넓은 쪽에 붙이고 화면 위 끝은 넘지 않는다.
  else top = anchor.top > viewport.height - anchor.bottom ? Math.max(gutter, above) : below
  return { left, top, width }
}

/** 글자 하나의 대략적인 폭(px). 한글·한자·가나는 글자 크기만큼, 그 밖은 0.62배. */
function charWidth(ch: string, fontPx: number): number {
  return /[ᄀ-ᇿ　-鿿가-힯＀-￯]/.test(ch) ? fontPx : fontPx * 0.62
}

export function textWidth(s: string, fontPx: number): number {
  let w = 0
  for (const ch of s) w += charWidth(ch, fontPx)
  return w
}

/**
 * `maxPx` 에 들어가게 줄인 이름. 들어가면 그대로, 아니면 뒤를 자르고 '…' 를 붙인다.
 * 한 글자도 못 넣을 폭이면 첫 글자 + '…' — 빈 칸보다는 어느 종목인지 짐작이 간다.
 */
export function fitLabel(label: string, maxPx: number, fontPx: number): string {
  if (textWidth(label, fontPx) <= maxPx) return label
  const ell = '…'
  const budget = maxPx - textWidth(ell, fontPx)
  const chars = [...label]
  let out = ''
  let w = 0
  for (const ch of chars) {
    const cw = charWidth(ch, fontPx)
    if (w + cw > budget) break
    out += ch
    w += cw
  }
  return (out || chars[0] || '') + ell
}

export interface FrontierLayout {
  W: number
  H: number
  M: { top: number; right: number; bottom: number; left: number }
  xTicks: number
  yTicks: number
  fontSize: number
  /** 전략 이름·샤프를 그림 안에 적는가. 휴대폰은 겹치므로 범례로 옮긴다. */
  inlineLabels: boolean
  /** 점 반지름 [후광, 점] */
  dot: [number, number]
}

/** 데스크탑 배치 — 예전 고정 viewBox 그대로다 (데스크탑 화면은 바꾸지 않는다). */
export const DESKTOP_FRONTIER: FrontierLayout = {
  W: 580, H: 270,
  M: { top: 24, right: 110, bottom: 48, left: 52 },
  xTicks: 5, yTicks: 5, fontSize: 9.5, inlineLabels: true, dot: [14, 7],
}

/**
 * 휴대폰 배치. `width` 는 그림 상자의 실제 CSS 폭이라 viewBox 와 1:1 이다 — 글씨가
 * 적힌 크기 그대로 보인다. 폭을 아직 못 쟀으면(0) 데스크탑 배치를 쓴다.
 */
export function frontierLayout(width: number, mobile: boolean): FrontierLayout {
  if (!mobile || !(width > 0)) return DESKTOP_FRONTIER
  return {
    W: Math.round(width), H: 240,
    M: { top: 14, right: 14, bottom: 40, left: 58 },
    xTicks: 3, yTicks: 4, fontSize: 11, inlineLabels: false, dot: [10, 6],
  }
}

const CIRCLED = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'

/** 상관 행렬 열 머리의 짧은 번호 (0 부터). 20 을 넘으면 그냥 숫자. */
export function circledIndex(i: number): string {
  return i >= 0 && i < 20 ? [...CIRCLED][i] : String(i + 1)
}
