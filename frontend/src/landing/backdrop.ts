/**
 * 소개 페이지 배경 — 밤의 지구 수평선과 흐릿한 캔들 차트 (운영자 요청 2026-12-04).
 *
 * 그림은 전부 여기서 코드로 그린다 (사진·외부 이미지 없음, 의존성 없음).
 *  · 아래쪽: 천천히 도는 점 지구의 윗부분(수평선)과 대기 빛, 금융 도시의 금빛 불빛이 깜빡이고
 *    도시 사이를 가는 호가 잇는다. 호 위로 빛 하나가 이따금 지나간다.
 *  · 위쪽: 초점이 나간 캔들·이동평균선 띠가 아주 옅게 옆으로 흐른다.
 *
 * 캔버스는 두 종류다.
 *  · 흰 장면용 1장 — 화면에 고정(position: fixed, z-index -1). 흰 장면(.scene)의 바탕을 투명하게 바꿔 비쳐 보이게 한다.
 *  · 검은 장면(.brief, .why)마다 1장 — 장면 안에서 화면 높이로 붙어(sticky) 따라온다. 검은 바탕은 그대로 두고
 *    그 위·글 아래에 그린다. 그래서 이 스크립트가 실패해도 흰 글씨가 흰 바탕에 놓이는 일은 없다.
 *
 * 비용: 기기 픽셀 비율은 1.5 로 자르고, 초당 30장만 그리고, 탭이 숨었거나 그 캔버스가 화면 밖이면 멈춘다.
 * 정적 층(하늘·지구 몸체·대기)과 캔들 띠(흐림 포함)는 크기가 바뀔 때만 한 번 그려 두고 매 장면에는 옮겨 찍기만 한다.
 * 움직임 줄이기 설정이면 한 장만 그린다. 첫 그림(LCP)이 끝난 뒤에 시작한다 (landing.ts 가 load 뒤에 부른다).
 *
 * 조절 손잡이는 아래 TUNE 에 모았다 — 진하기(opacity), 속도.
 */

type Theme = 'light' | 'dark'

export const TUNE = {
  fps: 30,
  maxDpr: 1.5,
  /** 지구 자전 속도 (도/초) */
  spinDegPerSec: 0.9,
  /** 캔들 띠가 흐르는 속도 (px/초) */
  candleDriftPx: 7,
  /** 테마별 전체 진하기 배율 — 1 이 기본. 더 옅게 하려면 0.7 처럼 낮춘다 */
  strength: { light: 1, dark: 1 } as Record<Theme, number>,
}

// ── 팔레트 ────────────────────────────────────────────────────────────
interface Palette {
  skyTop: string; skyHorizon: string
  bodyInner: string; bodyLimb: string
  atmo: [number, number, number]; atmoA: number
  dot: [number, number, number]; dotA: number
  gold: [number, number, number]; lightA: number; glowA: number
  arcA: number; pulseA: number
  up: string; down: string; ma1: string; ma2: string; candleA: number
  cloud: string
}
const PALETTE: Record<Theme, Palette> = {
  // 흰 바탕: 옅은 청회색 + 짙은 금색 (금색은 흰 바탕에서 보이도록 어둡게)
  light: {
    skyTop: 'rgba(241,245,251,0)', skyHorizon: 'rgba(226,236,248,.4)',
    bodyInner: 'rgba(244,247,251,.85)', bodyLimb: 'rgba(233,240,249,.9)',
    atmo: [125, 170, 232], atmoA: .32,
    dot: [100, 116, 139], dotA: .2,
    gold: [196, 140, 20], lightA: .65, glowA: .22,
    arcA: .2, pulseA: .6,
    up: '#0d9488', down: '#e11d48', ma1: '#c48c14', ma2: '#3b82f6', candleA: .075,
    cloud: 'rgba(255,255,255,.55)',
  },
  // 검은 바탕: 짙은 남색 + 금빛 불빛
  dark: {
    skyTop: 'rgba(10,18,40,0)', skyHorizon: 'rgba(18,36,80,.42)',
    bodyInner: 'rgba(6,12,28,.92)', bodyLimb: 'rgba(12,26,58,.9)',
    atmo: [70, 140, 255], atmoA: .42,
    dot: [148, 170, 210], dotA: .17,
    gold: [252, 196, 72], lightA: .95, glowA: .35,
    arcA: .3, pulseA: .95,
    up: '#2dd4bf', down: '#fb7185', ma1: '#fbbf24', ma2: '#60a5fa', candleA: .09,
    cloud: 'rgba(148,170,210,.05)',
  },
}

// ── 도시 (위도, 경도) — 큰 금융 도시 ────────────────────────────────────
const CITIES: Array<[number, number]> = [
  [40.71, -74.0], [51.5, -0.12], [50.11, 8.68], [48.86, 2.35], [47.37, 8.54], [37.57, 126.98],
  [35.68, 139.69], [22.32, 114.17], [31.23, 121.47], [1.35, 103.82], [19.08, 72.88], [25.2, 55.27],
  [37.77, -122.42], [41.88, -87.63], [43.65, -79.38], [34.05, -118.24], [35.18, 129.08], [25.03, 121.56],
  [39.9, 116.4], [55.75, 37.62], [41.0, 28.97], [19.43, -99.13], [49.28, -123.12], [59.33, 18.07],
  [40.42, -3.7], [28.61, 77.2], [13.75, 100.5], [52.37, 4.9], [45.46, 9.19], [29.76, -95.37],
  [33.75, -84.39], [47.61, -122.33], [-33.87, 151.21], [-23.55, -46.63], [-6.2, 106.85], [24.71, 46.68],
]
// 서로 잇는 쌍 (CITIES 의 번호)
const ROUTES: Array<[number, number]> = [
  [0, 1], [1, 2], [0, 5], [12, 6], [5, 6], [8, 5], [7, 9], [9, 10], [10, 11], [11, 1], [13, 1],
  [14, 3], [15, 6], [2, 19], [18, 19], [5, 17], [0, 12], [3, 20], [16, 6], [7, 6], [26, 9], [27, 0], [29, 21],
]

// ── 작은 도구 ─────────────────────────────────────────────────────────
function rng(seed: number) {          // mulberry32 — 매번 같은 그림
  return () => {
    seed |= 0; seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
const D2R = Math.PI / 180
const rgba = (c: [number, number, number], a: number) => `rgba(${c[0]},${c[1]},${c[2]},${Math.max(0, Math.min(1, a)).toFixed(3)})`
const unit = (lat: number, lon: number): [number, number, number] =>
  [Math.cos(lat * D2R) * Math.sin(lon * D2R), Math.sin(lat * D2R), Math.cos(lat * D2R) * Math.cos(lon * D2R)]
function makeCanvas(w: number, h: number) {
  const c = document.createElement('canvas'); c.width = Math.max(1, w); c.height = Math.max(1, h); return c
}

// 지구를 보는 각도 — 북극이 화면 위쪽에서 뒤로 누운다 (북위 20~60° 금융 도시가 수평선 바로 아래 띠에 들어온다)
const TILT = -30 * D2R
const COS_T = Math.cos(TILT), SIN_T = Math.sin(TILT)

interface Light { v: [number, number, number]; size: number; base: number; phase: number; speed: number }
interface Arc { pts: Float32Array; n: number; period: number; phase: number }

class Backdrop {
  readonly ctx: CanvasRenderingContext2D
  readonly pal: Palette
  readonly k: number
  w = 0; h = 0; dpr = 1
  R = 0; cx = 0; cy = 0
  visible = true
  private bg: HTMLCanvasElement | null = null
  private candles: HTMLCanvasElement | null = null
  private sprite: HTMLCanvasElement
  private dots = new Float32Array(0)      // [cosφ, sinφ, λ] × n
  private lights: Light[] = []
  private arcs: Arc[] = []
  private ready = false

  constructor(readonly canvas: HTMLCanvasElement, readonly theme: Theme) {
    this.ctx = canvas.getContext('2d', { alpha: true })!
    this.pal = PALETTE[theme]
    this.k = TUNE.strength[theme]
    this.sprite = this.makeSprite()
    const r = rng(theme === 'light' ? 7 : 11)
    // 도시 불빛 + 그 둘레의 작은 불빛들 (사진의 흩어진 도시 불빛)
    CITIES.forEach(([la, lo], i) => {
      this.lights.push({ v: unit(la, lo), size: i < 12 ? 1 : .8, base: i < 12 ? 1 : .8, phase: r() * 6.28, speed: .6 + r() * .9 })
      const m = 4 + Math.floor(r() * 5)
      for (let j = 0; j < m; j++) {
        const a = r() * 6.28, d = .8 + r() * 3.4
        this.lights.push({ v: unit(la + Math.sin(a) * d, lo + Math.cos(a) * d / Math.max(.3, Math.cos(la * D2R))),
          size: .38 + r() * .22, base: .35 + r() * .4, phase: r() * 6.28, speed: .8 + r() * 1.6 })
      }
    })
    // 도시 밖에도 드문드문 — 북반구 띠에 흩어진 작은 불빛
    for (let i = 0; i < 70; i++) {
      this.lights.push({ v: unit(14 + r() * 48, r() * 360 - 180), size: .3 + r() * .18, base: .25 + r() * .35, phase: r() * 6.28, speed: .7 + r() * 1.5 })
    }
    this.arcs = ROUTES.map(([a, b]) => this.makeArc(unit(...CITIES[a]), unit(...CITIES[b]), r))
  }

  private makeSprite() {
    const s = makeCanvas(64, 64), g = s.getContext('2d')!
    const c = this.pal.gold
    const grad = g.createRadialGradient(32, 32, 0, 32, 32, 32)
    grad.addColorStop(0, rgba(this.theme === 'dark' ? [255, 244, 214] : c, 1))
    grad.addColorStop(.09, rgba(c, 1))
    grad.addColorStop(.22, rgba(c, this.pal.glowA * 1.6))
    grad.addColorStop(.5, rgba(c, this.pal.glowA * .45))
    grad.addColorStop(1, rgba(c, 0))
    g.fillStyle = grad; g.fillRect(0, 0, 64, 64)
    return s
  }

  // 두 도시 사이의 대원 호 — 가운데가 지표에서 떠오른다
  private makeArc(a: number[], b: number[], r: () => number): Arc {
    const dot = Math.max(-1, Math.min(1, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]))
    const om = Math.acos(dot), so = Math.sin(om) || 1
    const n = Math.max(12, Math.round(om * 40))
    const lift = .008 + .04 * om / Math.PI
    const pts = new Float32Array(n * 3)
    for (let i = 0; i < n; i++) {
      const s = i / (n - 1)
      const f1 = Math.sin((1 - s) * om) / so, f2 = Math.sin(s * om) / so
      const h = 1 + lift * Math.sin(Math.PI * s)
      pts[i * 3] = (a[0] * f1 + b[0] * f2) * h
      pts[i * 3 + 1] = (a[1] * f1 + b[1] * f2) * h
      pts[i * 3 + 2] = (a[2] * f1 + b[2] * f2) * h
    }
    return { pts, n, period: 7 + r() * 9, phase: r() * 16 }
  }

  resize(w: number, h: number) {
    const dpr = Math.min(window.devicePixelRatio || 1, TUNE.maxDpr)
    if (w === this.w && h === this.h && dpr === this.dpr && this.ready) return false
    this.w = w; this.h = h; this.dpr = dpr
    this.canvas.width = Math.round(w * dpr); this.canvas.height = Math.round(h * dpr)
    const narrow = w < 700
    // 지구: 화면 폭에 맞춘 반지름, 수평선(원의 꼭대기)은 화면 아래쪽
    this.R = narrow ? Math.max(w * 1.05, 360) : Math.max(w * .92, 900)
    const top = h * (narrow ? .78 : .68)
    this.cx = w * .5; this.cy = top + this.R
    // 점 지구 — 화면 간격 약 24~26px 이 되게 각도 간격을 고른다. 보일 수 있는 위도 띠만 만든다.
    const step = (narrow ? 20 : 25) / this.R
    const pts: number[] = []
    for (let la = 4 * D2R; la < Math.PI / 2 - step / 2; la += step) {
      const c = Math.cos(la), s = Math.sin(la)
      const m = Math.max(1, Math.floor((2 * Math.PI * c) / step))
      const off = (Math.round(la / step) % 2) * .5
      for (let j = 0; j < m; j++) pts.push(c, s, ((j + off) / m) * 2 * Math.PI)
    }
    this.dots = new Float32Array(pts)
    this.bg = this.paintStatic()
    this.candles = this.paintCandles()
    this.ready = true
    return true
  }

  // 하늘빛 · 지구 몸체 · 대기 — 크기가 바뀔 때만 그린다
  private paintStatic() {
    const { w, h, dpr, R, cx, cy, pal, k } = this
    const c = makeCanvas(this.canvas.width, this.canvas.height), g = c.getContext('2d')!
    g.scale(dpr, dpr)
    g.globalAlpha = k
    const top = cy - R
    const sky = g.createLinearGradient(0, top - h * .55, 0, top + 4)
    sky.addColorStop(0, pal.skyTop); sky.addColorStop(1, pal.skyHorizon)
    g.fillStyle = sky; g.fillRect(0, 0, w, h)       // 수평선 아래로는 같은 빛이 이어진다 (그라디언트 끝 값)
    // 몸체
    const body = g.createRadialGradient(cx, cy, R * .6, cx, cy, R)
    body.addColorStop(0, pal.bodyInner); body.addColorStop(1, pal.bodyLimb)
    g.fillStyle = body; g.beginPath(); g.arc(cx, cy, R, 0, Math.PI * 2); g.fill()
    // 대기 — 가장자리 바깥으로 번지는 빛, 안쪽으로 얇은 띠
    const span = Math.max(26, R * .035)
    const atmo = g.createRadialGradient(cx, cy, R - span * .35, cx, cy, R + span)
    atmo.addColorStop(0, rgba(pal.atmo, 0))
    atmo.addColorStop(.22, rgba(pal.atmo, pal.atmoA))
    atmo.addColorStop(.32, rgba(pal.atmo, pal.atmoA * .55))
    atmo.addColorStop(1, rgba(pal.atmo, 0))
    g.fillStyle = atmo; g.beginPath(); g.arc(cx, cy, R + span, 0, Math.PI * 2); g.fill()
    // 엷은 구름 — 수평선을 따라 길게
    const r = rng(3)
    g.fillStyle = pal.cloud
    for (let i = 0; i < 9; i++) {
      const ang = -Math.PI / 2 + (r() - .5) * 1.1
      const rr = R * (.94 - r() * .1)
      const x = cx + Math.cos(ang) * rr, y = cy + Math.sin(ang) * rr
      g.save(); g.translate(x, y); g.rotate(ang + Math.PI / 2); g.scale(1, .12)
      g.filter = 'blur(6px)'
      g.beginPath(); g.arc(0, 0, 60 + r() * 140, 0, Math.PI * 2); g.fill(); g.restore()
    }
    g.filter = 'none'
    return c
  }

  // 초점 나간 캔들 띠 — 끝과 처음이 이어지는 가격 흐름을 한 장 그려 두고 옆으로 민다
  private paintCandles() {
    const { w, h, dpr, pal, k } = this
    const narrow = w < 700
    const sp = narrow ? 9 : 13, bw = narrow ? 5 : 8
    const n = Math.max(60, Math.ceil((w * 1.6) / sp))
    const tileW = n * sp
    const r = rng(this.theme === 'light' ? 21 : 34)
    // 주기적 랜덤워크 (합이 0 이 되게 평균을 뺀다) — 끝에서 처음으로 끊김 없이 이어진다
    const inc: number[] = []
    for (let i = 0; i < n; i++) inc.push((r() - .5) + Math.sin(i / n * Math.PI * 6) * .18)
    const mean = inc.reduce((a, b) => a + b, 0) / n
    const close: number[] = []; let p = 0
    for (let i = 0; i < n; i++) { p += inc[i] - mean; close.push(p) }
    const open = close.map((_, i) => close[(i - 1 + n) % n])
    const hi = close.map((c, i) => Math.max(c, open[i]) + r() * .45)
    const lo = close.map((c, i) => Math.min(c, open[i]) - r() * .45)
    const ma = (len: number) => close.map((_, i) => { let s = 0; for (let j = 0; j < len; j++) s += close[(i - j + n) % n]; return s / len })
    const ma1 = ma(9), ma2 = ma(26)
    const min = Math.min(...lo), max = Math.max(...hi)
    const bandTop = h * (narrow ? .3 : .2), bandH = h * (narrow ? .3 : .36)
    const Y = (v: number) => bandTop + bandH * (1 - (v - min) / (max - min || 1))

    const c = makeCanvas(Math.round(tileW * dpr), this.canvas.height), g = c.getContext('2d')!
    g.scale(dpr, dpr)
    g.filter = `blur(${narrow ? 1.2 : 1.6}px)`
    g.globalAlpha = pal.candleA * k
    for (let i = 0; i < n; i++) {
      const x = i * sp + sp / 2
      const up = close[i] >= open[i]
      g.strokeStyle = g.fillStyle = up ? pal.up : pal.down
      g.lineWidth = 1
      g.beginPath(); g.moveTo(x, Y(hi[i])); g.lineTo(x, Y(lo[i])); g.stroke()
      const y0 = Y(Math.max(open[i], close[i])), y1 = Y(Math.min(open[i], close[i]))
      g.fillRect(x - bw / 2, y0, bw, Math.max(1.5, y1 - y0))
    }
    const line = (vals: number[], col: string, lw: number) => {
      g.strokeStyle = col; g.lineWidth = lw; g.lineJoin = 'round'; g.beginPath()
      for (let i = -1; i <= n; i++) {
        const v = vals[(i + n) % n], x = i * sp + sp / 2
        if (i === -1) g.moveTo(x, Y(v)); else g.lineTo(x, Y(v))
      }
      g.stroke()
    }
    line(ma1, pal.ma1, 2); line(ma2, pal.ma2, 2)
    g.filter = 'none'
    // 위·아래 가장자리를 부드럽게 지운다
    g.globalAlpha = 1
    g.globalCompositeOperation = 'destination-in'
    const m = g.createLinearGradient(0, bandTop - 30, 0, bandTop + bandH + 30)
    m.addColorStop(0, 'rgba(0,0,0,0)'); m.addColorStop(.3, 'rgba(0,0,0,1)')
    m.addColorStop(.7, 'rgba(0,0,0,1)'); m.addColorStop(1, 'rgba(0,0,0,0)')
    g.fillStyle = m; g.fillRect(0, 0, tileW, h)
    return c
  }

  draw(t: number) {
    if (!this.ready || !this.bg || !this.candles) return
    const { ctx, w, h, dpr, R, cx, cy, pal, k } = this
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.clearRect(0, 0, this.canvas.width, this.canvas.height)
    // 캔들 띠 (가로로 흐른다) — 장치 픽셀 단위로 찍는다
    const tw = this.candles.width
    let x0 = -((t * TUNE.candleDriftPx * dpr) % tw)
    ctx.globalAlpha = 1
    for (; x0 < this.canvas.width; x0 += tw) ctx.drawImage(this.candles, Math.round(x0), 0)
    ctx.drawImage(this.bg, 0, 0)
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)

    const rot = -142 * D2R + t * TUNE.spinDegPerSec * D2R    // 처음엔 한반도가 정면에서 조금 왼쪽
    const cr = Math.cos(rot), sr = Math.sin(rot)
    // 점 지구 — 깊이별 4단계로 묶어 한 번씩 칠한다
    const d = this.dots
    const buckets: Path2D[] = [new Path2D(), new Path2D(), new Path2D(), new Path2D()]
    const ds = w < 700 ? 1.1 : 1.3
    for (let i = 0; i < d.length; i += 3) {
      const c = d[i], s = d[i + 1], l = d[i + 2]
      const sl = Math.sin(l) * cr + Math.cos(l) * sr        // sin(λ+rot)
      const cl = Math.cos(l) * cr - Math.sin(l) * sr        // cos(λ+rot)
      const z0 = c * cl
      const y = s * COS_T - z0 * SIN_T
      const z = s * SIN_T + z0 * COS_T
      if (z <= 0.02) continue
      const X = cx + R * c * sl, Y = cy - R * y
      if (X < -4 || X > w + 4 || Y < -4 || Y > h + 4) continue
      const b = z > .42 ? 3 : z > .26 ? 2 : z > .13 ? 1 : 0
      buckets[b].rect(X - ds / 2, Y - ds / 2, ds, ds)
    }
    const da = [.32, .55, .8, 1]
    for (let b = 0; b < 4; b++) { ctx.fillStyle = rgba(pal.dot, pal.dotA * da[b] * k); ctx.fill(buckets[b]) }

    const project = (vx: number, vy: number, vz: number, out: number[]) => {
      const x = vx * cr + vz * sr, z0 = -vx * sr + vz * cr
      const y = vy * COS_T - z0 * SIN_T, z = vy * SIN_T + z0 * COS_T
      out[0] = cx + R * x; out[1] = cy - R * y; out[2] = z
    }
    // 호 — 수평선 너머로 넘어가는 끝은 흐려지게, 진하기 4단계로 묶어 한 번씩 긋는다
    const P = [0, 0, 0], Q = [0, 0, 0]
    const arcK = pal.arcA * k * (w < 700 ? .8 : 1)
    const arcPaths: Path2D[] = [new Path2D(), new Path2D(), new Path2D(), new Path2D()]
    for (const a of this.arcs) {
      const pts = a.pts
      project(pts[0], pts[1], pts[2], Q)
      for (let i = 1; i < a.n; i++) {
        P[0] = Q[0]; P[1] = Q[1]; P[2] = Q[2]
        project(pts[i * 3], pts[i * 3 + 1], pts[i * 3 + 2], Q)
        const z = Math.min(P[2], Q[2])
        if (z <= 0) continue
        const b = Math.min(3, Math.floor(z * 16))
        arcPaths[b].moveTo(P[0], P[1]); arcPaths[b].lineTo(Q[0], Q[1])
      }
    }
    ctx.lineWidth = 1; ctx.lineCap = 'round'
    for (let b = 0; b < 4; b++) { ctx.strokeStyle = rgba(pal.gold, arcK * (b + 1) / 4); ctx.stroke(arcPaths[b]) }
    for (const a of this.arcs) {
      const pts = a.pts
      // 지나가는 빛
      const ph = ((t + a.phase) % a.period) / 2.6
      if (ph < 1) {
        const head = ph * (a.n - 1)
        const tail = 7
        for (let j = 0; j < tail; j++) {
          const i0 = Math.floor(head) - j - 1, i1 = i0 + 1
          if (i0 < 0) break
          project(pts[i0 * 3], pts[i0 * 3 + 1], pts[i0 * 3 + 2], P)
          project(pts[i1 * 3], pts[i1 * 3 + 1], pts[i1 * 3 + 2], Q)
          const zf = Math.min(1, Math.min(P[2], Q[2]) * 16)
          if (zf <= 0) continue
          ctx.strokeStyle = rgba(pal.gold, pal.pulseA * k * zf * (1 - j / tail) * Math.sin(Math.PI * ph))
          ctx.lineWidth = 1.6
          ctx.beginPath(); ctx.moveTo(P[0], P[1]); ctx.lineTo(Q[0], Q[1]); ctx.stroke()
        }
        ctx.lineWidth = 1
      }
    }
    // 도시 불빛
    const S = this.sprite
    const base = w < 700 ? 20 : 26
    for (const L of this.lights) {
      project(L.v[0], L.v[1], L.v[2], P)
      if (P[2] <= .03) continue
      const size = base * L.size * (.55 + .45 * Math.min(1, P[2] * 2.5))
      if (P[0] < -size || P[0] > w + size || P[1] < -size || P[1] > h + size) continue
      const tw = .62 + .38 * Math.sin(t * L.speed + L.phase)
      ctx.globalAlpha = Math.min(1, pal.lightA * L.base * tw * Math.min(1, P[2] * 4) * k)
      ctx.drawImage(S, P[0] - size / 2, P[1] - size / 2, size, size)
    }
    ctx.globalAlpha = 1
  }
}

// ── 붙이기 · 돌리기 ─────────────────────────────────────────────────────
export function startBackdrop() {
  const root = document.documentElement
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
  const scenes: Backdrop[] = []
  try {
    if (!document.createElement('canvas').getContext('2d')) return
  } catch { return }

  // 흰 장면 — 화면에 고정된 한 장
  const page = document.createElement('canvas')
  page.className = 'bgfx'; page.setAttribute('aria-hidden', 'true')
  document.body.prepend(page)
  const pageFx = new Backdrop(page, 'light')
  scenes.push(pageFx)

  // 검은 장면 — 장면마다 한 장
  const hosts: Array<[HTMLElement, Backdrop]> = []
  document.querySelectorAll<HTMLElement>('.brief, .why').forEach((sec) => {
    const host = document.createElement('div')
    host.className = 'bgfx-host'; host.setAttribute('aria-hidden', 'true')
    const c = document.createElement('canvas')
    host.appendChild(c); sec.prepend(host)
    const fx = new Backdrop(c, 'dark')
    scenes.push(fx); hosts.push([host, fx])
  })

  const measure = () => {
    const vw = document.documentElement.clientWidth
    const vh = window.innerHeight
    // 휴대폰 주소창이 접히고 펴질 때마다 다시 그리지 않게, 높이는 가장 큰 값(100vh = lvh)을 쓴다
    const pageH = Math.max(vh, page.getBoundingClientRect().height || 0)
    let changed = pageFx.resize(vw, Math.round(pageH))
    for (const [host, fx] of hosts) {
      const hh = Math.min(Math.round(pageH), host.clientHeight || pageH)
      fx.canvas.style.height = `${hh}px`
      changed = fx.resize(vw, hh) || changed
    }
    return changed
  }

  let start = performance.now()
  let last = 0, raf = 0
  const frame = (now: number) => {
    raf = 0
    if (document.hidden) return
    if (now - last >= 1000 / TUNE.fps - 2) {
      last = now
      const t = (now - start) / 1000
      for (const s of scenes) if (s.visible) s.draw(t)
    }
    if (!reduced.matches) raf = requestAnimationFrame(frame)
  }
  const kick = () => {
    if (reduced.matches) { for (const s of scenes) s.draw(0); return }
    if (!raf && !document.hidden) raf = requestAnimationFrame(frame)
  }

  // 화면 밖 캔버스는 그리지 않는다. 고정 캔버스는 흰 장면이 하나라도 화면에 있을 때만.
  const lightSecs = Array.from(document.querySelectorAll<HTMLElement>('.scene, .closing'))
  const onScreen = new Set<Element>()
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if ((e.target as HTMLElement).classList.contains('bgfx-host')) {
        const fx = hosts.find(([h]) => h === e.target)?.[1]
        if (fx) fx.visible = e.isIntersecting
      } else if (e.isIntersecting) onScreen.add(e.target); else onScreen.delete(e.target)
    }
    pageFx.visible = onScreen.size > 0
    if (reduced.matches) for (const s of scenes) if (s.visible) s.draw(0)
  })
  lightSecs.forEach((s) => io.observe(s))
  hosts.forEach(([h]) => io.observe(h))

  measure()
  for (const s of scenes) s.draw(0)
  if (location.hostname === 'localhost' || location.hostname === '127.0.0.1') (window as any).__bgfx = scenes   // 로컬 점검용
  // 첫 장을 그린 뒤에 드러낸다 — 흰 장면의 바탕도 그때 투명해진다
  requestAnimationFrame(() => {
    root.classList.add('has-bgfx')
    page.classList.add('is-on')
    hosts.forEach(([h]) => h.classList.add('is-on'))
    kick()
  })

  let rt = 0
  window.addEventListener('resize', () => {
    clearTimeout(rt)
    rt = window.setTimeout(() => { if (measure()) for (const s of scenes) s.draw(reduced.matches ? 0 : (performance.now() - start) / 1000) }, 150)
  })
  document.addEventListener('visibilitychange', () => { if (!document.hidden) kick() })
  reduced.addEventListener?.('change', () => { start = performance.now(); kick() })
  // 장면 높이는 스크립트(고정 구간)가 자리를 잡은 뒤에 바뀐다
  if ('ResizeObserver' in window) {
    const ro = new ResizeObserver(() => { clearTimeout(rt); rt = window.setTimeout(() => { if (measure() && reduced.matches) for (const s of scenes) s.draw(0) }, 150) })
    hosts.forEach(([h]) => ro.observe(h))
  }
}
