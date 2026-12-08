/**
 * lib/TourContext.tsx
 * ───────────────────
 * 처음 가입한 사용자에게 화면별 기능을 순서대로 짚어 주는 투어.
 *
 * 왜 컨텍스트인가: 투어는 화면(라우트)을 넘나든다. 포트폴리오에서 시작해
 * 시나리오·최적화·신호·리서치까지 안내한 뒤 마지막에 포트폴리오 등록으로
 * 데려가야 한다. 각 페이지가 제 단계를 들고 있으면 순서를 맞출 수 없다.
 *
 * 진행 단계는 localStorage(pfp_tour_step)에 남지만 투어는 **계정 것**이다.
 * localStorage 는 브라우저에 붙어 있으므로, 저장값에서 이어 가는 투어는 Firebase 가
 * 세션 상태를 알려 주고 그 계정이 마지막 계정(AuthContext 의 LAST_UID)과 같다고
 * 확인될 때까지(resume) 보이지도, 그 단계의 화면으로 옮기지도 않는다. 같은 계정의
 * 새로고침이면 이어 가고, 비로그인·다른 계정이면 버린다(abandon). 한 번 끝냈으면
 * (pfp_tour_done) 다시 뜨지 않는다. 판단은 lib/tourGate.ts.
 */
import {
  createContext, useCallback, useContext, useEffect, useMemo, useState,
  type ReactNode,
} from 'react'
import { useNavigate } from 'react-router-dom'
import { storedTourStep, visibleTourStep, type TourOwner } from './tourGate'
import type { Market } from './market'

/** 투어 한 단계. anchor 는 화면에서 가리킬 요소의 data-tour 값. */
export interface TourStep {
  /** 이 단계를 보여줄 라우트 */
  route: string
  /** 가리킬 요소 — data-tour="..." 로 표시해 둔다. 없으면 화면 가운데에 띄운다. */
  anchor?: string
  title: string
  /** 시장마다 문장이 다르면 함수로 준다 — 비교 지수 이름 등 (CLAUDE.md §2.1). 읽을 때는 tourBody(). */
  body: string | ((market: Market) => string)
}

/** 단계 본문을 현재 시장 기준 문장으로. */
export function tourBody(step: TourStep, market: Market): string {
  return typeof step.body === 'function' ? step.body(market) : step.body
}

export const TOUR_STEPS: TourStep[] = [
  {
    route: '/terminal',
    title: '포트폴리오 화면입니다',
    body: '보유 종목의 수익률과 자산 변화를 한곳에서 봅니다. 먼저 화면을 훑어볼게요.',
  },
  {
    route: '/terminal', anchor: 'metrics',
    title: '핵심 지표',
    body: '보유 평가액과 기간별 수익률, 실현 손익입니다. 모두 지금 들고 있는 종목 기준입니다.',
  },
  {
    route: '/terminal', anchor: 'search',
    title: '종목 검색',
    body: '티커나 회사 이름을 넣으면 차트·재무·리스크 지표를 한 창에서 확인할 수 있습니다.',
  },
  {
    route: '/terminal', anchor: 'equity',
    title: '수익률 그래프',
    // 한국 화면의 비교 지수는 코스피·코스닥이다. 예전엔 한국에서도 'S&P 500·나스닥' 이라고 했다.
    body: m => `보유 종목 수익률의 흐름과 거래한 날을 보고, '기간별 수익' 에서 ${m === 'KR' ? '코스피·코스닥' : 'S&P 500·나스닥'}과 기간마다 비교합니다.`,
  },
  {
    route: '/terminal', anchor: 'holdings',
    title: '보유 종목',
    body: '종목별 평단가와 손익입니다. 여기서 매수·매도 기록을 추가할 수 있습니다.',
  },
  {
    route: '/terminal', anchor: 'brief',
    title: '전날 브리핑',
    body: '보유 종목의 전일 손익·등락·기준 지수 대비 같은 수치를 계산해 보여 주고, 종목별 관련 기사 요약과 오늘 장 시작 전 주요 일정을 모든 이용자에게 같은 공용 정리로 함께 보여 줍니다.',
  },
  {
    route: '/macro',
    title: '시장 시나리오',
    body: '"금리가 급등하면?" 같은 상황을 가정해 시장·섹터와 입력한 종목에 어떤 영향이 있을지 AI가 분석합니다. 프리셋을 고르거나 직접 써도 됩니다.',
  },
  {
    route: '/optimizer',
    title: '포트폴리오 최적화',
    body: '종목을 넣고 목표 수익률을 정하면 과거 데이터로 위험 대비 효율이 좋은 비중을 계산해 보여 줍니다.',
  },
  {
    route: '/timing',
    title: '트레이딩 신호',
    body: '종목의 추세와 과열·침체 구간, 유사 종목 쌍을 기술적 지표로 계산해 보여 줍니다.',
  },
  {
    route: '/lens',
    title: 'AI 리서치',
    body: '종목이나 산업을 고르면 AI가 리서치 리포트를 만들어 줍니다. 만든 리포트는 과거 레포트 탭에 쌓입니다.',
  },
  {
    route: '/terminal', anchor: 'setup',
    title: '이제 포트폴리오를 등록해 볼까요',
    body: '보유 종목을 넣으면 수익률 그래프·손익과 전날 브리핑이 내 보유 종목으로 채워집니다. 한 단계씩 안내해 드릴게요.',
  },
]

const KEY_STEP = 'pfp_tour_step'
const KEY_DONE = 'pfp_tour_done'

interface TourValue {
  active: boolean
  step: number
  total: number
  current: TourStep | null
  next: () => void
  prev: () => void
  skip: () => void
  start: () => void
  /**
   * 진행 중인 투어를 버린다 ('끝냄' 표시는 남기지 않는다). 로그아웃·계정 전환 때
   * AuthContext 가 부른다 — 투어 단계는 localStorage 라 계정에 묶여 있지 않아, 예전에는
   * 앞 계정이 하다 만 투어가 로그아웃한 화면과 다음 사람에게 그대로 떠 화면을 막았다
   * (ISSUES Q-30 점검 중 발견).
   */
  abandon: () => void
  /**
   * 저장된 투어의 주인이 확인됐다 — 세션 계정이 마지막 계정과 같다. 그때부터 저장된
   * 단계를 보여 주고 그 화면으로 옮긴다. AuthContext 가 첫 세션 확인에서 부른다.
   * 그 전에는 비로그인 방문자가 앞사람의 투어 화면으로 끌려가지 않게 멈춰 둔다.
   */
  resume: () => void
  /** 마지막 단계에서 '등록 시작'을 눌렀는지 — 포트폴리오 화면이 마법사를 연다. */
  wantsSetup: boolean
  clearWantsSetup: () => void
}

const Ctx = createContext<TourValue | null>(null)

export function useTour(): TourValue {
  const v = useContext(Ctx)
  if (!v) throw new Error('useTour 는 TourProvider 안에서만 쓸 수 있습니다.')
  return v
}

function read(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}
function write(key: string, val: string | null) {
  try { val === null ? localStorage.removeItem(key) : localStorage.setItem(key, val) } catch { /* 저장 못 해도 투어는 돈다 */ }
}

export function TourProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate()
  const [step, setStep] = useState<number>(
    () => storedTourStep(read(KEY_STEP), read(KEY_DONE), TOUR_STEPS.length),
  )
  // 저장값에서 이어 가는 투어는 주인이 확인될 때까지 멈춘다 (tourGate.ts).
  // 이 프로바이더는 AuthProvider 바깥이라 마운트 시점에는 세션을 모른다.
  const [owner, setOwner] = useState<TourOwner>('unknown')
  const [wantsSetup, setWantsSetup] = useState(false)

  const shown   = visibleTourStep(step, TOUR_STEPS.length, owner)
  const active  = shown >= 0
  const current = active ? TOUR_STEPS[shown] : null

  // 단계가 바뀌면 그 단계의 화면으로 옮긴다. 주인 확인 전에는 current 가 null 이라
  // 옮기지 않는다 — 비로그인 방문자가 남의 투어 화면으로 끌려가던 원인.
  useEffect(() => {
    if (!current) return
    write(KEY_STEP, String(shown))
    if (window.location.pathname !== current.route) navigate(current.route)
  }, [shown, current, navigate])

  const finish = useCallback(() => {
    setStep(-1)
    write(KEY_STEP, null)
    write(KEY_DONE, '1')
  }, [])

  const next = useCallback(() => {
    setStep(s => {
      if (s + 1 >= TOUR_STEPS.length) {
        // 마지막 단계를 넘기면 곧바로 포트폴리오 등록으로 이어 준다.
        setWantsSetup(true)
        write(KEY_STEP, null)
        write(KEY_DONE, '1')
        return -1
      }
      return s + 1
    })
  }, [])

  const prev  = useCallback(() => setStep(s => (s > 0 ? s - 1 : s)), [])
  const skip  = useCallback(() => finish(), [finish])
  const start = useCallback(() => {
    write(KEY_DONE, null)
    // 가입 완료 창에서 이 화면의 사용자가 직접 시작한 투어다 — 주인은 이미 확인됐다.
    setOwner('confirmed')
    setStep(0)
  }, [])
  const abandon = useCallback(() => {
    setStep(-1)
    setOwner('unknown')
    setWantsSetup(false)
    write(KEY_STEP, null)
  }, [])
  const resume = useCallback(() => setOwner('confirmed'), [])

  const value = useMemo<TourValue>(() => ({
    active, step: shown, total: TOUR_STEPS.length, current,
    next, prev, skip, start, abandon, resume,
    wantsSetup, clearWantsSetup: () => setWantsSetup(false),
  }), [active, shown, current, next, prev, skip, start, abandon, resume, wantsSetup])

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
