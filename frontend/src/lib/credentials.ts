/**
 * lib/credentials.ts
 * ──────────────────
 * 아이디·비밀번호 규칙 (backend/services/credentials.py 와 같은 규칙).
 *
 * 여기 검사는 입력 즉시 피드백을 주기 위한 것이고, **최종 판정은 서버가 한다**.
 * 두 곳의 규칙이 어긋나면 "여기선 되는데 가입은 안 되는" 상황이 생기므로
 * 한쪽을 바꾸면 다른 쪽도 함께 바꿔야 한다.
 */

export function normalizeUsername(raw: string): string {
  return (raw ?? '').normalize('NFKC').trim().toLowerCase()
}

export interface PasswordCheck {
  length: boolean
  letter: boolean
  digit: boolean
  special: boolean
  /** 모두 충족 */
  ok: boolean
}

export function checkPassword(pw: string): PasswordCheck {
  const p = pw ?? ''
  const r = {
    length:  p.length >= 8 && p.length <= 72 && !p.includes(' '),
    letter:  /[A-Za-z]/.test(p),
    digit:   /\d/.test(p),
    special: /[^A-Za-z0-9]/.test(p),
  }
  return { ...r, ok: r.length && r.letter && r.digit && r.special }
}

/** 비밀번호 확인란 일치 여부. 통과하면 빈 문자열. */
export function checkPasswordConfirm(pw: string, confirm: string): string {
  if (!confirm) return ''
  return pw === confirm ? '' : '비밀번호가 일치하지 않습니다.'
}

export function checkEmail(email: string): string {
  const e = (email ?? '').trim()
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]{2,}$/.test(e)) return '이메일 형식이 올바르지 않습니다.'
  if (e.length > 254) return '이메일이 너무 깁니다.'
  return ''
}
