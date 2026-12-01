/**
 * components/portfolio/SetupWizard.tsx
 * ────────────────────────────────────
 * 포트폴리오 최초 등록 마법사.
 *
 * 사용자는 "지금 이만큼 갖고 있다"를 입력하지만, 내부 장부는 거래의 누적으로
 * 잔고를 만든다. 그 간극은 서버(/api/portfolio/setup)가 메운다 — 최초 매수일에
 * (매수금 합계 + 현금)을 입금한 것으로 기록해, 매수 시점마다 현금이 모자라
 * 잔고가 음수가 되는 일을 막는다.
 *
 * 그래서 이 화면은 순서를 강제한다: 종목을 먼저 받고, 그 다음 현금을 받는다.
 * 종목 입력 단계에서는 현금이 아직 0이지만 매수를 허용해야 하므로, 일반 매매
 * 경로(POST /trades)를 쓰지 않고 등록 전용 경로로 한 번에 보낸다.
 *
 * 종목 한 줄은 **단계식**으로 받는다 (2026-12-02 운영자 요청, 규칙은 lib/tradeEntry.ts):
 *   종목 → 매수일 → 매수 단가 → 수량. 한 번에 한 칸만 열리고, 끝난 단계는 위에 짧은 요약 줄로
 *   남아 누르면 돌아간다. 단가는 종목·매수일이 정해지면 **그날 종가**로 채운다 (lib/useCloseFill —
 *   확정 전 오늘은 현재가, 휴장일은 직전 거래일 종가). 사용자가 고칠 수 있고, 친 값은 종목·날짜가
 *   바뀔 때만 덮는다. 줄을 끝내면 한 줄 요약으로 접힌다.
 *
 * 보내기 전에 막는 것 (규칙은 lib/portfolioInput.ts — node 로 잰다):
 *  · 서버가 확인하지 못한 종목 · 접미사 없는 한국 코드 (ISSUES P-8)
 *  · 같은 종목 두 줄 — 서버가 뒤 줄로 덮어써 보유가 틀어졌다 (ISSUES P-3)
 *  · 단가·수량을 빠뜨린 행 — 예전에는 조용히 등록에서 빠졌다 (§2.3)
 */
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { X, Plus, Trash2, Loader2, AlertTriangle, ArrowRight, Check, Merge, Pencil } from 'lucide-react'
import { cn } from '@/lib/utils'
import { marketSymbol, MARKETS, getMarket, setMarket, type Market } from '@/lib/market'
import { useMarket } from '@/lib/useMarket'
import { setupPortfolio, getTickerPrice, searchTickers, type SetupHolding } from '@/api'
import { formatPrice } from '@/lib/market'
import SuggestionList from '@/components/SuggestionList'
import ConfirmDialog from '@/components/auth/ConfirmDialog'
import { stringDetail } from '@/components/serverError'
import {
  pickOnEnter, moveHighlight, selectionLabel, resolveLocally, resolveTickerInput, type Suggestion,
} from '@/lib/suggestions'
import { useTickerNames, tickerName } from '@/lib/useTickerNames'
import {
  marketToday, amountInputProps, moneyTotal, isBlankRow,
  setupBlockers, duplicateTickers, mergeDuplicateRows, serverChecksTyped, priceLookupOutcome,
} from '@/lib/portfolioInput'
import { setupConflictCode, conflictDetail } from '@/lib/portfolioView'
import {
  activeStep, visibleSteps, allStepsReady, isAskableDate, closeKey, closeSourceLabel,
  type StepState, type TradeStep,
} from '@/lib/tradeEntry'
import { useCloseFill } from '@/lib/useCloseFill'
import { StepSummary, CloseNote, NextButton } from '@/components/portfolio/TradeSteps'

interface Props {
  open: boolean
  /** 기존 포트폴리오를 지우고 새로 만드는 경우 — 경고를 먼저 보여준다. */
  replace?: boolean
  onClose: () => void
  onDone: () => void
}

interface Row extends SetupHolding {
  /** 입력칸에 보이는 글자. `ticker` 는 서버로 보내는 값이다 — 목록에서 한국
      종목을 고르면 칸에는 이름이, ticker 에는 '005930.KS' 가 들어간다. */
  label?: string
  /** 티커별 가격 자동조회 진행 표시 */
  loading?: boolean
  error?: string
  /** 종목 확인 때 받은 현재가 — 종목 칸 오른쪽의 참고 표시. 단가 칸은 그날 **종가**로 채운다
      (useCloseFill) — 오늘 시세를 지난 매수의 평단으로 넣지 않게. */
  currentPrice?: number
  /** 서버가 존재를 확인하고 돌려준 정식 심볼. `ticker` 와 같아야 확인된 행이다 —
      `035420` 을 치면 서버가 `035420.KS` 로 확인해 주고, 그 값이 ticker 가 된다. */
  verified?: string
  /** 지금 확인 중인 티커. 응답이 늦게 와도 그사이 칸이 바뀌었으면 버린다 —
      blur 의 확인과 목록 선택의 확인이 경주하면 늦게 온 쪽이 이겼다. */
  pending?: string
  /** 친 글자와 정확히 같은 종목은 없고 후보만 있을 때(`삼성`) — 행 아래에 눌러 고를 수 있게 보인다.
      칸을 떠난 뒤라 목록(SuggestionList)은 이미 닫혔다. */
  choices?: Suggestion[]
  // ── 단계식 입력 (lib/tradeEntry.ts) ──
  /** 행을 가리키는 고정 번호 — 앞 행을 지워도 이 행의 단계·종가 상태가 다른 행으로 옮겨가지 않게 */
  id: number
  /** 넘긴 단계 (수량은 '완료' — 줄이 접힌다) */
  confirmed?: Partial<Record<TradeStep, boolean>>
  /** 요약 줄을 눌러 다시 연 단계 */
  editing?: TradeStep | null
  /** 단계가 바뀌어 새로 그린 칸 — 그 칸에 포커스 */
  moved?: boolean
  /** 단가를 사용자가 직접 쳤다 (안내 문장만 가른다 — 덮지 않는 규칙은 useCloseFill) */
  priceEdited?: boolean
  /** 이 열쇠(종목|날짜)로 바뀔 때는 단가를 비우거나 덮지 않는다 — 같은 종목 합치기의 가중평균 단가 */
  keepPriceFor?: string
}

// 날짜 기본값·최대값은 **그 시장의 현지 날짜** (ISSUES P-12). 예전 UTC 날짜는
// 한국 00:02 에 최대값이 어제라 오늘 매수를 넣을 수 없었다.
let rowSeq = 0
const emptyRow = (market: Market = getMarket(), focus = false): Row =>
  ({ id: ++rowSeq, ticker: '', q: 0, price: 0, date: marketToday(market), moved: focus })

/** 행의 단계 상태 — 종목은 서버가 확인한 정식 심볼이어야 유효하다. */
function rowSteps(r: Row, today: string): StepState {
  return {
    valid: {
      ticker: !!r.verified && r.verified === r.ticker.trim().toUpperCase() && !r.loading && !r.error,
      date: isAskableDate(r.date, today),
      price: r.price > 0,
      qty: r.q > 0,
    },
    confirmed: r.confirmed ?? {},
    editing: r.editing ?? null,
  }
}
/** 다 넣고 '완료' 한 행 — 한 줄 요약으로 접힌다. */
const rowDone = (r: Row, today: string) => {
  const s = rowSteps(r, today)
  return allStepsReady(s) && !!s.confirmed.qty && !s.editing
}

/** 목록이 닫힌 행에 넘기는 빈 목록 — 렌더마다 새 배열을 만들지 않는다. */
const NO_SUGGESTIONS: Suggestion[] = []

// 시장 선택 단계. 등록 절차의 일부가 아니라 그 앞에 오는 선택이라 음수로 둔다 —
// 이렇게 하면 진행 표시(1·2단계)와 하단 버튼의 `step > 0` 조건을 손대지 않아도 된다.
const MARKET_STEP = -1

/** 금액 표기 — 입력란 라벨에 통화를 명시해 원화로 오해하지 않게 한다. */
const money = (n: number, market?: Market) => formatPrice(n, market)

/** 행 카드가 2×2(종목 칸이 카드 폭 전체)로 놓이는 폭인가 — Tailwind sm 미만. */
const ROW_CARD_MQ = '(max-width: 639px)'
function useRowCardLayout(): boolean {
  const [m, setM] = useState(() => typeof window !== 'undefined' && window.matchMedia(ROW_CARD_MQ).matches)
  useEffect(() => {
    const mq = window.matchMedia(ROW_CARD_MQ)
    const on = () => setM(mq.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return m
}

export default function SetupWizard({ open, replace = false, onClose, onDone }: Props) {
  // 통화 표기는 시장을 따른다. 한국 화면에 (USD) 라고 적혀 있으면
  // 사용자가 원화를 달러로 잘못 입력한다.
  const market = useMarket()
  const curLabel = market === 'KR' ? 'KRW' : 'USD'
  // replace(새로 등록)면 경고 단계(0)부터.
  // 최초 등록이면 시장 선택(-1)부터 — 어느 시장에 담는지부터 정해야 한다.
  // 종목을 다 넣은 뒤에 시장을 바꾸면 그 입력이 전부 다른 시장 것이 된다.
  const [step, setStep]   = useState(replace ? 0 : MARKET_STEP)
  const [rows, setRows]   = useState<Row[]>(() => [emptyRow(market)])
  const [cash, setCash]   = useState('')
  const [busy, setBusy]   = useState(false)
  const [error, setError] = useState('')
  const [sug, setSug]     = useState<{ i: number; list: Suggestion[] }>({ i: -1, list: [] })
  const [sugIdx, setSugIdx] = useState(-1)
  // 같은 종목을 합쳤을 때의 안내 — 합친 결과(수량·평단·매수일)를 사용자가 확인하게 한다.
  const [mergeNote, setMergeNote] = useState('')
  // 서버가 "옛 거래 기록이 남아 있다"(409 history_exists)고 답했을 때의 확인 창 문구.
  const [replaceAsk, setReplaceAsk] = useState<string | null>(null)
  // 등록 완료를 빠르게 두 번 누르면 상태가 바뀌기 전에 요청이 두 번 나간다 — ref 로 막는다.
  const submittingRef = useRef(false)
  // 제안 목록을 붙일 입력칸 — 행마다 칸이 있어서, 지금 포커스된 칸을 기억한다.
  const activeInputRef = useRef<HTMLInputElement | null>(null)
  // 휴대폰 카드 배치에서는 종목 칸이 이미 카드 폭 전체라 목록도 그 폭에 맞춘다.
  // 최소 288px 을 주면 360px 화면에서 칸(256px)보다 넓어져 카드 밖으로 삐져나와
  // 마법사 가장자리에 닿았다 (모바일 후속 점검). 넓은 화면은 칸이 좁아 288px 을 유지한다.
  const rowCards = useRowCardLayout()
  // 종목 검색 요청 번호 — 마지막 요청의 응답만 목록에 쓴다.
  const searchSeq = useRef(0)
  // 이름 사전(한국) — 친 이름을 서버에 묻기 전에 손에서 푼다 (resolveTickerInput).
  const names = useTickerNames()
  // 서버 검색이 끝났을 때 **지금** 행을 보려고 — 클로저의 rows 는 칸을 떠난 순간의 것이다.
  const rowsRef = useRef<Row[]>(rows)
  rowsRef.current = rows
  // 해석 표식 번호 — 행마다 다른 표식을 달아, 응답이 왔을 때 그 행을 표식으로 찾는다.
  const resolveCounter = useRef(0)

  if (!open) return null

  const today    = marketToday(market)
  const cashNum  = parseFloat(cash) || 0
  // 보내는 행 = 빈 행을 뺀 전부. 덜 채운 행·확인 안 된 행은 아래 blockers 가 막는다.
  const filled   = rows.filter(r => !isBlankRow(r))
  const blockers = setupBlockers(rows)
  const dups     = duplicateTickers(rows)
  const canNext  = blockers.length === 0 && dups.length === 0
  // 미리보기 금액은 **서버와 같은 반올림**(십진 사사오입)으로 만든다 — 예전에는
  // $15,075.63 이라 보여 주고 $15,075.62 로 기록했다 (ISSUES P-15).
  const invested = moneyTotal(filled, 0, market)
  const seedTotal = moneyTotal(filled, cashNum, market)

  const setRow = (i: number, patch: Partial<Row>) =>
    setRows(rs => rs.map((r, k) => (k === i ? { ...r, ...patch } : r)))

  /** 티커를 서버에 확인하고 현재가를 '현재가' 참고란에 표시한다.
      매수 단가(price)는 사용자가 직접 입력해야 한다 — 자동으로 채우지 않는다.
      확인되면 **서버가 돌려준 정식 심볼**로 바꾼다 (`035420` → `035420.KS`, ISSUES P-8). */
  const fillPrice = async (i: number, ticker: string, label?: string, candidates?: Suggestion[]) => {
    const t = ticker.trim().toUpperCase()
    if (!t) return
    if (label == null && rows[i]?.verified === t) return   // 이미 확인한 칸을 떠난 것뿐
    setRow(i, { ticker: t, ...(label != null ? { label } : {}), loading: true, error: '',
                currentPrice: undefined, verified: undefined, pending: t, choices: undefined })
    const settle = (patch: Partial<Row> | ((row: Row) => Partial<Row>)) =>
      setRows(rs => rs.map((r, k) => (k === i && r.pending === t
        ? { ...r, ...(typeof patch === 'function' ? patch(r) : patch), pending: undefined } : r)))
    try {
      const r = await getTickerPrice(t)
      const resolved = (r.ticker || t).toUpperCase()
      settle(row => ({
        loading: false, currentPrice: r.price, ticker: resolved, verified: resolved,
        // 직접 친 한국 코드는 이름으로 바꿔 보인다 — 목록에서 고른 것과 같게.
        ...(label == null ? { label: selectionLabel(market, resolved, r.name) } : {}),
        // 종목이 확인됐다 — 매수일 단계로 넘어간다.
        confirmed: { ...row.confirmed, ticker: true }, editing: null, moved: true,
      }))
    } catch (e) {
      // 거래 바와 같은 처리 (`priceLookupOutcome`). 후보(APPLE → AAPL …)를 보이는 것은 서버가
      // '그런 종목 없음'(404 류)이라고 답했을 때뿐이다. 503(상장은 돼 있는데 시세를 못 받음 ·
      // 목록을 못 불러옴)·네트워크 오류는 종목이 없다는 뜻이 아니다 — 예전에는 그때도 후보가
      // 있으면 "정확히 일치하는 종목이 없습니다" 라고 했다 (2026-11 검토). 칸의 글자는 그대로 두고
      // 서버의 사유를 보인다. 확인되지 않은 행이라 등록은 막힌다 — 칸을 다시 떠나면 다시 묻는다.
      const status = (e as { response?: { status?: number } } | null)?.response?.status
      const out = priceLookupOutcome(label ?? t, status, stringDetail(e), t, candidates)
      settle({ loading: false, error: out.message, ...(out.choices ? { choices: out.choices } : {}) })
    }
  }

  const onTickerInput = async (i: number, v: string) => {
    const t = v.toUpperCase()
    // 직접 친 글자는 그대로 티커 후보다(미국 티커를 끝까지 친 경우). 목록에서
    // 고르면 pickSuggestion 이 티커로 바꾸고 칸에는 이름을 남긴다.
    // 확인 결과는 지운다 — 바뀐 글자는 아직 확인되지 않았다.
    setRow(i, { ticker: t, label: t, error: '', verified: undefined, pending: undefined,
                loading: false, currentPrice: undefined, choices: undefined })
    setMergeNote('')
    setSugIdx(-1)
    const seq = ++searchSeq.current
    if (t.length < 1) { setSug({ i: -1, list: [] }); return }
    try {
      const list = await searchTickers(t)
      // 늦게 온 검색 결과는 버린다 — 칸을 떠난(또는 Esc 로 닫은) 뒤에 도착한 응답이 목록을
      // 다시 펼쳐 다음 칸의 클릭을 가로챘다 (한국 '035420' 입력 뒤 '종목 추가' 가 안 눌림, 실측).
      if (seq === searchSeq.current) setSug({ i, list })
    } catch { if (seq === searchSeq.current) setSug({ i: -1, list: [] }) }
  }

  const pickSuggestion = (i: number, s: Suggestion) => {
    setSug({ i: -1, list: [] })
    setSugIdx(-1)
    fillPrice(i, s.ticker, selectionLabel(market, s.ticker, s.name))
  }

  /** 칸을 떠나거나(blur) 목록 없이 Enter — **친 글자**를 종목으로 푼다.
   *
   *  예전에는 친 글자를 그대로 티커로 확인했다. 자리표시자 예시대로 '삼성전자' 를 끝까지
   *  치고 목록을 안 거치면 "티커 삼성전자를 찾을 수 없습니다" 였다 (실측). 상단 검색·
   *  트레이딩 신호와 같은 해석(`resolveTickerInput`)을 쓴다:
   *    · 이름·6자리 코드·티커가 정확히 같은 종목 → 목록에서 고른 것과 같게 확인
   *    · 후보만 있음(`삼성`) → 행 아래에 후보를 보이고 등록을 막는다 (첫 줄을 몰래 고르지 않는다)
   *      — 미국 티커 모양은 검색 목록 밖 심볼일 수 있어 서버가 판정한다 (`serverChecksTyped`)
   *    · 후보도 없음 → 입력 그대로 서버가 확인하고 이유를 말한다 */
  const resolveRow = async (i: number) => {
    const row = rowsRef.current[i]
    if (!row) return
    const typed = (row.label ?? row.ticker).trim()
    if (!typed) return
    // 확인 중(목록에서 고른 직후)이거나 이미 확인된 칸을 떠난 것뿐이면 할 일이 없다.
    if (row.loading || (row.verified && row.verified === row.ticker.trim().toUpperCase())) return
    const known = sug.i === i ? sug.list : NO_SUGGESTIONS
    // 손에 있는 것(받아 둔 목록 · 이름 사전)으로 풀리면 바로 — 기다릴 것이 없다.
    const local = resolveLocally(typed, names, known)
    if (local) {
      void fillPrice(i, local.ticker, selectionLabel(market, local.ticker, local.name || tickerName(local.ticker, names)))
      return
    }
    // 서버 검색이 필요하다. 응답을 기다리는 동안 다시 치거나(onTickerInput) 목록에서 고르거나
    // (fillPrice) 행을 지우면 pending 이 바뀐다 — 응답이 오면 **표식으로** 행을 다시 찾는다.
    // 행 번호로 찾으면 앞 행을 지운 뒤 엉뚱한 행을 고친다.
    const mark = `?${++resolveCounter.current}`
    setRow(i, { loading: true, error: '', choices: undefined, pending: mark })
    const r = await resolveTickerInput(typed, names, known, searchTickers)
    const at = rowsRef.current.findIndex(x => x.pending === mark)
    if (at < 0) return
    const settle = (patch: Partial<Row>) =>
      setRows(rs => rs.map(x => (x.pending === mark ? { ...x, ...patch, pending: undefined } : x)))
    if (!r) { settle({ loading: false }); return }
    if (r.kind === 'ticker') {
      // 정확히 같은 종목 — 칸에는 이름(한국), ticker 에는 코드. 후보가 없어 입력을 그대로
      // 넘긴 경우(name 없음)는 서버가 확인하고 이름을 붙인다.
      void fillPrice(at, r.ticker, r.name ? selectionLabel(market, r.ticker, r.name) : undefined)
    } else if (serverChecksTyped(typed, market)) {
      // 서버가 못 찾으면 이 후보를 보인다 (APPLE → AAPL …)
      void fillPrice(at, typed.toUpperCase(), undefined, r.items.slice(0, 5))
    } else {
      settle({ loading: false, error: '정확히 일치하는 종목이 없습니다', choices: r.items.slice(0, 5) })
    }
  }

  const onTickerKeyDown = (i: number, e: React.KeyboardEvent<HTMLInputElement>) => {
    const listOpen = sug.i === i && sug.list.length > 0
    // 목록이 아직 안 떴어도 Esc 는 오는 중인 검색 결과를 버린다.
    if (e.key === 'Escape') searchSeq.current++
    // 한글 조합 중의 키는 IME 몫이다 — 받으면 확정용 Enter 가 선택으로도 처리될 수 있다.
    if (e.nativeEvent.isComposing) return
    if (!listOpen) {
      // 목록 없이 Enter — 친 글자를 그대로 푼다 (칸을 떠날 때와 같다). 오는 중인 목록은 버린다.
      if (e.key === 'Enter') { e.preventDefault(); searchSeq.current++; void resolveRow(i) }
      return
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      setSugIdx(k => moveHighlight(k, e.key === 'ArrowDown' ? 1 : -1, sug.list.length))
    } else if (e.key === 'Enter') {
      // 목록이 보이면 Enter 는 목록에서 고른다 (lib/suggestions.ts). 예전에는
      // Enter 를 받지 않아 "삼성" 이 그대로 남고, 칸을 떠나면 "확인할 수 없는 종목".
      const pick = pickOnEnter(rows[i]?.label ?? rows[i]?.ticker ?? '', sug.list, sugIdx)
      if (pick) { e.preventDefault(); pickSuggestion(i, pick) }
    } else if (e.key === 'Escape') {
      setSug({ i: -1, list: [] }); setSugIdx(-1)
    }
  }

  /** 같은 종목 줄들을 하나로 (수량 합 · 가중평균 단가 · 가장 이른 매수일). */
  const mergeDup = (ticker: string) => {
    const { rows: next, note } = mergeDuplicateRows(rows, ticker, market)
    // 합친 줄의 단가는 가중평균이다 — 매수일이 가장 이른 날로 바뀌어도 그날 종가가 덮지 않는다.
    const t = ticker.trim().toUpperCase()
    setRows(next.map(r => (r.ticker.trim().toUpperCase() === t
      ? { ...r, keepPriceFor: closeKey(r.ticker, r.date, today), priceEdited: true,
          confirmed: { ticker: true, date: true, price: true, qty: true }, editing: null, moved: false }
      : r)))
    setMergeNote(note)
    setSug({ i: -1, list: [] }); setSugIdx(-1)
  }

  /** `withReplace` — 서버가 옛 거래 기록이 있다고 답해 사용자가 지우기로 한 재시도. */
  const submit = async (withReplace = replace) => {
    if (submittingRef.current) return
    // 확인 안 된 행·같은 종목 두 줄은 보내지 않는다 (1단계에서 이미 막지만 한 번 더).
    if (blockers.length || dups.length) {
      setError(blockers[0] ?? `같은 종목이 여러 줄에 있습니다: ${dups.map(d => d.label).join(', ')}`)
      return
    }
    submittingRef.current = true
    setBusy(true); setError('')
    try {
      const payload: SetupHolding[] = filled.map(r => ({
        ticker: r.ticker.trim().toUpperCase(),
        q: Number(r.q), price: Number(r.price), date: r.date,
      }))
      await setupPortfolio(payload, cashNum, withReplace)
      onDone()
    } catch (e) {
      // 보유·현금은 비었는데 옛 거래 기록이 남아 있는 경우 (ISSUES P-6). 예전에는 처음
      // 등록처럼 그대로 진행돼 옛 거래 28건 위에 새 등록이 얹혔다. 지울지 묻는다.
      if (!withReplace && setupConflictCode(e) === 'history_exists') {
        setReplaceAsk(conflictDetail(e) ?? '이 시장에 이전 거래 기록이 남아 있습니다.')
        return
      }
      setError(conflictDetail(e) ?? stringDetail(e) ?? '등록에 실패했습니다.')
    } finally {
      submittingRef.current = false
      setBusy(false)
    }
  }

  // body 로 띄운다. <main> 안에 그려지면 휴대폰용 전역 규칙(main .flex 줄바꿈·main .p-5 등)이
  // 마법사에 새어 들어와 하단 '취소 / 다음' 줄이 두 줄로 갈라졌다 (모바일 검수 shell-07).
  return createPortal(
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
         role="dialog" aria-modal="true" aria-label="포트폴리오 등록">
      <ConfirmDialog
        open={replaceAsk != null}
        tone="danger"
        title="이전 거래 기록을 지우고 등록할까요?"
        message={
          `${replaceAsk ?? ''}\n\n` +
          `새로 등록하면 이 시장(${MARKETS[market].label})의 이전 거래 기록이 모두 지워지고 ` +
          '지금 입력한 내용으로 다시 시작합니다. 지운 기록은 되돌릴 수 없습니다.\n' +
          '이전 기록을 이어서 쓰려면 취소하고 거래 내역에서 매수·입금을 추가하세요.'
        }
        confirmText="지우고 등록"
        onConfirm={() => { setReplaceAsk(null); void submit(true) }}
        onCancel={() => setReplaceAsk(null)}
      />
      {/* 휴대폰은 보이는 높이(dvh) 기준 — 화상 키보드가 올라오면 함께 줄어든다.
          한국어는 어절 단위로 줄을 바꾼다 (break-keep 은 상속 — 패널에 한 번). 기본값(word-break: normal)은
          360px 에서 '넘어가도 됩니|다' '거래 이|력' 처럼 어절 가운데서 끊었다 (모바일 최종 점검).
          한 어절이 칸보다 길 때만 anywhere 가 끊어 넘치지 않게 한다. */}
      <div className="flex max-h-[calc(100dvh-2rem)] w-full max-w-3xl flex-col rounded-2xl border border-[#1e2d40] bg-[#060b14] shadow-2xl md:max-h-[88vh] break-keep [overflow-wrap:anywhere]">
        {/* 헤더 */}
        <div className="flex flex-shrink-0 items-center justify-between border-b border-[#1e2d40] px-6 py-4 [@media(max-height:480px)]:py-2">
          <div>
            <h2 className="text-lg font-semibold text-[#e2e8f0]">
              {replace ? '포트폴리오 새로 등록' : '포트폴리오 등록'}
            </h2>
            {/* 단계 표시줄이 바로 아래 있으면(1·2단계) 휴대폰에서는 같은 말을 두 번 하지 않는다 */}
            <p className={cn('mt-0.5 text-xs text-[#4a5568]', step > 0 && 'hidden sm:block [@media(max-height:480px)]:block')}>
              {step === MARKET_STEP ? '시장 선택'
                : step === 0 ? '기존 정보 삭제 확인'
                : step === 1 ? '1단계 · 보유 종목'
                : '2단계 · 현금 잔고'}
            </p>
          </div>
          <button onClick={onClose} aria-label="닫기"
                  className="rounded-lg p-1.5 text-[#4a5568] transition hover:bg-[#0d1526] hover:text-[#cbd5e1]">
            <X size={18} />
          </button>
        </div>

        {/* 진행 표시 — 몇 단계 중 어디인지 보이지 않으면 사용자는 끝이 안 보인다고 느낀다.
            0단계(삭제 확인)는 등록 절차가 아니라 경고라 세지 않는다. */}
        {step > 0 && (
          <div className="flex flex-shrink-0 items-center gap-2 border-b border-[#1e2d40] px-6 py-3 [@media(max-height:480px)]:hidden">
            {([[1, '보유 종목'], [2, '현금 잔고']] as const).map(([n, label]) => {
              const done = step > n
              const now  = step === n
              return (
                <div key={n} className="flex flex-1 items-center gap-2">
                  <div className={cn(
                    'flex h-6 w-6 flex-shrink-0 items-center justify-center rounded-full text-[11px] font-bold transition-colors',
                    done ? 'bg-[#10b981] text-white'
                      : now ? 'bg-[#10b981] text-white'
                      : 'border border-[#2d3f56] text-[#4a5568]',
                  )}>
                    {done ? <Check size={13} /> : n}
                  </div>
                  <span className={cn('text-[11px] font-medium whitespace-nowrap',
                    now ? 'text-[#e2e8f0]' : done ? 'text-[#10b981]' : 'text-[#4a5568]')}>
                    {label}
                  </span>
                  {n === 1 && (
                    <div className={cn('h-px flex-1 transition-colors',
                      step > 1 ? 'bg-[#10b981]' : 'bg-[#1e2d40]')} />
                  )}
                </div>
              )
            })}
          </div>
        )}

        <div className="flex-1 overflow-y-auto px-6 py-5">
          {/* ── 0단계: 덮어쓰기 경고 ── */}
          {/* ── 시장 선택 (최초 등록) ── */}
          {step === MARKET_STEP && (
            <div className="flex flex-col items-center py-4 text-center">
              <h3 className="text-base font-semibold text-[#e2e8f0]">
                어느 시장의 포트폴리오인가요?
              </h3>
              <p className="mt-2 max-w-md text-sm leading-relaxed text-[#7d8ca3]">
                미국과 한국은 <span className="text-[#e2e8f0]">완전히 분리된 포트폴리오</span>로
                관리됩니다. 나중에 상단 전환 버튼으로 다른 시장을 따로 등록할 수 있습니다.
              </p>
              <div className="mt-6 grid w-full max-w-md grid-cols-2 gap-3">
                {(['US', 'KR'] as const).map((m) => (
                  <button
                    key={m}
                    // 행의 기본 날짜를 고른 시장의 현지 날짜로 다시 만든다 (P-12).
                    onClick={() => { setMarket(m); setRows([emptyRow(m)]); setStep(1) }}
                    className={cn(
                      'rounded-xl border-2 px-4 py-5 text-left transition',
                      'border-[#2d3f56] hover:border-[#10b981] hover:bg-[#10b981]/5',
                    )}
                  >
                    <div className="text-sm font-bold text-[#e2e8f0]">{MARKETS[m].label}</div>
                    <div className="mt-1 text-[11px] text-[#7d8ca3]">
                      {m === 'US' ? 'NYSE · NASDAQ · USD' : 'KOSPI · KOSDAQ · KRW'}
                    </div>
                  </button>
                ))}
              </div>
              <button onClick={onClose}
                      className="mt-5 rounded-lg border border-[#2d3f56] px-5 py-2 text-sm font-medium text-[#94a3b8] transition hover:bg-[#0d1526]">
                취소
              </button>
            </div>
          )}

          {step === 0 && (
            <div className="flex flex-col items-center py-6 text-center">
              <AlertTriangle size={30} className="mb-3 text-[#ef4444]" />
              <h3 className="text-base font-semibold text-[#e2e8f0]">
                기존 포트폴리오가 모두 삭제됩니다
              </h3>
              <p className="mt-3 max-w-md text-sm leading-relaxed text-[#7d8ca3]">
                지금까지 등록한 <span className="text-[#e2e8f0]">보유 종목과 거래 이력</span>이
                전부 지워지고 새 포트폴리오로 대체됩니다.
                <br />삭제된 기록은 되돌릴 수 없습니다.
              </p>
              <div className="mt-6 flex gap-2">
                <button onClick={onClose}
                        className="rounded-lg border border-[#2d3f56] px-5 py-2.5 text-sm font-medium text-[#94a3b8] transition hover:bg-[#0d1526]">
                  취소
                </button>
                <button onClick={() => setStep(1)}
                        className="rounded-lg bg-[#dc2626] px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-[#b91c1c]">
                  삭제하고 계속
                </button>
              </div>
            </div>
          )}

          {/* ── 1단계: 보유 종목 ── */}
          {step === 1 && (
            <div className="space-y-3">
              <p className="text-xs leading-relaxed text-[#7d8ca3]">
                현재 보유 중인 종목을 하나씩 입력해 주세요 — 종목, <span className="text-[#e2e8f0]">매수일</span>,
                <span className="text-[#e2e8f0]"> 매수 단가({curLabel})</span>, 수량 순서입니다. 단가는 매수일 종가로 채워지며 고칠 수 있습니다.
                <br />없으면 비워 두고 다음으로 넘어가도 됩니다.
              </p>

              {/* 종목 한 건 = 카드 하나. 카드 안은 단계식(종목 → 매수일 → 매수 단가 → 수량) — 한 칸씩
                  열리고 끝난 단계는 위에 요약 줄로 남는다. '완료' 한 카드는 한 줄 요약으로 접힌다.
                  폭과 무관하게 세로로 쌓는다 — 휴대폰에서 좌우로 밀 일이 없다. */}
              {rows.map((r, i) => (
                <HoldingSteps
                  key={r.id}
                  row={r}
                  n={i + 1}
                  market={market}
                  today={today}
                  sugOpen={sug.i === i}
                  sugItems={sug.i === i ? sug.list : NO_SUGGESTIONS}
                  sugIdx={sugIdx}
                  anchorRef={activeInputRef}
                  listMinWidth={rowCards ? 0 : 288}
                  onTickerChange={v => onTickerInput(i, v)}
                  onTickerKeyDown={e => onTickerKeyDown(i, e)}
                  onTickerBlur={() => { searchSeq.current++; setTimeout(() => { setSug({ i: -1, list: [] }); setSugIdx(-1) }, 150); void resolveRow(i) }}
                  onPick={s => pickSuggestion(i, s)}
                  onResolve={() => { searchSeq.current++; setSug({ i: -1, list: [] }); setSugIdx(-1); void resolveRow(i) }}
                  patch={fn => setRows(rs => rs.map(x => (x.id === r.id ? { ...x, ...fn(x) } : x)))}
                  onChanged={() => setMergeNote('')}
                  onRemove={() => { setRows(rs => (rs.length > 1 ? rs.filter(x => x.id !== r.id) : [emptyRow(market)])); setMergeNote('') }}
                />
              ))}

              <button onClick={() => setRows(rs => [...rs, emptyRow(market, true)])}
                      className="flex items-center gap-1.5 rounded-lg border border-dashed border-[#1e2d40] px-3 py-2 text-xs text-[#7d8ca3] transition hover:border-[#10b981]/50 hover:text-[#cbd5e1]">
                <Plus size={13} /> 종목 추가
              </button>

              {/* 같은 종목 두 줄 — 예전에는 서버가 뒤 줄로 덮어써 보유가 5주인데 거래 내역은
                  25주였다 (ISSUES P-3). 조용히 합치지 않고, 합친 결과를 줄에 보여 준다. */}
              {dups.map(d => (
                <div key={d.ticker} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[#f59e0b]/40 bg-[#f59e0b]/10 px-3 py-2 text-xs text-[#f59e0b]">
                  <span>{d.label} 이(가) {d.rows.length}줄에 있습니다. 한 종목은 한 줄로 등록합니다.</span>
                  <button onClick={() => mergeDup(d.ticker)}
                          className="flex items-center gap-1 rounded border border-[#f59e0b]/50 px-2 py-1 font-semibold hover:bg-[#f59e0b]/15">
                    <Merge size={12} /> 한 줄로 합치기
                  </button>
                </div>
              ))}
              {mergeNote && (
                <p className="rounded-lg border border-[#10b981]/30 bg-[#10b981]/5 px-3 py-2 text-[11px] leading-relaxed text-[#10b981]">
                  {mergeNote}
                </p>
              )}

              <div className="flex items-center justify-between rounded-lg border border-[#1e2d40] bg-[#0d1526] px-4 py-2.5 text-sm">
                <span className="text-[#7d8ca3]">매수금 합계 ({curLabel})</span>
                <span className="font-mono font-bold text-[#e2e8f0]">{money(invested)}</span>
              </div>
            </div>
          )}

          {/* ── 2단계: 현금 ── */}
          {step === 2 && (
            <div className="space-y-4">
              <p className="text-xs leading-relaxed text-[#7d8ca3]">
                현재 계좌에 남아 있는 <span className="text-[#e2e8f0]">현금 잔고({curLabel})</span>를 입력해 주세요.
              </p>

              <div>
                <label className="mb-1.5 block text-[10px] font-bold uppercase tracking-wider text-[#4a5568]">
                  현금 잔고 ({curLabel})
                </label>
                <div className="relative">
                  <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm text-[#4a5568]">{marketSymbol(market)}</span>
                  <input
                    {...amountInputProps(cash, n => setCash(String(n)), market)} autoFocus
                    placeholder={market === 'KR' ? '0' : '0.00'}
                    className="w-full rounded-lg border border-[#1e2d40] bg-[#0d1526] py-3 pl-7 pr-3 font-mono text-lg text-[#e2e8f0] outline-none focus:border-[#10b981]"
                  />
                </div>
              </div>

              {/* 등록 후 장부가 어떻게 기록되는지 미리 보여준다 —
                  "왜 입금 기록이 생기지?" 라는 의문을 남기지 않기 위해서다. */}
              <div className="space-y-1.5 rounded-lg border border-[#1e2d40] bg-[#0d1526] px-4 py-3 text-sm">
                <div className="flex justify-between">
                  <span className="text-[#7d8ca3]">보유 종목 매수금</span>
                  <span className="font-mono text-[#cbd5e1]">{money(invested)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-[#7d8ca3]">현금 잔고</span>
                  <span className="font-mono text-[#cbd5e1]">{money(moneyTotal([], cashNum, market))}</span>
                </div>
                <div className="mt-1 flex justify-between border-t border-[#1e2d40] pt-2">
                  <span className="font-medium text-[#e2e8f0]">최초 입금액으로 기록</span>
                  {/* 서버가 기록하는 값과 같은 반올림 (ISSUES P-15) */}
                  <span className="font-mono font-bold text-[#10b981]">{money(seedTotal)}</span>
                </div>
                <p className="pt-1 text-[11px] leading-relaxed text-[#4a5568]">
                  가장 이른 매수일에 이 금액을 입금한 것으로 기록해, 그래프와 수익률이
                  그 시점부터 계산됩니다.
                </p>
              </div>

              {error && (
                <div className="rounded-lg border border-red-900/60 bg-red-950/40 px-3 py-2 text-xs text-red-300">
                  {error}
                </div>
              )}
            </div>
          )}
        </div>

        {/* 하단 버튼.
            휴대폰: 못 넘어가는 이유를 한 줄 전체로 먼저 보이고(잘라내지 않는다), 그 아래
            [취소 | 다음] 을 한 줄에 둔다. 넓은 화면은 예전처럼 좌우 끝 (모바일 검수 shell-07). */}
        {step > 0 && (
          <div className="flex-shrink-0 border-t border-[#1e2d40] px-6 py-4 [@media(max-height:480px)]:py-2">
            {step === 1 && !canNext && (
              <p className="mb-2 break-keep text-[11px] leading-relaxed text-[#f59e0b] sm:hidden">
                {blockers[0] ?? `${dups[0]?.label}: 같은 종목이 여러 줄에 있습니다`}
                {blockers.length + dups.length > 1 ? ` 외 ${blockers.length + dups.length - 1}건` : ''}
              </p>
            )}
            <div className="grid grid-cols-[auto_minmax(0,1fr)] items-center gap-2 sm:flex sm:justify-between">
            <button
              onClick={() => (step === 1 ? onClose() : setStep(1))}
              className="h-11 whitespace-nowrap rounded-lg border border-[#2d3f56] px-5 text-sm font-medium text-[#94a3b8] transition hover:bg-[#0d1526] sm:h-auto sm:px-4 sm:py-2">
              {step === 1 ? '취소' : '이전'}
            </button>

            {step === 1 ? (
              <div className="flex min-w-0 items-center gap-3">
                {/* 왜 못 넘어가는지 버튼 옆에 말한다 — 비활성 버튼만 있으면 이유를 모른다. */}
                {!canNext && (
                  <span className="hidden min-w-0 truncate text-[11px] text-[#f59e0b] sm:inline"
                        title={[...blockers, ...dups.map(d => `${d.label}: 같은 종목이 여러 줄`)].join('\n')}>
                    {blockers[0] ?? `${dups[0]?.label}: 같은 종목이 여러 줄에 있습니다`}
                    {blockers.length + dups.length > 1 ? ` 외 ${blockers.length + dups.length - 1}건` : ''}
                  </span>
                )}
                <button
                  onClick={() => { setError(''); setStep(2) }}
                  disabled={!canNext}
                  className="flex h-11 w-full flex-shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-lg bg-[#10b981] px-5 text-sm font-semibold text-white transition hover:bg-[#059669] disabled:opacity-50 sm:h-auto sm:w-auto sm:py-2">
                  다음 <ArrowRight size={15} />
                </button>
              </div>
            ) : (
              <button
                onClick={() => { void submit() }}
                disabled={busy || (filled.length === 0 && cashNum <= 0)}
                className="flex h-11 w-full items-center justify-center gap-1.5 whitespace-nowrap rounded-lg bg-[#10b981] px-5 text-sm font-semibold text-white transition hover:bg-[#059669] disabled:opacity-50 sm:h-auto sm:w-auto sm:py-2">
                {busy ? <Loader2 size={15} className="animate-spin" /> : <Check size={15} />}
                포트폴리오 등록 완료
              </button>
            )}
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}

// ── 종목 한 줄 (단계식) ──────────────────────────────────────────────────────

interface HoldingStepsProps {
  row: Row
  /** 화면의 순번 (1부터) */
  n: number
  market: Market
  today: string
  sugOpen: boolean
  sugItems: Suggestion[]
  sugIdx: number
  anchorRef: React.MutableRefObject<HTMLInputElement | null>
  listMinWidth: number
  onTickerChange: (v: string) => void
  onTickerKeyDown: (e: React.KeyboardEvent<HTMLInputElement>) => void
  onTickerBlur: () => void
  onPick: (s: Suggestion) => void
  /** 종목 단계의 '다음' — 아직 확인 안 된 글자를 푼다 (칸을 떠날 때와 같다) */
  onResolve: () => void
  /** 이 행 고치기 — id 로 찾으므로 앞 행을 지운 뒤에도 맞는 행을 고친다 */
  patch: (fn: (r: Row) => Partial<Row>) => void
  /** 수량·단가가 바뀌었다 — 합치기 안내를 지운다 */
  onChanged: () => void
  onRemove: () => void
}

const WIZ_INPUT = 'w-full rounded-lg border border-[#1e2d40] bg-[#0d1526] px-3 py-2 text-sm text-[#e2e8f0] outline-none focus:border-[#10b981]'
const WIZ_LABEL = 'mb-1 block text-[11px] font-semibold text-[#7d8ca3]'

function HoldingSteps(p: HoldingStepsProps) {
  const { row, market, today, patch } = p
  const steps = rowSteps(row, today)
  const active = activeStep(steps)
  const label = (row.label && row.label.trim()) || row.ticker
  // 확인된 종목과 매수일이 있으면 그날 종가로 단가를 채운다 (사용자가 친 값은 종목·날짜가 바뀔 때만 덮는다).
  const fill = useCloseFill(steps.valid.ticker ? row.ticker : '', row.date, today, row.price,
    price => patch(() => ({ price })),
    { keepPriceFor: row.keepPriceFor, initiallyEdited: row.priceEdited })

  // 종목·날짜가 바뀌어 단가가 새로 채워지면 단가 단계를 다시 연다 — 새 값을 보고 넘기게.
  const prevKey = useRef(fill.key)
  useEffect(() => {
    if (prevKey.current === fill.key) return
    prevKey.current = fill.key
    if (row.keepPriceFor && row.keepPriceFor === fill.key) return
    patch(r => (r.confirmed?.price ? { confirmed: { ...r.confirmed, price: false } } : {}))
  }, [fill.key])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!!row.priceEdited !== fill.edited) patch(() => ({ priceEdited: fill.edited }))
  }, [fill.edited])   // eslint-disable-line react-hooks/exhaustive-deps

  const confirm = (k: TradeStep) =>
    patch(r => ({ confirmed: { ...r.confirmed, [k]: true }, editing: null, moved: true }))
  const edit = (k: TradeStep) => patch(() => ({ editing: k, moved: true }))
  const focusNew = !!row.moved

  const removeBtn = (
    <button type="button" onClick={p.onRemove}
      aria-label="행 삭제" title="이 종목 삭제"
      className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-lg text-[#4a5568] transition hover:bg-[#0d1526] hover:text-[#ef4444]">
      <Trash2 size={14} />
    </button>
  )

  // ── 다 넣은 줄 — 한 줄 요약. 누르면 펼쳐 고친다 (단계 요약 줄 + 수량 칸). ──
  if (rowDone(row, today)) {
    return (
      <div data-testid="setup-row" data-done="1"
        className="flex items-center gap-2 rounded-xl border border-[#1e2d40] bg-[#0b1220]/40 py-1.5 pl-3 pr-1">
        <button type="button" onClick={() => edit('qty')} aria-label={`${label} 고치기`}
          className="flex min-w-0 flex-1 items-center gap-2 text-left">
          {/* 첫 줄: 종목 · 매수금, 둘째 줄: 수량 × 단가 · 매수일 — 360px 에서도 날짜가 잘리지 않게 둘로 나눈다. */}
          <span className="flex min-w-0 flex-1 flex-col">
            <span className="flex min-w-0 items-baseline justify-between gap-2">
              <span className={cn('truncate text-sm font-semibold text-[#e2e8f0]', market !== 'KR' && 'font-mono')}>{label}</span>
              <span className="flex-shrink-0 font-mono text-sm text-[#cbd5e1]">{money(moneyTotal([row], 0, market), market)}</span>
            </span>
            <span className="truncate font-mono text-[11px] text-[#7d8ca3]">
              {row.q}주 × {money(row.price, market)} · {row.date}
            </span>
          </span>
          <Pencil size={13} className="flex-shrink-0 text-[#64748b]" />
        </button>
        {removeBtn}
      </div>
    )
  }

  const summary = (step: TradeStep) => {
    if (step === 'ticker') {
      return <StepSummary key={step} step={step} onEdit={() => edit(step)} value={label} mono={market !== 'KR'}
        sub={row.currentPrice != null ? `현재가 ${money(row.currentPrice, market)}` : undefined} />
    }
    if (step === 'date') return <StepSummary key={step} step={step} label="매수일" onEdit={() => edit(step)} value={row.date} mono />
    if (step === 'price') {
      return <StepSummary key={step} step={step} label="단가" onEdit={() => edit(step)} value={money(row.price, market)} mono
        sub={fill.answer ? (fill.edited ? '직접 입력' : closeSourceLabel(fill.answer)) : undefined} />
    }
    return null
  }

  const field = (step: TradeStep) => {
    if (step === 'ticker') {
      const typed = (row.label ?? row.ticker).trim()
      return (
        <>
          {/* 종목 — 조회한 현재가를 칸 안 오른쪽에 함께 보여준다. */}
          <div className="relative">
            <input
              value={row.label ?? row.ticker}
              onChange={e => p.onTickerChange(e.target.value)}
              onFocus={e => { p.anchorRef.current = e.currentTarget }}
              onKeyDown={p.onTickerKeyDown}
              onBlur={p.onTickerBlur}
              autoFocus={focusNew}
              aria-label="종목"
              placeholder={MARKETS[market].tickerExample}
              autoComplete="off"
              className={cn(WIZ_INPUT, 'pr-20', market !== 'KR' && 'font-mono')}
            />
            <span className="pointer-events-none absolute right-2.5 top-1/2 flex -translate-y-1/2 items-center gap-1">
              {row.loading && <Loader2 size={12} className="animate-spin text-[#10b981]" />}
              {!row.loading && !row.error && row.currentPrice != null && (
                <span className="font-mono text-[11px] text-[#64748b]">{money(row.currentPrice, market)}</span>
              )}
            </span>
          </div>
          {row.error && <p className="pl-1 text-[11px] text-[#ef4444]">{row.error}</p>}
          {/* 정확히 같은 종목이 없을 때의 후보 — 눌러 고른다. 칸을 떠난 뒤라 목록은 닫혀 있다. */}
          {row.choices && row.choices.length > 0 && (
            <div className="flex flex-wrap items-center gap-1 pl-1" aria-label="종목 후보">
              <span className="text-[11px] text-[#7d8ca3]">후보</span>
              {row.choices.map(s => (
                <button key={s.ticker} type="button"
                        title={s.name || s.ticker}
                        onMouseDown={e => e.preventDefault()}
                        onClick={() => p.onPick(s)}
                        className="rounded border border-[#1e2d40] px-2 py-0.5 text-[11px] text-[#cbd5e1] transition hover:border-[#10b981]/50 hover:text-[#e2e8f0]">
                  {selectionLabel(market, s.ticker, s.name)}
                </button>
              ))}
            </div>
          )}
          {/* 목록은 body 로 띄운다 — 카드 안 absolute 는 스크롤 영역에 갇혀 마지막 줄이 하단 버튼에 깔렸다. */}
          <SuggestionList
            anchorRef={p.anchorRef}
            open={p.sugOpen}
            items={p.sugItems}
            highlighted={p.sugIdx}
            onPick={p.onPick}
            minWidth={p.listMinWidth}
          />
          <NextButton disabled={!typed || !!row.loading}
            onClick={() => (steps.valid.ticker ? confirm('ticker') : p.onResolve())} />
        </>
      )
    }
    if (step === 'date') {
      return (
        <>
          <label className="block">
            <span className={WIZ_LABEL}>매수일</span>
            <input
              type="date" value={row.date} max={today}
              autoFocus={focusNew}
              onChange={e => patch(() => ({ date: e.target.value }))}
              onKeyDown={e => { if (e.key === 'Enter' && steps.valid.date) { e.preventDefault(); confirm('date') } }}
              className={cn(WIZ_INPUT, 'px-2 font-mono [color-scheme:dark]')}
            />
          </label>
          <NextButton disabled={!steps.valid.date} onClick={() => confirm('date')} />
        </>
      )
    }
    if (step === 'price') {
      // 원화는 1원 단위만 받는다 (ISSUES P-15 — 245000.5 가 저장됐다).
      const ip = amountInputProps(row.price || '', price => { fill.markEdited(); patch(() => ({ price })); p.onChanged() }, market)
      const keyDown = (ip as { onKeyDown?: (e: React.KeyboardEvent<HTMLInputElement>) => void }).onKeyDown
      return (
        <>
          <label className="block">
            <span className={WIZ_LABEL}>매수 단가 ({market === 'KR' ? 'KRW' : 'USD'})</span>
            <span className="relative block">
              <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-xs text-[#4a5568]">{marketSymbol(market)}</span>
              <input
                {...ip}
                autoFocus={focusNew}
                onFocus={e => e.currentTarget.select()}
                onKeyDown={e => {
                  keyDown?.(e)
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing && steps.valid.price) { e.preventDefault(); confirm('price') }
                }}
                placeholder={fill.loading ? '…' : '매수 단가'}
                className={cn(WIZ_INPUT, 'pl-6 font-mono')}
              />
            </span>
          </label>
          <CloseNote note={fill.note} loading={fill.loading} failed={fill.failed} className="pl-1" />
          <NextButton disabled={!steps.valid.price} onClick={() => confirm('price')} />
        </>
      )
    }
    return (
      <>
        <label className="block">
          <span className={WIZ_LABEL}>수량</span>
          <input
            type="number" inputMode="decimal" min="0" step="any" value={row.q || ''}
            autoFocus={focusNew}
            onChange={e => { patch(() => ({ q: parseFloat(e.target.value) || 0 })); p.onChanged() }}
            onKeyDown={e => { if (e.key === 'Enter' && steps.valid.qty) { e.preventDefault(); confirm('qty') } }}
            placeholder="수량"
            className={cn(WIZ_INPUT, 'font-mono')}
          />
        </label>
        <NextButton finish label="이 종목 완료" disabled={!steps.valid.qty} onClick={() => confirm('qty')} />
      </>
    )
  }

  return (
    <div data-testid="setup-row" className="space-y-2 rounded-xl border border-[#1e2d40] bg-[#0b1220]/40 p-2.5">
      <div className="flex items-center justify-between">
        <span className="pl-1 text-[11px] font-semibold text-[#7d8ca3]">종목 {p.n}</span>
        {removeBtn}
      </div>
      {visibleSteps(steps).map(({ step, mode }) => (mode === 'summary'
        ? summary(step)
        : <div key={step} data-testid={`step-field-${step}`} className="space-y-2">{field(step)}</div>))}
      {active === 'qty' && steps.valid.qty && !steps.confirmed.qty && (
        <p className="pl-1 text-[11px] text-[#64748b]">
          매수금 {money(moneyTotal([row], 0, market), market)}
        </p>
      )}
    </div>
  )
}
