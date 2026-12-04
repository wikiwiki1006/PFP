/**
 * lib/useTickerSearch.ts
 * ──────────────────────
 * 종목 입력칸 하나 — 자동완성 목록 + Enter 판정 + 코드 해석. 트레이딩 신호의 세 입력칸
 * (국면 · 매매신호 · 페어)이 쓴다 (ISSUES Q-12).
 *
 * 상단 검색(AlphaTerminal)·종목 상세와 같은 규칙이다:
 *   · 타자마다 250ms 뒤 `/api/portfolio/ticker-search` (시장별 목록 — 한국은 이름·코드)
 *   · 목록이 보이면 Enter 는 `pickOnEnter` (화살표 → 정확히 같은 것 → 첫 줄)
 *   · 목록이 안 보이면 `resolveTickerInput` — 6자리 코드·정확한 이름은 바로 풀고,
 *     후보만 있으면 목록을 펼쳐 고르게 한다
 * 예전 세 칸은 `tickerByExactName(...) ?? 입력.toUpperCase()` 로 끝나 `000660` 도
 * `삼성` 도 "데이터를 불러올 수 없습니다" 였다.
 *
 * 판정 자체는 lib/suggestions.ts 의 순수 함수다 — 여기는 상태와 요청만 가진다.
 */
import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { checkTickerExists, searchTickers } from '@/api'
import { useMarket } from './useMarket'
import { useTickerNames, tickerName } from './useTickerNames'
import {
  looksLikeTicker, moveHighlight, notFoundMessage, pickOnEnter, resolveTickerInput, selectionLabel,
  type Suggestion,
} from './suggestions'

interface Options {
  /** 종목이 정해졌을 때. `label` 은 칸에 남길 글자(한국은 이름, 미국은 티커). */
  onChoose: (ticker: string, label: string) => void
  /** 고른 뒤 칸을 비울지 (기본: 고른 종목의 이름/티커를 남긴다). */
  clearOnChoose?: boolean
  /** 지수(코스피 → ^KS11)도 찾을지 — 국면 칸만 켠다 (기본: 종목만). */
  indices?: boolean
  /** 다른 시장의 종목도 찾을지 — **보기만 하는 칸**(상단 검색)만 켠다. 담는 칸은 끈다 (§2.1,
   *  api `searchTickers`). 켜면 Enter 가 아무것도 못 찾은 이름을 티커로 열지 않고 안내를 보인다. */
  crossMarket?: boolean
}

export function useTickerSearch({ onChoose, clearOnChoose = false, indices = false, crossMarket = false }: Options) {
  const market = useMarket()
  const names = useTickerNames()
  const [text, setTextState] = useState('')
  const [items, setItems] = useState<Suggestion[]>([])
  const [open, setOpen] = useState(false)
  const [highlighted, setHighlighted] = useState(-1)
  const [resolving, setResolving] = useState(false)
  // Enter 가 아무 종목도 찾지 못했을 때 목록 자리에 보이는 안내 (crossMarket 칸만).
  const [notice, setNotice] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  // 늦게 온 응답이 새 입력의 목록을 덮지 않게 — 요청마다 번호를 올리고 마지막 것만 받는다.
  const seq = useRef(0)
  // Enter 의 해석(서버 검색 포함)도 따로 번호를 단다. 해석 중에 다시 치면 옛 해석은 버린다.
  // 목록 번호(seq)와 나눈 이유: 해석이 끝나 종목을 고르면 choose 가 seq 를 올리는데,
  // 같은 번호로 '확인 중' 을 끄면 그 순간 번호가 달라져 버튼이 '확인 중…' 에 멈췄다.
  const resolveSeq = useRef(0)

  useEffect(() => () => { if (timer.current) clearTimeout(timer.current) }, [])
  // 시장을 바꾸면 이전 시장의 제안을 버린다 (§2.1 — 한국 화면에 미국 종목 목록이 남지 않게).
  useEffect(() => {
    seq.current++
    setItems([]); setOpen(false); setHighlighted(-1); setNotice(null)
  }, [market])

  const setText = useCallback((v: string) => {
    seq.current++; resolveSeq.current++; setResolving(false)
    if (timer.current) clearTimeout(timer.current)
    setTextState(v); setItems([]); setHighlighted(-1); setNotice(null)
  }, [])

  const choose = useCallback((ticker: string, name?: string) => {
    seq.current++
    if (timer.current) clearTimeout(timer.current)
    const label = selectionLabel(market, ticker, name || tickerName(ticker, names))
    setTextState(clearOnChoose ? '' : label)
    setItems([]); setOpen(false); setHighlighted(-1); setNotice(null)
    onChoose(ticker, label)
  }, [market, names, clearOnChoose, onChoose])

  const onChange = (v: string) => {
    if (resolving) { resolveSeq.current++; setResolving(false) }
    setTextState(v); setOpen(true); setHighlighted(-1); setNotice(null)
    if (timer.current) clearTimeout(timer.current)
    const my = ++seq.current
    if (!v.trim()) { setItems([]); return }
    timer.current = setTimeout(() => {
      searchTickers(v, { indices, crossMarket })
        .then(r => { if (my === seq.current) setItems(r) })
        .catch(() => { if (my === seq.current) setItems([]) })
    }, 250)
  }

  /** Enter 와 조회 버튼이 같이 쓴다. */
  const submit = async () => {
    const typed = text.trim()
    if (!typed) return
    if (open && items.length > 0) {
      const pick = pickOnEnter(typed, items, highlighted)
      if (pick) { choose(pick.ticker, pick.name); return }
    }
    seq.current++                                    // 늦게 오는 자동완성 목록은 버린다
    if (timer.current) clearTimeout(timer.current)
    const my = ++resolveSeq.current
    setResolving(true)
    try {
      // 6자리 코드는 검색에 없어도 서버의 종목 확인으로 .KS/.KQ 를 붙인다 (QA 2026-11-30 '069500').
      const r = await resolveTickerInput(typed, names, items, q => searchTickers(q, { indices, crossMarket }),
                                         checkTickerExists)
      if (my !== resolveSeq.current || !r) return    // 그사이 다시 쳤다 — 옛 입력은 버린다
      if (r.kind === 'ticker' && crossMarket && !looksLikeTicker(r.ticker)) {
        // 아무것도 못 찾은 이름('삼성전자ㅁ')을 티커로 열면 빈 모달이다 — 안내를 목록 자리에 보인다.
        setItems([]); setNotice(notFoundMessage(typed)); setOpen(true); setHighlighted(-1)
        inputRef.current?.focus()
      } else if (r.kind === 'ticker') choose(r.ticker, r.name)
      else { setItems(r.items); setOpen(true); setHighlighted(-1); inputRef.current?.focus() }
    } finally {
      if (my === resolveSeq.current) setResolving(false)
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    // 한글 조합 중의 키는 IME 몫이다 — 받으면 확정용 Enter 가 검색으로도 처리된다.
    if (e.nativeEvent.isComposing) return
    const listOpen = open && items.length > 0
    if (listOpen && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault()
      setHighlighted(i => moveHighlight(i, e.key === 'ArrowDown' ? 1 : -1, items.length))
    } else if (listOpen && e.key === 'Escape') {
      setOpen(false); setHighlighted(-1)
    } else if (e.key === 'Enter') {
      e.preventDefault()
      void submit()
    }
  }

  return {
    text,
    /** 칸의 글자를 바깥에서 채운다 (보유 종목 프리셋 등). 열린 목록은 닫는다. */
    setText,
    resolving,
    submit,
    inputProps: {
      ref: inputRef,
      value: text,
      onChange: (e: { target: { value: string } }) => onChange(e.target.value),
      onKeyDown,
      onFocus: () => setOpen(true),
      // 목록 클릭(mousedown)이 먼저 처리되도록 닫기를 조금 늦춘다 (SuggestionList 주석).
      onBlur: () => setTimeout(() => { setOpen(false); setHighlighted(-1) }, 150),
      autoComplete: 'off' as const,
    },
    listProps: {
      anchorRef: inputRef,
      open,
      items,
      highlighted,
      emptyText: notice,
      onPick: (s: Suggestion) => choose(s.ticker, s.name),
    },
  }
}
