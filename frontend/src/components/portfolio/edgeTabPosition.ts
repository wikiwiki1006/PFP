/**
 * components/portfolio/edgeTabPosition.ts
 * ────────────────────────────────────
 * 휴대폰 포트폴리오 화면 오른쪽 가장자리의 '브리핑·뉴스' 탭 — 위치 계산만 (DOM 모름, node --test 로 잰다:
 * e2e/unit/edgeTabPosition.test.mjs).
 *
 * 위치는 **화면 높이 비율이 아니라 움직일 수 있는 구간 안의 비율(0~1)** 로 저장한다. 구간은 본문(<main>)의
 * 위·아래 끝 — 위로는 상단 바, 아래로는 하단 탭 바와 홈 인디케이터(safe-area) 를 넘지 않는다. 비율로 두면
 * 화면을 돌리거나 주소창이 접혀 본문 높이가 바뀌어도 '같은 자리쯤' 에 남고, 끝에 붙여 둔 탭은 끝에 남는다.
 *
 * 예전 가장자리 세로 탭(모바일 감사 T-02)은 자리를 옮길 수는 있었지만 기억하지 못해 열 때마다 같은 자리에서
 * 검색 버튼·휴지통 등을 덮었다. 지금은 옮긴 자리를 이 브라우저에 남긴다 (pfp_brief_tab_pos).
 */

/** localStorage 키 — 값은 구간 안 비율 '0'~'1'. */
export const EDGE_TAB_KEY = 'pfp_brief_tab_pos'
/**
 * 처음 자리 — 구간의 95% 지점(하단 탭 바 바로 위쪽). 첫 화면(스크롤 0)에서 그 높이의 오른쪽 끝은 자산 그래프의
 * 그림 자리라 누르는 것이 없다 (실측 390×844: 탭 626~742 · 그래프 520~750 · 그 아래 '거래 내역' 탭 757~;
 * 360×740: 탭 528~644 · 기간 칩 432~472). 70% 지점은 360 폭에서 '전체' 칩과 ⓘ 설명 버튼을 덮었다.
 * 엄지가 닿는 높이이기도 하다. 스크롤하면 그 아래로 다른 것이 지나가므로, 거슬리면 끌어서 옮긴다.
 */
export const EDGE_TAB_DEFAULT = 0.95
/**
 * 가로로 눕힌 휴대폰(키 390 안팎 — 하단 탭 바가 없고 본문 구간이 탭 높이의 세 배쯤)의 처음 자리. 95% 지점은
 * 종목 수익률의 기간 칩('전체' — 오른쪽 끝에 붙어 있다)을 덮었다. 70% 지점은 지수 띠·검색 줄의 오른쪽 빈자리다
 * (실측 844×390: 탭 206~322).
 */
export const EDGE_TAB_DEFAULT_LANDSCAPE = 0.7

/** 저장값이 없을 때의 자리 — 가로 휴대폰(shortWide)은 따로. */
export function edgeTabDefault(shortWide: boolean): number {
  return shortWide ? EDGE_TAB_DEFAULT_LANDSCAPE : EDGE_TAB_DEFAULT
}
/** 이만큼(px) 움직이기 전에는 누름(탭)이다. 그 뒤로는 끌기이고, 손을 떼도 패널을 열지 않는다. */
export const EDGE_TAB_DRAG_THRESHOLD = 6
/** 상단 바·하단 탭 바와 띄우는 거리 (px). */
export const EDGE_TAB_MARGIN = 8
/** 키보드 위·아래 화살표 한 번에 옮기는 거리 (px). */
export const EDGE_TAB_KEY_STEP = 24

export interface EdgeTabBand {
  /** 본문 윗변 (상단 바 아래, 화면 좌표 px) */
  top: number
  /** 본문 아랫변 (하단 탭 바 위 — 탭 바가 없으면 화면 아래에서 safe-area 를 뺀 자리) */
  bottom: number
}
export interface EdgeTabRange { min: number; max: number }

const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v)

/** 탭 윗변이 움직일 수 있는 구간. 본문이 탭보다 낮으면 위쪽에 붙인다(min = max). */
export function edgeTabRange(band: EdgeTabBand, tabH: number, margin = EDGE_TAB_MARGIN): EdgeTabRange {
  const min = band.top + margin
  const max = Math.max(min, band.bottom - margin - tabH)
  return { min, max }
}

/** 비율 → 윗변 (px). */
export function edgeTabTop(frac: number, range: EdgeTabRange): number {
  return Math.round(range.min + clamp01(frac) * (range.max - range.min))
}

/** 윗변 (px, 구간 밖이어도 된다) → 비율. 구간이 한 점이면 0. */
export function edgeTabFrac(top: number, range: EdgeTabRange): number {
  const span = range.max - range.min
  if (!(span > 0)) return 0
  return clamp01((top - range.min) / span)
}

/** 저장값 읽기 — 없거나 숫자가 아니면 null(처음 자리를 쓴다 — edgeTabDefault), 범위 밖이면 끝으로 붙인다. */
export function parseEdgeTabFrac(raw: string | null | undefined): number | null {
  if (raw == null || raw.trim() === '') return null
  const v = Number(raw)
  return Number.isFinite(v) ? clamp01(v) : null
}

/** 누름인가 끌기인가 — 세로로 문턱을 넘게 움직였으면 끌기. */
export function isEdgeTabDrag(dy: number, threshold = EDGE_TAB_DRAG_THRESHOLD): boolean {
  return Math.abs(dy) >= threshold
}
