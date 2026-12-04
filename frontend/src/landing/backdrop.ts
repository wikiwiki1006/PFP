/**
 * 소개 페이지 배경 — 장면마다 그 내용에 맞는 사진이 옅게 깔리고, 스크롤로 장면이 바뀌면 사진도 바뀐다
 * (운영자 요청 2026-12-04: "스크롤에 따라 그 정보와 관련된 배경으로").
 *
 *  장면              사진
 *  포트폴리오(첫 화면)  밤의 지구 — 궤도에서 본 도시 불빛 (NASA)
 *  전날 브리핑        새벽의 도시 스카이라인 (장 열리기 전)
 *  시장 시나리오       궤도에서 본 지구와 구름 (NASA) — 세계 거시 흐름
 *  트레이딩 신호       캔들·이동평균선 화면 클로즈업 (좌우 반전 — 오르는 쪽)
 *  포트폴리오 최적화    점과 선의 네트워크 — 배분·연결의 추상
 *  종목·산업 리포트    차트 모니터 앞에서 분석하는 손 (얼굴 없음)
 *  다른 점           밤의 지구와 대기 테두리
 *  마무리            첫 화면 사진을 다시
 *  흰 장면은 옅게 씻긴 색, 검은 장면(브리핑·다른 점)은 어둡고 차분하게 깐다 (landing.css 의 .bgx--light/--dark).
 *  지구 장면(포트폴리오·다른 점)에는 흐릿한 캔들 띠가 옆으로 흐른다 — 첫 시안의 "지구 + 차트".
 *
 * 사진 출처·라이선스는 assets/CREDITS.md. 1920w(데스크톱)·960w 세로 자르기(휴대폰) WebP 를 Vite 로 들여와
 * 해시 이름(/assets, 1년 캐시)으로 나간다.
 *
 * 구조: 각 장면 안에 .bgx(장면 크기, z-index -1 — 장면은 isolation: isolate)를 넣고, 그 안의 .bgx__stage 가
 * 화면 높이로 붙어(sticky) 따라온다. 장면 바탕색(흰/검정) 위·글 아래에 그리므로 이 스크립트가 실패해도
 * 원래 화면 그대로다. 사진은 장면이 한 화면 앞까지 오면 받아 두고(장면에 .bgx-ready), 화면 가운데를 지나는
 * 장면만 켠다(.bgx-active) —
 * 켜고 끌 때 CSS 로 천천히 겹쳐 바뀐다. 켜진 사진은 아주 느리게 확대·이동(Ken Burns)한다.
 * 비용: 매 장면 JS 그리기는 없다 (움직임은 전부 CSS transform). 꺼진 장면은 애니메이션을 멈춘다.
 * 움직임 줄이기면 겹침 전환·확대·흐름이 없다 (landing.css).
 * 진하기·속도 손잡이는 landing.css 의 :root --bgx-* 변수와 아래 CANDLE 에 있다.
 */
import portfolioW from './assets/portfolio-1920.webp'
import portfolioN from './assets/portfolio-960.webp'
import briefW from './assets/brief-1920.webp'
import briefN from './assets/brief-960.webp'
import scenarioW from './assets/scenario-1920.webp'
import scenarioN from './assets/scenario-960.webp'
import signalsW from './assets/signals-1920.webp'
import signalsN from './assets/signals-960.webp'
import optimizerW from './assets/optimizer-1920.webp'
import optimizerN from './assets/optimizer-960.webp'
import reportW from './assets/report-1920.webp'
import reportN from './assets/report-960.webp'
import whyW from './assets/why-1920.webp'
import whyN from './assets/why-960.webp'

type Tone = 'light' | 'dark'
interface Motif { sel: string; key: string; tone: Tone; wide: string; narrow: string; candles?: boolean }

const MOTIFS: Motif[] = [
  { sel: '#portfolio', key: 'portfolio', tone: 'light', wide: portfolioW, narrow: portfolioN, candles: true },
  { sel: '#brief', key: 'brief', tone: 'dark', wide: briefW, narrow: briefN },
  { sel: '#scenario', key: 'scenario', tone: 'light', wide: scenarioW, narrow: scenarioN },
  { sel: '#signals', key: 'signals', tone: 'light', wide: signalsW, narrow: signalsN },
  { sel: '#optimizer', key: 'optimizer', tone: 'light', wide: optimizerW, narrow: optimizerN },
  { sel: '#report', key: 'report', tone: 'light', wide: reportW, narrow: reportN },
  { sel: '#why', key: 'why', tone: 'dark', wide: whyW, narrow: whyN, candles: true },
  { sel: '.closing', key: 'closing', tone: 'light', wide: portfolioW, narrow: portfolioN },
]

/** 캔들 띠 — 진하기(톤별)와 흐르는 속도(px/초) */
export const CANDLE = {
  alpha: { light: .07, dark: .1 } as Record<Tone, number>,
  driftPxPerSec: 7,
}
const CANDLE_COLORS: Record<Tone, { up: string; down: string; ma1: string; ma2: string }> = {
  light: { up: '#0d9488', down: '#e11d48', ma1: '#c48c14', ma2: '#3b82f6' },
  dark: { up: '#2dd4bf', down: '#fb7185', ma1: '#fbbf24', ma2: '#60a5fa' },
}

function rng(seed: number) {          // mulberry32 — 매번 같은 그림
  return () => {
    seed |= 0; seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/**
 * 초점 나간 캔들·이동평균선 띠를 한 번 그린다. 같은 무늬를 두 번 이어 그려 두고 CSS 로 절반만큼 밀면
 * 끊김 없이 흐른다 (끝과 처음이 이어지는 주기적 가격 흐름).
 */
function paintCandles(c: HTMLCanvasElement, tone: Tone, vw: number, bandH: number) {
  const narrow = vw < 700
  const sp = narrow ? 9 : 13, bw = narrow ? 5 : 8
  const n = Math.max(60, Math.ceil((vw * 1.3) / sp))
  const tileW = n * sp
  const r = rng(tone === 'light' ? 21 : 34)
  const inc: number[] = []
  for (let i = 0; i < n; i++) inc.push((r() - .5) + Math.sin(i / n * Math.PI * 6) * .18)
  const mean = inc.reduce((a, b) => a + b, 0) / n
  const close: number[] = []; let p = 0
  for (let i = 0; i < n; i++) { p += inc[i] - mean; close.push(p) }
  const open = close.map((_, i) => close[(i - 1 + n) % n])
  const hi = close.map((v, i) => Math.max(v, open[i]) + r() * .45)
  const lo = close.map((v, i) => Math.min(v, open[i]) - r() * .45)
  const ma = (len: number) => close.map((_, i) => { let s = 0; for (let j = 0; j < len; j++) s += close[(i - j + n) % n]; return s / len })
  const ma1 = ma(9), ma2 = ma(26)
  const min = Math.min(...lo), max = Math.max(...hi)
  const pad = 26
  const Y = (v: number) => pad + (bandH - 2 * pad) * (1 - (v - min) / (max - min || 1))

  c.width = tileW * 2; c.height = Math.round(bandH)
  c.style.width = `${tileW * 2}px`
  c.style.animationDuration = `${(tileW / CANDLE.driftPxPerSec).toFixed(1)}s`
  const g = c.getContext('2d')
  if (!g) return
  const col = CANDLE_COLORS[tone]
  g.filter = `blur(${narrow ? 1.2 : 1.6}px)`
  g.globalAlpha = CANDLE.alpha[tone]
  for (let k = 0; k < 2; k++) {
    const ox = k * tileW
    for (let i = 0; i < n; i++) {
      const x = ox + i * sp + sp / 2
      g.strokeStyle = g.fillStyle = close[i] >= open[i] ? col.up : col.down
      g.lineWidth = 1
      g.beginPath(); g.moveTo(x, Y(hi[i])); g.lineTo(x, Y(lo[i])); g.stroke()
      const y0 = Y(Math.max(open[i], close[i])), y1 = Y(Math.min(open[i], close[i]))
      g.fillRect(x - bw / 2, y0, bw, Math.max(1.5, y1 - y0))
    }
    const line = (vals: number[], color: string) => {
      g.strokeStyle = color; g.lineWidth = 2; g.lineJoin = 'round'; g.beginPath()
      for (let i = -1; i <= n; i++) {
        const x = ox + i * sp + sp / 2, y = Y(vals[(i + n) % n])
        if (i === -1) g.moveTo(x, y); else g.lineTo(x, y)
      }
      g.stroke()
    }
    line(ma1, col.ma1); line(ma2, col.ma2)
  }
}

interface Host { sec: HTMLElement; m: Motif; armed: boolean; candles?: HTMLCanvasElement }

export function startBackdrop() {
  const wideQ = window.matchMedia('(min-width: 900px)')
  const hosts: Host[] = []

  for (const m of MOTIFS) {
    const sec = document.querySelector<HTMLElement>(m.sel)
    if (!sec) continue
    const host = document.createElement('div')
    host.className = `bgx bgx--${m.tone} bgx--${m.key}`
    host.setAttribute('aria-hidden', 'true')
    const stage = document.createElement('div')
    stage.className = 'bgx__stage'
    const img = document.createElement('div')
    img.className = 'bgx__img'
    stage.appendChild(img)
    let candles: HTMLCanvasElement | undefined
    if (m.candles) {
      candles = document.createElement('canvas')
      candles.className = 'bgx__candles'
      stage.appendChild(candles)
    }
    const veil = document.createElement('div')
    veil.className = 'bgx__veil'
    stage.appendChild(veil)
    host.appendChild(stage)
    sec.prepend(host)
    // 휴대폰 움직임 배치에서는 글이 화면 폭 전체라 글 뒤에 사진을 깔면 대비가 떨어진다 — 대신 위에 붙는
    // 기기 자리(흰 바탕)에 같은 사진을 깐다 (데스크톱의 "기기 쪽에만 사진" 과 같은 뜻). CSS 가 .m-motion 에서만 보인다.
    const dev = sec.querySelector<HTMLElement>('.scene__device')
    if (dev && m.tone === 'light') {
      const panel = document.createElement('div')
      panel.className = 'bgx-dev'
      panel.setAttribute('aria-hidden', 'true')
      dev.prepend(panel)
    }
    hosts.push({ sec, m, armed: false, candles })
  }
  if (!hosts.length) return
  document.documentElement.classList.add('has-bgx')

  // 사진 받기 — 다 받아 풀어 둔 뒤에 켠다 (반쯤 그려진 사진이 보이지 않게)
  const arm = (h: Host) => {
    if (h.armed) return
    h.armed = true
    const src = wideQ.matches ? h.m.wide : h.m.narrow
    const pre = new Image()
    pre.decoding = 'async'
    pre.src = src
    const done = () => {
      h.sec.style.setProperty('--bgx-src', `url("${src}")`)
      h.sec.classList.add('bgx-ready')
    }
    pre.decode().then(done, () => {
      // decode 가 거부돼도 받은 그림은 쓸 수 있다 — 못 받았으면 배경 없이 둔다 (원래 바탕 그대로)
      if (pre.complete && pre.naturalWidth) done()
      else console.warn('배경 사진을 받지 못해 건너뜀', src)
    })
    if (h.candles) {
      const vw = document.documentElement.clientWidth
      paintCandles(h.candles, h.m.tone, vw, Math.round(window.innerHeight * (vw < 700 ? .3 : .36)))
    }
  }

  // 첫 화면 사진은 지금(첫 그림 뒤 — landing.ts 가 load 뒤 유휴 시간에 부른다) 받는다. 나머지는 한 화면 앞에서.
  arm(hosts[0])
  const byTarget = (t: Element) => hosts.find((x) => x.sec === t)
  const near = new IntersectionObserver((entries) => {
    for (const e of entries) if (e.isIntersecting) { const h = byTarget(e.target); if (h) arm(h) }
  }, { rootMargin: '100% 0px 100% 0px' })
  // 화면 가운데 띠를 지나는 장면만 켠다 — 경계에서는 두 장면이 잠깐 같이 켜져 겹쳐 바뀐다
  const center = new IntersectionObserver((entries) => {
    for (const e of entries) { const h = byTarget(e.target); if (h) h.sec.classList.toggle('bgx-active', e.isIntersecting) }
  }, { rootMargin: '-45% 0px -45% 0px' })
  for (const h of hosts) { near.observe(h.sec); center.observe(h.sec) }
}
