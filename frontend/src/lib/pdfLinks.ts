/**
 * lib/pdfLinks.ts
 * ───────────────
 * 이미지로 찍은 PDF(html2canvas → jsPDF `addImage`)에 눌리는 링크 영역을 얹는다.
 *
 * 이미지 PDF 에는 글자가 없어 링크도 없다. jsPDF 의 `link(x, y, w, h, { url })` 로 링크
 * 주석(/Annot /Link /URI)을 페이지 위에 따로 놓는다. 위치는 캡처 직전 DOM 에서 링크 글자의
 * 줄 상자(`getClientRects`)를 재어 캔버스 → 페이지(mm) 좌표로 옮긴다. 페이지는 캔버스를
 * `slicePx` 높이로 잘라 만들므로, 페이지 경계에 걸친 상자는 두 페이지로 나눈다.
 *
 * 순수 함수 — `e2e/unit/pdfLinks.test.mjs` 가 좌표 변환을 검사한다. 실제 PDF 의 링크가
 * 글자 위에 놓이는지는 브라우저 검사로 확인했다 (2026-11-30, 링크 색 픽셀 대조).
 */
import { safeExternalHref } from './briefLinks.ts'

/** PDF 캡처에서 링크 글자 색. 캔버스에서 링크 글자를 찾는 기준이라 CSS 와 같은 값을 쓴다. */
export const PDF_LINK_COLOR = '#1d4ed8'

/** 흰 바탕 위 PDF_LINK_COLOR 글자(안티앨리어싱 포함)인가. */
export function isLinkInk(r: number, g: number, b: number): boolean {
  return b > 150 && b - r > 90 && b - g > 50
}

export interface CssRect { left: number; top: number; width: number; height: number }
export interface LinkRects { url: string; rects: CssRect[] }
export interface PdfLinkBox { page: number; x: number; y: number; w: number; h: number; url: string }

/**
 * 캡처할 요소 안의 링크 상자를 그 요소 왼쪽 위 기준(CSS px)으로 잰다. http(s) 가 아닌 링크는 뺀다.
 * DOM 을 받으므로 브라우저에서만 부른다.
 */
export function collectLinkRects(root: Element, origin: { left: number; top: number }): LinkRects[] {
  const out: LinkRects[] = []
  root.querySelectorAll('a[href]').forEach(a => {
    const url = safeExternalHref(a.getAttribute('href'))
    if (!url) return
    const rects = Array.from(a.getClientRects())
      .filter(r => r.width > 0 && r.height > 0)
      .map(r => ({ left: r.left - origin.left, top: r.top - origin.top, width: r.width, height: r.height }))
    if (rects.length) out.push({ url, rects })
  })
  return out
}

/**
 * CSS 상자 → PDF 페이지별 링크 상자(mm).
 * - `cssToCanvas`: 캔버스 px / CSS px (html2canvas `scale`)
 * - `pxPerMm`: 캔버스 px / PDF mm (캔버스 너비 = 페이지 너비)
 * - `slicePx`: 한 페이지에 들어가는 캔버스 높이(px)
 * - `pageCount`: 만든 페이지 수 — 그 밖의 상자는 버린다
 */
export function pdfLinkBoxes(
  links: LinkRects[],
  { cssToCanvas, pxPerMm, slicePx, pageCount }:
    { cssToCanvas: number; pxPerMm: number; slicePx: number; pageCount: number },
): PdfLinkBox[] {
  const out: PdfLinkBox[] = []
  if (!(cssToCanvas > 0) || !(pxPerMm > 0) || !(slicePx > 0) || !(pageCount > 0)) return out
  for (const { url, rects } of links) {
    for (const r of rects) {
      if (!(r.width > 0) || !(r.height > 0)) continue
      const top = r.top * cssToCanvas
      const bottom = (r.top + r.height) * cssToCanvas
      const x = (r.left * cssToCanvas) / pxPerMm
      const w = (r.width * cssToCanvas) / pxPerMm
      const first = Math.max(0, Math.floor(top / slicePx))
      const last = Math.min(pageCount - 1, Math.floor((bottom - 1e-6) / slicePx))
      for (let p = first; p <= last; p++) {
        const segTop = Math.max(top, p * slicePx)
        const segBot = Math.min(bottom, (p + 1) * slicePx)
        if (segBot - segTop <= 0) continue
        out.push({ page: p, x, y: (segTop - p * slicePx) / pxPerMm, w, h: (segBot - segTop) / pxPerMm, url })
      }
    }
  }
  return out
}

/**
 * 링크 상자 세로 위치를 캔버스에 **실제로 그려진** 링크 글자에 맞춘다.
 *
 * html2canvas 는 글자를 DOM 보다 아래에 그린다 (실측 2026-11-30: 13.5px 본문에서 약 7 CSS px —
 * 링크 상자가 글자 위 절반에 걸렸다). 글꼴·환경마다 어긋남이 다르므로 값을 박지 않고, 상자 주변
 * 한 줄 범위에서 링크 색 픽셀이 있는 줄을 찾아 그 띠로 옮긴다. 줄바꿈된 링크의 다음 줄 띠와
 * 헷갈리지 않게 원래 상자와 가장 많이 겹치는(없으면 가장 가까운) 띠를 고른다.
 *
 * - `rows`: 검색 영역의 줄별 링크색 픽셀 수 (영역 위쪽 = 0)
 * - `target`: 원래 상자의 세로 범위 (같은 좌표)
 * 찾지 못하면 null — 호출자는 원래 상자를 쓴다.
 */
export function inkBand(rows: number[], target: { top: number; bottom: number },
  { minPerRow = 2, gap = 3 } = {}): { top: number; bottom: number } | null {
  const bands: { top: number; bottom: number }[] = []
  let cur: { top: number; bottom: number } | null = null
  let lastInk = -Infinity
  rows.forEach((n, y) => {
    if (n < minPerRow) return
    if (cur && y - lastInk <= gap) cur.bottom = y + 1
    else { cur = { top: y, bottom: y + 1 }; bands.push(cur) }
    lastInk = y
  })
  if (!bands.length) return null
  const overlap = (b: { top: number; bottom: number }) =>
    Math.min(b.bottom, target.bottom) - Math.max(b.top, target.top)
  const dist = (b: { top: number; bottom: number }) =>
    Math.abs((b.top + b.bottom) / 2 - (target.top + target.bottom) / 2)
  return bands.reduce((best, b) => {
    const ob = overlap(b), oBest = overlap(best)
    if (ob > 0 || oBest > 0) return ob > oBest ? b : best
    return dist(b) < dist(best) ? b : best
  })
}

/**
 * `collectLinkRects` 의 상자를 캔버스의 링크 글자 띠에 맞춘다 (브라우저 전용 — 캔버스를 읽는다).
 * `cssToCanvas` 는 캔버스 px / CSS px. 가로 위치는 DOM 그대로 둔다 (어긋나지 않았다).
 */
export function snapLinkRectsToInk(links: LinkRects[], canvas: HTMLCanvasElement, cssToCanvas: number): LinkRects[] {
  const ctx = canvas.getContext('2d', { willReadFrequently: true } as CanvasRenderingContext2DSettings)
  if (!ctx || !(cssToCanvas > 0)) return links
  let missed = 0
  const out = links.map(({ url, rects }) => ({
    url,
    rects: rects.map(r => {
      const x0 = Math.max(0, Math.floor(r.left * cssToCanvas))
      const x1 = Math.min(canvas.width, Math.ceil((r.left + r.width) * cssToCanvas))
      const h = r.height * cssToCanvas
      const y0 = Math.max(0, Math.floor(r.top * cssToCanvas - h))
      const y1 = Math.min(canvas.height, Math.ceil((r.top + r.height) * cssToCanvas + h))
      if (x1 <= x0 || y1 <= y0) { missed++; return r }
      const d = ctx.getImageData(x0, y0, x1 - x0, y1 - y0).data
      const w = x1 - x0
      const rows: number[] = []
      for (let y = 0; y < y1 - y0; y++) {
        let n = 0
        for (let x = 0; x < w; x++) {
          const k = (y * w + x) * 4
          if (isLinkInk(d[k], d[k + 1], d[k + 2])) n++
        }
        rows.push(n)
      }
      const band = inkBand(rows, { top: r.top * cssToCanvas - y0, bottom: (r.top + r.height) * cssToCanvas - y0 })
      if (!band) { missed++; return r }
      const pad = 2 * cssToCanvas
      const top = (y0 + band.top - pad) / cssToCanvas
      const bottom = (y0 + band.bottom + pad) / cssToCanvas
      return { left: r.left, top, width: r.width, height: bottom - top }
    }),
  }))
  if (missed) console.warn(`[PDF] 링크 ${missed}개는 그려진 글자를 찾지 못해 DOM 위치로 둔다`)
  return out
}
