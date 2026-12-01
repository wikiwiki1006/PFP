/**
 * 줍줍 소개 페이지의 움직임 (GSAP ScrollTrigger).
 *
 * 내용은 전부 landing.html 에 있고(검색 로봇이 읽는다) 여기서는 보이는 방식만 바꾼다.
 * 이 스크립트가 없어도, 또는 고정 장면을 쓰지 않는 조건이어도 페이지는 온전히 읽힌다.
 *
 *  데스크톱(가로 900px·세로 620px 이상, 움직임 줄이기 꺼짐)
 *   · 장면(.scene)을 화면에 고정하고 스크롤로 글과 기기 화면을 넘긴다
 *   · 기기는 휴대폰 ↔ 노트북으로 모양이 바뀐다 (CSS 변수 --fw… 를 움직인다)
 *   · 전날 브리핑은 카드 세 장이 차례로 쌓이고, '다른 점'은 가로로 흐른다
 *  그 밖(휴대폰 등)
 *   · 고정 없이 세로로 읽는다. 들어올 때 나타나는 효과와 숫자 세기만 남긴다.
 *  두 조건은 landing.css 의 @media 와 같은 식이어야 한다 (STATIC_QUERY).
 */
import gsap from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'

gsap.registerPlugin(ScrollTrigger)

const STATIC_QUERY = '(max-width: 899px), (max-height: 619px), (prefers-reduced-motion: reduce)'
const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)').matches
document.documentElement.classList.add('js')

// ── 기기 모양: 휴대폰 / 노트북 ────────────────────────────────────────
type Form = 'phone' | 'laptop'
const FORM: Record<Form, Record<string, string>> = {
  phone:  { '--fw': '290px', '--fh': '628px', '--fr': '44px', '--fp': '10px', '--bar': '34px' },
  laptop: { '--fw': '660px', '--fh': '412px', '--fr': '14px', '--fp': '12px', '--bar': '0px' },
}

// ── 상단 바: 스크롤 진행 막대 · 현재 구간 표시 ────────────────────────
const nav = document.querySelector<HTMLElement>('[data-nav]')
const progress = document.querySelector<HTMLElement>('[data-progress]')
ScrollTrigger.create({
  start: 0, end: 'max',
  onUpdate: (self) => {
    nav?.classList.toggle('is-scrolled', self.scroll() > 8)
    if (progress) progress.style.transform = `scaleX(${self.progress.toFixed(4)})`
  },
})
document.querySelectorAll<HTMLAnchorElement>('.nav__links a[href^="#"]').forEach((a) => {
  const target = document.querySelector<HTMLElement>(a.getAttribute('href')!)
  if (!target) return
  ScrollTrigger.create({
    trigger: target, start: 'top 55%', end: 'bottom 55%',
    onToggle: (self) => a.classList.toggle('is-current', self.isActive),
  })
})

// ── 숫자 세기 ─────────────────────────────────────────────────────────
function countUp(el: HTMLElement) {
  const to = Number(el.dataset.count)
  if (!Number.isFinite(to) || REDUCED) return
  const o = { v: 0 }
  gsap.to(o, { v: to, duration: 1.1, ease: 'power3.out', onUpdate: () => { el.textContent = String(Math.round(o.v)) } })
}

// ── 들어올 때 나타나기 (모든 조건 공통) ───────────────────────────────
if (!REDUCED) {
  ScrollTrigger.batch('[data-reveal]', {
    start: 'top 88%',
    once: true,
    onEnter: (batch) => {
      gsap.to(batch, { opacity: 1, y: 0, duration: .9, ease: 'power3.out', stagger: .09, overwrite: true })
      batch.forEach((el) => (el as HTMLElement).querySelectorAll<HTMLElement>('[data-count]').forEach(countUp))
    },
  })
} else {
  document.querySelectorAll<HTMLElement>('[data-count]').forEach((el) => { el.textContent = el.dataset.count ?? el.textContent })
}

// ── 장면 ─────────────────────────────────────────────────────────────
const mm = gsap.matchMedia()

mm.add(`not all and ${STATIC_QUERY}`, () => {
  // 첫 화면 등장
  gsap.from('.panel--hero .line, .panel--hero .lead, .panel--hero .cta-row', {
    y: 36, opacity: 0, duration: 1, ease: 'power3.out', stagger: .1, delay: .1,
  })
  gsap.from('.scene--hero .device', { y: 70, opacity: 0, rotateY: -14, duration: 1.3, ease: 'power3.out', delay: .35 })

  document.querySelectorAll<HTMLElement>('[data-scene]').forEach((scene) => {
    const panels = Array.from(scene.querySelectorAll<HTMLElement>('.panel'))
    const shots = Array.from(scene.querySelectorAll<HTMLImageElement>('[data-shot]'))
    const dots = Array.from(scene.querySelectorAll<HTMLElement>('.scene__dots li'))
    const device = scene.querySelector<HTMLElement>('[data-device]')
    const frame = scene.querySelector<HTMLElement>('.device__frame')
    const island = scene.querySelector<HTMLElement>('.device__island')
    const base = scene.querySelector<HTMLElement>('.device__base')
    const n = panels.length
    if (!device || !frame || n < 2) return

    const formOf = (i: number): Form => (shots[i]?.dataset.form === 'laptop' ? 'laptop' : 'phone')
    gsap.set(panels, { autoAlpha: 0, y: 24 })
    gsap.set(panels[0], { autoAlpha: 1, y: 0 })
    gsap.set(shots, { opacity: 0 })
    gsap.set(shots[0], { opacity: 1 })
    gsap.set(frame, FORM[formOf(0)])
    gsap.set(island, { opacity: formOf(0) === 'phone' ? 1 : 0 })
    gsap.set(base, { opacity: formOf(0) === 'laptop' ? 1 : 0 })
    dots[0]?.classList.add('is-active')

    const tl = gsap.timeline({
      defaults: { ease: 'power2.inOut' },
      scrollTrigger: {
        trigger: scene, start: 'top top', end: `+=${n * 100}%`,
        pin: true, scrub: .6, anticipatePin: 1,
        onUpdate: (self) => {
          const idx = Math.min(n - 1, Math.floor(self.progress * n))
          dots.forEach((d, k) => d.classList.toggle('is-active', k === idx))
        },
      },
    })
    for (let i = 1; i < n; i++) {
      const at = i - .4                     // 각 단계는 길이 1 — 앞 0.6 은 읽는 시간, 뒤 0.4 는 넘어가는 시간
      tl.to(panels[i - 1], { autoAlpha: 0, y: -24, duration: .18 }, at)
      tl.fromTo(panels[i], { y: 24 }, { autoAlpha: 1, y: 0, duration: .22 }, at + .18)
      // 기기: 살짝 돌며 화면이 바뀌고, 모양이 다르면 그 사이 휴대폰 ↔ 노트북으로 변한다
      tl.to(device, { rotateY: i % 2 ? -9 : 9, rotateX: 3, duration: .2 }, at)
      tl.to(device, { rotateY: 0, rotateX: 0, duration: .2 }, at + .2)
      // 화면은 겹쳐 바뀐다 — 새 화면이 먼저 켜지고 옛 화면이 그 뒤에 꺼져야 빈 화면이 보이지 않는다
      tl.to(shots[i], { opacity: 1, duration: .22 }, at + .06)
      tl.to(shots[i - 1], { opacity: 0, duration: .18 }, at + .14)
      const from = formOf(i - 1), to = formOf(i)
      if (from !== to) {
        tl.to(frame, { ...FORM[to], duration: .34 }, at + .03)
        tl.to(island, { opacity: to === 'phone' ? 1 : 0, duration: .12 }, at + .03)
        tl.to(base, { opacity: to === 'laptop' ? 1 : 0, duration: .2 }, at + .2)
      }
    }
    tl.to({}, { duration: .6 })             // 마지막 장면도 같은 시간만큼 머문다
    // 고정 중 쓰일 캡처는 미리 받아 둔다 — 넘길 때 빈 화면이 보이지 않게
    shots.forEach((img) => { img.loading = 'eager' })
  })

  // 전날 브리핑: 카드 세 장이 차례로 올라와 쌓인다
  const brief = document.querySelector<HTMLElement>('[data-brief]')
  const sheets = Array.from(document.querySelectorAll<HTMLElement>('[data-sheet]'))
  if (brief && sheets.length) {
    gsap.set(sheets.slice(1), { y: '110vh' })
    const tl = gsap.timeline({
      defaults: { ease: 'power2.out' },
      scrollTrigger: { trigger: brief, start: 'top top', end: `+=${sheets.length * 90}%`, pin: true, scrub: .6, anticipatePin: 1 },
    })
    sheets.forEach((s, i) => {
      if (i === 0) return
      tl.to(s, { y: 0, duration: 1 }, i - .6)
      sheets.slice(0, i).forEach((prev, k) =>
        tl.to(prev, { scale: 1 - (i - k) * .035, y: -(i - k) * 14, opacity: 1 - (i - k) * .12, duration: .6 }, i - .5))
    })
    tl.to({}, { duration: .6 })
  }

  const why = document.querySelector<HTMLElement>('[data-why]')
  const track = document.querySelector<HTMLElement>('[data-why-track]')
  // 다른 점: 가로로 흐른다
  if (why && track) {
    const distance = () => Math.max(0, track.scrollWidth - document.documentElement.clientWidth)
    gsap.to(track, {
      x: () => -distance(), ease: 'none',
      scrollTrigger: { trigger: why, start: 'top top', end: () => `+=${distance()}`, pin: true, scrub: .5, anticipatePin: 1, invalidateOnRefresh: true },
    })
  }

  // 트리거를 페이지 위치 순으로 정렬해 다시 잰다 — 브리핑 고정 구간을 장면들보다 나중에 만들어서
  // 뒤 장면들의 시작 위치가 브리핑 고정 길이만큼 어긋났었다 (실측 2430px).
  ScrollTrigger.sort()
  ScrollTrigger.refresh()
})

// 글꼴·이미지가 늦게 오면 높이·위치가 바뀐다 — 다 받은 뒤 다시 잰다
window.addEventListener('load', () => ScrollTrigger.refresh())
Promise.all([
  (document as any).fonts?.ready ?? Promise.resolve(),
  ...Array.from(document.images).filter((i) => !i.complete).map((i) => new Promise<void>((r) => { i.onload = i.onerror = () => r() })),
]).then(() => ScrollTrigger.refresh())
if (location.hostname === 'localhost' || location.hostname === '127.0.0.1') (window as any).__st = ScrollTrigger   // 로컬 점검용
