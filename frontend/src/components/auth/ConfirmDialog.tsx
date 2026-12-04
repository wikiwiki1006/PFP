/**
 * components/auth/ConfirmDialog.tsx
 * ─────────────────────────────────
 * 확인 팝업.
 *
 * 브라우저 기본 confirm() 은 앱과 생김새가 따로 놀고 문구도 꾸밀 수 없어
 * 직접 만든다. 되돌릴 수 없는 동작(탈퇴)에는 tone="danger" 를 준다.
 */
import { useEffect, useId, useRef, useState } from 'react'
import { AlertTriangle, CheckCircle2, LogOut } from 'lucide-react'
import { confirmPhraseMatches, enterMayConfirm, objectParticle } from '@/lib/confirmPhrase'

// warn — 되돌릴 수 있지만 한 번 더 볼 만한 입력 (거래 가격이 그날 종가와 많이 다름). 주황 경고 아이콘 + 주요 버튼.
type Tone = 'default' | 'danger' | 'success' | 'warn'

interface Props {
  open: boolean
  title: string
  message?: string
  confirmText?: string
  cancelText?: string
  tone?: Tone
  /** 확인만 필요한 알림이면 true — 취소 버튼을 숨긴다. */
  alert?: boolean
  /** 본문이 목록이면 'left' — 가운데 정렬된 목록은 줄머리가 들쭉날쭉하다. 휴대폰은 늘 왼쪽이다. */
  align?: 'center' | 'left'
  /** 주면 이 글자를 그대로 입력해야 확인 버튼이 열린다 (되돌릴 수 없는 동작 — 회원 탈퇴).
   *  Enter 도 글자가 맞을 때만 확인한다. 창을 닫으면 입력은 비워진다. */
  requireText?: string
  onConfirm: () => void
  onCancel: () => void
}

const ICONS: Record<Tone, typeof AlertTriangle> = {
  default: LogOut,
  danger:  AlertTriangle,
  success: CheckCircle2,
  warn:    AlertTriangle,
}

const ACCENT: Record<Tone, string> = {
  default: 'text-[#10b981]',
  danger:  'text-[#ef4444]',
  success: 'text-[#10b981]',
  warn:    'text-[#f59e0b]',
}

// 확인 버튼은 공용 주요 버튼(btn-primary). 위험 동작은 글자만 빨간 테두리 버튼(btn-danger) —
// 연한 색 바탕 대신 진한 단색·굵은 글씨로 구분한다 (2026-12 디자인 정리).
const CONFIRM_BG: Record<Tone, string> = {
  default: 'btn-primary',
  danger:  'btn-danger',
  success: 'btn-primary',
  warn:    'btn-primary',
}

/** 이보다 긴 버튼 글자는 한 줄을 다 쓰고 안에서 줄바꿈한다 (아래 버튼 줄 주석). 10자 ≈ 360 화면 한 줄. */
const LONG_LABEL = 10
const labelFit = (label: string) =>
  label.length > LONG_LABEL ? 'basis-full whitespace-normal break-keep' : 'whitespace-nowrap'

export default function ConfirmDialog({
  open, title, message, confirmText = '확인', cancelText = '취소',
  tone = 'default', alert = false, align = 'center', requireText, onConfirm, onCancel,
}: Props) {
  const [typed, setTyped] = useState('')
  const inputId = useId()
  // 닫히면 비운다 — 다음에 열 때 지난번 입력으로 버튼이 이미 열려 있으면 안 된다.
  useEffect(() => { if (!open) setTyped('') }, [open])
  const ready = confirmPhraseMatches(typed, requireText)

  // 창을 **연** 키는 받지 않는다. 입력칸의 Enter 가 창을 열면(거래 기록 전 가격 확인), React 18 은
  // 그 키로 생긴 렌더의 효과를 이벤트가 window 까지 올라오기 전에 돌려 — 막 단 아래 처리기가 같은
  // Enter 를 받아 곧바로 '확인' 했다 (실측 2026-12-04: 확인창이 보이지도 않고 기록 요청이 나갔다).
  // 열린 뒤에 생긴 키만 받는다 — 시각은 열릴 때 한 번만 잰다(처리기는 렌더마다 다시 달린다).
  const openedAt = useRef(0)
  useEffect(() => { if (open) openedAt.current = performance.now() }, [open])
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.timeStamp <= openedAt.current) return
      if (e.key === 'Escape') onCancel()
      // 글자 확인이 걸린 창은 맞을 때만, 한글 조합을 확정하는 Enter 는 빼고.
      if (e.key === 'Enter' && enterMayConfirm(typed, requireText, e.isComposing)) onConfirm()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onCancel, onConfirm, typed, requireText])

  if (!open) return null

  const Icon = ICONS[tone]

  return (
    <div
      className="pointer-events-auto fixed inset-0 z-[110] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      onClick={onCancel}
      role="alertdialog"
      aria-modal="true"
      aria-label={title}
    >
      <div
        className="modal-panel w-full max-w-sm rounded-lg border border-[#1e2d40] bg-[#060b14] p-6 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* 한국어는 어절 단위로 줄을 바꾼다(break-keep) — 기본값은 음절마다 끊어 가운데 정렬된
            본문이 '되돌릴 수 없습니 / 다' 처럼 쪼개졌다. 휴대폰은 여러 줄 본문을 왼쪽 정렬한다 —
            가운데 정렬된 긴 문단은 줄머리가 들쭉날쭉해 읽기 어렵다 (모바일 최종 점검). */}
        <div className={`flex flex-col ${align === 'left' ? 'items-start text-left'
          : 'items-center text-center max-md:items-start max-md:text-left'}`}>
          <Icon size={26} className={`mb-3 ${ACCENT[tone]}`} />
          <h3 className="break-keep text-base font-semibold text-[#e2e8f0]">{title}</h3>
          {message && (
            <p className="mt-2 whitespace-pre-line break-keep text-sm leading-relaxed text-[#7d8ca3]">
              {message}
            </p>
          )}
        </div>

        {/* 글자 입력 확인. 휴대폰: 16px 글자(iOS 가 작은 입력칸에 들어가며 화면을 확대한다) · 자동 대문자·
            자동 고침·맞춤법 끔 · 44px 높이. 색은 기존 입력칸과 같은 클래스라 라이트 테마가 따라온다. */}
        {requireText && (
          <div className="mt-4 text-left">
            <label htmlFor={inputId} className="block break-keep text-sm text-[#94a3b8]">
              확인을 위해 <strong className="font-semibold text-[#e2e8f0]">{requireText}</strong>
              {objectParticle(requireText)} 입력해 주세요.
            </label>
            <input
              id={inputId}
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              autoFocus
              autoComplete="off"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              enterKeyHint="done"
              placeholder={requireText}
              aria-invalid={typed !== '' && !ready}
              className="mt-2 min-h-[44px] w-full rounded-lg border border-[#1e2d40] bg-[#0d1526] px-3 py-2.5 text-base text-[#e2e8f0] placeholder:text-[#374151] outline-none transition focus:border-[#ef4444] focus:ring-1 focus:ring-[#ef4444]/40 md:text-sm"
            />
          </div>
        )}

        {/* 두 버튼은 글자가 한 줄에 들어가면 나란히, 안 들어가면 위아래로 쌓는다(wrap-reverse —
            확인이 위, 취소가 아래). 글자는 줄바꿈하지 않는다 — 버튼 안에서 '지우고 / 등록' 으로 접혔다.
            `!` 는 mobile.css 의 `main .flex { flex-wrap: wrap }` 보다 앞서기 위해서다
            (포트폴리오 화면의 확인창은 main 안에 그려진다).
            한 줄에 다 안 들어갈 만큼 긴 글자(LONG_LABEL 초과)는 처음부터 한 줄을 다 쓰고 버튼 안에서
            어절 단위로 줄바꿈한다 — 줄바꿈 없이 두면 360 에서 확인창 밖으로 삐져나갔다. */}
        <div className="mt-6 flex !flex-wrap-reverse gap-2">
          {!alert && (
            <button
              onClick={onCancel}
              className={`btn-secondary flex-1 ${labelFit(cancelText)} px-4 py-2.5 text-sm`}
            >
              {cancelText}
            </button>
          )}
          <button
            onClick={() => { if (ready) onConfirm() }}
            disabled={!ready}
            autoFocus={!requireText}
            className={`${CONFIRM_BG[tone]} flex-1 ${labelFit(confirmText)} px-4 py-2.5 text-sm`}
          >
            {confirmText}
          </button>
        </div>
      </div>
    </div>
  )
}
