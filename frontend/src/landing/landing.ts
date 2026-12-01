/**
 * 줍줍 소개 페이지의 움직임. 내용은 전부 landing.html 에 있고(검색 로봇이 읽는다),
 * 여기서는 보이는 방식만 바꾼다 — 이 스크립트가 없어도 페이지는 온전히 읽힌다.
 *
 *  · 첫 화면 문장·휴대폰이 차례로 올라온다
 *  · 스크롤 위치에 따라 휴대폰 화면이 기능 단계별로 바뀐다 (데스크톱)
 *  · 섹션이 들어올 때 나타나고, 숫자는 0 부터 센다
 *  · '두 시장' 표기가 미국 ↔ 한국으로 번갈아 바뀐다
 */

const root = document.documentElement
const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches

// ── 첫 화면 ───────────────────────────────────────────────────────────
document.querySelectorAll<HTMLElement>('[data-rise]').forEach((el, i) => {
  el.style.setProperty('--d', `${0.08 + i * 0.09}s`)
})
requestAnimationFrame(() => requestAnimationFrame(() => root.classList.add('is-ready')))

// ── 상단 바 ───────────────────────────────────────────────────────────
const nav = document.querySelector<HTMLElement>('[data-nav]')
const onScrollNav = () => nav?.classList.toggle('is-scrolled', window.scrollY > 8)
onScrollNav()

// ── 휴대폰 시차 ───────────────────────────────────────────────────────
const parallax = Array.from(document.querySelectorAll<HTMLElement>('[data-parallax]'))
let ticking = false
function onScroll() {
  onScrollNav()
  if (reduced || ticking || !parallax.length) return
  ticking = true
  requestAnimationFrame(() => {
    const y = Math.min(window.scrollY, 900)
    for (const el of parallax) el.style.setProperty('--py', `${(y * Number(el.dataset.parallax)).toFixed(1)}px`)
    ticking = false
  })
}
window.addEventListener('scroll', onScroll, { passive: true })

// ── 숫자 세기 ─────────────────────────────────────────────────────────
function countUp(el: HTMLElement) {
  const to = Number(el.dataset.count)
  if (!Number.isFinite(to) || reduced) return
  const dur = 900
  const t0 = performance.now()
  const step = (t: number) => {
    const p = Math.min(1, (t - t0) / dur)
    el.textContent = String(Math.round(to * (1 - Math.pow(1 - p, 3))))
    if (p < 1) requestAnimationFrame(step)
  }
  el.textContent = '0'
  requestAnimationFrame(step)
}

// ── 들어올 때 나타나기 ────────────────────────────────────────────────
const revealIO = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (!e.isIntersecting) continue
    const el = e.target as HTMLElement
    // 같은 줄의 형제끼리는 조금씩 늦게 — 한꺼번에 튀어나오지 않게
    const sibs = Array.from(el.parentElement?.querySelectorAll(':scope > [data-reveal]') ?? [])
    const idx = Math.max(0, sibs.indexOf(el))
    el.style.setProperty('--d', `${Math.min(idx, 4) * 0.08}s`)
    el.classList.add('is-in')
    el.querySelectorAll<HTMLElement>('[data-count]').forEach(countUp)
    revealIO.unobserve(el)
  }
}, { rootMargin: '0px 0px -12% 0px', threshold: 0.12 })
document.querySelectorAll('[data-reveal]').forEach((el) => revealIO.observe(el))

// ── 기능 스토리: 화면 가운데에 온 단계가 휴대폰 화면을 정한다 ─────────────
const story = document.querySelector<HTMLElement>('[data-story]')
if (story) {
  const steps = Array.from(story.querySelectorAll<HTMLElement>('[data-step]'))
  const screens = Array.from(story.querySelectorAll<HTMLImageElement>('[data-screen]'))
  const dots = Array.from(story.querySelectorAll<HTMLElement>('.story__dots li'))
  let current = -1
  const activate = (i: number) => {
    if (i === current) return
    current = i
    steps.forEach((s, k) => s.classList.toggle('is-active', k === i))
    screens.forEach((s, k) => s.classList.toggle('is-active', k === i))
    dots.forEach((d, k) => d.classList.toggle('is-active', k === i))
  }
  const stepIO = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) activate(Number((e.target as HTMLElement).dataset.step))
  }, { rootMargin: '-48% 0px -48% 0px' })
  steps.forEach((s) => stepIO.observe(s))
  activate(0)
  // 첫 화면 다음부터 쓰일 캡처는 미리 받아 둔다 — 단계가 바뀔 때 빈 화면이 보이지 않게
  const warm = () => screens.forEach((img) => { img.loading = 'eager' })
  if ('requestIdleCallback' in window) (window as any).requestIdleCallback(warm, { timeout: 2500 })
  else setTimeout(warm, 1500)
}

// ── 두 시장: 표기 번갈아 보이기 ───────────────────────────────────────
type Market = 'US' | 'KR'
const FORMATS: Record<Market, Record<string, string>> = {
  US: { price: '$231.45', big: '$4.20T', index: 'S&P 500 · 나스닥', hours: '09:30–16:00 ET', rf: '미 국채 3년' },
  KR: { price: '₩71,900', big: '₩4.20조', index: '코스피 · 코스닥', hours: '09:00–15:30 KST', rf: '국고채 3년' },
}
const sw = document.querySelector<HTMLElement>('[data-market-switch]')
const marketScreens = Array.from(document.querySelectorAll<HTMLElement>('[data-market-screen]'))
if (sw) {
  const buttons = Array.from(sw.querySelectorAll<HTMLButtonElement>('[data-market]'))
  const cells = Array.from(sw.querySelectorAll<HTMLElement>('[data-f]'))
  let market: Market = 'US'
  let auto: number | undefined
  const show = (m: Market) => {
    if (m === market) return
    market = m
    sw.dataset.current = m
    buttons.forEach((b) => b.setAttribute('aria-selected', String(b.dataset.market === m)))
    marketScreens.forEach((img) => img.classList.toggle('is-active', img.dataset.marketScreen === m))
    cells.forEach((c, i) => {
      if (reduced) { c.textContent = FORMATS[m][c.dataset.f!]; return }
      setTimeout(() => {
        c.classList.add('is-swapping')
        setTimeout(() => { c.textContent = FORMATS[m][c.dataset.f!]; c.classList.remove('is-swapping') }, 220)
      }, i * 60)
    })
  }
  const stopAuto = () => { if (auto !== undefined) { clearInterval(auto); auto = undefined } }
  buttons.forEach((b) => b.addEventListener('click', () => { stopAuto(); show(b.dataset.market as Market) }))
  const swIO = new IntersectionObserver(([e]) => {
    if (e.isIntersecting && auto === undefined && !sw.dataset.touched) {
      auto = window.setInterval(() => show(market === 'US' ? 'KR' : 'US'), 3200)
    } else if (!e.isIntersecting) stopAuto()
  }, { threshold: 0.4 })
  swIO.observe(sw)
  // 한국 화면 캡처는 처음 바뀌기 전에 받아 둔다
  marketScreens.forEach((img) => { (img as HTMLImageElement).loading = 'eager' })
  buttons.forEach((b) => b.addEventListener('click', () => { sw.dataset.touched = '1' }))
}
