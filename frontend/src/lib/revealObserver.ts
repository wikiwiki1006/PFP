/**
 * lib/revealObserver.ts — 화면 전체가 같이 쓰는 등장 동작 관찰자 (2026-12).
 *
 * 쓰는 법 — 요소에 속성만 붙인다. 컴포넌트마다 관찰자를 만들지 않는다.
 *   data-reveal            카드·패널이 보이기 시작할 때 살짝 떠오르며 나타난다 (불투명도 + 16px 이동)
 *   data-reveal="wipe"     왼쪽에서 오른쪽으로 걷히며 나타난다 (자산 곡선처럼 캔버스 차트)
 *   data-grow="x"          막대가 왼쪽에서 자란다 (scaleX 0 → 1)
 *   data-grow="x-end"      막대가 오른쪽에서 자란다 (음수 막대)
 *   data-grow="y"          막대가 아래에서 자란다
 *
 * Layout 이 startMotionObserver() 를 한 번 켠다. 이미 있는 요소와 나중에 붙는 요소(경로 이동·
 * 데이터 도착)를 MutationObserver 로 찾아 IntersectionObserver **하나**로 지켜본다.
 *
 * 안전장치 — 동작이 실패해도 글자가 숨지 않는다:
 *   · 숨김 클래스는 이 파일만 붙이고, 붙이는 순간 관찰도 같이 건다. IntersectionObserver 가 없거나
 *     움직임 줄이기 설정이면 아무것도 붙이지 않는다 (처음부터 보인다).
 *   · 붙인 뒤 4초가 지나도 화면 안에 있는데 숨어 있으면 그냥 드러낸다.
 *   · 동작이 끝나면 클래스와 지연값을 지운다 — transform 이 남으면 그 안의 position:fixed
 *     툴팁(섹터 비중 등)이 카드 기준으로 붙어 버린다.
 *   · 크기·자리는 바꾸지 않는다 (transform·opacity·clip-path 만) — 레이아웃 이동이 없다.
 */
import { prefersReducedMotion, staggerDelay } from './motion'

const SELECTOR = '[data-reveal], [data-grow]'
const REVEAL_MS = 520
const WIPE_MS = 900
const GROW_MS = 750
const FAILSAFE_MS = 4000

let io: IntersectionObserver | null = null
// 지켜보는 요소 → 보이면 부를 함수들 (막대 여럿이 같은 바탕 칸을 지켜볼 수 있다)
const waiting = new Map<Element, Set<(index: number) => void>>()
const prepared = new WeakSet<Element>()

function ensureIO(): IntersectionObserver | null {
  if (io) return io
  if (typeof window === 'undefined' || typeof window.IntersectionObserver !== 'function') return null
  io = new IntersectionObserver((entries) => {
    // 같은 순간 들어온 요소들은 한 묶음 — 문서 순서대로 조금씩 늦춰 차례로 나타나게 한다.
    // 넓이 0 인 교차(접힌 칸 안·가장자리만 닿음)는 보이는 것이 아니다. 문턱을 [0, 0.01] 로 두어
    // 넓이가 생기는 순간(칸을 펼침) 다시 알림이 온다.
    const hits = entries
      .filter(e => e.isIntersecting && e.intersectionRect.width > 0 && e.intersectionRect.height > 0)
      .map(e => e.target)
    hits.forEach((el, i) => {
      const cbs = waiting.get(el)
      if (!cbs) return
      waiting.delete(el)
      io?.unobserve(el)
      cbs.forEach(cb => cb(i))
    })
  }, { threshold: [0, 0.01] })
  return io
}

/** 움직임을 써도 되는 환경인가 (관찰자 있음 · 움직임 줄이기 아님). */
export function motionEnabled(): boolean {
  return typeof window !== 'undefined'
    && typeof window.IntersectionObserver === 'function'
    && !prefersReducedMotion()
}

/** 요소가 지금 화면(뷰포트) 안에 조금이라도 보이는가. 크기 없는 요소는 아니다. */
export function inViewport(el: Element): boolean {
  const r = el.getBoundingClientRect()
  if (r.width === 0 && r.height === 0) return false
  const h = window.innerHeight || document.documentElement.clientHeight
  const w = window.innerWidth || document.documentElement.clientWidth
  let top = Math.max(r.top, 0), left = Math.max(r.left, 0)
  let bottom = Math.min(r.bottom, h), right = Math.min(r.right, w)
  // 넘침을 자르는 조상(접힌 '상세보기' 칸·가로 스크롤 띠)에 가려진 부분은 보이지 않는 것으로 친다 —
  // IntersectionObserver 와 같은 판단. 이게 없으면 접힌 칸 안의 숫자가 안 보이는 채로 올라가 버린다.
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const cs = getComputedStyle(p)
    if (cs.overflowX === 'visible' && cs.overflowY === 'visible') continue
    const pr = p.getBoundingClientRect()
    top = Math.max(top, pr.top); left = Math.max(left, pr.left)
    bottom = Math.min(bottom, pr.bottom); right = Math.min(right, pr.right)
    if (bottom <= top || right <= left) return false
  }
  return bottom > top && right > left
}

/**
 * el 이 처음 보일 때 cb 를 한 번 부른다 (관찰자 하나를 같이 쓴다). 돌려준 함수로 취소한다.
 * 관찰자가 없는 환경에서는 바로 부른다.
 */
export function whenVisible(el: Element, cb: (index: number) => void): () => void {
  const obs = ensureIO()
  if (!obs) { cb(0); return () => {} }
  // 화면에서 빠진(언마운트된) 요소가 쌓이지 않게 가끔 치운다.
  if (waiting.size > 300) {
    for (const k of [...waiting.keys()]) if (!k.isConnected) { waiting.delete(k); obs.unobserve(k) }
  }
  let set = waiting.get(el)
  if (!set) { set = new Set(); waiting.set(el, set); obs.observe(el) }
  set.add(cb)
  return () => {
    const cur = waiting.get(el)
    if (!cur) return
    cur.delete(cb)
    if (cur.size === 0) { waiting.delete(el); obs.unobserve(el) }
  }
}

function play(el: HTMLElement, index: number) {
  const grow = el.dataset.grow
  const wipe = el.dataset.reveal === 'wipe'
  const step = grow != null ? 45 : 70
  const delay = staggerDelay(index, step, grow != null ? 315 : 350)
  const dur = grow != null ? GROW_MS : wipe ? WIPE_MS : REVEAL_MS
  if (delay) el.style.transitionDelay = `${delay}ms`
  // 숨김 상태가 한 프레임 그려진 뒤에 전환을 건다 — 같은 프레임이면 전환 없이 바로 끝 상태가 된다.
  requestAnimationFrame(() => {
    el.classList.add('motion-in')
    window.setTimeout(() => finish(el), delay + dur + 80)
  })
}

function finish(el: HTMLElement) {
  el.classList.remove('motion-pending', 'motion-in')
  el.style.transitionDelay = ''
}

function prepare(el: HTMLElement) {
  if (prepared.has(el)) return
  prepared.add(el)
  // 자라는 막대는 scaleX(0) 이라 제 상자 폭이 0 이다 — 관찰자가 영영 '보임' 을 알리지 못한다.
  // 그래서 막대 대신 바탕 칸(부모)을 지켜본다.
  const target = el.dataset.grow != null && el.parentElement ? el.parentElement : el
  el.classList.add('motion-pending')
  const cancel = whenVisible(target, (i) => play(el, i))
  // 실패 안전장치: 오래 숨어 있는데 화면 안이면 드러낸다.
  window.setTimeout(() => {
    if (el.classList.contains('motion-pending') && !el.classList.contains('motion-in') && el.isConnected && inViewport(target)) {
      cancel()
      finish(el)
    }
  }, FAILSAFE_MS)
}

function scan(node: Node) {
  if (!(node instanceof HTMLElement)) return
  if (node.matches(SELECTOR)) prepare(node)
  node.querySelectorAll<HTMLElement>(SELECTOR).forEach(prepare)
}

/**
 * root 아래(지금 있는 것 + 나중에 붙는 것)의 data-reveal / data-grow 요소에 등장 동작을 건다.
 * 움직임을 쓸 수 없는 환경이면 아무것도 하지 않는다. 돌려준 함수로 끈다.
 */
export function startMotionObserver(root: HTMLElement): () => void {
  if (!motionEnabled()) return () => {}
  scan(root)
  const mo = new MutationObserver((records) => {
    for (const r of records) r.addedNodes.forEach(scan)
  })
  mo.observe(root, { childList: true, subtree: true })
  return () => mo.disconnect()
}
