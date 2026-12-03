/**
 * lib/useCloseFill.ts
 * ───────────────────
 * 종목·거래일이 정해지면 단가 칸을 **그날 종가**로 채우는 훅 (규칙은 lib/tradeEntry.ts).
 *
 *  · 열쇠(종목|날짜)가 바뀌면 옛 단가를 비우고 다시 묻는다 — 사용자가 친 값이어도 (다른 날의 값이다).
 *  · 응답이 오면, 그사이 사용자가 단가를 고치지 않았을 때만 채운다 (`markEdited`).
 *  · 늦게 온 옛 응답은 버린다 — 열쇠가 다르면 아무것도 안 한다.
 *  · 실패는 칸을 비워 둔 채 한 줄로 말한다. 0 이나 지어낸 값을 넣지 않는다 (§2.3).
 *  · 처음 붙을 때 이미 단가가 있으면(단계를 오갔다 돌아옴) 그 값을 사용자 값으로 본다 — 덮지 않는다.
 *  · 받은 답은 잠깐 기억한다 (`fetchCloseOn`) — 날짜를 A→B→A 로 오가거나 같은 종목·날짜를 다른 입력
 *    (보유 행 매도 · 거래 수정)이 다시 물어도 서버에 또 묻지 않는다. 기록 전 가격 확인(lib/priceDeviation)
 *    도 여기서 받아 둔 답을 쓴다 — 기록을 누를 때 다시 묻지 않는다.
 */
import { useEffect, useRef, useState } from 'react'
import { getCloseOn } from '@/api'
import {
  closeKey, closeNote, closeFailNote, fillValue, type CloseOnAnswer,
} from '@/lib/tradeEntry'

// ── 받은 답 기억 (열쇠 = '티커|날짜') ─────────────────────────────────────────
// 확정 종가는 바뀌지 않으니 10분, 실시간가(확정 전 오늘)는 서버 시세 캐시와 같은 60초.
// 실패는 기억하지 않는다 — 다시 물으면 다시 묻는다.
const SETTLED_MS = 10 * 60_000
const LIVE_MS = 60_000
const answers = new Map<string, { at: number; answer: CloseOnAnswer }>()
const inflight = new Map<string, Promise<CloseOnAnswer>>()

/** 기억해 둔 답 — 없거나 묵었으면 null. */
export function peekCloseOn(key: string): CloseOnAnswer | null {
  const hit = key ? answers.get(key) : undefined
  if (!hit) return null
  const ttl = hit.answer.source === 'close' ? SETTLED_MS : LIVE_MS
  if (Date.now() - hit.at > ttl) { answers.delete(key); return null }
  return hit.answer
}

/** 그 열쇠의 답 — 기억한 것 · 이미 묻는 중인 것 · 새로 묻기 순. 실패는 그대로 던진다. */
export function fetchCloseOn(key: string): Promise<CloseOnAnswer> {
  const hit = peekCloseOn(key)
  if (hit) return Promise.resolve(hit)
  const running = inflight.get(key)
  if (running) return running
  const [t, d] = key.split('|')
  const p = getCloseOn(t, d)
    .then(r => { if (fillValue(r) != null) answers.set(key, { at: Date.now(), answer: r }); return r })
    .finally(() => { inflight.delete(key) })
  inflight.set(key, p)
  return p
}

const statusOf = (e: unknown) => (e as { response?: { status?: number } } | null)?.response?.status

export interface CloseFill {
  /** 지금 묻는 열쇠 ('' = 물을 것이 없다) */
  key: string
  loading: boolean
  answer: CloseOnAnswer | null
  /** 못 받았으면 true — 칸은 비어 있다 */
  failed: boolean
  /** 단가 칸 아래 한 줄 ('11/28 종가 자동 입력 · 고칠 수 있습니다' 등). 없으면 '' */
  note: string
  edited: boolean
  /** 사용자가 단가 칸을 직접 고쳤다 — 이 열쇠의 응답은 더 이상 칸을 덮지 않는다 */
  markEdited: () => void
}

export function useCloseFill(
  ticker: string,
  date: string,
  today: string,
  price: number,
  setPrice: (n: number) => void,
  opts?: {
    /** 이 열쇠로 바뀔 때는 단가를 비우거나 덮지 않는다 — 같은 종목 합치기가 만든 가중평균 단가 */
    keepPriceFor?: string
    /** 처음 붙을 때 이미 있는 단가가 사용자가 친 값인가 (모르면 '있으면 사용자 값' 으로 본다).
        덮지 않는 것은 같다 — 안내 문장('자동 입력' / '직접 입력함')만 가른다. */
    initiallyEdited?: boolean
  },
): CloseFill {
  const key = closeKey(ticker, date, today)
  const [state, setState] = useState<{ key: string; loading: boolean; answer: CloseOnAnswer | null; fail: number | null }>(
    { key: '', loading: false, answer: null, fail: null })
  // 처음 그릴 때부터 맞는 값 — 첫 효과가 고치기 전 한 번의 렌더에도 '직접 입력' 여부가 어긋나지 않게.
  const [edited, setEdited] = useState(() => opts?.initiallyEdited ?? price > 0)
  const editedRef = useRef(false)
  const keyRef = useRef<string | null>(null)        // null = 아직 한 번도 안 봤다
  const setPriceRef = useRef(setPrice)
  setPriceRef.current = setPrice
  const priceRef = useRef(price)
  priceRef.current = price
  const keepRef = useRef(opts?.keepPriceFor)
  keepRef.current = opts?.keepPriceFor
  const initEditedRef = useRef(opts?.initiallyEdited)

  useEffect(() => {
    if (keyRef.current === key) return
    const first = keyRef.current === null
    keyRef.current = key
    // 처음 붙을 때 이미 있는 단가 · 합치기가 정한 단가는 사용자 값이다.
    const keep = (first && priceRef.current > 0) || (!!keepRef.current && keepRef.current === key)
    editedRef.current = keep
    setEdited(first && keep && initEditedRef.current != null ? initEditedRef.current : keep)
    if (!first && !keep && priceRef.current !== 0) setPriceRef.current(0)   // 다른 종목·날짜의 옛 값
    if (!key) { setState({ key, loading: false, answer: null, fail: null }); return }
    const take = (r: CloseOnAnswer) => {
      const v = fillValue(r)
      if (v == null) { setState({ key, loading: false, answer: null, fail: 0 }); return }
      setState({ key, loading: false, answer: r, fail: null })
      if (!editedRef.current) setPriceRef.current(v)
    }
    // 이미 받아 둔 답이면 '불러오는 중' 을 한 번도 그리지 않고 바로 쓴다.
    const known = peekCloseOn(key)
    if (known) { take(known); return }
    setState({ key, loading: true, answer: null, fail: null })
    fetchCloseOn(key).then(r => {
      if (keyRef.current !== key) return
      take(r)
    }).catch((e: unknown) => {
      if (keyRef.current !== key) return
      setState({ key, loading: false, answer: null, fail: statusOf(e) ?? 0 })
    })
  }, [key])

  const live = state.key === key
  const answer = live ? state.answer : null
  const failed = live && state.fail != null
  const loading = live ? state.loading : !!key
  const note = !key ? ''
    : loading ? '그날 종가를 불러오는 중…'
    : answer ? closeNote(answer, edited)
    : failed ? closeFailNote(state.fail ?? undefined)
    : ''
  return {
    key, loading, answer, failed, note, edited,
    markEdited: () => { editedRef.current = true; if (!edited) setEdited(true) },
  }
}

export interface CloseRef {
  key: string
  loading: boolean
  answer: CloseOnAnswer | null
  /** 못 받았다 — 확인 없이 기록되므로 화면이 한 줄로 말한다 */
  failed: boolean
}

/** 그날 종가를 **묻기만** 한다 — 칸을 채우지 않는 입력(보유 행 매도 · 거래 수정)의 기록 전 가격 확인용
 *  (lib/priceDeviation). 매도가는 사용자가 직접 친다는 그 화면의 규칙을 바꾸지 않는다.
 *  `ticker` 가 비면 묻지 않는다 — 확인이 필요 없을 때(가격·날짜를 안 바꾼 거래 수정)는 '' 를 넘긴다. */
export function useCloseRef(ticker: string, date: string, today: string): CloseRef {
  const key = closeKey(ticker, date, today)
  const [state, setState] = useState<{ key: string; loading: boolean; answer: CloseOnAnswer | null; failed: boolean }>(
    { key: '', loading: false, answer: null, failed: false })
  const keyRef = useRef(key)
  keyRef.current = key

  useEffect(() => {
    if (!key) { setState({ key, loading: false, answer: null, failed: false }); return }
    const take = (r: CloseOnAnswer) =>
      setState({ key, loading: false, answer: fillValue(r) != null ? r : null, failed: fillValue(r) == null })
    const known = peekCloseOn(key)
    if (known) { take(known); return }
    setState({ key, loading: true, answer: null, failed: false })
    fetchCloseOn(key).then(r => { if (keyRef.current === key) take(r) })
      .catch(() => { if (keyRef.current === key) setState({ key, loading: false, answer: null, failed: true }) })
  }, [key])

  const live = state.key === key
  return {
    key,
    loading: live ? state.loading : !!key,
    answer: live ? state.answer : null,
    failed: live && state.failed,
  }
}
