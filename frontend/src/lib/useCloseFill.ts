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
 */
import { useEffect, useRef, useState } from 'react'
import { getCloseOn } from '@/api'
import {
  closeKey, closeNote, closeFailNote, fillValue, type CloseOnAnswer,
} from '@/lib/tradeEntry'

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
    setState({ key, loading: true, answer: null, fail: null })
    const [t, d] = key.split('|')
    getCloseOn(t, d).then(r => {
      if (keyRef.current !== key) return
      const v = fillValue(r)
      if (v == null) { setState({ key, loading: false, answer: null, fail: 0 }); return }
      setState({ key, loading: false, answer: r, fail: null })
      if (!editedRef.current) setPriceRef.current(v)
    }).catch((e: unknown) => {
      if (keyRef.current !== key) return
      const status = (e as { response?: { status?: number } } | null)?.response?.status
      setState({ key, loading: false, answer: null, fail: status ?? 0 })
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
