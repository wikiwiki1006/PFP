/**
 * components/auth/UserMenu.tsx
 * ────────────────────────────
 * 헤더의 계정 영역.
 * 비로그인이면 로그인·회원가입 버튼, 로그인 상태면 프로필 드롭다운.
 */
import { useEffect, useRef, useState } from 'react'
import { LogIn, UserPlus, LogOut, ChevronDown, Trash2, Settings, ShieldCheck } from 'lucide-react'
import { useAuth } from '@/lib/AuthContext'
import { api } from '@/api'
import ConfirmDialog from './ConfirmDialog'
import AccountSettings from './AccountSettings'
import AdminPanel from '../admin/AdminPanel'
import { useFeatures } from '@/lib/useFeatures'

export default function UserMenu() {
  const { isAuthed, loading, user, profile, logout, openAuth } = useAuth()
  const [open, setOpen]   = useState(false)
  // 로그아웃·탈퇴는 되돌리기 어려우니 확인을 받는다.
  const [confirm, setConfirm] = useState<'logout' | 'withdraw' | null>(null)
  const [settings, setSettings] = useState(false)
  const [adminOpen, setAdminOpen] = useState(false)
  // 탈퇴 진행 중 표시와 실패 안내. accountGone: 서버가 로그인 계정은 지웠다고 알린 실패(데이터 삭제만 지연)
  // — 그때는 안내를 닫으면 로그아웃한다. 그 밖의 실패는 아무것도 지워지지 않았으므로 로그인 상태로 둔다.
  const [withdrawing, setWithdrawing] = useState(false)
  const [withdrawError, setWithdrawError] = useState<{ message: string; accountGone: boolean } | null>(null)
  const features = useFeatures()
  const ref = useRef<HTMLDivElement>(null)

  // 바깥을 클릭하면 닫는다
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  // 성공했을 때만 로그아웃한다. 예전에는 finally 로 로그아웃해, 서버가 탈퇴에 실패(503)해도
  // 화면은 탈퇴된 것처럼 보였다 — 계정과 데이터가 그대로 남은 채로 (CLAUDE.md §2.3).
  const withdraw = async () => {
    if (withdrawing) return
    setWithdrawing(true)
    try {
      await api.delete('/api/auth/me')
    } catch (e) {
      const data = (e as { response?: { data?: { detail?: unknown; account_deleted?: unknown } } })
        ?.response?.data
      setWithdrawError({
        message: typeof data?.detail === 'string'
          ? data.detail
          : '탈퇴 처리에 실패했습니다. 잠시 후 다시 시도해 주세요.',
        accountGone: data?.account_deleted === true,
      })
      setWithdrawing(false)
      return
    }
    setWithdrawing(false)
    await logout()
  }

  // 사용자가 정한 닉네임(name)이 최우선이다. username 은 이메일에서 자동 생성한
  // 표시용 대체값이라, 닉네임을 입력했는데도 그게 계속 보이면 입력이 무시된 것처럼
  // 보인다. 로그인 식별자는 이메일이므로 username 을 우선할 이유도 없다.
  const label = profile?.name || profile?.username || user?.displayName || '내 계정'
  const photo = profile?.photo_url || user?.photoURL
  const initial = (label[0] || '?').toUpperCase()

  if (loading) {
    return (
      <>
        <div className="h-8 w-20 animate-pulse rounded-lg bg-[#0d1526]" />
      </>
    )
  }

  if (!isAuthed) {
    return (
      <>
        {/* 좁은 화면에서는 아이콘을 감추고 글자만 남긴다.
            아이콘까지 넣으면 두 버튼이 상단 바 폭을 넘겨 글자가 세로로 쪼개진다. */}
        {/* 380px 미만은 간격·좌우 여백을 줄인다 — 상단 바가 넘쳐 '회원가입' 이 잘렸다 (Layout.tsx 참고). */}
        <div className="flex items-center gap-1.5 max-[379px]:gap-1 sm:gap-2">
          <button
            onClick={() => openAuth('login')}
            className="btn-secondary flex-shrink-0 whitespace-nowrap px-2 py-1.5 max-[379px]:px-1.5 text-[12px] sm:px-3 sm:text-sm"
          >
            <LogIn size={15} className="hidden sm:block" /> 로그인
          </button>
          <button
            onClick={() => openAuth('signup')}
            className="btn-primary flex-shrink-0 whitespace-nowrap px-2 py-1.5 max-[379px]:px-1.5 text-[12px] sm:px-3 sm:text-sm"
          >
            <UserPlus size={15} className="hidden sm:block" /> 회원가입
          </button>
        </div>
      </>
    )
  }

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-2 rounded-lg px-2 py-1.5 transition hover:bg-[#0d1526]"
      >
        {photo ? (
          <img src={photo} alt="" className="h-7 w-7 rounded-full object-cover" />
        ) : (
          <span className="flex h-7 w-7 items-center justify-center rounded-full bg-[#f1f5f9] text-xs font-bold text-[#0b0f1a]">
            {initial}
          </span>
        )}
        <span className="hidden max-w-[9rem] truncate text-sm text-[#94a3b8] sm:inline">{label}</span>
        <ChevronDown size={14} className={`text-[#4a5568] transition ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div className="absolute right-0 z-50 mt-2 w-64 overflow-hidden rounded-lg border border-[#1e2d40] bg-[#060b14] shadow-2xl">
          <div className="border-b border-[#1e2d40] px-4 py-3">
            <p className="truncate text-sm font-medium text-[#e2e8f0]">{label}</p>
            <p className="mt-0.5 truncate text-xs text-[#4a5568]">
              {profile?.email || user?.email}
            </p>
            {profile?.provider && (
              <span className="mt-2 inline-block rounded border border-[#1e2d40] px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-[#4a5568]">
                {providerLabel(profile.provider)}
              </span>
            )}
          </div>


          {features.is_admin && (
            <button
              onClick={() => { setOpen(false); setAdminOpen(true) }}
              className="flex w-full items-center gap-2 px-4 py-2.5 text-sm font-semibold text-[#e2e8f0] transition hover:bg-[#0d1526]"
            >
              <ShieldCheck size={15} /> 관리자 설정
            </button>
          )}
          <button
            onClick={() => { setOpen(false); setSettings(true) }}
            className="flex w-full items-center gap-2 px-4 py-2.5 text-sm text-[#94a3b8] transition hover:bg-[#0d1526]"
          >
            <Settings size={15} /> 계정 설정
          </button>
          <button
            onClick={() => { setOpen(false); setConfirm('logout') }}
            className="flex w-full items-center gap-2 px-4 py-2.5 text-sm text-[#94a3b8] transition hover:bg-[#0d1526]"
          >
            <LogOut size={15} /> 로그아웃
          </button>
          <button
            onClick={() => { setOpen(false); setConfirm('withdraw') }}
            className="flex w-full items-center gap-2 border-t border-[#1e2d40] px-4 py-2.5 text-sm text-red-400 transition hover:bg-red-950/30"
          >
            <Trash2 size={15} /> 회원 탈퇴
          </button>
        </div>
      )}

      <AccountSettings open={settings} onClose={() => setSettings(false)} />
      <AdminPanel open={adminOpen} onClose={() => setAdminOpen(false)} />

      <ConfirmDialog
        open={confirm === 'logout'}
        title="로그아웃 하시겠습니까?"
        confirmText="로그아웃"
        onConfirm={() => { setConfirm(null); logout() }}
        onCancel={() => setConfirm(null)}
      />
      <ConfirmDialog
        open={confirm === 'withdraw'}
        tone="danger"
        title="정말 탈퇴하시겠습니까?"
        message={'보유 종목, 거래 이력, 생성한 리포트가 모두 삭제됩니다.\n삭제된 데이터는 되돌릴 수 없습니다.'}
        confirmText="탈퇴하기"
        requireText="탈퇴"
        onConfirm={() => { setConfirm(null); void withdraw() }}
        onCancel={() => setConfirm(null)}
      />
      <ConfirmDialog
        open={withdrawError !== null}
        tone="danger"
        alert
        title={withdrawError?.accountGone ? '탈퇴가 끝나지 않았습니다' : '탈퇴하지 못했습니다'}
        message={withdrawError?.message}
        onConfirm={() => {
          const gone = withdrawError?.accountGone
          setWithdrawError(null)
          if (gone) void logout()
        }}
        onCancel={() => {
          const gone = withdrawError?.accountGone
          setWithdrawError(null)
          if (gone) void logout()
        }}
      />
    </div>
  )
}

function providerLabel(p: string): string {
  return {
    'google.com': 'Google',
    password: '이메일',
    naver: '네이버',
    custom: '연동 계정',
  }[p] ?? p
}
