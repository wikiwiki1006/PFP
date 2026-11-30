/**
 * components/timing/compactLayout.ts
 * ──────────────────────────────────
 * 트레이딩 신호 화면을 휴대폰 배치로 그릴지.
 *
 * 폭(767px 이하)만 보면 휴대폰을 가로로 눕혔을 때(아이폰 13 844×390 등, 폭 768 이상)
 * 데스크탑 배치로 바뀐다. 그러면 열려 있던 전체 화면 차트가 저절로 닫히고, 높이가
 * 고정된 데스크탑 상자 안의 230px 남짓한 칸에서 차트를 안쪽 스크롤로 찾아야 했다
 * (모바일 검증 trading-signals r2). 키가 낮은 **터치** 화면이면 폭과 상관없이 휴대폰
 * 배치로 둔다 — 마우스 화면(pointer: fine)은 창 높이가 낮아도 데스크탑 그대로다.
 *
 * 종목 상세 모달(TickerDetailModal 의 SHORT_TOUCH_QUERY)과 같은 기준이다.
 *
 * Tailwind 의 `md:` 는 폭만 본다. 그래서 폭 768 이상인 '키 낮은 터치 화면'(SHORT_WIDE)에서는
 * `md:` 가 켜져 버리므로, 높이 고정·안쪽 스크롤처럼 배치를 가르는 클래스는 컴포넌트가
 * `useShortWideTouch()` 로 휴대폰 쪽 클래스를 직접 고른다. 데스크탑(마우스)과 좁은 화면의
 * 클래스 문자열은 예전과 같다.
 */
import { useEffect, useState } from 'react'

export const NARROW_QUERY = '(max-width: 767px)'
export const SHORT_TOUCH_QUERY = '(max-height: 500px) and (pointer: coarse)'
/** 휴대폰 배치 = 좁은 화면 **또는** 키 낮은 터치 화면 (쉼표 = 미디어 쿼리 OR). */
export const COMPACT_TIMING_QUERY = `${NARROW_QUERY}, ${SHORT_TOUCH_QUERY}`
/** `md:` 가 켜지는 폭인데 휴대폰 배치여야 하는 화면 (가로로 눕힌 큰 휴대폰). */
export const SHORT_WIDE_QUERY = '(min-width: 768px) and (max-height: 500px) and (pointer: coarse)'
/** 가로로 눕힌 휴대폰 — 전체 화면 차트가 지표 칩을 옆 칸으로 옮기고 범례를 한 줄로 줄인다. */
export const LANDSCAPE_PHONE_QUERY = '(orientation: landscape) and (max-height: 500px)'

function matches(q: string): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia(q).matches
}

export function useMediaQuery(q: string): boolean {
  const [m, setM] = useState(() => matches(q))
  useEffect(() => {
    const mq = window.matchMedia(q)
    const on = () => setM(mq.matches)
    on()
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [q])
  return m
}

/** 트레이딩 신호 화면의 휴대폰 배치 여부. */
export function useCompactTiming(): boolean {
  return useMediaQuery(COMPACT_TIMING_QUERY)
}

/** 폭은 768 이상이지만 휴대폰 배치로 그려야 하는 화면 (`md:` 클래스를 피해야 한다). */
export function useShortWideTouch(): boolean {
  return useMediaQuery(SHORT_WIDE_QUERY)
}

export function isCompactTimingNow(): boolean {
  return matches(COMPACT_TIMING_QUERY)
}
