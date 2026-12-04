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
 *  휴대폰(가로 900px 미만·세로 620px 이상, 움직임 줄이기 꺼짐 — MOTION_QUERY, html.m-motion)
 *   · 장면마다 기기가 위쪽에 붙고(sticky) 글이 그 아래로 지나가면 다음 캡처로 넘어간다.
 *     휴대폰 ↔ 노트북 모양도 같이 바뀐다 (CSS 변수 --m 하나로)
 *   · 글은 조각마다 차례로 떠오르고, 브리핑 카드는 위에 붙어 쌓이고, '다른 점'은 가로로 흐른다
 *   · 고정(pin) 대신 sticky 라 모바일 Safari 주소창 높이가 바뀌어도 자리가 튀지 않는다
 *  그 밖(낮은 화면·움직임 줄이기)
 *   · 고정 없이 세로로 읽는다. 들어올 때 나타나는 효과만 남긴다 (움직임 줄이기면 그것도 없다).
 *  정적 배치 조건은 landing.css 의 @media 이고 DESKTOP_QUERY 는 그 정확한 반대다. MOTION_QUERY 는
 *  landing.html 머리의 인라인 스크립트와도 같아야 한다 — 첫 그림부터 같은 배치로 그리려고.
 */
import gsap from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'

gsap.registerPlugin(ScrollTrigger)

// 정적 배치(landing.css 의 @media (max-width: 899px), (max-height: 619px), (prefers-reduced-motion: reduce))의
// 정확한 반대. `not all and <그 목록>` 으로 쓰면 안 된다 — 쉼표 목록에서 not 은
// 첫 조건에만 붙어서, 움직임 줄이기·낮은 화면에서도 고정 장면이 켜져 정적 배치 위에 빈 화면이 생겼다.
const DESKTOP_QUERY = '(min-width: 900px) and (min-height: 620px) and (prefers-reduced-motion: no-preference)'
const MOTION_QUERY = '(max-width: 899px) and (min-height: 620px) and (prefers-reduced-motion: no-preference)'
const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)').matches
const root = document.documentElement
root.classList.add('js')
root.classList.toggle('m-motion', window.matchMedia(MOTION_QUERY).matches)
// 주소창이 접히고 펴질 때마다 다시 재면 스크롤 중에 자리가 튄다 — 세로 크기만 바뀐 건 무시한다
ScrollTrigger.config({ ignoreMobileResize: true })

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

// ── '무엇을 할 수 있나요' — 첫 기능 화면으로 ─────────────────────────────
// 고정 장면 안의 글은 제자리에 있지 않아 #p1 으로 건너뛰면 엉뚱한 곳에 선다. 배치마다 목적지를 계산한다.
let jumpTarget: (() => number) | null = null
document.querySelector<HTMLAnchorElement>('[data-jump]')?.addEventListener('click', (e) => {
  if (!jumpTarget) return                // 정적 배치: 그냥 #p1 으로
  e.preventDefault()
  window.scrollTo({ top: Math.max(0, Math.round(jumpTarget())), behavior: REDUCED ? 'auto' : 'smooth' })
})

// ── 들어올 때 나타나기 (모든 조건 공통) ───────────────────────────────
if (!REDUCED) {
  ScrollTrigger.batch('[data-reveal]', {
    start: 'top 88%',
    once: true,
    onEnter: (batch) => { gsap.to(batch, { opacity: 1, y: 0, duration: .9, ease: 'power3.out', stagger: .09, overwrite: true }) },
  })
}

// ── 장면 ─────────────────────────────────────────────────────────────
const mm = gsap.matchMedia()

mm.add(DESKTOP_QUERY, () => {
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
    if (scene.classList.contains('scene--hero')) {
      // 두 번째 글이 다 넘어온 지점 (타임라인 시각 1)
      jumpTarget = () => { const st = tl.scrollTrigger!; return st.start + (st.end - st.start) / tl.duration() }
    }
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
  return () => { jumpTarget = null }
})

// ── 휴대폰: 기기가 위에 붙고 글이 그 아래로 지나간다 ─────────────────────
mm.add(MOTION_QUERY, () => {
  root.classList.add('m-motion')
  const cleanups: Array<() => void> = []
  const px = (el: Element, prop: string) => parseFloat(getComputedStyle(el).getPropertyValue(prop)) || 0

  // 첫 화면 등장
  gsap.from('.panel--hero .kicker, .panel--hero .line, .panel--hero .lead, .panel--hero .cta-row', {
    y: 28, opacity: 0, duration: .9, ease: 'power3.out', stagger: .08, delay: .05,
  })

  document.querySelectorAll<HTMLElement>('[data-scene]').forEach((scene) => {
    const panels = Array.from(scene.querySelectorAll<HTMLElement>('.panel'))
    const shots = Array.from(scene.querySelectorAll<HTMLImageElement>('[data-shot]'))
    const stage = scene.querySelector<HTMLElement>('.scene__device')
    const device = scene.querySelector<HTMLElement>('[data-device]')
    const frame = scene.querySelector<HTMLElement>('.device__frame')
    const island = scene.querySelector<HTMLElement>('.device__island')
    const base = scene.querySelector<HTMLElement>('.device__base')
    const dotsList = scene.querySelector<HTMLElement>('.scene__dots')
    const dots = Array.from(scene.querySelectorAll<HTMLElement>('.scene__dots li'))
    const n = panels.length
    if (!stage || !device || !frame || n < 2) return

    // 진행 점은 기기 아래에 둔다 (데스크톱에서는 장면 오른쪽)
    if (dotsList) { stage.appendChild(dotsList); cleanups.push(() => { scene.appendChild(dotsList) }) }

    const formOf = (i: number): Form => (shots[i]?.dataset.form === 'laptop' ? 'laptop' : 'phone')
    const m = (f: Form) => (f === 'laptop' ? 1 : 0)
    gsap.set(shots, { opacity: 0 })
    gsap.set(shots[0], { opacity: 1 })
    gsap.set(frame, { '--m': m(formOf(0)) })
    gsap.set(island, { opacity: 1 - m(formOf(0)) })
    gsap.set(base, { opacity: m(formOf(0)) })
    shots.forEach((img) => { img.loading = 'eager' })

    const headOf = (i: number) => (panels[i].firstElementChild as HTMLElement | null) ?? panels[i]
    // 기기가 붙었을 때 그 아래 끝(화면 위에서 px). sticky 요소는 붙어 있을 때 재면 자리가 틀리므로
    // 트리거는 언제나 글(패널) 쪽에 걸고, 기기는 CSS 값(top·높이)만 읽는다.
    const stageBottom = () => px(stage, 'top') + stage.offsetHeight

    if (scene.classList.contains('scene--hero')) {
      // 첫 화면의 휴대폰은 크게 시작해 기기가 위에 붙을 때 제 크기가 된다
      gsap.set(device, { transformOrigin: '50% 0%' })
      gsap.from(device, { y: 50, opacity: 0, duration: 1.1, ease: 'power3.out', delay: .3 })
      const grow = gsap.timeline({
        defaults: { ease: 'none' },
        scrollTrigger: {
          trigger: panels[0], start: 'top top', scrub: .3, invalidateOnRefresh: true,
          end: () => `bottom ${px(stage, 'top') - px(stage, 'margin-top')}px`,
        },
      })
      grow.fromTo(device, { scale: 1.34 }, { scale: 1, duration: 1 }, 0)
      // 진행 점은 커진 휴대폰에 가리므로 제 크기가 될 즈음 나타난다
      if (dotsList) grow.fromTo(dotsList, { opacity: 0 }, { opacity: 1, duration: .25 }, .75)
      // 두 번째 글의 첫 줄이 기기 바로 아래에 선 자리 — 화면 전환이 끝난 지점
      jumpTarget = () => headOf(1).getBoundingClientRect().top + window.scrollY - stageBottom() - 50
      cleanups.push(() => { jumpTarget = null })
    }

    // 글이 기기 밑으로 들어오면 다음 캡처로 넘어간다 — 패널 위 여백이 아니라 첫 글줄(kicker)이 기준
    for (let i = 1; i < n; i++) {
      const tl = gsap.timeline({
        defaults: { ease: 'power2.inOut', immediateRender: false },
        scrollTrigger: {
          trigger: headOf(i), scrub: .5, invalidateOnRefresh: true,
          start: () => `top ${stageBottom() + 180}px`,
          end: () => `top ${stageBottom() + 16}px`,
        },
      })
      tl.fromTo(shots[i], { opacity: 0, yPercent: 9 }, { opacity: 1, yPercent: 0, duration: .55, ease: 'power3.out' }, .1)
      tl.fromTo(shots[i - 1], { opacity: 1 }, { opacity: 0, duration: .3 }, .38)
      tl.fromTo(device, { rotateY: 0, rotateX: 0 }, { rotateY: i % 2 ? -14 : 14, rotateX: 4, duration: .4 }, 0)
      tl.to(device, { rotateY: 0, rotateX: 0, duration: .45 }, .45)
      const from = formOf(i - 1), to = formOf(i)
      if (from !== to) {
        tl.fromTo(frame, { '--m': m(from) }, { '--m': m(to), duration: .6 }, .05)
        tl.fromTo(island, { opacity: 1 - m(from) }, { opacity: 1 - m(to), duration: .2 }, .05)
        tl.fromTo(base, { opacity: m(from) }, { opacity: m(to), duration: .3 }, .35)
      }
    }
    if (dots.length) {
      // 지금 보이는 캡처 = 기기 밑을 지난 글의 수
      const mark = () => {
        const line = stageBottom() + 120
        let idx = 0
        for (let i = 1; i < n; i++) if (headOf(i).getBoundingClientRect().top < line) idx = i
        dots.forEach((d, k) => d.classList.toggle('is-active', k === idx))
      }
      ScrollTrigger.create({ trigger: scene, start: 'top bottom', end: 'bottom top', onUpdate: mark, onRefresh: mark })
      cleanups.push(() => dots.forEach((d) => d.classList.remove('is-active')))
    }

    // 글 조각이 차례로 떠오른다 — 제목·설명은 아래에서, 항목은 옆에서, 칩은 톡
    panels.forEach((panel) => {
      if (panel.classList.contains('panel--hero')) return
      const q = (sel: string) => Array.from(panel.querySelectorAll<HTMLElement>(sel))
      const tl = gsap.timeline({ scrollTrigger: { trigger: panel, start: 'top 82%', once: true } })
      tl.from(q(':scope > .kicker, :scope > h2, :scope > .desc'), { y: 26, opacity: 0, duration: .7, ease: 'power3.out', stagger: .08 })
      const points = q('.points li')
      if (points.length) tl.from(points, { x: -30, opacity: 0, duration: .6, ease: 'power3.out', stagger: .1 }, '-=.4')
      const chips = q('.agents li, .toc li')
      if (chips.length) tl.from(chips, { y: 12, scale: .86, opacity: 0, duration: .45, ease: 'back.out(2.2)', stagger: .045 }, '-=.4')
      const rows = q('.methods > div')
      if (rows.length) tl.from(rows, { x: 34, opacity: 0, duration: .6, ease: 'power3.out', stagger: .09 }, '-=.4')
    })
  })

  // 전날 브리핑: 위에 붙은 카드를 다음 카드가 덮고, 덮인 카드는 작아지며 물러난다
  const stack = document.querySelector<HTMLElement>('.brief__stack')
  const sheets = Array.from(document.querySelectorAll<HTMLElement>('[data-sheet]'))
  if (stack && sheets.length > 1) {
    // 카드는 sticky 라 직접 재면 붙은 자리가 나온다 — 묶음(stack) 안 원래 자리를 높이로 더해 쓴다
    const offset = (i: number) => sheets.slice(0, i).reduce((a, s, k) => a + s.offsetHeight + px(sheets[k + 1], 'margin-top'), 0)
    sheets.forEach((s, i) => {
      if (i === 0) return
      const tl = gsap.timeline({
        defaults: { ease: 'none' },
        scrollTrigger: {
          trigger: stack, scrub: .4, invalidateOnRefresh: true,
          start: () => `top+=${offset(i)} bottom`,
          end: () => `top+=${offset(i)} ${px(s, 'top')}px`,
        },
      })
      tl.fromTo(s, { rotate: i % 2 ? 3 : -3, y: 30 }, { rotate: 0, y: 0, duration: 1, ease: 'power2.out' }, 0)
      sheets.slice(0, i).forEach((prev, k) => {
        const d0 = i - 1 - k, d1 = i - k
        tl.fromTo(prev, { scale: 1 - d0 * .05, opacity: 1 - d0 * .22 },
          { scale: 1 - d1 * .05, opacity: 1 - d1 * .22, duration: .6, immediateRender: false }, .4)
      })
    })
  }

  // 다른 점: 세로 스크롤만큼 카드가 가로로 흐른다
  const why = document.querySelector<HTMLElement>('[data-why]')
  const track = document.querySelector<HTMLElement>('[data-why-track]')
  const bar = document.querySelector<HTMLElement>('[data-why-bar]')
  if (why && track) {
    const distance = () => Math.max(0, track.scrollWidth - document.documentElement.clientWidth)
    const setDist = () => why.style.setProperty('--why-dist', `${distance()}px`)
    setDist()
    ScrollTrigger.addEventListener('refreshInit', setDist)
    cleanups.push(() => { ScrollTrigger.removeEventListener('refreshInit', setDist); why.style.removeProperty('--why-dist') })
    const flow = gsap.to(track, {
      x: () => -distance(), ease: 'none',
      scrollTrigger: {
        trigger: why, start: 'top top', end: 'bottom bottom', scrub: .4, invalidateOnRefresh: true,
        onUpdate: (self) => { if (bar) bar.style.transform = `scaleX(${self.progress.toFixed(4)})` },
      },
    })
    cleanups.push(() => { if (bar) bar.style.transform = '' })
    // 가운데로 들어오는 카드가 또렷해진다
    track.querySelectorAll<HTMLElement>('.why__card').forEach((card, i) => {
      if (i === 0) return
      gsap.fromTo(card, { opacity: .4, scale: .93 }, {
        opacity: 1, scale: 1, ease: 'none',
        scrollTrigger: { trigger: card, containerAnimation: flow, start: 'left 96%', end: 'left 40%', scrub: true },
      })
    })
  }

  ScrollTrigger.sort()
  ScrollTrigger.refresh()
  return () => {
    cleanups.forEach((f) => f())
    root.classList.remove('m-motion')
  }
})

// 글꼴·이미지가 늦게 오면 높이·위치가 바뀐다 — 다 받은 뒤 다시 잰다
window.addEventListener('load', () => ScrollTrigger.refresh())
Promise.all([
  (document as any).fonts?.ready ?? Promise.resolve(),
  ...Array.from(document.images).filter((i) => !i.complete).map((i) => new Promise<void>((r) => { i.onload = i.onerror = () => r() })),
]).then(() => ScrollTrigger.refresh())
// 배경(밤의 지구·흐릿한 캔들) — 첫 그림이 끝난 뒤 따로 받아 그린다 (LCP 에 끼지 않게)
const startFx = () => { import('./backdrop').then((m) => m.startBackdrop()).catch((e) => console.warn('배경 효과를 건너뜀', e)) }
const idle = (cb: () => void) => ('requestIdleCallback' in window ? (window as any).requestIdleCallback(cb, { timeout: 1500 }) : setTimeout(cb, 300))
if (document.readyState === 'complete') idle(startFx); else window.addEventListener('load', () => idle(startFx), { once: true })
if (location.hostname === 'localhost' || location.hostname === '127.0.0.1') (window as any).__st = ScrollTrigger   // 로컬 점검용
