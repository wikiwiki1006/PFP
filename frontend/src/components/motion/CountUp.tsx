import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { COUNT_UP_MS, easeOutCubic, hasCountableNumber, tweenNumericText } from '@/lib/motion'
import { inViewport, motionEnabled, whenVisible } from '@/lib/revealObserver'

/**
 * 숫자가 처음 보일 때 0 에서 올라간다 (2026-12 등장 동작).
 *
 * text 는 화면이 **이미 포맷한 글자**다 (formatPrice·fp()·toFixed 결과 그대로). 끝 프레임은 그 글자를
 * 그대로 그린다 — lib/motion.ts 의 tweenNumericText 가 진행도 1 에서 입력을 그대로 돌려준다.
 *
 * - 한 번만 움직인다: 처음으로 숫자가 생겨 화면에 보일 때. 그 뒤 실시간 시세로 값이 바뀌면 바로 바뀐다.
 * - 값이 '—'·'…' 처럼 숫자 없는 글자로 돌아가면(시장 전환·재조회 중) 다시 장전된다 — 다음 값이 또 올라간다.
 * - 화면 밖에 있으면 끝 글자를 그대로 두고 기다린다(글을 읽는 도구·검사가 0 을 읽지 않게). 보이는 순간 올라간다.
 * - 움직임 줄이기 설정·관찰자 없는 환경은 처음부터 끝 글자.
 */
export function useCountUp(text: string, ref: React.RefObject<Element>): string {
  const [progress, setProgress] = useState(1)       // 1 = 끝(입력 그대로)
  const phase = useRef<'armed' | 'waiting' | 'running' | 'spent'>('armed')
  const raf = useRef(0)
  const unsub = useRef<null | (() => void)>(null)
  const countable = hasCountableNumber(text)

  const stop = () => {
    if (raf.current) cancelAnimationFrame(raf.current)
    raf.current = 0
    unsub.current?.()
    unsub.current = null
  }

  useLayoutEffect(() => {
    if (!countable) {
      // '—' 등: 움직이지 않고 다음 숫자를 기다린다.
      if (phase.current === 'running' || phase.current === 'waiting') stop()
      phase.current = 'armed'
      setProgress(1)
      return
    }
    if (phase.current !== 'armed') return          // 진행 중이면 새 목표로 계속, 끝났으면 즉시 반영
    const node = ref.current
    if (!node || !motionEnabled()) { phase.current = 'spent'; return }
    const run = () => {
      phase.current = 'running'
      unsub.current = null
      const t0 = performance.now()
      setProgress(0)
      const tick = (now: number) => {
        const p = (now - t0) / COUNT_UP_MS
        if (p >= 1) { raf.current = 0; phase.current = 'spent'; setProgress(1); return }
        setProgress(easeOutCubic(p))
        raf.current = requestAnimationFrame(tick)
      }
      raf.current = requestAnimationFrame(tick)
    }
    if (inViewport(node)) run()
    else { phase.current = 'waiting'; unsub.current = whenVisible(node, run) }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, countable])

  // 언마운트(또는 StrictMode 의 가짜 언마운트)에서 진행 중이던 동작을 멈추고 다시 장전한다.
  // 장전하지 않으면 StrictMode 재마운트가 'running' 을 보고 건너뛰어 숫자가 0 에 멈춘 채 남았다.
  useEffect(() => () => {
    const wasMoving = phase.current === 'running' || phase.current === 'waiting'
    stop()
    if (wasMoving) { phase.current = 'armed'; setProgress(1) }
  }, [])

  return progress >= 1 ? text : tweenNumericText(text, progress)
}

/** 인라인 span 하나 — 색·글꼴은 부모를 그대로 물려받는다. */
export default function CountUp({ text, className }: { text: string; className?: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const shown = useCountUp(text, ref)
  return <span ref={ref} className={className}>{shown}</span>
}
