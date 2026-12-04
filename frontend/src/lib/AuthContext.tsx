/**
 * lib/AuthContext.tsx
 * ───────────────────
 * 앱 전역 로그인 상태.
 *
 * Firebase 가 세션의 원본이다. onAuthStateChanged 로 상태를 구독하고,
 * 로그인이 확인되면 /api/auth/me 로 서버 프로필을 동기화한다.
 */
import {
  createContext, useContext, useEffect, useMemo, useState, useCallback,
  type ReactNode,
} from 'react'
import { onAuthStateChanged } from 'firebase/auth'
import { useQueryClient } from '@tanstack/react-query'
import { auth, logout as fbLogout, type User } from './firebase'
import AuthModal from '@/components/auth/AuthModal'
import { api } from '@/api'
import { setMarket, hasStoredMarket } from '@/lib/market'
import { useTour } from '@/lib/TourContext'

export interface Profile {
  uid: string
  /** 로그인 식별자. SNS 로 가입한 계정은 없을 수 있다. */
  username: string | null
  email: string | null
  name: string | null
  provider: string | null
  email_verified: boolean
  photo_url: string | null
  created_at: string | null
  /** 로그인 후 처음 열릴 시장. 프로필 설정에서 바꾼다. */
  default_market?: 'US' | 'KR'
}

interface AuthState {
  user: User | null
  profile: Profile | null
  /**
   * 세션 복원과 가입 확인이 끝나기 전까지 true.
   * 이때 로그인 안내를 띄우면 로그인 상태인데도 잠깐 깜빡인다.
   */
  loading: boolean
  /**
   * **가입까지 마친** 사용자인지.
   *
   * Firebase 세션만 보고 판단하면 안 된다 — 구글 팝업은 성공하는 순간 세션을
   * 만들어 주므로, 가입한 적 없는 계정도 1초쯤 로그인한 것처럼 보이다가
   * 서버가 거부하면 되돌아간다. 그 깜빡임이 사용자에게는 "로그인됐다가 튕김"
   * 으로 보인다. 그래서 서버가 프로필을 내준 경우에만 true 로 둔다.
   */
  isAuthed: boolean
  /**
   * 개인 조회를 **미리 시작해도 되는가** — 가입 확인(/api/auth/me)이 끝나기 전, 이 브라우저에서
   * 직전에 쓰던 같은 계정의 세션이 복원된 동안만 true. 받은 값은 `isAuthed` 가 된 뒤에만 화면에 쓴다
   * (useDemoQuery). 예전에는 개인 조회가 전부 가입 확인을 기다려 첫 화면 요청이 두 단으로 갈렸다
   * (로컬 실측 auth/me 0.6초 · 운영 p50 0.3초 뒤에야 보유·지표 조회 시작, 2026-12-04).
   */
  prefetch: boolean
  /** 인증은 됐지만 가입하지 않은 상태 — 소셜 가입 진행 중이거나 미가입 로그인 시도. */
  unregistered: boolean
  /**
   * 세션은 있는데 서버가 계정을 확인하지 못했다 (503·네트워크). '미가입' 과
   * 다르다 — 예전에는 둘을 구분하지 않아 DB 장애 동안 로그인한 사용자가
   * 조용히 로그아웃된 화면을 봤다 (ISSUES Q-41). 잠시 뒤 자동으로 다시 묻는다.
   */
  serverUnreachable: boolean
  logout: () => Promise<void>
  refreshProfile: () => Promise<'ok' | 'unregistered' | 'error'>
  /**
   * 로그인/회원가입 모달 열기.
   *
   * 모달은 앱 루트에 **딱 하나만** 존재한다. 예전에는 필요한 컴포넌트마다
   * 하나씩 렌더했는데, 그 컴포넌트들이 로그인 상태에 따라 분기하면서 모달이
   * 트리에서 다른 위치로 옮겨 갔다. React 는 위치가 바뀌면 같은 컴포넌트라도
   * 언마운트하고 새로 마운트하므로, 그때마다 내부 상태(오류 문구, 가입 완료
   * 팝업)가 초기화돼 사라졌다. 위치를 고정하는 것이 유일한 확실한 해법이다.
   */
  openAuth: (mode?: 'login' | 'signup') => void
}

const Ctx = createContext<AuthState | null>(null)

/** 마지막으로 화면을 쓴 계정. 계정이 바뀌면 남은 캐시를 지운다. */
const LAST_UID_KEY = 'pfp_last_uid'

/**
 * 생성된 리포트·분석 결과는 sessionStorage 에 캐시된다(새로고침 대비).
 * 로그아웃하거나 다른 계정으로 로그인하면 이건 남의 데이터가 되므로 지운다.
 * 공용 브라우저에서 앞사람의 리포트가 뒷사람에게 보이는 것을 막는다.
 */
function clearPersonalCache() {
  const keep = new Set([LAST_UID_KEY])
  for (const k of Object.keys(sessionStorage)) {
    if (!keep.has(k)) sessionStorage.removeItem(k)
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [profile, setProfile] = useState<Profile | null>(null)
  const [loading, setLoading] = useState(true)
  // 마지막 가입 확인의 결과 하나로 둔다 — '미가입' 과 '확인 못 함' 을 불리언 둘로
  // 들고 있으면 매 분기마다 둘 다 맞춰 줘야 하고, 하나를 빠뜨리면 어긋난다.
  const [check, setCheck] = useState<'ok' | 'unregistered' | 'unreachable' | null>(null)
  // 확인 못 함이 이어지는 동안 재시도 타이머를 다시 거는 데 쓴다 (값이 바뀌어야 effect 가 돈다).
  const [retryTick, setRetryTick] = useState(0)
  const [authModal, setAuthModal] = useState<'login' | 'signup' | null>(null)
  const [prefetch, setPrefetch] = useState(false)
  const qc = useQueryClient()
  // AuthProvider 는 TourProvider 안쪽이다 (App.tsx) — 계정이 바뀌면 투어를 버린다.
  const { abandon: abandonTour, resume: resumeTour } = useTour()

  const syncProfile = useCallback(async (): Promise<'ok' | 'unregistered' | 'error'> => {
    try {
      const { data } = await api.get<Profile>('/api/auth/me')
      setProfile(data)
      setCheck('ok')
      // 계정에 저장된 기본 시장을 반영한다. 이 기기에서 아직 한 번도 시장을
      // 고른 적이 없을 때만 — 사용자가 방금 상단에서 바꾼 시장을 로그인 응답이
      // 덮어써 버리면 전환이 되돌아간 것처럼 보인다.
      if (data.default_market && !hasStoredMarket()) {
        setMarket(data.default_market)
      }
      return 'ok'
    } catch (e) {
      // 403 = 토큰은 유효하지만 가입하지 않은 계정. 구글 팝업이 Firebase 계정을
      // 자동으로 만들어 준 경우가 여기 해당한다. 세션을 닫아 로그인 상태로
      // 보이지 않게 한다.
      const status = (e as { response?: { status?: number } })?.response?.status
      if (status === 403) {
        setProfile(null)
        setCheck('unregistered')
        return 'unregistered'
      }
      // 서버가 답하지 못한 경우(응답 없음·5xx)만 '확인 못 함' 이다. 이미 받은 프로필은
      // 지우지 않는다 — 지우면 DB 가 잠깐 흔들리는 동안 로그인한 사람이 로그아웃된
      // 화면을 본다 (ISSUES Q-41). 처음 확인이었다면 프로필이 없으니 로그인 상태로
      // 보이지 않지만, 안내 띠가 이유를 말하고 아래 타이머가 다시 묻는다.
      if (status == null || status >= 500) {
        setCheck('unreachable')
        setRetryTick(n => n + 1)
        return 'error'
      }
      // 401 등 그 밖의 4xx 는 서버가 이 세션을 거절한 것이다 — 예전처럼 프로필을 비운다.
      setProfile(null)
      setCheck(null)
      return 'error'
    }
  }, [])

  // 서버가 돌아오면 저절로 회복되게 한다. 사용자가 새로고침할 필요가 없다.
  // 실패할 때마다 retryTick 이 바뀌어 다음 타이머가 다시 걸린다 — 예전에는 한 번
  // 재시도한 뒤 상태가 그대로라 effect 가 다시 돌지 않았다 ("자동으로 다시 시도" 가 거짓).
  useEffect(() => {
    if (check !== 'unreachable' || !user) return
    const t = window.setTimeout(() => { void syncProfile() }, 15000)
    return () => window.clearTimeout(t)
  }, [check, retryTick, user, syncProfile])

  useEffect(() => {
    return onAuthStateChanged(auth, async (u) => {
      // 계정이 바뀌었으면(로그아웃 포함) 앞 계정의 흔적을 모두 지운다.
      const prevUid = localStorage.getItem(LAST_UID_KEY)
      // 온보딩 투어는 그 계정 것이다. 로그아웃했거나(세션 없음) 다른 계정이면 하다 만
      // 투어를 버린다 — 예전에는 앞 계정의 투어가 비로그인 화면과 다음 가입자 앞에
      // 그대로 떠 화면을 막았다 (ISSUES Q-30 점검). 같은 계정의 새로고침은 이어 간다.
      if (!u || prevUid !== u.uid) abandonTour()
      // 같은 계정이면 저장된 단계에서 이어 간다. TourProvider 는 이 확인 전까지 저장된
      // 단계로 navigate 하지 않는다 — 예전에는 세션을 알기 전에 옮겨, 로그아웃 이벤트 없이
      // 세션이 끝난 브라우저의 비로그인 방문자가 앞사람의 투어 화면으로 끌려갔다.
      else resumeTour()
      if (prevUid !== (u?.uid ?? null)) {
        // 앞 계정의 프로필도 지운다. 아래 확인이 '확인 못 함' 이면 프로필을 남겨
        // 두므로, 지우지 않으면 새 세션에 앞 사람의 이름·권한이 붙는다 (§2.2).
        setProfile(null)
        qc.clear()
        clearPersonalCache()
        if (u) localStorage.setItem(LAST_UID_KEY, u.uid)
        else   localStorage.removeItem(LAST_UID_KEY)
      }

      setUser(u)
      if (u) {
        // 가입 여부를 확인할 때까지 loading 을 유지한다. 여기서 loading 을
        // 먼저 내리면 '세션은 있는데 미가입' 상태가 화면에 잠깐 드러난다.
        setLoading(true)
        // 직전에 쓰던 같은 계정의 세션이 복원됐으면 개인 조회를 확인과 **같이** 시작한다 (`prefetch`).
        // 요청은 토큰을 실으므로 서버가 계정을 다시 확인한다 — 미가입·확인 불가면 서버가 거절하고, 그
        // 실패는 아래에서 지운다. 저장된 시장이 없으면 하지 않는다 — 확인 응답이 시장을 바꿀 수 있다.
        const early = prevUid === u.uid && hasStoredMarket()
        if (early) setPrefetch(true)
        // 소셜 가입 도중이면 아직 users 행이 없어 403 이 난다. 그때는 프로필
        // 없이 두고, 가입이 끝난 뒤 refreshProfile() 이 다시 채운다.
        const res = await syncProfile()
        if (early) {
          setPrefetch(false)
          // 확인이 안 됐으면 미리 받다 실패한 조회를 처음 상태로 — 나중에 로그인이 되면 예전처럼
          // 그때 새로 받는다 (실패 화면이 잠깐 비치지 않게). 꺼진 조회는 다시 부르지 않는다.
          if (res !== 'ok') void qc.resetQueries({ predicate: q => q.state.status === 'error' })
        }
      } else {
        setProfile(null)
        setCheck(null)
      }
      setLoading(false)
    })
  }, [syncProfile, qc, abandonTour, resumeTour])

  const logout = useCallback(async () => {
    await fbLogout()
    qc.clear()
    clearPersonalCache()
  }, [qc])

  const openAuth = useCallback((mode: 'login' | 'signup' = 'login') => {
    setAuthModal(mode)
  }, [])

  const value = useMemo<AuthState>(() => ({
    user, profile, loading,
    // 서버가 프로필을 내준 경우에만 로그인으로 본다 (가입 확인 완료).
    isAuthed: !!user && !!profile,
    prefetch: prefetch && !!user,
    unregistered: check === 'unregistered',
    serverUnreachable: check === 'unreachable',
    logout,
    refreshProfile: syncProfile,
    openAuth,
  }), [user, profile, loading, prefetch, check, logout, syncProfile, openAuth])

  return (
    <Ctx.Provider value={value}>
      {children}
      {/* 앱 전체에서 유일한 인증 모달. 이 위치는 절대 바뀌지 않으므로
          로그인 상태가 변해도 리마운트되지 않는다. */}
      <AuthModal
        open={authModal !== null}
        initialMode={authModal ?? 'login'}
        onClose={() => setAuthModal(null)}
      />
    </Ctx.Provider>
  )
}

export function useAuth(): AuthState {
  const v = useContext(Ctx)
  if (!v) throw new Error('useAuth 는 AuthProvider 안에서만 쓸 수 있습니다.')
  return v
}
